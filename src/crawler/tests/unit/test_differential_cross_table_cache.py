import datetime
from unittest.mock import MagicMock, patch

import pytest
from django.utils import timezone

from package.api import differential


@pytest.mark.asyncio
async def test_filter_differential_items_hits_sibling_table_and_updates_correct_model():
    """URLs saved in a sibling table via PropertyTypeSwitch should be skipped and updated on that sibling table."""
    now = timezone.now()
    fresh_dt = now - datetime.timedelta(days=1)

    primary_model = MagicMock(name="PrimaryModel")
    sibling_model = MagicMock(name="SiblingModel")

    url_primary = "https://example.com/prop/1/"
    url_switched = "https://example.com/prop/2/"
    url_new = "https://example.com/prop/3/"

    primary_model.objects.filter.return_value.values.return_value = [
        {"pageUrl": url_primary, "price": 10000000, "updateDateTime": fresh_dt, "inputDateTime": fresh_dt}
    ]
    sibling_model.objects.filter.return_value.values.return_value = [
        {"pageUrl": url_switched, "price": 20000000, "updateDateTime": fresh_dt, "inputDateTime": fresh_dt}
    ]

    with (
        patch.object(differential, "_get_switch_target_models", return_value=[sibling_model]),
        patch.object(differential, "_touch_differential_progress"),
    ):
        to_fetch, to_skip = await differential.filter_differential_items(
            [
                (url_primary, 10000000),
                (url_switched, 20000000),
                (url_new, 30000000),
            ],
            primary_model,
            ttl_days=14,
        )

    assert to_fetch == [url_new]
    assert set(to_skip) == {url_primary, url_switched}

    # Verify updateDateTime batch update was called on each respective model
    primary_update_calls = [
        c for c in primary_model.objects.filter.call_args_list
        if c.kwargs.get("pageUrl__in") == [url_primary]
    ]
    sibling_update_calls = [
        c for c in sibling_model.objects.filter.call_args_list
        if c.kwargs.get("pageUrl__in") == [url_switched]
    ]
    assert len(primary_update_calls) == 1
    assert len(sibling_update_calls) == 1


def test_get_switch_target_models_resolves_same_company_siblings():
    """_get_switch_target_models should resolve same-company sibling models across companies and cache them."""
    from django.apps import apps

    differential._SWITCH_TARGET_MODELS_CACHE.clear()

    kenbiya_kodate = apps.get_model("package", "KenbiyaKodate")
    kenbiya_siblings = differential._get_switch_target_models(kenbiya_kodate)
    kenbiya_names = {m.__name__ for m in kenbiya_siblings}
    assert "KenbiyaInvestmentApartment" in kenbiya_names
    assert "KenbiyaKodate" not in kenbiya_names
    # Cached hit
    assert differential._get_switch_target_models(kenbiya_kodate) is kenbiya_siblings

    homes_kodate = apps.get_model("package", "HomesKodate")
    homes_siblings = differential._get_switch_target_models(homes_kodate)
    assert "HomesInvestmentApartment" in {m.__name__ for m in homes_siblings}
    assert "HomesKodate" not in {m.__name__ for m in homes_siblings}

    # Non-Django model returns empty list
    assert differential._get_switch_target_models(MagicMock()) == []
