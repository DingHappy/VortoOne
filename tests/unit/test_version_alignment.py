"""The Python package and the stable Desktop release share one version number.

Standalone servers report the package version (`/api/app/auth` and backups) and
server release files are named after it; the stable Desktop shell takes its version
from `tauri.stable.conf.json`. Bump both in the release preparation commit.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_pyproject_version_matches_the_stable_desktop_release():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    package = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE).group(1)
    stable = json.loads((ROOT / "frontend/apps/desktop-dev/src-tauri/tauri.stable.conf.json")
                        .read_text(encoding="utf-8"))["version"]
    assert package == stable, f"pyproject.toml 是 {package}，正式版 Desktop 是 {stable}：发版准备时两处一起改"
