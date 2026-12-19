# -*- coding: utf-8 -*-
"""
TDD tests for Issue #2316:
1. DB-level pre-filtering of hard-filter columns (is_unbuildable, monthly_land_rent, retaining_wall_risk) and expanded scan limit before Stage 1.
2. Kenbiya /pp8/ (戸建賃貸) and kodate-chintai investment properties are routed to invest_kodate (#goodproperty-invest-kodate) instead of invest_apartment or residential kodate.
3. Selective category re-run via send_recommendations(target_categories={"invest_kodate"}).
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from scripts.ops import send_recommendations as sr


def _make_prop(idx: int = 0, **overrides):
    defaults = {
        "pageUrl": f"https://www.kenbiya.com/pp8/s/saitama/fujimino-shi/re_test{idx}/",
        "price": 15000000,
        "propertyName": f"埼玉県ふじみ野市 戸建賃貸_{idx}",
        "address": "埼玉県ふじみ野市上福岡1-1-1",
        "address1": "",
        "address2": "",
        "address3": "",
        "addressKyoto": "",
        "prefecture": "埼玉県",
        "city": "ふじみ野市",
        "setsudou": "南 4.5m 公道 接面8.0m",
        "tochiKenri": "所有権",
        "other": "",
        "biko": "",
        "chisei": "平坦",
        "station1": "上福岡駅",
        "railwayWalkMinute1": 8,
        "busUse1": 0,
        "busWalkMinute1": 0,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_eval(idx: int = 0, **overrides):
    defaults = {
        "id": idx,
        "company": "kenbiya",
        "property_url": f"https://www.kenbiya.com/pp8/s/saitama/fujimino-shi/re_test{idx}/",
        "property_type": "investmentapartment",
        "first_stage_predicted_price": 3000.0,
        "second_stage_predicted_price": None,
        "total_investment_score": 80.0,
        "investment_score": 80.0,
        "estimated_sekisan_price": None,
        "dcf_theoretical_price": None,
        "first_stage_p10_price": 2200.0,
        "retaining_wall_risk": "none",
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
# 1. Kenbiya /pp8/ & 戸建賃貸 classification and channel routing
# ---------------------------------------------------------------------------


def test_is_kenbiya_invest_kodate_detects_pp8_urls():
    """kenbiya.com/pp8/ URL を投資用戸建（戸建賃貸）と判定し、/pp2/・/pp3/ は False とすること"""
    rec_pp8 = _make_eval(property_url="https://www.kenbiya.com/pp8/s/saitama/honjo-shi/re_4841459rd1/")
    rec_pp2 = _make_eval(property_url="https://www.kenbiya.com/pp2/s/kanagawa/yokohama-shi/re_1234567abc/")
    rec_pp3 = _make_eval(property_url="https://www.kenbiya.com/pp3/t/aichi/nagoya-shi/re_7654321xyz/")

    assert sr.is_kenbiya_invest_kodate(rec_pp8) is True
    assert sr.is_kenbiya_invest_kodate(rec_pp2) is False
    assert sr.is_kenbiya_invest_kodate(rec_pp3) is False


def test_kenbiya_pp8_with_misclassified_property_type_routes_to_invest_kodate():
    """kenbiya.com/pp8/ が property_type=investmentapartment や kodate でも invest_kodate / goodproperty-invest-kodate になること"""
    for bad_ptype in ("investmentapartment", "apartment", "kodate", "investment"):
        rec = _make_eval(property_type=bad_ptype)
        prop = _make_prop()

        assert sr._get_property_category(rec.property_type, eval_rec=rec, prop=prop) == "investment"
        assert sr._classify_investment_subchannel(rec, prop) == "invest_kodate"

        with patch.dict("os.environ", {}, clear=False):
            ch = sr._get_target_slack_channel(rec, prop, prop.propertyName)
            assert ch == "goodproperty-invest-kodate"

        ptype_jp, *_ = sr._extract_property_display_info(prop, rec)
        assert ptype_jp == sr.LABEL_INVEST_KODATE


def test_kodate_chintai_name_in_investment_apartment_routes_to_invest_kodate_unless_building():
    """投資物件の物件名に『戸建賃貸』があり建物キーワードが無い場合は invest_kodate、一棟アパート等は invest_apartment"""
    rec_kod = _make_eval(
        property_type="investmentapartment",
        property_url="https://example.com/invest/1",
    )
    prop_kod = _make_prop(
        pageUrl="https://example.com/invest/1",
        propertyName="横浜市港北区 戸建賃貸",
    )
    assert sr._classify_investment_subchannel(rec_kod, prop_kod) == "invest_kodate"

    rec_apt = _make_eval(
        property_type="investmentapartment",
        property_url="https://www.kenbiya.com/pp2/s/kanagawa/yokohama-shi/re_999/",
    )
    prop_apt = _make_prop(
        pageUrl="https://www.kenbiya.com/pp2/s/kanagawa/yokohama-shi/re_999/",
        propertyName="横浜市港北区 一棟売りアパート",
    )
    assert sr._classify_investment_subchannel(rec_apt, prop_apt) == "invest_apartment"


def test_stage1_puts_kenbiya_pp8_into_invest_kodate_quota_not_apartment():
    """Stage 1 で kenbiya.com/pp8/ が invest_kodate 枠（70件）に入り、invest_apartment 枠を侵食しないこと"""
    matched = []
    # 75件の /pp2/ アパート
    for i in range(75):
        rec = _make_eval(
            idx=i,
            property_type="investmentapartment",
            property_url=f"https://www.kenbiya.com/pp2/s/tokyo/re_apt{i}/",
        )
        prop = _make_prop(
            idx=i,
            pageUrl=rec.property_url,
            propertyName=f"東京都一棟アパート_{i}",
        )
        matched.append((200.0 - i, rec, prop, "割安"))

    # 15件の /pp8/ 戸建賃貸（DB上の property_type が investmentapartment と kodate の混在）
    for i in range(15):
        ptype = "investmentapartment" if i % 2 == 0 else "kodate"
        rec = _make_eval(
            idx=1000 + i,
            property_type=ptype,
            property_url=f"https://www.kenbiya.com/pp8/s/saitama/re_kod{i}/",
        )
        prop = _make_prop(
            idx=1000 + i,
            pageUrl=rec.property_url,
            propertyName=f"埼玉県 戸建賃貸_{i}",
        )
        matched.append((190.0 - i, rec, prop, "割安"))

    by_cat = sr._select_stage1_candidates(matched)
    assert len(by_cat["kodate"]) == 0
    apt_items = [c for c in by_cat["investment"] if sr._classify_investment_subchannel(c[1], c[2]) == "invest_apartment"]
    kod_items = [c for c in by_cat["investment"] if sr._classify_investment_subchannel(c[1], c[2]) == "invest_kodate"]
    assert len(apt_items) == 70
    assert len(kod_items) == 15


# ---------------------------------------------------------------------------
# 2. DB-level pre-filtering & expanded scan limit
# ---------------------------------------------------------------------------


def test_fetch_recommendation_candidates_applies_db_prefilters_and_expanded_limit():
    """_fetch_recommendation_candidates がデフォルト limit >= 8000 かつ DB事前ハードフィルタを適用すること"""
    sig = inspect.signature(sr._fetch_recommendation_candidates)
    assert sig.parameters["limit"].default >= 8000

    mock_qs = MagicMock()
    mock_qs.exclude.return_value = mock_qs
    mock_qs.filter.return_value = mock_qs
    mock_qs.order_by.return_value = mock_qs
    mock_qs.__getitem__.return_value = []

    with patch.object(sr.PropertyEvaluation.objects, "filter", return_value=mock_qs):
        sr._fetch_recommendation_candidates()

    combined = " ".join(str(call.args[0]) for call in mock_qs.exclude.call_args_list if call.args)
    assert "is_unbuildable" in combined
    assert "monthly_land_rent" in combined
    assert "retaining_wall_risk" in combined


# ---------------------------------------------------------------------------
# 3. Selective category re-run (target_categories={"invest_kodate"})
# ---------------------------------------------------------------------------


def test_send_recommendations_target_categories_dispatches_only_invest_kodate():
    """target_categories={'invest_kodate'} 指定時、投資戸建（kenbiya /pp8/ 含む）のみ最大5件配信されること"""
    mock_candidates = []
    prop_lookup = {}
    idx = 0

    # 他種別（配信されてはいけない）
    for ptype, url_prefix, name in (
        ("mansion", "https://example.com/mansion/", "テストマンション"),
        ("kodate", "https://example.com/kodate/", "テスト実需戸建"),
        ("tochi", "https://example.com/tochi/", "テスト土地"),
        ("investmentapartment", "https://www.kenbiya.com/pp2/s/tokyo/re_apt", "東京都 一棟売りアパート"),
    ):
        for i in range(3):
            idx += 1
            url = f"{url_prefix}{i}/"
            rec = _make_eval(idx=idx, property_type=ptype, property_url=url)
            prop = _make_prop(idx=idx, pageUrl=url, propertyName=f"{name}_{i}")
            mock_candidates.append(rec)
            prop_lookup[url] = prop

    # 投資戸建（kenbiya /pp8/ 6件 + 通常 investmentkodate 2件）
    for i in range(6):
        idx += 1
        url = f"https://www.kenbiya.com/pp8/s/saitama/re_pp8_{i}/"
        rec = _make_eval(idx=idx, property_type="investmentapartment", property_url=url)
        prop = _make_prop(idx=idx, pageUrl=url, propertyName=f"埼玉県 戸建賃貸_{i}")
        mock_candidates.append(rec)
        prop_lookup[url] = prop

    for i in range(2):
        idx += 1
        url = f"https://www.stepon.co.jp/pro/detail_ikod_{i}/"
        rec = _make_eval(idx=idx, company="stepon", property_type="investmentkodate", property_url=url)
        prop = _make_prop(idx=idx, pageUrl=url, propertyName=f"世田谷区 収益戸建_{i}")
        mock_candidates.append(rec)
        prop_lookup[url] = prop

    dispatched: list[tuple[str, str]] = []

    def fake_dispatch(eval_rec, prop, reason, report_data=None):
        ch = sr._get_target_slack_channel(eval_rec, prop, prop.propertyName)
        dispatched.append((eval_rec.property_url, ch))
        return True

    with patch.object(sr, "close_old_connections"), \
         patch.object(sr, "connections"), \
         patch.object(sr, "bound_mysql_timeouts"), \
         patch.object(sr, "_notify_status"), \
         patch.object(sr, "_record_recommendation_heartbeat"), \
         patch.object(sr, "ensure_station_cache"), \
         patch.object(sr, "query_station_volume", return_value=100000), \
         patch.object(sr, "_fetch_recommendation_candidates", return_value=mock_candidates), \
         patch.object(sr, "batch_resolve_properties", return_value=prop_lookup), \
         patch.object(sr, "generate_professional_and_danchou_report", return_value={"investment_rating": "AA", "exclude_from_pickup": False}), \
         patch.object(sr, "_dispatch_single_recommendation", side_effect=fake_dispatch), \
         patch.object(sr.time, "sleep"):
        sr.send_recommendations(target_categories={"invest_kodate"})

    assert len(dispatched) == 5
    assert all(ch == "goodproperty-invest-kodate" for _, ch in dispatched)
    assert all(("/pp8/" in url or "detail_ikod_" in url) for url, _ in dispatched)
