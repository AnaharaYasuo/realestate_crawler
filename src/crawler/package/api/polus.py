# -*- coding: utf-8 -*-
"""Async crawl API classes for Polus (polus)."""
from package.api.api import (
    API_KEY_POLUS_KODATE_DETAIL,
    API_KEY_POLUS_KODATE_START,
    API_KEY_POLUS_MANSION_DETAIL,
    API_KEY_POLUS_MANSION_START,
    API_KEY_POLUS_TOCHI_DETAIL,
    API_KEY_POLUS_TOCHI_START,
    ParseDetailPageAsyncBase,
    ParseMiddlePageAsyncBase,
)
from package.api.registry import ApiRegistry
from package.parser.polusParser import (
    PolusKodateParser,
    PolusMansionParser,
    PolusTochiParser,
)

DETAIL_PARALLEL_LIMIT = 3
MIDDLE_PARALLEL_LIMIT = 3


class ParsePolusMansionDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return PolusMansionParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParsePolusMansionStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return PolusMansionParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_POLUS_MANSION_DETAIL
    def _getNextPageApiKey(self): return API_KEY_POLUS_MANSION_START


class ParsePolusKodateDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return PolusKodateParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParsePolusKodateStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return PolusKodateParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_POLUS_KODATE_DETAIL
    def _getNextPageApiKey(self): return API_KEY_POLUS_KODATE_START


class ParsePolusTochiDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return PolusTochiParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParsePolusTochiStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return PolusTochiParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_POLUS_TOCHI_DETAIL
    def _getNextPageApiKey(self): return API_KEY_POLUS_TOCHI_START


ApiRegistry.register(API_KEY_POLUS_MANSION_START, ParsePolusMansionStartAsync)
ApiRegistry.register(API_KEY_POLUS_MANSION_DETAIL, ParsePolusMansionDetailFuncAsync)
ApiRegistry.register(API_KEY_POLUS_KODATE_START, ParsePolusKodateStartAsync)
ApiRegistry.register(API_KEY_POLUS_KODATE_DETAIL, ParsePolusKodateDetailFuncAsync)
ApiRegistry.register(API_KEY_POLUS_TOCHI_START, ParsePolusTochiStartAsync)
ApiRegistry.register(API_KEY_POLUS_TOCHI_DETAIL, ParsePolusTochiDetailFuncAsync)
