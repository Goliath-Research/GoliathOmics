# Loyfer / UXM deconvolution method benchmark (v2 — real data)

Snapshot: [`packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json`](../../packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json).

Regenerate (downloads GEO `hg38.beta` ~57 MiB per sample; not run in CI by default):

```bash
PYTHONPATH=packages/methyldeconv:packages/methylutils \
  python3 -m methyl_deconv.scripts.benchmark_deconv_methods \
  --cache-dir ~/.cache/goliath/loyfer_bench \
  --max-per-type 5 \
  --mixes-per-scenario 6 \
  --output-json packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json
```

**VM footprint (regenerate):** ~55 GEO betas × ~58 MB ≈ 3.2 GB disk; peak RAM ≈ 8 GB during UXM/CelFiE H5 builds; wall time ~60–120 min on a typical cloud agent (HTTPS download + 18 synthetic mixes × 3 methods).

`hg38.beta` uint8 pairs are **(methylated count, coverage)** per global hg38 CpG index (`cpg_index` / `startCpG`, not genomic `pos`).

Refresh Salas truths / noob betas (requires R + minfi + ExperimentHub `FlowSorted.Blood.EPIC` RDA, ~357 MB):

```bash
Rscript packages/methyldeconv/methyl_deconv/scripts/r/export_flowsorted_truth.R /path/FsBlood_EPIC.rda /tmp/flowsorted_normalmix.json
python3 -m methyl_deconv.scripts.export_flowsorted_epic_reference --rda /path/FsBlood_EPIC.rda
```

## Methodology

| Regime | Reference | Ground truth | Methods |
|--------|-----------|--------------|---------|
| `loyfer_synthetic_mix` | Empirical UXM/CelFiE marker columns from **other** GSE186458 donors (LOSO); held-out donors combined as DNA-weighted **count mixtures** | Known mixture weights per scenario | `houseman_loso_beta`, `uxm_cpg_fallback`, `celfie_cpg_fallback` (production paths on CpG H5, not fragment PAT) |
| `salas_epic_mix_raw` / `salas_epic_mix_noob` | Packaged IDOL + HiTIMED buffy tree | Salas et al. 2018 DNA-weight fractions for **all 12** mixes from `FlowSorted.Blood.EPIC` colData | `houseman`, `hitimed` on raw `M/(M+U)` vs **preprocessNoob** betas (`GSE110554_noob_betas_idol.tsv.gz`) |
| `salas_epic_purified_noob` | Same IDOL basis | One-hot FACS labels from `gse110554_reference_manifest.json` | `houseman` sanity (max fraction ≥ 0.75) |

Scenarios: `blood_like` (immune bundle), `cfdna_like` (plasma-v1 bundle, `analyte=cfdna`), `tissue_like` (plasma bundle, tissue weights).

### Data licenses

- **GSE186458** (Loyfer Nature 2023): NCBI GEO terms; per-sample `hg38.beta` via HTTPS (`gse186458_sample_index.json`; FTP fallback in code).
- **GSE110554** (Salas Genome Biology 2018): GEO terms; truths in `flowsorted_epic_mixture_truth_v1.json` (primary source recorded per mix; `tests/test_epic_truth_provenance.py` enforces non-empty `mixture_sources`).

## Conclusions table (committed snapshot)

The snapshot JSON includes a `conclusions` array with guarded recommendations per sample type. A method is recommended only when **Pearson CI lower bound &gt; 0** and it beats alternatives on the snapshot; otherwise the label is **`inconclusive`**. **Always read `*_ci95_*` fields** before choosing a method in production. EPIC comparisons in `conclusions` use **noob** summaries (`summary_salas_epic_mix_noob`).

**EPIC circularity note:** the packaged **IDOL** buffy reference was derived from the same Salas purified GSE110554 samples used in the purified sanity check, so this benchmark **favors flat Houseman on IDOL by construction**. HiTIMED’s advantages (deeper hierarchy, additional cell types, tumor contexts) are **not** exercised in this snapshot.

| Sample type | Typical recommendation (this snapshot) | Evidence | Uncertainty |
|-------------|----------------------------------------|----------|-------------|
| Buffy EPIC (array) | Compare `houseman` vs `hitimed` via `summary_salas_epic_mix_noob` pearson CIs | 12 Salas mixes + purified sanity | Raw vs noob in `summary_salas_epic_mix_raw` |
| WGBS blood-like | `houseman_loso_beta` when pearson CI beats UXM/CelFiE | Synthetic Loyfer immune mixtures | UXM/CelFiE are CpG-fallback only here |
| WGBS cfDNA-like | Same; use plasma-v1 bundle rows | `cfdna_like` scenario | GEO cohort lacks some plasma atlas types |
| WGBS tissue-like | Same; plasma bundle tissue weights | `tissue_like` scenario | Not comparable to EPIC |

Default pipeline method remains **`houseman`**.

## Operator atlas hosting

See [`LOYFER_ATLAS_REFERENCE.md`](../../packages/methyldeconv/docs/LOYFER_ATLAS_REFERENCE.md).