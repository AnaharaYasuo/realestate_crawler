"""Unit tests for Issue #2711: Firebase Auth (firebase_uid / ID Token) & ViewerUser schema."""

from __future__ import annotations

import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db import IntegrityError
from main import app
from package.models.evaluation import PropertyEvaluation
from package.models.sumifu import SumifuInvestmentApartment
from package.models.viewer import (
    ViewerPropertyNote,
    ViewerPropertyTriage,
    ViewerSearchProfile,
    ViewerUser,
    ViewerUserIdentity,
)

TEST_API_KEY = "test-firebase-api-key-2711"


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def clean_env_and_db(monkeypatch):
    for key in (
        "ESTIMATION_API_KEY",
        "ALLOWED_GOOGLE_EMAILS",
        "IS_CLOUD",
        "IAP_AUDIENCE",
        "REQUIRE_IAP_AUTH",
        "REQUIRE_GOOGLE_ID_TOKEN",
        "FIREBASE_PROJECT_ID",
        "REQUIRE_FIREBASE_AUTH",
    ):
        monkeypatch.delenv(key, raising=False)
    ViewerPropertyNote.objects.all().delete()
    ViewerPropertyTriage.objects.all().delete()
    ViewerSearchProfile.objects.all().delete()
    ViewerUserIdentity.objects.all().delete()
    ViewerUser.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()
    yield
    ViewerPropertyNote.objects.all().delete()
    ViewerPropertyTriage.objects.all().delete()
    ViewerSearchProfile.objects.all().delete()
    ViewerUserIdentity.objects.all().delete()
    ViewerUser.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()


def _create_eval(idx: int = 1) -> PropertyEvaluation:
    prop = SumifuInvestmentApartment.objects.create(
        propertyName=f"テスト物件{idx}",
        pageUrl=f"https://www.stepon.co.jp/pro/detail_FB_{idx:04d}/",
        price=70_000_000,
        priceStr="7,000万円",
        address=f"東京都練馬区光が丘1-1-{idx}",
        address1="東京都",
        address2="練馬区",
        traffic="西武池袋線「光が丘」駅 徒歩7分",
        railway1="西武池袋線",
        station1="光が丘",
        railwayWalkMinute1=7,
        tochiMenseki=Decimal("180.00"),
        tatemonoMenseki=Decimal("240.00"),
        kouzou="鉄骨造",
        kaisu=2,
        kaisuStr="2階建",
        chikunengetsu=datetime.date(2008, 4, 1),
        chikunengetsuStr="2008年4月",
        grossYield=Decimal("7.50"),
        annualRent=5_250_000,
        monthlyRent=437_500,
        currentStatus="満室",
        propertyType="Apartment",
        soukosu=8,
    )
    return PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="investmentapartment",
        property_id=prop.pk,
        property_url=prop.pageUrl,
        first_stage_predicted_price=Decimal(8000),
        first_stage_p10_price=Decimal(7600),
        is_first_stage_passed=True,
        total_investment_score=82.0,
        investment_score=82.0,
        investment_rating="AA",
        is_published=True,
    )


class TestFirebaseViewerIdentityAndIsolation:
    def test_firebase_id_token_bearer_extracts_uid_email_and_owner_role(self, client, monkeypatch):
        monkeypatch.setenv("ESTIMATION_API_KEY", TEST_API_KEY)
        monkeypatch.setenv("FIREBASE_PROJECT_ID", "sumifu")

        fake_claims = {
            "user_id": "fb-uid-owner-001",
            "sub": "fb-uid-owner-001",
            "email": "owner@example.com",
            "email_verified": True,
            "role": "owner",
        }
        with patch("google.oauth2.id_token.verify_firebase_token", return_value=fake_claims) as mock_verify:
            resp = client.get(
                "/api/viewer/me",
                headers={
                    "X-API-KEY": TEST_API_KEY,
                    "Authorization": "Bearer fake-firebase-jwt",
                },
            )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["uid"] == "fb-uid-owner-001"
        assert body["email"] == "owner@example.com"
        assert body["role"] == "owner"
        mock_verify.assert_called_once()
        _, kwargs = mock_verify.call_args
        assert kwargs.get("audience") == "sumifu"

    def test_require_firebase_auth_rejects_invalid_bearer_without_fallback(self, client, monkeypatch):
        monkeypatch.setenv("ESTIMATION_API_KEY", TEST_API_KEY)
        monkeypatch.setenv("FIREBASE_PROJECT_ID", "sumifu")
        monkeypatch.setenv("REQUIRE_FIREBASE_AUTH", "true")

        with patch("google.oauth2.id_token.verify_firebase_token", side_effect=ValueError("expired token")):
            resp = client.get(
                "/api/viewer/me",
                headers={
                    "X-API-KEY": TEST_API_KEY,
                    "Authorization": "Bearer expired-jwt",
                },
            )
        assert resp.status_code == 401
        assert resp.get_json()["success"] is False

    def test_x_viewer_user_id_takes_precedence_over_iap_header(self, client, monkeypatch):
        """Even if an IAP header is present during closed-beta, X-Viewer-User-Id must identify the Firebase user."""
        monkeypatch.setenv("ESTIMATION_API_KEY", TEST_API_KEY)
        monkeypatch.setenv("IAP_AUDIENCE", "/projects/123/locations/asia-northeast1/services/realestate-web-prod")

        resp = client.get(
            "/api/viewer/me",
            headers={
                "X-API-KEY": TEST_API_KEY,
                "X-Viewer-User-Id": "line-uid-member-001",
                "X-Viewer-Role": "member",
                "X-Goog-IAP-JWT-Assertion": "stale-or-owner-iap-jwt",
            },
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["uid"] == "line-uid-member-001"
        assert body["email"] == ""
        assert body["role"] == "member"

    def test_two_line_users_without_email_do_not_collide_on_profiles_or_triage(self, client, monkeypatch):
        monkeypatch.setenv("ESTIMATION_API_KEY", TEST_API_KEY)
        ev = _create_eval(1)

        headers_a = {"X-API-KEY": TEST_API_KEY, "X-Viewer-User-Id": "line:U11111", "X-Viewer-Role": "member"}
        headers_b = {"X-API-KEY": TEST_API_KEY, "X-Viewer-User-Id": "line:U22222", "X-Viewer-Role": "member"}

        # Both users create profiles without email
        r_a = client.post("/api/viewer/profiles", headers=headers_a, json={"name": "A条件", "isDefault": True})
        r_b = client.post("/api/viewer/profiles", headers=headers_b, json={"name": "B条件", "isDefault": True})
        assert r_a.status_code == 201
        assert r_b.status_code == 201

        list_a = client.get("/api/viewer/profiles", headers=headers_a).get_json()["profiles"]
        list_b = client.get("/api/viewer/profiles", headers=headers_b).get_json()["profiles"]
        assert [p["name"] for p in list_a] == ["A条件"]
        assert [p["name"] for p in list_b] == ["B条件"]

        # Both users triage the same property without IntegrityError
        t_a = client.put(
            f"/api/viewer/triage/{ev.id}",
            headers=headers_a,
            json={"status": "shortlisted", "targetBidPriceMan": 6200},
        )
        t_b = client.put(
            f"/api/viewer/triage/{ev.id}",
            headers=headers_b,
            json={"status": "passed", "passReason": "price_high"},
        )
        assert t_a.status_code == 200
        assert t_b.status_code == 200
        assert t_a.get_json()["status"] == "shortlisted"
        assert t_b.get_json()["status"] == "passed"
        assert ViewerPropertyTriage.objects.count() == 2

    def test_sync_and_delete_viewer_user_account_and_identities(self, client, monkeypatch):
        monkeypatch.setenv("ESTIMATION_API_KEY", TEST_API_KEY)
        ev = _create_eval(2)
        headers = {
            "X-API-KEY": TEST_API_KEY,
            "X-Viewer-User-Id": "fb-uid-user-002",
            "X-Viewer-User-Email": "member@example.com",
            "X-Viewer-Role": "member",
        }

        sync_resp = client.post(
            "/api/viewer/users/sync",
            headers=headers,
            json={
                "provider": "google",
                "providerSub": "google-sub-999",
                "email": "member@example.com",
                "displayName": "Member User",
            },
        )
        assert sync_resp.status_code == 200
        synced = sync_resp.get_json()
        assert synced["uid"] == "fb-uid-user-002"
        assert synced["role"] == "member"
        assert len(synced["identities"]) == 1
        assert synced["identities"][0]["provider"] == "google"

        # Create profile, triage, note for the user
        assert client.post("/api/viewer/profiles", headers=headers, json={"name": "削除対象"}).status_code == 201
        assert client.put(f"/api/viewer/triage/{ev.id}", headers=headers, json={"status": "watching"}).status_code == 200
        ViewerPropertyNote.objects.create(
            user_id="fb-uid-user-002",
            user_email="member@example.com",
            evaluation=ev,
            category="general",
            body="削除対象メモ",
        )

        # Delete account (withdrawal)
        del_resp = client.delete("/api/viewer/users/me", headers=headers)
        assert del_resp.status_code == 200
        assert del_resp.get_json()["deleted"] is True

        assert ViewerSearchProfile.objects.filter(user_id="fb-uid-user-002").count() == 0
        assert ViewerPropertyTriage.objects.filter(user_id="fb-uid-user-002").count() == 0
        assert ViewerPropertyNote.objects.filter(user_id="fb-uid-user-002").count() == 0
        assert ViewerUserIdentity.objects.filter(user_id="fb-uid-user-002").count() == 0
        user_row = ViewerUser.objects.get(id="fb-uid-user-002")
        assert user_row.status == "deleted"
        assert user_row.email == ""
        assert user_row.deleted_at is not None

    def test_identity_unique_provider_sub_prevents_hijack(self):
        u1 = ViewerUser.objects.create(id="uid-1", role="member", email="a@example.com")
        u2 = ViewerUser.objects.create(id="uid-2", role="member", email="b@example.com")
        ViewerUserIdentity.objects.create(user=u1, provider="line", provider_sub="U99999")
        with pytest.raises(IntegrityError):
            ViewerUserIdentity.objects.create(user=u2, provider="line", provider_sub="U99999")
