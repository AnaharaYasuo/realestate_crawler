"""Issue #2770 & #2772: Century21 0.1万円土地の正常許容および ViewerPropertyIndex 掲載終了同期の非JOIN分割走査テスト。"""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from package.utils.data_validator import PropertyDataValidator as DataValidator
from scripts.maintenance import backfill_viewer_property_index as bvp


def test_century21_tochi_explicit_1000yen_listing_is_valid():
    """Issue #2770: 明示的に '0.1万円' と表記された実在の地方土地（1,000円 / 500㎡）が異常扱いされないこと。"""
    item = SimpleNamespace(
        price=1000,
        priceStr="0.1万円",
        tochiMenseki=500.0,
        tochiMensekiStr="500.00㎡",
        address="新潟県阿賀野市大字〇〇",
        propertyName="新潟県阿賀野市 売地",
        biko="",
        chimoku="宅地",
        pageUrl="https://www.century21.jp/tochi/niigata/15361/detail/177701-6597",
    )
    is_valid, reasons = DataValidator.validate_property(item, "tochi")
    assert is_valid, f"Expected valid low-price tochi listing, got reasons={reasons}"


def test_tochi_unitless_or_zero_price_remains_invalid():
    """Issue #2770: 0円や単位表記なしの1,000円パース誤りは引き続き価格異常として検知されること。"""
    unitless_item = SimpleNamespace(
        price=1000,
        priceStr="1000",
        tochiMenseki=500.0,
        address="東京都渋谷区",
        propertyName="売地",
        biko="",
        chimoku="宅地",
        pageUrl="https://www.century21.jp/tochi/tokyo/detail/1",
    )
    is_valid, reasons = DataValidator.validate_property(unitless_item, "tochi")
    assert not is_valid
    assert any("価格異常" in r for r in reasons)

    zero_item = SimpleNamespace(
        price=0,
        priceStr="0万円",
        tochiMenseki=500.0,
        address="東京都渋谷区",
        propertyName="売地",
        biko="",
        chimoku="宅地",
        pageUrl="https://www.century21.jp/tochi/tokyo/detail/2",
    )
    is_valid_zero, reasons_zero = DataValidator.validate_property(zero_item, "tochi")
    assert not is_valid_zero
    assert any("価格異常" in r for r in reasons_zero)


def test_reconcile_delisted_condition_uses_pk_window_without_join():
    """Issue #2772: _reconcile_delisted_condition が JOIN を使わず PK ウィンドウ走査 + id__in 照合で更新すること。"""
    ts = datetime.datetime(2027, 1, 1, 0, 0, tzinfo=datetime.UTC)
    updated_batches: list[list[int]] = []

    # 1回目のウィンドウで 3 件返却、2回目で空を返却
    window_calls = {"n": 0}

    class FakeIndexQS:
        def __init__(self, pks=None):
            self._pks = pks

        def order_by(self, *_args):
            return self

        def values_list(self, *_args, **_kwargs):
            window_calls["n"] += 1
            if window_calls["n"] == 1:
                return [(10, 100), (20, 200), (30, 300)]
            return []

        def update(self, **_kwargs):
            updated_batches.append(list(self._pks or []))
            return len(self._pks or [])

    class FakeEvalQS:
        def values_list(self, *_args, **_kwargs):
            # evaluation_id 200 のみ非公開
            return [200]

    fake_vpi = MagicMock()

    def vpi_filter(**kwargs):
        # evaluation__ を含む JOIN フィルタが渡されないことを検証
        assert not any(k.startswith("evaluation__") for k in kwargs), f"Unexpected JOIN filter: {kwargs}"
        return FakeIndexQS(pks=kwargs.get("pk__in"))

    fake_vpi.objects.filter.side_effect = vpi_filter

    fake_pe = MagicMock()
    fake_pe.objects.filter.return_value = FakeEvalQS()

    with (
        patch.object(bvp, "PropertyEvaluation", fake_pe),
        patch.object(bvp, "close_old_connections"),
    ):
        total = bvp._reconcile_delisted_condition(
            fake_vpi,
            {"evaluation__is_published": False},
            ts,
            chunk_limit=100,
        )

    assert total == 1
    assert updated_batches == [[20]]
    fake_pe.objects.filter.assert_called_once_with(id__in=[100, 200, 300], is_published=False)
