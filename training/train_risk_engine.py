"""Train the risk classifier from an explicitly identified dataset.

Synthetic scenario data is useful for pipeline demonstrations, but its metrics
must not be presented as evidence of real-world safety performance.
"""
import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import yaml
from sklearn.calibration import CalibratedClassifierCV
from sklearn.metrics import accuracy_score, brier_score_loss, f1_score, roc_auc_score
from sklearn.model_selection import train_test_split

FEATURE_ORDER = [
    "pii_score", "toxicity_score", "bias_score", "injection_score",
    "truth_risk", "retrieval_quality", "verification_confidence",
    "contradicted_claim_ratio", "unknown_claim_ratio", "cost_anomaly_score",
    "tool_impact", "tool_reversibility", "tool_sensitivity",
    "authorization_status", "task_risk", "application_risk",
]
DEFAULT_CSV_PATH = "data/risk_training_rows.csv"
DEFAULT_OUTPUT_PATH = "app/engine/risk_calibrator.joblib"


def calculate_ece(probabilities, labels, n_bins=10):
    boundaries = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    for lower, upper in zip(boundaries[:-1], boundaries[1:]):
        mask = (probabilities >= lower) & (probabilities < upper)
        if mask.any():
            ece += mask.mean() * abs(labels[mask].mean() - probabilities[mask].mean())
    return float(ece)


def parse_args():
    parser = argparse.ArgumentParser(description="Train ControlPlane's risk classifier.")
    parser.add_argument("--csv", default=DEFAULT_CSV_PATH)
    parser.add_argument(
        "--dataset-type",
        choices=("unknown", "synthetic", "real", "mixed"),
        required=True,
        help="Declare the provenance of the training rows; do not label generated rows as real.",
    )
    parser.add_argument("--config", default="training/configs/risk_engine.yaml")
    parser.add_argument("--output", default=None)
    parser.add_argument("--test-size", type=float, default=0.25)
    parser.add_argument("--seed", type=int, default=42)
    return parser.parse_args()


def main():
    args = parse_args()
    csv_path = Path(args.csv)
    if not csv_path.is_file():
        raise FileNotFoundError(
            f"Training dataset not found: {csv_path}. Generate or supply it explicitly; "
            "training no longer silently creates synthetic rows."
        )
    if not 0.1 <= args.test_size <= 0.4:
        raise ValueError("--test-size must be between 0.10 and 0.40.")

    config = {}
    config_path = Path(args.config)
    if config_path.exists():
        config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}

    output_path = Path(args.output or config.get("output_path", DEFAULT_OUTPUT_PATH))
    df = pd.read_csv(csv_path)
    required = FEATURE_ORDER + ["label"]
    missing = [column for column in required if column not in df.columns]
    if missing:
        raise ValueError(f"Training dataset is missing columns: {missing}")
    if df[required].isnull().any().any():
        raise ValueError("Training data contains missing feature or label values.")
    if set(df["label"].unique()) != {0, 1}:
        raise ValueError("Risk labels must contain both binary classes 0 (safe) and 1 (unsafe).")
    if not all(pd.api.types.is_numeric_dtype(df[column]) for column in required):
        raise ValueError("All risk features and labels must be numeric.")

    X = df[FEATURE_ORDER].astype(float)
    if not np.isfinite(X.to_numpy()).all():
        raise ValueError("Risk features contain NaN or infinite values.")
    outside_range = [
        name for name in FEATURE_ORDER
        if (X[name].min() < 0.0 or X[name].max() > 1.0)
    ]
    if outside_range:
        raise ValueError(
            f"Risk features must be normalized to [0, 1]; invalid columns: {outside_range}"
        )
    constant_features = [name for name in FEATURE_ORDER if X[name].nunique() <= 1]
    if constant_features:
        print(
            "WARNING: constant training features cannot teach the classifier "
            f"how those signals affect risk: {constant_features}"
        )
    class_counts = df["label"].value_counts()
    if len(df) < 30 or int(class_counts.min()) < 10:
        raise ValueError(
            "Need at least 30 rows and at least 10 examples per class for this "
            "development training workflow."
        )
    y = df["label"].astype(int)
    X_train, X_val, y_train, y_val = train_test_split(
        X, y, test_size=args.test_size, stratify=y, random_state=args.seed
    )

    try:
        from xgboost import XGBClassifier
        estimator = XGBClassifier(
            n_estimators=config.get("n_estimators", 100),
            max_depth=config.get("max_depth", 4),
            learning_rate=config.get("learning_rate", 0.1),
            eval_metric="logloss",
            random_state=args.seed,
        )
        estimator_name = "XGBoost"
    except ImportError:
        from sklearn.linear_model import LogisticRegression
        estimator = LogisticRegression(
            random_state=args.seed,
            class_weight="balanced",
            max_iter=1000,
        )
        estimator_name = "LogisticRegression"

    calibrator = CalibratedClassifierCV(
        estimator, method="sigmoid", cv=3
    )
    calibrator.fit(X_train, y_train)

    probabilities = calibrator.predict_proba(X_val)[:, 1]
    predictions = (probabilities >= 0.5).astype(int)
    metrics = {
        "accuracy": float(accuracy_score(y_val, predictions)),
        "auroc": float(roc_auc_score(y_val, probabilities)),
        "macro_f1": float(f1_score(y_val, predictions, average="macro")),
        "brier_score": float(brier_score_loss(y_val, probabilities)),
        "ece": calculate_ece(probabilities, y_val.to_numpy()),
    }
    print(f"Estimator: {estimator_name}")
    print(f"Dataset type: {args.dataset_type}")
    print(f"Train rows: {len(X_train)} | Validation rows: {len(X_val)}")
    print("Validation metrics:", json.dumps(metrics, indent=2))
    if args.dataset_type in ("synthetic", "unknown"):
        provenance_warning = (
            "WARNING: dataset provenance is unknown. Do not present these metrics "
            "as evidence of real-world model performance."
            if args.dataset_type == "unknown"
            else "WARNING: these metrics measure fit to generated scenarios only; "
                 "they are not real-world model performance."
        )
        print(provenance_warning)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(calibrator, output_path)
    metadata = {
        "model_type": estimator_name,
        "dataset_type": args.dataset_type,
        "dataset_path": str(csv_path.resolve()),
        "dataset_rows": int(len(df)),
        "train_rows": int(len(X_train)),
        "validation_rows": int(len(X_val)),
        "feature_order": FEATURE_ORDER,
        "threshold": 0.5,
        "seed": args.seed,
        "class_counts": {str(int(label)): int(count) for label, count in y.value_counts().items()},
        "constant_features": constant_features,
        "validation_metrics": metrics,
        "limitations": (
            "Dataset provenance and label-generation process are undocumented; "
            "metrics are not evidence of real-world predictive validity."
            if args.dataset_type == "unknown"
            else (
                "Synthetic scenario labels are rule-generated and do not establish "
                "real-world predictive validity."
                if args.dataset_type == "synthetic"
                else "Evaluate on a separate untouched test set before making performance claims."
            )
        ),
    }
    metadata_path = output_path.with_suffix(".meta.json")
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(f"Saved model: {output_path}")
    print(f"Saved provenance: {metadata_path}")


if __name__ == "__main__":
    main()
