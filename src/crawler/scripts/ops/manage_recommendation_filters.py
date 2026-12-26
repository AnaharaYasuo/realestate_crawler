# ruff: noqa: E402
"""
割安物件ピックアップ・フィルタ設定の運用管理 CLI (Issue #2495).

使用例:
  # 現在設定を表示
  PYTHONPATH=src/crawler python3 src/crawler/scripts/ops/manage_recommendation_filters.py --show

  # 一棟アパートを 6室以上・1億円未満へ変更
  PYTHONPATH=src/crawler python3 src/crawler/scripts/ops/manage_recommendation_filters.py \
      --set categories.invest_apartment.min_units=6 \
      --set categories.invest_apartment.max_price_man=10000 \
      --note "一棟アパート条件緩和"

  # デフォルトへリセット
  PYTHONPATH=src/crawler python3 src/crawler/scripts/ops/manage_recommendation_filters.py --reset
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

_cur = os.path.abspath(__file__)
while True:
    _parent = os.path.dirname(_cur)
    if _parent == _cur:
        break
    if os.path.exists(os.path.join(_parent, "setup_env.py")):
        if _parent not in sys.path:
            sys.path.insert(0, _parent)
        import setup_env  # noqa: F401
        break
    _cur = _parent

from package.ml.recommendation_filter_config import (
    DEFAULT_CONFIG_KEY,
    load_recommendation_filter_config_with_meta,
    reset_recommendation_filter_config,
    save_recommendation_filter_config,
)


def _parse_scalar_value(raw: str) -> Any:
    text = raw.strip()
    lower = text.lower()
    if lower in ("null", "none"):
        return None
    if lower == "true":
        return True
    if lower == "false":
        return False
    if text.startswith(("[", "{")):
        return json.loads(text)
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _apply_dotted_assignment(target: dict[str, Any], expr: str) -> None:
    if "=" not in expr:
        raise ValueError(f"Invalid --set expression (expected key=value): {expr}")
    path, raw_val = expr.split("=", 1)
    parts = [p.strip() for p in path.split(".") if p.strip()]
    if len(parts) < 2:
        raise ValueError(f"Invalid dotted key path: {path}")
    cursor = target
    for part in parts[:-1]:
        node = cursor.get(part)
        if not isinstance(node, dict):
            node = {}
            cursor[part] = node
        cursor = node
    cursor[parts[-1]] = _parse_scalar_value(raw_val)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage persisted recommendation filter configuration.")
    parser.add_argument("--config-key", default=DEFAULT_CONFIG_KEY, help="Config profile key (default: default)")
    parser.add_argument("--show", action="store_true", help="Show active filter configuration")
    parser.add_argument("--set", dest="assignments", action="append", default=[], help="Set dotted key=value")
    parser.add_argument("--file", dest="json_file", default="", help="Apply full/partial config JSON file")
    parser.add_argument("--reset", action="store_true", help="Reset configuration to built-in defaults")
    parser.add_argument("--updated-by", default="cli", help="Audit actor identifier")
    parser.add_argument("--note", default="", help="Change reason note")
    args = parser.parse_args(argv)

    if args.reset:
        cfg, meta = reset_recommendation_filter_config(
            config_key=args.config_key,
            updated_by=args.updated_by,
            note=args.note or "CLI reset",
        )
    elif args.json_file or args.assignments:
        payload: dict[str, Any] = {}
        if args.json_file:
            payload = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
        for expr in args.assignments:
            _apply_dotted_assignment(payload, expr)
        cfg, meta = save_recommendation_filter_config(
            payload,
            config_key=args.config_key,
            partial=not bool(args.json_file),
            updated_by=args.updated_by,
            note=args.note,
        )
    else:
        cfg, meta = load_recommendation_filter_config_with_meta(config_key=args.config_key)

    output = {**meta, "config": cfg.to_dict()}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
