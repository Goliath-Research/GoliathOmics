# Loyfer / UXM deconvolution method benchmark (v2 — real data)

Snapshot: [`packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json`](../../packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json).

Regenerate (downloads GEO data; not run in CI by default):

```bash
PYTHONPATH=packages/methyldeconv:packages/methylutils \
  python3 -m methyl_deconv.scripts.benchmark_deconv_methods \
  --cache-dir ~/.cache/goliath/loyfer_bench \
  --max-per-type 2 \
  --output-json packages/methyldeconv/methyl_deconv/data/benchmark_loyfer_v1.snapshot.json
```

## Methodology (addresses circularity)

| Regime | Reference | Ground truth | Methods |
|--------|-----------|--------------|---------|
| `loyfer_loso` (immune + plasma bundles) | Empirical UXM/CelFiE marker columns from **other** GSE186458 samples (LOSO); published bundle only seeds marker lists | Pure FACS sample → one-hot label | `houseman_loso_beta`, production `deconvolve_sample_uxm`, production `deconvolve_sample_celfie` (`celfie_include_unknown=false`) on full marker panels with real `hg38.beta` read into CpG H5 |
| `salas_epic_mix` | Packaged IDOL + HiTIMED buffy tree | Salas et al. 2018 DNA-weight proportions for artificial mixes A1–A6 ([GSE110554](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE110554); vignette Table) | `houseman`, `hitimed` on **observed** EPIC betas from `GSE110554_signals.txt.gz` |

No in-silico linear β mixture generator remains in the benchmark path.

### Data licenses

- **GSE186458** (Loyfer Nature 2023): NCBI GEO terms; per-sample `hg38.beta` via HTTPS (see `gse186458_sample_index.json`).
- **GSE110554** (Salas Genome Biology 2018): GEO terms; mixture truths transcribed from Bioconductor `FlowSorted.Blood.EPIC` vignette (method A mixes A1–A6).

### Bundles

- **Immune v1** — six blood types (`loyfer-wgbs-atlas-immune-v1`).
- **Plasma/cfDNA v1** — hematopoietic + liver, endothelium, lung, colon, pancreas (`loyfer-wgbs-atlas-plasma-v1`).

HiTIMED on EPIC mixtures uses the packaged **buffy_coat** immune hierarchy only (same six leaves as IDOL). Plasma/cfDNA hierarchical trees need operator tumor/plasma atlas inputs beyond IDOL — not exercised here.

## Snapshot metrics (committed run: `max_per_type=2`, immune + Salas A1–A6)

Read **`rmse_*` and `*_ci95_*`** fields in the JSON for uncertainty. Conclusions below are illustrative of this run only; widen `max_per_type` before production decisions.

**Interpretation guardrails (read the JSON CIs before drawing conclusions)**

1. Immune LOSO (`n=12` with `max_per_type=2`): `houseman_loso_beta` (NNLS on empirical LOSO β reference) tracks pure-sample labels with low RMSE in this run. **UXM/CelFiE production paths remain weak on the same holds** — likely CpG-fallback vs fragment UXM signal, sparse coverage at atlas loci, and CelFiE count sparsity on WGBS β; not a verdict against the methods on cfDNA read-level inputs.
2. Salas EPIC mixes (`n=6`, A1–A6 only): Houseman and HiTIMED RMSE are similar (~0.17–0.18); Pearson/Spearman near zero on this small panel — treat as **inconclusive** for “HiTIMED beats Houseman” until mapping all 12 mixes and method-B proportions is completed.
3. CelFiE harness fix: **`celfie_include_unknown=false`** for pure labels; regression in `test_celfie_benchmark_regression.py`.
4. Regimes are not cross-comparable (WGBS markers vs EPIC IDOL probes).

Default pipeline method remains **`houseman`**.

## Operator atlas hosting

See [`LOYFER_ATLAS_REFERENCE.md`](../../packages/methyldeconv/docs/LOYFER_ATLAS_REFERENCE.md). Upload built bundles (`immune-v1`, `plasma-v1`) via existing `scripts/sync_genomes_to_s3.sh`.