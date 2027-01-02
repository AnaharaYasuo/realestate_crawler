"""Persistent checkpointing for paginated list crawls (BaseMiddlePageApi).

Saves completed start URLs and the next page URL of the in-progress start URL
to a local JSON file after every page so that crashes, OOMs, or server restarts
resume from the last completed page instead of rescanning from page 1.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_CHECKPOINT_TTL_SEC = 20 * 3600  # 20 hours (covers overnight runs)


def is_list_checkpoint_enabled() -> bool:
    raw = os.getenv("CRAWL_LIST_CHECKPOINT_ENABLED", "true").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def get_list_checkpoint_dir() -> Path:
    custom = os.getenv("CRAWL_LIST_CHECKPOINT_DIR", "").strip()
    if custom:
        return Path(custom)
    return Path("logs") / "checkpoints"


def get_list_checkpoint_ttl_sec() -> float:
    raw = os.getenv("CRAWL_LIST_CHECKPOINT_TTL_SEC", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return float(DEFAULT_CHECKPOINT_TTL_SEC)


def _sanitize_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") or "crawler"


class ListCrawlCheckpoint:
    """File-backed checkpoint for a single list-crawler class."""

    def __init__(
        self,
        class_name: str,
        checkpoint_dir: Path | None = None,
        ttl_sec: float | None = None,
    ) -> None:
        self.class_name = class_name
        self.checkpoint_dir = checkpoint_dir or get_list_checkpoint_dir()
        self.ttl_sec = get_list_checkpoint_ttl_sec() if ttl_sec is None else float(ttl_sec)
        self.path = self.checkpoint_dir / f"list_checkpoint_{_sanitize_name(class_name)}.json"

    def load(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ListCheckpoint] Failed to read %s (%s); ignoring.", self.path, exc)
            return None
        if not isinstance(data, dict):
            return None
        updated_ts = data.get("updated_ts")
        if not isinstance(updated_ts, (int, float)):
            return None
        age_sec = time.time() - float(updated_ts)
        if age_sec > self.ttl_sec:
            logger.info(
                "[ListCheckpoint] Ignoring stale checkpoint %s (age=%.1fh > ttl=%.1fh).",
                self.path,
                age_sec / 3600.0,
                self.ttl_sec / 3600.0,
            )
            return None
        return data

    def save(
        self,
        *,
        completed_start_urls: list[str],
        current_start_url: str | None = None,
        next_page_url: str | None = None,
        pages_done: int = 0,
        collected_detail_urls: list[str] | None = None,
        completed_detail_urls: list[str] | None = None,
    ) -> None:
        collected = list(collected_detail_urls or [])
        completed = list(completed_detail_urls or [])
        completed_set = set(completed)
        pending = [u for u in collected if u not in completed_set]
        payload = {
            "class_name": self.class_name,
            "completed_start_urls": list(completed_start_urls),
            "current_start_url": current_start_url,
            "next_page_url": next_page_url,
            "pages_done": int(pages_done),
            "collected_detail_urls": collected,
            "completed_detail_urls": completed,
            "pending_detail_urls": pending,
            "updated_ts": time.time(),
        }
        tmp_path: Path | None = None
        try:
            self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(
                f".json.tmp.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}"
            )
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.path)
        except Exception as exc:  # noqa: BLE001
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            logger.warning("[ListCheckpoint] Failed to save %s: %s", self.path, exc)

    def clear(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ListCheckpoint] Failed to clear %s: %s", self.path, exc)
