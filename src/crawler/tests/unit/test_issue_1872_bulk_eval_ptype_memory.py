"""Issue #1872: バルクML評価の property_type 別 existing_eval_map 分割ロードおよびキャッシュ解放テスト"""

from unittest.mock import MagicMock, patch

from package.ml.evaluation import runner


def test_run_bulk_evaluation_loads_eval_map_per_ptype_and_clears_caches():
    mansion_model = MagicMock()
    mansion_model.__name__ = "MitsuiMansion"
    kodate_model = MagicMock()
    kodate_model.__name__ = "SumifuKodate"

    qs_mock = MagicMock()
    qs_mock.filter.return_value = qs_mock
    qs_mock.only.return_value = []

    registry_mock = MagicMock()

    with (
        patch.object(runner, "get_all_property_models", return_value=[mansion_model, kodate_model]),
        patch.object(runner, "notify_slack"),
        patch.object(runner, "evaluate_single_model", return_value=(1, 0, 0, 0)),
        patch.object(runner, "clear_real_property_cache") as mock_clear_real,
        patch.object(runner, "clear_candidate_pool_cache") as mock_clear_cand,
        patch.object(runner.PropertyEvaluation.objects, "filter", return_value=qs_mock) as mock_filter,
        patch("package.ml.inference.model_registry.get_default_registry", return_value=registry_mock),
    ):
        runner.run_bulk_evaluation(concurrency=1)

    # 2種別 (mansion, kodate) ごとに filter(property_type=...) が呼ばれる
    assert mock_filter.call_count == 2
    called_ptypes = {c.kwargs["property_type"] for c in mock_filter.call_args_list}
    assert called_ptypes == {"mansion", "kodate"}

    # 各種別完了時にモデルキャッシュと実物件・候補プールキャッシュが解放される
    assert registry_mock.clear_models.call_count == 2
    assert mock_clear_real.call_count >= 3
    assert mock_clear_cand.call_count >= 3
