# -*- coding: utf-8 -*-
"""Async crawl API classes for Mitsubishi Estate House Net (mec)."""
from package.api.api import (
    API_KEY_MEC_INVESTMENT_DETAIL,
    API_KEY_MEC_INVESTMENT_START,
    API_KEY_MEC_KODATE_DETAIL,
    API_KEY_MEC_KODATE_START,
    API_KEY_MEC_MANSION_DETAIL,
    API_KEY_MEC_MANSION_START,
    API_KEY_MEC_TOCHI_DETAIL,
    API_KEY_MEC_TOCHI_START,
    ParseDetailPageAsyncBase,
    ParseMiddlePageAsyncBase,
)
from package.api.registry import ApiRegistry
from package.parser.mecParser import (
    MecInvestmentParser,
    MecKodateParser,
    MecMansionParser,
    MecTochiParser,
)

DETAIL_PARALLEL_LIMIT = 2
MIDDLE_PARALLEL_LIMIT = 2


class ParseMecMansionDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return MecMansionParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseMecMansionStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return MecMansionParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_MEC_MANSION_DETAIL
    def _getNextPageApiKey(self): return API_KEY_MEC_MANSION_START


class ParseMecKodateDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return MecKodateParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseMecKodateStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return MecKodateParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_MEC_KODATE_DETAIL
    def _getNextPageApiKey(self): return API_KEY_MEC_KODATE_START


class ParseMecTochiDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return MecTochiParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseMecTochiStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return MecTochiParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_MEC_TOCHI_DETAIL
    def _getNextPageApiKey(self): return API_KEY_MEC_TOCHI_START


class ParseMecInvestmentDetailFuncAsync(ParseDetailPageAsyncBase):
    def _generateParser(self): return MecInvestmentParser()
    def _getLocalPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return DETAIL_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 60
    def _getApiKey(self): return ""


class ParseMecInvestmentStartAsync(ParseMiddlePageAsyncBase):
    def _generateParser(self): return MecInvestmentParser()
    def _getParserFunc(self): return self.parser.parseRootPage
    def _getNextPageParserFunc(self): return self.parser.parseNextPage
    def _isBsMiddlePage(self): return True
    def _getLocalPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getCloudPararellLimit(self): return MIDDLE_PARALLEL_LIMIT
    def _getTimeOutSecond(self): return 600
    def _getApiKey(self): return API_KEY_MEC_INVESTMENT_DETAIL
    def _getNextPageApiKey(self): return API_KEY_MEC_INVESTMENT_START


ApiRegistry.register(API_KEY_MEC_MANSION_START, ParseMecMansionStartAsync)
ApiRegistry.register(API_KEY_MEC_MANSION_DETAIL, ParseMecMansionDetailFuncAsync)
ApiRegistry.register(API_KEY_MEC_KODATE_START, ParseMecKodateStartAsync)
ApiRegistry.register(API_KEY_MEC_KODATE_DETAIL, ParseMecKodateDetailFuncAsync)
ApiRegistry.register(API_KEY_MEC_TOCHI_START, ParseMecTochiStartAsync)
ApiRegistry.register(API_KEY_MEC_TOCHI_DETAIL, ParseMecTochiDetailFuncAsync)
ApiRegistry.register(API_KEY_MEC_INVESTMENT_START, ParseMecInvestmentStartAsync)
ApiRegistry.register(API_KEY_MEC_INVESTMENT_DETAIL, ParseMecInvestmentDetailFuncAsync)
