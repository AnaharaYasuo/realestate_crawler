from types import SimpleNamespace
from bs4 import BeautifulSoup

from package.parser.tohoParser import TohoMansionParser
from scripts.ops.run_ttl_expired_recrawl import _index_existing_by_norm_url


def test_toho_mansion_parse_floor_supports_combined_slash_keys():
    parser = TohoMansionParser()

    html_fullwidth = """
    <html><body>
      <dl><dt>所在階／階数</dt><dd>3階／地上8階</dd></dl>
    </body></html>
    """
    soup_fw = BeautifulSoup(html_fullwidth, "html.parser")
    assert parser._parseFloor(soup_fw) == "3階"

    html_halfwidth = """
    <html><body>
      <dl><dt>所在階/階数</dt><dd>12階/地上15階</dd></dl>
    </body></html>
    """
    soup_hw = BeautifulSoup(html_halfwidth, "html.parser")
    assert parser._parseFloor(soup_hw) == "12階"


def test_index_existing_by_norm_url_prefers_exact_normalized_row():
    query_row = SimpleNamespace(
        pk=10,
        pageUrl="https://www.athome.co.jp/buy_other/1019394791/?BKLISTID=001LPC&SEARCHDIV=1&sref=list_simple",
    )
    norm_row = SimpleNamespace(
        pk=20,
        pageUrl="https://www.athome.co.jp/buy_other/1019394791/",
    )

    indexed = _index_existing_by_norm_url([query_row, norm_row], "pageUrl")
    assert len(indexed) == 1
    chosen = next(iter(indexed.values()))
    assert chosen.pk == 20
    assert chosen.pageUrl == norm_row.pageUrl
