"""Issue #2770: Century21 0.1万円土地の正常許容バリデーションテスト。"""

from __future__ import annotations

from types import SimpleNamespace

from package.utils.data_validator import PropertyDataValidator as DataValidator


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
