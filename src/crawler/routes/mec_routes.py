# -*- coding: utf-8 -*-
"""Flask routes for Mitsubishi Estate House Net (mec)."""
import json

from flask import Blueprint, request
from package.api.api import (
    API_KEY_MEC_INVESTMENT_DETAIL,
    API_KEY_MEC_INVESTMENT_START,
    API_KEY_MEC_KODATE_DETAIL,
    API_KEY_MEC_KODATE_START,
    API_KEY_MEC_MANSION_DETAIL,
    API_KEY_MEC_MANSION_START,
    API_KEY_MEC_TOCHI_DETAIL,
    API_KEY_MEC_TOCHI_START,
)
from package.api.mec import (
    ParseMecInvestmentDetailFuncAsync,
    ParseMecInvestmentStartAsync,
    ParseMecKodateDetailFuncAsync,
    ParseMecKodateStartAsync,
    ParseMecMansionDetailFuncAsync,
    ParseMecMansionStartAsync,
    ParseMecTochiDetailFuncAsync,
    ParseMecTochiStartAsync,
)

mec_bp = Blueprint("mec", __name__)


def _handle_detail(parser_async_cls):
    request_json = request.get_json()
    if isinstance(request_json, str):
        request_json = json.loads(request_json)
    url = request_json["url"]
    parser_async_cls().main(url)
    return "finish", 200


@mec_bp.route(API_KEY_MEC_MANSION_START, methods=["POST", "GET"])
def mec_mansion_start():
    return ParseMecMansionStartAsync().main("https://www.mec-h.com/mansion/list")


mecMansionStart = mec_mansion_start


@mec_bp.route(API_KEY_MEC_MANSION_DETAIL, methods=["POST", "GET"])
def mec_mansion_detail():
    return _handle_detail(ParseMecMansionDetailFuncAsync)


mecMansionDetail = mec_mansion_detail


@mec_bp.route(API_KEY_MEC_KODATE_START, methods=["POST", "GET"])
def mec_kodate_start():
    return ParseMecKodateStartAsync().main("https://www.mec-h.com/house/list")


mecKodateStart = mec_kodate_start


@mec_bp.route(API_KEY_MEC_KODATE_DETAIL, methods=["POST", "GET"])
def mec_kodate_detail():
    return _handle_detail(ParseMecKodateDetailFuncAsync)


mecKodateDetail = mec_kodate_detail


@mec_bp.route(API_KEY_MEC_TOCHI_START, methods=["POST", "GET"])
def mec_tochi_start():
    return ParseMecTochiStartAsync().main("https://www.mec-h.com/land/list")


mecTochiStart = mec_tochi_start


@mec_bp.route(API_KEY_MEC_TOCHI_DETAIL, methods=["POST", "GET"])
def mec_tochi_detail():
    return _handle_detail(ParseMecTochiDetailFuncAsync)


mecTochiDetail = mec_tochi_detail


@mec_bp.route(API_KEY_MEC_INVESTMENT_START, methods=["POST", "GET"])
def mec_investment_start():
    return ParseMecInvestmentStartAsync().main("https://www.mec-h.com/biz/toshi")


mecInvestmentStart = mec_investment_start


@mec_bp.route(API_KEY_MEC_INVESTMENT_DETAIL, methods=["POST", "GET"])
def mec_investment_detail():
    return _handle_detail(ParseMecInvestmentDetailFuncAsync)


mecInvestmentDetail = mec_investment_detail
