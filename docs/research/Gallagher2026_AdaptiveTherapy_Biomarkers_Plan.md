# Gallagher et al. 2026 — adaptive therapy mathematical biomarkers (implementation plan)

**Status:** research / implementation plan (not operator runbook; no shipped code).  
**Source:** Gallagher K, Strobl MAR, Gatenby RA, Zhang J, Maini PK, Anderson ARA. *Mathematical Biomarkers of Adaptive Therapy Outcomes in Prostate Cancer.* JAMA Oncol. 2026;12(10):1079-1087. [doi:10.1001/jamaoncol.2026.2781](https://doi.org/10.1001/jamaoncol.2026.2781). Supplement 1 (eAppendix) is normative for fits, biomarker algebra, and bootstrap protocol.  
**Related:** [Prostate cancer options catalog (usage ch.25)](../usage/25-prostate-cancer-pack.md), [Wong2026 EM-Seq gaps](Wong2026_EMSeq_mCRPC_MethylPipeline_Gaps.md) (orthogonal methylation survival path), [semantic layer](../architecture/semantic-layer.md), [PostgreSQL population](../architecture/database-population.md).  
**Date:** 2026-12-03  
**Verdict:** GoliathOmics should host an **independent, open** reimplementation of the published methodology (paper + eAppendix only) as a clinical-dynamics feature separate from methyldeconv. **Do not** copy, vendor, or depend on the authors’ MathOnco / Mathematical-Biomarkers reference implementation. Implementation timing is TBD; this document pins scope, phases, and open decisions for phase 1.

**Claim boundary.** Research and reproducibility tooling only. Not FDA-cleared, not CLIA-validated, and **not** a clinical decision support product. Portal copy must label outputs research-use-only until an explicit regulatory program exists. The illustrative AT score cutoff (0.40) is not a validated clinical threshold ([Gallagher et al.](#source-citation) Discussion).

---

## Independence and provenance

| Rule | Detail |
|------|--------|
| Normative spec | Main article Methods + eAppendix Supplement 1 (Sections S1–S8, Tables S2, Figures S1–S3) |
| Forbidden dependency | MathOnco, `Mathematical-Biomarkers`, or any private author repository |
| Implementation | New package under `packages/adaptivetherapy` (proposed), Omics `ActionSpec` + Meta classes (proposed), tests against public cohort files |
| Citations | Gallagher et al. 2026; foundational model Strobl et al. 2021 ([doi:10.1158/0008-5472.CAN-20-0806](https://doi.org/10.1158/0008-5472.CAN-20-0806)); cohorts Bruchovsky et al. 2006, Zhang et al. eLife 2022 |

---

## Clinical problem (from the paper)

Adaptive hormone therapy modulates treatment on/off using tumor-burden feedback. Patient benefit is heterogeneous. Gallagher et al. fit a two-population tumor model to **first-cycle PSA kinetics**, then derive three mechanism-based biomarkers:

1. **Adaptive therapy (AT) score** — relative TTP benefit of adaptive vs continuous therapy  
2. **Expected TTP (eTTP)** — absolute TTP under a specified adaptive protocol  
3. **Expected mean daily dose (eMDD)** — mean drug exposure under that protocol  

Validation: CSPC Bruchovsky cohort *n* = 40 (Cox HR 0.49, 95% CI 0.31–0.76, *P* = .002); mCRPC Zhang cohort *n* = 13 (Spearman ρ = 0.76, *P* = .002). Parametric residual bootstrap (100 resamples, eAppendix S6.3) supplies 95% CIs and decision-stability checks.

---

## Tumor model

PSA is a **tumor-burden proxy**, normalized to baseline (see [open decisions](#open-decisions-phase-1-protocol-pinning)). Sensitive and resistant cell fractions *S*(*t*) and *R*(*t*) follow the Strobl virtual-patient model ([Gallagher et al.](#source-citation) Methods; Strobl et al. 2021):

$$
\frac{dS}{dt} = r_S\, S \left(1 - \frac{S+R}{K}\right) (1 - d_D D) - d\, S
$$

$$
\frac{dR}{dt} = r_R\, R \left(1 - \frac{S+R}{K}\right) - d\, R
$$

Constraints: \(r_S \ge r_R\) (cost of resistance); binary drug level \(D \in \{0,1\}\) per paper’s fixed-dose clinical assumption.

**First-cycle fit (eAppendix S2).** Estimate turnover \(\tau = d/r_S\) and carrying capacity \(K\) from cycle-1 PSA via bounded nonlinear least squares (RMSE objective). Fixed literature parameters from **Table S2** (eAppendix): \(r_S = 0.027\,\mathrm{day}^{-1}\), \(d_D = 1.5\), \(R_0 = 10^{-3} N_0\), resistance cost \(f_R = 0.1\) (maps to \(r_R\) via \(r_R = r_S - f_R\) per S2 — confirm against S2 wording in phase 1). **Inclusion:** fit quality \(R^2 \ge 0.5\) on cycle-1 PSA. **Identifiability:** turnover is structurally identifiable; \(K\) is only partially identifiable (paper Methods; S2.3).

---

## Biomarkers (eAppendix S3)

Full derivations live in **Section S3**. GoliathOmics phase 1 must transcribe S3 into tested reference functions without paraphrase drift. Sketch of the objects (symbols match paper supplement):

**Resistant doubling time** \(\delta(\kappa, R_f)\) at reference fraction \(R_f\) (open decision: \(2R_0\) vs \(0.6 N_0\) — S3.4).

**Baseline resistant-only TTP** \(TTP(0)\): time for resistant-only growth to progress at \(1.2\,N_0\) (20% growth criterion; main text Methods / S2.5).

**AT score** \(\Delta(\kappa)\) (dimensionless benefit vs continuous therapy), built from \(\delta(\kappa, 2R_0)\) and protocol-specific \(\kappa\) (eAppendix S3.1–S3.2). **Illustrative CT vs AT decision cut:** AT score **0.40** (main text Figure 4; not calibration-ready).

**Expected TTP** with discrete appointment overshoot \(\zeta\):

$$
eTTP = (1 + \Delta)\, TTP(0) + \zeta
$$

(\(\zeta\) encodes fixed-interval monitoring — S3.3.)

**Expected mean daily dose:**

$$
eMDD = \frac{T_{on}}{T_{on} + T_{off}}
$$

**Uncertainty (S6.3).** Parametric residual bootstrap: 100 resamples; 95% CIs on biomarkers; report flip rate across the 0.40 illustrative cutoff.

---

## Validation targets (reproduction acceptance)

| Cohort | Endpoint | Target (paper) | Tooling (proposed) |
|--------|----------|----------------|-------------------|
| Bruchovsky CSPC | Cox univariable AT score → TTP | HR 0.49 (0.31–0.76) | `lifelines` Kaplan–Meier + Cox; match censoring rules in S5 |
| Zhang mCRPC | Spearman AT score vs TTP | ρ = 0.76 | Same ingest; rank test |
| Zhang mCRPC | Cox AT score → TTP | HR 0.41 (0.16–1.07) | Document if underpowered *n* = 13 |
| Both | Bootstrap | 100 resamples, 95% CI | Bitwise agreement optional; rank stability required |

Benchmark phenomenological PSA metrics (nadir, time-to-nadir, doubling time) are **negative controls** (non-significant in paper S5).

---

## Open decisions (phase 1 — protocol pin)

These must be resolved in **phase 1** with a single pinned protocol document (checklist + golden-parameter JSON). No implementation phase starts until the checklist is signed off in the PR that closes phase 1.

| ID | Ambiguity | Options | Default for dry-run (TBD in phase 1) |
|----|-----------|---------|--------------------------------------|
| O1 | PSA normalization | First value vs per-patient maximum | Document both; pick one for reproduction tables |
| O2 | eTTP resistant reference \(R_f\) | \(2R_0\) vs \(0.6\,N_0\) (S3.4 text) | Match figure pipeline in S7 exemplar first |
| O3 | Nonlinear fit optimizer | Levenberg–Marquardt vs trust-region reflective | SciPy `least_squares` method pin + tolerance table |
| O4 | \(f_R\) / cost | Table S2 vs cohort-specific overrides in supplement | Table S2 for both cohorts unless S1 exclusion says otherwise |
| O5 | \(K\) override | Constant \(K\) hack mentioned in supplement fits | Reproduce author behavior vs strict identifiability — explicit branch in tests |
| O6 | Progression threshold | 1.2 \(N_0\) vs alternates in S2.5 | 1.2 \(N_0\) for primary; S2.5 alternate as secondary test |
| O7 | Treatment protocol mapping | Bruchovsky IAD vs Zhang 50%/baseline rule | Separate `TreatmentProtocol` Meta instances, not one-size config |
| O8 | Raw data in git | License-dependent | Checksum-only scripts in repo; no committed PHI unless license permits |

---

## Public data (checksum-verified fetch; no invented patients)

| Dataset | Location | Verification | License / notes |
|---------|----------|--------------|-----------------|
| Bruchovsky et al. 2006 clinical PSA | [Figshare v1](https://doi.org/10.6084/m9.figshare.16847362.v1), file `clinicalData.zip` | md5 `81c8d61686e8e309f7c59076c07358d4` | No license recorded on Figshare — **do not commit** raw archive in git until legal review |
| Zhang et al. eLife 2022 adaptive arm | [GitHub](https://github.com/cunninghamjj/Evolution-based-mathematical-models-significantly-prolong-response-to-Abiraterone-in-mCRPC), `TrialPatientData.xlsx` | SHA-256 at fetch time in script manifest | MIT repo; confirm file license on ingest |

**Proposed scripts (phase 4–5):** `scripts/adaptive_therapy/fetch_bruchovsky_clinical.sh` and `fetch_zhang_trial_data.sh` writing to `$(ADAPTIVE_THERAPY_DATA_ROOT)/` (env-only path, never defaulted to a demo path). Manifest JSON records checksum, fetch UTC timestamp, and source URL. Operators run fetch; **PostgreSQL is populated only from verified ingest actions**, not from baked-in demo rows.

---

## Proposed GoliathOmics architecture

Everything is a **Meta class** with **class methods** for actions (GoliathApp standing rules). GoliathApp does not know about child apps; all types and handlers live in GoliathOmics. UX must not require typed/pasted JSON blobs — structured forms bind to Meta fields. Timestamps: **UTC** in database and API.

### Package layout (proposed)

```
packages/adaptivetherapy/
  adaptivetherapy/
    model.py          # LotkaVolterra ODE, D(t) schedule
    first_cycle_fit.py
    biomarkers.py     # AT score, eTTP, eMDD
    bootstrap.py
    validation.py     # lifelines Cox/KM adapters
    ingest/           # PSA series parsers (public formats only)
  tests/
    synthetic_ode/    # phase 2 golden traces
    cohort_golden/    # phase 4–5 tolerance tables
```

Separate from `packages/methyldeconv` and methylation SamplePrep — no shared mutable state.

### Proposed Meta classes (sketch — not in DB today)

| Meta class (proposed) | Responsibility | Key class methods |
|---------------------|----------------|-------------------|
| `omics/PsaObservation` | Single PSA measurement | `validate()`, `normalized_value()` |
| `omics/PsaTimeSeries` | Longitudinal series + baseline policy | `from_ingest()`, `cycle1_window()` |
| `omics/TreatmentInterval` | On/off segment with UTC bounds | `duration_days()` |
| `omics/TreatmentCycle` | Cycle 1 boundaries per protocol | `extract_first_cycle()` |
| `omics/LotkaVolterraTumorModel` | ODE + parameters | `integrate()`, `psa_proxy()` |
| `omics/FirstCycleFit` | Bounded fit to cycle 1 | `fit()`, `rmse()`, `r_squared()`, `eligible()` |
| `omics/AdaptiveTherapyScore` | Δ(κ), decision vs 0.40 cut | `compute()`, `bootstrap_ci()` |
| `omics/ExpectedTtp` | eTTP + ζ | `compute()`, `bootstrap_ci()` |
| `omics/ExpectedMeanDailyDose` | eMDD | `compute()`, `bootstrap_ci()` |
| `omics/PatientCohort` | Bruchovsky / Zhang study containers | `cox_validate()`, `spearman_validate()` |

Namespace prefix follows existing `omics/*` clinical pattern ([semantic layer](../architecture/semantic-layer.md)). DDL + `goliath-omics-seed-meta-classes` arrive in **phase 6** only.

### Data flow

```mermaid
flowchart LR
  subgraph ingest["Ingest (verified public files)"]
    FS["Figshare clinicalData.zip"]
    GH["Zhang TrialPatientData.xlsx"]
    CHK["Checksum manifest"]
  end

  subgraph clinical["Clinical Meta (UTC)"]
    PSA["PsaTimeSeries"]
    CYC["TreatmentCycle / Intervals"]
  end

  subgraph model["Model package"]
    FIT["FirstCycleFit\n turnover, K"]
    BIO["AdaptiveTherapyScore\n eTTP, eMDD"]
    BOOT["bootstrap_ci\n 100 resamples"]
  end

  subgraph stats["Validation"]
    KM["Kaplan-Meier"]
    COX["Cox PH"]
  end

  FS --> CHK
  GH --> CHK
  CHK --> PSA
  CHK --> CYC
  PSA --> FIT
  CYC --> FIT
  FIT --> BIO
  BIO --> BOOT
  BOOT --> COX
  BOOT --> KM
```

*End-to-end PSA ingest → cycle-1 fit → biomarkers → uncertainty → cohort statistics.*

### Meta object relationships (proposed)

```mermaid
classDiagram
  class PsaTimeSeries {
    +List~PsaObservation~ observations
    +baseline_policy
    +cycle1_window()
  }
  class TreatmentCycle {
    +UTC start
    +UTC end
    +protocol_id
  }
  class FirstCycleFit {
    +turnover
    +K
    +r_squared
    +fit()
    +eligible()
  }
  class LotkaVolterraTumorModel {
    +r_S
    +r_R
    +d
    +d_D
    +integrate()
  }
  class AdaptiveTherapyScore {
    +delta_kappa
    +compute()
    +bootstrap_ci()
  }
  class ExpectedTtp {
    +eTTP
    +zeta
    +compute()
  }
  class ExpectedMeanDailyDose {
    +eMDD
    +compute()
  }
  class PatientCohort {
    +cohort_id
    +cox_validate()
    +spearman_validate()
  }

  PsaTimeSeries --> FirstCycleFit
  TreatmentCycle --> FirstCycleFit
  FirstCycleFit --> LotkaVolterraTumorModel
  FirstCycleFit --> AdaptiveTherapyScore
  AdaptiveTherapyScore --> ExpectedTtp
  AdaptiveTherapyScore --> ExpectedMeanDailyDose
  AdaptiveTherapyScore --> PatientCohort
```

### Pipeline trigger and PostgreSQL persistence (future)

**Trigger (proposed):** DomainProgram fixture `adaptive_therapy_biomarkers_research.program.json` on profile `samd_research` with `researchMode: clinical_dynamics` (name TBD), started via `methyl-workflow-run` / portal workflow instance — same enqueue pattern as other research programs ([orchestration](../usage/04-orchestration-workflow-run.md)).

**Worker action (proposed):** `omics.adaptive_therapy.compute_biomarkers` in `workers/methyl_worker` dispatching to `adaptivetherapy` package; idempotent writes keyed by study + patient + protocol hash.

**PostgreSQL population (when implemented — official scripts only):**

1. **Schema:** New Omics Meta DDL tranche in `database/schema/` for the classes above (phase 6). Apply via `scripts/apply_omics_schema.sh` on release bundle — no ad hoc DDL in operators’ shells.  
2. **Meta class registry:** `goliath-omics-seed-meta-classes` after DDL.  
3. **Action catalog:** `workflow_engine/sql_pg/seed_action_catalog.py --use-db` after `sync_cfg_profiles_and_action_catalog.py`.  
4. **DomainProgram:** `scripts/deploy_workflow_definitions.sh` compiles program JSON → `wf.workflow_def` / `wf.workflow_version`.  
5. **Runtime rows:** Workflow run creates `wf.workflow_instance` and node executions; **results** persist as Meta object rows (fit parameters, biomarker scalars, bootstrap CI arrays) via gateway write requests — timestamps UTC.  
6. **Ingest:** Optional `omics.adaptive_therapy.ingest_psa_cohort` writes `PsaTimeSeries` + `TreatmentInterval` from manifest-staged files under org-scoped storage — **never** from repo-committed patient CSVs unless license allows.

Mandatory minimal DB path for other products remains unrelated ([database population](../architecture/database-population.md)); adaptive therapy adds **optional** research seeds.

---

## Implementation phases and acceptance criteria

```mermaid
gantt
  title Adaptive therapy biomarkers (proposed sequence)
  dateFormat YYYY-MM-DD
  axisFormat %b %Y

  section Protocol
  Phase 1 pin open decisions           :p1, 2026-01-01, 30d

  section Core
  Phase 2 ODE + first-cycle fit        :p2, after p1, 45d
  Phase 3 biomarkers + bootstrap         :p3, after p2, 30d

  section Repro
  Phase 4 Bruchovsky reproduction        :p4, after p3, 30d
  Phase 5 Zhang + sampling checks        :p5, after p4, 30d

  section Product
  Phase 6 Meta UI research-only          :p6, after p5, 45d
```

Calendar ranges are placeholders; exit criteria are authoritative.

| Phase | Deliverable | Acceptance criteria |
|-------|-------------|---------------------|
| **1 — Protocol pin** | `docs/research/adaptive_therapy_protocol_v1.md` + parameter JSON | All [open decisions](#open-decisions-phase-1-protocol-pinning) resolved; cite Gallagher S1–S8; no code beyond fetch script stubs |
| **2 — Model + fit** | `packages/adaptivetherapy` ODE + `FirstCycleFit` | Unit tests reproduce synthetic ODE PSA within tolerance; bounded fit recovers planted \(\tau, K\); rejects \(R^2 < 0.5\) |
| **3 — Biomarkers** | S3-transcribed `compute()` + bootstrap | Golden tests vs hand-checked S3 exemplar numbers (from supplement, not author code); 100-resample CI width stable on synthetic noise |
| **4 — Bruchovsky** | Cox KM pipeline | HR 0.49 (0.31–0.76) within bootstrap MC tolerance; CONSORT inclusion *n* matches S1 flow |
| **5 — Zhang** | Rank + Cox + S6.4 sampling | Spearman ρ ≈ 0.76; document HR CI overlap; sampling-frequency stability curve qualitatively matches S6.4 (90% at 5–6 weeks) |
| **6 — Meta + UI** | Meta DDL seed, portal frame, RUO label | Research-use-only banner; no clinical decision language; workflow runnable on staging with checksum ingest only |

---

## Risks and intended use

| Risk | Mitigation |
|------|------------|
| **Not a clinical decision tool** | Hard RUO labeling; omit “recommend treatment” copy; no auto-scheduling of drug |
| **eTTP reproducibility gap** | O2/O5 may dominate; phase 4–5 report sensitivity grid; publish diff table vs paper when mismatch |
| **Small *n* (Zhang 13)** | Wide HR CIs expected; emphasize rank correlation primary |
| **Partial *K* identifiability** | Report turnover + fit diagnostics; do not over-interpret absolute eTTP without CI |
| **Figshare license gap** | Legal review before raw data in artifact store; checksum fetch only in CI |
| **Independent implementation drift** | Golden tests tied to supplement equations, not author repo outputs |

**Intended use:** academic reproduction, methods teaching, and integration testing for evolution-based scheduling research inside GoliathOmics. Physicians must not rely on this stack for dosing or treatment breaks.

---

## What this plan explicitly does not do

- Ship ODE code, database migrations, or Meta seeds in the planning PR  
- Import MathOnco reference implementations  
- Commit Bruchovsky/Zhang raw patient files without license clearance  
- Register SaMD claims or pivotal validation tiers  
- Replace empirical PSA monitoring in production clinical workflows  

---

## Source citation

<a id="source-citation"></a>Gallagher K, Strobl MAR, Gatenby RA, Zhang J, Maini PK, Anderson ARA. Mathematical Biomarkers of Adaptive Therapy Outcomes in Prostate Cancer. *JAMA Oncol.* 2026;12(10):1079-1087. doi:[10.1001/jamaoncol.2026.2781](https://doi.org/10.1001/jamaoncol.2026.2781). PMC:[PMC13448836](https://pmc.ncbi.nlm.nih.gov/articles/PMC13448836/).