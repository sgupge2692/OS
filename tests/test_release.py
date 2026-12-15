import re
import subprocess
import sys
import tomllib
from pathlib import Path

from core.version import __version__

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_version_is_synchronized():
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    match = re.search(r"^ARG RYOTAOS_VERSION=(.+)$", dockerfile, re.MULTILINE)

    assert project["project"]["version"] == __version__
    assert match is not None
    assert match.group(1) == __version__
    assert 'org.opencontainers.image.version="${RYOTAOS_VERSION}"' in dockerfile


def test_version_command():
    completed = subprocess.run(
        [sys.executable, "-m", "ryotaos", "--version"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0
    assert completed.stdout.strip() == f"ryotaos {__version__}"
    assert completed.stderr == ""


def test_release_workflow_is_tag_only():
    workflow = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    assert 'tags: ["v*"]' in workflow
    assert "workflow_dispatch" not in workflow
    assert "packages: write" in workflow
    assert "persist-credentials: false" in workflow
    assert "docker push" in workflow
