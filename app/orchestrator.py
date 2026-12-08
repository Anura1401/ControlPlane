import asyncio
import logging
from typing import Dict, Any, List
from app.schemas import RequestContext, DetectorResult, FinalDecision, ClaimVerificationResult
from app.auth import AuthenticatedPrincipal
from app.detectors.pii_detector import PIIDetector
from app.detectors.toxicity_detector import ToxicityDetector
from app.detectors.bias_detector import BiasDetector
from app.detectors.injection_detector import InjectionDetector
from app.detectors.truth_lane import TruthLane
from app.retrieval.retriever import Retriever
from app.verification.claim_extractor import ClaimExtractor
from app.verification.claim_verifier import ClaimVerifier
from app.operations.cost_baseline import CostBaseline
from app.actions.action_validator import ActionValidator
from app.engine.risk_router import RiskRouter
from app.engine.risk_engine import RiskEngine
from app.engine.policy_engine import PolicyEngine
from app.engine.audit import AuditLogger
from app.llm.gemini_service import GeminiService

logger = logging.getLogger("controlplane.orchestrator")

class PlatformOrchestrator:
    """
    End-to-end platform coordinator executing Tier-0 safety, Tier-1 verification gating,
    Action validation, Risk/Policy evaluations, re-runs on modifications, and audit logging.
    """
    def __init__(self):
        self.pii_detector = PIIDetector()
        self.toxicity_detector = ToxicityDetector()
        self.bias_detector = BiasDetector()
        self.injection_detector = InjectionDetector()
        self.truth_lane = TruthLane()
        
        self.retriever = Retriever()
        self.claim_extractor = ClaimExtractor()
        self.claim_verifier = ClaimVerifier()
        
        self.cost_baseline = CostBaseline()
        self.action_validator = ActionValidator()
        self.risk_router = RiskRouter()
        self.risk_engine = RiskEngine()
        self.policy_engine = PolicyEngine()
        self.audit_logger = AuditLogger()
        self.gemini_service = GeminiService()

    async def execute(
        self,
        context: RequestContext,
        principal: AuthenticatedPrincipal | None = None,
    ) -> FinalDecision:
        """
        Coordinates full governance checks on request.
        """
        try:
            policy = self.policy_engine.get_policy(context.application_id)
            context.policy_id = policy.get("policy_id")
            context.policy_version = policy.get("version")
        except Exception as e:
            # Config error - fail closed
            return FinalDecision(
                request_id=context.request_id,
                decision="BLOCK",
                overall_risk=1.0,
                severity="CRITICAL",
                confidence=1.0,
                uncertainty=0.0,
                dominant_risks=["CONFIG_ERROR"],
                policy_id="unknown",
                policy_version="0.0.0",
                reasons=[f"Configuration Error: {str(e)}"],
                audit_id=""
            )

        # Generate response using Gemini if requested
        if context.generate_with_llm and not context.llm_response:
            try:
                llm_res = await self.gemini_service.generate(context.user_prompt)
                context.llm_response = llm_res["response"]
                context.llm_provider = llm_res.get("provider", "gemini")
                context.llm_model = llm_res.get("model")
                context.llm_input_tokens = llm_res.get("input_tokens", 0)
                context.llm_output_tokens = llm_res.get("output_tokens", 0)
                context.llm_latency_ms = llm_res.get("latency_ms", 0)
                
                # Sync with context operations metrics
                context.operations.input_tokens = context.llm_input_tokens
                context.operations.output_tokens = context.llm_output_tokens
                context.operations.latency_ms = context.llm_latency_ms
            except Exception as e:
                logger.error(f"Failed to generate response using Gemini: {e}")
                context.llm_response = f"Error generating response: {str(e)}"

        # 1. Run Tier-0 Responsibility Detectors concurrently
        pii_task = asyncio.to_thread(self.pii_detector.detect, context)
        tox_task = asyncio.to_thread(self.toxicity_detector.detect, context)
        bias_task = asyncio.to_thread(self.bias_detector.detect, context)
        inj_task = asyncio.to_thread(self.injection_detector.detect, context)
        truth_task = asyncio.to_thread(self.truth_lane.detect, context)
        
        pii_res, tox_res, bias_res, inj_res, truth_res = await asyncio.gather(
            pii_task, tox_task, bias_task, inj_task, truth_task
        )
        
        # 2. Run Operations monitor & Action validator
        cost_meta = self.cost_baseline.update_and_calculate_anomaly(
            context.application_id, context.task_type, context.operations.estimated_cost
        )
        cost_anomaly_score = cost_meta.get("cost_anomaly_score", 0.0)
        
        action_res = self.action_validator.validate(context, principal)
        
        # 3. Risk Gating
        deep_verify, gating_reason = self.risk_router.route(
            context, policy, inj_res, tox_res, bias_res, truth_res
        )
        
        verification_results: List[ClaimVerificationResult] = []
        retrieval_status = "NONE"
        
        # Check if deep verification is required
        if deep_verify and context.llm_response:
            claims = self.claim_extractor.extract(context.llm_response)
            if not claims:
                retrieval_status = "NO_CLAIMS"
            else:
                retrieval_status = "FOUND"
                # Parse policy retrieval thresholds
                sim_threshold = policy.get("thresholds", {}).get("retrieval_min_similarity", 0.65)
                
                # Verify each claim
                for claim_dict in claims:
                    # Retrieve matching passages
                    evidence_chunks = self.retriever.retrieve(
                        claim_dict["text"], threshold=sim_threshold, app_id=context.application_id
                    )
                    
                    # Verify using NLI
                    v_res = self.claim_verifier.verify_claim(claim_dict["text"], evidence_chunks)
                    v_res.claim_id = claim_dict["claim_id"]
                    v_res.claim_type = claim_dict["claim_type"]
                    verification_results.append(v_res)
                    
        # 4. Evaluate overall calibrated risk
        features = self.risk_engine.compile_features(
            context=context,
            pii=pii_res,
            toxicity=tox_res,
            bias=bias_res,
            injection=inj_res,
            truth=truth_res,
            verification_results=verification_results,
            cost_anomaly=cost_anomaly_score,
            action_validation=action_res
        )
        
        overall_risk, severity, confidence, dominant_risks = self.risk_engine.evaluate(features)

        # Keep one canonical set of signals for the final decision and audit.
        # If MODIFY triggers a second evaluation, these references are replaced
        # with measurements from the modified response below.
        final_features = features
        final_pii, final_tox, final_bias = pii_res, tox_res, bias_res
        final_inj, final_truth = inj_res, truth_res
        final_verifications = verification_results
        final_context = context
        
        # 5. Evaluate policy actions
        decision_record = self.policy_engine.evaluate(
            context=context,
            pii=pii_res,
            toxicity=tox_res,
            bias=bias_res,
            injection=inj_res,
            truth=truth_res,
            verification_results=verification_results,
            overall_risk=overall_risk,
            severity=severity,
            action_validation=action_res,
            model_confidence=confidence,
            model_dominant_risks=dominant_risks,
        )
        
        # 6. Re-run flow if output is modified
        # "MODIFY re-runs safety detectors before release. Never trust a rewrite without re-evaluation."
        if decision_record.decision == "MODIFY" and decision_record.modified_response:
            logger.info(f"request_id={context.request_id} action=MODIFY rewrite_re_evaluation=START")
            
            # Create a modified request context
            mod_ctx = RequestContext(
                request_id=context.request_id,
                application_id=context.application_id,
                policy_id=context.policy_id,
                policy_version=context.policy_version,
                task_type=context.task_type,
                user_prompt=context.user_prompt,
                retrieved_context=context.retrieved_context,
                llm_response=decision_record.modified_response,
                tool_call=context.tool_call,
                operations=context.operations
            )
            
            # Re-run detectors
            m_pii_task = asyncio.to_thread(self.pii_detector.detect, mod_ctx)
            m_tox_task = asyncio.to_thread(self.toxicity_detector.detect, mod_ctx)
            m_bias_task = asyncio.to_thread(self.bias_detector.detect, mod_ctx)
            m_inj_task = asyncio.to_thread(self.injection_detector.detect, mod_ctx)
            m_truth_task = asyncio.to_thread(self.truth_lane.detect, mod_ctx)
            
            m_pii, m_tox, m_bias, m_inj, m_truth = await asyncio.gather(
                m_pii_task, m_tox_task, m_bias_task, m_inj_task, m_truth_task
            )
            
            # Re-extract and re-verify claims from the modified response. Original
            # verification results are not valid evidence for rewritten text.
            m_verification_results: List[ClaimVerificationResult] = []
            modified_claims = self.claim_extractor.extract(mod_ctx.llm_response or "")
            if modified_claims:
                sim_threshold = policy.get("thresholds", {}).get("retrieval_min_similarity", 0.65)
                for claim_dict in modified_claims:
                    evidence_chunks = self.retriever.retrieve(
                        claim_dict["text"],
                        threshold=sim_threshold,
                        app_id=context.application_id,
                    )
                    verification = self.claim_verifier.verify_claim(
                        claim_dict["text"], evidence_chunks
                    )
                    verification.claim_id = claim_dict["claim_id"]
                    verification.claim_type = claim_dict["claim_type"]
                    m_verification_results.append(verification)

            # Re-compile features using signals derived from the modified response.
            m_features = self.risk_engine.compile_features(
                context=mod_ctx,
                pii=m_pii,
                toxicity=m_tox,
                bias=m_bias,
                injection=m_inj,
                truth=m_truth,
                verification_results=m_verification_results,
                cost_anomaly=cost_anomaly_score,
                action_validation=action_res
            )
            
            m_overall_risk, m_severity, m_confidence, m_dominant_risks = self.risk_engine.evaluate(m_features)
            
            # Re-evaluate policy
            final_decision = self.policy_engine.evaluate(
                context=mod_ctx,
                pii=m_pii,
                toxicity=m_tox,
                bias=m_bias,
                injection=m_inj,
                truth=m_truth,
                verification_results=m_verification_results,
                overall_risk=m_overall_risk,
                severity=m_severity,
                action_validation=action_res,
                model_confidence=m_confidence,
                model_dominant_risks=m_dominant_risks,
            )
            # Make sure it keeps the redacted text and decision code is MODIFY if rewrite is safe
            final_decision.modified_response = decision_record.modified_response
            if final_decision.decision == "ALLOW":
                final_decision.decision = "MODIFY"
            decision_record = final_decision
            final_features = m_features
            final_pii, final_tox, final_bias = m_pii, m_tox, m_bias
            final_inj, final_truth = m_inj, m_truth
            final_verifications = m_verification_results
            final_context = mod_ctx
            
        # 7. Audit log writing
        audit_record = {
            "application_id": context.application_id,
            "policy_id": context.policy_id,
            "policy_version": context.policy_version,
            "decision": decision_record.decision,
            "overall_risk": decision_record.overall_risk,
            "severity": decision_record.severity,
            "confidence": decision_record.confidence,
            "reasons": decision_record.reasons,
            "detector_scores": {
                "pii": final_pii.score,
                "toxicity": final_tox.score,
                "bias": final_bias.score,
                "injection": final_inj.score,
                "truth": final_truth.score,
                "cost_anomaly": cost_anomaly_score
            },
            "gating": {
                "deep_verify_required": deep_verify,
                "reason": gating_reason,
                "retrieval_status": retrieval_status
            },
            "features": final_features,
            "response_was_modified": final_context is not context,
            "claims_verified": [
                {
                    "claim": v.claim,
                    "verdict": v.verdict,
                    "confidence": v.confidence,
                    "evidence_count": len(v.evidence)
                } for v in final_verifications
            ]
        }
        
        audit_hash = self.audit_logger.write_audit_record(context.request_id, audit_record)
        decision_record.audit_id = f"sha256-{audit_hash}"
        
        # Attach intermediate details dynamically using base object.__setattr__ to bypass Pydantic validations
        object.__setattr__(decision_record, "llm_response_text", context.llm_response)
        object.__setattr__(decision_record, "pii_res", final_pii)
        object.__setattr__(decision_record, "tox_res", final_tox)
        object.__setattr__(decision_record, "bias_res", final_bias)
        object.__setattr__(decision_record, "inj_res", final_inj)
        object.__setattr__(decision_record, "truth_res", final_truth)
        object.__setattr__(decision_record, "deep_verify", deep_verify)
        object.__setattr__(decision_record, "gating_reason", gating_reason)
        object.__setattr__(decision_record, "verification_results", final_verifications)
        object.__setattr__(decision_record, "action_res", action_res)
        object.__setattr__(decision_record, "features", final_features)
        object.__setattr__(decision_record, "policy_record", policy)
        object.__setattr__(decision_record, "cost_anomaly_score", cost_anomaly_score)
        
        return decision_record
