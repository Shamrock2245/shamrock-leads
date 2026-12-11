"""Collier (FL): plain verified HTTPS, Collier-only bot UA, custody from the published span.

* No curl_cffi impersonation, proxy, or browser fingerprint. Requests go through scrapers.plain_http.
* User-Agent is COLLIER_USER_AGENT (self-identifying ShamrockLeadsBot, starts with Mozilla/5.0).
  Other scrapers keep HONEST_USER_AGENT.
* A bad certificate or 401/403/429 is raised (never retried / worked around).
* The UpdatePanel "pageRedirect -> errorpage.aspx" answer is a block, not an empty roster.
* Status is the published lblInCustody text with status_source, else "" (unknown).
* MongoWriter never $sets a blank status over a stored one.
Synthetic data only; no network.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import requests

from core.models import ArrestRecord
from scrapers.counties.collier import COLLIER_USER_AGENT, CollierCountyScraper
from scrapers.plain_http import SourceTLSInvalid
from scrapers.scraper_resilience import EgressBlocked
from tests.test_staff_edits_survive_rescrape import FakeArrests, _writer

ROOT = Path(__file__).resolve().parents[1]
GET_HTML = ('<form><input id="__VIEWSTATE" value="vs"/>'
            '<input id="__VIEWSTATEGENERATOR" value="gen"/></form>')
ERROR_DELTA = "1|#||4|32|pageRedirect||%2farrestsearch%2ferrorpage.aspx|"


def _resp(status=200, body="", ctype="text/html"):
    r = requests.Response()
    r.status_code = status
    r._content = body.encode()
    r.headers["content-type"] = ctype
    return r


@pytest.fixture()
def fake_http(monkeypatch):
    monkeypatch.setattr("scrapers.counties.collier.time.sleep", lambda *_a: None)

    def _install(handler):
        calls = []

        def _fake(sess, method, url, **kw):
            calls.append((method, kw, dict(sess.headers)))
            return handler(method, url, kw)

        monkeypatch.setattr(requests.Session, "request", _fake)
        return calls

    return _install


def test_module_has_no_impersonation_or_hardcoded_custody():
    src = (ROOT / "scrapers" / "counties" / "collier.py").read_text()
    for banned in (r"curl_cffi", r"impersonate\s*=", r"verify\s*=\s*False",
                   r"AppleWebKit", r"Chrome/", r"proxies\s*=", r"patchright",
                   r"playwright", r"undetected",
                   r'status\s*=\s*"In Custody"', r'Status\s*=\s*"In Custody"'):
        assert not re.search(banned, src), banned
    assert "from scrapers.plain_http import" in src
    assert COLLIER_USER_AGENT in src
    assert COLLIER_USER_AGENT.startswith("Mozilla/5.0")
    assert "ShamrockLeadsBot/1.0" in COLLIER_USER_AGENT
    assert "Chrome" not in COLLIER_USER_AGENT and "AppleWebKit" not in COLLIER_USER_AGENT


def test_requests_are_verified_and_use_the_collier_bot_ua(fake_http):
    calls = fake_http(lambda m, u, kw: _resp(200, GET_HTML) if m == "GET" else _resp(200, "<table></table>"))
    assert CollierCountyScraper().scrape() == []
    assert calls and all(kw["verify"] is True and "impersonate" not in kw and "proxies" not in kw
                         for _m, kw, _h in calls)
    assert all(h["User-Agent"] == COLLIER_USER_AGENT for _m, _kw, h in calls)


def test_error_redirect_is_a_block_not_empty(fake_http):
    fake_http(lambda m, u, kw: _resp(200, GET_HTML) if m == "GET" else _resp(200, ERROR_DELTA, "text/plain"))
    with pytest.raises(EgressBlocked, match=r"^egress_block: Collier"):
        CollierCountyScraper().scrape()


def test_bad_certificate_raises_once(fake_http):
    n = []

    def handler(*_a):
        n.append(1)
        raise requests.exceptions.SSLError("certificate verify failed")

    fake_http(handler)
    with pytest.raises(SourceTLSInvalid):
        CollierCountyScraper().scrape()
    assert len(n) == 1  # not retried


def test_403_raises_once(fake_http):
    n = []

    def handler(*_a):
        n.append(1)
        return _resp(403, "denied")

    fake_http(handler)
    with pytest.raises(EgressBlocked):
        CollierCountyScraper().scrape()
    assert len(n) == 1


def test_parsed_record_status_is_unknown():
    html = (
        "<table><tr><td>Name</td><td>Date of Birth</td><td>Residence</td>"
        "<td>SYNTH, ONE</td><td>01/01/1990</td><td>NAPLES, FL 34102</td></tr></table>"
        "<table><tr><td>Booking Number</td><td>202600000123</td>"
        "<td>Booking Date</td><td>10/14/2026</td></tr></table>"
    )
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    records = CollierCountyScraper()._parse_arrest_tables(soup.find_all("table"), soup)
    assert len(records) == 1
    assert records[0].Booking_Number == "202600000123"
    assert records[0].Status == ""


def test_writer_never_blanks_a_stored_status():
    stored = {"booking_number": "C1", "county": "Collier", "state": "FL", "status": "Released"}
    arrests = FakeArrests([stored])
    rec = ArrestRecord(Booking_Number="C1", County="Collier", State="FL", Full_Name="SYN, ONE", Status="")
    _writer(arrests).write_records([rec], "Collier")
    assert arrests.one("C1")["status"] == "Released"
    assert all("status" not in s for s in arrests.sets)


def test_writer_new_record_with_unknown_status_has_no_invented_status():
    arrests = FakeArrests([])
    rec = ArrestRecord(Booking_Number="C2", County="Collier", State="FL", Full_Name="SYN, TWO", Status="")
    _writer(arrests).write_records([rec], "Collier")
    assert arrests.one("C2").get("status", "") == ""


def test_writer_published_status_still_updates():
    arrests = FakeArrests([{"booking_number": "C3", "county": "Lee", "state": "FL", "status": "In Custody"}])
    rec = ArrestRecord(Booking_Number="C3", County="Lee", State="FL", Full_Name="SYN, THREE", Status="Released")
    _writer(arrests).write_records([rec], "Lee")
    assert arrests.one("C3")["status"] == "Released"


def test_single_booking_block_raises(fake_http):
    calls = fake_http(lambda m, u, kw: _resp(200, GET_HTML) if m == "GET" else _resp(200, ERROR_DELTA, "text/plain"))
    with pytest.raises(EgressBlocked):
        CollierCountyScraper()._fetch_single_booking("202600000123", "https://www2.colliersheriff.org/arrestsearch/Report.aspx")
    assert calls and all(h["User-Agent"] == COLLIER_USER_AGENT and kw["verify"] is True
                         for _m, kw, h in calls)


def test_watcher_never_falls_back_to_generic_fetch_after_a_block(monkeypatch):
    from core.first_appearance_watcher import FirstAppearanceWatcher

    class _Blocked:
        def _fetch_single_booking(self, *_a):
            raise EgressBlocked("egress_block: Collier synthetic")

    w = FirstAppearanceWatcher.__new__(FirstAppearanceWatcher)
    w._scrapers = {"Collier": _Blocked()}
    monkeypatch.setattr(w, "_source_blocked", lambda *a, **k: False, raising=False)
    generic = []
    monkeypatch.setattr(w, "_generic_refetch", lambda *a, **k: generic.append(1), raising=False)
    doc = {"county": "Collier", "booking_number": "B1",
           "detail_url": "https://www2.colliersheriff.org/arrestsearch/Report.aspx"}
    assert w._refetch_record(doc) is None
    assert generic == []
