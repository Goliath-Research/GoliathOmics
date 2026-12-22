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
