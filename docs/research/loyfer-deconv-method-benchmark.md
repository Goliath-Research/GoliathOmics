# Loyfer / UXM deconvolution method benchmark (v2 — real data)

Snapshot: [`packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json`](../../packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json).

Regenerate (downloads GEO data; not run in CI by default):

```bash
PYTHONPATH=packages/methyldeconv:packages/methylutils \
  python3 -m methyl_deconv.scripts.benchmark_deconv_methods \
  --cache-dir ~/.cache/goliath/loyfer_bench \
  --max-per-type 3 \
  --mixes-per-scenario 3 \
  --output-json packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json
```

## Methodology

| Regime | Reference | Ground truth | Methods |
|--------|-----------|--------------|---------|
| `loyfer_synthetic_mix` | Empirical UXM/CelFiE marker columns from **other** GSE186458 donors (LOSO); held-out donors combined as DNA-weighted **count mixtures** | Known mixture weights per scenario | `houseman_loso_beta`, `uxm_cpg_fallback`, `celfie_cpg_fallback` (production paths on CpG H5, not fragment PAT) |
| `salas_epic_mix` | Packaged IDOL + HiTIMED buffy tree | Salas et al. 2018 DNA-weight fractions for **all 12** mixes (A1–A6, B1–B6) | `houseman`, `hitimed` on raw `M/(M+U)` betas from `GSE110554_signals.txt.gz` |
| `salas_epic_purified` | Same IDOL basis | One-hot FACS labels from `gse110554_reference_manifest.json` | `houseman` sanity (max fraction ≥ 0.75) |

Scenarios: `blood_like` (immune bundle), `cfdna_like` (plasma-v1 bundle, `analyte=cfdna`), `tissue_like` (plasma bundle, tissue weights).

### Data licenses

- **GSE186458** (Loyfer Nature 2023): NCBI GEO terms; per-sample `hg38.beta` via HTTPS (`gse186458_sample_index.json`).
- **GSE110554** (Salas Genome Biology 2018): GEO terms; truths in `flowsorted_epic_mixture_truth_v1.json` (MIX_1–MIX_6 from vignette; MIX_7–MIX_12 method B placeholders until `colData$normalmix` export).

## Conclusions table (committed snapshot)

The snapshot JSON includes a `conclusions` array with guarded recommendations per sample type. **Always read `*_ci95_*` fields** before choosing a method in production.

| Sample type | Typical recommendation (this snapshot) | Evidence | Uncertainty |
|-------------|----------------------------------------|----------|-------------|
| Buffy EPIC (array) | Compare `houseman` vs `hitimed` via `summary_salas_epic_mix` pearson CIs | 12 Salas mixes + purified sanity | Raw signals vs minfi/noob in published IDOL rebuild |
| WGBS blood-like | `houseman_loso_beta` when pearson CI beats UXM/CelFiE | Synthetic Loyfer immune mixtures | UXM/CelFiE are CpG-fallback only here |
| WGBS cfDNA-like | Same; use plasma-v1 bundle rows | `cfdna_like` scenario | GEO cohort lacks some plasma atlas types |
| WGBS tissue-like | Same; plasma bundle tissue weights | `tissue_like` scenario | Not comparable to EPIC |

Default pipeline method remains **`houseman`**.

## Operator atlas hosting

See [`LOYFER_ATLAS_REFERENCE.md`](../../packages/methyldeconv/docs/LOYFER_ATLAS_REFERENCE.md).