# methyl_deconv usage

Cell-type deconvolution for WGBS methylation: **Houseman** (buffy blood IDOL), **HiTIMED** (hierarchical plasma/tissue trees), **UXM** (Loyfer-style tissue/cfDNA atlas), and **CelFiE** (cfDNA read-count EM).

## CLI

```bash
source .venv/bin/activate
methyl-cell-deconv --project /work/projects/<study>/configs/project_Buffy_*.json \
  --resolved-config /path/to/resolved.json
```

Writes `{output_base}/cell_fractions/cell_fractions.csv` plus `cell_fractions.manifest.json`. PostgreSQL study rows pick up the manifest path from the worker task output; tabular/ECDF models consume the CSV via profile `covariates_path`.

**Covariate use:** do not feed `group`, `qp_status`, `input_mode`, or CelFiE diagnostics (`em_iterations`, `em_loglik`) into models. Pin `covariate_numeric_columns` to the cell-type Ω columns for your atlas.

## Config (`actionConfig.cell_deconvolution`)

| Field | Role |
|-------|------|
| `method` | `houseman` (default), `hitimed`, `uxm`, `celfie` |
| `seed_basis_path` | Houseman IDOL JSON override |
| `hierarchy_basis_path` | HiTIMED hierarchy JSON |
| `uxm_basis_path` | UXM atlas (`method=uxm`; required) |
| `celfie_basis_path` | CelFiE atlas (`method=celfie`; required) |
| `celfie_include_unknown` | Optional unknown EM component (defaults on for cfDNA) |
| `analyte` | Selects HiTIMED tree or UXM/CelFiE context |
| `contexts` | Required (e.g. `["CG"]`) |
| `marker_min_coverage`, `min_marker_fraction` | Required gating thresholds |
| `use_gpu` | MethylUtils CuPy path when available |

Missing `contexts` / `marker_min_coverage` / `min_marker_fraction` raises when building `CellDeconvRuntimeParams`.

## Operator-supplied Loyfer / Moss atlases

Prebuilt immune bundle (QNAP inventory + public rebuild fallback): see [LOYFER_ATLAS_REFERENCE.md](./LOYFER_ATLAS_REFERENCE.md).

Workers never fabricate atlas reference values. Build basis JSON offline from a published export:

```bash
python -m methyl_deconv.scripts.build_loyfer_atlas_basis \
  --atlas /work/atlas/loyfer_wgbs_atlas_export.json \
  --emit both \
  -o /work/refs/
```

Pin the emitted paths on the site or profile:

- `uxm_basis_path` for `method: uxm` (`tissue` or `cfdna`)
- `celfie_basis_path` for `method: celfie` (typically `cfdna` with `methyl_extract.read_level` enabled)

CfDNA HiTIMED plasma trees remain on `build_cfdna_atlas_basis.py` for the hierarchical `tumor_fraction` split.

## Read-level inputs

When SamplePrep emits `{chrom}-{ctx}.patterns.h5`, UXM and CelFiE prefer fragment-level pattern histograms and fall back to marginal `*.h5` CpG fractions or counts when sidecars are absent.

## DomainProgram / profile

- Buffy: `workflow_engine/domain/fixtures/cell_deconv_tabular.program.json` + `cell_deconv.profile.json`
- HiTIMED: `cell_deconv_hitimed.profile.json`
- Rebuild IDOL seed basis (dev): `python -m methyl_deconv.scripts.build_flowsorted_idol_basis`