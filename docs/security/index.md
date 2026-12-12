# Security and HIPAA

**Status as of:** GoliathOmics HIPAA Phase E-1 (2026-12-12 UTC), pinning GoliathApp
`88d788ab0d7472d82026ed993eb24d20e216d3c0` (all platform HIPAA prerequisites **G1–G8** active, including G1 live `restricted` field encryption, G2 short-lived storage grant issuer, G3 `storage_object` lease-bound data keys, G5 deep schema validation, and G8 OpenBao Transit KEK; see [GoliathApp inheritance](goliathapp-inheritance.md)).

!!! warning "GoliathOmics is not yet ready for identifiable patient data"
    GoliathOmics inherits GoliathApp's enterprise security controls (pinned at `88d788a` with G1–G8 active) and completes Phase A hygiene controls (`O2`, `O4`, `S2`, `O1`, `O3`, `O6`), Phase B codes, classification, read audit, and consent controls (`O21`, `O22`, `O5`, `O24`, `O13`, `O12`, `O23`), Phase C de-identification and results-tier controls (`O10`, `O7`, `O14`, `O8`, `O9`, `O15`, `O11` history clean-up), Phase D on-prem worker profile & remote-admin sessions (`O16`, `O17`), and Phase E-1 external-storage foundations (`S1`, `S5`, `S3`, `S4`). The remaining Omics HIPAA phases (Phase E-2 external-storage operations `S6`–`S10`, Phase F erasure/restore drill `O19`/`O20`, Phase G identity vault `O18`, and organizational sign-off) remain incomplete or in draft. Until those items land, run only de-identified, synthetic (`TST-*`), or non-human bacterial data. See
    [HIPAA implementation status](hipaa-status.md).

## Pages in this section

| Page | What it covers |
| --- | --- |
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
