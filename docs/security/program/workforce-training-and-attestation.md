# HIPAA Workforce Security Awareness & Training Program (and Attestation Template)

!!! warning "DRAFT — FOR OWNER AND HEALTHCARE PRIVACY ATTORNEY REVIEW (NOT LEGAL ADVICE)"
    This training program and attestation record implements **45 CFR § 164.308(a)(5) (Security Awareness
    and Training)** and **§ 164.530(b) (Privacy Training)**, explicitly covering **employees, contractors,
    workforce operators, students, and academic collaborators** as required in Section 8 of the
    [HIPAA compliance plan](../hipaa-compliance-plan.md) and `GoliathOmics_Education_Addendum.md:128`.
    Complete all `[PLACEHOLDER]` fields and retain signed attestations for **six (6) years** (§ 164.316(b)(2)).

## 1. Program Governance & Scope

- **Program Owner:** `[SECURITY OFFICER NAME]` & `[PRIVACY OFFICER NAME]`
- **Covered Workforce (§ 160.103):**
  1. Employees (full-time and part-time engineering, bioinformatics, operations, leadership).
  2. Contractors and consultants with access to GoliathApp/GoliathOmics infrastructure, code, or data environments.
  3. **Students, postdoctoral researchers, interns, and visiting academic collaborators** participating through university partnerships or educational initiatives (mandatory pre-access completion regardless of compensated/uncompensated status).
- **Mandatory Cadence:**
  - **Initial Onboarding:** Completed and signed *before* any IdP, GitHub organization, gateway/portal, OpenBao, or server credential is issued.
  - **Annual Refresher:** Within `[365 days]` of prior completion.
  - **Ad-Hoc / Triggered Updates:** Within `[15 business days]` of any material change in deployment options (`OD1`), HIPAA policies, or security incident root-cause lessons learned.
  - **Quarterly Phishing & Security Reminders (§ 164.308(a)(5)(ii)(A)):** Short written security advisories sent by the Security Officer and logged in the training tracker.

---

## 2. Role-Based Training Curriculum

### Track A — Core HIPAA Privacy, Security & GoliathOmics Rules (All Workforce, Including Students)

1. **Regulatory Basics:** Covered Entities vs. Business Associates; what constitutes PHI and ePHI; why **genomic reads and unmasked per-CpG matrices are potentially identifying** even after Safe Harbor clinical stripping (`45 CFR § 164.514(b)`).
2. **Tier-1 vs. Tier-2 Boundaries (`OD1` Options 1–4):**
   - **No Real Patient Data Without Authorization:** Today GoliathOmics operates strictly with synthetic (`TST-*`) or approved public/de-identified data. Never paste, upload, commit, test with, or email real patient identifiers or un-approved human sequencing samples.
   - **Coded-ID Discipline (`O5`, `O21`–`O23`):** `Patients.Name` ("Patient Code") and `sampleId` accept cryptographically random partner codes only — never initials, MRNs, SSNs, dates of birth, or deterministic hashes of PHI.
   - **Append-Only Ledger Permanence:** Entries written to `omics_clinical.record_history`, `"Meta"."ObjValues"`, `portal.storage_access_audit`, or `wf.*` task logs persist in append-only histories; prevention at intake is mandatory.
3. **Zero-PHI-in-Engineering Hygiene:**
   - Never include patient names, clinical notes, raw FASTQ/BAM headers, storage credentials (`secretAccessKey`, `sasToken`), or Vault tokens in support tickets, Slack/email, chat prompts, Git commits, CI logs, or screenshots.
4. **Phishing, MFA & Password Hygiene (§ 164.308(a)(5)(ii)(B), (D)):**
   - Mandatory OIDC + MFA; never approve unexpected MFA prompts or share TOTP/hardware keys; report suspected phishing within 1 hour.
   - Endpoint baseline: encrypted laptop disk, auto-lock `<= 5 minutes`, no local copies of genomic/clinical datasets on personal machines.
5. **Incident Reporting Duty (§ 164.308(a)(5)(ii)(C)):**
   - Immediate escalation (`<= 1 hour`) to `[SECURITY INCIDENT ALIAS / SECURITY OFFICER]` for any suspected exposure, misconfiguration, or lost device; non-retaliation for good-faith reports.

### Track B — Technical Operations & Bioinformaticians (Additional Mandatory Modules)

1. **BAM Locality & Ephemeral Scratch (`O6`):** Ensuring `METHYL_LOCAL_TMP` never points at shared `/work`, verifying cleanup hooks (`sample.delete_bam`, `sample.delete_nanopore_reads`, `_drop_local_bam_on_failure`), and treating RunPod container scratch under Tier-1 rules when un-determined FASTQs are processed.
2. **Transport & Endpoint Verification (`O2`, `S2`):** Requiring `sslmode=verify-full` for PostgreSQL and `https://` for Gateway and S3/Azure endpoints; rejecting untrusted task-config binary/template injection in worker runners.
3. **OpenBao & Credential Lifecycle (`G8`, `O1`):** Short-lived DB logins, AppRole secret-ID file permissions (`0600`), unseal custodian duties, and prohibitions against static storage keys on worker pods (`S3`).
4. **Remote Administration (`O17` / Policy P-03):** Partner approval, step-up authentication, partner-recorded sessions, and prohibition on off-site file transfers from Option 1 partner systems.

### Track C — Educational / Student Collaborator Specific Rules (`GoliathOmics_Education_Addendum.md`)

1. Students and academic trainees work **solely on approved synthetic, public (ENA/GEO), or formal Expert-Determined / IRB-approved de-identified cohorts**, never identifiable Tier-1 clinical repositories, unless separately badged as covered workforce under an executed institutional BAA/affiliation agreement.
2. Academic publications, theses, posters, and GitHub forks must never contain institution-specific internal study paths, server hostnames, credentials, or subject code mappings.

---

## 3. Workforce Training & Confidentiality Attestation Form (Template)

> **Instructions:** Retain signed electronic or PDF copy in the Compliance Repository for at least **6 years** from the date below.

- **Legal Entity:** `[LEGAL ENTITY NAME]`
- **Workforce Member Full Name:** `[FULL NAME]`
- **Work Schedule / Affiliation:** `[Employee | Contractor | Student / Academic Collaborator | Partner Operator]`
- **Institution / Supervisor (if Student/Academic):** `[UNIVERSITY / PI NAME]`
- **Assigned Curriculum Track(s):** `[Track A | Track A + B | Track A + C]`
- **Training Version / Effective Date:** `[Version X.Y — YYYY-MM-DD]`

By signing below, I certify and attest that:
1. I have completed the assigned HIPAA Privacy & Security Awareness Training and read the [HIPAA Policies and Procedures Manual](hipaa-policies-and-procedures.md).
2. I understand that **GoliathOmics is not authorized to ingest or store identifiable PHI unless explicitly deployed under an approved Option (OD1) with executed BAAs/DUAs and signed Officer authorization**, and I will use only synthetic (`TST-*`) or formally cleared de-identified/non-human datasets unless expressly authorized in writing.
3. I will maintain strict coded-ID hygiene, never enter real names/MRNs/dates into coded fields or free text, protect all MFA/OpenBao/cloud credentials, keep alignment BAMs isolated to approved scratch (`O6`), and report any suspected security incident or PHI contamination within **1 hour**.
4. I understand that violations are subject to the [Workforce Sanction Policy (P-04)](hipaa-policies-and-procedures.md#policy-p-04-workforce-sanction-policy), including termination of access, employment, contract, or academic affiliation.

| Role | Name | Signature / E-Sign Reference | Date (UTC) |
| --- | --- | --- | --- |
| **Workforce Member** | `[WORKFORCE MEMBER NAME]` | `[Signature]` | `[YYYY-MM-DD]` |
| **Verified By (Security / Privacy Officer)** | `[OFFICER NAME]` | `[Signature]` | `[YYYY-MM-DD]` |

---

## 4. Workforce Training Compliance Log (Schema for Operational Tracking)

Maintain an active ledger (replicated to compliant GRC/compliance storage and retained 6 years):

| Workforce Member ID / Name | Role / Affiliation | University / Org (if applicable) | Tracks Completed | Completion Date (UTC) | Next Refresher Due (UTC) | Sanction / Quiz Pass | Attestation File Ref (SHA-256) | Verified By |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `[WF-001 / NAME]` | `[Owner / Security Officer]` | `[LEGAL ENTITY]` | `A, B` | `[YYYY-MM-DD]` | `[YYYY-MM-DD]` | `[Pass]` | `[sha256:...]` | `[OFFICER]` |
| `[WF-002 / NAME]` | `[Student / Research Trainee]` | `[PARTNER UNIVERSITY]` | `A, C` | `[YYYY-MM-DD]` | `[YYYY-MM-DD]` | `[Pass]` | `[sha256:...]` | `[OFFICER]` |
