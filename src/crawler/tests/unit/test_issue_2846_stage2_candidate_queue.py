"""
Issue #2846: Stage 2 候補キュー (GCS JSON) と会社別分割クエリ抽出の単体テスト。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

from package.utils.stage2_candidate_queue import (
    DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY,
    build_candidate_queue_payload,
    extract_scope_ids,
    load_candidate_queue,
    save_candidate_queue,
)
from scripts.ops import fetch_stage2_property_images as fetch_mod


class _MemoryStorage:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    def upload_bytes(self, data: bytes, path: str, content_type: str = "application/octet-stream") -> bool:
        self.store[path] = data
        return True

    def download_bytes(self, path: str) -> bytes | None:
        return self.store.get(path)


def test_candidate_queue_build_save_load_and_extract_roundtrip():
    storage = _MemoryStorage()
    payload = build_candidate_queue_payload(
        {"local": [10, 20, 10, -1], "cloud": [30, 40]},
        {"local": [20, 50, 60], "cloud": [70, 30]},
        source="per_company_backfill",
    )
    assert payload["source"] == "per_company_backfill"
    assert payload["local"]["stage1_ids"] == [10, 20]
    # Stage 1 に含まれる ID (20, 30) は normal_sample_ids から除外される
    assert payload["local"]["normal_sample_ids"] == [50, 60]
    assert payload["cloud"]["normal_sample_ids"] == [70]

    assert save_candidate_queue(storage, payload) is True
    loaded = load_candidate_queue(storage, gcs_key=DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY)
    assert loaded == payload

    s1_local, norm_local = extract_scope_ids(loaded, "local", stage1_limit=1, normal_sample_limit=2)
    assert s1_local == [10]
    assert norm_local == [50, 60]

    s1_all, norm_all = extract_scope_ids(loaded, "all", stage1_limit=10, normal_sample_limit=10)
    assert s1_all == [10, 20, 30, 40]
    assert norm_all == [50, 60, 70]


def test_load_candidate_queue_returns_none_on_missing_or_corrupt_json():
    storage = _MemoryStorage()
    assert load_candidate_queue(storage) is None
    storage.store[DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY] = b"{not-json"
    assert load_candidate_queue(storage) is None


def test_select_target_ids_by_company_sorts_globally_and_samples_normal():
    data = {
        "kenbiya": {"s1": [(101, 15.0), (102, 5.0)], "norm": [201, 202]},
        "athome": {"s1": [(103, 25.0), (104, None)], "norm": [203]},
    }

    class _FakeQS:
        def __init__(self, company: str | None = None, passed: bool | None = None) -> None:
            self.company = company
            self.passed = passed

        def filter(self, **kwargs):
            co = kwargs.get("company", self.company)
            passed = kwargs.get("is_first_stage_passed", self.passed)
            return _FakeQS(company=co, passed=passed)

        def order_by(self, *args):
            return self

        def values_list(self, *args, **kwargs):
            entry = data[self.company]
            return entry["s1"] if self.passed else entry["norm"]

    with patch.object(fetch_mod, "_base_candidate_queryset", return_value=_FakeQS()):
        s1_ids, norm_ids = fetch_mod.select_target_ids_by_company(
            ["kenbiya", "athome"],
            stage1_limit=3,
            normal_sample_limit=2,
            seed=42,
        )

    assert s1_ids == [103, 101, 102]
    assert len(norm_ids) == 2
    assert set(norm_ids).issubset({201, 202, 203})


def test_load_target_evaluations_from_queue_filters_still_eligible():
    storage = _MemoryStorage()
    payload = build_candidate_queue_payload({"local": [1, 2, 3]}, {"local": [4]})
    storage.store[DEFAULT_STAGE2_CANDIDATE_QUEUE_KEY] = json.dumps(payload).encode("utf-8")

    class _FakeEligibleQS:
        def filter(self, **kwargs):
            return self

        def values_list(self, *args, **kwargs):
            return [2, 4]

    fake_rows = [SimpleNamespace(id=4), SimpleNamespace(id=2)]
    with (
        patch.object(fetch_mod, "_base_candidate_queryset", return_value=_FakeEligibleQS()),
        patch.object(fetch_mod, "_fetch_evaluations_by_ids", return_value=fake_rows) as mock_fetch,
    ):
        result = fetch_mod.load_target_evaluations_from_queue(
            storage,
            site_scope="local",
            stage1_limit=10,
            normal_sample_limit=10,
        )

    mock_fetch.assert_called_once_with([2, 4])
    assert [r.id for r in result] == [4, 2]
