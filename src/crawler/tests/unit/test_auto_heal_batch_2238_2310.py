"""Regression tests for Issue #2238 (validate_data skips delisted records) and Issue #2310 (HeimTochi pre-announcement)."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from package.models.heim import HeimTochi
from package.parser.baseParser import SkipPropertyException
from package.parser.heimParser import HeimTochiParser
from scripts.maintenance import validate_data as vd


@pytest.mark.asyncio
async def test_process_property_validation_skips_already_delisted_record():
    """Issue #2238: Already delisted (is_published=False) records must not be re-flagged as invalid."""
    item = SimpleNamespace(
        pageUrl="https://realestate.misawa.co.jp/search/sale/detail/9537482/",
        propertyName="秦野市渋沢 売地",
        price=8000000,
        tochiMenseki=None,
    )
    eval_rec = SimpleNamespace(
        property_url=item.pageUrl,
        is_published=False,
        needs_parser_fix=False,
        needs_recrawl=False,
        heal_status="healthy",
    )

    res = await vd.process_property_validation(
        item,
        "tochi",
        "misawa",
        eval_rec=eval_rec,
        skip_url_check=True,
    )

    assert res["status"] == "delisted"
    assert res["is_critical"] is False
    assert eval_rec.is_published is False
    assert eval_rec.needs_parser_fix is False
    assert eval_rec.heal_status == "healthy"


def test_validate_data_excludes_delisted_records_from_tasks_input():
    """Issue #2238: validate_data() skips candidates whose PropertyEvaluation already has is_published=False."""
    delisted_url = "https://realestate.misawa.co.jp/search/sale/detail/9537482/"
    active_url = "https://realestate.misawa.co.jp/search/sale/detail/9999999/"
    candidates = [
        SimpleNamespace(pageUrl=delisted_url, propertyName="Delisted Lot"),
        SimpleNamespace(pageUrl=active_url, propertyName="Active Lot"),
    ]
    eval_lookup = {
        delisted_url: SimpleNamespace(property_url=delisted_url, is_published=False),
        active_url: SimpleNamespace(property_url=active_url, is_published=True),
    }

    captured_inputs = []

    async def fake_run_parallel(tasks_input, concurrency=15, skip_url_check=False):
        captured_inputs.extend(tasks_input)
        return []

    with (
        patch.object(vd, "bound_mysql_timeouts"),
        patch.object(vd, "get_all_models_flat", return_value=[(object, "misawa", "tochi")]),
        patch.object(vd, "_fetch_model_candidates_with_retry", return_value=candidates),
        patch.object(vd, "batch_resolve_evaluations", return_value=eval_lookup),
        patch.object(vd, "_run_parallel_validation", side_effect=fake_run_parallel),
        patch.object(vd, "_safe_close_old_connections"),
        patch.object(vd, "report_to_slack", create=True),
        patch("subprocess.run"),
    ):
        vd.validate_data(days=7, skip_url_check=True)

    assert [item.pageUrl for item, _, _, _ in captured_inputs] == [active_url]


def test_heim_tochi_skips_pre_announcement_main_ad_listing():
    """Issue #2310: HeimTochiParser skips pre-announcement pages ('本広告時に公開') permanently."""
    html = """
    <html>
      <head><title>スマートハイムプレイス加須市諏訪｜分譲地</title></head>
      <body>
        <h1>スマートハイムプレイス加須市諏訪</h1>
        <section>
          <h2>販売区画</h2>
          <p>※建築条件付土地分譲の対象区画は本広告時に公開いたします。</p>
        </section>
      </body>
    </html>
    """
    parser = HeimTochiParser()
    item = HeimTochi()
    soup = BeautifulSoup(html, "html.parser")

    with pytest.raises(SkipPropertyException) as exc_info:
        parser._parsePropertyDetailPage(item, soup)

    assert exc_info.value.permanent is True
