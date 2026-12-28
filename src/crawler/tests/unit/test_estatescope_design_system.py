"""Unit tests verifying EstateScope Local Design System (inheriting DADS v2.18.5).

Mechanically enforces Digital Agency Design System (DADS) immutable accessibility
invariants and token consistency across JSON, CSS, Figma sync script, and Skill docs:
- WCAG 2.2 AA text contrast >= 4.5:1
- WCAG 2.2 AA non-text (border/icon/control) contrast >= 3.0:1
- Immutable DADS focus indicator (Black #000000 + Yellow-300 #ffd43d)
- Target size >= 44px, base body font >= 16px, required/error markers (※ / ＊)
- Backward compatibility with all 21 legacy Figma Wireframe Tokens
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
DESIGN_SYSTEM_DIR = REPO_ROOT / "config" / "design_system"
TOKENS_JSON_PATH = DESIGN_SYSTEM_DIR / "estatescope_dads_tokens.json"
THEME_CSS_PATH = DESIGN_SYSTEM_DIR / "estatescope_dads_theme.css"
FIGMA_SYNC_JS_PATH = DESIGN_SYSTEM_DIR / "figma_sync_estatescope_dads.js"
SKILL_MD_PATH = REPO_ROOT / ".agents" / "skills" / "estatescope-dads-design-system" / "SKILL.md"

LEGACY_FIGMA_WIREFRAME_TOKENS = {
    "text/primary",
    "text/secondary",
    "text/muted",
    "text/inverse",
    "bg/canvas",
    "bg/surface",
    "bg/muted",
    "bg/subtle",
    "bg/dark",
    "border/default",
    "border/strong",
    "semantic/pass-fg",
    "semantic/pass-bg",
    "semantic/warn-fg",
    "semantic/warn-bg",
    "semantic/danger-fg",
    "semantic/danger-bg",
    "radius/sm",
    "radius/md",
    "radius/lg",
    "radius/pill",
}


def _relative_luminance(hex_color: str) -> float:
    cleaned = hex_color.strip().lstrip("#")
    assert len(cleaned) == 6, f"Expected 6-digit hex color, got: {hex_color}"
    r, g, b = (int(cleaned[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _linearize(channel: float) -> float:
        return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4

    return 0.2126 * _linearize(r) + 0.7152 * _linearize(g) + 0.0722 * _linearize(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _load_tokens() -> dict:
    assert TOKENS_JSON_PATH.exists(), f"Missing tokens JSON: {TOKENS_JSON_PATH}"
    return json.loads(TOKENS_JSON_PATH.read_text(encoding="utf-8"))


class TestEstateScopeDadsDesignSystem:
    def test_required_design_system_assets_exist(self):
        assert TOKENS_JSON_PATH.exists()
        assert THEME_CSS_PATH.exists()
        assert FIGMA_SYNC_JS_PATH.exists()
        assert SKILL_MD_PATH.exists()

    def test_dads_inheritance_metadata_and_legacy_figma_token_compatibility(self):
        data = _load_tokens()
        meta = data["$metadata"]
        assert meta["baseDesignSystem"] == "Digital Agency Design System (DADS)"
        assert meta["dadsVersion"] == "2.18.5"
        assert meta["dadsTokensPackage"] == "@digital-go-jp/design-tokens@2.1.0"
        assert meta["dadsTailwindPluginPackage"] == "@digital-go-jp/tailwind-theme-plugin@2.0.0"
        assert meta["figmaFileKey"] == "5mz0A5nzt3RctsNkGUNYeJ"

        figma_vars = data["figmaVariables"]
        missing_legacy = LEGACY_FIGMA_WIREFRAME_TOKENS - set(figma_vars.keys())
        assert not missing_legacy, f"Missing legacy Figma Wireframe Tokens: {missing_legacy}"

    def test_wcag22_aa_text_and_nontext_contrast_ratios(self):
        data = _load_tokens()
        colors = {k: v["$value"] for k, v in data["figmaVariables"].items() if v["$type"] == "color"}

        text_pairs = [
            ("text/primary", "bg/surface"),
            ("text/secondary", "bg/surface"),
            ("text/muted", "bg/surface"),
            ("text/primary", "bg/canvas"),
            ("text/secondary", "bg/canvas"),
            ("text/muted", "bg/canvas"),
            ("text/inverse", "bg/dark"),
            ("text/inverse", "brand/primary"),
            ("text/inverse", "brand/primary-hover"),
            ("text/inverse", "brand/primary-active"),
            ("brand/primary", "bg/surface"),
            ("brand/secondary", "bg/surface"),
            ("brand/primary", "brand/surface-subtle"),
            ("link/default", "bg/surface"),
            ("link/visited", "bg/surface"),
            ("semantic/pass-fg", "semantic/pass-bg"),
            ("semantic/pass-fg", "bg/surface"),
            ("semantic/warn-fg", "semantic/warn-bg"),
            ("semantic/warn-fg", "bg/surface"),
            ("semantic/danger-fg", "semantic/danger-bg"),
            ("semantic/danger-fg", "bg/surface"),
            ("semantic/info-fg", "semantic/info-bg"),
        ]
        for fg_key, bg_key in text_pairs:
            ratio = _contrast_ratio(colors[fg_key], colors[bg_key])
            assert ratio >= 4.5, (
                f"WCAG 2.2 AA text contrast violation for {fg_key} ({colors[fg_key]}) "
                f"on {bg_key} ({colors[bg_key]}): {ratio:.2f}:1 < 4.5:1"
            )

        non_text_pairs = [
            ("border/default", "bg/surface"),
            ("border/canvas", "bg/canvas"),
            ("border/strong", "bg/surface"),
            ("brand/border", "bg/surface"),
            ("semantic/pass-border", "bg/surface"),
            ("semantic/pass-border", "semantic/pass-bg"),
            ("semantic/warn-border", "bg/surface"),
            ("semantic/warn-border", "semantic/warn-bg"),
            ("semantic/danger-border", "bg/surface"),
            ("semantic/danger-border", "semantic/danger-bg"),
            ("semantic/info-border", "bg/surface"),
            ("semantic/info-border", "semantic/info-bg"),
        ]
        for fg_key, bg_key in non_text_pairs:
            ratio = _contrast_ratio(colors[fg_key], colors[bg_key])
            assert ratio >= 3.0, (
                f"WCAG 2.2 AA non-text contrast violation for {fg_key} ({colors[fg_key]}) "
                f"on {bg_key} ({colors[bg_key]}): {ratio:.2f}:1 < 3.0:1"
            )

    def test_immutable_dads_accessibility_invariants(self):
        data = _load_tokens()
        figma_vars = data["figmaVariables"]
        a11y = data["accessibilityInvariants"]

        assert figma_vars["focus/outline"]["$value"].lower() == "#000000"
        assert figma_vars["focus/ring"]["$value"].lower() == "#ffd43d"
        assert a11y["minTextContrastRatio"] >= 4.5
        assert a11y["minNonTextContrastRatio"] >= 3.0
        assert a11y["minTargetSizePx"] >= 44
        assert a11y["baseBodyFontSizePx"] >= 16
        assert a11y["minBodyLineHeight"] >= 1.5
        assert a11y["requiredLabelPrefix"] == "※"
        assert a11y["errorMessagePrefix"] == "＊"
        assert a11y["iconRequiresVisibleLabel"] is True
        assert a11y["elevationRequiresBorder"] is True

    def test_css_theme_and_figma_sync_script_are_in_sync_with_tokens_json(self):
        data = _load_tokens()
        css_text = THEME_CSS_PATH.read_text(encoding="utf-8")
        js_text = FIGMA_SYNC_JS_PATH.read_text(encoding="utf-8")

        for token_name, spec in data["figmaVariables"].items():
            css_var = spec["cssVar"]
            value = str(spec["$value"]).lower()
            pattern = re.compile(rf"{re.escape(css_var)}\s*:\s*{re.escape(value)}(?:px)?\s*;", re.IGNORECASE)
            assert pattern.search(css_text), f"CSS theme missing or mismatched {css_var}: {value}"
            assert f'"{token_name}"' in js_text, f"Figma sync script missing token: {token_name}"

        assert "@media (forced-colors: active)" in css_text
        assert "tabular-nums" in css_text
        assert "5mz0A5nzt3RctsNkGUNYeJ" in js_text
        assert "VariableCollectionId:4:2" in js_text or "Wireframe Tokens" in js_text

    def test_project_skill_contains_dads_local_design_system_rules(self):
        skill_text = SKILL_MD_PATH.read_text(encoding="utf-8")
        assert "name: estatescope-dads-design-system" in skill_text
        assert "5mz0A5nzt3RctsNkGUNYeJ" in skill_text
        assert "#ffd43d" in skill_text.lower()
        assert "44×44" in skill_text or "44x44" in skill_text
        assert "※" in skill_text
        assert "＊" in skill_text

    def test_design_md_and_v2_hybrid_ui_external_design_alignment(self):
        design_md_path = REPO_ROOT / "DESIGN.md"
        external_doc_path = (
            REPO_ROOT / "docs" / "external_design" / "estatescope_v2_hybrid_ui_external_design.md"
        )
        assert design_md_path.exists(), f"Missing root DESIGN.md: {design_md_path}"
        assert external_doc_path.exists(), f"Missing v2 external design doc: {external_doc_path}"

        design_md = design_md_path.read_text(encoding="utf-8")
        external_doc = external_doc_path.read_text(encoding="utf-8")
        stitch_url = "https://stitch.google.com/projects/16852926640442223814"

        for token_hex in ("#00428c", "#000000", "#ffd43d", "#949494", "#7f7f7f", "#5109ad"):
            assert token_hex in design_md.lower(), f"DESIGN.md missing DADS/owner token {token_hex}"
        assert stitch_url in design_md
        assert "tabular-nums" in design_md
        assert "設定 > システム・管理者" in design_md
        assert "※" in design_md
        assert "＊" in design_md

        assert stitch_url in external_doc
        assert "01_Desktop_日次フィード_一般・会員版" in external_doc
        assert "02_Desktop_日次フィード_オーナー版" in external_doc
        assert "08_Desktop_条件プリセット・融資前提＆管理設定" in external_doc
        assert "設定 > システム・管理者" in external_doc

