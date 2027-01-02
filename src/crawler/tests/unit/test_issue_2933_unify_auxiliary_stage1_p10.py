"""Issue #2933: 補助一次評価3経路 (api.py / fast_reevaluate / repair_anomalous) の P10 基準・異常値除外 SSOT 統一テスト"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from package.models.evaluation import PropertyEvaluation


def test_apply_stage1_prediction_fields_enforces_p10_and_anomaly_exclusion():
    from package.ml.evaluation.record_builder import apply_stage1_prediction_fields

    normal_prop = SimpleNamespace(
        price=42_000_000,
        propertyName="通常テスト戸建",
        pageUrl="https://example.com/2933/normal",
        tochiMenseki=100.0,
        tatemonoMenseki=95.0,
    )
    ev_a = SimpleNamespace(
        property_type="kodate",
        first_stage_predicted_price=None,
        first_stage_p10_price=None,
        prediction_uncertainty_ratio=None,
        p10_discount_pct=None,
        is_anomaly=False,
        anomaly_reason="",
        is_first_stage_passed=True,
    )
    # pred1 (5000) > asking (4200), but p10 (3800) < asking (4200) -> False
    passed_a = apply_stage1_prediction_fields(ev_a, 4200.0, 5000.0, 3800.0, prop=normal_prop)
    assert passed_a is False
    assert ev_a.first_stage_p10_price == Decimal(3800)
    assert ev_a.prediction_uncertainty_ratio == pytest.approx(0.24, abs=1e-4)
    assert ev_a.p10_discount_pct == pytest.approx((3800 - 4200) / 3800 * 100.0, abs=0.01)
    assert ev_a.is_first_stage_passed is False

    # p10 (4500) >= asking (4200), normal -> True
    passed_b = apply_stage1_prediction_fields(ev_a, 4200.0, 5000.0, 4500.0, prop=normal_prop)
    assert passed_b is True
    assert ev_a.is_first_stage_passed is True

    # p10 (4500) >= asking (4200), but area outlier -> is_anomaly=True & passed=False
    anom_prop = SimpleNamespace(
        price=42_000_000,
        propertyName="面積異常テスト戸建",
        pageUrl="https://example.com/2933/anom",
        tochiMenseki=200_000.0,
        tatemonoMenseki=95.0,
    )
    ev_c = SimpleNamespace(
        property_type="kodate",
        first_stage_predicted_price=None,
        first_stage_p10_price=None,
        prediction_uncertainty_ratio=None,
        p10_discount_pct=None,
        is_anomaly=False,
        anomaly_reason="",
        is_first_stage_passed=True,
    )
    passed_c = apply_stage1_prediction_fields(ev_c, 4200.0, 5000.0, 4500.0, prop=anom_prop)
    assert passed_c is False
    assert ev_c.is_anomaly is True
    assert ev_c.is_first_stage_passed is False


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_api_run_stage1_eval_uses_p10_and_blocks_anomaly():
    from package.api.api import ParseDetailPageAsyncBase
    from package.ml.predict import predict_first_stage as default_predict_first_stage

    class _DummyDetailRunner(ParseDetailPageAsyncBase):
        def _generateParser(self):
            return MagicMock()

        def _getLocalPararellLimit(self):
            return 1

        def _getCloudPararellLimit(self):
            return 1

        def _getTimeOutSecond(self):
            return 10

        def _getApiKey(self):
            return ""

    runner = _DummyDetailRunner()
    normal_item = SimpleNamespace(
        id=29331,
        propertyName="通常テスト土地",
        pageUrl="https://example.com/2933/tochi1",
        price=42_000_000,
        address="東京都世田谷区桜丘1-1-1",
        address1="東京都",
        address2="世田谷区桜丘1丁目",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=Decimal("110.0"),
        youseki=Decimal(150),
        kenpei=Decimal(60),
        chidai=None,
        chidaiStr="",
    )

    with patch("package.ml.predict.bulk_predict_first_stage_with_p10", return_value=([5000], [3800])):
        eval_rec, pred1, passed = await runner._run_stage1_eval(
            normal_item,
            company="mitsui",
            property_type="tochi",
            asking_price=4200.0,
            property_eval_cls=PropertyEvaluation,
            predict_first_stage=default_predict_first_stage,
        )
    assert pred1 == 5000
    assert passed is False
    assert eval_rec.first_stage_p10_price == Decimal(3800)
    assert eval_rec.prediction_uncertainty_ratio == pytest.approx(0.24, abs=1e-4)
    assert eval_rec.is_first_stage_passed is False

    anom_item = SimpleNamespace(
        id=29332,
        propertyName="異常面積土地",
        pageUrl="https://example.com/2933/tochi2",
        price=42_000_000,
        address="東京都世田谷区桜丘1-1-2",
        address1="東京都",
        address2="世田谷区桜丘1丁目",
        station1="経堂",
        railwayWalkMinute1=8,
        tochiMenseki=Decimal("200000.0"),
        youseki=Decimal(150),
        kenpei=Decimal(60),
        chidai=None,
        chidaiStr="",
    )
    eval_anom, pred_anom, passed_anom = await runner._run_stage1_eval(
        anom_item,
        company="mitsui",
        property_type="tochi",
        asking_price=4200.0,
        property_eval_cls=PropertyEvaluation,
        predict_first_stage=lambda _x: 9000,
    )
    assert pred_anom == 9000
    assert eval_anom.is_anomaly is True
    assert eval_anom.is_first_stage_passed is False
    assert passed_anom is False


def test_repair_anomalous_records_uses_p10_and_excludes_anomaly():
    from scripts.maintenance import repair_anomalous_predictions as mod

    prop_normal = SimpleNamespace(
        pageUrl="https://example.com/2933/r1",
        price=42_000_000,
        propertyName="修復通常物件",
        tochiMenseki=100.0,
    )
    prop_anom = SimpleNamespace(
        pageUrl="https://example.com/2933/r2",
        price=42_000_000,
        propertyName="修復異常物件",
        tochiMenseki=200_000.0,
    )
    ev1 = SimpleNamespace(
        id=1,
        property_type="kodate",
        property_url=prop_normal.pageUrl,
        first_stage_predicted_price=15000.0,
        first_stage_p10_price=None,
        prediction_uncertainty_ratio=None,
        p10_discount_pct=None,
        is_anomaly=False,
        anomaly_reason="",
        is_first_stage_passed=True,
    )
    ev2 = SimpleNamespace(
        id=2,
        property_type="kodate",
        property_url=prop_anom.pageUrl,
        first_stage_predicted_price=15000.0,
        first_stage_p10_price=None,
        prediction_uncertainty_ratio=None,
        p10_discount_pct=None,
        is_anomaly=False,
        anomaly_reason="",
        is_first_stage_passed=True,
    )

    with (
        patch.object(
            mod,
            "bulk_predict_first_stage_with_p10",
            return_value=([5000, 5000], [3800, 4500]),
        ),
        patch.object(mod, "evaluate_investment_property"),
        patch.object(mod.PropertyEvaluation.objects, "bulk_update") as mock_bulk_update,
    ):
        repaired = mod.repair_anomalous_records([(ev1, prop_normal), (ev2, prop_anom)])

    assert repaired == 2
    assert ev1.first_stage_p10_price == Decimal(3800)
    assert ev1.is_first_stage_passed is False
    assert ev2.is_anomaly is True
    assert ev2.is_first_stage_passed is False

    update_fields = set(mock_bulk_update.call_args.args[1])
    assert {
        "first_stage_p10_price",
        "prediction_uncertainty_ratio",
        "p10_discount_pct",
        "is_anomaly",
        "anomaly_reason",
        "is_first_stage_passed",
    }.issubset(update_fields)


def test_fast_reevaluate_chunk_helper_uses_p10_and_excludes_anomaly():
    from scripts.ops import fast_reevaluate_evaluations as mod

    prop_normal = SimpleNamespace(
        pageUrl="https://example.com/2933/f1",
        price=42_000_000,
        propertyName="再評価通常",
        tochiMenseki=100.0,
    )
    prop_anom = SimpleNamespace(
        pageUrl="https://example.com/2933/f2",
        price=42_000_000,
        propertyName="再評価異常",
        tochiMenseki=200_000.0,
    )
    ev1 = SimpleNamespace(
        id=11,
        property_type="kodate",
        first_stage_predicted_price=1000.0,
        first_stage_p10_price=None,
        prediction_uncertainty_ratio=None,
        p10_discount_pct=None,
        is_anomaly=False,
        anomaly_reason="",
        is_first_stage_passed=True,
    )
    ev2 = SimpleNamespace(
        id=12,
        property_type="kodate",
        first_stage_predicted_price=1000.0,
        first_stage_p10_price=None,
        prediction_uncertainty_ratio=None,
        p10_discount_pct=None,
        is_anomaly=False,
        anomaly_reason="",
        is_first_stage_passed=True,
    )

    with (
        patch.object(
            mod,
            "bulk_predict_first_stage_with_p10",
            return_value=([5000, 5000], [3800, 4500]),
        ),
        patch.object(mod.PropertyEvaluation.objects, "bulk_update") as mock_bulk_update,
    ):
        updated = mod._reevaluate_chunk([(ev1, prop_normal), (ev2, prop_anom)], batch_size=100)

    assert updated == 2
    assert ev1.first_stage_p10_price == Decimal(3800)
    assert ev1.is_first_stage_passed is False
    assert ev2.is_anomaly is True
    assert ev2.is_first_stage_passed is False

    update_fields = set(mock_bulk_update.call_args.args[1])
    assert {
        "first_stage_predicted_price",
        "first_stage_p10_price",
        "prediction_uncertainty_ratio",
        "p10_discount_pct",
        "is_anomaly",
        "anomaly_reason",
        "is_first_stage_passed",
    }.issubset(update_fields)
