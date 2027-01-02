import asyncio
from contextlib import contextmanager
from decimal import Decimal
import json
import logging
import os
import sys
import random
import re
import tempfile
import threading
import time
from typing import Any, Iterator, Optional
from urllib.parse import urljoin
import aiohttp
from bs4 import BeautifulSoup

from package.models.kenbiya import (
    KenbiyaInvestmentApartment,
    KenbiyaInvestmentBuilding,
    KenbiyaMansion,
    KenbiyaKodate,
    KenbiyaTochi,
)
from package.parser.baseParser import (
    ParserBase,
    ListItem,
    InvestmentParserBase,
    MansionParserBase,
    KodateParserBase,
    TochiParserBase,
    ListingEndedException,
    ServerBusyException,
    LoadPropertyPageException,
    ServerDownException,
    RateLimitedException,
)
from package.utils import converter
from package.utils.kenbiya_config import (
    DEFAULT_503_CIRCUIT_COOLDOWN_SEC,
    DEFAULT_FILE_LOCK_TIMEOUT_SEC,
    DEFAULT_GLOBAL_MAX_RPM,
    DEFAULT_HTTP_REQUEST_TIMEOUT_SEC,
    DEFAULT_LONG_PAUSE_EVERY,
    DEFAULT_LONG_PAUSE_SEC,
    DEFAULT_PLAYWRIGHT_GOTO_TIMEOUT_MS,
    DEFAULT_PPPOE_ROTATE_MAX_ATTEMPTS,
    DEFAULT_PPPOE_ROTATE_WAIT_SEC,
    DEFAULT_RECOVERY_RESUME_JITTER_MAX_SEC,
    DEFAULT_RECOVERY_RESUME_JITTER_MIN_SEC,
    DEFAULT_WAF_COOKIE_TTL_SEC,
    DEFAULT_WAF_WARMUP_GOTO_TIMEOUT_MS,
    KenbiyaRoute,
    env_bool,
    env_float,
    env_int,
    get_detail_pppoe_interface,
    get_detail_proxy_url,
    get_list_pppoe_interface,
    get_list_proxy_url,
    is_kenbiya_detail_url,
    resolve_kenbiya_route_for_url,
    resolve_min_interval_sec,
    resolve_pppoe_rotate_wait_sec,
)

# SonarCloud S1192: Centralized string literal constants
INFO_GUIDE = "情報の見方"
INQUIRY_TEXT = "問い合わせる"
STRUCTURE_FLOOR = "建物構造/階数"
STRUCTURE_TEXT = "建物構造"
KENPEI_YOUSEKI_SLASH = "建ぺい/容積率"
KENPEI_YOUSEKI_FULL = "建ぺい率/容積率"
SOUKOSU_REGEX = r"総戸数(\d+)戸"
RATE_LIMITED_KENBIYA_PREFIX = "Rate limited (429) on Kenbiya: "
KENBIYA_HOME_URL = "https://www.kenbiya.com/"
_DISABLE_AUTOMATION_ARG = "--disable-blink-features=AutomationControlled"
DEFAULT_KENBIYA_PPPOE_WAIT_SECONDS: float = DEFAULT_PPPOE_ROTATE_WAIT_SEC
_KENBIYA_RATIO_SPLIT_RE = re.compile(r"[／/・]")
_KENBIYA_MAGUCHI_RE = re.compile(
    r"(?:間口|接面)[\s：:約]{0,8}(\d{1,5}(?:\.\d{1,3})?)\s{0,3}[mｍ米]?"
)
_KENBIYA_WIDTH_LABEL_RE = re.compile(
    r"(?:道路幅員|幅員|幅)[\s：:約]{0,8}(\d{1,4}(?:\.\d{1,3})?)\s{0,3}[mｍ米]?"
)
_KENBIYA_WIDTH_DIR_RE = re.compile(
    r"(?:北東|北西|南東|南西|[北南東西])側?[\s：:約公私道]{0,10}(\d{1,4}(?:\.\d{1,3})?)\s{0,3}[mｍ米]"
)


class KenbiyaParserBase(ParserBase):
    """
    健美家 (Kenbiya) 全種別共通基底パーサー
    共通HTTP通信、429対策ヘッダー、dl > dt / dd パースロジックを集約
    """

    USER_AGENTS = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Safari/605.1.15",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    ]
    _ua_counter = 0

    @classmethod
    def _get_next_user_agent(cls) -> str:
        ua = KenbiyaParserBase.USER_AGENTS[
            KenbiyaParserBase._ua_counter % len(KenbiyaParserBase.USER_AGENTS)
        ]
        KenbiyaParserBase._ua_counter += 1
        return ua

    def getCharset(self):
        return "utf-8"

    async def _handle_response(
        self,
        response: aiohttp.ClientResponse,
        url: str,
        attempt: int,
        max_timeouts: int,
    ) -> Optional[bytes]:
        status = response.status
        if status == 200:
            self.consecutive_timeouts = 0
            return await response.read()
        if status in (404, 410):
            raise ListingEndedException(
                f"Property page returned HTTP status {status}: {url}"
            )
        if status in (500, 502, 503, 504):
            if status == 503 and await self._handle_503_with_pppoe_recovery(url):
                return None
            raise ServerBusyException(
                f"Property page returned HTTP status {status}: {url}"
            )
        if status == 429:
            backoff = min(30, 2 ** (attempt + 1))
            logging.warning(
                f"{RATE_LIMITED_KENBIYA_PREFIX}{url}. Backing off {backoff}s"
            )
            if attempt == max_timeouts - 1:
                raise RateLimitedException(f"{RATE_LIMITED_KENBIYA_PREFIX}{url}")
            await asyncio.sleep(backoff)
            return None
        raise LoadPropertyPageException(f"Failed to fetch {url} with status {status}")

    _request_lock = threading.Lock()
    _last_request_time: float = 0.0

    @classmethod
    def get_proxy_url(cls) -> str | None:
        """健美家専用Proxy設定、または住宅用Proxy共通設定からURLを取得（未設定時はNone）"""
        return os.getenv("KENBIYA_PROXY_URL") or os.getenv("RESIDENTIAL_PROXY_URL") or None

    @classmethod
    def _build_playwright_proxy_config(cls) -> dict[str, str] | None:
        """Playwright用プロキシ設定辞書を構築（認証情報含む）"""
        raw_proxy = cls.get_proxy_url()
        if not raw_proxy:
            return None
        from urllib.parse import urlparse
        parsed = urlparse(raw_proxy)
        if not parsed.hostname:
            return None
        server = f"{parsed.scheme or 'http'}://{parsed.hostname}"
        if parsed.port:
            server += f":{parsed.port}"
        cfg: dict[str, str] = {"server": server}
        if parsed.username:
            cfg["username"] = parsed.username
        if parsed.password:
            cfg["password"] = parsed.password
        return cfg

    @classmethod
    def _get_rate_limit_state_path(cls) -> str:
        return os.getenv(
            "KENBIYA_RATE_LIMIT_STATE_FILE",
            os.path.join(tempfile.gettempdir(), "kenbiya_rate_limit.json"),
        )

    @classmethod
    def _is_cross_process_coordination_enabled(cls) -> bool:
        if os.getenv("KENBIYA_THROTTLE_DISABLED", "false").lower() in ("true", "1"):
            return False
        if os.getenv("KENBIYA_CROSS_PROCESS_LOCK_DISABLED", "false").lower() in (
            "true",
            "1",
        ):
            return False
        if os.getenv("PYTEST_CURRENT_TEST") and not os.getenv(
            "KENBIYA_RATE_LIMIT_STATE_FILE"
        ):
            return False
        return True

    @staticmethod
    def _try_lock_handle(fh: Any) -> bool:
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    @staticmethod
    def _try_unlock_handle(fh: Any) -> None:
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    @classmethod
    @contextmanager
    def _acquire_file_lock(
        cls, lock_path: str, timeout: float = DEFAULT_FILE_LOCK_TIMEOUT_SEC
    ) -> Iterator[None]:
        os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
        fh = open(lock_path, "a+b")
        locked = False
        deadline = time.monotonic() + timeout
        try:
            while not locked:
                locked = cls._try_lock_handle(fh)
                if locked or time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
            yield
        finally:
            if locked:
                cls._try_unlock_handle(fh)
            fh.close()

    @classmethod
    def _read_shared_state(cls, state_path: str) -> dict[str, Any]:
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    raw_ts = data.get("request_timestamps", [])
                    timestamps = [
                        float(t) for t in raw_ts if isinstance(t, (int, float))
                    ]
                    raw_banned = data.get("banned_ips", {})
                    banned_ips: dict[str, float] = {}
                    if isinstance(raw_banned, dict):
                        for k, v in raw_banned.items():
                            if isinstance(k, str) and isinstance(v, (int, float)):
                                banned_ips[k] = float(v)
                    return {
                        "last_request_time": float(data.get("last_request_time", 0.0)),
                        "circuit_open_until": float(data.get("circuit_open_until", 0.0)),
                        "rotating_until": float(data.get("rotating_until", 0.0)),
                        "cooldown_window_start": float(
                            data.get("cooldown_window_start", 0.0)
                        ),
                        "request_timestamps": timestamps,
                        "total_requests": int(data.get("total_requests", 0)),
                        "banned_ips": banned_ips,
                    }
        except (OSError, ValueError, TypeError):
            pass
        return {
            "last_request_time": 0.0,
            "circuit_open_until": 0.0,
            "rotating_until": 0.0,
            "cooldown_window_start": 0.0,
            "request_timestamps": [],
            "total_requests": 0,
            "banned_ips": {},
        }

    @classmethod
    def _write_shared_state(cls, state_path: str, state: dict[str, Any]) -> None:
        try:
            os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True)
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(state, f)
        except OSError as e:
            logging.debug(f"Failed to write Kenbiya shared rate-limit state: {e}")

    @classmethod
    def _get_state_path_for_url(cls, url: str = "") -> str:
        """詳細専用プロキシ有効時の詳細URLには独立した共有状態ファイルを返す。"""
        base_path = cls._get_rate_limit_state_path()
        if cls._resolve_detail_proxy_url(url):
            if base_path.endswith(".json"):
                return base_path[:-5] + "_detail.json"
            return f"{base_path}_detail"
        return base_path

    @classmethod
    def get_active_rotation_remaining_seconds(cls, url: str = "") -> float:
        """共有状態ファイル上のPPPoEローテーション残り秒数を返す（未実行・無効時は0.0）"""
        if not cls._is_cross_process_coordination_enabled():
            return 0.0
        state_path = cls._get_state_path_for_url(url)
        state = cls._read_shared_state(state_path)
        remaining = state.get("rotating_until", 0.0) - time.time()
        return remaining if remaining > 0.0 else 0.0

    @classmethod
    def begin_shared_cooldown_pause(cls, rest_seconds: float) -> bool:
        """定期クールダウン開始時に全プロセス共有の rotating_until を設定する。
        自身がリーダー（最初に休止状態を設定したプロセス）なら True、
        既に他プロセスが休止/ローテーション中なら False を返す。
        """
        if not cls._is_cross_process_coordination_enabled():
            return True
        state_path = cls._get_rate_limit_state_path()
        lock_path = f"{state_path}.lock"
        with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
            now_wall = time.time()
            state = cls._read_shared_state(state_path)
            if state.get("rotating_until", 0.0) > now_wall:
                return False
            resume_at = now_wall + max(0.0, rest_seconds) + 15.0
            state["rotating_until"] = resume_at
            state["last_request_time"] = resume_at
            state["request_timestamps"] = []
            cls._write_shared_state(state_path, state)
            return True

    @classmethod
    def get_shared_cooldown_window_start(cls) -> float:
        """共有状態ファイル上の最新クールダウン復帰時刻（Unix時刻）を返す"""
        if not cls._is_cross_process_coordination_enabled():
            return 0.0
        state_path = cls._get_rate_limit_state_path()
        state = cls._read_shared_state(state_path)
        return float(state.get("cooldown_window_start", 0.0))

    @classmethod
    def end_shared_cooldown_pause(cls) -> None:
        """定期クールダウン終了時に全プロセス共有の rotating_until を解除し、WAF Cookie と稼働起算時刻をリセットする"""
        KenbiyaParserBase._waf_cookies = {}
        if not cls._is_cross_process_coordination_enabled():
            return
        state_path = cls._get_rate_limit_state_path()
        lock_path = f"{state_path}.lock"
        with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
            now_wall = time.time()
            state = cls._read_shared_state(state_path)
            state["rotating_until"] = 0.0
            state["last_request_time"] = now_wall
            state["cooldown_window_start"] = now_wall
            state["request_timestamps"] = []
            cls._write_shared_state(state_path, state)

    @classmethod
    def _resolve_pppoe_interface_for_url(cls, url: str) -> str:
        """URL に対応する PPPoE インターフェース（詳細専用プロキシ対象は詳細 IF、それ以外は一覧 IF）を返す。"""
        if cls._resolve_detail_proxy_url(url):
            return get_detail_pppoe_interface()
        return get_list_pppoe_interface()

    @classmethod
    async def _sleep_with_interface_switch_check(
        cls,
        trigger_url: str,
        iface: str,
        wait_sec: float,
        allow_switch: bool,
    ) -> bool:
        """Sleep for wait_sec, returning True if the preferred route switches away from iface."""
        if wait_sec <= 0:
            return False
        if not allow_switch or wait_sec <= 30.0:
            await asyncio.sleep(wait_sec)
            return False
        remaining_wait = float(wait_sec)
        while remaining_wait > 0:
            chunk = min(15.0, remaining_wait)
            await asyncio.sleep(chunk)
            remaining_wait -= chunk
            current_iface = resolve_kenbiya_route_for_url(trigger_url).interface
            if current_iface and current_iface != iface:
                logging.info(
                    f"[Kenbiya503Recovery] Preferred interface switched ({iface} -> {current_iface}) "
                    f"during {wait_sec:.0f}s wait for {trigger_url}; aborting {iface} wait and resuming."
                )
                return True
        return False

    @classmethod
    def _has_preferred_interface_switched(
        cls, trigger_url: str, iface: str, explicit_interface: str | None
    ) -> bool:
        if explicit_interface is not None:
            return False
        current_iface = resolve_kenbiya_route_for_url(trigger_url).interface
        if current_iface and current_iface != iface:
            logging.info(
                f"[Kenbiya503Recovery] Preferred interface switched ({iface} -> {current_iface}) "
                f"for {trigger_url}; aborting {iface} rotation loop and resuming."
            )
            return True
        return False

    @classmethod
    def _extend_rotation_lock(cls, lock_path: str, state_path: str, wait_sec: float) -> None:
        with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
            now_wall = time.time()
            state = cls._read_shared_state(state_path)
            state["rotating_until"] = now_wall + wait_sec + 15.0
            state["last_request_time"] = state["rotating_until"]
            state["request_timestamps"] = []
            cls._write_shared_state(state_path, state)

    @classmethod
    def _prepare_retry_attempt(
        cls,
        attempt: int,
        trigger_url: str,
        iface: str,
        explicit_interface: str | None,
        lock_path: str,
        state_path: str,
        wait_sec: float,
    ) -> bool:
        """Prepare retry attempt (>1). Returns True if rotation should abort due to interface switch."""
        if attempt <= 1:
            return False
        if cls._has_preferred_interface_switched(trigger_url, iface, explicit_interface):
            return True
        cls._extend_rotation_lock(lock_path, state_path, wait_sec)
        return False

    DEFAULT_BANNED_IP_TTL_SEC = 14400.0

    @classmethod
    def _record_and_get_banned_ips(
        cls, state_path: str, lock_path: str, ip: str | None
    ) -> set[str]:
        """503を受けたIPを共有状態にTTL付きで記録し、現在有効なBAN済みIP集合を返す。"""
        ttl_sec = env_float("KENBIYA_BANNED_IP_TTL_SEC", cls.DEFAULT_BANNED_IP_TTL_SEC)
        if ttl_sec <= 0:
            return set()
        with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
            now_wall = time.time()
            state = cls._read_shared_state(state_path)
            raw_banned = state.get("banned_ips", {})
            banned: dict[str, float] = {
                k: float(v)
                for k, v in (raw_banned.items() if isinstance(raw_banned, dict) else ())
                if isinstance(k, str)
                and isinstance(v, (int, float))
                and (now_wall - float(v)) < ttl_sec
            }
            if ip:
                banned[ip] = now_wall
            state["banned_ips"] = banned
            cls._write_shared_state(state_path, state)
            return set(banned.keys())

    @classmethod
    def _evaluate_pppoe_rotation_ip(
        cls,
        iface: str,
        old_ip: str | None,
        new_ip: str | None,
        banned_ips: set[str],
        attempt: int,
        max_attempts: int,
        wait_sec: float,
    ) -> bool:
        """PPPoE再接続後のIPを評価し、再開可能ならTrue、再ローテーションが必要ならFalseを返す。"""
        attempt_suffix = f"on attempt {attempt}/{max_attempts}"
        if not old_ip or not new_ip:
            logging.info(
                f"[Kenbiya503Recovery] IP check unavailable (iface={iface}, old_ip={old_ip}, new_ip={new_ip}); resuming."
            )
            return True
        if new_ip != old_ip and new_ip not in banned_ips:
            logging.info(
                f"[Kenbiya503Recovery] IP address changed ({iface}: {old_ip} -> {new_ip}) "
                f"{attempt_suffix}; resuming."
            )
            return True
        reason = "Reassigned recently banned IP" if new_ip != old_ip else "IP address unchanged"
        logging.warning(
            f"[Kenbiya503Recovery] {reason} ({iface}: {new_ip}) "
            f"{attempt_suffix}; disconnecting again for {wait_sec:.0f}s..."
        )
        return False

    @classmethod
    async def _rotate_pppoe_ip(
        cls,
        trigger_url: str,
        wait_sec: float,
        state_path: str,
        lock_path: str,
        *,
        interface: str | None = None,
    ) -> None:
        """503検知時のIPローテーション: 対象URLのPPPoEインターフェースを切断し wait_sec 待機後に再接続してIP確認。
        IPが変わるまで（かつBAN済みIPでないことを確認するまで）切断→待機→再接続→IP確認を繰り返す（プロセスは維持）。
        """
        try:
            from package.api.kenbiya import (
                _ensure_proxysql_tunnel_ready,
                _get_wan_pppoe_ip,
                disconnect_wan_pppoe,
                reconnect_wan_pppoe,
            )

            try:
                max_attempts = max(
                    1,
                    env_int("KENBIYA_PPPOE_ROTATE_MAX_ATTEMPTS", DEFAULT_PPPOE_ROTATE_MAX_ATTEMPTS),
                )
            except ValueError:
                max_attempts = 24

            iface = interface or cls._resolve_pppoe_interface_for_url(trigger_url)
            old_ip = _get_wan_pppoe_ip(interface=iface)
            banned_ips = cls._record_and_get_banned_ips(state_path, lock_path, old_ip)
            for attempt in range(1, max_attempts + 1):
                if cls._prepare_retry_attempt(
                    attempt, trigger_url, iface, interface, lock_path, state_path, wait_sec
                ):
                    break

                logging.warning(
                    f"[Kenbiya503Recovery] HTTP 503 detected ({trigger_url}); "
                    f"attempt {attempt}/{max_attempts} (iface={iface}, old_ip={old_ip}): "
                    f"disconnecting {iface} and sleeping {wait_sec:.0f}s..."
                )
                disconnect_wan_pppoe(interface=iface)
                if await cls._sleep_with_interface_switch_check(
                    trigger_url, iface, wait_sec, allow_switch=(interface is None)
                ):
                    break
                logging.info(
                    f"[Kenbiya503Recovery] Reconnecting {iface} and reloading routing "
                    f"(attempt {attempt}/{max_attempts})..."
                )
                reconnect_wan_pppoe(interface=iface)
                new_ip = _get_wan_pppoe_ip(interface=iface)
                if cls._evaluate_pppoe_rotation_ip(
                    iface, old_ip, new_ip, banned_ips, attempt, max_attempts, wait_sec
                ):
                    break
            _ensure_proxysql_tunnel_ready()
            KenbiyaParserBase._waf_cookies = {}
        except Exception as exc:
            logging.warning(
                f"[Kenbiya503Recovery] PPPoE rotation failed: {exc}"
            )
        finally:
            with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
                now_wall = time.time()
                state = cls._read_shared_state(state_path)
                state["rotating_until"] = 0.0
                state["last_request_time"] = now_wall
                state["cooldown_window_start"] = now_wall
                state["request_timestamps"] = []
                state["ip_rotated_at"] = now_wall
                KenbiyaParserBase._last_seen_ip_rotated_at = now_wall
                cls._write_shared_state(state_path, state)

    @classmethod
    def _resolve_pppoe_rotate_wait_sec(cls, url: str) -> float:
        return resolve_pppoe_rotate_wait_sec(url)

    @classmethod
    async def _handle_503_with_pppoe_recovery(
        cls, url: str, route: KenbiyaRoute | None = None
    ) -> bool:
        """HTTP 503受信時にプロセスを終了せず、PPPoE解放・待機・再接続・IP変更確認で復旧する。
        復旧を実行・待機した場合はTrue（呼び出し元で同一URLをリトライ）、無効時はFalseを返す。
        """
        if not cls._is_cross_process_coordination_enabled():
            return False
        if env_bool("KENBIYA_503_PPPOE_RECOVERY_DISABLED", False):
            return False
        from package.utils.kenbiya_config import get_router_host, get_router_password

        if not (get_router_host() and get_router_password()):
            return False
        iface = route.interface if route is not None else cls._resolve_pppoe_interface_for_url(url)
        wait_sec = route.rotate_wait_sec if route is not None else cls._resolve_pppoe_rotate_wait_sec(url)
        state_url = url if iface == get_detail_pppoe_interface() else ""
        state_path = cls._get_state_path_for_url(state_url)
        lock_path = f"{state_path}.lock"
        should_rotate = False
        sleep_duration = 0.0

        with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
            now_wall = time.time()
            state = cls._read_shared_state(state_path)
            rotating_until = state.get("rotating_until", 0.0)
            if rotating_until > now_wall:
                sleep_duration = rotating_until - now_wall
            else:
                should_rotate = True
                state["rotating_until"] = now_wall + wait_sec + 15.0
                state["last_request_time"] = state["rotating_until"]
                state["request_timestamps"] = []
                cls._write_shared_state(state_path, state)

        if should_rotate:
            await cls._rotate_pppoe_ip(url, wait_sec, state_path, lock_path, interface=iface)
        elif sleep_duration > 0:
            while sleep_duration > 0:
                chunk_sleep = min(sleep_duration, 1.0)
                logging.info(
                    f"[Kenbiya503Recovery] Another process is rotating PPPoE; sleeping {chunk_sleep:.1f}s (rem {sleep_duration:.1f}s) before resuming ({url})"
                )
                await asyncio.sleep(chunk_sleep)
                sleep_duration = cls.get_active_rotation_remaining_seconds(state_url)
            await cls._sleep_recovery_resume_jitter(url)
        return True

    @classmethod
    async def _sleep_recovery_resume_jitter(cls, url: str) -> None:
        """IPローテーション復帰時に複数プロセスが一斉にウォームアップ・一覧取得しないようランダム遅延を入れる。"""
        max_jitter = env_float("KENBIYA_RECOVERY_RESUME_JITTER_MAX", DEFAULT_RECOVERY_RESUME_JITTER_MAX_SEC)
        if max_jitter <= 0:
            return
        jitter_sec = random.uniform(
            DEFAULT_RECOVERY_RESUME_JITTER_MIN_SEC,
            max(DEFAULT_RECOVERY_RESUME_JITTER_MIN_SEC, max_jitter),
        )
        logging.info(
            f"[Kenbiya503Recovery] Staggering post-rotation resume by {jitter_sec:.1f}s ({url})"
        )
        await asyncio.sleep(jitter_sec)

    @classmethod
    def _disconnect_pppoe_on_503(cls, url: str) -> None:
        """503停止時にルーターの対象 PPPoE インターフェースを切断する（IPローテーション・過負荷保護）"""
        if env_bool("KENBIYA_503_PPPOE_DISCONNECT_DISABLED", False):
            return
        try:
            from package.api.kenbiya import disconnect_wan_pppoe

            iface = cls._resolve_pppoe_interface_for_url(url)
            logging.warning(
                f"[Kenbiya503Circuit] Disconnecting {iface} due to HTTP 503 ({url})"
            )
            disconnect_wan_pppoe(interface=iface)
        except Exception as exc:
            logging.warning(
                f"[Kenbiya503Circuit] Failed to disconnect PPPoE interface on 503: {exc}"
            )

    @classmethod
    def _record_503_circuit_open(cls, url: str) -> None:
        """HTTP 503検知時に全プロセス共通のクールダウン時刻を記録し、wan_pppoeを切断する"""
        if not cls._is_cross_process_coordination_enabled():
            return
        cooldown_sec = env_float("KENBIYA_503_CIRCUIT_COOLDOWN_SEC", DEFAULT_503_CIRCUIT_COOLDOWN_SEC)
        if cooldown_sec <= 0:
            return
        state_path = cls._get_rate_limit_state_path()
        lock_path = f"{state_path}.lock"
        now_wall = time.time()
        open_until = now_wall + cooldown_sec
        should_disconnect = False
        with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
            state = cls._read_shared_state(state_path)
            prev_open_until = state.get("circuit_open_until", 0.0)
            if prev_open_until <= now_wall:
                should_disconnect = True
            state["circuit_open_until"] = max(prev_open_until, open_until)
            cls._write_shared_state(state_path, state)
        logging.warning(
            f"[Kenbiya503Circuit] Opened shared 503 circuit breaker for {cooldown_sec:.0f}s (trigger: {url})"
        )
        if should_disconnect:
            cls._disconnect_pppoe_on_503(url)

    @staticmethod
    def _env_int(name: str, default: int) -> int:
        return env_int(name, default)

    @staticmethod
    def _env_float(name: str, default: float) -> float:
        return env_float(name, default)

    @classmethod
    def _compute_shared_throttle_delay(
        cls, state: dict[str, Any], now_wall: float, min_interval: float, jitter: float
    ) -> float:
        circuit_open_until = state.get("circuit_open_until", 0.0)
        if circuit_open_until > now_wall:
            remaining = circuit_open_until - now_wall
            raise ServerBusyException(
                f"Kenbiya shared 503 circuit breaker active ({remaining:.1f}s remaining)"
            )
        rotating_until = state.get("rotating_until", 0.0)
        if rotating_until > now_wall:
            return rotating_until - now_wall

        last_wall = state.get("last_request_time", 0.0)
        target_wall = max(now_wall, last_wall + min_interval + jitter)

        max_rpm = env_int("KENBIYA_GLOBAL_MAX_RPM", DEFAULT_GLOBAL_MAX_RPM)
        window_start = target_wall - 60.0
        recent_ts = [t for t in state.get("request_timestamps", []) if t > window_start]
        if max_rpm > 0 and len(recent_ts) >= max_rpm:
            oldest_in_window = recent_ts[len(recent_ts) - max_rpm]
            target_wall = max(
                target_wall, oldest_in_window + 60.0 + random.uniform(0.5, 1.5)
            )

        total_requests = int(state.get("total_requests", 0)) + 1
        pause_every = env_int("KENBIYA_LONG_PAUSE_EVERY", DEFAULT_LONG_PAUSE_EVERY)
        if pause_every > 0 and total_requests % pause_every == 0:
            pause_sec = env_float("KENBIYA_LONG_PAUSE_SEC", DEFAULT_LONG_PAUSE_SEC)
            if pause_sec > 0:
                target_wall += pause_sec + random.uniform(0.0, 5.0)

        recent_ts.append(target_wall)
        state["request_timestamps"] = recent_ts[-200:]
        state["total_requests"] = total_requests
        state["last_request_time"] = target_wall
        return target_wall - now_wall

    @classmethod
    def _resolve_min_interval(cls, url: str = "") -> float:
        """一覧ページと詳細ページ(/re_)で最小リクエスト間隔を分離解決する。"""
        return resolve_min_interval_sec(url)

    @classmethod
    def _sync_ip_rotation_cookie_invalidation(cls, state: dict[str, Any]) -> bool:
        rotated_at = float(state.get("ip_rotated_at") or 0.0)
        last_seen = float(getattr(KenbiyaParserBase, "_last_seen_ip_rotated_at", 0.0))
        if rotated_at > last_seen:
            cls._invalidate_waf_cookies()
            KenbiyaParserBase._last_seen_ip_rotated_at = rotated_at
            return True
        return False

    @classmethod
    async def _throttle_before_request(cls, url: str = "") -> None:
        """リクエスト送信間隔を全プロセス共通のファイルロックで担保し、503サーキットブレーカーを共有する"""
        if os.getenv("KENBIYA_THROTTLE_DISABLED", "false").lower() in ("true", "1"):
            return
        min_interval = cls._resolve_min_interval(url)
        jitter = random.uniform(1.5, 2.5)

        if cls._is_cross_process_coordination_enabled():
            state_path = cls._get_state_path_for_url(url)
            lock_path = f"{state_path}.lock"
            waited_for_rotation = False
            with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
                now_wall = time.time()
                state = cls._read_shared_state(state_path)
                cls._sync_ip_rotation_cookie_invalidation(state)
                waited_for_rotation = float(state.get("rotating_until") or 0.0) > now_wall
                sleep_duration = cls._compute_shared_throttle_delay(
                    state, now_wall, min_interval, jitter
                )
                cls._write_shared_state(state_path, state)
            if sleep_duration > 0:
                await asyncio.sleep(sleep_duration)
            if waited_for_rotation:
                with KenbiyaParserBase._request_lock, cls._acquire_file_lock(lock_path):
                    cls._sync_ip_rotation_cookie_invalidation(cls._read_shared_state(state_path))
                await cls._sleep_recovery_resume_jitter(url)
            return

        with KenbiyaParserBase._request_lock:
            now = time.monotonic()
            target_time = max(
                now, KenbiyaParserBase._last_request_time + min_interval + jitter
            )
            sleep_duration = target_time - now
            KenbiyaParserBase._last_request_time = target_time
        if sleep_duration > 0:
            await asyncio.sleep(sleep_duration)

    @staticmethod
    async def _goto_with_home_warmup(page: Any, url: str) -> Any:
        if url.rstrip("/") != KENBIYA_HOME_URL.rstrip("/"):
            home_resp = await page.goto(
                KENBIYA_HOME_URL,
                wait_until="domcontentloaded",
                timeout=DEFAULT_PLAYWRIGHT_GOTO_TIMEOUT_MS,
            )
            home_status = getattr(home_resp, "status", None)
            if isinstance(home_status, int) and home_status in (403, 429):
                raise ServerBusyException(
                    f"Kenbiya Playwright home warmup blocked (HTTP {home_status}): {url}"
                )
        return await page.goto(
            url,
            wait_until="domcontentloaded",
            timeout=DEFAULT_PLAYWRIGHT_GOTO_TIMEOUT_MS,
        )

    @staticmethod
    async def _safe_close_async(obj: Any, label: str, timeout_sec: float = 5.0) -> None:
        """Close a Playwright/session object with bounded timeout, tolerating sync mocks."""
        import contextlib
        import inspect

        if obj is None:
            return
        close_fn = getattr(obj, "close", None)
        if not callable(close_fn):
            return
        try:
            res = close_fn()
            if inspect.isawaitable(res):
                await asyncio.wait_for(asyncio.shield(res), timeout=timeout_sec)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                res2 = close_fn()
                if inspect.isawaitable(res2):
                    await asyncio.wait_for(res2, timeout=timeout_sec)
            raise
        except Exception as exc:  # noqa: BLE001
            logging.debug(f"[KenbiyaCleanup] {label} close warning: {exc}")

    @classmethod
    def _get_playwright_max_slots(cls) -> int:
        raw = (
            os.getenv("KENBIYA_PLAYWRIGHT_MAX_CONCURRENCY")
            or os.getenv("PLAYWRIGHT_MAX_CONCURRENT_BROWSERS")
            or ""
        ).strip()
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
        return 1

    async def _fetch_with_playwright(self, url: str) -> bytes:
        from package.utils.playwright_utils import (
            LOW_MEMORY_CHROMIUM_ARGS,
            PlaywrightMemoryExhaustedError,
            managed_playwright_browser,
            merge_chromium_args,
        )

        logging.info(f"Kenbiya Playwright fallback fetching: {url}")
        pw_proxy = self._build_playwright_proxy_config()
        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "args": merge_chromium_args([_DISABLE_AUTOMATION_ARG], LOW_MEMORY_CHROMIUM_ARGS),
        }
        if pw_proxy:
            launch_kwargs["proxy"] = pw_proxy
            logging.info("Kenbiya Playwright launched with residential proxy")

        # ギガ浪費防止・メモリ削減: 画像、フォント、メディア、スタイルシート等の不要アセットをルート遮断 (Issue #1484, #1486)
        STATIC_ASSET_PATTERN = re.compile(
            r"\.(png|jpg|jpeg|gif|webp|svg|ico|css|woff2?|ttf|eot)(\?.*)?$",
            re.IGNORECASE,
        )

        async def _block_unnecessary_resources(route: Any) -> None:
            req = route.request
            res_type = getattr(req, "resource_type", "")
            req_url = getattr(req, "url", "")
            if res_type in {"image", "media", "font", "stylesheet", "other"} or (
                isinstance(req_url, str) and STATIC_ASSET_PATTERN.search(req_url)
            ):
                await route.abort()
            else:
                await route.continue_()

        try:
            async with managed_playwright_browser(
                launch_kwargs=launch_kwargs,
                max_slots=self._get_playwright_max_slots(),
            ) as browser:
                context = await browser.new_context(
                    user_agent=self._get_next_user_agent(),
                    viewport={"width": 1280, "height": 720},
                    locale="ja-JP",
                    timezone_id="Asia/Tokyo",
                )
                try:
                    await context.add_init_script(
                        "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
                    )
                    page = await context.new_page()
                    await page.route(
                        STATIC_ASSET_PATTERN,
                        _block_unnecessary_resources,
                    )
                    try:
                        resp = await self._goto_with_home_warmup(page, url)
                        resp_status = getattr(resp, "status", None)
                        if isinstance(resp_status, int) and resp_status in (403, 429):
                            raise ServerBusyException(
                                f"Kenbiya Playwright WAF/403 blocked (HTTP {resp_status}): {url}"
                            )
                        await page.wait_for_timeout(1500)
                        content_str = await page.content()
                        return content_str.encode("utf-8")
                    finally:
                        await self._safe_close_async(page, "kenbiya_pw_page")
                finally:
                    await self._safe_close_async(context, "kenbiya_pw_context")
        except PlaywrightMemoryExhaustedError as mem_err:
            raise ServerBusyException(
                f"Kenbiya Playwright skipped due to low memory headroom: {mem_err}"
            ) from mem_err

    async def _try_playwright_on_403(
        self, session: aiohttp.ClientSession, status: int, url: str
    ) -> bytes | None:
        if status not in (403, 429) or not isinstance(session, aiohttp.ClientSession):
            return None
        try:
            pw_bytes = await self._fetch_with_playwright(url)
            if pw_bytes and b"403 Forbidden" not in pw_bytes[:512] and b"429 Too Many Requests" not in pw_bytes[:512]:
                return pw_bytes
        except ServerBusyException:
            raise
        except Exception as pw_err:
            logging.warning(f"Kenbiya Playwright fallback failed for {url}: {pw_err}")
        return None

    @staticmethod
    def _is_not_found_html(content: bytes | str | None) -> bool:
        if not content:
            return False
        text = content.decode("utf-8", errors="ignore") if isinstance(content, bytes) else str(content)
        return (
            'id="not_found"' in text
            or "id='not_found'" in text
            or "error_datalayer_parameter_notfound" in text
            or "ページが見つかりませんでした" in text
            or "お探しの情報は見つかりませんでした" in text
        )

    async def _handle_response_or_403(
        self,
        session: aiohttp.ClientSession,
        response: aiohttp.ClientResponse,
        url: str,
        attempt: int,
        max_timeouts: int,
    ) -> Optional[bytes]:
        if response.status in (403, 429):
            # Issue #2299: Kenbiya returns HTTP 403 with a disguised id="not_found" HTML page
            # even for https://www.kenbiya.com/ when blocking cloud/datacenter IPs.
            # Never treat HTTP 403 as ListingEndedException; attempt Playwright fallback and
            # raise ServerBusyException if blocked.
            pw_content = await self._try_playwright_on_403(session, response.status, url)
            if pw_content is not None:
                if self._is_not_found_html(pw_content):
                    raise ListingEndedException(
                        f"Kenbiya listing not found (Playwright HTTP 200/404 not_found page): {url}"
                    )
                return pw_content
            if response.status == 403:
                raise ServerBusyException(f"Kenbiya WAF/403 blocked: {url}")
        return await self._handle_response(response, url, attempt, max_timeouts)

    _waf_cookies: dict[str, str] = {}
    _waf_user_agent: str | None = None
    _waf_cookies_fetched_at: float = 0.0
    _waf_cookie_version: int = 0
    _detail_waf_cookies: dict[str, str] = {}
    _detail_waf_user_agent: str | None = None
    _detail_waf_cookies_fetched_at: float = 0.0
    _detail_waf_proxy_url: str | None = None
    WAF_COOKIE_TTL_SEC: float = env_float("KENBIYA_WAF_COOKIE_TTL_SEC", DEFAULT_WAF_COOKIE_TTL_SEC)

    @classmethod
    def _invalidate_waf_cookies(cls) -> None:
        """キャッシュ済み WAF Cookie（一覧・詳細両方）を破棄し、再利用中の curl_cffi セッションを次回リセットさせる。"""
        cls._waf_cookies = {}
        cls._waf_cookies_fetched_at = 0.0
        cls._detail_waf_cookies = {}
        cls._detail_waf_cookies_fetched_at = 0.0
        cls._detail_waf_proxy_url = None
        cls._waf_cookie_version += 1

    _waf_pw: Any = None
    _waf_pw_by_loop: dict[int, tuple[Any, Any]] = {}
    _waf_browsers: dict[Any, Any] = {}
    _waf_warmup_locks: dict[tuple[int, str], asyncio.Lock] = {}

    @classmethod
    def _get_waf_warmup_lock(cls, kind: str) -> asyncio.Lock:
        """Return a per-(event_loop, kind) asyncio.Lock to prevent thundering-herd Chrome launches."""
        loop = asyncio.get_running_loop()
        loop_id = id(loop)
        # Prune locks belonging to closed event loops
        stale_keys = [k for k in cls._waf_warmup_locks if k[0] != loop_id and len(cls._waf_warmup_locks) > 16]
        for k in stale_keys:
            cls._waf_warmup_locks.pop(k, None)
        key = (loop_id, kind)
        lock = cls._waf_warmup_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            cls._waf_warmup_locks[key] = lock
        return lock

    @classmethod
    async def close_persistent_waf_browsers(cls) -> None:
        """Close any persistent WAF browsers/Playwright drivers tracked on the current event loop."""
        import contextlib

        try:
            current_loop = asyncio.get_running_loop()
            loop_id = id(current_loop)
        except RuntimeError:
            return

        loop_browser_keys = [
            key for key in cls._waf_browsers if isinstance(key, tuple) and key and key[0] == loop_id
        ]
        for key in loop_browser_keys:
            browser = cls._waf_browsers.pop(key, None)
            await cls._safe_close_async(browser, "persistent_waf_browser")

        pw_entry = cls._waf_pw_by_loop.pop(loop_id, None)
        if pw_entry is not None:
            pw = pw_entry[1]
            stop_fn = getattr(pw, "stop", None)
            if callable(stop_fn):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(stop_fn()), timeout=5.0)
            if cls._waf_pw is pw:
                cls._waf_pw = None

    @classmethod
    async def _get_persistent_waf_browser(cls, proxy_url: str | None = None) -> Any:
        """WAF Cookie 取得用の実 Chrome を (イベントループ, プロキシ) 単位で常駐保持し、
        別スレッド／別イベントループ跨ぎの Playwright デッドロックを防ぐ。"""
        import contextlib
        from playwright.async_api import async_playwright

        current_loop = asyncio.get_running_loop()
        loop_id = id(current_loop)
        key = (loop_id, proxy_url or "")

        if cls._waf_pw is None and cls._waf_pw_by_loop:
            cls._waf_pw_by_loop.clear()

        pw_entry = cls._waf_pw_by_loop.get(loop_id)
        if pw_entry is not None and pw_entry[0] is current_loop:
            pw = pw_entry[1]
            browser = cls._waf_browsers.get(key)
            if browser is not None:
                with contextlib.suppress(Exception):
                    if browser.is_connected():
                        return browser
                cls._waf_browsers.pop(key, None)
        else:
            cls._waf_browsers.pop(key, None)
            pw = await async_playwright().start()
            cls._waf_pw_by_loop[loop_id] = (current_loop, pw)
            cls._waf_pw = pw

        browser = await cls._launch_waf_browser(pw, proxy_url=proxy_url)
        cls._waf_browsers[key] = browser
        return browser

    @classmethod
    async def _launch_waf_browser(cls, pw: Any, proxy_url: str | None = None) -> Any:
        """WAF Cookie 取得用ブラウザを起動する。実 Chrome 不在時（Cloud Run 等）は Playwright バンドル Chromium (headless=True) へ自動フォールバックする。"""
        from package.utils.playwright_utils import (
            LOW_MEMORY_CHROME_CHANNEL_ARGS,
            LOW_MEMORY_CHROMIUM_ARGS,
            build_chromium_launch_kwargs,
            merge_chromium_args,
        )

        use_headless_first = env_bool("KENBIYA_WAF_HEADLESS", False)
        if not use_headless_first:
            launch_kwargs: dict[str, Any] = {
                "channel": "chrome",
                "headless": False,
                "args": merge_chromium_args([_DISABLE_AUTOMATION_ARG], LOW_MEMORY_CHROME_CHANNEL_ARGS),
            }
            if proxy_url:
                launch_kwargs["proxy"] = {"server": proxy_url}
            try:
                return await pw.chromium.launch(**launch_kwargs)
            except Exception as e:
                logging.info(
                    "Kenbiya WAF browser falling back to headless bundled Chromium (system chrome unavailable): %s",
                    e,
                )

        fallback_kwargs: dict[str, Any] = {
            "headless": True,
            "args": merge_chromium_args([_DISABLE_AUTOMATION_ARG], LOW_MEMORY_CHROMIUM_ARGS),
        }
        if proxy_url:
            fallback_kwargs["proxy"] = {"server": proxy_url}
        return await pw.chromium.launch(**build_chromium_launch_kwargs(pw.chromium, **fallback_kwargs))

    @classmethod
    async def _fetch_chrome_waf_cookies(
        cls, proxy_url: str | None = None
    ) -> tuple[dict[str, str], str | None]:
        """一時起動した Chrome（不在時は headless Chromium）で WAF Cookie と User-Agent を取得し、
        動的メモリ制御ゲート＋PID追跡＋タイムアウト付きクローズで確実にブラウザとドライバを終了する。"""
        import inspect
        from package.utils.playwright_utils import managed_playwright_browser

        async def _abort_heavy_waf_assets(route: Any) -> None:
            res_type = getattr(getattr(route, "request", None), "resource_type", "")
            if res_type in {"image", "media", "font"}:
                await route.abort()
            else:
                await route.continue_()

        async with managed_playwright_browser(
            launch_fn=lambda pw: cls._launch_waf_browser(pw, proxy_url=proxy_url),
            max_slots=cls._get_playwright_max_slots(),
        ) as browser:
            context = None
            page = None
            try:
                context = await browser.new_context()
                page = await context.new_page()
                route_fn = getattr(page, "route", None)
                if inspect.iscoroutinefunction(route_fn):
                    await route_fn("**/*", _abort_heavy_waf_assets)
                await page.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
                )
                await page.goto(
                    KENBIYA_HOME_URL,
                    wait_until="domcontentloaded",
                    timeout=DEFAULT_WAF_WARMUP_GOTO_TIMEOUT_MS,
                )
                ua = await page.evaluate("navigator.userAgent")
                cookies = {c["name"]: c["value"] for c in await context.cookies()}
                return cookies, ua
            finally:
                await cls._safe_close_async(page, "waf_page")
                await cls._safe_close_async(context, "waf_context")

    @classmethod
    async def _warmup_detail_waf_cookies(
        cls, proxy_url: str | None = None, force: bool = False
    ) -> None:
        """詳細ルート用プロキシ経由で詳細専用 WAF Cookie と User-Agent を排他ロック付きで取得する。"""
        if env_bool("KENBIYA_WAF_WARMUP_DISABLED", False):
            return

        def _needs_refresh() -> tuple[bool, bool, bool]:
            p_changed = bool(cls._detail_waf_proxy_url and proxy_url and cls._detail_waf_proxy_url != proxy_url)
            expired = (
                cls._detail_waf_cookies_fetched_at > 0.0
                and (time.monotonic() - cls._detail_waf_cookies_fetched_at) >= cls.WAF_COOKIE_TTL_SEC
            )
            needed = force or not cls._detail_waf_cookies or expired or p_changed
            return needed, expired, p_changed

        needed, _, _ = _needs_refresh()
        if not needed:
            return

        async with cls._get_waf_warmup_lock("detail"):
            needed, is_expired, proxy_changed = _needs_refresh()
            if not needed:
                return
            if is_expired or proxy_changed:
                cls._detail_waf_cookies = {}
                cls._detail_waf_cookies_fetched_at = 0.0
                cls._detail_waf_proxy_url = None
            try:
                cookies, ua = await cls._fetch_chrome_waf_cookies(proxy_url=proxy_url)
                if cookies:
                    cls._detail_waf_cookies = cookies
                    cls._detail_waf_cookies_fetched_at = time.monotonic()
                    cls._detail_waf_proxy_url = proxy_url
                    cls._waf_cookie_version += 1
                if ua:
                    cls._detail_waf_user_agent = ua
            except Exception as e:
                logging.warning(f"Kenbiya detail WAF cookie warmup skipped: {e}")

    @classmethod
    async def _warmup_waf_cookies(cls, force: bool = False) -> None:
        """WAF 通過済み Cookie と User-Agent を排他ロック付きで取得・キャッシュする。"""
        if env_bool("KENBIYA_WAF_WARMUP_DISABLED", False):
            return

        def _needs_refresh() -> tuple[bool, bool]:
            expired = (
                cls._waf_cookies_fetched_at > 0.0
                and (time.monotonic() - cls._waf_cookies_fetched_at) >= cls.WAF_COOKIE_TTL_SEC
            )
            needed = force or not cls._waf_cookies or expired
            return needed, expired

        needed, _ = _needs_refresh()
        if not needed:
            return

        async with cls._get_waf_warmup_lock("list"):
            needed, is_expired = _needs_refresh()
            if not needed:
                return
            if is_expired:
                cls._invalidate_waf_cookies()
            try:
                cookies, ua = await cls._fetch_chrome_waf_cookies()
                if cookies:
                    cls._waf_cookies = cookies
                    cls._waf_cookies_fetched_at = time.monotonic()
                    cls._waf_cookie_version += 1
                if ua:
                    cls._waf_user_agent = ua
            except Exception as e:
                logging.warning(f"Kenbiya WAF cookie warmup skipped: {e}")

    @staticmethod
    def _is_stale_tokyo_fallback(url: str, raw_bytes: bytes) -> bool:
        """WAF Cookie 失効時に健美家が HTTP 200 で東京都1ページ目を返すフォールバックを検知する。"""
        if "/re_" in url:
            return False
        page_match = re.search(r"/n-(\d+)/", url)
        is_paginated = page_match is not None and int(page_match.group(1)) >= 2
        is_non_tokyo_area = bool(
            re.search(r"/pp\d+/[a-z]+/(?!tokyo/)[^/]+/", url)
        )
        if not is_paginated and not is_non_tokyo_area:
            return False
        soup = BeautifulSoup(raw_bytes, "html.parser")
        next_href = ""
        next_tag = soup.select_one('li.next a, a[rel="next"], a.next')
        if next_tag is not None:
            next_href = str(next_tag.get("href") or "")
        has_tokyo_page2_next = bool(re.search(r"/pp\d+/s/tokyo/n-2/?$", next_href))
        h1_text = ""
        h1_tag = soup.find("h1")
        if h1_tag is not None:
            h1_text = h1_tag.get_text(strip=True)
        if is_non_tokyo_area and (has_tokyo_page2_next or "東京都の" in h1_text):
            return True
        if is_paginated and has_tokyo_page2_next:
            return True
        return False

    _IMPERSONATE_PROFILES = (
        "chrome124", "chrome131", "chrome133a", "chrome136", "chrome142", "chrome145", "chrome146",
    )
    _ACCEPT_LANGUAGES = (
        "ja,en-US;q=0.9,en;q=0.8",
        "ja-JP,ja;q=0.9,en-US;q=0.8,en;q=0.7",
        "ja;q=1.0,en;q=0.5",
        "ja-JP,ja;q=0.9",
        "ja,en;q=0.9,en-US;q=0.8",
        "ja-JP,en-US;q=0.9,en;q=0.8",
        "ja;q=0.9,en-US;q=0.8,en;q=0.7",
        "ja-JP,ja;q=0.8,en-US;q=0.6,en;q=0.4",
    )

    _REFERERS = (
        KENBIYA_HOME_URL,
        "https://www.kenbiya.com/pp1/",
        "https://www.kenbiya.com/pp8/",
        "https://www.google.co.jp/",
        "https://www.google.com/",
    )
    _ACCEPT_ENCODINGS = (
        "gzip, deflate, br, zstd",
        "gzip, deflate, br",
        "gzip, deflate",
    )

    _session_impersonate: str | None = None
    _session_accept_language: str | None = None
    _last_seen_ip_rotated_at: float = 0.0

    @classmethod
    def _select_impersonate_for_ua(cls, user_agent: str | None) -> str:
        """実 Chrome UA のメジャーバージョンに最も近い curl_cffi impersonate プロファイルを選択する。"""
        if not user_agent:
            return cls._IMPERSONATE_PROFILES[-1]
        match = re.search(r"Chrome/(\d+)", user_agent)
        if not match:
            return cls._IMPERSONATE_PROFILES[-1]
        target_major = int(match.group(1))
        parsed: list[tuple[int, str]] = []
        for profile in cls._IMPERSONATE_PROFILES:
            pm = re.match(r"chrome(\d+)", profile)
            if pm:
                parsed.append((int(pm.group(1)), profile))
        if not parsed:
            return cls._IMPERSONATE_PROFILES[-1]
        exact = [p for ver, p in parsed if ver == target_major]
        if exact:
            return exact[0]
        lower_or_eq = [(ver, p) for ver, p in parsed if ver <= target_major]
        if lower_or_eq:
            return max(lower_or_eq, key=lambda x: x[0])[1]
        return min(parsed, key=lambda x: x[0])[1]

    @staticmethod
    def _log_503_diagnostics(
        url: str,
        impersonate: str,
        req_headers: dict[str, str],
        resp: Any,
    ) -> None:
        """HTTP 503 受信時のヘッダ・本文先頭・TLSプロファイル/UA を診断ログに記録する。"""
        try:
            raw_headers = getattr(resp, "headers", None) or {}
            lower_headers = {str(k).lower(): str(v) for k, v in dict(raw_headers).items()}
            pick_keys = (
                "server",
                "retry-after",
                "content-type",
                "cf-ray",
                "x-amz-cf-id",
                "x-amz-cf-pop",
                "via",
                "x-cache",
            )
            picked = {k: lower_headers[k] for k in pick_keys if k in lower_headers}
            content = getattr(resp, "content", b"") or b""
            snippet = (
                content[:400]
                .decode("utf-8", errors="replace")
                .replace("\r", " ")
                .replace("\n", " ")
                .strip()
            )
            logging.warning(
                f"[Kenbiya503Diag] url={url} impersonate={impersonate} "
                f"ua={req_headers.get('User-Agent', '')!r} "
                f"headers={picked} body_head={snippet!r}"
            )
        except Exception as exc:
            logging.warning(f"[Kenbiya503Diag] failed to log diagnostics for {url}: {exc}")

    @classmethod
    def _derive_natural_referer(cls, url: str) -> str:
        """詳細ページURLから自然な親一覧ページURLをRefererとして生成する (#2474)。"""
        if "/re_" in url:
            parent = url.split("/re_", 1)[0].rstrip("/") + "/"
            if parent.startswith("https://www.kenbiya.com/"):
                return parent
        return random.choice(cls._REFERERS)

    _shared_cffi_sessions: dict[tuple[int, str], dict[str, Any]] = {}

    @classmethod
    def _prune_closed_loop_cffi_sessions(cls) -> None:
        closed_keys = [
            key
            for key, entry in cls._shared_cffi_sessions.items()
            if entry and entry.get("loop") is not None and entry["loop"].is_closed()
        ]
        for key in closed_keys:
            cls._shared_cffi_sessions.pop(key, None)

    @classmethod
    async def close_shared_cffi_sessions(cls) -> None:
        """Close all shared curl_cffi AsyncSession instances bound to the current event loop."""
        try:
            current_loop = asyncio.get_running_loop()
            loop_id = id(current_loop)
        except RuntimeError:
            return
        cls._prune_closed_loop_cffi_sessions()
        loop_keys = [key for key in cls._shared_cffi_sessions if key[0] == loop_id]
        for key in loop_keys:
            entry = cls._shared_cffi_sessions.pop(key, None)
            if entry and entry.get("session") is not None:
                await cls._safe_close_async(entry["session"], f"shared_cffi_{key[1]}")

    async def _get_or_create_cffi_session(self, impersonate: str) -> Any:
        """curl_cffi.requests.AsyncSession をイベントループ単位で共有再利用し、
        パーサー使い捨て生成による大量の libcurl セッションメモリリークを防ぐ。"""
        from curl_cffi.requests import AsyncSession

        current_loop = asyncio.get_running_loop()
        self._prune_closed_loop_cffi_sessions()
        key = (id(current_loop), "list")
        entry = KenbiyaParserBase._shared_cffi_sessions.get(key)
        if (
            entry is not None
            and entry.get("loop") is current_loop
            and entry.get("version") == self._waf_cookie_version
            and entry.get("impersonate") == impersonate
            and entry.get("session_cls") is AsyncSession
        ):
            session = entry["session"]
            self._cffi_session = session
            self._cffi_session_loop = current_loop
            self._cffi_session_version = self._waf_cookie_version
            return session
        if entry is not None and entry.get("session") is not None:
            await self._safe_close_async(entry["session"], "previous_cffi_session")
        session = AsyncSession(impersonate=impersonate)
        if self._waf_cookies:
            session.cookies.update(dict(self._waf_cookies))
        KenbiyaParserBase._shared_cffi_sessions[key] = {
            "session": session,
            "loop": current_loop,
            "version": self._waf_cookie_version,
            "impersonate": impersonate,
            "session_cls": AsyncSession,
        }
        self._cffi_session = session
        self._cffi_session_loop = current_loop
        self._cffi_session_version = self._waf_cookie_version
        return session

    @staticmethod
    def _resolve_list_proxy_url(url: str) -> str | None:
        """一覧ページ用の専用プロキシ(BB.excite wan_pp2 等)が設定されていれば返す。"""
        if is_kenbiya_detail_url(url):
            return None
        return get_list_proxy_url()

    @staticmethod
    def _resolve_detail_proxy_url(url: str) -> str | None:
        """詳細ページ(/re_)用の専用プロキシ(楽天ひかり wan_pp1 等)が設定されていれば返す。"""
        if not is_kenbiya_detail_url(url):
            return None
        return get_detail_proxy_url()

    async def _get_or_create_detail_cffi_session(
        self, impersonate: str, proxy_url: str | None = None
    ) -> Any:
        """詳細ページ専用の独立 curl_cffi セッション（イベントループ単位で共有再利用、一覧用 Cookie と完全分離）を返す。

        新規作成・IPローテーション後・プロキシ切替後の再作成時には、旧セッションを確実に close し、
        詳細専用 WAF Cookie（`_detail_waf_cookies`）を新セッションへ反映する。
        """
        from curl_cffi.requests import AsyncSession

        current_loop = asyncio.get_running_loop()
        self._prune_closed_loop_cffi_sessions()
        key = (id(current_loop), "detail")
        entry = KenbiyaParserBase._shared_cffi_sessions.get(key)
        if (
            entry is not None
            and entry.get("loop") is current_loop
            and entry.get("version") == self._waf_cookie_version
            and entry.get("proxy") == proxy_url
            and entry.get("impersonate") == impersonate
            and entry.get("session_cls") is AsyncSession
        ):
            session = entry["session"]
            self._detail_cffi_session = session
            self._detail_cffi_session_loop = current_loop
            self._detail_cffi_session_version = self._waf_cookie_version
            self._detail_cffi_session_proxy = proxy_url
            return session
        if entry is not None and entry.get("session") is not None:
            await self._safe_close_async(entry["session"], "previous_detail_cffi_session")
        session = AsyncSession(impersonate=impersonate)
        if self._detail_waf_cookies:
            session.cookies.update(dict(self._detail_waf_cookies))
        KenbiyaParserBase._shared_cffi_sessions[key] = {
            "session": session,
            "loop": current_loop,
            "version": self._waf_cookie_version,
            "proxy": proxy_url,
            "impersonate": impersonate,
            "session_cls": AsyncSession,
        }
        self._detail_cffi_session = session
        self._detail_cffi_session_loop = current_loop
        self._detail_cffi_session_version = self._waf_cookie_version
        self._detail_cffi_session_proxy = proxy_url
        return session

    async def _get_with_curl_cffi(
        self, url: str, headers: dict[str, str], proxy_url: str | None
    ) -> tuple[int, bytes]:
        active_route = resolve_kenbiya_route_for_url(url)
        self._active_route = active_route
        is_detail_route = is_kenbiya_detail_url(url) and bool(active_route.proxy_url)
        if is_detail_route:
            await self._warmup_detail_waf_cookies(proxy_url=active_route.proxy_url)
        else:
            await self._warmup_waf_cookies()
        if is_detail_route:
            active_ua = self._detail_waf_user_agent or None
        else:
            active_ua = self._waf_user_agent or None
        env_impersonate = os.getenv("KENBIYA_IMPERSONATE")
        impersonate = env_impersonate or self._select_impersonate_for_ua(active_ua)
        KenbiyaParserBase._session_impersonate = impersonate
        if KenbiyaParserBase._session_accept_language is None:
            KenbiyaParserBase._session_accept_language = random.choice(
                self._ACCEPT_LANGUAGES
            )
        req_headers = dict(headers)
        req_headers.setdefault("Accept-Language", KenbiyaParserBase._session_accept_language)
        req_headers.setdefault("Accept-Encoding", random.choice(self._ACCEPT_ENCODINGS))
        req_headers.setdefault("Referer", self._derive_natural_referer(url))
        req_headers.setdefault("Upgrade-Insecure-Requests", "1")
        req_headers.setdefault("Sec-Fetch-Site", "same-origin")
        req_headers.setdefault("Sec-Fetch-Mode", "navigate")
        req_headers.setdefault("Sec-Fetch-Dest", "document")
        req_headers.setdefault("Sec-Fetch-User", "?1")
        if active_ua:
            req_headers["User-Agent"] = active_ua
        cffi_session = (
            await self._get_or_create_detail_cffi_session(
                impersonate, proxy_url=active_route.proxy_url
            )
            if is_detail_route
            else await self._get_or_create_cffi_session(impersonate)
        )
        effective_proxy = active_route.proxy_url or proxy_url
        req_kwargs: dict[str, Any] = {
            "headers": req_headers,
            "timeout": DEFAULT_HTTP_REQUEST_TIMEOUT_SEC,
        }
        if effective_proxy:
            req_kwargs["proxy"] = effective_proxy
        resp = await cffi_session.get(url, **req_kwargs)
        if resp.status_code == 503:
            self._log_503_diagnostics(url, impersonate, req_headers, resp)
        return resp.status_code, resp.content

    async def _handle_stale_tokyo_fallback(
        self, url: str, attempt: int, *, is_last_attempt: bool = False
    ) -> None:
        KenbiyaParserBase._invalidate_waf_cookies()
        if is_last_attempt:
            logging.warning(
                f"[KENBIYA_WAF_FALLBACK] Stale Tokyo Page 1 fallback persisted on final attempt for {url}; skipping redundant PPPoE rotation."
            )
            return
        if attempt >= 1:
            logging.warning(
                f"[KENBIYA_WAF_FALLBACK] Stale Tokyo Page 1 fallback persisted after cookie refresh for {url}; triggering PPPoE IP rotation."
            )
            await self._handle_503_with_pppoe_recovery(url, route=getattr(self, "_active_route", None))
            return
        logging.warning(
            f"[KENBIYA_WAF_FALLBACK] Detected stale Tokyo Page 1 fallback for {url}; refreshing WAF cookies."
        )

    async def _handle_curl_cffi_response(
        self,
        last_status: int,
        raw_bytes: bytes,
        url: str,
        attempt: int = 0,
        *,
        is_last_attempt: bool = False,
    ) -> bytes | None:
        if last_status == 200:
            if self._is_stale_tokyo_fallback(url, raw_bytes):
                await self._handle_stale_tokyo_fallback(
                    url, attempt, is_last_attempt=is_last_attempt
                )
                return None
            self.consecutive_timeouts = 0
            return raw_bytes
        if last_status == 403:
            KenbiyaParserBase._invalidate_waf_cookies()
            pw_content = await self._fetch_with_playwright(url)
            if pw_content is not None:
                return pw_content
        if last_status == 404:
            raise ListingEndedException(f"Listing ended (404): {url}")
        if last_status == 429:
            KenbiyaParserBase._invalidate_waf_cookies()
            await asyncio.sleep(3)
            return None
        if last_status in (500, 502, 504):
            logging.warning(
                f"[KenbiyaTransient5xx] HTTP {last_status} for {url} (attempt {attempt}); backing off before retry."
            )
            await asyncio.sleep(3)
            return None
        if last_status == 503:
            if await self._handle_503_with_pppoe_recovery(
                url, route=getattr(self, "_active_route", None)
            ):
                return None
            raise ServerBusyException(f"HTTP {last_status} for {url}")
        raise LoadPropertyPageException(f"HTTP {last_status} for {url}")

    async def _get_with_aiohttp(
        self,
        session: aiohttp.ClientSession,
        url: str,
        headers: dict[str, str],
        proxy_url: str | None,
        attempt: int,
        max_timeouts: int,
    ) -> tuple[int, bytes | None]:
        get_kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": aiohttp.ClientTimeout(total=DEFAULT_HTTP_REQUEST_TIMEOUT_SEC),
        }
        if proxy_url:
            get_kwargs["proxy"] = proxy_url
        last_status: int | None = None
        content: bytes | None = None
        async with session.get(url, **get_kwargs) as response:
            last_status = response.status
            content = await self._handle_response_or_403(
                session, response, url, attempt, max_timeouts
            )
        return last_status, content

    async def _handle_transport_error(
        self, e: Exception, url: str, max_timeouts: int
    ) -> None:
        err_lower = str(e).lower()
        is_proxy_err = any(tok in err_lower for tok in ("proxy", "curl: (7)", "curl: (28)"))
        if is_proxy_err:
            rot_rem = self.get_active_rotation_remaining_seconds(url)
            if rot_rem > 0:
                rot_waits = getattr(self, "_proxy_rotation_waits", 0) + 1
                self._proxy_rotation_waits = rot_waits
                if rot_waits <= 30:
                    wait_sec = min(max(1.0, rot_rem), 2.0)
                    logging.warning(
                        f"[KenbiyaProxyRetry] Peer PPPoE rotation in progress ({url}); "
                        f"sleeping {wait_sec:.1f}s without counting toward ServerDown "
                        f"(wait {rot_waits}/30): {e}"
                    )
                    await asyncio.sleep(wait_sec)
                    return
            self._proxy_rotation_waits = 0
            self.consecutive_timeouts = getattr(self, "consecutive_timeouts", 0) + 1
            if self.consecutive_timeouts >= max_timeouts + 3:
                raise ServerDownException(
                    f"Kenbiya proxy unresponsive after {self.consecutive_timeouts} consecutive errors: {e}"
                )
            if self.consecutive_timeouts >= 2 and rot_rem <= 0:
                logging.warning(
                    f"[KenbiyaProxyRetry] Consecutive proxy/timeout error ({url}, "
                    f"attempt {self.consecutive_timeouts}/{max_timeouts + 3}); triggering PPPoE IP rotation: {e}"
                )
                if await self._handle_503_with_pppoe_recovery(
                    url, route=getattr(self, "_active_route", None)
                ):
                    self.consecutive_timeouts = 0
                    return
            wait_sec = 10.0
            logging.warning(
                f"[KenbiyaProxyRetry] Transient proxy error ({url}); sleeping {wait_sec:.1f}s "
                f"(attempt {self.consecutive_timeouts}/{max_timeouts + 3}): {e}"
            )
            await asyncio.sleep(wait_sec)
            return
        self.consecutive_timeouts = getattr(self, "consecutive_timeouts", 0) + 1
        if self.consecutive_timeouts >= max_timeouts:
            raise ServerDownException(
                f"Kenbiya server unresponsive after {self.consecutive_timeouts} consecutive timeouts: {e}"
            )
        await asyncio.sleep(1)

    async def _getContent(self, session: aiohttp.ClientSession, url: str) -> bytes:
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
            "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
        }
        max_timeouts = getattr(self, "MAX_CONSECUTIVE_TIMEOUTS", 3)
        last_status = None
        proxy_url = self.get_proxy_url()
        import importlib.util

        use_curl_cffi = (
            type(session) is aiohttp.ClientSession
            and os.getenv("KENBIYA_USE_CURL_CFFI", "true").lower() in ("true", "1")
            and importlib.util.find_spec("curl_cffi") is not None
        )
        max_attempts = max_timeouts + (3 * int(use_curl_cffi))
        for attempt in range(max_attempts):
            headers["User-Agent"] = self._get_next_user_agent()
            await self._throttle_before_request(url)
            try:
                if use_curl_cffi:
                    last_status, raw_bytes = await self._get_with_curl_cffi(
                        url, headers, proxy_url
                    )
                    content = await self._handle_curl_cffi_response(
                        last_status,
                        raw_bytes,
                        url,
                        attempt=attempt,
                        is_last_attempt=(attempt == max_attempts - 1),
                    )
                else:
                    last_status, content = await self._get_with_aiohttp(
                        session, url, headers, proxy_url, attempt, max_timeouts
                    )
                if content is not None:
                    return content
            except (
                RateLimitedException,
                ListingEndedException,
                ServerBusyException,
                LoadPropertyPageException,
                ServerDownException,
            ):
                raise
            except (aiohttp.ClientError, OSError) as e:
                await self._handle_transport_error(e, url, max_timeouts)
        if last_status == 429:
            raise RateLimitedException(f"{RATE_LIMITED_KENBIYA_PREFIX}{url}")
        raise LoadPropertyPageException(
            f"Exceeded max retries for {url} (last_status={last_status})"
        )

    BASE_URL = "https://www.kenbiya.com"
    TOCHI_CATEGORY_PATH = "/pp5/"

    async def parsePropertyListPage(self, response: BeautifulSoup):
        detail_links = set()
        category_prefix = {"kodate": "/pp8/", "tochi": self.TOCHI_CATEGORY_PATH}.get(self.property_type)
        for a in response.find_all("a", href=re.compile(r"/pp\d+/.*?/re_\w+/")):
            raw_href = a.get("href")
            if not raw_href:
                continue
            href = raw_href[0] if isinstance(raw_href, list) else str(raw_href)
            if category_prefix and category_prefix not in href:
                continue
            full_url = href if href.startswith("http") else f"{self.BASE_URL}{href}"
            if full_url not in detail_links:
                detail_links.add(full_url)
                price = self._extract_card_price(a)
                yield ListItem(url=full_url, price=price)

    def _find_next_by_text(self, response: BeautifulSoup) -> str:
        for a in response.find_all("a"):
            if a is None:
                continue
            text = a.get_text(strip=True)
            if ("次へ" in text or "次のページ" in text or text == ">") and a.has_attr(
                "href"
            ):
                href = str(a["href"])
                return urljoin(self.BASE_URL, href)
        return ""

    async def parseNextPage(self, response: BeautifulSoup):
        # ページネーション: li.next a, a[rel="next"], または「次へ」リンク
        next_tag = response.select_one('li.next a, a[rel="next"], a.next')
        if next_tag is not None:
            href = next_tag.get("href")
            if href:
                return urljoin(self.BASE_URL, str(href))
        return self._find_next_by_text(response)

    async def parseRootPage(self, response: BeautifulSoup):
        yielded = 0
        async for item in self.parsePropertyListPage(response):
            yielded += 1
            yield item
        if yielded == 0:
            raise ServerBusyException(
                "Kenbiya root page returned 0 items (WAF/blocked)"
            )

    @staticmethod
    def _clean_spec_value(text: str) -> str:
        """項目の見方・用語解説などのヘルプ文を除去または除外してスペック値を返す"""
        if not text:
            return ""
        clean = text.strip()
        # 1. ヘルプリンク付加テキスト（情報の見方を表示 等）を除去
        for link_word in ["情報の見方を表示", "見方を表示", "マークを表示"]:
            for pattern in [f"({link_word})", f"（{link_word}）", link_word]:
                clean = clean.replace(pattern, "").strip()
        # 2. 説明文そのものである場合は空文字を返す（スペック値ではない）
        if clean.endswith(("を表示。", "を表示", "マークを表示")):
            return ""
        return clean

    @staticmethod
    def _is_excluded_spec_container(elem) -> bool:
        """用語解説・ガイド領域（box_outline, guide, help, glossary 等）配下かを判定"""
        for parent in elem.parents:
            if not parent or not hasattr(parent, "get"):
                continue
            p_classes = " ".join(parent.get("class", []) or [])
            p_id = parent.get("id", "") or ""
            if (
                any(
                    k in p_classes
                    for k in ["guide", "help", "glossary", "explanation", "box_outline"]
                )
                or "guide" in p_id
            ):
                return True
        return False

    def _parse_dl_specs(self, response: Any, specs: dict) -> None:
        for dl in response.find_all("dl"):
            if self._is_excluded_spec_container(dl):
                continue
            for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd")):
                key = dt.get_text(strip=True)
                val = dd.get_text(" ", strip=True)
                cleaned_val = self._clean_spec_value(val)
                if key and cleaned_val and key not in specs:
                    specs[key] = cleaned_val

    def _parse_tr_specs(self, response: Any, specs: dict) -> None:
        for tr in response.find_all("tr"):
            parent = tr.find_parent("table")
            if parent and self._is_excluded_spec_container(parent):
                continue
            ths = tr.find_all("th")
            tds = tr.find_all("td")
            for th, td in zip(ths, tds):
                key = th.get_text(strip=True)
                val = td.get_text(" ", strip=True)
                cleaned_val = self._clean_spec_value(val)
                if key and cleaned_val and key not in specs:
                    specs[key] = cleaned_val

    @staticmethod
    def _extract_soukosu_from_specs(specs: dict) -> int | None:
        """総戸数を専用スペック項目（総戸数/戸数）または建物構造/階数表記から抽出する (Issue #2793)。"""
        direct = specs.get("総戸数", "") or specs.get("戸数", "")
        if direct:
            m_direct = re.search(r"(\d+)", direct)
            if m_direct and int(m_direct.group(1)) > 0:
                return int(m_direct.group(1))
        combined_struct = specs.get(STRUCTURE_FLOOR, "") or specs.get(STRUCTURE_TEXT, "")
        m_struct = re.search(SOUKOSU_REGEX, combined_struct)
        if m_struct and int(m_struct.group(1)) > 0:
            return int(m_struct.group(1))
        return None

    def _get_specs(self, response: BeautifulSoup) -> dict:
        """dl > dt / dd または table から key-value スペック辞書を構築"""
        specs = {}
        if not response:
            return specs
        # 正規スペック領域 (div.property) があれば優先して走査
        property_container = response.select_one("div.property")
        if property_container:
            self._parse_dl_specs(property_container, specs)
            self._parse_tr_specs(property_container, specs)
        self._parse_dl_specs(response, specs)
        self._parse_tr_specs(response, specs)
        return specs

    # 共通パースメソッド群
    def _extract_fallback_price_raw(self, response: BeautifulSoup) -> str:
        if not response:
            return ""
        # 対象物件の詳細領域 (div.property, #property_detail 等) を特定して探索
        container = response.select_one(
            "div.property, #property_detail, .property-header, .property_detail"
        )
        if not container:
            return ""
        price_el = container.select_one(
            ".price, .mod-price, span.price, .property_price, em.price"
        )
        return price_el.get_text(strip=True) if price_el else ""

    def _parsePrice(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("価格", "")
        if not raw and response:
            raw = self._extract_fallback_price_raw(response)
        return converter.parse_price(raw)

    def _parsePriceStr(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("価格", "")
        if not raw and response:
            raw = self._extract_fallback_price_raw(response)
        return raw

    def _parseAddress(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("住所", "") or specs.get("所在地", "")
        for noise in ["地図", "周辺環境", "周辺地図"]:
            raw = raw.replace(noise, "").strip()
        return raw

    def _parsePropertyName(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        name = specs.get("物件名", "") or specs.get("名称", "")
        if name and "物件に対して情報提供会社が付けた名称を表示" in name:
            name = ""
        if not name:
            title = response.find("title")
            if title:
                title_text = title.get_text(strip=True)
                name = (
                    title_text.split("｜")[0].strip()
                    if "｜" in title_text
                    else title_text
                )
        return name

    def _parseTransport1(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = (
            specs.get("交通", "")
            or specs.get("アクセス", "")
            or specs.get("最寄駅", "")
            or specs.get("沿線・駅", "")
        )
        if val:
            return val
        if response is not None:
            m = re.search(r"[^\s]{1,20}線[^\n]{0,20}駅[^\n]{0,15}徒歩\s*\d+\s*分", response.get_text(" ", strip=True))
            if m:
                return m.group(0).strip()
        return ""

    def _parseRights(self, response: BeautifulSoup, specs=None):
        specs = specs if specs is not None else self._get_specs(response)
        for key in ("土地権利", "権利形態", "権利", "敷地権利", "土地権利形態"):
            val = (specs.get(key) or "").strip()
            if val and val not in ("-", "―", "－"):
                return val
        if response is not None:
            body_text = response.get_text(" ", strip=True)
            cleaned = re.sub(r"借地権?(?:なし|無し|ではありません|ではない|対象外|含まず)", "", body_text)
            m = re.search(r"(?:定期借地権?|旧法借地権?|新法借地権?|普通借地権?|転借地権?|借地権|賃借権|地上権|底地)", cleaned)
            if m:
                return m.group(0)
        return ""

    def _parseSetsudou(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("接道状況", "")

    def _parseYoutoChiiki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("用途地域", "")

    def _parseCurrentStatus(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        status = specs.get("現況", "") or specs.get("入居状況", "")
        for noise in ["入居状況を問い合わせる", INFO_GUIDE]:
            status = status.replace(noise, "").strip()
        return status

    def _parseGenkyo(self, response: BeautifulSoup, specs=None):
        return self._parseCurrentStatus(response, specs)

    def _parseHikiwatashi(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("引渡", "")

    def _parseChimoku(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        return specs.get("地目", "")

    @staticmethod
    def _strip_yield_rent_disclaimer(raw: str) -> str:
        """利回り・想定賃料スペック値から定型文・但し書き（※〜 等）を除去する (#2057)。"""
        if not raw:
            return ""
        cleaned = str(raw)
        for marker in ("※", "＊", "利回りの詳細を問い合わせる", INFO_GUIDE, INQUIRY_TEXT):
            if marker in cleaned:
                cleaned = cleaned.split(marker, 1)[0]
        disclaimer_keywords = ("想定", "満室", "表面", "現行", "参考", "税込", "税抜", "概算")
        cleaned = re.sub(
            r"[（(][^）)]{0,80}[）)]",
            lambda m: "" if any(kw in m.group(0) for kw in disclaimer_keywords) else m.group(0),
            cleaned,
        )
        return cleaned.strip()

    def _parseGrossYield(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = (
            specs.get("満室時利回り", "")
            or specs.get("想定利回り", "")
            or specs.get("表面利回り", "")
            or specs.get("現行利回り", "")
            or specs.get("利回り", "")
        )
        raw = self._strip_yield_rent_disclaimer(raw)
        return converter.parse_ratio(raw)

    def _parseAnnualRent(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        rent_str = (
            specs.get("満室時年収/月収", "")
            or specs.get("想定年収/月収", "")
            or specs.get("満室時年収", "")
            or specs.get("想定年間収入", "")
            or specs.get("想定年収", "")
            or specs.get("年間想定収入", "")
        )
        if "/" in rent_str:
            annual_part = rent_str.split("/")[0].strip()
        else:
            annual_part = rent_str
        annual_part = self._strip_yield_rent_disclaimer(annual_part)
        return converter.parse_price(annual_part)

    def _parseMonthlyRent(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        rent_str = specs.get("満室時年収/月収", "") or specs.get("想定年収/月収", "")
        if "/" in rent_str:
            monthly_part = self._strip_yield_rent_disclaimer(rent_str.split("/")[1])
            val = converter.parse_price(monthly_part)
            if val:
                return val
        direct_monthly = (
            specs.get("想定賃料", "")
            or specs.get("満室時月収", "")
            or specs.get("月額賃料", "")
        )
        if direct_monthly:
            val = converter.parse_price(self._strip_yield_rent_disclaimer(direct_monthly))
            if val:
                return val
        annual = self._parseAnnualRent(response, specs)
        return int(annual / 12) if annual else None

    def _parseChikunengetsu(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("築年月", "")
        return converter.parse_chikunengetsu(raw)

    def _parseKouzou(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        kouzou = (
            specs.get(STRUCTURE_FLOOR, "")
            or specs.get(STRUCTURE_TEXT, "")
            or specs.get("構造", "")
        )
        if "総戸数" in kouzou:
            kouzou = kouzou.split("総戸数")[0]
        return kouzou.strip()

    def _parseTochiMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("土地面積", "")
        return converter.parse_menseki(raw)

    def _parseTatemonoMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = specs.get("建物面積", "") or specs.get("延床面積", "")
        return converter.parse_menseki(raw)

    def _parseKenpei(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = self._extract_kenpei_from_specs(specs) or specs.get(
            KENPEI_YOUSEKI_SLASH, ""
        )
        return converter.parse_ratio(raw)

    def _parseYouseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        raw = self._extract_youseki_from_specs(specs) or specs.get(
            KENPEI_YOUSEKI_SLASH, ""
        )
        if raw and _KENBIYA_RATIO_SPLIT_RE.search(raw):
            parts = _KENBIYA_RATIO_SPLIT_RE.split(raw)
            if len(parts) >= 2:
                return converter.parse_ratio(parts[1])
        return converter.parse_ratio(raw)

    def _parseMaguchi(self, response: BeautifulSoup, specs=None) -> Optional[Decimal]:
        specs = specs or self._get_specs(response)
        direct = specs.get("間口", "") or specs.get("接面", "")
        if direct:
            parsed = self._extract_maguchi_decimal(direct, allow_bare_meter=True)
            if parsed is not None:
                return parsed
        setsudou_val = (
            specs.get("接道状況", "")
            or specs.get("道路付け", "")
            or specs.get("接道", "")
        )
        if setsudou_val:
            m = _KENBIYA_MAGUCHI_RE.search(setsudou_val)
            if m:
                return Decimal(m.group(1))
        return None

    def _parseRoadWidth(self, response: BeautifulSoup, specs=None) -> Optional[Decimal]:
        specs = specs or self._get_specs(response)
        for k in ("道路幅員", "幅員", "道路幅"):
            direct = specs.get(k, "")
            if direct:
                m_dir = re.search(r"(\d{1,4}(?:\.\d{1,3})?)", direct)
                if m_dir:
                    return Decimal(m_dir.group(1))
        setsudou_val = (
            specs.get("接道状況", "")
            or specs.get("道路付け", "")
            or specs.get("接道", "")
        )
        if setsudou_val:
            m = _KENBIYA_WIDTH_LABEL_RE.search(
                setsudou_val
            ) or _KENBIYA_WIDTH_DIR_RE.search(setsudou_val)
            if m:
                return Decimal(m.group(1))
        return None

    _KENBIYA_TRAFFIC_ENTRY_RE = re.compile(
        r"([^\s]+?(?:線|ライン|ライナー|鉄道|メトロ))\s+"
        r"([^\s]+?駅)\s*"
        r"(?:バス(\d+)分\s*(?:(?:徒歩|停歩|歩)(\d+)分)?(?:\s*[（(]バス[:：]\s*([^（）()\s]+?)(?:停留所|バス停)?[）)])?"
        r"|(?:徒歩)?(\d+)分?)"
    )

    @staticmethod
    def _set_if_hasattr(item, attr: str, value) -> None:
        if hasattr(item, attr):
            setattr(item, attr, value)

    def _apply_bus_traffic_match(self, item, idx: int, bus_min_str: str, bus_walk_str: str | None, bus_stop: str) -> None:
        """バス利用の交通マッチ結果をモデルに適用"""
        self._set_if_hasattr(item, f"busUse{idx}", 1)
        self._set_if_hasattr(item, f"busWalkMinute{idx}", int(bus_min_str))
        self._set_if_hasattr(item, f"busWalkMinute{idx}Str", bus_min_str)
        if bus_stop:
            self._set_if_hasattr(item, f"busStation{idx}", bus_stop)
        if bus_walk_str is not None:
            walk = int(bus_walk_str)
            setattr(item, f"railwayWalkMinute{idx}", walk)
            setattr(item, f"walkMinutes{idx}", walk)

    def _parse_traffic(self, item, traffic_text: str):
        """健美家の交通情報テキストから沿線・駅・バス乗車時間・徒歩分数を抽出"""
        matches = self._KENBIYA_TRAFFIC_ENTRY_RE.finditer(traffic_text)
        for idx, m in enumerate(matches, start=1):
            if idx > 3:
                break
            railway = m.group(1).strip()
            station = m.group(2).strip().removesuffix("駅").strip()
            setattr(item, f"railway{idx}", railway)
            setattr(item, f"station{idx}", station)

            bus_min_str = m.group(3)
            if bus_min_str is not None:
                self._apply_bus_traffic_match(
                    item, idx, bus_min_str, m.group(4), (m.group(5) or "").strip()
                )
            elif m.group(6) is not None:
                walk = int(m.group(6))
                setattr(item, f"railwayWalkMinute{idx}", walk)
                setattr(item, f"walkMinutes{idx}", walk)
        if "バス" in traffic_text and getattr(item, "busUse1", None) in (None, 0):
            self._apply_bus_fields(item, traffic_text)

    def _populate_common_fields(self, item, response: BeautifulSoup, specs=None):
        """全種別共通プロパティの自動バインド（コード重複削減）"""
        if response is not None and (
            response.find("body", id="not_found") is not None
            or self._is_not_found_html(str(response))
        ):
            raise ListingEndedException(
                f"Kenbiya listing not found (not_found page): {getattr(item, 'pageUrl', '')}"
            )
        specs = specs or self._get_specs(response)
        item.price = self._parsePrice(response, specs)
        item.priceStr = self._parsePriceStr(response, specs)
        item.address = self._parseAddress(response, specs)
        item.propertyName = self._parsePropertyName(response, specs)
        item.tochikenri = self._parseRights(response, specs)
        item.setsudou = self._parseSetsudou(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.currentStatus = self._parseCurrentStatus(response, specs)
        item.genkyo = item.currentStatus
        item.hikiwatashi = self._parseHikiwatashi(response, specs)
        item.chimoku = self._parseChimoku(response, specs)
        item.grossYield = self._parseGrossYield(response, specs)
        item.annualRent = self._parseAnnualRent(response, specs)

        maguchi_val = self._parseMaguchi(response, specs)
        if maguchi_val is not None:
            item.maguchi = maguchi_val
            item.maguchiStr = f"{maguchi_val}m"
        road_width_val = self._parseRoadWidth(response, specs)
        if road_width_val is not None:
            item.roadWidth = road_width_val
            item.roadWidthStr = f"{road_width_val}m"

        traffic_text = (
            specs.get("交通", "")
            or specs.get("アクセス", "")
            or specs.get("最寄駅", "")
        )
        if traffic_text:
            item.traffic = traffic_text
            self._parse_traffic(item, traffic_text)
        return specs

    def _populate_building_specs(self, item, response: BeautifulSoup, specs):
        """一棟アパート・一棟ビル共通スペックのバインド"""
        item.monthlyRent = self._parseMonthlyRent(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.chikunengetsuStr = specs.get("築年月", "")

        item.kouzou = self._parseKouzou(response, specs)
        soukosu_val = self._extract_soukosu_from_specs(specs)
        if soukosu_val is not None:
            item.soukosu = soukosu_val
            item.soukosuStr = f"{item.soukosu}戸"

        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tochiMensekiStr = specs.get("土地面積", "")
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)
        item.tatemonoMensekiStr = specs.get("建物面積", "")

        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        kenpei_youseki = specs.get(KENPEI_YOUSEKI_SLASH, "") or specs.get(
            KENPEI_YOUSEKI_FULL, ""
        )
        if "/" in kenpei_youseki:
            parts = kenpei_youseki.split("/")
            item.kenpeiStr = parts[0].strip()
            item.yousekiStr = parts[1].strip()

        item.madori = specs.get("間取り", "")

    def _parseImageUrls(self, response: BeautifulSoup, page_url: str = "") -> list[dict[str, str]]:
        """物件詳細 HTML のギャラリー画像 URL 配列を抽出する。"""
        return self._extract_scoped_image_urls(
            response,
            page_url,
            container_selectors=('#box_photo_gallery',),
            url_include_substrings=('/upload/p',),
        )


class KenbiyaInvestmentApartmentParser(KenbiyaParserBase, InvestmentParserBase):
    """
    健美家 (Kenbiya) 投資用一棟アパート向けパーサー (/pp2/)
    """

    property_type = "investmentapartment"

    def createEntity(self) -> KenbiyaInvestmentApartment:
        return KenbiyaInvestmentApartment()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        specs = self._populate_common_fields(item, response)
        self._populate_building_specs(item, response, specs)
        item.propertyType = "Apartment"
        return item


class KenbiyaInvestmentBuildingParser(KenbiyaParserBase, InvestmentParserBase):
    """
    健美家 (Kenbiya) 投資用一棟マンション・ビル向けパーサー (/pp3/, /pp4/)
    """

    property_type = "investmentbuilding"

    def createEntity(self) -> KenbiyaInvestmentBuilding:
        return KenbiyaInvestmentBuilding()

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        specs = self._populate_common_fields(item, response)
        self._populate_building_specs(item, response, specs)
        item.propertyType = "Building"
        return item


class KenbiyaMansionParser(KenbiyaParserBase, MansionParserBase):
    """
    健美家 (Kenbiya) 区分マンション向けパーサー (/pp1/)
    """

    property_type = "mansion"

    def createEntity(self) -> KenbiyaMansion:
        return KenbiyaMansion()

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        val = (
            specs.get("間取り", "")
            or specs.get("間取", "")
            or specs.get("間取り詳細", "")
            or specs.get("部屋構成", "")
        )
        if not val and response is not None:
            m = re.search(r"(?:[1-9]\d?(?:SLDK|LDK|SDK|DK|LK|K|R)|ワンルーム)", response.get_text(" ", strip=True))
            if m:
                return m.group(0)
            return ""
        if not val:
            return ""
        for token in val.split():
            clean_tok = "".join(c for c in token if c.isalnum())
            if clean_tok in ("ワンルーム", "1R") or any(
                clean_tok.endswith(suffix)
                for suffix in ("R", "K", "DK", "LDK", "SLDK", "SK")
            ):
                return clean_tok
        return val.split()[0]

    def _parseSenyuMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("専有面積", "")
        if not val:
            return None
        val_main = val.split("（")[0].split("(")[0]
        return converter.parse_menseki(val_main.replace("m²", "㎡"))

    def _parseBalconyMenseki(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("専有面積", "") or specs.get("バルコニー面積", "")
        if "バルコニー" in val:
            b_part = val.split("バルコニー")[1].split("）")[0].split(")")[0]
            return converter.parse_menseki(b_part.replace("m²", "㎡"))
        return None

    def _parseFloor(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = (
            specs.get(STRUCTURE_FLOOR, "")
            or specs.get("階数", "")
            or specs.get("所在階", "")
        )
        if "/" in val:
            val = val.split("/")[0]
        digits = "".join(c for c in val if c.isdigit())
        return int(digits) if digits else None

    def _parseTotalFloor(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = (
            specs.get(STRUCTURE_FLOOR, "")
            or specs.get("階数", "")
            or specs.get("総階数", "")
        )
        if "/" in val:
            part = val.split("/")[1].split("階")[0]
            digits = "".join(c for c in part if c.isdigit())
            if digits:
                return int(digits)
        if "地上" in val:
            part = val.split("地上")[1].split("階")[0]
            digits = "".join(c for c in part if c.isdigit())
            if digits:
                return int(digits)
        return None

    def _parseSouKosu(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        return self._extract_soukosu_from_specs(specs)

    def _parseDirection(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        val = (
            specs.get("間取り", "")
            or specs.get("向き", "")
            or specs.get("主要採光面", "")
        )
        m = re.search(r"(南東|南西|北東|北西|東|西|南|北)向き", val)
        if m:
            return m.group(1)
        m2 = re.search(r"(南東|南西|北東|北西|東|西|南|北)", val)
        return m2.group(1) if m2 else ""

    def _parseManagementFee(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = specs.get("管理費/修繕積立", "") or specs.get("管理費", "")
        if "/" in val:
            part = val.split("/")[0].strip()
            return converter.parse_yen(part)
        return converter.parse_yen(val) if val else None

    _parseMaintenanceFee = _parseManagementFee

    def _parseReserveFund(self, response: BeautifulSoup, specs=None):
        specs = specs or self._get_specs(response)
        val = (
            specs.get("管理費/修繕積立", "")
            or specs.get("修繕積立金", "")
            or specs.get("修繕積立", "")
        )
        if "/" in val:
            part = val.split("/")[1].strip()
            return converter.parse_yen(part)
        return converter.parse_yen(val) if val else None

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        if self.TOCHI_CATEGORY_PATH in page_url:
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException(
                f"KenbiyaKodate: Non-kodate land URL (/pp5/) skipped: {page_url}",
                permanent=True,
            )

        specs = self._populate_common_fields(item, response)
        item.monthlyRent = self._parseMonthlyRent(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.chikunengetsuStr = specs.get("築年月", "")

        item.kouzou = self._parseKouzou(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.senyuMenseki = self._parseSenyuMenseki(response, specs)
        item.senyuMensekiStr = specs.get("専有面積", "")
        item.balconyMenseki = self._parseBalconyMenseki(response, specs)

        item.floor = self._parseFloor(response, specs)
        if item.floor:
            item.floorStr = f"{item.floor}階"
        item.totalFloor = self._parseTotalFloor(response, specs)
        if item.totalFloor:
            item.totalFloorStr = f"{item.totalFloor}階建"

        item.soukosu = self._parseSouKosu(response, specs)
        if item.soukosu:
            item.soukosuStr = f"{item.soukosu}戸"

        item.direction = self._parseDirection(response, specs)
        item.kanrihi = self._parseMaintenanceFee(response, specs)
        item.shuzenTsumitate = self._parseReserveFund(response, specs)

        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        item.youtoChiiki = self._parseYoutoChiiki(response, specs)
        item.propertyType = "Mansion"

        return item


class KenbiyaKodateParser(KenbiyaParserBase, KodateParserBase):
    """
    健美家 (Kenbiya) 戸建賃貸向けパーサー (/pp8/)
    """

    property_type = "kodate"

    def createEntity(self) -> KenbiyaKodate:
        return KenbiyaKodate()

    def _parseMadori(self, response: BeautifulSoup, specs=None) -> str:
        specs = specs or self._get_specs(response)
        val = (
            specs.get("間取り", "")
            or specs.get("間取", "")
            or specs.get("間取り詳細", "")
            or specs.get("部屋構成", "")
        )
        if not val and response is not None:
            m = re.search(r"(?:[1-9]\d?(?:SLDK|LDK|SDK|DK|LK|K|R)|ワンルーム)", response.get_text(" ", strip=True))
            if m:
                return m.group(0)
        return val

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        page_url = str(getattr(item, "pageUrl", "") or "")
        if self.TOCHI_CATEGORY_PATH in page_url:
            from package.parser.baseParser import SkipPropertyException
            raise SkipPropertyException(
                f"KenbiyaKodate: Non-kodate land URL (/pp5/) skipped: {page_url}",
                permanent=True,
            )

        specs = self._populate_common_fields(item, response)
        item.monthlyRent = self._parseMonthlyRent(response, specs)
        item.chikunengetsu = self._parseChikunengetsu(response, specs)
        item.chikunengetsuStr = specs.get("築年月", "")

        item.kouzou = self._parseKouzou(response, specs)
        item.madori = self._parseMadori(response, specs)
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tochiMensekiStr = specs.get("土地面積", "")
        item.tatemonoMenseki = self._parseTatemonoMenseki(response, specs)
        item.tatemonoMensekiStr = specs.get("建物面積", "")

        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        item.propertyType = "Kodate"

        return item


class KenbiyaTochiParser(KenbiyaParserBase, TochiParserBase):
    """
    健美家 (Kenbiya) 投資用土地・事業用土地向けパーサー (/pp5/)
    """

    property_type = "tochi"

    def createEntity(self) -> KenbiyaTochi:
        return KenbiyaTochi()

    def _parseMaguchi(self, response: BeautifulSoup, specs=None):
        return super()._parseMaguchi(response, specs)

    def _parsePropertyDetailPage(self, item, response: BeautifulSoup):
        specs = self._populate_common_fields(item, response)
        item.tochiMenseki = self._parseTochiMenseki(response, specs)
        item.tochiMensekiStr = specs.get("土地面積", "")
        if getattr(item, "price", None) is not None:
            price_val = float(item.price)
            if 0 <= price_val < 10_000:
                from package.parser.baseParser import SkipPropertyException
                raise SkipPropertyException(
                    "KenbiyaTochi: Placeholder/invalid price listing (price < 10,000 JPY)."
                )
            if (
                0 < price_val < 1_000_000
                and item.tochiMenseki is not None
                and float(item.tochiMenseki) <= 5.0
            ):
                from package.parser.baseParser import SkipPropertyException
                raise SkipPropertyException(
                    "KenbiyaTochi: Placeholder/consultation listing (price<100万 and area<=5㎡)."
                )

        item.kenpei = self._parseKenpei(response, specs)
        item.youseki = self._parseYouseki(response, specs)
        item.propertyType = "Tochi"

        return item
