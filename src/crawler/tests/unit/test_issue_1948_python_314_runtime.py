from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def test_dockerfile_uses_python_314_slim_trixie():
    dockerfile = (_repo_root() / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.14-slim-trixie" in dockerfile


def test_requirements_allows_django_6_on_python_314_for_mysql_84():
    reqs = (_repo_root() / "src" / "crawler" / "requirements.txt").read_text(encoding="utf-8")
    assert 'django==6.' in reqs
    assert 'python_version >= "3.14"' in reqs


def test_dockerfile_excludes_unused_os_packages():
    dockerfile = (_repo_root() / "Dockerfile").read_text(encoding="utf-8")
    apt_lines = [
        line.strip().rstrip("\\").strip()
        for line in dockerfile.splitlines()
        if not line.strip().startswith("#")
    ]
    for pkg in ("cron", "curl", "git"):
        assert pkg not in apt_lines, f"Dockerfile に不要な OS パッケージ {pkg} が含まれています"

