import main
import pytest

SAMPLES = [[1.5, 2.0, 3.0], [-0.5, 1.0, 4.0]]
FEATURE_IDS = ["g1", "g2", "g3"]


def encode_samples_as_rows(samples, ids=None, delimiter=",", feature_ids=None):
    feature_ids = feature_ids or FEATURE_IDS
    headers = ["sample_id", *feature_ids] if ids is not None else feature_ids
    lines = [delimiter.join(headers)]
    for index, sample in enumerate(samples):
        values = [str(value) for value in sample]
        if ids is not None:
            values.insert(0, str(ids[index]))
        lines.append(delimiter.join(values))
    return "\n".join(lines).encode("utf-8")


def encode_gene_rows(samples, delimiter=","):
    lines = []
    for gene_index, feature_id in enumerate(FEATURE_IDS):
        values = [str(sample[gene_index]) for sample in samples]
        lines.append(delimiter.join([feature_id, *values]))
    return "\n".join(lines).encode("utf-8")


def _upload(client, filename, content, content_type, model_name="gse7390"):
    return client.post(
        f"/predict_csv/{model_name}",
        files={"file": (filename, content, content_type)},
    )


def _predict_json(client, expression, feature_ids=None, sample_id=None):
    payload = {"expression": expression, "feature_ids": feature_ids or FEATURE_IDS}
    if sample_id is not None:
        payload["sample_id"] = sample_id
    return client.post(
        "/predict/gse7390",
        json=payload,
    )


def test_valid_tsv_upload_returns_predictions(client):
    response = _upload(
        client,
        "cohort.tsv",
        encode_samples_as_rows(SAMPLES, delimiter="\t"),
        "text/tab-separated-values",
    )

    assert response.status_code == 200
    body = response.json()
    assert body["filename"] == "cohort.tsv"
    assert body["samples_processed"] == 2
    assert [row["prediction"] for row in body["results"]] == ["1", "0"]
    assert body["results"][0]["class_probabilities"] == {"0": 0.2, "1": 0.8}
    assert body["results"][1]["class_probabilities"] == {"0": 0.9, "1": 0.1}


def test_model_metadata_reports_only_verified_schema_and_readiness(client):
    response = client.get("/models")

    assert response.status_code == 200
    model = next(item for item in response.json()["models"] if item["name"] == "gse7390")
    assert "feature_ids" not in model
    assert client.get("/models/gse7390").json()["feature_ids"] == FEATURE_IDS
    assert model["ready"] is True
    assert model["readiness_reason"] is None


def test_csv_and_tsv_produce_same_results(client):
    csv_response = _upload(client, "cohort.csv", encode_samples_as_rows(SAMPLES), "text/csv")
    tsv_response = _upload(
        client,
        "cohort.tsv",
        encode_samples_as_rows(SAMPLES, delimiter="\t"),
        "text/tab-separated-values",
    )

    assert csv_response.status_code == tsv_response.status_code == 200
    assert csv_response.json()["results"] == tsv_response.json()["results"]


def test_empty_and_malformed_tsv_return_safe_validation_errors(client):
    empty = _upload(client, "empty.tsv", b"", "text/tab-separated-values")
    malformed = _upload(
        client,
        "broken.tsv",
        b"g1\tg2\tg3\n1.0\t2.0\t3.0\t4.0\n",
        "text/tab-separated-values",
    )

    assert empty.status_code == 400
    assert empty.json()["detail"] == "The TSV file is empty."
    assert malformed.status_code == 400
    assert malformed.json()["detail"] == "The TSV file could not be parsed. Check that it is tab-separated and every row has the same number of values."


def test_rejects_unsupported_extension_and_accepts_uppercase_tsv(client):
    unsupported = _upload(client, "data.txt", b"data", "text/plain")
    uppercase = _upload(
        client,
        "cohort.TSV",
        encode_samples_as_rows(SAMPLES, delimiter="\t"),
        "text/tab-separated-values",
    )

    assert unsupported.status_code == 400
    assert unsupported.json()["detail"] == "Only .csv and .tsv files are supported"
    assert uppercase.status_code == 200


def test_json_requires_and_aligns_feature_ids(client):
    reordered_ids = ["g3", "g1", "g2"]
    reordered_values = [3.0, 1.5, 2.0]
    response = _predict_json(client, reordered_values, reordered_ids)

    assert response.status_code == 200
    assert response.json() == {
        "prediction": "1",
        "probability": 0.8,
        "class_probabilities": {"0": 0.2, "1": 0.8},
    }


def test_json_sample_id_is_optional_and_returned_when_provided(client):
    response = _predict_json(client, SAMPLES[0], sample_id="  sample-01  ")

    assert response.status_code == 200
    assert response.json()["sample_id"] == "sample-01"
    assert "sample_id" not in _predict_json(client, SAMPLES[0]).json()


def test_json_rejects_oversized_sample_id(client):
    response = _predict_json(client, SAMPLES[0], sample_id="x" * 129)

    assert response.status_code == 422


def test_json_csv_and_tsv_agree_for_same_ordered_sample(client):
    sample = SAMPLES[0]
    json_body = _predict_json(client, sample).json()
    csv_body = _upload(client, "one.csv", encode_samples_as_rows([sample]), "text/csv").json()
    tsv_body = _upload(
        client,
        "one.tsv",
        encode_samples_as_rows([sample], delimiter="\t"),
        "text/tab-separated-values",
    ).json()

    assert json_body["prediction"] == csv_body["results"][0]["prediction"] == tsv_body["results"][0]["prediction"]
    assert json_body["class_probabilities"] == csv_body["results"][0]["class_probabilities"] == tsv_body["results"][0]["class_probabilities"]


def test_batch_aligns_reordered_headers_and_preserves_sample_ids(client):
    ids = ["P001", "P002"]
    content = b"sample_id,g3,g1,g2\nP001,3.0,1.5,2.0\nP002,4.0,-0.5,1.0"
    response = _upload(client, "patients.csv", content, "text/csv")

    assert response.status_code == 200
    assert [row["sample_id"] for row in response.json()["results"]] == ids
    assert [row["prediction"] for row in response.json()["results"]] == ["1", "0"]


def test_batch_gene_rows_and_sample_columns_remain_supported(client):
    response = _upload(client, "gene-rows.csv", encode_gene_rows(SAMPLES), "text/csv")

    assert response.status_code == 200
    assert [row["prediction"] for row in response.json()["results"]] == ["1", "0"]


def test_batch_rejects_positional_and_incompatible_feature_sets(client):
    positional = _upload(client, "positional.csv", b"1,2,3\n4,5,6", "text/csv")
    incompatible = _upload(
        client,
        "wrong.csv",
        b"g1,g2,other\n1,2,3",
        "text/csv",
    )

    assert positional.status_code == 400
    assert incompatible.status_code == 400


def test_json_rejects_missing_nonfinite_and_wrong_feature_ids(client):
    missing = _predict_json(client, [1.0, None, 3.0])
    nonfinite = _predict_json(client, [1.0, float("nan"), 3.0])
    wrong_ids = _predict_json(client, [1.0, 2.0, 3.0], ["g1", "g2", "other"])

    assert missing.status_code == 422
    assert nonfinite.status_code == 422
    assert wrong_ids.status_code == 400


def test_schema_is_required_before_prediction(client, fake_model):
    fake_model.gene_names = None
    response = _predict_json(client, SAMPLES[0])

    assert response.status_code == 503
    assert "no verified ordered gene/probe schema" in response.json()["detail"]


def test_prediction_is_blocked_when_training_preprocessing_contract_is_unknown(client, fake_model):
    del fake_model.training_info["training_imputation_applied"]
    response = _predict_json(client, SAMPLES[0])

    assert response.status_code == 503
    assert "training missing-value behavior is unknown" in response.json()["detail"]


def test_model_readiness_rejects_unmapped_target_classes(client, fake_model):
    fake_model.classes_ = ["control", "case"]
    fake_model.label_encoder.classes_ = ["control", "case"]
    response = client.get("/models/gse7390")

    assert response.status_code == 200
    assert response.json()["ready"] is False
    assert "not mapped to the catalogued target" in response.json()["readiness_reason"]


def test_explanation_requires_same_ready_model_schema(client, fake_model):
    fake_model.gene_names = None
    response = client.post(
        "/explain/gse7390",
        json={"expression": SAMPLES[0], "feature_ids": FEATURE_IDS},
    )

    assert response.status_code == 503
    assert "no verified ordered gene/probe schema" in response.json()["detail"]


def test_explanation_rejects_unknown_target_class_before_loading_background(client):
    response = client.post(
        "/explain/gse7390",
        json={"expression": SAMPLES[0], "feature_ids": FEATURE_IDS, "target_class": "2"},
    )

    assert response.status_code == 400
    assert "requested explanation class is not supported" in response.json()["detail"]


def test_explanation_reports_missing_reference_dataset(client, monkeypatch, tmp_path):
    monkeypatch.setitem(main.XAI_SERVICE.background_paths, "gse7390", tmp_path / "missing.csv")
    response = client.post(
        "/explain/gse7390",
        json={"expression": SAMPLES[0], "feature_ids": FEATURE_IDS},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "The configured SHAP background dataset is unavailable."


def test_explanation_returns_enriched_drivers_and_dynamic_summary(client, monkeypatch):
    monkeypatch.setattr(
        main,
        "GENE_SYMBOLS",
        {"g1": "TP53", "g2": "BRCA1"},
    )
    monkeypatch.setattr(
        main.XAI_SERVICE,
        "explain_local",
        lambda **_kwargs: {
            "output": "calibrated_class_probability",
            "base_value": 0.4,
            "predicted_output": 0.8,
            "features": [
                {"feature_id": "g1", "raw_input_value": 2, "model_input_value": 2.0, "shap_value": 0.3},
                {"feature_id": "g2", "raw_input_value": 3, "model_input_value": -1.0, "shap_value": -0.1},
                {"feature_id": "g3", "raw_input_value": 4, "model_input_value": 0.0, "shap_value": 0.2},
            ],
            "metadata": {
                "method": "shap_permutation",
                "explained_feature_space": "selected_standardized_features",
                "background_samples": 2,
                "max_evals": 1000,
                "additivity_residual": 0.0,
                "additivity_tolerance": 0.01,
                "additivity_verified": True,
                "preprocessing_scope_note": "Selected features only.",
            },
        },
    )

    response = client.post(
        "/explain/gse7390",
        json={
            "expression": SAMPLES[0],
            "feature_ids": FEATURE_IDS,
            "sample_id": "sample-01",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["sample_id"] == "sample-01"
    assert body["summary"] == (
        "The model predicts ER-positive. The strongest SHAP contributions toward this class "
        "came from TP53 (much higher than typical expression) and g3 (about typical expression)."
    )
    assert [driver["feature_id"] for driver in body["drivers"]] == ["g1", "g3", "g2"]
    assert body["features"][0]["gene_symbol"] == "TP53"
    assert body["features"][0]["expression_level"] == "much higher than typical"
    assert body["features"][0]["direction"] == "toward_explained_class"
    assert sum(driver["relative_influence_percent"] for driver in body["drivers"]) == pytest.approx(100)


def test_global_drivers_use_existing_weighted_tree_importance(client, fake_model):
    fake_model.get_feature_importance = lambda: [0.1, 0.6, 0.3]

    response = client.get("/models/gse7390/global-drivers")

    assert response.status_code == 200
    body = response.json()
    assert body["method"] == "weighted_tree_feature_importance"
    assert [driver["feature_id"] for driver in body["drivers"]] == ["g2", "g3", "g1"]
    assert body["drivers"][0]["importance"] == 0.6


def test_global_drivers_are_unavailable_without_verified_importance(client):
    response = client.get("/models/gse7390/global-drivers")

    assert response.status_code == 503
    assert response.json()["detail"] == "Global model importance is unavailable for this model."


def test_batch_size_and_row_limits(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_UPLOAD_BYTES", 10)
    too_large = _upload(client, "large.csv", b"g1,g2,g3\n1,2,3", "text/csv")
    assert too_large.status_code == 413

    monkeypatch.setattr(main, "MAX_UPLOAD_BYTES", 10 * 1024 * 1024)
    monkeypatch.setattr(main, "MAX_BATCH_ROWS", 1)
    too_many = _upload(client, "many.csv", encode_samples_as_rows(SAMPLES), "text/csv")
    assert too_many.status_code == 413

    monkeypatch.setattr(main, "MAX_BATCH_ROWS", 1000)
    monkeypatch.setattr(main, "MAX_BATCH_CELLS", 5)
    too_many_cells = _upload(client, "many-cells.csv", encode_samples_as_rows(SAMPLES), "text/csv")
    assert too_many_cells.status_code == 413


def test_prediction_failure_is_sanitized(client, fake_model):
    fake_model.predict_proba = lambda _X: [[0.9, 0.1]]
    response = _predict_json(client, SAMPLES[0])

    assert response.status_code == 500
    assert response.json() == {"detail": "Prediction failed."}


@pytest.mark.parametrize("model_name", ["gse7390", "gse2034"])
@pytest.mark.parametrize(
    ("filename", "compressed"),
    [
        ("sample.cel", False),
        ("sample.CEL", False),
        ("sample.Cel", False),
        ("sample.cel.gz", True),
        ("sample.CEL.gz", True),
        ("sample.Cel.gz", True),
    ],
)
def test_predict_cel_processes_supported_filename_variations(client, fake_model, monkeypatch, filename, compressed, model_name):
    import gzip
    from pathlib import Path

    cel_contents = b"HG-U133A.1sq fake cel contents"
    seen_inputs = []

    def preprocess(path):
        path = Path(path)
        seen_inputs.append((path.suffix, path.read_bytes()))
        return {"g1": 1.0, "g2": 2.0, "g3": 3.0}, [1.0, 2.0, 3.0]

    monkeypatch.setattr(
        main,
        "run_affy_preprocessing",
        preprocess,
    )

    payload = gzip.compress(cel_contents) if compressed else cel_contents
    response = client.post(
        f"/predict_cel/{model_name}",
        files={"file": (filename, payload, "application/octet-stream")},
    )
    # The validated upload reaches R unchanged: affy's ReadAffy reads .CEL.gz natively,
    # so compressed files are not decompressed to a second temporary copy.
    expected_input = (".gz", payload) if compressed else (".CEL", cel_contents)

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "prediction": "1",
        "probability": 0.8,
        "class_probabilities": {"0": 0.2, "1": 0.8},
        "sample_id": None,
        "expression": [1.0, 2.0, 3.0],
        "feature_ids": FEATURE_IDS,
    }
    assert seen_inputs == [expected_input]


def test_predict_cel_rejects_oversized_decompressed_gzip(client, fake_model, monkeypatch):
    import gzip

    monkeypatch.setattr(main, "MAX_UPLOAD_BYTES", 4096)
    monkeypatch.setattr(main, "run_affy_preprocessing", lambda _path: pytest.fail("R must not run"))
    response = client.post(
        "/predict_cel/gse7390",
        files={"file": ("sample.CEL.gz", gzip.compress(b"0" * 10_000), "application/gzip")},
    )

    assert response.status_code == 413
    assert "decompressed" in response.json()["detail"]


def test_predict_cel_rejects_truncated_gzip(client, fake_model, monkeypatch):
    import gzip

    monkeypatch.setattr(main, "run_affy_preprocessing", lambda _path: pytest.fail("R must not run"))
    truncated = gzip.compress(b"HG-U133A.1sq fake cel contents" * 100)[:-6]
    response = client.post(
        "/predict_cel/gse7390",
        files={"file": ("sample.CEL.gz", truncated, "application/gzip")},
    )

    assert response.status_code == 400
    assert "gzip" in response.json()["detail"].lower()


def test_predict_cel_rejects_unsupported_extension(client):
    response = client.post(
        "/predict_cel/gse7390",
        files={"file": ("sample.cel.txt", b"HG-U133A.1sq fake cel contents", "application/octet-stream")},
    )

    assert response.status_code == 400
    assert "Only .CEL and .CEL.gz" in response.json()["detail"]


def test_predict_cel_rejects_invalid_gzip_and_missing_feature_ids(client, fake_model, monkeypatch):
    import gzip

    invalid = client.post(
        "/predict_cel/gse7390",
        files={"file": ("sample.CEL.gz", b"not a gzip archive", "application/gzip")},
    )
    assert invalid.status_code == 400
    assert "gzip" in invalid.json()["detail"].lower()

    monkeypatch.setattr(
        main,
        "run_affy_preprocessing",
        lambda _path: ({"g1": 1.0, "g2": 4.0}, [1.0, 4.0]),
    )
    invalid_ids = client.post(
        "/predict_cel/gse7390",
        files={"file": ("sample.CEL.gz", gzip.compress(b"HG-U133A.1sq still fake"), "application/gzip")},
    )
    assert invalid_ids.status_code == 400
    assert "match this model's required gene/probe set" in invalid_ids.json()["detail"]


class _FakeHttpxClient:
    """Minimal stand-in for httpx.Client used by main._run_affy_preprocessing_remote."""

    def __init__(self, handler):
        self._handler = handler

    def __call__(self, *args, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, files=None, headers=None):
        return self._handler(url, files, headers)


def _use_remote_cel_service(monkeypatch, handler):
    import httpx

    monkeypatch.setattr(main, "CEL_SERVICE_URL", "https://cel.example")
    monkeypatch.setattr(main, "CEL_SERVICE_TOKEN", "secret")
    monkeypatch.setattr(httpx, "Client", _FakeHttpxClient(handler))


def _post_cel(client):
    return client.post(
        "/predict_cel/gse7390",
        files={"file": ("sample.CEL", b"HG-U133A.1sq fake cel contents", "application/octet-stream")},
    )


def test_predict_cel_uses_remote_service(client, fake_model, monkeypatch):
    import httpx

    seen = {}

    def handler(url, files, headers):
        seen["url"] = url
        seen["token"] = headers["X-CEL-Service-Token"]
        seen["body"] = files["file"][1].read()
        return httpx.Response(200, json={"feature_ids": ["g1", "g2", "g3"], "values": [1.0, 2.0, 3.0]})

    _use_remote_cel_service(monkeypatch, handler)
    response = _post_cel(client)

    assert response.status_code == 200
    assert response.json()["prediction"] == "1"
    assert response.json()["expression"] == [1.0, 2.0, 3.0]
    assert seen == {"url": "https://cel.example/preprocess", "token": "secret", "body": b"HG-U133A.1sq fake cel contents"}


@pytest.mark.parametrize("upstream_status", [502, 503, 504])
def test_predict_cel_remote_busy_returns_503(client, fake_model, monkeypatch, upstream_status):
    import httpx

    _use_remote_cel_service(monkeypatch, lambda *_: httpx.Response(upstream_status, text=""))
    response = _post_cel(client)

    assert response.status_code == 503
    assert "retry" in response.json()["detail"].lower()


def test_predict_cel_remote_unreachable_returns_500(client, fake_model, monkeypatch):
    import httpx

    def handler(*_):
        raise httpx.ConnectError("connection refused")

    _use_remote_cel_service(monkeypatch, handler)
    response = _post_cel(client)

    assert response.status_code == 500
    assert response.json() == {"detail": "CEL preprocessing failed."}


def test_predict_cel_remote_malformed_payload_returns_500(client, fake_model, monkeypatch):
    import httpx

    _use_remote_cel_service(
        monkeypatch, lambda *_: httpx.Response(200, json={"feature_ids": ["g1"], "values": [1.0, 2.0]})
    )
    response = _post_cel(client)

    assert response.status_code == 500


def test_predict_cel_returns_expression_aligned_with_feature_ids(client, fake_model, monkeypatch):
    # R sorts probe IDs differently from the model schema. The returned vector is what the
    # frontend sends to /explain, so each value must sit next to its own feature ID.
    monkeypatch.setattr(
        main,
        "run_affy_preprocessing",
        lambda _path: ({"g3": 3.0, "g1": 1.0, "g2": 2.0}, [3.0, 1.0, 2.0]),
    )

    prediction = _post_cel(client)

    assert prediction.status_code == 200
    body = prediction.json()
    assert body["feature_ids"] == FEATURE_IDS
    assert body["expression"] == [1.0, 2.0, 3.0]

    replay = client.post(
        "/predict/gse7390",
        json={"expression": body["expression"], "feature_ids": body["feature_ids"]},
    )
    assert replay.status_code == 200
    assert replay.json()["prediction"] == body["prediction"]
    assert replay.json()["class_probabilities"] == body["class_probabilities"]


def test_large_responses_are_gzip_compressed_for_clients_that_accept_it(client, fake_model):
    from conftest import FakeModel

    main.MODELS["gse7390"] = FakeModel(n_genes=500)
    compressed = client.get("/models", headers={"Accept-Encoding": "gzip"})
    plain = client.get("/models", headers={"Accept-Encoding": "identity"})

    assert compressed.status_code == plain.status_code == 200
    assert compressed.headers.get("content-encoding") == "gzip"
    assert "content-encoding" not in plain.headers
    assert compressed.json() == plain.json()


class _ParseProbe:
    """Wraps tabular parsing to observe how many CSV jobs parse at the same time."""

    def __init__(self, original, hold_first=None, fail_first=None):
        import threading

        self._original = original
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.entered = 0
        self.first_entered = threading.Event()
        self.hold_first = hold_first
        self.fail_first = fail_first

    def __call__(self, contents, filename):
        with self._lock:
            self.entered += 1
            call_number = self.entered
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if call_number == 1:
                self.first_entered.set()
                if self.hold_first is not None:
                    assert self.hold_first.wait(timeout=10), "test did not release the first CSV job"
                if self.fail_first is not None:
                    raise self.fail_first
            return self._original(contents, filename)
        finally:
            with self._lock:
                self.active -= 1


def _post_csv_in_thread(client, results, index, model_name="gse7390"):
    import threading

    def run():
        results[index] = _upload(
            client, "batch.csv", encode_samples_as_rows(SAMPLES, ids=["a", "b"]), "text/csv", model_name
        )

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def _slot_is_free():
    if main._CSV_JOB_SLOT.acquire(blocking=False):
        main._CSV_JOB_SLOT.release()
        return True
    return False


def test_concurrent_csv_jobs_parse_one_at_a_time_and_all_succeed(client, monkeypatch):
    import threading
    import time

    expected = _upload(client, "batch.csv", encode_samples_as_rows(SAMPLES, ids=["a", "b"]), "text/csv").json()
    release = threading.Event()
    probe = _ParseProbe(main.read_expression_table, hold_first=release)
    monkeypatch.setattr(main, "read_expression_table", probe)

    results = [None, None, None]
    threads = [_post_csv_in_thread(client, results, 0)]
    assert probe.first_entered.wait(timeout=10)
    threads += [_post_csv_in_thread(client, results, index) for index in (1, 2)]
    time.sleep(0.5)
    # While the first job holds the slot, the others wait instead of parsing concurrently.
    assert probe.entered == 1
    release.set()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive()

    assert probe.entered == 3
    assert probe.max_active == 1
    for response in results:
        assert response.status_code == 200
        assert response.json() == expected
    assert _slot_is_free()


def test_health_and_explanations_are_not_blocked_by_a_running_csv_job(client, monkeypatch):
    import threading
    import time

    release = threading.Event()
    probe = _ParseProbe(main.read_expression_table, hold_first=release)
    monkeypatch.setattr(main, "read_expression_table", probe)
    monkeypatch.setattr(
        main.XAI_SERVICE,
        "explain_local",
        lambda **_kwargs: {
            "output": "calibrated_class_probability",
            "base_value": 0.4,
            "predicted_output": 0.8,
            "features": [
                {"feature_id": "g1", "raw_input_value": 1.5, "model_input_value": 1.5, "shap_value": 0.4},
            ],
            "metadata": {
                "method": "shap_permutation",
                "explained_feature_space": "selected_standardized_features",
                "background_samples": 2,
                "max_evals": 1000,
                "additivity_residual": 0.0,
                "additivity_tolerance": 0.01,
                "additivity_verified": True,
                "preprocessing_scope_note": "Selected features only.",
            },
        },
    )

    results = [None]
    thread = _post_csv_in_thread(client, results, 0)
    try:
        assert probe.first_entered.wait(timeout=10)
        assert not _slot_is_free()

        started = time.perf_counter()
        health = client.get("/health")
        assert health.status_code == 200
        assert time.perf_counter() - started < 2

        explanation = client.post(
            "/explain/gse7390",
            json={"expression": SAMPLES[0], "feature_ids": FEATURE_IDS, "sample_id": "a"},
        )
        assert explanation.status_code == 200
        assert explanation.json()["sample_id"] == "a"
        assert explanation.json()["prediction"] == "1"
    finally:
        release.set()
        thread.join(timeout=20)

    assert results[0].status_code == 200
    assert _slot_is_free()


@pytest.mark.parametrize(
    ("failure", "status_code"),
    [
        (RuntimeError("parser crashed"), 400),   # unexpected error -> "Unable to read" response
        (ValueError("The CSV file is empty."), 400),
    ],
)
def test_failed_csv_job_releases_the_slot(client, monkeypatch, failure, status_code):
    probe = _ParseProbe(main.read_expression_table, fail_first=failure)
    monkeypatch.setattr(main, "read_expression_table", probe)

    failed = _upload(client, "batch.csv", encode_samples_as_rows(SAMPLES, ids=["a", "b"]), "text/csv")
    assert failed.status_code == status_code
    assert _slot_is_free()

    recovered = _upload(client, "batch.csv", encode_samples_as_rows(SAMPLES, ids=["a", "b"]), "text/csv")
    assert recovered.status_code == 200
    assert recovered.json()["samples_processed"] == 2
    assert _slot_is_free()


def test_failed_batch_prediction_releases_the_slot(client, fake_model, monkeypatch):
    def broken_predict_proba(_X):
        raise RuntimeError("model failure")

    monkeypatch.setattr(fake_model, "predict_proba", broken_predict_proba)
    failed = _upload(client, "batch.csv", encode_samples_as_rows(SAMPLES, ids=["a", "b"]), "text/csv")

    assert failed.status_code == 500
    assert failed.json() == {"detail": "Prediction failed."}
    assert _slot_is_free()


def test_csv_job_frees_previous_jobs_cyclic_garbage_before_parsing(client, monkeypatch):
    import gc
    import weakref

    class LargeParsedTable:
        pass

    seen_alive_at_second_parse = []
    previous = {}
    original = main.read_expression_table

    def probe(contents, filename):
        if "table" not in previous:
            # First job: leave its parsed table in a reference cycle, as a rejected
            # batch's exception/traceback does, then fail the job.
            table = LargeParsedTable()
            table.self_reference = table
            previous["table"] = weakref.ref(table)
            del table
            raise ValueError("The batch exceeds the configured processing limit.")
        seen_alive_at_second_parse.append(previous["table"]() is not None)
        return original(contents, filename)

    monkeypatch.setattr(main, "read_expression_table", probe)
    automatic_gc = gc.isenabled()
    gc.disable()
    try:
        first = _upload(client, "batch.csv", encode_samples_as_rows(SAMPLES, ids=["a", "b"]), "text/csv")
        assert first.status_code == 400
        assert previous["table"]() is not None  # still held by the cycle
        second = _upload(client, "batch.csv", encode_samples_as_rows(SAMPLES, ids=["a", "b"]), "text/csv")
    finally:
        if automatic_gc:
            gc.enable()

    assert second.status_code == 200
    assert seen_alive_at_second_parse == [False]
