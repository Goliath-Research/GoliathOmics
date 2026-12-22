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

### Single-sample inference workflow (no metadata)

1. **Infer chemistry** from read QC and BAM metadata (`median_qscore`, homopolymer indel rate, `MM`/`ML` probability profile, `@RG`/`@PG` tags).
2. **Apply chemistry calibration** (WGA floor, Dam/Dcm ceiling, and bridge offset $\hat{\delta}_{\text{chem},m}$; mask or down-weight marks unsupported on R9.4.1 such as all-context `m4C`).
3. **Subtract estimated nuisance components** (strain RM repertoire baseline, coverage, and inferred growth-condition shift $\hat{\gamma}_{\text{cond},m}$).
4. **Score residual origin** ($\hat{\tau}_{\text{origin}}$) with **calibrated abstention** whenever chemistry uncertainty or strain holdout leaves the residual underpowered.
