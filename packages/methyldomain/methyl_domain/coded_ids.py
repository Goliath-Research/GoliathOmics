"""Coded subject/sample identifier and storage object-key validation (HIPAA O5 & O22).

Tier 2 (the Goliath-hosted platform, workers, results tier, and external storage)
holds only partner-assigned or vault-assigned random codes — never personal names,
MRNs, SSNs, phone numbers, email addresses, or dates.

All rejection errors report ONLY the closed rule code (``rule_hit``) and NEVER
echo the rejected raw input value into exception messages, logs, or audit rows.
"""

from __future__ import annotations

import os
import re
import secrets
from datetime import date
from enum import Enum
from typing import Optional

CROCKFORD_BASE32_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

# Canonical partner/vault random code format: PREFIX-BASE32 (e.g. PAT-7K9M2Q4R, TST-0000-0001).
STRICT_CODED_ID_RE = re.compile(r"^[A-Z]{2,6}-[A-Z0-9]{4,32}(?:-[A-Z0-9]{1,16})*$")
PREFIX_BASE32_RE = re.compile(
    r"^[A-Z]{2,6}-[0-9A-HJKMNP-TV-Z]{4,32}(?:-[0-9A-HJKMNP-TV-Z]{1,16})*$"
)
PUBLIC_ARCHIVE_ACCESSION_RE = re.compile(
    r"^(?:SRR|ERR|DRR|ERS|SRS|SAMN|SAMEA|SAMD|SAME|PRJEB|PRJNA|PRJDA|GSM|GSE|HG|NA)[0-9]+$"
)
PUBLIC_ARCHIVE_TOKEN_RE = re.compile(
    r"(?:^|[-_])(?:SRR|ERR|DRR|ERS|SRS|SAMN|SAMEA|SAMD|SAME|PRJEB|PRJNA|PRJDA|GSM|GSE|HG|NA)[0-9]+(?:[-_]|$)"
)
SAFE_CODE_CHARS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Storage object key format (Guardrail 9, O5, O8): <study code>/<UUID v4>.<kind>
STORAGE_OBJECT_KEY_RE = re.compile(
    r"^[A-Z0-9][A-Z0-9_-]{1,31}/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
    r"\.[a-z0-9][a-z0-9._-]{0,31}$"
)

# PHI / direct-identifier rejection patterns (O22).
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SSN_DASHED_RE = re.compile(r"(?:^|[^0-9])\d{3}-\d{2}-\d{4}(?:[^0-9]|$)")
_SSN_COMPACT_RE = re.compile(r"^\d{9}$")
_PHONE_RE = re.compile(
    r"^(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}$|^\+\d{10,15}$"
)
_DATE_ISO_RE = re.compile(
    r"(?:^|[^0-9])(19\d{2}|20\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])(?:[^0-9]|$)"
)
_DATE_US_RE = re.compile(
    r"(?:^|[^0-9])(0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])[-/.](19\d{2}|20\d{2})(?:[^0-9]|$)"
)
_DATE_DMY_RE = re.compile(
    r"(?:^|[^0-9])(0?[1-9]|[12]\d|3[01])[-/.](0?[1-9]|1[0-2])[-/.](19\d{2}|20\d{2})(?:[^0-9]|$)"
)
_DATE_COMPACT_RE = re.compile(r"^(19\d{2}|20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])$")
_MONTH_NAME_RE = re.compile(
    r"(?:^|[^A-Za-z])(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"[\s,./-]+\d{1,2}(?:[\s,./-]+\d{2,4})?(?:[^0-9]|$)",
    re.IGNORECASE,
)
_TITLE_NAME_RE = re.compile(r"^(?:mr|mrs|ms|miss|dr|prof)\.?\s+[A-Za-z]", re.IGNORECASE)
_COMMA_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z'\-]+,\s*[A-Za-z][A-Za-z'\-]")
_MULTI_WORD_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z][A-Za-z'\-.]+)+$")
_MRN_PREFIX_RE = re.compile(r"^mrn[-_:\s]*\d+$", re.IGNORECASE)
_LONG_DIGIT_RUN_RE = re.compile(r"\d{6,}")

VALID_PATTERN_KINDS = frozenset(
    {"prefix_base32", "prefix_alnum", "public_archive_accession", "institution_alnum"}
)
VALID_EXTERNAL_ID_PURPOSES = frozenset(
    {"public_archive_accession", "secondary_partner_code", "not_used"}
)


class IdentifierRejectionRule(str, Enum):
    """Closed rule codes recorded on rejection (never store raw rejected values)."""

    REJECT_EMPTY = "reject_empty"
    REJECT_INVALID_CHARS = "reject_invalid_chars"
    REJECT_PERSONAL_NAME = "reject_personal_name"
    REJECT_SSN = "reject_ssn"
    REJECT_PHONE = "reject_phone"
    REJECT_EMAIL = "reject_email"
    REJECT_DATE = "reject_date"
    REJECT_MRN_DIGIT_RUN = "reject_mrn_digit_run"
    REJECT_PATTERN_MISMATCH = "reject_pattern_mismatch"
    REJECT_EXTERNAL_ID_NOT_USED = "reject_external_id_not_used"
    REJECT_INVALID_OBJECT_KEY = "reject_invalid_object_key"


class CodedIdValidationError(ValueError):
    """Raised when an identifier or storage key violates coded-ID policy.

    The message contains only the closed ``rule_hit`` code, never the raw value.
    """

    def __init__(self, rule_hit: IdentifierRejectionRule) -> None:
        self.rule_hit = rule_hit.value
        super().__init__(f"coded_id_rejected:{rule_hit.value}")


def _is_valid_compact_date(value: str) -> bool:
    m = _DATE_COMPACT_RE.match(value)
    if not m:
        return False
    try:
        date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return False
    return True


def _strict_coded_ids_enabled() -> bool:
    return (
        os.environ.get("GOLIATH_STRICT_CODED_IDS", "").strip() == "1"
        or os.environ.get("GOLIATH_REAL_DATA_TARGET", "").strip() == "1"
    )


def generate_coded_id(prefix: str, length: int = 8) -> str:
    """Generate a cryptographically random ``PREFIX-<CROCKFORD_BASE32>`` code.

    Crockford Base32 includes decimal digits, so a draw can contain a six-digit
    run that ``check_identifier_code`` rejects as an MRN-like identifier. Retry
    until the generated code passes the same checks used for sample and patient
    codes.
    """
    clean_prefix = prefix.strip().upper()
    if not re.match(r"^[A-Z]{2,6}$", clean_prefix):
        raise ValueError("prefix must be 2-6 uppercase ASCII letters")
    if length < 4 or length > 32:
        raise ValueError("length must be between 4 and 32")
    for _ in range(64):
        body = "".join(secrets.choice(CROCKFORD_BASE32_ALPHABET) for _ in range(length))
        code = f"{clean_prefix}-{body}"
        if check_identifier_code(code) is None:
            return code
    raise RuntimeError("failed to generate a coded id that passes identifier checks")


def check_identifier_code(
    value: str,
    *,
    pattern_kind: Optional[str] = None,
    min_length: Optional[int] = None,
    max_length: Optional[int] = None,
    external_id_purpose: Optional[str] = None,
    is_external_id: bool = False,
    strict: bool = False,
) -> Optional[IdentifierRejectionRule]:
    """Return the first ``IdentifierRejectionRule`` violated by ``value``, or ``None`` if valid."""
    if not isinstance(value, str):
        return IdentifierRejectionRule.REJECT_EMPTY
    stripped = value.strip()
    if not stripped:
        return IdentifierRejectionRule.REJECT_EMPTY

    if is_external_id and external_id_purpose == "not_used":
        return IdentifierRejectionRule.REJECT_EXTERNAL_ID_NOT_USED

    if _EMAIL_RE.match(stripped):
        return IdentifierRejectionRule.REJECT_EMAIL

    if _SSN_DASHED_RE.search(stripped) or _SSN_COMPACT_RE.match(stripped):
        return IdentifierRejectionRule.REJECT_SSN

    if _PHONE_RE.match(stripped):
        return IdentifierRejectionRule.REJECT_PHONE

    if (
        _DATE_ISO_RE.search(stripped)
        or _DATE_US_RE.search(stripped)
        or _DATE_DMY_RE.search(stripped)
        or _is_valid_compact_date(stripped)
        or _MONTH_NAME_RE.search(stripped)
    ):
        return IdentifierRejectionRule.REJECT_DATE

    if (
        _TITLE_NAME_RE.match(stripped)
        or _COMMA_NAME_RE.match(stripped)
        or _MULTI_WORD_NAME_RE.match(stripped)
    ):
        return IdentifierRejectionRule.REJECT_PERSONAL_NAME

    if stripped != value or ".." in stripped or "/" in stripped or "\\" in stripped:
        return IdentifierRejectionRule.REJECT_INVALID_CHARS

    if not SAFE_CODE_CHARS_RE.match(stripped):
        return IdentifierRejectionRule.REJECT_INVALID_CHARS

    if _MRN_PREFIX_RE.match(stripped):
        return IdentifierRejectionRule.REJECT_MRN_DIGIT_RUN

    if stripped.isdigit() and len(stripped) >= 6:
        return IdentifierRejectionRule.REJECT_MRN_DIGIT_RUN

    if _LONG_DIGIT_RUN_RE.search(stripped) and not PUBLIC_ARCHIVE_TOKEN_RE.search(stripped):
        return IdentifierRejectionRule.REJECT_MRN_DIGIT_RUN

    if min_length is not None and len(stripped) < min_length:
        return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH
    if max_length is not None and len(stripped) > max_length:
        return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH

    if is_external_id and external_id_purpose == "public_archive_accession":
        if not PUBLIC_ARCHIVE_ACCESSION_RE.match(stripped):
            return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH

    if pattern_kind is not None:
        if pattern_kind == "prefix_base32" and not PREFIX_BASE32_RE.match(stripped):
            return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH
        elif pattern_kind == "prefix_alnum" and not STRICT_CODED_ID_RE.match(stripped):
            return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH
        elif pattern_kind == "public_archive_accession" and not PUBLIC_ARCHIVE_ACCESSION_RE.match(
            stripped
        ):
            return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH
        elif pattern_kind == "institution_alnum" and (
            len(stripped) < 4 or not SAFE_CODE_CHARS_RE.match(stripped)
        ):
            return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH
        elif pattern_kind not in VALID_PATTERN_KINDS:
            return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH

    if strict and not STRICT_CODED_ID_RE.match(stripped):
        return IdentifierRejectionRule.REJECT_PATTERN_MISMATCH

    return None


def validate_patient_code(
    value: str,
    *,
    pattern_kind: Optional[str] = None,
    min_length: Optional[int] = None,
    max_length: Optional[int] = None,
    strict: Optional[bool] = None,
) -> str:
    """Validate an institution-assigned Patient Code (O21/O22). Returns the code or raises."""
    use_strict = _strict_coded_ids_enabled() if strict is None else strict
    rule = check_identifier_code(
        value,
        pattern_kind=pattern_kind,
        min_length=min_length,
        max_length=max_length,
        strict=use_strict,
    )
    if rule is not None:
        raise CodedIdValidationError(rule)
    return value


def validate_external_id(
    value: Optional[str],
    *,
    purpose: Optional[str] = None,
    strict: bool = False,
) -> Optional[str]:
    """Validate an optional ``Patients.ExternalID`` value (O22)."""
    if value is None or value == "":
        return None
    rule = check_identifier_code(
        value,
        external_id_purpose=purpose,
        is_external_id=True,
        strict=strict,
    )
    if rule is not None:
        raise CodedIdValidationError(rule)
    return value


def validate_public_individual_id(value: Optional[str]) -> Optional[str]:
    """Validate an optional non-restricted public archive individual ID (e.g. ``HG00621``)."""
    if value is None or value == "":
        return None
    rule = check_identifier_code(
        value,
        pattern_kind="public_archive_accession",
        strict=False,
    )
    if rule is not None:
        raise CodedIdValidationError(rule)
    return value


def validate_sample_code(value: str, *, strict: Optional[bool] = None) -> str:
    """Validate a workflow ``sampleId`` code (O5). Returns the code or raises."""
    use_strict = _strict_coded_ids_enabled() if strict is None else strict
    rule = check_identifier_code(value, strict=use_strict)
    if rule is not None:
        raise CodedIdValidationError(rule)
    return value


def is_valid_storage_object_key(key: str) -> bool:
    """True when ``key`` conforms to ``<study code>/<UUID v4>.<kind>`` (Guardrail 9, O5)."""
    if not isinstance(key, str):
        return False
    return bool(STORAGE_OBJECT_KEY_RE.match(key))


def validate_storage_object_key(key: str) -> str:
    """Refuse any storage object key that does not match ``<study code>/<UUID v4>.<kind>``."""
    if not is_valid_storage_object_key(key):
        raise CodedIdValidationError(IdentifierRejectionRule.REJECT_INVALID_OBJECT_KEY)
    return key
