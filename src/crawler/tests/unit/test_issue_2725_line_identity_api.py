"""Unit tests for Phase 2 LINE identity resolution & explicit account linking (Issue #2725)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


def test_resolve_creates_new_line_user_without_email_auto_merge(monkeypatch):
    from package.ml import viewer_service

    created_user = MagicMock()
    created_user.id = "line:U1234567890"
    created_user.role = "member"
    created_user.email = ""
    created_user.display_name = "LINE User"
    created_user.status = "active"
    created_user.created_at = None
    created_user.updated_at = None
    created_user.identities.all.return_value.order_by.return_value = []

    mock_ident_qs = MagicMock()
    mock_ident_qs.first.return_value = None

    with (
        patch.object(viewer_service.transaction, "atomic", lambda fn=None: fn if fn else MagicMock()),
        patch.object(viewer_service.ViewerUserIdentity.objects, "select_related") as mock_sr,
        patch.object(viewer_service.ViewerUser.objects, "get_or_create", return_value=(created_user, True)),
        patch.object(viewer_service, "_upsert_viewer_user_identity") as mock_upsert,
        patch.object(viewer_service.ViewerUser.objects, "prefetch_related") as mock_pr,
    ):
        mock_sr.return_value.filter.return_value = mock_ident_qs
        mock_pr.return_value.get.return_value = created_user

        res = viewer_service.resolve_or_link_viewer_identity(
            provider="line",
            provider_sub="U1234567890",
            email="",
            display_name="LINE User",
        )

    assert res["uid"] == "line:U1234567890"
    assert res["created"] is True
    assert res["linked"] is False
    mock_upsert.assert_called_once()


def test_resolve_returns_linked_google_uid_for_existing_line_identity():
    from package.ml import viewer_service

    linked_user = MagicMock()
    linked_user.id = "google-firebase-uid-1"
    linked_user.role = "owner"
    linked_user.email = "owner@example.com"
    linked_user.display_name = "Owner"
    linked_user.status = "active"
    linked_user.created_at = None
    linked_user.updated_at = None
    linked_user.identities.all.return_value.order_by.return_value = []

    existing_ident = MagicMock()
    existing_ident.user = linked_user
    existing_ident.user_id = "google-firebase-uid-1"
    existing_ident.provider_email = ""

    with (
        patch.object(viewer_service.ViewerUserIdentity.objects, "select_related") as mock_sr,
        patch.object(viewer_service.ViewerUser.objects, "prefetch_related") as mock_pr,
    ):
        mock_sr.return_value.filter.return_value.first.return_value = existing_ident
        mock_pr.return_value.get.return_value = linked_user

        res = viewer_service.resolve_or_link_viewer_identity(
            provider="line",
            provider_sub="U99999",
            display_name="Owner LINE",
        )

    assert res["uid"] == "google-firebase-uid-1"
    assert res["created"] is False
    assert res["user"]["role"] == "owner"


def test_link_rejects_identity_already_bound_to_another_user():
    from package.ml import viewer_service

    existing_ident = MagicMock()
    existing_ident.user_id = "other-user-uid"

    with patch.object(viewer_service.ViewerUserIdentity.objects, "select_related") as mock_sr:
        mock_sr.return_value.filter.return_value.first.return_value = existing_ident
        with pytest.raises(viewer_service.IdentityConflictError):
            viewer_service.resolve_or_link_viewer_identity(
                provider="line",
                provider_sub="U_TAKEN",
                link_to_user_id="current-user-uid",
            )


def test_unlink_blocks_removing_last_provider():
    from package.ml import viewer_service

    only_ident = MagicMock()
    only_ident.provider = "line"

    with patch.object(viewer_service.ViewerUserIdentity.objects, "filter", return_value=[only_ident]):
        with pytest.raises(ValueError, match="last remaining"):
            viewer_service.unlink_viewer_identity(user_id="line:U123", provider="line")


def test_route_post_identities_resolve_and_conflict_409(monkeypatch):
    from flask import Flask
    from package.ml import viewer_service
    from routes.viewer_api_routes import viewer_api_bp

    monkeypatch.setenv("ESTIMATION_API_KEY", "test-key")
    monkeypatch.delenv("REQUIRE_FIREBASE_AUTH", raising=False)
    app = Flask(__name__)
    app.register_blueprint(viewer_api_bp)
    client = app.test_client()

    headers = {"X-API-KEY": "test-key", "X-Viewer-User-Id": "uid-1", "X-Viewer-Role": "member"}

    with patch.object(
        viewer_service,
        "resolve_or_link_viewer_identity",
        return_value={"uid": "line:U1", "created": True, "linked": False, "user": {"uid": "line:U1"}},
    ):
        resp = client.post(
            "/api/viewer/identities/resolve",
            json={"provider": "line", "providerSub": "U1"},
            headers=headers,
        )
    assert resp.status_code == 200
    assert resp.get_json()["uid"] == "line:U1"

    with patch.object(
        viewer_service,
        "resolve_or_link_viewer_identity",
        side_effect=viewer_service.IdentityConflictError("already linked"),
    ):
        resp_conflict = client.post(
            "/api/viewer/identities/resolve",
            json={"provider": "line", "providerSub": "U1", "linkToUserId": "uid-1"},
            headers=headers,
        )
    assert resp_conflict.status_code == 409


def test_route_delete_viewer_identity_unlink_and_404(monkeypatch):
    from flask import Flask
    from package.ml import viewer_service
    from routes.viewer_api_routes import viewer_api_bp

    monkeypatch.setenv("ESTIMATION_API_KEY", "test-key")
    monkeypatch.delenv("REQUIRE_FIREBASE_AUTH", raising=False)
    app = Flask(__name__)
    app.register_blueprint(viewer_api_bp)
    client = app.test_client()
    headers = {"X-API-KEY": "test-key", "X-Viewer-User-Id": "uid-1", "X-Viewer-Role": "owner"}

    with patch.object(
        viewer_service,
        "unlink_viewer_identity",
        return_value={"unlinked": True, "provider": "line", "user": {"uid": "uid-1"}},
    ):
        resp = client.delete("/api/viewer/identities/line", headers=headers)
    assert resp.status_code == 200
    assert resp.get_json()["unlinked"] is True

    with patch.object(viewer_service, "unlink_viewer_identity", side_effect=LookupError("missing")):
        resp_404 = client.delete("/api/viewer/identities/line", headers=headers)
    assert resp_404.status_code == 404
