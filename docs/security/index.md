# Security and HIPAA

**Status as of:** GoliathOmics `main` at `3470a80` (2026-12-11 UTC), which pins GoliathApp
`9d57a03290212e4241c462f9f151d712bf044f96` (GP-33, security contract `1.1.0`). GoliathApp `main` has since moved to `0a38c04`—adding `G2` scope binding, `G5` `anyOf`/`$defs` traversal, `G6` quiet-window reconciliation, `8581806` gateway secret policy, the OpenBao dynamic DB login cutover on the platform host, and the Nov 23 org-scoping/RBAC security PRs merged upstream (not yet active in GoliathOmics until the next pin bump; see [GoliathApp inheritance](goliathapp-inheritance.md#goliathapp-commits-after-the-pin)).

!!! warning "GoliathOmics is not yet ready for identifiable patient data"
    GoliathOmics inherits GoliathApp's enterprise security controls (security contract `1.1.0` pinned at `9d57a03`) and completes Phase A hygiene controls (`O2`, `O4`, `S2`, `O1`, `O3`, `O6`), Phase B codes, classification, read audit, and consent controls (`O21`, `O22`, `O5`, `O24`, `O13`, `O12`, `O23`), and Phase C de-identification and results-tier controls (`O10`, `O7`, `O14`, `O8`, `O9`, `O15`, `O11` history clean-up; O11 field encryption waits for GoliathApp `G1`). The remaining Omics-specific HIPAA phases (Phases D–G: on-prem worker profile, remote-admin sessions, external-storage controls `S1`–`S10`, erasure, restore drill) and organizational sign-off remain incomplete or in draft. Until those items land, run only de-identified, synthetic (`TST-*`), or non-human bacterial data. See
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
