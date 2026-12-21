"""Inspect SRA summaries, G3 BAM headers, and extra public E. coli ONT projects."""

from __future__ import annotations

import json
import struct
import urllib.request
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent
UA = {"User-Agent": "GoliathPhaseI/1.0"}


def get(url: str, nbytes: int | None = None) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=90) as resp:
        return resp.read() if nbytes is None else resp.read(nbytes)


def ena(acc: str) -> list[dict]:
    fields = (
        "run_accession,sample_accession,experiment_accession,study_accession,"
        "scientific_name,instrument_platform,instrument_model,library_strategy,"
        "library_source,base_count,read_count,fastq_ftp,submitted_ftp,"
        "submitted_format,bam_ftp,sample_alias,sample_title,description"
    )
    url = (
        "https://www.ebi.ac.uk/ena/portal/api/filereport?"
        f"accession={acc}&result=read_run&fields={fields}&format=json"
    )
    data = get(url)
    (OUT / f"{acc}_ena.json").write_bytes(data)
    return json.loads(data)


def bam_header_text(url: str, nbytes: int = 2_000_000) -> str:
    raw = get(url if url.startswith("http") else "https://" + url, nbytes=nbytes)
    # BAM is BGZF; decompress concatenated gzip members until header is complete.
    chunks: list[bytes] = []
    offset = 0
    while offset + 18 <= len(raw):
        if raw[offset : offset + 2] != b"\x1f\x8b":
            break
        # gzip member: parse roughly by decompressing from this offset
        try:
            dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
            piece = dec.decompress(raw[offset:])
            unused = dec.unused_data
            consumed = len(raw) - offset - len(unused)
            chunks.append(piece)
            offset += consumed if consumed > 0 else len(raw)
            if sum(len(c) for c in chunks) > 200_000:
                break
        except Exception:
            break
    blob = b"".join(chunks)
    if blob[:4] != b"BAM\x01":
        return f"NOT_BAM magic={blob[:8]!r} downloaded={len(raw)}"
    l_text = struct.unpack_from("<i", blob, 4)[0]
    text = blob[8 : 8 + l_text].decode("utf-8", "replace")
    return text


def main() -> None:
    summary = json.loads((OUT / "PRJNA1172918_sra_esummary.json").read_text(encoding="utf-8"))
    print("=== PRJNA1172918 E. coli SRA summaries ===")
    for uid in summary["result"]["uids"]:
        rec = summary["result"][uid]
        exp = rec.get("expxml", "")
        runs = rec.get("runs", "")
        if "Escherichia" in exp or "Ecoli" in exp or "E. coli" in exp or "Ecoli" in runs:
            print(uid, rec.get("createdate"), runs[:200])
            # print title-like bits
            for key in ("runs", "expxml"):
                val = rec.get(key, "")
                if "Ecoli" in val or "Escherichia" in val:
                    print(" ", key, val[:500].replace("\n", " "))

    print("\n=== extra projects ===")
    for acc in ("PRJNA1081610", "PRJNA559199", "PRJNA432505"):
        try:
            rows = ena(acc)
        except Exception as exc:
            print(acc, "ERR", exc)
            continue
        print(f"{acc} n={len(rows)}")
        for row in rows[:30]:
            print(
                " | ".join(
                    [
                        row.get("run_accession") or "",
                        row.get("scientific_name") or "",
                        row.get("instrument_platform") or "",
                        row.get("instrument_model") or "",
                        row.get("library_strategy") or "",
                        row.get("sample_alias") or "",
                        row.get("sample_title") or "",
                        (row.get("submitted_format") or ""),
                    ]
                )
            )

    print("\n=== G3 BAM header sample ERR10114898 ===")
    try:
        header = bam_header_text("https://ftp.sra.ebi.ac.uk/vol1/err/ERR101/098/ERR10114898.bam")
        print(header[:2500])
        print("HAS_MM", "MM:Z" in header or "Mm" in header)
    except Exception as exc:
        print("BAM header ERR", type(exc), exc)

    print("\n=== Nature WT BAM? check SRA run page via ENA SRR30993121 ===")
    try:
        rows = json.loads(
            get(
                "https://www.ebi.ac.uk/ena/portal/api/filereport?"
                "accession=SRR30993121&result=read_run&fields=run_accession,submitted_ftp,"
                "submitted_format,bam_ftp,fastq_ftp,sample_alias,instrument_model&format=json"
            )
        )
        print(json.dumps(rows, indent=2)[:2000])
    except Exception as exc:
        print("SRR30993121 ERR", exc)


if __name__ == "__main__":
    main()
