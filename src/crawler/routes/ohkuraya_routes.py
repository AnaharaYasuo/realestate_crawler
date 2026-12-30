# -*- coding: utf-8 -*-
"""Flask routes for Okuraya Jutaku (ohkuraya)."""
import json

from flask import Blueprint, request
from package.api.api import (
    API_KEY_OHKURAYA_MANSION_DETAIL,
    API_KEY_OHKURAYA_MANSION_START,
)
from package.api.ohkuraya import (
    ParseOhkurayaMansionDetailFuncAsync,
    ParseOhkurayaMansionStartAsync,
)

ohkuraya_bp = Blueprint("ohkuraya", __name__)


def _handle_detail(parser_async_cls):
    request_json = request.get_json()
    if isinstance(request_json, str):
        request_json = json.loads(request_json)
    url = request_json["url"]
    parser_async_cls().main(url)
    return "finish", 200


@ohkuraya_bp.route(API_KEY_OHKURAYA_MANSION_START, methods=["POST", "GET"])
def ohkuraya_mansion_start():
    return ParseOhkurayaMansionStartAsync().main("https://www.ohkuraya.co.jp/search")


ohkurayaMansionStart = ohkuraya_mansion_start


@ohkuraya_bp.route(API_KEY_OHKURAYA_MANSION_DETAIL, methods=["POST", "GET"])
def ohkuraya_mansion_detail():
    return _handle_detail(ParseOhkurayaMansionDetailFuncAsync)


ohkurayaMansionDetail = ohkuraya_mansion_detail
