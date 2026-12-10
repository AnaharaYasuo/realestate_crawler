import logging
from types import SimpleNamespace

import numpy as np
import pandas as pd

from package.ml.inference.predictor import _log_prediction_anomalies
from package.utils import converter


def test_parse_yen_handles_yen_and_man_units():
    assert converter.parse_yen("11,730円／月") == 11730
    assert converter.parse_yen("5,830円／月") == 5830
    assert converter.parse_yen("1.5万円") == 15000
    assert converter.parse_yen("2万円／月") == 20000
    assert converter.parse_yen("-") is None


def test_log_prediction_anomalies_emits_warning_on_extreme_ratio(caplog):
    prop = SimpleNamespace(
        price=44800000,
        propertyName="ミオカステーロ京王稲田堤２",
        pageUrl="https://sumikae.ttfuhan.co.jp/mansion/DMHF97599/",
    )
    raw_df = pd.DataFrame(
        [
            {
                "area": 72.86,
                "anchor_log_unit_price": 3.943,
                "chome_oof_unit_price": 3.896,
                "station_walk_oof_unit_price": 3.917,
                "building_oof_unit_price": 3.896,
                "kanrihi": 11730,
                "syuzen": 5830,
            }
        ]
    )
    with caplog.at_level(logging.WARNING):
        _log_prediction_anomalies(
            [prop],
            ptype="mansion",
            stage_key="first",
            raw_df=raw_df,
            pts=np.array([16926.0]),
            p10s=np.array([14280.0]),
        )
    assert any("ML_PREDICTION_ANOMALY" in rec.message for rec in caplog.records)
    assert any("DMHF97599" in rec.message for rec in caplog.records)


def test_log_prediction_anomalies_silent_for_normal_ratio(caplog):
    prop = SimpleNamespace(
        price=44800000,
        propertyName="正常物件",
        pageUrl="https://example.com/normal",
    )
    raw_df = pd.DataFrame([{"area": 72.86, "anchor_log_unit_price": 3.943}])
    with caplog.at_level(logging.WARNING):
        _log_prediction_anomalies(
            [prop],
            ptype="mansion",
            stage_key="first",
            raw_df=raw_df,
            pts=np.array([5984.0]),
            p10s=np.array([4782.0]),
        )
    assert not any("ML_PREDICTION_ANOMALY" in rec.message for rec in caplog.records)
