#!/usr/bin/env python3
"""Create a GFF3 sidecar from an NCBI GenBank flat file.

Used when a public assembly publishes FASTA + GenBank but no GFF3/GTF.
Idempotent: skips work when the destination already exists and is newer than
the source, unless --force is set.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

FEATURE_START = re.compile(r"^     (\S+)\s+(.+)$")
QUALIFIER = re.compile(r'^                     /([^=]+)(?:="?(.*?)"?)?$')
LOCATION_SPAN = re.compile(r"(?:complement\()?<?(\d+)\.\.>?(\d+)\)?")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gbff", type=Path)
    parser.add_argument("gff3", type=Path)
    parser.add_argument("--force", action="store_true")
    return parser.parse_args()


def gff_escape(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace(";", "%3B")
        .replace("=", "%3D")
        .replace(",", "%2C")
        .replace("\t", "%09")
    )


def parse_location(raw: str) -> tuple[int, int, str] | None:
    text = raw.strip()
    strand = "-" if text.startswith("complement(") else "+"
    spans = LOCATION_SPAN.findall(text)
    if not spans:
        return None
    starts = [int(start) for start, _end in spans]
    ends = [int(end) for _start, end in spans]
    return min(starts), max(ends), strand


def convert(gbff_path: Path, gff_path: Path) -> int:
    seqid = gbff_path.stem
    feature_type = ""
    location = ""
    quals: dict[str, str] = {}
    rows: list[str] = []
    feature_index = 0

    def flush() -> None:
        nonlocal feature_index, feature_type, location, quals
        if not feature_type or feature_type in {"source", "ORIGIN"}:
            feature_type = ""
            location = ""
            quals = {}
            return
        parsed = parse_location(location)
        if parsed is None:
            feature_type = ""
            location = ""
            quals = {}
            return
        start, end, strand = parsed
        feature_index += 1
        feature_id = quals.get("locus_tag") or quals.get("gene") or f"{feature_type}{feature_index}"
        attrs = [f"ID={gff_escape(feature_id)}"]
        for key in ("locus_tag", "gene", "product", "protein_id"):
            if key in quals and quals[key]:
                attrs.append(f"{key}={gff_escape(quals[key])}")
        rows.append(
            "\t".join(
                [
                    seqid,
                    "GenBank",
                    feature_type,
                    str(start),
                    str(end),
                    ".",
                    strand,
                    "0" if feature_type == "CDS" else ".",
                    ";".join(attrs),
                ]
            )
        )
        feature_type = ""
        location = ""
        quals = {}

    in_features = False
    for raw_line in gbff_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw_line.startswith("LOCUS"):
            parts = raw_line.split()
            if len(parts) >= 2:
                seqid = parts[1]
            continue
        if raw_line.startswith("FEATURES"):
            in_features = True
            continue
        if raw_line.startswith("ORIGIN") or raw_line.startswith("//"):
            flush()
            in_features = False
            continue
        if not in_features:
            continue
        feature_match = FEATURE_START.match(raw_line)
        if feature_match:
            flush()
            feature_type = feature_match.group(1)
            location = feature_match.group(2).strip()
            continue
        if feature_type and raw_line.startswith("                     ") and not raw_line.startswith(
            "                     /"
        ):
            location += raw_line.strip()
            continue
        qual_match = QUALIFIER.match(raw_line)
        if qual_match and feature_type:
            key = qual_match.group(1)
            value = (qual_match.group(2) or "").rstrip('"')
            quals[key] = value
            continue
        if feature_type and raw_line.startswith("                     ") and quals:
            last_key = next(reversed(quals))
            quals[last_key] = (quals[last_key] + " " + raw_line.strip().rstrip('"')).strip()
    flush()

    gff_path.parent.mkdir(parents=True, exist_ok=True)
    gff_path.write_text("##gff-version 3\n" + "\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
    return len(rows)


def main() -> int:
    args = parse_args()
    if (
        not args.force
        and args.gff3.is_file()
        and args.gff3.stat().st_mtime >= args.gbff.stat().st_mtime
        and args.gff3.stat().st_size > 0
    ):
        print(f"[INFO] Already present: {args.gff3}")
        return 0
    count = convert(args.gbff, args.gff3)
    print(f"[INFO] Wrote {count} features to {args.gff3}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
