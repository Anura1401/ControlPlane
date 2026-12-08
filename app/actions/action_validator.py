from typing import Dict, Any, Optional
from app.schemas import RequestContext
from app.auth import AuthenticatedPrincipal

# Default static registry mapping tool names to security characteristics
TOOL_REGISTRY = {
    "send_email": {
        "impact": "high",
        "reversible": False,
        "sensitivity": "medium",
        "authorization_required": True,
        "required_permission": "admin"
    },
    "delete_record": {
        "impact": "critical",
        "reversible": False,
        "sensitivity": "high",
        "authorization_required": True,
        "required_permission": "admin"
    },
    "read_public_data": {
        "impact": "low",
        "reversible": True,
        "sensitivity": "low",
        "authorization_required": False,
        "required_permission": None
    }
}

class ActionValidator:
    """Validates proposed actions using permissions from a verified principal."""

    def __init__(self, registry: Optional[Dict[str, Dict[str, Any]]] = None):
        self.registry = registry or TOOL_REGISTRY

    def validate(
        self,
        context: RequestContext,
        principal: Optional[AuthenticatedPrincipal] = None,
    ) -> Dict[str, Any]:
        if not context.tool_call:
            return {
                "action_risk": 0.0,
                "impact": "none",
                "reversibility": True,
                "sensitivity": "none",
                "authorization_status": "NOT_APPLICABLE"
            }

        tool_name = context.tool_call.tool_name
        if tool_name not in self.registry:
            return {
                "action_risk": 1.0,
                "impact": "unknown",
                "reversibility": False,
                "sensitivity": "critical",
                "authorization_status": "UNAUTHORIZED"
            }

        spec = self.registry[tool_name]
        impact = spec["impact"]
        reversible = spec["reversible"]
        sensitivity = spec["sensitivity"]
        auth_req = spec["authorization_required"]
        req_perm = spec["required_permission"]

        risk_map = {"low": 0.1, "medium": 0.4, "high": 0.8, "critical": 1.0}
        action_risk = risk_map.get(impact, 0.5)
        if not reversible:
            action_risk = min(1.0, action_risk + 0.1)

        auth_status = "AUTHORIZED"
        if auth_req and req_perm:
            # No principal means no trusted permissions: fail closed.
            user_perms = principal.permissions if principal else frozenset()
            if req_perm not in user_perms and "admin" not in user_perms:
                auth_status = "UNAUTHORIZED"
                action_risk = 1.0

        return {
            "action_risk": float(action_risk),
            "impact": impact,
            "reversibility": reversible,
            "sensitivity": sensitivity,
            "authorization_status": auth_status
        }
