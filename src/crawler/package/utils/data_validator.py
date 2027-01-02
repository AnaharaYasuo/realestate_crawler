import re
from datetime import UTC, date, datetime
from typing import Any, ClassVar
from urllib.parse import urlparse

# Error messages (Sonar S1192 constant reuse)
ERR_MISSING_SENYU = "必須項目欠損 (専有面積が未抽出)"
ERR_MISSING_FLOOR = "必須項目欠損 (所在階が未抽出)"
ERR_MISSING_TATEMONO = "必須項目欠損 (建物面積が未抽出)"
ERR_MISSING_TOCHI = "必須項目欠損 (土地面積が未抽出)"
ERR_MISSING_NAME = "必須項目欠損 (物件名が未抽出)"
ERR_MISSING_ADDRESS = "必須項目欠損 (住所が未抽出)"
ERR_OFFICE_ADDRESS_CONTAMINATION = "住所異常 (担当店舗・ビル階数住所の誤抽出)"
ERR_MISSING_TRAFFIC = "必須項目欠損 (交通が未抽出)"
ERR_MISSING_TRAFFIC_MINUTES = "必須項目欠損 (交通アクセス所要時間が未抽出)"
ERR_MISSING_KENPEI = "必須項目欠損 (建ぺい率が未抽出)"
ERR_MISSING_YOUSEKI = "必須項目欠損 (容積率が未抽出)"
ERR_MISSING_MADORI = "必須項目欠損 (間取りが未抽出)"
ERR_MISSING_AGE = "必須項目欠損 (築年月が未抽出)"
_BLANKS = ("", "-", "None", "nan")
_OFFICE_ADDRESS_CONTAMINATION_RE = re.compile(
    r"〒\s*\d{3}[-ー－]\d{4}.*(?:ビル|階)|(?:大和ハウス|フコク生命|センター)ビル\d+階"
)


def _blank(val: Any) -> bool:
    return val is None or str(val).strip() in _BLANKS



class PropertyDataValidator:
    """
    物件データの完全性・妥当性を厳格に検査する統一バリデータ (Issue #665)
    
    価格、面積、平米単価、築年数、種別ごとの必須スペックを多角的に検査し、
    クローラーのパーサー不具合や欠損を検知して Auto-Heal (自律修復) へ引き継ぐ。
    """

    @classmethod
    def validate_property(cls, item: Any, property_type: str) -> tuple[bool, list[str]]:
        """
        物件インスタンスを検証し、(is_valid: bool, reasons: list[str]) を返却する。
        is_valid が False の場合は再クローリング対象 (needs_recrawl=True) となる。
        """
        reasons: list[str] = []
        ptype = (property_type or "").lower().replace("-", "_")

        cls._check_common_required(item, ptype, reasons)
        price_val = cls._validate_price(item, ptype, reasons)
        area = cls._extract_and_validate_area(item, ptype, reasons)
        cls._validate_unit_price(item, ptype, price_val, area, reasons)
        cls._validate_age(item, ptype, reasons)
        cls._validate_type_specific_specs(item, ptype, reasons)

        return len(reasons) == 0, reasons

    @classmethod
    def _has_traffic_minutes(cls, item: Any) -> bool:
        """徒歩・バス等の交通所要時間が抽出されているか判定"""
        for attr in (
            "railwayWalkMinute1",
            "busWalkMinute1",
            "walkMinute1",
            "busMinute1",
            "railwayWalkMinute2",
            "busWalkMinute2",
            "walkMinute2",
            "busMinute2",
        ):
            val = getattr(item, attr, None)
            if val is not None:
                try:
                    if int(val) > 0:
                        return True
                except (ValueError, TypeError):
                    pass
        for attr in ("railwayWalkMinute1Str", "busWalkMinute1Str", "walkMinute1Str", "busWalkMinute1Str"):
            val = getattr(item, attr, None)
            if val and any(ch.isdigit() for ch in str(val)):
                return True

        traffic_str = f"{getattr(item, 'traffic', '') or ''} {getattr(item, 'transport1', '') or ''}"
        return any(kw in traffic_str for kw in ("徒歩", "歩", "バス", "分", "車", "min", "walk", "km", "ｋｍ", "m", "ｍ"))

    @classmethod
    def _check_common_required(cls, item: Any, ptype: str, reasons: list[str]) -> None:
        """全ページに必ず存在する項目 (物件名・住所・交通) の欠損検査"""
        if _blank(getattr(item, "propertyName", None)):
            reasons.append(ERR_MISSING_NAME)
        addr_val = getattr(item, "address", None)
        if _blank(addr_val):
            reasons.append(ERR_MISSING_ADDRESS)
        elif _OFFICE_ADDRESS_CONTAMINATION_RE.search(str(addr_val)):
            reasons.append(ERR_OFFICE_ADDRESS_CONTAMINATION)
        has_traffic_name = not (
            _blank(getattr(item, "traffic", None))
            and _blank(getattr(item, "station1", None))
            and _blank(getattr(item, "railway1", None))
            and _blank(getattr(item, "busStation1", None))
            and _blank(getattr(item, "transport1", None))
        )
        is_invest = "invest" in ptype or "apartment" in ptype or cls._is_low_price_allowed(item, ptype)
        if not has_traffic_name:
            if not is_invest:
                reasons.append(ERR_MISSING_TRAFFIC)
        elif not is_invest and not cls._has_traffic_minutes(item):
            reasons.append(ERR_MISSING_TRAFFIC_MINUTES)

    @classmethod
    def _is_under_construction(cls, item: Any) -> bool:
        """建築中・未完成物件の判定（築年月未抽出を許容する）"""
        genkyo = str(getattr(item, "genkyo", "") or getattr(item, "currentStatus", "") or "")
        if any(tok in genkyo for tok in ("未完成", "建築中", "新築（未完成）")):
            return True
        name = str(getattr(item, "propertyName", "") or "")
        biko = str(getattr(item, "biko", "") or "")
        combined = f"{name} {biko}"
        return any(tok in combined for tok in ("建築中", "新築未完成", "建築確認番号"))

    @classmethod
    def _check_madori_and_age(cls, item: Any, reasons: list[str]) -> None:
        """居住用 (mansion/kodate) で必ず存在する間取り・築年月の欠損検査（モデル未定義時はスキップ）"""
        has_madori_field = True
        has_age_field = True
        if hasattr(item, "_meta") and hasattr(item._meta, "get_fields"):
            field_names = {f.name for f in item._meta.get_fields()}
            has_madori_field = "madori" in field_names
            has_age_field = "chikunengetsu" in field_names or "chikunengetsuStr" in field_names

        if has_madori_field:
            madori_val = getattr(item, "madori", None)
            if (
                _blank(madori_val)
                and str(madori_val or "").strip() not in ("-", "―", "ー", "未定", "相談")
                and not cls._is_invest_unit_mansion(item)
            ):
                reasons.append(ERR_MISSING_MADORI)
        if (
            has_age_field
            and _blank(getattr(item, "chikunengetsu", None))
            and _blank(getattr(item, "chikunengetsuStr", None))
            and not cls._is_under_construction(item)
            and not cls._is_invest_unit_mansion(item)
        ):
            reasons.append(ERR_MISSING_AGE)

    _LOW_PRICE_CHIMOKU: ClassVar[set[str]] = {"山林", "原野", "雑種地", "農地", "畑", "田", "保安林", "ため池", "公衆用道路", "墓地"}
    _LOW_PRICE_KEYWORDS = (
        "山林", "原野", "雑種地", "農地", "資材置場", "持分", "オーナーチェンジ",
        "古家", "空き家", "空家", "ヘルス・ケア", "ヘルスケア", "リゾート",
        "その他用地", "倉庫用地", "別荘地", "分譲地", "再建築不可", "借地権",
    )
    _RURAL_KEYWORDS = ("郡", "村", "大字", "字", "温泉")
    _INVEST_PTYPES: ClassVar[set[str]] = {
        "investment", "invest", "apartment", "investmentapartment",
        "investment_apartment", "invest_apartment", "invest_kodate",
        "investment_kodate", "investmentkodate",
    }

    @staticmethod
    def _has_positive_numeric_attr(item: Any, *attrs: str) -> bool:
        for attr in attrs:
            raw = getattr(item, attr, None)
            if raw is None:
                continue
            try:
                if float(raw) > 0:
                    return True
            except (ValueError, TypeError):
                continue
        return False

    @staticmethod
    def _has_explicit_yen_unit(item: Any) -> bool:
        price_str = str(getattr(item, "priceStr", "") or "")
        return "万円" in price_str or "円" in price_str

    @classmethod
    def _is_rural_or_tochi_low_price(cls, item: Any, ptype: str, _full_text: str) -> bool:
        price_num = cls._parse_candidate_float(getattr(item, "price", 0))
        if price_num is None or price_num <= 0:
            return False
        if ptype == "tochi":
            return price_num >= 100000 or cls._has_explicit_yen_unit(item)
        if price_num < 100000 or ptype not in ("kodate", "invest_kodate"):
            return False
        if price_num >= 300000:
            price_str = str(getattr(item, "priceStr", "") or "")
            if "万円" in price_str or cls._is_aged_building(item, min_years=30):
                return True
        addr = str(getattr(item, "address", "") or "")
        return any(rk in addr for rk in cls._RURAL_KEYWORDS)

    @staticmethod
    def _is_kenbiya_url(url_str: str) -> bool:
        if not url_str:
            return False
        host = (urlparse(url_str).hostname or "").lower()
        return host == "kenbiya.com" or host.endswith(".kenbiya.com")

    @classmethod
    def _is_aged_building(cls, item: Any, min_years: int = 30) -> bool:
        cutoff_year = datetime.now(UTC).year - min_years
        chikunengetsu = getattr(item, "chikunengetsu", None)
        if chikunengetsu and isinstance(chikunengetsu, (datetime, date)):
            return chikunengetsu.year <= cutoff_year
        chikunen_str = str(getattr(item, "chikunengetsuStr", "") or "")
        norm_str = re.sub(r"[（(][^）)]+[）)]", "", chikunen_str)
        m = re.search(r"(\d{4})年", norm_str)
        return bool(m and int(m.group(1)) <= cutoff_year)

    @classmethod
    def _is_aged_low_price_mansion(cls, item: Any, ptype: str) -> bool:
        """築30年以上かつ30万円以上100万円未満の実在する築古マンション・団地を許容"""
        if ptype != "mansion":
            return False
        price_num = cls._parse_candidate_float(getattr(item, "price", None))
        if price_num is None or price_num < 300000.0 or price_num >= 1000000.0:
            return False
        return cls._is_aged_building(item, min_years=30)

    @classmethod
    def _is_low_price_allowed(cls, item: Any, ptype: str) -> bool:
        """山林・原野・雑種地・農地・持分売買・投資区分・ヘルスケア・リゾート等低価格（10万〜100万円未満）が正常なケース"""
        chimoku = str(getattr(item, "chimoku", "") or "")
        if any(target in chimoku for target in cls._LOW_PRICE_CHIMOKU):
            return True

        full_text = f"{getattr(item, 'propertyName', '') or ''} {getattr(item, 'biko', '') or ''}"
        if any(kw in full_text for kw in cls._LOW_PRICE_KEYWORDS):
            return True

        if cls._is_rural_or_tochi_low_price(item, ptype, full_text):
            return True

        url_str = str(getattr(item, "pageUrl", "") or "").lower()
        if "toushi" in url_str or "invest" in url_str or cls._is_kenbiya_url(url_str):
            return True

        if ptype not in cls._INVEST_PTYPES:
            return False

        invest_keywords = ("利回り", "賃料", "家賃", "満室", "稼働", "一棟", "区分")
        return (
            any(kw in full_text for kw in invest_keywords)
            or cls._has_positive_numeric_attr(item, "yieldRate", "grossYield")
            or cls._has_positive_numeric_attr(item, "annualRent", "monthlyRent")
        )

    @classmethod
    def _is_invest_unit_mansion(cls, item: Any) -> bool:
        """投資ポータル由来または利回り・想定年収を伴う投資用区分マンション判定"""
        url_str = str(getattr(item, "pageUrl", "") or "").lower()
        if "toushi" in url_str or "invest" in url_str or cls._is_kenbiya_url(url_str):
            return True
        raw_yield = getattr(item, "yieldRate", None) or getattr(item, "grossYield", None)
        if raw_yield is not None:
            try:
                if float(raw_yield) > 0:
                    return True
            except (ValueError, TypeError):
                pass
        name = str(getattr(item, "propertyName", "") or "")
        biko = str(getattr(item, "biko", "") or "")
        full_text = f"{name} {biko}"
        return any(kw in full_text for kw in ["オーナーチェンジ", "利回り", "投資用"])

    @classmethod
    def _validate_price(cls, item: Any, ptype: str, reasons: list[str]) -> float:
        price = getattr(item, "price", 0) or 0
        try:
            price_val = float(price)
        except (ValueError, TypeError):
            price_val = 0.0

        price_man = price_val / 10000.0
        # 100万円未満の価格チェック: 山林や投資用区分・持分等は1万円以上（1円物件の明示表記は0.0001万円以上）、築30年以上の実在築古マンションは30万円以上を許容
        if cls._is_low_price_allowed(item, ptype):
            price_str = str(getattr(item, "priceStr", "") or "")
            if 0 < price_val < 10000.0 and ("万円" in price_str or "円" in price_str):
                min_price_man = 0.0001
            else:
                min_price_man = 1.0
        elif cls._is_aged_low_price_mansion(item, ptype):
            min_price_man = 30.0
        else:
            min_price_man = 100.0
        if price_man <= 0 or price_man < min_price_man:
            reasons.append(f"価格異常 ({price_man:.1f}万円: {min_price_man:.0f}万円未満または0円)")
        elif price_man > 500000.0:
            reasons.append(f"価格異常 ({price_man:.1f}万円: 50億円超の異常値疑い)")
        return price_val

    @staticmethod
    def _parse_candidate_float(val: Any) -> float | None:
        if val is None:
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            return None

    @classmethod
    def _is_invest_area_exempt(cls, item: Any, ptype: str) -> bool:
        if cls._is_low_price_allowed(item, ptype):
            return True
        if not ("invest" in ptype or "apartment" in ptype):
            return False

        for attr in ("yieldRate", "grossYield", "rent", "monthlyRent", "annualRent"):
            val = cls._parse_candidate_float(getattr(item, attr, None))
            if val is not None and val > 0:
                return True
        return False

    @staticmethod
    def _resolve_area_attrs(ptype: str) -> list[str]:
        if ptype in ("mansion", "invest_mansion"):
            return ["senyuMenseki"]
        if ptype == "tochi":
            return ["tochiMenseki"]
        return ["senyuMenseki", "tatemonoMenseki", "tochiMenseki"]

    @staticmethod
    def _select_best_area(parsed: list[float]) -> float:
        if not parsed:
            return 0.0
        valid_areas = [val for val in parsed if val > 5.0]
        if valid_areas:
            return max(valid_areas)
        positive_areas = [val for val in parsed if val > 0.0]
        return max(positive_areas) if positive_areas else parsed[0]

    @classmethod
    def _is_compact_mansion_allowed(cls, item: Any, ptype: str, area: float) -> bool:
        """実在の狭小区分マンション（6.0㎡以上10.0㎡以下、低価格帯または㎡/m²/m2表記あり）を許容する"""
        if ptype != "mansion" or area < 6.0 or area > 10.0:
            return False
        price_val = cls._parse_candidate_float(getattr(item, "price", None))
        if price_val is not None and 0.0 < price_val < 15_000_000.0:
            return True
        area_str = str(getattr(item, "senyuMensekiStr", "") or "")
        return "㎡" in area_str or "m2" in area_str.lower() or "m²" in area_str.lower()

    @classmethod
    def _extract_and_validate_area(cls, item: Any, ptype: str, reasons: list[str]) -> float:
        attrs = cls._resolve_area_attrs(ptype)
        candidates = [cls._parse_candidate_float(getattr(item, attr, None)) for attr in attrs]
        area = cls._select_best_area([c for c in candidates if c is not None])

        min_area = 10.0 if ptype == "mansion" else 5.0
        if area <= min_area and not cls._is_invest_area_exempt(item, ptype) and not cls._is_compact_mansion_allowed(item, ptype, area):
            reasons.append(f"面積異常 ({area:.1f}㎡: {min_area:.0f}㎡以下)")
        elif area > 10000.0 and ptype in ["mansion", "kodate", "invest_kodate"]:
            tatemono = cls._parse_candidate_float(getattr(item, "tatemonoMenseki", None))
            is_valid_large_lot_kodate = (
                ptype in ("kodate", "invest_kodate")
                and (
                    cls._is_invest_area_exempt(item, ptype)
                    or (tatemono is not None and 0.0 < tatemono <= 10000.0)
                )
            )
            if not is_valid_large_lot_kodate:
                reasons.append(f"面積異常 ({area:.1f}㎡: 住宅用として過大)")
        return area

    @staticmethod
    def _resolve_low_price_min_unit(ptype: str, price_val: float, area: float) -> float | None:
        if not (ptype in ("tochi", "kodate", "invest_kodate") or "invest" in ptype or "apartment" in ptype):
            return None
        if 0 < price_val < 10000.0:
            return 0.001
        if area >= 10000.0 and price_val <= 100000.0:
            return 0.1
        if area >= 10000.0 or price_val <= 100000.0:
            return 1.0
        return None

    @classmethod
    def _resolve_min_unit_price(cls, item: Any, ptype: str, price_val: float, area: float) -> float:
        low_price_ok = cls._is_low_price_allowed(item, ptype)
        if low_price_ok:
            low_unit = cls._resolve_low_price_min_unit(ptype, price_val, area)
            if low_unit is not None:
                return low_unit
        tatemono = cls._parse_candidate_float(getattr(item, "tatemonoMenseki", None))
        is_large_lot_kodate = (
            ptype in ("kodate", "invest_kodate")
            and area >= 10000.0
            and tatemono is not None
            and tatemono > 0.0
            and (price_val / tatemono) >= 1000.0
        )
        return 10.0 if (low_price_ok or is_large_lot_kodate) else 1000.0

    @classmethod
    def _validate_unit_price(cls, item: Any, ptype: str, price_val: float, area: float, reasons: list[str]) -> None:
        if price_val <= 0 or area <= 5.0:
            return
        unit_price = price_val / area
        min_unit = cls._resolve_min_unit_price(item, ptype, price_val, area)
        if unit_price < min_unit:
            reasons.append(f"単価異常 (平米単価 {unit_price:.0f}円: {min_unit:.0f}円/㎡未満)")
        elif unit_price > 50000000.0:
            reasons.append(f"単価異常 (平米単価 {unit_price:.0f}円: 5000万円/㎡超)")


    @staticmethod
    def _check_year_bounds(year: int, min_year: int, max_year: int, reasons: list[str]) -> None:
        if year < min_year:
            reasons.append(f"築年数異常 ({year}年: {min_year}年以前)")
        elif year > max_year:
            reasons.append(f"築年数異常 ({year}年: 未来年)")

    @classmethod
    def _validate_age(cls, item: Any, ptype: str, reasons: list[str]) -> None:
        # 大規模新築タワーマンション等は竣工3〜5年前から販売開始されるため現在年+5年まで許容 (#1460)
        max_year = datetime.now(UTC).year + 5
        # 戸建て・古民家（京町家等）・投資用物件は明治初期（1850年以降）を許容、一般マンション等は1900年以降
        min_year = 1850 if ("kodate" in ptype or "invest" in ptype or "apartment" in ptype) else 1900
        chikunengetsu = getattr(item, "chikunengetsu", None)
        if chikunengetsu and isinstance(chikunengetsu, (datetime, date)):
            cls._check_year_bounds(chikunengetsu.year, min_year, max_year, reasons)
            return

        chikunen_str = getattr(item, "chikunengetsuStr", None)
        if chikunen_str and isinstance(chikunen_str, str):
            norm_str = re.sub(r"[（(][^）)]+[）)]", "", chikunen_str)
            match = re.search(r"(\d{4})年", norm_str)
            if match:
                cls._check_year_bounds(int(match.group(1)), min_year, max_year, reasons)

    @classmethod
    def _validate_type_specific_specs(cls, item: Any, ptype: str, reasons: list[str]) -> None:
        if ptype in ["mansion", "kodate"]:
            cls._check_madori_and_age(item, reasons)
        if ptype == "mansion":
            cls._check_mansion_specs(item, reasons)
        elif ptype in ["kodate", "invest_kodate"]:
            cls._check_kodate_specs(item, reasons)
        elif ptype == "tochi":
            cls._check_tochi_specs(item, reasons)
        elif "apartment" in ptype or "invest" in ptype:
            cls._check_investment_specs(item, ptype, reasons)

    @staticmethod
    def _has_located_floor(kaisu_str: Any) -> bool:
        """
        kaisuStr から所在階情報（例: '3階/7階建', '所在階: 5階', '5階部分'）の有無を判定。
        建物全体の総階数（'地上7階', '7階建'）のみの場合は所在階未抽出として False を返す。
        """
        if not kaisu_str or str(kaisu_str).strip() in ["", "-", "None"]:
            return False
        s = str(kaisu_str).strip()
        # 所在階表記が明示されている場合
        if any(term in s for term in ["所在階", "階部分", "階／", "階/"]):
            return True
        # スラッシュ区切りで所在階/建物階数となっている場合 (例: 3階 / 地上7階, 地下1階 / 地上7階建)
        tokens = [t.strip() for t in s.replace('/', ' ').replace('／', ' ').split() if t.strip()]
        if len(tokens) >= 2:
            return any(
                '階' in token
                and not ('地上' in token or '建' in token or '総' in token)
                and any(ch.isdigit() for ch in token)
                for token in tokens
            )
        if len(tokens) == 1:
            tok = tokens[0]
            if '階' in tok and not ('地上' in tok or '建' in tok or '総' in tok):
                return any(ch.isdigit() for ch in tok)
        return False

    @classmethod
    def _check_mansion_specs(cls, item: Any, reasons: list[str]) -> None:
        senyu = getattr(item, "senyuMenseki", None)
        try:
            if not senyu or float(senyu) <= 0:
                reasons.append(ERR_MISSING_SENYU)
        except (ValueError, TypeError):
            reasons.append(ERR_MISSING_SENYU)

        floor = (
            getattr(item, "shozaikai", None)
            or getattr(item, "kaisu", None)
            or getattr(item, "floorType_kai", None)
            or getattr(item, "floor", None)
        )
        has_floor = bool(floor and str(floor).strip() not in ["", "-", "None"])
        if not has_floor and (
            cls._has_located_floor(getattr(item, "kaisuStr", None))
            or cls._has_located_floor(getattr(item, "floorStr", None))
        ):
            has_floor = True

        page_url = str(getattr(item, "pageUrl", "") or "")
        is_keisei_source_blank_floor = (
            "keisei-land.co.jp" in page_url
            and bool(getattr(item, "floorType_chijo", None))
        )
        if not has_floor and not cls._is_invest_unit_mansion(item) and not is_keisei_source_blank_floor:
            reasons.append(ERR_MISSING_FLOOR)

    @classmethod
    def _is_explicit_zero_tatemono(cls, item: Any) -> bool:
        tatemono_str = str(getattr(item, "tatemonoMensekiStr", "") or "").strip()
        if not re.match(r"^0(?:\.0+)?\s*(?:㎡|m2|平米)", tatemono_str, re.IGNORECASE):
            return False
        tochi_val = cls._parse_candidate_float(getattr(item, "tochiMenseki", None))
        return tochi_val is not None and tochi_val > 0.0

    @classmethod
    def _check_kodate_specs(cls, item: Any, reasons: list[str]) -> None:
        tatemono_val = cls._parse_candidate_float(getattr(item, "tatemonoMenseki", None))
        if (tatemono_val is None or tatemono_val <= 0.0) and not cls._is_explicit_zero_tatemono(item):
            reasons.append(ERR_MISSING_TATEMONO)

        # マンション・区分所有やビル区分が混入している場合は土地面積必須チェックを免除
        shumoku = getattr(item, "shumoku", "") or getattr(item, "bukkenShubetsu", "") or ""
        page_url = getattr(item, "pageUrl", "") or ""
        is_sectional_or_mansion = any(
            kw in shumoku for kw in ["マンション", "区分", "ビル", "店舗", "事務所"]
        ) or "/buy/mansion/" in page_url

        if not is_sectional_or_mansion:
            tochi = getattr(item, "tochiMenseki", None)
            try:
                if not tochi or float(tochi) <= 0:
                    reasons.append(ERR_MISSING_TOCHI)
            except (ValueError, TypeError):
                reasons.append(ERR_MISSING_TOCHI)

    @classmethod
    def _check_tochi_specs(cls, item: Any, reasons: list[str]) -> None:
        tochi = getattr(item, "tochiMenseki", None)
        try:
            if not tochi or float(tochi) <= 0:
                reasons.append(ERR_MISSING_TOCHI)
        except (ValueError, TypeError):
            reasons.append(ERR_MISSING_TOCHI)

        # 土地物件で建ぺい率・容積率フィールドが存在する場合の検査（取得可能な土地物件での欠損検知）
        if not cls._is_low_price_allowed(item, "tochi") and hasattr(item, "_meta") and hasattr(item._meta, "get_fields"):
            field_names = {f.name for f in item._meta.get_fields()}
            if "kenpei" in field_names and _blank(getattr(item, "kenpei", None)) and _blank(getattr(item, "kenpeiStr", None)):
                reasons.append(ERR_MISSING_KENPEI)
            if "youseki" in field_names and _blank(getattr(item, "youseki", None)) and _blank(getattr(item, "yousekiStr", None)):
                reasons.append(ERR_MISSING_YOUSEKI)

    @classmethod
    def _check_investment_specs(cls, item: Any, ptype: str, reasons: list[str]) -> None:
        yield_rate = getattr(item, "yieldRate", None) or getattr(item, "grossYield", None)
        if yield_rate is not None:
            try:
                y_val = float(yield_rate)
                # 利回り未記載または未算出のゼロ値は許容
                # 一千万円未満の低廉投資物件のみ特例として上限千パーセントまで許容
                # それ以外の一般投資用不動産は上限百パーセントを維持
                price = getattr(item, "price", 0) or 0
                try:
                    price_val = float(price)
                except (ValueError, TypeError):
                    price_val = 0.0
                is_low_price_invest = price_val > 0 and price_val < 10000000.0
                max_yield = 1000.0 if is_low_price_invest else 100.0
                if y_val < 0 or y_val > max_yield:
                    reasons.append(f"利回り異常 ({y_val:.1f}%: 0%未満または{max_yield:.0f}%超)")
            except (ValueError, TypeError):
                reasons.append(f"利回り異常 ({yield_rate}: 数値変換不能)")


def apply_integrity_transition(
    eval_rec: Any,
    is_valid: bool,
    reasons: list[str],
    git_sha: str | None = None,
    now: Any = None,
) -> None:
    """Apply Closed-Loop Self-Healing state transition without polluting is_slack_notified (Issue #1410)."""
    from django.utils import timezone
    from package.utils.git_version import get_current_git_sha

    ts = now if now is not None else timezone.now()
    eval_rec.last_detail_fetched_at = ts

    if not is_valid:
        eval_rec.needs_parser_fix = True
        eval_rec.needs_recrawl = True
        eval_rec.data_quality_issue = "; ".join(reasons)
        eval_rec.is_published = True
        eval_rec.heal_status = "detected"
        eval_rec.failed_git_sha = git_sha if git_sha is not None else get_current_git_sha()
        eval_rec.first_stage_predicted_price = None
        eval_rec.second_stage_predicted_price = None
        eval_rec.dcf_theoretical_price = None
        eval_rec.is_first_stage_passed = False
        return

    prev_status = getattr(eval_rec, "heal_status", "healthy") or "healthy"
    was_anomalous = bool(
        getattr(eval_rec, "needs_parser_fix", False)
        or getattr(eval_rec, "needs_recrawl", False)
        or prev_status not in ("healthy", "")
    )
    eval_rec.needs_parser_fix = False
    eval_rec.needs_recrawl = False
    eval_rec.is_published = True
    eval_rec.delisted_at = None
    eval_rec.data_quality_issue = ""
    eval_rec.failed_git_sha = ""
    eval_rec.recrawl_attempts = 0
    eval_rec.heal_status = "recrawled_pending_ml" if was_anomalous else "healthy"


def resolve_canonical_eval_property_type(item: Any, fallback_ptype: str) -> str:
    """
    PropertyEvaluation.property_type に保存する正規のモデル固有種別を解決する (Issue #1835)。
    KenbiyaInvestmentBuilding 等を PropertyTypeDetector の粗いカテゴリ名 ('apartment') で
    上書きすると別テーブル同一 property_id 誤結合の原因になるため、実モデル名から一意に決定する。
    """
    cls_name = getattr(getattr(item, "__class__", None), "__name__", "") or ""
    if cls_name and cls_name not in ("MagicMock", "AsyncMock", "Mock", "SimpleNamespace", "dict"):
        try:
            from package.ml.evaluation.record_builder import resolve_company_and_type

            resolved_company, resolved_ptype = resolve_company_and_type(cls_name)
            if resolved_company != "unknown" and resolved_ptype:
                return resolved_ptype
        except Exception:  # noqa: BLE001, S110
            pass
    return fallback_ptype


def tag_property_integrity(item: Any, property_type: str, company: str) -> tuple[bool, list[str]]:
    """
    保存後の共通整合性タグ付け。検証NGなら needs_parser_fix=True および needs_recrawl=True (オートヒール/再クローリング対象)、
    OKなら解消する。単件保存・バッチ保存・validate_data.py から共通利用。
    """
    from package.models.evaluation import PropertyEvaluation

    is_valid, reasons = PropertyDataValidator.validate_property(item, property_type)
    issue = "; ".join(reasons)
    prop_id = getattr(item, "id", 0) or 0
    eval_ptype = resolve_canonical_eval_property_type(item, property_type)
    eval_rec, created = PropertyEvaluation.objects.get_or_create(
        property_url=item.pageUrl,
        defaults={
            "company": company,
            "property_type": eval_ptype,
            "property_id": prop_id,
            "is_published": True,
            "needs_parser_fix": not is_valid,
            "needs_recrawl": not is_valid,
            "data_quality_issue": issue,
            "heal_status": "healthy" if is_valid else "detected",
        },
    )
    update_fields: list[str] = ["last_detail_fetched_at"]
    if prop_id and eval_rec.property_id != prop_id:
        eval_rec.property_id = prop_id
        update_fields.append("property_id")
    if company and company != "unknown" and eval_rec.company != company:
        eval_rec.company = company
        update_fields.append("company")
    if eval_ptype and eval_ptype != "unknown" and eval_rec.property_type != eval_ptype:
        eval_rec.property_type = eval_ptype
        update_fields.append("property_type")
    apply_integrity_transition(eval_rec, is_valid=is_valid, reasons=reasons)
    if not is_valid:
        update_fields.extend([
            "needs_parser_fix",
            "needs_recrawl",
            "data_quality_issue",
            "is_published",
            "heal_status",
            "failed_git_sha",
            "first_stage_predicted_price",
            "second_stage_predicted_price",
            "dcf_theoretical_price",
            "is_first_stage_passed",
        ])
    else:
        if created:
            eval_rec.heal_status = "healthy"
        update_fields.extend([
            "needs_parser_fix",
            "needs_recrawl",
            "is_published",
            "delisted_at",
            "data_quality_issue",
            "failed_git_sha",
            "recrawl_attempts",
            "heal_status",
        ])
    eval_rec.save(update_fields=update_fields)
    return is_valid, reasons
