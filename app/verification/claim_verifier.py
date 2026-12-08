import re
import time
from typing import List

from app.schemas import ClaimVerificationResult, EvidenceChunk
from app.config import MOCK_ML, VERIFIER_MODEL_ID, DEVICE

_pipeline = None


def get_pipeline():
    global _pipeline
    if _pipeline is None:
        if MOCK_ML:
            _pipeline = "MOCK"
        else:
            try:
                from transformers import pipeline
                device_idx = 0 if DEVICE == "cuda" else -1
                _pipeline = pipeline(
                    "text-classification",
                    model=VERIFIER_MODEL_ID,
                    device=device_idx,
                )
            except Exception as exc:
                print(
                    f"Warning: Failed to load claim verifier {VERIFIER_MODEL_ID}; "
                    f"using explicitly marked heuristic fallback. Error: {exc}"
                )
                _pipeline = "MOCK_FALLBACK"
    return _pipeline


def _prediction_dict(result, model=None) -> dict:
    """Normalize Hugging Face pipeline outputs to one prediction dictionary."""
    prediction = result
    if isinstance(prediction, list):
        if not prediction:
            raise ValueError("NLI pipeline returned no predictions.")
        prediction = prediction[0]
        # Some pipeline configurations return one list per input.
        if isinstance(prediction, list):
            if not prediction:
                raise ValueError("NLI pipeline returned an empty prediction list.")
            prediction = prediction[0]

    if not isinstance(prediction, dict):
        raise TypeError(f"Unexpected NLI output type: {type(prediction).__name__}")

    label = str(prediction.get("label", "")).strip()
    # Resolve generic LABEL_n values using the model's declared class mapping.
    if label.upper().startswith("LABEL_") and model is not None:
        try:
            class_index = int(label.split("_", 1)[1])
            id2label = getattr(getattr(model, "config", None), "id2label", {}) or {}
            label = str(id2label.get(class_index, id2label.get(str(class_index), label)))
        except (TypeError, ValueError):
            pass

    score = float(prediction.get("score", 0.0))
    if not label or not 0.0 <= score <= 1.0:
        raise ValueError("NLI pipeline returned an invalid label or confidence.")
    return {"label": label.lower(), "score": score}


class ClaimVerifier:
    """
    NLI claim verifier. Evidence is the premise and the generated claim is
    the hypothesis. Model output is normalized before mapping to the three
    application verdicts.
    """

    def _mock_verify_pair(self, claim: str, evidence: str) -> tuple:
        claim_clean = claim.lower()
        evidence_clean = evidence.lower()
        claim_nums = re_find_numbers(claim_clean)
        evidence_nums = re_find_numbers(evidence_clean)

        if claim_nums and evidence_nums:
            keywords = ["revenue", "price", "headcount", "acquired", "acquisition", "rate", "year"]
            same_subject = any(k in claim_clean and k in evidence_clean for k in keywords)
            if same_subject and any(num not in evidence_nums for num in claim_nums):
                return "CONTRADICTED", 0.95
            if same_subject and all(num in evidence_nums for num in claim_nums):
                return "SUPPORTED", 0.90

        claim_tokens = set(re_tokenize(claim_clean))
        evidence_tokens = set(re_tokenize(evidence_clean))
        meaningful_claim = {token for token in claim_tokens if len(token) > 3}
        overlap = meaningful_claim.intersection(evidence_tokens)
        if meaningful_claim and len(overlap) / len(meaningful_claim) > 0.6:
            return "SUPPORTED", 0.80
        return "UNKNOWN", 0.50

    def _classify_with_model(self, pipe, claim: str, evidence: str) -> tuple:
        # NLI convention: evidence/premise first, generated claim/hypothesis second.
        result = pipe({"text": evidence, "text_pair": claim})
        prediction = _prediction_dict(result, getattr(pipe, "model", None))
        label = prediction["label"]
        if "entail" in label or "support" in label:
            verdict = "SUPPORTED"
        elif "contradict" in label or "refut" in label:
            verdict = "CONTRADICTED"
        elif "neutral" in label or "unknown" in label:
            verdict = "UNKNOWN"
        else:
            raise ValueError(f"Unrecognized NLI class label: {label}")
        return verdict, prediction["score"]

    def verify_claim(self, claim: str, evidence_list: List[EvidenceChunk]) -> ClaimVerificationResult:
        if not evidence_list:
            return ClaimVerificationResult(
                claim_id="",
                claim=claim,
                evidence=[],
                retrieval_status="NONE",
                verdict="UNKNOWN",
                confidence=0.5,
                verification_method="no_evidence",
            )

        pipe = get_pipeline()
        results = []
        methods = set()
        for chunk in evidence_list:
            if pipe in ("MOCK", "MOCK_FALLBACK"):
                verdict, confidence = self._mock_verify_pair(claim, chunk.text)
                if pipe == "MOCK_FALLBACK":
                    confidence = min(confidence, 0.60)
                methods.add("mock_heuristic" if pipe == "MOCK" else "heuristic_fallback")
            else:
                try:
                    verdict, confidence = self._classify_with_model(pipe, claim, chunk.text)
                    methods.add("nli_model")
                except Exception as exc:
                    # Keep the fallback explicit and conservative; never report it as model inference.
                    print(f"Warning: NLI inference failed; using heuristic fallback: {exc}")
                    verdict, confidence = self._mock_verify_pair(claim, chunk.text)
                    confidence = min(confidence, 0.60)
                    methods.add("heuristic_fallback")
            results.append((verdict, confidence, chunk))

        contradictions = [item for item in results if item[0] == "CONTRADICTED"]
        supported = [item for item in results if item[0] == "SUPPORTED"]
        if contradictions:
            verdict, confidence, _ = max(contradictions, key=lambda item: item[1])
        elif supported:
            verdict, confidence, _ = max(supported, key=lambda item: item[1])
        else:
            verdict, confidence = "UNKNOWN", max(
                (item[1] for item in results), default=0.5
            )

        return ClaimVerificationResult(
            claim_id="",
            claim=claim,
            evidence=evidence_list,
            retrieval_status="FOUND",
            verdict=verdict,
            confidence=confidence,
            verification_method=(next(iter(methods)) if len(methods) == 1 else "mixed"),
        )


def re_find_numbers(text: str) -> list:
    return re.findall(r"\$?\b\d+[\d,.]*[kmb]?\b", text)


def re_tokenize(text: str) -> list:
    return re.findall(r"\b\w{3,}\b", text)
