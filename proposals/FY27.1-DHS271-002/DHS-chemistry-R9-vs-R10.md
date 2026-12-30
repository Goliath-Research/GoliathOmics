# Nanopore Chemistry Comparison: R9.4.1 vs. R10.4.1 (DHS271-002)

> **Context:** In the DHS271-002 Phase I study design, the public naturalized-isolate panel (`SC419`, `SC452`, `SC469`; 18 native samples from Breckell & Silander, G3 2022, ENA `PRJEB57097`) was sequenced on legacy **R9.4.1** flow cells and archived as `FAST5`, whereas the laboratory panel (`LAB_MG1655_WT_5kHz`, `PRJNA1172918`, and newly sequenced *E. coli* K-12 strains) uses current **R10.4.1 (Kit 14, 5 kHz)** chemistry delivered as `POD5` / live-called `MM`/`ML`-tagged `uBAM`.

---

## 1. Pore Physics, Basecalling Accuracy, and Raw File Format

| Property | R9.4.1 (legacy) | R10.4.1 (Kit 14, current) |
|---|---|---|
| **Pore reader** | Single constriction (~5–6 bp footprint) | Dual reader head (~9 bp footprint) |
| **Sampling rate** | 4 kHz | 5 kHz |
| **Simplex accuracy** | ~94–96% (Q12–Q15) | **~99%+ (Q20+)** |
| **Homopolymers** | Frequent indel errors in runs ≥4 bp | Sharply reduced homopolymer indels |
| **Raw file format** | Legacy `FAST5` (HDF5; one file per read or multi-FAST5; slow, large, deprecated by ONT) | Native `POD5` (Apache Arrow columnar; fast random access, smaller) or live-called `uBAM` |

---

## 2. Modification Calling (`m6A`, `m4C`, `5mC`)

Chemistry differences affect native base-modification calling more than any other step:

- **Model availability and mark coverage:**
  - Current all-context bacterial modification models (`6mA`, `4mC`, `5mC` in Dorado `sup v5`) target **R10.4.1 (5 kHz)**.
  - On **R9.4.1**, native `MM`/`ML` models are older and more limited: `5mC`/`6mA` calls carry higher noise, and all-context `4mC` support is weak or unavailable. In the original G3 2022 study, `SC419`/`SC452`/`SC469` methylation was detected via `Nanodisco` raw-signal comparison against WGA controls rather than direct `MM`/`ML` calling.
- **Baseline and occupancy shifts:** Even at identical methylated motifs (e.g., Dam `GATC` or Dcm `CCWGG`), R9.4.1 and R10.4.1 exhibit systematic differences in:
  - **Mean methylation fraction (β)** at true methylated sites (different sensitivity and posterior confidence distributions).
  - **False-positive rate** at unmethylated cytosines and adenines (higher background on R9.4.1).
  - **Strand bias** (`+` vs. `-` strand concordance) and calling accuracy adjacent to homopolymers.
  - **Empirical precedent (human 5mC):** In a paired 2025 study of 6 human renal cell carcinoma (RCC) samples sequenced on both R9 and R10 flow cells (Shi et al., *Serican J. Med.* 2025;2(2), [`doi:10.17161/sjm.v2i2.23664`](https://doi.org/10.17161/sjm.v2i2.23664), `PMID: 41658019`, `PMCID: PMC12880221`), overall 5mC correlated strongly, yet **R9 systematically overestimated 5mC at hypomethylated regions (mostly promoters) and underestimated 5mC at hypermethylated regions (enriched at intronic/intergenic regions)**—a systematic dynamic-range compression toward the middle driven by lower R9 accuracy (especially near homopolymeric elements) causing elevated false-positive and false-negative calls. Batch-correction software (`limma`) largely mitigated these systematic errors and restored paired-sample clustering. *(Scope caveat: human 5mC precedent for correctability, not a direct bacterial 6mA performance claim.)*

---

## 3. Downstream Alignment and Extraction Effects

- **Read and base retention:** Higher per-base Q-scores on R10.4.1 result in fewer bases dropped by `GoliathExtractor`'s `min_phred=20` filter and fewer reads dropped by `min_mapq=30`, increasing effective coverage and motif enrichment Z-scores per gigabase of sequencing.
- **Motif boundary fidelity:** Reduced indel rates near homopolymers and motif edges lower the chance of missed motif instances when aligning to strain-specific draft assemblies (`GCA_902810255.1`, `GCA_902810195.1`, `GCA_902810165.1`).

---

## 4. Confounding Impact on DHS271-002 and Mitigations

Because the public natural isolates (`SC419`/`SC452`/`SC469`) are **R9.4.1** and the newly sequenced K-12 laboratory strains are **R10.4.1**, **chemistry is collinear with origin** on the primary two-panel comparison. A naive site-level classifier trained on raw occupancy values would separate *"R10.4.1 vs. R9.4.1"* rather than *"laboratory vs. natural"*.

**Required mitigations:**

1. **Prefer motif-level features over raw per-site β-values:** Emphasize RM-system motif presence/absence, motif-class ratios, and phasevarion ON/OFF switches rather than small per-site occupancy differences.
2. **Calibrate each chemistry against its own WGA unmethylated control:** Use `CTRL_MG1655_WGA_5kHz` for R10.4.1 and `CTRL_SC419_WGA` / `CTRL_SC452_WGA` / `CTRL_SC469_WGA` for R9.4.1 to equalize per-chemistry false-positive rates and `modFDR` thresholds.
3. **Model chemistry explicitly as a deconvolution covariate:** Include sequencing chemistry alongside strain, growth condition, and coverage in the nuisance deconvolution model, and report **calibrated abstention / uncertainty** wherever chemistry and origin cannot be cleanly separated.
4. **Contingent matched-chemistry control:** If MTA access to `SC419`, `SC452`, and `SC469` is confirmed, the contingent 36-sample R10.4.1 resequencing route breaks chemistry–origin collinearity completely.

---

## 5. Unified Ingest Path Across Both Formats

> Newly sequenced R10.4.1 isolates delivered as native `POD5` (or live-called `MM`/`ML`-tagged `uBAM`) and legacy R9.4.1 public natural-isolate `FAST5` archives enter the same `GoliathOmics` path via a pluggable, chemistry-matched basecalling/format-normalization step (converting R9.4.1 `FAST5` to `POD5` via `pod5 convert fast5` where required, with no conversion for native R10.4.1 `POD5`) that emits standardized `MM`/`ML`-tagged `uBAM`. From `uBAM` onward, both cohorts traverse the identical portable pipeline—`GoliathAlign` (`MojoLongReadAlign` in Mojo on AMD ROCm, NVIDIA, or CPU) → `GoliathExtractor --mod-bam` (Zstd HDF5) → `MojoMotifProfile` → `bacterial_motif_compare` (joined on canonical motif identity across strain assemblies), with sequencing chemistry explicitly modeled as a covariate.

---

## 6. Using R9.4.1 and R10.4.1 References for Deconvolution

Treat observed methylation for sample $i$ and canonical motif $m$ as an additive decomposition:

$$y_{i,m} = \mu_m + \alpha_{\text{strain}(i),m} + \gamma_{\text{cond}(i),m} + \delta_{\text{chem}(i),m} + \tau_{\text{origin}(i),m} + \varepsilon_{i,m}$$

Use **four reference anchors** to estimate and remove chemistry ($\delta_{\text{chem}}$) and growth-condition ($\gamma_{\text{cond}}$) nuisance effects before scoring residual origin ($\tau_{\text{origin}}$):

1. **Per-chemistry WGA controls → zero-floor calibration (false-positive baseline):**
   - References: `CTRL_MG1655_WGA_5kHz` (**R10.4.1**) and `CTRL_SC419_WGA`, `CTRL_SC452_WGA`, `CTRL_SC469_WGA` (**R9.4.1**).
   - Because WGA DNA is biologically unmethylated on both platforms, non-zero calls measure pure chemistry + caller background ($\delta^{\text{FP}}_{\text{chem},m}$). Estimate per-chemistry, per-mark (`m6A`, `m4C`, `5mC`) false-positive rates and calibrate `modFDR` / call thresholds so unmethylated sites align to a common zero.

2. **Conserved Dam/Dcm motifs → active-ceiling calibration (occupancy gain/compression):**
   - References: Dam (`m6A:GATC:2`) and Dcm (`5mC:CCWGG:2`), active across both K-12 lab strains and all three SC natural isolates.
   - Anchor each sample's motif methylation between its chemistry-specific WGA floor ($b_{\text{chem}}$) and conserved Dam/Dcm ceiling ($c_{\text{chem}}$) to remove global sensitivity/offset shifts without flattening rare RM motifs or phasevarion switches:

   $$\tilde{y}_{i,m} = \operatorname{clip}\!\left(\frac{y_{i,m} - b_{\text{chem}(i)}}{c_{\text{chem}(i)} - b_{\text{chem}(i)}},\ 0,\ 1\right)$$

3. **Matched 6-condition designs within each chemistry → isolate growth condition ($\gamma_{\text{cond}}$):**
   - Both the 18 public **R9.4.1** SC samples and the 18 newly sequenced **R10.4.1** K-12 samples span the same six G3 conditions (`M9 25°C`, `M9 37°C rep1/rep2`, `LB 37°C`, `M9 42°C`, `M9 96h`).
   - Within-strain contrasts ($y_{\text{strain},c} - y_{\text{strain},\text{M9\_37C}}$) cancel both strain and chemistry, enabling clean estimation of $\gamma_{\text{cond}}$ inside each chemistry and testing whether condition shifts generalize across R9.4.1 and R10.4.1.

4. **Matched-strain R9/R10 bridge reference → directly identify residual $\delta_{\text{R10}-\text{R9},m}$:**
   - Floor/ceiling scaling handles global linear shifts, but if all laboratory samples are R10.4.1 and all natural samples are R9.4.1, mark- or motif-specific chemistry bias (especially `m4C` or rare RM motifs) remains collinear with origin.
   - Including a matched-strain bridge—the exact same *E. coli* K-12 **MG1655** measured on both R9.4.1 and R10.4.1 (e.g., pairing a public R9.4.1 MG1655 WT run with `LAB_MG1655_WT_5kHz`, or sequencing one K-12 aliquot on both chemistries)—holds strain, condition, and origin constant so the difference directly estimates residual chemistry bias without waiting on SC strain MTAs:

   $$\hat{\delta}_{\text{R10}-\text{R9},m} = y_{\text{MG1655,R10},m} - y_{\text{MG1655,R9},m}$$

   - If MTA access to `SC419`, `SC452`, and `SC469` is confirmed, the contingent 36-sample R10.4.1 resequencing route removes the chemistry axis altogether.

> **Supporting empirical precedent (with honest scope boundary):** Shi et al. (*Serican J. Med.* 2025;2(2), [`doi:10.17161/sjm.v2i2.23664`](https://doi.org/10.17161/sjm.v2i2.23664), `PMID: 41658019`, `PMCID: PMC12880221`) showed in 6 paired human RCC samples sequenced on both R9 and R10 flow cells that the R9→R10 effect is **systematic middle-compression** (R9 overestimates hypomethylated promoters and underestimates hypermethylated intronic/intergenic regions), not random noise, and that batch correction (`limma`) largely removes it and restores paired-sample clustering. That pattern directly motivates calibrating both the **floor** ($b_{\text{chem}}$ via WGA controls) and **ceiling** ($c_{\text{chem}}$ via conserved Dam/Dcm motifs) alongside the paired **MG1655 bridge** ($\hat{\delta}_{\text{R10}-\text{R9},m}$). **Caveat:** Shi et al. evaluated **human 5mC**, whereas the DHS271-002 bacterial signal is dominated by **6mA** (with secondary 5mC and 4mC); cite this study strictly as **precedent that R9→R10 bias is systematic and correctable**, not as a direct bacterial performance claim.

### Verified public bridge & companion accessions (checked on ENA, 22 Dec 2026)

| Study | Run | Strain / sample | Chemistry / instrument | Format & size | Role / caveat |
|---|---|---|---|---|---|
| `PRJEB22772` | `ERR2137851` | *E. coli* K-12 MG1655 (`marc_E_coli_K12_MG1655`) | R9.4 1D (`MinION`) | `OXFORDNANOPORE_NATIVE` (`FAST5.tar.gz`, `287 GB`) | Public R9.4 native signal archive; note R9.4 (early MinION) and very large tarball (`ERR2137852` 2D is `121 GB`). |
| `PRJNA559199` | `SRR10032546` | *E. coli* K-12 MG1655 ATCC 47076 | R9.4.1-era (`MinION`, Tourancheau et al. 2021) | `FASTQ` only (`1.92 Gb`, `196,497` reads; paired WGA `SRR10032545`) | Sequence backup only — raw signal (`FAST5`) is **not** attached on ENA, so it cannot be re-basecalled into `MM`/`ML` uBAM. |
| `PRJEB74343` | `ERR12997173` | *E. coli* K-12 MG1655 (`ecoli_K-12_MG1655`) | `PromethION` (chemistry unspecified in ENA record) | `OXFORDNANOPORE_NATIVE` (`23.4 GB`) | Verify flow-cell/kit metadata inside tarball header before treating as R9.4.1 vs. R10.4.1. |
| `PRJEB85558` | `ERR17025883` | *E. coli* K-12 MG1655 DSM 18039 | **R10.4.1 5 kHz** (`PromethION`) | **Single combined `6mA+4mC+5mC` `BAM`** (`2.18 GB`, `184,984` reads, `2.08 Gb`) | Independent R10.4.1 3-mark companion check (not an R9 bridge; `ERR17029706` holds the `23.4 GB` raw archive). |

### Single-sample inference workflow (no metadata)

1. **Infer chemistry** from read QC and BAM metadata (`median_qscore`, homopolymer indel rate, `MM`/`ML` probability profile, `@RG`/`@PG` tags).
2. **Apply chemistry calibration** (WGA floor, Dam/Dcm ceiling, and bridge offset $\hat{\delta}_{\text{chem},m}$). Keep `m4C` motif presence/absence: K-12 is largely `m4C`-negative, while natural isolates carry strain-specific Type II/III `m4C` systems. R9.4.1 all-context `m4C` occupancy is noisier than R10.4.1, so treat `m4C` primarily as repertoire, not as a cross-chemistry occupancy measurement.
3. **Subtract estimated nuisance components** (strain RM repertoire baseline, coverage, and inferred growth-condition shift $\hat{\gamma}_{\text{cond},m}$).
4. **Score residual origin** ($\hat{\tau}_{\text{origin}}$) with **calibrated abstention** whenever chemistry uncertainty or strain holdout leaves the residual underpowered.

---

## 7. Modeling Scope: 1 Lab Sample vs. 18 Natural Samples (6 Conditions)

- **Why a supervised 2-class origin classifier is NOT identifiable on `1 + 18`:** With `n_lab = 1` (`LAB_MG1655_WT_5kHz`) and `n_natural = 18` (`SC419`/`SC452`/`SC469` × 6 conditions), there is zero within-class laboratory variance (no condition variation, no second lab strain), and chemistry (`R10.4.1` vs. `R9.4.1`) plus strain (`MG1655` vs. `SC*`) are completely collinear with origin. A binary classifier on `1 + 18` cannot claim origin performance or two-class cross-validated balanced accuracy.
- **What IS scientifically valid on `1 + 18`:** A **one-class natural-envelope / out-of-distribution (OOD) anomaly prototype**:
  1. Fit the natural methylation envelope and within-strain condition shifts ($\hat{\gamma}_{\text{cond}}$ across `M9 25°C`, `M9 37°C`, `LB 37°C`, `M9 42°C`, `M9 96h`) on the **18 natural samples** (training on `SC419` + `SC452` across 5 conditions).
  2. Validate **in-distribution calibration** on the locked holdouts (whole condition `42°C` on `SC419`/`SC452`, and whole strain `SC469` across all 6 conditions) to measure false-alarm rates under unseen strain and stress.
  3. Apply chemistry calibration (Section 6) to `LAB_MG1655_WT_5kHz` and score it as a **feasibility bring-up anomaly check**—explicitly framed as a pipeline and nuisance-envelope demonstration until the matched multi-strain, multi-condition laboratory panel is sequenced.
