"""
オブジェクトストレージ (MinIO / GCS 互換) 操作用ユーティリティ
将来的な Google Cloud (Cloud Storage) 移管を見据え、
S3/GCS互換のMinIOオブジェクトストレージへ画像をアップロード・管理するインターフェースを提供します。
"""
import json
import logging
import os
import time

logger = logging.getLogger(__name__)

_GCS_RETRYABLE_STATUS_CODES = (403, 408, 429, 500, 502, 503, 504)


def _load_boto3():
    """Lazy-import boto3 and botocore Config so non-MinIO processes avoid ~17MB startup RSS."""
    import boto3
    from botocore.client import Config

    return boto3, Config


def _load_gcs_storage():
    """Lazy-import google.cloud.storage so MinIO-only environments stay bootable."""
    from google.cloud import storage as gcs_storage

    return gcs_storage


MINIO_DEFAULT_HOST = "minio:9000"
MINIO_LOCAL_HOST = "localhost:9000"
MINIO_DEFAULT_ENDPOINT = f"http://{MINIO_DEFAULT_HOST}"  # NOSONAR
DEFAULT_GCS_BUCKET = "realestate-artifacts-sumifu-prod"
DEFAULT_GCS_IMAGE_BUCKET = "realestate-property-images-sumifu-prod"
DEFAULT_MINIO_BUCKET = "realestate-images"


class ObjectStorageManager:
    def __init__(self, bucket_name_override: str | None = None):
        raw_backend = os.getenv("STORAGE_BACKEND")
        if raw_backend:
            self.backend = raw_backend.lower()
        elif os.getenv("DB_PORT") == "6033":
            self.backend = "gcs"
        else:
            self.backend = "minio"
        self.endpoint_url = os.getenv("STORAGE_ENDPOINT", MINIO_DEFAULT_ENDPOINT)
        is_cloud_env = os.getenv("IS_CLOUD", "").strip().lower() in ("true", "1")
        # Non-cloud environments resolve minio:9000 to localhost:9000
        if not is_cloud_env and MINIO_DEFAULT_HOST in self.endpoint_url:
            self.endpoint_url = self.endpoint_url.replace(MINIO_DEFAULT_HOST, MINIO_LOCAL_HOST)
        self.access_key = os.getenv("STORAGE_ACCESS_KEY", "minioadmin")
        self.secret_key = os.getenv("STORAGE_SECRET_KEY", "minioadmin")

        has_endpoint = bool(os.getenv("STORAGE_ENDPOINT", "").strip())
        is_gcs_mode = self.backend == "gcs" or (is_cloud_env and not has_endpoint)
        if is_gcs_mode:
            self.bucket_name = (
                bucket_name_override
                or os.getenv("STORAGE_BUCKET")
                or os.getenv("GCS_BUCKET_NAME")
                or DEFAULT_GCS_BUCKET
            )
            self.is_gcs = True
            gcs_storage = _load_gcs_storage()
            self.gcs_client = gcs_storage.Client()
            self.gcs_bucket = self.gcs_client.bucket(self.bucket_name)
            self.s3_client = None
        else:
            self.bucket_name = bucket_name_override or os.getenv("STORAGE_BUCKET") or DEFAULT_MINIO_BUCKET
            self.is_gcs = False
            self.gcs_client = None
            self.gcs_bucket = None
            boto3, botocore_config = _load_boto3()
            self.s3_client = boto3.client(
                's3',
                endpoint_url=self.endpoint_url,
                aws_access_key_id=self.access_key,
                aws_secret_access_key=self.secret_key,
                config=botocore_config(signature_version='s3v4', connect_timeout=float(os.getenv('STORAGE_CONNECT_TIMEOUT', '0.5')), read_timeout=float(os.getenv('STORAGE_READ_TIMEOUT', '1.0')), retries={'max_attempts': 1}),
                region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1")
            )
            self._ensure_bucket_exists()

    def _ensure_bucket_exists(self):
        """
        指定されたバケットが存在するか確認し、存在しない場合は自動で新規作成します。
        """
        try:
            self.s3_client.head_bucket(Bucket=self.bucket_name)
            logger.info(f"Bucket '{self.bucket_name}' already exists.")
        except Exception:  # noqa: BLE001
            try:
                # 公開読み取りポリシーを設定
                policy = {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Sid": "PublicRead",
                            "Effect": "Allow",
                            "Principal": "*",
                            "Action": ["s3:GetObject"],
                            "Resource": [f"arn:aws:s3:::{self.bucket_name}/*"]
                        }
                    ]
                }
                self.s3_client.put_bucket_policy(Bucket=self.bucket_name, Policy=json.dumps(policy))
                logger.info(f"Successfully created bucket '{self.bucket_name}' with public-read policy.")
            except Exception:
                logger.exception("Failed to create bucket '%s'", self.bucket_name)

    @staticmethod
    def _is_retryable_gcs_error(exc: Exception) -> bool:
        """一時的な GCS 403 (認証トークン更新競合) や 429/5xx エラーを判定する。"""
        status_code = getattr(exc, "code", None)
        if status_code in _GCS_RETRYABLE_STATUS_CODES:
            return True
        response = getattr(exc, "response", None)
        resp_status = getattr(response, "status_code", None)
        if resp_status in _GCS_RETRYABLE_STATUS_CODES:
            return True
        err_str = str(exc)
        return any(
            token in err_str
            for token in ("status code', 403", " 403 ", "429", "500", "502", "503", "504")
        )

    def _refresh_gcs_credentials(self) -> None:
        """GCS 403 発生時に認証トークンの再取得を試行する。"""
        creds = getattr(self.gcs_client, "_credentials", None)
        if creds is None or not hasattr(creds, "refresh"):
            return
        try:
            from google.auth.transport.requests import Request as GoogleAuthRequest

            creds.refresh(GoogleAuthRequest())
            logger.info("Refreshed GCS credentials after transient 403 error.")
        except Exception as refresh_err:  # noqa: BLE001
            logger.warning("Failed to refresh GCS credentials: %s", refresh_err)

    def _execute_gcs_with_retry(self, operation, description: str, max_attempts: int = 3):
        """GCS 操作を一時的な 403/429/5xx に対して指数バックオフ付きでリトライ実行する。"""
        last_exc = None
        for attempt in range(1, max_attempts + 1):
            try:
                return operation()
            except Exception as exc:
                last_exc = exc
                if attempt >= max_attempts or not self._is_retryable_gcs_error(exc):
                    raise
                backoff = 0.5 * (2 ** (attempt - 1))
                logger.warning(
                    "Transient GCS error during %s (attempt %s/%s): %s. Retrying in %.1fs...",
                    description,
                    attempt,
                    max_attempts,
                    exc,
                    backoff,
                )
                if "403" in str(exc) or getattr(exc, "code", None) == 403:
                    self._refresh_gcs_credentials()
                time.sleep(backoff)
        raise last_exc

    def upload_image_bytes(self, image_bytes: bytes, filename: str, content_type: str = "image/jpeg") -> str:
        """
        画像のバイナリデータをオブジェクトストレージにアップロードし、アクセス可能なURLを返します。
        
        :param image_bytes: 画像のバイナリ
        :param filename: 保存するファイル名 (一意なキー)
        :param content_type: MimeType
        :return: 保存先URL
        """
        if self.is_gcs:
            try:
                blob = self.gcs_bucket.blob(filename)
                self._execute_gcs_with_retry(
                    lambda: blob.upload_from_string(image_bytes, content_type=content_type),
                    f"upload_image_bytes({filename})",
                )
                public_url = f"https://storage.googleapis.com/{self.bucket_name}/{filename}"
                logger.info("Successfully uploaded image to GCS: %s", public_url)
                return public_url
            except Exception:
                logger.exception("Failed to upload image '%s' to GCS", filename)
                raise
        try:
            self.s3_client.put_object(
                Bucket=self.bucket_name,
                Key=filename,
                Body=image_bytes,
                ContentType=content_type
            )
            # ローカル開発環境(MinIO)の場合は、コンテナ外(localhost)から参照できるよう、
            # エンドポイントのホストをlocalhostに置換してURLを返します。
            # 本番GCS移行時はこの置換ロジックは不要（または環境変数で調整）
            url_host = self.endpoint_url
            if MINIO_DEFAULT_HOST in url_host:
                url_host = url_host.replace(MINIO_DEFAULT_HOST, MINIO_LOCAL_HOST)
                
            public_url = f"{url_host}/{self.bucket_name}/{filename}"
            logger.info("Successfully uploaded image to storage: %s", public_url)
            return public_url
        except Exception:
            logger.exception("Failed to upload image '%s' to storage", filename)
            raise

    def upload_bytes(self, data: bytes, key: str, content_type: str = "application/json") -> str:
        """
        任意のバイト列をストレージにアップロードし、参照パスまたはURLを返します。
        """
        if self.is_gcs:
            try:
                blob = self.gcs_bucket.blob(key)
                self._execute_gcs_with_retry(
                    lambda: blob.upload_from_string(data, content_type=content_type),
                    f"upload_bytes({key})",
                )
                gcs_path = f"gs://{self.bucket_name}/{key}"
                logger.info("Successfully uploaded bytes to GCS: %s", gcs_path)
                return gcs_path
            except Exception:
                logger.exception("Failed to upload bytes '%s' to GCS", key)
                raise
        try:
            self.s3_client.put_object(
                Bucket=self.bucket_name,
                Key=key,
                Body=data,
                ContentType=content_type
            )
            gcs_path = f"gs://{self.bucket_name}/{key}"
            logger.info("Successfully uploaded bytes to storage: %s", gcs_path)
            return gcs_path
        except Exception:
            logger.exception("Failed to upload bytes '%s' to storage", key)
            raise

    def upload_file(self, local_path: str, key: str, content_type: str = "application/octet-stream") -> str:
        """
        ローカルファイルをストレージにアップロードし、参照パスまたはURLを返します。
        """
        if self.is_gcs:
            try:
                blob = self.gcs_bucket.blob(key)
                self._execute_gcs_with_retry(
                    lambda: blob.upload_from_filename(local_path, content_type=content_type),
                    f"upload_file({key})",
                )
                gcs_path = f"gs://{self.bucket_name}/{key}"
                logger.info("Successfully uploaded file '%s' to GCS: %s", local_path, gcs_path)
                return gcs_path
            except Exception:
                logger.exception("Failed to upload file '%s' to GCS key '%s'", local_path, key)
                raise
        try:
            self.s3_client.upload_file(
                local_path,
                self.bucket_name,
                key,
                ExtraArgs={"ContentType": content_type}
            )
            gcs_path = f"gs://{self.bucket_name}/{key}"
            logger.info("Successfully uploaded file '%s' to storage: %s", local_path, gcs_path)
            return gcs_path
        except Exception:
            logger.exception("Failed to upload file '%s' to storage key '%s'", local_path, key)
            raise

    def download_file(self, key: str, local_path: str, ignore_not_found: bool = False) -> None:
        """
        ストレージ上のオブジェクトをローカルファイルにダウンロードします。
        """
        os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
        if self.is_gcs:
            try:
                blob = self.gcs_bucket.blob(key)
                if ignore_not_found and not blob.exists():
                    logger.debug("Optional GCS file '%s' does not exist; skipping download.", key)
                    return
                blob.download_to_filename(local_path)
                logger.info("Successfully downloaded GCS '%s' to '%s'", key, local_path)
                return
            except Exception:
                logger.exception("Failed to download GCS file '%s' to '%s'", key, local_path)
                raise
        try:
            self.s3_client.download_file(self.bucket_name, key, local_path)
            logger.info("Successfully downloaded storage '%s' to '%s'", key, local_path)
        except Exception as exc:
            if ignore_not_found and ("404" in str(exc) or "NoSuchKey" in str(exc)):
                logger.debug("Optional storage file '%s' does not exist; skipping download.", key)
                return
            logger.exception("Failed to download storage file '%s' to '%s'", key, local_path)
            raise

    def _download_gcs_bytes(self, key: str, ignore_not_found: bool) -> bytes | None:
        try:
            blob = self.gcs_bucket.blob(key)
            if ignore_not_found and not blob.exists():
                return None
            return self._execute_gcs_with_retry(blob.download_as_bytes, f"download_bytes({key})")
        except Exception:
            if ignore_not_found:
                logger.warning("Failed to download GCS bytes for '%s'", key)
                return None
            raise

    def _download_s3_bytes(self, key: str, ignore_not_found: bool) -> bytes | None:
        try:
            return self.s3_client.get_object(Bucket=self.bucket_name, Key=key)["Body"].read()
        except Exception as exc:
            if ignore_not_found:
                logger.warning("Failed to download storage bytes for '%s': %s", key, exc)
                return None
            raise

    def download_bytes(self, key: str, ignore_not_found: bool = True) -> bytes | None:
        """ストレージ上のオブジェクトをバイト列として直接取得する (Issue #2799)。"""
        if not key:
            return None
        if self.is_gcs:
            return self._download_gcs_bytes(key, ignore_not_found)
        return self._download_s3_bytes(key, ignore_not_found)

    def list_files(self, prefix: str, raise_on_error: bool = False) -> list:
        """
        指定したプレフィックスに一致するオブジェクトキー一覧を取得します。
        """
        if self.is_gcs:
            try:
                blobs = self.gcs_client.list_blobs(self.gcs_bucket, prefix=prefix)
                return [b.name for b in blobs]
            except Exception:
                logger.exception("Failed to list GCS files with prefix '%s'", prefix)
                if raise_on_error:
                    raise
                return []
        keys = []
        continuation_token = None
        try:
            while True:
                kwargs = {
                    "Bucket": self.bucket_name,
                    "Prefix": prefix
                }
                if continuation_token:
                    kwargs["ContinuationToken"] = continuation_token
                response = self.s3_client.list_objects_v2(**kwargs)
                contents = response.get("Contents", [])
                keys.extend([obj["Key"] for obj in contents if "Key" in obj])
                if response.get("IsTruncated"):
                    continuation_token = response.get("NextContinuationToken")
                else:
                    break
            return keys
        except Exception:
            logger.exception("Failed to list files with prefix '%s'", prefix)
            if raise_on_error:
                raise
            return []

    def read_bytes(self, key: str) -> bytes:
        """
        指定したキーのバイナリコンテンツを取得します。
        """
        if self.is_gcs:
            try:
                return self.gcs_bucket.blob(key).download_as_bytes()
            except Exception:
                logger.exception("Failed to read GCS file '%s'", key)
                raise
        try:
            response = self.s3_client.get_object(
                Bucket=self.bucket_name,
                Key=key
            )
            return response["Body"].read()
        except Exception:
            logger.exception("Failed to read file '%s'", key)
            raise

    def read_text(self, key: str) -> str:
        """
        指定したキーのテキストコンテンツを取得します。
        """
        if self.is_gcs:
            try:
                blob = self.gcs_bucket.blob(key)
                return blob.download_as_text(encoding="utf-8")
            except Exception:
                logger.exception("Failed to read GCS text file '%s'", key)
                raise
        try:
            response = self.s3_client.get_object(
                Bucket=self.bucket_name,
                Key=key
            )
            body = response["Body"].read()
            return body.decode("utf-8")
        except Exception:
            logger.exception("Failed to read text file '%s'", key)
            raise

_storage_manager = None
_image_storage_manager = None


def get_storage_manager() -> ObjectStorageManager:
    """MLモデル・RAG・監視・バックアップ等のアーティファクト用ストレージマネージャを返す。"""
    global _storage_manager
    if _storage_manager is None:
        _storage_manager = ObjectStorageManager()
    return _storage_manager


def get_image_storage_manager() -> ObjectStorageManager:
    """物件画像専用バケット (IMAGE_STORAGE_BUCKET) 向けのストレージマネージャを返す (Issue #2804)。"""
    global _image_storage_manager
    if _image_storage_manager is None:
        raw_backend = (os.getenv("STORAGE_BACKEND") or "").lower()
        is_cloud_env = os.getenv("IS_CLOUD", "").strip().lower() in ("true", "1")
        has_endpoint = bool(os.getenv("STORAGE_ENDPOINT", "").strip())
        is_gcs_mode = (
            raw_backend == "gcs"
            or (not raw_backend and os.getenv("DB_PORT") == "6033")
            or (is_cloud_env and not has_endpoint)
        )
        override = (
            os.getenv("IMAGE_STORAGE_BUCKET")
            or (DEFAULT_GCS_IMAGE_BUCKET if is_gcs_mode else DEFAULT_MINIO_BUCKET)
        )
        _image_storage_manager = ObjectStorageManager(bucket_name_override=override)
    return _image_storage_manager
