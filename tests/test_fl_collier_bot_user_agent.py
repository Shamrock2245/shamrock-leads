"""Collier-only bot User-Agent. Every other scraper keeps HONEST_USER_AGENT.

Synthetic. No network.
"""
from __future__ import annotations

from pathlib import Path

from scrapers.counties.brevard import HEADERS as BREVARD_HEADERS
from scrapers.counties.collier import COLLIER_USER_AGENT
from scrapers.plain_http import HONEST_USER_AGENT, make_session

ROOT = Path(__file__).resolve().parents[1]
BOT = (
    "Mozilla/5.0 (compatible; ShamrockLeadsBot/1.0; "
    "+https://www.shamrockbailbonds.biz; public arrest records)"
)


def test_collier_user_agent_is_the_approved_bot_token():
    assert COLLIER_USER_AGENT == BOT
    assert COLLIER_USER_AGENT.startswith("Mozilla/5.0")
    assert "ShamrockLeadsBot/1.0" in COLLIER_USER_AGENT
    assert "+https://www.shamrockbailbonds.biz" in COLLIER_USER_AGENT
    for fingerprint in ("Chrome", "AppleWebKit", "Safari", "Windows NT", "Headless"):
        assert fingerprint not in COLLIER_USER_AGENT


def test_plain_http_default_stays_honest():
    assert HONEST_USER_AGENT == (
        "ShamrockLeads/1.0 (+https://www.shamrockbailbonds.biz; public arrest records)"
    )
    assert not HONEST_USER_AGENT.startswith("Mozilla/")
    assert make_session().headers["User-Agent"] == HONEST_USER_AGENT
    assert make_session().verify is True
    assert make_session({"Accept": "text/html"}).headers["User-Agent"] == HONEST_USER_AGENT
    overridden = make_session({"User-Agent": COLLIER_USER_AGENT})
    assert overridden.headers["User-Agent"] == COLLIER_USER_AGENT
    assert overridden.verify is True


def test_other_scrapers_do_not_use_the_collier_bot_token():
    assert BREVARD_HEADERS["User-Agent"] == HONEST_USER_AGENT
    needle = "Mozilla/5.0 (compatible; ShamrockLeadsBot/1.0;"
    hits = []
    for path in (ROOT / "scrapers").rglob("*.py"):
        if path.name == "collier.py":
            continue
        if needle in path.read_text() or BOT in path.read_text():
            hits.append(str(path.relative_to(ROOT)))
    assert hits == []
