import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from package.parser.athomeParser import AthomeMansionParser
from package.utils import property_type_detector, storage
from package.utils.url_router import UrlRouter


def test_athome_pw_concurrency_env_parsing(monkeypatch):
    monkeypatch.delenv("ATHOME_PLAYWRIGHT_CONCURRENCY", raising=False)
    monkeypatch.setenv("LOCAL_DETAIL_CONCURRENCY", "2")
    assert AthomeMansionParser._athome_get_pw_concurrency() == 1

    monkeypatch.setenv("ATHOME_PLAYWRIGHT_CONCURRENCY", "2")
    assert AthomeMansionParser._athome_get_pw_concurrency() == 2

    monkeypatch.setenv("ATHOME_PLAYWRIGHT_CONCURRENCY", "invalid")
    assert AthomeMansionParser._athome_get_pw_concurrency() == 1

    monkeypatch.setenv("ATHOME_PLAYWRIGHT_CONCURRENCY", "0")
    assert AthomeMansionParser._athome_get_pw_concurrency() == 1


@pytest.mark.asyncio
async def test_athome_shared_browser_reused_and_blocks_heavy_assets(monkeypatch):
    monkeypatch.setenv("LOCAL_DETAIL_CONCURRENCY", "1")
    AthomeMansionParser._athome_pw_state.clear()

    route_callbacks = []

    mock_page = MagicMock()
    mock_page.route = AsyncMock(side_effect=lambda pattern, cb: route_callbacks.append(cb))
    mock_page.content = AsyncMock(return_value="<html><body>ok</body></html>")
    mock_page.close = AsyncMock()

    mock_context = MagicMock()
    mock_context.add_init_script = AsyncMock()
    mock_context.new_page = AsyncMock(return_value=mock_page)
    mock_context.close = AsyncMock()

    mock_browser = MagicMock()
    mock_browser.is_connected = MagicMock(return_value=True)
    mock_browser.new_context = AsyncMock(return_value=mock_context)
    mock_browser.close = AsyncMock()

    mock_pw_instance = MagicMock()
    mock_pw_instance.chromium.launch = AsyncMock(return_value=mock_browser)
    mock_pw_instance.stop = AsyncMock()

    mock_async_pw_ctx = MagicMock()
    mock_async_pw_ctx.start = AsyncMock(return_value=mock_pw_instance)

    parser = AthomeMansionParser()
    parser._athome_settle_page = AsyncMock()
    parser._athome_reload_if_challenge = AsyncMock(side_effect=lambda page, url, html: html)

    with patch("playwright.async_api.async_playwright", return_value=mock_async_pw_ctx):
        res1 = await parser._athome_fetch_with_playwright("https://www.athome.co.jp/test/1")
        res2 = await parser._athome_fetch_with_playwright("https://www.athome.co.jp/test/2")

    assert res1 == b"<html><body>ok</body></html>"
    assert res2 == b"<html><body>ok</body></html>"
    # Launched only once and reused across calls
    assert mock_pw_instance.chromium.launch.await_count == 1

    # Verify asset blocking callback
    assert len(route_callbacks) >= 1
    cb = route_callbacks[0]
    img_route = MagicMock()
    img_route.request.resource_type = "image"
    img_route.abort = AsyncMock()
    img_route.continue_ = AsyncMock()
    await cb(img_route)
    img_route.abort.assert_awaited_once()

    doc_route = MagicMock()
    doc_route.request.resource_type = "document"
    doc_route.abort = AsyncMock()
    doc_route.continue_ = AsyncMock()
    await cb(doc_route)
    doc_route.continue_.assert_awaited_once()

    AthomeMansionParser._athome_pw_state.clear()


def test_lazy_loaders_for_genai_and_boto3():
    property_type_detector._ensure_genai_loaded()
    # Second call should be a fast no-op
    property_type_detector._ensure_genai_loaded()

    boto3_mod, config_cls = storage._load_boto3()
    assert hasattr(boto3_mod, "client")
    assert config_cls is not None


def test_url_router_does_not_misroute_misawa_shared_detail_url():
    # Shared detail URL should not be forced to MisawaMansionParser
    route = UrlRouter.resolve("https://realestate.misawa.co.jp/search/sale/detail/9537459/")
    assert route is None

    # Explicit bukken_type=9 still resolves to MisawaMansionParser
    mansion_route = UrlRouter.resolve("https://realestate.misawa.co.jp/search/sale/list/?bukken_type=9")
    assert mansion_route is not None
    assert mansion_route["parser_cls"] == "MisawaMansionParser"
