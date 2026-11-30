import importlib.util
from pathlib import Path


def _load_static_audit():
    repo_root = Path(__file__).resolve().parents[3]
    script_path = repo_root / ".agents" / "scripts" / "static_audit_gate.py"
    spec = importlib.util.spec_from_file_location("static_audit_gate", script_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_detects_swallowed_exception():
    sa = _load_static_audit()
    code = "def f():\n    try:\n        x = 1\n    except Exception:\n        pass\n"
    findings = sa.audit_python_source(code, "sample.py")
    assert any("swallowed_exception" in f for f in findings)


def test_allows_clean_code():
    sa = _load_static_audit()
    code = "def add(a: int, b: int) -> int:\n    return a + b\n"
    assert sa.audit_python_source(code, "clean.py") == []


def test_detects_high_cognitive_complexity():
    sa = _load_static_audit()
    code = (
        "def complex_fn(a, b, c, d, e):\n"
        "    if a:\n"
        "        for x in b:\n"
        "            if x:\n"
        "                while c:\n"
        "                    if d and e:\n"
        "                        try:\n"
        "                            return 1\n"
        "                        except ValueError:\n"
        "                            if a:\n"
        "                                return 2\n"
        "    return 0\n"
    )
    findings = sa.audit_cognitive_complexity(code, "complex.py", max_complexity=15)
    assert any("cognitive_complexity=" in f and "complex_fn" in f for f in findings)
