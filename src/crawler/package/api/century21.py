# -*- coding: utf-8 -*-
"""Async crawl API classes for Century 21 (century21) — nationwide 47-pref 2-stage crawl."""
from package.api.api import (
    API_KEY_CENTURY21_KODATE_DETAIL,
    API_KEY_CENTURY21_KODATE_LIST,
    API_KEY_CENTURY21_KODATE_START,
    API_KEY_CENTURY21_MANSION_DETAIL,
    API_KEY_CENTURY21_MANSION_LIST,
    API_KEY_CENTURY21_MANSION_START,
    API_KEY_CENTURY21_TOCHI_DETAIL,
    API_KEY_CENTURY21_TOCHI_LIST,
    API_KEY_CENTURY21_TOCHI_START,
    ParseDetailPageAsyncBase,
    ParseMiddlePageAsyncBase,
)
from package.api.registry import ApiRegistry
from package.parser.century21Parser import (
    Century21KodateParser,
    Century21MansionParser,
    Century21TochiParser,
)

DETAIL_PARALLEL_LIMIT = 2
MIDDLE_PARALLEL_LIMIT = 1


class ParseCentury21MansionDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return Century21MansionParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseCentury21MansionStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return Century21MansionParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPrefPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_CENTURY21_MANSION_LIST
    def _getNextPageApiKey(self): return API_KEY_CENTURY21_MANSION_START


class ParseCentury21MansionListAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return Century21MansionParser()
    def _getParserFunc(self): return self.parser.parsePropertyListPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_CENTURY21_MANSION_DETAIL
    def _getNextPageApiKey(self): return API_KEY_CENTURY21_MANSION_LIST


class ParseCentury21KodateDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return Century21KodateParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseCentury21KodateStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return Century21KodateParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPrefPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_CENTURY21_KODATE_LIST
    def _getNextPageApiKey(self): return API_KEY_CENTURY21_KODATE_START


class ParseCentury21KodateListAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return Century21KodateParser()
    def _getParserFunc(self): return self.parser.parsePropertyListPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_CENTURY21_KODATE_DETAIL
    def _getNextPageApiKey(self): return API_KEY_CENTURY21_KODATE_LIST


class ParseCentury21TochiDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return Century21TochiParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseCentury21TochiStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return Century21TochiParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPrefPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_CENTURY21_TOCHI_LIST
    def _getNextPageApiKey(self): return API_KEY_CENTURY21_TOCHI_START


class ParseCentury21TochiListAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return Century21TochiParser()
    def _getParserFunc(self): return self.parser.parsePropertyListPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_CENTURY21_TOCHI_DETAIL
    def _getNextPageApiKey(self): return API_KEY_CENTURY21_TOCHI_LIST


ApiRegistry.register(API_KEY_CENTURY21_MANSION_START, ParseCentury21MansionStartAsync)
ApiRegistry.register(API_KEY_CENTURY21_MANSION_LIST, ParseCentury21MansionListAsync)
ApiRegistry.register(API_KEY_CENTURY21_MANSION_DETAIL, ParseCentury21MansionDetailFuncAsync)
ApiRegistry.register(API_KEY_CENTURY21_KODATE_START, ParseCentury21KodateStartAsync)
ApiRegistry.register(API_KEY_CENTURY21_KODATE_LIST, ParseCentury21KodateListAsync)
ApiRegistry.register(API_KEY_CENTURY21_KODATE_DETAIL, ParseCentury21KodateDetailFuncAsync)
ApiRegistry.register(API_KEY_CENTURY21_TOCHI_START, ParseCentury21TochiStartAsync)
ApiRegistry.register(API_KEY_CENTURY21_TOCHI_LIST, ParseCentury21TochiListAsync)
ApiRegistry.register(API_KEY_CENTURY21_TOCHI_DETAIL, ParseCentury21TochiDetailFuncAsync)
