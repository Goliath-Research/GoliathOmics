# Loyfer / UXM deconvolution method benchmark (v1 snapshot)

Companion to [`packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json`](../../packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json). Regenerate with:

```bash
PYTHONPATH=packages/methyldeconv:packages/methylutils \
  python3 -m methyl_deconv.scripts.benchmark_deconv_methods \
  --output-json packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json
```

Atlas resolution follows [`LOYFER_ATLAS_REFERENCE.md`](../../packages/methyldeconv/docs/LOYFER_ATLAS_REFERENCE.md): provisioned `/work/genomes/deconv/loyfer/immune-v1/` when present, else checksum-verified rebuild from public UXM supplemental TSVs.

## Design

| Regime | Reference | Methods | Notes |
|--------|-----------|---------|--------|
| `loyfer_wgbs` | Prebuilt immune Loyfer bundle (6 types, 1958 U/M markers) | `houseman_loyfer_matched`, `uxm`, `celfie` | In-silico β or count mixtures; scenarios `blood_like`, `cfdna_like`, `tissue_like`; coverage 10 / 40 / 120; optional `max_markers` subsample |
| `loyfer_wgbs_locto` | Same | LOCTO hold-one-type | Proxy for external-sample cross-validation without per-sample GEO downloads |
| `idol_epic` | Packaged Houseman IDOL + HiTIMED buffy tree | `houseman`, `hitimed` | Same synthetic β vector for both |

Default pipeline method remains **`houseman`**. This study compares optional references; it does not change production defaults.

## Snapshot highlights (4 replicates, `max_markers=120`)

Pooled means over the `loyfer_wgbs` regime (see JSON for per-scenario breakdown):

| Method | RMSE | Pearson | Spearman |
|--------|------|---------|----------|
| `houseman_loyfer_matched` (NNLS on CelFiE β matrix) | 0.004 | 0.95 | 0.93 |
| `uxm` (NNLS on U-marker matrix in benchmark harness) | 0.030 | ~0* | ~0* |
| `celfie` (EM on counts) | 0.135 | −0.16 | −0.19 |

\* With `max_markers=120`, the harness’s UXM track can collapse to nearly uniform estimates on small random panels (Pearson undefined / ~0). For production UXM, use the full basis via `deconvolve_sample_uxm` and the provisioned atlas—not this subsampled NNLS shortcut. Re-run with `max_markers` unset or equal to the full panel for a fair UXM comparison.

`idol_epic` regime (same synthetic mixture, buffy hierarchy):

| Method | RMSE | Pearson | Spearman |
|--------|------|---------|----------|
| `houseman` | 0.001 | 1.00 | 1.00 |
| `hitimed` | 0.046 | 0.96 | 0.96 |

HiTIMED’s higher RMSE here reflects hierarchical pooling vs flat NNLS on the same IDOL β vector—not necessarily worse biology on real plasma where tree structure matters.

## Interpretation

1. **Reference asymmetry:** Loyfer WGBS immune markers vs EPIC/IDOL buffy panels measure different biology. Do not compare absolute fractions across regimes.
2. **Loyfer panel:** Houseman-style NNLS on the CelFiE β matrix (`houseman_loyfer_matched`) is the strongest in this synthetic immune benchmark when the β panel is shared. CelFiE EM underperformed on these simulated count draws; tune count noise and EM restarts before drawing production conclusions.
3. **HiTIMED vs Houseman on IDOL:** Flat Houseman wins RMSE on perfect linear mixtures; HiTIMED remains the right tool for hierarchical cfDNA/tissue profiles when the tree encodes analyte-specific structure.
4. **Operator atlas hosting:** Upload the verified bundle to `deconv/loyfer/immune-v1/` on the genomes bucket so workers skip rebuild (see LOYFER atlas reference doc). **Upload is operator-only** (credentials via existing `scripts/sync_genomes_to_s3.sh`).