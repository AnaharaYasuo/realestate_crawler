from bs4 import BeautifulSoup
from package.parser.reguideParser import ReguideInvestmentParser


def test_normalize_playwright_html_charset_prevents_lxml_eucjp_truncation():
    raw_dom = (
        '<!DOCTYPE html>\n'
        '<html lang="ja-JP"><head>\n'
        '<meta http-equiv="X-UA-Compatible" content="IE=edge">\n'
        '<meta charset="EUC-JP">\n'
        '<meta name="robots" content="noarchive">\n'
        '<title>絞り込み条件指定無しの収益物件一覧 | 不動産投資なら RE-Guide収益物件</title>\n'
        '</head><body><h1>収益物件一覧</h1><a href="/investment/tokyo/12345/">物件A</a></body></html>'
    )

    # Without normalization, BeautifulSoup(..., "lxml") mis-decodes UTF-8 bytes as EUC-JP and truncates body.
    broken_soup = BeautifulSoup(raw_dom.encode("utf-8"), "lxml")
    assert broken_soup.find("h1") is None

    # With normalization, full Japanese title and body are preserved.
    fixed_bytes = ReguideInvestmentParser._normalize_playwright_html_charset(raw_dom)
    fixed_soup = BeautifulSoup(fixed_bytes, "lxml")
    assert fixed_soup.title is not None
    assert "RE-Guide収益物件" in fixed_soup.title.get_text()
    assert fixed_soup.find("h1").get_text() == "収益物件一覧"
    assert fixed_soup.find("a", href="/investment/tokyo/12345/") is not None


def test_get_response_bs_defers_charset_after_playwright_fetch():
    import asyncio
    from unittest.mock import AsyncMock

    raw_dom = (
        '<!DOCTYPE html>\n'
        '<html lang="ja-JP"><head>\n'
        '<meta http-equiv="X-UA-Compatible" content="IE=edge">\n'
        '<meta charset="EUC-JP">\n'
        '<title>絞り込み条件指定無しの収益物件一覧 | RE-Guide収益物件</title>\n'
        '</head><body><h1>収益物件一覧</h1><a href="/investment/422744/">物件A</a></body></html>'
    )
    utf8_bytes = ReguideInvestmentParser._normalize_playwright_html_charset(raw_dom)

    parser = ReguideInvestmentParser.__new__(ReguideInvestmentParser)
    assert parser.getCharset() == "euc-jp"

    async def fake_get_content(_session, _url):
        parser._last_charset = "utf-8"
        return utf8_bytes

    parser._getContent = AsyncMock(side_effect=fake_get_content)

    # Even when caller passes pre-evaluated "euc-jp" (as api.py does), getResponseBs must defer to _last_charset.
    soup = asyncio.run(parser.getResponseBs(None, "https://www.re-guide.jp/investment/list/", "euc-jp"))
    assert soup.title is not None
    assert "RE-Guide収益物件" in soup.title.get_text()
    assert soup.find("h1").get_text() == "収益物件一覧"
    assert soup.find("a", href="/investment/422744/") is not None
    assert parser.getCharset() == "utf-8"
