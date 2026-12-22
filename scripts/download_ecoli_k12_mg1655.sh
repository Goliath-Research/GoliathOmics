#!/usr/bin/env bash
# Provision Escherichia coli K-12 MG1655 (RefSeq GCF_000005845.2 / ASM584v2)
# FASTA, GTF, GFF3, GenBank, and default RM-motif table under /work/genomes.
#
# Layout for this and later microbial species/strains:
#   linear/<species-strain>/<assembly>/       polished FASTA
#   annotation/<species-strain>/<assembly>/   GFF3, GTF, GenBank
#
# Matches workflow_engine/domain/profiles/site_ecoli_k12_mg1655.example.json.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

GENOMES_ROOT="${GOLIATH_GENOMES_ROOT:-/work/genomes}"
LINEAR_DIR="${GENOMES_ROOT}/linear/ecoli-k12-mg1655/refseq-asm584v2"
ANNOT_DIR="${GENOMES_ROOT}/annotation/ecoli-k12-mg1655/refseq-asm584v2"

NCBI_BASE="https://ftp.ncbi.nlm.nih.gov/genomes/all/GCF/000/005/845/GCF_000005845.2_ASM584v2"
PREFIX="GCF_000005845.2_ASM584v2_genomic"
MOTIF_SRC="${REPO_ROOT}/docs/examples/samd/bacterial-nanopore-methylome/data/ecoli_k12_known_motifs.tsv"

usage() {
  cat <<'EOF'
Usage: scripts/download_ecoli_k12_mg1655.sh

Download E. coli K-12 MG1655 (ASM584v2) FASTA, GTF, GFF3, and GenBank from NCBI
RefSeq and stage the default known RM-motif TSV for
site_ecoli_k12_mg1655.example.json.

Later microbial species or strains use the same two roots:
  linear/<species-strain>/<assembly>/
  annotation/<species-strain>/<assembly>/

Environment:
  GOLIATH_GENOMES_ROOT   Target genomes root (default: /work/genomes)
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

log() { printf '[INFO] %s\n' "$*"; }

fetch_and_unpack() {
  local url="$1"
  local dest="$2"
  local tmp_gz="${dest}.gz"
  if [[ -f "${dest}" ]]; then
    log "Already present: ${dest}"
    return 0
  fi
  log "Downloading ${url}..."
  curl -fL --retry 5 --continue-at - -o "${tmp_gz}" "${url}"
  gzip -d -f "${tmp_gz}"
}

mkdir -p "${LINEAR_DIR}" "${ANNOT_DIR}"

FASTA="${LINEAR_DIR}/${PREFIX}.fna"
GTF="${ANNOT_DIR}/${PREFIX}.gtf"
GFF3="${ANNOT_DIR}/${PREFIX}.gff"
GENBANK="${ANNOT_DIR}/${PREFIX}.gbff"

fetch_and_unpack "${NCBI_BASE}/${PREFIX}.fna.gz" "${FASTA}"
fetch_and_unpack "${NCBI_BASE}/${PREFIX}.gtf.gz" "${GTF}"
fetch_and_unpack "${NCBI_BASE}/${PREFIX}.gff.gz" "${GFF3}"
fetch_and_unpack "${NCBI_BASE}/${PREFIX}.gbff.gz" "${GENBANK}"

if [[ ! -f "${FASTA}.fai" ]] && command -v samtools >/dev/null 2>&1; then
  log "Indexing ${FASTA} with samtools faidx..."
  samtools faidx "${FASTA}"
fi

if [[ -f "${MOTIF_SRC}" ]]; then
  cp -f "${MOTIF_SRC}" "${ANNOT_DIR}/ecoli_k12_known_motifs.tsv"
  log "Staged known motifs TSV: ${ANNOT_DIR}/ecoli_k12_known_motifs.tsv"
fi

log "Done. Point METHYL_SITE_CONFIG at:"
printf '  export METHYL_SITE_CONFIG=workflow_engine/domain/profiles/site_ecoli_k12_mg1655.example.json\n'
