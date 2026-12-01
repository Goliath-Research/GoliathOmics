# MethylDeconv {#sec-methyldeconv}
## Role

`methyldeconv` estimates the cell-type composition $\Omega$ of each sample from its methylation profile and writes those fractions as model covariates. It runs as the `pipeline.cell_deconvolution` action after the freeze mapper stage (see [§ two workflows](12-two-workflows.md#sec-two-workflows)) and feeds the ECDF second-stage stacker described in the [end-to-end workflow](../../architecture/end-to-end-workflow.md).

The action exposes a `method` switch (`actionConfig.cell_deconvolution.method`) with four estimators that share one output contract:

- **`houseman`** (default) — a single flat constrained projection against a reference blood basis.
- **`hitimed`** — an analyte-driven hierarchical tree that reuses the same per-node projection.
- **`uxm`** — UXM-style U/M marker proportions against a Loyfer-2023–style WGBS atlas (`tissue` or `cfdna`).
- **`celfie`** — CelFiE-style regional read-count EM for `cfdna` (optional unknown component).

Relevant code:

- `packages/methyldeconv/methyl_deconv/core/houseman.py` — flat projection and marker extraction
- `packages/methyldeconv/methyl_deconv/core/hitimed.py` — hierarchical solver
- `packages/methyldeconv/methyl_deconv/core/uxm.py` — UXM U/M marker projection
- `packages/methyldeconv/methyl_deconv/core/celfie.py` — CelFiE EM on methylated/total counts
- `packages/methyldeconv/methyl_deconv/core/marker_observation.py` — CpG H5 + `{chrom}-{ctx}.patterns.h5` observation
- `packages/methyldeconv/methyl_deconv/config.py` — `CellDeconvStepConfig` / `CellDeconvRuntimeParams`
- `packages/methyldeconv/methyl_deconv/core/runner.py` — method dispatch and CSV/manifest emission

## Flat Houseman Projection

For a sample with observed methylation vector $y \in [0,1]^{n}$ at the reference marker loci and a reference basis matrix $M \in [0,1]^{n \times K}$ (markers $\times$ $K$ cell types), the fractions solve a constrained least-squares (constrained projection) problem:

<div id="eq-houseman-qp" markdown="1">

$$
\hat\Omega = \arg\min_{\Omega} \; \lVert y - M\Omega \rVert_2^2
\quad\text{s.t.}\quad \Omega_k \ge 0, \;\; \sum_{k=1}^{K}\Omega_k = 1 .
$$

</div>

This is the classical reference-based deconvolution of Houseman et al. The implementation (`houseman_qp`) solves [Eq. houseman-qp](#eq-houseman-qp) with SciPy SLSQP on the host (the number of cell types $K$ is small), optionally touching a CuPy device for large marker panels. The default reference is the wheel-packaged `flowsorted_blood_epic_idol_v1.json` IDOL basis with $K = 6$ immune types (`CD8T, CD4T, NK, Bcell, Mono, Neu`).

`extract_marker_vector` builds $y$ and a coverage mask by reading each sample's per-chromosome `*.h5` files at the basis coordinates, keeping only markers with coverage $\ge$ `marker_min_coverage`. When the observed fraction of markers falls below `min_marker_fraction`, the row is emitted as `NaN` with `qp_status = insufficient_markers` rather than a fabricated estimate.

## HiTIMED Hierarchical Deconvolution

HiTIMED replaces the single projection with a **tree of small projections**. Each internal node splits a parent compartment into its ordered children using a node-specific marker basis, and each split is solved by the same [Eq. houseman-qp](#eq-houseman-qp). Child masses are multiplied down each path so the collected leaf proportions again sum to 1.

Let a node $v$ have children $c_1,\dots,c_{m}$ and node basis $M_v$. Solving [Eq. houseman-qp](#eq-houseman-qp) at $v$ against the observed markers yields split weights $\omega^{(v)}$. For a leaf $\ell$ reached by path $v_0 \to v_1 \to \cdots \to \ell$, its proportion is the product of split weights along the path,

<div id="eq-hitimed-path" markdown="1">

$$
\Omega_\ell = \prod_{t} \omega^{(v_t)}_{c_{t+1}},
$$

</div>

renormalized across leaves. This is not new mathematics: the estimator is a composition of constrained projections, each identical in form to flat Houseman.

**Node fallback.** If a node cannot be solved (fewer observed markers than children, or observed fraction below `min_marker_fraction`), its parent mass is split evenly across that node's children and the row is flagged `qp_status = partial`. If the *root* itself cannot be solved, the row is `NaN` with `qp_status = insufficient_markers`.

## Analyte-Driven Trees

Which tree root is used is selected by the sample **analyte**, resolved from the `analyte` config field (defaulting to the study `regulatory.primary_analyte`) through the basis `analyte_trees` map. All three covered analytes share one immune subtree; only the top layer differs:

| Analyte | Tree root | Leaf columns | Rationale |
|---------|-----------|--------------|-----------|
| `buffy_coat` | immune subtree | immune leaves only | Blood has no tumor DNA; resolve leukocyte composition. |
| `cfdna` | plasma top split (`tumor` vs `non_tumor`) | `tumor_fraction` + immune leaves | Plasma is mostly hematopoietic background with a low ctDNA fraction; the tumor child is a single lumped leaf, exposing ctDNA burden as a covariate. |
| `tissue` | full tumor / immune / stromal tree | tumor + immune + stromal leaves | Solid tissue carries a substantial tumor/stromal compartment above the immune subtree. |

Leaf order is deterministic depth-first from the analyte root, so the `cell_fractions.csv` column set is stable per analyte.

## UXM atlas deconvolution

UXM (unmethylated / methylated marker) deconvolution separates **U** and **M** markers from an operator-built Loyfer-style WGBS atlas (`basis_kind = uxm_atlas`). For each marker, the sample signal is the fragment-level proportion of reads that are fully unmethylated (U) or fully methylated (M) in the tile covering the marker locus when `{chrom}-{ctx}.patterns.h5` sidecars exist; otherwise the signal falls back to CpG-level $(1-\beta)$ or $\beta$ from marginal `*.h5` coverage. Observed signals are projected with the same constrained least-squares used for Houseman ([Eq. houseman-qp](#eq-houseman-qp)). UXM is limited to **`tissue`** and **`cfdna`** analytes; buffy-coat blood composition should remain on `houseman` or `hitimed`.

Offline basis: `python -m methyl_deconv.scripts.build_loyfer_atlas_basis --atlas /work/atlas/loyfer_export.json --emit uxm -o /work/refs/`. Point `uxm_basis_path` at the emitted JSON in site/profile `actionConfig.cell_deconvolution`.

## CelFiE read-level EM (cfDNA)

CelFiE models each atlas region’s methylated and total read counts as a mixture of binomial generators with cell-type–specific methylation probabilities $P_{j,k}$ from `basis_kind = celfie_atlas`. When pattern sidecars are present, counts are summed from tile pattern histograms; otherwise methylated/total come from marginal `mC` and `mC+uC` at the marker CpG. An optional **unknown** component (fixed methylation rate `celfie_unknown_methylation`, default 0.5) absorbs ctDNA or other unmodeled sources. EM uses multi-restart initialization; `cell_fractions.csv` records `em_iterations`, `em_loglik`, and `input_mode` (`read_level`, `cpg_level`, or both).

Offline basis: same `build_loyfer_atlas_basis` script with `--emit celfie`. Set `method = celfie`, `celfie_basis_path`, and (for plasma) `celfie_include_unknown = true` in `actionConfig.cell_deconvolution`.

## Output Contract

All methods write `{output_base}/cell_fractions/cell_fractions.csv` plus `cell_fractions.manifest.json`. The manifest records `method`; HiTIMED additionally records `analyte` and `tree_root`; UXM/CelFiE record atlas provenance and input mode. Column sets differ by method and analyte (HiTIMED grows the Houseman immune set; UXM/CelFiE use atlas `cell_types`, with optional CelFiE `unknown`). Profiles wire the CSV into the ECDF/tabular `covariates_path` contract (see [§ project configuration](11-project-configuration.md#sec-project-configuration)); pipeline orchestration stores artifact paths in PostgreSQL via the worker manifest collector—no study schema change is required. Auto-infer excludes `group`, `qp_status`, `input_mode`, and EM diagnostics from covariates to avoid leakage.

## Method and Category Labels

Following the taxonomy in [§ limitations](10-limitations-and-open-questions.md#sec-limitations):

- Both Houseman and HiTIMED are **principled** constrained-projection estimators; HiTIMED is a deterministic composition of the same projection and introduces no Monte Carlo step.
- The **reference bases** are an external dependency. The measured blood immune subtree (derived from the IDOL basis) ships in the wheel, but the cfDNA plasma top split and the full tissue tumor/stromal tree are composed **offline** from operator-supplied atlases and are not fabricated at worker runtime.

## Configuration

`actionConfig.cell_deconvolution` (site/profile) sets the tunable knobs, with `default=None` for operator-set values (no Python fallbacks):

| Field | Meaning |
|-------|---------|
| `method` | `houseman` (default), `hitimed`, `uxm`, or `celfie` |
| `seed_basis_path` | flat IDOL basis override (`houseman`) |
| `hierarchy_basis_path` | hierarchical v2 basis override (`hitimed`) |
| `uxm_basis_path` | Loyfer UXM atlas JSON (`uxm`; required, no packaged default) |
| `celfie_basis_path` | CelFiE atlas JSON (`celfie`; required) |
| `celfie_include_unknown`, `celfie_unknown_methylation`, `celfie_max_em_iterations` | CelFiE EM knobs |
| `analyte` | tree/atlas selector; defaults to `regulatory.primary_analyte` |
| `contexts`, `marker_min_coverage`, `min_marker_fraction` | marker extraction and QP gating |

The shipped `cell_deconv_hitimed.profile.json` profile sets `method = hitimed` with ALR composition covariates (and `tumor_fraction` for cfDNA). Design and provisioning details: [`docs/plans/hitimed-hierarchical-deconvolution.plan.md`](../../plans/hitimed-hierarchical-deconvolution.plan.md).
