# -*- coding: utf-8 -*-
"""
TDD tests for Issue #2495:
割安物件ピックアップ・フィルタ条件の Cloud SQL 設定化・動的読込・将来UI向け Viewer API・運用CLI
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from package.ml import recommendation_filter_config as rfc
from package.ml import report_generator as rg
from package.models.recommendation_filter_config import RecommendationFilterConfig
from scripts.ops import manage_recommendation_filters as cli
from scripts.ops import send_recommendations as sr


def _make_prop(idx: int = 0, **overrides):
    defaults = {
        "pageUrl": f"https://example.com/apt/{idx}",
        "price": 50000000,
        "soukosu": 8,
        "soukosuStr": "8戸",
        "propertyName": f"テスト一棟アパート_{idx}",
        "address": "東京都世田谷区三軒茶屋1-1-1",
        "prefecture": "東京都",
        "city": "世田谷区",
        "setsudou": "南 4.5m 公道 接面8.0m",
        "roadWidth": 4.5,
        "tochiKenri": "所有権",
        "other": "",
        "biko": "",
        "chisei": "平坦",
        "station1": "三軒茶屋駅",
        "railwayWalkMinute1": 8,
        "busUse1": 0,
        "busWalkMinute1": 0,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_eval(idx: int = 0, **overrides):
    defaults = {
        "id": idx,
        "property_url": f"https://example.com/apt/{idx}",
        "property_type": "investmentapartment",
        "first_stage_predicted_price": 15000.0,
        "second_stage_predicted_price": None,
        "total_investment_score": 80.0,
        "investment_score": 80.0,
        "estimated_sekisan_price": None,
        "dcf_theoretical_price": None,
        "first_stage_p10_price": None,
        "retaining_wall_risk": "none",
        "road_width_est": None,
        "investment_rating": "",
        "ai_evaluation_summary": "",
        "capital_gain_score": None,
        "is_slack_notified": False,
        "is_published": True,
        "needs_recrawl": False,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@pytest.fixture
def clean_filter_config_table():
    RecommendationFilterConfig.objects.all().delete()
    yield
    RecommendationFilterConfig.objects.all().delete()


@pytest.fixture
def viewer_client(monkeypatch):
    import main

    monkeypatch.setenv("ESTIMATION_API_KEY", "test-api-key")
    monkeypatch.setenv("VIEWER_ALLOWED_EMAILS", "admin@example.com")
    monkeypatch.delenv("IS_CLOUD", raising=False)
    monkeypatch.delenv("K_SERVICE", raising=False)
    main.app.config["TESTING"] = True
    with main.app.test_client() as client:
        yield client


# ---------------------------------------------------------------------------
# 1. 設定スキーマ・バリデーション・DB永続化・フォールバック
# ---------------------------------------------------------------------------


def test_default_config_matches_current_rules():
    """ビルトインデフォルト設定が現行の全フィルタ仕様と一致すること"""
    cfg = rfc.get_default_recommendation_filter_config()
    assert cfg.common.lookback_days == 30
    assert cfg.common.min_discount_pct == 15.0
    assert cfg.common.max_realistic_discount_pct == 85.0
    assert cfg.common.max_realistic_valuation_ratio == 6.0
    assert cfg.common.max_walk_minutes == 14
    assert cfg.common.min_station_passenger_volume == 10000
    assert cfg.common.min_road_width_m == 3.0
    assert "大阪府" in cfg.common.excluded_prefectures

    apt = cfg.categories["invest_apartment"]
    assert apt.enabled is True
    assert apt.stage1_quota == 70
    assert apt.stage2_quota == 5
    assert apt.min_units == 8
    assert apt.require_units_known is True
    assert apt.max_price_man == 8000
    assert apt.max_price_inclusive is False


def test_db_persistence_partial_merge_versioning_and_fallback(clean_filter_config_table):
    """DB保存・バージョン増加・前方互換マージ・リセット・DB障害フォールバックが動作すること"""
    # 未登録時はデフォルト返却 (source="default")
    loaded_default, meta_default = rfc.load_recommendation_filter_config_with_meta()
    assert meta_default["source"] == "default"
    assert meta_default["version"] == 0
    assert loaded_default.categories["invest_apartment"].min_units == 8

    # 保存 (v1)
    saved, meta1 = rfc.save_recommendation_filter_config(
        {
            "common": {"max_walk_minutes": 12},
            "categories": {
                "invest_apartment": {"min_units": 6, "max_price_man": 10000},
            },
        },
        partial=True,
        updated_by="admin@example.com",
        note="6室・1億未満へ緩和",
    )
    assert meta1["source"] == "db"
    assert meta1["version"] == 1
    assert meta1["updated_by"] == "admin@example.com"
    assert meta1["note"] == "6室・1億未満へ緩和"
    assert saved.common.max_walk_minutes == 12
    assert saved.categories["invest_apartment"].min_units == 6
    assert saved.categories["invest_apartment"].max_price_man == 10000
    # 未指定項目はデフォルトを保持
    assert saved.categories["invest_apartment"].stage1_quota == 70

    # 部分更新 (v2) + 楽観ロック検証
    saved2, meta2 = rfc.save_recommendation_filter_config(
        {"categories": {"invest_kodate": {"max_price_man": 2000}}},
        partial=True,
        expected_version=1,
        updated_by="admin@example.com",
    )
    assert meta2["version"] == 2
    assert saved2.categories["invest_apartment"].min_units == 6
    assert saved2.categories["invest_kodate"].max_price_man == 2000

    # 古い expected_version では競合エラー
    with pytest.raises(rfc.ConfigVersionConflictError):
        rfc.save_recommendation_filter_config(
            {"common": {"max_walk_minutes": 10}},
            partial=True,
            expected_version=1,
        )

    # DB障害時は例外を握りつぶさず安全にデフォルトへフォールバック
    with patch.object(RecommendationFilterConfig.objects, "filter", side_effect=RuntimeError("DB unavailable")):
        fallback_cfg, fallback_meta = rfc.load_recommendation_filter_config_with_meta()
    assert fallback_meta["source"] == "default"
    assert fallback_cfg.categories["invest_apartment"].min_units == 8

    # リセット
    reset_cfg, reset_meta = rfc.reset_recommendation_filter_config(updated_by="admin@example.com")
    assert reset_meta["version"] == 3
    assert reset_cfg.categories["invest_apartment"].min_units == 8
    assert reset_cfg.categories["invest_apartment"].max_price_man == 8000


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"unknown_section": {}},
        {"common": {"unknown_key": 1}},
        {"common": {"max_walk_minutes": -1}},
        {"common": {"min_discount_pct": 90.0, "max_realistic_discount_pct": 85.0}},
        {"common": {"excluded_prefectures": "大阪府"}},
        {"categories": {"unknown_cat": {"enabled": True}}},
        {"categories": {"invest_apartment": {"min_price_man": 8000, "max_price_man": 5000}}},
        {"categories": {"invest_apartment": {"min_units": 0}}},
        {"categories": {"invest_apartment": {"stage1_quota": -5}}},
    ],
)
def test_validation_rejects_invalid_config(bad_payload):
    """不正なキー・型・範囲・整合性違反が ValueError で拒否されること"""
    with pytest.raises(ValueError):
        rfc.validate_and_build_filter_config(bad_payload)


def test_schema_metadata_contains_common_and_categories():
    """UI自動生成用スキーマメタデータに共通・種別別定義が含まれること"""
    schema = rfc.get_recommendation_filter_schema()
    assert "common" in schema
    assert "categories" in schema
    assert "category_fields" in schema
    assert "invest_apartment" in schema["categories"]
    field_keys = {f["key"] for f in schema["category_fields"]}
    assert {"enabled", "stage1_quota", "stage2_quota", "min_units", "max_price_man", "max_price_inclusive"}.issubset(
        field_keys
    )


# ---------------------------------------------------------------------------
# 2. send_recommendations.py 動的設定連動
# ---------------------------------------------------------------------------


def test_evaluate_candidate_reflects_dynamic_config():
    """_evaluate_candidate が動的設定（戸数・価格・包含フラグ・他種別価格・共通条件ON/OFF・除外県）に従うこと"""
    custom_cfg = rfc.validate_and_build_filter_config(
        {
            "common": {
                "max_walk_minutes": 20,
                "min_station_passenger_volume": 5000,
                "min_road_width_m": 2.0,
                "exclude_leasehold": False,
                "excluded_prefectures": ["福岡県"],
            },
            "categories": {
                "invest_apartment": {
                    "min_units": 6,
                    "max_price_man": 10000,
                    "max_price_inclusive": True,
                },
                "invest_kodate": {
                    "max_price_man": 2000,
                    "max_price_inclusive": False,
                },
                "mansion": {
                    "enabled": False,
                },
            },
        }
    )

    eval_apt = _make_eval(property_type="investmentapartment", first_stage_predicted_price=20000.0)
    with patch("scripts.ops.send_recommendations.query_station_volume", return_value=6000):
        # 6室・10,000万円（inclusive=True）・徒歩18分・道路2.5m・借地・大阪 → 新設定ではすべて通過！
        prop_relaxed = _make_prop(
            soukosu=6,
            soukosuStr="6戸",
            price=100000000,
            railwayWalkMinute1=18,
            setsudou="南 2.5m 公道",
            roadWidth=2.5,
            tochiKenri="借地権",
            prefecture="大阪府",
            address="大阪府大阪市北区1-1",
        )
        assert sr._evaluate_candidate(eval_apt, prop_relaxed, filter_config=custom_cfg)[0] is True

        # 5室は新設定（6室以上）でも除外
        assert sr._evaluate_candidate(eval_apt, _make_prop(soukosu=5, soukosuStr="5戸"), filter_config=custom_cfg)[0] is False
        # 10,001万円は除外
        assert sr._evaluate_candidate(eval_apt, _make_prop(soukosu=6, price=100010000), filter_config=custom_cfg)[0] is False
        # 福岡県は新設定の除外都道府県なので除外
        assert (
            sr._evaluate_candidate(
                eval_apt,
                _make_prop(soukosu=6, prefecture="福岡県", address="福岡県福岡市中央区1-1"),
                filter_config=custom_cfg,
            )[0]
            is False
        )

        # invest_kodate: 2,000万円未満設定 → 1,800万円通過、2,000万円除外
        eval_ikod = _make_eval(property_type="investmentkodate", first_stage_predicted_price=5000.0)
        assert sr._evaluate_candidate(eval_ikod, _make_prop(soukosu=1, price=18000000), filter_config=custom_cfg)[0] is True
        assert sr._evaluate_candidate(eval_ikod, _make_prop(soukosu=1, price=20000000), filter_config=custom_cfg)[0] is False

        # mansion: enabled=False → 割安でも除外
        eval_mansion = _make_eval(property_type="mansion", first_stage_predicted_price=10000.0)
        assert sr._evaluate_candidate(eval_mansion, _make_prop(soukosu=None, price=40000000), filter_config=custom_cfg)[0] is False


# ---------------------------------------------------------------------------
# 3. report_generator.py 動的設定連動（プロンプト ＆ 二次防御ガード）
# ---------------------------------------------------------------------------


def test_report_generator_prompt_and_guard_use_dynamic_config():
    """report_generator のプロンプトと _apply_pickup_exclusion_guard が動的設定値を反映すること"""
    custom_cfg = rfc.validate_and_build_filter_config(
        {
            "common": {
                "max_walk_minutes": 19,
                "min_station_passenger_volume": 5000,
                "min_road_width_m": 2.5,
                "excluded_prefectures": ["福岡県"],
            },
            "categories": {
                "invest_apartment": {
                    "min_units": 6,
                    "max_price_man": 10000,
                    "max_price_inclusive": False,
                },
            },
        }
    )

    eval_apt = _make_eval(property_type="investmentapartment")
    prop_6 = _make_prop(soukosu=6, soukosuStr="6戸", price=90000000, prefecture="大阪府", address="大阪府大阪市中央区1-1")

    prompt = rg._build_rag_prompt(
        eval_rec=eval_apt,
        prop=prop_6,
        ptype_jp="一棟アパート",
        asking_price_man=9000,
        address="大阪府大阪市中央区1-1",
        access="御堂筋線 本町駅 徒歩8分",
        matched_kb=[],
        far_slack=None,
        filter_config=custom_cfg,
    )
    assert "6室未満" in prompt
    assert "10,000万円以上" in prompt
    assert "福岡県" in prompt
    assert "2.5m未満" in prompt

    # 6室・9,000万円・大阪は新設定では通過
    rep_ok = {"exclude_from_pickup": False, "exclude_reason": "", "investment_rating": "AA", "capital_gain_score": 82}
    rg._apply_pickup_exclusion_guard(
        rep_ok,
        site_text="",
        address="大阪府大阪市中央区1-1",
        prop=prop_6,
        property_type="investmentapartment",
        eval_rec=eval_apt,
        asking_price_man=9000,
        filter_config=custom_cfg,
    )
    assert rep_ok["exclude_from_pickup"] is False

    # 福岡県は新設定で除外
    rep_fuk = {"exclude_from_pickup": False, "exclude_reason": "", "investment_rating": "AA", "capital_gain_score": 82}
    rg._apply_pickup_exclusion_guard(
        rep_fuk,
        site_text="",
        address="福岡県福岡市博多区1-1",
        prop=prop_6,
        property_type="investmentapartment",
        eval_rec=eval_apt,
        asking_price_man=9000,
        filter_config=custom_cfg,
    )
    assert rep_fuk["exclude_from_pickup"] is True
    assert "福岡県" in rep_fuk["exclude_reason"]


# ---------------------------------------------------------------------------
# 4. Viewer REST API (GET / PUT / PATCH / OPTIONS) ＆ 認証
# ---------------------------------------------------------------------------


def test_viewer_recommendation_filters_api_crud_and_auth(viewer_client, clean_filter_config_table):
    """GET/PUT/PATCH /api/viewer/recommendation-filters の認証・CRUD・楽観ロック・リセット・CORSを検証"""
    headers = {
        "X-API-KEY": "test-api-key",
        "X-Viewer-User-Email": "admin@example.com",
    }

    # 1. 未認証は拒否 (401/403)
    unauth = viewer_client.get("/api/viewer/recommendation-filters")
    assert unauth.status_code in (401, 403)

    # 2. CORS OPTIONS で PUT / PATCH が許可されていること
    opt = viewer_client.options("/api/viewer/recommendation-filters")
    assert opt.status_code == 200
    allow_methods = opt.headers.get("Access-Control-Allow-Methods", "")
    assert "PUT" in allow_methods
    assert "PATCH" in allow_methods

    # 3. GET: 初期状態は default
    res_get = viewer_client.get("/api/viewer/recommendation-filters", headers=headers)
    assert res_get.status_code == 200
    body = res_get.get_json()
    assert body["source"] == "default"
    assert body["version"] == 0
    assert body["config"]["categories"]["invest_apartment"]["min_units"] == 8
    assert body["config"]["categories"]["invest_apartment"]["max_price_man"] == 8000
    assert "schema" in body and "defaults" in body

    # 4. PUT: 全量/基準マージ更新
    res_put = viewer_client.put(
        "/api/viewer/recommendation-filters",
        headers=headers,
        json={
            "config": {
                "categories": {
                    "invest_apartment": {"min_units": 10, "max_price_man": 9000},
                }
            },
            "note": "UI設定テスト",
        },
    )
    assert res_put.status_code == 200
    put_body = res_put.get_json()
    assert put_body["source"] == "db"
    assert put_body["version"] == 1
    assert put_body["updated_by"] == "admin@example.com"
    assert put_body["config"]["categories"]["invest_apartment"]["min_units"] == 10
    assert put_body["config"]["categories"]["invest_apartment"]["max_price_man"] == 9000

    # 5. PATCH: 部分更新（他項目を保持）
    res_patch = viewer_client.patch(
        "/api/viewer/recommendation-filters",
        headers=headers,
        json={
            "config": {"common": {"max_walk_minutes": 10}},
            "expected_version": 1,
        },
    )
    assert res_patch.status_code == 200
    patch_body = res_patch.get_json()
    assert patch_body["version"] == 2
    assert patch_body["config"]["common"]["max_walk_minutes"] == 10
    assert patch_body["config"]["categories"]["invest_apartment"]["min_units"] == 10

    # 6. 楽観ロック競合 -> 409
    res_conflict = viewer_client.patch(
        "/api/viewer/recommendation-filters",
        headers=headers,
        json={
            "config": {"common": {"max_walk_minutes": 12}},
            "expected_version": 1,
        },
    )
    assert res_conflict.status_code == 409

    # 7. 不正値 -> 400
    res_bad = viewer_client.put(
        "/api/viewer/recommendation-filters",
        headers=headers,
        json={"config": {"common": {"max_walk_minutes": -5}}},
    )
    assert res_bad.status_code == 400

    # 8. リセット
    res_reset = viewer_client.put(
        "/api/viewer/recommendation-filters",
        headers=headers,
        json={"reset": True, "note": "初期値に戻す"},
    )
    assert res_reset.status_code == 200
    reset_body = res_reset.get_json()
    assert reset_body["version"] == 3
    assert reset_body["config"]["categories"]["invest_apartment"]["min_units"] == 8
    assert reset_body["config"]["common"]["max_walk_minutes"] == 14


# ---------------------------------------------------------------------------
# 5. 運用 CLI (manage_recommendation_filters.py)
# ---------------------------------------------------------------------------


def test_manage_recommendation_filters_cli(clean_filter_config_table, capsys):
    """CLI の --set / --show / --reset でDB設定を安全に変更できること"""
    rc = cli.main(
        [
            "--set",
            "categories.invest_apartment.min_units=6",
            "--set",
            "categories.invest_apartment.max_price_man=10000",
            "--note",
            "CLI更新テスト",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["version"] == 1
    assert out["config"]["categories"]["invest_apartment"]["min_units"] == 6
    assert out["config"]["categories"]["invest_apartment"]["max_price_man"] == 10000

    rc_show = cli.main(["--show"])
    assert rc_show == 0
    show_out = json.loads(capsys.readouterr().out)
    assert show_out["config"]["categories"]["invest_apartment"]["min_units"] == 6

    rc_reset = cli.main(["--reset"])
    assert rc_reset == 0
    reset_out = json.loads(capsys.readouterr().out)
    assert reset_out["config"]["categories"]["invest_apartment"]["min_units"] == 8
