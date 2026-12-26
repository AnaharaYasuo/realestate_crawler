import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from scripts.ops import run_ttl_expired_recrawl as ttl_recrawl


def _make_eval_row(
    pk: int,
    property_url: str,
    *,
    is_published: bool = True,
    delisted_at=None,
    last_detail_fetched_at=None,
):
    return SimpleNamespace(
        pk=pk,
        property_url=property_url,
        company="athome",
        property_type="investmentapartment",
        property_id=213,
        is_published=is_published,
        delisted_at=delisted_at,
        needs_parser_fix=False,
        needs_recrawl=False,
        data_quality_issue="",
        heal_status="healthy",
        failed_git_sha="",
        recrawl_attempts=0,
        last_detail_fetched_at=last_detail_fetched_at,
        first_stage_predicted_price=None,
        second_stage_predicted_price=None,
        dcf_theoretical_price=None,
        is_first_stage_passed=False,
    )


def test_build_url_lookup_candidates_includes_query_slash_variants_issue_2509():
    raw_with_slash = "https://www.athome.co.jp/buy_other/6991518967/?BKLISTID=001LPC&SEARCHDIV=1&sref=list_simple"
    candidates = set(ttl_recrawl._build_url_lookup_candidates([raw_with_slash]))

    assert raw_with_slash in candidates
    assert "https://www.athome.co.jp/buy_other/6991518967?BKLISTID=001LPC&SEARCHDIV=1&sref=list_simple" in candidates
    assert "https://www.athome.co.jp/buy_other/6991518967" in candidates
    assert "https://www.athome.co.jp/buy_other/6991518967/" in candidates

    raw_no_slash = "https://www.athome.co.jp/buy_other/6991518967?BKLISTID=001LPC&SEARCHDIV=1&sref=list_simple"
    candidates2 = set(ttl_recrawl._build_url_lookup_candidates([raw_no_slash]))
    assert raw_with_slash in candidates2


def test_flush_active_retires_legacy_duplicate_eval_row_issue_2509():
    class _DummyModel:
        objects = MagicMock()
        _meta = SimpleNamespace(
            concrete_fields=[
                SimpleNamespace(name="id", primary_key=True),
                SimpleNamespace(name="pageUrl", primary_key=False),
                SimpleNamespace(name="price", primary_key=False),
            ]
        )

    canonical_url = "https://www.athome.co.jp/buy_other/1000513491/"
    legacy_url = "https://www.athome.co.jp/buy_other/1000513491/?BKLISTID=001LPC&SEARCHDIV=1&sref=list_simple"

    existing_prop = _DummyModel()
    existing_prop.id = 213
    existing_prop.pk = 213
    existing_prop.pageUrl = canonical_url
    existing_prop.price = 35000000
    existing_prop.inputDate = datetime.date(2026, 9, 19)
    existing_prop.inputDateTime = datetime.datetime(2026, 9, 19, 2, 36)
    _DummyModel.objects.filter.return_value = [existing_prop]

    new_prop = _DummyModel()
    new_prop.id = None
    new_prop.pageUrl = canonical_url
    new_prop.propertyName = "テスト一棟アパート"
    new_prop.price = 35000000
    new_prop.address = "東京都練馬区1-1-1"
    new_prop.traffic = "西武池袋線 練馬駅 徒歩5分"
    new_prop.grossYield = 7.5
    new_prop.annualRent = 2625000
    new_prop.tatemonoMenseki = 120.0
    new_prop.tochiMenseki = 100.0
    new_prop.chikunengetsuStr = "2005年3月"
    new_prop._state = SimpleNamespace(adding=True)

    legacy_eval = _make_eval_row(1081, legacy_url, is_published=True, last_detail_fetched_at=None)
    canonical_eval = _make_eval_row(217366, canonical_url, is_published=True, last_detail_fetched_at=None)

    batch = [
        ttl_recrawl._FetchedOutcomeItem(
            target=ttl_recrawl.TtlTarget(
                property_url=legacy_url,
                company="athome",
                property_type="investmentapartment",
                property_id=213,
                evaluation_id=1081,
            ),
            kind="active",
            item=new_prop,
        )
    ]

    with (
        patch.object(
            ttl_recrawl.PropertyEvaluation.objects,
            "filter",
            return_value=[legacy_eval, canonical_eval],
        ) as mock_filter,
        patch.object(ttl_recrawl.PropertyEvaluation.objects, "bulk_update") as eval_bulk_upd,
        patch.object(ttl_recrawl.PropertyEvaluation.objects, "bulk_create"),
        patch.object(ttl_recrawl.PropertyPriceHistory.objects, "bulk_create"),
        patch.object(ttl_recrawl.ParseDetailPageAsyncBase, "_detect_company_name", return_value="athome"),
        patch.object(ttl_recrawl.PropertyTypeDetector, "detect_from_object", return_value="apartment"),
        patch.object(ttl_recrawl.PropertyDataValidator, "validate_property", return_value=(True, [])),
    ):
        outcomes = ttl_recrawl._flush_fetched_batch_sync_once(batch, batch_size=50)

    assert outcomes == ["refreshed"]
    mock_filter.assert_called_once()
    eval_bulk_upd.assert_called_once()
    updated_rows = eval_bulk_upd.call_args.args[0]
    updated_pks = {row.pk for row in updated_rows}
    assert updated_pks == {1081, 217366}

    assert canonical_eval.is_published is True
    assert canonical_eval.last_detail_fetched_at is not None

    assert legacy_eval.is_published is False
    assert legacy_eval.delisted_at is not None
    assert legacy_eval.last_detail_fetched_at is not None
    assert legacy_eval.needs_recrawl is False


def test_flush_delisted_retires_all_duplicate_eval_rows_issue_2509():
    legacy_slash = "https://www.athome.co.jp/buy_other/6991518967/?BKLISTID=001LPC&SEARCHDIV=1&sref=list_simple"
    legacy_noslash = "https://www.athome.co.jp/buy_other/6991518967?BKLISTID=001LPC&SEARCHDIV=1&sref=list_simple"
    canonical_url = "https://www.athome.co.jp/buy_other/6991518967/"

    ev1 = _make_eval_row(1088, legacy_slash, is_published=True)
    ev2 = _make_eval_row(161043, legacy_noslash, is_published=True)
    ev3 = _make_eval_row(217373, canonical_url, is_published=True)

    batch = [
        ttl_recrawl._FetchedOutcomeItem(
            target=ttl_recrawl.TtlTarget(
                property_url=legacy_slash,
                company="athome",
                property_type="investmentapartment",
                property_id=220,
                evaluation_id=1088,
            ),
            kind="delisted",
        )
    ]

    with (
        patch.object(
            ttl_recrawl.PropertyEvaluation.objects,
            "filter",
            return_value=[ev1, ev2, ev3],
        ),
        patch.object(ttl_recrawl.PropertyEvaluation.objects, "bulk_update") as eval_bulk_upd,
        patch.object(ttl_recrawl.PropertyEvaluation.objects, "bulk_create"),
    ):
        outcomes = ttl_recrawl._flush_fetched_batch_sync_once(batch, batch_size=50)

    assert outcomes == ["delisted"]
    eval_bulk_upd.assert_called_once()
    updated_pks = {row.pk for row in eval_bulk_upd.call_args.args[0]}
    assert updated_pks == {1088, 161043, 217373}
    for ev in (ev1, ev2, ev3):
        assert ev.is_published is False
        assert ev.delisted_at is not None
        assert ev.needs_recrawl is False
