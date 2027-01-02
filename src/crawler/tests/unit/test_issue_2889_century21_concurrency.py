# -*- coding: utf-8 -*-
"""Unit tests for Century 21 concurrency limits (Issue #2889)."""

from package.api import century21


def test_century21_parallel_limit_constants():
    assert century21.DETAIL_PARALLEL_LIMIT == 8
    assert century21.MIDDLE_PARALLEL_LIMIT == 1


def test_century21_detail_and_middle_api_limits():
    detail_classes = (
        century21.ParseCentury21MansionDetailFuncAsync,
        century21.ParseCentury21KodateDetailFuncAsync,
        century21.ParseCentury21TochiDetailFuncAsync,
    )
    middle_classes = (
        century21.ParseCentury21MansionStartAsync,
        century21.ParseCentury21MansionListAsync,
        century21.ParseCentury21KodateStartAsync,
        century21.ParseCentury21KodateListAsync,
        century21.ParseCentury21TochiStartAsync,
        century21.ParseCentury21TochiListAsync,
    )
    for cls in detail_classes:
        api_obj = cls.__new__(cls)
        assert api_obj._getLocalPararellLimit() == 8
        assert api_obj._getCloudPararellLimit() == 8
    for cls in middle_classes:
        api_obj = cls.__new__(cls)
        assert api_obj._getLocalPararellLimit() == 1
        assert api_obj._getCloudPararellLimit() == 1
