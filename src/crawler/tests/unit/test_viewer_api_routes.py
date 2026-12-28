"""Unit tests for GET /api/viewer/properties (Issue #2152)."""

from __future__ import annotations

import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from main import app
from package.models.evaluation import (
    MunicipalPotential,
    PropertyEvaluation,
    StationPotential,
)
from package.models.mitsui import MitsuiKodate, MitsuiMansion
from package.models.sumifu import SumifuInvestmentApartment


ENDPOINT = "/api/viewer/properties"
TEST_API_KEY = "viewer-secret-key-2152"


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def clean_viewer_tables(monkeypatch):
    monkeypatch.delenv("ESTIMATION_API_KEY", raising=False)
    monkeypatch.delenv("ALLOWED_GOOGLE_EMAILS", raising=False)
    monkeypatch.delenv("IS_CLOUD", raising=False)
    PropertyEvaluation.objects.all().delete()
    MitsuiMansion.objects.all().delete()
    MitsuiKodate.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()
    MunicipalPotential.objects.all().delete()
    StationPotential.objects.all().delete()
    yield
    PropertyEvaluation.objects.all().delete()
    MitsuiMansion.objects.all().delete()
    MitsuiKodate.objects.all().delete()
    SumifuInvestmentApartment.objects.all().delete()
    MunicipalPotential.objects.all().delete()
    StationPotential.objects.all().delete()


def _create_mitsui_mansion(
    *,
    idx: int = 1,
    name: str = "パークホームズ渋谷",
    price: int = 65000000,
    price_str: str = "6,500万円",
    address: str = "東京都渋谷区神南1-1-1",
    address1: str = "東京都",
    address2: str = "渋谷区",
    traffic: str = "JR山手線「渋谷」駅 徒歩6分",
    railway1: str = "JR山手線",
    station1: str = "渋谷駅",
    walk1: int | None = 6,
    railway2: str = "東京メトロ銀座線",
    station2: str = "表参道",
    walk2: int | None = 11,
) -> MitsuiMansion:
    return MitsuiMansion.objects.create(
        propertyName=name,
        pageUrl=f"https://www.rehouse.co.jp/buy/mansion/bkdetail/TEST{idx:04d}/",
        price=price,
        priceStr=price_str,
        address=address,
        address1=address1,
        address2=address2,
        traffic=traffic,
        railway1=railway1,
        station1=station1,
        railwayWalkMinute1=walk1,
        railway2=railway2,
        station2=station2,
        railwayWalkMinute2=walk2,
        senyuMenseki=Decimal("68.50"),
        madori="2LDK",
        kouzou="RC造",
        kaisuStr="8階/14階建",
        chikunengetsu=datetime.date(2015, 3, 1),
        chikunengetsuStr="2015年3月",
        kanrihi=18500,
        syuzenTsumitate=12000,
        chidai=5000,
        genkyo="空室",
    )


def _create_sumifu_apartment(*, idx: int = 1, name: str = "世田谷一棟アパート") -> SumifuInvestmentApartment:
    return SumifuInvestmentApartment.objects.create(
        propertyName=name,
        pageUrl=f"https://www.stepon.co.jp/pro/detail_TEST{idx:04d}/",
        price=120000000,
        priceStr="1億2,000万円",
        address="東京都世田谷区三軒茶屋2-2-2",
        address1="東京都",
        address2="世田谷区",
        traffic="東急田園都市線「三軒茶屋」駅 徒歩5分",
        railway1="東急田園都市線",
        station1="三軒茶屋",
        railwayWalkMinute1=5,
        tochiMenseki=Decimal("180.25"),
        tatemonoMenseki=Decimal("240.50"),
        kouzou="木造",
        kaisu=3,
        kaisuStr="地上3階建",
        chikunengetsu=datetime.date(2018, 6, 1),
        chikunengetsuStr="2018年6月",
        grossYield=Decimal("7.25"),
        annualRent=8700000,
        monthlyRent=725000,
        currentStatus="満室稼働中",
        propertyType="Apartment",
    )


def _create_evaluation(
    *,
    prop: object,
    company: str,
    property_type: str,
    total_score: float | None = 82.5,
    is_published: bool = True,
    duplicate_of: PropertyEvaluation | None = None,
) -> PropertyEvaluation:
    return PropertyEvaluation.objects.create(
        company=company,
        property_type=property_type,
        property_id=prop.pk,
        property_url=prop.pageUrl,
        first_stage_predicted_price=Decimal(72000000),
        first_stage_p10_price=Decimal(68000000),
        prediction_uncertainty_ratio=0.08,
        is_first_stage_passed=True,
        second_stage_predicted_price=Decimal(74000000),
        interior_score=4.2,
        layout_score=4.0,
        maintenance_score=4.5,
        maintenance_comment="管理状態良好",
        investment_score=85.0,
        cashflow_score=78.0,
        finance_score=80.0,
        total_investment_score=total_score,
        monthly_land_rent=5000,
        land_rent_liability=Decimal(120),
        estimated_sekisan_price=Decimal(69000000),
        sekisan_ratio=Decimal("1.06"),
        net_operating_income=Decimal(4200000),
        debt_service=Decimal(3100000),
        cash_flow=Decimal(1100000),
        dscr=Decimal("1.35"),
        coc_return=Decimal("9.80"),
        expected_gross_yield=Decimal("6.80"),
        expected_net_yield=Decimal("5.40"),
        estimated_annual_rent=4800000,
        dcf_theoretical_price=7500,
        plot_shape_type="regular",
        plot_shape_description="整形地で接道良好",
        shadow_area_ratio=0.05,
        frontage_length_est=Decimal("8.50"),
        is_published=is_published,
        duplicate_of=duplicate_of,
    )


def test_viewer_api_authentication_and_allowed_emails(client, monkeypatch):
    """X-API-KEY and ALLOWED_GOOGLE_EMAILS / X-Viewer-User-Email auth checks."""
    monkeypatch.setenv("ESTIMATION_API_KEY", TEST_API_KEY)
    monkeypatch.setenv("ALLOWED_GOOGLE_EMAILS", "alice@example.com, Bob@Example.com ")

    # Missing API key -> 401
    resp = client.get(ENDPOINT)
    assert resp.status_code == 401

    # Wrong API key -> 401
    resp = client.get(ENDPOINT, headers={"X-API-KEY": "wrong-key"})
    assert resp.status_code == 401

    # Valid API key, missing email header -> 403
    resp = client.get(ENDPOINT, headers={"X-API-KEY": TEST_API_KEY})
    assert resp.status_code == 403
    assert resp.get_json()["success"] is False

    # Valid API key, disallowed email -> 403
    resp = client.get(
        ENDPOINT,
        headers={
            "X-API-KEY": TEST_API_KEY,
            "X-Viewer-User-Email": "mallory@example.com",
        },
    )
    assert resp.status_code == 403

    # Valid API key + allowed email (case/whitespace insensitive) -> 200
    resp = client.get(
        ENDPOINT,
        headers={
            "X-API-KEY": TEST_API_KEY,
            "X-Viewer-User-Email": "  BOB@example.com  ",
        },
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["items"] == []
    datetime.datetime.fromisoformat(body["syncedAt"])


def test_viewer_api_cloud_missing_api_key_returns_500(client, monkeypatch):
    """IS_CLOUD=true without ESTIMATION_API_KEY fails closed with 500."""
    monkeypatch.setenv("IS_CLOUD", "true")
    monkeypatch.delenv("ESTIMATION_API_KEY", raising=False)
    resp = client.get(ENDPOINT)
    assert resp.status_code == 500
    assert resp.get_json()["success"] is False


def test_viewer_api_options_cors_allows_viewer_email_header(client):
    """OPTIONS preflight succeeds and exposes X-Viewer-User-Email in CORS headers."""
    resp = client.open(ENDPOINT, method="OPTIONS")
    assert resp.status_code == 200
    allow_headers = resp.headers.get("Access-Control-Allow-Headers", "")
    assert "X-API-KEY" in allow_headers
    assert "X-Viewer-User-Email" in allow_headers


def test_viewer_api_full_payload_and_potentials(client):
    """Returns full item schema with property, routes, 30 evaluation fields, municipalPotential, and stationPotential."""
    MunicipalPotential.objects.create(
        prefecture="東京都",
        city="渋谷区",
        population_growth_rate=Decimal("3.45"),
        average_income=8200,
        total_population=243000,
        income_growth_rate=Decimal("2.10"),
        population_density=Decimal("16080.50"),
    )
    StationPotential.objects.create(
        station_name="渋谷",
        railway_line="東急東横線",
        passenger_volume=410000,
    )
    StationPotential.objects.create(
        station_name="渋谷",
        railway_line="JR山手線",
        passenger_volume=370000,
    )

    mansion = _create_mitsui_mansion(idx=1)
    ev = _create_evaluation(prop=mansion, company="mitsui", property_type="mansion", total_score=91.5)

    resp = client.get(ENDPOINT)
    assert resp.status_code == 200
    payload = resp.get_json()
    assert "syncedAt" in payload
    datetime.datetime.fromisoformat(payload["syncedAt"])
    assert len(payload["items"]) == 1

    item = payload["items"][0]
    assert item["id"] == ev.id
    assert item["propertyId"] == mansion.pk
    assert item["company"] == "mitsui"
    assert item["propertyType"] == "mansion"
    assert item["propertyName"] == "パークホームズ渋谷"
    assert item["pageUrl"] == mansion.pageUrl
    assert item["price"] == 65000000
    assert item["priceStr"] == "6,500万円"
    assert item["address"] == "東京都渋谷区神南1-1-1"
    assert item["prefecture"] == "東京都"
    assert item["city"] == "渋谷区"
    assert item["traffic"] == "JR山手線「渋谷」駅 徒歩6分"
    assert item["routes"] == [
        {"railway": "JR山手線", "station": "渋谷駅", "walkMinute": 6},
        {"railway": "東京メトロ銀座線", "station": "表参道", "walkMinute": 11},
    ]
    assert item["senyuMenseki"] == pytest.approx(68.5)
    assert item["tochiMenseki"] is None
    assert item["tatemonoMenseki"] is None
    assert item["madori"] == "2LDK"
    assert item["kouzou"] == "RC造"
    assert item["kaisu"] == "8階/14階建"
    assert item["chikunengetsu"] == "2015-03-01"
    assert item["chikunengetsuStr"] == "2015年3月"
    assert item["kanrihi"] == 18500
    assert item["syuzenTsumitate"] == 12000
    assert item["chidai"] == 5000
    assert item["grossYield"] is None
    assert item["annualRent"] is None
    assert item["currentStatus"] == "空室"
    assert item["inputDate"] is not None
    assert item["updateDateTime"] is not None

    eval_data = item["evaluation"]
    assert eval_data == {
        "firstStagePredictedPrice": 72000000.0,
        "firstStageP10Price": 68000000.0,
        "predictionUncertaintyRatio": 0.08,
        "isFirstStagePassed": True,
        "secondStagePredictedPrice": 74000000.0,
        "interiorScore": 4.2,
        "layoutScore": 4.0,
        "maintenanceScore": 4.5,
        "maintenanceComment": "管理状態良好",
        "investmentScore": 85.0,
        "cashflowScore": 78.0,
        "financeScore": 80.0,
        "totalInvestmentScore": 91.5,
        "monthlyLandRent": 5000,
        "landRentLiability": 120.0,
        "estimatedSekisanPrice": 69000000.0,
        "sekisanRatio": 1.06,
        "netOperatingIncome": 4200000.0,
        "debtService": 3100000.0,
        "cashFlow": 1100000.0,
        "dscr": 1.35,
        "cocReturn": 9.8,
        "expectedGrossYield": 6.8,
        "expectedNetYield": 5.4,
        "estimatedAnnualRent": 4800000,
        "dcfTheoreticalPrice": 7500,
        "plotShapeType": "regular",
        "plotShapeDescription": "整形地で接道良好",
        "shadowAreaRatio": 0.05,
        "frontageLengthEst": 8.5,
        "investmentRating": "",
    }

    assert item["municipalPotential"] == {
        "prefecture": "東京都",
        "city": "渋谷区",
        "populationGrowthRate": 3.45,
        "averageIncome": 8200,
        "totalPopulation": 243000,
        "incomeGrowthRate": 2.1,
        "populationDensity": 16080.5,
    }
    # Preferred exact railway_line match ("JR山手線") over higher-volume other line
    assert item["stationPotential"] == {
        "stationName": "渋谷",
        "railwayLine": "JR山手線",
        "passengerVolume": 370000,
    }


def test_viewer_api_ordering_filters_and_search(client):
    """Orders by total_investment_score DESC (nulls last), excludes delisted/duplicates, and filters by company/property_type/q."""
    m1 = _create_mitsui_mansion(idx=1, name="高スコア渋谷マンション", address="東京都渋谷区宇田川町1-1", station1="渋谷")
    m2 = _create_mitsui_mansion(idx=2, name="中スコア新宿マンション", address="東京都新宿区西新宿2-2", address2="新宿区", station1="新宿")
    m_delisted = _create_mitsui_mansion(idx=3, name="掲載終了マンション")
    m_dup = _create_mitsui_mansion(idx=4, name="重複マンション")
    apt = _create_sumifu_apartment(idx=1, name="世田谷プレミアムアパート")

    ev1 = _create_evaluation(prop=m1, company="mitsui", property_type="mansion", total_score=95.0)
    _create_evaluation(prop=m2, company="mitsui", property_type="mansion", total_score=None)
    _create_evaluation(prop=m_delisted, company="mitsui", property_type="mansion", total_score=99.0, is_published=False)
    _create_evaluation(prop=m_dup, company="mitsui", property_type="mansion", total_score=98.0, duplicate_of=ev1)
    _create_evaluation(prop=apt, company="sumifu", property_type="investmentapartment", total_score=88.0)

    # All active non-duplicate items ordered by score desc, nulls last
    resp = client.get(ENDPOINT)
    assert resp.status_code == 200
    items = resp.get_json()["items"]
    assert [it["propertyName"] for it in items] == [
        "高スコア渋谷マンション",
        "世田谷プレミアムアパート",
        "中スコア新宿マンション",
    ]
    # Check investment apartment fields
    apt_item = items[1]
    assert apt_item["grossYield"] == pytest.approx(7.25)
    assert apt_item["annualRent"] == 8700000
    assert apt_item["currentStatus"] == "満室稼働中"
    assert apt_item["tochiMenseki"] == pytest.approx(180.25)
    assert apt_item["tatemonoMenseki"] == pytest.approx(240.5)
    assert apt_item["kaisu"] == "地上3階建"

    # Filter by company
    resp_co = client.get(f"{ENDPOINT}?company=sumifu")
    assert [it["propertyName"] for it in resp_co.get_json()["items"]] == ["世田谷プレミアムアパート"]

    # Filter by canonical property_type alias ("apartment" matches "investmentapartment")
    resp_pt = client.get(f"{ENDPOINT}?property_type=apartment")
    assert [it["propertyName"] for it in resp_pt.get_json()["items"]] == ["世田谷プレミアムアパート"]

    # Free-text query q matching address / name / station
    resp_q = client.get(f"{ENDPOINT}?q=新宿")
    assert [it["propertyName"] for it in resp_q.get_json()["items"]] == ["中スコア新宿マンション"]

    resp_q_station = client.get(f"{ENDPOINT}?q=三軒茶屋")
    assert [it["propertyName"] for it in resp_q_station.get_json()["items"]] == ["世田谷プレミアムアパート"]

    # Limit query parameter
    resp_lim = client.get(f"{ENDPOINT}?limit=1")
    assert len(resp_lim.get_json()["items"]) == 1


def test_viewer_api_max_limit_capped_at_200(client):
    """Hard-caps response at 200 items even when more records exist or limit > 200."""
    mansions = [
        MitsuiMansion(
            propertyName=f"マンション{i}",
            pageUrl=f"https://www.rehouse.co.jp/buy/mansion/bkdetail/CAP{i:04d}/",
            price=50000000 + i * 10000,
            priceStr="5,000万円",
            address="東京都港区南青山1-1",
            address1="東京都",
            address2="港区",
        )
        for i in range(205)
    ]
    MitsuiMansion.objects.bulk_create(mansions)
    saved = list(MitsuiMansion.objects.order_by("pk"))
    evals = [
        PropertyEvaluation(
            company="mitsui",
            property_type="mansion",
            property_id=m.pk,
            property_url=m.pageUrl,
            total_investment_score=float(idx),
            is_published=True,
        )
        for idx, m in enumerate(saved)
    ]
    PropertyEvaluation.objects.bulk_create(evals)

    resp = client.get(f"{ENDPOINT}?limit=500")
    assert resp.status_code == 200
    items = resp.get_json()["items"]
    assert len(items) == 200
    assert items[0]["evaluation"]["totalInvestmentScore"] == 204.0
    assert items[-1]["evaluation"]["totalInvestmentScore"] == 5.0


def test_viewer_api_batch_join_avoids_n_plus_1_queries(client):
    """Batch-joins company tables, MunicipalPotential, and StationPotential in O(models) queries, not O(N)."""
    MunicipalPotential.objects.create(
        prefecture="東京都",
        city="渋谷区",
        population_growth_rate=Decimal("1.50"),
        average_income=7000,
    )
    MunicipalPotential.objects.create(
        prefecture="東京都",
        city="世田谷区",
        population_growth_rate=Decimal("1.20"),
        average_income=6800,
    )
    StationPotential.objects.create(
        station_name="渋谷",
        railway_line="JR山手線",
        passenger_volume=370000,
    )
    StationPotential.objects.create(
        station_name="三軒茶屋",
        railway_line="東急田園都市線",
        passenger_volume=130000,
    )

    for idx in range(1, 7):
        m = _create_mitsui_mansion(idx=idx, name=f"渋谷マンション{idx}")
        _create_evaluation(prop=m, company="mitsui", property_type="mansion", total_score=90.0 - idx)
    for idx in range(1, 5):
        a = _create_sumifu_apartment(idx=idx, name=f"世田谷アパート{idx}")
        _create_evaluation(prop=a, company="sumifu", property_type="investmentapartment", total_score=80.0 - idx)

    with CaptureQueriesContext(connection) as ctx:
        resp = client.get(ENDPOINT)

    assert resp.status_code == 200
    items = resp.get_json()["items"]
    assert len(items) == 10
    assert all(it["municipalPotential"] is not None for it in items)
    assert all(it["stationPotential"] is not None for it in items)
    # 1 ViewerPropertyIndex check + 2 PropertyEvaluation deferred join + 2 company tables + 1 Municipal + 1 Station = 7 queries
    assert len(ctx) <= 7, f"Expected batch queries (<=7), got {len(ctx)}: {[q['sql'] for q in ctx]}"


def test_viewer_api_fallbacks_and_error_handling(client):
    """Handles address1/address2 fallback from full address, highest-volume station fallback, pageUrl fallback, and 500 error safety."""
    StationPotential.objects.create(
        station_name="目黒",
        railway_line="東急目黒線",
        passenger_volume=95000,
    )
    StationPotential.objects.create(
        station_name="目黒",
        railway_line="JR山手線",
        passenger_volume=210000,
    )
    m = _create_mitsui_mansion(
        idx=10,
        name="フォールバック物件",
        address="東京都目黒区下目黒1-2-3",
        address1="",
        address2="",
        railway1="都営三田線",
        station1="目黒駅",
        walk1=4,
        railway2="",
        station2="",
        walk2=None,
    )
    # Deliberately store wrong property_id to test pageUrl batch fallback
    PropertyEvaluation.objects.create(
        company="mitsui",
        property_type="mansion",
        property_id=999999,
        property_url=m.pageUrl,
        total_investment_score=77.0,
        is_published=True,
    )
    # Orphaned evaluation whose source row does not exist should be skipped cleanly
    PropertyEvaluation.objects.create(
        company="mitsui",
        property_type="mansion",
        property_id=888888,
        property_url="https://www.rehouse.co.jp/buy/mansion/bkdetail/ORPHAN/",
        total_investment_score=99.0,
        is_published=True,
    )

    resp = client.get(ENDPOINT)
    assert resp.status_code == 200
    items = resp.get_json()["items"]
    assert len(items) == 1
    assert items[0]["prefecture"] == "東京都"
    assert items[0]["city"] == "目黒区"
    assert items[0]["municipalPotential"] is None
    # No exact railway match for 都営三田線 -> picks highest passenger_volume (JR山手線 210000)
    assert items[0]["stationPotential"] == {
        "stationName": "目黒",
        "railwayLine": "JR山手線",
        "passengerVolume": 210000,
    }

    # Unexpected error returns 500 without leaking raw exception message
    with patch("routes.viewer_api_routes._fetch_viewer_properties", side_effect=RuntimeError("sensitive-db-secret")):
        err_resp = client.get(ENDPOINT)
    assert err_resp.status_code == 500
    err_body = err_resp.get_json()
    assert err_body["success"] is False
    assert "sensitive-db-secret" not in str(err_body)


def test_viewer_api_helper_conversions():
    """Verify date/datetime string fallbacks and limit clamping helpers."""
    from routes.viewer_api_routes import _parse_limit, _to_iso_date, _to_iso_datetime

    assert _to_iso_date("2025-04-01") == "2025-04-01"
    assert _to_iso_date(datetime.datetime(2025, 4, 1, 9, 30, tzinfo=datetime.UTC)) == "2025-04-01"
    assert _to_iso_datetime("2025-04-01T09:30:00+00:00") == "2025-04-01T09:30:00+00:00"
    assert _parse_limit("invalid") == 200
    assert _parse_limit("0") == 1
    assert _parse_limit("999") == 200

