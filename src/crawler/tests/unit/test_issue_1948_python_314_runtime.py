from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def test_dockerfile_uses_python_314_slim_bookworm():
    dockerfile = (_repo_root() / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.14-slim-bookworm" in dockerfile


def test_requirements_pins_django_52_lts_for_mysql_80_compatibility():
    reqs = (_repo_root() / "src" / "crawler" / "requirements.txt").read_text(encoding="utf-8")
    assert 'django==5.2.19 ; python_full_version >= "3.11.5" and python_version < "4.0"' in reqs
    assert "django==6." not in reqs
