# HIPAA Administrative, Physical & Technical Policies and Procedures Manual

!!! warning "DRAFT — FOR OWNER AND HEALTHCARE PRIVACY ATTORNEY REVIEW (NOT LEGAL ADVICE)"
    These draft policies implement the written policy, procedure, and **6-year documentation retention**
    mandates under **45 CFR § 164.316(a)–(b)** and **§ 164.530(j)** referenced in Section 8 of the
    [HIPAA compliance plan](../hipaa-compliance-plan.md). Complete all `[PLACEHOLDER]` fields, align
    operational parameters (**OD1–OD16**) with business-associate agreements (BAAs) and data-use
    agreements (DUAs), and obtain legal approval prior to adoption.

## Document Metadata & Retention Schedule

| Field | Value / Placeholder |
| --- | --- |
| **Organization / Business Associate** | `[LEGAL ENTITY NAME]` |
| **Effective Date (UTC)** | `[YYYY-MM-DD]` |
| **Policy Owner / Security Officer** | `[SECURITY OFFICER NAME]` |
| **Privacy Officer** | `[PRIVACY OFFICER NAME]` |
| **Mandatory Retention (§ 164.316(b)(2))** | Retain every policy version, risk analysis, sanction record, training attestation, incident file, BAA/DUA, and restore-drill log for **minimum six (6) years** from creation or last effective date, whichever is later. |

---

## Policy P-01: Security Governance, Officer Designation & Documentation Retention

**Regulatory Basis:** 45 CFR § 164.308(a)(2), § 164.316(a)–(b), § 164.530(a), § 164.530(j).

1. **Designated Officers:**
   - **HIPAA Security Officer:** `[SECURITY OFFICER NAME, CONTACT]` is responsible for implementing technical/administrative security safeguards, maintaining the [Risk Analysis](risk-analysis-and-management.md), overseeing OpenBao KEK rotation/unseal custody, and leading security incident response.
   - **HIPAA Privacy Officer:** `[PRIVACY OFFICER NAME, CONTACT]` is responsible for DUA/BAA compliance, coded-ID attestations (`O23`), minimum-necessary governance (`O10`), Expert Determination oversight (`O14`), and breach notification approvals.
2. **Documentation Control:** All policies are version-controlled, reviewed annually, updated prior to material operational or architecture changes, and archived for at least **6 years**.
3. **Strict Prohibition on Premature PHI Processing:** Workforce members and operators are strictly prohibited from ingesting, uploading, logging, or typing identifiable patient information into any GoliathOmics environment until technical controls and executed agreements matching the approved deployment option (`OD1`) are verified in writing by both Officers.

---

## Policy P-02: Access Control, Authentication & Minimum Necessary Use

**Regulatory Basis:** 45 CFR § 164.308(a)(3)–(4), § 164.312(a), § 164.312(d), § 164.502(b).

1. **Unique User Identity & Strong Authentication:**
   - All human users access GoliathApp/GoliathOmics through federated OIDC (`PKCE`) with phishing-resistant or strong Multi-Factor Authentication (`platform_mfa_assurance.sql`). Shared user accounts are prohibited.
   - Sensitive operations — including identity vault re-identification (Option 3), break-glass grants, security settings, KEK rotation, and remote-admin requests — require fresh **Step-Up Authentication** (`RequiresStepUp`, 300-second window).
2. **Least Privilege & Role Separation:**
   - **Database Layer (`O1`):** Gateway and Portal services must connect using non-owner, non-superuser PostgreSQL roles (`goliath_gateway`, `goliath_portal`) backed by short-lived Vault logins (`GOLIATH_REQUIRE_ISSUED_DB_LOGIN=1`). Direct worker connections to PostgreSQL remain blocked at the network and credential level.
   - **Application & Data Layer:** Access is governed by layered RBAC (`omics.clinical.read`, `omics.clinical.write`, `O24` field sensitivity tiers).
3. **Minimum Necessary Standard:**
   - Requests for clinical attributes in Tier 2 are restricted to approved `portal."DiseaseFieldContract"` study fields (`O10`) meeting Safe Harbor de-identification (`O7`).
   - Workforce access to Tier-1 systems (Partner environments under Option 1, or Option 3 Identity Vault) is restricted to explicitly authorized personnel on a documented need-to-know basis.
4. **Access Termination:** Upon workforce termination, role transfer, or partner contract end, IdP access, OpenBao tokens, SSH/VPN access, and API credentials must be revoked immediately (target `<= 1 hour` for involuntary separation, same business day for voluntary separation).
5. **Quarterly Access Review:** The Security Officer reviews active platform roles, OpenBao AppRoles/custodians, cloud console admins, and active `BreakGlassGrant` / `portal.access_audit` logs every **90 days**.

---

## Policy P-03: Remote Administration of Partner & Worker Infrastructure (Option 1 / O17)

**Regulatory Basis:** 45 CFR § 164.308(a)(3), § 164.308(a)(4), § 164.312(a)–(b).

Applies whenever Goliath personnel administer on-premises partner workers (Option 1) or inspect production worker hosts:

1. **Prohibition on Ad-Hoc Shells:** Interactive `sshd` tunnels or unauthenticated/long-lived Jupyter endpoints (e.g., `keepalive.sh`) are prohibited on any production worker.
2. **Approved Session Workflow (`O17`):**
   - Remote administration requires an approved time-boxed session record linked to a partner/customer ticket, **partner explicit approval**, step-up authentication, named partner-issued accounts with MFA, and partner-side session recording.
   - Goliath administrators must operate with host/service-management privilege only and **must not be granted read permission to partner raw storage holding PHI**, unless expressly permitted under an executed BAA and documented maintenance need.
   - Off-site file transfer (SCP/SFTP/clipboard copy of genomic or clinical files) from Tier-1 partner environments to Goliath developer laptops or cloud buckets is strictly forbidden.
3. **Worker Network Egress:** Partner on-prem workers must be restricted by partner firewall rules to outbound HTTPS only to the authorized Goliath Gateway and release artifact host (`O16`).

---

## Policy P-04: Workforce Sanction Policy

**Regulatory Basis:** 45 CFR § 164.308(a)(1)(ii)(C), § 164.530(e).

All employees, contractors, students, interns, and academic collaborators must comply with HIPAA privacy/security policies. Suspected violations are investigated jointly by the Security Officer, Privacy Officer, and `[HR / ACADEMIC SUPERVISOR]`, documented, and retained for 6 years.

| Severity Tier | Examples | Presumptive Disciplinary Action |
| --- | --- | --- |
| **Level 1 — Unintentional / Minor Procedural Lapse** | Late completion of annual training refresher; minor documentation omission causing no PHI exposure. | Written coaching/warning + mandatory retraining within 10 business days. |
| **Level 2 — Negligent Policy Violation** | Attempting to enter uncoded patient data; using unapproved `http://` endpoints in dev/staging; failing to report a lost device or credential promptly. | Formal written reprimand, immediate access suspension pending remediation, mandatory targeted training, and audit of recent actions. |
| **Level 3 — Reckless / Intentional Misconduct or Unauthorized PHI Disclosure** | Bypassing technical safeguards (e.g., `METHYL_LOCAL_TMP` on `/work`, sharing MFA/vault shares, copying Tier-1 data off-site, attempting re-identification of coded subjects in violation of DUA, concealing an incident). | Immediate revocation of all access, termination of employment / contract / academic affiliation, notification of affected Covered Entity under BAA/DUA, and legal/regulatory referral as required. |

---

## Policy P-05: Security Incident Response & Breach Notification

**Regulatory Basis:** 45 CFR § 164.308(a)(6), **45 CFR §§ 164.400–164.414** (Breach Notification Rule).

1. **Reporting Obligation:** Any workforce member who observes or suspects unauthorized access, misdirected storage keys, identifier leakage into logs/Tier-2/append-only history (`S9`, `S7`), malware, ransomware, or credential exposure must report it immediately (`<= 1 hour`) to `[SECURITY INCIDENT ALIAS / SECURITY OFFICER]` and open a `platform/SecurityIncident` record (`portal.sp_session_incident_open`).
2. **Containment & Evidence Preservation:**
   - Immediately revoke compromised worker leases, storage grants (`credential_issue` / provider keys), OpenBao AppRole secret IDs, or PostgreSQL session roles (`OpenBao` lease revocation).
   - Isolate affected worker pods/hosts without destroying volatile forensic logs where feasible; capture immutable ledger checkpoints (`goliath-vault anchor` / `verify-anchors`) and attach storage/access audit evidence (`portal.sp_session_incident_attach_evidence`).
   - If a compromised field/object key or exposure occurred, follow `openbao-runbook.md` Section 5 (`goliath-vault rotate-kek --retire-old-versions` or `portal.sp_session_shred_subject` if erasure is directed).
3. **Presumption of Breach & Four-Factor Risk Assessment (§ 164.402(2)):**
   An impermissible use or disclosure of unsecured PHI is presumed to be a breach unless Goliath and/or the Covered Entity demonstrates a low probability that PHI was compromised, evaluating all four statutory factors in writing:
   1. Nature and extent of the PHI involved (including types of identifiers, genomic identifiability, and likelihood of re-identification);
   2. Unauthorized person who used the PHI or to whom disclosure was made;
   3. Whether PHI was actually acquired or viewed (using provider logs `S6`, audit logs `portal.access_audit`, `portal.storage_access_audit`, and OpenBao file audits); and
   4. Extent to which risk to the PHI has been mitigated (e.g., immediate destruction confirmation, non-use attestation, key rotation/crypto-shredding).
4. **Breach Notification Deadlines (45 CFR § 164.410 & `W10`):**
   - Where Goliath operates as a Business Associate (Option 3, Option 4, or Option 1 with BAA), Goliath **must notify the affected Covered Entity without unreasonable delay and in no case later than 60 calendar days** from discovery (or shorter contractual window such as 5–15 business days specified in the applicable BAA).
   - Provide the Covered Entity all information required under § 164.410(c) (identification of affected individuals, description of incident, types of data, mitigation steps).
   - For non-BAA de-identified incidents (e.g., identifier contamination inside Tier 2), immediately quarantine the row/object, notify Privacy Counsel and the supplying institution under the DUA, and assess whether the affected provider temporarily became an uncontracted BA requiring remediation or BAA execution.

---

## Policy P-06: Contingency Planning, Backups, Vault Custody & Restore Drills

**Regulatory Basis:** 45 CFR § 164.308(a)(7), GoliathApp W19, Omics `O20`.

1. **Emergency Mode & Data Backup:**
   - **PostgreSQL (Results DB & Tier-1 Vault if applicable):** Automated encrypted snapshots (`Neon` PITR / BAA-covered Vultr backups); backups of Option-3 Identity Vault must never leave BAA-covered infrastructure.
   - **OpenBao Raft Backups (`deploy/openbao/snapshot.sh`):** Automated Raft snapshots stored in encrypted backup storage (`0600`), accompanied by separation of **5 Shamir unseal shares (threshold 3)** across named distinct custodians (`[CUSTODIAN 1..5]`). Unseal shares and root break-glass tokens must never be stored together or placed in chat/tickets/git.
2. **Quarterly Restore Drill & Integrity Verification (`O20`):**
   - At least quarterly (and after major schema upgrades), execute GoliathApp's `backup-and-restore-runbook.md` into an **isolated branch/test database** (never overwriting production or read-only legacy DBs):
     1. Apply GoliathApp `sql_pg` + GoliathOmics schema/seeds in order;
     2. Replay `portal.sp_replay_shred_ledger()`;
     3. Verify `portal.fn_ledger_verify_all()` and `goliath-vault verify-anchors` return clean matches;
     4. Record outcome in `platform/RestoreDrill` (`portal.sp_session_restore_drill_record`).
3. **Recovery Objectives (Baseline):** `[RTO: e.g., 24 hours]` / `[RPO: e.g., 1 hour for DB, 24 hours for OpenBao Raft]`.

---

## Policy P-07: Device, Media, Scratch & BAM Lifecycle Disposal

**Regulatory Basis:** 45 CFR § 164.310(d)(1), § 164.310(d)(2), Omics `O6`, `O19`.

1. **BAM Locality Rule (`O6`):** Alignment BAMs/uBAMs/modBAMs are strictly ephemeral artifacts on the align worker's local disk (`local_align_dir`), never uploaded to archival buckets, never left on shared `/work`, and deleted automatically upon sample completion (`sample.delete_bam` / `sample.delete_nanopore_reads`) or step failure (`_drop_local_bam_on_failure`).
2. **Ephemeral Compute Decommissioning:** Before releasing or reprovisioning an on-premises server or BAA-covered VM, disks must be cleared/purged per **NIST SP 800-88 Rev. 1** (or cryptographic erasure of full-disk encryption keys).
3. **Workstation & Laptop Controls:** Workforce endpoints used for development or administration must enforce full-disk encryption (BitLocker/FileVault), automatic screen lock `<= 5 minutes`, host firewall, and zero local storage of patient datasets or unencrypted genomic samples.
4. **Authorized Erasure (`O19`):** Consent withdrawals or retention-expiry deletions execute via `omics/ErasureRequest`, purging objects (`S10`), authorized clinical history entries, and destroying subject data keys (`portal.sp_session_shred_subject` -> `portal.shred_ledger`).

---

## Policy P-08: De-Identification & Expert Determination Governance

**Regulatory Basis:** 45 CFR § 164.514(a)–(c), Omics `O5`, `O7`, `O8`, `O14`, `O15`, `O21`–`O23`.

1. **Coded Subject Rules (`§ 164.514(c)`):**
   - All subject and sample IDs entering Tier 2 must be cryptographically random codes generated inside Tier 1 and never derived from names, MRNs, SSNs, DOBs, accession numbers, or deterministic hashes (`O5`, `O22`).
   - Prior to onboarding any data-contributing institution, the institution must execute the **Coded-ID Randomness Attestation (`O23`)** and **Data Use Agreement (`O12`)**. The key/re-identification map must remain strictly in Tier 1.
2. **Clinical Safe Harbor (`§ 164.514(b)(2)`):**
   - Tier-2 clinical attributes exclude all 18 Safe Harbor identifiers: dates normalized to year only, ages > 89 aggregated to `90 or older`, zero geography finer than state, and no free-text notes (`O7`, `O10`).
3. **Genomic Expert Determination (`§ 164.514(b)(1)` — `O14`, `OD3`):**
   - Sequencing reads (`FASTQ`/`POD5`/`uBAM`/`modBAM`) and unmasked per-CpG matrices are treated as potentially identifying until a qualified statistical/biomedical privacy expert executes a written **Expert Determination** covering each specific file format, header-stripping transform (`O8`), SNP-CpG masking rule (`O15`), and storage safeguards (`S1`–`S10`).
   - Re-identification of Tier-2 coded data by Goliath or any third party (except via Option 3 authorized Identity Vault step-up workflow under BAA) is strictly prohibited.
