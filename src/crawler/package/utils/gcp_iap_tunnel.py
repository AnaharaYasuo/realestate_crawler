"""Pure-Python GCE REST client and IAP TCP Forwarding WebSocket v4 tunnel.

Provides a ``gcloud``-CLI-free fallback for environments where ``gcloud`` is
unavailable or blocked by host auth guards (e.g., Antigravity Remote VMs),
using ``google-auth`` service-account / ADC credentials with Compute Engine
REST API and the public IAP TCP Forwarding v4 WebSocket relay protocol
(``wss://tunnel.cloudproxy.app/v4/connect``, subprotocol
``relay.tunnel.cloudproxy.app``).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import struct
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import aiohttp
import requests

logger = logging.getLogger(__name__)

IAP_TUNNEL_URL = "wss://tunnel.cloudproxy.app/v4/connect"
IAP_SUBPROTOCOL = "relay.tunnel.cloudproxy.app"
IAP_ORIGIN = "bot:iap-tunneler"
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

# IAP TCP Forwarding v4 binary subprotocol tags (big-endian uint16).
TAG_CONNECT_SUCCESS_SID = 0x0001
TAG_RECONNECT_SUCCESS_ACK = 0x0002
TAG_DATA = 0x0004
TAG_ACK = 0x0007

# Maximum payload bytes per TAG_DATA frame per IAP v4 spec (16 KiB).
MAX_DATA_FRAME_BYTES = 16384


class ZoneResourcePoolExhaustedError(RuntimeError):
    """Raised when GCE returns ZONE_RESOURCE_POOL_EXHAUSTED on instance start."""


def encode_data_frame(payload: bytes) -> bytes:
    """Encode a single TAG_DATA frame: uint16(0x0004) + uint32(len) + payload."""
    return struct.pack("!HI", TAG_DATA, len(payload)) + payload


def encode_ack_frame(total_bytes_received: int) -> bytes:
    """Encode a TAG_ACK frame: uint16(0x0007) + uint64(total_bytes_received)."""
    return struct.pack("!HQ", TAG_ACK, total_bytes_received)


def decode_iap_frame(frame: bytes) -> tuple[int, bytes | int]:
    """Decode a binary IAP v4 frame into ``(tag, value)``.

    Returns:
      - ``(TAG_DATA, payload_bytes)`` for data frames
      - ``(TAG_ACK, acked_bytes_int)`` for ack frames
      - ``(TAG_CONNECT_SUCCESS_SID, sid_bytes)`` for connect-success frames
      - ``(tag, rest_bytes)`` for any other tag
    """
    if len(frame) < 2:
        raise ValueError(f"IAP frame too short ({len(frame)} bytes)")
    tag = struct.unpack("!H", frame[:2])[0]
    if tag == TAG_DATA:
        if len(frame) < 6:
            raise ValueError("IAP DATA frame missing 4-byte length prefix")
        length = struct.unpack("!I", frame[2:6])[0]
        return tag, frame[6 : 6 + length]
    if tag == TAG_ACK:
        if len(frame) < 10:
            raise ValueError("IAP ACK frame missing 8-byte byte-count")
        acked = struct.unpack("!Q", frame[2:10])[0]
        return tag, acked
    if tag == TAG_CONNECT_SUCCESS_SID:
        if len(frame) < 6:
            raise ValueError("IAP CONNECT_SUCCESS_SID frame missing length prefix")
        length = struct.unpack("!I", frame[2:6])[0]
        return tag, frame[6 : 6 + length]
    return tag, frame[2:]


def _load_service_account_info_from_env() -> dict[str, Any] | None:
    raw = os.environ.get("GCP_SA_KEY_JSON", "").strip()
    if not raw:
        return None
    if not raw.startswith("{"):
        raw = base64.b64decode(raw).decode("utf-8")
    parsed = json.loads(raw, strict=False)
    return parsed if isinstance(parsed, dict) else None


def ensure_gcp_credentials_env(target_path: str | None = None) -> str | None:
    """Ensure ``GOOGLE_APPLICATION_CREDENTIALS`` points to a valid SA JSON file.

    If ``GOOGLE_APPLICATION_CREDENTIALS`` already references an existing file,
    returns it unchanged. Otherwise, when ``GCP_SA_KEY_JSON`` is set (raw JSON
    or Base64-encoded JSON), writes it to a restricted (0600) file and exports
    ``GOOGLE_APPLICATION_CREDENTIALS`` so child processes (GCS uploads,
    ``ensure_resources_stopped.py``, etc.) authenticate without ``gcloud`` CLI.
    """
    existing = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if existing and Path(existing).is_file():
        return existing

    sa_info = _load_service_account_info_from_env()
    if sa_info is None:
        return None

    dest = Path(target_path) if target_path else (Path(tempfile.gettempdir()) / f"gcp_sa_{os.getpid()}.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(sa_info)
    if os.name != "nt":
        fd = os.open(str(dest), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(serialized)
        os.chmod(str(dest), 0o600)
    else:
        dest.write_text(serialized, encoding="utf-8")

    resolved = str(dest)
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = resolved
    return resolved


def load_gcp_credentials(credentials_file: str | None = None) -> Any:
    """Load GCP credentials from explicit path, GOOGLE_APPLICATION_CREDENTIALS,
    GCP_SA_KEY_JSON, or Application Default Credentials.
    """
    import google.auth
    from google.oauth2 import service_account

    scopes = [CLOUD_PLATFORM_SCOPE]
    candidate_path = credentials_file or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if candidate_path and Path(candidate_path).is_file():
        return service_account.Credentials.from_service_account_file(candidate_path, scopes=scopes)

    sa_info = _load_service_account_info_from_env()
    if sa_info is not None:
        return service_account.Credentials.from_service_account_info(sa_info, scopes=scopes)

    creds, _ = google.auth.default(scopes=scopes)
    return creds


def has_python_gcp_credentials(credentials_file: str | None = None) -> bool:
    """Return True if google-auth credentials can be loaded without gcloud CLI."""
    try:
        creds = load_gcp_credentials(credentials_file=credentials_file)
        return creds is not None
    except Exception:  # noqa: BLE001
        return False


class _TokenProvider:
    """Thread-safe OAuth2 access token provider with automatic refresh."""

    def __init__(self, credentials: Any | None = None, credentials_file: str | None = None) -> None:
        self._credentials = credentials if credentials is not None else load_gcp_credentials(credentials_file)
        self._lock = threading.Lock()

    def get_token(self) -> str:
        from google.auth.transport.requests import Request

        with self._lock:
            if not getattr(self._credentials, "valid", False) or not getattr(self._credentials, "token", None):
                self._credentials.refresh(Request())
            token = getattr(self._credentials, "token", None)
            if not token:
                raise RuntimeError("Failed to obtain GCP OAuth2 access token.")
            return str(token)


class GceRestClient:
    """Minimal Compute Engine REST v1 client for ProxySQL VM lifecycle management."""

    BASE_URL = "https://compute.googleapis.com/compute/v1"

    def __init__(
        self,
        credentials: Any | None = None,
        credentials_file: str | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self._tokens = _TokenProvider(credentials=credentials, credentials_file=credentials_file)
        self._session = session or requests.Session()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._tokens.get_token()}",
            "Content-Type": "application/json",
        }

    def get_instance_status_and_machine_type(
        self,
        project_id: str,
        zone: str,
        instance_name: str,
        timeout: float = 30.0,
    ) -> tuple[str, str]:
        url = f"{self.BASE_URL}/projects/{project_id}/zones/{zone}/instances/{instance_name}"
        resp = self._session.get(url, headers=self._headers(), timeout=timeout)
        if resp.status_code != 200:
            raise RuntimeError(f"GCE describe failed (HTTP {resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        status = str(data.get("status", "")).strip().upper()
        machine_type_raw = str(data.get("machineType", "")).strip()
        machine_type = machine_type_raw.rsplit("/", 1)[-1] if machine_type_raw else ""
        return status, machine_type

    def get_instance_status(self, project_id: str, zone: str, instance_name: str, timeout: float = 30.0) -> str:
        status, _ = self.get_instance_status_and_machine_type(
            project_id, zone, instance_name, timeout=timeout
        )
        return status

    def _wait_zone_operation(
        self,
        project_id: str,
        zone: str,
        operation_name: str,
        timeout_sec: float = 120.0,
    ) -> None:
        url = f"{self.BASE_URL}/projects/{project_id}/zones/{zone}/operations/{operation_name}"
        deadline = time.monotonic() + timeout_sec
        while True:
            resp = self._session.get(url, headers=self._headers(), timeout=30.0)
            if resp.status_code != 200:
                raise RuntimeError(f"GCE operation poll failed (HTTP {resp.status_code}): {resp.text[:300]}")
            data = resp.json()
            if data.get("status") == "DONE":
                error_obj = data.get("error")
                if error_obj:
                    err_text = json.dumps(error_obj, ensure_ascii=False)
                    if "ZONE_RESOURCE_POOL_EXHAUSTED" in err_text:
                        raise ZoneResourcePoolExhaustedError(err_text)
                    raise RuntimeError(f"GCE operation {operation_name} failed: {err_text}")
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(f"GCE operation {operation_name} did not complete within {timeout_sec}s.")
            time.sleep(2.0)

    def start_instance(self, project_id: str, zone: str, instance_name: str, timeout_sec: float = 120.0) -> None:
        url = f"{self.BASE_URL}/projects/{project_id}/zones/{zone}/instances/{instance_name}/start"
        resp = self._session.post(url, headers=self._headers(), timeout=30.0)
        if resp.status_code not in (200, 202):
            if "ZONE_RESOURCE_POOL_EXHAUSTED" in resp.text:
                raise ZoneResourcePoolExhaustedError(resp.text[:300])
            raise RuntimeError(f"GCE start failed (HTTP {resp.status_code}): {resp.text[:300]}")
        op_name = resp.json().get("name")
        if op_name:
            self._wait_zone_operation(project_id, zone, str(op_name), timeout_sec=timeout_sec)

    def set_machine_type(
        self,
        project_id: str,
        zone: str,
        instance_name: str,
        machine_type: str,
        timeout_sec: float = 60.0,
    ) -> None:
        url = f"{self.BASE_URL}/projects/{project_id}/zones/{zone}/instances/{instance_name}/setMachineType"
        body = {"machineType": f"zones/{zone}/machineTypes/{machine_type}"}
        resp = self._session.post(url, headers=self._headers(), json=body, timeout=30.0)
        if resp.status_code not in (200, 202):
            raise RuntimeError(f"GCE setMachineType failed (HTTP {resp.status_code}): {resp.text[:300]}")
        op_name = resp.json().get("name")
        if op_name:
            self._wait_zone_operation(project_id, zone, str(op_name), timeout_sec=timeout_sec)


class PurePythonIapTunnelServer:
    """Local TCP proxy forwarding each accepted socket over GCP IAP WebSocket v4."""

    def __init__(
        self,
        project_id: str,
        zone: str,
        instance_name: str,
        remote_port: int,
        local_host: str = "127.0.0.1",
        local_port: int = 6033,
        interface: str = "nic0",
        credentials: Any | None = None,
        credentials_file: str | None = None,
    ) -> None:
        self.project_id = project_id
        self.zone = zone
        self.instance_name = instance_name
        self.remote_port = remote_port
        self.local_host = local_host
        self.local_port = local_port
        self.interface = interface
        self._tokens = _TokenProvider(credentials=credentials, credentials_file=credentials_file)

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server: asyncio.AbstractServer | None = None
        self._ready_event = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._start_error: BaseException | None = None
        self._active_tasks: set[asyncio.Task[Any]] = set()

    def is_alive(self) -> bool:
        return (
            self._thread is not None
            and self._thread.is_alive()
            and self._server is not None
            and self._server.is_serving()
        )

    def start(self, startup_timeout: float = 15.0) -> None:
        if self.is_alive():
            return
        self._ready_event.clear()
        self._start_error = None
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"py-iap-tunnel-{self.local_port}",
            daemon=True,
        )
        self._thread.start()
        if not self._ready_event.wait(timeout=startup_timeout):
            self.stop()
            raise TimeoutError(
                f"Pure-Python IAP tunnel failed to bind {self.local_host}:{self.local_port} within {startup_timeout}s."
            )
        if self._start_error is not None:
            err = self._start_error
            self.stop()
            raise RuntimeError(f"Pure-Python IAP tunnel startup failed: {err}") from err

    def stop(self, timeout: float = 5.0) -> None:
        loop = self._loop
        stop_event = self._stop_event
        if loop is not None and stop_event is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None
        self._server = None

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        try:
            loop.run_until_complete(self._serve())
        except Exception as exc:  # noqa: BLE001
            self._start_error = exc
            self._ready_event.set()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored error during IAP tunnel event-loop shutdown: %s", exc)
            loop.close()
            self._loop = None

    async def _serve(self) -> None:
        connector = aiohttp.TCPConnector(limit=0, force_close=False)
        async with aiohttp.ClientSession(connector=connector) as http_session:
            server = await asyncio.start_server(
                lambda r, w: self._schedule_client(http_session, r, w),
                host=self.local_host,
                port=self.local_port,
                reuse_address=True,
            )
            self._server = server
            sock = server.sockets[0] if server.sockets else None
            if sock is not None:
                self.local_port = int(sock.getsockname()[1])
            self._ready_event.set()
            assert self._stop_event is not None
            await self._stop_event.wait()
            server.close()
            await server.wait_closed()
            active_snapshot = self._active_tasks.copy()
            for task in active_snapshot:
                task.cancel()
            if active_snapshot:
                await asyncio.gather(*active_snapshot, return_exceptions=True)

    def _schedule_client(
        self,
        http_session: aiohttp.ClientSession,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        task = asyncio.create_task(self._handle_client(http_session, reader, writer))
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

    async def _handle_client(
        self,
        http_session: aiohttp.ClientSession,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        params = {
            "project": self.project_id,
            "zone": self.zone,
            "instance": self.instance_name,
            "interface": self.interface,
            "port": str(self.remote_port),
        }
        try:
            token = await asyncio.to_thread(self._tokens.get_token)
            headers = {
                "Authorization": f"Bearer {token}",
                "Origin": IAP_ORIGIN,
            }
            async with http_session.ws_connect(
                IAP_TUNNEL_URL,
                params=params,
                headers=headers,
                protocols=[IAP_SUBPROTOCOL],
                heartbeat=30.0,
                max_msg_size=0,
            ) as ws:
                tcp_to_ws = asyncio.create_task(self._forward_tcp_to_ws(reader, ws))
                ws_to_tcp = asyncio.create_task(self._forward_ws_to_tcp(ws, writer))
                done, pending = await asyncio.wait(
                    {tcp_to_ws, ws_to_tcp},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    exc = task.exception()
                    if exc is not None and not isinstance(exc, asyncio.CancelledError):
                        logger.debug("IAP tunnel stream closed with: %s", exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Pure-Python IAP client proxy error: %s", exc)
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored error closing local client socket: %s", exc)

    @staticmethod
    async def _forward_tcp_to_ws(reader: asyncio.StreamReader, ws: aiohttp.ClientWebSocketResponse) -> None:
        while True:
            chunk = await reader.read(MAX_DATA_FRAME_BYTES)
            if not chunk:
                await ws.close()
                return
            offset = 0
            while offset < len(chunk):
                part = chunk[offset : offset + MAX_DATA_FRAME_BYTES]
                await ws.send_bytes(encode_data_frame(part))
                offset += len(part)

    @staticmethod
    async def _forward_ws_to_tcp(ws: aiohttp.ClientWebSocketResponse, writer: asyncio.StreamWriter) -> None:
        total_received = 0
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.BINARY:
                tag, value = decode_iap_frame(msg.data)
                if tag == TAG_DATA and isinstance(value, bytes) and value:
                    writer.write(value)
                    await writer.drain()
                    total_received += len(value)
                    await ws.send_bytes(encode_ack_frame(total_received))
            elif msg.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSING,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.ERROR,
            ):
                return
