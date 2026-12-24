"""Issue #1871: ML 再学習 2GiB OOM 防止（df_work 早期解放・Fold GC・glibc malloc_trim）の回帰単体テスト"""

from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
from package.ml.training import ensemble, pipeline, tuning


def test_trim_process_memory_calls_gc_and_malloc_trim_safely():
    """_trim_process_memory が gc.collect と glibc malloc_trim(0) を安全に呼ぶこと"""
    mock_libc = MagicMock()
    with (
        patch.object(pipeline.gc, "collect") as mock_gc,
        patch.object(pipeline.ctypes, "CDLL", return_value=mock_libc),
    ):
        pipeline._trim_process_memory()
        mock_gc.assert_called_once()
        mock_libc.malloc_trim.assert_called_once_with(0)


def test_trim_process_memory_ignores_oserror_on_non_glibc():
    """Windows 等の非 glibc 環境でも例外を送出せず gc.collect が完了すること"""
    with (
        patch.object(pipeline.gc, "collect") as mock_gc,
        patch.object(pipeline.ctypes, "CDLL", side_effect=OSError("libc not found")),
    ):
        pipeline._trim_process_memory()
        mock_gc.assert_called_once()


def test_train_and_compare_drops_heavy_df_work_before_algo_training():
    """train_and_compare が各アルゴリズム学習前に df_work の重量列を解放し area/price のみ渡すこと"""
    n = 30
    rng = np.random.default_rng(42)
    df = pd.DataFrame(
        {
            "price": rng.uniform(2000, 6000, size=n),
            "area": rng.uniform(60, 120, size=n),
            "chikunen": rng.uniform(1, 30, size=n),
            "heavy_text_col": ["x" * 200] * n,
            "address": [f"東京都世田谷区テスト{i % 5}丁目" for i in range(n)],
            "building_group": [f"grp_{i % 5}" for i in range(n)],
        }
    )

    observed_columns: list[list[str]] = []

    def _fake_train_single_algo(
        name, X, y, df_arg, rkf, sw, feature_cols, oof_preds, oof_counts, groups=None
    ):
        observed_columns.append(list(df_arg.columns))
        oof_preds[name][:] = np.log1p(df_arg["price"].to_numpy() / df_arg["area"].to_numpy())
        oof_counts[name][:] = 1
        return MagicMock()

    with (
        patch.object(ensemble, "ALGOS", ["lgb"]),
        patch.object(ensemble, "train_single_algo", side_effect=_fake_train_single_algo),
        patch.object(
            ensemble,
            "train_quantile_p10_with_conformal",
            return_value=(MagicMock(), 0.0),
        ),
    ):
        ensemble.train_and_compare(df, ["area", "chikunen"], "kodate - First Stage")

    assert observed_columns == [["area", "price"]]


def test_tuning_cv_mape_runs_gc_collect_each_fold():
    """_cv_mape が各 Fold 終了ごとに gc.collect() を呼び中間モデルを解放すること"""
    n = 18
    X = pd.DataFrame({"area": np.full(n, 80.0), "chikunen": np.arange(n, dtype=float)})
    y = pd.Series(np.full(n, np.log1p(50.0)))
    splits = [
        (np.arange(0, 12), np.arange(12, 18)),
        (np.arange(6, 18), np.arange(0, 6)),
    ]

    fake_model = MagicMock()
    fake_model.predict.return_value = np.full(6, np.log1p(50.0))

    with (
        patch.object(tuning, "get_regressor", return_value=fake_model),
        patch.object(tuning.gc, "collect") as mock_gc,
    ):
        mape = tuning._cv_mape({}, "lgb", X, y, None, lambda: iter(splits))

    assert mape == 0.0
    assert mock_gc.call_count == 2
