"""
Issue #2841: Stage 2 画像取得・バッチ読み込みの絞り込み条件と二段階 ID 取得の単体テスト。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from package.utils.crawl_jobs import LOCAL_IMAGE_FETCH_COMPANIES
from scripts.ops import fetch_stage2_property_images as fetch_mod
from scripts.ops import run_stage2_image_batch as batch_mod


class _RecordingQuerySet:
    def __init__(self, ids: list[int] | None = None, rows: list[SimpleNamespace] | None = None) -> None:
        self.filter_calls: list[dict] = []
        self.exclude_calls: list[dict] = []
        self.annotate_calls: list[dict] = []
        self.order_by_calls: list[tuple[str, ...]] = []
        self.values_list_calls: list[tuple[tuple, dict]] = []
        self._ids = list(ids or [])
        self._rows = list(rows or [])

    def filter(self, **kwargs):
        self.filter_calls.append(kwargs)
        return self

    def exclude(self, **kwargs):
        self.exclude_calls.append(kwargs)
        return self

    def annotate(self, **kwargs):
        self.annotate_calls.append(kwargs)
        return self

    def order_by(self, *args):
        self.order_by_calls.append(args)
        return self

    def values_list(self, *args, **kwargs):
        self.values_list_calls.append((args, kwargs))
        return self

    def __getitem__(self, item):
        if isinstance(item, slice):
            return self._ids[item]
        return self._ids[item]

    def __iter__(self):
        return iter(self._rows)


def test_apply_site_scope_filter_pushes_company_to_sql():
    qs_all = _RecordingQuerySet()
    assert fetch_mod._apply_site_scope_filter(qs_all, "all") is qs_all
    assert qs_all.filter_calls == []
    assert qs_all.exclude_calls == []

    qs_local = _RecordingQuerySet()
    fetch_mod._apply_site_scope_filter(qs_local, "local")
    assert qs_local.filter_calls == [{"company__in": sorted(LOCAL_IMAGE_FETCH_COMPANIES)}]
    assert qs_local.exclude_calls == []

    qs_cloud = _RecordingQuerySet()
    fetch_mod._apply_site_scope_filter(qs_cloud, "cloud")
    assert qs_cloud.filter_calls == []
    assert qs_cloud.exclude_calls == [{"company__in": sorted(LOCAL_IMAGE_FETCH_COMPANIES)}]


def test_select_target_evaluations_filters_published_non_duplicate_pending_and_uses_id_first_fetch():
    qs_select = _RecordingQuerySet(ids=[30, 10, 20])
    qs_rows = _RecordingQuerySet(
        rows=[
            SimpleNamespace(id=10, company="kenbiya"),
            SimpleNamespace(id=20, company="athome"),
            SimpleNamespace(id=30, company="homes"),
        ]
    )
    img_qs = _RecordingQuerySet()

    def _fake_eval_filter(**kwargs):
        if "id__in" in kwargs:
            return qs_rows
        return qs_select.filter(**kwargs)

    with (
        patch.object(fetch_mod.PropertyImage.objects, "filter", return_value=img_qs),
        patch.object(fetch_mod.PropertyEvaluation.objects, "filter", side_effect=_fake_eval_filter),
        patch.object(fetch_mod, "Exists", side_effect=lambda q: ("EXISTS", q)),
    ):
        result = fetch_mod.select_target_evaluations(
            site_scope="local",
            stage1_limit=3,
            normal_sample_limit=0,
        )

    assert [r.id for r in result] == [30, 10, 20]
    assert qs_select.filter_calls[0] == {
        "is_published": True,
        "duplicate_of__isnull": True,
        "analysis_status": "pending",
    }
    assert {"_has_saved_image": False} in qs_select.filter_calls
    assert {"company__in": sorted(LOCAL_IMAGE_FETCH_COMPANIES)} in qs_select.filter_calls
    assert {"is_first_stage_passed": True} in qs_select.filter_calls
    assert qs_select.values_list_calls == [(("id",), {"flat": True})]
    assert {"local_path": ""} in img_qs.exclude_calls
    assert {"property_url__isnull": True} in qs_select.exclude_calls
    assert {"property_url": ""} in qs_select.exclude_calls


def test_load_pending_evaluations_with_images_filters_published_non_duplicate_pending():
    qs_evals = _RecordingQuerySet(rows=[])
    qs_img_ids = _RecordingQuerySet(ids=[1, 2])

    class _FakeImgQS:
        def exclude(self, **kwargs):
            return self

        def values_list(self, *args, **kwargs):
            return [1, 2]

    with (
        patch.object(batch_mod.PropertyImage.objects, "exclude", return_value=_FakeImgQS()),
        patch.object(batch_mod.PropertyEvaluation.objects, "filter", return_value=qs_evals),
    ):
        assert batch_mod._load_pending_evaluations_with_images(limit=10) == []

    assert qs_evals.filter_calls == []
    # filter() kwargs check via patch call_args
    with (
        patch.object(batch_mod.PropertyImage.objects, "exclude", return_value=_FakeImgQS()),
        patch.object(batch_mod.PropertyEvaluation.objects, "filter", return_value=qs_evals) as mock_filter,
    ):
        batch_mod._load_pending_evaluations_with_images(limit=10)
    mock_filter.assert_called_once_with(
        id__in={1, 2},
        is_published=True,
        duplicate_of__isnull=True,
        analysis_status="pending",
    )
    assert qs_img_ids is not None
