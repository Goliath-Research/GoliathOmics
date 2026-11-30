#!/usr/bin/env Rscript
suppressPackageStartupMessages({
  library(minfi)
  library(Biobase)
})
args <- commandArgs(trailingOnly = TRUE)
rda_path <- if (length(args) >= 1) args[[1]] else "/tmp/FsBlood_EPIC.rda"
probe_rda <- if (length(args) >= 2) args[[2]] else "/tmp/IDOLOptimizedCpGs.rda"
out_path <- if (length(args) >= 3) args[[3]] else "/tmp/GSE110554_noob_betas_idol.tsv.gz"

load(probe_rda)
probes <- as.character(IDOLOptimizedCpGs)

env <- new.env()
load(rda_path, envir = env)
obj <- get("FlowSorted.Blood.EPIC", envir = env)
pd <- pData(obj)
noob <- preprocessNoob(obj)
beta <- getBeta(noob)
colnames(beta) <- as.character(pd$Array_well)
ix <- match(tolower(probes), tolower(rownames(beta)))
sub <- beta[ix, , drop = FALSE]
rownames(sub) <- probes

con <- gzfile(out_path, "wt")
writeLines(paste(c("probe_id", colnames(sub)), collapse = "\t"), con)
for (i in seq_len(nrow(sub))) {
  vals <- format(unlist(sub[i, , drop = FALSE]), digits = 12)
  writeLines(paste(c(rownames(sub)[i], vals), collapse = "\t"), con)
}
close(con)
cat("Wrote", out_path, "\n")