"""Registry, multi-class, chip, batch-limit and availability behaviour (stub models)."""
import csv
import gzip
import hashlib

import numpy as np
import pytest
from conftest import FakeModel

import main
from cel_chip import cel_array_type
from registry import CHIPS_BY_CDF, GPL96, GPL570, REGISTRY, ModelSpec

OVARIAN = "gse9891_ov"
STOMACH = "gse62254_stad_v1"
IDS = ["g1", "g2", "g3"]


class FourClassModel(FakeModel):
    """Predicts the class given by the first gene value (0-3)."""

    def __init__(self):
        super().__init__(classes=(0, 1, 2, 3))

    def predict_proba(self, X):
        rows = np.full((len(X), 4), 0.1)
        rows[np.arange(len(X)), [int(row[0]) for row in X]] = 0.7
        return rows

    def predict(self, X):
        return self.predict_proba(X).argmax(axis=1)


@pytest.fixture
def new_models(client):
    main.MODELS[OVARIAN] = FakeModel()
    main.MODELS[STOMACH] = FourClassModel()
    return client


def _console_cel(array_type):
    """Minimal Command Console header holding only the array type."""
    value = array_type.encode("utf-16-be")
    return b"\x3b\x01" + "affymetrix-array-type".encode("utf-16-be") + len(value).to_bytes(4, "big") + value


# ------------------------------------------------------------------ registry facts


def test_registry_files_and_probe_lists_are_consistent():
    expected = {"gse7390": 22283, "gse2034": 22283, OVARIAN: 54621, STOMACH: 54613}
    assert set(REGISTRY) == set(expected)
    lists = {}
    for name, spec in REGISTRY.items():
        assert isinstance(spec, ModelSpec) and spec.model_path.is_file() and spec.background_path.is_file()
        with spec.probe_path.open() as stream:
            lists[name] = [row[0] for row in csv.reader(stream)][1:]
        assert len(lists[name]) == len(set(lists[name])) == expected[name]
    assert lists[OVARIAN][28160] == "218910_at"
    assert lists[STOMACH][32342] == "223063_at"
    assert sum(p.startswith("AFFX") for p in lists[OVARIAN]) == 62
    assert not any(p.startswith("AFFX") for p in lists[STOMACH])


def test_model_files_are_the_supplied_ones():
    expected = {
        "gse7390": "7a204575e3ba80d7989a7e00455b84a2cd0852f646fc4bcf442a49050d990935",
        "gse2034": "b81dbe92c0b9865892aca1303faf71679282f393be79263f5b8c04dac01d901a",
        OVARIAN: "5640ba881d2e46ae41ed6279e6a206f7c77d178dc67f991b1a5d2d265142e526",
        STOMACH: "4f1dfa3e1dbae84966e395124d466e77bc4da1fbac7bdf362119af4496de0736",
    }
    for name, digest in expected.items():
        assert hashlib.sha256(REGISTRY[name].model_path.read_bytes()).hexdigest() == digest


def test_gpl570_annotation_holds_only_id_symbol_and_title():
    with GPL570.annotation_path.open(newline="") as stream:
        assert next(csv.reader(stream)) == ["ID", "Gene Symbol", "Gene Title"]
    gene = main._gene_annotation("1053_at", "GPL570")
    assert gene["gene_symbol"] == "RFC2"
    assert gene["gene_name_source"] == "GPL570 Affymetrix platform annotation"
    assert main._gene_annotation("1007_s_at", "GPL570")["gene_symbol"] is None  # two genes: ambiguous


# ------------------------------------------------------------------ GET /models


def test_model_list_omits_probe_ids_and_describes_each_model(new_models):
    models = {item["name"]: item for item in new_models.get("/models").json()["models"]}
    assert all("feature_ids" not in item for item in models.values())
    stomach = models[STOMACH]
    assert stomach["ready"] is True
    assert stomach["cancer_label"] == "Stomach"
    assert stomach["classes"] == ["0", "1", "2", "3"]
    assert stomach["label_meanings"] == {"0": "MSI", "1": "MSS/EMT", "2": "MSS/TP53+", "3": "MSS/TP53-"}
    assert stomach["chip"]["platform"] == "GPL570"
    assert stomach["accepted_inputs"] == ["csv", "tsv"]
    assert stomach["status_label"] == "Candidate, not independently validated"
    assert models[OVARIAN]["threshold"] == {"class": "1", "value": 0.5}
    assert new_models.get(f"/models/{STOMACH}").json()["feature_ids"] == IDS


def test_model_names_are_case_insensitive(new_models):
    assert new_models.get("/models/GSE62254_STAD_v1").status_code == 200


def test_maximum_patients_follow_the_configured_limits(new_models, monkeypatch):
    main.MODELS[OVARIAN].training_info["n_genes_original"] = 54621
    assert main._model_summary(OVARIAN)["max_patients"] == 91
    monkeypatch.setattr(main, "MAX_BATCH_ROWS", 10)
    assert main._model_summary(OVARIAN)["max_patients"] == 10


# ------------------------------------------------------------------ predictions


def test_two_and_four_class_batches(new_models):
    table = b"sample_id,g1,g2,g3\na,0,1,1\nb,1,1,1\nc,2,1,1\nd,3,1,1"
    for name, expected in ((STOMACH, ["0", "1", "2", "3"]), (OVARIAN, ["0", "1", "1", "1"])):
        response = new_models.post(f"/predict_csv/{name}", files={"file": ("a.csv", table, "text/csv")})
        assert response.status_code == 200
        rows = response.json()["results"]
        assert [row["prediction"] for row in rows] == expected
        for row in rows:
            probabilities = row["class_probabilities"]
            assert list(probabilities) == main._model_classes(main.MODELS[name])
            assert max(probabilities, key=probabilities.get) == row["prediction"]
            assert row["probability"] == probabilities[row["prediction"]]


@pytest.mark.parametrize("value", [0, 1, 2, 3])
def test_explanation_explains_the_predicted_subtype(new_models, monkeypatch, value):
    seen = {}

    def explain(**kwargs):
        seen.update(kwargs)
        return {
            "output": "calibrated_class_probability", "base_value": 0.2,
            "predicted_output": kwargs["expected_probability"],
            "features": [{"feature_id": "g1", "raw_input_value": 1, "model_input_value": 1, "shap_value": 0.5}],
            "metadata": {
                "method": "shap_permutation", "explained_feature_space": "s", "background_samples": 2,
                "max_evals": 1000, "additivity_residual": 0, "additivity_tolerance": 0.01,
                "additivity_verified": True, "preprocessing_scope_note": "n",
            },
        }

    monkeypatch.setattr(main.XAI_SERVICE, "explain_local", explain)
    payload = {"expression": [value, 1, 1], "feature_ids": IDS}
    predicted = new_models.post(f"/predict/{STOMACH}", json=payload).json()
    explained = new_models.post(f"/explain/{STOMACH}", json=payload).json()
    assert predicted["prediction"] == explained["prediction"] == explained["explained_class"] == str(value)
    assert explained["explained_class_label"] == REGISTRY[STOMACH].class_labels[str(value)]
    assert explained["predicted_output"] == predicted["probability"]
    assert seen["target_index"] == value


def test_unknown_classes_are_never_given_a_known_label(new_models):
    assert main._label_meanings(STOMACH, ["7"]) == {"7": "Unrecognised result"}
    model = main.MODELS[STOMACH]
    model.classes_ = model.label_encoder.classes_ = [0, 1, 2, 7]
    response = new_models.post(f"/predict/{STOMACH}", json={"expression": [0, 1, 1], "feature_ids": IDS})
    assert response.status_code == 503


def test_class_order_different_from_the_registry_is_refused(new_models):
    model = main.MODELS[STOMACH]
    model.classes_ = model.label_encoder.classes_ = [1, 0, 2, 3]
    assert main._model_summary(STOMACH)["ready"] is False


def test_models_without_reference_patients_offer_no_explanation(new_models, monkeypatch):
    monkeypatch.setattr(main.XAI_SERVICE, "_configured_background", lambda _name: None)
    assert new_models.get(f"/models/{STOMACH}").json()["explanations_available"] is False
    response = new_models.post(f"/explain/{STOMACH}", json={"expression": [1, 1, 1], "feature_ids": IDS})
    assert response.status_code == 503
    assert response.json()["detail"] == "Explanation not available for this model"


# ------------------------------------------------------------------ batch limits


def test_batch_limit_reports_the_maximum_and_is_checked_before_parsing(new_models, monkeypatch):
    monkeypatch.setattr(main, "MAX_BATCH_CELLS", 6)
    monkeypatch.setattr(main, "MAX_BATCH_ROWS", 5)
    header, row = b"g1,g2,g3\n", b"1,2,3\n"
    accepted = new_models.post(f"/predict_csv/{STOMACH}", files={"file": ("a.csv", header + row * 2, "text/csv")})
    assert accepted.status_code == 200
    rejected = new_models.post(f"/predict_csv/{STOMACH}", files={"file": ("a.csv", header + row * 3, "text/csv")})
    assert rejected.status_code == 413
    assert "maximum for this model is 2 patients" in rejected.json()["detail"]

    monkeypatch.setattr(main, "read_expression_table", lambda *_: pytest.fail("parsed an oversized table"))
    huge = new_models.post(f"/predict_csv/{STOMACH}", files={"file": ("a.csv", header + row * 50, "text/csv")})
    assert huge.status_code == 413


# ------------------------------------------------------------------ CEL files


@pytest.mark.parametrize("route", ["predict_cel", "predict_cel_jobs"])
@pytest.mark.parametrize("name", [OVARIAN, STOMACH])
def test_models_without_cel_support_refuse_cel_files(new_models, route, name):
    response = new_models.post(f"/{route}/{name}", files={"file": ("a.CEL", _console_cel("HG-U133_Plus_2"))})
    assert response.status_code == 400
    assert "RMA" in response.json()["detail"]


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("body, found", [
    (b"DatHeader=[0..1] x:CLS=4733 \x14  HG-U133_Plus_2.1sq \x14", "HG-U133_Plus_2"),
    (_console_cel("HG-U133_Plus_2"), "HG-U133_Plus_2"),
    (_console_cel("HuGene-1_0-st-v1"), "HuGene-1_0-st-v1"),
])
def test_cel_from_another_chip_is_rejected_before_preprocessing(client, monkeypatch, body, found, compressed):
    monkeypatch.setattr(main, "run_affy_preprocessing", lambda *_a, **_k: pytest.fail("preprocessing ran"))
    name = "a.CEL.gz" if compressed else "a.CEL"
    response = client.post("/predict_cel/gse7390", files={"file": (name, gzip.compress(body) if compressed else body)})
    assert response.status_code == 400
    assert found in response.json()["detail"] and "GPL96" in response.json()["detail"]


def test_unreadable_array_type_is_rejected(client):
    response = client.post("/predict_cel/gse7390", files={"file": ("a.CEL", b"not a cel file")})
    assert response.status_code == 400
    assert "could not be read" in response.json()["detail"]


def test_supported_chips_are_recognised():
    assert CHIPS_BY_CDF[cel_array_type(_console_cel("HG-U133A")).lower()] is GPL96
    assert CHIPS_BY_CDF[cel_array_type(b"x HG-U133_Plus_2.1sq").lower()] is GPL570
    assert cel_array_type(_console_cel("HG-U133A")[:-4]) is None  # truncated header


def test_cel_probes_are_ordered_by_id_extras_ignored_and_missing_rejected(client, monkeypatch):
    values = {"extra": 9.0, "g3": 3.0, "g1": 1.0, "g2": 2.0}
    monkeypatch.setattr(main, "run_affy_preprocessing", lambda *_a, **_k: (values, []))
    upload = {"file": ("a.CEL", _console_cel("HG-U133A"))}
    response = client.post("/predict_cel/gse7390", files=upload)
    assert response.status_code == 200
    assert response.json()["expression"] == [1.0, 2.0, 3.0]
    del values["g2"]
    assert client.post("/predict_cel/gse7390", files=upload).status_code == 400
