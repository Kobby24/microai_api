# Build-time installer for the R packages used by affy_mas5.R.
# Run once during `docker build`; never at request time. Any failure exits non-zero
# so the image build (and therefore the deploy) fails instead of shipping a broken runtime.
options(repos = c(CRAN = "https://cloud.r-project.org"), warn = 2)

if (!requireNamespace("BiocManager", quietly = TRUE)) {
  install.packages("BiocManager")
}

# affy:           ReadAffy() + mas5()
# hgu133acdf:     CDF environment for GPL96 / HG-U133A arrays (needed by ReadAffy/mas5)
# hgu133plus2cdf: the same for GPL570 / HG-U133 Plus 2.0 arrays
required <- c("affy", "hgu133acdf", "hgu133plus2cdf")

for (pkg in required) {
  if (!requireNamespace(pkg, quietly = TRUE)) {
    BiocManager::install(pkg, ask = FALSE, update = FALSE)
  }
}

# warn = 2 above makes failed installs fatal. Loading hgu133acdf emits harmless
# "replacing previous import" warnings, so verify with normal warning handling.
options(warn = 1)

for (pkg in required) {
  if (!requireNamespace(pkg, quietly = TRUE)) {
    message("Missing R package after installation: ", pkg)
    quit(status = 1)
  }
  message(pkg, " ", as.character(packageVersion(pkg)))
}

suppressPackageStartupMessages({
  library(affy)
  library(hgu133acdf)
  library(hgu133plus2cdf)
})
message("R package installation verified.")

# Export each probe map as a plain RDS. Loading a CDF *package* pulls in AnnotationDbi
# (+DBI/RSQLite/S4Vectors...), which costs ~265 MB of RAM at runtime; affy_mas5.R registers
# the RDS as the array's CDF environment instead, giving bit-identical MAS5 output at
# roughly half the peak memory.
export_cdf <- function(cdf, cdf_rds, minimum) {
  dir.create(dirname(cdf_rds), recursive = TRUE, showWarnings = FALSE)
  saveRDS(as.list(cdf, all.names = TRUE), cdf_rds)
  if (!file.exists(cdf_rds) || length(readRDS(cdf_rds)) < minimum) {
    message("Failed to export the CDF environment to ", cdf_rds)
    quit(status = 1)
  }
  message("Exported CDF environment to ", cdf_rds)
}
export_cdf(hgu133acdf, Sys.getenv("MICROAI_CDF_RDS", "/usr/local/share/microai/hgu133acdf.rds"), 20000)
export_cdf(hgu133plus2cdf, Sys.getenv("MICROAI_CDF_RDS_GPL570", "/usr/local/share/microai/hgu133plus2cdf.rds"), 54000)
