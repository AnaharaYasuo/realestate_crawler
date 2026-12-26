"""
Issue #2490: UI設定連携型 税引後CF・減価償却・名義配分シミュレーターの単体テスト (TDD)
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask


@pytest.fixture(autouse=True)
def _clear_sekisan_land_price_cache():
    from package.ml.investment_evaluator import get_average_land_price

    get_average_land_price.cache_clear()
    yield
    get_average_land_price.cache_clear()


def _make_apartment_prop(
    *,
    price_yen: int = 70_000_000,
    gross_yield: float = 7.5,
    kouzou: str = "鉄骨造",
    chikunengetsu_str: str = "2006年1月",
    tochi_menseki: float = 200.0,
    tatemono_menseki: float = 250.0,
    soukosu: int = 8,
    address: str = "東京都練馬区光が丘1-1-1",
    page_url: str = "https://www.kenbiya.com/pp2/test-2490/",
):
    return SimpleNamespace(
        price=price_yen,
        grossYield=gross_yield,
        annualRent=int(price_yen * (gross_yield / 100.0)),
        kouzou=kouzou,
        chikunengetsu=None,
        chikunengetsuStr=chikunengetsu_str,
        tochiMenseki=tochi_menseki,
        tatemonoMenseki=tatemono_menseki,
        senyuMenseki=0.0,
        soukosu=soukosu,
        soukosuStr=f"{soukosu}戸",
        address=address,
        pageUrl=page_url,
        propertyName="テスト8室アパート",
        propertyType="investmentapartment",
        madori="1K×8",
        setsudou="公道 南 6.0m",
        roadWidth=6.0,
        chidai=None,
    )


def _make_mansion_prop(
    *,
    price_yen: int = 12_000_000,
    annual_rent_yen: int = 840_000,
    kanrihi_yen: int = 8_000,
    shuzen_yen: int = 7_000,
    kouzou: str = "RC造",
    chikunengetsu_str: str = "2000年5月",
    senyu_menseki: float = 25.0,
    address: str = "東京都練馬区豊玉北1-1-1",
):
    return SimpleNamespace(
        price=price_yen,
        grossYield=round(annual_rent_yen / price_yen * 100.0, 2),
        annualRent=annual_rent_yen,
        kanrihi=kanrihi_yen,
        shuzenTsumitatekin=shuzen_yen,
        kouzou=kouzou,
        chikunengetsu=None,
        chikunengetsuStr=chikunengetsu_str,
        tochiMenseki=0.0,
        tatemonoMenseki=0.0,
        senyuMenseki=senyu_menseki,
        soukosu=1,
        address=address,
        pageUrl="https://example.com/mansion/2490",
        propertyName="テスト区分マンション",
        propertyType="mansion",
        madori="1K",
        setsudou="",
        chidai=None,
    )


class TestSekisanBreakdownAndUsedDepreciation:
    def test_sekisan_breakdown_matches_legacy_calculate_sekisan_price(self):
        from package.ml.investment_evaluator import (
            calculate_sekisan_breakdown,
            calculate_sekisan_price,
        )

        prop = _make_apartment_prop(
            kouzou="木造",
            chikunengetsu_str="2015年4月",
            tochi_menseki=150.0,
            tatemono_menseki=200.0,
        )
        with (
            patch("package.ml.investment_evaluator.get_average_land_price", return_value=300_000),
            patch(
                "package.ml.investment_evaluator._resolve_spatial_land_price_for_sekisan",
                return_value=300_000,
            ),
            patch(
                "package.ml.investment_evaluator._resolve_sekisan_legal_multiplier",
                return_value=1.0,
            ),
        ):
            breakdown = calculate_sekisan_breakdown(prop, "東京都", "練馬区")
            legacy = calculate_sekisan_price(prop, "東京都", "練馬区")

        assert int(breakdown.sekisan_price_man) == legacy
        assert breakdown.land_value_man > 0.0
        assert breakdown.building_value_man > 0.0
        assert 0.0 < breakdown.building_ratio < 1.0
        assert breakdown.struct_type == "W"
        assert breakdown.lifespan == 22

    @pytest.mark.parametrize(
        ("struct_type", "age", "expected_years"),
        [
            ("W", 0, 22),
            ("W", 22, 4),   # 法定耐用年数ちょうど超過 → 22 * 0.2 = 4.4 → 4年
            ("W", 30, 4),   # 築古木造 → 4年償却
            ("S", 35, 6),   # 34 * 0.2 = 6.8 → 6年
            ("RC", 20, 31), # (47 - 20) + 20 * 0.2 = 31年
            ("RC", 50, 9),  # 47 * 0.2 = 9.4 → 9年
            ("W", 10, 14),  # (22 - 10) + 10 * 0.2 = 14年
        ],
    )
    def test_used_depreciation_years_simplified_method(self, struct_type, age, expected_years):
        from package.ml.investment_evaluator import calculate_used_depreciation_years

        assert calculate_used_depreciation_years(struct_type, age) == expected_years


class TestProfileSchemaAndLayeredConfig:
    def test_profile_schema_is_ui_ready(self):
        from package.ml.tax_simulator import get_investor_tax_profile_schema

        schema = get_investor_tax_profile_schema()
        assert "version" in schema
        assert "groups" in schema
        assert "fields" in schema

        group_ids = {g["id"] for g in schema["groups"]}
        assert {
            "household",
            "social_insurance",
            "acquisition_scheme",
            "financing_and_ops",
            "tax_rules",
        }.issubset(group_ids)

        field_keys = {f["key"] for f in schema["fields"]}
        for required_key in (
            "household.primary_marginal_tax_rate",
            "social_insurance.kenpo_income_limit_yen",
            "acquisition_scheme.spouse_equity_share",
            "acquisition_scheme.primary_loan_share",
            "acquisition_scheme.corp_loan_share",
            "financing_and_ops.loan_interest_rate",
            "tax_rules.blue_return_business_deduction_yen",
        ):
            assert required_key in field_keys

        for field in schema["fields"]:
            assert field["label_ja"]
            assert field["input_type"] in {"number", "percent", "currency", "boolean", "integer"}
            assert "default" in field

    def test_layered_config_priority_override_env_file_default(self, tmp_path, monkeypatch):
        from package.ml.tax_simulator import load_investor_tax_profile

        local_file = tmp_path / "investor_tax_profile.local.json"
        local_file.write_text(
            json.dumps(
                {
                    "household": {"primary_marginal_tax_rate": 0.43693},
                    "financing_and_ops": {"loan_interest_rate": 0.022},
                }
            ),
            encoding="utf-8",
        )

        # 1. File overrides default
        monkeypatch.delenv("INVESTOR_TAX_PROFILE_JSON", raising=False)
        p_file = load_investor_tax_profile(config_path=local_file)
        assert pytest.approx(p_file.household.primary_marginal_tax_rate, abs=1e-5) == 0.43693
        assert pytest.approx(p_file.financing_and_ops.loan_interest_rate, abs=1e-5) == 0.022

        # 2. Env overrides file
        monkeypatch.setenv(
            "INVESTOR_TAX_PROFILE_JSON",
            json.dumps({"financing_and_ops": {"loan_interest_rate": 0.015}}),
        )
        p_env = load_investor_tax_profile(config_path=local_file)
        assert pytest.approx(p_env.household.primary_marginal_tax_rate, abs=1e-5) == 0.43693
        assert pytest.approx(p_env.financing_and_ops.loan_interest_rate, abs=1e-5) == 0.015

        # 3. Runtime override (future UI form) overrides env & file
        p_override = load_investor_tax_profile(
            config_path=local_file,
            override={"financing_and_ops": {"loan_interest_rate": 0.012}},
        )
        assert pytest.approx(p_override.financing_and_ops.loan_interest_rate, abs=1e-5) == 0.012

    def test_example_config_file_exists_and_loads(self):
        from package.ml.tax_simulator import load_investor_tax_profile

        repo_root = Path(__file__).resolve().parents[4]
        example_path = repo_root / "config" / "investor_tax_profile.example.json"
        assert example_path.is_file()
        profile = load_investor_tax_profile(config_path=example_path)
        assert profile.acquisition_scheme.spouse_equity_share == pytest.approx(0.30, abs=1e-4)
        assert profile.acquisition_scheme.primary_loan_share == pytest.approx(0.35, abs=1e-4)
        assert profile.acquisition_scheme.corp_loan_share == pytest.approx(0.35, abs=1e-4)


class TestSharedSchemeVerificationMath:
    """会話内で検算した7,000万円・利回り7.5%・30:35:35共有スキームの厳密回帰テスト"""

    def test_70m_7_5pct_8unit_shared_scheme_effective_tax_rate(self):
        from package.ml.tax_simulator import InvestorTaxProfile, simulate_property_tax

        prop = _make_apartment_prop(
            price_yen=70_000_000,
            gross_yield=7.5,
            kouzou="RC造",
            chikunengetsu_str="1999年1月",
            soukosu=8,
        )
        profile = InvestorTaxProfile.from_dict(
            {
                "household": {
                    "primary_marginal_tax_rate": 0.33483,
                    "primary_existing_units": 2,
                    "primary_existing_real_estate_profit_yen": 492_311,
                    "primary_blue_deduction_before_yen": 0,
                    "spouse_existing_units": 2,
                    "spouse_existing_real_estate_profit_yen": 327_437,
                    "spouse_existing_depreciation_yen": 221_682,
                },
                "social_insurance": {
                    "micro_corp_social_insurance_annual_yen": 285_000,
                    "micro_corp_social_insurance_employee_yen": 142_000,
                    "micro_corp_social_insurance_employer_yen": 143_000,
                },
                "acquisition_scheme": {
                    "spouse_equity_share": 0.30,
                    "primary_loan_share": 0.35,
                    "corp_loan_share": 0.35,
                    "corp_spouse_director_salary_yen": 720_000,
                    "corp_resident_tax_equal_levy_yen": 70_000,
                    "corp_annual_maintenance_cost_yen": 0,
                    "shared_ownership_counts_full_units": True,
                },
                "financing_and_ops": {
                    "loan_interest_rate": 0.018,
                    "opex_ratio": 0.18,
                    "default_building_ratio": 0.50,
                    "purchase_cost_ratio": 0.07,
                },
            }
        )

        # 建物割合50%・償却年数20年を明示指定して検算ケースを再現
        result = simulate_property_tax(
            prop,
            profile=profile,
            building_ratio_override=0.50,
            depreciation_years_override=20,
        )

        assert result.mode == "shared_apartment_scheme"
        assert result.depreciation.annual_depreciation_yen == 1_750_000
        assert result.depreciation.depreciation_years == 20

        scheme = result.shared_scheme
        assert scheme is not None
        assert scheme.primary_achieves_business_scale is True
        assert scheme.spouse_achieves_business_scale is True

        # 全体不動産利益: 既存(492,311 + 327,437 = 819,748) + 新規(2,555,000 - 882,000 = 1,673,000) = 2,492,748
        assert abs(scheme.total_pre_deduction_profit_yen - 2_492_748) <= 5_000
        # 法人税は赤字のため均等割 70,000円のみ
        assert scheme.corp_tax_yen == 70_000
        # 本人税額は約 98,963円
        assert abs(scheme.primary_tax_yen - 98_963) <= 1_500
        # 配偶者所得税は0円
        assert scheme.spouse_income_tax_yen == 0
        # 全体実効税率は約 6.78% (住民税少額含めても 7.3% 未満)
        assert 6.0 <= scheme.combined_effective_tax_rate_pct <= 7.5
        # 税＋社保合計実質負担率は約 18.2%〜19.0%
        assert 17.5 <= scheme.combined_tax_and_social_burden_pct <= 20.0
        # 必要自己資金(物件価格+諸費用7%の30%): 7,000万 * 1.07 * 0.30 = 2,247万円
        assert abs(scheme.required_spouse_equity_man - 2247.0) <= 1.0

    def test_old_wooden_apartment_dead_cross_and_financing_warnings(self):
        from package.ml.tax_simulator import simulate_property_tax

        prop = _make_apartment_prop(
            price_yen=50_000_000,
            gross_yield=9.0,
            kouzou="木造",
            chikunengetsu_str="1995年1月",  # 築30年以上 → 4年償却
            tochi_menseki=80.0,
            tatemono_menseki=180.0,
            soukosu=8,
        )
        with (
            patch("package.ml.investment_evaluator.get_average_land_price", return_value=150_000),
            patch(
                "package.ml.investment_evaluator._resolve_spatial_land_price_for_sekisan",
                return_value=150_000,
            ),
            patch(
                "package.ml.investment_evaluator._resolve_sekisan_legal_multiplier",
                return_value=1.0,
            ),
        ):
            result = simulate_property_tax(prop)

        assert result.depreciation.depreciation_years == 4
        # 4年償却終了後の5年目にデッドクロス到達（または償却期間内でも元本返済超過なら早期到達）
        assert result.depreciation.dead_cross_year is not None
        assert result.depreciation.dead_cross_year <= 5
        assert result.shared_scheme is not None
        assert len(result.shared_scheme.financing_warnings) >= 1


class TestSpouseDependentFitMode:
    @pytest.mark.parametrize(
        ("annual_rent_yen", "expected_status"),
        [
            (600_000, "safe"),        # 健保基準利益が余裕で収まる
            (920_000, "borderline"),  # 130万未満だが安全マージン(115万)超え
            (1_200_000, "exceeds"),   # 130万超過
        ],
    )
    def test_mansion_dependent_fit_thresholds(self, annual_rent_yen, expected_status):
        from package.ml.tax_simulator import InvestorTaxProfile, simulate_property_tax

        prop = _make_mansion_prop(
            price_yen=12_000_000,
            annual_rent_yen=annual_rent_yen,
            kanrihi_yen=10_000,
            shuzen_yen=10_000,
        )
        profile = InvestorTaxProfile.from_dict(
            {
                "household": {
                    "spouse_existing_real_estate_profit_yen": 327_437,
                    "spouse_existing_depreciation_yen": 221_682,  # 既存健保基準 = 549,119円
                },
                "social_insurance": {
                    "kenpo_income_limit_yen": 1_300_000,
                    "kenpo_allow_direct_expenses": True,
                    "kenpo_allow_depreciation": False,
                    "kenpo_safety_margin_yen": 150_000,
                },
                "financing_and_ops": {
                    "opex_ratio": 0.18,
                },
            }
        )

        result = simulate_property_tax(prop, profile=profile)
        assert result.mode == "spouse_dependent_fit"
        fit = result.spouse_dependent_fit
        assert fit is not None
        assert fit.existing_kenpo_income_yen == 549_119
        assert fit.status == expected_status
        assert fit.depreciation_excluded_from_kenpo is True


class TestSlackPromptAndViewerApiIntegration:
    def test_slack_and_prompt_formatting_for_apartment_and_mansion(self):
        from package.ml.tax_simulator import (
            format_tax_simulation_prompt_context,
            format_tax_simulation_slack_lines,
            simulate_property_tax,
        )

        apt_sim = simulate_property_tax(_make_apartment_prop(), building_ratio_override=0.50, depreciation_years_override=20)
        slack_apt = format_tax_simulation_slack_lines(apt_sim)
        prompt_apt = format_tax_simulation_prompt_context(apt_sim)
        assert "減価償却" in slack_apt
        assert "実効税率" in slack_apt
        assert "デッドクロス" in prompt_apt

        mansion_sim = simulate_property_tax(_make_mansion_prop())
        slack_mansion = format_tax_simulation_slack_lines(mansion_sim)
        assert "扶養枠" in slack_mansion

    def test_viewer_api_schema_and_simulate_endpoints(self, monkeypatch):
        from routes import viewer_api_routes

        app = Flask(__name__)
        app.register_blueprint(viewer_api_routes.viewer_api_bp)
        monkeypatch.setattr(viewer_api_routes, "_check_viewer_auth", lambda: None)

        client = app.test_client()

        # 1. GET schema
        res_schema = client.get("/api/viewer/tax-profile/schema")
        assert res_schema.status_code == 200
        body = res_schema.get_json()
        assert "schema" in body
        assert "profile" in body
        assert len(body["schema"]["fields"]) >= 15

        # 2. POST simulate with live UI profile override
        res_sim = client.post(
            "/api/viewer/tax-simulate",
            json={
                "property": {
                    "propertyType": "investmentapartment",
                    "price": 70_000_000,
                    "grossYield": 7.5,
                    "kouzou": "RC造",
                    "chikunengetsuStr": "1999年1月",
                    "soukosu": 8,
                    "tochiMenseki": 200.0,
                    "tatemonoMenseki": 250.0,
                    "address": "東京都練馬区光が丘1-1-1",
                },
                "building_ratio_override": 0.50,
                "depreciation_years_override": 20,
                "profile_override": {
                    "household": {
                        "primary_marginal_tax_rate": 0.33483,
                        "primary_existing_units": 2,
                        "primary_existing_real_estate_profit_yen": 492_311,
                        "spouse_existing_units": 2,
                        "spouse_existing_real_estate_profit_yen": 327_437,
                        "spouse_existing_depreciation_yen": 221_682,
                    }
                },
            },
        )
        assert res_sim.status_code == 200
        sim_json = res_sim.get_json()
        assert sim_json["simulation"]["mode"] == "shared_apartment_scheme"
        assert sim_json["simulation"]["shared_scheme"]["corp_tax_yen"] == 70_000

        # 3. Invalid payload returns 400
        res_bad = client.post("/api/viewer/tax-simulate", json={"property": {"price": 0}})
        assert res_bad.status_code == 400

    def test_send_recommendations_and_rag_prompt_include_tax_summary(self):
        from package.ml.report_generator import _build_rag_prompt
        from scripts.ops.send_recommendations import _build_recommendation_msg

        prop = _make_apartment_prop(price_yen=70_000_000, gross_yield=7.5, soukosu=8)
        eval_rec = SimpleNamespace(
            property_type="investmentapartment",
            property_url=prop.pageUrl,
            asking_price=7000,
            first_stage_predicted_price=8200,
            second_stage_predicted_price=8200,
            first_stage_p10_price=7600,
            estimated_sekisan_price=6200,
            expected_gross_yield=7.5,
            expected_net_yield=6.1,
            estimated_annual_rent=5_250_000,
            dcf_theoretical_price=7800,
            cash_flow=120,
            dscr=1.35,
        )

        msg = _build_recommendation_msg(
            eval_rec,
            prop,
            reason="割安テスト",
            p_name=prop.propertyName,
            report_data={"investment_rating": "AA"},
        )
        assert "減価償却(簡便法)" in msg
        assert "30:35:35共有試算" in msg

        prompt = _build_rag_prompt(
            eval_rec,
            prop,
            ptype_jp="一棟アパート",
            asking_price_man=7000,
            address=prop.address,
            access="光が丘駅 徒歩8分",
            matched_kb=[],
            far_slack=10.0,
        )
        assert "減価償却/担保分析" in prompt
        assert "税引後・名義配分試算" in prompt

