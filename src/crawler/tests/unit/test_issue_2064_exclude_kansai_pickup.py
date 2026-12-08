from types import SimpleNamespace
from unittest.mock import patch

import pytest

from package.ml import report_generator
from scripts.ops import send_recommendations as sr


def _make_prop(**kwargs):
    defaults = {
        "pageUrl": "https://example.com/prop/kansai-test-1",
        "price": 3000,
        "tochiKenri": "所有権",
        "setsudou": "南東 幅員6.0m 公道",
        "prefecture": "東京都",
        "city": "渋谷区",
        "address": "東京都渋谷区道玄坂1-1-1",
        "station1": "渋谷駅",
        "railwayWalkMinute1": 8,
        "busUse1": 0,
        "other": "",
        "biko": "",
        "title": "テストレジデンス",
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _make_eval(**kwargs):
    defaults = {
        "property_url": "https://example.com/prop/kansai-test-1",
        "property_type": "mansion",
        "company": "suumo",
        "first_stage_predicted_price": 4500.0,
        "second_stage_predicted_price": 4500.0,
        "estimated_sekisan_price": 3800.0,
        "p10_predicted_price": 3800.0,
        "investment_rating": None,
        "ai_evaluation_summary": None,
        "capital_gain_score": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


@pytest.mark.parametrize(
    "prop_kwargs,expected",
    [
        ({"prefecture": "大阪府", "city": "大阪市北区", "address": "大阪府大阪市北区梅田1-1-1"}, True),
        ({"prefecture": "京都府", "city": "京都市中京区", "address": "京都府京都市中京区烏丸通"}, True),
        ({"prefecture": "兵庫県", "city": "神戸市中央区", "address": "兵庫県神戸市中央区三宮町"}, True),
        ({"prefecture": "奈良県", "city": "奈良市", "address": "奈良県奈良市三条通"}, True),
        ({"prefecture": "滋賀県", "city": "大津市", "address": "滋賀県大津市浜大津"}, True),
        ({"prefecture": "和歌山県", "city": "和歌山市", "address": "和歌山県和歌山市本町"}, True),
        # prefectureが空でもaddress/shozaichiに関西府県が含まれる場合
        ({"prefecture": "", "city": "", "address": "大阪府吹田市江坂町1-1-1"}, True),
        ({"prefecture": "", "city": "", "address": "", "shozaichi": "兵庫県西宮市甲子園口"}, True),
        # 関西以外のエリアは通過
        ({"prefecture": "東京都", "city": "渋谷区", "address": "東京都渋谷区道玄坂1-1-1"}, False),
        ({"prefecture": "神奈川県", "city": "横浜市西区", "address": "神奈川県横浜市西区北幸"}, False),
        ({"prefecture": "埼玉県", "city": "さいたま市大宮区", "address": "埼玉県さいたま市大宮区桜木町"}, False),
        ({"prefecture": "千葉県", "city": "船橋市", "address": "千葉県船橋市本町"}, False),
        ({"prefecture": "愛知県", "city": "名古屋市中村区", "address": "愛知県名古屋市中村区名駅"}, False),
        ({"prefecture": "福岡県", "city": "福岡市中央区", "address": "福岡県福岡市中央区天神"}, False),
        # 住所情報が空の場合は誤検知しない
        ({"prefecture": "", "city": "", "address": ""}, False),
    ],
)
def test_is_kansai_area_property(prop_kwargs, expected):
    prop = _make_prop(**prop_kwargs)
    assert sr.is_kansai_area_property(prop) is expected


def test_evaluate_candidate_excludes_kansai_and_keeps_kanto():
    eval_rec = _make_eval()
    with patch.object(sr, "query_station_volume", return_value=50000):
        kansai_prop = _make_prop(
            prefecture="大阪府",
            city="大阪市北区",
            address="大阪府大阪市北区梅田1-1-1",
            station1="大阪駅",
        )
        is_rec, reason, priority = sr._evaluate_candidate(eval_rec, kansai_prop)
        assert is_rec is False
        assert reason == ""
        assert priority == 0.0

        kanto_prop = _make_prop(
            prefecture="東京都",
            city="渋谷区",
            address="東京都渋谷区道玄坂1-1-1",
            station1="渋谷駅",
        )
        is_rec_ok, reason_ok, priority_ok = sr._evaluate_candidate(eval_rec, kanto_prop)
        assert is_rec_ok is True
        assert "割安" in reason_ok
        assert priority_ok > 0.0


def test_build_rag_prompt_includes_kansai_exclusion_rule():
    prop = _make_prop()
    eval_rec = _make_eval()
    prompt = report_generator._build_rag_prompt(
        eval_rec=eval_rec,
        prop=prop,
        ptype_jp="中古マンション",
        asking_price_man=3000,
        address="東京都渋谷区道玄坂1-1-1",
        access="JR山手線 渋谷駅 徒歩8分",
        matched_kb=[],
        far_slack=None,
    )
    assert "関西" in prompt
    assert "大阪府" in prompt
    assert "兵庫県" in prompt


def test_apply_pickup_exclusion_guard_marks_kansai_address():
    report_data = {
        "exclude_from_pickup": False,
        "exclude_reason": "",
        "investment_rating": "AA",
        "capital_gain_score": 85,
    }
    report_generator._apply_pickup_exclusion_guard(
        report_data,
        site_text="",
        address="大阪府大阪市中央区難波1-1-1",
    )
    assert report_data["exclude_from_pickup"] is True
    assert "関西" in report_data["exclude_reason"]
    assert report_data["investment_rating"] == "B"
    assert report_data["capital_gain_score"] <= 20
