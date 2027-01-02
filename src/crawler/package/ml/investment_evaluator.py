import logging
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

from django.db import models
from django.utils import timezone
from package.models.evaluation import LandPricePotential

logger = logging.getLogger(__name__)

# --- 投資シミュレーション前提パラメータ ---
DEFAULT_DOWN_PAYMENT_RATIO = 0.10  # 自己資金比率 (10%)
DEFAULT_LOAN_INTEREST_RATE = 0.025  # 融資金利 (2.5%)
DEFAULT_OPEX_RATIO = 0.20           # 運営経費率 (20%)
SEKISAN_ROSENKA_FACTOR = 0.80       # 公示地価→相続税路線価水準の換算係数 (Issue #2291)

# --- 構造別 法定耐用年数と再調達単価（平米単価：万円） ---
STRUCTURE_PARAMS = {
    "RC": {"lifespan": 47, "unit_price": 20.0},
    "SRC": {"lifespan": 47, "unit_price": 20.0},
    "S": {"lifespan": 34, "unit_price": 15.0},   # 鉄骨造
    "W": {"lifespan": 22, "unit_price": 12.0},   # 木造
}

def detect_structure_type(kouzou_str):
    """
    構造テキストから簡易的に構造カテゴリ(RC, SRC, S, W)を判定する。
    """
    if not kouzou_str:
        return "W"  # デフォルトは木造
    
    kouzou_str = kouzou_str.upper()
    if "SRC" in kouzou_str or "鉄骨鉄筋" in kouzou_str:
        return "SRC"
    elif "RC" in kouzou_str or "鉄筋コン" in kouzou_str:
        return "RC"
    elif "鉄骨" in kouzou_str or "軽量鉄骨" in kouzou_str or "鋼造" in kouzou_str or "S造" in kouzou_str:
        return "S"
    elif "木" in kouzou_str or "W" in kouzou_str:
        return "W"
    
    return "W"  # 判別できない場合は保守的に木造

def _parse_era_year(chikunen_str: str, current_year: int):
    eras = [
        ("平成", 1988, r'平成(\d+|元)年'),
        ("昭和", 1925, r'昭和(\d+)年'),
        ("令和", 2018, r'令和(\d+|元)年'),
    ]
    for era_name, base_year, pattern in eras:
        if era_name in chikunen_str:
            m = re.search(pattern, chikunen_str)
            if m:
                val = m.group(1)
                offset = 1 if val == "元" else int(val)
                return max(0, current_year - (base_year + offset))
    return None

def parse_chikunen(chikunengetsu_date_or_str, *, default: int | None = 20):
    """
    築年数を算出する。
    日付型または文字列から経過年数を計算。
    default=None を指定すると欠損・パース不能時に 20 へ補完せず None を返す (Issue #2788)。
    """
    if not chikunengetsu_date_or_str:
        return default
        
    current_year = timezone.now().year
    
    # Date型の場合
    if hasattr(chikunengetsu_date_or_str, "year"):
        return max(0, current_year - chikunengetsu_date_or_str.year)
        
    # 文字列型の場合
    chikunen_str = str(chikunengetsu_date_or_str)
    years = re.findall(r'\d{4}', chikunen_str)
    if years:
        return max(0, current_year - int(years[0]))
    
    era_result = _parse_era_year(chikunen_str, current_year)
    if era_result is not None:
        return era_result

    # 築年数の直接数値表記 (例: "築25年")
    m = re.search(r'築(\d+)年', chikunen_str)
    if m:
        return int(m.group(1))

    return default


def _resolve_conservative_age(
    chikunengetsu_date_or_str,
    struct_type: str,
    *,
    tatemono_menseki: float | None = None,
) -> int:
    """欠損・パース不能時に楽観的な築20年補完を避け、土地は0・建物は構造別保守値(W:38 / 他:30)を返す。"""
    if tatemono_menseki is not None and tatemono_menseki <= 0.0:
        return 0
    parsed = parse_chikunen(chikunengetsu_date_or_str, default=None)
    if parsed is not None:
        return int(parsed)
    return 38 if struct_type == "W" else 30


def calculate_loan_term(structure_type, age):
    """
    融資期間を計算する。
    基本は残存耐用年数（耐用年数 - 築年数）だが、築古木造への過剰な 20 年固定底上げを防ぎ
    現実的な融資期間へ保守化する (Issue #2791)。
    """
    lifespan = STRUCTURE_PARAMS.get(structure_type, STRUCTURE_PARAMS["W"])["lifespan"]
    remaining = lifespan - age
    if structure_type == "W" and age >= 35:
        return 10
    if structure_type == "W" and age >= 25:
        return 15
    return max(20, min(35, int(remaining)))

@lru_cache(maxsize=4096)
def get_average_land_price(prefecture, city):
    """
    LandPricePotential マスタから該当市区町村の平均公示地価を取得する。
    見つからない場合は都道府県内の平均やデフォルト値を使用。
    """
    if not prefecture or not city:
        return 30000  # 保守的デフォルト 3万円/㎡（過疎地の積算水増し防止、Issue #2791）

    try:
        prices = LandPricePotential.objects.filter(
            prefecture__icontains=prefecture,
            city__icontains=city
        )
        if prices.exists():
            res_price = prices.filter(land_use='residential').first()
            if res_price:
                return res_price.average_land_price
            return prices.first().average_land_price

        prices_pref = LandPricePotential.objects.filter(prefecture__icontains=prefecture)
        if prices_pref.exists():
            avg = prices_pref.aggregate(models.Avg('average_land_price'))['average_land_price__avg']
            if avg:
                return int(avg)
    except Exception:  # noqa: BLE001
        try:
            from package.ml.features.reference_data import blend_land_prices

            avg_lp, _, _, _ = blend_land_prices(prefecture, city, 200.0)
            if avg_lp and avg_lp > 0:
                return int(avg_lp)
        except Exception:  # noqa: BLE001
            pass

    return 30000  # 保守的デフォルト 3万円/㎡（過疎地の積算水増し防止、Issue #2791）

def _resolve_spatial_land_price_for_sekisan(property_obj, prefecture: str, city: str, muni_land_price: int) -> int:
    try:
        from package.ml.features.parsers import extract_group_labels
        from package.ml.features.reference_data import (
            query_micro_land_price_features,
            resolve_zone_limits,
        )
        from package.utils.gsi_geocoder import lookup_cached_coordinates

        max_youseki, _, _, _, zone_name = resolve_zone_limits(property_obj)
        # 前面道路幅員による建築基準法上の実効容積率制限を反映 (Issue #2291)
        road_w_raw = getattr(property_obj, "roadWidth", None)
        if road_w_raw is not None:
            try:
                road_w = float(road_w_raw)
                if 0.0 < road_w < 12.0:
                    is_residential_zone = "住居" in str(zone_name or "")
                    road_cap = road_w * (40.0 if is_residential_zone else 60.0)
                    max_youseki = min(max_youseki, road_cap)
            except (ValueError, TypeError):
                pass
        _, chome_group = extract_group_labels(property_obj, prefecture, city)
        station = str(getattr(property_obj, "station1", "") or "")
        coords = lookup_cached_coordinates(str(getattr(property_obj, "address", "") or chome_group or ""))
        lat_v, lon_v = coords if coords is not None else (None, None)
        micro_lp, _ = query_micro_land_price_features(
            prefecture, city, chome_group, max_youseki, int(muni_land_price),
            station_name=station, latitude=lat_v, longitude=lon_v,
        )
        return int(micro_lp)
    except Exception:  # noqa: BLE001
        return int(muni_land_price)


def _resolve_sekisan_legal_multiplier(property_obj, land_price_per_m2: float = 100000.0) -> float:
    from package.ml.features.legal_furuya import resolve_effective_land_price_multiplier

    text = _extract_combined_text(property_obj)
    mult = 1.0
    if "底地" in text or "貸地" in text:
        mult *= 0.20
    elif any(k in text for k in ("定期借地", "定借", "借地権", "普通賃借", "地上権")):
        mult *= 0.65
    if "再建築不可" in text:
        mult *= 0.48
    _, _, eff_land_mult = resolve_effective_land_price_multiplier(
        property_obj=property_obj,
        property_type="tochi",
        combined_text=text,
        nearby_standard_price=float(land_price_per_m2),
    )
    return mult * eff_land_mult


def calculate_used_depreciation_years(structure_type: str, age: int) -> int:
    """
    国税庁の中古資産簡便法に基づき建物の償却年数を算出する (Issue #2490)。
    - 新築(age == 0): 法定耐用年数
    - 法定耐用年数の全部を経過: 法定耐用年数 × 20%（1年未満切捨て、最小2年）
    - 法定耐用年数の一部を経過: (法定耐用年数 - 経過年数) + 経過年数 × 20%（1年未満切捨て、最小2年）
    """
    lifespan = int(STRUCTURE_PARAMS.get(structure_type, STRUCTURE_PARAMS["W"])["lifespan"])
    age_clamped = max(0, int(age))
    if age_clamped == 0:
        return lifespan
    if age_clamped >= lifespan:
        return max(2, int(lifespan * 0.2))
    return max(2, int((lifespan - age_clamped) + age_clamped * 0.2))


@dataclass(frozen=True, slots=True)
class SekisanBreakdown:
    """積算価格の土地・建物内訳および建物比率・耐用年数メタデータ (Issue #2490)"""

    land_value_man: float
    building_value_man: float
    sekisan_price_man: float
    building_ratio: float
    struct_type: str
    age: int
    lifespan: int


def calculate_sekisan_breakdown(property_obj, prefecture, city) -> SekisanBreakdown:
    """
    物件の積算価格（土地評価額・建物評価額の内訳）を算出する (Issue #2490)。
    """
    tochi_menseki = float(getattr(property_obj, "tochiMenseki", 0.0) or getattr(property_obj, "landArea", 0.0) or 0.0)
    tatemono_menseki = float(
        getattr(property_obj, "tatemonoMenseki", 0.0)
        or getattr(property_obj, "senyuMenseki", 0.0)
        or getattr(property_obj, "buildingArea", 0.0)
        or 0.0
    )
    kouzou_str = getattr(property_obj, "kouzou", "")
    chikunen_str = getattr(property_obj, "chikunengetsuStr", "")
    chikunen_date = getattr(property_obj, "chikunengetsu", None)

    struct_type = detect_structure_type(kouzou_str)

    # 1. 土地評価額
    # 区分所有（専有面積に対して敷地全体面積が登録されている場合）の敷地権割合ガード
    if struct_type in ["RC", "SRC"] and tochi_menseki > tatemono_menseki * 3.0:
        tochi_effective = tatemono_menseki * 0.20
    else:
        tochi_effective = tochi_menseki

    scale_discount = 1.0
    if tochi_effective > 1000.0:
        scale_discount = max(0.05, float((1000.0 / tochi_effective) ** 0.35))

    muni_land_price = get_average_land_price(prefecture, city)
    land_price_per_m2 = _resolve_spatial_land_price_for_sekisan(property_obj, prefecture, city, muni_land_price)
    legal_mult = _resolve_sekisan_legal_multiplier(property_obj, land_price_per_m2=float(land_price_per_m2))
    # 銀行担保評価の標準である相続税路線価水準（公示地価 × 0.80）で土地積算を算出 (Issue #2291)
    land_value = tochi_effective * land_price_per_m2 * SEKISAN_ROSENKA_FACTOR / 10000.0 * scale_discount * legal_mult

    # 2. 建物評価額
    age = _resolve_conservative_age(
        chikunen_date if chikunen_date else chikunen_str,
        struct_type,
        tatemono_menseki=tatemono_menseki,
    )

    struct_info = STRUCTURE_PARAMS.get(struct_type, STRUCTURE_PARAMS["W"])
    lifespan = int(struct_info["lifespan"])
    unit_price = float(struct_info["unit_price"])  # 万円/㎡

    # 残存耐用年数比率の計算
    remaining = max(0, lifespan - age)
    remaining_ratio = float(remaining) / float(lifespan) if lifespan > 0 else 0.0

    # 建物再調達価格 × 面積 × 残存耐用年数比率
    building_value = tatemono_menseki * unit_price * remaining_ratio

    sekisan_price = land_value + building_value
    building_ratio = (building_value / sekisan_price) if sekisan_price > 0.0 else 0.0
    logger.debug(
        "Sekisan Price Calc: Land=%.1f万 (Area=%s㎡, Price/㎡=%s), Building=%.1f万 (Area=%s㎡, Age=%s, Type=%s), Total=%.1f万",
        land_value,
        tochi_menseki,
        land_price_per_m2,
        building_value,
        tatemono_menseki,
        age,
        struct_type,
        sekisan_price,
    )

    return SekisanBreakdown(
        land_value_man=round(land_value, 2),
        building_value_man=round(building_value, 2),
        sekisan_price_man=round(sekisan_price, 2),
        building_ratio=round(building_ratio, 4),
        struct_type=struct_type,
        age=int(age),
        lifespan=lifespan,
    )


def calculate_sekisan_price(property_obj, prefecture, city):
    """
    物件の積算価格を算出する。
    積算価格 ＝ 土地評価額 ＋ 建物評価額
    """
    return int(calculate_sekisan_breakdown(property_obj, prefecture, city).sekisan_price_man)

def calculate_pmt(principal, annual_rate, years):
    """
    元利均等返済額（年間）を算出する。
    """
    if principal <= 0 or years <= 0:
        return 0
    if annual_rate <= 0:
        return principal / years
        
    r = annual_rate / 12.0
    n = years * 12
    pmt_monthly = principal * (r * math.pow(1 + r, n)) / (math.pow(1 + r, n) - 1)
    return pmt_monthly * 12

def _extract_pref_and_city(address: str):
    prefecture = ""
    city = ""
    pref_match = re.match(r'^(東京都|京都府|大阪府|北海道|[^県]+県)', address)
    if pref_match:
        prefecture = pref_match.group(1)
        city_part = address[len(prefecture):]
        city_match = re.match(r'^([^市町村]+[市区町村])', city_part)
        if city_match:
            city = city_match.group(1)
    return prefecture, city

def _extract_combined_text(property_obj):
    from package.ml.features.legal_furuya import extract_combined_text_for_prop

    return extract_combined_text_for_prop(property_obj)

def _calculate_annual_rent_and_noi(property_obj, price_man, sekisan_price, combined_str_lower):
    annual_rent = float(getattr(property_obj, "annualRent", 0) or 0)
    if annual_rent <= 0:
        yield_pct = float(getattr(property_obj, "grossYield", 0) or 0)
        if yield_pct > 0:
            annual_rent = price_man * (yield_pct / 100.0)
            
    if annual_rent <= 0:
        annual_rent = price_man * 0.08
        
    annual_rent_man = annual_rent / 10000.0 if annual_rent > 100000 else annual_rent
    noi = annual_rent_man * (1.0 - DEFAULT_OPEX_RATIO)

    chidai_val = getattr(property_obj, "chidai", None)
    is_leasehold = any(x in combined_str_lower for x in ["借地", "賃借", "定期借地", "定借"])
    land_rent_annual_man = 0.0
    if chidai_val and float(chidai_val) > 0:
        land_rent_annual_man = (float(chidai_val) * 12.0) / 10000.0
        noi = max(0.0, noi - land_rent_annual_man)
    elif is_leasehold:
        base_price = sekisan_price if sekisan_price > 0 else price_man
        land_rent_annual_man = base_price * 0.010
        noi = max(0.0, noi - land_rent_annual_man)

    return noi, chidai_val, is_leasehold, land_rent_annual_man

def _calculate_monthly_cashflow_and_repayment(property_obj, price_man, noi, combined_str):
    is_saikenchiku_fuka = "再建築不可" in combined_str
    if is_saikenchiku_fuka:
        down_payment = price_man
        loan_principal = 0.0
    else:
        down_payment = price_man * DEFAULT_DOWN_PAYMENT_RATIO
        loan_principal = price_man - down_payment
    
    kouzou_str = getattr(property_obj, "kouzou", "")
    struct_type = detect_structure_type(kouzou_str)
    age = _resolve_conservative_age(
        getattr(property_obj, "chikunengetsu", None) or getattr(property_obj, "chikunengetsuStr", ""),
        struct_type,
    )
    
    loan_term = calculate_loan_term(struct_type, age)
    annual_repayment = calculate_pmt(loan_principal, DEFAULT_LOAN_INTEREST_RATE, loan_term)
    cf = noi - annual_repayment
    dscr = round(float(noi / annual_repayment), 3) if annual_repayment > 0 else 9.99
    coc = (cf / down_payment * 100.0) if down_payment > 0 else 0.0
    return down_payment, annual_repayment, cf, dscr, coc

def _limit_decimal(val, max_val=9999.99, min_val=-9999.99):
    try:
        return Decimal(max(min_val, min(max_val, float(val))))
    except (TypeError, ValueError, ArithmeticError):
        return Decimal("0.0")

def _calculate_investment_scores(cf, price_man, down_payment, sekisan_ratio, dscr, evaluation_record):
    coc = (cf / down_payment * 100.0) if down_payment > 0 else 0.0
    coc_score = min(100.0, max(0.0, coc / 12.0 * 100.0))
    cf_yield = (cf / price_man * 100.0) if price_man > 0 else 0.0
    cf_yield_score = min(100.0, max(0.0, cf_yield / 2.0 * 100.0))
    cashflow_score = (coc_score + cf_yield_score) / 2.0

    sekisan_score = 0.0 if sekisan_ratio > 500.0 else min(100.0, max(0.0, (sekisan_ratio - 50.0) / 50.0 * 100.0))
    dscr_score_val = min(100.0, max(0.0, (dscr - 1.0) / 0.3 * 100.0))
    finance_score = (sekisan_score * 0.7) + (dscr_score_val * 0.3)

    predicted_price = float(evaluation_record.second_stage_predicted_price or evaluation_record.first_stage_predicted_price or 0.0)
    if predicted_price > 0 and price_man > 0:
        asset_ratio = predicted_price / price_man
        asset_score = min(100.0, max(0.0, (asset_ratio - 0.8) / 0.4 * 100.0))
    else:
        asset_score = 50.0

    total_investment_score = (asset_score * 0.4) + (cashflow_score * 0.4) + (finance_score * 0.2)
    return cashflow_score, finance_score, total_investment_score

def evaluate_investment_property(property_obj, evaluation_record):
    """
    投資用物件の収支・融資評価を行い、PropertyEvaluation レコードを更新する。
    """
    price_man = float(property_obj.price) / 10000.0 if property_obj.price else 0.0
    if price_man <= 0.0:
        logger.warning(f"Skipping investment evaluation: price is 0 or invalid for {property_obj.pageUrl}")
        return evaluation_record

    if price_man < 10.0:
        logger.warning(f"Skipping investment evaluation: price is abnormally low ({price_man:.1f} million yen) for {property_obj.pageUrl}")
        return evaluation_record

    # 1. 住所から市区町村を取得
    address = getattr(property_obj, "address", "")
    prefecture, city = _extract_pref_and_city(address)

    # 2. 積算価格の算出
    sekisan_price = calculate_sekisan_price(property_obj, prefecture, city)
    sekisan_ratio = (sekisan_price / price_man * 100.0) if price_man > 0 else 0.0

    # 3. 賃料の取得と収支計算
    combined_str = _extract_combined_text(property_obj)
    combined_str_lower = combined_str.lower()
    noi, chidai_val, is_leasehold, land_rent_annual_man = _calculate_annual_rent_and_noi(
        property_obj, price_man, sekisan_price, combined_str_lower
    )

    # 4. ローン返済シミュレーション (再建築不可の場合は融資不可のため頭金100%)
    down_payment, annual_repayment, cf, dscr, coc = _calculate_monthly_cashflow_and_repayment(
        property_obj, price_man, noi, combined_str
    )

    # 5. スコア化ロジック
    cashflow_score, finance_score, total_investment_score = _calculate_investment_scores(
        cf, price_man, down_payment, sekisan_ratio, dscr, evaluation_record
    )

    # --- PropertyEvaluationレコードの更新 ---
    evaluation_record.estimated_sekisan_price = sekisan_price
    evaluation_record.net_operating_income = int(noi)
    evaluation_record.debt_service = int(annual_repayment)
    evaluation_record.cash_flow = int(cf)
    evaluation_record.dscr = _limit_decimal(dscr)
    evaluation_record.coc_return = _limit_decimal(coc)
    evaluation_record.sekisan_ratio = _limit_decimal(sekisan_ratio)
    evaluation_record.cashflow_score = float(f"{cashflow_score:.2f}")
    evaluation_record.finance_score = float(f"{finance_score:.2f}")
    evaluation_record.total_investment_score = float(f"{total_investment_score:.2f}")
    
    # 借地地代・負債現在価値の保存
    if chidai_val and float(chidai_val) > 0:
        evaluation_record.monthly_land_rent = int(chidai_val)
        evaluation_record.land_rent_liability = Decimal(int(land_rent_annual_man / 0.05))
    elif is_leasehold and land_rent_annual_man > 0:
        evaluation_record.monthly_land_rent = int((land_rent_annual_man * 10000.0) / 12.0)
        evaluation_record.land_rent_liability = Decimal(int(land_rent_annual_man / 0.05))
    
    evaluation_record.investment_score = float(f"{total_investment_score:.2f}")
    
    logger.debug(f"Investment Eval Result for {getattr(property_obj, 'pageUrl', '')}: Price={price_man:.1f}万, Sekisan={sekisan_price}万 ({sekisan_ratio:.1f}%), NOI={noi:.1f}万, Repayment={annual_repayment:.1f}万, CF={cf:.1f}万, DSCR={dscr:.2f}, CoC={coc:.2f}%, TotalScore={total_investment_score:.1f}")
    
    return evaluation_record
