"""
UI設定連携型 税引後CF・減価償却・名義配分シミュレーター (Issue #2490)

【設計原則】
1. 100%決定論的・高速・AI不使用（LLM呼び出しゼロ）。
2. 設定駆動・将来UIファースト: 全パラメータを型付き設定モデルとフォームスキーマでSSOT管理。
3. プライバシー保護: 個人固有の所得・資産・健保組合名等はリポジトリへ含めず、
   実行時オーバーライド > 環境変数(INVESTOR_TAX_PROFILE_JSON) > ローカル設定(config/investor_tax_profile.local.json) > 汎用デフォルト の順に読み込む。
"""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from package.ml.investment_evaluator import (
    SekisanBreakdown,
    _extract_pref_and_city,
    calculate_loan_term,
    calculate_pmt,
    calculate_sekisan_breakdown,
    calculate_used_depreciation_years,
    detect_structure_type,
    parse_chikunen,
)

logger = logging.getLogger(__name__)

PROFILE_SCHEMA_VERSION = "1.0.0"
ENV_PROFILE_JSON = "INVESTOR_TAX_PROFILE_JSON"
DEFAULT_LOCAL_CONFIG_REL = Path("config") / "investor_tax_profile.local.json"

MODE_SHARED_APARTMENT = "shared_apartment_scheme"
MODE_SPOUSE_DEPENDENT = "spouse_dependent_fit"

FIT_SAFE = "safe"
FIT_BORDERLINE = "borderline"
FIT_EXCEEDS = "exceeds"

# 所得税 速算表（課税所得上限円, 税率, 控除額円）
_INCOME_TAX_BRACKETS: tuple[tuple[int | None, float, int], ...] = (
    (1_950_000, 0.05, 0),
    (3_300_000, 0.10, 97_500),
    (6_950_000, 0.20, 427_500),
    (9_000_000, 0.23, 636_000),
    (18_000_000, 0.33, 1_536_000),
    (40_000_000, 0.40, 2_796_000),
    (None, 0.45, 4_796_000),
)

_LAND_SEKISAN_WARN_THRESHOLD = 0.50
_MIN_SHARED_SCHEME_UNITS = 4


def _safe_float(val: Any, default: float) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        parsed = float(val)
        return default if (math.isnan(parsed) or math.isinf(parsed)) else parsed
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return round(float(val))
    except (TypeError, ValueError):
        return default


def _safe_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if low in {"true", "1", "yes", "on"}:
            return True
        if low in {"false", "0", "no", "off"}:
            return False
    return default


def _get_attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    val = getattr(obj, name, default)
    if hasattr(val, "_mock_name") or type(val).__name__ in ("MagicMock", "AsyncMock", "Mock"):
        return default
    return val


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


@dataclass(frozen=True, slots=True)
class HouseholdConfig:
    primary_marginal_tax_rate: float = 0.33483
    primary_existing_units: int = 2
    primary_existing_real_estate_profit_yen: int = 0
    primary_blue_deduction_before_yen: int = 0
    spouse_existing_units: int = 2
    spouse_existing_real_estate_profit_yen: int = 0
    spouse_existing_depreciation_yen: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> HouseholdConfig:
        d = data or {}
        defaults = cls()
        return cls(
            primary_marginal_tax_rate=max(
                0.0, min(0.60, _safe_float(d.get("primary_marginal_tax_rate"), defaults.primary_marginal_tax_rate))
            ),
            primary_existing_units=max(0, _safe_int(d.get("primary_existing_units"), defaults.primary_existing_units)),
            primary_existing_real_estate_profit_yen=_safe_int(
                d.get("primary_existing_real_estate_profit_yen"), defaults.primary_existing_real_estate_profit_yen
            ),
            primary_blue_deduction_before_yen=max(
                0, _safe_int(d.get("primary_blue_deduction_before_yen"), defaults.primary_blue_deduction_before_yen)
            ),
            spouse_existing_units=max(0, _safe_int(d.get("spouse_existing_units"), defaults.spouse_existing_units)),
            spouse_existing_real_estate_profit_yen=_safe_int(
                d.get("spouse_existing_real_estate_profit_yen"), defaults.spouse_existing_real_estate_profit_yen
            ),
            spouse_existing_depreciation_yen=max(
                0, _safe_int(d.get("spouse_existing_depreciation_yen"), defaults.spouse_existing_depreciation_yen)
            ),
        )


@dataclass(frozen=True, slots=True)
class SocialInsuranceConfig:
    kenpo_income_limit_yen: int = 1_300_000
    kenpo_allow_direct_expenses: bool = True
    kenpo_allow_depreciation: bool = False
    kenpo_safety_margin_yen: int = 150_000
    micro_corp_social_insurance_annual_yen: int = 285_000
    micro_corp_social_insurance_employee_yen: int = 142_000
    micro_corp_social_insurance_employer_yen: int = 143_000

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SocialInsuranceConfig:
        d = data or {}
        defaults = cls()
        return cls(
            kenpo_income_limit_yen=max(0, _safe_int(d.get("kenpo_income_limit_yen"), defaults.kenpo_income_limit_yen)),
            kenpo_allow_direct_expenses=_safe_bool(
                d.get("kenpo_allow_direct_expenses"), defaults.kenpo_allow_direct_expenses
            ),
            kenpo_allow_depreciation=_safe_bool(d.get("kenpo_allow_depreciation"), defaults.kenpo_allow_depreciation),
            kenpo_safety_margin_yen=max(
                0, _safe_int(d.get("kenpo_safety_margin_yen"), defaults.kenpo_safety_margin_yen)
            ),
            micro_corp_social_insurance_annual_yen=max(
                0,
                _safe_int(
                    d.get("micro_corp_social_insurance_annual_yen"), defaults.micro_corp_social_insurance_annual_yen
                ),
            ),
            micro_corp_social_insurance_employee_yen=max(
                0,
                _safe_int(
                    d.get("micro_corp_social_insurance_employee_yen"),
                    defaults.micro_corp_social_insurance_employee_yen,
                ),
            ),
            micro_corp_social_insurance_employer_yen=max(
                0,
                _safe_int(
                    d.get("micro_corp_social_insurance_employer_yen"),
                    defaults.micro_corp_social_insurance_employer_yen,
                ),
            ),
        )


@dataclass(frozen=True, slots=True)
class AcquisitionSchemeConfig:
    scheme_enabled: bool = True
    spouse_equity_share: float = 0.30
    primary_loan_share: float = 0.35
    corp_loan_share: float = 0.35
    corp_spouse_director_salary_yen: int = 720_000
    corp_resident_tax_equal_levy_yen: int = 70_000
    corp_effective_tax_rate: float = 0.23
    corp_annual_maintenance_cost_yen: int = 20_000
    shared_ownership_counts_full_units: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> AcquisitionSchemeConfig:
        d = data or {}
        defaults = cls()
        s_eq = max(0.0, _safe_float(d.get("spouse_equity_share"), defaults.spouse_equity_share))
        p_ln = max(0.0, _safe_float(d.get("primary_loan_share"), defaults.primary_loan_share))
        c_ln = max(0.0, _safe_float(d.get("corp_loan_share"), defaults.corp_loan_share))
        total = s_eq + p_ln + c_ln
        if total <= 0.0:
            s_eq, p_ln, c_ln = defaults.spouse_equity_share, defaults.primary_loan_share, defaults.corp_loan_share
            total = s_eq + p_ln + c_ln
        return cls(
            scheme_enabled=_safe_bool(d.get("scheme_enabled"), defaults.scheme_enabled),
            spouse_equity_share=round(s_eq / total, 6),
            primary_loan_share=round(p_ln / total, 6),
            corp_loan_share=round(c_ln / total, 6),
            corp_spouse_director_salary_yen=max(
                0, _safe_int(d.get("corp_spouse_director_salary_yen"), defaults.corp_spouse_director_salary_yen)
            ),
            corp_resident_tax_equal_levy_yen=max(
                0, _safe_int(d.get("corp_resident_tax_equal_levy_yen"), defaults.corp_resident_tax_equal_levy_yen)
            ),
            corp_effective_tax_rate=max(
                0.0, min(0.50, _safe_float(d.get("corp_effective_tax_rate"), defaults.corp_effective_tax_rate))
            ),
            corp_annual_maintenance_cost_yen=max(
                0, _safe_int(d.get("corp_annual_maintenance_cost_yen"), defaults.corp_annual_maintenance_cost_yen)
            ),
            shared_ownership_counts_full_units=_safe_bool(
                d.get("shared_ownership_counts_full_units"), defaults.shared_ownership_counts_full_units
            ),
        )


@dataclass(frozen=True, slots=True)
class FinancingAndOpsConfig:
    loan_interest_rate: float = 0.018
    purchase_cost_ratio: float = 0.07
    opex_ratio: float = 0.18
    min_loan_term_years: int = 20
    max_loan_term_years: int = 35
    default_building_ratio: float = 0.50

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> FinancingAndOpsConfig:
        d = data or {}
        defaults = cls()
        min_term = max(1, _safe_int(d.get("min_loan_term_years"), defaults.min_loan_term_years))
        max_term = max(min_term, _safe_int(d.get("max_loan_term_years"), defaults.max_loan_term_years))
        return cls(
            loan_interest_rate=max(
                0.0, min(0.15, _safe_float(d.get("loan_interest_rate"), defaults.loan_interest_rate))
            ),
            purchase_cost_ratio=max(
                0.0, min(0.20, _safe_float(d.get("purchase_cost_ratio"), defaults.purchase_cost_ratio))
            ),
            opex_ratio=max(0.05, min(0.50, _safe_float(d.get("opex_ratio"), defaults.opex_ratio))),
            min_loan_term_years=min_term,
            max_loan_term_years=max_term,
            default_building_ratio=max(
                0.05, min(0.95, _safe_float(d.get("default_building_ratio"), defaults.default_building_ratio))
            ),
        )


@dataclass(frozen=True, slots=True)
class TaxRuleConfig:
    fiscal_year: int = 2026
    basic_deduction_yen: int = 580_000
    resident_basic_deduction_yen: int = 430_000
    salary_income_deduction_min_yen: int = 650_000
    blue_return_business_deduction_yen: int = 650_000
    blue_return_non_business_deduction_yen: int = 100_000
    business_scale_units_threshold: int = 10
    kodate_unit_equivalent: int = 2
    resident_tax_rate: float = 0.10
    resident_tax_equal_levy_yen: int = 5_000
    resident_tax_exempt_income_yen: int = 450_000
    reconstruction_surtax_multiplier: float = 1.021

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> TaxRuleConfig:
        d = data or {}
        defaults = cls()
        return cls(
            fiscal_year=_safe_int(d.get("fiscal_year"), defaults.fiscal_year),
            basic_deduction_yen=max(0, _safe_int(d.get("basic_deduction_yen"), defaults.basic_deduction_yen)),
            resident_basic_deduction_yen=max(
                0, _safe_int(d.get("resident_basic_deduction_yen"), defaults.resident_basic_deduction_yen)
            ),
            salary_income_deduction_min_yen=max(
                0, _safe_int(d.get("salary_income_deduction_min_yen"), defaults.salary_income_deduction_min_yen)
            ),
            blue_return_business_deduction_yen=max(
                0, _safe_int(d.get("blue_return_business_deduction_yen"), defaults.blue_return_business_deduction_yen)
            ),
            blue_return_non_business_deduction_yen=max(
                0,
                _safe_int(
                    d.get("blue_return_non_business_deduction_yen"), defaults.blue_return_non_business_deduction_yen
                ),
            ),
            business_scale_units_threshold=max(
                1, _safe_int(d.get("business_scale_units_threshold"), defaults.business_scale_units_threshold)
            ),
            kodate_unit_equivalent=max(
                1, _safe_int(d.get("kodate_unit_equivalent"), defaults.kodate_unit_equivalent)
            ),
            resident_tax_rate=max(0.0, min(0.30, _safe_float(d.get("resident_tax_rate"), defaults.resident_tax_rate))),
            resident_tax_equal_levy_yen=max(
                0, _safe_int(d.get("resident_tax_equal_levy_yen"), defaults.resident_tax_equal_levy_yen)
            ),
            resident_tax_exempt_income_yen=max(
                0, _safe_int(d.get("resident_tax_exempt_income_yen"), defaults.resident_tax_exempt_income_yen)
            ),
            reconstruction_surtax_multiplier=max(
                1.0,
                min(1.10, _safe_float(d.get("reconstruction_surtax_multiplier"), defaults.reconstruction_surtax_multiplier)),
            ),
        )


@dataclass(frozen=True, slots=True)
class InvestorTaxProfile:
    household: HouseholdConfig = field(default_factory=HouseholdConfig)
    social_insurance: SocialInsuranceConfig = field(default_factory=SocialInsuranceConfig)
    acquisition_scheme: AcquisitionSchemeConfig = field(default_factory=AcquisitionSchemeConfig)
    financing_and_ops: FinancingAndOpsConfig = field(default_factory=FinancingAndOpsConfig)
    tax_rules: TaxRuleConfig = field(default_factory=TaxRuleConfig)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> InvestorTaxProfile:
        d = data or {}
        return cls(
            household=HouseholdConfig.from_dict(d.get("household")),
            social_insurance=SocialInsuranceConfig.from_dict(d.get("social_insurance")),
            acquisition_scheme=AcquisitionSchemeConfig.from_dict(d.get("acquisition_scheme")),
            financing_and_ops=FinancingAndOpsConfig.from_dict(d.get("financing_and_ops")),
            tax_rules=TaxRuleConfig.from_dict(d.get("tax_rules")),
        )


def _default_local_config_path() -> Path:
    repo_root = Path(__file__).resolve().parents[4]
    return repo_root / DEFAULT_LOCAL_CONFIG_REL


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to load investor tax profile from %s: %s", path, exc)
        return {}


def load_investor_tax_profile(
    *,
    override: dict[str, Any] | None = None,
    config_path: str | Path | None = None,
) -> InvestorTaxProfile:
    """
    優先順位: override (UI/API) > ENV(INVESTOR_TAX_PROFILE_JSON) > ローカルJSON > デフォルト値
    """
    merged = InvestorTaxProfile().to_dict()

    path_obj = Path(config_path) if config_path is not None else _default_local_config_path()
    file_cfg = _read_json_file(path_obj)
    if file_cfg:
        merged = _deep_merge(merged, file_cfg)

    env_raw = os.getenv(ENV_PROFILE_JSON, "").strip()
    if env_raw:
        try:
            env_cfg = json.loads(env_raw)
            if isinstance(env_cfg, dict):
                merged = _deep_merge(merged, env_cfg)
        except json.JSONDecodeError as exc:
            logger.warning("Invalid JSON in %s: %s", ENV_PROFILE_JSON, exc)

    if override and isinstance(override, dict):
        merged = _deep_merge(merged, override)

    return InvestorTaxProfile.from_dict(merged)


GROUP_HOUSEHOLD = "household"
GROUP_SOCIAL_INSURANCE = "social_insurance"
GROUP_ACQUISITION_SCHEME = "acquisition_scheme"
GROUP_FINANCING_AND_OPS = "financing_and_ops"
GROUP_TAX_RULES = "tax_rules"

INPUT_PERCENT = "percent"
INPUT_INTEGER = "integer"
INPUT_CURRENCY = "currency"
INPUT_BOOLEAN = "boolean"


def get_investor_tax_profile_schema() -> dict[str, Any]:
    """将来の管理画面（設定フォーム・バリデーション）用メタデータ定義 (SSOT)。"""
    defaults = InvestorTaxProfile()
    groups = [
        {"id": GROUP_HOUSEHOLD, "label_ja": "世帯・既存ポートフォリオ", "description": "本人および配偶者の既存保有室数・利益・限界税率"},
        {"id": GROUP_SOCIAL_INSURANCE, "label_ja": "社会保険・健保扶養基準", "description": "健康保険組合の扶養判定ルールとマイクロ法人社会保険料"},
        {"id": GROUP_ACQUISITION_SCHEME, "label_ja": "名義配分・マイクロ法人スキーム", "description": "共有持分割合・役員報酬・法人維持コスト"},
        {"id": GROUP_FINANCING_AND_OPS, "label_ja": "融資・運営前提", "description": "想定金利・購入諸費用・運営経費率・建物割合デフォルト"},
        {"id": GROUP_TAX_RULES, "label_ja": "税制ルール（年度基準）", "description": "基礎控除・給与所得控除・青色申告特別控除・5棟10室基準"},
    ]

    def _f(
        name: str,
        group: str,
        label_ja: str,
        input_type: str,
        default: Any,
        *,
        unit: str = "",
        min_val: float | None = None,
        max_val: float | None = None,
        step: float | None = None,
        description: str = "",
    ) -> dict[str, Any]:
        return {
            "key": f"{group}.{name}",
            "group": group,
            "label_ja": label_ja,
            "input_type": input_type,
            "unit": unit,
            "min": min_val,
            "max": max_val,
            "step": step,
            "default": default,
            "description": description,
        }

    h = defaults.household
    s = defaults.social_insurance
    a = defaults.acquisition_scheme
    f = defaults.financing_and_ops
    t = defaults.tax_rules

    fields = [
        _f("primary_marginal_tax_rate", GROUP_HOUSEHOLD, "本人 限界税率（所得＋復興＋住民）", INPUT_PERCENT, h.primary_marginal_tax_rate, unit="%", min_val=0.0, max_val=0.60, step=0.001),
        _f("primary_existing_units", GROUP_HOUSEHOLD, "本人 既存保有室数（戸建ては2室換算）", INPUT_INTEGER, h.primary_existing_units, unit="室", min_val=0, max_val=200, step=1),
        _f("primary_existing_real_estate_profit_yen", GROUP_HOUSEHOLD, "本人 既存不動産利益（青色控除前）", INPUT_CURRENCY, h.primary_existing_real_estate_profit_yen, unit="円", min_val=-10_000_000, max_val=100_000_000, step=10_000),
        _f("primary_blue_deduction_before_yen", GROUP_HOUSEHOLD, "本人 現在の青色申告特別控除額", INPUT_CURRENCY, h.primary_blue_deduction_before_yen, unit="円", min_val=0, max_val=650_000, step=50_000),
        _f("spouse_existing_units", GROUP_HOUSEHOLD, "配偶者 既存保有室数", INPUT_INTEGER, h.spouse_existing_units, unit="室", min_val=0, max_val=200, step=1),
        _f("spouse_existing_real_estate_profit_yen", GROUP_HOUSEHOLD, "配偶者 既存不動産利益（青色控除前）", INPUT_CURRENCY, h.spouse_existing_real_estate_profit_yen, unit="円", min_val=-10_000_000, max_val=100_000_000, step=10_000),
        _f("spouse_existing_depreciation_yen", GROUP_HOUSEHOLD, "配偶者 既存減価償却費（健保加算用）", INPUT_CURRENCY, h.spouse_existing_depreciation_yen, unit="円", min_val=0, max_val=50_000_000, step=10_000),
        _f("kenpo_income_limit_yen", GROUP_SOCIAL_INSURANCE, "健保 扶養認定上限額", INPUT_CURRENCY, s.kenpo_income_limit_yen, unit="円", min_val=0, max_val=3_000_000, step=10_000),
        _f("kenpo_allow_direct_expenses", GROUP_SOCIAL_INSURANCE, "健保判定で直接現金経費の控除を認める", INPUT_BOOLEAN, s.kenpo_allow_direct_expenses),
        _f("kenpo_allow_depreciation", GROUP_SOCIAL_INSURANCE, "健保判定で減価償却費の控除を認める", INPUT_BOOLEAN, s.kenpo_allow_depreciation),
        _f("kenpo_safety_margin_yen", GROUP_SOCIAL_INSURANCE, "修繕費ゼロ年バッファ（安全マージン）", INPUT_CURRENCY, s.kenpo_safety_margin_yen, unit="円", min_val=0, max_val=500_000, step=10_000),
        _f("micro_corp_social_insurance_annual_yen", GROUP_SOCIAL_INSURANCE, "マイクロ法人 社会保険料（労使合計・年額）", INPUT_CURRENCY, s.micro_corp_social_insurance_annual_yen, unit="円", min_val=0, max_val=2_000_000, step=5_000),
        _f("micro_corp_social_insurance_employee_yen", GROUP_SOCIAL_INSURANCE, "うち本人負担分（所得控除）", INPUT_CURRENCY, s.micro_corp_social_insurance_employee_yen, unit="円", min_val=0, max_val=1_000_000, step=5_000),
        _f("micro_corp_social_insurance_employer_yen", GROUP_SOCIAL_INSURANCE, "うち法人負担分（損金算入）", INPUT_CURRENCY, s.micro_corp_social_insurance_employer_yen, unit="円", min_val=0, max_val=1_000_000, step=5_000),
        _f("scheme_enabled", GROUP_ACQUISITION_SCHEME, "3者共有＋マイクロ法人スキーム試算を有効化", INPUT_BOOLEAN, a.scheme_enabled),
        _f("spouse_equity_share", GROUP_ACQUISITION_SCHEME, "配偶者 自己資金持分割合", INPUT_PERCENT, a.spouse_equity_share, unit="%", min_val=0.0, max_val=1.0, step=0.05),
        _f("primary_loan_share", GROUP_ACQUISITION_SCHEME, "本人 融資持分割合", INPUT_PERCENT, a.primary_loan_share, unit="%", min_val=0.0, max_val=1.0, step=0.05),
        _f("corp_loan_share", GROUP_ACQUISITION_SCHEME, "マイクロ法人 融資持分割合", INPUT_PERCENT, a.corp_loan_share, unit="%", min_val=0.0, max_val=1.0, step=0.05),
        _f("corp_spouse_director_salary_yen", GROUP_ACQUISITION_SCHEME, "配偶者 役員報酬（年額）", INPUT_CURRENCY, a.corp_spouse_director_salary_yen, unit="円", min_val=0, max_val=5_000_000, step=60_000),
        _f("corp_resident_tax_equal_levy_yen", GROUP_ACQUISITION_SCHEME, "法人住民税 均等割", INPUT_CURRENCY, a.corp_resident_tax_equal_levy_yen, unit="円", min_val=0, max_val=500_000, step=10_000),
        _f("corp_effective_tax_rate", GROUP_ACQUISITION_SCHEME, "法人実効税率（所得800万円以下）", INPUT_PERCENT, a.corp_effective_tax_rate, unit="%", min_val=0.0, max_val=0.50, step=0.01),
        _f("corp_annual_maintenance_cost_yen", GROUP_ACQUISITION_SCHEME, "法人年間維持費（会計ソフト・顧問料等）", INPUT_CURRENCY, a.corp_annual_maintenance_cost_yen, unit="円", min_val=0, max_val=1_000_000, step=10_000),
        _f("shared_ownership_counts_full_units", GROUP_ACQUISITION_SCHEME, "共有持分で全室数を5棟10室カウントする（通説）", INPUT_BOOLEAN, a.shared_ownership_counts_full_units),
        _f("loan_interest_rate", GROUP_FINANCING_AND_OPS, "想定融資金利", INPUT_PERCENT, f.loan_interest_rate, unit="%", min_val=0.0, max_val=0.15, step=0.001),
        _f("purchase_cost_ratio", GROUP_FINANCING_AND_OPS, "購入諸費用率", INPUT_PERCENT, f.purchase_cost_ratio, unit="%", min_val=0.0, max_val=0.20, step=0.01),
        _f("opex_ratio", GROUP_FINANCING_AND_OPS, "標準運営経費率（管理・固都税・修繕）", INPUT_PERCENT, f.opex_ratio, unit="%", min_val=0.05, max_val=0.50, step=0.01),
        _f("min_loan_term_years", GROUP_FINANCING_AND_OPS, "想定融資期間 下限", INPUT_INTEGER, f.min_loan_term_years, unit="年", min_val=1, max_val=35, step=1),
        _f("max_loan_term_years", GROUP_FINANCING_AND_OPS, "想定融資期間 上限", INPUT_INTEGER, f.max_loan_term_years, unit="年", min_val=1, max_val=45, step=1),
        _f("default_building_ratio", GROUP_FINANCING_AND_OPS, "建物割合デフォルト（積算内訳不明時）", INPUT_PERCENT, f.default_building_ratio, unit="%", min_val=0.05, max_val=0.95, step=0.05),
        _f("fiscal_year", GROUP_TAX_RULES, "適用税制年度", INPUT_INTEGER, t.fiscal_year, unit="年", min_val=2024, max_val=2035, step=1),
        _f("basic_deduction_yen", GROUP_TAX_RULES, "所得税 基礎控除", INPUT_CURRENCY, t.basic_deduction_yen, unit="円", min_val=0, max_val=2_000_000, step=10_000),
        _f("salary_income_deduction_min_yen", GROUP_TAX_RULES, "給与所得控除 最低保障額", INPUT_CURRENCY, t.salary_income_deduction_min_yen, unit="円", min_val=0, max_val=2_000_000, step=10_000),
        _f("blue_return_business_deduction_yen", GROUP_TAX_RULES, "青色申告特別控除（5棟10室・e-Tax）", INPUT_CURRENCY, t.blue_return_business_deduction_yen, unit="円", min_val=0, max_val=1_000_000, step=50_000),
        _f("blue_return_non_business_deduction_yen", GROUP_TAX_RULES, "青色申告特別控除（非事業的規模）", INPUT_CURRENCY, t.blue_return_non_business_deduction_yen, unit="円", min_val=0, max_val=650_000, step=50_000),
        _f("business_scale_units_threshold", GROUP_TAX_RULES, "事業的規模 室数基準（5棟10室）", INPUT_INTEGER, t.business_scale_units_threshold, unit="室", min_val=1, max_val=50, step=1),
    ]

    return {
        "version": PROFILE_SCHEMA_VERSION,
        "groups": groups,
        "fields": fields,
    }


@dataclass(frozen=True, slots=True)
class DepreciationSummary:
    struct_type: str
    age: int
    lifespan: int
    building_ratio: float
    land_sekisan_ratio: float
    building_cost_yen: int
    depreciation_years: int
    annual_depreciation_yen: int
    loan_term_years: int
    dead_cross_year: int | None


@dataclass(frozen=True, slots=True)
class SharedSchemeTaxResult:
    required_spouse_equity_man: float
    primary_loan_man: float
    corp_loan_man: float
    primary_achieves_business_scale: bool
    spouse_achieves_business_scale: bool
    total_pre_deduction_profit_yen: int
    spouse_profit_yen: int
    primary_profit_yen: int
    corp_profit_yen: int
    spouse_income_tax_yen: int
    spouse_resident_tax_yen: int
    primary_tax_yen: int
    corp_tax_yen: int
    total_tax_yen: int
    combined_effective_tax_rate_pct: float
    marginal_effective_tax_rate_pct: float
    combined_tax_and_social_burden_pct: float
    post_tax_net_cashflow_man: float
    post_depreciation_net_cashflow_man: float
    financing_warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SpouseDependentFitResult:
    property_gross_rent_yen: int
    property_direct_expenses_yen: int
    property_kenpo_profit_yen: int
    existing_kenpo_income_yen: int
    projected_kenpo_income_yen: int
    kenpo_limit_yen: int
    safe_ceiling_yen: int
    remaining_before_limit_yen: int
    remaining_before_safe_yen: int
    depreciation_excluded_from_kenpo: bool
    status: str  # "safe" | "borderline" | "exceeds"


@dataclass(frozen=True, slots=True)
class PropertyTaxSimulationResult:
    mode: str
    asking_price_man: float
    annual_rent_yen: int
    annual_noi_yen: int
    depreciation: DepreciationSummary
    shared_scheme: SharedSchemeTaxResult | None = None
    spouse_dependent_fit: SpouseDependentFitResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _calc_progressive_income_tax_yen(taxable_income_yen: int, rules: TaxRuleConfig) -> int:
    rounded = (max(0, int(taxable_income_yen)) // 1000) * 1000
    if rounded <= 0:
        return 0
    for limit, rate, deduction in _INCOME_TAX_BRACKETS:
        if limit is None or rounded <= limit:
            base_tax = max(0.0, rounded * rate - deduction)
            return math.floor(base_tax * rules.reconstruction_surtax_multiplier)
    return 0


def _find_dead_cross_year(
    loan_principal_yen: float,
    annual_rate: float,
    loan_term_years: int,
    annual_depreciation_yen: int,
    depreciation_years: int,
) -> int | None:
    """元利均等返済の年間元本返済額が減価償却費を上回る最初の年（1始まり）を返す。"""
    if loan_principal_yen <= 0.0 or loan_term_years <= 0:
        return None
    monthly_rate = annual_rate / 12.0
    total_months = loan_term_years * 12
    if monthly_rate <= 0.0:
        monthly_payment = loan_principal_yen / total_months
    else:
        factor = math.pow(1.0 + monthly_rate, total_months)
        monthly_payment = loan_principal_yen * (monthly_rate * factor) / (factor - 1.0)

    balance = loan_principal_yen
    for year in range(1, loan_term_years + 1):
        principal_year = 0.0
        for _ in range(12):
            if balance <= 0.0:
                break
            interest = balance * monthly_rate
            principal = min(balance, max(0.0, monthly_payment - interest))
            balance -= principal
            principal_year += principal
        dep_year = float(annual_depreciation_yen) if year <= depreciation_years else 0.0
        if principal_year > dep_year:
            return year
    return None


def _resolve_asking_price_man(property_obj: Any, asking_price_man: float | None) -> float:
    if asking_price_man is not None and asking_price_man > 0:
        return float(asking_price_man)
    raw = _safe_float(_get_attr(property_obj, "price", 0.0), 0.0)
    if raw <= 0.0:
        return 0.0
    return raw / 10_000.0 if raw >= 100_000.0 else raw


def _resolve_annual_rent_yen(
    property_obj: Any,
    asking_price_man: float,
    annual_rent_man: float | None,
    eval_rec: Any,
) -> int:
    if annual_rent_man is not None and annual_rent_man > 0:
        return round(annual_rent_man * 10_000.0)

    raw_rent = _safe_float(_get_attr(property_obj, "annualRent", 0.0), 0.0)
    if raw_rent > 0.0:
        return round(raw_rent if raw_rent >= 100_000.0 else raw_rent * 10_000.0)

    eval_rent = _safe_float(_get_attr(eval_rec, "estimated_annual_rent", 0.0), 0.0) if eval_rec is not None else 0.0
    if eval_rent > 0.0:
        return round(eval_rent)

    gross_yield = _safe_float(_get_attr(property_obj, "grossYield", 0.0), 0.0)
    if gross_yield > 0.0 and asking_price_man > 0.0:
        return round(asking_price_man * 10_000.0 * (gross_yield / 100.0))

    return round(asking_price_man * 10_000.0 * 0.07) if asking_price_man > 0.0 else 0


def _resolve_units_for_tax(property_obj: Any, profile: InvestorTaxProfile) -> int:
    for attr in ("soukosu", "total_units", "totalUnits"):
        val = _safe_int(_get_attr(property_obj, attr, 0), 0)
        if val > 0:
            return val
    ptype = str(_get_attr(property_obj, "propertyType", "") or "").lower().replace("_", "")
    if "kodate" in ptype:
        return profile.tax_rules.kodate_unit_equivalent
    return 1


def _is_shared_apartment_mode(property_obj: Any, eval_rec: Any, units: int, profile: InvestorTaxProfile) -> bool:
    if not profile.acquisition_scheme.scheme_enabled:
        return False
    raw_ptype = (
        str(_get_attr(property_obj, "propertyType", "") or "")
        or str(_get_attr(eval_rec, "property_type", "") or "")
    ).lower().replace("_", "")
    if "kodate" in raw_ptype or raw_ptype in ("mansion", "tochi"):
        return False
    if any(k in raw_ptype for k in ("apartment", "building")):
        return True
    return units >= _MIN_SHARED_SCHEME_UNITS


_LIFESPAN_BY_STRUCTURE: dict[str, int] = {
    "RC": 47,
    "SRC": 47,
    "S": 34,
    "W": 22,
}


def _try_calculate_sekisan_breakdown(property_obj: Any) -> SekisanBreakdown | None:
    address = str(_get_attr(property_obj, "address", "") or "")
    pref, city = _extract_pref_and_city(address)
    try:
        return calculate_sekisan_breakdown(property_obj, pref, city)
    except Exception:  # noqa: BLE001
        return None


def _resolve_structure_and_ratios(
    property_obj: Any,
    asking_price_man: float,
    breakdown: SekisanBreakdown | None,
    default_building_ratio: float,
) -> tuple[str, int, int, float, float]:
    if breakdown is not None:
        est_ratio = breakdown.building_ratio if breakdown.building_ratio > 0.0 else default_building_ratio
        land_ratio = (breakdown.land_value_man / asking_price_man) if asking_price_man > 0 else 0.0
        return breakdown.struct_type, breakdown.age, breakdown.lifespan, est_ratio, land_ratio

    struct_type = detect_structure_type(str(_get_attr(property_obj, "kouzou", "") or ""))
    age = parse_chikunen(
        _get_attr(property_obj, "chikunengetsu", None) or _get_attr(property_obj, "chikunengetsuStr", "")
    )
    lifespan = _LIFESPAN_BY_STRUCTURE.get(struct_type, 22)
    return struct_type, age, lifespan, default_building_ratio, 0.0


def _compute_sekisan_and_depreciation(
    property_obj: Any,
    asking_price_man: float,
    profile: InvestorTaxProfile,
    *,
    building_ratio_override: float | None = None,
    depreciation_years_override: int | None = None,
) -> tuple[SekisanBreakdown | None, DepreciationSummary]:
    breakdown = _try_calculate_sekisan_breakdown(property_obj)
    struct_type, age, lifespan, est_ratio, land_sekisan_ratio = _resolve_structure_and_ratios(
        property_obj,
        asking_price_man,
        breakdown,
        profile.financing_and_ops.default_building_ratio,
    )

    building_ratio = (
        max(0.0, min(1.0, float(building_ratio_override)))
        if building_ratio_override is not None
        else est_ratio
    )
    dep_years = (
        max(1, int(depreciation_years_override))
        if depreciation_years_override is not None
        else calculate_used_depreciation_years(struct_type, age)
    )

    building_cost_yen = round(asking_price_man * 10_000.0 * building_ratio)
    annual_dep_yen = round(building_cost_yen / dep_years) if dep_years > 0 else 0

    raw_term = calculate_loan_term(struct_type, age)
    loan_term = max(
        profile.financing_and_ops.min_loan_term_years,
        min(profile.financing_and_ops.max_loan_term_years, raw_term),
    )

    loan_ratio = profile.acquisition_scheme.primary_loan_share + profile.acquisition_scheme.corp_loan_share
    total_loan_yen = asking_price_man * 10_000.0 * loan_ratio
    dead_cross_year = _find_dead_cross_year(
        total_loan_yen,
        profile.financing_and_ops.loan_interest_rate,
        loan_term,
        annual_dep_yen,
        dep_years,
    )

    summary = DepreciationSummary(
        struct_type=struct_type,
        age=age,
        lifespan=lifespan,
        building_ratio=round(building_ratio, 4),
        land_sekisan_ratio=round(land_sekisan_ratio, 4),
        building_cost_yen=building_cost_yen,
        depreciation_years=dep_years,
        annual_depreciation_yen=annual_dep_yen,
        loan_term_years=loan_term,
        dead_cross_year=dead_cross_year,
    )
    return breakdown, summary


def _calc_spouse_taxes(
    spouse_re_profit_yen: int,
    achieves_business_scale: bool,
    profile: InvestorTaxProfile,
) -> tuple[int, int]:
    rules = profile.tax_rules
    blue_ded = (
        rules.blue_return_business_deduction_yen
        if achieves_business_scale
        else rules.blue_return_non_business_deduction_yen
    )
    re_income = max(0, spouse_re_profit_yen - min(max(0, spouse_re_profit_yen), blue_ded))
    salary_income = max(
        0,
        profile.acquisition_scheme.corp_spouse_director_salary_yen - rules.salary_income_deduction_min_yen,
    )
    total_income = re_income + salary_income
    emp_si = profile.social_insurance.micro_corp_social_insurance_employee_yen

    income_taxable = max(0, total_income - rules.basic_deduction_yen - emp_si)
    income_tax = _calc_progressive_income_tax_yen(income_taxable, rules)

    if total_income <= rules.resident_tax_exempt_income_yen:
        resident_tax = 0
    else:
        res_taxable = max(0, total_income - rules.resident_basic_deduction_yen - emp_si)
        resident_tax = round(res_taxable * rules.resident_tax_rate) + rules.resident_tax_equal_levy_yen
    return income_tax, resident_tax


def _build_financing_warnings(dep: DepreciationSummary, units: int, profile: InvestorTaxProfile) -> tuple[str, ...]:
    warnings: list[str] = []
    if dep.age >= dep.lifespan:
        warnings.append(f"法定耐用年数超過({dep.struct_type}・築{dep.age}年): 共有/法人融資期間が短くなる可能性")
    if 0.0 < dep.land_sekisan_ratio < _LAND_SEKISAN_WARN_THRESHOLD:
        warnings.append(f"土地積算比率低め({dep.land_sekisan_ratio * 100:.0f}%): 3者共有・連帯債務の担保評価に注意")
    if units < profile.tax_rules.business_scale_units_threshold - profile.household.primary_existing_units:
        warnings.append(f"新規{units}室では5棟10室基準({profile.tax_rules.business_scale_units_threshold}室)に未達")
    return tuple(warnings)


def _simulate_shared_apartment_scheme(
    asking_price_man: float,
    annual_noi_yen: int,
    units: int,
    dep: DepreciationSummary,
    profile: InvestorTaxProfile,
) -> SharedSchemeTaxResult:
    scheme = profile.acquisition_scheme
    hh = profile.household
    fin = profile.financing_and_ops
    rules = profile.tax_rules
    si = profile.social_insurance

    price_yen = asking_price_man * 10_000.0
    total_acquisition_man = asking_price_man * (1.0 + fin.purchase_cost_ratio)
    required_spouse_equity_man = round(total_acquisition_man * scheme.spouse_equity_share, 1)

    primary_loan_yen = price_yen * scheme.primary_loan_share
    corp_loan_yen = price_yen * scheme.corp_loan_share
    primary_interest_yen = round(primary_loan_yen * fin.loan_interest_rate)
    corp_interest_yen = round(corp_loan_yen * fin.loan_interest_rate)

    new_pre_interest_profit = annual_noi_yen - dep.annual_depreciation_yen
    new_spouse_profit = round(new_pre_interest_profit * scheme.spouse_equity_share)
    new_primary_profit = round(new_pre_interest_profit * scheme.primary_loan_share) - primary_interest_yen
    new_corp_profit = round(new_pre_interest_profit * scheme.corp_loan_share) - corp_interest_yen

    added_units_primary = (
        units if scheme.shared_ownership_counts_full_units else round(units * scheme.primary_loan_share)
    )
    added_units_spouse = (
        units if scheme.shared_ownership_counts_full_units else round(units * scheme.spouse_equity_share)
    )
    primary_business = (hh.primary_existing_units + added_units_primary) >= rules.business_scale_units_threshold
    spouse_business = (hh.spouse_existing_units + added_units_spouse) >= rules.business_scale_units_threshold

    spouse_profit = hh.spouse_existing_real_estate_profit_yen + new_spouse_profit
    primary_profit = hh.primary_existing_real_estate_profit_yen + new_primary_profit
    corp_profit = new_corp_profit
    total_profit = spouse_profit + primary_profit + corp_profit

    spouse_income_tax, spouse_resident_tax = _calc_spouse_taxes(spouse_profit, spouse_business, profile)

    primary_blue = (
        rules.blue_return_business_deduction_yen
        if primary_business
        else max(hh.primary_blue_deduction_before_yen, 0)
    )
    primary_taxable = max(0, primary_profit - min(max(0, primary_profit), primary_blue))
    primary_tax = round(primary_taxable * hh.primary_marginal_tax_rate)

    corp_taxable = (
        corp_profit
        - scheme.corp_spouse_director_salary_yen
        - si.micro_corp_social_insurance_employer_yen
        - scheme.corp_annual_maintenance_cost_yen
    )
    corp_tax = scheme.corp_resident_tax_equal_levy_yen + (
        round(corp_taxable * scheme.corp_effective_tax_rate) if corp_taxable > 0 else 0
    )

    total_tax = spouse_income_tax + spouse_resident_tax + primary_tax + corp_tax
    eff_rate = (total_tax / total_profit * 100.0) if total_profit > 0 else 0.0
    total_burden_rate = (
        (total_tax + si.micro_corp_social_insurance_annual_yen) / total_profit * 100.0 if total_profit > 0 else 0.0
    )

    # 購入前税額との差分から限界実効税率を算出
    before_primary_taxable = max(0, hh.primary_existing_real_estate_profit_yen - hh.primary_blue_deduction_before_yen)
    before_primary_tax = round(before_primary_taxable * hh.primary_marginal_tax_rate)
    delta_profit = new_spouse_profit + new_primary_profit + new_corp_profit
    delta_tax = total_tax - before_primary_tax
    marginal_rate = (delta_tax / delta_profit * 100.0) if delta_profit > 0 else 0.0

    # 年間元利均等返済（夫＋法人）
    total_pmt_yen = calculate_pmt(primary_loan_yen + corp_loan_yen, fin.loan_interest_rate, dep.loan_term_years)
    fixed_corp_outflow = si.micro_corp_social_insurance_annual_yen + scheme.corp_annual_maintenance_cost_yen
    post_tax_cf_yen = annual_noi_yen - total_pmt_yen - delta_tax - fixed_corp_outflow

    # 減価償却終了後の概算手残りCF（償却費消滅分の追加税額を差し引く）
    post_dep_extra_tax = round(
            dep.annual_depreciation_yen
            * (
                scheme.primary_loan_share * hh.primary_marginal_tax_rate
                + scheme.corp_loan_share * scheme.corp_effective_tax_rate
                + scheme.spouse_equity_share * 0.15
            )
        )
    post_dep_cf_yen = post_tax_cf_yen - post_dep_extra_tax

    return SharedSchemeTaxResult(
        required_spouse_equity_man=required_spouse_equity_man,
        primary_loan_man=round(primary_loan_yen / 10_000.0, 1),
        corp_loan_man=round(corp_loan_yen / 10_000.0, 1),
        primary_achieves_business_scale=primary_business,
        spouse_achieves_business_scale=spouse_business,
        total_pre_deduction_profit_yen=total_profit,
        spouse_profit_yen=spouse_profit,
        primary_profit_yen=primary_profit,
        corp_profit_yen=corp_profit,
        spouse_income_tax_yen=spouse_income_tax,
        spouse_resident_tax_yen=spouse_resident_tax,
        primary_tax_yen=primary_tax,
        corp_tax_yen=corp_tax,
        total_tax_yen=total_tax,
        combined_effective_tax_rate_pct=round(eff_rate, 2),
        marginal_effective_tax_rate_pct=round(marginal_rate, 2),
        combined_tax_and_social_burden_pct=round(total_burden_rate, 2),
        post_tax_net_cashflow_man=round(post_tax_cf_yen / 10_000.0, 1),
        post_depreciation_net_cashflow_man=round(post_dep_cf_yen / 10_000.0, 1),
        financing_warnings=_build_financing_warnings(dep, units, profile),
    )


def _simulate_spouse_dependent_fit(
    property_obj: Any,
    annual_rent_yen: int,
    dep: DepreciationSummary,
    profile: InvestorTaxProfile,
) -> SpouseDependentFitResult:
    hh = profile.household
    si = profile.social_insurance
    fin = profile.financing_and_ops

    kanrihi = max(0.0, _safe_float(_get_attr(property_obj, "kanrihi", 0.0), 0.0))
    shuzen = max(0.0, _safe_float(_get_attr(property_obj, "shuzenTsumitatekin", 0.0), 0.0))
    explicit_annual_fees = round((kanrihi + shuzen) * 12.0)
    estimated_opex = round(annual_rent_yen * fin.opex_ratio)
    direct_expenses = max(explicit_annual_fees, estimated_opex) if si.kenpo_allow_direct_expenses else 0

    dep_deduction = dep.annual_depreciation_yen if si.kenpo_allow_depreciation else 0
    prop_kenpo_profit = max(0, annual_rent_yen - direct_expenses - dep_deduction)

    existing_kenpo = hh.spouse_existing_real_estate_profit_yen + (
        0 if si.kenpo_allow_depreciation else hh.spouse_existing_depreciation_yen
    )
    projected_kenpo = existing_kenpo + prop_kenpo_profit
    safe_ceiling = max(0, si.kenpo_income_limit_yen - si.kenpo_safety_margin_yen)

    if projected_kenpo >= si.kenpo_income_limit_yen:
        status = FIT_EXCEEDS
    elif projected_kenpo >= safe_ceiling:
        status = FIT_BORDERLINE
    else:
        status = FIT_SAFE

    return SpouseDependentFitResult(
        property_gross_rent_yen=annual_rent_yen,
        property_direct_expenses_yen=direct_expenses,
        property_kenpo_profit_yen=prop_kenpo_profit,
        existing_kenpo_income_yen=existing_kenpo,
        projected_kenpo_income_yen=projected_kenpo,
        kenpo_limit_yen=si.kenpo_income_limit_yen,
        safe_ceiling_yen=safe_ceiling,
        remaining_before_limit_yen=si.kenpo_income_limit_yen - projected_kenpo,
        remaining_before_safe_yen=safe_ceiling - projected_kenpo,
        depreciation_excluded_from_kenpo=not si.kenpo_allow_depreciation,
        status=status,
    )


def simulate_property_tax(
    property_obj: Any,
    *,
    asking_price_man: float | None = None,
    annual_rent_man: float | None = None,
    eval_rec: Any = None,
    profile: InvestorTaxProfile | None = None,
    profile_override: dict[str, Any] | None = None,
    building_ratio_override: float | None = None,
    depreciation_years_override: int | None = None,
) -> PropertyTaxSimulationResult:
    """物件に対する税引後CF・減価償却・名義配分/扶養枠シミュレーションを実行する。"""
    active_profile = profile or load_investor_tax_profile(override=profile_override)
    price_man = _resolve_asking_price_man(property_obj, asking_price_man)
    annual_rent_yen = _resolve_annual_rent_yen(property_obj, price_man, annual_rent_man, eval_rec)
    annual_noi_yen = round(annual_rent_yen * (1.0 - active_profile.financing_and_ops.opex_ratio))
    units = _resolve_units_for_tax(property_obj, active_profile)

    _, dep = _compute_sekisan_and_depreciation(
        property_obj,
        price_man,
        active_profile,
        building_ratio_override=building_ratio_override,
        depreciation_years_override=depreciation_years_override,
    )

    if _is_shared_apartment_mode(property_obj, eval_rec, units, active_profile):
        shared = _simulate_shared_apartment_scheme(price_man, annual_noi_yen, units, dep, active_profile)
        return PropertyTaxSimulationResult(
            mode=MODE_SHARED_APARTMENT,
            asking_price_man=round(price_man, 1),
            annual_rent_yen=annual_rent_yen,
            annual_noi_yen=annual_noi_yen,
            depreciation=dep,
            shared_scheme=shared,
        )

    dep_fit = _simulate_spouse_dependent_fit(property_obj, annual_rent_yen, dep, active_profile)
    return PropertyTaxSimulationResult(
        mode=MODE_SPOUSE_DEPENDENT,
        asking_price_man=round(price_man, 1),
        annual_rent_yen=annual_rent_yen,
        annual_noi_yen=annual_noi_yen,
        depreciation=dep,
        spouse_dependent_fit=dep_fit,
    )


def format_tax_simulation_slack_lines(sim: PropertyTaxSimulationResult) -> str:
    """Slackお宝通知カード用の簡潔な税引後・減価償却サマリー行を生成する。"""
    dep = sim.depreciation
    dc_str = f"{dep.dead_cross_year}年目" if dep.dead_cross_year is not None else "期間内なし"
    lines = [
        f"・減価償却(簡便法): 建物比{dep.building_ratio * 100:.0f}% / 年{dep.annual_depreciation_yen / 10_000:.0f}万円(残{dep.depreciation_years}年) / デッドクロス: {dc_str}"
    ]

    if sim.shared_scheme is not None:
        sc = sim.shared_scheme
        lines.append(
            f"・30:35:35共有試算: 自己資金{sc.required_spouse_equity_man:,.0f}万 / 実効税率{sc.combined_effective_tax_rate_pct:.1f}% (社保込{sc.combined_tax_and_social_burden_pct:.1f}%) / 税引後手残りCF {sc.post_tax_net_cashflow_man:+.1f}万/年"
        )
        if sc.financing_warnings:
            lines.append(f"・融資/担保留意: {' / '.join(sc.financing_warnings)}")
    elif sim.spouse_dependent_fit is not None:
        fit = sim.spouse_dependent_fit
        status_label = {
            FIT_SAFE: "安全圏",
            FIT_BORDERLINE: "境界注意(修繕ゼロ年超過リスク)",
            FIT_EXCEEDS: "130万超過(マイクロ法人検討)",
        }.get(fit.status, fit.status)
        lines.append(
            f"・配偶者扶養枠判定: 健保基準利益+{fit.property_kenpo_profit_yen / 10_000:.1f}万/年 (合算{fit.projected_kenpo_income_yen / 10_000:.1f}万) → {status_label}"
        )

    return "\n".join(lines) + "\n"


def format_tax_simulation_prompt_context(sim: PropertyTaxSimulationResult) -> str:
    """AI鑑定レポートプロンプト用の決定論的税務・減価償却コンテキストを生成する。"""
    dep = sim.depreciation
    dc_str = f"{dep.dead_cross_year}年目" if dep.dead_cross_year is not None else "融資期間内なし"
    parts = [
        (f"・減価償却/担保分析: 構造{dep.struct_type}(築{dep.age}年/耐用{dep.lifespan}年), "
        f"推定建物割合{dep.building_ratio * 100:.0f}%, 土地積算比率{dep.land_sekisan_ratio * 100:.0f}%, "
        f"中古簡便法 年間減価償却{dep.annual_depreciation_yen / 10_000:.1f}万円(残{dep.depreciation_years}年), "
        f"デッドクロス到達目安: {dc_str}")
    ]
    if sim.shared_scheme is not None:
        sc = sim.shared_scheme
        parts.append(
            f"・税引後・名義配分試算(30:35:35): 必要自己資金{sc.required_spouse_equity_man:,.0f}万円, "
            f"世帯+法人実効税率{sc.combined_effective_tax_rate_pct:.1f}%, "
            f"税引後手残りCF {sc.post_tax_net_cashflow_man:+.1f}万円/年 (償却終了後 {sc.post_depreciation_net_cashflow_man:+.1f}万円/年)"
        )
    elif sim.spouse_dependent_fit is not None:
        fit = sim.spouse_dependent_fit
        parts.append(
            f"・配偶者扶養枠試算(健保基準・減価償却除外): 物件利益+{fit.property_kenpo_profit_yen / 10_000:.1f}万円/年, "
            f"合算見込{fit.projected_kenpo_income_yen / 10_000:.1f}万円 (判定: {fit.status})"
        )
    return "\n".join(parts) + "\n"
