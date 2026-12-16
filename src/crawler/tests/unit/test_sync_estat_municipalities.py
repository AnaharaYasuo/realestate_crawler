# -*- coding: utf-8 -*-
import io
import zipfile
from unittest.mock import MagicMock, patch

from scripts.data_import import sync_estat_municipalities as mod


def _build_minimal_xlsx() -> bytes:
    shared_strings = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">'
        "<si><t>東京都</t></si>"
        "<si><t>港区</t></si>"
        "<si><t>市町村民税</t></si>"
        "<si><t>道府県民税</t></si>"
        "</sst>"
    )
    sheet1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="5">'
        '<c r="C5" t="s"><v>0</v></c>'
        '<c r="D5" t="s"><v>1</v></c>'
        '<c r="E5" t="s"><v>2</v></c>'
        '<c r="F5"><v>100000</v></c>'
        '<c r="G5"><v>1200000000</v></c>'
        "</row>"
        '<row r="6">'
        '<c r="C6" t="s"><v>0</v></c>'
        '<c r="D6" t="s"><v>1</v></c>'
        '<c r="E6" t="s"><v>3</v></c>'
        '<c r="F6"><v>100000</v></c>'
        '<c r="G6"><v>1200000000</v></c>'
        "</row>"
        "</sheetData>"
        "</worksheet>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", shared_strings)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
    return buf.getvalue()


def test_download_and_parse_soumu_excel_without_openpyxl():
    xlsx_bytes = _build_minimal_xlsx()
    mock_resp = MagicMock()
    mock_resp.content = xlsx_bytes
    mock_resp.raise_for_status = MagicMock()

    with patch.object(mod, "openpyxl", None), patch.object(
        mod.requests, "get", return_value=mock_resp
    ):
        wb = mod.download_soumu_tax_workbook(url="https://example.invalid/test.xlsx")
        records = mod.parse_soumu_tax_data(wb)

    assert len(records) == 1
    rec = records[0]
    assert rec["prefecture"] == "東京都"
    assert rec["city"] == "港区"
    assert rec["average_income"] == 12000
    assert rec["total_population"] == 185000
