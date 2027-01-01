# -*- coding: utf-8 -*-
"""Unit tests for Issue #2794: ProxySQL SELECT 1 check MySQLdb support and middle page chunk flush isolation."""
import sys
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from bs4 import BeautifulSoup
from django.db import OperationalError

from package.api.api import ParseMiddlePageAsyncBase, MIDDLE_PAGE_PARSE_FAILURE_PREFIX
from package.api.kenbiya import _check_proxysql_select1


def test_check_proxysql_select1_with_mysqldb():
    """_check_proxysql_select1 が MySQLdb を優先して使用し、SELECT 1 で疎通確認できること"""
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = (1,)
    mock_cursor.__enter__.return_value = mock_cursor

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    with patch("MySQLdb.connect", return_value=mock_conn) as mock_connect:
        result = _check_proxysql_select1(host="127.0.0.1", port=6033, timeout=3)
        assert result is True
        mock_connect.assert_called_once()
        kwargs = mock_connect.call_args[1]
        assert kwargs["host"] == "127.0.0.1"
        assert kwargs["port"] == 6033
        assert "passwd" in kwargs
        assert "db" in kwargs
        mock_cursor.execute.assert_called_once_with("SELECT 1")
        mock_conn.close.assert_called_once()


def test_check_proxysql_select1_falls_back_to_pymysql_when_mysqldb_missing():
    """MySQLdb がインポートできない場合に pymysql にフォールバックすること"""
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = (1,)
    mock_cursor.__enter__.return_value = mock_cursor

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor

    mock_pymysql = MagicMock()
    mock_pymysql.connect.return_value = mock_conn

    with patch.dict(sys.modules, {"MySQLdb": None, "pymysql": mock_pymysql}):
        result = _check_proxysql_select1(host="127.0.0.1", port=6033, timeout=3)
        assert result is True
        mock_pymysql.connect.assert_called_once()
        kwargs = mock_pymysql.connect.call_args[1]
        assert kwargs["host"] == "127.0.0.1"
        assert kwargs["port"] == 6033
        assert "password" in kwargs
        assert "database" in kwargs


def test_check_proxysql_select1_returns_false_on_connection_error():
    """接続例外発生時に例外を送出せず False を返すこと"""
    with patch("MySQLdb.connect", side_effect=OperationalError(2003, "Can't connect to MySQL server")):
        with patch.dict(sys.modules, {"pymysql": None}):
            result = _check_proxysql_select1(host="127.0.0.1", port=6033, timeout=3)
            assert result is False


class DummyStreamMiddlePage(ParseMiddlePageAsyncBase):
    def _getLocalPararellLimit(self):
        return 1

    def _getCloudPararellLimit(self):
        return 1

    def _generateParser(self):
        return None

    def _getTimeOutSecond(self):
        return 60

    def _getApiKey(self):
        return "detail"

    def _getTreatPageArg(self):
        return None

    def _getParserFunc(self):
        async def sample_generator(_response):
            yield "https://example.com/detail/1"
            yield "https://example.com/detail/2"
        return sample_generator


class DummyFailingParserMiddlePage(ParseMiddlePageAsyncBase):
    def _getLocalPararellLimit(self):
        return 1

    def _getCloudPararellLimit(self):
        return 1

    def _generateParser(self):
        return None

    def _getTimeOutSecond(self):
        return 60

    def _getApiKey(self):
        return "detail"

    def _getTreatPageArg(self):
        return None

    def _getParserFunc(self):
        async def failing_generator(_response):
            if True:
                raise ValueError("DOM selector syntax error in list parser")
            yield "never"
        return failing_generator


@pytest.mark.asyncio
async def test_process_middle_page_stream_isolates_chunk_flush_exception_from_parse_failure():
    """下流のチャンクフラッシュ（DB接続・ディスパッチ）例外発生時に Middle Page Parse Failure として誤判定・誤HTML保存されないこと"""
    instance = DummyStreamMiddlePage()
    # チャンクフラッシュで DB接続例外をシミュレート
    instance._flush_middle_page_chunk = AsyncMock(
        side_effect=OperationalError(2013, "Lost connection to MySQL server at 'waiting for initial communication packet', system error: 110")
    )
    instance._extract_next_page_url = AsyncMock(return_value="")

    with patch.object(instance, "_save_error_html_by_url", new_callable=AsyncMock) as mock_save:
        html = "<html><body><div class='item'>1</div><div class='item'>2</div></body></html>"
        soup = BeautifulSoup(html, "html.parser")
        results = []

        with pytest.raises(OperationalError) as exc_info:
            await instance._process_middle_page_stream(soup, "https://example.com/list/1", results)

        assert 2013 in exc_info.value.args or "Lost connection" in str(exc_info.value)
        # チャンクフラッシュエラーのため、パーサーエラーHTML保存 (_save_error_html_by_url) は呼ばれてはならない
        assert not any(
            MIDDLE_PAGE_PARSE_FAILURE_PREFIX in str(call.args)
            for call in mock_save.call_args_list
        )


@pytest.mark.asyncio
async def test_process_middle_page_stream_still_captures_true_parse_failure():
    """HTMLパーサー自体の構文エラー・DOMパース例外発生時は従来どおり Middle Page Parse Failure としてエラーHTMLを保存すること"""
    instance = DummyFailingParserMiddlePage()
    instance._flush_middle_page_chunk = AsyncMock(return_value=[])
    instance._extract_next_page_url = AsyncMock(return_value="")

    with patch.object(instance, "_save_error_html_by_url", new_callable=AsyncMock) as mock_save:
        html = "<html><body><div class='item'>broken</div></body></html>"
        soup = BeautifulSoup(html, "html.parser")
        results = []

        with pytest.raises(ValueError, match="DOM selector syntax error"):
            await instance._process_middle_page_stream(soup, "https://example.com/list/1", results)

        # パーサー例外のため、エラーHTML保存が呼ばれること
        mock_save.assert_called_once()
        call_args = mock_save.call_args[0]
        assert call_args[0] == "https://example.com/list/1"
        assert MIDDLE_PAGE_PARSE_FAILURE_PREFIX in call_args[2]
        assert "DOM selector syntax error" in call_args[2]
