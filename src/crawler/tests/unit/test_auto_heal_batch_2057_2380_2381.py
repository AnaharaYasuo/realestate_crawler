"""回帰単体テスト: Issue #2057, #2380, #2381 自動修復バッチ"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from bs4 import BeautifulSoup

from package.ml.features.land_valuation_extras import _detect_special_sale_share
from package.parser.baseParser import SkipPropertyException
from package.parser.mitsuiParser import MitsuiKodateParser
from package.utils.open_data_cache_sync import ensure_local_cache_from_storage
from package.utils.storage import ObjectStorageManager


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("シェアハウス運営中の投資物件", 1.0),
        ("全4区画の新規分譲地", 1.0),
        ("A区画 建築条件なし売地", 1.0),
        ("底地権の売却案件", 1.0),
        ("ゲストハウス用途可", 1.0),
        ("南向き4LDKの中古一戸建て 駐車場2台", 0.0),
        ("私道持分1/4あり 通常の居住用戸建", 0.0),
    ],
)
def test_issue_2057_detect_special_sale_share_patterns(text: str, expected: float) -> None:
    assert _detect_special_sale_share(text) == expected


def test_issue_2380_gcs_download_ignore_not_found_logs_no_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mgr = ObjectStorageManager.__new__(ObjectStorageManager)
    mgr.is_gcs = True
    mgr.bucket_name = "test-bucket"
    blob = MagicMock()
    blob.exists.return_value = False
    mgr.gcs_bucket = MagicMock()
    mgr.gcs_bucket.blob.return_value = blob

    dest = tmp_path / "mlit_gis_zones_cache.json"
    with caplog.at_level(logging.ERROR):
        mgr.download_file("ml_reference_data/mlit_gis_zones_cache.json", str(dest), ignore_not_found=True)

    assert not dest.exists()
    blob.download_to_filename.assert_not_called()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_issue_2380_ensure_local_cache_passes_ignore_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPEN_DATA_STORAGE_SYNC_FORCE", "1")
    called: list[tuple[str, str, bool]] = []

    class FakeStorage:
        def download_file(self, key: str, local_path: str, ignore_not_found: bool = False) -> None:
            called.append((key, local_path, ignore_not_found))

    dest = tmp_path / "mlit_gis_zones_cache.json"
    ok = ensure_local_cache_from_storage(dest, "mlit_gis_zones_cache.json", storage_getter=FakeStorage)
    assert ok is False
    assert called == [("ml_reference_data/mlit_gis_zones_cache.json", str(dest), True)]


def test_issue_2381_mitsui_kodate_skips_non_residential_without_madori() -> None:
    html = """
    <html>
      <head><title>福岡県朝倉郡筑前町 工場・事務所・倉庫 | 三井のリハウス</title></head>
      <body>
        <h1 class="headline1">福岡県朝倉郡筑前町 工場・事務所・倉庫</h1>
        <div class="price-value">3,500万円</div>
        <table>
          <tr><th>所在地</th><td>福岡県朝倉郡筑前町</td></tr>
          <tr><th>建物面積</th><td>120.00㎡</td></tr>
          <tr><th>土地面積</th><td>300.00㎡</td></tr>
        </table>
      </body>
    </html>
    """
    soup = BeautifulSoup(html, "html.parser")
    parser = MitsuiKodateParser()
    item = parser.createEntity()
    item.pageUrl = "https://www.rehouse.co.jp/buy/kodate/bkdetail/FGCBGA09/"

    with pytest.raises(SkipPropertyException, match="Non-residential property without madori"):
        parser._parsePropertyDetailPage(item, soup)
