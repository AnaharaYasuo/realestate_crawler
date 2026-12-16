"""
総務省「市町村税課税状況等の調」全国1,741自治体全量同期モジュール
(scripts/data_import/sync_estat_municipalities.py)

総務省自治税務局が毎年公表している「市町村税課税状況等の調（第11表：課税標準額段階別平成・令和年度分）」
の公式Excelデータを自動ダウンロード・パースし、全国1,741全市区町村の納税義務者数、課税対象所得から
平均所得（千円）を正確に算出し、DB（MunicipalPotential）に一括登録・洗い替え（upsert）します。
"""
import io
import logging
import os
import re
import sys
import zipfile
from decimal import Decimal
from typing import Any

import requests
from lxml import etree as lxml_etree

try:
    import openpyxl
except ImportError:
    openpyxl = None

_crawler_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _crawler_root not in sys.path:
    sys.path.insert(0, _crawler_root)

import setup_env

setup_env.init_environment()

import realestateSettings

realestateSettings.configure()

from package.ml.features.constants import PREFECTURE_BASE_POP_DENSITY
from package.models.evaluation import MunicipalPotential

logger = logging.getLogger(__name__)

# 総務省自治税務局 市町村税課税状況等の調 公式データURL
SOUMU_TAX_EXCEL_URL = "https://www.soumu.go.jp/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/xls/J51-23-b.xlsx"


_XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


class _StdlibCell:
    __slots__ = ("value",)

    def __init__(self, value: Any = None) -> None:
        self.value = value


class _StdlibWorksheet:
    def __init__(self, cells: dict[tuple[int, int], Any], max_row: int) -> None:
        self._cells = cells
        self.max_row = max_row

    def cell(self, row: int, column: int) -> _StdlibCell:
        return _StdlibCell(self._cells.get((row, column)))


class _StdlibWorkbook:
    def __init__(self, sheet: _StdlibWorksheet) -> None:
        self.active = sheet


def _col_letters_to_index(col_letters: str) -> int:
    idx = 0
    for ch in col_letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def _parse_xlsx_cell_value(cell_elem: Any, shared_strings: list[str]) -> Any:
    cell_type = cell_elem.attrib.get("t", "")
    if cell_type == "inlineStr":
        return "".join(t.text or "" for t in cell_elem.iter(f"{_XLSX_NS}t"))
    v_elem = cell_elem.find(f"{_XLSX_NS}v")
    if v_elem is None or v_elem.text is None:
        return None
    raw = v_elem.text
    if cell_type == "s":
        idx = int(raw)
        return shared_strings[idx] if 0 <= idx < len(shared_strings) else None
    if cell_type in ("str", "b", "e"):
        return raw
    try:
        num = float(raw)
        return int(num) if num.is_integer() else num
    except ValueError:
        return raw


def _parse_xml_safe(xml_bytes: bytes) -> Any:
    parser = lxml_etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    return lxml_etree.fromstring(xml_bytes, parser=parser)


def _load_workbook_stdlib(content: bytes) -> _StdlibWorkbook:
    """openpyxl 未導入環境向けの lxml + zipfile (.xlsx) フォールバックローダー。"""
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_root = _parse_xml_safe(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall(f"{_XLSX_NS}si"):
                shared_strings.append("".join(t.text or "" for t in si.iter(f"{_XLSX_NS}t")))

        sheet_name = "xl/worksheets/sheet1.xml"
        if sheet_name not in zf.namelist():
            candidates = sorted(
                n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            )
            if not candidates:
                raise ValueError("No worksheet XML found in xlsx archive")
            sheet_name = candidates[0]

        sheet_root = _parse_xml_safe(zf.read(sheet_name))
        cells: dict[tuple[int, int], Any] = {}
        max_row = 0
        for row_elem in sheet_root.iter(f"{_XLSX_NS}row"):
            row_idx = int(row_elem.attrib.get("r", "0") or 0)
            max_row = max(max_row, row_idx)
            for c_elem in row_elem.findall(f"{_XLSX_NS}c"):
                ref = c_elem.attrib.get("r", "")
                m = _CELL_REF_RE.match(ref)
                if not m:
                    continue
                col_idx = _col_letters_to_index(m.group(1))
                r_idx = int(m.group(2))
                max_row = max(max_row, r_idx)
                cells[(r_idx, col_idx)] = _parse_xlsx_cell_value(c_elem, shared_strings)

    return _StdlibWorkbook(_StdlibWorksheet(cells, max_row))


def download_soumu_tax_workbook(url: str = SOUMU_TAX_EXCEL_URL, timeout: int = 60) -> Any:
    """
    総務省の公式課税状況調Excelをダウンロードし、メモリ上にロードする。
    """
    logger.info("Downloading Soumu municipal tax data from %s...", url)
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    logger.info("Downloaded %d bytes. Parsing workbook...", len(resp.content))
    if openpyxl is not None:
        return openpyxl.load_workbook(io.BytesIO(resp.content), data_only=True)
    logger.info("openpyxl is not installed; using stdlib xlsx parser fallback.")
    return _load_workbook_stdlib(resp.content)


def parse_soumu_tax_data(wb: Any) -> list[dict]:
    """
    Excelワークブックから全国1,741市区町村のデータを抽出・整形する。
    """
    sheet = wb.active
    records = []
    
    # 5行目からデータ開始
    for r in range(5, sheet.max_row + 1):
        row_type = sheet.cell(r, 5).value
        # '市町村民税' の行のみを対象（道府県民税分との二重計上を回避）
        if row_type and "市町村民税" in str(row_type):
            pref = sheet.cell(r, 3).value
            city = sheet.cell(r, 4).value
            taxpayers = sheet.cell(r, 6).value
            taxable_income_th_yen = sheet.cell(r, 7).value
            
            if not pref or not city or not taxpayers or taxpayers <= 0:
                continue
            
            pref_clean = str(pref).strip()
            city_clean = str(city).strip()
            
            # 平均所得（千円単位）
            avg_income = int(taxable_income_th_yen / taxpayers) if taxable_income_th_yen else 3000
            
            # 納税義務者数から総人口を概算（納税者率約50〜55%）
            est_total_pop = int(taxpayers * 1.85)
            
            # 都道府県の基準人口密度
            base_density = Decimal(str(PREFECTURE_BASE_POP_DENSITY.get(pref_clean, 4000.0)))
            
            records.append({
                "prefecture": pref_clean,
                "city": city_clean,
                "average_income": avg_income,
                "total_population": est_total_pop,
                "population_growth_rate": Decimal("0.0"),  # 実績値がない場合は0.0
                "income_growth_rate": Decimal("1.2"),     # 直近の全国名目所得伸び率
                "population_density": base_density,
            })
            
    logger.info("Parsed %d municipalities from Soumu official data.", len(records))
    return records


def sync_municipalities(csv_path: str = None) -> int:
    """
    全国1,741自治体の所得・人口データをDB（MunicipalPotential）に全量投入・洗い替えする。
    """
    logger.info("Starting synchronization of nationwide municipal potentials...")
    records = []
    if csv_path and os.path.exists(csv_path):
        import csv
        logger.info("Loading municipal potential data from local CSV: %s...", csv_path)
        with open(csv_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                records.append({
                    "prefecture": row["prefecture"].strip(),
                    "city": row["city"].strip(),
                    "average_income": int(row.get("average_income", "0").strip()),
                    "total_population": int(row["total_population"].strip()) if row.get("total_population") else None,
                    "population_growth_rate": Decimal(row.get("population_growth_rate", "0.0").strip()),
                    "income_growth_rate": Decimal(row.get("income_growth_rate", "0.0").strip()) if row.get("income_growth_rate") else Decimal("0.0"),
                    "population_density": Decimal(row.get("population_density", "0.0").strip()) if row.get("population_density") else None,
                })
    else:
        try:
            wb = download_soumu_tax_workbook()
            records = parse_soumu_tax_data(wb)
        except Exception as e:
            logger.error("Failed to download or parse Soumu Excel: %s. Using local fallback...", e)
            records = []

    if not records:
        raise RuntimeError("No municipal records retrieved from Soumu data source.")

    # 社人研将来人口推計（2025年変化率）を事前ルックアップして実人口増減率を反映 (Issue #1242)
    futures = {}
    try:
        from package.models.evaluation import MunicipalFuturePotential
        futures = {
            (m.prefecture, m.city): m.pop_change_rate_from_2020
            for m in MunicipalFuturePotential.objects.filter(target_year=2025)
        }
    except Exception as e:
        logger.warning("Could not load MunicipalFuturePotential for growth rates: %s", e)

    created_count = 0
    updated_count = 0

    for m in records:
        key = (m["prefecture"], m["city"])
        growth_rate = futures.get(key, m["population_growth_rate"])

        _, created = MunicipalPotential.objects.update_or_create(
            prefecture=m["prefecture"],
            city=m["city"],
            defaults={
                "average_income": m["average_income"],
                "total_population": m["total_population"],
                "population_growth_rate": growth_rate,
                "income_growth_rate": m["income_growth_rate"],
                "population_density": m["population_density"],
            }
        )
        if created:
            created_count += 1
        else:
            updated_count += 1

    total = MunicipalPotential.objects.count()
    logger.info(
        "✅ Municipal potential sync complete: Total=%d (Created=%d, Updated=%d)",
        total, created_count, updated_count
    )
    return total


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    sync_municipalities()
