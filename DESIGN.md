---
name: EstateScope Local Design System (DADS v2.18.5 + v2 Hybrid Daily-Feed)
version: 2.0.0
base: "Digital Agency Design System (DADS) v2.18.5"
source_of_truth_tokens: "config/design_system/estatescope_dads_tokens.json"
stitch_project_url: "https://stitch.google.com/projects/16852926640442223814"
figma_file_key: "5mz0A5nzt3RctsNkGUNYeJ"
colors:
  canvas: "#f2f2f2"
  surface: "#ffffff"
  surface-muted: "#f2f2f2"
  surface-subtle: "#e6e6e6"
  surface-dark: "#1a1a1a"
  border-default: "#949494"
  border-canvas: "#7f7f7f"
  border-strong: "#4d4d4d"
  ink-primary: "#1a1a1a"
  ink-secondary: "#4d4d4d"
  ink-muted: "#666666"
  ink-inverse: "#ffffff"
  brand-primary: "#00428c"
  brand-primary-hover: "#00316a"
  brand-primary-active: "#00234b"
  brand-secondary: "#0055ad"
  brand-surface-subtle: "#f0f9ff"
  brand-surface-muted: "#dcf0ff"
  brand-border: "#0066be"
  owner-primary: "#5109ad"
  owner-surface-subtle: "#f5f0ff"
  owner-border: "#6c2bd9"
  pass-fg: "#115a36"
  pass-bg: "#e6f5ec"
  pass-border: "#1d8b56"
  warn-fg: "#8b3200"
  warn-bg: "#fbf5e0"
  warn-border: "#927200"
  danger-fg: "#a90000"
  danger-bg: "#fdeeee"
  danger-border: "#ce0000"
  info-fg: "#1a1a1a"
  info-bg: "#f2f2f2"
  info-border: "#767676"
  focus-outline: "#000000"
  focus-ring: "#ffd43d"
  link-default: "#00118f"
  link-visited: "#5109ad"
typography:
  page-title:
    fontFamily: "Noto Sans JP"
    fontSize: 1.75rem
    fontWeight: 700
    lineHeight: 2.625rem
    letterSpacing: 0rem
  section-heading:
    fontFamily: "Noto Sans JP"
    fontSize: 1.25rem
    fontWeight: 700
    lineHeight: 1.875rem
    letterSpacing: 0rem
  card-title:
    fontFamily: "Noto Sans JP"
    fontSize: 1.125rem
    fontWeight: 700
    lineHeight: 1.8rem
    letterSpacing: 0rem
  body-standard:
    fontFamily: "Noto Sans JP"
    fontSize: 1rem
    fontWeight: 400
    lineHeight: 1.7rem
    letterSpacing: 0rem
  table-dense:
    fontFamily: "Noto Sans JP"
    fontSize: 0.875rem
    fontWeight: 400
    lineHeight: 1.1375rem
    letterSpacing: 0rem
  kpi-figure:
    fontFamily: "Noto Sans JP"
    fontSize: 1.5rem
    fontWeight: 700
    lineHeight: 2.25rem
    letterSpacing: 0rem
spacing:
  xs: 0.25rem
  sm: 0.5rem
  md: 0.75rem
  lg: 1rem
  xl: 1.5rem
rounded:
  sm: 0.25rem
  md: 0.5rem
  lg: 0.75rem
  pill: 9999px
motion:
  fast:
    duration: 120ms
    delay: 0ms
    easing: ease-out
  standard:
    duration: 200ms
    delay: 0ms
    easing: cubic-bezier(0.2, 0, 0, 1)
components:
  button-primary:
    backgroundColor: "{colors.brand-primary}"
    textColor: "{colors.ink-inverse}"
    rounded: "{rounded.md}"
  button-owner:
    backgroundColor: "{colors.owner-primary}"
    textColor: "{colors.ink-inverse}"
    rounded: "{rounded.md}"
  card-surface:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink-primary}"
    rounded: "{rounded.md}"
---

## Overview

EstateScope is a Japanese real estate investment daily-feed and decision-making platform built on **Digital Agency Design System (DADS v2.18.5)** accessibility invariants and a **TechFeed × daily.dev × Superhuman hybrid layout** across 8 screens and 3 user roles (Guest, Member, Owner). Its visual tone is calm, analytical, high-contrast, and tabular—combining an editorial daily stream with an institutional financial workspace.

Authoritative references:
- Machine-readable token SSOT: `config/design_system/estatescope_dads_tokens.json`
- CSS / Tailwind v4 theme: `config/design_system/estatescope_dads_theme.css`
- External UI specification (8 screens / 3 roles): `docs/external_design/estatescope_v2_hybrid_ui_external_design.md`
- Google Stitch v2 project: `https://stitch.google.com/projects/16852926640442223814`

## Colors

Neutral surfaces (`#f2f2f2` canvas, `#ffffff` cards) occupy 80–85% of every view. Every foreground/background pair strictly enforces **WCAG 2.2 AA / JIS X 8341-3:2016** (`>= 4.5:1` for text, `>= 3.0:1` for non-text borders and controls).

- **Brand Primary (`#00428c` / DADS `light-blue-1000`, 10.22:1 on white)**: Public and Member primary CTAs, active navigation, and preset-saving controls. Hover `#00316a`, active `#00234b`, subtle highlight `#f0f9ff`.
- **Owner Accent (`#5109ad` / DADS `purple-900`, 10.67:1 on white)**: Owner-exclusive investment execution controls (financing CF, 30:35:35 tax stress test, target bid reverse-calculation, comparison board submission, `OWNER` badge). Subtle surface `#f5f0ff`, border `#6c2bd9`.
- **Semantic Pass (`#115a36` on `#e6f5ec`, border `#1d8b56`)**: Undervalued P10 discounts (`P10 -18.4%`), positive strengths (`買い材料`), and `検討中` triage actions.
- **Semantic Warning (`#8b3200` on `#fbf5e0`, border `#927200`)**: Price drops (`値下げ -200万`), `指値準合格` verdicts, caution points, and `値下げ待ち` actions.
- **Semantic Danger (`#a90000` on `#fdeeee`, border `#ce0000`)**: AI landmine hypotheses (`AI地雷仮説`), negative stress cash flow, and `異常値隔離` quarantine alerts.
- **Immutable DADS Focus Indicator**: Keyboard focus MUST always use the dual **Black (`#000000`) outline + Yellow-300 (`#ffd43d`) outer ring**.
- **Links**: `#00118f` (visited `#5109ad`) with mandatory underline decoration.

## Typography

- Primary font family: `'Noto Sans JP', sans-serif` (monospace fallback `'Noto Sans Mono', monospace`).
- Standard body and form labels use `16px` (`1rem`) with line-height `>= 1.5` (`1.7` recommended).
- Dense comparison tables and high-density property feed rows use DADS Dense scale (`14px` / `text-dns-14N-130`).
- Every price, yield, P10 discount, DSCR, and monthly cash flow figure MUST apply `font-variant-numeric: tabular-nums` (`.es-numeric`) so numbers align cleanly across rows and columns.

## Layout

- **Desktop (`1440×900`) — Daily Feed Home (`01`, `02`)**: 3-pane workspace with fixed left sidebar (`240px`), center daily feed (`~780px`), and fixed right preview/second-opinion pane (`420px`).
- **Desktop (`1440×900`) — Dedicated Workspaces (`05`, `06`, `08`)**: Fixed left sidebar (`240px`) + full-width main area (`1200px`) for Market Scatter Analysis, 4-Property Dense Comparison Board, and Settings.
- **Mobile (`390×844`) (`03`, `04`, `07`)**: Sticky header, horizontally scrollable channel chips, compact 1-line briefing bar, day-grouped feed cards, bottom sheet detail preview, and fixed bottom navigation (`>= 44px` tap targets).
- All interactive controls (buttons, tabs, chips, inputs, nav items) MUST meet a minimum hit area of **`44×44 CSS px`**.

## Elevation & Depth

- Never rely on drop shadows alone to separate cards from the canvas (`elevationRequiresBorder: true`).
- Always apply a `>= 3.0:1` border: `#949494` (`border/default`, 3.03:1) on `#ffffff` surfaces, and `#7f7f7f` (`border/canvas`, 3.55:1) on `#f2f2f2` canvas backgrounds.
- Support `@media (forced-colors: active)` so borders and focus indicators remain visible in high-contrast OS modes.

## Shapes

- Small tags, badges, and dense table controls: `4px` (`radius/sm`).
- Buttons, form inputs, and standard cards: `8px` (`radius/md`).
- Modals, bottom sheets, and prominent panels: `12px` (`radius/lg`).
- Filter chips, channel pills, and P10 status pills: `9999px` (`radius/pill`).

## Motion

- Functional, minimal transitions only (`120ms` hover/selection, `200ms` tab or right-pane swap). Respect `prefers-reduced-motion`.

## Voice & Content Strategy

- Keep all UI labels, KPI titles, and actions in concise Japanese with one term per concept:
  - Triage states (strictly 4): `未確認`, `検討中`, `値下げ待ち`, `見送り`
  - Public saved state: `お気に入り`
  - Condition channel: `マイ条件プリセット`
  - Outlier quarantine: `異常値隔離`
  - Undervaluation metric: `P10割安度`
  - Separated admin entry: `設定 > システム・管理者`
- Required form field labels MUST use the prefix **`※`** (U+203B); validation error text MUST use the prefix **`＊`** (U+FF0A).
- Strip exaggerated broker slogans from property titles and display normalized factual titles.

## Components

- **Hybrid Sidebar (`240px`)**: Role-scoped left navigation separating workspace switching, `マイ条件プリセット` (with unread counts), official channels, Owner triage boxes, and separated `設定 > システム・管理者`.
- **Daily Briefing Card**: Collapsible top summary strip showing today's counts (new listings, price drops, top P10 picks, yesterday's delistings / Owner inbox counts).
- **Split Inbox Tab Bar**: Priority lanes (`未確認`, `値下げ速報`, `指値準合格`, `異常値隔離` for Owner; `すべて`, `新着`, `値下げ速報` for Guest/Member).
- **Property Feed Row / Card**: High-density stream row with bordered P10 pill (color + numeric + state text), factual title, `tabular-nums` KPIs, price-drop badge, multi-portal merge badge (`3媒体統合・最安`), and role-appropriate action (`☆ お気に入り` vs 3-way triage buttons).
- **Dense Comparison Table (`06`)**: DADS-compliant Dense 4-column comparison board with no merged cells, `>= 3:1` borders, and Bank PDF/Excel export CTA.
- **Market Scatter Plot (`05`)**: Price vs P10 scatter plot encoding categories with **both color and shape** for color-vision diversity.

## Do's and Don'ts

- **Do** enforce strict 3-tier role isolation: never expose Owner-only controls (3-way triage, `異常値隔離`, financing CF, 30:35:35 tax simulation, broker memos, comparison board, admin settings) on Guest or Member views.
- **Do** keep `設定 > システム・管理者` (account management and API integrations) completely separated from the main navigation.
- **Do** pair every icon with a visible text label (no icon-only action buttons).
- **Do** run `pytest src/crawler/tests/unit/test_estatescope_design_system.py` whenever modifying design tokens or CSS.
- **Don't** override the DADS dual `#000000` + `#ffd43d` focus indicator or swap semantic colors (`pass`/`warn`/`danger`).
- **Don't** use text lighter than `#666666` (`solid-gray-600`) on white surfaces or borders lighter than `#949494` (`3.03:1`).
