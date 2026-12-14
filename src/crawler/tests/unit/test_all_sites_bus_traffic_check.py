# -*- coding: utf-8 -*-
"""Issue #2172: 全サイトパーサーの交通領域におけるバス文言チェック・抽出保証テスト"""
import glob
import os

from bs4 import BeautifulSoup


def test_all_site_parsers_explicitly_handle_bus_in_traffic():
    """全サイトパーサーが交通領域のバス文言チェック（_populateTraffic または明示的なバス処理）を実装していること"""
    parser_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "package",
        "parser",
    )
    parser_files = sorted(glob.glob(os.path.join(parser_dir, "*Parser.py")))
    missing = []
    for path in parser_files:
        name = os.path.basename(path)
        if name in ("baseParser.py", "investmentParser.py"):
            continue
        with open(path, encoding="utf-8") as fp:
            content = fp.read()
        has_populate = "_populateTraffic" in content
        has_explicit_bus = "バス" in content and (
            "busUse" in content or "busWalkMinute" in content or "_apply_bus_fields" in content
        )
        if not (has_populate or has_explicit_bus):
            missing.append(name)

    assert not missing, f"バス文言チェック・抽出が未実装のパーサー: {missing}"


def test_adcast_haseko_ietan_toho_extract_bus_in_detail_page():
    """adcast / haseko / ietan / toho の _parsePropertyDetailPage がバス情報を直接抽出すること"""
    from package.parser.adcastParser import AdCastKodateParser
    from package.parser.hasekoParser import HasekoMansionParser
    from package.parser.ietanParser import IetanMansionParser
    from package.parser.tohoParser import TohoKodateParser

    html = """
    <html><body>
      <section class="estateProfile">
      <table>
        <tr><th>物件名</th><td>テスト物件</td></tr>
        <tr><th>価格</th><td>2,980万円</td></tr>
        <tr><th>所在地</th><td>神奈川県相模原市緑区</td></tr>
        <tr><th>交通</th><td>JR横浜線 橋本駅 バス32分 徒歩5分（バス：関停留所）</td></tr>
      </table>
      <dl>
        <dt>物件名</dt><dd>テスト物件</dd>
        <dt>価格</dt><dd>2,980万円</dd>
        <dt>所在地</dt><dd>神奈川県相模原市緑区</dd>
        <dt>交通</dt><dd>JR横浜線 橋本駅 バス32分 徒歩5分（バス：関停留所）</dd>
      </dl>
      </section>
    </body></html>
    """
    for parser_cls in (AdCastKodateParser, HasekoMansionParser, IetanMansionParser, TohoKodateParser):
        soup = BeautifulSoup(html, "html.parser")
        parser = parser_cls()
        item = parser.createEntity()
        parser._parsePropertyDetailPage(item, soup)
        assert item.busUse1 == 1, f"{parser_cls.__name__}: busUse1 should be 1"
        assert item.busWalkMinute1 == 32, f"{parser_cls.__name__}: busWalkMinute1 should be 32"
        assert item.busStation1 == "関", f"{parser_cls.__name__}: busStation1 should be '関'"


def test_base_parser_apply_bus_fields_multiline_fallback():
    """BaseParser._populateTraffic が1行目に駅名のみ・2行目にバスN分がある複数行表記でもバス時間を抽出すること"""
    from package.models.kenbiya import KenbiyaKodate
    from package.parser.kenbiyaParser import KenbiyaKodateParser

    parser = KenbiyaKodateParser()
    item = KenbiyaKodate()
    parser._populateTraffic(item, "JR横浜線 橋本駅\nバス32分 徒歩5分（バス：関停留所）")

    assert item.station1 == "橋本"
    assert item.busUse1 == 1
    assert item.busWalkMinute1 == 32
    assert item.busStation1 == "関"


def test_kenbiya_parse_traffic_irregular_bus_fallback():
    """KenbiyaParserBase._parse_traffic が変則的なバス表記でも _apply_bus_fields へフォールバックすること"""
    from package.models.kenbiya import KenbiyaKodate
    from package.parser.kenbiyaParser import KenbiyaKodateParser

    parser = KenbiyaKodateParser()
    item = KenbiyaKodate()
    parser._parse_traffic(item, "JR横浜線 橋本駅 バス乗車25分 バス停「関」徒歩4分")

    assert item.busUse1 == 1
    assert item.busWalkMinute1 == 25
    assert item.busStation1 == "関"
