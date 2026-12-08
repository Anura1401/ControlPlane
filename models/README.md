# ControlPlane Model Registry

This directory contains model configuration and local model artifacts.

## Registered components

1. **PII detection** — `iiiorg/piiranha-v1-detect-personal-information`
2. **Toxicity detection** — `unitary/toxic-bert`
3. **Prompt-injection detection** — `protectai/deberta-v3-base-prompt-injection-v2`
4. **Decision-context bias classification** — an optional fine-tuned local checkpoint in `models/bias`
5. **Claim verification** — `MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli`
6. **Embeddings** — `BAAI/bge-base-en-v1.5`
7. **Risk classifier** — a locally trained calibrated binary classifier in `app/engine/risk_calibrator.joblib`

See `registry.json` for model tasks and identifiers.

## Important model limitations

- The generic `distilbert-base-uncased` checkpoint is **not** a bias classifier. ControlPlane will use its explicitly labelled rule fallback unless a fine-tuned classifier is trained and configured.
- The bundled bias and risk training examples are synthetic development data. Metrics on those examples demonstrate pipeline mechanics only; they do not establish real-world accuracy, fairness, or safety.
- The risk classifier must be evaluated on an independent labelled dataset before making performance claims. Use `training/evaluate.py --csv <independent-test.csv>`.
- Runtime rule/mock fallbacks are labelled as such in detector and claim-verification results. Do not describe fallback output as a pretrained-model prediction.
- Model identifiers and revisions should be pinned for reproducible experiments before publishing results.
