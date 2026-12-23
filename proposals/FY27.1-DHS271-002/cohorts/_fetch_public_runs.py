"""Fetch public ENA/NCBI metadata for the Phase I E. coli cohorts."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent
UA = {"User-Agent": "GoliathPhaseI/1.0"}

FIELDS = (
    "run_accession,sample_accession,experiment_accession,study_accession,"
    "scientific_name,instrument_platform,instrument_model,library_strategy,"
    "library_source,library_selection,library_layout,base_count,read_count,"
    "fastq_ftp,submitted_ftp,submitted_format,bam_ftp,sample_alias,sample_title,"
    "description,first_public"
)


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=90) as resp:
        return resp.read()


def ena_report(accession: str) -> list[dict]:
    url = (
        "https://www.ebi.ac.uk/ena/portal/api/filereport?"
        f"accession={accession}&result=read_run&fields={FIELDS}&format=json"
    )
    data = get(url)
    (OUT / f"{accession}_ena.json").write_bytes(data)
    return json.loads(data)


def main() -> None:
    for acc in ("PRJNA1172918", "PRJEB55588", "PRJEB57097"):
        rows = ena_report(acc)
        print(f"=== {acc} n={len(rows)} ===")
        for row in rows:
            sci = row.get("scientific_name") or ""
            if acc == "PRJNA1172918" and "Escherichia" not in sci:
                continue
            print(
                " | ".join(
                    [
                        row.get("run_accession") or "",
                        row.get("sample_alias") or "",
                        row.get("library_strategy") or "",
                        row.get("instrument_model") or "",
                        row.get("submitted_format") or "",
                        (row.get("submitted_ftp") or "")[:120],
                        (row.get("bam_ftp") or "")[:80],
                        row.get("sample_title") or "",
                    ]
                )
            )

    sdrf = get("https://www.ebi.ac.uk/biostudies/files/E-MTAB-12128/E-MTAB-12128.sdrf.txt")
    (OUT / "E-MTAB-12128.sdrf.txt").write_bytes(sdrf)
    print("=== SDRF ===")
    print(sdrf.decode("utf-8", "replace"))

    # NCBI SRA summaries for the Nature BioProject
    esearch = json.loads(
        get(
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
            "?db=sra&term=PRJNA1172918&retmax=50&retmode=json"
        )
    )
    ids = ",".join(esearch["esearchresult"]["idlist"])
    summary = get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
        f"?db=sra&id={ids}&retmode=json"
    )
    (OUT / "PRJNA1172918_sra_esummary.json").write_bytes(summary)
    print("wrote PRJNA1172918_sra_esummary.json")


if __name__ == "__main__":
    main()
