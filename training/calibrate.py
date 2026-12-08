"""Report calibration diagnostics on an independent labelled dataset.

This script does not fit or modify a calibrator. It refuses to evaluate on the
same CSV recorded as the model's training dataset.
"""
import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import calibration_curve
from sklearn.metrics import brier_score_loss

from app.engine.risk_engine import FEATURE_ORDER


def calculate_ece(probabilities, labels, n_bins=10):
    boundaries = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    for lower, upper in zip(boundaries[:-1], boundaries[1:]):
        mask = (probabilities >= lower) & (probabilities < upper)
        if mask.any():
            ece += mask.mean() * abs(labels[mask].mean() - probabilities[mask].mean())
    return float(ece)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="app/engine/risk_calibrator.joblib")
    parser.add_argument("--data", required=True, help="Independent labelled evaluation CSV.")
    parser.add_argument("--output", default="data/calibration_report.json")
    args = parser.parse_args()

    model_path = Path(args.model)
    data_path = Path(args.data).resolve()
    metadata_path = model_path.with_suffix(".meta.json")
    if not model_path.is_file() or not metadata_path.is_file():
        raise FileNotFoundError("Model and its provenance .meta.json file are required.")

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    training_path = metadata.get("dataset_path")
    if training_path and Path(training_path).resolve() == data_path:
        raise ValueError(
            "Calibration diagnostics must use an independent dataset, not the training CSV."
        )
    if not data_path.is_file():
        raise FileNotFoundError(f"Calibration dataset not found: {data_path}")

    df = pd.read_csv(data_path)
    required = FEATURE_ORDER + ["label"]
    missing = [column for column in required if column not in df.columns]
    if missing:
        raise ValueError(f"Calibration dataset is missing columns: {missing}")
    if df[required].isnull().any().any():
        raise ValueError("Calibration dataset contains missing values.")
    labels = df["label"].astype(int).to_numpy()
    if set(np.unique(labels)) != {0, 1}:
        raise ValueError("Calibration dataset must contain both classes 0 and 1.")
    features = df[FEATURE_ORDER].astype(float)
    if not np.isfinite(features.to_numpy()).all():
        raise ValueError("Calibration features contain NaN or infinite values.")
    if ((features < 0.0) | (features > 1.0)).any().any():
        raise ValueError("Calibration features must be normalized to [0, 1].")

    model = joblib.load(model_path)
    classes = list(model.classes_)
    if 0 not in classes or 1 not in classes:
        raise ValueError("Risk model must contain safe class 0 and unsafe class 1.")
    raw_probabilities = model.predict_proba(features)
    probabilities = raw_probabilities[:, classes.index(1)]

    true_fraction, mean_predicted = calibration_curve(
        labels, probabilities, n_bins=5, strategy="quantile"
    )
    report = {
        "dataset_path": str(data_path),
        "dataset_rows": len(df),
        "training_dataset_type": metadata.get("dataset_type", "unknown"),
        "brier_score": float(brier_score_loss(labels, probabilities)),
        "ece": calculate_ece(probabilities, labels),
        "calibration_bins": [
            {"mean_predicted_probability": float(pred), "observed_unsafe_fraction": float(true)}
            for true, pred in zip(true_fraction, mean_predicted)
        ],
        "note": "Diagnostics only; this script does not refit or update model calibration.",
    }
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"Saved calibration diagnostics to {output_path}")


if __name__ == "__main__":
    main()
