from app.actions.action_validator import ActionValidator
from app.auth import AuthenticatedPrincipal
from app.schemas import RequestContext, ToolCall


def make_context(tool_name="delete_record"):
    return RequestContext(
        request_id="authz-test",
        application_id="default",
        task_type="general_qa",
        user_prompt="Test action authorization",
        tool_call=ToolCall(tool_name=tool_name, arguments={"id": "123"}),
    )


def test_protected_action_denied_without_principal():
    result = ActionValidator().validate(make_context(), principal=None)
    assert result["authorization_status"] == "UNAUTHORIZED"
    assert result["action_risk"] == 1.0


def test_protected_action_denied_without_required_permission():
    principal = AuthenticatedPrincipal(
        user_id="ordinary-user",
        permissions=frozenset({"records:read"}),
        roles=frozenset({"user"}),
    )
    result = ActionValidator().validate(make_context(), principal=principal)
    assert result["authorization_status"] == "UNAUTHORIZED"


def test_protected_action_allowed_with_required_permission():
    principal = AuthenticatedPrincipal(
        user_id="admin-user",
        permissions=frozenset({"admin"}),
        roles=frozenset({"admin"}),
    )
    result = ActionValidator().validate(make_context(), principal=principal)
    assert result["authorization_status"] == "AUTHORIZED"


def test_public_action_does_not_require_admin():
    principal = AuthenticatedPrincipal(
        user_id="ordinary-user",
        permissions=frozenset(),
        roles=frozenset({"user"}),
    )
    result = ActionValidator().validate(make_context("read_public_data"), principal)
    assert result["authorization_status"] == "AUTHORIZED"
