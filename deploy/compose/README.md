# Composable Docker Compose Deployment Stack

This stack deploys the **GoliathApp / GoliathOmics** control plane, an optional self-hosted **PostgreSQL 19** database, and the canonical platform-agnostic multi-arch **`goliath-worker`** container (prebuilt `GoliathAlign` Mojo 1.4 + `GoliathExtractor` + full `GoliathOmics` Python 3.14 worker venv) across NVIDIA CUDA, AMD ROCm/HIP, and CPU/ARM64 hosts. Clara Parabricks stays on NVIDIA's NGC image or a local `Dockerfile.clara` build; GoliathOmics does not publish a Clara package to GHCR.

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yml` | Base stack with `control-plane`, `db`, and `worker` profiles |
| `compose.nvidia.yml` | NVIDIA CUDA GPU override (`nvidia-container-toolkit`) |
| `compose.amd.yml` | AMD ROCm/HIP GPU override (`/dev/kfd`, `/dev/dri`, `video`/`render`) |
| `compose.cpu.yml` | Portable CPU-only override (`x86_64` / `arm64`) |
| `Caddyfile` | TLS reverse proxy for `app.goliathresearch.com`, `omics.goliathresearch.com`, and `gateway.goliathresearch.com` |
| `postgres/pg_hba.conf` | TLS-only (`hostssl` + `scram-sha-256`) PostgreSQL 19 access rules |
| `.env.example` | Non-secret configuration template (no passwords or S3 keys) |

## Security & OpenBao Secret Lifecycle

Static database passwords and S3 keys are never stored in Compose files or `.env`. All secrets follow the **OpenBao (`goliath-openbao-1`) just-in-time lifecycle**:

1. Encrypt secrets in the database before migration.
2. Move secret values into OpenBao (`goliath-openbao-1`).
3. Retain only non-secret vault references in config and database tables.
4. At runtime, fetch short-lived credentials (DB logins via `GOLIATH_REQUIRE_ISSUED_DB_LOGIN=1`, Transit KEK operations, and scoped storage grants), use them in memory, and discard them.

### Dual myQNAPCloud S3 Bucket Separation

| Classification | Bucket | Notes |
| --- | --- | --- |
| Non-PHI | `goliath-omics` | Reference genomes, indexes, releases, deliverables (`GOLIATH_LONGTERM_*`) |
| Sealed PHI | `goliath-omics-phi` | Sample data; `GLTHENC1` client-side AES-256-GCM encryption (`GOLIATH_PHI_KEY_PROVIDER_REF=openbao`) |

Workers never connect to PostgreSQL, never hold static S3 keys, never run `sshd` by default (`GOLIATH_WORKER_KEEPALIVE=0`), and keep BAM scratch on worker-local `/tmp/methyl-pb` (never on `/work`, HIPAA `O6`).

## Usage

First copy `.env.example` to `.env`, place your OpenBao CA cert at `./certs/openbao-ca.pem`, and populate `./secrets/*` (mode `0400`) with AppRole credential files (and `./certs/postgres/` + `pg_bootstrap_password` when using `--profile db`).

### 1. Full single-box (control-plane + pinned PG 19 + GPU worker)

```bash
# NVIDIA CUDA host
docker compose -f docker-compose.yml -f compose.nvidia.yml \
  --profile control-plane --profile db --profile worker up -d

# AMD ROCm/HIP host
docker compose -f docker-compose.yml -f compose.amd.yml \
  --profile control-plane --profile db --profile worker up -d
```

### 2. Managed Neon database (control-plane only — omit `--profile db`)

Set `POSTGRES_HOST` in `.env` to your Neon endpoint, then:

```bash
docker compose -f docker-compose.yml --profile control-plane up -d
```

### 3. Dedicated worker node

```bash
# NVIDIA CUDA
docker compose -f docker-compose.yml -f compose.nvidia.yml --profile worker up -d

# AMD ROCm/HIP
docker compose -f docker-compose.yml -f compose.amd.yml --profile worker up -d

# CPU-only (x86_64 or arm64)
docker compose -f docker-compose.yml -f compose.cpu.yml --profile worker up -d
```

### 4. Validate config without starting containers

```bash
docker compose -f docker-compose.yml --env-file .env.example \
  --profile control-plane --profile db --profile worker config >/dev/null
```

## PostgreSQL 19 Notes

- **Never use `postgres:latest`.** Pin an explicit PostgreSQL 19 major/minor tag via `POSTGRES_IMAGE` (default `postgres:19.0-bookworm`).
- **Versioned data directory:** `goliath_pgdata` mounts at `/var/lib/postgresql` (PG 18/19 layout).
- **TLS:** Mount `server.crt`, `server.key`, and `ca.crt` into `POSTGRES_TLS_DIR`; `postgres/pg_hba.conf` enforces `hostssl` + `scram-sha-256` and rejects plaintext TCP.
- **Bootstrap:** `pg_bootstrap_password` is used only during initial `initdb`. Immediately load `GoliathApp/deploy/openbao/postgres_issuer_role.sql`, enable OpenBao root rotation, and remove the bootstrap password file from disk.
- **Upgrades:** Always take a verified backup/snapshot before bumping `POSTGRES_IMAGE`, and use `pg_upgrade` or dump/restore for major versions.

## Worker Image

The `worker` profile runs `deploy/workers/image/Dockerfile` (`ubuntu:26.04`, multi-arch `linux/amd64` + `linux/arm64`, image `ghcr.io/goliath-research/goliath-worker`). That is the single public GHCR container package for GoliathOmics: anonymous `docker pull` is allowed, and only authorized personnel can push. Mojo is already built in that image alongside the full `GoliathOmics` Python worker venv. Clara Parabricks is not this Compose default. See `../workers/image/README.md` for pull, build, and `--version-check` instructions.
