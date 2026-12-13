from pathlib import Path


def _load_requirements_map() -> dict[str, str]:
    req_path = Path(__file__).resolve().parents[2] / "requirements.txt"
    pins: dict[str, str] = {}
    for raw_line in req_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split(";", 1)[0].strip()
        if not line or line.startswith("#") or "==" not in line:
            continue
        name, version = line.split("==", 1)
        pins[name.strip().lower()] = version.strip()
    return pins


def test_requirements_txt_resolves_known_conflicts():
    pins = _load_requirements_map()
    assert pins["python-dateutil"] == "2.9.0.post0"
    assert pins["tenacity"] == "9.1.4"
    assert pins["pydantic-core"] == "2.50.4"
