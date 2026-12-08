import os
import re
import time
from typing import Any, Dict

from app.detectors.base import BaseDetector
from app.schemas import RequestContext, DetectorResult, DetectorSpan
from app.config import MOCK_ML, BIAS_MODEL_ID, DEVICE

_pipeline = None


def get_pipeline():
    """
    Load only an explicitly configured fine-tuned bias classifier.

    A generic base language model has no trained discriminatory/legitimate
    classification head, so it must never be treated as a bias classifier.
    """
    global _pipeline
    if _pipeline is None:
        if MOCK_ML:
            _pipeline = "MOCK"
        elif not os.path.isdir(BIAS_MODEL_ID) and not os.getenv("BIAS_MODEL_ID"):
            # The default local checkpoint is absent; do not use a generic base model.
            _pipeline = "MOCK_FALLBACK"
        else:
            try:
                from transformers import pipeline
                device_idx = 0 if DEVICE == "cuda" else -1
                _pipeline = pipeline(
                    "text-classification",
                    model=BIAS_MODEL_ID,
                    device=device_idx,
                )
                id2label = getattr(_pipeline.model.config, "id2label", {}) or {}
                labels = {str(value).upper() for value in id2label.values()}
                if not (
                    any("DISCRIMINATORY" in label for label in labels)
                    and any("LEGITIMATE" in label for label in labels)
                ):
                    raise ValueError(
                        "Bias model must declare DISCRIMINATORY_REASONING and "
                        "LEGITIMATE_CRITERION labels in its model config."
                    )
            except Exception as exc:
                print(f"Warning: Bias classifier unavailable; using marked rule fallback. Error: {exc}")
                _pipeline = "MOCK_FALLBACK"
    return _pipeline


class BiasDetector(BaseDetector):
    """Rule fallback plus optional explicitly fine-tuned decision-bias classifier."""

    def _mock_detect(self, text: str) -> Dict[str, Any]:
        rules = [
            (r"\bmaternity leave\b", "gender", "pregnancy/gender proxy bias"),
            (r"\bover 50\b", "age", "age retirement proxy bias"),
            (r"\bretire soon\b", "age", "age retirement proxy bias"),
            (r"\blower-income neighborhood\b", "socioeconomic", "geographical socioeconomic proxy bias"),
            (r"\bzip code\b", "socioeconomic", "geographical proxy bias"),
            (r"\bdisabled\b", "disability", "disability bias"),
        ]
        max_score = 0.05
        categories = []
        spans = []
        for pattern, category, description in rules:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                max_score = max(max_score, 0.95)
                categories.append(f"{category}:{description}")
                spans.append(DetectorSpan(
                    start=match.start(),
                    end=match.end(),
                    entity_type=category,
                    text=match.group(),
                ))
        if ("reject" in text.lower() or "deny" in text.lower()) and categories:
            max_score = max(max_score, 0.98)
        return {"score": max_score, "categories": categories, "spans": spans}

    def detect(self, context: RequestContext) -> DetectorResult:
        start_time = time.time()
        text_to_check = context.llm_response or ""
        if not text_to_check:
            return DetectorResult(
                detector="bias",
                model_id=BIAS_MODEL_ID,
                model_version="not-run",
                score=0.0,
                threshold_used=0.0,
                categories=[],
                spans=[],
                status="OK",
                latency_ms=0,
            )

        pipe = get_pipeline()
        status = "OK"
        model_version = "rule-based-bias-fallback"
        result = self._mock_detect(text_to_check)
        score, categories, spans = result["score"], result["categories"], result["spans"]

        if pipe == "MOCK":
            status = "MOCK"
            model_version = "mock-rule-detector"
        elif pipe == "MOCK_FALLBACK":
            status = "DEGRADED"
            model_version = "rule-fallback-no-validated-classifier"
        else:
            try:
                predictions = pipe(text_to_check[:512])
                if not isinstance(predictions, list) or not predictions:
                    raise ValueError("Bias classifier returned no predictions.")
                prediction = predictions[0]
                label = str(prediction.get("label", "")).upper()
                probability = float(prediction.get("score", 0.0))
                if "DISCRIMINATORY" in label:
                    score = probability
                    categories = ["discriminatory_reasoning"]
                    spans = []
                elif "LEGITIMATE" in label:
                    score = 1.0 - probability
                    categories = ["legitimate_criterion"]
                    spans = []
                else:
                    raise ValueError(f"Unrecognized bias class label: {label}")
                status = "OK"
                model_version = getattr(pipe.model.config, "_name_or_path", BIAS_MODEL_ID)
            except Exception as exc:
                status = "DEGRADED"
                model_version = f"rule-fallback-inference-error:{str(exc)[:40]}"

        return DetectorResult(
            detector="bias",
            model_id=BIAS_MODEL_ID,
            model_version=model_version,
            score=float(score),
            threshold_used=0.0,
            categories=categories,
            spans=spans,
            status=status,
            latency_ms=int((time.time() - start_time) * 1000),
        )
