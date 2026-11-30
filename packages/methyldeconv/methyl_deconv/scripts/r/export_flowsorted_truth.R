#!/usr/bin/env Rscript
suppressPackageStartupMessages({
  library(minfi)
  library(Biobase)
  library(jsonlite)
})
args <- commandArgs(trailingOnly = TRUE)
rda_path <- if (length(args) >= 1) args[[1]] else "/tmp/FsBlood_EPIC.rda"
out_path <- if (length(args) >= 2) args[[2]] else "/tmp/flowsorted_normalmix.json"

env <- new.env()
load(rda_path, envir = env)
obj <- get("FlowSorted.Blood.EPIC", envir = env)
pd <- pData(obj)
mix <- pd[pd$CellType == "MIX", , drop = FALSE]
mix <- mix[order(mix$Array_well), , drop = FALSE]

ord <- c("CD8T", "CD4T", "NK", "Bcell", "Mono", "Neu")
rows <- list()
for (k in seq_len(nrow(mix))) {
  fracs <- as.numeric(unlist(mix[k, ord])) / 100.0
  rows[[length(rows) + 1]] <- list(
    vignette_id = paste0("MIX_", k),
    geo_title = as.character(mix$Sample_Name[k]),
    array_well = as.character(mix$Array_well[k]),
    proportions = as.numeric(fracs),
    source = "FlowSorted.Blood.EPIC::pData columns CD8T,CD4T,NK,Bcell,Mono,Neu (percent/100)"
  )
}

write_json(
  list(
    gse = "GSE110554",
    citation = "Salas et al. 2018; FlowSorted.Blood.EPIC ExperimentHub EH1136",
    cell_type_order = ord,
    mixtures = rows,
    source_note = "ExperimentHub FlowSorted.Blood.EPIC (EH1136); vignette order != Array_well order"
  ),
  out_path,
  auto_unbox = TRUE,
  pretty = TRUE
)
cat("Wrote", out_path, "\n")