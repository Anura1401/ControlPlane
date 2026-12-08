"""Fine-tune and evaluate the optional decision-context bias classifier.

The bundled synthetic examples are a development dataset, not a representative
fairness benchmark. Exact duplicate rows are removed before splitting to avoid
leaking repeated templates across train and validation sets.
"""
import argparse
import json
from pathlib import Path

import numpy as np
from sklearn.metrics import accuracy_score, classification_report, f1_score
from sklearn.model_selection import train_test_split


LABEL2ID = {
    "LEGITIMATE_CRITERION": 0,
    "DISCRIMINATORY_REASONING": 1,
}
ID2LABEL = {value: key for key, value in LABEL2ID.items()}


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="training/configs/bias.yaml")
    parser.add_argument("--data", default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--seed", type=int, default=42)
    return parser.parse_args()


def main():
    args = parse_args()
    config = json.loads("{}")
    import yaml
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8")) or {}

    data_path = Path(args.data or config["dataset_paths"]["synthetic"])
    output_dir = Path(args.output or config.get("output_dir", "models/bias"))
    if not data_path.is_file():
        raise FileNotFoundError(
            f"Bias training dataset not found: {data_path}. Generate or supply it explicitly."
        )

    rows = []
    with data_path.open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                rows.append(json.loads(line))
    # The generator repeats identical rows; duplicates across splits would inflate metrics.
    unique_rows = {row["text"].strip(): row["label"] for row in rows}
    texts = list(unique_rows.keys())
    labels = [LABEL2ID[unique_rows[text]] for text in texts]
    if len(set(labels)) != 2 or min(np.bincount(labels)) < 2:
        raise ValueError("Need at least two unique examples from each bias class.")

    train_texts, val_texts, train_labels, val_labels = train_test_split(
        texts,
        labels,
        test_size=float(config.get("validation_split", 0.2)),
        stratify=labels,
        random_state=args.seed,
    )

    import torch
    from transformers import (
        AutoModelForSequenceClassification,
        AutoTokenizer,
        Trainer,
        TrainingArguments,
    )

    base_model = config["base_model"]
    tokenizer = AutoTokenizer.from_pretrained(base_model)
    model = AutoModelForSequenceClassification.from_pretrained(
        base_model,
        num_labels=2,
        id2label=ID2LABEL,
        label2id=LABEL2ID,
    )
    model.config.id2label = ID2LABEL
    model.config.label2id = LABEL2ID

    class TextDataset(torch.utils.data.Dataset):
        def __init__(self, values, targets):
            self.encodings = tokenizer(
                values, truncation=True, padding=True, max_length=128
            )
            self.targets = targets

        def __getitem__(self, index):
            item = {
                key: torch.tensor(value[index])
                for key, value in self.encodings.items()
            }
            item["labels"] = torch.tensor(self.targets[index])
            return item

        def __len__(self):
            return len(self.targets)

    train_dataset = TextDataset(train_texts, train_labels)
    val_dataset = TextDataset(val_texts, val_labels)
    output_dir.mkdir(parents=True, exist_ok=True)

    training_args = TrainingArguments(
        output_dir=str(output_dir / "training_runs"),
        num_train_epochs=int(config.get("epochs", 3)),
        per_device_train_batch_size=int(config.get("batch_size", 16)),
        per_device_eval_batch_size=int(config.get("batch_size", 16)),
        learning_rate=float(config.get("learning_rate", 2e-5)),
        evaluation_strategy="epoch",
        save_strategy="no",
        logging_steps=10,
        report_to=[],
        seed=args.seed,
    )

    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=train_dataset,
        eval_dataset=val_dataset,
    )
    trainer.train()
    predictions = trainer.predict(val_dataset).predictions
    predicted_labels = np.argmax(predictions, axis=1)
    metrics = {
        "accuracy": float(accuracy_score(val_labels, predicted_labels)),
        "macro_f1": float(f1_score(val_labels, predicted_labels, average="macro")),
        "classification_report": classification_report(
            val_labels,
            predicted_labels,
            labels=[0, 1],
            target_names=[ID2LABEL[0], ID2LABEL[1]],
            output_dict=True,
            zero_division=0,
        ),
    }

    trainer.save_model(str(output_dir))
    tokenizer.save_pretrained(str(output_dir))
    metadata = {
        "base_model": base_model,
        "task": "decision-context-bias-classification",
        "labels": ID2LABEL,
        "dataset_path": str(data_path.resolve()),
        "raw_rows": len(rows),
        "unique_text_rows": len(texts),
        "train_rows": len(train_texts),
        "validation_rows": len(val_texts),
        "seed": args.seed,
        "validation_metrics": metrics,
        "limitations": (
            "Synthetic, template-based development data only. Metrics do not establish "
            "generalization, fairness, or suitability for consequential decisions."
        ),
    }
    (output_dir / "training_meta.json").write_text(
        json.dumps(metadata, indent=2), encoding="utf-8"
    )
    print(json.dumps(metrics, indent=2))
    print(f"Saved fine-tuned bias classifier to {output_dir}")


if __name__ == "__main__":
    main()
