# 🤖 ShamrockLeads — Agent Handbook

> **Last Updated:** 2026-12-10
> **Repo:** `Shamrock2245/shamrock-leads`  
> **Mission:** Scrape every arrest. Score every lead. Run the bond Auto-CRM.  
> **Read first:** `BRAND.md`, then **`STATUS.md`** (git vs live truth).  
> **Platform:** `docs/PLATFORM.md` · **Prod checklist:** `docs/ECOSYSTEM_PROD_CHECKLIST.md` · Super CRM: `docs/SUPER_CRM.md` · Ecosystem: `docs/ECOSYSTEM.md` · Multi-state: `docs/MULTI_STATE_SCRAPER_ROADMAP.md` · Hosts: `docs/SUBDOMAINS.md` · GAS URL: `docs/policies/gas-url-policy.md` · Secrets: `scripts/check_ecosystem_secrets.py`

---

## 1. What This Repo Does

ShamrockLeads is a **multi-state arrest intelligence and bond Auto-CRM** platform (Palmetto surety footprint + OSI FL) that:

1. **Scrapes** county jail rosters across **FL / GA / SC / NC / TN / TX / LA / AL / CT / MS**, with an **OH guarded pilot** on scheduled intervals `[IMPLEMENTED — 362 registered scopes (361 county-level + the Manatee Clerk (FL) court-filing scope) · 67 FL · 85 GA · 60 NC · 46 SC · 34 TX · 22 TN · 16 AL · 13 LA · 9 MS · 6 CT · 3 OH fail-closed guards]`. The complete ten-state source-contract worklist is documented in `docs/recon/COUNTY_SOURCE_CONTRACT_MATRIX.md` (**947 rows total**); the Ohio guard contracts are separate in `docs/recon/OHIO_PILOT_SOURCE_CONTRACTS.md`. Registration never proves that a source is record-emitting.
2. **Normalizes** arrest data into a 39-column `ArrestRecord` schema (includes `State`) `[IMPLEMENTED]`
3. **Scores** every arrestee as a bail bond lead (0–100, Hot/Warm/Cold/Disqualified) `[IMPLEMENTED]`
4. **Alerts** bondsmen via Slack with real-time hot lead notifications `[IMPLEMENTED]`
5. **Stores** everything in MongoDB Atlas (`ShamrockBailDB`) `[IMPLEMENTED]`
6. **Automates First Appearance Bond Filling** 24/7 background worker (`FirstAppearanceWatcher`) re-checking unset/$0 bonds across target active counties (Lee, Collier, Charlotte, Sarasota, Manatee, Hendry, DeSoto) every 30 mins `[IMPLEMENTED]`
7. **Supports Per-Charge Bond Breakdown** structured `charge_details` data model + UI modal editing + `POST /api/leads/update-charge-bonds` auto-rescoring `[IMPLEMENTED]`
8. **Powers Multi-State Query Engine** robust query builder matching all 10 states and **362** registered scopes (including 3 guarded Ohio pilot labels) with regex case-insensitivity and dynamic county selector `[IMPLEMENTED]`
9. **Matches** indemnitor intake to the correct defendant `[IMPLEMENTED — human gate on ambiguity]`
10. **Creates bonded cases** with surety selection and POA assignment `[IMPLEMENTED]`
11. **Generates paperwork** (surety-specific template packets) `[IMPLEMENTED]`
12. **Orchestrates signatures** via DocuSeal (`https://sign.shamrockbailbonds.biz`) `[IMPLEMENTED — primary open-source e-sign backbone]`
13. **Collects payments** via SwipeSimple `[IMPLEMENTED]`
14. **Manages** the 7-status bond lifecycle via drag-and-drop Kanban `[IMPLEMENTED]`
15. **Automates** iMessage outreach via BlueBubbles `[CODE COMPLETE — office tunnel/reliability is ops]`
16. **Detects** re-arrests of defendants on active bonds `[IMPLEMENTED]`
17. **Monitors** Gmail for court discharge/exoneration emails `[IMPLEMENTED]`
18. **Syncs** court dates to Google Calendar `[IMPLEMENTED]`
19. **Orchestrates** social media presence via Postiz (`https://social.shamrockbailbonds.biz`) `[IMPLEMENTED]`
20. **OpenCut video editor** `https://edit.shamrockbailbonds.biz` (VPS Docker profile `edit` → `:5320` — not Postiz, not the laptop) `[CONFIGURED]`
21. **Super CRM hub** `/api/crm/*` health, overview, pipeline, search `[IMPLEMENTED July 2026]`
22. **Multi-State Ops + Bond Intelligence** dashboard surfaces for all 10 states `[IMPLEMENTED · registry-first KPIs]`

**Not this repo:** Bail School student LMS → `shamrock-bail-school`.

### Multi-state scraper identity (non-negotiable)

| State | Code path | Job ID form | CLI one-shot |
|-------|-----------|-------------|--------------|
| FL | `scrapers/counties/` | `scraper_<county>` (legacy) | `python main.py lee` |
| GA | `scrapers/counties_ga/` | `scraper_ga_<county>` | `python main.py ga_lee` |
| SC | `scrapers/counties_sc/` | `scraper_sc_<county>` | `python main.py sc_jasper` |
| NC | `scrapers/counties_nc/` | `scraper_nc_<county>` | `python main.py nc_mecklenburg` |
| TN | `scrapers/counties_tn/` | `scraper_tn_<county>` | `python main.py tn_davidson` |
| TX | `scrapers/counties_tx/` | `scraper_tx_<county>` | `python main.py tx_bexar` |
| LA | `scrapers/counties_la/` | `scraper_la_<parish>` | `python main.py la_orleans` |
| CT | `scrapers/counties_ct/` | `scraper_ct_*` | `python main.py ct_doc` / statewide key |
| AL | `scrapers/counties_al/` | `scraper_al_<county>` | `python main.py al_jefferson` |
| MS | `scrapers/counties_ms/` | `scraper_ms_<county>` | `python main.py ms_hinds` |
| OH | `scrapers/counties_oh/` | `scraper_oh_<county>` | `python main.py oh_clermont` *(guarded; emits no records)* |

- Dashboard labels use `County (ST)` in `REGISTERED_COUNTIES` (`dashboard/extensions.py`). Ohio pilot labels remain explicitly `fail_closed` until separately promoted.
- Scheduler resolves bare names, `sc_lee`, and `Lee (FL)` via `_resolve_job_id`.
- Never collapse same-name counties across states (Lee FL ≠ Lee SC ≠ Lee GA).

### Pipeline Flow (Full Lifecycle)

```
County Jail Roster → Scraper → ArrestRecord → Lead Scorer → MongoDB + Slack Alert
  ↓
Defendant Normalization → Contact Discovery
  ↓
Indemnitor Intake (Wix / Telegram / Walk-in / Phone / Bookmarklet)
  ↓
Matching Engine (confidence-scored, human-gated)
  ↓
BondCase (Surety + POA + Case#)
  ↓
DocumentPacket (DocuSeal template, hydrated)
  ↓
Signature (DocuSeal webhook confirms)
  ↓
Payment (SwipeSimple premium collection)
  ↓
Active Bond Management (7-status Kanban lifecycle)
  ↓
Court Reminders → Discharge Monitoring → Exoneration
```

---

## 2. System Goal

Move records safely through this lifecycle:

1. Scrape arrest/booking data `[IMPLEMENTED]`
2. Normalize and deduplicate records `[IMPLEMENTED]`
3. Score every record for lead qualification `[IMPLEMENTED]`
4. Alert on hot leads via Slack `[IMPLEMENTED]`
5. Create or update defendant records `[IMPLEMENTED]`
6. Collect indemnitor intake from approved channels `[IMPLEMENTED]`
7. Match indemnitor to defendant `[IMPLEMENTED]`
8. Create bonded case only after match validation `[IMPLEMENTED]`
9. Select surety (OSI or Palmetto) and assign POA from inventory `[IMPLEMENTED]`
10. Generate surety-specific paperwork packet `[IMPLEMENTED]`
11. Send packet for signature `[IMPLEMENTED]`
12. Collect payment `[IMPLEMENTED]`
13. Manage bond through 7-status lifecycle (Kanban) `[IMPLEMENTED]`
14. Auto-detect re-arrests on active bonds `[IMPLEMENTED]`
15. Monitor for court discharges/exonerations `[IMPLEMENTED]`
16. Maintain immutable audit history for every state change `[IMPLEMENTED]`
17. Automate social media presence via Postiz integration `[IMPLEMENTED]`

---

## 3. Digital Workforce

| Agent | Role | Status | Key File(s) |
|-------|------|--------|-------------|
| **The Clerk** | Jail roster parsing, anti-bot evasion | ✅ Live | `scrapers/counties*.py` (10 states), `dcn_base`/`ocv_inmates_base`, `*_base.py`, `base_scraper.py` |
| **The Analyst** | Lead scoring (0–100), risk classification | ✅ Live | `scoring/lead_scorer.py` |
| **The Watchdog** | Scraper health monitoring, failure alerts | ✅ Live | `writers/slack_notifier.py` |
| **The Matcher** | Link indemnitor intake to correct defendant | ✅ Live | `dashboard/api/matching.py`, `services/matching_engine.py` |
| **The Paperwork Agent** | Generate surety-specific bond paperwork | ✅ Live | `dashboard/api/paperwork.py`, `dashboard/routers/paperwork.py`, `dashboard/services/docuseal_service.py` |
| **The Signature Agent** | Send and track e-sign packets | ✅ Live | **DocuSeal only:** `docuseal_service.py` + webhook `/api/webhooks/docuseal` · **Agent skills:** `.agent/skills/shamrock-docuseal`, `docuseal-cli`, `docuseal-code` · CLI: `npm i -g docuseal` → `DOCUSEAL_SERVER=https://sign.shamrockbailbonds.biz` |
| **The Payment Agent** | Log and track premium payments | ✅ Live | `dashboard/api/payments.py`, `api/payment_plans.py` |
| **The Auditor** | Immutable event logging for all state changes | ✅ Live | `dashboard/api/events.py` |
| **The Finder** | OSINT: family/friend contact discovery | ✅ Live | `services/contact_discovery.py`, `api/contacts.py` |
| **The Closer** | Outreach sequencing via iMessage | ✅ Live | `dashboard/api/outreach.py`, `services/outreach_sequencer.py`, `routers/imessage_automation.py`, `sl-imessage.js` — BB Server **1.9.9**; App v2 is client-only (`docs/BLUEBUBBLES_VERSIONING.md`) |
| **Family Network** | 1st/2nd degree relative graph (Bond Desk) | ✅ Code | `models/family_tree.py`, `services/family_tree_service.py`, `routers/family_tree_api.py`, `sl-family-tree.js` |
| **The Court Clerk** | Auto-scan court dates, schedule Twilio SMS | ✅ Live | `services/court_reminder_service.py`, `api/court_reminders.py` |
| **The Discharge Monitor** | Scan Gmail for exonerations, auto-discharge | ✅ Live | `dashboard/api/discharge_monitor.py` |
| **Shannon** | AI iMessage auto-reply agent | ✅ Live | `dashboard/api/agent_brain.py`, `api/agent_brain_api.py` |
| **Re-Arrest Detector** | Cross-reference new arrests against active bonds | ✅ Live | `dashboard/api/rearrest_detector.py`, `api/rearrest_notifier.py` |
| **Data Retention** | Tiered purge policies for M0 512MB limit | ✅ Live | `dashboard/api/data_retention.py` |
| **The Publicist** | Social media scheduling, cross-platform posting | ✅ Live | `social/main.py`, `.agent/skills/postiz-social-media/SKILL.md` |

---

## 4. Architecture

```
┌─────────────────────────────────────────────────────────┐
│                    Hetzner VPS (Docker)                  │
│                                                         │
│  ┌──────────────────────┐  ┌──────────────────────────┐ │
│  │   shamrock-leads     │  │       node-red            │ │
│  │   (Python 3.12)      │  │   (Ops Dashboard)         │ │
│  │                      │  │                            │ │
│  │  APScheduler         │  │  7 dashboard pages         │ │
│  │    ↓                 │  │  39+ cron queries          │ │
│  │  362 Scraper Scopes  │  │  Super CRM + Multi-State  │ │
│  │  (10 states)          │  │  Ops + Bond Intel         │ │
│  │  (Self-Healing)      │  │                            │ │
│  │    ↓                 │  └─────────┬────────────────┘ │
│  │  Lead Scorer         │            │                   │
│  │    ↓                 │            │ HTTP              │
│  │  Writers             │            │                   │
│  │   ├── MongoDB        │            ▼                   │
│  │   ├── Google Sheets  │  ┌──────────────────────────┐ │
│  │   └── Slack          │  │  Dashboard (FastAPI :5050 │ │
│  └──────────────────────┘  │   → Nginx :443            │ │
│                            │   → external :8088)       │ │
│  ┌──────────────────────┐  │                            │ │
│  │  Nginx Reverse Proxy │  │  61 API modules            │ │
│  │  leads.shamrock      │  │  36 service modules        │ │
│  │  bailbonds.biz       │  │  42 frontend JS modules    │ │
│  └──────────────────────┘  └──────────────────────────┘ │
└─────────────────────────────────────────────────────────┘
         │                            │
    ┌────┴────────┐          ┌────────┴────────┐
    │  MongoDB    │          │  BlueBubbles    │
    │  Atlas      │          │  iMessage Bridge│
    │  (Central)  │          │  (Tailscale / frp) │
    └─────────────┘          └─────────────────┘
```

---

## 5. The Scoring System ("Underwriting")

Every arrest is scored 0–100 with classification:

| Score | Status | Action |
|-------|--------|--------|
| 80+ | 🔥 **Hot** | Immediate Slack alert + outreach queue |
| 50–79 | 🟡 **Warm** | Logged, low-priority follow-up |
| 30–49 | ❄️ **Cold** | Stored only, no action |
| <30 | ❌ **Disqualified** | No bond / released / $0 bond |

### Scoring Factors

| Factor | Signal | Points |
|--------|--------|--------|
| Bond Amount | $500–$50K | +30 |
| Bond Amount | $50K–$100K | +20 |
| Bond Amount | >$100K | +10 |
| Bond Amount | <$500 | -10 |
| Bond Amount | $0 | -50 |
| Bond Type | Cash/Surety | +25 |
| Bond Type | No Bond/Hold | -50 |
| Bond Type | ROR | -30 |
| Custody Status | In Custody | +20 |
| Custody Status | Released | -30 |
| Data Completeness | All required fields | +15 |
| Data Completeness | Missing fields | -10 |
| Disqualifier | Capital/Murder/Federal charges | -100 |

---

## 6. Surety Companies

Shamrock represents **two** insurance/surety companies. Every bonded case must specify which surety is backing it.

| Surety | ID | Key Difference |
|--------|-----|----------------|
| **O'Shaughnahill Surety & Insurance (OSI)** | `osi` | Primary Florida surety (West Palm Beach, FL) |
| **Palmetto Surety Corporation** | `palmetto` | Multi-state: FL, SC, NC, TN, TX, CT, LA, MS |

The surety determines: POA book assignment, DocuSeal template, commission rate, build-up fund %, monthly reporting format, and compliance requirements.

**Rule:** OSI is always preferred. Use Palmetto when OSI inventory is depleted for the needed tier, or when the case is outside Florida.

See `docs/policies/surety-policy.md` for selection rules.

---

## 7. Record Identity Model

Every workflow step must attach to the correct record boundary. **Never collapse these into one record.**

| Entity | Primary Key | Natural Key | MongoDB Collection |
|--------|-------------|-------------|-------------------|
| **Arrest Lead** | `_id` (ObjectId) | `County + Booking_Number` | `arrests` |
| **Defendant** | `Defendant_ID` (UUID) | Internal | `defendants` |
| **Indemnitor** | `Indemnitor_ID` (UUID) | Internal | `indemnitors` |
| **Match** | `Match_ID` (UUID) | Internal | `matches` |
| **Bonded Case** | `Bond_Case_ID` (UUID) | `POA_Number + Case_Number` | `active_bonds` |
| **Document Packet** | `Packet_ID` (UUID) | Internal | `paperwork_packets` |
| **Payment** | `Payment_ID` (UUID) | Internal | `payments` |
| **Audit Event** | `Event_ID` (UUID) | Immutable | `audit_events` |
| **POA Inventory** | `POA_ID` | `POA_Number` (unique) | `poa_inventory` |
| **Prospective Bond** | `_id` (ObjectId) | Internal | `prospective_bonds` |
| **Intake Record** | `_id` (ObjectId) | Internal | `intake_queue` |
| **Defendant Note** | `_id` (ObjectId) | Internal | `defendant_notes` |
| **Court Reminder** | `_id` (ObjectId) | Internal | `court_reminders` |

### Identity Rules

- Scraping never directly controls paperwork
- Intake never directly controls paperwork
- Paperwork only starts after a validated match AND a bonded case record
- Once a `POA_Number` is assigned, that bonded case becomes the operational anchor
- `POA_Number + Case_Number` must point to exactly one bonded case

---

## 8. Bond Lifecycle (7-Status Kanban)

Active bonds move through these statuses via drag-and-drop Kanban board:

| Status | Description | POA Action |
|--------|-------------|------------|
| `active` | Bond is posted and current | — |
| `monitoring` | Elevated attention required | — |
| `alert` | Immediate agent intervention | — |
| `exonerated` | Court discharged the bond | **Auto-release POA** |
| `forfeited` | Defendant FTA, bond forfeited | **Auto-release POA** (confirmation required) |
| `surrendered` | Defendant surrendered | **Auto-release POA** (confirmation required) |
| `reinstated` | Previously forfeited/surrendered, reinstated | — |

**Every status transition** is:
1. Logged to `status_history[]` on the bond document
2. Written as an immutable `audit_events` record
3. Optionally annotated with actor + note

---

## 9. Self-Healing Infrastructure

Implemented in `BaseScraper.run()`. Full runbook: [`docs/ops/SCRAPER_SELF_HEALING.md`](docs/ops/SCRAPER_SELF_HEALING.md).

| Feature | Description |
|---------|-------------|
| **Retry with backoff** | Transient `network` failures (connection/timeout/5xx) retried after 2s, 4s, 8s. Never retries 429, anti-bot, 404, parse drift, or an active per-county cooldown (Lee opts out; it has its own cooldown-aware logic) |
| **Error classification** | Fixed set: `network`, `anti_bot`, `url_changed`, `parse_drift`, `unknown` (persisted as `error_class` on `scraper_status`) |
| **Fail loud** | Schema/parse drift alerts `#scraper-errors` immediately (`SLACK_WEBHOOK_ERRORS`, throttled to 30 min per county). Classified failure alerts on every error |
| **Auto-disable** | `auto_disabled` after 5 consecutive counted failures (`SCRAPER_AUTO_DISABLE_THRESHOLD`). Shown as ⛔ on Health. KEY FL counties count and alert but are never skipped |
| **Re-enable** | Automatic canary every 6h (`SCRAPER_AUTO_DISABLE_CANARY_MINUTES`) that must return ≥1 record. Dashboard Run-now = forced canary. Health "Re-enable" button, `POST /api/scraper/enable`, or `scripts/scraper_reenable.py` |
| **Source-contract guard** | Runs before all of the above. Re-enable never lifts `fail_closed` |
| **Not implemented** | URL pre-flight HEAD check, failure-history list, `force_enable()` (earlier docs claimed these) |

---

## 10. Non-Negotiable Safety Rules

> **Brand Identity:** We are Shamrock Bail Bonds. We operate with speed, precision, and absolute compliance.
> **Compliance Standard:** All systems must be built with SOC II compliance principles in mind.

1. **No guessing** — Never guess identity, legal facts, case numbers, POA numbers, court data, payment/signature status.
2. **Fail closed** — If identity, match confidence, record ownership, or workflow state is unclear, stop and escalate.
3. **No paperwork before validated case** — Requires: defendant exists, indemnitor exists, match validated, bonded case exists with surety, case number present, POA assigned from correct surety inventory.
4. **No sending to wrong person** — Signing/payment links only to validated indemnitor on current bonded case.
5. **No mutating signed records** — Create new version, audit the replacement.
6. **Audit everything** — Every state change: timestamp, actor, agent name, record IDs, old→new state, confidence, reason.
7. **Minimize PII** — Never log phone numbers, SSNs, addresses in Slack/console/debug output.
8. **Source-of-truth hierarchy** — Arrest facts: county source → MongoDB. Case workflow: MongoDB. Signatures: DocuSeal. Payments: SwipeSimple. GAS/Sheets: downstream only.
9. **Surety-aware ops** — Every bond-writing action specifies the surety. Never assume OSI or Palmetto.
10. **GAS URL stability** — Keep the Google Apps Script **Web App URL** unchanged. Update code and re-deploy the **existing** deployment only (`clasp deploy -i <EXISTING_ID>` — `@518` / `V518` live on `…CvP-Z` and `@519` on `…Qa_DMg`). **Never** mint a new `/macros/s/…/exec` URL without explicit human approval. If the URL must change, **stop and notify the human** so they can update **Wix Secrets Manager** (and Netlify/VPS/Node-RED). Policy: `docs/policies/gas-url-policy.md`.

### Engineering & CI Invariants (2026-12)

- **Verbatim Charge Integrity (CRITICAL LAW)** — On all legal paperwork, Appearance Bonds, and court filings, charges must remain the exact verbatim strings published by the county/sheriff/clerk source. Never abbreviate, paraphrase, or "clean up" charges.
- **CI Changelog & Tenancy Gates** — Any change under `dashboard/` or `scrapers/` must add a `CHANGELOG.md` entry (`tests/test_pr_changelog.py`). Never modify `dashboard/tenancy/constants.py` (`128` app / `13` global collections) without updating tenancy tests (`tests/test_tenant_scope.py`). Always register new test files in `.github/workflows/ci.yml`.
- **PIN Portal OTP & Attribution (`pin_portal.py` & `wix-intake`)** — `paperwork.shamrockbailbonds.biz` uses **BlueBubbles only** for 6-digit PIN OTP delivery (never Twilio). Both `/api/webhooks/wix-intake` and `/api/portal/send-pin` strip PII and persist `landing` attribution (`utm_*`, `gclid`, `fbclid`, `msclkid`, `landing_path`, `landing_county`) onto `intake_queue`.
- **Direct Shannon Voice FastAPI Endpoints (`dashboard/routers/shannon_id.py`, `dashboard/routers/shannon_voice_lookup.py`)** — `request-id-photo` (8s bounded BB wait), `id-status`, `inmate-status` (Unicode accent folding + `intake_queue`/`paperwork_packets` awareness), `calculate-premium`, `notify-bondsman`, `schedule-callback`, `create-intake`, and `post-call` run directly on Hetzner FastAPI with `ELEVENLABS_TOOL_SECRET` auth and block jail domains and `(727) 295-2245`. Live `Brendan`, `Sofia`, and `Eric` agents are managed via `scripts/upgrade_elevenlabs_agents.py`.
- **Unified Staff Lead Alerts (`dashboard/services/staff_lead_alerts.py`, `dashboard/services/intake_fanout.py`)** — All intakes (`wix-intake`, `wix_contact`, `/api/intake/submit`, PIN Portal deferred intake) plus ID uploads, DocuSeal completions, approved payments, and voice callbacks alert configured staff phones (default `+12397849365`, `+12393197008`, `+12399550178`) via BlueBubbles primary with Twilio SMS fallback exclusively for internal staff numbers when BB is offline.
- **Federal Bond Risk (`federal_bond_risk.py`)** — `FEDERAL_BOND_RISK_ALERTS` stays off by default. Failed CourtListener scans must raise from cron.
- **Mac Jail Relay & Archived Legacy Repo** — Manatee/Sarasota detail scraping routes through the Mac residential relay (`shamrock-leads-jail-relay`) and stays `fail_closed`. `Shamrock2245/swfl-arrest-scrapers` is archived on GitHub.

---

## 11. Prime Directives

1. **Scrape Respectfully** — Rate-limit. Rotate user agents. Never DDoS a county server.
2. **Idempotent Writes** — `Booking_Number + County` is the dedup key. Always check before insert.
3. **Score Everything** — No record enters the DB without a lead score.
4. **Fail Loudly** — Every scraper error fires a Slack alert. Silent failures are unacceptable.
5. **Self-Heal First** — BaseScraper retries transient network failures (2s/4s/8s), classifies errors, fails loud on parse drift, and auto-disables after 5 failures. Fix root causes; never retry into a cooldown or around a block.
6. **Human-in-the-Loop for Outreach** — No automated client contact without human approval, except two narrow cases. The initial DocuSeal notice in `docs/policies/signature-policy.md` is disabled by default and may send once only to an explicitly DocuSeal-bound signer with approved role-specific copy; it never authorizes chase, retry, SMS fallback, or outreach to any other contact. **Pay-link text after signing (owner Brendan O'Neal, 2026-11-04):** when `SWIPESIMPLE_AUTO_SEND_AFTER_SIGNING` and `SWIPESIMPLE_DISPATCH_LIVE` are both on, DocuSeal completion may text the staged invoice link once to the indemnitor only (`docuseal_completion.step_auto_send`, `dispatch_invoice(..., indemnitor_only=True)` and its one-send claim). Both switches default off. A missing or conflicting indemnitor contact is `needs_review` and sends nothing; the defendant is never the recipient. A failure is not retried. That exception does not authorize chase, a second text, SMS fallback, or any other automated client outreach.
7. **PII is Sacred** — Never log PII to Slack or console in production.
8. **Document Everything** — Every fix updates the relevant state registry and `docs/recon/COUNTY_SOURCE_CONTRACT_MATRIX.md`. No silent fixes.
9. **Know Your Surety** — Every bond case carries a `Surety_ID`. POAs come from surety-specific inventory.
10. **The Chain Is Law** — ArrestLead → Defendant → Indemnitor → Match → BondCase → Packet → Signature → Payment. No shortcuts.
11. **Shamrock Exclusive** — Never reference or use any resources, emails, or repos related to 'WTF' or non-Shamrock entities.
12. **End-to-End Integration** — All systems must integrate seamlessly across DocuSeal, Twilio, iMessage, and Google Drive.
13. **Stable GAS endpoints** — Prefer same Web App URL forever; deploy versions onto it. URL changes are a human + Wix Secrets event (see rule 10 / `docs/policies/gas-url-policy.md`).

---

## 12. Required Read Order for Agents

1. `BRAND.md` — Identity, vision, design standards, non-negotiables
2. `docs/PLATFORM.md` — Shamrock’s Platform thesis (FL / U.S. brand authority)
3. `docs/ECOSYSTEM_PROD_CHECKLIST.md` — production bar (ops + code gaps)
4. `AGENTS.md` (this file) — Digital workforce, scoring, safety rules
5. `DATA_MODEL.md` — Entity definitions, MongoDB collections
6. `ROADMAP.md` / `STATUS.md` — What's implemented vs live
7. `docs/ECOSYSTEM.md` + `docs/SUBDOMAINS.md` + `docs/policies/gas-url-policy.md` — hosts / GAS / Wix / Node-RED
8. `docs/policies/surety-policy.md` — if doing bond-writing work
9. `docs/policies/matching-policy.md` — if doing matching work
10. `docs/policies/signature-policy.md` — if doing signing work
11. `docs/policies/monitoring-checkin-policy.md` — if doing check-in / monitoring (A+C; no covert GPS)

---

## 13. Escalation Conditions

Escalate immediately if:
- Two+ defendants could match one intake
- Indemnitor linked to wrong defendant
- Case number conflicts across sources
- POA already on another active bonded case
- POA from wrong surety's inventory
- Packet references mismatched defendant/indemnitor/case/POA/surety
- Signing/payment recipient ≠ validated indemnitor
- Signed packet needs correction
- Source data stale, conflicting, or corrupted
- **GAS Web App URL would change** (new deployment ID / new `/exec` path) — notify human to update **Wix Secrets Manager** before any cutover

---

## 14. Environment Variables

| Variable | Required | Purpose |
|----------|----------|---------|
| `MONGODB_URI` | ✅ | MongoDB Atlas connection string |
| `SHAMROCK_MONGO_WRITE_URI` | Cloud Agents | Least-privilege write connection string for staff-directed backfill/repair only (never for scrapers; never log URI) |
| `SHAMROCK_MONGO_RO_URI` | Audit Agents | Read-only connection string for read audits |
| `MONGODB_DB_NAME` | ✅ | Database name (default: `ShamrockBailDB`) |
| `DASHBOARD_PIN` | ✅ | Dashboard authentication PIN |
| `SECRET_KEY` | ✅ | Session encryption key (prevents invalidation on restart) |
| `SLACK_WEBHOOK_ARRESTS` | ✅ | #new-arrests channel |
| `SLACK_WEBHOOK_LEADS` | ✅ | #leads channel (hot leads) |
| `SLACK_WEBHOOK_ERRORS` | ✅ | #scraper-errors channel (drift / syntax exceptions) |
| `SLACK_WEBHOOK_ALERTS` | ✅ | #alerts channel (system watchdog, health monitors, forfeitures, POA stock, federal bond-risk) |
| `FEDERAL_BOND_RISK_ALERTS` | Optional | Florida federal (FLMD/FLSD/FLND) bond-risk staff alerts. Default off. CRM notification and `#alerts` only. No client text. |
| `COURTLISTENER_API_TOKEN` | Optional | CourtListener REST v4 token. When unset, federal bond-risk skips: anonymous v4 search and docket calls are rejected (401). |
| `SLACK_WEBHOOK_INTAKE` | Optional | New-application Slack copy. Falls back to `SLACK_WEBHOOK_LEADS` |
| `WIX_WEBHOOK_SECRET` | Website intake | `POST /api/webhooks/wix-intake` and `wix_portal` submits. Fail closed if unset. `GAS_API_KEY` is the fallback |
| `GAS_WEB_APP_URL` | Sheets copy | Existing GAS Web App `/exec` for `appendIntakeLedger`. Do not mint a new URL |
| `GAS_API_KEY` | Machine auth | Same key on the VPS, GAS, and Wix. Also a machine key for `POST /api/intake/submit` |
| `INTAKE_FANOUT_DISABLED` | Optional | `1` keeps Sheets/Slack outbox rows pending |
| `SWIPESIMPLE_LINK_DEFAULT` | Optional | Pay-by-card link for every non-Telegram source. Legacy aliases: `SWIPESIMPLE_PAYMENT_LINK`, `SWIPESIMPLE_BOND_PAYMENT_LINK`, `PAYMENT_LINK` |
| `SWIPESIMPLE_LINK_TELEGRAM` | Optional | Pay-by-card link for Telegram bot and mini-apps |
| `SWIPESIMPLE_WEBHOOK_SECRET` | Payments | HMAC for `POST /api/webhooks/payment` |
| `SWIPESIMPLE_DISPATCH_LIVE` | Optional | Live customer texts for invoice dispatch, receipts, and the post-signing pay link. Default off (dry run). |
| `SWIPESIMPLE_AUTO_SEND_AFTER_SIGNING` | Optional | Owner-approved 2026-11-04 (Brendan O'Neal): one automatic pay-link text after DocuSeal signing. Default off. Also requires `SWIPESIMPLE_DISPATCH_LIVE`. At most once. |
| `BB_WEBHOOK_PUBLIC_URL` | BlueBubbles | Public CRM origin registered with the office server |
| `BB_WEBHOOK_SECRET` | Optional | If set, a present `x-bb-signature` must match. BlueBubbles omits signatures by default |
| `TWILIO_WEBHOOK_PUBLIC_URL` | Optional | Exact URL Twilio signed for `POST /api/webhooks/twilio` |
| `BLUEBUBBLES_URL_0178` | ✅ | Tailscale primary `http://100.102.10.86:1234`; frp backup `http://178.156.179.237:12434`. Not ngrok, not Warren, not `bb.shamrockbailbonds.biz` |
| `BLUEBUBBLES_PASSWORD_0178` | ✅ | BlueBubbles API password |
| `DOCUSEAL_URL` | ✅ | DocuSeal public URL (`https://sign.shamrockbailbonds.biz`) |
| `DOCUSEAL_API_KEY` | ✅ | DocuSeal API key |
| `DOCUSEAL_TEMPLATE_ID_OSI` | ✅ | OSI DocuSeal template ID |
| `DOCUSEAL_TEMPLATE_ID_PALMETTO` | ✅ | Palmetto DocuSeal template ID |
| `TWILIO_ACCOUNT_SID` | Optional | Twilio SID for SMS court reminders |
| `TWILIO_AUTH_TOKEN` | Optional | Twilio auth token |
| `TWILIO_FROM_NUMBER` | Optional | Twilio sender number |
| `OPENAI_API_KEY` | Optional | AI-powered enrichment + auto-reply |
| `MEMO_API_KEY` | Optional | Mem0 long-term memory for Shannon (same key as GAS Script Property; alias `MEM0_API_KEY`) |
| `DEFAULT_SURETY` | Optional | Default surety ID (`osi` or `palmetto`) |
| `DASHBOARD_PUBLIC_URL` | Optional | `https://leads.shamrockbailbonds.biz` |
| `GOOGLE_APPLICATION_CREDENTIALS` | Optional | GCP service account JSON path |
| `FIREBASE_ADMINSDK_PATH` | Optional | Firebase admin SDK for BB URL auto-sync |

---

## 15. Deployment

```bash
# Build and deploy to Hetzner (Docker Compose v2 — use space, NOT hyphen)
docker compose build --no-cache
docker compose up -d

# Check health
docker compose ps
docker logs shamrock-leads --tail 50

# Dashboard URL: http://178.156.179.237:8088/
# Public URL: https://leads.shamrockbailbonds.biz
# (FastAPI listens internally on 5050, Docker maps external 8088 → internal 5050)

# Run one-shot for a specific county
docker exec shamrock-leads python main.py lee
```

### Development Patterns

- **Adding a county scraper**: First update the county row in `docs/recon/COUNTY_SOURCE_CONTRACT_MATRIX.md` with a county-specific, public source-contract validation; then see `.agent/skills/scraper-builder/SKILL.md`.
- **Debugging a broken scraper**: See `.agent/skills/scraper-debugger/SKILL.md`
- **Tuning lead scores**: See `.agent/skills/lead-scoring-tuning/SKILL.md`
- **iMessage integration**: See `.agent/skills/bluebubbles-integration/SKILL.md`
- **Frontend UI work**: See `.agent/skills/frontend-design/SKILL.md`
- **Docker ops**: See `.agent/skills/docker-ops/SKILL.md`
- **Adding a public hostname**: `config/subdomains.py` + `nginx/<host>.conf` + `docs/SUBDOMAINS.md`
