# Copilot Instructions — ShamrockLeads Intelligence Platform

> **Read `BRAND.md`, `STATUS.md`, and `AGENTS.md` before this file.** They define who we are, current live status, and engineering invariants.

---

## What This Repository Is

`shamrock-leads` is the core intelligence engine and Super CRM for **Shamrock Bail Bonds** (`https://leads.shamrockbailbonds.biz`) — multi-state arrest intelligence, lead scoring, intake matching, and bond Auto-CRM. This repository contains:

- **362 registered scraper scopes across 10 states + 3 fail-closed OH pilot guards** (`67 FL · 85 GA · 60 NC · 46 SC · 34 TX · 22 TN · 16 AL · 13 LA · 9 MS · 6 CT · 3 OH`), plus the local **Mac Jail Relay** (`shamrock-leads-jail-relay`) for Manatee and Sarasota (both currently `fail_closed`).
- **Lead scoring engine** — 0–100 scoring (`scoring/lead_scorer.py`) on every normalized arrest record.
- **Super CRM & PIN Paperwork Portal** — FastAPI async backend (`dashboard/routers/`) + Vanilla JS frontend (`dashboard/sl-*.js`) + `https://paperwork.shamrockbailbonds.biz/` (`dashboard/routers/pin_portal.py`).
- **Full bond lifecycle** — Arrest scrape → indemnitor intake → staff-gated match/case/surety/POA → DocuSeal packet → SwipeSimple payment → 7-status Kanban lifecycle.
- **iMessage automation** — BlueBubbles bridge (`BLUEBUBBLES_URL_0178`) for PIN OTP delivery and approved outreach.

---

## Required Reading Before Any Code Change

Read these files **in order** before touching any code:

1. `BRAND.md` — Identity, vision, design standards, non-negotiables
2. `STATUS.md` — Git vs. live production truth (authoritative)
3. `AGENTS.md` — Agent roles, scoring rules, engineering & CI invariants
4. `DATA_MODEL.md` — Entity definitions & boundary rules

---

## Identity & Brand Rules (Absolute)

- **GitHub:** `Shamrock2245` org only. Never reference or commit to non-Shamrock repositories or identities.
- **Canonical Contacts (`tests/test_brand_contacts.py`):** Main `(239) 332-2245`, Spanish `(727) 295-2245`, Text `(239) 955-0178`, Email `admin@shamrockbailbonds.biz`, Domain `www.shamrockbailbonds.biz`.
- **Sureties:** **OSI (`osi`)** and **Palmetto (`palmetto`)** only. Never default or invent a surety on web intakes.

---

## Engineering & CI Invariants (Enforced by `.github/workflows/ci.yml`)

- **`CHANGELOG.md` Update Gate (`tests/test_pr_changelog.py`)**: Every code change under `dashboard/` or `scrapers/` must add an entry to `CHANGELOG.md`.
- **Multi-Tenant Scope Guard (`tests/test_tenant_scope.py`)**: Never edit `dashboard/tenancy/constants.py` collection counts (`128` app / `13` global) unless intentionally updating tenancy constants and tests together.
- **Signing Boundary**: **DocuSeal (`https://sign.shamrockbailbonds.biz`)** is the sole active e-sign engine (**SignNow is retired**). Packets are created and issued strictly by authorized staff inside Super CRM.
- **Verbatim Charge Integrity (CRITICAL LAW)**: NEVER abbreviate, paraphrase, shorten, or "clean up" sheriff/clerk charge text. Appearance Bonds and court filings require exact verbatim charge strings.
- **PIN Portal OTP & Attribution (`pin_portal.py` & `wix-intake`)**: `paperwork.shamrockbailbonds.biz` delivers 6-digit OTPs strictly via **BlueBubbles** (never Twilio). Both `/api/webhooks/wix-intake` and `/api/portal/send-pin` persist non-PII UTM/landing context into `intake_queue.landing`.
- **Shannon Voice ID Capture (`shannon_id.py`)**: `/api/paperwork/shannon/request-id-photo` and `/api/paperwork/shannon/id-status` run directly on FastAPI (avoiding GAS cold starts) and enforce fail-closed `ELEVENLABS_TOOL_SECRET` auth, blocking jail domains and `(727) 295-2245`.
- **Federal Bond Risk Alerts (`dashboard/services/federal_bond_risk.py`)**: `FEDERAL_BOND_RISK_ALERTS` stays off by default. Failed CourtListener scans must raise from cron; do not fabricate alerts.
- **No Production DB Writes in Tests**: Always run pytest with `ENV=test SECRET_KEY=ci-not-a-real-secret`.
- **Identity & Dedup Model**: `ArrestLead` ≠ `Defendant` ≠ `Indemnitor` ≠ `Match` ≠ `BondCase`. Dedup arrest key: `County + Booking_Number` (and state-scoped for non-FL). Never create a `BondCase`, `DocumentPacket`, or `PaymentRequest` without a validated `Match`.
- **Audit Everything**: Every state change writes an immutable `AuditEvent` in `audit_events`. Never log PII (phones, SSNs, addresses) to Slack or console.

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Language | Python 3.12 (FastAPI + APScheduler + Patchright/DrissionPage) |
| Database | MongoDB Atlas (motor, async — `ShamrockBailDB`) |
| Dashboard Frontend | Vanilla JS + CSS (`dashboard/sl-*.js`) |
| Paperwork UI | `https://paperwork.shamrockbailbonds.biz/` (`dashboard/routers/pin_portal.py`) |
| E-Signature | DocuSeal (`https://sign.shamrockbailbonds.biz` — SignNow retired) |
| iMessage | BlueBubbles API (`1.9.9` via Tailscale primary / frp backup) |
| Payments | SwipeSimple (`lnk_*`) |
| AI | OpenAI GPT-4o / GPT-4o-mini + ElevenLabs (`Shannon`) |
| Alerts | Slack webhooks + Twilio (10DLC compliant court reminders only) |
| Hosting | Hetzner CCX33 VPS (Docker Compose v2) + GitHub Actions `CI` & `Deploy to Hetzner` |

---

## Code Patterns

- Models in `core/models.py` (39-field `ArrestRecord`)
- Config in `config/settings.py` and `config/subdomains.py`
- Scrapers in `scrapers/counties/` (FL) and `scrapers/counties_<st>/` (all inherit `BaseScraper`)
- Writers in `writers/` (mongo, sheets, slack)
- Scoring in `scoring/lead_scorer.py`
- FastAPI routers in `dashboard/routers/` (legacy helpers in `dashboard/api/`)
- Service modules in `dashboard/services/`
- Contract/unit tests in `tests/` (registered in `.github/workflows/ci.yml`)

---

## Never Do

- Never log PII (phone numbers, SSNs, addresses) to console or Slack
- Never hardcode secrets or API keys
- Never skip the dedup check before writing an arrest record
- Never alter sheriff/clerk charge text or bypass the `Match` → `BondCase` → `POA` → `DocuSeal` chain
- Never route PIN portal OTPs through Twilio (BlueBubbles only)
- Never use a POA from the wrong surety's inventory
- Never flip `FEDERAL_BOND_RISK_ALERTS` or `SWIPESIMPLE_DISPATCH_LIVE` on without explicit owner approval
- Never mint a new GAS Web App `/exec` URL (`@517` `…CvP-Z` / `…Qa_DMg` are fixed)

---

*Maintained by: Brendan / Shamrock Active Software LLC | `admin@shamrockbailbonds.biz`*
