# -*- coding: utf-8 -*-
"""Async crawl API classes for Fukuya Real Estate (fukuya) — nationwide 3-stage crawl."""
from package.api.api import (
    API_KEY_FUKUYA_KODATE_AREA,
    API_KEY_FUKUYA_KODATE_DETAIL,
    API_KEY_FUKUYA_KODATE_LIST,
    API_KEY_FUKUYA_KODATE_START,
    API_KEY_FUKUYA_MANSION_AREA,
    API_KEY_FUKUYA_MANSION_DETAIL,
    API_KEY_FUKUYA_MANSION_LIST,
    API_KEY_FUKUYA_MANSION_START,
    API_KEY_FUKUYA_TOCHI_AREA,
    API_KEY_FUKUYA_TOCHI_DETAIL,
    API_KEY_FUKUYA_TOCHI_LIST,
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
    def _getNextPageParserFunc(self): return None
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_MANSION_LIST


class ParseFukuyaMansionAreaAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaMansionParser()
    def _getParserFunc(self): return self.parser.parseAreaPage
    def _getNextPageParserFunc(self): return None
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_MANSION_LIST


class ParseFukuyaMansionListAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaMansionParser()
    def _getParserFunc(self): return self.parser.parsePropertyListPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_MANSION_DETAIL
    def _getNextPageApiKey(self): return API_KEY_FUKUYA_MANSION_LIST


class ParseFukuyaKodateDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return FukuyaKodateParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseFukuyaKodateStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaKodateParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return None
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_KODATE_LIST


class ParseFukuyaKodateAreaAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaKodateParser()
    def _getParserFunc(self): return self.parser.parseAreaPage
    def _getNextPageParserFunc(self): return None
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_KODATE_LIST


class ParseFukuyaKodateListAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaKodateParser()
    def _getParserFunc(self): return self.parser.parsePropertyListPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_KODATE_DETAIL
    def _getNextPageApiKey(self): return API_KEY_FUKUYA_KODATE_LIST


class ParseFukuyaTochiDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return FukuyaTochiParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseFukuyaTochiStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaTochiParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return None
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_TOCHI_LIST


class ParseFukuyaTochiAreaAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaTochiParser()
    def _getParserFunc(self): return self.parser.parseAreaPage
    def _getNextPageParserFunc(self): return None
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_TOCHI_LIST


class ParseFukuyaTochiListAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return FukuyaTochiParser()
    def _getParserFunc(self): return self.parser.parsePropertyListPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_FUKUYA_TOCHI_DETAIL
    def _getNextPageApiKey(self): return API_KEY_FUKUYA_TOCHI_LIST


ApiRegistry.register(API_KEY_FUKUYA_MANSION_START, ParseFukuyaMansionStartAsync)
ApiRegistry.register(API_KEY_FUKUYA_MANSION_AREA, ParseFukuyaMansionAreaAsync)
ApiRegistry.register(API_KEY_FUKUYA_MANSION_LIST, ParseFukuyaMansionListAsync)
ApiRegistry.register(API_KEY_FUKUYA_MANSION_DETAIL, ParseFukuyaMansionDetailFuncAsync)
ApiRegistry.register(API_KEY_FUKUYA_KODATE_START, ParseFukuyaKodateStartAsync)
ApiRegistry.register(API_KEY_FUKUYA_KODATE_AREA, ParseFukuyaKodateAreaAsync)
ApiRegistry.register(API_KEY_FUKUYA_KODATE_LIST, ParseFukuyaKodateListAsync)
ApiRegistry.register(API_KEY_FUKUYA_KODATE_DETAIL, ParseFukuyaKodateDetailFuncAsync)
ApiRegistry.register(API_KEY_FUKUYA_TOCHI_START, ParseFukuyaTochiStartAsync)
ApiRegistry.register(API_KEY_FUKUYA_TOCHI_AREA, ParseFukuyaTochiAreaAsync)
ApiRegistry.register(API_KEY_FUKUYA_TOCHI_LIST, ParseFukuyaTochiListAsync)
ApiRegistry.register(API_KEY_FUKUYA_TOCHI_DETAIL, ParseFukuyaTochiDetailFuncAsync)
