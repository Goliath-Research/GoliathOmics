# Deploy targets

One JSON profile plus one GitHub environment describes a customer setup, including a distributed test setup:

- Neon Postgres for the workflow database
- A Vultr host for the gateway
- Backblaze B2 as shared storage for parallel workers
- RunPod or myQNAPCloud for long-term storage
- Worker VMs with their own arch and capability, or a self-provisioning RunPod pool (`self_provision: true`)

Infrastructure from that list is not a Rollouts service. Service ids and the API key are documented in [rollouts.md](rollouts.md).

**Ownership:** Omics deploy target JSON and the **`goliath-test`** runbook live in this repository (`deploy/targets/`, [goliath-test](#goliath-test)). GoliathApp deploy bundles stay platform-neutral (decoupling D7).

## Profile

Profiles live in `deploy/targets/<name>.json`. The schema is `deploy/targets/target.schema.json`. `deploy/targets/goliath-test.json` is the real test profile. `deploy/targets/goliath-test.example.json` is a shape example. When both exist, `scripts/deploy_target.sh --target goliath-test` uses the real file. The driver refuses to apply an `*.example.json` profile unless `--dry-run` is set and the real file is absent.

Secrets appear only as references:

```text
secret:NEON_TEST_PASSWORD
```

The file must not contain passwords, access keys, or API tokens. `scripts/deploy_target.sh` resolves each reference from the process environment first (GitHub environment secrets) and otherwise from `/etc/goliath/<target>.env` (mode 600, root-only). Already-set environment variables win over the file.

## Driver

```bash
scripts/deploy_target.sh --target goliath-test --dry-run
scripts/deploy_target.sh --target goliath-test --component gateway
scripts/deploy_target.sh --target goliath-test --component all
```

`--component` is `gateway`, `workers`, `runtime`, `schema`, or `all`.

| Component | What it does |
| --- | --- |
| `schema` | First applies the release's GoliathApp PostgreSQL scripts once per release (see [GoliathApp schema](#goliathapp-schema-once-per-release)). Then applies `workflow_engine/sql_pg/deploy_test_bed.sh` when `schema.apply` is `test-bed`. `schema.apply` `none` skips the test-bed SQL. The connection uses `database.schema_host` when set (Neon direct host) and `database.host` otherwise. `channel_binding` is exported as `PGCHANNELBINDING`. The test-bed token fixture is applied only when the target name, `rollouts_environment`, database name, or host looks like a test bed. Set `GOLIATH_ALLOW_TEST_BED_TOKEN=1` to apply it to any other database. |
| `gateway` | Writes `<install_root>/env/gateway.env` (database password and `POSTGRES_CHANNEL_BINDING` when set; default root `/opt/goliath-gateway`) and runs `install_gateway_systemd.sh --root`. The gateway uses the pooled `database.host`, or `schema_host` when `dual_activation` is true (LISTEN/NOTIFY). That script installs `goliath-gateway.service` (legacy `methyl-gateway.service` symlink) and the reclaim timer. It does not take `--env-file` or `--user`. The same SSH session then runs `setup_gateway_nginx.sh`. With `gateway.tls.mode` `external` that script only curls `http://<bind_host>:<port>/v1/` and fails the deploy when the gateway does not answer. Otherwise it installs nginx if needed, installs `deploy/nginx/goliath-gateway.conf` as a proxy to `bind_host:port` (default `127.0.0.1:8080`), and reloads nginx. TLS defaults to a self-signed certificate. SSH uses the host `identity_file`. A `secret:NAME` value is the private key, written to a mode 600 file and passed with `-i`. The client sets `PasswordAuthentication=no`. |
| `runtime` | Applies the release's GoliathApp schema first when it is not recorded yet (a no-op after `schema` in `all`). Runs `promote_release.sh --root --release --arch` plus `--pull-parabricks` or `--skip-docker-pull` on SSH hosts. Self-provision workers skip this SSH promote and boot from `/work/goliath/current` or a GitHub release bundle. |
| `workers` | SSH workers: writes `/work/goliath/env/worker.env` (the path `goliath-worker.service` loads) and `<install_root>/env/worker.env`, then runs `install_worker_systemd.sh --root --arch` and `--capability` when the profile sets one. `self_provision: true` workers: no SSH. The driver prints the pool (provider, template, image, GPU, volume) and exits successfully. |

`rollouts_environment` from the profile is exported as `GOLIATH_ENV` for every report.

SSH uses `BatchMode`. The profile stores `user@host` and an optional `identity_file`: a path on the operator machine, or `secret:NAME` whose value is the private key. It does not store the key.

## GitHub Actions

**GoliathOmics release deploy** takes an optional `target` input. When it is set, the job runs `deploy_target.sh --component all` instead of the runner-local promote. The job runs on a GitHub-hosted `ubuntu-latest` runner in the GitHub environment `goliath-test`. That environment needs `NEON_TEST_PASSWORD`, `GOLIATH_GATEWAY_DB_PASSWORD`, `GOLIATH_PORTAL_DB_PASSWORD`, `GOLIATH_DEPLOY_SSH_KEY`, and `GOLIATH_GATEWAY_KNOWN_HOSTS` (plus `CURSOR_API_KEY` only if Rollouts reporting is enabled on the deploy runner; never injected into worker pods). Long-lived storage credentials are stored in GoliathApp `cfg.credential` / OpenBao and brokered to workers as short-lived, task-scoped grants via `POST /v1/workers/storage/credentials` (HIPAA S3) — deploy profiles reference `omics/StorageLocation` objects (`storage_location_ref`, `storage_endpoint_name`, `auth_mode: "credential_ref"`) and never carry raw storage keys or write them into `worker.env`. A customer with different secret names needs those names added to the job `env` block, or the values placed in `/etc/goliath/<target>.env` on the runner. `GOLIATH_DEPLOY_SSH_KEY` is the gateway private key, not a path. `GOLIATH_GATEWAY_KNOWN_HOSTS` is not a profile `secret:NAME` and is not read from `/etc/goliath`. It is the gateway `ssh-keyscan` output, one or more lines. When `target` is set, before any SSH or scp, the workflow writes that secret to `~/.ssh/known_hosts` (`mkdir -p ~/.ssh`, directory mode 700, file mode 600) and fails if the secret is empty. The job does not run `ssh-keyscan` and does not set `StrictHostKeyChecking=no`.

The runner installs `postgresql-client` with apt when `psql` is missing, and installs `jq`, `openssh-client`, `curl`, and `python3` when those commands are missing. `gh` is the GitHub CLI already on the hosted image.

Leave `target` empty to keep the single-runner promote of an assembled bundle. That path reports service `goliathomics-runtime` once for the job. The promote script skips its own report for that service when `GOLIATH_ROLLOUTS_SKIP_SERVICES` includes it, so the bundle and the workflow do not open two deployments.

When `target` is set, the workflow start and finish steps report `goliathomics-runtime` on the profile's `rollouts_environment`. For `goliath-test` that value is `goliath-test`, the same environment `deploy_target.sh` uses for the other services, so one deploy stays on one Rollouts environment. When `target` is empty, or the profile has no usable `rollouts_environment`, those steps fall back to `production-work`. `scripts/report_deploy.sh` stays non-fatal: a failed report does not fail the job.

## goliath-test

`deploy/targets/goliath-test.json` is the test target (`rollouts_environment` `goliath-test`):

| Piece | Value |
| --- | --- |
| Database | Neon Postgres. Pooled host `ep-wandering-pine-a5l8s690-pooler.us-east-2.aws.neon.tech`. Direct host `ep-wandering-pine-a5l8s690.us-east-2.aws.neon.tech` (`schema_host`) for schema apply and for the gateway, because `dual_activation` turns on `WF_WAKE_POSTGRES` (LISTEN/NOTIFY, which the Neon pooler rejects). Database `GoliathOmics_v2` (in SQL, double-quote the identifier: `"GoliathOmics_v2"`), user `neondb_owner`, `sslmode` `verify-full` (with `PGSSLROOTCERT`) and `channel_binding` `require`. Password `secret:NEON_TEST_PASSWORD`. The old `GoliathOmics` database is kept as a read-only reference and is no longer a deploy target. Schema apply runs as `neondb_owner` and sets login passwords for `goliath_gateway` (`secret:GOLIATH_GATEWAY_DB_PASSWORD`) and `goliath_portal` (`secret:GOLIATH_PORTAL_DB_PASSWORD`) when those secrets are set. `gateway.db_login` is `gateway_role`, so the runtime gateway logs in as least-privilege `goliath_gateway` (all DDL runs during schema apply as owner, never in the gateway). |
| Schema | `schema.goliathapp` is `per-release`: the first deploy of each release applies the GoliathApp `sql_pg` scripts in the release to `GoliathOmics_v2` over `schema_host`. `schema.apply` is `test-bed`: the test-bed SQL in this repo runs after it. |
| Gateway | The platform host `45.63.16.235` (it also serves `app.goliathresearch.com` and `omics.goliathresearch.com`). SSH user `linuxuser`, key `secret:GOLIATH_DEPLOY_SSH_KEY`, host keys in the environment secret `GOLIATH_GATEWAY_KNOWN_HOSTS`, install root `/opt/goliath-gateway`, gateway on `127.0.0.1:8080`. Worker API base `https://gateway.goliathresearch.com/v1`. TLS mode `external`: Caddy on the host serves `gateway.goliathresearch.com` with a public certificate, proxies `/v1/*` to `127.0.0.1:8080`, and sets `X-Real-IP`. The gateway trusts forwarded client IPs only from loopback (`GATEWAY_TRUSTED_PROXY_CIDRS` default `127.0.0.1/32,::1/128`). Deploy does not install nginx. The earlier gateway at `45.76.21.8` is no longer referenced. |
| Shared storage | Backblaze B2 bucket `goliath-omics`, endpoint `https://s3.us-east-005.backblazeb2.com`, region `us-east-005`. Referenced via `omics/StorageLocation` (`storage_location_ref`: `goliath-b2-shared`, `storage_endpoint_name`: `goliath-b2-shared`, `auth_mode`: `credential_ref`) — workers obtain short-lived grants per transfer from GoliathApp (`POST /v1/workers/storage/credentials`, HIPAA S1/S3) and never receive long-lived B2 keys. |
| Long-term storage | myQNAPCloud, serving both hot and cold (`roles`: `hot`, `cold`). Bucket and share `goliath-omics`, endpoint `https://s3.us-east-1.myqnapcloud.io`, host `s3.us-east-1.myqnapcloud.io`. Referenced via `omics/StorageLocation` (`storage_location_ref`: `goliath-qnap-longterm`, `storage_endpoint_name`: `goliath-qnap-longterm`, `auth_mode`: `credential_ref`) — no long-lived keys in the profile or worker pod. |
| Workers | No SSH hosts. One self-provisioning RunPod pool, `goliath-worker-1`. |

## GoliathApp schema once per release

GoliathApp's `workflow_engine/sql_pg` scripts are the database definition. They ship inside the release and are applied by the deploy, not patched into the database by hand.

- **Build.** `build_release.sh` calls `build_gateway_wheel.sh --sql-out <release>/goliathapp-sql`. From the same GoliathApp checkout as the `methyl-gateway` wheel, `scripts/bundle_goliathapp_sql.py` copies the scripts listed in the `SCRIPTS=( … )` array of `sql_pg/apply_schema.sh`, in that order. GoliathApp's own apply script is the only list. The bundle holds `sql_pg/*.sql`, `manifest.sha256` (apply order with digests), and `source.json` (GoliathApp commit). `manifest.json` gets `goliathapp_sql` (`path`, `commit`, `scripts`). The release workflow fails when the bundle is missing. `assemble_release.sh` verifies the digests and keeps the bundle and the manifest field.
- **Deploy.** `deploy_target.sh --component schema`, `runtime` or `all` runs `scripts/apply_goliathapp_schema.sh --release-dir $GOLIATH_RELEASE_SRC` on the deploy runner, which holds the database secret. Pods never run SQL. The gateway host stays a REST gateway and receives neither the scripts nor the release bundle.
- **Once.** The table `wf.schema_release` (`release`, `goliathapp_sha`, `manifest_sha256`, `script_count`, `applied_at_utc` (timestamptz, a UTC instant), `applied_by`, `apply_count`) records each applied release, keyed by the `manifest.json` version (the `goliathomics-<ver>` bundle). A release already in the table is skipped. So the first deploy of a release to `/work` upgrades the database, and later deploys of that release (re-runs, single components) leave it alone. If the bundle's GoliathApp commit differs from the recorded one, the skip prints a warning.
- **Atomic.** The ledger table, every script, and the ledger row run in one transaction (`psql -v ON_ERROR_STOP=1`) under an advisory lock. A failing script rolls everything back, nothing is recorded, `deploy_target.sh` stops before gateway and runtime, and the next deploy tries again. `GOLIATH_SCHEMA_LOCK_TIMEOUT` (default `120s`) bounds lock waits.
- **Legacy EpiPortal tables.** Some `LANGUAGE sql` functions read `portal."Customers"`, `portal."Role2Node"`, or `portal."Diseases"`, which exist only on databases migrated from EpiPortal. The apply sets `check_function_bodies = off` in its transaction (as `pg_dump` output does), so those functions are created everywhere and fail only when called on a database without those tables. No script is skipped.
- **Force.** `--force-schema` (or `GOLIATH_SCHEMA_FORCE=1`, or the `forceSchema` input of **GoliathOmics release deploy**) applies a recorded release again and increments `apply_count`.
- **Off.** `schema.goliathapp: none` disables the step for a target. Without `GOLIATH_RELEASE_SRC` there is no bundle and the step is skipped. A release built before this change has no `goliathapp-sql/` and is skipped with a warning.

The scripts must be re-runnable on an existing database, because every release applies the full ordered list. `scripts/test_apply_goliathapp_schema.sh` checks the ledger on a scratch PostgreSQL cluster. With `GOLIATH_APP_SQL_DIR` set (the PR workflow sets it to a checkout of GoliathApp `main`), it applies the real scripts three times to one database.

## Self-provisioning workers

A worker object with `self_provision: true` is a pool that boots itself. `deploy_target.sh --component workers` and `--component all` do not open an SSH session to it. They print the provider, template, image, GPU, vCPU, RAM, and volume, then return success. SSH workers in the same list are still installed over SSH.

`goliath-worker-1` is provider `runpod`, arch `amd64`, GPU RTX 6000 Ada × 1 (48 GB), 16 vCPU, 62 GB RAM, container-local disk `local_disk_gb` 200 (minimum 150), volume `/work`, template `goliath-worker`, image `ghcr.io/goliath-research/goliath-worker:4.7.0-4`. `local_disk_gb` is the scratch disk for FASTQs, BAMs, Parabricks tmp, logs, venvs, and docker layers. `/work` is the shared volume and is not scratch. The pod start command and the RunPod secret names are in [deploy/runpod/README.md](../deploy/runpod/README.md). That command bootstraps an empty `/work` volume. On boot the pod runs `provision_worker_node.sh --join-mode join --arch amd64 --gpu` and reports `goliath-worker` itself. The message includes `RUNPOD_POD_ID`, hostname, arch, and the GPU name from `nvidia-smi`. Before GoliathExtractor, GoliathAlign, and the venv are installed, boot refuses to start when free space on `METHYL_LOCAL_TMP` (default `/tmp/methyl-pb`) is below 60 GB. The 150 GB minimum leaves that floor after those installs.

## Gateway TLS

`methyl-gateway` stays on `gateway.bind_host` and `gateway.port` (`127.0.0.1:8080` for goliath-test). Workers use `gateway.public_base_url`. `setup_gateway_nginx.sh` is what makes that URL answer:

- Installs the `nginx` package when the `nginx` command is missing.
- Installs `deploy/nginx/methyl-gateway.conf` (HTTP redirects to HTTPS; `/v1/` proxies to the loopback gateway) and reloads nginx. Re-running the deploy does this again.
- When `ufw` is already active, allows `80/tcp` and `443/tcp`. It does not enable `ufw` when `ufw` is inactive, and it does not change SSH rules.
- Curls `https://127.0.0.1/v1/` through nginx and fails the deploy when that check does not get an HTTP response from the gateway (connection failure, or HTTP 502/504).

`gateway.tls` is optional. Omitted, or `"mode": "self-signed"`, issues a certificate once under `/etc/ssl/methyl-gateway/` (`fullchain.pem`, `privkey.pem`, and `ca.pem`). The subjectAltName is `gateway.tls.san_ip` when set, otherwise the host of `public_base_url` when that host is an IPv4 address, otherwise that DNS name. A later deploy reuses the key. To rotate it, delete `/etc/ssl/methyl-gateway` on the gateway and deploy again.

`gateway.tls.mode` `external` installs no nginx, certificate, or firewall rule; `setup_gateway_nginx.sh --tls external` only probes the loopback gateway. Use it when a reverse proxy the operator manages already owns ports 80 and 443 on the host, as Caddy does on the platform host. That proxy must forward `/v1/` to `bind_host:port` and pass the client address in `X-Real-IP` (or as the last `X-Forwarded-For` entry). The gateway only honors those headers from `GATEWAY_TRUSTED_PROXY_CIDRS`, which defaults to loopback. `gateway.tls.domain` may name the public host for reference. The Caddy site for goliath-test:

```text
gateway.goliathresearch.com {
	encode gzip
	handle /v1/* {
		reverse_proxy 127.0.0.1:8080 {
			header_up X-Real-IP {remote_host}
		}
	}
	handle {
		respond "not found" 404
	}
}
```

`gateway.db_login` chooses the database login written to `gateway.env`. `gateway_role` (default) uses `database.gateway_role` (`goliath_gateway`) when its password is set. Targets with `"real_data": true` refuse `gateway.db_login = "owner"` and refuse falling back to `database.user` when `database.gateway_role.password` is unset.

`gateway.tls.mode` `letsencrypt` is the optional path when a DNS name exists. Set `gateway.tls.domain` and `gateway.tls.email`, and point `public_base_url` at `https://<domain>/v1`. The domain must resolve to the gateway. An IP-only gateway does not need this mode.

The Vultr cloud firewall, if this instance is assigned to one, is not `ufw`. That group has to allow inbound TCP 443. Allow TCP 80 as well when you want the HTTP redirect or Let's Encrypt HTTP-01. The loopback deploy check does not pass through that firewall.

RunPod workers trust a self-signed gateway certificate by pinning `ca.pem`. See [deploy/runpod/README.md](../deploy/runpod/README.md).

## Public gateway SSH

`45.63.16.235` is a public address. SSH to the gateway is key-only.

On the gateway, `sshd_config` must contain:

```text
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
```

Reload `sshd` after that change. The deploy client also passes `-o PasswordAuthentication=no -o PreferredAuthentications=publickey -o IdentitiesOnly=yes` and `-i` the key from `secret:GOLIATH_DEPLOY_SSH_KEY`. Do not commit the key. Put it in the `goliath-test` GitHub environment (the release-deploy job's environment) or in `/etc/goliath/goliath-test.env` on the runner.

Host key checking stays on. `ssh_cmd` in `scripts/deploy_target.sh` sets `UserKnownHostsFile` to `~/.ssh/known_hosts`. `scp_to` copies files through that same SSH session, so it uses the same file. Capture the lines on a trusted network with `ssh-keyscan 45.63.16.235` (add `-H` to store a hashed host) and save that output as the `goliath-test` environment secret `GOLIATH_GATEWAY_KNOWN_HOSTS`. The value is one or more lines, the same text `ssh-keyscan` prints. Do not commit the lines. The release-deploy job writes the secret to `~/.ssh/known_hosts` before it SSHes and stops if the secret is empty. It does not run `ssh-keyscan` and does not set `StrictHostKeyChecking=no`.

## Storage credential sources (V1)

Traced across `workflow_engine/ops/storage_profile.py`, `packages/methyldomain/methyl_domain/storage_secrets.py`, `packages/methyldomain/methyl_domain/fastq_storage.py`, `workers/methyl_worker/fastq_source.py`, `workers/methyl_worker/sample_archive.py`, `workers/methyl_worker/h5_upload.py`, `deploy/runpod/upsert_worker_template.py`, `scripts/start_shared_worker.sh`, and `deploy/targets/*.json`:

| Storage role | Credential source | How workers use it today | Breaks with GoliathApp `credential_ref` (W13)? |
| --- | --- | --- | --- |
| **FASTQ source** (`fastqStorage`) | **task payload** (`explicit_keys`, `instance_profile`, `connection_string`, `account_key`), **vault ref** (`azure_key_vault`), `encrypted_file`, or local `file` on `/work` | Direct `fastqStorage` wire payloads in study-start requests keep caller-supplied auth fields; `cfg.storage_profile` expansion calls GoliathApp `cfg.storage_expand.expand_storage_profile` (`workflow_engine/ops/storage_profile.py`) which now strips concrete keys into `authMode: "credential_ref"`. | **Yes** when expanded from `cfg.storage_profile` (`resolve_secret_payload` fails with a clear `"no issuer yet (G2)"` error until G2 lands). **No** for `file`, `azure_key_vault`, `encrypted_file`, or direct caller wire payloads. |
| **Archive** (`sampleStorage` / `sampleDestination`) | **task payload** (`sample_archive.py` via `SampleDestinationLocation.credentials` or **vault ref** / `encrypted_file`) plus **node env** on RunPod pods (`B2_ACCESS_KEY_ID` / `B2_SECRET_ACCESS_KEY`) | `sample_archive.py` builds S3/Azure clients from task payload `sampleDestination` (`build_s3_client` / `build_azure_blob_service` -> `resolve_secret_payload`). RunPod templates also inject B2 bucket keys via RunPod secrets into container-local `secrets.env` (`0600`) for node-level tooling/scripts (`start_shared_worker.sh`). | **Yes** for `cfg.storage_profile`-expanded S3/Azure archive destinations (`credential_ref` fails with `"no issuer yet (G2)"`). **No** for `file` destinations on `/work`, `vault ref`, `encrypted_file`, or node-env `secrets.env`. |
| **Long-term** (`LONGTERM_*`, myQNAPcloud) | **node env** (`LONGTERM_ACCESS_KEY_ID` / `LONGTERM_SECRET_ACCESS_KEY` from RunPod template secrets -> container-local `secrets.env` `0600`), or **task payload** if targeted as `sampleStorage` via `cfg.storage_profile` | Template/deploy profile passes `secret:LONGTERM_*` refs into RunPod container-local `secrets.env`; archival tasks targeting an endpoint through `cfg.storage_profile` go through `storage_profile.py`. | **No** for node-env `secrets.env` and `vault ref` / `encrypted_file`. **Yes** when expanded through `cfg.storage_profile` (`credential_ref` fails with `"no issuer yet (G2)"`). |
| **H5** (`h5_upload.py` / `h5Storage`) | **task payload** (`h5_upload.py` delegates to `sample_archive.py`; `h5Storage` is a deprecated alias of `sampleStorage`; `sample.upload_h5` is retired) | Same code path as **Archive** (`sample_archive.py` -> `resolve_secret_payload`). | **Yes** when expanded via `cfg.storage_profile` (`credential_ref` fails with `"no issuer yet (G2)"`). **No** for `file`, `vault ref`, `encrypted_file`, or caller wire payloads. |

## Worker IP binding (W18)

Starting with GoliathApp pin `b76ee22228e5bec08be05630d7827dd23747c27f`, gateway worker IP binding (`GATEWAY_WORKER_IP_BIND`) is **on by default** and fails closed unless the target cluster either configures `allowed_source_cidrs` or records a step-up audited opt-out (`portal.sp_session_set_cluster_ip_bind_opt_out`). Keep `GATEWAY_WORKER_IP_BIND` unset or `1` in gateway env files (`deploy/env/gateway.env.example`).

| Deploy target / pool | How worker IP binding is satisfied |
| --- | --- |
| **`goliath-test` (`goliath` RunPod pool)** | Dynamic RunPod pods do not have a fixed egress IP range across restarts/replacements. Record an audited cluster opt-out with written justification via `portal.sp_session_set_cluster_ip_bind_opt_out(session_token, 'goliath', true, '<reason>')` (requires step-up auth). |
| **Fixed-egress SSH / partner-site clusters** | Populate `wf.cluster.allowed_source_cidrs` with the site or VM fixed egress CIDR(s) and keep `ip_bind_opt_out = false`. |

## On-prem worker profile (HIPAA O16)

For Option 1 deployments where workers run on partner-controlled hardware against partner-held storage, use `"deployment_kind": "on_prem"` (see `deploy/targets/partner-onprem.example.json` and `deploy/targets/target.schema.json`). Both `scripts/deploy_target.sh` and `scripts/provision_worker_node.sh --profile on_prem` fail closed if any O16 control is violated:

- **No RunPod or inbound services:** `on_prem.runpod_secrets` must be `false`, no `secret:RUNPOD_*` references are allowed, and `on_prem.inbound_services` (`sshd`, `jupyter`, `keepalive`) must all be `false`. Workers declare `"provider": "on_prem"` with `"self_provision": true` and no `ssh` host.
- **Partner-owned storage credentials only:** `on_prem.partner_storage.auth_mode` must be `workload_identity` or `partner_managed_credentials`, and `on_prem.partner_storage.coded_paths_only` must be `true`. Goliath-held storage secrets (`access_key_id`, `secret_access_key`, `B2_*`, `LONGTERM_*`, `AWS_*`, `S3_*`) are refused in target profiles and worker environments.
- **HTTPS-only outbound & fixed IP binding:** `gateway.public_base_url` and `on_prem.release_host` must use `https://` (allow-listed outbound by the partner). `on_prem.allowed_source_cidrs` must hold the partner's egress CIDR range and `on_prem.ip_bind_opt_out` must remain `false` (GoliathApp IP bind on by default).
- **Release verification before install (O3):** `on_prem.verify_release_sha256` and `on_prem.verify_release_sbom` must be `true`. `scripts/provision_worker_node.sh --profile on_prem` runs `python3 -m methyl_domain.release_verify --release-dir <dir>` to verify published SHA-256 digests and the CycloneDX SBOM before install.
- **Locked O9 egress enforcement:** `on_prem.egress_policy_mode` must be `"enforce"`. At worker startup (`GOLIATH_WORKER_PROFILE=on_prem`), `methyl_domain.egress_policy.validate_on_prem_worker_startup()` refuses to start the worker if `GOLIATH_EGRESS_POLICY_MODE` is set to `report_only` (or anything other than `enforce`) or if `GOLIATH_EGRESS_POLICY_DISABLED` / `GOLIATH_EGRESS_BYPASS` is set.

## Least-privilege remote administration (HIPAA O17)

When Goliath staff require temporary administrative access to an on-prem worker (for example to restart a service, read service logs, upgrade a release, or diagnose a fault), every session is governed by the Meta class `omics/RemoteAdminSession` (`database/schema/30_omics_remote_admin_session.sql`) and recorded in the append-only M8 lifecycle ledger (`omics_clinical.remote_admin_session_event`):

- **Partner access path, named accounts, MFA, no storage read:** Remote administration occurs **only** through the partner's own access path (such as partner VPN or bastion) using partner-issued named accounts with MFA — never shared accounts (`root`, `admin`, `ubuntu`, etc.) and never open inbound `sshd`. Remote-admin sessions have **zero read access to partner storage** (`partner_storage_read_allowed = false` enforced by a database CHECK constraint).
- **Step-up request & partner-only approval:** The operator calls `omics/RemoteAdminSession.Request` (`ImplKind = 'sql'`, `RequiresStepUp = true`, `StepUpMaxAgeSeconds = 300`) specifying the `Site` (`omics/Institution`), named account, justification (at least 20 characters), and bounded `Scope` (`restart_service`, `read_service_logs`, `upgrade_release`, or `diagnose`). No session becomes `ACTIVE` until a partner user holding `partner_site_admin` (or `partner_admin`) calls `Approve`; self-approval by the requesting operator is rejected both in procedure logic and by database CHECK/trigger invariants.
- **Time-boxed, non-resumable, reviewed:** Sessions expire at `ExpiresAtUtc` (`ExpireDue` / `fn_remote_admin_session_is_active`). An `EXPIRED` or `CLOSED` session can never be resumed. Every session has a `RecordingReference` (held by the partner) and a mandatory non-self `Review` (`approved`, `flagged`, or `escalated`).

## Provider access logging and non-logging stores (HIPAA S6 & S8)

Independent provider-side access logging and explicit handling of unlogged stores are enforced in `database/schema/32_omics_storage_monitoring_and_retention.sql`:

- **Server-side access logging to an isolated destination (S6):** For every object store with `supports_access_logs = true` (`omics/StorageLocation`), enable the provider's built-in server-side access logging (without enabling any paid logging tier) and deliver logs to a dedicated log bucket/path that workers cannot reach (`log_destination_uri` must be distinct from the location's worker `endpoint`). Register each source as an `omics/ProviderLogSource` (`Kind`, `ExpectedDelayMinutes`, `LogSharingRequired`) and ingest logs via `Ingest` (`omics_clinical.sp_provider_log_ingest`) into the append-only, exact-once deduplicated ledger `omics_clinical.provider_access_log` (requester, operation, UUID key, UTC timestamp, result; never object content). Delivery gaps beyond `ExpectedDelayMinutes` open a `platform/SecurityIncident` via `CheckDeliveryGap`.
- **Partner read-only coded log view (S6):** When a study's `omics/DataUseAgreement` sets `LogSharingRequired = true`, bind the partner's `omics/ProviderLogSource` (`kind = 'partner_dua_log_view'`, `dua_id`, `log_sharing_required = true`) and grant the partner read-only access to `omics_clinical.v_partner_coded_provider_access_log` (exposes coded object keys, operations, UTC timestamps, and results only; omits raw requester credentials and object content).
- **Non-logging store policies (S8):** Every `omics/StorageLocation` with `supports_access_logs = false` must declare a `non_logging_policy`:
  - `no_study_data` (recommended for RunPod global `/work`): `/work` holds only releases, references, and caches; database triggers reject registering any study `omics/StoredObject` on the location.
  - `ciphertext_only` (compensating control for RunPod `/work` or unverified myQNAPcloud): requires S4 client-side encryption (`ciphertext_sha256` and `data_key_id` mandatory on every `omics/StoredObject`; plaintext rejected). As part of our HIPAA-aligned safeguards (PR-D), new raw read uploads (`.fastq`/`.fastq.gz`/`.bam`/`.cram`) fail closed in production mode (`GOLIATH_ENV=production` or `GOLIATH_REAL_DATA_TARGET=1`) without an active G3 key provider, stream-encrypt via `GLTHENC1` AES-256-GCM, record `data_key_id` + digests in `omics/StoredObject`, and decrypt only into `0700` auto-cleaned local temp directories (off `/work`); existing legacy plaintext objects remain readable and are flagged as legacy pending PR-F re-encryption (vendor-specific S3 bucket policy / SSE / vendor key hardening is tracked in PR-E).
  - `container_disk_ephemeral` (RunPod container scratch): short-lived single-pod scratch governed by O6 boot cleanup; persistent `omics/StoredObject` registration is rejected.
  - Every `omics/StorageReconciliation.Run` snapshot records `logged_location_count`, `unlogged_location_count`, and per-location policy status in `omics_clinical.storage_reconciliation_location`.

## Identity Vault deployment boundary & BAA infrastructure (HIPAA O18, Option 3 only)

Option 3 (Goliath-held identity vault + de-identified external storage) uses a **dedicated, separate PostgreSQL Identity Vault database** (`database/vault_schema/`, applied via `scripts/apply_identity_vault_schema.sh`) registered independently with the platform host:

- **BAA-covered hosting and backups only:** The Identity Vault database, its automated backups, PITR snapshots, and any disposable restore-drill branches **must** live exclusively on BAA-covered infrastructure (e.g. Neon Scale with a signed BAA or PostgreSQL on a BAA-covered host). External object storage (Backblaze B2, myQNAPcloud) and RunPod workers remain strictly Tier 2 (coded, de-identified, encrypted) and never connect to the Identity Vault database.
- **Separate encryption keys & OpenBao mount (G8):** Provision a dedicated OpenBao Transit mount and KEK for the Identity Vault database, separate from the results-tier KEK and policy (`goliath-gateway.hcl`), so compromise or rotation of Tier-2 keys cannot unwrap Tier-1 vault DEKs.
- **Hard separation from results-tier & legacy databases:** Never apply `database/vault_schema/` to the results-tier database (`GoliathOmics_v2`) or the legacy read-only `GoliathOmics` database. Both `scripts/apply_identity_vault_schema.sh` and `01_omics_identity_vault.sql` refuse databases containing `omics_clinical` or protected database names. Never touch live production databases without explicit owner approval and a Neon backup branch.

## QNAP S3-compatible endpoint hardening & manual operator checklist (PR-E)

QNAP S3-compatible object storage used for raw reads (`FASTQ`/`BAM`/`CRAM`) is registered and enforced through the existing `omics/StorageLocation` Meta class (`database/schema/38_omics_storage_endpoint_hardening.sql`, no new `platform/*` classes) and `packages/methyldomain/methyl_domain/storage_endpoint_policy.py` as part of our HIPAA-aligned safeguards:

- **TLS-only (`verify-full`) with custom CA support:** `endpoint` must use `https://` (enforced by DB CHECK constraint and `validate_endpoint_policy`). Self-signed or internal enterprise QNAP certificates are verified via an explicit CA bundle path referenced by env-var name (`ca_bundle_env_var`, default `QNAP_S3_CA_BUNDLE`, or `GOLIATH_STORAGE_CA_BUNDLE`). Disabling TLS verification is refused.
- **Path-style addressing:** QNAP endpoints enforce `addressing_style = 'path'` (`s3={"addressing_style": "path"}` in `workers/methyl_worker/cloud_transfer.py`).
- **Credentials referenced by env-var or secret-file name only:** Per-environment least-privilege QNAP credentials are referenced solely by env-var name (`QNAP_S3_ACCESS_KEY_ID`, `QNAP_S3_SECRET_ACCESS_KEY`, or `QNAP_S3_CREDENTIALS_FILE` pointing to a mode-`0600` JSON/dotenv secret file) or GoliathApp `cfg.credential` / short-lived grant brokering. Secret values are never stored in git, deploy profiles, Meta, or logs.
- **Per-study bucket/prefix layout:** `study_prefix_template` (default `{study_code}/`) isolates objects by validated study code (`study_object_prefix`), rejecting path traversal.
- **Fail-closed PHI key-provider binding:** Endpoints with `data_classification = 'phi'` must have `require_client_side_encryption = true` and a non-empty `key_provider_ref` (enforced by DB CHECK constraint and `assert_phi_endpoint_encrypted`). `workers/methyl_worker/sample_archive.py` refuses to upload to a PHI-class endpoint unless an active PR-D `StorageKeySession` (`GLTHENC1` AES-256-GCM) is bound.

### Official verification script (`scripts/verify_storage_endpoint.py`)

Run in read-only dry-run mode (default) to verify TLS, credential presence by env-var/file name (never printing values), and vendor S3 API capabilities (`head_bucket`, versioning, Object Lock, SSE):

```bash
python3 scripts/verify_storage_endpoint.py \
  --endpoint-url https://<qnap-s3-host>:<port> \
  --bucket <bucket-name> \
  --location-code goliath-qnap-longterm \
  --key-provider-ref openbao-transit-primary \
  --study-code TST01
```

To verify end-to-end `GLTHENC1` ciphertext round-trip against a non-production staging bucket, pass `--write-probe` (writes a single tiny synthetic FASTQ under `_goliath_verify_probe/<study_code>/<uuid>.fastq`, verifies `GLTHENC1` header and round-trip SHA-256, and deletes **only** that probe object in a `finally` block). Never run `--write-probe` against production data prefixes without operator approval.

### Manual QNAP-side operator settings (outside code)

Because QNAP QuObjects / myQNAPcloud administration is managed outside this repository, the operator must apply and verify the following settings on the QNAP console before storing real study data:

1. **Bucket policy denying non-TLS (`aws:SecureTransport = false`):** Attach a bucket policy that explicitly denies `s3:*` on `arn:aws:s3:::<bucket>` and `arn:aws:s3:::<bucket>/*` whenever `aws:SecureTransport` is `false`.
2. **TLS certificate & cipher hygiene:** Configure a valid TLS certificate (CA-signed or internal PKI whose root CA is distributed via `QNAP_S3_CA_BUNDLE`) and disable plain HTTP listeners on the S3 service port.
3. **Bucket versioning:** Enable versioning on the study bucket so accidental overwrites or deletes remain recoverable during incident response.
4. **Object Lock / retention:** Enable S3 Object Lock (WORM retention in Governance or Compliance mode) where supported by the QNAP firmware/QuObjects version, matching the study's `omics/StorageRetentionPolicy`. Where Object Lock is unavailable on the QNAP tier, document the compensating backup/immutability control and verify `scripts/verify_storage_endpoint.py` output.
5. **Least-privilege per-environment access keys:** Create separate IAM/access keys per environment (`dev`, `staging`, `prod`) scoped exclusively to the target bucket and study prefix (`s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` restricted to probe/retention workflows, `s3:ListBucket` on that bucket only — never admin or cross-bucket keys), store them only in the environment's secret manager / `0600` secret file, and rotate on schedule.
6. **Server-side encryption & access logging:** Enable QNAP server-side encryption at rest (as defense-in-depth beneath PR-D client-side `GLTHENC1` encryption) and route S3 access logs to an isolated bucket/share unreachable by workers (S6/S8).
