"""Regression tests for Auto-Heal batch issues (#1447-#1959, excluding #1872/#1955)."""

from types import SimpleNamespace

from package.utils.data_validator import (
    ERR_MISSING_AGE,
    ERR_MISSING_KENPEI,
    ERR_MISSING_MADORI,
    ERR_MISSING_TRAFFIC,
    ERR_MISSING_YOUSEKI,
    PropertyDataValidator,
)


def test_kenbiya_portal_exempt_from_residential_strict_checks():
    """#1797, #1798, #1804, #1954: kenbiya.com は投資用不動産ポータルとして扱われる."""
    kodate_item = SimpleNamespace(
        propertyName="健美家 投資用戸建",
        address="東京都世田谷区1-1-1",
        price=15000000,
        tatemonoMenseki=80.0,
        tochiMenseki=90.0,
        chikunengetsuStr="1995年3月",
        madori="",
        traffic="",
        pageUrl="https://www.kenbiya.com/pp8/s/tokyo/setagaya-ku/re_4828403ob6/",
    )
    is_valid, reasons = PropertyDataValidator.validate_property(kodate_item, "kodate")
    assert is_valid, reasons
    assert ERR_MISSING_MADORI not in reasons
    assert ERR_MISSING_TRAFFIC not in reasons

    mansion_item = SimpleNamespace(
        propertyName="健美家 投資用区分",
        address="東京都中野区1-1-1",
        price=480000,
        senyuMenseki=9.6,
        chikunengetsuStr="1988年5月",
        madori="",
        traffic="",
        pageUrl="https://www.kenbiya.com/pp1/s/tokyo/nakano-ku/re_48525413kv/",
    )
    is_valid_m, reasons_m = PropertyDataValidator.validate_property(mansion_item, "mansion")
    assert is_valid_m, reasons_m

    class _FakeMeta:
        @staticmethod
        def get_fields():
            return [SimpleNamespace(name="kenpei"), SimpleNamespace(name="youseki")]

    tochi_item = SimpleNamespace(
        _meta=_FakeMeta(),
        propertyName="健美家 投資用土地",
        address="神奈川県横須賀市1-1-1",
        price=480000,
        tochiMenseki=120.0,
        kenpei=None,
        kenpeiStr="",
        youseki=None,
        yousekiStr="",
        traffic="",
        pageUrl="https://www.kenbiya.com/pp5/s/kanagawa/yokosuka-shi/re_47137137ai/",
    )
    is_valid_t, reasons_t = PropertyDataValidator.validate_property(tochi_item, "tochi")
    assert is_valid_t, reasons_t
    assert ERR_MISSING_KENPEI not in reasons_t
    assert ERR_MISSING_YOUSEKI not in reasons_t


def test_large_lot_kodate_and_mizuho_investors_allowed():
    """#1955, #1958: 広大敷地付き戸建て・投資用物件の面積および築年月未記載を許容."""
    tokyu_kodate = SimpleNamespace(
        propertyName="東京都八王子市宮下町",
        address="東京都八王子市宮下町",
        price=180000000,
        tatemonoMenseki=324.84,
        tochiMenseki=22739.13,
        chikunengetsuStr="2010年3月",
        madori="-",
        traffic="JR中央線 八王子駅 バス20分",
        pageUrl="https://www.livable.co.jp/kodate/C13268C84/",
    )
    is_valid, reasons = PropertyDataValidator.validate_property(tokyu_kodate, "kodate")
    assert is_valid, reasons

    mizuho_invest = SimpleNamespace(
        propertyName="神奈川県川崎市中原区 木月1丁目の投資用物件",
        address="神奈川県川崎市中原区木月1丁目",
        price=269000000,
        tatemonoMenseki=255.36,
        tochiMenseki=172.22,
        chikunengetsu=None,
        chikunengetsuStr="",
        madori="",
        traffic="東急東横線 元住吉駅 徒歩6分",
        pageUrl="https://www.mizuho-re.co.jp/investors/property/001001399479/",
    )
    is_valid_mz, reasons_mz = PropertyDataValidator.validate_property(mizuho_invest, "kodate")
    assert is_valid_mz, reasons_mz
    assert ERR_MISSING_AGE not in reasons_mz


def test_low_price_tochi_allowed_above_300k():
    """#1959: 地方の実在する安価土地（50万円・80万円等）を許容しつつ0円/1万円バグは検知."""
    valid_cheap = SimpleNamespace(
        propertyName="北海道室蘭市母恋南町5丁目",
        address="北海道室蘭市母恋南町5丁目",
        price=500000,
        tochiMenseki=247.08,
        traffic="室蘭本線 母恋駅 徒歩15分",
        pageUrl="https://www.livable.co.jp/tochi/C0125X026/",
    )
    is_valid, reasons = PropertyDataValidator.validate_property(valid_cheap, "tochi")
    assert is_valid, reasons

    bug_price = SimpleNamespace(
        propertyName="異常価格土地",
        address="東京都港区1-1-1",
        price=10000,
        tochiMenseki=100.0,
        traffic="JR山手線 品川駅 徒歩5分",
        pageUrl="https://www.livable.co.jp/tochi/BUG001/",
    )
    is_valid_bug, reasons_bug = PropertyDataValidator.validate_property(bug_price, "tochi")
    assert not is_valid_bug
    assert any("価格異常" in r for r in reasons_bug)
