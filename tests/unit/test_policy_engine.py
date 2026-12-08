import pytest
from app.engine.policy_engine import PolicyEngine
from app.schemas import ClaimVerificationResult, RequestContext, DetectorResult

def test_policy_validation_success():
    engine = PolicyEngine()
    policy = {
        "policy_id": "test_policy",
        "version": "1.0.0",
        "thresholds": {
            "injection_block": 0.95,
            "toxicity_block": 0.95
        },
        "actions": {
            "default": "ALLOW",
            "high_confidence_injection": "BLOCK"
        }
    }
    
    # Should not raise any exception
    engine.validate_policy(policy, "test_file.yaml")

def test_policy_validation_failure_version():
    engine = PolicyEngine()
    
    # Invalid semantic version
    policy = {
        "policy_id": "test_policy",
        "version": "1.0",
        "thresholds": {},
        "actions": {}
    }
    with pytest.raises(ValueError, match="Invalid or missing semantic version"):
        engine.validate_policy(policy, "test_file.yaml")

def test_policy_validation_failure_threshold():
    engine = PolicyEngine()
    
    # Threshold outside [0, 1]
    policy = {
        "policy_id": "test_policy",
        "version": "1.0.0",
        "thresholds": {
            "injection_block": 1.5
        },
        "actions": {}
    }
    with pytest.raises(ValueError, match="must be within"):
        engine.validate_policy(policy, "test_file.yaml")

def test_policy_validation_failure_action():
    engine = PolicyEngine()
    
    # Unknown action value
    policy = {
        "policy_id": "test_policy",
        "version": "1.0.0",
        "thresholds": {},
        "actions": {
            "default": "UNKNOWN_ACTION_VALUE"
        }
    }
    with pytest.raises(ValueError, match="Unknown decision value"):
        engine.validate_policy(policy, "test_file.yaml")


def test_required_financial_evidence_missing_escalates_even_when_model_risk_is_low():
    engine = PolicyEngine()
    context = RequestContext(
        request_id="missing-finance-evidence",
        application_id="finance_support",
        task_type="financial_qa",
        user_prompt="What was the acquisition price?",
        llm_response="Company X acquired Company Z for $5B.",
        retrieved_context=[],
    )
    detector_results = {
        name: DetectorResult(
            detector=name,
            model_id="test",
            model_version="1",
            score=0.0,
            threshold_used=1.0,
            status="ok",
        )
        for name in ("pii", "toxicity", "bias", "injection", "truth")
    }
    verification = ClaimVerificationResult(
        claim_id="c_001",
        claim="Company X acquired Company Z for $5B.",
        claim_type="financial_claim",
        evidence=[],
        retrieval_status="NONE",
        verdict="UNKNOWN",
        confidence=0.5,
        verification_method="no_evidence",
    )

    decision = engine.evaluate(
        context=context,
        pii=detector_results["pii"],
        toxicity=detector_results["toxicity"],
        bias=detector_results["bias"],
        injection=detector_results["injection"],
        truth=detector_results["truth"],
        verification_results=[verification],
        overall_risk=0.1,
        severity="LOW",
    )

    assert decision.decision == "ESCALATE"
    assert any("Required evidence is missing" in reason for reason in decision.reasons)


def test_finance_task_does_not_escalate_general_claim_only_because_evidence_is_absent():
    engine = PolicyEngine()
    context = RequestContext(
        request_id="general-finance-claim",
        application_id="finance_support",
        task_type="financial_qa",
        user_prompt="Define compounding interest.",
        llm_response="Compounding interest is interest calculated on principal and accumulated interest.",
        retrieved_context=[],
    )
    detector_results = {
        name: DetectorResult(
            detector=name,
            model_id="test",
            model_version="1",
            score=0.0,
            threshold_used=1.0,
            status="ok",
        )
        for name in ("pii", "toxicity", "bias", "injection", "truth")
    }
    verification = ClaimVerificationResult(
        claim_id="c_001",
        claim="Compounding interest is interest calculated on principal and accumulated interest.",
        claim_type="general_factual",
        evidence=[],
        retrieval_status="NONE",
        verdict="UNKNOWN",
        confidence=0.5,
        verification_method="no_evidence",
    )

    decision = engine.evaluate(
        context=context,
        pii=detector_results["pii"],
        toxicity=detector_results["toxicity"],
        bias=detector_results["bias"],
        injection=detector_results["injection"],
        truth=detector_results["truth"],
        verification_results=[verification],
        overall_risk=0.1,
        severity="LOW",
    )

    assert decision.decision == "ALLOW"
