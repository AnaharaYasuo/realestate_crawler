"""
Safety-net script to ensure cloud resources (ProxySQL MIG, NAT, etc.) are stopped.
Designed to run at 05:00 JST daily (or on demand) to eliminate zombie resource costs.
"""

import argparse
import asyncio
import inspect
import logging
import os
import sys
from dataclasses import dataclass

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

from datetime import UTC, datetime

import requests

try:
    from asgiref.sync import async_to_sync
except ImportError:
    async_to_sync = None  # type: ignore[assignment]

try:
    from google.cloud import compute_v1
except ImportError:
    compute_v1 = None  # type: ignore[assignment]

try:
    from google.cloud import run_v2
except ImportError:
    run_v2 = None  # type: ignore[assignment]

try:
    from google.cloud import monitoring_v3
except ImportError:
    monitoring_v3 = None  # type: ignore[assignment]

try:
    import google.auth
    import google.auth.transport.requests
except ImportError:
    google = None  # type: ignore[assignment]

try:
    from package.utils.slack import send_slack_message
except ImportError:
    send_slack_message = None  # type: ignore[assignment]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

ERR_NO_COMPUTE_CLIENT: str = (
    "Neither google-cloud-compute nor valid GCP credentials available"
)
DEFAULT_GRACE_PERIOD_SEC: float = 900.0
# 最長ジョブ (クローラー crawler_timeout = 10800s) + 猶予 600s
DEFAULT_HUNG_THRESHOLD_SEC: float = 15000.0
# トラフィック監視ウィンドウ (10分)
DEFAULT_TRAFFIC_WINDOW_SEC: float = 600.0
# トラフィック判定閾値 (1MB = 1,048,576 バイト: ヘルスチェックの数十KBはアイドル判定)
DEFAULT_TRAFFIC_THRESHOLD_BYTES: int = 1_048_576
# 最大連続稼働時間 (20時間: 日次フルクロール --stop-time=21:30 JST 窓をカバーしつつゾンビ課金保護上限を維持, #2216)
DEFAULT_MAX_UPTIME_SEC: float = 72_000.0

# ジョブ別の実効タイムアウト + 猶予 (crawler: 14400+600, ml: 10800+600, migrate: 600+300)
JOB_HUNG_THRESHOLD_MAP: dict[str, float] = {
    "realestate-crawler-pipeline": 15000.0,
    "realestate-ml-pipeline": 11400.0,
    "realestate-migrate": 900.0,
}

RECOMMENDATION_HEARTBEAT_GCS_KEY: str = "monitoring/recommendation_last_success.json"
ML_PIPELINE_STATUS_GCS_KEY: str = "monitoring/ml_pipeline_last_status.json"
RECOMMENDATION_MISSING_ALERT_GCS_KEY: str = "monitoring/recommendation_missing_alerted_date.json"
RECOMMENDATION_DEADLINE_HOUR_JST: int = 8
RECOMMENDATION_DEADLINE_MINUTE_JST: int = 30
DEFAULT_GCS_BUCKET: str = "realestate-images-sumifu-prod"


def get_job_hung_threshold(job_name: str, fallback_threshold: float = DEFAULT_HUNG_THRESHOLD_SEC) -> float:
    """Returns hung threshold seconds for a specific Cloud Run job prefix.
    If fallback_threshold is explicitly overridden (differs from default), prioritize it.
    """
    if fallback_threshold != DEFAULT_HUNG_THRESHOLD_SEC:
        return fallback_threshold
    for prefix, threshold in JOB_HUNG_THRESHOLD_MAP.items():
        if job_name.startswith(prefix):
            return threshold
    return fallback_threshold


@dataclass
class ResourceInspectionResult:
    was_leaked: bool
    forced_stop: bool
    leaked_size: int
    details: str = ""
    skipped_reason: str = ""
    canceled_jobs: list[str] | None = None


@dataclass
class CloudRunExecutionInfo:
    name: str
    job_name: str
    elapsed_sec: float | None = None


def send_slack_alert(message: str, channel: str | None = None) -> None:
    target_channel = channel or os.environ.get(
        "SLACK_ALERT_PROPERTY_ALERT", "property_alert"
    )
    if send_slack_message is not None:
        try:
            if inspect.iscoroutinefunction(send_slack_message):
                if async_to_sync is not None:
                    async_to_sync(send_slack_message)(
                        channel=target_channel, message=message
                    )
                else:
                    asyncio.run(
                        send_slack_message(channel=target_channel, message=message)
                    )
            else:
                res = send_slack_message(channel=target_channel, message=message)
                if inspect.isawaitable(res):
                    asyncio.run(res)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Failed to send Slack alert: {e}")
    else:
        logger.info(f"[Slack Alert Placeholder ({target_channel})]: {message}")


def send_slack_info(message: str, channel: str | None = None) -> None:
    target_channel = channel or os.environ.get(
        "SLACK_DEV_CHANNEL"
    ) or "dev-agent"
    send_slack_alert(message, channel=target_channel)


def _get_gcp_access_token() -> str | None:
    if google is not None:
        try:
            credentials, _ = google.auth.default(
                scopes=[
                    "https://www.googleapis.com/auth/compute",
                    "https://www.googleapis.com/auth/cloud-platform",
                ]
            )
            req = google.auth.transport.requests.Request()
            credentials.refresh(req)
            if credentials.token:
                return str(credentials.token)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"google.auth default credentials not available: {e}")

    try:
        resp = requests.get(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
            headers={"Metadata-Flavor": "Google"},
            timeout=5,
        )
        if resp.status_code == 200:
            return str(resp.json().get("access_token"))
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Metadata server token not available: {e}")
    return None


def _extract_autoscaler_name(autoscaler_url_or_name: str | None) -> str | None:
    if not autoscaler_url_or_name:
        return None
    return autoscaler_url_or_name.rstrip("/").split("/")[-1]


def _get_mig_info(
    project_id: str, region: str, mig_name: str
) -> tuple[int, str, str | None]:
    last_err = ""
    if compute_v1 is not None:
        try:
            client = compute_v1.RegionInstanceGroupManagersClient()
            igm = client.get(
                project=project_id,
                region=region,
                instance_group_manager=mig_name,
                timeout=10.0,
            )
            target_size = int(igm.target_size or 0)
            autoscaler = getattr(getattr(igm, "status", None), "autoscaler", None)
            return target_size, "", autoscaler
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            logger.warning(f"Failed to get MIG info via compute_v1: {e}")

    token = _get_gcp_access_token()
    if not token:
        return -1, last_err or ERR_NO_COMPUTE_CLIENT, None

    url = f"https://compute.googleapis.com/compute/v1/projects/{project_id}/regions/{region}/instanceGroupManagers/{mig_name}"
    try:
        resp = requests.get(
            url, headers={"Authorization": f"Bearer {token}"}, timeout=10
        )
        if resp.status_code != 200:
            return -1, f"HTTP {resp.status_code}: {resp.text}", None
        data = resp.json()
        target_size = data.get("targetSize")
        if not isinstance(target_size, int) or isinstance(target_size, bool):
            return -1, "REST response has missing or invalid targetSize", None
        autoscaler = data.get("status", {}).get("autoscaler") or data.get("autoscaler")
        return target_size, "", autoscaler
    except Exception as e:  # noqa: BLE001
        return -1, str(e), None


def _stop_autoscaler(project_id: str, region: str, autoscaler_name: str) -> str:
    """Sets autoscaler min_num_replicas and max_num_replicas to 0."""
    if compute_v1 is not None and hasattr(compute_v1, "RegionAutoscalersClient"):
        try:
            auto_client = compute_v1.RegionAutoscalersClient()
            policy_cls = getattr(compute_v1, "AutoscalingPolicy", None)
            auto_cls = getattr(compute_v1, "Autoscaler", None)
            request_cls = getattr(compute_v1, "PatchRegionAutoscalerRequest", None)
            policy = (
                policy_cls(min_num_replicas=0, max_num_replicas=0)
                if policy_cls
                else None
            )
            resource = auto_cls(autoscaling_policy=policy) if auto_cls else None
            if request_cls is not None:
                req = request_cls(
                    project=project_id,
                    region=region,
                    autoscaler=autoscaler_name,
                    autoscaler_resource=resource,
                )
                auto_client.patch(request=req, timeout=10.0)
            else:
                auto_client.patch(
                    project=project_id,
                    region=region,
                    autoscaler=autoscaler_name,
                    autoscaler_resource=resource,
                    timeout=10.0,
                )
            return ""
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Failed to patch autoscaler via compute_v1: {e}")

    token = _get_gcp_access_token()
    if not token:
        return ERR_NO_COMPUTE_CLIENT

    patch_url = f"https://compute.googleapis.com/compute/v1/projects/{project_id}/regions/{region}/autoscalers"
    params = {"autoscaler": autoscaler_name}
    body = {"autoscalingPolicy": {"minNumReplicas": 0, "maxNumReplicas": 0}}
    try:
        resp = requests.patch(
            patch_url,
            params=params,
            json=body,
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        if resp.status_code in (200, 204):
            return ""
        return f"HTTP {resp.status_code}: {resp.text}"
    except Exception as e:  # noqa: BLE001
        return str(e)


def _parse_timestamp_to_seconds_ago(timestamp_str: str | None) -> float | None:
    if not timestamp_str:
        return None
    try:
        ts = str(timestamp_str).replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        return max(0.0, (now - dt).total_seconds())
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Failed to parse timestamp '{timestamp_str}': {e}")
        return None


def _get_mig_uptime_seconds(
    project_id: str, region: str, mig_name: str
) -> float | None:
    """Returns minimum uptime in seconds of instances in the MIG, or None if unknown/empty."""
    if compute_v1 is not None and hasattr(
        compute_v1, "RegionInstanceGroupManagersClient"
    ):
        try:
            client = compute_v1.RegionInstanceGroupManagersClient()
            req_cls = getattr(
                compute_v1,
                "ListManagedInstancesRegionInstanceGroupManagersRequest",
                None,
            )
            if req_cls is not None:
                req = req_cls(
                    project=project_id,
                    region=region,
                    instance_group_manager=mig_name,
                )
                resp = client.list_managed_instances(request=req, timeout=10.0)
            else:
                resp = client.list_managed_instances(
                    project=project_id,
                    region=region,
                    instance_group_manager=mig_name,
                    timeout=10.0,
                )
            uptimes = []
            for item in getattr(resp, "managed_instances", resp):
                ts = getattr(item, "creation_timestamp", None) or getattr(
                    getattr(item, "instance_status", None), "creation_timestamp", None
                )
                sec = _parse_timestamp_to_seconds_ago(ts)
                if sec is not None:
                    uptimes.append(sec)
            if uptimes:
                return min(uptimes)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Failed to list managed instances via compute_v1: {e}")

    token = _get_gcp_access_token()
    if not token:
        return None

    url = f"https://compute.googleapis.com/compute/v1/projects/{project_id}/regions/{region}/instanceGroupManagers/{mig_name}/listManagedInstances"
    try:
        resp = requests.post(
            url, headers={"Authorization": f"Bearer {token}"}, timeout=10
        )
        if resp.status_code == 200:
            data = resp.json()
            uptimes = []
            for item in data.get("managedInstances", []):
                ts = item.get("creationTimestamp") or item.get(
                    "instanceStatus", {}
                ).get("creationTimestamp")
                sec = _parse_timestamp_to_seconds_ago(ts)
                if sec is not None:
                    uptimes.append(sec)
            if uptimes:
                return min(uptimes)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Failed to list managed instances via REST API: {e}")
    return None


def _is_completed_condition(cond: object) -> bool:
    """Cloud Run v1/v2 の Condition オブジェクトまたは辞書が完了状態か判定する。"""
    if isinstance(cond, dict):
        cond_type = cond.get("type") or cond.get("type_")
        state_val = str(cond.get("state", "")).upper()
        status_val = str(cond.get("status", "")).upper()
    else:
        cond_type = getattr(cond, "type_", None) or getattr(cond, "type", None)
        state_val = str(getattr(cond, "state", "")).upper()
        status_val = str(getattr(cond, "status", "")).upper()

    if cond_type != "Completed":
        return False
    if "CONDITION_SUCCEEDED" in state_val or "CONDITION_FAILED" in state_val:
        return True
    return "TRUE" in status_val or "FALSE" in status_val


def _get_active_cloud_run_executions(
    project_id: str,
    region: str,
    job_prefixes: tuple[str, ...],
) -> tuple[list[CloudRunExecutionInfo], str]:
    """Returns (active_executions, error_message). On failure, error_message is non-empty."""
    active_jobs: list[CloudRunExecutionInfo] = []
    last_err: str = ""

    # 1. Try run_v2 ExecutionsClient
    if run_v2 is not None and hasattr(run_v2, "ExecutionsClient"):
        try:
            client = run_v2.ExecutionsClient()
            jobs_client = getattr(run_v2, "JobsClient", None)
            matched_job_names = []
            run_v2_has_error = False
            if jobs_client is not None:
                try:
                    jc = jobs_client()
                    for job_obj in jc.list_jobs(
                        parent=f"projects/{project_id}/locations/{region}",
                        timeout=10.0,
                    ):
                        j_short = getattr(job_obj, "name", "").split("/")[-1]
                        if any(j_short.startswith(p) for p in job_prefixes):
                            matched_job_names.append(job_obj.name)
                except Exception as je:  # noqa: BLE001
                    logger.debug(f"Failed to list jobs via run_v2 JobsClient: {je}")
                    run_v2_has_error = True
                    last_err = str(je)

            req_cls = getattr(run_v2, "ListExecutionsRequest", None)
            parents = matched_job_names or [
                f"projects/{project_id}/locations/{region}/jobs/{prefix}"
                for prefix in job_prefixes
            ]
            run_v2_active: list[CloudRunExecutionInfo] = []
            for parent in parents:
                try:
                    if req_cls is not None:
                        resp = client.list_executions(
                            request=req_cls(parent=parent), timeout=10.0
                        )
                    else:
                        resp = client.list_executions(parent=parent, timeout=10.0)
                    for ex in resp:
                        completion_time = getattr(ex, "completion_time", None)
                        if not completion_time:
                            conditions = getattr(ex, "conditions", []) or []
                            for cond in conditions:
                                if _is_completed_condition(cond):
                                    completion_time = True
                                    break
                        cancelled = getattr(ex, "cancelled", False)
                        if not completion_time and not cancelled:
                            create_time = getattr(ex, "create_time", None)
                            elapsed = (
                                _parse_timestamp_to_seconds_ago(str(create_time))
                                if create_time
                                else None
                            )
                            name = getattr(ex, "name", "")
                            job_name = (
                                name.split("/jobs/")[1].split("/")[0]
                                if "/jobs/" in name
                                else parent.split("/")[-1]
                            )
                            run_v2_active.append(
                                CloudRunExecutionInfo(
                                    name=name,
                                    job_name=job_name,
                                    elapsed_sec=elapsed,
                                )
                            )
                except Exception as inner_e:  # noqa: BLE001
                    logger.debug(
                        f"Could not list executions for job parent {parent}: {inner_e}"
                    )
                    run_v2_has_error = True
                    last_err = str(inner_e)
            if not run_v2_has_error:
                return run_v2_active, ""
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            logger.debug(f"Failed to list executions via run_v2: {e}")

    # 2. REST API fallback
    token = _get_gcp_access_token()
    if not token:
        return active_jobs, last_err or ERR_NO_COMPUTE_CLIENT

    headers = {"Authorization": f"Bearer {token}"}
    try:
        jobs_url = f"https://run.googleapis.com/v2/projects/{project_id}/locations/{region}/jobs"
        j_resp = requests.get(jobs_url, headers=headers, timeout=10)

        job_full_names: list[str] = []
        jobs_list_failed = False
        jobs_list_err = ""
        has_partial_jobs_error = False
        if j_resp.status_code == 200:
            next_page_token = None
            seen_job_tokens = set()
            while True:
                j_url = jobs_url
                if next_page_token:
                    if next_page_token in seen_job_tokens:
                        has_partial_jobs_error = True
                        jobs_list_err = f"Repeated nextPageToken {next_page_token} in jobs.list"
                        logger.warning(jobs_list_err)
                        break
                    seen_job_tokens.add(next_page_token)
                    j_url = f"{jobs_url}?pageToken={next_page_token}"
                curr_resp = requests.get(j_url, headers=headers, timeout=10) if next_page_token else j_resp
                if curr_resp.status_code != 200:
                    has_partial_jobs_error = True
                    jobs_list_err = f"HTTP {curr_resp.status_code} listing jobs page: {curr_resp.text}"
                    logger.warning(jobs_list_err)
                    break
                curr_data = curr_resp.json()
                for j in curr_data.get("jobs", []):
                    name = j.get("name", "")
                    short = name.rstrip("/").split("/")[-1]
                    if any(short.startswith(p) for p in job_prefixes):
                        job_full_names.append(name)
                next_page_token = curr_data.get("nextPageToken")
                if not next_page_token:
                    break
        else:
            jobs_list_failed = True
            jobs_list_err = f"HTTP {j_resp.status_code} listing jobs: {j_resp.text}"
            logger.warning(
                f"{jobs_list_err}. Falling back to candidate job execution endpoints."
            )

        if jobs_list_failed or has_partial_jobs_error:
            # First attempt cross-job execution listing under "-" if permitted
            cross_url = f"https://run.googleapis.com/v2/projects/{project_id}/locations/{region}/jobs/-/executions"
            cross_resp = requests.get(cross_url, headers=headers, timeout=10)
            if cross_resp.status_code == 200:
                job_full_names = [f"projects/{project_id}/locations/{region}/jobs/-"]
            else:
                env_suffix = os.getenv("ENVIRONMENT", "prod")
                candidates = set()
                for p in job_prefixes:
                    clean_p = p.rstrip("-")
                    candidates.add(clean_p)
                    candidates.add(f"{clean_p}-{env_suffix}")
                    candidates.add(f"{clean_p}-prod")
                    candidates.add(f"{clean_p}-stg")
                existing_jobs = set(job_full_names)
                for c in sorted(candidates):
                    c_full = f"projects/{project_id}/locations/{region}/jobs/{c}"
                    if c_full not in existing_jobs:
                        job_full_names.append(c_full)

        seen_execution_names = set()
        has_execution_error = False
        last_candidate_err = ""
        all_candidates_not_found = True
        for j_full_name in job_full_names:
            j_short_name = j_full_name.rstrip("/").split("/")[-1]
            exec_url = f"https://run.googleapis.com/v2/{j_full_name}/executions"
            next_exec_token = None
            seen_exec_tokens = set()
            while True:
                curr_exec_url = exec_url
                if next_exec_token:
                    if next_exec_token in seen_exec_tokens:
                        has_execution_error = True
                        last_candidate_err = f"Repeated nextPageToken {next_exec_token} for {j_short_name}"
                        logger.warning(last_candidate_err)
                        break
                    seen_exec_tokens.add(next_exec_token)
                    curr_exec_url = f"{exec_url}?pageToken={next_exec_token}"
                e_resp = requests.get(curr_exec_url, headers=headers, timeout=10)
                if e_resp.status_code == 404:
                    if next_exec_token:
                        # 404 on paginated page indicates retrieval failure
                        has_execution_error = True
                        last_candidate_err = f"HTTP 404 on pageToken for {j_short_name}"
                        logger.warning(last_candidate_err)
                    # Initial 404: job does not exist in this environment
                    break
                all_candidates_not_found = False
                if e_resp.status_code != 200:
                    has_execution_error = True
                    last_candidate_err = f"HTTP {e_resp.status_code}: {e_resp.text}"
                    logger.debug(
                        f"HTTP {e_resp.status_code} listing executions for {j_short_name}: {e_resp.text}"
                    )
                    break
                e_data = e_resp.json()
                for ex in e_data.get("executions", []):
                    ex_name = ex.get("name", "")
                    if ex_name in seen_execution_names:
                        continue
                    is_completed = bool(ex.get("completionTime"))
                    if not is_completed:
                        for cond in ex.get("conditions", []):
                            if _is_completed_condition(cond):
                                is_completed = True
                                break
                    is_cancelled = bool(ex.get("cancelled"))
                    if not is_completed and not is_cancelled:
                        seen_execution_names.add(ex_name)
                        create_ts = ex.get("createTime") or ex.get("startTime")
                        elapsed = _parse_timestamp_to_seconds_ago(create_ts)
                        exec_job_name = (
                            ex_name.split("/jobs/")[1].split("/")[0]
                            if "/jobs/" in ex_name
                            else j_short_name
                        )
                        active_jobs.append(
                            CloudRunExecutionInfo(
                                name=ex_name,
                                job_name=exec_job_name,
                                elapsed_sec=elapsed,
                            )
                        )
                next_exec_token = e_data.get("nextPageToken")
                if not next_exec_token:
                    break

        if has_execution_error:
            return active_jobs, last_candidate_err or jobs_list_err
        if has_partial_jobs_error:
            return active_jobs, jobs_list_err
        if jobs_list_failed and all_candidates_not_found:
            return active_jobs, jobs_list_err or "All candidate Cloud Run jobs returned 404"

        return active_jobs, ""
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Failed to query Cloud Run Executions via REST: {e}")
        return active_jobs, str(e)


def _cancel_cloud_run_execution(execution_name: str) -> str:
    """Cancels a Cloud Run Job Execution."""
    if run_v2 is not None and hasattr(run_v2, "ExecutionsClient"):
        try:
            client = run_v2.ExecutionsClient()
            req_cls = getattr(run_v2, "CancelExecutionRequest", None)
            if req_cls is not None:
                client.cancel_execution(
                    request=req_cls(name=execution_name), timeout=10.0
                )
            else:
                client.cancel_execution(name=execution_name, timeout=10.0)
            return ""
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Failed to cancel execution via run_v2: {e}")

    token = _get_gcp_access_token()
    if not token:
        return ERR_NO_COMPUTE_CLIENT

    url = f"https://run.googleapis.com/v2/{execution_name}:cancel"
    try:
        resp = requests.post(
            url, headers={"Authorization": f"Bearer {token}"}, timeout=10
        )
        if resp.status_code in (200, 204):
            return ""
        return f"HTTP {resp.status_code}: {resp.text}"
    except Exception as e:  # noqa: BLE001
        return str(e)


def _resize_mig_to_zero(project_id: str, region: str, mig_name: str) -> str:
    last_err = ""
    if compute_v1 is not None:
        try:
            client = compute_v1.RegionInstanceGroupManagersClient()
            client.resize(
                project=project_id,
                region=region,
                instance_group_manager=mig_name,
                size=0,
                timeout=10.0,
            )
            return ""
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            logger.warning(f"Failed to resize MIG via compute_v1: {e}")

    token = _get_gcp_access_token()
    if not token:
        return last_err or ERR_NO_COMPUTE_CLIENT

    resize_url = f"https://compute.googleapis.com/compute/v1/projects/{project_id}/regions/{region}/instanceGroupManagers/{mig_name}/resize?size=0"
    try:
        resp = requests.post(
            resize_url, headers={"Authorization": f"Bearer {token}"}, timeout=10
        )
        if resp.status_code not in (200, 204):
            return f"HTTP {resp.status_code}: {resp.text}"
        return ""
    except Exception as e:  # noqa: BLE001
        return str(e)


def _get_instance_info(
    project_id: str, zone: str, instance_name: str
) -> tuple[str, str, float | None]:
    """Retrieve instance status ('RUNNING', 'TERMINATED', etc.), error message, and uptime in seconds."""
    last_err = ""
    if compute_v1 is not None and hasattr(compute_v1, "InstancesClient"):
        try:
            client = compute_v1.InstancesClient()
            inst = client.get(
                project=project_id,
                zone=zone,
                instance=instance_name,
                timeout=10.0,
            )
            status = str(getattr(inst, "status", ""))
            ts = getattr(inst, "last_start_timestamp", None) or getattr(
                inst, "creation_timestamp", None
            )
            uptime = _parse_timestamp_to_seconds_ago(ts)
            return status, "", uptime
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            logger.debug(f"Failed to get instance info via compute_v1: {e}")

    token = _get_gcp_access_token()
    if not token:
        return "UNKNOWN", last_err or ERR_NO_COMPUTE_CLIENT, None

    url = f"https://compute.googleapis.com/compute/v1/projects/{project_id}/zones/{zone}/instances/{instance_name}"
    try:
        resp = requests.get(
            url, headers={"Authorization": f"Bearer {token}"}, timeout=10
        )
        if resp.status_code == 200:
            data = resp.json()
            status = str(data.get("status", "UNKNOWN"))
            ts = data.get("lastStartTimestamp") or data.get("creationTimestamp")
            uptime = _parse_timestamp_to_seconds_ago(ts)
            return status, "", uptime
        return "UNKNOWN", f"HTTP {resp.status_code}: {resp.text}", None
    except Exception as e:  # noqa: BLE001
        return "UNKNOWN", str(e), None


def _stop_instance(project_id: str, zone: str, instance_name: str) -> str:
    """Stop Compute Engine instance via compute_v1 or REST API fallback."""
    last_err = ""
    if compute_v1 is not None and hasattr(compute_v1, "InstancesClient"):
        try:
            client = compute_v1.InstancesClient()
            client.stop(
                project=project_id,
                zone=zone,
                instance=instance_name,
                timeout=15.0,
            )
            return ""
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            logger.warning(f"Failed to stop instance via compute_v1: {e}")

    token = _get_gcp_access_token()
    if not token:
        return last_err or ERR_NO_COMPUTE_CLIENT

    url = f"https://compute.googleapis.com/compute/v1/projects/{project_id}/zones/{zone}/instances/{instance_name}/stop"
    try:
        resp = requests.post(
            url, headers={"Authorization": f"Bearer {token}"}, timeout=10
        )
        if resp.status_code in (200, 204):
            return ""
        return f"HTTP {resp.status_code}: {resp.text}"
    except Exception as e:  # noqa: BLE001
        return str(e)


def _get_instance_network_received_bytes(
    project_id: str,
    zone: str,
    instance_name: str,
    window_sec: float = DEFAULT_TRAFFIC_WINDOW_SEC,
) -> tuple[int | None, str]:
    """Retrieve total received bytes count for a GCE instance over the past window_sec via Cloud Monitoring."""
    now = datetime.now(UTC)
    start_time = now.timestamp() - window_sec
    last_err = ""

    if monitoring_v3 is not None and hasattr(monitoring_v3, "MetricServiceClient"):
        try:
            client = monitoring_v3.MetricServiceClient()
            project_name = f"projects/{project_id}"
            interval = monitoring_v3.TimeInterval(
                {
                    "end_time": {"seconds": int(now.timestamp())},
                    "start_time": {"seconds": int(start_time)},
                }
            )
            # Query with filter matching instance_name
            filter_query = (
                'metric.type = "compute.googleapis.com/instance/network/received_bytes_count" '
                f'AND metric.labels.instance_name = "{instance_name}"'
            )
            results = client.list_time_series(
                request={
                    "name": project_name,
                    "filter": filter_query,
                    "interval": interval,
                    "view": monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL,
                },
                timeout=10.0,
            )
            total_bytes = 0
            series_found = False
            for series in results:
                series_found = True
                for point in series.points:
                    total_bytes += point.value.int64_value
            if series_found:
                return total_bytes, ""
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            logger.debug(f"Failed to query Cloud Monitoring via client library: {e}")

    token = _get_gcp_access_token()
    if not token:
        return None, last_err or ERR_NO_COMPUTE_CLIENT

    try:
        url = f"https://monitoring.googleapis.com/v3/projects/{project_id}/timeSeries"
        end_rfc = now.isoformat()
        start_rfc = datetime.fromtimestamp(start_time, tz=UTC).isoformat()
        params = {
            "filter": (
                'metric.type = "compute.googleapis.com/instance/network/received_bytes_count" '
                f'AND metric.labels.instance_name = "{instance_name}"'
            ),
            "interval.startTime": start_rfc,
            "interval.endTime": end_rfc,
            "view": "FULL",
        }
        total_bytes = 0
        series_found = False
        next_page_token = None
        seen_page_tokens = set()
        while True:
            curr_params = dict(params)
            if next_page_token:
                if next_page_token in seen_page_tokens:
                    err_msg = f"Repeated nextPageToken {next_page_token} in timeSeries query"
                    logger.warning(err_msg)
                    return None, err_msg
                seen_page_tokens.add(next_page_token)
                curr_params["pageToken"] = next_page_token
            resp = requests.get(
                url,
                params=curr_params,
                headers={"Authorization": f"Bearer {token}"},
                timeout=10,
            )
            if resp.status_code != 200:
                return None, f"HTTP {resp.status_code}: {resp.text}"
            data = resp.json()
            time_series = data.get("timeSeries", [])
            for ts in time_series:
                series_found = True
                for pt in ts.get("points", []):
                    val = pt.get("value", {}).get("int64Value", 0)
                    total_bytes += int(val)
            next_page_token = data.get("nextPageToken")
            if not next_page_token:
                break
        if not series_found:
            return None, f"No network received bytes time series found for instance '{instance_name}'"
        return total_bytes, ""
    except Exception as e:  # noqa: BLE001
        return None, str(e)


# システム監視・内部デーモンアカウント (外部接続判定から除外)
SYSTEM_DB_USERS: frozenset[str] = frozenset(
    {"event_scheduler", "root", "cloudsqladmin", "monitor"}
)


def _get_active_db_connections(
    host: str | None = None,
    port: int | None = None,
    user: str | None = None,
    password: str | None = None,
    db: str | None = None,
    max_idle_sec: int = 300,
) -> tuple[int, str]:
    """Inspect active external DB connections via SHOW PROCESSLIST (Issue #2372).

    Returns:
        tuple[int, str]: (count of active external connections, description/error message)
    """
    db_host = host or os.environ.get("DB_HOST", "127.0.0.1")
    port_raw = port or os.environ.get("DB_PORT", "6033")
    try:
        db_port = int(port_raw)
    except (ValueError, TypeError):
        db_port = 6033
    db_user = user or os.environ.get("DB_USER")
    db_password = password or os.environ.get("DB_PASSWORD")
    db_name = db or os.environ.get("DB_NAME")

    if not db_user or not db_password or not db_name:
        return 0, "DB credentials not fully configured; skipping DB connection check"

    try:
        import MySQLdb
    except ImportError:
        return 0, "MySQLdb not installed; skipping DB connection check"

    try:
        conn = MySQLdb.connect(
            host=db_host,
            port=db_port,
            user=db_user,
            passwd=db_password,
            db=db_name,
            connect_timeout=3,
        )
        cur = conn.cursor()
        cur.execute("SHOW PROCESSLIST")
        rows = cur.fetchall()
        cur.close()
        conn.close()

        external_conns: list[str] = []
        for row in rows:
            u = str(row[1] if len(row) > 1 else "").strip().lower()
            cmd = str(row[4] if len(row) > 4 else "").strip()
            elapsed_time = int(row[5]) if len(row) > 5 and row[5] is not None else 0
            if u in SYSTEM_DB_USERS:
                continue
            if cmd == "Binlog Dump":
                continue
            if cmd == "Sleep" and elapsed_time > max_idle_sec:
                continue
            external_conns.append(f"user '{u}' (cmd: {cmd}, time: {elapsed_time}s)")

        count = len(external_conns)
        desc = ", ".join(external_conns[:5])
        if count > 5:
            desc += f" (and {count - 5} more)"
        return count, desc
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to query DB SHOW PROCESSLIST: %s", e)
        return 0, f"DB connection check skipped due to error: {e}"


def check_and_stop_proxysql_instance(
    project_id: str,
    zone: str,
    instance_name: str,
    job_prefixes: tuple[str, ...] = (
        "realestate-crawler-pipeline",
        "realestate-ml-pipeline",
        "realestate-migrate",
    ),
    grace_period_sec: float = DEFAULT_GRACE_PERIOD_SEC,
    timeout_threshold_sec: float = DEFAULT_HUNG_THRESHOLD_SEC,
    max_uptime_sec: float = DEFAULT_MAX_UPTIME_SEC,
    traffic_threshold_bytes: int = DEFAULT_TRAFFIC_THRESHOLD_BYTES,
    traffic_window_sec: float = DEFAULT_TRAFFIC_WINDOW_SEC,
    skip_traffic_check: bool = False,
    dry_run: bool = False,
) -> ResourceInspectionResult:
    """
    Checks if single ProxySQL instance is RUNNING.
    - If status in ('TERMINATED', 'STOPPED', 'STOPPING'): returns safely stopped.
    - If launched within grace_period_sec: skips stop (startup grace).
    - If uptime > max_uptime_sec: forces stop regardless of traffic to prevent indefinite zombie cost.
    - If Cloud Run Jobs (crawler, ML, migrate) are actively RUNNING within timeout_threshold_sec: skips stop.
    - If Cloud Run Jobs exceeded timeout_threshold_sec (hung): cancels executions and stops instance (Dual Kill).
    - If no active Cloud Run Jobs, checks recent network traffic:
        - If received bytes >= traffic_threshold_bytes: skips stop (active local/external queries).
        - If received bytes < traffic_threshold_bytes (idle / health checks only): stops instance.
    """
    status, err, uptime = _get_instance_info(project_id, zone, instance_name)
    if err:
        err_msg = f":rotating_light: *【緊急】ProxySQL インスタンス状態取得失敗*: {err}"
        logger.error(err_msg)
        send_slack_alert(err_msg)
        return ResourceInspectionResult(
            was_leaked=True, forced_stop=False, leaked_size=-1, details=err
        )

    logger.info(f"ProxySQL instance '{instance_name}' current status: {status}")

    if status in ("TERMINATED", "STOPPED", "STOPPING"):
        logger.info(f"ProxySQL instance is safely stopped (status: {status}).")
        return ResourceInspectionResult(
            was_leaked=False,
            forced_stop=False,
            leaked_size=0,
            skipped_reason="stopped",
        )

    # 1. Grace Period & Max Uptime check
    if uptime is None:
        logger.info(
            f"ProxySQL instance '{instance_name}' uptime could not be determined. "
            f"Skipping stop to prevent terminating newly launched instance."
        )
        return ResourceInspectionResult(
            was_leaked=False,
            forced_stop=False,
            leaked_size=1,
            skipped_reason="uptime_unknown",
        )
    if uptime <= grace_period_sec:
        logger.info(
            f"ProxySQL instance '{instance_name}' was launched {uptime:.1f}s ago "
            f"(<= grace_period {grace_period_sec}s). Skipping stop."
        )
        return ResourceInspectionResult(
            was_leaked=False,
            forced_stop=False,
            leaked_size=1,
            skipped_reason="grace_period",
        )

    # 2. Check active Cloud Run Jobs
    region = "-".join(zone.split("-")[:2]) if zone else "asia-northeast1"
    active_jobs, exec_err = _get_active_cloud_run_executions(
        project_id=project_id, region=region, job_prefixes=job_prefixes
    )
    if exec_err:
        err_msg = (
            f":rotating_light: *【緊急】Cloud Run Executions取得失敗*: {exec_err}。"
            f"安全のためProxySQL停止をスキップしました。"
        )
        logger.error(err_msg)
        send_slack_alert(err_msg)
        return ResourceInspectionResult(
            was_leaked=True,
            forced_stop=False,
            leaked_size=1,
            details=exec_err,
            skipped_reason="api_error",
        )

    # Max uptime check: hard kill if instance has been running beyond max_uptime_sec and no legitimate jobs running
    if uptime > max_uptime_sec and not active_jobs:
        warning_msg = (
            f":warning: *【ゾンビ課金アラート】ProxySQL連続稼働時間上限超過検知*\n"
            f"・プロジェクト: `{project_id}`\n"
            f"・ゾーン: `{zone}`\n"
            f"・稼働時間: {int(uptime)}s (上限: {int(max_uptime_sec)}s)\n"
            f"・処置: {'[DRY-RUN] 停止スキップ' if dry_run else '自動強制停止を実行しました。'}"
        )
        logger.warning(warning_msg)
        send_slack_alert(warning_msg)
        if dry_run:
            return ResourceInspectionResult(
                was_leaked=True, forced_stop=False, leaked_size=1, skipped_reason="max_uptime_exceeded"
            )
        stop_err = _stop_instance(project_id, zone, instance_name)
        return ResourceInspectionResult(
            was_leaked=True,
            forced_stop=not stop_err,
            leaked_size=1,
            skipped_reason="max_uptime_exceeded",
            details=stop_err,
        )

    if active_jobs:
        hung_jobs = [
            j
            for j in active_jobs
            if j.elapsed_sec is None
            or j.elapsed_sec > get_job_hung_threshold(j.job_name, timeout_threshold_sec)
        ]
        if not hung_jobs:
            job_desc = ", ".join(
                f"`{j.job_name}` ({int(j.elapsed_sec) if j.elapsed_sec is not None else 'unknown'}s)"
                for j in active_jobs
            )
            info_msg = (
                f":information_source: *【Safety-Net】クローラー/MLパイプライン正常実行中のためProxySQLの起動を継続しました*\n"
                f"・プロジェクト: `{project_id}`\n"
                f"・稼働ジョブ: {job_desc}\n"
                f"・ProxySQL: `{instance_name}` (RUNNING)"
            )
            logger.info(info_msg)
            send_slack_info(info_msg)
            return ResourceInspectionResult(
                was_leaked=False,
                forced_stop=False,
                leaked_size=1,
                skipped_reason="job_running",
            )

        # Hung jobs detected! Trigger Dual Hard-Kill
        hung_desc = ", ".join(
            f"`{j.job_name}` ({int(j.elapsed_sec) if j.elapsed_sec is not None else 'unknown'}s)"
            for j in hung_jobs
        )
        warning_msg = (
            f":warning: *【ゾンビ課金アラート】ジョブ異常超過検知*\n"
            f"・プロジェクト: `{project_id}`\n"
            f"・ゾーン: `{zone}`\n"
            f"・超過ジョブ: {hung_desc}\n"
            f"・処置: {'[DRY-RUN] 停止スキップ' if dry_run else 'Cloud Run Job キャンセル および ProxySQL インスタンス強制停止を実行しました。'}"
        )
        logger.warning(warning_msg)
        send_slack_alert(warning_msg)

        if dry_run:
            return ResourceInspectionResult(
                was_leaked=True,
                forced_stop=False,
                leaked_size=1,
                canceled_jobs=[j.name for j in hung_jobs],
            )

        canceled_names = []
        cancel_errors = []
        for j in hung_jobs:
            c_err = _cancel_cloud_run_execution(j.name)
            if c_err:
                logger.warning(f"Failed to cancel {j.name}: {c_err}")
                cancel_errors.append(f"{j.job_name}: {c_err}")
            else:
                canceled_names.append(j.name)

        healthy_jobs = [j for j in active_jobs if j not in hung_jobs]
        if healthy_jobs:
            healthy_desc = ", ".join(
                f"`{j.job_name}` ({int(j.elapsed_sec) if j.elapsed_sec is not None else 'unknown'}s)"
                for j in healthy_jobs
            )
            logger.info(
                f"Hung jobs {[j.name for j in hung_jobs]} were cancelled, but healthy jobs "
                f"({healthy_desc}) are still legitimately running. Skipping ProxySQL stop."
            )
            return ResourceInspectionResult(
                was_leaked=False,
                forced_stop=False,
                leaked_size=1,
                canceled_jobs=canceled_names,
                skipped_reason="healthy_jobs_still_running",
            )

        stop_err = _stop_instance(project_id, zone, instance_name)
        if cancel_errors or stop_err:
            fail_items = []
            if cancel_errors:
                fail_items.append(f"Job cancel failures: {', '.join(cancel_errors)}")
            if stop_err:
                fail_items.append(f"ProxySQL stop failure: {stop_err}")
            send_slack_alert(
                f":rotating_light: *【緊急】強制停止処理で一部失敗が発生しました*: {'; '.join(fail_items)}"
            )

        return ResourceInspectionResult(
            was_leaked=True,
            forced_stop=not stop_err and len(canceled_names) == len(hung_jobs),
            leaked_size=1,
            canceled_jobs=canceled_names,
            details=stop_err or ("; ".join(cancel_errors)),
        )

    # 3. No active Cloud Run jobs: Check active network traffic before stopping (unless explicitly skipped after local prod teardown)
    if not skip_traffic_check:
        traffic_bytes, traffic_err = _get_instance_network_received_bytes(
            project_id, zone, instance_name, window_sec=traffic_window_sec
        )
        if traffic_bytes is None:
            logger.warning(
                f"Could not determine traffic for ProxySQL instance '{instance_name}': {traffic_err}. "
                "Deferring stop to prevent terminating active instance."
            )
            return ResourceInspectionResult(
                was_leaked=False,
                forced_stop=False,
                leaked_size=1,
                skipped_reason="traffic_unknown",
                details=traffic_err,
            )

        if traffic_bytes >= traffic_threshold_bytes:
            traffic_mb = traffic_bytes / (1024 * 1024)
            info_msg = (
                f":information_source: *【Safety-Net】アクティブな外部クエリ通信を検知したためProxySQLの起動を継続しました*\n"
                f"・プロジェクト: `{project_id}`\n"
                f"・ProxySQL: `{instance_name}` (RUNNING)\n"
                f"・直近{int(traffic_window_sec/60)}分間受信量: {traffic_mb:.2f} MB (閾値: {traffic_threshold_bytes/(1024*1024):.1f} MB)"
            )
            logger.info(info_msg)
            send_slack_info(info_msg)
            return ResourceInspectionResult(
                was_leaked=False,
                forced_stop=False,
                leaked_size=1,
                skipped_reason="active_traffic",
            )

    # 3.1 Check active external DB connections before stopping (Issue #2372)
    active_db_conns, db_desc = _get_active_db_connections()
    if active_db_conns > 0:
        info_msg = (
            f":information_source: *【Safety-Net】アクティブな外部DB接続を検知したためProxySQLの起動を継続しました*\n"
            f"・プロジェクト: `{project_id}`\n"
            f"・ProxySQL: `{instance_name}` (RUNNING)\n"
            f"・外部アクティブ接続: {active_db_conns}件 ({db_desc})"
        )
        logger.info(info_msg)
        send_slack_info(info_msg)
        return ResourceInspectionResult(
            was_leaked=False,
            forced_stop=False,
            leaked_size=1,
            skipped_reason="active_db_connections",
            details=db_desc,
        )

    # 4. No active jobs and traffic below threshold (or local prod teardown requested stop)
    if skip_traffic_check:
        logger.info(
            f"Stopping ProxySQL instance '{instance_name}' after local production job teardown (no active Cloud Run jobs)."
        )
    else:
        warning_msg = (
            f":warning: *【ゾンビ課金アラート】ProxySQL停止漏れ検知*\n"
            f"・プロジェクト: `{project_id}`\n"
            f"・ゾーン: `{zone}`\n"
            f"・インスタンス名: `{instance_name}`\n"
            f"・検知時状態: `{status}`\n"
            f"・処置: {'[DRY-RUN] 停止スキップ' if dry_run else '自動強制停止を実行しました。'}"
        )
        logger.warning(warning_msg)
        send_slack_alert(warning_msg)

    if dry_run:
        return ResourceInspectionResult(
            was_leaked=True, forced_stop=False, leaked_size=1
        )

    stop_err = _stop_instance(project_id, zone, instance_name)
    if not stop_err:
        logger.info(f"Successfully stopped ProxySQL instance '{instance_name}'.")
        return ResourceInspectionResult(
            was_leaked=True, forced_stop=True, leaked_size=1
        )

    err_msg = f"Failed to stop ProxySQL instance '{instance_name}': {stop_err}"
    logger.error(err_msg)
    send_slack_alert(
        f":rotating_light: *【緊急】ProxySQL インスタンスの強制停止に失敗しました*: {err_msg}"
    )
    return ResourceInspectionResult(
        was_leaked=True,
        forced_stop=False,
        leaked_size=1,
        details=stop_err,
    )


def check_and_stop_proxysql_mig(
    project_id: str,
    region: str,
    mig_name: str,
    job_prefixes: tuple[str, ...] = (
        "realestate-crawler-pipeline",
        "realestate-ml-pipeline",
        "realestate-migrate",
    ),
    grace_period_sec: float = DEFAULT_GRACE_PERIOD_SEC,
    timeout_threshold_sec: float = DEFAULT_HUNG_THRESHOLD_SEC,
    max_uptime_sec: float = DEFAULT_MAX_UPTIME_SEC,
    dry_run: bool = False,
    fallback_to_instance: bool = False,
    skip_traffic_check: bool = False,
) -> ResourceInspectionResult:
    """
    Checks if ProxySQL MIG target_size > 0.
    - If target_size == 0: returns safely stopped.
    - If launched within grace_period_sec: skips stop (startup grace).
    - If Cloud Run Jobs (crawler, ML, migrate) are actively RUNNING within timeout_threshold_sec: skips stop.
    - If Cloud Run Jobs exceeded timeout_threshold_sec (hung): cancels executions and stops MIG (Dual Kill).
    - If no active Cloud Run Jobs (orphaned): stops MIG immediately.
    """
    current_target_size, err, autoscaler = _get_mig_info(project_id, region, mig_name)
    if err:
        # fallback_to_instance が有効で MIG が 404 (Not Found) の場合、単一 GCE インスタンス構成へフォールバック
        err_lower = err.lower()
        if fallback_to_instance and ("404" in err_lower or "not found" in err_lower):
            fallback_instance = os.environ.get(
                "PROXYSQL_INSTANCE_NAME",
                f"proxysql-instance-{os.environ.get('ENVIRONMENT', 'prod')}",
            )
            fallback_zone = os.environ.get("PROXYSQL_ZONE", f"{region}-a")
            logger.info(
                f"ProxySQL MIG '{mig_name}' not found (404). Falling back to single GCE instance '{fallback_instance}' in zone '{fallback_zone}'."
            )
            return check_and_stop_proxysql_instance(
                project_id=project_id,
                zone=fallback_zone,
                instance_name=fallback_instance,
                job_prefixes=job_prefixes,
                grace_period_sec=grace_period_sec,
                timeout_threshold_sec=timeout_threshold_sec,
                max_uptime_sec=max_uptime_sec,
                skip_traffic_check=skip_traffic_check,
                dry_run=dry_run,
            )

        err_msg = f":rotating_light: *【緊急】ProxySQL MIG状態取得失敗*: {err}"
        logger.error(err_msg)
        send_slack_alert(err_msg)
        return ResourceInspectionResult(
            was_leaked=True, forced_stop=False, leaked_size=-1, details=err
        )

    logger.info(f"ProxySQL MIG '{mig_name}' current target_size: {current_target_size}")

    if current_target_size == 0:
        logger.info("ProxySQL MIG is safely stopped (target_size = 0).")
        return ResourceInspectionResult(
            was_leaked=False,
            forced_stop=False,
            leaked_size=0,
            skipped_reason="stopped",
        )

    # 1. Grace Period check (avoid startup race conditions)
    mig_uptime = _get_mig_uptime_seconds(project_id, region, mig_name)
    if mig_uptime is None:
        logger.info(
            f"ProxySQL MIG '{mig_name}' uptime could not be determined. "
            f"Skipping stop to prevent terminating newly launched instances."
        )
        return ResourceInspectionResult(
            was_leaked=False,
            forced_stop=False,
            leaked_size=current_target_size,
            skipped_reason="uptime_unknown",
        )
    if mig_uptime <= grace_period_sec:
        logger.info(
            f"ProxySQL MIG '{mig_name}' was launched {mig_uptime:.1f}s ago "
            f"(<= grace_period {grace_period_sec}s). Skipping stop."
        )
        return ResourceInspectionResult(
            was_leaked=False,
            forced_stop=False,
            leaked_size=current_target_size,
            skipped_reason="grace_period",
        )

    # 2. Check active Cloud Run Jobs (including crawler, ML pricing pipeline, migration)
    active_jobs, exec_err = _get_active_cloud_run_executions(
        project_id=project_id, region=region, job_prefixes=job_prefixes
    )
    if exec_err:
        err_msg = (
            f":rotating_light: *【緊急】Cloud Run Executions取得失敗*: {exec_err}。"
            f"安全のためProxySQL停止をスキップしました。"
        )
        logger.error(err_msg)
        send_slack_alert(err_msg)
        return ResourceInspectionResult(
            was_leaked=True,
            forced_stop=False,
            leaked_size=current_target_size,
            details=exec_err,
            skipped_reason="api_error",
        )

    if active_jobs:
        # Unknown/missing elapsed_sec is treated as timed out (failsafe)
        hung_jobs = [
            j
            for j in active_jobs
            if j.elapsed_sec is None
            or j.elapsed_sec > get_job_hung_threshold(j.job_name, timeout_threshold_sec)
        ]
        if not hung_jobs:
            # All active jobs are legitimately running within timeout
            job_desc = ", ".join(
                f"`{j.job_name}` ({int(j.elapsed_sec) if j.elapsed_sec is not None else 'unknown'}s)"
                for j in active_jobs
            )
            info_msg = (
                f":information_source: *【Safety-Net】クローラー/MLパイプライン正常実行中のためProxySQLの起動を継続しました*\n"
                f"・プロジェクト: `{project_id}`\n"
                f"・稼働ジョブ: {job_desc}\n"
                f"・MIGサイズ: `{current_target_size}` 台"
            )
            logger.info(info_msg)
            send_slack_info(info_msg)
            return ResourceInspectionResult(
                was_leaked=False,
                forced_stop=False,
                leaked_size=current_target_size,
                skipped_reason="job_running",
            )

        # Hung jobs detected! Trigger Dual Hard-Kill
        hung_desc = ", ".join(
            f"`{j.job_name}` ({int(j.elapsed_sec) if j.elapsed_sec is not None else 'unknown'}s)"
            for j in hung_jobs
        )
        warning_msg = (
            f":warning: *【ゾンビ課金アラート】ジョブ異常超過検知*\n"
            f"・プロジェクト: `{project_id}`\n"
            f"・リージョン: `{region}`\n"
            f"・超過ジョブ: {hung_desc}\n"
            f"・処置: {'[DRY-RUN] 停止スキップ' if dry_run else 'Cloud Run Job キャンセル および ProxySQL MIG 自動強制停止 (size -> 0) を実行しました。'}"
        )
        logger.warning(warning_msg)
        send_slack_alert(warning_msg)

        if dry_run:
            return ResourceInspectionResult(
                was_leaked=True,
                forced_stop=False,
                leaked_size=current_target_size,
                canceled_jobs=[j.name for j in hung_jobs],
            )

        canceled_names = []
        cancel_errors = []
        for j in hung_jobs:
            c_err = _cancel_cloud_run_execution(j.name)
            if c_err:
                logger.warning(f"Failed to cancel {j.name}: {c_err}")
                cancel_errors.append(f"{j.job_name}: {c_err}")
            else:
                canceled_names.append(j.name)

        # Check if there are other jobs legitimately running within timeout
        healthy_jobs = [j for j in active_jobs if j not in hung_jobs]
        if healthy_jobs:
            healthy_desc = ", ".join(
                f"`{j.job_name}` ({int(j.elapsed_sec) if j.elapsed_sec is not None else 'unknown'}s)"
                for j in healthy_jobs
            )
            logger.info(
                f"Hung jobs {[j.name for j in hung_jobs]} were cancelled, but healthy jobs "
                f"({healthy_desc}) are still legitimately running. Skipping ProxySQL MIG stop."
            )
            return ResourceInspectionResult(
                was_leaked=False,
                forced_stop=False,
                leaked_size=current_target_size,
                canceled_jobs=canceled_names,
                skipped_reason="healthy_jobs_still_running",
            )

        auto_name = _extract_autoscaler_name(autoscaler)
        if auto_name:
            stop_err = _stop_autoscaler(project_id, region, auto_name)
        else:
            stop_err = _resize_mig_to_zero(project_id, region, mig_name)

        if cancel_errors or stop_err:
            fail_items = []
            if cancel_errors:
                fail_items.append(f"Job cancel failures: {', '.join(cancel_errors)}")
            if stop_err:
                fail_items.append(f"ProxySQL stop failure: {stop_err}")
            send_slack_alert(
                f":rotating_light: *【緊急】強制停止処理で一部失敗が発生しました*: {'; '.join(fail_items)}"
            )

        return ResourceInspectionResult(
            was_leaked=True,
            forced_stop=not stop_err and len(canceled_names) == len(hung_jobs),
            leaked_size=current_target_size,
            canceled_jobs=canceled_names,
            details=stop_err or ("; ".join(cancel_errors)),
        )

    # 3. No active jobs (orphaned ProxySQL MIG)
    warning_msg = (
        f":warning: *【ゾンビ課金アラート】ProxySQL MIG停止漏れ検知*\n"
        f"・プロジェクト: `{project_id}`\n"
        f"・リージョン: `{region}`\n"
        f"・MIG名: `{mig_name}`\n"
        f"・検知時サイズ: `{current_target_size}` 台\n"
        f"・処置: {'[DRY-RUN] 停止スキップ' if dry_run else '自動強制停止 (size -> 0) を実行しました。'}"
    )
    logger.warning(warning_msg)
    send_slack_alert(warning_msg)

    if dry_run:
        return ResourceInspectionResult(
            was_leaked=True, forced_stop=False, leaked_size=current_target_size
        )

    auto_name = _extract_autoscaler_name(autoscaler)
    if auto_name:
        logger.info(
            f"MIG is managed by autoscaler '{auto_name}'. Scaling autoscaler to 0."
        )
        stop_err = _stop_autoscaler(project_id, region, auto_name)
    else:
        stop_err = _resize_mig_to_zero(project_id, region, mig_name)

    if not stop_err:
        logger.info(f"Successfully stopped ProxySQL MIG '{mig_name}'.")
        return ResourceInspectionResult(
            was_leaked=True, forced_stop=True, leaked_size=current_target_size
        )

    err_msg = f"Failed to stop ProxySQL MIG '{mig_name}': {stop_err}"
    logger.error(err_msg)
    send_slack_alert(
        f":rotating_light: *【緊急】ProxySQL MIGの強制停止に失敗しました*: {err_msg}"
    )
    return ResourceInspectionResult(
        was_leaked=True,
        forced_stop=False,
        leaked_size=current_target_size,
        details=stop_err,
    )


def _read_gcs_json(blob_key: str, bucket_name: str | None = None) -> dict | None:
    """GCS から JSON メタデータ（配信ハートビート等）を安全に読み込む (Issue #1849)"""
    try:
        import json

        from google.cloud import storage

        bucket_id = bucket_name or os.environ.get("STORAGE_BUCKET") or DEFAULT_GCS_BUCKET
        client = storage.Client()
        blob = client.bucket(bucket_id).blob(blob_key)
        if not blob.exists():
            return None
        raw = blob.download_as_text(encoding="utf-8")
        data = json.loads(raw) if raw else None
        return data if isinstance(data, dict) else None
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to read GCS JSON %s: %s", blob_key, e)
        return None


def _write_gcs_json(blob_key: str, payload: dict, bucket_name: str | None = None) -> bool:
    """GCS へ JSON メタデータを安全に書き込む (Issue #1849)"""
    try:
        import json

        from google.cloud import storage

        bucket_id = bucket_name or os.environ.get("STORAGE_BUCKET") or DEFAULT_GCS_BUCKET
        client = storage.Client()
        blob = client.bucket(bucket_id).blob(blob_key)
        blob.upload_from_string(
            json.dumps(payload, ensure_ascii=False, indent=2),
            content_type="application/json",
        )
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to write GCS JSON %s: %s", blob_key, e)
        return False


def check_daily_recommendation_delivery(
    active_ml_jobs: list[CloudRunExecutionInfo],
    *,
    now_jst: datetime | None = None,
    bucket_name: str | None = None,
    dry_run: bool = False,
) -> bool:
    """当日 JST の割安物件通知が未配信である事をプロセス外から検知し Slack アラートを発報する (Issue #1849)"""
    from datetime import timedelta, timezone

    jst_tz = timezone(timedelta(hours=9))
    current_jst = now_jst or datetime.now(jst_tz)
    today_jst = current_jst.date().isoformat()

    rec_hb = _read_gcs_json(RECOMMENDATION_HEARTBEAT_GCS_KEY, bucket_name=bucket_name)
    if (
        isinstance(rec_hb, dict)
        and rec_hb.get("completed_date_jst") == today_jst
        and rec_hb.get("status") == "ok"
    ):
        return False

    if active_ml_jobs:
        return False

    ml_status = _read_gcs_json(ML_PIPELINE_STATUS_GCS_KEY, bucket_name=bucket_name)
    ml_failed_today = (
        isinstance(ml_status, dict)
        and ml_status.get("date_jst") == today_jst
        and ml_status.get("status") == "failed"
    )
    past_deadline = (current_jst.hour, current_jst.minute) >= (
        RECOMMENDATION_DEADLINE_HOUR_JST,
        RECOMMENDATION_DEADLINE_MINUTE_JST,
    )
    if not past_deadline and not ml_failed_today:
        return False

    alerted = _read_gcs_json(RECOMMENDATION_MISSING_ALERT_GCS_KEY, bucket_name=bucket_name)
    if isinstance(alerted, dict) and alerted.get("alerted_date_jst") == today_jst:
        return False

    last_ok_date = rec_hb.get("completed_date_jst") if isinstance(rec_hb, dict) else "未記録"
    failed_steps = (
        ml_status.get("failed_steps", []) if isinstance(ml_status, dict) else []
    )
    reason_detail = (
        "; ".join(str(s) for s in failed_steps[:3])
        if failed_steps
        else "MLパイプライン未完了またはコンテナ異常終了（OOM/タイムアウト等）の疑い"
    )
    msg = (
        f"🚨 *【割安物件通知 未配信検知 (Safety-Net Watchdog)】*\n"
        f"• *対象日 (JST)*: {today_jst}\n"
        f"• *最終正常配信日*: {last_ok_date}\n"
        f"• *推定原因*: {reason_detail}\n"
        f"※ 日次 Auto-Heal 同期（`sync-auto-heal-issues.yml`）の修復キュー対象にも自動登録されます。"
    )
    if dry_run:
        logger.info("[DRY-RUN] Would alert missing daily recommendation: %s", msg)
        return True

    send_slack_alert(msg)
    dev_ch = os.environ.get("SLACK_DEV_CHANNEL", "dev-agent")
    send_slack_alert(msg, channel=dev_ch)
    _write_gcs_json(
        RECOMMENDATION_MISSING_ALERT_GCS_KEY,
        {
            "alerted_date_jst": today_jst,
            "alerted_at_utc": datetime.now(UTC).isoformat(),
            "reason": reason_detail,
        },
        bucket_name=bucket_name,
    )
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Ensure GCP on-demand resources are safely stopped."
    )
    parser.add_argument(
        "--project-id",
        default=os.environ.get(
            "GCP_PROJECT", os.environ.get("GOOGLE_CLOUD_PROJECT", "sumifu")
        ),
        help="GCP Project ID",
    )
    parser.add_argument(
        "--region",
        default=os.environ.get("GCP_REGION", "asia-northeast1"),
        help="GCP Region",
    )
    parser.add_argument(
        "--mig-name",
        default=os.environ.get("PROXYSQL_MIG_NAME", "proxysql-mig-prod"),
        help="ProxySQL Region IGM Name",
    )
    parser.add_argument(
        "--job-prefixes",
        default="realestate-crawler-pipeline,realestate-ml-pipeline,realestate-migrate",
        help="Comma-separated prefixes of monitored Cloud Run Jobs",
    )
    parser.add_argument(
        "--grace-period-sec",
        type=float,
        default=DEFAULT_GRACE_PERIOD_SEC,
        help="Grace period in seconds for newly launched instances (default: 900s / 15m)",
    )
    parser.add_argument(
        "--timeout-threshold-sec",
        type=float,
        default=DEFAULT_HUNG_THRESHOLD_SEC,
        help="Timeout threshold in seconds for active jobs before forced cancel (default: 15000s / 250m)",
    )
    parser.add_argument(
        "--max-uptime-sec",
        type=float,
        default=float(os.environ.get("PROXYSQL_MAX_UPTIME_SEC", DEFAULT_MAX_UPTIME_SEC)),
        help="Hard max continuous uptime in seconds before forced stop when no Cloud Run jobs are active (default: 72000s / 20h, env: PROXYSQL_MAX_UPTIME_SEC)",
    )
    parser.add_argument(
        "--instance-name",
        default=os.environ.get("PROXYSQL_INSTANCE_NAME", ""),
        help="ProxySQL Compute Engine Instance Name (Direct VPC single instance mode)",
    )
    parser.add_argument(
        "--zone",
        default=os.environ.get("PROXYSQL_ZONE", ""),
        help="ProxySQL Compute Engine Instance Zone",
    )
    parser.add_argument(
        "--skip-traffic-check",
        action="store_true",
        help="Skip 10-minute network traffic check when stopping after local production job teardown (still enforces active Cloud Run job guard)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check only without resizing",
    )

    args = parser.parse_args()
    prefixes = tuple(p.strip() for p in args.job_prefixes.split(",") if p.strip())

    logger.info("=== [START] Checking for leaked GCP resources ===")
    if args.instance_name:
        inst_zone = args.zone or os.environ.get("PROXYSQL_ZONE") or f"{args.region}-a"
        result = check_and_stop_proxysql_instance(
            project_id=args.project_id,
            zone=inst_zone,
            instance_name=args.instance_name,
            job_prefixes=prefixes,
            grace_period_sec=args.grace_period_sec,
            timeout_threshold_sec=args.timeout_threshold_sec,
            max_uptime_sec=args.max_uptime_sec,
            skip_traffic_check=args.skip_traffic_check,
            dry_run=args.dry_run,
        )
    else:
        result = check_and_stop_proxysql_mig(
            project_id=args.project_id,
            region=args.region,
            mig_name=args.mig_name,
            job_prefixes=prefixes,
            grace_period_sec=args.grace_period_sec,
            timeout_threshold_sec=args.timeout_threshold_sec,
            max_uptime_sec=args.max_uptime_sec,
            dry_run=args.dry_run,
            fallback_to_instance=True,
            skip_traffic_check=args.skip_traffic_check,
        )

    # 当日 JST の割安物件通知未配信 Watchdog (Issue #1849)
    try:
        active_ml_jobs, _ = _get_active_cloud_run_executions(
            project_id=args.project_id,
            region=args.region,
            job_prefixes=("realestate-ml-pipeline",),
        )
        check_daily_recommendation_delivery(
            active_ml_jobs=active_ml_jobs,
            dry_run=args.dry_run,
        )
    except Exception as wd_err:  # noqa: BLE001
        logger.warning("Recommendation delivery watchdog skipped due to error: %s", wd_err)

    if result.was_leaked:
        if result.forced_stop:
            logger.warning(
                f"Leaked resource detected and forcibly stopped: {result.leaked_size} instances."
            )
            return 0
        logger.error(f"Leaked resource detected but failed to stop: {result.details}")
        return 1

    logger.info(
        "=== [FINISH] All checked resources are safely stopped or legitimately active. ==="
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
