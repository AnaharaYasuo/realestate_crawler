# -*- coding: utf-8 -*-
"""Flask routes for Fukuya Real Estate (fukuya) — nationwide 3-stage crawl."""
import json

from flask import Blueprint, request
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
)
from package.api.fukuya import (
    ParseFukuyaKodateAreaAsync,
    ParseFukuyaKodateDetailFuncAsync,
    ParseFukuyaKodateListAsync,
    ParseFukuyaKodateStartAsync,
    ParseFukuyaMansionAreaAsync,
    ParseFukuyaMansionDetailFuncAsync,
    ParseFukuyaMansionListAsync,
    ParseFukuyaMansionStartAsync,
    ParseFukuyaTochiAreaAsync,
    ParseFukuyaTochiDetailFuncAsync,
    ParseFukuyaTochiListAsync,
    ParseFukuyaTochiStartAsync,
)

fukuya_bp = Blueprint("fukuya", __name__)


def _handle_url_payload(parser_async_cls):
    request_json = request.get_json()
    if isinstance(request_json, str):
        request_json = json.loads(request_json)
    url = request_json["url"]
    parser_async_cls().main(url)
    return "finish", 200


@fukuya_bp.route(API_KEY_FUKUYA_MANSION_START, methods=["POST", "GET"])
def fukuya_mansion_start():
    return ParseFukuyaMansionStartAsync().main("https://www.fukuya-k.co.jp/mansion")


fukuyaMansionStart = fukuya_mansion_start


@fukuya_bp.route(API_KEY_FUKUYA_MANSION_AREA, methods=["POST", "GET"])
def fukuya_mansion_area():
    return _handle_url_payload(ParseFukuyaMansionAreaAsync)


@fukuya_bp.route(API_KEY_FUKUYA_MANSION_LIST, methods=["POST", "GET"])
def fukuya_mansion_list():
    return _handle_url_payload(ParseFukuyaMansionListAsync)


@fukuya_bp.route(API_KEY_FUKUYA_MANSION_DETAIL, methods=["POST", "GET"])
def fukuya_mansion_detail():
    return _handle_url_payload(ParseFukuyaMansionDetailFuncAsync)


fukuyaMansionDetail = fukuya_mansion_detail


@fukuya_bp.route(API_KEY_FUKUYA_KODATE_START, methods=["POST", "GET"])
def fukuya_kodate_start():
    return ParseFukuyaKodateStartAsync().main("https://www.fukuya-k.co.jp/ikkodate")


fukuyaKodateStart = fukuya_kodate_start


@fukuya_bp.route(API_KEY_FUKUYA_KODATE_AREA, methods=["POST", "GET"])
def fukuya_kodate_area():
    return _handle_url_payload(ParseFukuyaKodateAreaAsync)


@fukuya_bp.route(API_KEY_FUKUYA_KODATE_LIST, methods=["POST", "GET"])
def fukuya_kodate_list():
    return _handle_url_payload(ParseFukuyaKodateListAsync)


@fukuya_bp.route(API_KEY_FUKUYA_KODATE_DETAIL, methods=["POST", "GET"])
def fukuya_kodate_detail():
    return _handle_url_payload(ParseFukuyaKodateDetailFuncAsync)


fukuyaKodateDetail = fukuya_kodate_detail


@fukuya_bp.route(API_KEY_FUKUYA_TOCHI_START, methods=["POST", "GET"])
def fukuya_tochi_start():
    return ParseFukuyaTochiStartAsync().main("https://www.fukuya-k.co.jp/land")


fukuyaTochiStart = fukuya_tochi_start


@fukuya_bp.route(API_KEY_FUKUYA_TOCHI_AREA, methods=["POST", "GET"])
def fukuya_tochi_area():
    return _handle_url_payload(ParseFukuyaTochiAreaAsync)


@fukuya_bp.route(API_KEY_FUKUYA_TOCHI_LIST, methods=["POST", "GET"])
def fukuya_tochi_list():
    return _handle_url_payload(ParseFukuyaTochiListAsync)


@fukuya_bp.route(API_KEY_FUKUYA_TOCHI_DETAIL, methods=["POST", "GET"])
def fukuya_tochi_detail():
    return _handle_url_payload(ParseFukuyaTochiDetailFuncAsync)


fukuyaTochiDetail = fukuya_tochi_detail
