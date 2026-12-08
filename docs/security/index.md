# Security and HIPAA

**Status as of:** GoliathOmics `main` at `4107b6a` (2026-12-08 02:15 UTC), which pins GoliathApp
`b76ee22228e5bec08be05630d7827dd23747c27f`. GoliathApp `main` has since moved to `6087658` (follow-up
fixes only; see [GoliathApp inheritance](goliathapp-inheritance.md#goliathapp-commits-after-the-pin)).

!!! warning "GoliathOmics is not yet ready for identifiable patient data"
    GoliathOmics inherits GoliathApp's enterprise security controls, and the pin bump (O0) that activates
    them has landed. The Omics-specific HIPAA work (coded IDs, field classification and read audit,
    de-identification, least-privilege gateway login, output closure, external-storage controls) is
    **planned, not implemented**. Until those items land, run only de-identified or synthetic data. See
    [HIPAA implementation status](hipaa-status.md).

## Pages in this section

| Page | What it covers |
| --- | --- |
| [GoliathApp inheritance](goliathapp-inheritance.md) | How GoliathOmics inherits GoliathApp: the pinned SHA, CI checkouts, schema apply order, Meta subclassing, the gateway wheel and the worker contract. Which platform controls apply automatically and which a child app must switch on. |
| [HIPAA implementation status](hipaa-status.md) | Per-item status (done, partial, missing) of the HIPAA plan, with file and commit evidence. |
| [HIPAA compliance plan](hipaa-compliance-plan.md) | The plan and implementation brief: deployment options, data rules, the ordered work items (V1, V2, O0–O24, S1–S10) and the GoliathApp prerequisites (G1–G8). |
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
