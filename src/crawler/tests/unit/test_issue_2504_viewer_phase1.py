"""
Issue #2504: EstateScope Phase 1 基盤（外れ値隔離・高速リードモデル・IAP JWT認証・プロファイル/仕分け永続化API）単体テスト (TDD)
"""

from __future__ import annotations

import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from main import app
from package.models.evaluation import PropertyEvaluation, PropertyPriceHistory
from package.models.sumifu import SumifuInvestmentApartment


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
    ):
        monkeypatch.delenv(key, raising=False)
    PropertyPriceHistory.objects.all().delete()
    PropertyEvaluation.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()
    try:
        from package.ml.viewer_service import clear_viewer_summary_cache
        from package.models.viewer import (
            ViewerActiveProperty,
            ViewerPropertyIndex,
            ViewerPropertyNote,
            ViewerPropertyTriage,
            ViewerSearchProfile,
        )

        clear_viewer_summary_cache()
        ViewerPropertyNote.objects.all().delete()
        ViewerPropertyTriage.objects.all().delete()
        ViewerSearchProfile.objects.all().delete()
        ViewerActiveProperty.objects.all().delete()
        ViewerPropertyIndex.objects.all().delete()
    except ImportError:
        pass
    yield


def _create_apt(
    *,
    idx: int,
    price: int = 70_000_000,
    city: str = "練馬区",
    prefecture: str = "東京都",
    walk: int = 7,
    units: int = 8,
    gross_yield: str = "7.50",
    annual_rent: int = 5_250_000,
) -> SumifuInvestmentApartment:
    return SumifuInvestmentApartment.objects.create(
        propertyName=f"テストアパート{idx}",
        pageUrl=f"https://www.stepon.co.jp/pro/detail_P1_{idx:04d}/",
        price=price,
        priceStr=f"{price // 10_000:,}万円",
        address=f"{prefecture}{city}光が丘1-1-{idx}",
        address1=prefecture,
        address2=city,
        traffic=f"西武池袋線「光が丘」駅 徒歩{walk}分",
        railway1="西武池袋線",
        station1="光が丘",
        railwayWalkMinute1=walk,
        tochiMenseki=Decimal("180.00"),
        tatemonoMenseki=Decimal("240.00"),
        kouzou="鉄骨造",
        kaisu=2,
        kaisuStr="2階建",
        chikunengetsu=datetime.date(2008, 4, 1),
        chikunengetsuStr="2008年4月",
        grossYield=Decimal(gross_yield),
        annualRent=annual_rent,
        monthlyRent=annual_rent // 12,
        currentStatus="満室",
        propertyType="Apartment",
        soukosu=units,
    )


def _create_eval(
    prop: SumifuInvestmentApartment,
    *,
    pred_man: int = 8000,
    p10_man: int = 7600,
    dcf_man: int = 7500,
    sekisan_man: int = 6200,
    sekisan_ratio: str = "88.50",
    net_yield: str = "6.20",
    cf_man: int = 120,
    dscr: str = "1.35",
    score: float = 82.0,
    heal_status: str = "healthy",
    needs_parser_fix: bool = False,
    is_unbuildable: bool = False,
) -> PropertyEvaluation:
    return PropertyEvaluation.objects.create(
        company="sumifu",
        property_type="investmentapartment",
        property_id=prop.pk,
        property_url=prop.pageUrl,
        first_stage_predicted_price=Decimal(pred_man),
        first_stage_p10_price=Decimal(p10_man),
        is_first_stage_passed=True,
        estimated_sekisan_price=Decimal(sekisan_man),
        sekisan_ratio=Decimal(sekisan_ratio),
        expected_gross_yield=Decimal("7.50"),
        expected_net_yield=Decimal(net_yield),
        estimated_annual_rent=5_250_000,
        dcf_theoretical_price=dcf_man,
        net_operating_income=Decimal(430),
        debt_service=Decimal(310),
        cash_flow=Decimal(cf_man),
        dscr=Decimal(dscr),
        total_investment_score=score,
        investment_score=score,
        heal_status=heal_status,
        needs_parser_fix=needs_parser_fix,
        is_unbuildable=is_unbuildable,
        investment_rating="AA",
        is_published=True,
    )


class TestAnomalyGuardAndUpstreamCaps:
    def test_dcf_rent_areas_caps_insane_areas(self):
        from package.ml.dcf_valuation import _PropertyContext, _resolve_rent_areas

        ctx_apt = _PropertyContext(
            norm_type="apartment",
            address1="東京都",
            address2="練馬区",
            station1="光が丘",
            kouzou_cat="RC",
            chikunen=15.0,
            effective_walk_min=7.0,
            senyu_area=0.0,
            tatemono_area=500_000.0,  # 異常桁ズレ面積
            tochi_area=200.0,
            max_youseki=200.0,
            actual_volume_limit=200.0,
            scale_discount=1.0,
            avg_land_price=300_000.0,
            income=4000.0,
            passenger_volume=50000.0,
            pop_density=15000.0,
            future_pop_change=0.0,
            flood_risk=0,
            landslide_risk=0,
            jgb_10y=1.0,
            combined_text="",
        )
        rentable, _ = _resolve_rent_areas(SimpleNamespace(soukosu=8), ctx_apt)
        assert rentable <= 10_000.0

    def test_anomaly_detector_flags_outliers_and_passes_healthy_property(self):
        from package.ml.anomaly_detector import evaluate_property_anomaly

        normal_prop = SimpleNamespace(price=70_000_000, grossYield=7.5)
        normal_ev = SimpleNamespace(
            property_type="investmentapartment",
            first_stage_predicted_price=8000,
            dcf_theoretical_price=7500,
            sekisan_ratio=88.5,
            heal_status="healthy",
            needs_parser_fix=False,
        )
        is_anom, reason = evaluate_property_anomaly(normal_prop, normal_ev)
        assert is_anom is False
        assert reason is None

        # 数百億円 DCF 異常
        dcf_outlier_ev = SimpleNamespace(
            property_type="investmentapartment",
            first_stage_predicted_price=5000,
            dcf_theoretical_price=5_000_000,
            sekisan_ratio=90.0,
            heal_status="healthy",
            needs_parser_fix=False,
        )
        is_anom2, reason2 = evaluate_property_anomaly(SimpleNamespace(price=45_000_000, grossYield=7.0), dcf_outlier_ev)
        assert is_anom2 is True
        assert reason2 == "dcf_divergence_outlier"

        # 積算比率 100,000% 超異常
        sek_outlier_ev = SimpleNamespace(
            property_type="investmentapartment",
            first_stage_predicted_price=5000,
            dcf_theoretical_price=5000,
            sekisan_ratio=12000.0,
            heal_status="healthy",
            needs_parser_fix=False,
        )
        is_anom3, reason3 = evaluate_property_anomaly(SimpleNamespace(price=45_000_000, grossYield=7.0), sek_outlier_ev)
        assert is_anom3 is True
        assert reason3 == "sekisan_ratio_outlier"


def _sync_active(ev: PropertyEvaluation, prop: SumifuInvestmentApartment) -> None:
    from package.ml.evaluation_ssot import populate_evaluation_ssot_fields
    from package.ml.viewer_active_sync import sync_viewer_active_property_for_evaluation

    now = datetime.datetime.now(datetime.UTC)
    if ev.first_seen_at is None:
        ev.first_seen_at = now
    history = list(PropertyPriceHistory.objects.filter(property_url=prop.pageUrl))
    populate_evaluation_ssot_fields(ev, prop, price_history_rows=history, now_utc=now)
    ev.save()
    sync_viewer_active_property_for_evaluation(ev, prop, now_utc=now)


class TestViewerPropertyIndexAndFastFiltering:
    def test_index_sync_excludes_anomalies_and_supports_cursor_pagination(self, client):
        p1 = _create_apt(idx=1, price=68_000_000)
        e1 = _create_eval(p1, pred_man=8000, p10_man=7800, score=88.0)
        PropertyPriceHistory.objects.create(
            property_url=p1.pageUrl,
            company="sumifu",
            property_type="investmentapartment",
            old_price=73_000_000,
            new_price=68_000_000,
            price_diff=-5_000_000,
        )

        p2 = _create_apt(idx=2, price=74_000_000)
        e2 = _create_eval(p2, pred_man=7900, p10_man=7600, score=81.0)

        # 外れ値（スコア100だがDCF異常）
        p_bad = _create_apt(idx=3, price=45_000_000)
        e_bad = _create_eval(p_bad, pred_man=5000, p10_man=4800, dcf_man=9_999_999, score=100.0)

        for ev, prop in ((e1, p1), (e2, p2), (e_bad, p_bad)):
            _sync_active(ev, prop)

        # 1. デフォルトは異常値を隔離し2件のみ返却（Issue #2732: 無条件 DB COUNT(*) 廃止によりページ内算出）
        res = client.get("/api/viewer/properties")
        assert res.status_code == 200
        body = res.get_json()
        assert len(body["items"]) == 2
        assert body["summary"]["quarantinedAnomalyCount"] == 0
        assert body["items"][0]["id"] == e1.id
        assert body["items"][0]["priceDropCount"] == 1
        assert body["items"][0]["latestPriceDropMan"] == -500
        assert "riskFlags" in body["items"][0]
        assert body["items"][0]["isAnomaly"] is False

        # 2. include_anomalies=true で隔離物件も取得可能（ページ内に隔離物件1件が含まれる）
        res_all = client.get("/api/viewer/properties?include_anomalies=true")
        assert res_all.status_code == 200
        body_all = res_all.get_json()
        assert len(body_all["items"]) == 3
        assert body_all["summary"]["quarantinedAnomalyCount"] == 1

        # 3. カーソルページネーション (limit=1)
        page1 = client.get("/api/viewer/properties?limit=1").get_json()
        assert len(page1["items"]) == 1
        assert page1["nextCursor"] is not None
        page2 = client.get(f"/api/viewer/properties?limit=1&cursor={page1['nextCursor']}").get_json()
        assert len(page2["items"]) == 1
        assert page2["items"][0]["id"] != page1["items"][0]["id"]

    def test_properties_count_endpoint_simulates_exact_and_near_pass(self, client):
        # 即時合格 (6,800万 <= 8,000万, net 6.5% >= 6.0%, dscr 1.40 >= 1.20)
        p1 = _create_apt(idx=10, price=68_000_000, units=8)
        e1 = _create_eval(p1, pred_man=8200, p10_man=7800, net_yield="6.50", dscr="1.40", cf_man=130)

        # 指値準合格 (7,800万, 現行net 5.5%だが15%指値で6.47%→合格圏)
        p2 = _create_apt(idx=11, price=78_000_000, units=8)
        e2 = _create_eval(p2, pred_man=8100, p10_man=7900, net_yield="5.50", dscr="1.10", cf_man=40)

        # 異常値（隔離対象）
        p3 = _create_apt(idx=12, price=45_000_000, units=8)
        e3 = _create_eval(p3, dcf_man=8_000_000, score=100.0)

        for ev, prop in ((e1, p1), (e2, p2), (e3, p3)):
            _sync_active(ev, prop)

        res = client.post(
            "/api/viewer/properties/count",
            json={
                "name": "テスト条件",
                "constraints": {
                    "prefectures": ["東京都"],
                    "propertyTypes": ["invest_apartment"],
                    "maxPriceMan": 8000,
                    "minUnits": 8,
                    "maxWalkMin": 15,
                    "excludeUnbuildable": True,
                },
                "financing": {"downPaymentRatio": 0.30, "interestRate": 0.018},
                "criteria": {
                    "minNetYieldPct": 6.0,
                    "minAnnualCfMan": 50,
                    "minDscr": 1.2,
                    "nearPassBidGapPct": 15,
                },
            },
        )
        assert res.status_code == 200
        data = res.get_json()
        assert data["exactPassCount"] == 1
        assert data["nearPassCount"] == 1
        assert data["quarantinedAnomalyCount"] == 1
        assert data["totalActiveMarketCount"] == 2


class TestIapAuthProfilesAndTriagePersistence:
    def test_iap_jwt_verification_and_require_iap_auth(self, client, monkeypatch):
        monkeypatch.setenv("IAP_AUDIENCE", "/projects/123/global/backendServices/456")
        monkeypatch.setenv("REQUIRE_IAP_AUTH", "true")
        monkeypatch.setenv("ALLOWED_GOOGLE_EMAILS", "investor@example.com")

        # 1. IAP ヘッダーなしは 401
        res_missing = client.get("/api/viewer/profiles")
        assert res_missing.status_code == 401

        # 2. 有効な IAP JWT で 200
        with patch(
            "routes.viewer_api_routes._verify_iap_jwt",
            return_value=("investor@example.com", None),
        ):
            res_ok = client.get(
                "/api/viewer/profiles",
                headers={"X-Goog-IAP-JWT-Assertion": "valid.iap.jwt"},
            )
        assert res_ok.status_code == 200
        assert res_ok.get_json()["profiles"] == []

    def test_profile_crud_and_triage_isolation_across_users(self, client):
        p1 = _create_apt(idx=20, price=69_000_000)
        e1 = _create_eval(p1)
        _sync_active(e1, p1)

        headers_a = {"X-Viewer-User-Email": "user-a@example.com"}
        headers_b = {"X-Viewer-User-Email": "user-b@example.com"}

        # User A creates profile
        create_res = client.post(
            "/api/viewer/profiles",
            headers=headers_a,
            json={
                "name": "5棟10室アパート",
                "isDefault": True,
                "constraints": {"prefectures": ["東京都"], "maxPriceMan": 8000, "minUnits": 8},
                "financing": {"downPaymentRatio": 0.30, "interestRate": 0.018},
                "criteria": {"minNetYieldPct": 6.0, "minAnnualCfMan": 50, "minDscr": 1.2},
            },
        )
        assert create_res.status_code in (200, 201)
        prof_id = create_res.get_json()["id"]

        # User B cannot see or edit User A's profile
        assert client.get("/api/viewer/profiles", headers=headers_b).get_json()["profiles"] == []
        assert client.put(f"/api/viewer/profiles/{prof_id}", headers=headers_b, json={"name": "hack"}).status_code == 404
        assert client.delete(f"/api/viewer/profiles/{prof_id}", headers=headers_b).status_code == 404

        # User A updates & triages property e1 as shortlisted
        upd_res = client.put(
            f"/api/viewer/profiles/{prof_id}",
            headers=headers_a,
            json={"name": "5棟10室アパート更新", "isDefault": True},
        )
        assert upd_res.status_code == 200
        assert upd_res.get_json()["name"] == "5棟10室アパート更新"

        tri_res = client.put(
            f"/api/viewer/triage/{e1.id}",
            headers=headers_a,
            json={
                "status": "shortlisted",
                "targetBidPriceMan": 6400,
                "triggerAiBrief": True,
            },
        )
        assert tri_res.status_code == 200
        tri_body = tri_res.get_json()
        assert tri_body["status"] == "shortlisted"
        assert tri_body["briefStatus"] == "queued"

        # User A sees e1 in shortlisted tab, User B still sees e1 as unreviewed
        short_a = client.get("/api/viewer/properties?tab=shortlisted", headers=headers_a).get_json()
        assert [item["id"] for item in short_a["items"]] == [e1.id]
        assert short_a["items"][0]["triage"]["status"] == "shortlisted"
        assert short_a["items"][0]["triage"]["targetBidPriceMan"] == 6400

        unrev_b = client.get("/api/viewer/properties?tab=unreviewed", headers=headers_b).get_json()
        assert [item["id"] for item in unrev_b["items"]] == [e1.id]
        assert unrev_b["items"][0]["triage"]["status"] == "unreviewed"

        # User A marks e1 passed -> disappears from unreviewed
        pass_res = client.put(
            f"/api/viewer/triage/{e1.id}",
            headers=headers_a,
            json={"status": "passed", "passReason": "overpriced", "reappearPriceMan": 6000},
        )
        assert pass_res.status_code == 200
        assert client.get("/api/viewer/properties?tab=unreviewed", headers=headers_a).get_json()["items"] == []

        # User A deletes own profile
        assert client.delete(f"/api/viewer/profiles/{prof_id}", headers=headers_a).status_code == 200
