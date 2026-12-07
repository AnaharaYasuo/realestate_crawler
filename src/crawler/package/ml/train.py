"""
機械学習 モデル再学習 CLI エントリ (Issue #715)

肥大化していた単一ファイルを package.ml.training サブモジュール群へ分割し、
従来のスクリプト実行およびテスト互換のための軽量エントリを提供します。
"""

import os
import sys

_cur = os.path.abspath(__file__)
while True:
    _parent = os.path.dirname(_cur)
    if _parent == _cur:
        break
    if os.path.exists(os.path.join(_parent, "setup_env.py")):
        if _parent not in sys.path:
            sys.path.insert(0, _parent)
        import setup_env  # noqa: F401

        break
    _cur = _parent

import joblib
from package.ml.training.cleaning import clean_training_data
from package.ml.training.dummy_data import generate_dummy_data
from package.ml.training.ensemble import train_and_compare
from package.ml.training.market_master import (
    build_mkt_comparison_master,
    extract_unit_price_record,
)
from package.ml.training.metrics import calculate_mape
from package.ml.training.pipeline import (
    run_training,
)
from package.ml.training.pipeline import (
    train_property_type as _train_single_ptype_models,
)
from package.ml.training.regressors import get_regressor
from package.ml.training.sample_weights import calculate_time_decay_weights

__all__ = [
    "_extract_unit_price_record",
    "_get_regressor",
    "build_mkt_comparison_master",
    "calculate_time_decay_weights",
    "clean_training_data",
    "generate_dummy_data",
    "joblib",
    "load_all_properties_from_db",
    "main",
    "run_training",
    "train_and_compare",
]

# 互換用エイリアス
_calculate_mape = calculate_mape
_extract_unit_price_record = extract_unit_price_record
_get_regressor = get_regressor
_load_single_ptype_models = _train_single_ptype_models


def _is_non_detail_listing_url(page_url: str) -> bool:
    """ポータルの一覧・特集ページURLが誤混入した場合に学習・推論対象から除外する。"""
    if not page_url:
        return False
    from urllib.parse import urlparse

    parsed = urlparse(page_url)
    host = (parsed.hostname or "").lower()
    is_kenbiya = host == "kenbiya.com" or host.endswith(".kenbiya.com")
    # 健美家の一覧/特集URL（/pp<N>/s/... で個別物件ID re_ を含まない）
    return is_kenbiya and "/s/" in parsed.path and "/re_" not in parsed.path


def _load_company_properties(company, qs, duplicate_urls, eval_map):
    """既存テスト互換用関数"""
    records = []
    for p in qs:
        price = getattr(p, "price", 0)
        if not price or price <= 0:
            continue
        page_url = getattr(p, "pageUrl", "")
        if page_url in duplicate_urls or _is_non_detail_listing_url(page_url):
            continue
        price_man = float(price) / 10000.0
        interior_score, layout_score = eval_map.get(page_url, (3.0, 3.0))
        records.append(
            {
                "obj": p,
                "price": price_man,
                "company": company,
                "interior_score": interior_score,
                "layout_score": layout_score,
            }
        )
    return records


def load_all_properties_from_db():
    """既存テスト互換用関数"""
    return {"mansion": [], "kodate": [], "apartment": [], "tochi": []}


def main() -> None:
    """CLI エントリポイント: Django 設定初期化後にストリーミング学習パイプラインを実行"""
    import argparse

    parser = argparse.ArgumentParser(description="ML Model Training")
    parser.add_argument(
        "--property-type",
        "-p",
        action="append",
        dest="property_types",
        help="Target property types to train (e.g. mansion, kodate, apartment, tochi)",
    )
    parser.add_argument(
        "--allow-dummy-fallback",
        action="store_true",
        default=None,
        help="Allow dummy fallback if insufficient data",
    )
    args, _ = parser.parse_known_args()

    try:
        import realestateSettings

        realestateSettings.configure()
    except (ImportError, RuntimeError, AttributeError):
        pass

    run_training(
        target_property_types=args.property_types,
        allow_dummy_fallback=args.allow_dummy_fallback,
    )


if __name__ == "__main__":
    main()
