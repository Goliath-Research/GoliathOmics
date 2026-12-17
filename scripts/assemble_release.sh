#!/bin/bash
# Assemble a worker release bundle from independently versioned MethylPipeline + GoliathExtractor artifacts.

set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/assemble_release.sh [options]

Options:
  --release-version VER       Deploy bundle id (SemVer, e.g. 2026.6.1)
  --methyl-pipeline-version VER  MethylPipeline release version (SemVer)
  --goliath-extractor-version VER GoliathExtractor Universal Package version (SemVer)
  --goliath-align-version VER Resolute (Ubuntu 26.04) GoliathAlign host runtime version (SemVer; GitHub Release)
  --methyl-pipeline-dir PATH  Local MethylPipeline release tree (wheels/, runtime-bundle/, lockfile)
  --output DIR                Output bundle directory (default: /work/goliath/releases/<release-version>)
  --skip-goliath-extractor-download  Skip GitHub download (tarballs already in output)
  --skip-goliath-align-download     Skip GoliathAlign host runtime download
  --organization URL          GitHub org URL (default: https://github.com/Goliath-Research)
  --project NAME              GitHub org slug (default: Goliath-Research)
  --feed NAME                 Ignored (GitHub Releases); kept for compatibility
  -h, --help                  Show this help

Requires methyl-pipeline-dir from MethylPipeline CI artifact (methyl-pipeline-release-<ver>).
Downloads GoliathExtractor tarballs from GitHub Releases unless skipped.

Example:
  scripts/assemble_release.sh \
    --release-version 2026.6.1 \
    --methyl-pipeline-version 2026.6.1 \
    --goliath-extractor-version 2026.5.2 \
    --methyl-pipeline-dir /tmp/mp-release \
    --output /work/goliath/releases/2026.6.1
EOF
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=goliath_extractor_env_compat.sh
source "$SCRIPT_DIR/goliath_extractor_env_compat.sh"
# shellcheck source=detect_platform.sh
source "$SCRIPT_DIR/detect_platform.sh"

RELEASE_VERSION=""
MP_VERSION=""
ME_VERSION=""
GA_VERSION=""
MP_DIR=""
OUTPUT=""
SKIP_ME_DL=0
SKIP_GA_DL=0
ORG="${GITHUB_ORG:-https://github.com/Goliath-Research}"
PROJECT="${GITHUB_PROJECT:-Goliath-Research}"
FEED="${GOLIATH_EXTRACTOR_FEED:-${METHYL_EXTRACTOR_FEED:-goliath-extractor}}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --release-version) RELEASE_VERSION="${2:-}"; shift 2 ;;
    --methyl-pipeline-version) MP_VERSION="${2:-}"; shift 2 ;;
    --goliath-extractor-version) ME_VERSION="${2:-}"; shift 2 ;;
    --methyl-extractor-version)
      echo "[DEPRECATED] --methyl-extractor-version is deprecated; use --goliath-extractor-version (see docs/operators/goliath-extractor-migration.md)" >&2
      ME_VERSION="${2:-}"; shift 2
      ;;
    --goliath-align-version) GA_VERSION="${2:-}"; shift 2 ;;
    --methyl-pipeline-dir) MP_DIR="${2:-}"; shift 2 ;;
    --output) OUTPUT="${2:-}"; shift 2 ;;
    --skip-goliath-extractor-download) SKIP_ME_DL=1; shift ;;
    --skip-methyl-extractor-download)
      echo "[DEPRECATED] --skip-methyl-extractor-download is deprecated; use --skip-goliath-extractor-download (see docs/operators/goliath-extractor-migration.md)" >&2
      SKIP_ME_DL=1; shift
      ;;
    --skip-goliath-align-download) SKIP_GA_DL=1; shift ;;
    --organization) ORG="${2:-}"; shift 2 ;;
    --project) PROJECT="${2:-}"; shift 2 ;;
    --feed) FEED="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

info() { echo "[INFO] $*"; }
die() { echo "[ERROR] $*" >&2; exit 1; }

[[ -n "$RELEASE_VERSION" ]] || die "--release-version is required"
[[ -n "$MP_VERSION" ]] || die "--methyl-pipeline-version is required"
[[ -n "$ME_VERSION" ]] || die "--goliath-extractor-version is required"
[[ -n "$GA_VERSION" ]] || die "--goliath-align-version is required"
[[ -d "$MP_DIR" ]] || die "--methyl-pipeline-dir is required and must exist"

RELEASE_VERSION="$(normalize_release_version "$RELEASE_VERSION")"
MP_VERSION="$(normalize_release_version "$MP_VERSION")"
ME_VERSION="$(normalize_release_version "$ME_VERSION")"
GA_VERSION="$(normalize_release_version "$GA_VERSION")"
require_release_version "$RELEASE_VERSION" "--release-version" || exit 1
require_release_version "$MP_VERSION" "--methyl-pipeline-version" || exit 1
require_release_version "$ME_VERSION" "--goliath-extractor-version" || exit 1
require_release_version "$GA_VERSION" "--goliath-align-version" || exit 1

OUTPUT="${OUTPUT:-/work/goliath/releases/$RELEASE_VERSION}"
mkdir -p "$OUTPUT"

info "Assembling release bundle $RELEASE_VERSION"
info "  methyl_pipeline: $MP_VERSION"
info "  goliath_extractor: $ME_VERSION"
info "  goliath_align: $GA_VERSION"
info "  output: $OUTPUT"

rsync_safe=(rsync -rl --delete --no-perms --no-owner --no-group --no-times)
"${rsync_safe[@]}" \
  --exclude manifest.json \
  --exclude 'goliath-extractor-linux-*.tar.gz' \
  --exclude 'methyl-extractor-linux-*.tar.gz' \
  --exclude 'goliath-align-host-linux-*.tar.gz' \
  "$MP_DIR/" "$OUTPUT/"

if [[ "$SKIP_ME_DL" -eq 0 ]]; then
  bash "$SCRIPT_DIR/download_goliath_extractor_artifacts.sh" \
    --version "$ME_VERSION" \
    --release-dir "$OUTPUT" \
    --organization "$ORG" \
    --project "$PROJECT" \
    --feed "$FEED"
fi

for arch in aarch64 amd64; do
  tb="$OUTPUT/goliath-extractor-linux-${arch}.tar.gz"
  [[ -f "$tb" ]] || die "Missing $tb"
  # The GoliathExtractor release tarball links libhts.so.3 but does not ship
  # it, and the worker image lacks it. Bundle it (and libdeflate) into lib/
  # before checksums go into manifest.json. No-op when already bundled.
  bundle_args=(--tarball "$tb" --arch "$arch")
  [[ "$(_goliath_extractor_require_patchelf)" == "1" ]] && bundle_args+=(--require-patchelf)
  bash "$SCRIPT_DIR/bundle_goliath_extractor_libs.sh" "${bundle_args[@]}"
done

if [[ "$SKIP_GA_DL" -eq 0 ]]; then
  bash "$SCRIPT_DIR/download_goliath_align_artifacts.sh" \
    --version "$GA_VERSION" \
    --release-dir "$OUTPUT" \
    --organization "$ORG"
fi
GA_TB="$OUTPUT/goliath-align-host-linux-amd64-resolute.tar.gz"
[[ -f "$GA_TB" ]] || die "Missing $GA_TB"
bash "$SCRIPT_DIR/check_goliath_align_host.sh" --tarball "$GA_TB" \
  || die "GoliathAlign resolute host runtime failed the offline ubuntu:26.04 help gate"

# The MethylPipeline release carries GoliathApp's sql_pg scripts
# (goliathapp-sql/). Check them before they become part of the deploy bundle.
if [[ -f "$OUTPUT/goliathapp-sql/manifest.sha256" ]]; then
  (cd "$OUTPUT/goliathapp-sql" && sha256sum --check --quiet --strict manifest.sha256) \
    || die "goliathapp-sql in $MP_DIR does not match its manifest.sha256"
  info "  goliathapp_sql: $(wc -l <"$OUTPUT/goliathapp-sql/manifest.sha256") scripts"
else
  info "  goliathapp_sql: none in this MethylPipeline release (deploy will not apply GoliathApp SQL)"
fi

python3 - "$OUTPUT" "$RELEASE_VERSION" "$MP_VERSION" "$ME_VERSION" "$GA_VERSION" "$MP_DIR" <<'PY'
import json
import hashlib
import sys
from pathlib import Path

out = Path(sys.argv[1])
release_ver, mp_ver, me_ver, ga_ver = sys.argv[2:6]
mp_dir = Path(sys.argv[6])

stub_path = out / "manifest.json"
base = {}
if stub_path.is_file():
    base = json.loads(stub_path.read_text(encoding="utf-8"))
# The rsync above skips manifest.json, so build-time fields (gateway wheel
# source, GoliathApp SQL bundle) come from the MethylPipeline release itself.
mp_manifest = {}
if (mp_dir / "manifest.json").is_file():
    mp_manifest = json.loads((mp_dir / "manifest.json").read_text(encoding="utf-8"))

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

artifacts = {}
for arch in ("aarch64", "amd64"):
    name = f"goliath-extractor-linux-{arch}.tar.gz"
    path = out / name
    artifacts[arch] = {
        "goliath_extractor": name,
        "sha256": sha256_file(path),
    }
ga_name = "goliath-align-host-linux-amd64-resolute.tar.gz"
ga_path = out / ga_name
artifacts["amd64"]["goliath_align_host"] = ga_name
artifacts["amd64"]["goliath_align_host_sha256"] = sha256_file(ga_path)

manifest = {
    "version": release_ver,
    "components": {
        "methyl_pipeline": mp_ver,
        "goliath_extractor": me_ver,
        "goliath_align": ga_ver,
    },
    "python": base.get("python", "3.14"),
    "gateway_source": mp_manifest.get("gateway_source") or base.get("gateway_source", ""),
    "goliathapp_sql": mp_manifest.get("goliathapp_sql") or base.get("goliathapp_sql"),
    "parabricks_image": base.get("parabricks_image", ""),
    "parabricks_image_digest": base.get("parabricks_image_digest", ""),
    "docker_data_root": base.get("docker_data_root", "/work/goliath/docker"),
    "min_driver_version": base.get("min_driver_version", ""),
    "requirements_lock": base.get("requirements_lock", "requirements-worker.lock"),
    "runtime_bundle": base.get("runtime_bundle", "runtime-bundle"),
    "system_deps": mp_manifest.get("system_deps") or base.get("system_deps", "system-deps"),
    "artifacts": artifacts,
}

stub_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
print(f"Wrote {stub_path}")
PY

info "Assemble complete: $OUTPUT"
info "Next: run promote_release.sh or deploy pipeline with approval"
