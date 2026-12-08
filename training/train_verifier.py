"""Fine-tune and evaluate the NLI claim verifier on a held-out split.

Dataset labels are mapped to the pretrained checkpoint's declared class IDs.
The bundled generated examples are template-based development data, not a
representative benchmark of real-world fact verification.
"""
import argparse
import json
from pathlib import Path

import numpy as np
import yaml
from sklearn.metrics import accuracy_score, classification_report, f1_score
from sklearn.model_selection import GroupShuffleSplit

LABEL_ALIASES = {
    "CONTRADICTED": ("contradiction", "contradicted", "refuted"),
    "UNKNOWN": ("neutral", "unknown"),
    "SUPPORTED": ("entailment", "supported", "entailed"),
}


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="training/configs/verifier.yaml")
    parser.add_argument("--data", default=None, help="JSONL with claim, evidence, label fields.")
    parser.add_argument("--output", default=None)
    parser.add_argument("--seed", type=int, default=None)
    return parser.parse_args()


def load_rows(path):
    rows = []
    with Path(path).open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not all(key in row for key in ("claim", "evidence", "label")):
                raise ValueError(f"Row {line_number} must contain claim, evidence and label.")
            label = str(row["label"]).upper()
            if label not in LABEL_ALIASES:
                raise ValueError(f"Unknown label {label!r} on row {line_number}.")
            rows.append((str(row["evidence"]), str(row["claim"]), label))
    if not rows:
        raise ValueError(f"No training examples found in {path}.")
    return rows


def checkpoint_label_mapping(config):
    """Resolve task labels to the checkpoint's actual output indices."""
    id2label = getattr(config, "id2label", {}) or {}
    mapping = {}
    for index, raw_label in id2label.items():
        label = str(raw_label).strip().lower()
        for task_label, aliases in LABEL_ALIASES.items():
            if any(alias in label for alias in aliases):
                mapping[task_label] = int(index)
    if set(mapping) != set(LABEL_ALIASES):
        raise ValueError(
            "The selected NLI checkpoint must declare recognizable contradiction, "
            "neutral and entailment labels in its config. Refusing to guess the "
            f"class-index mapping. Found id2label={id2label!r}"
        )
    if len(set(mapping.values())) != 3:
        raise ValueError("Checkpoint NLI labels do not map to three distinct class IDs.")
    return mapping


def main():
    args = parse_args()
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}
    data_path = Path(args.data or config["dataset_paths"]["synthetic"])
    output_dir = Path(args.output or config.get("output_dir", "models/claim_verifier"))
    seed = int(args.seed if args.seed is not None else config.get("seed", 42))
    if not data_path.is_file():
        raise FileNotFoundError(f"Verifier dataset not found: {data_path}")

    rows = load_rows(data_path)
    label_names = [row[2] for row in rows]
    if min(label_names.count(name) for name in LABEL_ALIASES) < 2:
        raise ValueError("Need at least two examples of each NLI class.")

    # Multiple generated claims share the same evidence sentence. Splitting
    # randomly leaks near-identical templates across train and validation.
    # Keep all claims derived from one evidence fact in the same split.
    groups = [row[0] for row in rows]
    splitter = GroupShuffleSplit(
        n_splits=1,
        test_size=float(config.get("validation_split", 0.25)),
        random_state=seed,
    )
    train_indices, val_indices = next(
        splitter.split(np.zeros(len(rows)), label_names, groups=groups)
    )
    train_rows = [rows[index] for index in train_indices]
    val_rows = [rows[index] for index in val_indices]
    train_group_ids = {groups[index] for index in train_indices}
    val_group_ids = {groups[index] for index in val_indices}
    if train_group_ids.intersection(val_group_ids):
        raise RuntimeError("Evidence-group leakage detected between train and validation.")
    if set(row[2] for row in train_rows) != set(LABEL_ALIASES) or set(
        row[2] for row in val_rows
    ) != set(LABEL_ALIASES):
        raise ValueError(
            "Evidence-group split did not retain all three NLI labels in both sets. "
            "Add more distinct evidence groups or adjust validation_split."
        )
    train_evidence, train_claim, train_names = zip(*train_rows)
    val_evidence, val_claim, val_names = zip(*val_rows)

    import torch
    from transformers import (
        AutoConfig,
        AutoModelForSequenceClassification,
        AutoTokenizer,
        Trainer,
        TrainingArguments,
    )

    base_model = config["base_model"]
    model_config = AutoConfig.from_pretrained(base_model)
    label_to_id = checkpoint_label_mapping(model_config)
    id_to_label = {str(index): name for name, index in label_to_id.items()}

    train_labels = [label_to_id[name] for name in train_names]
    val_labels = [label_to_id[name] for name in val_names]
    tokenizer = AutoTokenizer.from_pretrained(base_model)
    model = AutoModelForSequenceClassification.from_pretrained(
        base_model, config=model_config
    )

    class PairDataset(torch.utils.data.Dataset):
        def __init__(self, premises, hypotheses, targets):
            self.encodings = tokenizer(
                list(premises), list(hypotheses),
                truncation=True, padding=True, max_length=256,
            )
            self.targets = list(targets)

        def __getitem__(self, index):
            item = {
                key: torch.tensor(value[index])
                for key, value in self.encodings.items()
            }
            item["labels"] = torch.tensor(self.targets[index], dtype=torch.long)
            return item

        def __len__(self):
            return len(self.targets)

    train_dataset = PairDataset(train_evidence, train_claim, train_labels)
    val_dataset = PairDataset(val_evidence, val_claim, val_labels)
    output_dir.mkdir(parents=True, exist_ok=True)

    training_args = TrainingArguments(
        output_dir=str(output_dir / "training_runs"),
        num_train_epochs=int(config.get("epochs", 3)),
        per_device_train_batch_size=int(config.get("batch_size", 8)),
        per_device_eval_batch_size=int(config.get("batch_size", 8)),
        learning_rate=float(config.get("learning_rate", 1e-5)),
        logging_steps=10,
        save_strategy="no",
        report_to=[],
        seed=seed,
    )
    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=train_dataset,
    )
    trainer.train()

    prediction_output = trainer.predict(val_dataset)
    predicted = np.argmax(prediction_output.predictions, axis=1)
    metrics = {
        "accuracy": float(accuracy_score(val_labels, predicted)),
        "macro_f1": float(f1_score(val_labels, predicted, average="macro")),
        "classification_report": classification_report(
            val_labels,
            predicted,
            labels=sorted(id_to_label, key=lambda key: int(key)),
            target_names=[id_to_label[key] for key in sorted(id_to_label, key=lambda key: int(key))],
            output_dict=True,
            zero_division=0,
        ),
    }

    trainer.save_model(str(output_dir))
    tokenizer.save_pretrained(str(output_dir))
    metadata = {
        "base_model": base_model,
        "task": "NLI-factual-verification",
        "checkpoint_label_to_id": label_to_id,
        "dataset_path": str(data_path.resolve()),
        "dataset_type": "synthetic" if "synthetic" in data_path.name else "user_supplied",
        "total_rows": len(rows),
        "train_rows": len(train_rows),
        "validation_rows": len(val_rows),
        "seed": seed,
        "validation_metrics": metrics,
        "limitations": (
            "Template-based synthetic examples are a development smoke test. "
            "The held-out split is not independent of the generator and does not "
            "establish real-world factual verification performance."
        ),
    }
    (output_dir / "training_meta.json").write_text(
        json.dumps(metadata, indent=2), encoding="utf-8"
    )
    print(json.dumps(metrics, indent=2))
    print(f"Saved fine-tuned verifier and provenance to {output_dir}")


if __name__ == "__main__":
    main()
