"""
Build SP-equivalent region BED from GTF for BedtoolsMapper.
Produces gene body, promoter, terminator, exon, intron regions with weights.
"""

import logging
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote

logger = logging.getLogger(__name__)

# BED is 0-based half-open; GTF/GFF3 is 1-based closed. So 1-based [a,b] -> BED (a-1, b)
def _gtf_to_bed_start_end(gtf_start: int, gtf_end: int) -> Tuple[int, int]:
    return (gtf_start - 1, gtf_end)


def _parse_gtf_attrs(attr_str: str) -> Dict[str, str]:
    out = {}
    for part in attr_str.split(";"):
        part = part.strip()
        if not part:
            continue
        if " " in part:
            k, v = part.split(" ", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def _parse_gff3_attrs(attr_str: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in attr_str.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        out[k.strip()] = unquote(v.strip().strip('"'))
    return out


def _parse_annotation_attrs(attr_str: str) -> Dict[str, str]:
    """Parse either GFF3 (`key=value;`) or GTF (`key \"value\";`) attribute strings."""
    stripped = attr_str.strip()
    first = stripped.split(";", 1)[0].strip()
    if "=" in first and ' "' not in first:
        parsed = _parse_gff3_attrs(attr_str)
    else:
        parsed = _parse_gtf_attrs(attr_str)
    if "gene_id" not in parsed:
        gene_id = (
            parsed.get("locus_tag")
            or parsed.get("ID")
            or parsed.get("gene")
            or parsed.get("Name")
            or ""
        )
        if gene_id:
            parsed["gene_id"] = gene_id
    if "gene_name" not in parsed:
        gene_name = (
            parsed.get("gene")
            or parsed.get("Name")
            or parsed.get("locus_tag")
            or parsed.get("gene_id")
            or ""
        )
        if gene_name:
            parsed["gene_name"] = gene_name
    return parsed


def _emit_wrapped_segments(
    chrom: str,
    start: int,
    end: int,
    name: str,
    score: float,
    strand: str,
    *,
    circular_set: set[str],
    contig_lengths: Dict[str, int],
) -> List[Tuple[str, int, int, str, float, str]]:
    """Clip or wrap 0-based half-open intervals, handling circular prokaryotic contigs."""
    contig_len = contig_lengths.get(chrom) if chrom in circular_set else None
    if contig_len is None or contig_len <= 0:
        clipped_start = max(0, start)
        if end <= clipped_start:
            return []
        return [(chrom, clipped_start, end, name, score, strand)]

    out: List[Tuple[str, int, int, str, float, str]] = []
    if end - start >= contig_len:
        return [(chrom, 0, contig_len, name, score, strand)]
    if start < 0:
        wrap_start = max(0, contig_len + start)
        if contig_len > wrap_start:
            out.append((chrom, wrap_start, contig_len, name, score, strand))
        if end > 0:
            out.append((chrom, 0, min(end, contig_len), name, score, strand))
        return out
    if end > contig_len:
        if contig_len > start:
            out.append((chrom, start, contig_len, name, score, strand))
        wrap_end = min(contig_len, end - contig_len)
        if wrap_end > 0:
            out.append((chrom, 0, wrap_end, name, score, strand))
        return out
    if end > start:
        out.append((chrom, start, end, name, score, strand))
    return out


def build_sp_regions_bed(
    gtf_path: Path,
    output_bed: Path,
    upstream_size: int = 5000,
    downstream_size: int = 2000,
    min_intron_size: int = 0,
    w_promoter: float = 2.0,
    w_terminator: float = 0.5,
    w_gene_body: float = 1.0,
    w_exon: float = 1.5,
    w_intron: float = 0.7,
    promoter_downstream: int = 0,
    contig_lengths: Optional[Dict[str, int]] = None,
    circular_contigs: Optional[Iterable[str]] = None,
) -> Path:
    """
    Build a BED file of weighted regions (gene body, promoter, terminator, exon, intron)
    from a GTF/GFF3 file. BED columns: chrom, start, end, name (gene_id|gene_name|feature_type), score, strand.

    For prokaryotic GFF3/GTF files that lack ``gene`` rows, falls back to ``CDS`` rows.
    Supports optional downstream TSS extension (``promoter_downstream``) and circular
    contig boundary wrap-around when ``circular_contigs`` and ``contig_lengths`` are supplied.
    """
    genes: List[Dict] = []  # seqname, start, end, strand, gene_id, gene_name
    cds_fallback: List[Dict] = []
    exons: List[Dict] = []   # seqname, start, end, strand, gene_id, transcript_id
    circular_set = {str(c) for c in (circular_contigs or ())}
    len_map = {str(k): int(v) for k, v in (contig_lengths or {}).items() if int(v) > 0}

    with open(gtf_path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            parts = line.strip().split("\t")
            if len(parts) < 9:
                continue
            seqname, source, feature, start_s, end_s, score, strand, frame, attrs = parts[:9]
            start = int(start_s)
            end = int(end_s)
            a = _parse_annotation_attrs(attrs)
            gene_id = a.get("gene_id") or a.get("gene_name") or ""
            gene_name = a.get("gene_name") or gene_id
            if not gene_id:
                continue

            row = {
                "seqname": seqname,
                "start": start,
                "end": end,
                "strand": strand if strand in ("+", "-") else "+",
                "gene_id": gene_id,
                "gene_name": gene_name,
            }
            if feature == "gene":
                genes.append(row)
            elif feature == "CDS":
                cds_fallback.append(row)
            elif feature == "exon":
                exons.append({**row, "transcript_id": a.get("transcript_id") or a.get("Parent") or ""})

    if not genes and cds_fallback:
        genes = cds_fallback

    # Sort genes by position for promoter/terminator clipping (simplified: no clipping for now)
    rows: List[Tuple[str, int, int, str, float, str]] = []  # chrom, start, end, name, score, strand

    for g in genes:
        chrom = g["seqname"]
        s, e = g["start"], g["end"]
        strand = g["strand"]
        gid, gname = g["gene_id"], g["gene_name"]
        # Gene body
        bstart, bend = _gtf_to_bed_start_end(s, e)
        rows.append((chrom, bstart, bend, f"{gid}|{gname}|gene_body", w_gene_body, strand))
        # Promoter: upstream (and optional downstream) of TSS. BED 0-based half-open.
        if strand == "+":
            p_start = s - upstream_size - 1
            p_end = s + max(0, int(promoter_downstream))
        else:
            p_start = e - max(0, int(promoter_downstream))
            p_end = e + upstream_size
        rows.extend(
            _emit_wrapped_segments(
                chrom,
                p_start,
                p_end,
                f"{gid}|{gname}|promoter",
                w_promoter,
                strand,
                circular_set=circular_set,
                contig_lengths=len_map,
            )
        )
        # Terminator: downstream of TES.
        if strand == "+":
            t_start = e
            t_end = e + downstream_size
        else:
            t_start = s - downstream_size - 1
            t_end = s
        rows.extend(
            _emit_wrapped_segments(
                chrom,
                t_start,
                t_end,
                f"{gid}|{gname}|terminator",
                w_terminator,
                strand,
                circular_set=circular_set,
                contig_lengths=len_map,
            )
        )

    # Exons and introns (per transcript)
    by_tx: Dict[str, List[Dict]] = {}
    for ex in exons:
        tx = ex["transcript_id"] or ex["gene_id"]
        by_tx.setdefault(tx, []).append(ex)
    for tx, ex_list in by_tx.items():
        ex_list.sort(key=lambda x: (x["start"], x["end"]))
        gid = ex_list[0]["gene_id"]
        gname = ex_list[0]["gene_name"]
        chrom = ex_list[0]["seqname"]
        strand = ex_list[0]["strand"]
        for ex in ex_list:
            bstart, bend = _gtf_to_bed_start_end(ex["start"], ex["end"])
            rows.append((chrom, bstart, bend, f"{gid}|{gname}|exon", w_exon, strand))
        for i in range(len(ex_list) - 1):
            intron_start = ex_list[i]["end"] + 1
            intron_end = ex_list[i + 1]["start"] - 1
            if intron_end - intron_start + 1 >= min_intron_size:
                rows.append((chrom, intron_start, intron_end, f"{gid}|{gname}|intron", w_intron, strand))

    output_bed.parent.mkdir(parents=True, exist_ok=True)
    with open(output_bed, "w") as out:
        for chrom, bstart, bend, name, score, strand in sorted(rows, key=lambda r: (r[0], r[1], r[2])):
            out.write(f"{chrom}\t{bstart}\t{bend}\t{name}\t{score}\t{strand}\n")

    logger.info(f"Wrote {len(rows)} SP-equivalent regions to {output_bed}")
    return output_bed


def build_gene_bodies_bed(gtf_path: Path, output_bed: Path) -> Path:
    """
    Write a 6-column BED of GTF/GFF3 gene features (or CDS fallback) (chrom, start, end, name, score, strand).
    Name column is \"gene_id|gene_name\" for downstream closest / overlap.
    """
    rows: List[Tuple[str, int, int, str, int, str]] = []
    cds_rows: List[Tuple[str, int, int, str, int, str]] = []
    with open(gtf_path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            parts = line.strip().split("\t")
            if len(parts) < 9:
                continue
            seqname, _source, feature, start_s, end_s, _score, strand, _frame, attrs = parts[:9]
            if feature not in ("gene", "CDS"):
                continue
            start = int(start_s)
            end = int(end_s)
            a = _parse_annotation_attrs(attrs)
            gene_id = a.get("gene_id") or a.get("gene_name") or ""
            gene_name = a.get("gene_name") or gene_id
            if not gene_id:
                continue
            bstart, bend = _gtf_to_bed_start_end(start, end)
            st = strand if strand in ("+", "-") else "+"
            name = f"{gene_id}|{gene_name}"
            target = rows if feature == "gene" else cds_rows
            target.append((seqname, bstart, bend, name, 0, st))
    final_rows = rows if rows else cds_rows
    output_bed.parent.mkdir(parents=True, exist_ok=True)
    with open(output_bed, "w", encoding="utf-8") as out:
        for chrom, bstart, bend, name, score, st in sorted(final_rows, key=lambda r: (r[0], r[1], r[2])):
            out.write(f"{chrom}\t{bstart}\t{bend}\t{name}\t{score}\t{st}\n")
    logger.info(f"Wrote {len(final_rows)} gene bodies to {output_bed}")
    return output_bed


def parse_region_name(bed_name: str) -> Tuple[str, str, str]:
    """Parse BED 4th column into gene_id, gene_name, feature_type."""
    parts = bed_name.split("|", 2)
    gene_id = parts[0] if len(parts) > 0 else ""
    gene_name = parts[1] if len(parts) > 1 else gene_id
    feature_type = parts[2] if len(parts) > 2 else "gene_body"
    return gene_id, gene_name, feature_type
