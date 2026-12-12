"""Client-side streaming chunked AES-256-GCM encryption with lease-bound platform keys (HIPAA S4).

Objects stored at every Goliath-held store are ciphertext encrypted in fixed-size chunks
so multi-GB FASTQs stream with O(chunk_size) memory. Data encryption keys (DEKs) are
issued/released per subject code (``portal.data_key.subject_ref`` = patient code, never an
identifier) through GoliathApp's G3 lease-bound key release endpoints, held in memory only
for the leased task, and zeroed at task exit. Plaintext is never written to shared ``/work``.
No Azure Key Vault or Azure resources are used.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .coded_ids import validate_patient_code, validate_storage_object_key

MAGIC = b"GLTHENC1"
FORMAT_VERSION = 1
ALGORITHM_NAME = "AES-256-GCM-CHUNKED"
KEY_SIZE_BYTES = 32
NONCE_SIZE_BYTES = 12
TAG_SIZE_BYTES = 16
DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024
MIN_CHUNK_SIZE = 1024
MAX_CHUNK_SIZE = 64 * 1024 * 1024
_MAX_HEADER_BYTES = 64 * 1024


class StorageEncryptionError(RuntimeError):
    """Base error for S4 client-side storage encryption."""


class StorageEncryptionTamperError(StorageEncryptionError):
    """Raised when ciphertext header, chunk authentication, ordering, or digest fails."""


class StorageKeyLeaseError(StorageEncryptionError):
    """Raised when a storage data key is requested or used outside an active task lease."""


class StorageKeyDestroyedError(StorageEncryptionError):
    """Raised when a subject's storage data key has been shredded/destroyed."""


class PlaintextWorkMountError(StorageEncryptionError):
    """Raised when code attempts to write plaintext onto the shared /work mount."""


@dataclass(frozen=True)
class EncryptedObjectHeader:
    """Self-describing non-secret header stored at the start of an S4 ciphertext object."""

    version: int
    alg: str
    chunk_size: int
    data_key_id: str
    storage_endpoint_name: str
    object_key: str
    subject_code: str


@dataclass(frozen=True)
class EncryptedObjectResult:
    """Cryptographic provenance produced while streaming plaintext -> ciphertext."""

    data_key_id: str
    storage_endpoint_name: str
    object_key: str
    subject_code: str
    plaintext_sha256: str
    ciphertext_sha256: str
    plaintext_size: int
    ciphertext_size: int
    chunk_count: int
    chunk_size: int


@dataclass(frozen=True)
class DecryptedObjectResult:
    """Verified provenance produced while streaming ciphertext -> local plaintext."""

    data_key_id: str
    storage_endpoint_name: str
    object_key: str
    subject_code: str
    plaintext_sha256: str
    ciphertext_sha256: str
    plaintext_size: int
    ciphertext_size: int
    chunk_count: int


def _resolve_work_root(work_root: Optional[Path] = None) -> Path:
    raw = str(work_root) if work_root is not None else os.environ.get("METHYL_WORK_ROOT", "/work")
    return Path(raw).resolve()


def assert_not_on_shared_work_mount(
    path: Path,
    *,
    work_root: Optional[Path] = None,
) -> Path:
    """Refuse any path (including symlinks) that resolves under shared ``/work`` (S4)."""
    resolved = path.expanduser().resolve()
    root = _resolve_work_root(work_root)
    try:
        resolved.relative_to(root)
    except ValueError:
        return resolved
    raise PlaintextWorkMountError(
        f"Refusing to write plaintext on shared work mount {root}: {resolved}"
    )


def _validate_chunk_size(chunk_size: int) -> int:
    if not isinstance(chunk_size, int) or chunk_size < MIN_CHUNK_SIZE or chunk_size > MAX_CHUNK_SIZE:
        raise ValueError(
            f"chunk_size must be between {MIN_CHUNK_SIZE} and {MAX_CHUNK_SIZE} bytes, got {chunk_size!r}"
        )
    return chunk_size


def _validate_data_key(data_key: bytes | bytearray) -> bytes:
    raw = bytes(data_key)
    if len(raw) != KEY_SIZE_BYTES:
        raise ValueError(f"AES-256 data key must be exactly {KEY_SIZE_BYTES} bytes, got {len(raw)}")
    return raw


def _chunk_aad(
    *,
    storage_endpoint_name: str,
    object_key: str,
    data_key_id: str,
    chunk_index: int,
    is_final: bool,
) -> bytes:
    final_bit = 1 if is_final else 0
    return (
        f"storage_object:{storage_endpoint_name}:{object_key}:v{FORMAT_VERSION}:"
        f"dk={data_key_id}:chunk={chunk_index}:final={final_bit}"
    ).encode("utf-8")


def _encode_header(header: EncryptedObjectHeader) -> bytes:
    payload = json.dumps(
        {
            "alg": header.alg,
            "chunk_size": header.chunk_size,
            "data_key_id": header.data_key_id,
            "object_key": header.object_key,
            "storage_endpoint_name": header.storage_endpoint_name,
            "subject_code": header.subject_code,
            "v": header.version,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(payload) > _MAX_HEADER_BYTES:
        raise StorageEncryptionError("Encrypted object header exceeds maximum allowed size")
    return MAGIC + struct.pack(">I", len(payload)) + payload


def _read_exact(handle: Any, count: int) -> bytes:
    buf = bytes(handle.read(count))
    if len(buf) != count:
        raise StorageEncryptionTamperError(
            f"Truncated ciphertext stream: expected {count} bytes, got {len(buf)}"
        )
    return buf


def _parse_header_from_stream(handle: Any, ct_hasher: Any = None) -> tuple[EncryptedObjectHeader, int]:
    magic = _read_exact(handle, len(MAGIC))
    if magic != MAGIC:
        raise StorageEncryptionTamperError("Object is not an S4 encrypted storage object (bad magic)")
    len_bytes = _read_exact(handle, 4)
    (header_len,) = struct.unpack(">I", len_bytes)
    if header_len <= 0 or header_len > _MAX_HEADER_BYTES:
        raise StorageEncryptionTamperError(f"Invalid S4 header length: {header_len}")
    header_bytes = _read_exact(handle, header_len)
    if ct_hasher is not None:
        ct_hasher.update(magic)
        ct_hasher.update(len_bytes)
        ct_hasher.update(header_bytes)
    try:
        parsed = json.loads(header_bytes.decode("utf-8"))
    except Exception as exc:
        raise StorageEncryptionTamperError("Corrupt S4 encrypted header JSON") from exc
    if not isinstance(parsed, dict):
        raise StorageEncryptionTamperError("S4 encrypted header must be a JSON object")
    if parsed.get("v") != FORMAT_VERSION or parsed.get("alg") != ALGORITHM_NAME:
        raise StorageEncryptionTamperError(
            f"Unsupported S4 format/algorithm: v={parsed.get('v')!r}, alg={parsed.get('alg')!r}"
        )
    try:
        chunk_size = _validate_chunk_size(int(parsed["chunk_size"]))
        header = EncryptedObjectHeader(
            version=int(parsed["v"]),
            alg=str(parsed["alg"]),
            chunk_size=chunk_size,
            data_key_id=str(parsed["data_key_id"]),
            storage_endpoint_name=str(parsed["storage_endpoint_name"]),
            object_key=str(parsed["object_key"]),
            subject_code=str(parsed["subject_code"]),
        )
    except Exception as exc:
        raise StorageEncryptionTamperError(f"Invalid S4 header fields: {exc}") from exc
    return header, len(MAGIC) + 4 + header_len


def is_encrypted_storage_object(path: Path) -> bool:
    """Return True when ``path`` begins with the S4 chunked-AES-GCM magic prefix."""
    try:
        with path.open("rb") as handle:
            return handle.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def read_encrypted_header(path: Path) -> EncryptedObjectHeader:
    """Read and validate the unencrypted S4 container header from ``path``."""
    with path.open("rb") as handle:
        header, _ = _parse_header_from_stream(handle)
        return header


def encrypt_file_streaming(
    src_path: Path,
    dst_path: Path,
    *,
    data_key: bytes | bytearray,
    data_key_id: str,
    storage_endpoint_name: str,
    object_key: str,
    subject_code: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> EncryptedObjectResult:
    """Stream ``src_path`` into chunked AES-256-GCM ciphertext at ``dst_path``.

    Computes both plaintext SHA-256 and ciphertext SHA-256 in a single streaming pass.
    ``subject_code`` is validated against O22 coded-ID rules and ``object_key`` against
    O8 UUID v4 object-key rules.
    """
    key_bytes = _validate_data_key(data_key)
    chunk_sz = _validate_chunk_size(chunk_size)
    endpoint = str(storage_endpoint_name).strip()
    if not endpoint:
        raise ValueError("storage_endpoint_name is required")
    dk_id = str(data_key_id).strip()
    if not dk_id:
        raise ValueError("data_key_id is required")
    validated_key = validate_storage_object_key(object_key)
    validated_subject = validate_patient_code(subject_code)

    header = EncryptedObjectHeader(
        version=FORMAT_VERSION,
        alg=ALGORITHM_NAME,
        chunk_size=chunk_sz,
        data_key_id=dk_id,
        storage_endpoint_name=endpoint,
        object_key=validated_key,
        subject_code=validated_subject,
    )
    header_bytes = _encode_header(header)

    aesgcm = AESGCM(key_bytes)
    pt_hasher = hashlib.sha256()
    ct_hasher = hashlib.sha256()
    plaintext_size = 0
    ciphertext_size = 0
    chunk_count = 0

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    partial = dst_path.with_name(dst_path.name + ".enc.partial")
    if partial.exists():
        partial.unlink()

    try:
        with src_path.open("rb") as src_fh, partial.open("wb") as dst_fh:
            dst_fh.write(header_bytes)
            ct_hasher.update(header_bytes)
            ciphertext_size += len(header_bytes)

            # Look ahead by 1 chunk so we know which chunk is final without seeking/buffering whole file.
            current = src_fh.read(chunk_sz)
            while True:
                nxt = src_fh.read(chunk_sz)
                is_final = len(nxt) == 0
                pt_hasher.update(current)
                plaintext_size += len(current)

                nonce = os.urandom(NONCE_SIZE_BYTES)
                aad = _chunk_aad(
                    storage_endpoint_name=endpoint,
                    object_key=validated_key,
                    data_key_id=dk_id,
                    chunk_index=chunk_count,
                    is_final=is_final,
                )
                ct = aesgcm.encrypt(nonce, current, aad)
                frame_prefix = struct.pack(">B", 1 if is_final else 0) + nonce + struct.pack(">I", len(ct))
                dst_fh.write(frame_prefix)
                dst_fh.write(ct)
                ct_hasher.update(frame_prefix)
                ct_hasher.update(ct)
                ciphertext_size += len(frame_prefix) + len(ct)
                chunk_count += 1

                if is_final:
                    break
                current = nxt

        os.replace(partial, dst_path)
    except Exception:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass
        raise

    return EncryptedObjectResult(
        data_key_id=dk_id,
        storage_endpoint_name=endpoint,
        object_key=validated_key,
        subject_code=validated_subject,
        plaintext_sha256=pt_hasher.hexdigest(),
        ciphertext_sha256=ct_hasher.hexdigest(),
        plaintext_size=plaintext_size,
        ciphertext_size=ciphertext_size,
        chunk_count=chunk_count,
        chunk_size=chunk_sz,
    )


def decrypt_file_streaming(
    src_path: Path,
    dst_path: Path,
    *,
    data_key: bytes | bytearray,
    expected_storage_endpoint_name: str,
    expected_object_key: str,
    expected_data_key_id: Optional[str] = None,
    expected_ciphertext_sha256: Optional[str] = None,
    expected_plaintext_sha256: Optional[str] = None,
    work_root: Optional[Path] = None,
) -> DecryptedObjectResult:
    """Stream chunked AES-256-GCM ciphertext at ``src_path`` to plaintext at ``dst_path``.

    Refuses to write plaintext onto ``/work`` (or ``work_root``). Authenticates header
    binding, per-chunk nonces, sequential chunk order, final-chunk termination, and
    optional plaintext/ciphertext SHA-256 digests.
    """
    assert_not_on_shared_work_mount(dst_path, work_root=work_root)
    key_bytes = _validate_data_key(data_key)
    exp_endpoint = str(expected_storage_endpoint_name).strip()
    exp_object_key = validate_storage_object_key(expected_object_key)

    aesgcm = AESGCM(key_bytes)
    pt_hasher = hashlib.sha256()
    ct_hasher = hashlib.sha256()
    plaintext_size = 0
    chunk_count = 0

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    partial = dst_path.with_name(dst_path.name + ".dec.partial")
    if partial.exists():
        partial.unlink()

    try:
        with src_path.open("rb") as src_fh, partial.open("wb") as dst_fh:
            header, header_total = _parse_header_from_stream(src_fh, ct_hasher=ct_hasher)
            ciphertext_size = header_total

            if header.storage_endpoint_name != exp_endpoint:
                raise StorageEncryptionTamperError(
                    f"Ciphertext endpoint mismatch: expected {exp_endpoint!r}, got {header.storage_endpoint_name!r}"
                )
            if header.object_key != exp_object_key:
                raise StorageEncryptionTamperError(
                    f"Ciphertext object_key mismatch: expected {exp_object_key!r}, got {header.object_key!r}"
                )
            if expected_data_key_id is not None and header.data_key_id != expected_data_key_id:
                raise StorageEncryptionTamperError(
                    f"Ciphertext data_key_id mismatch: expected {expected_data_key_id!r}, got {header.data_key_id!r}"
                )

            saw_final = False
            while True:
                flag_byte = src_fh.read(1)
                if not flag_byte:
                    if not saw_final:
                        raise StorageEncryptionTamperError(
                            "Truncated ciphertext stream: missing final chunk marker"
                        )
                    break
                if saw_final:
                    raise StorageEncryptionTamperError(
                        "Trailing bytes found after final ciphertext chunk"
                    )
                flag = flag_byte[0]
                if flag not in (0, 1):
                    raise StorageEncryptionTamperError(f"Invalid chunk final flag: {flag}")
                is_final = flag == 1
                nonce = _read_exact(src_fh, NONCE_SIZE_BYTES)
                len_bytes = _read_exact(src_fh, 4)
                (ct_len,) = struct.unpack(">I", len_bytes)
                max_ct_len = header.chunk_size + TAG_SIZE_BYTES
                if ct_len < TAG_SIZE_BYTES or ct_len > max_ct_len:
                    raise StorageEncryptionTamperError(
                        f"Invalid ciphertext chunk length {ct_len} (max {max_ct_len})"
                    )
                ct = _read_exact(src_fh, ct_len)
                ct_hasher.update(flag_byte)
                ct_hasher.update(nonce)
                ct_hasher.update(len_bytes)
                ct_hasher.update(ct)
                ciphertext_size += 1 + NONCE_SIZE_BYTES + 4 + ct_len

                aad = _chunk_aad(
                    storage_endpoint_name=header.storage_endpoint_name,
                    object_key=header.object_key,
                    data_key_id=header.data_key_id,
                    chunk_index=chunk_count,
                    is_final=is_final,
                )
                try:
                    pt = aesgcm.decrypt(nonce, ct, aad)
                except InvalidTag as exc:
                    raise StorageEncryptionTamperError(
                        f"AES-256-GCM authentication failed on chunk {chunk_count}"
                    ) from exc

                dst_fh.write(pt)
                pt_hasher.update(pt)
                plaintext_size += len(pt)
                chunk_count += 1
                if is_final:
                    saw_final = True

        ct_hex = ct_hasher.hexdigest()
        pt_hex = pt_hasher.hexdigest()
        if expected_ciphertext_sha256 is not None and ct_hex != expected_ciphertext_sha256.lower():
            raise StorageEncryptionTamperError(
                f"Ciphertext SHA-256 mismatch: expected {expected_ciphertext_sha256.lower()}, got {ct_hex}"
            )
        if expected_plaintext_sha256 is not None and pt_hex != expected_plaintext_sha256.lower():
            raise StorageEncryptionTamperError(
                f"Plaintext SHA-256 mismatch: expected {expected_plaintext_sha256.lower()}, got {pt_hex}"
            )
        os.replace(partial, dst_path)
    except Exception:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass
        raise

    return DecryptedObjectResult(
        data_key_id=header.data_key_id,
        storage_endpoint_name=header.storage_endpoint_name,
        object_key=header.object_key,
        subject_code=header.subject_code,
        plaintext_sha256=pt_hex,
        ciphertext_sha256=ct_hex,
        plaintext_size=plaintext_size,
        ciphertext_size=ciphertext_size,
        chunk_count=chunk_count,
    )


def _parse_utc_timestamp(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        dt = raw
    else:
        text = str(raw or "").strip()
        if not text:
            raise StorageKeyLeaseError("Data key lease response is missing lease_expires_at_utc")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass
class _HeldDataKey:
    data_key_id: str
    key_buf: bytearray
    storage_endpoint_name: str
    object_key: str
    subject_code: str
    lease_expires_at_utc: datetime
    correlation_id: Optional[str] = None


class LeaseBoundStorageKeySession:
    """In-memory lease-bound storage DEK manager for one worker task (HIPAA S4 / G3).

    - Requests/releases DEKs via GoliathApp G3 endpoints bound to ``node_execution_id``.
    - Keeps raw key bytes in mutable ``bytearray`` buffers in memory ONLY (never disk).
    - Refuses key use after lease expiry or after session close.
    - Zeroes all DEK buffers and deletes tracked local scratch files/dirs on exit.
    """

    def __init__(
        self,
        *,
        client: Any,
        worker_id: int,
        identity_token: str,
        node_execution_id: int,
        work_root: Optional[Path] = None,
    ) -> None:
        if node_execution_id <= 0:
            raise StorageKeyLeaseError("LeaseBoundStorageKeySession requires an active node_execution_id")
        self._client = client
        self._worker_id = int(worker_id)
        self._identity_token = str(identity_token)
        self._node_execution_id = int(node_execution_id)
        self._work_root = work_root
        self._keys: Dict[str, _HeldDataKey] = {}
        self._scratch_paths: List[Path] = []
        self._closed = False

    def __enter__(self) -> LeaseBoundStorageKeySession:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @property
    def closed(self) -> bool:
        return self._closed

    def _assert_open(self) -> None:
        if self._closed:
            raise StorageKeyLeaseError("Storage key session is closed; keys have been zeroed")

    def track_scratch(self, path: Path) -> Path:
        """Register a local scratch file/dir for deletion at task end; refuses /work."""
        self._assert_open()
        resolved = assert_not_on_shared_work_mount(path, work_root=self._work_root)
        self._scratch_paths.append(resolved)
        return resolved

    def issue_key(
        self,
        *,
        storage_endpoint_name: str,
        object_key: str,
        subject_code: str,
    ) -> tuple[str, bytes]:
        """Issue a new G3 storage_object DEK bound to ``subject_code`` and this active lease."""
        self._assert_open()
        validated_key = validate_storage_object_key(object_key)
        validated_subject = validate_patient_code(subject_code)
        resp = self._client.issue_storage_data_key(
            worker_id=self._worker_id,
            identity_token=self._identity_token,
            storage_endpoint_name=storage_endpoint_name,
            object_key=validated_key,
            node_execution_id=self._node_execution_id,
            subject_ref=validated_subject,
        )
        return self._store_response_key(
            resp,
            storage_endpoint_name=storage_endpoint_name,
            object_key=validated_key,
            subject_code=validated_subject,
        )

    def release_key(
        self,
        *,
        data_key_id: str,
        storage_endpoint_name: str,
        object_key: str,
    ) -> bytes:
        """Release an existing G3 storage_object DEK under this active task lease."""
        self._assert_open()
        validated_key = validate_storage_object_key(object_key)
        try:
            resp = self._client.release_storage_data_key(
                worker_id=self._worker_id,
                identity_token=self._identity_token,
                data_key_id=data_key_id,
                storage_endpoint_name=storage_endpoint_name,
                object_key=validated_key,
                node_execution_id=self._node_execution_id,
            )
        except Exception as exc:
            msg = str(exc)
            if "DATA_KEY_DESTROYED" in msg or "410" in msg or "destroyed" in msg.lower():
                raise StorageKeyDestroyedError(
                    f"Storage data key {data_key_id} has been shredded/destroyed and cannot be released"
                ) from exc
            if "lease" in msg.lower() or "403" in msg or "42501" in msg:
                raise StorageKeyLeaseError(
                    f"Storage data key release refused outside active lease: {msg}"
                ) from exc
            raise
        _, key_bytes = self._store_response_key(
            resp,
            storage_endpoint_name=storage_endpoint_name,
            object_key=validated_key,
            subject_code=str(resp.get("subject_ref") or ""),
        )
        return key_bytes

    def _store_response_key(
        self,
        resp: Mapping[str, Any],
        *,
        storage_endpoint_name: str,
        object_key: str,
        subject_code: str,
    ) -> tuple[str, bytes]:
        dk_id = str(resp.get("data_key_id") or "").strip()
        b64 = str(resp.get("data_key_b64") or "").strip()
        if not dk_id or not b64:
            raise StorageKeyLeaseError("G3 key response missing data_key_id or data_key_b64")
        raw = base64.b64decode(b64)
        _validate_data_key(raw)
        expires = _parse_utc_timestamp(resp.get("lease_expires_at_utc"))
        if datetime.now(timezone.utc) >= expires:
            raise StorageKeyLeaseError(f"G3 data key {dk_id} lease has already expired ({expires.isoformat()})")
        held = _HeldDataKey(
            data_key_id=dk_id,
            key_buf=bytearray(raw),
            storage_endpoint_name=storage_endpoint_name,
            object_key=object_key,
            subject_code=subject_code,
            lease_expires_at_utc=expires,
            correlation_id=str(resp.get("correlation_id")) if resp.get("correlation_id") else None,
        )
        self._keys[dk_id] = held
        return dk_id, bytes(held.key_buf)

    def get_active_key(self, data_key_id: str, *, now: Optional[datetime] = None) -> bytes:
        """Return raw DEK bytes if session is open and task lease has not expired."""
        self._assert_open()
        held = self._keys.get(data_key_id)
        if held is None:
            raise StorageKeyLeaseError(f"Data key {data_key_id!r} is not held in this task lease")
        check_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if check_now >= held.lease_expires_at_utc:
            self._zero_key(held)
            del self._keys[data_key_id]
            raise StorageKeyLeaseError(
                f"Task lease expired for data key {data_key_id} at {held.lease_expires_at_utc.isoformat()}"
            )
        return bytes(held.key_buf)

    @staticmethod
    def _zero_key(held: _HeldDataKey) -> None:
        for idx in range(len(held.key_buf)):
            held.key_buf[idx] = 0

    def close(self) -> None:
        """Zero all in-memory DEK buffers and delete tracked scratch paths."""
        if self._closed:
            return
        self._closed = True
        for held in self._keys.values():
            self._zero_key(held)
        self._keys.clear()
        for path in reversed(self._scratch_paths):
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path, ignore_errors=True)
                elif path.exists() or path.is_symlink():
                    path.unlink(missing_ok=True)
            except OSError:
                pass
        self._scratch_paths.clear()


__all__ = [
    "ALGORITHM_NAME",
    "DEFAULT_CHUNK_SIZE",
    "DecryptedObjectResult",
    "EncryptedObjectHeader",
    "EncryptedObjectResult",
    "FORMAT_VERSION",
    "KEY_SIZE_BYTES",
    "LeaseBoundStorageKeySession",
    "MAGIC",
    "PlaintextWorkMountError",
    "StorageEncryptionError",
    "StorageEncryptionTamperError",
    "StorageKeyDestroyedError",
    "StorageKeyLeaseError",
    "assert_not_on_shared_work_mount",
    "decrypt_file_streaming",
    "encrypt_file_streaming",
    "is_encrypted_storage_object",
    "read_encrypted_header",
]
