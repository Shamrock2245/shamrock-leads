"""Regression tests for Super CRM dashboard polish, real heatmap metrics, and UI safety."""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DASH = ROOT / "dashboard"


def test_dashboard_js_files_parse():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    for name in (
        "sl-analytics-apex.js",
        "sl-analytics.js",
        "sl-intake.js",
        "sl-active-bonds.js",
        "sl-health.js",
    ):
        res = subprocess.run([node, "--check", str(DASH / name)], capture_output=True, text=True)
        assert res.returncode == 0, f"{name}: {res.stderr}"


def test_apex_analytics_uses_real_heatmap_and_no_random_data():
    apex_js = (DASH / "sl-analytics-apex.js").read_text(encoding="utf-8")
    assert "Math.random" not in apex_js
    assert "county.slice(0, 10)" not in apex_js
    assert "to: 1000000" in apex_js
    assert "/api/analytics/heatmap?days=" in apex_js
    assert "/api/analytics/county-performance?days=" in apex_js
    assert "/api/analytics/revenue?days=" in apex_js
    assert "analyticsBtn.onclick" not in apex_js

    anl_js = (DASH / "sl-analytics.js").read_text(encoding="utf-8")
    assert "SLAnalyticsApex.load(_currentDays)" in anl_js
    assert "esc(s.surety)" in anl_js
    assert "esc(c.county)" in anl_js


def test_dashboard_index_html_polish_and_version_bumps():
    html = (DASH / "index.html").read_text(encoding="utf-8")

    # Notification badge stays hidden initially (no duplicate display:flex)
    notif_line = next(line for line in html.splitlines() if 'id="notifBadge"' in line)
    assert "display:none;" in notif_line
    assert "display:flex;" not in notif_line

    # Analytics range toggle marks 30d active (matching SLAnalytics default _currentDays = 30)
    assert 'class="anl-range-btn" onclick="SLAnalytics.setDays(7,this)"' in html
    assert 'class="anl-range-btn active" onclick="SLAnalytics.setDays(30,this)"' in html

    # Revenue KPI grids use responsive auto-fit instead of fixed 4-column grid
    anl_section = html[html.index('id="tabAnalytics"'):html.index('id="tabIntelligence"')]
    assert "repeat(4,1fr)" not in anl_section
    assert "repeat(auto-fit,minmax(190px,1fr))" in anl_section
    assert "Arrest Activity by County (Time of Day)" in anl_section

    # Bond Desk attribution filter & IME-guarded Enter handlers
    assert 'id="intakeAttrFilter"' in html
    assert "event.isComposing" in html

    # Script cache-busting versions bumped
    for script_tag in (
        "/sl-intake.js?v=11",
        "/sl-active-bonds.js?v=10",
        "/sl-health.js?v=7",
        "/sl-analytics.js?v=6",
        "/sl-analytics-apex.js?v=6",
    ):
        assert script_tag in html

    # Active bonds toast no longer claims SignNow
    active_bonds_js = (DASH / "sl-active-bonds.js").read_text(encoding="utf-8")
    assert "from SignNow" not in active_bonds_js
    assert re.search(r"Fetching signed packet", active_bonds_js)

    # Bond Desk attribution filter handler present
    intake_js = (DASH / "sl-intake.js").read_text(encoding="utf-8")
    assert "applyAttributionFilter" in intake_js
