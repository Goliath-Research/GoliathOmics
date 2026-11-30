# Loyfer / UXM built atlas (immune v1)

Prebuilt operator atlas and worker bases derived from the public [UXM_deconv](https://github.com/nloyfer/UXM_deconv) supplemental TSVs (Loyfer et al., Nature 2023). The repo stores **URLs, checksums, and manifests only** — not the atlas bodies.

## Inventory layout (same pattern as genomes)

| Item | Value |
|------|--------|
| QNAP/S3 prefix | `genomes/deconv/loyfer/immune-v1/` (inventory key `deconv/loyfer/immune-v1/`) |
| Worker path | `/work/genomes/deconv/loyfer/immune-v1/` |
| `cfg.reference_asset` (immune) | `loyfer-wgbs-atlas-immune-v1@1` (`assetType`: `deconv_loyfer_atlas`) |
| `cfg.reference_asset` (plasma/cfDNA) | `loyfer-wgbs-atlas-plasma-v1@1` |
| Fixture | `workflow_engine/domain/fixtures/reference_assets/loyfer-wgbs-atlas-immune-v1.json` |
| Bundle manifest (SHA-256 pins) | `packages/methyldeconv/methyl_deconv/data/loyfer_built_atlas_immune_v1.manifest.json` |
| Upstream TSV checksums | `packages/methyldeconv/methyl_deconv/data/loyfer_public_checksums.json` |

Expected files under the provisioned root:

- `loyfer_built_atlas_immune_v1.manifest.json`
- `operator_loyfer_atlas.json`
- `loyfer_uxm_basis.json`
- `loyfer_celfie_basis.json`

## Resolve order (workers / benchmarks)

`methyl_deconv.benchmark.loyfer_public.ensure_loyfer_built_atlas()`:

1. **`{work_root}/genomes/deconv/loyfer/immune-v1/`** — after `methyl-cfg provision-assets` or `scripts/sync_genomes_to_s3.sh --download` (QNAP-first).
2. **Local cache** — e.g. benchmark `--cache-dir` or `~/.cache/goliath/loyfer_atlas_built` if files pass manifest verification.
3. **Rebuild** — fetch checksum-verified TSVs from GitHub, build bases, verify against the committed manifest.

Set `METHYL_WORK_ROOT` or `WORK_ROOT` when `/work` is not the runtime root.

## Operator: build bundle locally

```bash
python -m methyl_deconv.scripts.build_loyfer_atlas_from_public \
  -o /tmp/loyfer_immune_v1_bundle
```

If verification fails after a UXM upstream change, refresh SHA-256 entries in `loyfer_built_atlas_immune_v1.manifest.json` (both upstream TSV pins and built JSON pins).

## Operator: stage and upload to myQNAPcloud

Credentials are **not** in git. Use the same env vars as `scripts/sync_genomes_to_s3.sh` (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and optional endpoint/bucket overrides documented in that script).

```bash
# Stage under the genomes tree (matches destRoot in cfg.reference_asset)
mkdir -p /work/genomes/deconv/loyfer/immune-v1
cp /tmp/loyfer_immune_v1_bundle/* /work/genomes/deconv/loyfer/immune-v1/

# Upload only this subtree (dry-run first)
export AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=...
scripts/sync_genomes_to_s3.sh --dry-run --only deconv/loyfer/immune-v1
scripts/sync_genomes_to_s3.sh --only deconv/loyfer/immune-v1
```

Download on workers:

```bash
scripts/sync_genomes_to_s3.sh --download --only deconv/loyfer/immune-v1
# or methyl-cfg provision-assets once the site links this reference_asset
```

## Pipeline config

Point `actionConfig.cell_deconvolution` at provisioned paths, for example:

- `uxm_basis_path`: `/work/genomes/deconv/loyfer/immune-v1/loyfer_uxm_basis.json`
- `celfie_basis_path`: `/work/genomes/deconv/loyfer/immune-v1/loyfer_celfie_basis.json`

Default deconvolution method remains **houseman**; this asset is optional for UXM/CelFiE and benchmarks.