import csv
import gc
import gzip
import io
import joblib
import json
import logging
import sqlite3
import tempfile
import threading
import time
import numpy as np
import os
from pathlib import Path
from fastapi import FastAPI, HTTPException, File, Header, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict
import __main__

from microai_model import (
    MICROAI,
    QuantileNormalizer,
    ComBatCorrection,
    KNNImputer,
    AttentionFeatureSelector,
    AdaptiveEnsembleClassifier
)
from tabular import (
    is_supported_table_filename,
    prepare_expression_matrix,
    read_expression_table,
    table_kind,
)
from cel_chip import cel_array_type
from registry import CHIPS_BY_CDF, GPL96, GPL570, REGISTRY, UNRECOGNISED_LABEL
from xai_service import XAIService, XAIServiceError
from cel_jobs import CEL_JOBS, CelJobCapacityError
from r_runtime import (  # noqa: F401 - re-exported for callers/tests
    AFFY_SCRIPT_PATH,
    REQUIRED_R_PACKAGES,
    RSCRIPT_TIMEOUT_SECONDS,
    R_RUNTIME_STATUS,
    check_r_runtime,
    PreprocessingCancelled,
    parse_expression_payload,
    resolve_rscript,
    run_affy_preprocessing_local,
    run_affy_preprocessing_streaming,
)

app = FastAPI(title="MicroAI Prediction API")
logger = logging.getLogger(__name__)


def _annotation_text(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in {"---", "NA", "N/A", "null", "NULL"}:
        return None
    return text


def _symbol_candidates(raw_value):
    tokens = []
    for token in (raw_value or "").split("///"):
        symbol = _annotation_text(token)
        if symbol is not None:
            tokens.append(symbol)
    return tokens


def _gene_title_candidates(raw_value):
    tokens = []
    for token in (raw_value or "").split("///"):
        title = _annotation_text(token)
        if title is not None:
            tokens.append(title)
    return tokens


def _load_gene_symbols(annotation_path: Path) -> Dict[str, str]:
    symbols: Dict[str, str] = {}
    ambiguous_ids = set()
    try:
        with annotation_path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            if not {"ID", "Gene Symbol"}.issubset(reader.fieldnames or []):
                logger.warning("GPL96 annotation file has no ID/Gene Symbol columns.")
                return {}
            for row in reader:
                feature_id = _annotation_text(row.get("ID"))
                if not feature_id or feature_id in ambiguous_ids:
                    continue
                candidates = _symbol_candidates(row.get("Gene Symbol"))
                if len(candidates) != 1 or not candidates[0]:
                    continue
                symbol = candidates[0]
                existing = symbols.get(feature_id)
                if existing is not None and existing != symbol:
                    symbols.pop(feature_id)
                    ambiguous_ids.add(feature_id)
                else:
                    symbols[feature_id] = symbol
    except OSError:
        logger.warning("GPL96 annotation file is unavailable; probe IDs will be shown.")
        return {}
    return symbols


def _load_gene_metadata(annotation_path: Path, platform: str = "GPL96") -> Dict[str, Dict[str, object]]:
    metadata: Dict[str, Dict[str, object]] = {}
    ambiguous_ids = set()
    conflicting_ids = set()
    try:
        with annotation_path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            required = {"ID", "Gene Symbol", "Gene Title"}
            if not required.issubset(reader.fieldnames or []):
                logger.warning("%s annotation file has no ID/Gene Symbol/Gene Title columns.", platform)
                return {}
            for row in reader:
                feature_id = _annotation_text(row.get("ID"))
                if not feature_id or feature_id in conflicting_ids:
                    continue
                symbol_candidates = _symbol_candidates(row.get("Gene Symbol"))
                title_candidates = _gene_title_candidates(row.get("Gene Title"))
                if not symbol_candidates:
                    continue
                if len(symbol_candidates) != 1:
                    if feature_id not in ambiguous_ids:
                        metadata[feature_id] = {
                            "gene_symbol": None,
                            "gene_name": None,
                            "gene_name_source": None,
                            "gene_name_verified": False,
                        }
                    ambiguous_ids.add(feature_id)
                    continue
                symbol = symbol_candidates[0]
                existing = metadata.get(feature_id)
                if existing is not None and existing.get("gene_symbol") not in {None, symbol}:
                    metadata.pop(feature_id, None)
                    conflicting_ids.add(feature_id)
                    continue
                if title_candidates:
                    title = title_candidates[0]
                else:
                    title = None
                metadata[feature_id] = {
                    "gene_symbol": symbol,
                    "gene_name": title,
                    "gene_name_source": f"{platform} Affymetrix platform annotation" if title else None,
                    "gene_name_verified": bool(title),
                }
    except OSError:
        logger.warning("%s annotation file is unavailable; gene names will remain unavailable.", platform)
        return {}
    for feature_id in conflicting_ids:
        metadata.pop(feature_id, None)
    return metadata


GENE_SYMBOLS = _load_gene_symbols(GPL96.annotation_path)
GENE_METADATA = _load_gene_metadata(GPL96.annotation_path)
GPL570_GENE_METADATA = _load_gene_metadata(GPL570.annotation_path, "GPL570")


def _gene_annotation(feature_id: str, platform: str = "GPL96") -> dict:
    """Gene symbol and title for one probe, from the annotation of the model's own chip."""
    table = GPL570_GENE_METADATA if platform == "GPL570" else GENE_METADATA
    if feature_id in table:
        metadata = table[feature_id]
        return {
            "gene_symbol": metadata.get("gene_symbol"),
            "gene_name": metadata.get("gene_name"),
            "gene_name_source": metadata.get("gene_name_source"),
            "gene_name_verified": bool(metadata.get("gene_name_verified")),
        }
    return {
        "gene_symbol": GENE_SYMBOLS.get(feature_id) if platform == "GPL96" else None,
        "gene_name": None,
        "gene_name_source": None,
        "gene_name_verified": False,
    }


def _positive_limit(name: str, default: int) -> int:
    raw = os.getenv(name)
    try:
        value = int(raw) if raw is not None else default
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive integer") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive integer")
    return value


MAX_UPLOAD_BYTES = _positive_limit("MICROAI_MAX_UPLOAD_BYTES", 50 * 1024 * 1024)
MAX_BATCH_ROWS = _positive_limit("MICROAI_MAX_BATCH_ROWS", 1000)
# 5,000,000 values = 91 patients on GPL570 or 224 on GPL96. Measured: parsing 90 GPL570
# patients (40 MB file) adds ~530 MB at peak, within the 2 GB API instance.
MAX_BATCH_CELLS = _positive_limit("MICROAI_MAX_BATCH_CELLS", 5_000_000)
MAX_JSON_FEATURES = _positive_limit("MICROAI_MAX_JSON_FEATURES", 100_000)
EXPLANATION_DRIVER_LIMIT = 8

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "https://microai-api.vercel.app","https://disreputable-hex-6vrw4gvgjqqwhr46g-5173.app.github.dev"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# /models/{model} (up to ~800 KB of probe IDs), /predict_cel (~710 KB expression vector) and /explain
# (~140 KB) are highly compressible JSON: gzip cuts them by 66-86%. Level 6 gives the same
# size as the default level 9 at about half the CPU time.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)

setattr(__main__, "MICROAI", MICROAI)
setattr(__main__, "QuantileNormalizer", QuantileNormalizer)
setattr(__main__, "ComBatCorrection", ComBatCorrection)
setattr(__main__, "KNNImputer", KNNImputer)
setattr(__main__, "AttentionFeatureSelector", AttentionFeatureSelector)
setattr(__main__, "AdaptiveEnsembleClassifier", AdaptiveEnsembleClassifier)

MODELS = {name: joblib.load(spec.model_path) for name, spec in REGISTRY.items()}
XAI_SERVICE = XAIService()


CEL_SERVICE_URL = (os.getenv("MICROAI_CEL_SERVICE_URL") or "").strip().rstrip("/")
CEL_SERVICE_TOKEN = os.getenv("MICROAI_CEL_SERVICE_TOKEN") or ""


def _run_affy_preprocessing_remote(cel_path: str):
    """Send the (decompressed) CEL file to the separate R preprocessing service."""
    import httpx

    try:
        with open(cel_path, "rb") as stream, httpx.Client(timeout=RSCRIPT_TIMEOUT_SECONDS + 30) as client:
            response = client.post(
                f"{CEL_SERVICE_URL}/preprocess",
                files={"file": (Path(cel_path).name, stream, "application/octet-stream")},
                headers={"X-CEL-Service-Token": CEL_SERVICE_TOKEN},
            )
    except httpx.HTTPError as exc:
        raise RuntimeError(f"CEL preprocessing service is unreachable: {exc}") from exc

    if response.status_code in (502, 503, 504):
        # 503 = our "busy" response; 502/504 = Render's proxy could not reach a healthy
        # preprocessor instance (sleeping, deploying, or restarted after a crash).
        logger.warning(
            "CEL preprocessing service unavailable: HTTP %s %s", response.status_code, response.text[:200]
        )
        raise HTTPException(
            status_code=503,
            detail="The CEL preprocessor is busy or starting up. Please retry in a minute.",
        )
    if response.status_code != 200:
        raise RuntimeError(
            f"CEL preprocessing service returned HTTP {response.status_code}: {response.text[:500]}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("CEL preprocessing service returned malformed JSON.") from exc
    return parse_expression_payload(payload)


# Stage ids the CEL preprocessing service may report (cel_service.py / r_runtime.py).
# Anything else in the stream is ignored rather than shown to users.
CEL_SERVICE_STAGES = frozenset({
    "queued",
    "preprocessing_started",
    "loading_affy",
    "reading_cel",
    "mas5_background",
    "mas5_summaries",
    "extracting",
    "exporting",
})
_CEL_SERVICE_BUSY_DETAIL = "The CEL preprocessor is busy or starting up. Please retry in a minute."


def _run_affy_preprocessing_remote_streaming(cel_path: str, on_stage, cancel):
    """Like _run_affy_preprocessing_remote, but follows the service's live stage events.

    Uses POST /preprocess/stream (newline-delimited JSON with ~1 s heartbeats, so a
    cancellation is noticed within about a second). Leaving this function closes the
    connection, which makes the service leave its queue or stop R. A service without
    the streaming endpoint (older deploy) is used through /preprocess instead.
    """
    import httpx

    deadline = time.monotonic() + RSCRIPT_TIMEOUT_SECONDS + 120
    on_stage("sending_to_preprocessor")
    try:
        with open(cel_path, "rb") as stream, httpx.Client(
            timeout=httpx.Timeout(RSCRIPT_TIMEOUT_SECONDS + 30, read=30.0)
        ) as client:
            with client.stream(
                "POST",
                f"{CEL_SERVICE_URL}/preprocess/stream",
                files={"file": (Path(cel_path).name, stream, "application/octet-stream")},
                headers={"X-CEL-Service-Token": CEL_SERVICE_TOKEN},
            ) as response:
                if response.status_code in (404, 405):
                    fallback = True
                else:
                    fallback = False
                    if response.status_code in (502, 503, 504):
                        response.read()
                        logger.warning(
                            "CEL preprocessing service unavailable: HTTP %s %s",
                            response.status_code,
                            response.text[:200],
                        )
                        raise HTTPException(status_code=503, detail=_CEL_SERVICE_BUSY_DETAIL)
                    if response.status_code != 200:
                        response.read()
                        raise RuntimeError(
                            f"CEL preprocessing service returned HTTP {response.status_code}: {response.text[:500]}"
                        )
                    for line in response.iter_lines():
                        if cancel is not None and cancel.is_set():
                            raise PreprocessingCancelled("CEL preprocessing was cancelled.")
                        if time.monotonic() > deadline:
                            raise RuntimeError("CEL preprocessing service exceeded the time limit.")
                        if not line.strip():
                            continue
                        try:
                            event = json.loads(line)
                        except ValueError as exc:
                            raise RuntimeError("CEL preprocessing service sent a malformed event.") from exc
                        kind = event.get("type") if isinstance(event, dict) else None
                        if kind == "stage":
                            if event.get("stage") in CEL_SERVICE_STAGES:
                                on_stage(event["stage"])
                        elif kind == "result":
                            return parse_expression_payload(event)
                        elif kind == "error":
                            if event.get("status") == 503:
                                logger.warning("CEL preprocessing service busy: %s", event.get("detail"))
                                raise HTTPException(status_code=503, detail=_CEL_SERVICE_BUSY_DETAIL)
                            raise RuntimeError(f"CEL preprocessing service error: {event.get('detail')}")
                    if cancel is not None and cancel.is_set():
                        raise PreprocessingCancelled("CEL preprocessing was cancelled.")
                    raise RuntimeError("CEL preprocessing service ended the stream without a result.")
    except httpx.HTTPError as exc:
        raise RuntimeError(f"CEL preprocessing service is unreachable: {exc}") from exc
    # Older service without live stages: one honest, unsubdivided preprocessing stage.
    on_stage("mas5_unstaged")
    return _run_affy_preprocessing_remote(cel_path)


def run_affy_preprocessing(cel_path: str, on_stage=None, cancel=None):
    """Preprocess one CEL file: via the remote R service when configured, else a local Rscript.

    With ``on_stage`` the live-stage variants are used (same R script, same output);
    without it the behaviour is exactly the original single request.
    """
    if on_stage is None:
        if CEL_SERVICE_URL:
            return _run_affy_preprocessing_remote(cel_path)
        return run_affy_preprocessing_local(cel_path)
    if CEL_SERVICE_URL:
        return _run_affy_preprocessing_remote_streaming(cel_path, on_stage, cancel)
    on_stage("preprocessing_started")
    return run_affy_preprocessing_streaming(cel_path, on_stage=on_stage, cancel=cancel)


def _expected_genes(model) -> Optional[int]:
    info = getattr(model, "training_info", None) or {}
    if not isinstance(info, dict):
        return None
    n = info.get("n_genes_original")
    if isinstance(n, bool) or not isinstance(n, (int, np.integer)) or n <= 0:
        return None
    return int(n)


def _feature_ids(model) -> Optional[List[str]]:
    raw_ids = getattr(model, "gene_names", None)
    if raw_ids is None:
        return None
    try:
        raw_values = list(raw_ids)
    except TypeError:
        return None
    if any(not isinstance(value, str) for value in raw_values):
        return None
    feature_ids = [value.strip() for value in raw_values]
    expected = _expected_genes(model)
    if (
        not feature_ids
        or any(not value for value in feature_ids)
        or len(set(feature_ids)) != len(feature_ids)
        or (expected is not None and len(feature_ids) != expected)
    ):
        return None
    selected = getattr(model, "selected_genes", None)
    if selected is not None:
        try:
            indices = np.asarray(selected, dtype=int)
        except (TypeError, ValueError):
            return None
        if indices.ndim != 1 or np.any(indices < 0) or np.any(indices >= len(feature_ids)):
            return None
    return feature_ids


def _attach_verified_model_metadata() -> None:
    for name, model in MODELS.items():
        expected = _expected_genes(model)
        if expected is None or name not in REGISTRY:
            continue
        schema_path = REGISTRY[name].probe_path
        if not schema_path.is_file():
            continue
        try:
            with schema_path.open(newline="", encoding="utf-8-sig") as stream:
                rows = list(csv.reader(stream))
            if not rows or rows[0] != ["probe_id"] or any(len(row) != 1 for row in rows[1:]):
                continue
            feature_ids = [row[0].strip() for row in rows[1:]]
        except OSError:
            continue
        if (
            len(feature_ids) != expected
            or any(not feature_id for feature_id in feature_ids)
            or len(set(feature_ids)) != len(feature_ids)
        ):
            continue
        stored_ids = getattr(model, "gene_names", None)
        if stored_ids is not None and list(stored_ids) != feature_ids:
            continue
        model.gene_names = feature_ids
        training_info = getattr(model, "training_info", None)
        if isinstance(training_info, dict) and "training_imputation_applied" not in training_info:
            attested_value = REGISTRY[name].training_imputation_applied
            if attested_value is not None:
                training_info["training_imputation_applied"] = attested_value


def _model_readiness_issue(name: str, model) -> Optional[str]:
    feature_ids = _feature_ids(model)
    if feature_ids is None:
        return "This model has no verified ordered gene/probe schema."
    if _expected_genes(model) is None:
        return "This model has no valid input-dimension metadata."

    info = getattr(model, "training_info", None) or {}
    imputation_applied = info.get("training_imputation_applied")
    if not isinstance(imputation_applied, (bool, np.bool_)) or bool(imputation_applied):
        return "This model's training missing-value behavior is unknown or incompatible with inference."
    try:
        raw_selected = np.asarray(getattr(model, "selected_genes", []))
        selected_numeric = raw_selected.astype(float)
        if not np.isfinite(selected_numeric).all() or not np.equal(selected_numeric, np.floor(selected_numeric)).all():
            return "This model has invalid feature-selection metadata."
        selected = selected_numeric.astype(int)
        selected_count = info.get("n_genes_final")
        if selected_count is not None:
            selected_count = int(selected_count)
    except (TypeError, ValueError, OverflowError):
        return "This model has invalid feature-selection metadata."
    if (
        selected.ndim != 1
        or selected.size == 0
        or len(set(selected.tolist())) != selected.size
        or (selected_count is not None and int(selected_count) != selected.size)
    ):
        return "This model has invalid feature-selection metadata."

    reference = getattr(getattr(model, "quantile_normalizer", None), "reference_distribution", None)
    try:
        reference_array = np.asarray(reference, dtype=float)
    except (TypeError, ValueError):
        reference_array = np.asarray([])
    if reference is None or reference_array.shape != (len(feature_ids),) or not np.isfinite(reference_array).all():
        return "This model has incomplete fitted preprocessing state."

    scaler = getattr(model, "scaler", None)
    scaler_mean = getattr(scaler, "mean_", None)
    scaler_scale = getattr(scaler, "scale_", None)
    try:
        scaler_mean_array = np.asarray(scaler_mean, dtype=float)
        scaler_scale_array = np.asarray(scaler_scale, dtype=float)
    except (TypeError, ValueError):
        scaler_mean_array = scaler_scale_array = np.asarray([])
    if (
        scaler_mean is None
        or scaler_scale is None
        or scaler_mean_array.shape != (selected.size,)
        or scaler_scale_array.shape != (selected.size,)
        or not np.isfinite(scaler_mean_array).all()
        or not np.isfinite(scaler_scale_array).all()
        or np.any(scaler_scale_array <= 0)
    ):
        return "This model has incomplete fitted preprocessing state."

    classes = list(getattr(model, "classes_", []))
    encoder_classes = getattr(getattr(model, "label_encoder", None), "classes_", None)
    if len(classes) < 2 or encoder_classes is None or [_normalize_class_label(v) for v in classes] != [
        _normalize_class_label(v) for v in encoder_classes
    ]:
        return "This model has inconsistent class-label metadata."
    spec = REGISTRY.get(name)
    if spec is None or list(map(_normalize_class_label, classes)) != list(spec.class_labels):
        return "This model's class labels are not mapped to the catalogued target."
    if spec.threshold is not None and (len(classes) != 2 or spec.threshold["value"] != 0.5):
        # Predictions take the most probable class, which equals a 0.5 threshold for two classes.
        return "This model's decision threshold is not supported."

    ensemble = getattr(model, "ensemble", None)
    try:
        weights = np.asarray(getattr(ensemble, "weights", []), dtype=float)
    except (TypeError, ValueError):
        weights = np.asarray([])
    if (
        weights.shape != (3,)
        or not np.isfinite(weights).all()
        or np.any(weights < 0)
        or not np.isclose(weights.sum(), 1.0, atol=1e-6)
    ):
        return "This model has invalid ensemble weights."
    for component_name in ("gbm", "rf", "svm"):
        component_classes = getattr(getattr(ensemble, component_name, None), "classes_", None)
        if component_classes is None or not np.array_equal(component_classes, np.arange(len(classes))):
            return "This model has inconsistent ensemble class ordering."

    if getattr(model, "combat_corrector", None) is not None:
        return "This model requires batch labels that the current prediction API does not accept."
    return None


def _require_model_ready(name: str, model) -> None:
    issue = _model_readiness_issue(name, model)
    if issue is not None:
        raise HTTPException(status_code=503, detail=issue)


_attach_verified_model_metadata()


def _ordered_expression(model, expression, supplied_feature_ids) -> np.ndarray:
    expected_ids = _feature_ids(model)
    if expected_ids is None:
        raise HTTPException(
            status_code=503,
            detail="Predictions are unavailable because this model has no verified gene/probe schema.",
        )
    if supplied_feature_ids is None:
        raise HTTPException(status_code=400, detail="Gene/probe identifiers are required with expression values.")
    identifiers = [str(value).strip() for value in supplied_feature_ids]
    if (
        len(identifiers) != len(expected_ids)
        or any(not value for value in identifiers)
        or len(set(identifiers)) != len(identifiers)
        or set(identifiers) != set(expected_ids)
    ):
        raise HTTPException(
            status_code=400,
            detail="Feature identifiers do not match this model's required gene/probe set.",
        )
    if len(expression) != len(identifiers):
        raise HTTPException(
            status_code=400,
            detail=f"Expected {len(identifiers)} expression values, got {len(expression)}.",
        )
    by_id = dict(zip(identifiers, expression))
    values = np.asarray([by_id[identifier] for identifier in expected_ids], dtype=float)
    if not np.isfinite(values).all():
        raise HTTPException(
            status_code=400,
            detail="Expression values must be numeric and finite; missing, NaN, and infinite values are not supported.",
        )
    return values.reshape(1, -1)


def _checked_predictions(model, X):
    classes = list(getattr(model, "classes_", []))
    class_keys = [_normalize_class_label(value) for value in classes]
    if not classes or len(set(class_keys)) != len(class_keys):
        raise ValueError("Model class metadata is invalid.")

    predictions = np.asarray(model.predict(X))
    if predictions.shape != (X.shape[0],):
        raise ValueError("Model prediction dimensions do not match the input batch.")
    probabilities = np.asarray(model.predict_proba(X), dtype=float)
    if probabilities.shape != (X.shape[0], len(classes)):
        raise ValueError("Model probability dimensions do not match class metadata.")
    if (
        not np.isfinite(probabilities).all()
        or np.any(probabilities < 0)
        or np.any(probabilities > 1)
        or not np.allclose(probabilities.sum(axis=1), 1.0, atol=1e-6)
    ):
        raise ValueError("Model returned invalid class probabilities.")
    for prediction, row in zip(predictions, probabilities):
        if _normalize_class_label(prediction) != class_keys[int(np.argmax(row))]:
            raise ValueError("Model prediction does not match its class probabilities.")
    return predictions, probabilities, class_keys


def _normalize_class_label(cls) -> str:
    if isinstance(cls, (bool, np.bool_)):
        return "True" if bool(cls) else "False"
    if isinstance(cls, (int, np.integer)):
        return str(int(cls))
    if isinstance(cls, (float, np.floating)) and float(cls).is_integer():
        return str(int(cls))
    return str(cls)


def _model_classes(model) -> List[str]:
    classes = getattr(model, "classes_", None)
    if classes is None:
        return []
    return [_normalize_class_label(cls) for cls in classes]


def _label_meanings(name: str, classes: List[str]) -> Dict[str, str]:
    spec = REGISTRY.get(name)
    labels = spec.class_labels if spec is not None else {}
    return {cls: labels.get(cls, UNRECOGNISED_LABEL) for cls in classes}


def _max_patients(model) -> Optional[int]:
    expected = _expected_genes(model)
    return min(MAX_BATCH_ROWS, MAX_BATCH_CELLS // expected) if expected else None


EXPLANATION_UNAVAILABLE = "Explanation not available for this model"


def _model_summary(name: str) -> dict:
    model = MODELS[name]
    spec = REGISTRY[name]
    classes = _model_classes(model)
    readiness_issue = _model_readiness_issue(name, model)
    return {
        "name": name,
        "display_name": spec.display_name,
        "cancer_type": spec.cancer_type,
        "cancer_label": spec.cancer_label,
        "predicts": spec.predicts,
        "predicts_label": spec.predicts_label,
        "question": spec.question,
        "description": spec.description,
        "expected_genes": _expected_genes(model),
        "ready": readiness_issue is None,
        "readiness_reason": readiness_issue,
        "classes": classes,
        "label_meanings": _label_meanings(name, classes),
        "class_summaries": spec.class_summaries,
        "confidence_note": spec.confidence_note,
        "chip": {"platform": spec.chip.platform, "name": spec.chip.name},
        "expression_scale": spec.expression_scale,
        "accepted_inputs": list(spec.accepted_inputs),
        "cel_unavailable_reason": spec.cel_unavailable_reason,
        "max_patients": _max_patients(model),
        "max_upload_bytes": MAX_UPLOAD_BYTES,
        "threshold": spec.threshold,
        "training": spec.training,
        "scores": spec.scores,
        "status": spec.status,
        "status_label": spec.status_label,
        "limitations": spec.limitations,
        "explanations_available": XAI_SERVICE.has_background(name),
    }


def _model_info(name: str) -> dict:
    return {**_model_summary(name), "feature_ids": _feature_ids(MODELS[name])}


class ChipInfo(BaseModel):
    platform: str
    name: str


class ScoreMetric(BaseModel):
    name: str
    value: float


class ModelScores(BaseModel):
    method: str
    metrics: List[ScoreMetric]


class DecisionThreshold(BaseModel):
    class_key: str = Field(alias="class")
    value: float


class ModelSummary(BaseModel):
    name: str
    display_name: str
    cancer_type: str
    cancer_label: str
    predicts: str
    predicts_label: str
    question: str
    description: str
    expected_genes: Optional[int] = None
    ready: bool = False
    readiness_reason: Optional[str] = None
    classes: List[str] = Field(default_factory=list)
    label_meanings: Dict[str, str] = Field(default_factory=dict)
    class_summaries: Dict[str, str] = Field(default_factory=dict)
    confidence_note: Optional[str] = None
    chip: ChipInfo
    expression_scale: str
    accepted_inputs: List[str]
    cel_unavailable_reason: Optional[str] = None
    max_patients: Optional[int] = None
    max_upload_bytes: int
    threshold: Optional[DecisionThreshold] = None
    training: Optional[str] = None
    scores: Optional[ModelScores] = None
    status: str
    status_label: Optional[str] = None
    limitations: List[str] = Field(default_factory=list)
    explanations_available: bool = False


class ModelInfo(ModelSummary):
    # The full probe list is only sent for one model at a time (GET /models/{model}).
    feature_ids: Optional[List[str]] = None


class ModelsResponse(BaseModel):
    models: List[ModelSummary]


@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(_request, _exc):
    return JSONResponse(status_code=422, content={"detail": "Invalid request data."})


@app.exception_handler(Exception)
async def unexpected_error_handler(_request, exc):
    logger.exception("Unhandled API error", exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": "Internal server error."})


def _warm_up_explainers() -> None:
    """Prepare SHAP explainers for every ready model."""
    explanation_run = False
    for name, model in list(MODELS.items()):
        if _model_readiness_issue(name, model) is not None or not XAI_SERVICE.has_background(name):
            continue
        started = time.perf_counter()
        try:
            XAI_SERVICE.warm_up(
                name,
                model,
                _feature_ids(model),
                len(_model_classes(model)),
                # SHAP's one-time import/JIT cost is per process, not per model.
                run_explanation=not explanation_run,
            )
            explanation_run = True
        except Exception:  # noqa: BLE001 - warm-up is an optimization; requests still build lazily
            logger.exception("SHAP explainer warm-up failed for %s", name)
            continue
        print(f"[startup] SHAP explainers ready for {name} in {time.perf_counter() - started:.1f}s", flush=True)


def _warm_up_explainers_in_background() -> None:
    try:
        # Linux applies niceness per thread; give live requests the CPU first.
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
    except (AttributeError, OSError):
        pass
    _warm_up_explainers()


@app.on_event("startup")
def _startup_explainer_warm_up():
    # The first SHAP explanation in a process costs ~8 s instead of ~1 s (shap import,
    # numba JIT, background preprocessing). MICROAI_XAI_WARMUP selects who pays for it:
    #   "startup" (default): before the server accepts traffic (~10 s longer boot measured). With
    #       health-checked deploys no user request ever waits for it.
    #   "background": in a thread after boot. Faster boot, but the warm-up holds the GIL
    #       in long C calls and measurably slows requests that arrive meanwhile.
    #   "0"/"off": lazily, on the first explanation request.
    mode = os.getenv("MICROAI_XAI_WARMUP", "startup").strip().lower()
    if mode in {"0", "false", "no", "off"}:
        return
    if mode == "background":
        threading.Thread(target=_warm_up_explainers_in_background, name="xai-warm-up", daemon=True).start()
        return
    _warm_up_explainers()


@app.on_event("startup")
def _startup_r_runtime_check():
    if CEL_SERVICE_URL:
        print(f"[startup] CEL preprocessing delegated to {CEL_SERVICE_URL}", flush=True)
        return
    status = check_r_runtime()
    if not status["available"] and os.getenv("MICROAI_REQUIRE_R", "").lower() in {"1", "true", "yes"}:
        # Fail the deploy loudly instead of serving a backend that cannot process CEL files.
        raise RuntimeError(f"R runtime check failed: {status.get('error')}")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "loaded_models": list(MODELS.keys()),
        "cel_preprocessing_available": bool(CEL_SERVICE_URL) or bool(R_RUNTIME_STATUS.get("available")),
        "cel_preprocessing_mode": "remote" if CEL_SERVICE_URL else "local",
    }


@app.get("/models", response_model=ModelsResponse)
def list_models():
    return {"models": [_model_summary(name) for name in MODELS]}


@app.get("/models/{model_name}", response_model=ModelInfo)
def get_model(model_name: str):
    model_name = model_name.lower()
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail="Model not found")
    return _model_info(model_name)


# --- EXISTING JSON ENDPOINT ---
class PredictionRequest(BaseModel):
    expression: List[float] = Field(..., min_length=1, max_length=MAX_JSON_FEATURES)
    feature_ids: List[str] = Field(..., min_length=1, max_length=MAX_JSON_FEATURES)
    sample_id: Optional[str] = Field(default=None, max_length=128)

    @field_validator("expression", mode="before")
    @classmethod
    def validate_expression(cls, values):
        if not isinstance(values, list):
            raise ValueError("Expression values must be finite JSON numbers.")
        for value in values:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("Expression values must be finite JSON numbers.")
            try:
                finite = np.isfinite(float(value))
            except (OverflowError, TypeError, ValueError):
                finite = False
            if not finite:
                raise ValueError("Expression values must be finite JSON numbers.")
        return values

    @field_validator("feature_ids", mode="before")
    @classmethod
    def validate_feature_ids(cls, values):
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError("Feature identifiers must be non-empty strings.")
        return [value.strip() for value in values]

    @field_validator("sample_id")
    @classmethod
    def validate_sample_id(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Sample ID must be a string.")
        return value.strip() or None


class PredictionResponse(BaseModel):
    prediction: str
    probability: float
    class_probabilities: Dict[str, float]
    sample_id: Optional[str] = None


class ExplanationRequest(PredictionRequest):
    target_class: Optional[str] = Field(default=None, min_length=1)


class ExplanationFeature(BaseModel):
    feature_id: str
    gene_symbol: Optional[str] = None
    gene_name: Optional[str] = None
    gene_name_source: Optional[str] = None
    gene_name_verified: bool = False
    raw_input_value: float
    model_input_value: float
    shap_value: float
    contribution: float
    contribution_direction: str
    observed_activity: str
    expression_level: str
    direction: str
    relative_influence_percent: Optional[float] = None


class ExplanationDriver(BaseModel):
    feature_id: str
    gene_symbol: Optional[str] = None
    gene_name: Optional[str] = None
    gene_name_source: Optional[str] = None
    gene_name_verified: bool = False
    raw_input_value: float
    model_input_value: float
    expression_level: str
    observed_activity: str
    direction: str
    contribution: float
    contribution_direction: str
    shap_value: float
    relative_influence_percent: float


class ExplanationMetadata(BaseModel):
    method: str
    explained_feature_space: str
    background_samples: int
    max_evals: int
    additivity_residual: float
    additivity_tolerance: float
    additivity_verified: bool
    preprocessing_scope_note: str


class ExplanationResponse(BaseModel):
    model_name: str
    sample_id: Optional[str] = None
    prediction: str
    prediction_label: str
    explained_class: str
    explained_class_label: str
    class_probabilities: Dict[str, float]
    output: str
    base_value: float
    predicted_output: float
    features: List[ExplanationFeature]
    drivers: List[ExplanationDriver]
    summary: str
    metadata: ExplanationMetadata


class GlobalDriver(BaseModel):
    feature_id: str
    gene_symbol: Optional[str] = None
    gene_name: Optional[str] = None
    gene_name_source: Optional[str] = None
    gene_name_verified: bool = False
    importance: float


class GlobalDriversResponse(BaseModel):
    model_name: str
    method: str
    drivers: List[GlobalDriver]


def _expression_level(value: float) -> str:
    if value <= -2:
        return "much lower than typical"
    if value <= -1:
        return "lower than typical"
    if value < 1:
        return "about typical"
    if value < 2:
        return "higher than typical"
    return "much higher than typical"


def _enrich_explanation_features(features, explained_class_label: str, platform: str = "GPL96"):
    ordered = sorted(features, key=lambda feature: abs(float(feature["shap_value"])), reverse=True)
    top_features = ordered[:EXPLANATION_DRIVER_LIMIT]
    top_magnitude = sum(abs(float(feature["shap_value"])) for feature in top_features)
    enriched = []
    drivers = []
    for index, feature in enumerate(ordered):
        shap_value = float(feature["shap_value"])
        direction = (
            "toward_explained_class"
            if shap_value > 0
            else "away_from_explained_class"
            if shap_value < 0
            else "no_directional_contribution"
        )
        feature_id = feature["feature_id"]
        observed_activity = _expression_level(float(feature["model_input_value"]))
        relative_influence = (
            abs(shap_value) / top_magnitude * 100
            if index < EXPLANATION_DRIVER_LIMIT and top_magnitude > 0
            else None
        )
        item = {
            **feature,
            **_gene_annotation(feature_id, platform),
            "expression_level": observed_activity,
            "observed_activity": observed_activity,
            "direction": direction,
            "contribution": shap_value,
            "contribution_direction": direction,
            "relative_influence_percent": relative_influence,
        }
        enriched.append(item)
        if index < EXPLANATION_DRIVER_LIMIT and relative_influence is not None:
            drivers.append(item)

    summary_features = [feature for feature in drivers if feature["shap_value"] > 0][:2]
    summary_toward_class = bool(summary_features)
    if not summary_features:
        summary_features = drivers[:2]
    if summary_features:
        descriptions = []
        for feature in summary_features:
            name = feature.get("gene_name") or feature.get("gene_symbol") or feature["feature_id"]
            expression = feature["expression_level"]
            if summary_toward_class:
                effect = f"{expression} expression"
            elif feature["direction"] == "away_from_explained_class":
                effect = f"{expression} expression; SHAP contribution away from {explained_class_label}"
            elif feature["direction"] == "toward_explained_class":
                effect = f"toward {explained_class_label}"
            else:
                effect = "with no directional effect"
            descriptions.append(f"{name} ({effect})")
        if summary_toward_class:
            summary = (
                f"The model predicts {explained_class_label}. The strongest SHAP contributions "
                f"toward this class came from {' and '.join(descriptions)}."
            )
        else:
            summary = (
                f"The model predicts {explained_class_label}. The largest returned SHAP "
                f"contributions were {' and '.join(descriptions)}."
            )
    else:
        if ordered and top_magnitude == 0:
            summary = (
                f"The model predicts {explained_class_label}, but all returned SHAP contributions "
                "were zero, so no relative driver ranking is available."
            )
        else:
            summary = (
                f"The model predicts {explained_class_label}, but no valid SHAP drivers are available "
                "to summarize for this sample."
            )
    return enriched, drivers, summary


@app.get(
    "/models/{model_name}/global-drivers",
    response_model=GlobalDriversResponse,
)
def global_drivers(model_name: str):
    model_name = model_name.lower()
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail="Model not found")
    model = MODELS[model_name]
    _require_model_ready(model_name, model)
    feature_ids = _feature_ids(model)
    selected = np.asarray(getattr(model, "selected_genes", []), dtype=int)
    get_importance = getattr(model, "get_feature_importance", None)
    if feature_ids is None or not callable(get_importance):
        raise HTTPException(status_code=503, detail="Global model importance is unavailable for this model.")
    try:
        importance = np.asarray(get_importance(), dtype=float)
    except (AttributeError, TypeError, ValueError, FloatingPointError) as exc:
        logger.exception("Global feature importance failed for %s", model_name)
        raise HTTPException(status_code=503, detail="Global model importance is unavailable for this model.") from exc
    if (
        importance.shape != selected.shape
        or not np.isfinite(importance).all()
        or np.any(importance < 0)
        or importance.sum() <= 0
        or np.any(selected < 0)
        or np.any(selected >= len(feature_ids))
    ):
        raise HTTPException(status_code=503, detail="Global model importance is invalid for this model.")

    drivers = []
    for feature_index, score in zip(selected, importance):
        feature_id = feature_ids[int(feature_index)]
        drivers.append(
            {
                "feature_id": feature_id,
                **_gene_annotation(feature_id, REGISTRY[model_name].chip.platform),
                "importance": float(score),
            }
        )
    drivers.sort(key=lambda driver: driver["importance"], reverse=True)
    return {
        "model_name": model_name,
        "method": "weighted_tree_feature_importance",
        "drivers": drivers[:EXPLANATION_DRIVER_LIMIT],
    }


@app.post(
    "/predict/{model_name}",
    response_model=PredictionResponse,
    response_model_exclude_none=True,
)
def predict_json(model_name: str, request: PredictionRequest):
    model_name = model_name.lower()
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail="Model not found")
    
    model = MODELS[model_name]
    _require_model_ready(model_name, model)
    X = _ordered_expression(model, request.expression, request.feature_ids)
    try:
        predictions, probabilities, class_keys = _checked_predictions(model, X)
    except Exception as exc:
        logger.exception("Model prediction failed for %s", model_name)
        raise HTTPException(status_code=500, detail="Prediction failed.") from exc
    proba = probabilities[0]
    return PredictionResponse(
        prediction=_normalize_class_label(predictions[0]),
        probability=float(np.max(proba)),
        class_probabilities={key: float(value) for key, value in zip(class_keys, proba)},
        sample_id=request.sample_id,
    )


_GZIP_CHUNK_BYTES = 1024 * 1024


def _validate_gzip_cel(buffer: bytes) -> None:
    """Check gzip integrity and the decompressed-size limit without keeping the output.

    Decompresses in fixed-size chunks and discards them: the same integrity (CRC/length)
    checks as a full read, but without holding the ~12 MB decompressed CEL in memory.
    R reads the original .CEL.gz directly (ReadAffy(compress = TRUE)), so the
    decompressed bytes are never needed here.
    """
    total = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(buffer), mode="rb") as compressed_file:
            while True:
                chunk = compressed_file.read(_GZIP_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413, detail="The decompressed CEL file exceeds the configured size limit."
                    )
    except HTTPException:
        raise
    except OSError as exc:
        raise HTTPException(status_code=400, detail="The uploaded file is not a valid gzip-compressed Affymetrix CEL file.") from exc
    except Exception as exc:
        logger.exception("Unable to validate uploaded CEL file")
        raise HTTPException(status_code=400, detail="The uploaded file is not a valid gzip-compressed Affymetrix CEL file.") from exc


def _require_matching_chip(model_name: str, buffer: bytes, is_compressed: bool) -> None:
    """Reject a CEL file made on a different array than the model's.

    Needed in addition to the probe check: GPL570 contains every GPL96 probe ID, so a
    wrong-chip file could otherwise be scored without any error.
    """
    required = REGISTRY[model_name].chip
    array_type = cel_array_type(buffer, is_compressed)
    if array_type is None:
        raise HTTPException(
            status_code=400,
            detail=f"The array type of this CEL file could not be read. This model needs {required.name} ({required.platform}).",
        )
    if CHIPS_BY_CDF.get(array_type.lower()) != required:
        raise HTTPException(
            status_code=400,
            detail=(
                f"This CEL file was made on the {array_type} array, "
                f"but this model needs {required.name} ({required.platform})."
            ),
        )


def _process_cel_upload(model_name, model, expected_ids, buffer: bytes, is_compressed: bool, on_stage=None, cancel=None):
    """Validate, preprocess (MAS5 in R), align and score one CEL upload.

    ``on_stage``/``cancel`` are only passed by CEL analysis jobs: stages are reported
    right before each step actually starts. The computation is identical either way.
    """
    def stage(name):
        if on_stage is not None:
            on_stage(name)

    def check_cancelled():
        if cancel is not None and cancel.is_set():
            raise PreprocessingCancelled("CEL analysis was cancelled.")

    stage("validating_file")
    if is_compressed:
        _validate_gzip_cel(buffer)
    _require_matching_chip(model_name, buffer, is_compressed)
    check_cancelled()

    # The original upload is handed to R as-is: affy's ReadAffy reads gzip natively and
    # produces byte-identical MAS5 output, so no decompressed copy is written or sent.
    with tempfile.NamedTemporaryFile(suffix=".CEL.gz" if is_compressed else ".CEL", delete=False) as tmp:
        tmp.write(buffer)
        tmp_path = tmp.name

    try:
        try:
            if on_stage is None:
                feature_map, _ = run_affy_preprocessing(tmp_path)
            else:
                feature_map, _ = run_affy_preprocessing(tmp_path, on_stage=on_stage, cancel=cancel)
        except (HTTPException, PreprocessingCancelled):
            raise
        except Exception as exc:
            logger.exception("CEL preprocessing failed for %s", model_name)
            raise HTTPException(status_code=500, detail="CEL preprocessing failed.") from exc
    finally:
        try:
            Path(tmp_path).unlink(missing_ok=True)
        except OSError:
            pass

    check_cancelled()
    stage("validating_expression")
    missing = [feature_id for feature_id in expected_ids if feature_id not in feature_map]
    if missing:
        raise HTTPException(
            status_code=400,
            detail="Feature identifiers do not match this model's required gene/probe set.",
        )

    ordered = np.asarray([feature_map[feature_id] for feature_id in expected_ids], dtype=float)
    if not np.isfinite(ordered).all():
        raise HTTPException(
            status_code=400,
            detail="CEL-derived expression values must be numeric and finite.",
        )

    check_cancelled()
    stage("predicting")
    predictions, probabilities, class_keys = _checked_predictions(model, ordered.reshape(1, -1))
    return ordered, predictions, probabilities, class_keys


class CelPredictionResponse(PredictionResponse):
    expression: List[float]
    feature_ids: List[str]


def _validate_cel_request(model_name: str, file: UploadFile):
    """Checks shared by /predict_cel and /predict_cel_jobs before any file is processed."""
    model_name = model_name.lower()
    if model_name not in MODELS:
        print(f"predict_cel: model not found: {model_name}")
        raise HTTPException(status_code=404, detail="Model not found")
    if not REGISTRY[model_name].accepts_cel:
        raise HTTPException(status_code=400, detail=REGISTRY[model_name].cel_unavailable_reason)

    name = (file.filename or "").strip().lower()
    if not name.endswith(".cel.gz") and not name.endswith(".cel"):
        raise HTTPException(status_code=400, detail="Only .CEL and .CEL.gz files are supported for single-patient Affymetrix uploads.")
    is_compressed = name.endswith(".cel.gz")

    model = MODELS[model_name]
    try:
        _require_model_ready(model_name, model)
    except HTTPException as exc:
        print(f"predict_cel: model {model_name} is not ready: {exc.detail}")
        raise
    expected_ids = _feature_ids(model)
    if expected_ids is None:
        print(f"predict_cel: model {model_name} has no verified gene/probe schema")
        raise HTTPException(
            status_code=503,
            detail="Predictions are unavailable because this model has no verified gene/probe schema.",
        )
    return model_name, model, expected_ids, is_compressed


def _cel_prediction_payload(expected_ids, ordered, predictions, probabilities, class_keys) -> dict:
    probability_vector = probabilities[0]
    payload = CelPredictionResponse(
        prediction=_normalize_class_label(predictions[0]),
        probability=float(np.max(probability_vector)),
        class_probabilities={key: float(value) for key, value in zip(class_keys, probability_vector)},
        sample_id=None,
        # Same vector the model just scored, aligned with feature_ids. R sorts probes
        # differently, and the frontend sends this back to /explain unchanged.
        expression=ordered.tolist(),
        feature_ids=list(expected_ids),
    )
    return payload.model_dump(exclude_none=False)


@app.post(
    "/predict_cel/{model_name}",
    response_model=CelPredictionResponse,
)
async def predict_cel(model_name: str, file: UploadFile = File(...)):
    model_name, model, expected_ids, is_compressed = _validate_cel_request(model_name, file)

    buffer = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(buffer) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The uploaded file exceeds the configured size limit.")
    # CPU-bound work (gzip check, MAS5 round trip, model scoring) runs in the threadpool
    # so it never stalls the event loop that serves other requests.
    ordered, predictions, probabilities, class_keys = await run_in_threadpool(
        _process_cel_upload, model_name, model, expected_ids, buffer, is_compressed
    )
    return _cel_prediction_payload(expected_ids, ordered, predictions, probabilities, class_keys)


# --- CEL ANALYSIS JOBS WITH LIVE PROCESSING STAGES ---
# POST uploads the file and starts the same pipeline as /predict_cel in a worker thread;
# GET .../events streams the job's real processing stages as server-sent events (and
# replays them after a reconnect); GET .../result returns the /predict_cel response.
class CelJobCreated(BaseModel):
    job_id: str
    events_url: str
    result_url: str


def _run_cel_job(job, model_name, model, expected_ids, buffer: bytes, is_compressed: bool) -> None:
    last_stage = {"name": None}

    def on_stage(name: str) -> None:
        last_stage["name"] = name
        job.stage(name)

    try:
        ordered, predictions, probabilities, class_keys = _process_cel_upload(
            model_name, model, expected_ids, buffer, is_compressed, on_stage=on_stage, cancel=job.cancel_event
        )
        if job.cancel_event.is_set():
            return
        on_stage("preparing_results")
        job.complete(_cel_prediction_payload(expected_ids, ordered, predictions, probabilities, class_keys))
    except PreprocessingCancelled:
        job.cancel()
    except HTTPException as exc:
        job.fail(exc.status_code, exc.detail)
    except Exception:  # noqa: BLE001 - technical details go to the log, not the user
        logger.exception("CEL analysis job failed for %s at stage %s", model_name, last_stage["name"])
        if last_stage["name"] == "predicting":
            job.fail(500, "Prediction failed.")
        else:
            job.fail(500, "Internal server error.")


@app.post(
    "/predict_cel_jobs/{model_name}",
    response_model=CelJobCreated,
    status_code=202,
)
async def create_cel_job(model_name: str, file: UploadFile = File(...)):
    model_name, model, expected_ids, is_compressed = _validate_cel_request(model_name, file)
    buffer = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(buffer) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The uploaded file exceeds the configured size limit.")
    try:
        job = CEL_JOBS.create(model_name)
    except CelJobCapacityError as exc:
        raise HTTPException(
            status_code=503, detail="Too many CEL analyses are running. Please retry in a minute."
        ) from exc
    job.stage("received")
    # A dedicated thread (not the request threadpool): a job mostly waits on R.
    threading.Thread(
        target=_run_cel_job,
        args=(job, model_name, model, expected_ids, buffer, is_compressed),
        name="cel-job",
        daemon=True,
    ).start()
    return {
        "job_id": job.id,
        "events_url": f"/predict_cel_jobs/{job.id}/events",
        "result_url": f"/predict_cel_jobs/{job.id}/result",
    }


def _get_cel_job(job_id: str):
    job = CEL_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="This analysis was not found or has expired.")
    return job


@app.get("/predict_cel_jobs/{job_id}/events")
async def cel_job_events(
    job_id: str,
    last_event_id: Optional[str] = Header(default=None),
    after: Optional[int] = Query(default=None, ge=0),
):
    job = _get_cel_job(job_id)
    resume_from = after or 0
    if last_event_id is not None and last_event_id.strip().isdigit():
        resume_from = max(resume_from, int(last_event_id.strip()))
    return StreamingResponse(
        job.sse(resume_from),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            # Already-encoded marker: GZipMiddleware passes it through unbuffered, so each
            # event reaches the browser as soon as it happens.
            "Content-Encoding": "identity",
        },
    )


@app.get(
    "/predict_cel_jobs/{job_id}/result",
    response_model=CelPredictionResponse,
)
def cel_job_result(job_id: str):
    job = _get_cel_job(job_id)
    if job.result is not None:
        return job.result
    if job.error is not None:
        raise HTTPException(status_code=job.error["status"], detail=job.error["detail"])
    raise HTTPException(status_code=409, detail="The analysis is still running.")


@app.delete("/predict_cel_jobs/{job_id}", status_code=204)
def cancel_cel_job(job_id: str):
    _get_cel_job(job_id).cancel()
    return Response(status_code=204)


@app.post(
    "/explain/{model_name}",
    response_model=ExplanationResponse,
)
def explain_json(model_name: str, request: ExplanationRequest):
    model_name = model_name.lower()
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail="Model not found")

    model = MODELS[model_name]
    _require_model_ready(model_name, model)
    if not XAI_SERVICE.has_background(model_name):
        raise HTTPException(status_code=503, detail=EXPLANATION_UNAVAILABLE)
    X = _ordered_expression(model, request.expression, request.feature_ids)
    try:
        predictions, probabilities, class_keys = _checked_predictions(model, X)
    except Exception as exc:
        logger.exception("Model prediction failed for explanation request %s", model_name)
        raise HTTPException(status_code=500, detail="Prediction failed.") from exc

    predicted_class = _normalize_class_label(predictions[0])
    explained_class = request.target_class or predicted_class
    if explained_class not in class_keys:
        raise HTTPException(status_code=400, detail="The requested explanation class is not supported by this model.")
    target_index = class_keys.index(explained_class)
    try:
        result = XAI_SERVICE.explain_local(
            model_name=model_name,
            model=model,
            expression=X,
            feature_ids=_feature_ids(model),
            target_index=target_index,
            expected_probability=float(probabilities[0, target_index]),
        )
    except XAIServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except Exception as exc:
        logger.exception("Explanation failed for %s", model_name)
        raise HTTPException(status_code=500, detail="Explanation failed.") from exc

    enriched_features, drivers, summary = _enrich_explanation_features(
        result["features"],
        _label_meanings(model_name, [explained_class])[explained_class],
        REGISTRY[model_name].chip.platform,
    )
    return ExplanationResponse(
        model_name=model_name,
        sample_id=request.sample_id,
        prediction=predicted_class,
        prediction_label=_label_meanings(model_name, [predicted_class])[predicted_class],
        explained_class=explained_class,
        explained_class_label=_label_meanings(model_name, [explained_class])[explained_class],
        class_probabilities={key: float(value) for key, value in zip(class_keys, probabilities[0])},
        **{**result, "features": enriched_features, "drivers": drivers, "summary": summary},
    )


# --- CSV / TSV BATCH ENDPOINT ---
@app.post("/predict_csv/{model_name}")
async def predict_csv(model_name: str, file: UploadFile = File(...)):
    model_name = model_name.lower()
    if model_name not in MODELS:
        raise HTTPException(status_code=404, detail="Model not found")

    # 1. Validate file type (.csv and .tsv; MIME is not required — browsers vary)
    filename = file.filename or ""
    if not is_supported_table_filename(filename):
        raise HTTPException(status_code=400, detail="Only .csv and .tsv files are supported")

    model = MODELS[model_name]
    kind = table_kind(filename)
    _require_model_ready(model_name, model)

    contents = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(contents) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The uploaded file exceeds the configured size limit.")
    # Parsing a 22k-column table and scoring it is CPU-bound (seconds for large batches);
    # run it in the threadpool so other requests are not blocked meanwhile. The job slot
    # keeps CSV/TSV parsing one-at-a-time, as it was when this ran on the event loop.
    preds, probas, class_keys, sample_ids = await run_in_threadpool(
        _score_expression_table_one_at_a_time, model_name, model, kind, contents, filename
    )

    # 5. Format the results
    results = []
    for i in range(len(preds)):
        row_probs = {key: float(p) for key, p in zip(class_keys, probas[i])}
        row = {
            "sample_index": i,
            "prediction": _normalize_class_label(preds[i]),
            "probability": float(max(probas[i])),
            "class_probabilities": row_probs
        }
        if sample_ids:
            row["sample_id"] = sample_ids[i]
        results.append(row)

    return {"filename": file.filename, "samples_processed": len(results), "results": results}


# Parsing a GPL96 table temporarily needs roughly 9x the file size in memory (one Python
# object per cell). Concurrent parses multiply that peak: two concurrent 40-row uploads
# OOM-kill a 512 MB instance, and a few near-limit uploads approach 2 GB. Only CSV/TSV
# parse-and-score jobs take this slot; /health, CEL and explanations never wait on it.
_CSV_JOB_SLOT = threading.BoundedSemaphore(1)


def _score_expression_table_one_at_a_time(model_name, model, kind, contents, filename):
    # The context manager releases the slot on success and on every exception.
    with _CSV_JOB_SLOT:
        # A rejected batch (400/413) propagates its exception out of this worker thread,
        # and the threadpool hand-off leaves it in a reference cycle that keeps the parsed
        # frame (hundreds of MB) alive until Python's cyclic GC happens to run; measured,
        # repeated near-limit rejections grew a 2 GB instance until it was OOM-killed.
        # Collecting here frees the previous job's cycle before the next parse peaks.
        gc.collect()
        return _score_expression_table(model_name, model, kind, contents, filename)


def _batch_limit_message(model) -> str:
    return f"The batch is too large. The maximum for this model is {_max_patients(model)} patients per file."


def _score_expression_table(model_name, model, kind, contents, filename):
    try:
        # Cheap upper bound before parsing, which is what costs the memory. The extra
        # rows/columns allow for the header and the ID column.
        expected_count = _expected_genes(model) or 0
        separators = contents.count(b"\t" if kind == "TSV" else b",") + contents.count(b"\n")
        if separators > MAX_BATCH_CELLS + 2 * expected_count + 2 * MAX_BATCH_ROWS:
            raise HTTPException(status_code=413, detail=_batch_limit_message(model))
        df = read_expression_table(contents, filename)
        expected_feature_ids = _feature_ids(model)
        if expected_feature_ids is None:
            raise HTTPException(
                status_code=503,
                detail="Predictions are unavailable because this model has no verified gene/probe schema.",
            )
        X, sample_ids = prepare_expression_matrix(
            df,
            _expected_genes(model),
            model_name,
            expected_feature_ids=expected_feature_ids,
        )
        if X.shape[0] > MAX_BATCH_ROWS or X.size > MAX_BATCH_CELLS:
            raise HTTPException(status_code=413, detail=_batch_limit_message(model))
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unable to parse uploaded %s", kind)
        raise HTTPException(status_code=400, detail=f"Unable to read the uploaded {kind} file.") from exc

    try:
        preds, probas, class_keys = _checked_predictions(model, X)
    except Exception as exc:
        logger.exception("Batch prediction failed for %s", model_name)
        raise HTTPException(status_code=500, detail="Prediction failed.") from exc
    return preds, probas, class_keys, sample_ids
