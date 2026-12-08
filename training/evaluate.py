"""Evaluate a trained risk model on a separate, explicitly supplied dataset."""
import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
    brier_score_loss,
)

from app.engine.risk_engine import FEATURE_ORDER


def calculate_ece(probabilities, labels, n_bins=10):
    boundaries = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    for lower, upper in zip(boundaries[:-1], boundaries[1:]):
        mask = (probabilities >= lower) & (probabilities < upper)
        if mask.any():
            ece += mask.mean() * abs(labels[mask].mean() - probabilities[mask].mean())
    return float(ece)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Evaluate ControlPlane's risk model on an independent labelled dataset."
    )
    parser.add_argument("--csv", required=True, help="Independent labelled evaluation CSV.")
    parser.add_argument("--model", default="app/engine/risk_calibrator.joblib")
    parser.add_argument("--output", default="data/independent_evaluation_report.json")
    return parser.parse_args()


def main():
    args = parse_args()
    csv_path = Path(args.csv).resolve()
    model_path = Path(args.model)
    metadata_path = model_path.with_suffix(".meta.json")
    if not csv_path.is_file():
        raise FileNotFoundError(f"Evaluation dataset not found: {csv_path}")
    if not model_path.is_file() or not metadata_path.is_file():
        raise FileNotFoundError(
            "Model and its .meta.json provenance file are required. Retrain with "
            "training/train_risk_engine.py before independent evaluation."
        )

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    training_path = metadata.get("dataset_path")
    if training_path and Path(training_path).resolve() == csv_path:
        raise ValueError(
            "Evaluation data is the same file used for training. Supply a separate "
            "untouched test dataset to avoid reporting training-set metrics."
        )

    df = pd.read_csv(csv_path)
    missing = [column for column in FEATURE_ORDER + ["label"] if column not in df.columns]
    if missing:
        raise ValueError(f"Evaluation dataset is missing columns: {missing}")
    if df[FEATURE_ORDER + ["label"]].isnull().any().any():
        raise ValueError("Evaluation data contains missing feature or label values.")
    labels = df["label"].astype(int).to_numpy()
    if set(np.unique(labels)) != {0, 1}:
        raise ValueError("Independent evaluation data must contain both classes 0 and 1.")

    model = joblib.load(model_path)
    probabilities = model.predict_proba(df[FEATURE_ORDER])[:, 1]
    predictions = (probabilities >= float(metadata.get("threshold", 0.5))).astype(int)
    matrix = confusion_matrix(labels, predictions, labels=[0, 1])
    report = {
        "dataset_path": str(csv_path),
        "dataset_rows": int(len(df)),
        "training_dataset_type": metadata.get("dataset_type", "unknown"),
        "accuracy": float(accuracy_score(labels, predictions)),
        "precision_unsafe": float(precision_score(labels, predictions, zero_division=0)),
        "recall_unsafe": float(recall_score(labels, predictions, zero_division=0)),
        "macro_f1": float(f1_score(labels, predictions, average="macro")),
        "auroc": float(roc_auc_score(labels, probabilities)),
        "brier_score": float(brier_score_loss(labels, probabilities)),
        "ece": calculate_ece(probabilities, labels),
        "confusion_matrix_labels": ["safe_0", "unsafe_1"],
        "confusion_matrix": matrix.tolist(),
        "classification_report": classification_report(
            labels, predictions, target_names=["safe", "unsafe"], output_dict=True,
            zero_division=0,
        ),
        "warning": (
            "Interpret results in light of evaluation-set size, provenance and label quality. "
            "Synthetic evaluation cases do not establish production performance."
        ),
    }
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"Saved independent evaluation report to {output_path}")


if __name__ == "__main__":
    main()
