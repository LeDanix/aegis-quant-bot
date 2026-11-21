"""Regression tests ensuring version consistency across package, config, API, web UI, and changelog."""

import os
import re
import tempfile
import tomllib

from aegis_quant import __version__
from aegis_quant.live.bot_controller import LiveBotController

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_pyproject_and_package_version_match():
    """Verify pyproject.toml version matches aegis_quant.__version__."""
    with open(os.path.join(BASE_DIR, "pyproject.toml"), "rb") as f:
        pyproject = tomllib.load(f)
    assert pyproject["project"]["version"] == __version__


def test_web_ui_version_badge_and_assets_match():
    """Verify web_app/index.html version badge and static cache-busters match __version__."""
    with open(os.path.join(BASE_DIR, "web_app", "index.html"), encoding="utf-8") as f:
        html = f.read()

    badge_match = re.search(r'id="app-version-badge"[^>]*>v([^<]+)</span>', html)
    assert badge_match is not None, "Missing #app-version-badge in web_app/index.html"
    assert badge_match.group(1) == __version__

    assert f'/static/app.js?v={__version__}"' in html
    assert f'/static/tailwind.css?v={__version__}"' in html
    assert f'/static/mobile.css?v={__version__}"' in html


def test_changelog_contains_current_version():
    """Verify CHANGELOG.md documents the current package version."""
    with open(os.path.join(BASE_DIR, "CHANGELOG.md"), encoding="utf-8") as f:
        changelog = f.read()
    assert f"## [{__version__}]" in changelog


def test_live_status_exposes_app_version():
    """Verify LiveBotController.get_full_status exposes app_version matching __version__."""
    with tempfile.TemporaryDirectory(prefix="aegis_ver_test_") as tmpdir:
        ctrl = LiveBotController(tmpdir, {}, start_scheduler=False, enable_network_init=False)
        status = ctrl.get_full_status(force_pulse=False)
        assert status["app_version"] == __version__
