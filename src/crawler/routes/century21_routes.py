# -*- coding: utf-8 -*-
"""Flask routes for Century 21 (century21) — nationwide 47-pref 2-stage crawl."""
import json

from flask import Blueprint, request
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
)
from package.api.century21 import (
    ParseCentury21KodateDetailFuncAsync,
    ParseCentury21KodateListAsync,
    ParseCentury21KodateStartAsync,
    ParseCentury21MansionDetailFuncAsync,
    ParseCentury21MansionListAsync,
    ParseCentury21MansionStartAsync,
    ParseCentury21TochiDetailFuncAsync,
    ParseCentury21TochiListAsync,
    ParseCentury21TochiStartAsync,
)

century21_bp = Blueprint("century21", __name__)


def _handle_url_payload(parser_async_cls):
    request_json = request.get_json()
    if isinstance(request_json, str):
        request_json = json.loads(request_json)
    url = request_json["url"]
    parser_async_cls().main(url)
    return "finish", 200


@century21_bp.route(API_KEY_CENTURY21_MANSION_START, methods=["POST", "GET"])
def century21_mansion_start():
    return ParseCentury21MansionStartAsync().main("https://www.century21.jp/mansion/hokkaido")


century21MansionStart = century21_mansion_start


@century21_bp.route(API_KEY_CENTURY21_MANSION_LIST, methods=["POST", "GET"])
def century21_mansion_list():
    return _handle_url_payload(ParseCentury21MansionListAsync)


@century21_bp.route(API_KEY_CENTURY21_MANSION_DETAIL, methods=["POST", "GET"])
def century21_mansion_detail():
    return _handle_url_payload(ParseCentury21MansionDetailFuncAsync)


century21MansionDetail = century21_mansion_detail


@century21_bp.route(API_KEY_CENTURY21_KODATE_START, methods=["POST", "GET"])
def century21_kodate_start():
    return ParseCentury21KodateStartAsync().main("https://www.century21.jp/usedkodate/hokkaido")


century21KodateStart = century21_kodate_start


@century21_bp.route(API_KEY_CENTURY21_KODATE_LIST, methods=["POST", "GET"])
def century21_kodate_list():
    return _handle_url_payload(ParseCentury21KodateListAsync)


@century21_bp.route(API_KEY_CENTURY21_KODATE_DETAIL, methods=["POST", "GET"])
def century21_kodate_detail():
    return _handle_url_payload(ParseCentury21KodateDetailFuncAsync)


century21KodateDetail = century21_kodate_detail


@century21_bp.route(API_KEY_CENTURY21_TOCHI_START, methods=["POST", "GET"])
def century21_tochi_start():
    return ParseCentury21TochiStartAsync().main("https://www.century21.jp/tochi/hokkaido")


century21TochiStart = century21_tochi_start


@century21_bp.route(API_KEY_CENTURY21_TOCHI_LIST, methods=["POST", "GET"])
def century21_tochi_list():
    return _handle_url_payload(ParseCentury21TochiListAsync)


@century21_bp.route(API_KEY_CENTURY21_TOCHI_DETAIL, methods=["POST", "GET"])
def century21_tochi_detail():
    return _handle_url_payload(ParseCentury21TochiDetailFuncAsync)


century21TochiDetail = century21_tochi_detail
