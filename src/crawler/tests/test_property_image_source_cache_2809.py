"""
全サイト共通・クロール時の画像 URL 配列軽量キャッシュテスト (Issue #2809):
- PropertyImageSource モデル定義確認
- extract_clean_image_candidates の重複除去・ノイズ除外・前面道路保持・上限20件
- save_property_image_source の空入力ガード
"""

from bs4 import BeautifulSoup

from package.models.evaluation import PropertyImageSource
from package.utils.image_source_cache import (
    MAX_CACHED_IMAGE_URLS,
    extract_clean_image_candidates,
    save_property_image_source,
)


def test_property_image_source_model_fields():
    field_names = {f.name for f in PropertyImageSource._meta.get_fields()}
    for expected in ("property_url", "company", "property_type", "image_urls", "image_count", "updated_at"):
        assert expected in field_names


def test_extract_clean_image_candidates_dedups_filters_and_caps():
    img_tags = [
        '<img src="/img/plot.jpg" alt="区画図">',
        '<img src="/img/plot.jpg" alt="区画図(重複)">',
        '<img src="/img/road.jpg" alt="前面道路・擁壁">',
        '<img src="/img/map.jpg" alt="現地案内図">',
        '<img src="/img/logo.png" alt="会社ロゴ">',
    ]
    # 上限キャップ確認のため追加で 25 枚の内装画像を投入
    img_tags.extend(f'<img src="/img/room_{i}.jpg" alt="リビング{i}">' for i in range(25))
    soup = BeautifulSoup("<html><body>" + "".join(img_tags) + "</body></html>", "html.parser")

    candidates = extract_clean_image_candidates(soup, "https://example.com/detail/1")
    urls = [c["url"] for c in candidates]

    assert len(candidates) == MAX_CACHED_IMAGE_URLS
    assert "https://example.com/img/plot.jpg" in urls
    assert "https://example.com/img/road.jpg" in urls
    assert urls.count("https://example.com/img/plot.jpg") == 1
    assert "https://example.com/img/map.jpg" not in urls
    assert "https://example.com/img/logo.png" not in urls


def test_save_property_image_source_skips_empty_inputs():
    assert save_property_image_source("", "kenbiya", "invest_apartment", [{"url": "https://a.com/1.jpg"}]) is False
    assert save_property_image_source("https://a.com/p/1", "kenbiya", "invest_apartment", []) is False
