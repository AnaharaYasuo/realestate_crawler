from unittest.mock import patch

from package.parser.tokyuParser import TokyuKodateParser
from scripts.ops import sync_auto_heal_issues


def test_tokyu_get_property_list_dest_url_excludes_external_domains():
    """東急リバブル一覧の外部デベロッパー特設サイトURLを除外し livable.co.jp のみ許可すること (Issue #2206)"""
    parser = TokyuKodateParser()

    assert parser.getPropertyListDestUrl("/kounyu/kodate/C12345678/") == "https://www.livable.co.jp/kounyu/kodate/C12345678/"
    assert parser.getPropertyListDestUrl("https://www.livable.co.jp/kounyu/bunjou/D1226Z001/") == "https://www.livable.co.jp/kounyu/bunjou/D1226Z001/"
    assert parser.getPropertyListDestUrl("https://geo.8984.jp/house/ichikawayawata5/") == ""
    assert parser.getPropertyListDestUrl("https://list.co.jp/list-r/ahc-mark-hills-shinyokohama/") == ""
    assert parser.getPropertyListDestUrl("https://evil-livable.co.jp/fake") == ""


def test_base_parser_is_allowed_property_url_enforces_domain_across_all_sites():
    """全サイト共通の ParserBase.is_allowed_property_url が自サイトドメインのみ許可し外部ドメインを除外すること (Issue #2206)"""
    from package.parser.heimParser import HeimTochiParser
    from package.parser.mitsuiParser import MitsuiMansionParser

    mitsui = MitsuiMansionParser()
    assert mitsui.is_allowed_property_url("https://www.rehouse.co.jp/buy/mansion/bkdetail/123/") is True
    assert mitsui.is_allowed_property_url("https://sub.rehouse.co.jp/detail/1/") is True
    assert mitsui.is_allowed_property_url("https://geo.8984.jp/house/abc/") is False
    assert mitsui.is_allowed_property_url("https://evil-rehouse.co.jp/detail/1/") is False

    heim = HeimTochiParser()
    assert heim.is_allowed_property_url("https://www.sumu-heim.jp/bunjou/1/") is True
    assert heim.is_allowed_property_url("https://www.tokyo816.jp/bunjou/property/240047685/index.html") is True
    assert heim.is_allowed_property_url("https://external-site.example.com/1/") is False


def test_sync_auto_heal_issues_returns_zero_when_gh_cli_missing():
    """Cloud Run コンテナ等 gh CLI 不在環境では FileNotFoundError にせず終了コード 0 で安全スキップすること (Issue #2206)"""
    with patch.object(sync_auto_heal_issues.shutil, "which", return_value=None):
        rc = sync_auto_heal_issues.main(["--pull-from-gcs"])

    assert rc == 0
