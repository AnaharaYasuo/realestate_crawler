"""Unit tests verifying adopted Dependabot updates (Issue #2313).

Ensures GitHub Actions workflows use the updated ``actions/checkout@v7`` and
``actions/setup-python`` (v7 / v7.1.0) pins from PR #1670, and that
``terraform/.terraform.lock.hcl`` pins ``hashicorp/google`` and
``hashicorp/google-beta`` to ``8.12.0`` from PR #558.
"""

from pathlib import Path
import re


REPO_ROOT = Path(__file__).resolve().parents[4]


def test_github_workflows_adopt_checkout_v7_and_setup_python_v7():
    workflows_dir = REPO_ROOT / ".github" / "workflows"
    workflow_files = sorted(workflows_dir.glob("*.yml"))
    assert workflow_files, "No workflow YAML files found"

    legacy_checkout = []
    legacy_setup_python = []
    for wf in workflow_files:
        for lineno, raw_line in enumerate(wf.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = raw_line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(r"uses:\s*actions/checkout@(?!v7(?:\s|$|#))", stripped):
                legacy_checkout.append(f"{wf.name}:{lineno}: {stripped}")
            if re.search(
                r"uses:\s*actions/setup-python@(?:v[1-6]\b|5fda3b95a4ea91299a34e894583c3862153e4b97)",
                stripped,
            ):
                legacy_setup_python.append(f"{wf.name}:{lineno}: {stripped}")

    assert not legacy_checkout, f"Legacy actions/checkout pins found: {legacy_checkout}"
    assert not legacy_setup_python, f"Legacy actions/setup-python pins found: {legacy_setup_python}"


def test_terraform_lock_adopts_google_providers_8_12_0():
    lock_path = REPO_ROOT / "terraform" / ".terraform.lock.hcl"
    content = lock_path.read_text(encoding="utf-8")

    for provider in ("registry.terraform.io/hashicorp/google", "registry.terraform.io/hashicorp/google-beta"):
        pattern = rf'provider\s+"{re.escape(provider)}"\s*\{{[^}}]*version\s*=\s*"([^"]+)"'
        match = re.search(pattern, content, flags=re.DOTALL)
        assert match is not None, f"Provider block not found: {provider}"
        assert match.group(1) == "8.12.0", f"Expected {provider} == 8.12.0, got {match.group(1)}"
