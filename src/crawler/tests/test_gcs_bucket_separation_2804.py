"""
GCS バケット責務分離テスト (Issue #2804):
- アーティファクト用 (realestate-artifacts-sumifu-prod) と物件画像専用 (realestate-property-images-sumifu-prod)
  がデフォルトで分離されること
- STORAGE_BUCKET / IMAGE_STORAGE_BUCKET 環境変数でそれぞれ独立に上書きできること
"""

from types import SimpleNamespace

from package.utils import storage as storage_mod


def _mock_gcs(monkeypatch):
    created_buckets = []

    class _DummyClient:
        def bucket(self, name):
            created_buckets.append(name)
            return SimpleNamespace(name=name)

    monkeypatch.setattr(
        storage_mod,
        "_load_gcs_storage",
        lambda: SimpleNamespace(Client=lambda: _DummyClient()),
    )
    monkeypatch.setattr(storage_mod, "_storage_manager", None)
    monkeypatch.setattr(storage_mod, "_image_storage_manager", None)
    return created_buckets


def test_default_artifacts_and_image_buckets_are_separated(monkeypatch):
    _mock_gcs(monkeypatch)
    monkeypatch.setenv("STORAGE_BACKEND", "gcs")
    monkeypatch.delenv("STORAGE_BUCKET", raising=False)
    monkeypatch.delenv("GCS_BUCKET_NAME", raising=False)
    monkeypatch.delenv("IMAGE_STORAGE_BUCKET", raising=False)

    artifacts_mgr = storage_mod.get_storage_manager()
    images_mgr = storage_mod.get_image_storage_manager()

    assert artifacts_mgr.bucket_name == "realestate-artifacts-sumifu-prod"
    assert images_mgr.bucket_name == "realestate-property-images-sumifu-prod"
    assert artifacts_mgr.bucket_name != images_mgr.bucket_name


def test_env_overrides_for_artifacts_and_image_buckets(monkeypatch):
    _mock_gcs(monkeypatch)
    monkeypatch.setenv("STORAGE_BACKEND", "gcs")
    monkeypatch.setenv("STORAGE_BUCKET", "custom-artifacts-bucket")
    monkeypatch.setenv("IMAGE_STORAGE_BUCKET", "custom-images-bucket")

    artifacts_mgr = storage_mod.get_storage_manager()
    images_mgr = storage_mod.get_image_storage_manager()

    assert artifacts_mgr.bucket_name == "custom-artifacts-bucket"
    assert images_mgr.bucket_name == "custom-images-bucket"
