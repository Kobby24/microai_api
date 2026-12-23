"""Rebuild the GPL570 files used by the ovarian (GSE9891) and stomach (GSE62254) models.

Not used at runtime. It writes:
  xai/schemas/<MODEL>_probe_ids.csv      probe order expected by the model
  GPL570_annotation.csv                  probe ID, gene symbol and gene title only
  xai/backgrounds/<MODEL>_background.csv.gz   50 real reference patients, every class

Nothing is written for a model unless the GEO series matrix, in the given probe order,
reproduces the training statistics stored in the model file (reference distribution,
scaler mean and variance of the 250 selected probes, and the variability filter).

Inputs (download from GEO / the journal site first):
  GSE9891_series_matrix.txt.gz, GSE62254_series_matrix.txt.gz
  GPL570 platform record in text form (acc=GPL570, targ=self, form=text, view=data)
  Cristescu et al. 2015 (doi:10.1038/nm.3850) supplementary survival table (.xls, sheet
  "ACRG"): GEO holds no subtype labels for GSE62254, only patient numbers.

    python tools/build_gpl570_assets.py GSE9891.gz GSE62254.gz GPL570.txt survival.xls
"""
import csv
import gzip
import json
import re
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from scipy import stats

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
import __main__  # noqa: E402
import microai_model  # noqa: E402

for _name in (
    "MICROAI", "QuantileNormalizer", "ComBatCorrection", "KNNImputer",
    "AttentionFeatureSelector", "AdaptiveEnsembleClassifier",
):
    setattr(__main__, _name, getattr(microai_model, _name))

REFERENCE_PATIENTS = 50
# Subtype coding printed in the journal's table -> class index of the model.
ACRG_CODE_TO_CLASS = {2: 0, 3: 1, 1: 2, 0: 3}


def read_series_matrix(path):
    header = {}
    with gzip.open(path, "rt", errors="replace") as stream:
        for line in stream:
            if line.startswith("!series_matrix_table_begin"):
                break
            key, _, values = line.rstrip("\n").partition("\t")
            header.setdefault(key, []).append([value.strip('"') for value in values.split("\t")])
        table = pd.read_csv(stream, sep="\t", index_col=0, comment="!")
    return header, table


def check_against_model(model, values):
    """values: patients x probes. Raises unless the stored training statistics are reproduced."""
    reference = model.quantile_normalizer.reference_distribution
    if values.shape[1] != model.training_info["n_genes_original"] or np.isnan(values).any():
        raise SystemExit("Probe count differs from the model, or values are missing.")
    normalised = np.empty_like(values)
    for row, sample in enumerate(values):
        normalised[row] = reference[stats.rankdata(sample, method="ordinal").astype(int) - 1]
    selected = normalised[:, model.selected_genes]
    mad = np.median(np.abs(normalised - np.median(normalised, axis=0)), axis=0)
    checks = {
        "reference distribution": np.abs(np.sort(values, axis=1).mean(axis=0) - reference).max(),
        "scaler mean": np.abs(selected.mean(axis=0) - model.scaler.mean_).max(),
        "scaler variance": np.abs(selected.var(axis=0) - model.scaler.var_).max(),
        "variability filter": np.sum(
            (mad > np.percentile(mad, model.mad_percentile)) != model.attention_selector.high_mad_genes
        ),
    }
    if any(value > 1e-9 for value in checks.values()):
        raise SystemExit(f"GEO data does not reproduce the model's training statistics: {checks}")


def reference_rows(labels):
    """Class-proportional, reproducible choice of patients; every class gets at least two."""
    rng = np.random.default_rng(0)
    classes, counts = np.unique(labels, return_counts=True)
    quota = np.maximum(2, np.round(counts / counts.sum() * REFERENCE_PATIENTS).astype(int))
    quota[np.argmax(quota)] += REFERENCE_PATIENTS - quota.sum()
    chosen = [rng.choice(np.flatnonzero(labels == c), size=q, replace=False) for c, q in zip(classes, quota)]
    return np.sort(np.concatenate(chosen))


def write_model_assets(name, probe_ids, values, labels, accessions, source):
    model = joblib.load(BACKEND / "models" / f"{name}.joblib")
    check_against_model(model, values)
    with (BACKEND / "xai" / "schemas" / f"{name.upper()}_probe_ids.csv").open("w", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerows([["probe_id"], *[[p] for p in probe_ids]])
    rows = reference_rows(labels)
    frame = pd.DataFrame(values[rows], columns=probe_ids, index=pd.Index(accessions[rows], name="sample_id"))
    target = BACKEND / "xai" / "backgrounds" / f"{name.upper()}_background.csv.gz"
    frame.to_csv(target, float_format="%.6f", compression={"method": "gzip", "mtime": 0})
    print(name, "verified; reference patients per class:", np.bincount(labels[rows]).tolist())
    return {"source": source, "patients": {a: int(c) for a, c in zip(accessions[rows], labels[rows])}}


def write_annotation(platform_path):
    with open(platform_path, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if line.startswith("!platform_table_begin"):
                break
        table = pd.read_csv(
            stream, sep="\t", dtype=str, comment=None, quoting=csv.QUOTE_NONE, keep_default_na=False,
            usecols=["ID", "Gene Title", "Gene Symbol"],
        )
    table = table[~table["ID"].str.startswith("!platform_table_end")]
    table[["ID", "Gene Symbol", "Gene Title"]].to_csv(BACKEND / "GPL570_annotation.csv", index=False, lineterminator="\n")
    print("annotation rows:", len(table))


def main(ovarian_path, stomach_path, platform_path, survival_path):
    provenance = {}
    header, table = read_series_matrix(ovarian_path)
    labels = next(row for row in header["!Sample_characteristics_ch1"] if row[0].startswith("Type :"))
    provenance["gse9891_ov"] = write_model_assets(
        "gse9891_ov", list(table.index), table.to_numpy(float).T,
        np.array([{"Type : Malignant": 0, "Type : LMP": 1}[value] for value in labels]), np.array(table.columns),
        "GEO GSE9891 series matrix (RMA, log2), published values unchanged",
    )

    header, table = read_series_matrix(stomach_path)
    table = table[~table.index.str.startswith("AFFX")]
    patients = [
        re.search(r"\d+", value).group()
        for row in header["!Sample_characteristics_ch1"] if row[0].startswith("patient:") for value in row
    ]
    survival = pd.read_excel(survival_path, sheet_name="ACRG", header=None).iloc[1:]
    subtype = {str(int(p)): ACRG_CODE_TO_CLASS[int(c)] for p, c in zip(survival[0], survival[3])}
    provenance["GSE62254_STAD_v1"] = write_model_assets(
        "GSE62254_STAD_v1", list(table.index), table.to_numpy(float).T * np.log2(10),
        np.array([subtype[p] for p in patients]), np.array(table.columns),
        "GEO GSE62254 series matrix (RMA), AFFX probes removed, log10 converted to log2; "
        "subtypes from doi:10.1038/nm.3850 supplementary survival table",
    )
    write_annotation(platform_path)
    (BACKEND / "xai" / "backgrounds" / "GPL570_reference_patients.json").write_text(json.dumps(provenance, indent=1) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:5])
