# SC419 / SC452 / SC469 availability check

Checked **21 Dec 2026**. Nothing was emailed. Strain inquiries need David’s approval before sending.

Question: can the three naturalized strains be obtained for R10.4.1 resequencing, the 36-sample route?

## What the sources show

SC419, SC452, and SC469 are naturalized environmental *E. coli* isolates from Ishii et al. 2006, Lake Superior watersheds, Minnesota. Breckell and Silander used them at Massey University, Auckland, for the G3 methylation study: 18 native samples, R9.4.1, ENA `PRJEB57097`.

Isolation metadata from Breckell and Silander, *Microbiol Resour Announc* 2020, Table 1, citing Ishii 2006:

| Strain | Sample date | Location in 2020 Table 1 | Assembly BioSample label already locked |
|---|---|---|---|
| SC419 | 2005-08-15 | Sediment | Sediment |
| SC452 | 2005-08-15 | Upshore | Soil |
| SC469 | 2005-09-19 | Surface water | Water |

All three are St. Louis River shore near Lake Superior. The locked manifests keep the assembly BioSample isolation labels. The 2020 table is the finer sampling description.

No ATCC, DSMZ, or CGSC/ECGRC catalog listing for SC419, SC452, or SC469 was found on 21 Dec 2026. They appear to be lab-held strains. The G3 data-availability statement covers sequence and analysis files only: Figshare `10.6084/m9.figshare.21569292`, ENA `PRJEB57097`, GitHub `GeorgiaBreckell/Methylation`. The 2020 genome paper deposits sequences and reads in ENA. Neither statement offers strain distribution.

Published contacts:

- G3 corresponding authors: Georgia Breckell `georgiabreckell@gmail.com`; Olin Silander `olinsilander@gmail.com`. G3 lists Silander’s present address then as Ministry for Primary Industries, Auckland.
- Original isolating lab: Michael J. Sadowsky, University of Minnesota, `Sadowsky@umn.edu` in Ishii 2006. A U.S. source would avoid NZ export/import if the collection is still held there. Current holding is unconfirmed.

K-12 laboratory panel, catalog material:

| Strain | Catalog IDs checked 21 Dec 2026 | Biosafety on catalog record |
|---|---|---|
| MG1655 | ATCC 700926; DSM 18039; CGSC 6300 | ATCC Genome Portal BSL-1; DSMZ/BacDive risk group 1 |
| BW25113 | CGSC 7636; DSM 27469 | DSMZ risk group 1. No ATCC listing confirmed in this check |
| W3110 | ATCC 27325; DSM 5911 | ATCC Genome Portal BSL-1; DSMZ risk group 1 |

Yale CGSC was discontinued on 1 Jan 2024. CGSC-numbered K-12 stocks now ship from the *E. coli* Genetic Resource Center. The 18-sample K-12 route has no strain-order risk.

## Implication for the proposal

The 36-sample route currently rests on strains with no catalog listing. Before 20 Jan 2027 it needs either:

1. A reply from Breckell/Silander or Sadowsky confirming the strains can be shared under MTA, at what biosafety level, and on what timeline, or
2. Contingent framing: the **18-sample K-12 route is the committed base**. Sequence MG1655, BW25113, and W3110 under the six G3 conditions on R10.4.1. Keep the public SC419/SC452/SC469 R9.4.1 methylomes as the natural panel. Treat chemistry as a deconvolution nuisance term.

The 18-sample route still varies origin and strain independently: 3 laboratory strains and 3 naturalized strains, each under 6 conditions. Chemistry remains collinear with origin in training, because laboratory samples would be R10.4.1 and public natural samples are R9.4.1. Chemistry is known for each run, including an incoming sample, so it can be estimated as a nuisance term. The 36-sample route removes that collinearity.

A yes under MTA before submission can be cited as strain access. Silence leaves the contingent framing.

Biosafety: K-12 catalog strains above are BSL-1 / risk group 1. SC419, SC452, and SC469 are environmental isolates, not K-12. Confirm their classification with the source lab. Do not assume BSL-1.

## Draft inquiry to Massey authors

Not sent. David’s approval required.

**To:** `olinsilander@gmail.com`, `georgiabreckell@gmail.com`  
**Subject:** Availability of *E. coli* SC419, SC452, SC469 for resequencing — DHS SBIR proposal

```
Dear Dr. Silander and Dr. Breckell,

I am preparing a U.S. DHS SBIR Phase I proposal (topic DHS271-002, bacterial origin determination via nanopore methylome sequencing) due January 20, 2027. Your G3 study of SC419, SC452 and SC469 across six growth conditions is the natural-isolate panel our design builds on.

Public archives hold only one laboratory-propagated E. coli methylome, so Phase I would sequence a matched K-12 laboratory panel (MG1655, BW25113, W3110) under your six conditions. Ideally we would also resequence SC419/SC452/SC469 on current R10.4.1 chemistry under the same conditions, so chemistry is not confounded with origin.

Are the three SC strains available to share under a material transfer agreement for culture and resequencing in the United States? If so, could you tell me the biosafety classification under which you handle them, any conditions on use or redistribution, and the likely timeline? If the strains are no longer held at Massey, do you know whether the Sadowsky lab at the University of Minnesota still holds them?

I am not asking for shipment now — only whether access is possible, so the proposal can state it accurately. Any reply before mid-January would help; I understand if the answer is no.

Thank you for the published dataset, which made this design possible.

David Izada Rodriguez
Goliath Research Inc
davidizadar@goliathresearch.com
```

## Optional second inquiry to the isolating lab

Not sent. Use only if David wants a U.S. source asked in parallel.

**To:** `Sadowsky@umn.edu`  
**Subject:** Availability of *E. coli* SC419, SC452, SC469 from the Lake Superior watershed collection

```
Dear Dr. Sadowsky,

I am preparing a U.S. DHS SBIR Phase I proposal on bacterial origin determination via nanopore methylome sequencing, due January 20, 2027. The design uses naturalized E. coli isolates SC419, SC452 and SC469 from the Lake Superior watershed collection described in Ishii, Ksoll, Hicks and Sadowsky, Appl Environ Microbiol 2006.

Are those three strains still held in your laboratory, and could they be shared under a material transfer agreement for culture and resequencing in the United States? If so, I would also need the biosafety classification, any conditions on use, and a likely timeline. I am not requesting shipment now.

Thank you,
David Izada Rodriguez
Goliath Research Inc
davidizadar@goliathresearch.com
```

The Ishii 2006 email is the published corresponding-author address from 2006. Confirm it is still current before sending.

## Sources

- Breckell and Silander, G3, jkac310 / PMC9911048: https://pmc.ncbi.nlm.nih.gov/articles/PMC9911048/
- Breckell and Silander, Microbiol Resour Announc 2020: https://pmc.ncbi.nlm.nih.gov/articles/PMC7498420/
- Ishii et al., Appl Environ Microbiol 2006: https://pmc.ncbi.nlm.nih.gov/articles/PMC1352292/
- ATCC 700926 MG1655: https://www.atcc.org/products/700926
- ATCC 27325 W3110: https://www.atcc.org/products/27325
- DSMZ 27469 BW25113: https://www.dsmz.de/collection/catalogue/details/culture/DSM-27469
- DSMZ 5911 W3110: https://www.dsmz.de/collection/catalogue/details/culture/DSM-5911
- BacDive MG1655: https://bacdive.dsmz.de/strain/4902
- ECGRC / former CGSC: https://ecgrc.net/CGSC/index.php
