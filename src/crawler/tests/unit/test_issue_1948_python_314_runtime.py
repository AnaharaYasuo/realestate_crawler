from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def test_dockerfile_uses_python_314_slim_trixie():
    dockerfile = (_repo_root() / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.14-slim-trixie" in dockerfile


def test_requirements_allows_django_6_on_python_314_for_mysql_84():
    reqs = (_repo_root() / "src" / "crawler" / "requirements.txt").read_text(encoding="utf-8")
    django6_lines = [ln for ln in reqs.splitlines() if ln.strip().startswith("django==6.")]
    assert django6_lines
    assert any(
        'python_version >= "3.12"' in ln or 'python_version >= "3.14"' in ln
        for ln in django6_lines
    )


def test_dockerfile_excludes_unused_os_packages():
    dockerfile = (_repo_root() / "Dockerfile").read_text(encoding="utf-8")
    apt_lines = [
        line.strip().rstrip("\\").strip()
        for line in dockerfile.splitlines()
        if not line.strip().startswith("#")
    ]
    for pkg in ("cron", "curl", "git"):
        assert pkg not in apt_lines, f"Dockerfile に不要な OS パッケージ {pkg} が含まれています"


def test_dockerfile_removes_cached_poetry_manifests_after_install():
    """キャッシュ用に /app へコピーした pyproject.toml / poetry.lock を poetry install 後に削除すること (Issue #2496)"""
    dockerfile = (_repo_root() / "Dockerfile").read_text(encoding="utf-8")
    install_idx = dockerfile.find("poetry install")
    assert install_idx != -1, "Dockerfile に poetry install が見つかりません"
    after_install = dockerfile[install_idx:]
    assert "rm -f /app/pyproject.toml /app/poetry.lock" in after_install, (
        "Dockerfile で poetry install 後に /app/pyproject.toml と /app/poetry.lock を削除する必要があります"
    )

