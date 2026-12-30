# -*- coding: utf-8 -*-
"""Flask routes for Polus (polus)."""
import json

from flask import Blueprint, request
from package.api.api import (
    API_KEY_POLUS_KODATE_DETAIL,
    API_KEY_POLUS_KODATE_START,
    API_KEY_POLUS_MANSION_DETAIL,
    API_KEY_POLUS_MANSION_START,
    API_KEY_POLUS_TOCHI_DETAIL,
    API_KEY_POLUS_TOCHI_START,
)
from package.api.polus import (
    ParsePolusKodateDetailFuncAsync,
    ParsePolusKodateStartAsync,
    ParsePolusMansionDetailFuncAsync,
    ParsePolusMansionStartAsync,
    ParsePolusTochiDetailFuncAsync,
    ParsePolusTochiStartAsync,
)

polus_bp = Blueprint("polus", __name__)


def _handle_detail(parser_async_cls):
    request_json = request.get_json()
    if isinstance(request_json, str):
        request_json = json.loads(request_json)
    url = request_json["url"]
    parser_async_cls().main(url)
    return "finish", 200


@polus_bp.route(API_KEY_POLUS_MANSION_START, methods=["POST", "GET"])
def polus_mansion_start():
    return ParsePolusMansionStartAsync().main("https://www.chuko.polusnet.com/mansion/area/tokyo/")


polusMansionStart = polus_mansion_start


@polus_bp.route(API_KEY_POLUS_MANSION_DETAIL, methods=["POST", "GET"])
def polus_mansion_detail():
    return _handle_detail(ParsePolusMansionDetailFuncAsync)


polusMansionDetail = polus_mansion_detail


@polus_bp.route(API_KEY_POLUS_KODATE_START, methods=["POST", "GET"])
def polus_kodate_start():
    return ParsePolusKodateStartAsync().main("https://www.chuko.polusnet.com/house/area/tokyo/")


polusKodateStart = polus_kodate_start


@polus_bp.route(API_KEY_POLUS_KODATE_DETAIL, methods=["POST", "GET"])
def polus_kodate_detail():
    return _handle_detail(ParsePolusKodateDetailFuncAsync)


polusKodateDetail = polus_kodate_detail


@polus_bp.route(API_KEY_POLUS_TOCHI_START, methods=["POST", "GET"])
def polus_tochi_start():
    return ParsePolusTochiStartAsync().main("https://www.chuko.polusnet.com/land/area/tokyo/")


polusTochiStart = polus_tochi_start


@polus_bp.route(API_KEY_POLUS_TOCHI_DETAIL, methods=["POST", "GET"])
def polus_tochi_detail():
    return _handle_detail(ParsePolusTochiDetailFuncAsync)


polusTochiDetail = polus_tochi_detail
