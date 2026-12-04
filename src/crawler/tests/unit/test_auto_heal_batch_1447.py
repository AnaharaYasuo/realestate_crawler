"""Regression tests for Auto-Heal batch (#1447, #1458, #1463, #1806, #1955, #1956, #1957)."""

import pytest
from bs4 import BeautifulSoup
from package.parser.athomeParser import AthomeKodateParser
from package.parser.baseParser import SkipPropertyException
from package.parser.daikyoParser import DaikyoMansionParser
from package.parser.misawaParser import MisawaKodateParser, MisawaMansionParser
from package.parser.mizuhoParser import MizuhoKodateParser, MizuhoMansionParser
from package.parser.nomuraParser import NomuraMansionParser


def test_misawa_kodate_skips_when_source_traffic_has_no_minutes():
    """Issue #1806: 元HTMLの沿線・駅に所要時間記載がない場合は SkipPropertyException."""
    html = """
    <html><body>
      <h1>【中古戸建】太田市東矢島町 平屋中古住宅</h1>
      <table>
        <tr><th>価格</th><td>2,200万円</td></tr>
        <tr><th>所在地</th><td>群馬県太田市東矢島町</td></tr>
        <tr><th>沿線・駅</th><td>東武小泉線 西小泉駅</td></tr>
        <tr><th>土地面積</th><td>264.00㎡</td></tr>
        <tr><th>建物面積</th><td>80.32㎡</td></tr>
        <tr><th>間取り</th><td>3LDK</td></tr>
        <tr><th>完成時期</th><td>2004年03月</td></tr>
      </table>
    </body></html>
    """
    parser = MisawaKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://realestate.misawa.co.jp/search/sale/detail/9536820/"
    with pytest.raises(SkipPropertyException, match="missing source traffic minutes"):
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))


def test_misawa_mansion_extracts_station_walk_minutes():
    """Issue #1447: 駅名と徒歩が連結した表記から所要時間を正常抽出できること."""
    html = """
    <html><body>
      <h1>【中古マンション】クレイシア赤羽</h1>
      <table>
        <tr><th>価格</th><td>8,599万円</td></tr>
        <tr><th>所在地</th><td>東京都北区赤羽2丁目</td></tr>
        <tr><th>沿線・駅</th><td>東京メトロ南北線 赤羽岩淵駅徒歩4分</td></tr>
        <tr><th>専有面積</th><td>57.79㎡</td></tr>
        <tr><th>間取り</th><td>2LDK</td></tr>
        <tr><th>完成時期</th><td>2020年03月</td></tr>
        <tr><th>所在階</th><td>5階/10階建</td></tr>
      </table>
    </body></html>
    """
    parser = MisawaMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://realestate.misawa.co.jp/search/sale/detail/9537267/"
    parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))
    assert item.railwayWalkMinute1 == 4


def test_daikyo_mansion_skips_placeholder_traffic_without_minutes():
    """Issue #1458: 元HTMLの交通欄がプレースホルダー '００' のみの場合は SkipPropertyException."""
    html = """
    <html><body>
      <h1>オーヴィジョン草牟田</h1>
      <table>
        <tr><th>価格</th><td>3,050万円</td></tr>
        <tr><th>所在地</th><td>鹿児島県鹿児島市草牟田</td></tr>
        <tr><th>交通</th><td>００</td></tr>
        <tr><th>専有面積</th><td>85.25㎡</td></tr>
        <tr><th>間取り</th><td>4LDK</td></tr>
        <tr><th>築年月</th><td>2006年2月</td></tr>
        <tr><th>所在階 / 階建</th><td>9階 / 地上12階</td></tr>
      </table>
    </body></html>
    """
    parser = DaikyoMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.daikyo-anabuki.co.jp/buy/detail/MHF96260/"
    with pytest.raises(SkipPropertyException, match="missing source traffic minutes"):
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))


def test_mizuho_kodate_skips_bus_stop_only_traffic():
    """Issue #1955: 元HTMLの交通欄がバス停名のみで所要時間がない場合は SkipPropertyException."""
    html = """
    <html><body>
      <h1>広島県広島市佐伯区 石内北２丁目</h1>
      <table>
        <tr><th>価格</th><td>4,380万円</td></tr>
        <tr><th>所在地</th><td>広島県広島市佐伯区石内北2丁目</td></tr>
        <tr><th>交通</th><td>こころ展望公園入口停</td></tr>
        <tr><th>土地面積</th><td>176.55㎡</td></tr>
        <tr><th>建物面積</th><td>96.05㎡</td></tr>
        <tr><th>間取り</th><td>4LDK</td></tr>
        <tr><th>築年月</th><td>2018年02月</td></tr>
      </table>
    </body></html>
    """
    parser = MizuhoKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.mizuho-re.co.jp/buyers/property/001301297036/"
    with pytest.raises(SkipPropertyException, match="missing source traffic minutes"):
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))


def test_mizuho_mansion_skips_bus_stop_only_traffic():
    """Issue #1956: 元HTMLの交通欄がバス停名のみで所要時間がない場合は SkipPropertyException."""
    html = """
    <html><body>
      <h1>ライオンズヒルズ牛田早稲田</h1>
      <table>
        <tr><th>価格</th><td>1,050万円</td></tr>
        <tr><th>所在地</th><td>広島県広島市東区牛田早稲田</td></tr>
        <tr><th>交通</th><td>牛田早稲田団地三丁目</td></tr>
        <tr><th>専有面積</th><td>62.70㎡</td></tr>
        <tr><th>間取り</th><td>3LDK</td></tr>
        <tr><th>築年月</th><td>1991年10月</td></tr>
        <tr><th>所在階</th><td>14階</td></tr>
      </table>
    </body></html>
    """
    parser = MizuhoMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.mizuho-re.co.jp/buyers/property/002301407033/"
    with pytest.raises(SkipPropertyException, match="missing source traffic minutes"):
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))


def test_nomura_mansion_skips_pre_1900_source_typo_built_year():
    """Issue #1957: 元HTMLの築年月が1900年以前 (1878年3月) の場合は SkipPropertyException."""
    html = """
    <html><body>
      <h1>信濃町ハイム</h1>
      <table>
        <tr><th>価格</th><td>7,199万円</td></tr>
        <tr><th>所在地</th><td>東京都新宿区南元町</td></tr>
        <tr><th>交通</th><td>中央・総武線「信濃町」駅 徒歩7分</td></tr>
        <tr><th>専有面積</th><td>58.80㎡</td></tr>
        <tr><th>間取り</th><td>2LDK</td></tr>
        <tr><th>築年月</th><td>1878年3月</td></tr>
        <tr><th>所在階</th><td>3階/7階建</td></tr>
      </table>
    </body></html>
    """
    parser = NomuraMansionParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.nomu.com/mansion/id/RE570726/"
    with pytest.raises(SkipPropertyException, match="invalid source built year"):
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))


def test_athome_kodate_skips_buy_other_non_kodate_listing():
    """Issue #1463: athome /buy_other/ の種目=売その他は戸建パーサーでスキップされること."""
    html = """
    <html><head><title>【アットホーム】府中市紅葉丘２丁目戸建｜府中市の売その他</title></head><body>
      <h1>売その他府中市紅葉丘２丁目戸建 2階</h1>
      <table>
        <tr><th>物件種目</th><td>売その他</td></tr>
        <tr><th>価格</th><td>3,200万円</td></tr>
        <tr><th>使用部分面積</th><td>37.19㎡</td></tr>
      </table>
    </body></html>
    """
    parser = AthomeKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.athome.co.jp/buy_other/1171717507/"
    with pytest.raises(SkipPropertyException, match="Non-kodate") as exc_info:
        parser._parsePropertyDetailPage(item, BeautifulSoup(html, "html.parser"))
    assert exc_info.value.permanent is True


def test_classify_fetch_exception_delists_permanent_skip_without_circuit_breaker():
    """永続的SkipPropertyException・IncompatiblePropertyTypeExceptionはdelist扱いとし一時スキップと区別すること."""
    from package.api.api import ParseDetailPageAsyncBase
    from package.parser.baseParser import IncompatiblePropertyTypeException

    class _DummyProc(ParseDetailPageAsyncBase):
        def _generateParser(self):
            return None

        def _getApiKey(self):
            return ""

        def _getCloudPararellLimit(self):
            return 1

        def _getLocalPararellLimit(self):
            return 1

        def _getTimeOutSecond(self):
            return 30

    proc = _DummyProc()
    proc.url = "https://www.nomu.com/mansion/id/RE570726/"

    item, is_delisted, err = proc._classify_fetch_exception(
        SkipPropertyException("invalid source built year", permanent=True)
    )
    assert (item, is_delisted, err) == (None, True, None)

    item2, is_delisted2, err2 = proc._classify_fetch_exception(
        IncompatiblePropertyTypeException("type mismatch")
    )
    assert (item2, is_delisted2, err2) == (None, False, None)

    item3, is_delisted3, err3 = proc._classify_fetch_exception(
        SkipPropertyException("temporary timeout", permanent=False)
    )
    assert (item3, is_delisted3, err3) == (None, False, None)
