# Security and HIPAA

**Status as of:** GoliathOmics HIPAA Phases A–G and PR-A through PR-F + Leak Review (2026-12-16 UTC), pinning GoliathApp `88d788ab0d7472d82026ed993eb24d20e216d3c0` (with platform HIPAA prerequisites **G1–G8** active and `goliath_app.security` fail-closed production provider hardening). See [GoliathApp inheritance](goliathapp-inheritance.md).

!!! warning "Built with HIPAA-aligned safeguards — not a compliance claim"
    **GoliathOmics and GoliathApp are built with HIPAA-aligned technical safeguards**, including G1 field-level AES-256-GCM envelope encryption (`omics/Patient`, `omics/Sample`), fail-closed source triggers and production key-provider checks, `AuditReads = true` access logging (`portal.access_audit`), client-side `GLTHENC1` file encryption with lease-bound keys, hardened QNAP/S3 endpoints, and resumable legacy FASTQ re-encryption.

    **Software controls alone do not constitute a HIPAA compliance claim or certification.** Before admitting real identifiable clinical data, the deploying organization must execute all operational rollout gates and complete the remaining **organizational and legal requirements**:

    - **Written Risk Analysis & Management Plan** (45 CFR § 164.308(a)(1)) — [Risk analysis & management (Draft)](program/risk-analysis-and-management.md)
    - **Policies, Procedures & Designated Privacy/Security Officers** (45 CFR § 164.316) — [HIPAA policies & procedures (Draft)](program/hipaa-policies-and-procedures.md)
    - **Workforce Security Training & Attestations** (45 CFR § 164.308(a)(5)) — [Workforce training & attestation (Draft)](program/workforce-training-and-attestation.md)
    - **Signed BAAs, Partner DUAs & Expert Determination** (45 CFR § 164.308(b), § 164.502(e)) — [BAA & DUA tracker (Draft)](program/baa-and-dua-tracker.md)

    Until those rollout gates and organizational/legal sign-offs are complete, run only de-identified, synthetic (`TST-*`), or non-human data. See [HIPAA implementation status](hipaa-status.md) and the [Production rollout guide](production-rollout-guide.md).

## Pages in this section

| Page | What it covers |
| --- | --- |
| [Production rollout guide](production-rollout-guide.md) | Step-by-step gated production rollout checklist (Gates 0–9), with explicit `STOP — Wait for Owner OK` checkpoints and non-software compliance prerequisites. |
| [GoliathApp inheritance](goliathapp-inheritance.md) | How GoliathOmics inherits GoliathApp: the pinned SHA, CI checkouts, schema apply order, Meta subclassing, the gateway wheel and the worker contract. Which platform controls apply automatically and which a child app must switch on. |
| [HIPAA implementation status](hipaa-status.md) | Per-item status (done, partial, missing) of the HIPAA plan, with file and commit evidence. |
| [HIPAA compliance plan](hipaa-compliance-plan.md) | The plan and implementation brief: deployment options, data rules, the ordered work items (V1, V2, O0–O24, S1–S10) and the GoliathApp prerequisites (G1–G8). |
| [Clinical minimum-necessary review (O10)](clinical-minimum-necessary.md) | Per-column destination table for `01_portal_clinical_schema.sql` (`tier 1 only`, `results tier as-is`, `results tier generalized`, `dropped`) enforced by O7 and O11. |
| [Risk analysis & management (Draft)](program/risk-analysis-and-management.md) | **Draft for owner & attorney review.** System inventory, threat/risk register, and remediation plan (§ 164.308(a)(1)). |
| [HIPAA policies & procedures (Draft)](program/hipaa-policies-and-procedures.md) | **Draft for owner & attorney review.** Written policies P-01 through P-08 covering governance, access, remote admin, sanctions, breach notification, contingency, disposal, and de-identification (§ 164.316). |
| [Workforce training & attestation (Draft)](program/workforce-training-and-attestation.md) | **Draft for owner & attorney review.** Role-based training curriculum (including students/collaborators) and attestation template (§ 164.308(a)(5)). |
| [BAA & DUA tracker (Draft)](program/baa-and-dua-tracker.md) | **Draft for owner & attorney review.** Vendor BAA status across Options 1–4, subcontractor checklist, and partner DUA/code-attestation checklist (§ 164.308(b), § 164.502(e)). |
| [Regulatory (SaMD)](../regulatory/README.md) | SaMD lifecycle and operational controls. |

## Related pages

- [Database population (PostgreSQL)](../architecture/database-population.md): apply order of the GoliathApp
  security modules and the Omics domain schema.
- [Deploy targets](../deploy-targets.md): verified database TLS (`verify-full`), storage credential sources
  (V1) and worker IP binding (W18, OD16).
- [Release, deploy, and enrollment](../operators/release.md): single-use, expiring worker enrollments and
  RunPod restart behaviour (V2).
- GoliathApp docs: [Layered security model](https://goliath-research.github.io/GoliathApp/platform-layered-security/),
  [Platform security Meta](https://goliath-research.github.io/GoliathApp/platform-security-meta/),
  [Enterprise security groundwork plan](https://goliath-research.github.io/GoliathApp/security/enterprise-security-groundwork-plan/),
  [Backup and restore runbook](https://goliath-research.github.io/GoliathApp/security/backup-and-restore-runbook/).
