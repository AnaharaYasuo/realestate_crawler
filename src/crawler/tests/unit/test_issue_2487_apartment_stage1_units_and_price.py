# -*- coding: utf-8 -*-
"""
TDD tests for Issue #2487:
一棟アパート（invest_apartment）割安物件ピックアップの一次フィルタ追加条件:
1. 総戸数 8室以上（8室未満および総戸数未記載/不明は除外）
2. 売出価格 8,000万円未満（8,000万円以上は除外）
3. 既存の全一次フィルタ条件（借地権・再建築不可・接道未記載・狭小道路3m未満・擁壁・
   市街化調整区域・土砂災害/崖地・関西・郡部/村・バス・徒歩15分以上・過疎駅等）とのAND適用
4. 他種別（mansion / kodate / tochi / invest_kodate / 健美家/pp8/）には非適用
5. AI定性評価（report_generator.py）の二次防御ガード・プロンプト整合
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from package.ml import report_generator as rg
from scripts.ops import send_recommendations as sr


def _make_valid_apartment_prop(idx: int = 0, **overrides):
    defaults = {
        "pageUrl": f"https://example.com/apt/{idx}",
        "price": 50000000,  # 5,000万円 (< 8,000万円)
        "soukosu": 8,  # 8室 (>= 8室)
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


def _make_valid_eval(idx: int = 0, **overrides):
    defaults = {
        "id": idx,
        "property_url": f"https://example.com/apt/{idx}",
        "property_type": "investmentapartment",
        "first_stage_predicted_price": 12000.0,  # 1億2,000万円（割安率十分）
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


# ---------------------------------------------------------------------------
# 1. 定数および総戸数抽出ユーティリティ
# ---------------------------------------------------------------------------


def test_apartment_filter_constants():
    """MIN_INVEST_APARTMENT_UNITS=8, MAX_INVEST_APARTMENT_PRICE_MAN=8000 がSSOTで定義されていること"""
    assert rg.MIN_INVEST_APARTMENT_UNITS == 8
    assert rg.MAX_INVEST_APARTMENT_PRICE_MAN == 8000
    assert sr.MIN_INVEST_APARTMENT_UNITS == 8
    assert sr.MAX_INVEST_APARTMENT_PRICE_MAN == 8000


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({"soukosu": 8, "soukosuStr": ""}, 8),
        ({"soukosu": 12, "soukosuStr": ""}, 12),
        ({"soukosu": 7, "soukosuStr": ""}, 7),
        ({"soukosu": None, "total_units": 10, "soukosuStr": ""}, 10),
        ({"soukosu": None, "soukosuStr": "8戸"}, 8),
        ({"soukosu": None, "soukosuStr": "全10室"}, 10),
        ({"soukosu": None, "soukosuStr": "１２戸（住居10戸・店舗2戸）"}, 12),
        ({"soukosu": None, "soukosuStr": "9"}, 9),
        ({"soukosu": None, "soukosuStr": "", "madori": "1K×8戸"}, 8),
        ({"soukosu": None, "soukosuStr": "", "madori": "1R×6室、1LDK×2室"}, 8),
        ({"soukosu": None, "soukosuStr": "", "madori": "1K×4・1DK×3"}, 7),
        ({"soukosu": None, "soukosuStr": "", "biko": "総戸数：9戸 満室稼働中"}, 9),
        ({"soukosu": None, "soukosuStr": "", "propertyName": "全8室 世田谷アパート"}, 8),
        # 未記載・0・誤検出防止ケース
        ({"soukosu": 0, "soukosuStr": ""}, None),
        ({"soukosu": None, "soukosuStr": "-"}, None),
        ({"soukosu": None, "soukosuStr": "", "madori": "2LDK", "biko": "築8年・徒歩10分・地上3階建"}, None),
    ],
)
def test_extract_property_units(overrides, expected):
    """soukosu / total_units / soukosuStr / madori / 備考から総戸数が正確に抽出され誤検出しないこと"""
    prop = SimpleNamespace(
        soukosu=None,
        soukosuStr="",
        madori="",
        propertyName="テストアパート",
        biko="",
        other="",
    )
    for k, v in overrides.items():
        setattr(prop, k, v)
    assert rg.extract_property_units(prop) == expected


# ---------------------------------------------------------------------------
# 2. 一次フィルタ個別判定（境界値・未記載・他種別非干渉）
# ---------------------------------------------------------------------------


def test_invest_apartment_units_filter_boundaries():
    """一棟アパートは8室以上で通過、7室以下または未記載・0室は除外されること"""
    eval_apt = _make_valid_eval(property_type="investmentapartment")

    assert sr.is_invest_apartment_below_min_units(_make_valid_apartment_prop(soukosu=8), eval_rec=eval_apt) is False
    assert sr.is_invest_apartment_below_min_units(_make_valid_apartment_prop(soukosu=12), eval_rec=eval_apt) is False
    assert sr.is_invest_apartment_below_min_units(_make_valid_apartment_prop(soukosu=7, soukosuStr="7戸"), eval_rec=eval_apt) is True
    assert sr.is_invest_apartment_below_min_units(_make_valid_apartment_prop(soukosu=1, soukosuStr="1戸"), eval_rec=eval_apt) is True
    assert sr.is_invest_apartment_below_min_units(_make_valid_apartment_prop(soukosu=0, soukosuStr=""), eval_rec=eval_apt) is True
    assert sr.is_invest_apartment_below_min_units(_make_valid_apartment_prop(soukosu=None, soukosuStr=""), eval_rec=eval_apt) is True
    assert sr.is_invest_apartment_below_min_units(_make_valid_apartment_prop(soukosu=None, soukosuStr="全8室"), eval_rec=eval_apt) is False
    assert sr.is_invest_apartment_below_min_units(_make_valid_apartment_prop(soukosu=None, soukosuStr="6戸"), eval_rec=eval_apt) is True


def test_invest_apartment_price_filter_boundaries():
    """一棟アパートは8,000万円未満で通過、8,000万円以上（ちょうど含む）は除外されること"""
    eval_apt = _make_valid_eval(property_type="investmentapartment")

    # 円単位表記
    assert sr.is_invest_apartment_price_over_limit(_make_valid_apartment_prop(price=79990000), eval_rec=eval_apt) is False
    assert sr.is_invest_apartment_price_over_limit(_make_valid_apartment_prop(price=50000000), eval_rec=eval_apt) is False
    assert sr.is_invest_apartment_price_over_limit(_make_valid_apartment_prop(price=80000000), eval_rec=eval_apt) is True
    assert sr.is_invest_apartment_price_over_limit(_make_valid_apartment_prop(price=85000000), eval_rec=eval_apt) is True
    # 万円単位表記
    assert sr.is_invest_apartment_price_over_limit(_make_valid_apartment_prop(price=7999), eval_rec=eval_apt) is False
    assert sr.is_invest_apartment_price_over_limit(_make_valid_apartment_prop(price=8000), eval_rec=eval_apt) is True
    assert sr.is_invest_apartment_price_over_limit(_make_valid_apartment_prop(price=12000), eval_rec=eval_apt) is True


def test_non_apartment_property_types_are_not_filtered():
    """mansion / kodate / tochi / invest_kodate / 健美家/pp8/ は8室・8,000万円条件の対象外であること"""
    for ptype in ("mansion", "kodate", "tochi", "investmentkodate", "invest_kodate"):
        eval_rec = _make_valid_eval(property_type=ptype)
        prop = _make_valid_apartment_prop(soukosu=1, soukosuStr="1戸", price=120000000)
        assert sr.is_invest_apartment_below_min_units(prop, eval_rec=eval_rec) is False
        assert sr.is_invest_apartment_price_over_limit(prop, eval_rec=eval_rec) is False

    # 健美家 /pp8/（戸建賃貸）は property_type が investmentapartment でも invest_kodate 扱いのため非適用
    eval_pp8 = _make_valid_eval(
        property_type="investmentapartment",
        property_url="https://www.kenbiya.com/pp8/s/tokyo/re_12345",
    )
    prop_pp8 = _make_valid_apartment_prop(
        pageUrl="https://www.kenbiya.com/pp8/s/tokyo/re_12345",
        propertyName="世田谷区 戸建賃貸",
        soukosu=1,
        soukosuStr="1戸",
        price=90000000,
    )
    assert sr.is_invest_apartment_below_min_units(prop_pp8, eval_rec=eval_pp8) is False
    assert sr.is_invest_apartment_price_over_limit(prop_pp8, eval_rec=eval_pp8) is False


def test_legacy_magicmock_prop_is_not_falsely_excluded():
    """レガシー単体テストの未設定 MagicMock に対してクラッシュや誤除外しないこと"""
    eval_apt = _make_valid_eval(property_type="investmentapartment")
    mock_prop = MagicMock()
    mock_prop.price = 50000000
    assert sr.is_invest_apartment_below_min_units(mock_prop, eval_rec=eval_apt) is False
    assert sr.is_invest_apartment_price_over_limit(mock_prop, eval_rec=eval_apt) is False


# ---------------------------------------------------------------------------
# 3. _evaluate_candidate 統合テスト（既存条件とのAND動作）
# ---------------------------------------------------------------------------


def test_evaluate_candidate_applies_apartment_units_and_price_with_existing_filters():
    """_evaluate_candidate で一棟アパートに8室以上・8,000万円未満が既存条件に追加適用されること"""
    eval_apt = _make_valid_eval(property_type="investmentapartment", first_stage_predicted_price=15000.0)

    with patch("scripts.ops.send_recommendations.query_station_volume", return_value=100000):
        # 合格: 8室・7,990万円・既存条件全通過
        ok_prop = _make_valid_apartment_prop(soukosu=8, soukosuStr="8戸", price=79900000)
        is_rec, _, prio = sr._evaluate_candidate(eval_apt, ok_prop)
        assert is_rec is True
        assert prio > 0

        # 除外: 7室（8室未満）
        few_units_prop = _make_valid_apartment_prop(soukosu=7, soukosuStr="7戸", price=50000000)
        assert sr._evaluate_candidate(eval_apt, few_units_prop)[0] is False

        # 除外: 総戸数未記載
        missing_units_prop = _make_valid_apartment_prop(soukosu=None, soukosuStr="", price=50000000)
        assert sr._evaluate_candidate(eval_apt, missing_units_prop)[0] is False

        # 除外: 8,000万円ちょうど（8,000万円未満を満たさない）
        exact_limit_prop = _make_valid_apartment_prop(soukosu=10, soukosuStr="10戸", price=80000000)
        assert sr._evaluate_candidate(eval_apt, exact_limit_prop)[0] is False

        # 除外: 9,500万円（8,000万円超）
        over_limit_prop = _make_valid_apartment_prop(soukosu=12, soukosuStr="12戸", price=95000000)
        assert sr._evaluate_candidate(eval_apt, over_limit_prop)[0] is False

        # 既存条件とのAND検証: 8室・5,000万円でも既存条件NG（借地権 / 徒歩15分 / 狭小道路2.5m / 関西）なら除外
        assert sr._evaluate_candidate(eval_apt, _make_valid_apartment_prop(tochiKenri="定期借地権"))[0] is False
        assert sr._evaluate_candidate(eval_apt, _make_valid_apartment_prop(railwayWalkMinute1=15))[0] is False
        assert sr._evaluate_candidate(eval_apt, _make_valid_apartment_prop(setsudou="東 2.5m 公道", roadWidth=2.5))[0] is False
        assert sr._evaluate_candidate(eval_apt, _make_valid_apartment_prop(prefecture="大阪府", address="大阪府大阪市中央区1-1"))[0] is False

        # 他種別は非適用: マンション 1室・9,000万円でも割安なら通過
        eval_mansion = _make_valid_eval(property_type="mansion", first_stage_predicted_price=15000.0)
        mansion_prop = _make_valid_apartment_prop(soukosu=None, soukosuStr="", price=90000000)
        assert sr._evaluate_candidate(eval_mansion, mansion_prop)[0] is True

        # 投資戸建も非適用: 1戸・9,000万円でも割安なら通過
        eval_ikod = _make_valid_eval(property_type="investmentkodate", first_stage_predicted_price=15000.0)
        ikod_prop = _make_valid_apartment_prop(soukosu=1, soukosuStr="1戸", price=90000000)
        assert sr._evaluate_candidate(eval_ikod, ikod_prop)[0] is True


# ---------------------------------------------------------------------------
# 4. AI 定性評価 (report_generator.py) 二次防御・プロンプト検証
# ---------------------------------------------------------------------------


def test_report_generator_prompt_and_guard_enforce_apartment_units_and_price():
    """report_generator のプロンプトと _apply_pickup_exclusion_guard が一棟アパート8室以上・8,000万円未満を強制すること"""
    eval_apt = _make_valid_eval(property_type="investmentapartment")
    prop_ok = _make_valid_apartment_prop(soukosu=8, soukosuStr="8戸", price=79000000)

    prompt = rg._build_rag_prompt(
        eval_rec=eval_apt,
        prop=prop_ok,
        ptype_jp="一棟アパート",
        asking_price_man=7900,
        address="東京都世田谷区三軒茶屋1-1-1",
        access="東急田園都市線 三軒茶屋駅 徒歩8分",
        matched_kb=[],
        far_slack=None,
    )
    assert "8室未満" in prompt
    assert "8,000万円以上" in prompt
    assert "総戸数" in prompt

    # 通過ケース: 8室・7,900万円
    rep_ok = {"exclude_from_pickup": False, "exclude_reason": "", "investment_rating": "AA", "capital_gain_score": 82}
    rg._apply_pickup_exclusion_guard(
        rep_ok,
        site_text="総戸数8戸 満室稼働中",
        address="東京都世田谷区三軒茶屋1-1-1",
        prop=prop_ok,
        property_type="investmentapartment",
        eval_rec=eval_apt,
        asking_price_man=7900,
    )
    assert rep_ok["exclude_from_pickup"] is False
    assert rep_ok["investment_rating"] == "AA"

    # 除外ケース1: 7室
    prop_7 = _make_valid_apartment_prop(soukosu=7, soukosuStr="7戸", price=50000000)
    rep_7 = {"exclude_from_pickup": False, "exclude_reason": "", "investment_rating": "AA", "capital_gain_score": 80}
    rg._apply_pickup_exclusion_guard(
        rep_7,
        site_text="",
        address="東京都世田谷区三軒茶屋1-1-1",
        prop=prop_7,
        property_type="investmentapartment",
        eval_rec=eval_apt,
        asking_price_man=5000,
    )
    assert rep_7["exclude_from_pickup"] is True
    assert rep_7["investment_rating"] == "B"
    assert rep_7["capital_gain_score"] <= 20
    assert "8室" in rep_7["exclude_reason"]

    # 除外ケース2: 8,000万円ちょうど
    prop_8000 = _make_valid_apartment_prop(soukosu=10, soukosuStr="10戸", price=80000000)
    rep_8000 = {"exclude_from_pickup": False, "exclude_reason": "", "investment_rating": "AAA", "capital_gain_score": 90}
    rg._apply_pickup_exclusion_guard(
        rep_8000,
        site_text="",
        address="東京都世田谷区三軒茶屋1-1-1",
        prop=prop_8000,
        property_type="investmentapartment",
        eval_rec=eval_apt,
        asking_price_man=8000,
    )
    assert rep_8000["exclude_from_pickup"] is True
    assert rep_8000["investment_rating"] == "B"
    assert rep_8000["capital_gain_score"] <= 20
    assert "8,000万円" in rep_8000["exclude_reason"]

    # 非適用ケース: 区分マンション（9,000万円・総戸数None）は除外しない
    eval_mansion = _make_valid_eval(property_type="mansion")
    prop_mansion = _make_valid_apartment_prop(soukosu=None, soukosuStr="", price=90000000)
    rep_mansion = {"exclude_from_pickup": False, "exclude_reason": "", "investment_rating": "AA", "capital_gain_score": 85}
    rg._apply_pickup_exclusion_guard(
        rep_mansion,
        site_text="",
        address="東京都世田谷区三軒茶屋1-1-1",
        prop=prop_mansion,
        property_type="mansion",
        eval_rec=eval_mansion,
        asking_price_man=9000,
    )
    assert rep_mansion["exclude_from_pickup"] is False
    assert rep_mansion["investment_rating"] == "AA"
