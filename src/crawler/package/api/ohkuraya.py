# -*- coding: utf-8 -*-
"""Async crawl API classes for Okuraya Jutaku (ohkuraya)."""
from package.api.api import (
    API_KEY_OHKURAYA_MANSION_DETAIL,
    API_KEY_OHKURAYA_MANSION_START,
    ParseDetailPageAsyncBase,
    ParseMiddlePageAsyncBase,
)
from package.api.registry import ApiRegistry
from package.parser.ohkurayaParser import OhkurayaMansionParser

DETAIL_PARALLEL_LIMIT = 3
MIDDLE_PARALLEL_LIMIT = 3


class ParseOhkurayaMansionDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return OhkurayaMansionParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseOhkurayaMansionStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return OhkurayaMansionParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_OHKURAYA_MANSION_DETAIL
    def _getNextPageApiKey(self): return API_KEY_OHKURAYA_MANSION_START


ApiRegistry.register(API_KEY_OHKURAYA_MANSION_START, ParseOhkurayaMansionStartAsync)
ApiRegistry.register(API_KEY_OHKURAYA_MANSION_DETAIL, ParseOhkurayaMansionDetailFuncAsync)
