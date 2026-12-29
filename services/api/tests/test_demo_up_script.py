from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import APP_VERSION, app

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_frontend_startup_line_supports_macos_bash_3_2() -> None:
    script = REPO_ROOT / "scripts" / "demo_up.sh"
    command = next(
        line.strip()
        for line in script.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith('say "启动前端')
    )
    completed = subprocess.run(
        [
            "bash",
            "-c",
            "WEB_PORT=5173; say() { printf '\\n== %s\\n' \"$1\"; }; " + command,
        ],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "5173" in completed.stdout


def test_demo_up_and_start_bat_launch_planner_and_media_workers() -> None:
    demo_up = (REPO_ROOT / "scripts" / "demo_up.sh").read_text(encoding="utf-8")
    start_bat = (REPO_ROOT / "scripts" / "release" / "start.bat").read_text(encoding="ascii")

    for content in (demo_up, start_bat):
        assert "-m app.modules.planner.worker" in content
        assert "-m app.modules.media.worker" in content


def test_start_bat_is_ascii_crlf_and_launchers_check_multipart() -> None:
    raw_bat = (REPO_ROOT / "scripts" / "release" / "start.bat").read_bytes()
    text_bat = raw_bat.decode("ascii")
    assert "\r\n" in text_bat
    assert "\n" not in text_bat.replace("\r\n", "")
    assert "multipart" in text_bat

    mac_launcher = (REPO_ROOT / "启动 CultureWalk.command").read_text(encoding="utf-8")
    assert "multipart" in mac_launcher


def test_release_requirements_matches_pyproject_dependencies() -> None:
    pyproject = tomllib.loads(
        (REPO_ROOT / "services" / "api" / "pyproject.toml").read_text(encoding="utf-8")
    )
    expected = list(pyproject["project"]["dependencies"])
    actual = [
        line.strip()
        for line in (REPO_ROOT / "scripts" / "release" / "requirements.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert actual == expected


def test_app_versions_stay_in_sync() -> None:
    pyproject = tomllib.loads(
        (REPO_ROOT / "services" / "api" / "pyproject.toml").read_text(encoding="utf-8")
    )
    version = str(pyproject["project"]["version"])
    web_pkg = json.loads((REPO_ROOT / "apps" / "web" / "package.json").read_text(encoding="utf-8"))
    contracts_pkg = json.loads(
        (REPO_ROOT / "packages" / "contracts" / "package.json").read_text(encoding="utf-8")
    )
    package_py = (REPO_ROOT / "scripts" / "package_windows.py").read_text(encoding="utf-8")
    match = re.search(r'add_argument\("--version",\s*default="([^"]+)"', package_py)

    assert match is not None
    assert version == APP_VERSION
    assert web_pkg["version"] == version
    assert contracts_pkg["version"] == version
    assert match.group(1) == version

    client = TestClient(app)
    assert client.get("/health").json()["version"] == version
    assert client.get("/api/v1/health").json()["version"] == version
