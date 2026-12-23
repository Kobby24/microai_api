"""The single list of models served by the API.

Everything model-specific that is not stored inside the .joblib file lives here: labels,
question, chip, probe list, expression scale, accepted inputs, scores, status and limits.
Facts that were never recorded are None or say so; nothing here is inferred.
"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BACKEND_DIR = Path(__file__).resolve().parent
UNRECOGNISED_LABEL = "Unrecognised result"
CANDIDATE_LABEL = "Candidate, not independently validated"


@dataclass(frozen=True)
class Chip:
    platform: str  # GEO platform accession
    name: str
    cdf_name: str  # array type written in CEL headers
    annotation_file: str

    @property
    def annotation_path(self) -> Path:
        return BACKEND_DIR / self.annotation_file


GPL96 = Chip("GPL96", "Affymetrix HG-U133A", "HG-U133A", "GPL96_annotation.csv")
GPL570 = Chip("GPL570", "Affymetrix HG-U133 Plus 2.0", "HG-U133_Plus_2", "GPL570_annotation.csv")
CHIPS_BY_CDF = {chip.cdf_name.lower(): chip for chip in (GPL96, GPL570)}


@dataclass(frozen=True)
class ModelSpec:
    id: str
    file: str
    display_name: str
    cancer_type: str
    cancer_label: str
    predicts: str
    predicts_label: str
    question: str
    description: str
    class_labels: Dict[str, str]  # class key -> label, in model class order
    chip: Chip
    probe_file: str
    expression_scale: str
    accepted_inputs: Tuple[str, ...]
    status: str
    training_imputation_applied: Optional[bool]
    class_summaries: Dict[str, str] = field(default_factory=dict)
    confidence_note: Optional[str] = None
    status_label: Optional[str] = None
    cel_unavailable_reason: Optional[str] = None
    background_file: Optional[str] = None  # reference patients for explanations
    threshold: Optional[dict] = None
    training: Optional[str] = None
    scores: Optional[dict] = None
    limitations: List[str] = field(default_factory=list)

    @property
    def model_path(self) -> Path:
        return BACKEND_DIR / "models" / self.file

    @property
    def probe_path(self) -> Path:
        return BACKEND_DIR / "xai" / "schemas" / self.probe_file

    @property
    def background_path(self) -> Optional[Path]:
        return BACKEND_DIR / "xai" / "backgrounds" / self.background_file if self.background_file else None

    @property
    def accepts_cel(self) -> bool:
        return "cel" in self.accepted_inputs


_GPL96_SCALE = (
    "CEL files are converted to log2 MAS5 signal (target 600). "
    "The scale of the original training table was not recorded."
)
_RMA_SCALE = "log2 RMA expression"
_RMA_CEL_REASON = (
    "CEL files are not accepted for this model. It was trained on RMA values, "
    "but this app converts CEL files with MAS5. Upload a CSV or TSV of log2 RMA values instead."
)

_SPECS = (
    ModelSpec(
        id="gse7390",
        file="GSE7390_model.joblib",
        display_name="GSE7390",
        cancer_type="breast",
        cancer_label="Breast",
        predicts="estrogen_receptor_status",
        predicts_label="Estrogen receptor (ER) status",
        question="Is the breast cancer ER positive or ER negative?",
        description=(
            "Classifies breast-cancer microarray samples by estrogen receptor status. "
            "Use this model when the clinical question is ER-positive versus ER-negative."
        ),
        class_labels={"0": "ER-negative", "1": "ER-positive"},
        class_summaries={
            "0": (
                "The results suggest that this patient’s breast cancer may be estrogen receptor-negative "
                "(ER-negative). This means the cancer cells may have few or no estrogen receptors. This is a "
                "model-generated estimate based on gene expression data and must be confirmed through "
                "appropriate clinical testing."
            ),
            "1": (
                "The results suggest that this patient’s breast cancer may be estrogen receptor-positive "
                "(ER-positive). This means the cancer cells may have estrogen receptors. This is a "
                "model-generated estimate based on gene expression data and must be confirmed through "
                "appropriate clinical testing."
            ),
        },
        chip=GPL96,
        probe_file="GSE7390_probe_ids.csv",
        expression_scale=_GPL96_SCALE,
        accepted_inputs=("cel", "csv", "tsv"),
        status="existing",
        training_imputation_applied=False,
        background_file="GSE7390_background.csv",
    ),
    ModelSpec(
        id="gse2034",
        file="GSE2034_model.joblib",
        display_name="GSE2034",
        cancer_type="breast",
        cancer_label="Breast",
        predicts="relapse",
        predicts_label="Disease relapse",
        question="Is the breast cancer associated with relapse?",
        description=(
            "Predicts whether a patient is likely to relapse from gene expression. "
            "A predicted class of 1 means relapse is True; 0 means relapse is False."
        ),
        class_labels={"0": "No relapse (False)", "1": "Relapse (True)"},
        class_summaries={
            "0": (
                "The results suggest that this patient’s gene expression patterns are associated with no "
                "predicted relapse. This estimate is based on model analysis and does not confirm a future "
                "clinical outcome."
            ),
            "1": (
                "The results suggest that this patient’s gene expression patterns are associated with a higher "
                "likelihood of disease relapse. This estimate is based on model analysis and does not confirm a "
                "future clinical outcome."
            ),
        },
        confidence_note=(
            "This percentage indicates how strongly the system favors the predicted relapse result based on this "
            "patient's gene activity patterns. It does not establish whether the disease will return or when."
        ),
        chip=GPL96,
        probe_file="GSE2034_probe_ids.csv",
        expression_scale=_GPL96_SCALE,
        accepted_inputs=("cel", "csv", "tsv"),
        status="existing",
        training_imputation_applied=False,
        background_file="GSE2034_background.csv",
    ),
    ModelSpec(
        id="gse9891_ov",
        file="gse9891_ov.joblib",
        display_name="GSE9891 ovarian",
        cancer_type="ovarian",
        cancer_label="Ovarian",
        predicts="ovarian_malignancy",
        predicts_label="Ovarian tumour type",
        question="Is this ovarian tumour malignant or of low malignant potential?",
        description="Classifies an ovarian tumour as malignant or of low malignant potential (LMP).",
        class_labels={"0": "Malignant", "1": "Low malignant potential (LMP)"},
        chip=GPL570,
        probe_file="GSE9891_OV_probe_ids.csv",
        expression_scale=_RMA_SCALE,
        accepted_inputs=("csv", "tsv"),
        cel_unavailable_reason=_RMA_CEL_REASON,
        status="candidate",
        status_label=CANDIDATE_LABEL,
        # GSE9891 has no missing values and the stored training statistics are reproduced
        # exactly without imputation (tools/build_gpl570_assets.py).
        training_imputation_applied=False,
        background_file="GSE9891_OV_background.csv.gz",
        threshold={"class": "1", "value": 0.5},
        training="GSE9891: 285 patients (267 malignant, 18 LMP)",
        scores={
            "method": "5-fold cross-validation repeated 3 times",
            "metrics": [
                {"name": "AUC", "value": 0.915},
                {"name": "Balanced accuracy", "value": 0.883},
                {"name": "LMP recall", "value": 0.778},
            ],
        },
        limitations=["Trained on only 18 LMP patients."],
    ),
    ModelSpec(
        id="gse62254_stad_v1",
        file="GSE62254_STAD_v1.joblib",
        display_name="GSE62254 stomach",
        cancer_type="stomach",
        cancer_label="Stomach",
        predicts="stomach_molecular_subtype",
        predicts_label="Stomach cancer molecular subtype",
        question="Which molecular subtype is this stomach cancer?",
        description="Assigns a stomach cancer to one of four molecular subtypes: MSI, MSS/EMT, MSS/TP53+ or MSS/TP53-.",
        class_labels={"0": "MSI", "1": "MSS/EMT", "2": "MSS/TP53+", "3": "MSS/TP53-"},
        chip=GPL570,
        probe_file="GSE62254_STAD_V1_probe_ids.csv",
        expression_scale=_RMA_SCALE,
        accepted_inputs=("csv", "tsv"),
        cel_unavailable_reason=_RMA_CEL_REASON,
        status="candidate",
        status_label=CANDIDATE_LABEL,
        training_imputation_applied=False,  # as for gse9891_ov
        background_file="GSE62254_STAD_V1_background.csv.gz",
        training="GSE62254: 300 patients (68 MSI, 46 MSS/EMT, 79 MSS/TP53+, 107 MSS/TP53-)",
        scores={
            "method": "5-fold cross-validation repeated 3 times",
            "metrics": [
                {"name": "Macro AUC", "value": 0.919},
                {"name": "Balanced accuracy", "value": 0.786},
                {"name": "Accuracy", "value": 0.773},
                {"name": "MSI recall", "value": 0.833},
                {"name": "MSS/EMT recall", "value": 0.870},
                {"name": "MSS/TP53+ recall", "value": 0.646},
                {"name": "MSS/TP53- recall", "value": 0.788},
            ],
        },
        limitations=["Weakest at recognising MSS/TP53+."],
    ),
)

REGISTRY: Dict[str, ModelSpec] = {spec.id: spec for spec in _SPECS}
