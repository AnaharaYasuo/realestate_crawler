import json

from flask import Blueprint, request
from package.api.api import (
    API_KEY_HOMES_INVEST_APARTMENT_DETAIL,
    API_KEY_HOMES_INVEST_APARTMENT_START,
    API_KEY_HOMES_KODATE_DETAIL,
    API_KEY_HOMES_KODATE_START,
    API_KEY_HOMES_MANSION_DETAIL,
    API_KEY_HOMES_MANSION_START,
    API_KEY_HOMES_TOCHI_DETAIL,
    API_KEY_HOMES_TOCHI_START,
)
from package.api.homes import (
    ParseHomesInvestApartmentDetailFuncAsync,
    ParseHomesInvestApartmentStartAsync,
    ParseHomesKodateDetailFuncAsync,
    ParseHomesKodateStartAsync,
    ParseHomesMansionDetailFuncAsync,
    ParseHomesMansionStartAsync,
    ParseHomesTochiDetailFuncAsync,
    ParseHomesTochiStartAsync,
)

homes_bp = Blueprint('homes', __name__)

@homes_bp.route(API_KEY_HOMES_MANSION_START, methods=['POST', 'GET'])
def homes_mansion_start():
    return ParseHomesMansionStartAsync().main("https://toushi.homes.co.jp/bukkensearch/?tbg[]=1")

homesMansionStart = homes_mansion_start

@homes_bp.route(API_KEY_HOMES_MANSION_DETAIL, methods=['POST', 'GET'])
def homes_mansion_detail():
    request_json = json.loads(request.get_json())
    url = request_json['url']
    ParseHomesMansionDetailFuncAsync().main(url)
    return "finish", 200

homesMansionDetail = homes_mansion_detail

@homes_bp.route(API_KEY_HOMES_KODATE_START, methods=['POST', 'GET'])
def homes_kodate_start():
    return ParseHomesKodateStartAsync().main("https://toushi.homes.co.jp/bukkensearch/?tbg[]=8")

homesKodateStart = homes_kodate_start

@homes_bp.route(API_KEY_HOMES_KODATE_DETAIL, methods=['POST', 'GET'])
def homes_kodate_detail():
    request_json = json.loads(request.get_json())
    url = request_json['url']
    ParseHomesKodateDetailFuncAsync().main(url)
    return "finish", 200

homesKodateDetail = homes_kodate_detail

HOMES_INVEST_APARTMENT_PREF_URLS = (
    "https://toushi.homes.co.jp/bukkensearch/addr11=13&tbg[]=2/",  # Tokyo
    "https://toushi.homes.co.jp/bukkensearch/addr11=14&tbg[]=2/",  # Kanagawa
    "https://toushi.homes.co.jp/bukkensearch/addr11=11&tbg[]=2/",  # Saitama
    "https://toushi.homes.co.jp/bukkensearch/addr11=12&tbg[]=2/",  # Chiba
    "https://toushi.homes.co.jp/bukkensearch/addr11=23&tbg[]=2/",  # Aichi
)


@homes_bp.route(API_KEY_HOMES_INVEST_APARTMENT_START, methods=['POST', 'GET'])
def homes_invest_apartment_start():
    # Support recursive pagination POSTs carrying an explicit next-page URL
    handled_explicit_url = False
    try:
        raw_payload = request.get_json(silent=True)
        if raw_payload:
            payload = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
            if isinstance(payload, dict) and payload.get("url"):
                target_url = str(payload["url"]).strip()
                # URL domain verification to avoid SSRF / arbitrary target execution
                if target_url.startswith("https://toushi.homes.co.jp/bukkensearch/"):
                    ParseHomesInvestApartmentStartAsync().main(target_url)
                    handled_explicit_url = True
    except RuntimeError:
        # Outside Flask request context (CLI execution via main.py)
        pass

    if not handled_explicit_url:
        ParseHomesInvestApartmentStartAsync().main("https://toushi.homes.co.jp/bukkensearch/addr11=13&tbg[]=2/")
        ParseHomesInvestApartmentStartAsync().main("https://toushi.homes.co.jp/bukkensearch/addr11=14&tbg[]=2/")
        ParseHomesInvestApartmentStartAsync().main("https://toushi.homes.co.jp/bukkensearch/addr11=11&tbg[]=2/")
        ParseHomesInvestApartmentStartAsync().main("https://toushi.homes.co.jp/bukkensearch/addr11=12&tbg[]=2/")
        ParseHomesInvestApartmentStartAsync().main("https://toushi.homes.co.jp/bukkensearch/addr11=23&tbg[]=2/")
    return "finish", 200




homesInvestApartmentStart = homes_invest_apartment_start

@homes_bp.route(API_KEY_HOMES_INVEST_APARTMENT_DETAIL, methods=['POST', 'GET'])
def homes_invest_apartment_detail():
    request_json = json.loads(request.get_json())
    url = request_json['url']
    ParseHomesInvestApartmentDetailFuncAsync().main(url)
    return "finish", 200

homesInvestApartmentDetail = homes_invest_apartment_detail

@homes_bp.route(API_KEY_HOMES_TOCHI_START, methods=['POST', 'GET'])
def homes_tochi_start():
    return ParseHomesTochiStartAsync().main("https://toushi.homes.co.jp/bukkensearch/?tbg[]=5")

homesTochiStart = homes_tochi_start

@homes_bp.route(API_KEY_HOMES_TOCHI_DETAIL, methods=['POST', 'GET'])
def homes_tochi_detail():
    request_json = json.loads(request.get_json())
    url = request_json['url']
    ParseHomesTochiDetailFuncAsync().main(url)
    return "finish", 200

homesTochiDetail = homes_tochi_detail


