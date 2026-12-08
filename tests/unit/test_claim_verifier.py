from types import SimpleNamespace

import app.verification.claim_verifier as verifier_module
from app.schemas import EvidenceChunk


class FakeNliPipeline:
    def __init__(self, output, id2label=None):
        self.output = output
        self.model = SimpleNamespace(
            config=SimpleNamespace(id2label=id2label or {})
        )
        self.calls = []

    def __call__(self, payload):
        self.calls.append(payload)
        return self.output


def _evidence():
    return [EvidenceChunk(
        document_id="finance.txt",
        chunk_id="chunk_1",
        text="Company X revenue was $10B in 2025.",
        similarity=0.91,
    )]


def test_huggingface_list_output_maps_entailment(monkeypatch):
    fake = FakeNliPipeline([{"label": "entailment", "score": 0.97}])
    monkeypatch.setattr(verifier_module, "get_pipeline", lambda: fake)

    result = verifier_module.ClaimVerifier().verify_claim(
        "Company X revenue was $10B in 2025.", _evidence()
    )

    assert result.verdict == "SUPPORTED"
    assert result.confidence == 0.97
    assert fake.calls[0]["text"] == _evidence()[0].text
    assert fake.calls[0]["text_pair"] == "Company X revenue was $10B in 2025."


def test_generic_label_is_resolved_using_model_config(monkeypatch):
    fake = FakeNliPipeline(
        [{"label": "LABEL_2", "score": 0.88}],
        id2label={0: "contradiction", 1: "neutral", 2: "entailment"},
    )
    monkeypatch.setattr(verifier_module, "get_pipeline", lambda: fake)

    result = verifier_module.ClaimVerifier().verify_claim("Claim", _evidence())
    assert result.verdict == "SUPPORTED"


def test_nested_pipeline_output_is_normalized(monkeypatch):
    fake = FakeNliPipeline([[{"label": "contradiction", "score": 0.93}]])
    monkeypatch.setattr(verifier_module, "get_pipeline", lambda: fake)

    result = verifier_module.ClaimVerifier().verify_claim("Claim", _evidence())
    assert result.verdict == "CONTRADICTED"


def test_verification_method_is_preserved_in_result(monkeypatch):
    fake = FakeNliPipeline([{"label": "entailment", "score": 0.97}])
    monkeypatch.setattr(verifier_module, "get_pipeline", lambda: fake)

    result = verifier_module.ClaimVerifier().verify_claim(
        "Company X revenue was $10B in 2025.", _evidence()
    )

    assert result.verification_method == "nli_model"


def test_no_evidence_records_verification_method():
    from app.verification.claim_verifier import ClaimVerifier

    result = ClaimVerifier().verify_claim("A claim without evidence", [])

    assert result.verdict == "UNKNOWN"
    assert result.verification_method == "no_evidence"
