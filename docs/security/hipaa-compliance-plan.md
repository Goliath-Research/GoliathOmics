# HIPAA compliance plan

**Status:** plan only. Nothing on this page is implemented yet unless the *Current state* section says so.
**Written:** 2026-12-07 (UTC), against GoliathOmics `main` at `33cf162`. Every GoliathOmics citation
below was re-checked against that commit.

GoliathOmics processes genomic samples for partner institutions that are HIPAA covered entities. This
plan says how GoliathOmics can do that compliantly, **at the lowest cost**: the preferred deployment
options keep PHI at the partner, so GoliathOmics' storage, database and compute vendors never hold PHI
and need no business associate agreement (BAA). It covers the deployment options, the data rules that
make them hold, and the work items in this repository.

**It builds on, and does not repeat, the parent plan:**
[GoliathApp enterprise security groundwork plan](https://github.com/Goliath-Research/GoliathApp/blob/fd3acef/docs/security/enterprise-security-groundwork-plan.md)
(GoliathApp PR #136, merged at `fd3acef`). Platform-wide capabilities come from GoliathApp first and
are cited by that plan's item numbers (**W1–W19**) and decision numbers (**D1–D9**): read-access audit
ledger (W8), MFA and step-up (W6, W7), break-glass (W9), incident log (W10), pluggable key provider and
field encryption (W11, W12), encrypted credentials (W13), retention and crypto-shredding (W14), ledger
anchoring (W15), sanitized errors and closed outputs (W16, W17), verified TLS (W3, W4), CI scanning (W1)
and backup and restore (W19). This page lists which of them GoliathOmics depends on and what it adds in
its own `omics/*` namespace. The answer to parent decision D1 follows from owner decision OD1 here.

## Ground rules

The parent plan's ground rules apply unchanged (Meta classes and objects, actions as class methods,
`platform/*` only by the God Architect, no JSON typing, UTC `*_at_utc` / `*AtUtc` timestamps, no
secrets, official scripts only). In addition:

- **New capabilities are `omics/*` Meta classes.** They subclass or reference `platform/*` classes and
  never change them. Ledgers stay ledger tables registered with `portal.sp_ledger_register`, the same way
  `omics_clinical.record_history` already is (`database/schema/20_omics_clinical_record_history.sql:176-190`).
- **Database changes** ship as idempotent files in `database/schema/` applied by the existing apply
  scripts; Omics bumps its pinned GoliathApp baseline (`.goliath/goliathapp_portal_baseline.ref`) to a
  GoliathApp commit that contains each W item it depends on.
- **Provider-neutral.** The results tier is "Neon or a similar managed PostgreSQL"; no item creates Azure
  or other cloud resources. Spending on paid tiers is an owner decision.
- **No real patient data** flows until [section 5](#5-before-real-patient-data-flows) is met for the
  chosen option. Test and CI data stay synthetic or public.
- This page names no partners or customers and invents no patient data or vendor terms. Vendor facts come
  from the input audit (checked 2026-12-07) and must be re-checked before any contract. Prices are not
  given: "owner to price". This is not legal advice.

## 1. Current state

### 1.1 What GoliathOmics inherits today

Everything listed as *implemented* in section 1.1 of the parent plan (OIDC with PKCE, layered RBAC,
session timeouts, hash-chained append-only ledgers, electronic signatures, worker enrollment and
session tokens, workers never connecting to PostgreSQL). None of the parent W items is implemented yet,
so every parent gap is also an Omics gap. Omics adds `omics.clinical.read` / `omics.clinical.write`
permissions on its semantic methods (`src/goliath_omics/semantic/catalog.py:296-491`) and its own
append-only clinical history ledger (`database/schema/20_omics_clinical_record_history.sql`).

### 1.2 Omics-specific state

| Area | What the code shows | Gap |
|------|---------------------|-----|
| Patient code and identifiers | `portal."Patients"` holds `Name` (NOT NULL, `varchar(50)`), `Sex`, `YearBorn`, `Race`, `Ethnicity`, `ExternalID` (`varchar(64)`) in plaintext (`database/schema/01_portal_clinical_schema.sql:119-129`). Per the owner, **`Name` never holds a person's name: it holds the institution-assigned patient code.** Nothing in the code says so: the Meta field and the semantic attribute are both labelled `name` (`src/goliath_omics/seed/meta_classes.py:95-115`, `src/goliath_omics/semantic/catalog.py:81`), the value also becomes the object's `Label` (`database/schema/11_omics_meta_semantic_writes.sql:120`), and create and update accept any text (`11_omics_meta_semantic_writes.sql:384-445`). The only documented use of `ExternalID` is the public-archive donor accession for ENA imports (`docs/operators/ena-public-samples.md:12`); for partner data it is undocumented. `portal."Samples"` holds `Age` (no 90+ cap), `Height`, `Weight`, `BMI`, `Stage` and a plain foreign key `PatientID` (`:176-189`, FK at `database/schema/03_legacy_cross_schema_fks.sql:263`). Import staging keeps raw rows in `portal."SampleImportRow"."RawJson"` / `"CanonicalJson"` (`01_portal_clinical_schema.sql:161-174`). A per-disease field contract table exists (`portal."DiseaseFieldContract"`, `:42`). | The `name` label invites real names and nothing rejects one or an MRN, SSN, phone number or date; `ExternalID` purpose undocumented; no attestation that codes are random; no Safe Harbor constraints; no minimum-necessary review. |
| Permanent history | `omics_clinical.record_history` copies whole rows (`to_jsonb(OLD)` / `to_jsonb(NEW)`) of `Patients`, `Samples` and the other clinical tables on every change, plus a baseline of every existing row (`20_omics_clinical_record_history.sql:33-34,76-79,119-122,157-159`). The Meta cutover flags and one-time backfill copy clinical rows into `"Meta"."ObjValues"` (`database/schema/10_omics_meta_clinical_classes.sql:9-24`, `database/schema/12_omics_meta_backfill_api.sql:1`), whose history is append-only. | Any identifier written now stays readable in two append-only histories. |
| Identifiers in genomic files | `sampleId` is any non-empty string from an explicit list or cohort CSV (`packages/methylvalidation/methyl_validation/sample_prep_planner.py:310-316`). It becomes the sample directory (`/work/samples/{sample_id}`, `workers/methyl_worker/giraffe_runner.py:335`), the worker scratch directory name (`packages/methylutils/methyl_utils/local_align.py:37-41`), the BAM read group and sample (`giraffe_runner.py:114-122`, `workers/methyl_worker/methylgrapher_wgbs_runner.py:1452-1463`) and the archive manifest (`workers/methyl_worker/sample_archive.py:364-378`). FASTQ file names and read headers are passed through unchanged. | No coded-ID rule, no file renaming, no header rewrite. |
| Worker outputs | Pydantic models with `extra="forbid"`, but every output carries free-text `stdout_tail` (last 500 characters of tool output) and `domainSample: Any` (`workers/methyl_worker/task_models/base.py:12-30`, `workers/methyl_worker/collectors.py:86,100,392,441`). Failures send `str(exc)` on three paths (`workers/methyl_worker/runner.py:241-272`). Action logs are appended under the sample directory (`workers/methyl_worker/action_run_log.py:74-76,106-131`). | No output allow-list, no egress check; unsanitized errors reach append-only run history (parent W16, W17). |
| Database login | The `goliath-test` profile sets `gateway.db_login` to `owner` (`deploy/targets/goliath-test.json:22`); `scripts/deploy_target.sh:442-473` then logs the gateway in as the database owner. The stated reason is that the gateway needs DDL (`docs/deploy-targets.md:64`). | Gateway is not least privilege. |
| Database TLS | The profile uses `sslmode` `require` (`deploy/targets/goliath-test.json:57`); `scripts/deploy_target.sh:417,919` defaults to `require` and passes it to the gateway. `scripts/apply_domain_schema.sh:27` and `scripts/import_ena_public_samples.py:56` default to `prefer`; `scripts/sync_cfg_profiles_and_action_catalog.py:74-78` falls back to `prefer`. CI already runs PostgreSQL with TLS and `verify-full` (`.github/workflows/pr.yml:250-251`). | No certificate verification outside CI. |
| Clinical reads | Semantic list methods check `omics.clinical.read` (`catalog.py:296-407`) but nothing records who read which subject or sample. | Needs parent W8. |
| Consent and data use | No consent, DUA or permitted-use record in the schema or semantic catalog. | Missing. |
| Erasure | No erasure path; history is append-only by design. | Needs parent W14 plus Omics wiring. |
| Remote access to workers | RunPod pods keep `sshd` and Jupyter running (`deploy/runpod/keepalive.sh:5`). | No recorded, approved remote-admin sessions. |
| CI security scanning | `.github/workflows/pr.yml` has no CodeQL, dependency audit, secret scanning or SBOM. | Mirror parent W1. |
| Intent in docs | PHI stays inside the host institution firewall; year-one work uses de-identified or public data (`docs/research/florida-community-access-partnership-brief.md:294`, `docs/research/GoliathOmics_Education_Addendum.md:128`). | Not enforced by code. |

### 1.3 External storage inventory

| Store | What lands there today | How workers reach it | TLS | Access logging used | Integrity | BAA (checked 2026-12-07) |
|-------|-----------------------|----------------------|-----|---------------------|-----------|--------------------------|
| Backblaze B2 (new-data bucket) | FASTQ, QC JSON, H5 and the archive manifest when it is the sample destination (`workers/methyl_worker/sample_archive.py:100-180,296-378`) | Long-lived bucket keys injected into every RunPod pod from RunPod secrets (`deploy/runpod/upsert_worker_template.py:63-64`), kept in a node-local `secrets.env` (`deploy/runpod/README.md:42`) | HTTPS configured; `http://` endpoints also accepted (`packages/methyldomain/methyl_domain/platform_storage.py:24-30`) | None | MD5 in object metadata; SHA-256 compared only when the provider returns one (`workers/methyl_worker/cloud_transfer.py:222-255`, `sample_archive.py:162`) | Offered to covered entities; availability to a business associate unverified |
| RunPod global volume `/work` | FASTQs until archived, trimmed FASTQs, QC JSON, H5, action logs, manifests, references, release trees (`workflow_engine/contract/SamplePrepFlow.md:176-178`, `deploy/runpod/README.md:9-23`) | Mounted read-write by every pod; files world-readable because the volume ignores permission bits (`deploy/runpod/README.md:9`) | Provider-internal | None documented or used | None beyond the archive MD5 | Only at a spend of at least USD 3,000 per month |
| RunPod container-local disk | Staged FASTQs, BAMs, tool temp files (see 1.4) | Local to one pod | n/a | None | None | As RunPod |
| myQNAPcloud (long-term, hot and cold) | Archived sample objects when it is the destination | Long-lived keys from RunPod secrets (`upsert_worker_template.py:65-66`) | HTTPS configured | None | As B2 | Unverified |
| Customer S3 / Azure Blob FASTQ sources | Raw FASTQs (read only) | Credentials in the task's typed source; non-vault auth modes carry concrete keys (`workers/methyl_worker/fastq_source.py:222-270`, `packages/methyldomain/methyl_domain/storage_secrets.py:223-249`) | HTTPS for Azure (`cloud_transfer.py:156-159`); S3 as configured | Customer-side, if enabled | Size and mtime | Customer-owned; not checked by the audit |
| Neon PostgreSQL | All clinical tables, Meta objects and histories, workflow runs | Gateway and portal only | `require` (see 1.2) | Provider-side only | Ledger hash chains | Scale plan only |
| Vultr (gateway host) | Task payloads, gateway logs | Workers over HTTPS through nginx (`docs/deploy-targets.md:122`) | TLS at nginx | Server logs | n/a | Offered |
| Cloudflare | Not referenced by any deploy script or profile in this repository | — | — | — | — | Enterprise plan only |

### 1.4 BAM locality: confirmed control, with gaps

**Control (confirmed).** BAMs are temporary and never leave the align worker's local disk. The BAM
directory is always under the worker-local scratch root (`packages/methylutils/methyl_utils/local_align.py:26-46`);
worker start refuses a scratch root on the shared `/work` mount (`scripts/check_local_scratch.sh:53-57`);
the BAM chain is hard-pinned to the align worker and ends with `sample.delete_bam`
(`workflow_engine/contract/SamplePrepFlow.md:5,35-50`), which removes the directory
(`local_align.py:66-73`); neither `sample_archive.py` nor `h5_upload.py` uploads BAMs. The only persisted
raw artifact is the FASTQ; the persisted derived artifacts are QC JSON, H5 and manifests.

**Gaps:**

- The `/work` guard runs only in the start script. The Python resolver accepts any `METHYL_LOCAL_TMP` or
  `TMPDIR` (`local_align.py:26-34`), so a worker started another way could put BAMs on shared storage.
- A pod that dies mid-sample leaves the BAM until the boot sweep (72 hours by default, and `0` disables
  it; `check_local_scratch.sh:16-20`) or until the container is replaced.
- BAMs and staged FASTQs are plaintext on the scratch disk, and the directory name contains the sample ID
  slug (`local_align.py:37-41`). Deletion is `rmtree`, not a secure erase.
- On RunPod the scratch disk is provider hardware, so RunPod transiently holds every BAM: they fall under
  the same tier rules as the FASTQ they came from.

Work item O6 closes these.

### 1.5 Corrections to the input audit

The input audit (read-only, 2026-12-07, GoliathOmics `33cf162`) was checked claim by claim. Most claims
hold. These did not, or needed narrowing or widening:

| Audit claim | What the code shows |
|-------------|---------------------|
| `Patients` holds `Name` … in plaintext (read as patient names) | Corrected by the owner: `Name` holds the **institution-assigned patient code**, never a person's name. The real gaps are that the field is labelled `name` in Meta and the semantic catalog, and that no validation rejects a value that looks like a name, MRN, SSN, phone number or date (section 1.2). Whether the code is de-identified under 164.514(c) depends on how the institution assigns it, which is why O23 requires an attestation. |
| Failure path `runner.py:262-270` submits `str(exc)` | Three paths, `runner.py:241-272`: operator stop sends `fail_task` with the exception text appended; schema validation sends `fail_task` with `str(exc)` (Pydantic messages can echo input values); any other exception is submitted as a **result** with output `{"error": str(exc)}`, a raw dictionary that bypasses the `extra="forbid"` output models. |
| `record_history` full before/after copies at `:35-47` | Columns at `:33-34`; whole-row copies in the trigger at `:76-79` and as a baseline of every existing row at `:157-159`, for the tables at `:119-122`. |
| (Not in the audit) | The Meta dual-write flags and the one-time backfill copy clinical rows, including patients, into `"Meta"."ObjValues"` and so into its append-only history (`10_omics_meta_clinical_classes.sql:9-24`, `12_omics_meta_backfill_api.sql:1`). |
| Only Neon `sslmode=require` | Also the deploy driver defaults to `require` and passes it to the gateway (`scripts/deploy_target.sh:417,919`); three scripts default or fall back to `prefer` (see 1.2). Whether the deployed gateway accepts `require` depends on the pinned GoliathApp wheel (the parent plan says the Python clients at `fd3acef` refuse anything below `verify-ca`); verify on the gateway host. |
| Uploads go to "Backblaze B2 / RunPod `/work` and myQNAPcloud" | `archive_sample` uploads from `/work` to one typed destination (`file`, `s3` or `azure_blob`; `packages/methyldomain/methyl_domain/sample_storage.py:41-59`); `/work` is the shared working volume, not an archive target. Not in the audit: **every pod holds long-lived B2 and long-term storage keys** (`deploy/runpod/upsert_worker_template.py:63-66`), `/work` is read-write and world-readable for every pod (`deploy/runpod/README.md:9`), and `http://` storage endpoints are accepted (`platform_storage.py:24-30`). |
| Worker client optional pinned CA `client.py:104-120` | Pinning is `materialize_gateway_ca_file` and `gateway_ssl_context` at `workers/methyl_worker/client.py:78-130`. The Omics worker's own default gateway URL is `http://localhost:8080/v1` (`workers/methyl_worker/platform_env.py:60`). |
| BAMs stay on worker-local scratch | Confirmed, with the gaps in 1.4. FASTQs and action logs sit on shared `/work` until archive and clean-up (`SamplePrepFlow.md:178`, `action_run_log.py:74-76`). |
| No CI security scanning in Omics | Confirmed. CI does already verify PostgreSQL TLS (`pr.yml:250-251`). |

## 2. Deployment options

Cost is a key constraint: BAA-covered tiers of storage, database and compute are much more expensive
than the tiers in use today. The options are listed from preferred and cheapest to most expensive.

!!! warning "Three statements that hold for every option"
    1. **Encryption alone does not remove the BAA requirement.** HHS guidance says a cloud service
       provider that creates, receives, maintains or transmits electronic PHI is a business associate
       even if the data is encrypted and the provider holds no key
       ([HHS: Guidance on HIPAA and cloud computing](https://www.hhs.gov/hipaa/for-professionals/special-topics/health-information-technology/cloud-computing/index.html)).
       Encryption, hashing and logging are added on top of de-identification, never instead of it.
    2. **Expert Determination (45 CFR 164.514(b)(1)) is the evidence that genomic data outside the
       partner is not PHI.** Raw reads can identify a person even after bisulfite conversion, and Safe
       Harbor's identifier list does not address that. Clinical fields in the results tier use Safe Harbor
       (164.514(b)(2)) plus coded IDs (164.514(c)); the results tables are also reviewed in the
       determination ([section 3.4](#34-results-tier)).
    3. **If any file or row held by a provider is PHI, that provider is a business associate and requires
       a BAA.** The controls below are designed to prevent and detect that; a healthcare privacy attorney
       should confirm the chosen model before real patient data flows (OD2).

### Option 1 — on-premises workers (preferred, cheapest)

GoliathOmics workers run on the partner institution's servers and read samples from the partner's own
storage. PHI and raw FASTQs never leave the covered entity. Goliath's external storage vendors never hold
PHI. The Goliath-hosted platform (gateway, results database, portal) coordinates the work and keeps only
coded results.

Conditions:

- **(a) Only coded data flows back.** Everything that leaves the partner for the Goliath-hosted platform
  — task claims and results, heartbeats, worker enrollment, deploy and Rollouts reports, log lines, file
  paths, error strings, QC values and any derived file — carries only partner-assigned random codes and
  no identifiers. Enforced by the output allow-list and sanitized errors (O4), coded-ID validation (O5)
  and an egress check on the worker and the gateway (O9). Partner firewall rules allow the workers to
  reach only the gateway and the release download host.
- **(b) Remote administration.** If Goliath staff administer those workers remotely and could reach PHI,
  the partner will likely require Goliath to sign **the partner's BAA**: one agreement with the
  institution, not BAAs with storage vendors. Remote administration is least privilege and logged
  (O17): partner-approved, time-boxed sessions through the partner's own access path, named accounts with
  MFA, an admin role that manages the worker service but cannot read partner storage, sessions recorded
  by the partner, file transfer off-site disabled, and no PHI copied to any Goliath system.
- Raw FASTQs, BAMs and per-CpG H5 matrices stay on partner storage. If a study needs per-CpG matrices
  centrally, they leave only under the results-tier rules and an Expert Determination that covers them.
- If the partner instead sends FASTQs to Goliath, that is Option 2.

### Option 2 — honest broker sends coded, de-identified FASTQs

The partner (covered entity) keeps identities and the code map and sends only coded, de-identified FASTQs
plus minimum-necessary clinical fields. GoliathOmics never receives PHI, so no BAAs with storage or
database vendors. This relies on an Expert Determination that the FASTQs and derived files, as prepared
and under the stated conditions, carry a very small re-identification risk. GoliathOmics enforces it
technically: the partner-run export tool and the Goliath intake gate (O8) apply random UUID file names,
read-header rewrite, client-side encryption and hashing, and reject anything with identifiers;
platform-brokered access and provider access logs monitor every read and write (workstream S); DUAs are
tracked per study (O12).

### Option 3 — Goliath-held identity vault, de-identified external storage

GoliathOmics holds identities in a small identity vault on BAA-covered infrastructure (Neon Scale plan,
or PostgreSQL on Vultr with a BAA; OD4) as a business associate of the partner. External storage gets
only de-identified, encrypted data backed by an Expert Determination, so storage needs no BAA. Needs the
customer BAA and the vault-host BAA.

### Option 4 — full PHI with BAAs everywhere (most expensive)

Every vendor that holds or processes the data signs a BAA: database (Neon Scale), compute (RunPod at a
spend of at least USD 3,000 per month), object storage (B2 availability to a business associate
unverified), long-term archive (QNAP unverified, likely replaced), gateway host (Vultr) and Cloudflare
(Enterprise) if it is ever put in front of the portal.

### Comparison

| | Option 1 on-prem workers | Option 2 honest broker | Option 3 Goliath vault | Option 4 full PHI |
|---|---|---|---|---|
| Where PHI lives | Partner only | Partner only | Partner and the Goliath vault | Everywhere |
| Goliath's HIPAA role | Likely business associate of the partner if remote admin can reach PHI; otherwise attorney to confirm | Not a business associate if it never receives PHI; attorney to confirm | Business associate | Business associate |
| BAAs needed | At most one: the partner's BAA | None with vendors; DUA with the partner | Customer BAA plus vault-host BAA | Customer BAA plus every vendor |
| Evidence that Goliath-held data is not PHI | Coded IDs and Safe Harbor fields; Expert Determination only for genomic matrices that leave the site | Expert Determination for FASTQ and derived files; Safe Harbor for clinical fields | As Option 2 for tier 2 | n/a |
| Cost implications (owner to price) | Partner-site servers with GPUs, supplied by the partner or by Goliath; Goliath HIPAA program if a BAA is signed; current storage tiers | Expert Determination engagement; DUA legal work; current storage tiers | Option 2 costs plus one BAA-covered database tier and the HIPAA program | BAA tiers for every vendor; highest |

### Work items per option

| Item | Opt 1 | Opt 2 | Opt 3 | Opt 4 |
|------|-------|-------|-------|-------|
| O1–O7, O9–O15, O21–O23 (hygiene, coded IDs, results tier, egress, reads, consent, patient-code validation and attestation) | Yes | Yes | Yes | Yes |
| O8 FASTQ and derived-file preparation | For anything that leaves the site | Yes | Yes | Recommended |
| O16 on-prem worker profile, O17 remote-admin sessions | Yes | — | — | — |
| O18 identity vault | — (partner holds the map) | — (partner holds the map) | Yes | Yes |
| S1–S10 external storage workstream | For Goliath-hosted stores that receive coded results | Yes | Yes | Yes (still required for audit) |
| O19 erasure, O20 restore drill | Yes | Yes | Yes | Yes |

## 3. Data rules

Below, **tier 1** is wherever PHI may be (the partner in Options 1–2; also the Goliath vault in Option 3;
everything in Option 4). **Tier 2** is everything else: the Goliath-hosted platform, the results tier and
external storage. Tier 2 holds only coded, de-identified data.

### 3.1 Coded IDs

- Study subject and sample codes are random (cryptographically secure generator), never derived from PHI
  (no hash or transformation of a name, record number, `ExternalID`, `SampleName` or date), and not
  otherwise translatable to the individual (164.514(c)). In Options 1–2 the partner assigns them and
  keeps the map; Goliath never receives the map or the mechanism. In Option 3 the vault assigns them.
- The institution-assigned patient code held today in `Patients.Name` is such a code. It is relabelled
  "Patient Code" (O21), validated so that names, MRNs, SSNs, phone numbers and dates are rejected (O22),
  and accepted only from institutions that attest their codes are random and not derived from
  identifiers (O23).
- These codes are the only identifiers in paths, object keys, BAM headers, manifests, log lines, task
  payloads, results and errors (O5).

### 3.2 FASTQ and derived outputs (QC JSON, H5, manifests)

The FASTQ is the only persisted raw artifact; QC JSON, H5 and manifests are the persisted derived ones.
The same rules apply to all of them whenever they are stored outside the partner:

- **Random UUID names.** Each file is renamed to a randomly generated UUID (version 4), not derived from
  the sample, the patient or the original file name. The map from original name to UUID stays in tier 1
  only (the partner in Options 1–2, the vault in Option 3).
- **No identifiers or dates in storage paths, prefixes or object metadata.** Keys look like
  `<study code>/<UUID>.<kind>`; provider metadata holds only the content hash and format version. Dates
  needed for operations live in the platform's own ledgers, not in keys or metadata.
- **Read-header rewrite.** Before upload the worker or export tool rewrites every FASTQ read header to a
  neutral counter (mates keep the same counter), removing instrument, run number, flow cell, lane, tile
  and x/y coordinates, index sequences and any comment, all of which could link to a sequencing run sheet.
  Quality lines' optional repeated header is emptied.
- **Allow-listed content in derived files.** QC JSON fields and H5 attributes follow a closed allow-list:
  no free text, no source paths, no read names, no original file names, no dates other than the
  platform's own processing time where required.
- **Client-side encryption before upload** with a data key from the platform key provider (S4), and
  **SHA-256 recorded at upload** of both plaintext and ciphertext (S5).
- **Potentially identifying.** Reads may identify a person even after bisulfite conversion, and per-CpG
  matrices can carry some genotype information. FASTQs, BAMs and H5 matrices are treated as potentially
  identifying unless an Expert Determination concludes otherwise for that file kind and its conditions.
  Until then they stay in tier 1.

### 3.3 BAM control

BAMs are temporary, are created only on the align worker's local disk, are never uploaded and are deleted
at the end of the sample (section 1.4). This becomes a stated, tested control in O6. In Option 1 that
disk is the partner's server; in Options 2–3 it is the compute provider's, so BAMs inherit the tier of the
FASTQ they came from.

### 3.4 Results tier

What Goliath persists — per-sample results (QC metrics, cell-type proportions, summary and classifier
scores, and per-CpG matrices where a study needs them) and minimum-necessary clinical fields — goes to a
cloud store: Neon or a similar managed PostgreSQL for rows, an object store for matrices. **That store
needs no BAA only if everything in it is de-identified:**

- **Keyed by partner-assigned random codes** (164.514(c)), with the map kept by the partner (section 3.1).
- **Clinical fields meet Safe Harbor:** dates are year only (no birth, collection or diagnosis dates);
  ages over 89 are aggregated as "90 or older"; no geography below state; no names, record numbers,
  account numbers, contacts, device or other identifiers. `Height` and `Weight` are kept only if a study
  needs them (otherwise BMI); `Stage` and receptor status are covariates.
- **Enforced by schema constraints and an intake validator** (O7): typed columns with enums and ranges
  (age 0–90 where 90 means 90 or older, year columns only, no free-text clinical columns), and
  `omics/ResultsIntake.Validate`, which checks every incoming row against the per-disease field contract
  (extending `portal."DiseaseFieldContract"`) and refuses the whole batch on any failure.
- **Reviewed in the Expert Determination.** Safe Harbor also requires no actual knowledge that the
  remaining data could identify a person, and genomic results change that picture, so the expert reviews
  the result tables too. Genome-wide per-CpG values can carry limited genotype information at CpGs that
  overlap common SNPs; cell-type proportions and summary scores are low risk. O15 masks or flags
  SNP-overlapping CpGs (against a common-variant reference list) before matrices enter the results tier,
  and stores per-CpG matrices only for studies that need them.
- **Any row that fails these rules makes the holding provider a business associate requiring a BAA.**
  The validator refuses such rows at write time, a scheduled scan (S9) re-checks stored data, and a hit
  opens a `platform/SecurityIncident` (W10) to remove the data and assess it as a possible breach.

## 4. Data flow

Monitoring points: **M1** read-access ledger (W8); **M2** storage grant and use ledger (S3); **M3**
provider or partner storage access logs (S6); **M4** key-release ledger (S4); **M5** reconciliation
(S7); **M6** export and intake gate records (O8); **M7** egress ledger (O9); **M8** remote-admin session
records (O17).

```mermaid
flowchart LR
  subgraph P["Partner institution - covered entity - holds all PHI"]
    PID["Identities and code map - never leave"]
    PST["Partner storage - raw FASTQ"]
    PW["Option 1 on-prem worker - BAM on local disk only"]
    PEG["Egress check - M7"]
    PHB["Option 2 export tool - UUID names, header rewrite, encrypt, hash - M6"]
  end
  subgraph V["Option 3 only - BAA-covered Goliath vault"]
    VAULT["Identity vault - identifiers, code map, consent"]
  end
  subgraph G["Goliath-hosted platform - coded IDs only"]
    HOST["Platform host and portal - M1"]
    RES["Results tier - Neon or similar - Safe Harbor fields, partner codes"]
    GW["Gateway - task payloads, results, error codes"]
    BRK["StorageGrant broker - M2"]
    KP["KeyProvider - key releases M4"]
    LED["Append-only ledgers"]
    REC["Reconciliation - M5 - opens SecurityIncident"]
  end
  subgraph X["External storage and compute - no BAA - coded, de-identified, encrypted only"]
    RW["RunPod workers - BAM on container disk only"]
    B2["Backblaze B2"]
    WORK["RunPod volume work"]
    QN["myQNAPcloud archive"]
  end
  USER["Authorized user"] -->|"MFA and step-up"| HOST
  ADM["Goliath administrator"] -->|"Option 1 partner-approved recorded session - M8"| PW
  HOST --> RES
  HOST -.->|"Option 3 step-up re-identification"| VAULT
  PST -->|"partner-local read - partner logs M3"| PW
  PW --> PEG
  PEG -->|"pull tasks, return coded results and error codes"| GW
  PST --> PHB
  PHB -->|"presigned PUT - M2 and M3"| B2
  GW -->|"validated results"| RES
  BRK -->|"grant per task"| GW
  RW -->|"pull tasks over HTTPS"| GW
  RW -->|"presigned GET or PUT - M2 and M3"| B2
  RW -->|"mounted - M4 only"| WORK
  RW -->|"presigned PUT - M2"| QN
  RW -->|"data key per task - M4"| KP
  B2 -.->|"server access logs - M3"| LED
  BRK --> LED
  KP --> LED
  HOST --> LED
  PEG -.->|"egress records - M7"| LED
  LED --> REC
```

Where a store has no provider log (RunPod volumes today, myQNAPcloud until verified), the only monitoring
point is M4: objects there are ciphertext, and every decryption needs a data key released by the
platform and recorded. That records every *usable* read, not every byte read (S8).

## 5. Before real patient data flows

| Condition | Opt 1 | Opt 2 | Opt 3 | Opt 4 |
|-----------|-------|-------|-------|-------|
| Healthcare privacy attorney has confirmed the model (OD2) | Yes | Yes | Yes | Yes |
| Parent W1, W3, W4, W8, W10, W16, W17 merged and pinned | Yes | Yes | Yes | Yes |
| Parent W6, W7, W11, W12, W13, W14, W19 merged and pinned | Recommended | Yes | Yes | Yes |
| O1–O7, O9–O15, O21–O23 done; every institution has an active code attestation | Yes | Yes | Yes | Yes |
| O16, O17 done; partner BAA signed if remote admin can reach PHI | Yes | — | — | — |
| O8 and S1–S10 done for every store that receives data | Results stores only | Yes | Yes | Yes |
| Expert Determination covers every file kind stored outside the partner (OD3) | Only if matrices leave | Yes | Yes | — |
| DUA per study signed | Yes | Yes | Yes | Yes |
| Customer BAA; vault-host BAA | — | — | Yes | Yes, plus every vendor |
| Non-code items in section 8 | Yes | Yes | Yes | Yes |

## 6. Risks ranked

Ranked by likelihood × impact, and by how hard the gap is to fix once real data exists. Anything that
writes into an append-only history (R1, R5) must be fixed before data, not after.

| # | Risk | Rank | Why | Fixed by |
|---|------|------|-----|----------|
| R1 | Patient code field labelled `name` and `ExternalID` undocumented, with no validation, copied into two append-only histories | Critical | One real name, MRN or date typed into either field is permanent without purging history, and makes the results store hold PHI | O21, O22, O23, O11; W12, W14 |
| R2 | Identifiers in file names, paths, BAM headers, FASTQ read headers, manifests and logs | Critical | Makes the receiving provider a business associate without a BAA | O5, O8, S9 |
| R3 | Genomic data is identifying; no determination | Critical | Tier 2 would hold PHI | OD3, O8, O14, O15 |
| R4 | Free-text errors, `stdout_tail` and `domainSample: Any` leave the worker | High | Leaks identifiers from partner sites into append-only history | O4, O9; W16, W17 |
| R5 | Clinical fields not constrained to Safe Harbor | High | One non-compliant row makes the results store a business associate | O7, O10 |
| R6 | Long-lived storage keys on every pod; shared `/work` world-readable by all pods | High | One compromised pod reads or deletes everything | S3, S8 |
| R7 | No access logging or reconciliation on any store | High | "Every read and write monitored" unmet; breach scoping impossible | S6, S7 |
| R8 | Gateway logs in as the database owner | High | Owner can disable ledger triggers | O1 |
| R9 | Unverified database TLS; `http://` storage endpoints accepted | High | Silent interception | O2, S2; W3, W4 |
| R10 | Uncontrolled remote access to workers (`sshd`, Jupyter) | High in Option 1 | Staff access to partner PHI without approval or record | O16, O17 |
| R11 | No read audit on clinical data | Medium | 164.312(b); breach scoping | O13; W8 |
| R12 | BAM locality enforced only at start-up; leftovers after crashes | Medium | BAMs on shared or long-lived storage | O6 |
| R13 | No consent or DUA tracking | Medium | Processing outside the permitted purpose | O12 |
| R14 | No erasure path compatible with append-only history | Medium | Cannot honour deletion or withdrawal | O19; W14 |
| R15 | MD5-only integrity; no immutability | Medium | Tampering undetectable | S5 |
| R16 | No CI security scanning in Omics | Medium | Vulnerable dependencies and committed secrets | O3; W1 |
| R17 | No risk analysis, policies, officers, training or breach procedure | Medium | Compliance cannot be shown | Section 8 |

## 7. Phased work items

Sizes follow the parent plan: **S** = one SQL file or one module plus tests; **M** = SQL plus worker or
deploy changes and end-to-end tests; **L** = cross-cutting, with a migration and verification functions.
Every item ships tests in CI and updates the relevant docs page.

```mermaid
flowchart LR
  subgraph PA["Phase A - hygiene"]
    O1["O1 Gateway least privilege"]
    O2["O2 Verified DB TLS"]
    O3["O3 CI scanning"]
    O4["O4 Output allow-list"]
    O5["O5 Coded IDs"]
    O6["O6 BAM locality"]
  end
  subgraph PB["Phase B - de-identification and results tier"]
    O7["O7 Results-tier constraints"]
    O8["O8 FASTQ and derived-file preparation"]
    O9["O9 Egress check"]
    O10["O10 Minimum necessary"]
    O11["O11 Field encryption and history"]
    O12["O12 Consent and DUA"]
    O13["O13 Clinical read audit"]
    O14["O14 Determination record"]
    O15["O15 SNP-overlapping CpGs"]
    O21["O21 Patient Code label"]
    O22["O22 Code validation"]
    O23["O23 Code attestation"]
  end
  subgraph PC["Phase C - on-prem workers"]
    O16["O16 On-prem worker profile"]
    O17["O17 Remote-admin sessions"]
  end
  subgraph PD["Phase D - Option 3 only"]
    O18["O18 Identity vault"]
  end
  subgraph PE["Phase E - external storage"]
    S1["S1 Inventory"]
    S2["S2 TLS only"]
    S3["S3 Brokered access"]
    S4["S4 Client-side encryption"]
    S5["S5 Integrity and lock"]
    S6["S6 Provider logs"]
    S7["S7 Reconciliation"]
    S8["S8 Unlogged stores"]
    S9["S9 Content scan"]
    S10["S10 Retention"]
  end
  subgraph PF["Phase F - erasure and operations"]
    O19["O19 Erasure"]
    O20["O20 Restore drill"]
  end
  O4 --> O9
  O5 --> O9
  O5 --> O8
  O14 --> O8
  O10 --> O7
  O21 --> O22
  O22 --> O7
  O12 --> O23
  O10 --> O11
  O9 --> O16
  O16 --> O17
  S1 --> S3
  S3 --> S6
  S3 --> S7
  S6 --> S7
  S4 --> S8
  S4 --> S10
  O11 --> O19
  S10 --> O19
  O19 --> O20
```

### Phase A — hygiene

**O1. Gateway runs as `goliath_gateway`, never the database owner** — size M. Depends on: nothing.

- Scope: find the DDL the gateway performs at runtime (the reason in `docs/deploy-targets.md:64`) and
  move it into schema apply, which keeps running as the owner. Set `gateway.db_login` to `gateway_role`
  in every profile; `scripts/deploy_target.sh` refuses `owner` for any target that holds real data.
- Acceptance: the deploy dry-run test shows `db_login=gateway_role`; CI runs the SamplePrep fixture with
  the gateway as `goliath_gateway`; `owner` on a real-data target fails the deploy with a clear message.

**O2. Verified database TLS everywhere** — size S. Depends on: W3 for the platform host.

- Scope: profiles use `sslmode` `verify-full` with a CA bundle path; `scripts/deploy_target.sh` defaults
  to `verify-full` and passes the CA to the gateway; `apply_domain_schema.sh`,
  `import_ena_public_samples.py` and `sync_cfg_profiles_and_action_catalog.py` default to `verify-full`
  and refuse `disable`, `allow`, `prefer` and `require`.
- Acceptance: tests per script for accepted and refused modes; `scripts/test_deploy_target.sh` asserts
  `verify-full`.

**O3. CI security scanning** — size S. Depends on: W1 (reuse its configuration and allow-list format).

- Scope: CodeQL for Python, Dependabot for pip, Docker and GitHub Actions, `pip-audit`, secret scanning
  with push protection, and an SBOM per release bundle and worker image (also needed by partner sites in
  Option 1 to vet what they run).
- Acceptance: as W1; the SBOM is attached to each `goliathomics-*` release.

**O4. Worker output allow-list and sanitized errors** — size M. Depends on: W16, W17.

- Scope: remove `stdout_tail` from `ActionOutputBase` and the collectors; replace `domainSample: Any`
  with a closed typed model; every text field declares an enum, pattern or maximum length. All three
  failure paths in `runner.py:241-272` send an error code from the `platform/wf/ErrorCode` catalog (W16)
  and never `str(exc)`; the catch-all path stops submitting a raw dictionary. Tool output and exception
  text stay in the worker-local log. The manifest's free-text `reject_reason` (`sample_archive.py:369`)
  becomes a code.
- Acceptance: an exception whose message contains a synthetic identifier never appears in a submitted
  payload; the task schema export check fails on any open schema or unbounded text field without a
  recorded exemption.

**O5. Coded IDs only** — size M. Depends on: nothing (assignment comes from the partner or O18).

- Scope: one format for subject and sample codes (prefix plus random base32, fixed length), validated by
  the planner (`sample_prep_planner.py:310-316`) and every task model that takes a `sampleId`; codes are
  the only values in paths, scratch directory names, BAM `@RG` `ID` / `SM` / `PU`, manifests, log lines
  and object keys. Free-text sample names are refused.
- Acceptance: a non-conforming `sampleId` is refused before any file is touched; a test BAM header and
  scratch path contain only the code.

**O6. BAM locality as a tested control** — size S. Depends on: nothing.

- Scope: `local_tmp_root` refuses a root on the shared work mount (the same check as
  `check_local_scratch.sh`), so every entry point is covered; a pinned task that loses its worker
  triggers BAM clean-up on next boot regardless of age, and the stale sweep cannot be disabled on
  real-data targets; scratch directory names use the code only; the align and archive actions declare in
  their action metadata that BAM is a non-exportable file kind, and the archive and upload code refuses
  it. Where the host supports it, scratch sits on an encrypted local volume.
- Acceptance: tests show a scratch root under `/work` refused from Python; an archive of a directory
  containing a BAM refuses the BAM; a simulated crash leaves no BAM after the next boot.

### Phase B — de-identification and results tier

**O7. Results-tier constraints and intake validator** — size M. Depends on: O10.

- Meta: extend the per-disease field contract (`portal."DiseaseFieldContract"`, exposed as
  `omics/ClinicalFieldContract`) with `SafeHarborCategory` (enum: `year_only`, `age_capped_90`,
  `state_or_coarser`, `categorical`, `numeric_measure`, `not_allowed`) and `RequiredByStudy`. Class
  `omics/ResultsIntake` with method `Validate` (called for every write to the results tier) and a gate
  ledger of accepted and refused batches (counts and reasons, no values).
- Scope: schema constraints on the results tables (enums, ranges, year-only columns, age 0–90 with 90
  meaning 90 or older, no free-text clinical columns); the patient code and `ExternalID` pass O22's
  validation.
- Acceptance: a batch containing a full date, an age of 93, a sub-state location or a name-like value is
  refused whole; the refusal is recorded; all fields are typed form fields.

**O8. FASTQ and derived-file preparation** — size L. Depends on: O5, O14.

- Meta: `omics/ExportBatch` (partner side, Option 2) and `omics/IntakeBatch` (Goliath side) with class
  methods `Prepare` and `Admit`, and a read-only `omics/GateRecord` ledger (batch, file kind, UUID,
  plaintext and ciphertext SHA-256, checks passed, determination used; no identifiers, no original
  names).
- Scope: applies section 3.2: random UUID v4 names with the original-name map kept in tier 1; keys
  without identifiers or dates; FASTQ read headers rewritten to neutral counters; QC JSON and H5
  attributes checked against their allow-lists; client-side encryption (S4) and SHA-256 at upload (S5).
  `Admit` refuses a batch without an active DUA (O12), without a determination covering its file kinds
  (O14), or with any file it cannot parse. Packaged as a tool the partner runs (Option 2) and as the
  worker's own pre-upload step (Options 1 and 3).
- Acceptance: synthetic FASTQ, QC JSON and H5 fixtures with planted identifiers in read headers, file
  names, attributes and comments come out clean or are refused; each run writes one gate record; a worker
  task cannot claim a file without a gate record.

**O9. Egress check** — size M. Depends on: O4, O5.

- Meta: `omics/EgressPolicy` (allowed message kinds, allowed fields per kind, code and path patterns,
  identifier deny-patterns, `Mode` enum: `enforce`, `report_only`) with method `Check`, and a read-only
  egress ledger (message kind, payload SHA-256, decision, rule hit; no payload content).
- Scope: the worker client runs `Check` on every outbound request (claims, results, `fail_task`,
  heartbeats, enrollment, Rollouts and deploy reports, any log shipping); the gateway runs the same check
  on receipt and refuses failures. Paths in payloads are code-relative only, never partner absolute
  paths.
- Acceptance: a planted identifier in any outbound field is blocked on the worker and, if the worker check
  is bypassed in a test, refused by the gateway; both sides record the event.

**O10. Minimum-necessary review of clinical columns** — size S (decision record plus migration plan).
Depends on: OD3.

- Scope: a reviewed table giving each clinical column a purpose and a destination: tier 1 only, results
  tier as-is, results tier generalized, or dropped. Starting proposal: `Patients.Name` stays as the
  institution's patient code (O21–O23); `ExternalID` keeps only the purpose O22 documents, otherwise it
  is left empty for partner data; `YearBorn` replaced by age at collection, capped at 90; `Sex`, `Race`,
  `Ethnicity` results tier only if a study needs them; `Height` / `Weight` replaced by `BMI` unless
  needed; `Stage` and receptor fields kept. `SampleImportRow.RawJson` / `CanonicalJson` are purged after
  import and never hold tier-1 fields.
- Acceptance: every clinical column has an approved destination that O7 and O11 implement.

**O11. Field encryption and history clean-up** — size L. Depends on: W12, W14, O10.

- Scope: remaining sensitive fields are `restricted` (W12), so `"Meta"."ObjValuesHistory"` holds
  ciphertext only. `omics_clinical.record_history` stops copying restricted columns in plaintext. Before
  any real data, the dual-write and backfill paths are re-pointed and existing test history containing
  identifier columns is purged through the authorized-purge path with tombstones.
- Acceptance: no plaintext of a restricted value in any table, ledger or history;
  `portal.fn_ledger_verify_all()` still passes.

**O12. Consent and DUA tracking per study** — size M. Depends on: nothing.

- Meta: `omics/DataUseAgreement` (`Study`, `Counterparty` reference, `PermittedUses` enum list,
  `ReidentificationProhibited` boolean, `LogSharingRequired` boolean, `StartsAtUtc`, `ExpiresAtUtc`,
  document SHA-256, `Status`) and `omics/ConsentAttestation` (`Study`, subject code, `Scope` enum list,
  `AttestedAtUtc`, `WithdrawnAtUtc`; the partner holds the consent itself in Options 1–2). Methods:
  `ConsentAttestation.Withdraw` (opens an O19 erasure request), `DataUseAgreement.Expire` (scheduled) and
  `Study.CheckAuthorization`, called by workflow start and by O8.
- Acceptance: a run for a study with an expired DUA or a withdrawn consent is refused.

**O13. Read-access audit on clinical and results data** — size S. Depends on: W8.

- Scope: set `AuditReads` on `omics/Patient`, `omics/Sample`, the results classes and, in Option 3, the
  vault classes; the semantic list and detail functions behind `omics.clinical.read`
  (`catalog.py:296-407`) append W8 entries listing the object IDs returned.
- Acceptance: one W8 entry per call with the IDs shown; a security admin can filter by subject code.

**O14. Genomic file kinds and determination record** — size S. Depends on: OD3.

- Meta: `omics/FileKind` (FASTQ, BAM, H5, QC JSON, manifest, matrix; `IsGenomic`, `Exportable`,
  `DeterminationRequired`) and `omics/DeidentificationDetermination` (`Basis` enum:
  `expert_determination`, `safe_harbor`; `CoveredFileKinds`; `Conditions`; `DeterminedAtUtc`;
  `ReviewDueAtUtc`; document SHA-256; `Status`). Genomic kinds keep PHI-grade handling inside the
  platform (audited reads, encryption, no public sharing) even when de-identified.
- Acceptance: O8 and the storage broker refuse a file kind not in the catalog or not covered by an active
  determination.

**O15. SNP-overlapping CpGs in per-CpG results** — size M. Depends on: O14.

- Scope: a versioned common-variant reference list per genome build, shipped as a reference asset; a
  method `omics/CpgMatrixPolicy.Apply` that masks or flags CpGs overlapping common SNPs (policy chosen in
  the determination) before a matrix enters the results tier, and refuses matrices for studies that do
  not need per-CpG values. Cell-type proportions and summary scores pass without masking.
- Acceptance: a test matrix with values at listed SNP-overlapping CpGs comes out masked or flagged per
  policy; the policy version is recorded with each stored matrix.

**O21. Relabel `Patients.Name` as "Patient Code"** — size S. Planned change; no code in this PR.
Depends on: nothing.

- Scope: the `omics/Patient` field's display label and description become "Patient Code — the
  institution-assigned code, never a person's name" (`src/goliath_omics/seed/meta_classes.py:95-115`);
  the semantic attribute gets the same label (`src/goliath_omics/semantic/catalog.py:81`); portal grids,
  object editors, import mapping and docs (for example `docs/operators/ena-public-samples.md`) use the
  new label. The stored column and field key stay `Name` / `name` for now so history, the Meta backfill
  and the semantic API keep working; a later rename of the column, if wanted, goes through the official
  apply scripts with a compatibility view.
- Acceptance: no screen, export header or doc page calls this field "Name"; the semantic catalog drift
  check passes with the new label.

**O22. Validation of the patient code and `ExternalID`** — size M. Depends on: O21.

- Meta: `omics/IdentifierCodePolicy` with method `Validate`, and on `omics/Institution` typed fields
  `PatientCodePattern` (the institution's expected format, chosen from a list of pattern kinds with a
  length range, not typed as a regular expression) and `ExternalIdPurpose` (enum: `public_archive_accession`,
  `secondary_partner_code`, `not_used`).
- Scope: `Validate` runs in `fn_semantic_patient_create` / `fn_semantic_patient_update`
  (`database/schema/11_omics_meta_semantic_writes.sql:384-445`), in sample import and in O7. It rejects
  values that resemble a personal name (alphabetic words separated by spaces or commas), an MRN (a long
  digit run, or the institution's MRN format when the partner supplies it), an SSN (nine digits, with or
  without separators), a phone number, an email address or a date in any common format, and values that
  do not match the institution's `PatientCodePattern`. The same rules apply to `ExternalID`, which also
  must match its documented purpose (for ENA imports, a public donor accession). Rejections are recorded
  with the rule hit, never the value. Existing rows are re-checked once and failures listed for review.
- Acceptance: synthetic values of each rejected kind are refused through every write path; a conforming
  code is accepted; the purpose of `ExternalID` is documented in the operator docs.

**O23. Institution attestation that codes are random** — size S. Depends on: O12.

- Meta: `omics/InstitutionCodeAttestation` (`Institution`, `AttestedBy` (partner user), statement
  version, `CodesRandomlyAssigned`, `NotDerivedFromIdentifiers`, `MechanismNotDisclosed` booleans,
  `AttestedAtUtc`, `ReviewDueAtUtc`, signed document SHA-256) with methods `Attest` (an electronic
  signature by the partner user), `Withdraw` and `ExpireDue`.
- Scope: part of the DUA and onboarding: each institution attests that its patient and sample codes are
  randomly assigned, not derived from identifiers and not otherwise translatable, and that it does not
  disclose the mechanism (164.514(c)). Patient creation and sample intake for an institution without an
  active attestation are refused.
- Acceptance: creating a patient for an unattested institution fails with a distinct error; withdrawal
  blocks new intake and opens a review.

### Phase C — on-prem workers (Option 1)

**O16. On-prem worker profile** — size M. Depends on: O9, W4.

- Scope: a deploy target kind for partner-site workers: no RunPod secrets or keepalive (no Jupyter, no
  open `sshd`); storage access uses the partner's own credentials or workload identity, never keys held by
  Goliath; samples read from partner storage under code-named paths; HTTPS-only outbound to the gateway
  and release host, which the partner allow-lists; release bundles verified against their published
  hashes and SBOM before install; the egress check (O9) in `enforce` mode cannot be turned off.
- Acceptance: a dry-run of the profile shows no Goliath-held storage secret and no inbound service; a
  worker with egress enforcement disabled refuses to start.

**O17. Least-privilege, logged remote administration** — size M. Depends on: W7, W8; W9 pattern.

- Meta: `omics/RemoteAdminSession` (`Site`, `Operator` (platform user), `Justification`, `Scope` enum:
  `restart_service`, `read_service_logs`, `upgrade_release`, `diagnose`; `ApprovedBy` (partner user),
  `ApprovedAtUtc`, `StartsAtUtc`, `ExpiresAtUtc`, `RecordingReference` (held by the partner),
  `ReviewOutcome`). Methods `Request` (requires step-up), `Approve` (partner role only; the operator
  cannot approve), `Close`, `Review`, `ExpireDue`.
- Scope and controls: access only through the partner's access path (their VPN or jump host) with
  partner-issued named accounts and MFA; the admin account manages the worker service and reads its local
  logs but has no read access to partner storage; sessions are time-boxed and recorded by the partner;
  file transfer and clipboard to off-site systems are disabled; no data is copied to any Goliath system;
  the partner can revoke at any time.
- Acceptance: no session without partner approval; every session has a record and review; an expired
  session cannot be resumed.

### Phase D — identity vault (Option 3 only)

**O18. Identity vault** — size L. Depends on: W7, W8, W11, W12; OD4, OD5.

- Meta: a separate product database registered with the platform host (the host already supports several
  product databases), on BAA-covered infrastructure, applied with the GoliathApp schema plus an Omics
  vault schema: `omics/VaultSubject` (identifier fields, all `restricted`), `omics/StudySubject` (`Study`,
  code, `AssignedAtUtc`), `omics/ReidentificationLink` and `omics/FileNameLink` (original name to UUID).
  Class methods: `StudySubject.Assign` (random code), `ReidentificationLink.Reidentify` (step-up,
  justification, W8 entry, optionally under a W9 grant).
- Acceptance: the results tier contains no column from the vault's identifier list (schema test);
  re-identification without step-up fails; vault backups are encrypted and stay on BAA-covered
  infrastructure.

### Phase E — external storage workstream

This workstream meets the owner requirement that **every read and write** of external storage is
monitored and connected securely. It applies to tier-2 data only; tier-1 data never goes to these stores.

**S1. Storage inventory as Meta** — size S. Depends on: nothing.

- Meta: `omics/StorageVendor` (`BaaStatus` enum: `signed`, `available_not_signed`,
  `available_conditional`, `unavailable`, `unverified`; `BaaCheckedAtUtc`; evidence document SHA-256)
  and `omics/StorageLocation` (`Vendor`, `Kind` enum: `s3_compatible`, `azure_blob`, `network_volume`,
  `container_disk`, `partner_storage`; `Tier`; `SupportsAccessLogs`, `SupportsObjectLock`,
  `SupportsScopedCredentials` with `VerifiedAtUtc`; endpoint; `Credential` reference to a W13
  credential). Deploy profiles reference these objects instead of carrying keys.
- Acceptance: every store in section 1.3 is an object; a tier-1 location whose vendor BAA is not
  `signed` cannot be saved.

**S2. TLS-only endpoints** — size S. Depends on: nothing (aligns with W4).

- Scope: `normalize_s3_endpoint_url` and the S3 / Azure client builders refuse `http://`; certificate
  verification always on; optional CA bundle per location.
- Acceptance: `https` accepted, `http` refused, verification not disableable.

**S3. Platform-brokered short-lived access; no long-lived keys on workers** — size L. Depends on: W13,
S1.

- Meta: `omics/StorageGrant` (`Task`, `Location`, `ObjectKeyOrPrefix`, `Operation` enum: `get`, `put`,
  `list`, `delete`; `IssuedAtUtc`, `ExpiresAtUtc`, `Status`) over a grant ledger. Class methods `Issue`
  (when a task is claimed, scoped to that task's objects), `Revoke`, `ExpireDue` and `ReportUse` (the
  worker reports object, bytes and hash after each transfer).
- Scope: presigned URLs (including multipart upload for large FASTQs) or provider-native scoped, expiring
  credentials, whichever the location supports (verified per provider). Long-lived keys are removed from
  the RunPod template and node `secrets.env` (`deploy/runpod/upsert_worker_template.py:63-66`); only the
  platform holds them, via W13. Partner storage in Option 1 is accessed with partner credentials, and the
  worker still records each access with `ReportUse`.
- Acceptance: no storage secret in the worker image, template or `worker.env` (test scans them); a grant
  is unusable after expiry or outside its prefix; every transfer has a grant and a use report.

**S4. Client-side encryption with platform-provided keys** — size L. Depends on: W11, S3.

- Scope: AES-256-GCM in fixed-size chunks (so large FASTQs stream), under a per-subject-code data key
  (parent D4) wrapped by `platform/KeyProvider`. Workers receive an unwrapped key only for the task's
  subjects, in memory, through the gateway; each release is a row in a key-release ledger
  (`omics/KeyRelease`, read-only). Scratch is deleted at task end; plaintext never goes to `/work`.
- Acceptance: objects at every store are ciphertext; a release outside an active grant is refused;
  destroyed keys cannot be released.

**S5. Integrity and immutability** — size M. Depends on: S4.

- Meta: `omics/StoredObject` (`Location`, object key, subject code, `FileKind`, plaintext and ciphertext
  SHA-256, size, `DataKey` reference, `LockedUntilUtc`, `Status`) with methods `Register` (at upload),
  `Verify` (on read and on a schedule) and `Delete`.
- Scope: SHA-256 replaces MD5; object lock or immutable retention wherever the location supports it (to
  verify per provider).
- Acceptance: a modified object fails `Verify` and opens a W10 incident candidate.

**S6. Provider access logging and ingestion** — size M per provider. Depends on: S1, S3.

- Meta: `omics/ProviderLogSource` (`Location`, `Kind`, `LastIngestedAtUtc`, `ExpectedDelayMinutes`) with
  scheduled method `Ingest` into an append-only provider-access ledger (requester, operation, object key,
  time, result; no content).
- Scope: enable server-side access logging on every bucket where the provider supports it, to a log
  location workers cannot reach. Partner and customer storage: the partner enables logging and shares a
  read-only view of coded entries, as a DUA term (`LogSharingRequired`).
- Acceptance: a test location's log rows ingest exactly once; a delivery gap beyond
  `ExpectedDelayMinutes` raises an alert.

**S7. Reconciliation** — size M. Depends on: S3, S6, W10.

- Meta: `omics/StorageReconciliation` (`WindowStartUtc`, `WindowEndUtc`, matched, unmatched and
  unused-grant counts) with methods `Run` (scheduled) and `Escalate`.
- Scope: every provider-logged access must match a grant or use report (object, operation, time,
  credential). Unmatched access, access after expiry and missing log windows open a
  `platform/SecurityIncident` (W10) with the evidence attached.
- Acceptance: a synthetic access with the platform's long-lived key outside any grant opens an incident.

**S8. Stores that cannot log every access** — size M. Depends on: S4; OD7, OD8.

- RunPod global volume `/work`: no per-file access log is documented or used in this repository; the
  volume is shared read-write by every pod and ignores permission bits (`deploy/runpod/README.md:9`). It
  cannot meet "every read and write monitored" at the provider. **(a) Recommended:** stop using `/work`
  for study data; tier-2 objects live only in an object store with S3–S7, workers stage to container
  scratch, and `/work` keeps releases, references and caches. **(b) Compensating:** only S4 ciphertext on
  `/work`, so every usable read needs a recorded key release (M4), plus per-pod write manifests. Option
  (b) logs decryption, not provider-level reads of ciphertext; the risk analysis states that limit.
- myQNAPcloud: access-log support and BAA status unverified. Until verified, option (b) (ciphertext only,
  key-release logging, S5 hashes), or replace it with a long-term store that has access logs and object
  lock (OD8, owner to price).
- RunPod container disk: one pod, short-lived; covered by S4 key releases and O6 clean-up.
- Acceptance: the chosen option is recorded on each `omics/StorageLocation`; the reconciliation report
  lists which stores are provider-logged and which are key-release-only.

**S9. Tier-2 content scan** — size S. Depends on: O5, O7, S5.

- Scope: scheduled `omics/StoredObject.ScanMetadata` and `omics/ResultsIntake.Rescan` check object keys,
  provider metadata, manifests, log files and results rows against the code format, the Safe Harbor
  constraints and identifier deny-patterns; a hit opens an incident.
- Acceptance: a planted name or full date in an object key, manifest or results row is found.

**S10. Retention and deletion** — size M. Depends on: S4, S5, W14.

- Meta: `omics/StorageRetentionPolicy` (`FileKind`, `Location`, retention days, `LegalHold`) with methods
  `PurgeExpired` and `ShredSubject` (destroys the subject's data key through W14, then deletes objects;
  locked objects are shredded now and deleted when the lock ends).
- Acceptance: after `ShredSubject`, every stored object for that subject fails decryption and the deletes
  appear in the provider log reconciled to grants.

### Phase F — erasure and operations

**O19. Erasure compatible with append-only history** — size M. Depends on: O11, S10, W14.

- Meta: `omics/ErasureRequest` (subject code, `Basis` enum: consent withdrawal, partner instruction,
  retention end; `RequestedAtUtc`, `ExecutedAtUtc`, `Status`) with methods `Open`, `Execute` (calls
  `platform/RetentionPolicy.ShredSubject` for restricted fields, S10 `ShredSubject` for stored objects and
  purges results rows, respecting legal hold and electronic signatures) and `Verify`.
- Acceptance: after `Execute`, reads return "shredded", objects are undecryptable,
  `fn_ledger_verify_all()` passes, and the request cannot be deleted.

**O20. Restore drill** — size S. Depends on: W19, O19.

- Scope: the W19 runbook restores the results database (and the vault in Option 3) with their official
  apply scripts, then replays shred ledgers before opening them.
- Acceptance: a recorded `platform/RestoreDrill` covers each database.

### Dependencies on GoliathApp

| Omics item | Needs from GoliathApp |
|------------|-----------------------|
| O2 | W3 |
| O3 | W1 |
| O4 | W16, W17 |
| O11 | W8 (`Sensitivity`), W12, W14 |
| O13 | W8 |
| O16 | W4 |
| O17 | W7, W8, W9 pattern |
| O18 | W7, W8, W11, W12 |
| O19, S10 | W14 |
| O20 | W19, W15 |
| S2 | W4 |
| S3 | W13 |
| S4 | W11 |
| S7 | W10 |

## 8. Requirements code cannot satisfy

Owned by people, briefly (see parent section 5):

- **Healthcare privacy attorney** confirms the chosen option, Goliath's HIPAA role in it, and the DUA and
  BAA wording before real patient data flows.
- **Risk analysis and risk management plan** (164.308(a)(1)) covering every location in section 1.3 and
  the limits stated in S8; repeated on major change.
- **Policies and procedures**: access, remote administration, sanctions, incident response, contingency,
  device and media, de-identification; retained six years.
- **Security officer and privacy officer** named.
- **Workforce training** with records, including students (`GoliathOmics_Education_Addendum.md:128`).
- **Breach notification**: where Goliath is a business associate, notify the covered entity without
  unreasonable delay and within 60 days of discovery (164.410); the W10 deadline field uses that rule.
- **Agreements**: a DUA per study with re-identification prohibited (all options), including the
  institution's attestation that its patient and sample codes are random and not derived from
  identifiers (O23); the partner's BAA
  where Goliath can reach PHI (Option 1 remote admin, Options 3–4), which must permit de-identification
  where Goliath de-identifies; subcontractor BAAs with every vendor that holds PHI (Option 4, or any
  provider caught by statement 3 in section 2).
- **Expert Determination** engaged, documented and kept current for each file kind and result table that
  leaves the partner.

## 9. Open decisions for the owner

| # | Decision | Options | Affects |
|---|----------|---------|---------|
| OD1 | **PHI scope and deployment option** (answers parent D1) | Option 1 on-prem workers (preferred, cheapest) / Option 2 honest broker sends coded FASTQs / Option 3 Goliath vault / Option 4 full PHI with BAAs everywhere; may differ per partner | Everything |
| OD2 | Engage a healthcare privacy attorney to confirm the chosen model (owner to price) | Engage before the first partner agreement | Section 5 |
| OD3 | Expert Determination: who engages the expert (Goliath or partner) and its scope — FASTQ, derived files, result tables, per-CpG matrices (owner to price) | Engage now / Option 1 with no genomic data leaving the site, deferring it | O8, O10, O14, O15 |
| OD4 | Tier-1 host if Option 3 or 4 (owner to price) | Neon Scale plan with BAA / PostgreSQL on Vultr with BAA | O18 |
| OD5 | Vault shape (Option 3) | Separate product database (recommended) / whole Omics database on BAA-covered hosting | O18, O11 |
| OD6 | Partner-site hardware in Option 1 (owner to price) | Partner-supplied servers / Goliath-supplied | O16 |
| OD7 | RunPod `/work` (Options 2–3) | Stop using it for study data (recommended) / ciphertext-only with key-release logging | S8 |
| OD8 | myQNAPcloud long-term archive (BAA and logging unverified) | Ciphertext-only with key-release logging / replace with a store that has access logs and object lock (owner to price) | S8, S10 |
| OD9 | Backblaze B2 | De-identified tier-2 data only, no BAA / seek a BAA (offered to covered entities; availability to a business associate unverified) | S1 |
| OD10 | RunPod compute (Options 2–3) | De-identified data only, no BAA / BAA at a spend of at least USD 3,000 per month | S8 |
| OD11 | Cloudflare | Keep out of every PHI path / Enterprise plan with BAA if it ever fronts a PHI path | Section 1.3 |
| OD12 | Data-key granularity (parent D4) | Per subject code (recommended) / per object | S4, S10, O19 |
| OD13 | Production key provider (parent D5) | As parent D5 | S4, O18 |
| OD14 | Provider log retention and reconciliation alert thresholds | — | S6, S7 |
| OD15 | SNP-overlapping CpG policy (with the expert) | Mask / flag / store per-CpG matrices only at the partner | O15 |

## Related docs

- [GoliathApp enterprise security groundwork plan](https://github.com/Goliath-Research/GoliathApp/blob/fd3acef/docs/security/enterprise-security-groundwork-plan.md) — platform items W1–W19 and decisions D1–D9
- [Deploy targets](../deploy-targets.md) — current storage and database profile
- [Dependency direction](../architecture/dependencies.md) — what GoliathOmics inherits from GoliathApp
- [Deployment and supervision](../regulatory/deployment-and-supervision.md) — regulatory-facing security controls
