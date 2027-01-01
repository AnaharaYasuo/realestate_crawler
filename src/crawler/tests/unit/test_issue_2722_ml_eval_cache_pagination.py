"""Issue #2722: data_loader.get_evaluation_and_duplicate_caches のキーセットページネーション単一走査テスト。"""

from __future__ import annotations

import math
from unittest.mock import patch

from package.ml.training import data_loader as dl


def test_get_evaluation_and_duplicate_caches_paginates_and_classifies():
    chunk_1 = [
        (1, "https://example.com/ok", 4.0, 3.5, None, False, False, "", "healthy"),
        (2, "https://example.com/dup", 3.0, 3.0, 1, False, False, "", "healthy"),
    ]
    chunk_2 = [
        (3, "https://example.com/bad_issue", None, None, None, False, False, "価格異常", "healthy"),
        (4, "https://example.com/bad_heal", 2.0, 2.0, None, False, False, "", "detected"),
    ]

    seen_last_pks: list[int] = []

    def fake_fetch(property_types, last_pk, chunk_size=dl.EVAL_CACHE_CHUNK_SIZE):
        seen_last_pks.append(last_pk)
        if last_pk == 0:
            return chunk_1
        if last_pk == 2:
            return chunk_2
        return []

    with (
        patch.object(dl, "EVAL_CACHE_CHUNK_SIZE", 2),
        patch.object(dl, "_fetch_eval_cache_chunk", side_effect=fake_fetch),
    ):
        eval_map, excluded = dl.get_evaluation_and_duplicate_caches(["mansion"])

    assert seen_last_pks == [0, 2, 4]
    assert eval_map["https://example.com/ok"] == (4.0, 3.5)
    assert math.isnan(eval_map["https://example.com/bad_issue"][0])
    assert math.isnan(eval_map["https://example.com/bad_issue"][1])
    assert excluded == {
        "https://example.com/dup",
        "https://example.com/bad_issue",
        "https://example.com/bad_heal",
    }
