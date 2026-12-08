"""
ShamrockLeads OSINT Worker v2
==============================
Internal-only FastAPI service running Maigret, Sherlock, Blackbird,
SpiderFoot, Ignorant (phone registration), and Toutatis (Instagram enrichment).
The dashboard stores results in Mongo and handles auth/UI.

Endpoints:
  GET  /health
  GET  /status
  POST /v1/scan   (legacy — Maigret + Blackbird only)
  POST /v2/scan   (new — multi-engine)
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from contextlib import asynccontextmanager

from defaults import build_username_candidates, resolve_tool_flags
from runners import (
    bootstrap_ghunt_from_env,
    complete_ghunt_login,
    execute_scan,
    execute_scan_v2,
    probe_tools,
    run_ignorant,
    run_phone_intel,
    run_spiderfoot,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("osint_worker")

WORKER_KEY = os.getenv("OSINT_WORKER_KEY", "").strip()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    try:
        await bootstrap_ghunt_from_env()
    except Exception:
        log.warning("GHunt startup login skipped")
    yield


app = FastAPI(
    title="Shamrock OSINT Worker",
    version="2.6.0",
    docs_url=None,
    redoc_url=None,
    lifespan=_lifespan,
)


class GHuntLoginBody(BaseModel):
    companion_b64: Optional[str] = None
    oauth_token: Optional[str] = None
    master_token: Optional[str] = None


class ScanRequest(BaseModel):
    """Legacy v1 scan request (Maigret + Blackbird only)."""
    usernames: Optional[List[str]] = Field(default_factory=list)
    full_name: Optional[str] = None
    email: Optional[str] = None
    deep_scan: bool = False
    run_maigret: Optional[bool] = None
    run_blackbird: Optional[bool] = None
    second_opinion: bool = False
    cli_options: Optional[ScanCliOptions] = None


class ScanCliOptions(BaseModel):
    """Typed, safe CLI flag overrides (never accepts raw shell strings)."""
    maigret_site_timeout: Optional[int] = Field(None, ge=5, le=30)
    maigret_all_sites: bool = False
    tookie_webscrape: Optional[bool] = None
    tookie_threads: Optional[int] = Field(None, ge=4, le=30)
    sherlock_timeout: Optional[int] = Field(None, ge=5, le=30)
    sherlock_nsfw: bool = False
    blackbird_nsfw: bool = False
    holehe_all_modules: Optional[bool] = None
    spiderfoot_profile: Optional[str] = None
    ignorant_platforms: Optional[List[str]] = None
    phone_intel_options: Optional[Dict[str, Any]] = None


class PhoneBatchItem(BaseModel):
    phone: str
    label: Optional[str] = None
    subject_id: Optional[str] = None
    county: Optional[str] = None
    status: Optional[str] = None


class PhoneBatchRequest(BaseModel):
    """Unified passive phone recon request (single or batch up to 25 phones)."""
    items: List[PhoneBatchItem] = Field(..., min_length=1, max_length=25)
    run_phone_intel: bool = True
    run_ignorant: bool = True
    ignorant_platforms: Optional[List[str]] = None
    run_spiderfoot: bool = False
    spiderfoot_deep: bool = False
    phone_intel_options: Optional[Dict[str, Any]] = None


class ScanRequestV2(BaseModel):
    """v2 multi-engine scan request."""
    usernames: Optional[List[str]] = Field(default_factory=list)
    full_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    license_plate: Optional[str] = None
    image_url: Optional[str] = None
    image_b64: Optional[str] = None
    image_filename: Optional[str] = None
    deep_scan: bool = False
    top_sites: Optional[int] = Field(None, ge=20, le=1500)
    derive_usernames: bool = True
    engines: List[str] = Field(
        default_factory=lambda: ["maigret", "tookie", "sherlock"],
        description=(
            "Engines: maigret, tookie, sherlock, blackbird, spiderfoot, ignorant, holehe, hibf, toutatis, instaloader, exiftool, ghunt, h8mail"
        ),
    )
    second_opinion: bool = False
    cli_options: Optional[ScanCliOptions] = None


def _check_key(x_worker_key: Optional[str]) -> None:
    """Fail closed: require OSINT_WORKER_KEY except explicit OSINT_ALLOW_INSECURE=true (dev only)."""
    allow_insecure = os.getenv("OSINT_ALLOW_INSECURE", "").lower() in ("1", "true", "yes")
    if not WORKER_KEY:
        if allow_insecure:
            return
        raise HTTPException(
            status_code=503,
            detail="OSINT_WORKER_KEY not configured — set key or OSINT_ALLOW_INSECURE=true for local dev only",
        )
    if not x_worker_key or not secrets.compare_digest(x_worker_key, WORKER_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Worker-Key")


@app.get("/health")
async def health():
    return {"status": "ok", "service": "osint-worker", "version": "2.6.0"}


@app.post("/v1/ghunt/login")
async def ghunt_login(
    body: GHuntLoginBody,
    x_worker_key: Optional[str] = Header(None, alias="X-Worker-Key"),
):
    """Persist a GHunt session from Companion Method 2 / oauth / master token."""
    _check_key(x_worker_key)
    try:
        result = await complete_ghunt_login(
            companion_b64=body.companion_b64 or "",
            oauth_token=body.oauth_token or "",
            master_token=body.master_token or "",
        )
        return {"success": True, **result}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        log.warning("GHunt login failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="GHunt login failed") from exc


@app.get("/status")
async def status(x_worker_key: Optional[str] = Header(None, alias="X-Worker-Key")):
    _check_key(x_worker_key)
    return probe_tools()


@app.post("/v1/scan")
async def scan_v1(
    body: ScanRequest,
    x_worker_key: Optional[str] = Header(None, alias="X-Worker-Key"),
):
    """Legacy synchronous scan (Maigret + Blackbird only)."""
    _check_key(x_worker_key)

    if not any([body.full_name, body.usernames, body.email]):
        raise HTTPException(status_code=422, detail="At least one identifier required")

    want_maigret, want_blackbird, policy_notes = resolve_tool_flags(
        email=body.email,
        run_maigret=body.run_maigret,
        run_blackbird=body.run_blackbird,
        second_opinion=body.second_opinion,
    )
    candidates = build_username_candidates(body.usernames, body.full_name)

    result = await execute_scan(
        usernames=candidates,
        email=body.email,
        deep_scan=body.deep_scan,
        want_maigret=want_maigret,
        want_blackbird=want_blackbird,
        policy_notes=policy_notes,
    )
    return result


@app.post("/v2/phone/batch")
async def phone_batch_recon(
    body: PhoneBatchRequest,
    x_worker_key: Optional[str] = Header(None, alias="X-Worker-Key"),
):
    """
    Passive multi-source phone intelligence for 1 to 25 phone numbers.
    Combines PhoneInfoga/PhoneIntel/SearchPhone/phonsint passive checks,
    optional Ignorant silent social checks, and optional SpiderFoot correlation.
    """
    _check_key(x_worker_key)

    sem = asyncio.Semaphore(3)

    async def _process_one(item: PhoneBatchItem) -> Dict[str, Any]:
        async with sem:
            phone_str = (item.phone or "").strip()
            entry: Dict[str, Any] = {
                "phone": phone_str,
                "label": item.label,
                "subject_id": item.subject_id,
                "county": item.county,
                "bond_status": item.status,
                "phone_intel": None,
                "ignorant": None,
                "spiderfoot": None,
                "accounts": [],
                "entities": [],
                "geo_points": [],
                "burner_risk": "unknown",
            }
            tasks = {}
            if body.run_phone_intel:
                tasks["phone_intel"] = run_phone_intel(phone_str, options=body.phone_intel_options)
            if body.run_ignorant:
                tasks["ignorant"] = run_ignorant(phone_str, platforms=body.ignorant_platforms)
            if body.run_spiderfoot:
                tasks["spiderfoot"] = run_spiderfoot(phone=phone_str, deep=body.spiderfoot_deep)

            keys = list(tasks.keys())
            gathered = await asyncio.gather(*tasks.values(), return_exceptions=True) if keys else []
            for k, res in zip(keys, gathered):
                if isinstance(res, Exception):
                    entry[k] = {"ok": False, "error": str(res)[:200]}
                    continue
                if k == "phone_intel":
                    entry["phone_intel"] = res.get("phone_intel")
                    entry["phone_intel_ok"] = bool(res.get("ok"))
                    entry["phone_intel_error"] = res.get("error")
                    if res.get("phone_intel"):
                        entry["burner_risk"] = res["phone_intel"].get("burner_risk", "unknown")
                elif k == "ignorant":
                    entry["ignorant"] = {
                        "ok": bool(res.get("ok")),
                        "accounts": res.get("accounts") or [],
                        "warning": res.get("warning"),
                        "error": res.get("error"),
                    }
                elif k == "spiderfoot":
                    entry["spiderfoot"] = {
                        "ok": bool(res.get("ok")),
                        "accounts": res.get("accounts") or [],
                        "entities": res.get("entities") or [],
                        "error": res.get("error"),
                    }
                entry["accounts"].extend(res.get("accounts") or [])
                entry["entities"].extend(res.get("entities") or [])
                entry["geo_points"].extend(res.get("geo_points") or [])
            return entry

    results = await asyncio.gather(*[_process_one(it) for it in body.items])
    high_risk = sum(1 for r in results if r.get("burner_risk") == "high")
    social_hits = sum(len((r.get("ignorant") or {}).get("accounts") or []) for r in results)
    return {
        "ok": True,
        "count": len(results),
        "summary": {
            "total": len(results),
            "high_burner_risk": high_risk,
            "silent_social_hits": social_hits,
            "geo_points_count": sum(len(r.get("geo_points") or []) for r in results),
        },
        "results": results,
    }


@app.post("/v2/scan")
async def scan_v2(
    body: ScanRequestV2,
    x_worker_key: Optional[str] = Header(None, alias="X-Worker-Key"),
):
    """
    Multi-engine scan. Runs requested engines concurrently.
    May take 30–300s. Dashboard calls from background task.
    """
    _check_key(x_worker_key)

    if not any([
        body.full_name,
        body.usernames,
        body.email,
        body.phone,
        body.license_plate,
        body.image_url,
        body.image_b64,
    ]):
        raise HTTPException(status_code=422, detail="At least one identifier required")

    valid_engines = {
        "maigret",
        "tookie",
        "sherlock",
        "blackbird",
        "spiderfoot",
        "ignorant",
        "holehe",
        "hibf",
        "toutatis",
        "instaloader",
        "exiftool",
        "phone_intel",
        "ghunt",
        "h8mail",
    }
    engines = [e for e in body.engines if e in valid_engines]
    if not engines:
        raise HTTPException(status_code=422, detail="No valid engines specified")

    candidates = (
        build_username_candidates(body.usernames, body.full_name)
        if body.derive_usernames
        else list(body.usernames or [])
    )

    log.info(
        "v2 scan start engines=%s deep=%s top_sites=%s users=%d email=%s phone=%s plate=%s img=%s img_upload=%s",
        engines, body.deep_scan, body.top_sites, len(candidates), bool(body.email), bool(body.phone),
        bool(body.license_plate), bool(body.image_url), bool(body.image_b64),
    )

    result = await execute_scan_v2(
        usernames=candidates,
        email=body.email,
        phone=body.phone,
        full_name=body.full_name,
        deep_scan=body.deep_scan,
        engines=engines,
        license_plate=body.license_plate,
        image_url=body.image_url,
        image_b64=body.image_b64,
        image_filename=body.image_filename,
        top_sites=body.top_sites,
        cli_options=(body.cli_options.model_dump(exclude_none=True) if body.cli_options else None),
    )
    return result


@app.post("/v2/phone/batch")
async def phone_batch_recon(
    body: PhoneBatchRequest,
    x_worker_key: Optional[str] = Header(None, alias="X-Worker-Key"),
):
    """
    Passive multi-source phone intelligence for 1 to 25 phone numbers.
    Combines PhoneInfoga/PhoneIntel/SearchPhone/phonsint passive checks,
    optional Ignorant silent social checks, and optional SpiderFoot correlation.
    """
    _check_key(x_worker_key)

    sem = asyncio.Semaphore(3)

    async def _process_one(item: PhoneBatchItem) -> Dict[str, Any]:
        async with sem:
            phone_str = (item.phone or "").strip()
            entry: Dict[str, Any] = {
                "phone": phone_str,
                "label": item.label,
                "subject_id": item.subject_id,
                "county": item.county,
                "bond_status": item.status,
                "phone_intel": None,
                "ignorant": None,
                "spiderfoot": None,
                "accounts": [],
                "entities": [],
                "geo_points": [],
                "burner_risk": "unknown",
            }
            tasks = {}
            if body.run_phone_intel:
                tasks["phone_intel"] = run_phone_intel(phone_str, options=body.phone_intel_options)
            if body.run_ignorant:
                tasks["ignorant"] = run_ignorant(phone_str, platforms=body.ignorant_platforms)
            if body.run_spiderfoot:
                tasks["spiderfoot"] = run_spiderfoot(phone=phone_str, deep=body.spiderfoot_deep)

            keys = list(tasks.keys())
            gathered = await asyncio.gather(*tasks.values(), return_exceptions=True) if keys else []
            for k, res in zip(keys, gathered):
                if isinstance(res, Exception):
                    entry[k] = {"ok": False, "error": str(res)[:200]}
                    continue
                if k == "phone_intel":
                    entry["phone_intel"] = res.get("phone_intel")
                    entry["phone_intel_ok"] = bool(res.get("ok"))
                    entry["phone_intel_error"] = res.get("error")
                    if res.get("phone_intel"):
                        entry["burner_risk"] = res["phone_intel"].get("burner_risk", "unknown")
                elif k == "ignorant":
                    entry["ignorant"] = {
                        "ok": bool(res.get("ok")),
                        "accounts": res.get("accounts") or [],
                        "warning": res.get("warning"),
                        "error": res.get("error"),
                    }
                elif k == "spiderfoot":
                    entry["spiderfoot"] = {
                        "ok": bool(res.get("ok")),
                        "accounts": res.get("accounts") or [],
                        "entities": res.get("entities") or [],
                        "error": res.get("error"),
                    }
                entry["accounts"].extend(res.get("accounts") or [])
                entry["entities"].extend(res.get("entities") or [])
                entry["geo_points"].extend(res.get("geo_points") or [])
            return entry

    results = await asyncio.gather(*[_process_one(it) for it in body.items])
    high_risk = sum(1 for r in results if r.get("burner_risk") == "high")
    social_hits = sum(len((r.get("ignorant") or {}).get("accounts") or []) for r in results)
    return {
        "ok": True,
        "count": len(results),
        "summary": {
            "total": len(results),
            "high_burner_risk": high_risk,
            "silent_social_hits": social_hits,
            "geo_points_count": sum(len(r.get("geo_points") or []) for r in results),
        },
        "results": results,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=int(os.getenv("PORT", "5065")),
        workers=1,
        log_level="info",
    )
