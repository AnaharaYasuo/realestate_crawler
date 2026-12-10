import datetime
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal

DECIMAL_NUMBER_PATTERN = r'(\d+(?:\.\d+)?)'
YEN_AMOUNT_PATTERN = r'(\d[\d,]*)\s*円'
MAN_AMOUNT_PATTERN = r'(\d[\d,]*(?:\.\d+)?)\s*$'


def parse_price(price_str):
    """
    価格文字列を数値に変換する (円単位)
    例: "1億2,000万円" -> 120000000
    """
    if not price_str or price_str == "-":
        return None
    
    price_work = price_str.replace(',', '').replace(' ', '')
    price_work = re.split(r'[~～〜]', price_work)[0]
    oku = 0.0
    man = 0.0
    
    try:
        if "億" in price_work:
            parts = price_work.split("億")
            oku_match = re.search(DECIMAL_NUMBER_PATTERN, parts[0])
            if not oku_match:
                return None
            oku = float(oku_match.group(1)) * 10000.0
            if len(parts) > 1 and parts[1]:
                man_match = re.search(DECIMAL_NUMBER_PATTERN, parts[1])
                if man_match:
                    man = float(man_match.group(1))
        else:
            man_match = re.search(DECIMAL_NUMBER_PATTERN, price_work)
            if man_match:
                man = float(man_match.group(1))
        
        return int(round((oku + man) * 10000))

    except Exception:
        return None

def parse_yen(text):
    """
    円単位の文字列を数値に変換する
    例: "15,760円" -> 15760
        "1.5万円" -> 15000
        "12,270,000円（2026年8月18日確認）" -> 12270000
    """
    if not text or text == "-":
        return None
    text_str = str(text)
    if "万" in text_str or "億" in text_str:
        return parse_price(text_str)
    try:
        # "12,270,000円（2026年確認）" 等、末尾に日付や注記が含まれるケースに対応
        yen_match = re.search(r'(\d[\d,]*)\s*円', text_str)
        if yen_match:
            val_clean = yen_match.group(1).replace(',', '')
            if val_clean:
                return int(val_clean)
        # 小数点以下（例: "2,364,000.00" の ".00"）を事前に除去
        cleaned_text = re.sub(r'\.\d+$', '', str(text).strip())
        # 数字以外の文字を除去 (フォールバック)
        val = re.sub(r'\D', '', cleaned_text)
        if val:
            return int(val)
    except Exception:
        pass
    return 0

def parse_menseki(menseki_str):
    """
    面積文字列を Decimal に変換する
    例: "70.52㎡" -> Decimal("70.52")
    """
    if not menseki_str or menseki_str == "-":
        return None
    
    try:
        # 数字とドット以外の文字を除去
        val = menseki_str.replace(',', '').split('㎡')[0].strip()
        match = re.search(r'([\d.]+)', val)
        if match:
            return Decimal(match.group(1)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        pass
    return None

def _is_valid_wareki_date(era: str, year: int, month: int) -> bool:
    if not (1 <= month <= 12):
        return False
    if era == '昭和' and ((year == 1 and month < 12) or (year == 64 and month > 1) or year > 64):
        return False
    if era == '平成' and ((year == 31 and month > 4) or year > 31):
        return False
    return not (era == '令和' and (year == 1 and month < 5))


def _parse_wareki(s: str):
    m = re.search(r'(昭和|平成|令和)\s*(\d{1,2}|元)\s*年(?:\s*(\d{1,2})\s*月)?', s)
    if not m:
        return None

    era = m.group(1)
    y_str = m.group(2)
    year = 1 if y_str == '元' else int(y_str)

    if m.group(3):
        month = int(m.group(3))
    elif year == 1 and era == '令和':
        month = 5
    elif year == 1 and era == '昭和':
        month = 12
    else:
        month = 1

    if not _is_valid_wareki_date(era, year, month):
        return None

    era_offsets = {'昭和': 1925, '平成': 1988, '令和': 2018}
    return datetime.date(era_offsets.get(era, 2000) + year, month, 1)


def parse_chikunengetsu(date_str):
    """
    築年月文字列を date オブジェクトに変換する
    例: "1998年3月" -> date(1998, 3, 1), "昭和54年12月" -> date(1979, 12, 1)
    """
    if not date_str or str(date_str).strip() in ("不詳", "-", ""):
        return None

    try:
        s = str(date_str).strip()
        match = re.search(r'(\d{4})[年/\.-](\d{1,2})', s)
        if match:
            year = int(match.group(1))
            month = int(match.group(2))
            if year < 1900:
                return None
            return datetime.date(year, month, 1)

        return _parse_wareki(s)
    except Exception:
        pass
    return None


def parse_numeric(text):
    """
    文字列から最初の数値のみを抽出して整数で返す
    例: "地上10階" -> 10
    """
    if not text:
        return None
    try:
        match = re.search(r'(\d+)', text)
        if match:
            return int(match.group(1))
    except Exception:
        pass
    return 0

def truncate_str(text, length):
    """
    全角・半角を区別して文字列を切り詰める
    """
    if not text:
        return ""
    count = 0
    sliced_text = ''
    for c in text:
        if unicodedata.east_asian_width(c) in 'FWA':
            count += 2
        else:
            count += 1
        if count > length:
            break
        sliced_text += c
    return sliced_text

def parse_ratio(text):
    """
    割合・パーセント文字列を Decimal に変換する
    例: "8.0％" -> Decimal("8.00")
    """
    if not text or text == "-":
        return None
    try:
        val = text.replace('％', '').replace('%', '').strip()
        match = re.search(r'([\d.]+)', val)
        if match:
            return Decimal(match.group(1)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        pass
    return None

parse_number = parse_numeric

def parse_rent(rent_str):
    """
    賃料・収入文字列を数値に変換する (円単位)
    「万」または「億」が含まれる場合は parse_price (万円ベース)、そうでない場合は parse_yen (円ベース) を使用する。
    """
    if not rent_str:
        return None
    rent_str = rent_str.strip()
    if "万" in rent_str or "億" in rent_str:
        return parse_price(rent_str)
    return parse_yen(rent_str)


def _extract_man_yen_part(parts: list[str]) -> int | None:
    """万・円併記または万円の数値を抽出する内部ヘルパー"""
    man_match = re.search(MAN_AMOUNT_PATTERN, parts[0])
    if not man_match:
        return None
    man_val = int(float(man_match.group(1).replace(",", "")) * 10000)
    if len(parts) > 1 and "円" in parts[1]:
        yen_match = re.search(YEN_AMOUNT_PATTERN, parts[1])
        if yen_match:
            return man_val + int(yen_part_val(yen_match.group(1)))
    return man_val


def yen_part_val(s: str) -> int:
    """カンマを除去して数値化する"""
    return int(s.replace(",", ""))


def _extract_chidai_amount(s: str) -> int | None:
    """地代文字列から円単位の基本数値を抽出する内部ヘルパー"""
    if "万" in s:
        val = _extract_man_yen_part(s.split("万"))
        if val is not None:
            return val

    yen_match = re.search(YEN_AMOUNT_PATTERN, s)
    if yen_match:
        return int(yen_match.group(1).replace(",", "").strip())

    clean_num = re.sub(r'\D', '', s)
    return int(clean_num) if clean_num else None


def parse_chidai(chidai_str: str) -> int | None:
    """
    地代（借地料）文字列を月額円（int）に正規化して変換する。
    例:
      - "20年 20,000円" -> 20000
      - "20,000円/月" -> 20000
      - "月額2.5万円" -> 25000
      - "年額120,000円" -> 10000 (月額換算)
      - "24万円/年" -> 20000 (月額換算)
      - "－", "なし" -> None
    """
    if not chidai_str:
        return None
    s = str(chidai_str).strip()
    if not s or s in ["－", "-", "―", "--", "なし", "無", "未定", "相談"]:
        return None

    amount = _extract_chidai_amount(s)
    if amount is None or amount <= 0:
        return None

    if re.search(r'年額|年間|/年|年あたり', s):
        return round(amount / 12)
    return amount


def extract_price_text(text: str) -> str:
    """テキストから価格表記（例: '10,780万円', '1.2億円'）を抽出する"""
    if not text:
        return ""
    for unit in ("万円", "億円"):
        if unit in text:
            idx = text.find(unit)
            start = idx
            while start > 0 and (text[start - 1].isdigit() or text[start - 1] in ",. \t"):
                start -= 1
            sub = text[start:idx + len(unit)].strip()
            if any(c.isdigit() for c in sub):
                return sub
    return ""

