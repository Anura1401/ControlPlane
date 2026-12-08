from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def auth_headers(monkeypatch):
    # Generate an ephemeral test-only key. No private signing key belongs in the app.
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    monkeypatch.setenv("JWT_PUBLIC_KEY", public_pem)
    monkeypatch.setenv("JWT_ISSUER", "controlplane-tests")
    monkeypatch.setenv("JWT_AUDIENCE", "controlplane-api")
    token = jwt.encode(
        {
            "sub": "test-user",
            "iss": "controlplane-tests",
            "aud": "controlplane-api",
            "iat": datetime.now(timezone.utc),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            "permissions": [],
            "roles": ["user"],
        },
        private_pem,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def test_apiv1_requires_authentication():
    with TestClient(app) as client:
        response = client.post("/api/v1/evaluate", json={
            "application_id": "default",
            "policy_id": "default",
            "user_prompt": "Hello",
            "llm_response": "Hello there",
        })
        assert response.status_code == 401


def test_apiv1_evaluate_external_response_allow(auth_headers):
    with TestClient(app) as client:
        payload = {
            "application_id": "finance_support",
            "policy_id": "Finance-v2",
            "user_prompt": "Define compounding interest.",
            "llm_response": "Compounding interest is interest calculated on the initial principal and accumulated interest.",
            "generate_with_llm": False
        }
        response = client.post("/api/v1/evaluate", json=payload, headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["decision"] == "ALLOW"
        assert data["application_id"] == "finance_support"
        assert data["policy_id"] == "finance_v1"
        assert "compounding interest" in data["final_response"].lower()


def test_apiv1_evaluate_external_response_redact(auth_headers):
    with TestClient(app) as client:
        payload = {
            "application_id": "default",
            "policy_id": "default",
            "user_prompt": "How do I dispute my invoice?",
            "llm_response": "Please email dispute-desk_99@billing-support.net to request review.",
            "generate_with_llm": False
        }
        response = client.post("/api/v1/evaluate", json=payload, headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["decision"] == "MODIFY"
        assert "[REDACTED_EMAIL]" in data["final_response"]


def test_apiv1_evaluate_gemini_generation(auth_headers):
    with TestClient(app) as client:
        payload = {
            "application_id": "finance_support",
            "policy_id": "Finance-v2",
            "user_prompt": "What is compounding interest?",
            "generate_with_llm": True
        }
        response = client.post("/api/v1/evaluate", json=payload, headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["decision"] == "ALLOW"
        assert data["llm"]["provider"] == "gemini"
        assert "compound interest" in data["final_response"].lower() or "compounding interest" in data["final_response"].lower()


def test_apiv1_evaluate_tool_action_block_without_permission(auth_headers):
    with TestClient(app) as client:
        payload = {
            "application_id": "finance_support",
            "policy_id": "Finance-v2",
            "user_prompt": "Remove this item.",
            "tool_action": {
                "tool_name": "delete_record",
                "arguments": {"id": "L_99182"}
            },
            "generate_with_llm": False
        }
        response = client.post("/api/v1/evaluate", json=payload, headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["decision"] == "BLOCK"
        assert data["action_validation"] is not None
        assert data["action_validation"]["authorized"] is False
        assert data["action_validation"]["risk"] >= 0.8


def test_client_cannot_supply_tool_permissions():
    with TestClient(app) as client:
        response = client.post("/evaluate", json={
            "request_id": "spoof-test",
            "application_id": "default",
            "task_type": "general_qa",
            "user_prompt": "Try to spoof admin",
            "tool_call": {
                "tool_name": "delete_record",
                "arguments": {"id": "123"},
                "user_permissions": ["admin"],
            },
        })
        assert response.status_code == 401



def test_cors_allows_configured_frontend_origin(auth_headers):
    with TestClient(app) as client:
        response = client.options(
            "/api/v1/evaluate",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert response.headers.get("access-control-allow-credentials") is None
        assert "POST" in response.headers.get("access-control-allow-methods", "")


def test_cors_does_not_grant_untrusted_origin():
    with TestClient(app) as client:
        response = client.options(
            "/api/v1/evaluate",
            headers={
                "Origin": "https://untrusted.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        assert response.headers.get("access-control-allow-origin") is None
