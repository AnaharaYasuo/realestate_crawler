import atexit
import os
import secrets
import sys
import tempfile
import django
from django.conf import settings
from django.core.management import call_command

# Ensure current directory is in path for fetch_snapshot
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Ensure src/crawler is in path for package module
crawler_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if crawler_path not in sys.path:
    sys.path.insert(0, crawler_path)

import package.utils.logging_config  # noqa: F401  # Register TRACE log level globally for all tests

# 普遍原則 (AGENTS.md): 固定モックファイルは使用せず、動的ライブ検証を実施


def pytest_configure():
    os.environ.pop('DJANGO_SETTINGS_MODULE', None)
    if not settings.configured or not getattr(settings, 'DATABASES', None) or not settings.DATABASES.get('default', {}).get('ENGINE'):
        settings._wrapped = django.conf.empty
        # Per-process file so parallel Start-Job / xdist workers do not lock one another.
        # Avoid :memory: — asyncio.to_thread ORM saves need a shared schema per process.
        db_path = os.path.join(
            tempfile.gettempdir(), f"crawl_guarantee_pytest_{os.getpid()}.sqlite3"
        )

        def cleanup_test_database():
            for suffix in ("", "-wal", "-shm", "-journal"):
                try:
                    os.remove(db_path + suffix)
                except (FileNotFoundError, PermissionError, OSError):
                    pass

        cleanup_test_database()
        atexit.register(cleanup_test_database)
        settings.configure(
            SECRET_KEY=os.getenv('SECRET_KEY', secrets.token_hex(32)),
            INSTALLED_APPS=[
                'package',
            ],
            DATABASES={
                'default': {
                    'ENGINE': 'django.db.backends.sqlite3',
                    'NAME': db_path,
                    'OPTIONS': {
                        'timeout': 30,
                    },
                }
            },
            MIGRATION_MODULES={
                'package': None,
            }
        )
    django.setup()
    # メモリ/ファイルDBにテーブルを自動作成
    call_command('migrate', interactive=False, verbosity=0, run_syncdb=True)


import pytest


@pytest.fixture(autouse=True)
def guard_slack_test_isolation(monkeypatch):
    """
    テスト実行時、実 Slack API への誤送信・流出を物理遮断するセーフティネット。
    トークンをダミーに置換し、BLOCK_OUTBOUND_SLACK フラグをセットする。
    """
    monkeypatch.setenv("BLOCK_OUTBOUND_SLACK", "true")
    if not os.getenv("SLACK_BOT_TOKEN") or not os.getenv("SLACK_BOT_TOKEN").startswith("mock-"):
        monkeypatch.setenv("SLACK_BOT_TOKEN", "mock-test-bot-token-blocked")
    if not os.getenv("SLACK_APP_TOKEN") or not os.getenv("SLACK_APP_TOKEN").startswith("mock-"):
        monkeypatch.setenv("SLACK_APP_TOKEN", "mock-test-app-token-blocked")


@pytest.fixture(autouse=True)
def isolate_viewer_summary_snapshot():
    """テスト間でシングルトン ViewerSummarySnapshot(id=1) が残留しないよう各テスト前後で初期化する。"""
    from django.db import DatabaseError
    from package.models.viewer import ViewerSummarySnapshot

    try:
        ViewerSummarySnapshot.objects.all().delete()
    except DatabaseError:
        pass
    yield
    try:
        ViewerSummarySnapshot.objects.all().delete()
    except DatabaseError:
        pass


def pytest_sessionfinish(session, exitstatus):
    """Ensure any background ThreadPoolExecutor threads do not block interpreter exit."""
    try:
        import concurrent.futures.thread as _cft
        _cft._threads_queues.clear()
    except Exception:
        pass

