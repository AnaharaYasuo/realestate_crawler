# -*- coding: utf-8 -*-
"""Async crawl API classes for Fukuya Real Estate (fukuya)."""
from package.api.api import (
    API_KEY_FUKUYA_KODATE_DETAIL,
    API_KEY_FUKUYA_KODATE_START,
    API_KEY_FUKUYA_MANSION_DETAIL,
    API_KEY_FUKUYA_MANSION_START,
    API_KEY_FUKUYA_TOCHI_DETAIL,
    API_KEY_FUKUYA_TOCHI_START,
    ParseDetailPageAsyncBase,
    ParseMiddlePageAsyncBase,
)
from package.api.registry import ApiRegistry
from package.parser.fukuyaParser import (
    FukuyaKodateParser,
    FukuyaMansionParser,
    FukuyaTochiParser,
)

DETAIL_PARALLEL_LIMIT = 3
MIDDLE_PARALLEL_LIMIT = 3


class ParseFukuyaMansionDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return FukuyaMansionParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseFukuyaMansionStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaMansionParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_MANSION_DETAIL
    def _getNextPageApiKey(self): return API_KEY_FUKUYA_MANSION_START


class ParseFukuyaKodateDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return FukuyaKodateParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseFukuyaKodateStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaKodateParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_KODATE_DETAIL
    def _getNextPageApiKey(self): return API_KEY_FUKUYA_KODATE_START


class ParseFukuyaTochiDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return FukuyaTochiParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseFukuyaTochiStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaTochiParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_TOCHI_DETAIL
    def _getNextPageApiKey(self): return API_KEY_FUKUYA_TOCHI_START


ApiRegistry.register(API_KEY_FUKUYA_MANSION_START, ParseFukuyaMansionStartAsync)
ApiRegistry.register(API_KEY_FUKUYA_MANSION_DETAIL, ParseFukuyaMansionDetailFuncAsync)
ApiRegistry.register(API_KEY_FUKUYA_KODATE_START, ParseFukuyaKodateStartAsync)
ApiRegistry.register(API_KEY_FUKUYA_KODATE_DETAIL, ParseFukuyaKodateDetailFuncAsync)
ApiRegistry.register(API_KEY_FUKUYA_TOCHI_START, ParseFukuyaTochiStartAsync)
ApiRegistry.register(API_KEY_FUKUYA_TOCHI_DETAIL, ParseFukuyaTochiDetailFuncAsync)
