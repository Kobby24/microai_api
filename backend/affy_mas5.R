args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 1) {
  stop("Expected a single CEL file path.")
}

cel_path <- args[1]
if (!file.exists(cel_path)) {
  stop(sprintf("CEL file not found: %s", cel_path))
}

if (!requireNamespace("affy", quietly = TRUE)) {
  stop("The affy package is required for MAS5 preprocessing.")
}

# affy (mas5) prints progress text to stdout; divert it to stderr so stdout
# carries only the JSON payload parsed by main.run_affy_preprocessing().
sink(stderr())

# Progress markers for live status updates. message() writes to stderr only, so the
# JSON on stdout and every computation below are unchanged. r_runtime.py turns these
# lines (plus affy's own "N ids to be processed" line) into processing-stage events.
stage <- function(name) message("MICROAI_STAGE ", name)

stage("loading_affy")
library(affy)

# Memory: register the pre-exported probe map of this file's array (see
# install_r_packages.R) in .GlobalEnv under the array's CDF name. affy's default lookup
# checks the global environment before attaching the CDF package, so AnnotationDbi never
# loads (for HG-U133A: ~310 MB peak instead of ~600 MB). Only the matching map is read.
cdf_files <- c(
  "HG-U133A" = Sys.getenv("MICROAI_CDF_RDS", "/usr/local/share/microai/hgu133acdf.rds"),
  "HG-U133_Plus_2" = Sys.getenv("MICROAI_CDF_RDS_GPL570", "/usr/local/share/microai/hgu133plus2cdf.rds")
)
array_type <- affyio::read.celfile.header(cel_path)$cdfName
if (!(array_type %in% names(cdf_files))) {
  stop(sprintf("Unsupported array type: %s", array_type))
}
cdf_rds <- cdf_files[[array_type]]
if (file.exists(cdf_rds)) {
  assign(
    array_type,
    list2env(readRDS(cdf_rds), envir = new.env(hash = TRUE, size = 30000L)),
    envir = .GlobalEnv
  )
} else {
  message("MAS5: ", cdf_rds, " not found; falling back to the CDF package (higher memory).")
}

stage("reading_cel")
cel_data <- ReadAffy(filenames = cel_path, compress = TRUE)
stage("mas5")
processed <- mas5(cel_data, normalize = TRUE, sc = 600)
stage("extracting")
log_expression <- log2(exprs(processed))

feature_ids <- rownames(log_expression)
values <- as.numeric(log_expression[, 1])

# Release the AffyBatch / ExpressionSet before building the JSON to lower peak memory.
rm(cel_data, processed, log_expression)
invisible(gc())

stage("exporting")
sink()

escaped_ids <- vapply(feature_ids, function(id) {
  gsub('"', '\\"', id)
}, character(1))

payload <- sprintf(
  '{"feature_ids":[%s],"values":[%s]}',
  paste(sprintf('"%s"', escaped_ids), collapse = ","),
  paste(values, collapse = ",")
)
cat(payload)
