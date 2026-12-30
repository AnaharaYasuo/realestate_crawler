# -*- coding: utf-8 -*-
"""Flask routes for Fukuya Real Estate (fukuya)."""
import json

from flask import Blueprint, request
from package.api.api import (
    API_KEY_FUKUYA_KODATE_DETAIL,
    API_KEY_FUKUYA_KODATE_START,
    API_KEY_FUKUYA_MANSION_DETAIL,
    API_KEY_FUKUYA_MANSION_START,
    API_KEY_FUKUYA_TOCHI_DETAIL,
    API_KEY_FUKUYA_TOCHI_START,
)
from package.api.fukuya import (
    ParseFukuyaKodateDetailFuncAsync,
    ParseFukuyaKodateStartAsync,
    ParseFukuyaMansionDetailFuncAsync,
    ParseFukuyaMansionStartAsync,
    ParseFukuyaTochiDetailFuncAsync,
    ParseFukuyaTochiStartAsync,
)

fukuya_bp = Blueprint("fukuya", __name__)


def _handle_detail(parser_async_cls):
    request_json = request.get_json()
    if isinstance(request_json, str):
        request_json = json.loads(request_json)
    url = request_json["url"]
    parser_async_cls().main(url)
    return "finish", 200


@fukuya_bp.route(API_KEY_FUKUYA_MANSION_START, methods=["POST", "GET"])
def fukuya_mansion_start():
    return ParseFukuyaMansionStartAsync().main("https://www.fukuya-k.co.jp/shutoken/mansion/tokyo/shinjuku-ku/search")


fukuyaMansionStart = fukuya_mansion_start


@fukuya_bp.route(API_KEY_FUKUYA_MANSION_DETAIL, methods=["POST", "GET"])
def fukuya_mansion_detail():
    return _handle_detail(ParseFukuyaMansionDetailFuncAsync)


fukuyaMansionDetail = fukuya_mansion_detail


@fukuya_bp.route(API_KEY_FUKUYA_KODATE_START, methods=["POST", "GET"])
def fukuya_kodate_start():
    return ParseFukuyaKodateStartAsync().main("https://www.fukuya-k.co.jp/shutoken/ikkodate/tokyo/shinjuku-ku/search")


fukuyaKodateStart = fukuya_kodate_start


@fukuya_bp.route(API_KEY_FUKUYA_KODATE_DETAIL, methods=["POST", "GET"])
def fukuya_kodate_detail():
    return _handle_detail(ParseFukuyaKodateDetailFuncAsync)


fukuyaKodateDetail = fukuya_kodate_detail


@fukuya_bp.route(API_KEY_FUKUYA_TOCHI_START, methods=["POST", "GET"])
def fukuya_tochi_start():
    return ParseFukuyaTochiStartAsync().main("https://www.fukuya-k.co.jp/shutoken/land/tokyo/shinjuku-ku/search")


fukuyaTochiStart = fukuya_tochi_start


@fukuya_bp.route(API_KEY_FUKUYA_TOCHI_DETAIL, methods=["POST", "GET"])
def fukuya_tochi_detail():
    return _handle_detail(ParseFukuyaTochiDetailFuncAsync)


fukuyaTochiDetail = fukuya_tochi_detail
