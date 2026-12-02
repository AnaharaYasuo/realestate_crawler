from bs4 import BeautifulSoup

from package.parser.tohoParser import TohoMansionParser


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
