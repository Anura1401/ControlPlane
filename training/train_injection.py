"""Record the status of the prompt-injection model training workflow.

The application currently uses the published ProtectAI checkpoint for inference.
This repository does not yet contain a labelled injection dataset or a fine-tuning
pipeline, so this script deliberately does not claim to train or evaluate it.
"""
import json
from pathlib import Path

MODEL_ID = "protectai/deberta-v3-base-prompt-injection-v2"


def main():
    output_dir = Path("models/injection")
    output_dir.mkdir(parents=True, exist_ok=True)

    metadata = {
        "model_id": MODEL_ID,
        "task": "prompt-injection-binary-classification",
        "training_status": "not_implemented",
        "inference_checkpoint": "published_pretrained_checkpoint",
        "fine_tuned": False,
        "metrics": None,
        "limitations": [
            "No project-specific labelled prompt-injection training dataset is configured.",
            "No fine-tuning or held-out evaluation is performed by this script.",
            "Do not report validation metrics for this project-specific model.",
        ],
    }
    metadata_path = output_dir / "training_meta.json"
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    print("No prompt-injection training was performed.")
    print(f"Recorded honest training status at {metadata_path}")
    print("The runtime checkpoint is a published pretrained model, not a model trained here.")


if __name__ == "__main__":
    main()
