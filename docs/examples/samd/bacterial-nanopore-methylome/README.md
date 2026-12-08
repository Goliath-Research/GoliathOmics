# Bacterial Nanopore Methylome Example Pack (`m6A` / `m4C` / `5mC`)

Example pack for the `bacterial_isolate` (alias `microbial_gdna`) analyte and `bacterial_ont_linear_motif` procedure under the MIT-licensed `GoliathAlign` (Mojo `DeviceContext`: NVIDIA / AMD / CPU) + `GoliathExtractor --mod-bam` (`htslib`) stack.

## Files

| File | Role |
| --- | --- |
| `project_Control_vs_Treatment_ecoli.json` | Default *E. coli* K-12 MG1655 manifest (`NC_000913.3`, `contexts: ["m6A", "m4C", "5mC"]`, `primary_analyte: "bacterial_isolate"`). |
| `context_ecoli_nanopore.json` | Default overlay: `bacterial_ont_linear_motif`, prokaryotic promoter window `-250..+50 bp`, STRING taxon `511145`. |
| `context_custom_species_override.example.json` | Operator template to swap in another bacterial FASTA, GFF3/GTF, known RM-motif TSV, or STRING taxon ID. |
| `data/ecoli_k12_known_motifs.tsv` | Default known RM motifs (`GATC` m6A Dam, `CCWGG` 5mC Dcm, `AACNNNNNNGTGC` / `GCACNNNNNNGTT` m6A EcoKI). |
| `data/control.csv`, `data/treatment.csv` | Synthetic isolate IDs (`TST-0000-0001`..`TST-0000-0008`). |

## Provision the default *E. coli* K-12 MG1655 reference

```bash
scripts/download_ecoli_k12_mg1655.sh
export METHYL_SITE_CONFIG=workflow_engine/domain/profiles/site_ecoli_k12_mg1655.example.json
```

## Comparing against another strain or species

To run another bacterial organism or compare divergent strains:

1. Point `chromosomes` in `project_*.json` at the organism's chromosome and plasmid contig names (matching your FASTA headers).
2. Override `goliath_longread_align.reference_fasta`, `mapper.gff3`/`gtf`, `goliath_motif_profile.known_motifs_tsv`, and `enricher.organism` / `enricher.string_species` via a site JSON or `context_custom_species_override.example.json`.
3. Cross-species comparisons join sample `motifs.h5` profiles on canonical motif sequence and modification type (`bacterial_motif.compare_by: "motif_sequence"`).
