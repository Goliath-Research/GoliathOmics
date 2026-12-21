# DHS271-002 — Technical questions for public Q&A

Updated **21 Dec 2026 (ET)**. Nothing has been emailed, submitted, or registered.

Use this file to send topic questions. Do not paste Goliath design choices into the email. Solicitation **§3.8** limits questions to technical information that improves understanding of the topic requirements. Questions that seek advice on a solution approach are unacceptable and will not receive a response.

## Deadline

| Event | Date |
|---|---|
| Technical questions due | **30 Dec 2026, 1:00 p.m. ET** |
| Send by | **29 Dec 2026**, so the email is in before the cutoff |
| Q&A posted on SAM.gov and https://sbir.dhs.gov/sbir/public | **6 Jan 2027** |
| Proposal deadline | **20 Jan 2027, 1:00 p.m. ET** |

**5 Jan 2027 is after the questions cutoff.** Use 5 Jan only to prepare the proposal revision that will follow the 6 Jan Q&A posting.

Send technical questions to **Danette Williams**, `danette.williams@hq.dhs.gov` [§3.8]. Direct topic-POC contact closed 7 Dec 2026. Questions received after 30 Dec 2026, 1:00 p.m. ET will not be considered.

## Why these questions exist

The locked public panel is **one** laboratory *E. coli* K-12 MG1655 WT culture and **18** native methylomes from naturalized isolates SC419, SC452, and SC469. Public archives did not yield 18 independent laboratory-propagated native methylomes with usable raw signal.

A plain classifier on that panel learns MG1655 versus SC strains. That call does not transfer to an incoming isolate of unknown strain. The internal Phase I design is deconvolution: estimate strain, condition, chemistry, and coverage from the sample, then classify residual origin. Identifiability requires a matched panel that public data do not supply. Keep that design out of the email.

DHS271-002 does not name a classifier architecture. The topic text does leave requirement questions:

- **Objective:** discern, for a given bacterial species, whether it was environmentally acquired versus laboratory propagated.
- **Phase I:** detect methylation patterns that help distinguish environmental from laboratory **growth conditions**; proof-of-concept workflow and small dataset with a usable discrimination signal and basic performance metrics.
- **End capability:** quantitative confidence measures of origin (environmental, laboratory-grown, or engineered).
- **Phase II:** infer pathogen origin; reference database; classification.

Ask DHS to clarify those requirements. Keep the two Goliath designs in the internal proposal files until the 6 Jan answers arrive.

## Paste-ready email

**To:** `danette.williams@hq.dhs.gov`  
**Subject:** Technical questions — DHS271-002, Solicitation 70RSAT27R00000006

```
Danette Williams,

Please find technical questions on topic DHS271-002, Bacterial Pathogen Origin Determination via Direct Methylome Sequencing, under solicitation 70RSAT27R00000006. These questions request clarification of the topic requirements.

1. The topic Objective asks for a workflow that can discern whether a given bacterial species was environmentally acquired versus laboratory propagated. Phase I asks for methylation patterns that help distinguish environmental from laboratory growth conditions. For Phase I evaluation, is the required demonstration origin-class discrimination, growth-condition discrimination, or both?

2. The Objective refers to discernment for a given bacterial species. Does Phase I require a per-sample origin call with a quantitative confidence measure, or is a cohort-level discrimination signal with basic performance metrics sufficient for Phase I?

3. Phase I names a proof-of-concept workflow and a small dataset. Are public nanopore datasets acceptable for that Phase I dataset, or does DHS require performers to generate new sequencing data in Phase I?

4. For the Phase I environmental class, are bacterial isolates of environmental origin that were later cultured in the laboratory acceptable, or must Phase I use DNA recovered from environmental material without laboratory passage?

5. For the Phase I laboratory class, does the topic require more than one independent laboratory-propagated culture or strain, or is a small feasibility panel acceptable if the claim boundary is stated?

6. The end capability names environmental, laboratory-grown, or engineered origin. Is the engineered class required in Phase I, or is Phase I limited to environmental versus laboratory?

7. The topic description states that a practical solution must work on low-input, mixed, degraded, and field-relevant samples. Are those stress tests required in Phase I, or are they part of the later operational capability?

8. Does DHS271-002 require a specific bacterial species, nanopore chemistry, modification caller, or data format for Phase I?

9. Phase II names a reference database and classification. Is a reference database required in the Phase I deliverable?

10. Will DHS provide any government-furnished samples, reference methylomes, or evaluation data for Phase I?

11. For an incoming bacterial isolate, does Phase I require an origin call when strain identity is not supplied as metadata?

Thank you,
[Name]
Goliath Research Inc.
```

Fill the sender name before sending. Do not attach the proposal drafts. Do not describe Goliath cohorts, classifiers, or sample counts in the email.

## Do not ask

These ask DHS to choose or approve a solution approach. §3.8 says they will not receive a response.

- Which of our two classifier designs should we use?
- Is a 1-versus-18 public panel acceptable for our proposal?
- Should we sequence extra laboratory K-12 strains?
- Is MG1655 versus SC419/SC452/SC469 a good Phase I panel?
- Should we deconvolve strain and condition before classifying origin?
- Will this design score well?

## After 6 Jan 2027

Read the posted Q&A before locking Sections II and III.

| If DHS answers | Then the proposal can |
|---|---|
| Phase I is growth-condition discrimination | Use the 18 natural samples as the condition panel; keep origin as the Phase II path |
| Phase I is origin-class discrimination, and a small public dataset is acceptable | Keep public data for bring-up. Still state that origin and strain are not identifiable on the 1-versus-18 lock. Train residual origin on the matched panel |
| Phase I requires origin calls on isolates of undeclared strain | Keep deconvolution and calibrated abstention in the committed Work Plan |
| Phase I requires two origin cohorts with laboratory replication | Sequence the 18-sample K-12 panel in T2. Keep SC resequencing contingent on MTA |
| Environmental class must be DNA without laboratory passage | The current G3 lock cannot be labeled as direct environmental DNA; the Work Plan must say so or add new sampling |
| Engineered, mixed, or degraded tests are required in Phase I | Move those items from stretch / later capability into the committed Work Plan |

Until those answers are posted, keep the deconvolution design in the internal files and keep the claim boundary: public data can show workflow function and strain confounding; residual origin classification needs a matched panel that the current public lock does not contain.
