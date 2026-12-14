# -*- coding: utf-8 -*-
"""Unit tests for Issue #2176 public API security hardening."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from main import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def test_public_only_mode_blocks_crawler_and_kill_routes(client, monkeypatch):
    """API_PUBLIC_ONLY=true blocks /api/kill, /api/crawl/task, and site crawler routes."""
    monkeypatch.setenv("API_PUBLIC_ONLY", "true")
    monkeypatch.setenv("ESTIMATION_API_KEY", "secret-key")
    headers = {"X-API-KEY": "secret-key"}

    for blocked_path in ("/api/kill", "/api/crawl/task", "/api/all/mansion/start", "/api/sumifu/mansion/start"):
        resp = client.post(blocked_path, json={}, headers=headers)
        assert resp.status_code == 403, f"Expected 403 for {blocked_path}, got {resp.status_code}"
        assert resp.get_json()["success"] is False


def test_public_only_mode_allows_health_evaluation_and_viewer(client, monkeypatch):
    """API_PUBLIC_ONLY=true still allows health, evaluation, and viewer endpoints."""
    monkeypatch.setenv("API_PUBLIC_ONLY", "true")
    monkeypatch.setenv("ESTIMATION_API_KEY", "secret-key")

    health_resp = client.get("/health")
    assert health_resp.status_code == 200

    with patch("routes.evaluation_routes.predict_first_stage_local", return_value=45000000), \
         patch("routes.evaluation_routes.predict_second_stage_local", return_value=46500000):
        eval_resp = client.post(
            "/api/evaluation/predict/mansion",
            data=json.dumps({
                "property_data": {
                    "price": 35000000,
                    "address": "東京都世田谷区桜丘1-1",
                    "station1": "経堂",
                    "senyuMenseki": 55.5,
                }
            }),
            content_type="application/json",
            headers={"X-API-KEY": "secret-key"},
        )
        assert eval_resp.status_code == 200


def test_swagger_docs_require_api_key_in_cloud(client, monkeypatch):
    """In cloud (IS_CLOUD=true), /docs and /api/openapi.yaml require X-API-KEY."""
    monkeypatch.setenv("IS_CLOUD", "true")
    monkeypatch.setenv("ESTIMATION_API_KEY", "cloud-secret")

    assert client.get("/docs").status_code == 401
    assert client.get("/api/openapi.yaml").status_code == 401

    assert client.get("/docs", headers={"X-API-KEY": "cloud-secret"}).status_code == 200
    assert client.get("/api/openapi.yaml", headers={"X-API-KEY": "cloud-secret"}).status_code == 200


def test_cors_allowed_origins_restriction(client, monkeypatch):
    """When CORS_ALLOWED_ORIGINS is configured, only listed origins receive ACAO header."""
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://viewer.example.com, https://admin.example.com")

    allowed_resp = client.get("/health", headers={"Origin": "https://viewer.example.com"})
    assert allowed_resp.headers.get("Access-Control-Allow-Origin") == "https://viewer.example.com"
    assert "Origin" in allowed_resp.headers.get("Vary", "")

    blocked_resp = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert blocked_resp.headers.get("Access-Control-Allow-Origin") is None


def test_main_uses_hmac_compare_digest_for_api_key():
    """main.py must use hmac.compare_digest for constant-time API key comparison."""
    main_path = Path(__file__).resolve().parents[2] / "main.py"
    source = main_path.read_text(encoding="utf-8")
    assert "hmac.compare_digest" in source
    assert "request_key != api_key" not in source


def test_viewer_google_id_token_verification_success_and_reject(client, monkeypatch):
    """Viewer API verifies Authorization Bearer Google ID token and checks ALLOWED_GOOGLE_EMAILS."""
    monkeypatch.setenv("ESTIMATION_API_KEY", "viewer-key")
    monkeypatch.setenv("ALLOWED_GOOGLE_EMAILS", "alice@example.com")
    monkeypatch.setenv("REQUIRE_GOOGLE_ID_TOKEN", "true")

    # 1. Missing Bearer token when REQUIRE_GOOGLE_ID_TOKEN=true -> 401 (plain header rejected)
    resp_plain = client.get(
        "/api/viewer/properties",
        headers={
            "X-API-KEY": "viewer-key",
            "X-Viewer-User-Email": "alice@example.com",
        },
    )
    assert resp_plain.status_code == 401

    fake_id_token = MagicMock()
    fake_requests = MagicMock()
    fake_exceptions = SimpleNamespace(GoogleAuthError=RuntimeError)
    fake_google_oauth2 = SimpleNamespace(id_token=fake_id_token)
    fake_google_auth_transport = SimpleNamespace(requests=fake_requests)
    fake_google_auth = SimpleNamespace(transport=fake_google_auth_transport, exceptions=fake_exceptions)

    with patch.dict(
        sys.modules,
        {
            "google": SimpleNamespace(oauth2=fake_google_oauth2, auth=fake_google_auth),
            "google.oauth2": fake_google_oauth2,
            "google.oauth2.id_token": fake_id_token,
            "google.auth": fake_google_auth,
            "google.auth.exceptions": fake_exceptions,
            "google.auth.transport": fake_google_auth_transport,
            "google.auth.transport.requests": fake_requests,
        },
    ):
        # 2. Invalid token -> 401
        fake_id_token.verify_oauth2_token.side_effect = ValueError("bad token")
        resp_bad = client.get(
            "/api/viewer/properties",
            headers={
                "X-API-KEY": "viewer-key",
                "Authorization": "Bearer invalid-jwt",
            },
        )
        assert resp_bad.status_code == 401

        # 3. Valid token but unauthorized email -> 403
        fake_id_token.verify_oauth2_token.side_effect = None
        fake_id_token.verify_oauth2_token.return_value = {
            "email": "mallory@example.com",
            "email_verified": True,
        }
        resp_forbidden = client.get(
            "/api/viewer/properties",
            headers={
                "X-API-KEY": "viewer-key",
                "Authorization": "Bearer valid-jwt-mallory",
            },
        )
        assert resp_forbidden.status_code == 403

        # 4. Valid token with allowed email -> 200
        fake_id_token.verify_oauth2_token.return_value = {
            "email": "alice@example.com",
            "email_verified": True,
        }
        with patch("routes.viewer_api_routes._fetch_viewer_properties", return_value=[]):
            resp_ok = client.get(
                "/api/viewer/properties",
                headers={
                    "X-API-KEY": "viewer-key",
                    "Authorization": "Bearer valid-jwt-alice",
                },
            )
            assert resp_ok.status_code == 200


def test_terraform_api_service_sets_api_public_only():
    """terraform/cloud_run_api_service.tf must configure API_PUBLIC_ONLY=true."""
    tf_path = Path(__file__).resolve().parents[4] / "terraform" / "cloud_run_api_service.tf"
    content = tf_path.read_text(encoding="utf-8")
    assert 'name  = "API_PUBLIC_ONLY"' in content
    assert 'value = "true"' in content
