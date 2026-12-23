from flask import Blueprint, request
import json
from package.api.api import API_KEY_MIZUHO_MANSION_START, API_KEY_MIZUHO_MANSION_DETAIL, API_KEY_MIZUHO_KODATE_START, API_KEY_MIZUHO_KODATE_DETAIL, API_KEY_MIZUHO_TOCHI_START, API_KEY_MIZUHO_TOCHI_DETAIL, API_KEY_MIZUHO_INVESTMENT_START, API_KEY_MIZUHO_INVESTMENT_DETAIL
from package.api.mizuho import ParseMizuhoMansionStartAsync, ParseMizuhoMansionDetailFuncAsync, ParseMizuhoKodateStartAsync, ParseMizuhoKodateDetailFuncAsync, ParseMizuhoTochiStartAsync, ParseMizuhoTochiDetailFuncAsync, ParseMizuhoInvestmentStartAsync, ParseMizuhoInvestmentDetailFuncAsync
mizuho_bp = Blueprint('mizuho', __name__)

def get_start_url(property_type='Mansion'):
    """みずほ不動産販売の指定種別における東京都全域スタートURLを取得する。"""
    p = property_type.lower()
    if p in ('tochi', 'land'):
        type_slug = 'Tochi'
    elif p in ('kodate', 'house'):
        type_slug = 'Kodate'
    elif p in ('investment', 'invest_apartment', 'invest_kodate'):
        return 'https://www.mizuho-re.co.jp/investors/search/area/all_apartment-building-dormitory-factory-mansion-office-others/part_mansion-office-others/area_11-12-13-14-15-16-17-18-19-1a-1b-21-22-23-24-25-26-27-28-29-2a-2b-2c-31/list/'
    else:
        type_slug = 'Mansion'
    return f'https://www.mizuho-re.co.jp/buyers/search/area/type_{type_slug}/pref_13/'

@mizuho_bp.route(API_KEY_MIZUHO_MANSION_START, methods=['POST', 'GET'])
def mizuho_mansion_start():
    """みずほマンション一覧クローリング開始エンドポイント。"""
    return ParseMizuhoMansionStartAsync().main(get_start_url('Mansion'))

mizuhoMansionStart = mizuho_mansion_start

@mizuho_bp.route(API_KEY_MIZUHO_MANSION_DETAIL, methods=['POST', 'GET'])
def mizuho_mansion_detail():
    """みずほマンション詳細クローリングエンドポイント。"""
    req_data = request.get_json()
    request_json = json.loads(req_data) if isinstance(req_data, str) else req_data
    url = request_json['url']
    ParseMizuhoMansionDetailFuncAsync().main(url)
    return ('finish', 200)

mizuhoMansionDetail = mizuho_mansion_detail

@mizuho_bp.route(API_KEY_MIZUHO_KODATE_START, methods=['POST', 'GET'])
def mizuho_kodate_start():
    """みずほ戸建て一覧クローリング開始エンドポイント。"""
    return ParseMizuhoKodateStartAsync().main(get_start_url('Kodate'))

mizuhoKodateStart = mizuho_kodate_start

@mizuho_bp.route(API_KEY_MIZUHO_KODATE_DETAIL, methods=['POST', 'GET'])
def mizuho_kodate_detail():
    """みずほ戸建て詳細クローリングエンドポイント。"""
    req_data = request.get_json()
    request_json = json.loads(req_data) if isinstance(req_data, str) else req_data
    url = request_json['url']
    ParseMizuhoKodateDetailFuncAsync().main(url)
    return ('finish', 200)

mizuhoKodateDetail = mizuho_kodate_detail

@mizuho_bp.route(API_KEY_MIZUHO_TOCHI_START, methods=['POST', 'GET'])
def mizuho_tochi_start():
    """みずほ土地一覧クローリング開始エンドポイント。"""
    return ParseMizuhoTochiStartAsync().main(get_start_url('Tochi'))

mizuhoTochiStart = mizuho_tochi_start

@mizuho_bp.route(API_KEY_MIZUHO_TOCHI_DETAIL, methods=['POST', 'GET'])
def mizuho_tochi_detail():
    """みずほ土地詳細クローリングエンドポイント。"""
    req_data = request.get_json()
    request_json = json.loads(req_data) if isinstance(req_data, str) else req_data
    url = request_json['url']
    ParseMizuhoTochiDetailFuncAsync().main(url)
    return ('finish', 200)

mizuhoTochiDetail = mizuho_tochi_detail

@mizuho_bp.route(API_KEY_MIZUHO_INVESTMENT_START, methods=['POST', 'GET'])
def mizuho_investment_start():
    """みずほ投資用物件一覧クローリング開始エンドポイント。"""
    return ParseMizuhoInvestmentStartAsync().main(get_start_url('Investment'))

mizuhoInvestmentStart = mizuho_investment_start

@mizuho_bp.route(API_KEY_MIZUHO_INVESTMENT_DETAIL, methods=['POST', 'GET'])
def mizuho_investment_detail():
    """みずほ投資用物件詳細クローリングエンドポイント。"""
    req_data = request.get_json()
    request_json = json.loads(req_data) if isinstance(req_data, str) else req_data
    url = request_json['url']
    ParseMizuhoInvestmentDetailFuncAsync().main(url)
    return ('finish', 200)

mizuhoInvestmentDetail = mizuho_investment_detail
