# ShamrockLeads — Changelog

All notable changes to this project are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [Unreleased] — 2026-12-11 (Defendants Desk Overhaul & Scraped Junk-Record Hygiene)

### Fixed
- **Scraped UI-chrome & synthetic-key hygiene (`core/record_hygiene.py`, `scrapers/base_scraper.py`, `scrapers/smartcop_base.py`, `scrapers/interopweb_base.py`, `scrapers/xml_feed_base.py`):** Added a single-source-of-truth junk-record guard that blocks HTML UI chrome (`"Sorted By:"`, `"Skip to Main Content Logout My Account Help"`, `"Order: | Ascending Descending"`, `"Unknown"`) and broken synthetic booking numbers (`_1776021045`, `SORTED_BY:_20261211`) from entering MongoDB, while preserving blank-name rows that carry a verified source booking number (`allow_blank_name=True` in `BaseScraper.run()`).
- **Fail-closed misconfigured GA scrapers (`scrapers/counties_ga/{fayette,putnam,sumter,taylor,walton}.py`, `dashboard/extensions.py`, `docs/recon/COUNTY_SOURCE_CONTRACT_MATRIX.md`):** Marked `Fayette (GA)` (column-shifted InteropWeb rows emitting `"Statute"`/`"City/State/Zip:"` names and multiline booking keys), `Putnam (GA)`, `Sumter (GA)`, `Taylor (GA)` (which pointed at FL SmartWEB portals via legacy `SmartCOPBaseScraper`), and `Walton (GA)` (legacy `XMLFeedBaseScraper` emitting blank-name rows) as `SOURCE_CONTRACT_VALIDATED = False` / `fail_closed`, and expanded `core/record_hygiene.py` to reject multiline booking keys, `"Statute"`/`"City/State/Zip:"`, and pure numeric names.
- **Defendants Tab broken controls & layout (`dashboard/index.html`, `dashboard/sl-features.js`, `dashboard/sl-core.js`, `dashboard/styles.css`):**
  - Implemented the previously missing `applySavedView()` handler and upgraded top views to default to **Actionable Desk** (`In Custody`, qualified non-disqualified leads, `$500+` bond, `Lead Score` sort, `exclude_junk=true`), while auto-relaxing default filters whenever searching directly by name/booking/POA/case.
  - Wired `has_indemnitor=true`, `min_score`, `needs_bond`, `exclude_junk`, and `enrich` in `dashboard/models/leads.py` and `dashboard/routers/stats.py` (also restored `fta_risk_score`/`fta_risk_level` in `/api/leads` projection).
  - Replaced 48 eager per-card `/uploads` N+1 requests with a single parallel server-side batch enrichment (`dashboard/services/defendant_enrichment.py`) surfacing linked indemnitors + click-to-call/text phones, pending intakes, discovered family contacts, DocuSeal/active bond status, estimated 10% bail premium, ID photo counts, and a collapsible lazy ID drawer, plus fixed the stray closing `</div>` bug on defendant cards.
  - Added `scripts/purge_junk_arrests.py` (dry-run by default) to inspect or remove historical scraped junk rows from MongoDB.

### Tests
- Added `tests/test_defendants_desk_hygiene.py` (registered in `.github/workflows/ci.yml`).

## [Unreleased] — 2026-12-11 (Collier FL bot User-Agent)

### Fixed
- **Collier (FL) grid postback (`scrapers/counties/collier.py`).** `www2.colliersheriff.org/arrestsearch/Report.aspx` redirects the timerLoad UpdatePanel to `errorpage.aspx` unless the User-Agent starts with `Mozilla/5.0`. Collier alone now sends the owner-approved self-identifying token `Mozilla/5.0 (compatible; ShamrockLeadsBot/1.0; +https://www.shamrockbailbonds.biz; public arrest records)`. `verify=True` stays on. No proxy, no stealth, no browser fingerprint. Every other scraper still uses `HONEST_USER_AGENT` (`ShamrockLeads/1.0 (...)`). A `pageRedirect` to `errorpage.aspx` still raises `egress_block`.
- **Collier custody and bond.** Bond is unchanged from #251 (`6f6467ed`): a figure counts only from this person's `lblBondAmount` / `lblBondSummary` `$` text. Charge-text dollars are not a bond. Unknown bond stays `""`. A published `$0` stays `"0"`. Custody is copied only from this person's published `lblInCustody` span, verbatim, with `extra.status_source` `published_lblInCustody`. A missing span, a blank span, or no id prefix leaves `Status` `""` and records no `status_source`. A published `0` is kept.
- **Health stays `unverified`.** Collier is not in `SCRAPER_SOURCE_STATES`, so Health remains `unverified` (matrix `candidate_productive`). This is not a promotion to `verified_public`. That waits on a separate Leads Ops write smoke.

### Tests
- Updated `tests/test_fl_collier_plain_custody.py`, `tests/test_fl_collier_bond_published_only.py`, and `tests/test_collier_glades_published_bond.py`.
- `tests/test_fl_collier_bot_user_agent.py` (registered in `.github/workflows/ci.yml`).

## [Unreleased] — 2026-12-11 (County Pulse FL Legacy State Filter, Asset Stamping Cache & Triage/Replay UI Polish)

### Fixed
- **Public County Pulse FL query (`dashboard/routers/public_county_pulse.py`):** Replaced strict `"state": "FL"` filter (which dropped ~95% of legacy FL arrest rows that omit `state` or store `""`/`None`/`"Florida"`) with the canonical FL filter from `dashboard/routers/stats.py`, restoring live 24h/7d booking counts and bond ranges across all Florida counties while still excluding same-name non-FL counties (`GA`, `SC`, `NC`).
- **Asset stamping HTML cache (`dashboard/services/asset_stamping.py`):** Replaced unused `_RENDER_CACHE` with `_RAW_HTML_CACHE` keyed by `(mtime_ns, size)` so `render_stamped_index` avoids re-reading `index.html` from disk on every `/` hit while still picking up JS/CSS edits immediately.
- **Triage & Outbox UI handling (`dashboard/sl-triage.js`, `dashboard/sl-ecosystem-health.js`):** Gracefully handle `409 already_claimed` (with claiming agent name + auto-refresh) and `403` RBAC responses from PR #366, and hide admin-only outbox replay controls for sub-agents.

## [Unreleased] — 2026-12-10 (Harden today's CRM, voice, and public pulse)

### Fixed
- **Public county pulse (`dashboard/routers/public_county_pulse.py`):** Florida directory counties only. Queries are `state: FL` and project bond timestamps only. Counts of 1–4 are suppressed; larger counts are floored to a multiple of 5. Bond percentiles publish only at 8+ samples and omit the exact sample size. Unknown counties 404. Database errors return unavailable and are not cached as zeros. Per-IP and process-wide rate limits. CORS stays on the Shamrock origin allowlist.
- **Ecosystem strip (`GET /api/ops/ecosystem-strip`) and outbox replay (`POST /api/ops/outbox/replay`):** The strip requires a staff session, so a machine key alone cannot read outbox ids. Replay is God-Admin only (a machine key alone is refused). An audit row is written before any send, and a failed audit does not replay. Live in-flight leases, pending rows, and rows that already have `sent_at` are not reset, so a click cannot double-send a delivery another worker has claimed. Dead rows revive only when `include_dead` is explicit.
- **Staff lead-alert test (`/api/notifications/staff-alert-phones` and `staff-alert-test`):** List, save, and test are God-Admin only. The test ignores any phone in the body, texts only the configured staff list, audits last-4, and refuses a second send inside 45 seconds. Saves reject an empty list, Shannon's 727 line, and more than 8 numbers instead of writing a list that falls through to the defaults.
- **Inbound triage (`dashboard/routers/inbound_triage.py`):** Queue and claim require a staff session. The actor is the session, not the request body. Claim is compare-and-set. A legacy `Staff` placeholder can be taken or released, and a God-Admin can release any live claim. That release is audited. The portal-link text is God-Admin only, uses one fixed template (custom bodies are ignored), and will not text the same intake again within 15 minutes.
- **Public endpoint manifest (`docs/runbooks/public-endpoints-security-manifest.md`):** Documents `GET /api/public/county-pulse` as an unauthenticated aggregate route with the small-count, rate-limit, and CORS gates. OSINT contract tests follow the `sl-osint.js?v=18` cache bump already in `dashboard/index.html`.
- **`/g/{token}` and `/track/{session_id}`:** Geo tokens must match the urlsafe alphabet before they are embedded. The post-capture redirect and Trape lure URLs are HTTPS Shamrock hosts only, so neither path is an open redirect.
- **Voice paperwork (`email-paperwork`, arrest enrichment):** The voice email tool calls `create_shannon_docuseal_packet(..., skip_bond_binding=True)` and does not email or text unless the packet is `pending_staff_match`. A defendant email that matches the indemnitor is refused. Arrest enrichment attaches a row only when exactly one state-scoped booking or name matches, and does not invent a Lee county, a `$0` bond, or a caller-supplied POA on the unbound packet. Voice texts that contain a non-allowlisted link are not sent.

### Tests
- Extended `tests/test_batch1_cache_and_ecosystem_health.py`, `tests/test_batch2_triage_attribution_pulse.py`, `tests/test_tracking_links.py`, `tests/test_shannon_voice_tools_migration.py`, `tests/test_staff_lead_alerts.py`, and `tests/test_agent_scope_rbac.py`.

## [Unreleased] — 2026-12-10 (Batch 2: Live Inbound Triage, Referral Revenue ROI & Zero-PII County Pulse API)

### Added
- **Unified Live Inbound Triage Queue (`dashboard/routers/inbound_triage.py`, `dashboard/sl-triage.js`, `dashboard/index.html`):** Added Command Center panel surfacing active inbound leads across all referral sources (Website Wizard, Contact Form, PIN Portal, Voice AI, Telegram, Walk-In) with live SLA timers, 1-click Claim/Release (`POST /api/triage/{id}/claim`), and 1-click BlueBubbles Paperwork Portal link dispatch (`POST /api/triage/{id}/send-portal-link`). Zero new MongoDB collections.
- **Closed-Loop Revenue by Referral Channel (`dashboard/services/attribution_analytics.py`, `dashboard/sl-analytics.js`, `dashboard/index.html`):** Added `by_referral_source` to `GET /api/analytics/attribution-roi` and rendered the Referral Channel Revenue table in Analytics so written bonds, conversion %, and collected premium are tracked per intake channel alongside UTM campaigns and landing counties.
- **Zero-PII Public Live County Pulse API (`dashboard/routers/public_county_pulse.py`, `dashboard/auth/pin_middleware.py`):** Added 5-minute cached public aggregate endpoints `GET /api/public/county-pulse` and `GET /api/public/county-pulse/{county}` (CORS-enabled for `www.shamrockbailbonds.biz`, strictly zero PII) returning 24h/7d booking counts, rounded median/percentile bond ranges, and verified FL jail/courthouse/First Appearance schedules.

### Tests
- `tests/test_batch2_triage_attribution_pulse.py` (registered in `.github/workflows/ci.yml`).

## [Unreleased] — 2026-12-10 (Batch 1: Auto JS/CSS Cache-Busting & Top-Bar Ecosystem Health Strip)

### Added
- **Automatic content-hash cache-busting (`dashboard/services/asset_stamping.py`, `dashboard/main.py`):** Every root-relative first-party `.js` and `.css` tag in `dashboard/index.html` is automatically stamped with `?v=<sha256[:10]>` when served at `/` or `/index.html` (with `Cache-Control: no-cache, no-store, must-revalidate` on the HTML shell), eliminating stale-UI browser cache issues across all 62+ dashboard modules under Nginx's 24h `immutable` static policy.
- **Top-bar Ecosystem Health Strip + 1-Click Outbox Replay (`dashboard/routers/shannon_health.py`, `dashboard/sl-ecosystem-health.js`, `dashboard/index.html`):** Added `GET /api/ops/ecosystem-strip` (15s cached 4-bridge check: BlueBubbles, DocuSeal, Voice AI, and zero-PII `intake_fanout_outbox` counts/items) and `POST /api/ops/outbox/replay` (1-click replay of failed/retrying/dead fan-out deliveries), surfaced as a compact 4-dot header pill and slide-down drawer.

### Tests
- `tests/test_batch1_cache_and_ecosystem_health.py` (registered in `.github/workflows/ci.yml`).

## [Unreleased] — 2026-12-10 (Fix Tracking Link 404s on /track/ and /g/)

### Fixed
- **Staff Lead & Action Alert UI cache-busting & feedback (`dashboard/index.html`, `dashboard/sl-staff.js`):** Bumped `sl-staff.js?v=1` → `?v=2` (and `sl-osint.js?v=17` → `?v=18`) to bypass Nginx's 24h `immutable` browser cache so the Lead & Action Alert buttons load and execute immediately, and added busy states + inline delivery channel status next to the buttons.
- **OSINT Generate Tracking Link (`/track/{session_id}`, `dashboard/main.py`, `dashboard/services/osint_service.py`, `dashboard/index.html`, `dashboard/sl-osint.js`):** Replaced the 3 dead legacy Wix lure templates (`/court-notice`, `/client-portal`, `/verify-checkin`, all returning 404) with live `HTTP 200` Shamrock pages (`https://www.shamrockbailbonds.biz/portal-defendant`, `https://paperwork.shamrockbailbonds.biz/`, and `https://www.shamrockbailbonds.biz/portal-landing`). Added `normalize_trape_lure_url` in both session creation and `/track/{session_id}` redirect so previously generated & texted tracking links also remap cleanly to live 200 OK pages instead of 404.
- **Geo-tracking public links (`dashboard/routers/geo.py`):** Moved `GET /g/{token}` and `POST /g/{token}/ping` onto root `geo_public_bp` (previously double-mounted under `/api/g/{token}` causing 404 on `/g/{token}`), fixed `await JSONResponse(html)` crash to `HTMLResponse`, replaced Flask `request.remote_addr` with `request.client.host`, and fixed double-prefixed `/api/api/geo/pings/{booking_number}` to `/api/geo/pings/{booking_number}`.

### Tests
- `tests/test_tracking_links.py` (registered in `.github/workflows/ci.yml`).

## [Unreleased] — 2026-12-10 (Complete FastAPI Migration of All ElevenLabs Voice Tools)

### Added
- **Migrated remaining 9 ElevenLabs voice tools off GAS onto Hetzner FastAPI (`dashboard/routers/shannon_voice_tools.py`, `dashboard/routers/paperwork.py`, `dashboard/services/staff_lead_alerts.py`):** Added `/api/paperwork/shannon/transfer-to-bondsman` (live Twilio parallel-ring transfer + loop guard + immediate `9365`/`7008`/`0178` staff alert), `/check-client-account` (live MongoDB active bonds, court reminders, payment plans, payments, discharge status with non-PII redaction & disambiguation), `/save-paperwork-answers` (incremental non-wiping `paperwork_packets` + `intake_queue` upsert), `/email-paperwork` (shared `create_shannon_docuseal_packet` + Gmail API send + bounded 8s BlueBubbles text + staff alert, blocking jail domains), `/schedule-office-visit`, `/send-payment-link`, `/send-directions`, `/send-sms`, and `/caller-history` (MongoDB + Mem0). Zero new MongoDB collections added.
- **Extended `scripts/upgrade_elevenlabs_agents.py`:** `--switch-tools-to-fastapi` now probes the deployed FastAPI endpoints live and switches all 13 active workspace tools off GAS/Netlify relays; added `--prune-duplicate-tools` to safely delete unreferenced retired/duplicate workspace tools (`send_paperwork`, duplicate `notify_bondsman`, duplicate `schedule_callback`).
- **Explicit `skip_bond_binding=True` + `pending_staff_match` on `/paperwork/shannon/email` wrapper (`dashboard/routers/paperwork.py`):** Preserves the Shannon voice exception contract alongside the shared `create_shannon_docuseal_packet` helper.
- **CRM Settings card for Staff Lead & Action Alert Phones (`dashboard/index.html`, `dashboard/sl-staff.js`):** Added `#staffLeadAlertPhones` editor and 1-click live test button under the God-Admin Staff tab wired directly to `/api/notifications/staff-alert-phones` and `/api/notifications/staff-alert-test`.

### Tests
- `tests/test_shannon_voice_tools_migration.py` (registered in `.github/workflows/ci.yml`).

## [Unreleased] — 2026-12-09 (Unified Staff Lead Alerts & ElevenLabs Voice Hardening)

### Added
- **Unified staff lead & action alert service (`dashboard/services/staff_lead_alerts.py`, `dashboard/routers/notifications.py`):** Delivers immediate BlueBubbles iMessage/SMS alerts (with automatic Twilio SMS fallback exclusively for internal staff numbers when BlueBubbles is unavailable) to `+12397849365`, `+12393197008`, and `+12399550178` by default (configurable via Mongo `system_config` `staff_lead_alert_phones` or `STAFF_LEAD_ALERT_PHONES`, with `/api/notifications/staff-alert-phones` and `/api/notifications/staff-alert-test` God-Admin routes).
- **Durable `staff_sms` target in `dashboard/services/intake_fanout.py`:** Every intake saved via `/api/webhooks/wix-intake`, `/api/intake/submit`, or PIN Portal deferred intake now fans out idempotently with retry-with-backoff to Sheets, Slack, AND staff phones.
- **Fast direct FastAPI voice tool endpoints (`dashboard/routers/shannon_voice_lookup.py`):** Added `/api/paperwork/shannon/calculate-premium`, `/notify-bondsman`, `/schedule-callback`, `/create-intake`, and `/post-call` to eliminate GAS cold-start 502/504 timeouts on live calls.
- **Live ElevenLabs upgrade script (`scripts/upgrade_elevenlabs_agents.py`):** Upgrades Sofia, Brendan, and Eric to `ulaw_8000` / `scribe_realtime` / `turn_v3` / `45s` silence timeout, fixes Sofia's broken workflow edges and English-contaminated prompts, and supports safe post-deploy tool switching to FastAPI.

### Fixed
- **PIN Portal, ID Uploads, DocuSeal Completion & Payments (`dashboard/routers/pin_portal.py`, `dashboard/routers/shannon_id.py`, `dashboard/services/docuseal_completion.py`, `dashboard/routers/webhooks.py`):** Wired deferred portal intakes, self-serve/handoff submissions, kiosk & portal ID uploads, voice ID uploads, DocuSeal completions, approved payments, and Wix Contact Form inquiries (`wix_contact`) into `intake_fanout` / deduplicated `staff_lead_alerts`. Bounded `shannon_request_id_photo` BlueBubbles wait to 8s so ElevenLabs never hits HTTP 504.
- **Spanish accent folding & existing paperwork awareness (`dashboard/routers/shannon_voice_lookup.py`):** Fold Unicode accents (`NFKD`), handle Hispanic double-surname fallback lookups, query `intake_queue` and `paperwork_packets` (non-PII) so voice agents know when documentation is already on file, and distinguish unpublished county bond amounts from explicit no-bond holds.

### Tests
- `tests/test_staff_lead_alerts.py` (registered in CI), updated `tests/test_intake_fanout.py`, and updated `tests/test_workflow_endpoints.py` (`test_saved_intake_reaches_sheets_and_slack_fakes`) for the `staff_sms` fan-out target and contact/portal Slack labels.

## [Unreleased] — 2026-12-08 (Orange court location)

### Fixed
- **Orange stores the published BestJail `CourtLocation`.** `scrapers/counties/orange.py` `parse_charges()` reads `CourtLocation` with the existing whitespace collapse and stores it on each `charge_details` row as `court_location`. Booking `Court_Location` is the distinct non-blank values in source order, joined with ` | `. Blank, null, and a missing key stay `""`. A published `0` stays `0`. `CourtLocation` is not a drift key (`Charge` and `BondAmount` still are). `Charges`, `Bond_Amount`, per-charge `bond_amount`, `Case_Number`, the source `bookingNumber`, DOB, and status are unchanged. `CaseSequence`, `Note`, and `CaseStatusAdd` are not stored. Health stays `unverified` (matrix `candidate_productive`). No promotion to `verified_public`.

### Tests
- `tests/test_fl_orange_court_location.py` (on the CI list) loads synthetic `tests/fixtures/fl_orange_court_location.json`.

## [Unreleased] — 2026-12-09 (OSINT worker dependency isolation)

### Fixed
- **OSINT worker dependencies (`osint-worker/Dockerfile`, `osint-worker/requirements.txt`, `osint-worker/runners.py`):** Maigret 0.6.7, GHunt 2.3.4, Selenium 4.54.0 (Tookie), SpiderFoot, and Blackbird each install into their own virtualenv. The application interpreter no longer mixes `lxml` 4.9 with Maigret's `lxml>=6`, GHunt's `httpx<0.28`, or Selenium's `certifi`/`urllib3` pins. `pip check` on the app interpreter, and on the Maigret, GHunt, and Tookie/Selenium venvs, fails the image when it is not clean. `ghunt` and `maigret` stay on `PATH`. GHunt login runs inside the GHunt venv and still writes `creds.m` under the worker home. Tookie, SpiderFoot, and Blackbird launch with their own Pythons.

### Tests
- `tests/test_osint_worker_deps.py` (registered in CI). The `osint-worker-deps` CI job installs the app requirements and the three isolated tool sets and runs `pip check`.

## [Unreleased] — 2026-12-09 (Ignorant subprocess)

### Changed
- **Ignorant 1.2 (`osint-worker/runners.py`, `osint-worker/Dockerfile`, `osint-worker/requirements.txt`):** Phone registration checks run as the `ignorant` console script. The worker does not import the library. An explicit platform list that matches none of Instagram, Snapchat, or Amazon stops before the process starts. Snapchat's rate-limit flag stays ignored. The printed number is not stored.

### Fixed
- **Sightings map (`dashboard/sl-osint.js`, `dashboard/services/osint_sightings.py`, `osint-worker/identity_sweep.py`):** Address-only leads stay off the map. A null latitude is not treated as zero. ExifTool times such as `2026:12:07 14:22:10` are stored and filtered as `2026-12-07`.
- **Phone recon identity (`dashboard/sl-osint.js`, `dashboard/models/osint.py`, `osint-worker/main.py`):** An indemnitor number loaded from the skip batch keeps `subject_type` and `role` through the recon result. Location Lure does not relabel that person as the defendant.

### Notes
- **WhatsMyName (`docs/osint/SWEEP_LICENSES.md`):** Upstream was archived on 9 Nov 2026. The pin stays at commit `abcb19d6809f0e963e353819c571133b45b6a106`.

### Tests
- `tests/test_osint_ignorant_subprocess.py` (registered in CI). Fixture stdout only. No live network.

## [Unreleased] — 2026-12-08 (OSINT username sweep, PhoneInfoga process, sightings map)

### Added
- **Username and email sweep (`osint-worker/identity_sweep.py`, `osint-worker/runners.py`, `dashboard/sl-osint.js`):** WhatsMyName dataset checks (pinned commit `abcb19d`, CC BY-SA 4.0, Shamrock checker, not copied tool code) run beside Maigret. Holehe 1.61 runs only as the `holehe` console script (GPL-3, not imported). Site rows carry status, confidence, sources, and a false-positive flag when markers or engines disagree. The OSINT account tab filters, sorts, exports CSV, and pivots. Timeouts and a concurrency cap fail closed.
- **PhoneInfoga 2.11.0 (`osint-worker/phoneinfoga_cli.py`, `osint-worker/phone_intel.py`):** The pinned GPL-3 binary is a separate process. Carrier, line type, number format, and footprint/reputation links merge into the existing Phone Intel card. A conflicting carrier is kept beside the offline parse and does not replace it. No call or SMS.
- **Sightings map (`dashboard/services/osint_sightings.py`, `GET /api/osint/sightings`):** Photo GPS and coordinate-bearing posts plot on the existing Leaflet map with source, time, and confidence. Date and source filters drop undated points inside a date window. Area-code guesses stay off unless requested. Points are stamped to defendant or indemnitor and are not mixed. The view is admin-only and audited without coordinates. Results are labeled unverified leads, not a consumer report.

### Infra
- The OSINT worker image needs a rebuild so it downloads PhoneInfoga 2.11.0 and the pinned WhatsMyName file. `docker-compose` and deploy workflows were not changed.

### Tests
- `tests/test_osint_identity_sweep.py`, `tests/test_osint_phoneinfoga_merge.py`, `tests/test_osint_sightings_map.py` (registered in CI). Fixtures only. No live network.

## [Unreleased] — 2026-12-08 (OSINT suite gap fixes)

### Fixed
- **Skip-batch phone loader (`dashboard/services/osint_service.py`, `dashboard/sl-osint.js`):** `GET /api/osint/phone/skip-batch` queries forfeited, alert, monitoring, then active bonds in that order, and keeps paging each status until the cap is filled with unique usable numbers or that status is exhausted. Duplicate or unusable numbers no longer hide an older distinct number. Indemnitor phones are their own rows and keep the indemnitor id, not the defendant's. Quick-load search that matches an indemnitor name or phone returns an indemnitor record (own name, phone, and id) and does not copy the defendant's email, handles, or plate onto that hit.
- **Phone recon errors (`dashboard/routers/osint_api.py`, `dashboard/services/osint_service.py`, `osint-worker/main.py`, `osint-worker/runners.py`):** Worker failures return a fixed message. Exception text and response bodies, which can contain the number under test, are not copied into the API response or the worker error field.
- **Hudson Rock payload (`osint-worker/phone_intel.py`):** Infostealer hits keep compromise date and operating system only. Computer names, malware paths, and stolen logins/passwords are dropped before the result reaches the dashboard.
- **Ignorant platform filter (`osint-worker/runners.py`):** An explicit platform list that matches nothing no longer falls through and runs every module.
- **OSINT result actions (`dashboard/sl-osint.js`):** Pivot, open, copy, Trape, and iMessage buttons no longer build inline `onclick` handlers from names, phones, or URLs.
- **Duplicate worker route (`osint-worker/main.py`):** Removed the second identical `POST /v2/phone/batch` registration.
- **DocuSeal void steps (`.agent/workflows/human-in-the-loop-safeguards.md`):** The void checklist no longer tells agents to call the retired SignNow API.
- **Arrest heatmap (`dashboard/sl-analytics-apex.js`, `dashboard/routers/analytics.py`):** County names are no longer cut to 10 characters, counts above 99 stay in the high color band, and the heatmap day window is bounded to 1–366.

### Tests
- Extended `tests/test_osint_phone_intel.py` and `tests/test_crm_dashboard_polish.py`.

## [Unreleased] — 2026-12-08 (Unified Passive Phone Intelligence Suite — PhoneInfoga, Ignorant, phonsint, SearchPhone, PhoneIntel & SpiderFoot)

### Added
- **Unified Passive Phone Intelligence Engine (`osint-worker/phone_intel.py`, `osint-worker/runners.py`, `osint-worker/main.py`, `osint-worker/Dockerfile`):**
  - Consolidated the ethical public-data capabilities of **PhoneInfoga** (E.164/RFC3966/national parsing, validation, region, carrier, line type, timezones, and 5-category multi-format Google/DuckDuckGo/Bing/Directory dorks), **PhoneIntel** (VoIP/burner flight-risk heuristics, Tellows/SpamCalls community reputation, OpenStreetMap Nominatim area-code geocoding, and batch processing), **SearchPhone** (Reddit public mentions, GitHub public code/issues mentions, Hudson Rock Cavalier infostealer exposure, plus optional Veriphone/Numverify carrier & SerpAPI live web search), and **phonsint** (silent passive recon with zero SMS/2FA alerts).
  - Upgraded `run_ignorant(phone, *, platforms=...)` for selectable platform toggles (`instagram`, `snapchat`, `amazon`), registered `phone_intel` as the 14th live worker engine with Dockerfile build-time verification, and added `POST /v2/phone/batch` (1–25 phone numbers with concurrency control and optional Ignorant + SpiderFoot correlation).
- **Dashboard Phone Intelligence Backend (`dashboard/models/osint.py`, `dashboard/services/osint_service.py`, `dashboard/services/osint_report.py`, `dashboard/routers/osint_api.py`):**
  - Added `EngineType.phone_intel`, `ignorant_platforms` & `phone_intel_options` on `OSINTCliOptions`, auto-inclusion of `phone_intel` when `phone` is supplied in `run_scan`, admin-gated `GET /api/osint/phone/skip-batch` (prioritized `forfeited`/`alert`/`monitoring`/`active` bond phones), and admin-gated `POST /api/osint/phone/recon` with PII-free audit logging.
- **Zero-Coding Phone Intelligence Suite UI (`dashboard/index.html`, `dashboard/sl-osint.css`, `dashboard/sl-osint.js`):**
  - Added the 5th accessible OSINT subtab **`📞 Phone Intel Suite`** featuring Single vs Batch (≤25) mode, **1-Click Load Active / Forfeited Bond Phones**, `.txt`/`.csv` upload, 3 presets (`Standard Silent Recon`, `Burner / VoIP Audit`, `Full Max Recon (+SpiderFoot)`), 10 clickable intelligence-source checkboxes, Ignorant platform toggle pills, an interactive **Leaflet OpenStreetMap** plotting approximate area-code regions by burner-risk color, 5-category 1-click dork launch pills, 1-click **Send to Trape Lure**, and CSV (formula-injection neutralized + `slRedactKeys`-redacted) + JSON (`slRedactKeys`-redacted) case-file export.

### Tests
- `tests/test_osint_phone_intel.py` (registered in CI).

## [Unreleased] — 2026-12-08 (OSINT Skip-Trace Workstation Overhaul & Clickable CLI Studio)

### Added
- **Tactical OSINT Workstation Overhaul (`dashboard/index.html`, `dashboard/sl-osint.css`, `dashboard/sl-osint.js`):**
  - Redesigned the OSINT tab into a guided, zero-tech-barrier **Skip-Trace Studio** & **Package Launcher** with Shamrock Obsidian/Emerald glass styling (`Space Grotesk` + `JetBrains Mono`), accessible `role="tablist"` navigation, and animated spinner loading states.
  - Added **1-Click Quick-Load Skip / Active Bond** search (`GET /api/osint/subject-lookup`) that pulls any active bond (prioritizing `forfeited` / `alert` / `monitoring`), defendant, or indemnitor directly into both the Skip-Trace Studio and Trape Location Lure.
  - Turned every terminal/CLI capability into clickable buttons & toggles: **3-tier Speed/Depth Presets** (`⚡ Fast`, `🎯 Standard`, `🔥 Deep Recovery`), **Maigret** site count (`80`/`250`/`500`/`800`/`All Sites`) & timeout (`8s`/`12s`/`20s`), **Tookie-OSINT** `-W` deep web-scrape & threads (`10`/`15`/`25`), **Sherlock** timeout & `--nsfw`, **Blackbird** NSFW toggle, **Holehe** Quick 35 vs All 120+ sites, **SpiderFoot** Passive vs Full Graph, plus live terminal command preview with **📋 Copy CLI**.
  - Added **Package Launcher** category filters (`Username`, `Email`, `Phone`, `Plate`, `Photo & Location`) with a direct **`▶ Run Tool`** button on every package card, pre-filling clues from the loaded skip and rendering human-readable account/entity/EXIF results with 1-click Pivot buttons.
- **Typed CLI Options & Subject Lookup Backend (`dashboard/models/osint.py`, `dashboard/routers/osint_api.py`, `dashboard/services/osint_service.py`, `osint-worker/main.py`, `osint-worker/runners.py`):**
  - Added bounded `OSINTCliOptions` / `ScanCliOptions` schemas and forwarded clickable CLI flags safely to `run_maigret`, `run_tookie`, `run_sherlock`, `run_blackbird`, `run_holehe`, and `run_spiderfoot`.

### Tests
- `tests/test_osint_workstation_overhaul.py` (registered in CI).

## [Unreleased] — 2026-12-07 (OSINT ExifTool Image Upload)

### Added
- **Direct image upload for ExifTool across OSINT Workstation (`dashboard/index.html`, `dashboard/sl-osint.js`, `dashboard/sl-osint.css`, `dashboard/routers/osint_api.py`, `dashboard/models/osint.py`, `dashboard/services/osint_service.py`, `osint-worker/main.py`, `osint-worker/runners.py`):**
  - Added an accessible click-to-browse / drag-and-drop image uploader (JPG, PNG, HEIC, WebP, TIFF, RAW, PDF, MP4/MOV up to 20 MB, with thumbnail preview and URL fallback) that appears in **Single-Engine Quick Test** whenever **ExifTool** is selected, plus matching upload controls in **Geo & Media EXIF** and **Multi-Engine Scanner**.
  - Added admin-gated multipart endpoint `POST /api/osint/scan/upload` forwarding transient image bytes to `osint-worker` `/v2/scan` (`image_b64` + sanitized `image_filename`) without persisting raw image payloads in MongoDB `osint_scans`.
  - Enriched `osint-worker` `run_exiftool` and `execute_scan_v2` to accept uploaded bytes with safe temp-file suffixes, block private/loopback/internal-host SSRF on image URLs, cap `raw_outputs.exiftool` to 250 tags / 500-char values for MongoDB M0 safety, fail closed on ExifTool `Error` objects, strip internal worker paths, surface structured camera/timestamp/software/GPS/reverse-geocoded address/tag tables in `tool_results.exiftool` and `entities`, assert `exiftool` availability in `osint-worker/Dockerfile`, and render a formatted EXIF report card with Google Maps link in the dashboard UI.
  - Made `SLOSINT._bindUI()` idempotent across repeated sidebar tab switches, enabled document-level clipboard image paste (`Cmd+V` / `Ctrl+V`) while the OSINT tab is active, cleared file `<input>` values after selection so re-uploading works reliably, wired `#osintGeoPointsList` on the **Geo & Media EXIF** subtab to display aggregated GPS points across scans, included uploaded photo filenames in `build_osint_report`, and fixed `analyzeExifUrl()` sending `image_url` instead of `email` for URL-based EXIF checks.

### Tests
- `tests/test_osint_exif_upload.py` (registered in CI).

## [Unreleased] — 2026-12-07 (Super CRM dashboard polish)

### Fixed
- **Eliminated synthetic heatmap values & duplicate analytics fetches (`dashboard/sl-analytics-apex.js`, `dashboard/sl-analytics.js`):** Replaced `Math.random()` in `_renderHeatmap` with real county × time-of-day counts from `GET /api/analytics/heatmap?days=...`, synced ApexCharts with `SLAnalytics.load(_currentDays)` without duplicate button hooks, checked `r.ok` before `.json()`, and escaped `surety` / `county` cells with `esc()`.
- **UI/UX refinements (`dashboard/index.html`, `dashboard/sl-intake.js`, `dashboard/sl-active-bonds.js`, `dashboard/sl-health.js`):** Removed the conflicting `display:flex` on `#notifBadge`, aligned the default Revenue Intelligence button with `30d`, switched Revenue KPI grids to responsive `auto-fit`, added the Bond Desk `#intakeAttrFilter` dropdown (`All Channels` / `Attributed (UTM)` / `Paid Clicks`), guarded filter `Enter` handlers for IME composition, replaced bare `Loading…` labels with `.spinner-sm`, updated stale `'from SignNow'` Drive toast text, and bumped script cache-busters.

### Tests
- `tests/test_crm_dashboard_polish.py` (registered in CI).

## [Unreleased] — 2026-12-07 (Attribution ROI, Offline Ad Conversion Export & Client Error Monitoring)

### Added
- **Super CRM Attribution UI & ROI Dashboard (`dashboard/routers/intake.py`, `dashboard/sl-intake.js`, `dashboard/services/attribution_analytics.py`, `dashboard/routers/analytics.py`, `dashboard/sl-analytics.js`, `dashboard/index.html`):** Preserves `landing` across `/api/intake/queue`, `/process`, and `/promote` → `active_bonds`, surfaces non-PII UTM/county/click-ID badges on queue cards and intake detail modals, and adds staff-authenticated `GET /api/analytics/attribution-roi` and `GET /api/analytics/offline-conversions` (JSON, Google Ads CSV with formula-injection neutralization, and Meta Offline Conversions CSV).
- **Zero-PII Client-Side Error Monitoring (`dashboard/services/client_error_monitor.py`, `dashboard/routers/pin_portal.py`, `docs/runbooks/public-endpoints-security-manifest.md`):** Adds origin-allowlisted, 4 KB-capped, rate-limited `OPTIONS`/`POST /api/portal/client-error` writing sanitized events to `error_log` with 15-minute throttled Slack alerts, staff summary `GET /api/analytics/client-errors`, and fail-silent JS beacons on `paperwork.shamrockbailbonds.biz`.

### Tests
- `tests/test_attribution_roi_and_conversions.py` and `tests/test_client_error_beacon.py` (registered in CI).

## [Unreleased] — 2026-12-07 (Agent documentation alignment)

### Changed
- Aligned `AGENTS.md`, `GEMINI.md`, `.github/copilot-instructions.md`, `STATUS.md`, `docs/ECOSYSTEM_PROD_CHECKLIST.md`, and active `.agent/` skills/workflows (`shamrock-systems-bridge`, `shamrock-persona-enforcer`, `surety-compliance-auditor`, `strict-validation-gatekeeper`, `human-in-the-loop-safeguards`) with December 2026 production reality (DocuSeal-only e-sign, 362 multi-state scraper scopes + fail-closed Manatee/Sarasota Mac relay, GAS `@517`, direct Shannon ID endpoints, PIN portal BlueBubbles-only OTP, UTM attribution pipeline, and CI changelog/tenancy/verbatim-charge invariants).

## [Unreleased] — 2026-12-07 (Wix + Paperwork attribution ingestion)

### Added
- **End-to-end non-PII UTM, click-ID, and landing-context capture** in `dashboard/services/wix_wizard_adapter.py` (`extract_landing`), `dashboard/routers/webhooks.py` (`/api/webhooks/wix-intake` wizard and flat payloads + `new_intake` event fields), and `dashboard/routers/pin_portal.py` (`sl_portal_attribution` session capture, `/api/portal/send-pin`, and deferred `intake_queue.landing` persistence).

### Tests
- `tests/test_attribution_intake.py` covers `extract_landing`, `/api/webhooks/wix-intake` wizard and legacy flat attribution storage, `/api/portal/send-pin` attribution sanitization, deferred `intake_queue` persistence, and `/api/portal/portal-ui` `sl_portal_attribution` JS presence.

## [Unreleased] — 2026-12-04 (Miami-Dade statute codes)

### Fixed
- **Miami-Dade stores the published statute codes.** The ArcGIS jail layer publishes `ChargeCode1`, `ChargeCode2` and `ChargeCode3` beside `Charge1`, `Code2` and `Charge3`. `scrapers/counties/miami_dade.py` now requests those code fields and stores each one on `charge_details.statute`. `Charges` stays the description text, so the no-DOB fallback key does not change. A blank code stays `""`. A published `0` stays `0`. A code with no description is kept and does not invent a charge title. Address, city and ZIP stay off the query. `Booking_Number`, `Bond_Amount` and `Status` stay `""` because the layer does not publish them. Health stays `unverified`.

### Tests
- `tests/test_fl_miami_dade_charge_codes.py` (on the CI list) loads `tests/fixtures/fl_miami_dade_charge_codes.json`, a synthetic feature list, and checks the codes, a published `0`, a code with no description, the unchanged fallback key, and a same-person merge.

## [Unreleased] — 2026-12-02 (Direct Hetzner FastAPI endpoints for ElevenLabs ID photo capture)

### Added
- **Eliminated GAS cold-start retries on `request_id_photo` and `check_id_upload`.** `dashboard/routers/shannon_id.py` adds `POST /api/paperwork/shannon/request-id-photo` (mints the 48h ID-upload token directly in MongoDB and texts the link over Tailscale BlueBubbles, blocking `727-295-2245` and jail email domains) and updates `POST /api/paperwork/shannon/id-status` to accept `ELEVENLABS_TOOL_SECRET` and return ElevenLabs-native `status`/`case_reference`/`message` fields alongside existing GAS fields.

### Tests
- `tests/test_shannon_id_direct.py` (registered in CI) verifies fail-closed auth, CallSid rewriting, BlueBubbles link dispatch, jail-email / `727` blocking, and direct `id-status` responses.

## [Unreleased] — 2026-12-02 (Manatee booking detail DOB and bond)

### Fixed
- **Manatee detail pages can supply DOB and per-charge bonds.** `parse_booking_detail` reads Date of Birth from the Personal Information card's `value` attribute and `Bond Amt.` from the desktop `table#bookings-table` charge table. The mobile clone is ignored. A blank bond stays `""` and a published 0 is kept. `Bond_Amount` is never a sum. `In Custody (Hold)` still uses `parse_released`. A missing detail header raises `ParseDriftError`. A detail table with headers but no charge rows leaves the roster charges in place. Records that already have `extra.bond_published` are left out of the first-appearance watcher, so one charge is not stored as the booking total. The Mac relay detail walk uses those values when the relay is configured, at 0.4 seconds or slower and at most 200 pages per run. With no detail fetcher, the listing record is unchanged. Manatee stays `fail_closed`.

### Tests
- `tests/test_fl_manatee_booking_detail.py` (on the CI list) covers published bonds, a blank bond, a published 0, the ignored mobile table, header drift, the pause and cap, and a relay fetch versus fail closed.

## [Unreleased] — 2026-12-02 (Sarasota div Date of Birth)

### Fixed
- **Sarasota detail pages read Date of Birth from the live panel.** `scrapers/counties/sarasota_contract.py` reads `Date of Birth` from `div.col-sm-5.text-right` and the next `div.col-sm-7` inside `section.container div.panel div.row`, after the colon and extra whitespace are removed. The table-row label still works and wins when both are present. A blank or missing label stays empty. The listing-label date is not used. Sarasota stays `fail_closed`.

### Tests
- `tests/test_sarasota_detail_contract.py` (already on the CI list) covers the div layout, a blank value, a missing label, and the table-row path.

## [Unreleased] — 2026-12-02 (Manatee In Custody Hold)

### Fixed
- **Manatee roster accepts the published Released value `In Custody (Hold)`.** `parse_released` treats that phrase as In Custody after case and whitespace normalization, and `status_source` records the published label. Plain `In Custody`, a release date, and blank cells are unchanged. Any other value, including a different parenthetical, still raises `ParseDriftError`. Bond from the listing stays `""`. Manatee stays `fail_closed`.

### Tests
- `tests/test_fl_manatee_released_status.py` (already on the CI list) covers the Hold value, plain In Custody, a date, and an unknown value.

## [Unreleased] — 2026-12-02 (Sarasota detail Date of Birth)

### Fixed
- **Sarasota detail pages store the published Date of Birth.** `scrapers/counties/sarasota_contract.py` maps the `Date of Birth` label onto `ArrestRecord.DOB`. A `MM/DD/YYYY`, `YYYY-MM-DD`, or `MM-DD-YYYY` value is written as `MM/DD/YYYY`, the same way Pinellas normalizes a date of birth. Any other published text is kept. A blank or missing label stays empty, and the listing-label date is not used. Sarasota stays `fail_closed` and `SOURCE_CONTRACT_VALIDATED` stays false.

### Tests
- `tests/test_sarasota_detail_contract.py` (already on the CI list) covers a published date, a blank label, and a missing label.

## [Unreleased] — 2026-11-30 (Mac relay detail pages and Manatee Released Date)

### Fixed
- **Manatee roster header `Released Date`.** `map_headers` now treats `released date` as the released column, after the same case and whitespace normalization as the other aliases. An unknown header still fails closed.
- **Mac relay `/fetch` may request two detail URLs.** Sarasota is only `https://cms.revize.com/revize/apps/sarasota/viewInmate.php?id=` plus digits. Manatee is only `https://manatee-sheriff.revize.com/bookings/` plus the booking-id shape the scraper already uses. Another host, path, extra query parameter, fragment, or `..` is rejected. Token auth, the redacted stderr line, and at least 0.4 seconds between fetches stay. `NaN`, `Infinity`, and any other non-finite `SHAMROCK_MAC_RELAY_MIN_INTERVAL` use 0.4 seconds. When the chosen strategy is the Mac relay, the Sarasota detail walk and the Manatee detail fetch use that URL. Both counties stay `fail_closed`. Sarasota stays keyed on the Court Case Number.

### Tests
- `tests/test_fl_manatee_released_status.py` and `tests/test_jail_access_strategy.py` (already on the CI list).

## [Unreleased] — 2026-11-30 (Full OSI & Palmetto underwriting hydration across voice, chat, and iMessage agents)

### Fixed
- **Voice paperwork creation (`/api/paperwork/shannon/email`) preserves all OSI & Palmetto underwriting fields and enriches live arrest facts.** `dashboard/routers/paperwork.py` previously dropped most fields collected by `save_paperwork_answers` when creating DocuSeal packets. It now preserves and persists full indemnitor, spouse, employment, housing/mortgage, vehicle, parents, references 1–3 (structured or free-text), co-indemnitor, and defendant details, auto-selects Palmetto for non-FL Palmetto states (SC/NC/TN/TX/CT/LA/MS), and enriches unambiguous live MongoDB `arrests` rows when booking facts are missing.
- **Palmetto DocuSeal prefill covers all Template 5/6/7 fields.** `dashboard/services/docuseal_service.py::prefill_values_from_bond` now maps `reference_3_*`, `indemnitor_spouse_dob`, `indemnitor_spouse_email`, `indemnitor_parents_names`, `indemnitor_spouse_parents_address`, `defendant_spouse_employment_address`, `spouse_employment_phone_number`, `defendant_out_on_bail_now`/`defendant_other_surety`, `state_notary`/`county_notary`, and dynamic non-FL `state`/`State`.
- **iMessage AI agent and chat-agent staging support full OSI & Palmetto fields.** `dashboard/routers/agent_brain.py` uses canonical office phone `(239) 332-2245`, DocuSeal-only copy, and extracts full underwriting fields; `dashboard/routers/agent_packet.py` accepts OSI/Palmetto underwriting & co-indemnitor fields.

### Tests
- `tests/test_surety_agent_paperwork_e2e.py` verifies OSI & Palmetto prefill parity, full voice underwriting hydration + automatic non-FL Palmetto routing, Google Drive `Completed Bonds/{OSI|PALMETTO}/` archival routing, and iMessage agent compliance copy.

## [Unreleased] — 2026-11-24 (Live MongoDB inmate & release-guidance lookup for ElevenLabs voice agents)

### Added
- **Live voice inmate, bond, court-date, and release-guidance endpoint (`/api/paperwork/shannon/inmate-status`).** `dashboard/routers/shannon_voice_lookup.py` serves authenticated `GET`/`POST` lookups directly from live MongoDB `arrests`, `active_bonds`, and `court_reminders` so ElevenLabs voice agents (Shannon, Sofia, Eric) answer live custody, bond estimate, First Appearance, special hold (DUI 8-hour, domestic violence, VOP/no-bond), and release-process questions in <150ms without legacy GAS cold-start timeouts. Fails closed on unauthenticated requests and ambiguous multi-defendant matches, redacts Miami-Dade internal keys, and never exposes third-party indemnitor PII.

### Tests
- `tests/test_shannon_voice_lookup.py` verifies fail-closed auth, live custody/bond estimates, DUI/DV hold guidance, released-status honesty, ambiguous-name disambiguation, third-party PII exclusion, and Miami-Dade key redaction.

## [Unreleased] — 2026-11-24 (Shared CourtListener account quota and stable entry IDs)

### Fixed
- **All CourtListener callers coordinate on one virtual-clock account quota.** `build_courtlistener_request_gate`, `_RequestQuota.reserve_paced`, and `_RequestQuota.confirm_dispatch` compute and revalidate future virtual-clock dispatch timestamps atomically in MongoDB (preserving spacing even if an earlier sleeper wakes late, and failing closed whenever shared quota storage is unavailable or delayed-dispatch revalidation fails) so background crons (`federal_bond_risk`, `DocketMonitor`, `court_data_ingestor`) and interactive `/api/court-intel/*` routes (`court_dockets`) share the same per-API-account minute/hour/day limits, propagate downstream `quota_exhausted` / `incomplete_coverage` responses across retry denials, multi-step `get_full_case_dossier`, `lookup_by_docket_number`, `ingest_recent_opinions` / `run_ingestion`, and `_run_court_intel` cron runs (raising on incomplete cycles and returning HTTP `429` on interactive `/api/court-intel/*` routes instead of `200`/`502`).
- **`DocketMonitor` rotates deterministically across active bonds when quota truncates a scan.** `scan_active_bonds` sorts by `_id` ascending, resumes after the last completed bond via a tenant-scoped `docket_monitor_cursor` doc in `federal_bond_risk_state`, and wraps around cleanly when the end of active bonds is reached.
- **Unlinked `rd` search hits wait for complete entry hydration before assigning filing IDs.** `_attach_document` passes `allow_doc_fallback=entries_complete` so temporary `list_docket_entries` outages hold the docket in `pending_slice` instead of minting provisional `doc:<id>` rows that would later withdraw when entry hydration maps the document to `entry:<id>`.

### Tests
- `tests/test_federal_bond_risk.py` verifies cross-caller CourtListener quota sharing and 429 handling across `DocketMonitor` (including rotating batch resumption after quota truncation), `court_data_ingestor` + `cron._run_court_intel` + `POST /api/court-intel/ingest` (covering pre-exhausted, mid-loop multi-state, and mid-state pagination `quota_exhausted` propagation), interactive `court_dockets` endpoints (including retry quota denials, downstream dossier requests, and fail-closed HTTP 429 responses when MongoDB is unavailable), concurrent virtual-clock callers (including delayed wakeup spacing revalidation and fail-closed denial on revalidation errors/CAS exhaustion), and stable `entry:<id>` persistence across transient entry-hydration outages.

## [Unreleased] — 2026-11-24 (Await Motor Future cursors in Lee co-signer discovery)

### Fixed
- **Lee co-signer discovery and unreviewed-candidate retention purge await Motor `Future` cursors.** `dashboard/services/contact_discovery.py` previously guarded `cursor.to_list()` with `asyncio.iscoroutine(rows)`, which is `False` for Motor's `AsyncIOMotorCursor.to_list()` (`_asyncio.Future`), causing live cron runs (`lee_indemnitor_discovery` and `contact_candidate_retention`) to fail with `RuntimeError`. All three call sites (`_find_list`, `run_lee_discovery_batch`, and `purge_unreviewed_candidates`) now use `inspect.isawaitable(rows)`.

### Tests
- `tests/test_lee_indemnitor_discovery.py::test_motor_future_cursors_awaited_in_discovery_and_purge` exercises `asyncio.Future`-returning cursors across `_find_list`, `purge_unreviewed_candidates`, and `run_lee_discovery_batch`.

## [Unreleased] — 2026-11-23 (Federal bond-risk contiguous names, capped slice checkpoints, and query stems)

### Fixed
- **Filing text matching requires one contiguous ordered name.** `"John Doe; Jane Smith"` no longer matches `"John Smith"` across unrelated parties, preventing cross-party auto-links and keeping unnamed actor-sensitive filings as `possible`.
- **Checkpointed search slices stay pinned until every new match in the slice is stored.** When `MAX_ROWS` caps a run or hydration pages through a slice, neither the search checkpoint nor the seed cursor advances past unwritten rows.
- **CourtListener search expands classifier stems and fails cron on auth/rate-limit outages.** `BOND_RISK_QUERY` includes `bond revocation`, `revocation of pretrial release`, and `modify`/`modifying`/`modified` release phrases; `unauthorized` and `rate_limited` stops report `success: false` so cron escalates them.
- **Withdrawn rows retry missed CRM notifications and corrected entries withdraw stale links.** `retry_pending_notifications` runs only after bond-status and court-evidence reconciliation (preventing stale pre-downgrade notifications from replaying) and retries unwritten notifications across all statuses including `withdrawn`; `DocketView.seen_filing_ids` tracks every hydrated entry and RECAP document so corrected filings withdraw stale auto-links; search checkpoints stay held whenever any docket hydration fails.
- **Partial search-source outages escalate instead of passing silently.** When one or two of `r`/`rd`/`d` fail, `run_federal_bond_risk_scan` surfaces the failed sources in `warning`, sets `incomplete_coverage: true`, holds search/hydration checkpoints so no slice is skipped, and `_run_federal_bond_risk` in `dashboard/cron.py` raises on incomplete scans.
- **Match-change audits record numeric confidence.** `_audit_payload` and `_match_state` compute `_match_confidence` (`1.0` dual-confirmed, `0.95` single-confirmed, `0.5` possible, `0.25` ambiguous possible, `0.0` withdrawn) across initial matches, upgrades, downgrades, restorations, and withdrawals.
- **Active bond status is revalidated before storing or notifying any match.** `run_federal_bond_risk_scan` and `_store_decision` re-check `active_bonds` after search/hydration and immediately prior to persistence and alert retries, preventing a bond closed mid-scan from producing a stale auto-link, CRM notification, or Slack alert.
- **Actor-sensitive filings require clause-level defendant attribution, notifications check current revision before inserting, and same-status evidence changes are persisted and audited.** `_actor_event_parties` only confirms `failure_to_appear`/`warrant`/`revocation_of_release`/`modification_of_release` when the actor-sensitive phrase itself identifies the defendant (keeping multi-clause counsel/government filings as `possible`), `_ensure_notification` atomically claims/verifies `(match_status, notification_revision)` on `docket_events` before inserting into `notifications` (rolling back if the revision advanced mid-flight), and `_store_decision` updates and audits `match_evidence_updated` whenever confirmations or confidence change under the same `match_status`.
- **Recent-filing scans use only RECAP search types and durably persist capped or partial slices.** `FEDERAL_SEARCH_TYPES` restricts filing scans to `("r", "rd")` (removing docket-only `type=d` that lacks `entry_date_filed` metadata), and `run_federal_bond_risk_scan` persists unhydrated, failed-hydration, or `MAX_ROWS`-capped seeds into `federal_bond_risk_state` (`pending_slice`) so subsequent scans drain the exact snapshot before advancing or re-running live search cursors.
- **Judge-initial normalization stays restricted to federal `cr`/`mj` docket numbers and failed scheduled scans alert `#alerts`.** `canonical_identifier` preserves trailing alphabetic suffixes on agency identifiers such as `AG-445566-FL` vs `AG-445566-JES`, and `_run_federal_bond_risk` posts an operational Slack alert via `SlackNotifier.notify_alert` before raising on failed, incomplete, or crashed scans.
- **Partial entry-hydration outages preserve existing links and upgrades/restores clear stale downgrade and Slack-claim state.** `run_federal_bond_risk_scan` skips `_withdraw_stale_confirmations` for any docket in `failed_seed_ids`, `_store_decision` clears prior `downgrade_*`/`prior_*` fields and resets `slack_claim`/`slack_claim_at` on upgrade and restore, `_stored_notification` ignores stale downgrade markers when `match_status == "confirmed"`, and `_claim_slack_delivery` releases its claim if the row transitioned mid-claim.
- **Withdrawals bind to monotonic `match_revision` and recheck live bond status.** Every match/evidence transition increments `match_revision` with a compare-and-set filter across `_id`, `match_status`, `notification_revision`, and `match_revision` so stale snapshots cannot withdraw refreshed `confirmed` rows, and `_unlink_inactive_bond_ids` re-verifies live `active_bonds` state immediately before withdrawing so mid-scan reinstatements or transient lookup errors never trigger false unlinks.
- **Candidate-identity refreshes on `possible` rows and removed in-window filings are tracked and reconciled.** `_match_state` includes `candidate_bond_case_id`, `candidate_defendant_id`, and `defendant_name` so candidate relinks on `possible` matches update, re-notify staff, and audit; `DocketView` records `entries_complete`/`entry_window_start` and stored alerts retain `filing_date` so filings deleted or sealed within the active lookback window are withdrawn (`filing_removed_from_docket`) without touching older out-of-window rows.
- **Enabling `SAAS_MULTI_TENANT` preserves existing Shamrock keys while isolating additional tenants.** `_tenant_scope_token()` keeps Shamrock (tenant #1) unprefixed so pre-tenancy backfilled `source_id`, `claim_key`, and state cursor documents remain continuous across the feature-flag transition without triggering duplicate alerts or re-scans, and `_notification_claim_key` avoids double-prefixing scoped `source_id` keys for additional tenants.
- **CourtListener scans pace requests and enforce durable rolling quotas.** `run_federal_bond_risk_scan` defaults to `DEFAULT_PAUSE_S = 12.0` (`<= 5 req/min`), serializes overlapping scans with a tenant-scoped `scan_lease`, and reserves/reconciles rolling requests atomically via `quota_revision` compare-and-set in `federal_bond_risk_state` (`request_quota`) against `25/run`, `50/hr`, and `125/day` limits (deferring remaining seeds cleanly to `pending_slice` or skipping with `quota_exhausted` before hitting CourtListener).
- **Docket party identity matching restricts confirmation to defendant-role parties.** `_hydrate` and `match_client` exclude explicit non-defendant CourtListener roles (`Witness`, `Victim`, `Attorney`, `Plaintiff`, `Surety`) for the docket while keeping missing or ambiguous `party_types` roles as `possible` for staff review.
- **CourtListener request quotas and scan leases share one API-account bucket across tenants and reserve retry attempts before sending.** `_request_quota_id`, `_scan_lease_id`, and `_shared_quota_collection` key durable rate-limit coordination by hashed API credential rather than tenant slug so multiple tenants sharing `COURTLISTENER_API_TOKEN` never bypass shared limits or overlap scans, `CourtListenerClient._request_with_retry` consults its per-attempt `request_gate` prior to each initial or retry attempt on 429, 5xx, `ConnectError`, and `ReadTimeout`, and `_RequestQuota.mark_dispatched` updates reserved slot timestamps to actual HTTP dispatch time after pacing or retry backoff sleeps.

### Tests
- `tests/test_federal_bond_risk.py` covers contiguous ordered name matching, clause-scoped actor attribution, `MAX_ROWS` and `HYDRATE_CEILING` durable `pending_slice` snapshot draining (even when newer live search hits arrive), `("r", "rd")`-only filing searches, tenant-unique `pending_slice` state keys, single-tenant to `SAAS_MULTI_TENANT` key continuity for Shamrock plus isolation for secondary tenants, CourtListener inter-request pacing (`12s` default / `5 req/min`), per-run request budget `pending_slice` draining, atomic CAS `request_quota` reservation/reconciliation, shared per-API-account quota and scan-lease serialization across tenants under `SAAS_MULTI_TENANT`, pre-attempt retry quota reservation across 429/`ReadTimeout`/`503` responses, dispatch-time quota timestamp updates after rolling-window pacing and `Retry-After` sleeps, durable rolling `50/hr` and `125/day` quota deferral, defendant-role party filtering vs non-defendant exclusion and missing/ambiguous `possible` fallback, federal-docket-only judge-suffix normalization, partial hydration and partial search-source outage escalation + checkpoint holds, preserving existing links during partial entry-hydration outages, numeric `confidence` on match audits across all state transitions (including `match_evidence_updated`), candidate-identity refresh notifications/audits on `possible` matches, withdrawal of deleted/sealed in-window filings while preserving out-of-window rows, monotonic `match_revision` CAS rejection of stale withdrawals after evidence updates, live `active_bonds` reinstatement/error rechecks inside `_unlink_inactive_bond_ids`, revision-gated notification inserts/rollbacks, confirmed retry copy after restore/upgrade, immediate Slack claim release across match upgrades, live bond-closure revalidation across mid-scan and persistence-loop race windows, stem query coverage, cron `#alerts` outage notifications and exceptions for `unauthorized`, `rate_limited`, incomplete coverage, and crashes, reconciled-first notification retries, and stale-link withdrawal after entry correction.

## [Unreleased] — 2026-11-23 (Federal bond-risk search phrases and docket numbers)

### Fixed
- **The CourtListener query includes every phrase the classifier matches.** "Bond increased", "bond reduced", "bond set", and "bond revocation" are searched, because the query is built from the same rules that classify a filing.
- **Every trailing judge-initial block is removed from a docket number.** `2:24-cr-00123-JES-NPM` is the same case as `2:24-cr-00123`.

### Tests
- `tests/test_federal_bond_risk.py` covers the classified examples against the search query, and a docket number with two judge-initial suffixes.

## [Unreleased] — 2026-11-23 (Federal bond-risk cron failure, unnamed actor, search cursor)

### Fixed
- **A failed federal scan is not a completed cron cycle.** `search_failed`, a missing index, and a hydration outage raise. Flag off, no token, and maintenance still log and return.
- **An FTA or warrant that names nobody stays possible.** On a one-defendant docket, "Counsel for the government failed to appear" is not auto-linked. A filing that names the defendant, and a case event such as a detention hearing, can still confirm.
- **Hits that share the cutoff date are not skipped.** When the 1,000-hit page stops on one date, the next scan resumes from CourtListener's search cursor.

### Tests
- `tests/test_federal_bond_risk.py` covers a failed scan versus flag-off, an unnamed failure to appear, and two hits on the same cutoff date.

## [Unreleased] — 2026-11-23 (Federal bond-risk audit pull and entry window)

### Fixed
- **Clearing one pending audit does not erase a newer one.** The completed `event_id` is removed with `$pull`. The match update does not replace `audit_pending` or `match_history`.
- **Docket entries are read through the 45-day lookback.** Paging stops when a filing is older than that window. If the safety ceiling is hit while newer filings may remain, that docket is not alerted.

### Tests
- `tests/test_federal_bond_risk.py` covers a stale audit clear that leaves the newer payload, and a warrant past the second entry page.

## [Unreleased] — 2026-11-23 (Federal bond-risk search ceiling and audit claim)

### Fixed
- **A search that hits the 1,000-hit ceiling continues on the next scan.** The oldest filing date becomes the next upper bound, so older warrant and release hits are not left behind the newest 50 pages. If that date cannot move, the scan fails instead of looking complete.
- **A truncated party list does not match.** A truncated entry list is named in the warning, and the entries already read are still used.
- **An audit event is claimed once.** The unique key is `(source, event_id)`, written with one upsert, so two scans cannot insert the same immutable audit.

### Tests
- `tests/test_federal_bond_risk.py` covers the older search window, a ceiling that cannot move, a truncated party list, a truncated entry list, and two audit inserts that share one `event_id`.

## [Unreleased] — 2026-11-23 (Federal bond-risk restore, DOB conflict, Slack claim)

### Fixed
- **A reinstated bond restores its withdrawn alert.** When the filing matches again, the stored row returns to the current confirmed or possible state, with the bond attachment, an audit row, and a Slack post of that restored state.
- **Conflicting held dates of birth cannot confirm through a case number.** The row stays `possible` for staff review.
- **Slack posts the row version the claim acquired.** The claim names the match status and revision. The post uses the document read after that claim, so a downgrade that lands first is not announced as still linked.

### Tests
- `tests/test_federal_bond_risk.py` covers a withdrawn row restored after reinstatement, a date-of-birth conflict with a matching case number, and a Slack post that uses the claimed document.

## [Unreleased] — 2026-11-23 (Federal bond-risk party DOB, audit merge, claim revision)

### Fixed
- **A party's date of birth is read from its docket-specific party type.** The party request asks for `party_types`. `extra_info` on another docket, and the legacy flat party field, do not confirm the client.
- **A later match transition keeps audits that are still unwritten.** The new row merges the previous `audit_pending` list instead of replacing it.
- **Each match transition has its own notification claim.** `possible`, then `confirmed`, then `possible` again produces three staff notifications. A repeat of the same transition still writes one.
- **A possible match is withdrawn when its candidate bond closes.** Exonerated, forfeited, and surrendered bonds are reconciled for both confirmed and possible rows, so a Slack retry does not post the stale review.

### Tests
- `tests/test_federal_bond_risk.py` covers a docket-specific party DOB, an upgrade that keeps an older pending audit, a repeated possible transition, and a possible row whose candidate bond has closed.

## [Unreleased] — 2026-11-23 (Federal bond-risk open bonds, audit retry, full link scan)

### Fixed
- **Reinstated bonds stay in the federal scan.** They are open liabilities. A reinstated case is monitored, and an existing link is not withdrawn just because the status is no longer `active`.
- **A failed match audit is retried.** If `audit_events` insert fails after the docket row is written, the audit payload stays on that row. The next scan writes it.
- **Every stored auto-link is read in `_id` order.** Reconciliation no longer stops at an unsorted 500-row page, so an older confirmed row for a closed bond is still withdrawn and is not posted as current.

### Tests
- `tests/test_federal_bond_risk.py` covers a reinstated bond, an audit insert that fails once, and a closed-bond link past the old 500-row read.

## [Unreleased] — 2026-11-23 (Federal bond-risk audit, entry failures, subjectless filings)

### Fixed
- **Match upgrades, downgrades, and withdrawals write an append-only audit event.** The actor is `system`. The record has the before and after state, the reason, and the filing evidence. `match_history` on the row is not the only copy.
- **A docket-entry outage is not an empty success.** If every docket's entry list fails, the scan returns `success: false` and `skipped: entry_hydration_failed`. A partial failure names those dockets. A failed docket brief is named in the warning.
- **A filing that names nobody is not confirmed on a multi-defendant docket.** It stays `possible`. A filing that names the client can still confirm.
- **Two bonds for the same defendant are one person.** They do not make the match ambiguous. Two different defendants on one filing still do.

### Tests
- `tests/test_federal_bond_risk.py` covers the audit on upgrade and downgrade, an entry-list failure, a subjectless filing beside a named one, and two bonds for one defendant.

## [Unreleased] — 2026-11-23 (Federal bond-risk Slack retry and immutable id)

### Fixed
- **Slack retries wait until this scan has reconciled the link.** A failed earlier post is not repeated as "confirmed" after the same run finds the match is only possible, withdrawn, or no longer an active client. The post uses the updated wording.
- **Updates built from a stored row do not include `_id`.** Mongo rejects an update that tries to change `_id`. Withdrawal and downgrade writes send only mutable fields.

### Tests
- `tests/test_federal_bond_risk.py` covers a failed confirmed Slack post that is retried only after the link is downgraded, and the test collection rejects an update that includes `_id`.

## [Unreleased] — 2026-11-22 (Federal bond-risk downgrade of stale confirmed links)

### Fixed
- **A confirmed link is replaced when later evidence no longer confirms it.** If a later scan finds conflicting court-party dates of birth, the stored row becomes `possible`, `auto_linked` is cleared, and the previous bond attachment is kept on `match_history`. A filing seen again that no longer matches at all is marked `withdrawn` the same way. Staff get a new notification for the downgrade.

### Tests
- `tests/test_federal_bond_risk.py` confirms a link, then downgrades it when the party gains a second date of birth, then withdraws it when that date no longer matches.

## [Unreleased] — 2026-11-22 (Federal bond-risk surnames, tenant cursor, party outages)

### Fixed
- **Multi-part surnames match in either order.** `John De La Cruz` and `De La Cruz, John` share the surname. Particles such as de, la, del, van, and von stay on the surname.
- **The hydration cursor is one document per tenant.** With multi-tenant mode on, the cursor id includes the tenant, so a second agency does not collide on `_id` `seed_cursor`. Alert and notification claim keys are tenant-qualified the same way while that mode is on.
- **A party-list outage is not an empty success.** If every docket's party request fails, the scan returns `success: false` and `skipped: party_hydration_failed`. A partial outage stays successful and names the dockets that failed.

### Tests
- `tests/test_federal_bond_risk.py` covers a particle surname, two tenant cursors, a total party-list failure, and one docket whose party list fails beside a docket that still alerts.

## [Unreleased] — 2026-11-22 (Main CI: review log collection and distinct test DLs)

### Fixed
- **`review_requests_log` is a known tenant-owned collection.** The review harvester from main opened that collection without registering it.
- **The full write-bond golden uses a different driver license for each party.** The paperwork preflight blocks an indemnitor license that matches the defendant. The synthetic packet now keeps those licenses distinct.

## [Unreleased] — 2026-11-22 (Federal bond-risk co-defendant, party DOB, notification claim)

### Fixed
- **Co-defendant captions are hydrated before a name filter.** "United States v. Lead Defendant et al." is no longer dropped because the caption surname is not one of ours. Parties are loaded first, then the client is matched.
- **A matched party with more than one date of birth is not auto-confirmed.** One overlapping date, even with a case number, stays `possible` for staff review.
- **CRM notifications are claimed with one upsert.** A unique `(type, claim_key)` index stops overlapping scans from inserting two Notification Center rows for the same alert and status.
- **Failed Slack posts count toward the ten-post cap.** Both the pending-retry loop and the new-alert loop count a claimed attempt, whether Slack accepts it or not.

### Tests
- `tests/test_federal_bond_risk.py` covers an et al. caption, conflicting party dates of birth, one notification under a duplicate key, and a failed Slack attempt that blocks the next post in the same run.

## [Unreleased] — 2026-11-22 (Federal bond-risk name boundary, hydration, notification, index)

### Fixed
- **An "as to" capture stops at the party name.** "ORDER as to John Smith denying Motion to Modify Conditions of Release" keeps John Smith. A capture that is not an exact docket party falls back to the known party named in that text.
- **Hydration continues past the first 500 seeds.** The scan hydrates the seeds returned by the bounded search, up to a 3,000 ceiling. When seeds remain, the result is marked truncated and the next scan starts at the next docket instead of repeating the same batch.
- **A CRM notification is retried after a partial write.** If the notification insert fails after the docket event is claimed, a later scan writes that notification without a second event.
- **The scan stops when the unique alert index cannot be created or seen.** It does not continue and report a normal empty run.

### Tests
- `tests/test_federal_bond_risk.py` covers the order-title capture, a second scan hydrating the docket left past the ceiling, a notification insert that fails once, and an index that cannot be created.

## [Unreleased] — 2026-11-22 (Federal bond-risk identity paging and search failures)

### Fixed
- **Every related arrest and defendant row is loaded before matching.** The identity query no longer stops at four rows per defendant or lets one prolific defendant consume a shared page. An arrest that was left off that page can no longer hide a conflicting date of birth and allow an auto-link.
- **A CourtListener search that fails on every source is a failed scan.** HTTP 403, 5xx, and malformed JSON now return `success: false` with a warning. An empty successful search is unchanged.

### Tests
- `tests/test_federal_bond_risk.py` covers a conflicting arrest past the old four-row cap, a scan where every search source fails, and a scan where one source fails and another still returns a filing.

## [Unreleased] — 2026-11-22 (Federal bond-risk remaining review findings)

### Fixed
- **Conflicting dates of birth are not a confirmation.** If the bond, defendant, and arrest records do not agree on a date of birth, matching one of those dates to the docket no longer auto-links the client.
- **A top-level RECAP document (`type=rd`) is classified.** The search hit itself is a filing, not only the nested `recap_documents` on a docket hit.
- **Docket parties are paged.** `/parties/` follows `next` until the cursor ends, with a ceiling of 50 pages.
- **An abandoned Slack claim expires after 30 minutes.** A process that dies after claiming a post does not leave `slack_claim` true forever. Pending undelivered rows are still retried on their own, and the claim is taken before that retry. New alerts are still inserted with one upsert on the unique `(source, source_id)` index.

### Tests
- `tests/test_federal_bond_risk.py` covers a conflicting client date of birth, a top-level RECAP hit, a second party page, and a stale Slack claim.

## [Unreleased] — 2026-11-21 (Federal bond-risk party, window, and Slack claim)

### Fixed
- **A filing is tied to the party it names.** Text such as "warrant issued as to Jane Roe" is not auto-linked to another defendant on the same docket who matched separately.
- **Every active bond is considered.** Active, monitoring, and alert bonds are read in `_id` order, one page after another, instead of stopping at the first 200.
- **Search walks the whole 45-day filing window.** Pages continue until the cursor ends or a page is entirely older than the window. Fifty pages is only a safety ceiling.
- **Slack delivery is claimed before a retry.** Overlapping scheduled and manual scans cannot both post the same undelivered alert. Pending `slack_delivered: false` rows are retried on their own, even when that filing is no longer in the search window.

### Tests
- `tests/test_federal_bond_risk.py` covers a named-party filing, bond paging past 200, search pages through the window, and a Slack retry that is claimed once outside the search results.

## [Unreleased] — 2026-11-21 (Federal bond-risk filing identity)

### Fixed
- **New filings on older federal cases are kept.** The scan filters RECAP hits on `entry_date_filed`, the docket-entry date, and no longer drops a docket because `dateFiled` (the day the case was opened) is outside the window. Search asks CourtListener for `entry_date_filed_after`, not the case-initiation `filed_after`. Docket entries are still kept or dropped by their own `date_filed`.
- **A RECAP document and its docket entry are one filing.** The document's docket-entry id, or the entry's nested document id, is the canonical filing id. The same risk phrase no longer creates two CRM rows or two Slack posts.
- **Each alert is claimed with one upsert.** A unique partial index on `(source, source_id)` for `courtlistener_federal_bond_risk` makes a concurrent cron run and manual scan insert one row. The loser does not add a second notification. Slack delivery is still recorded separately: `alert_complete` stays false until Slack accepts the post, and a later cycle retries that post without another CRM row. A full Slack batch no longer skips those retries.

### Tests
- `tests/test_federal_bond_risk.py` covers an old case with a new entry, one alert for a document and its entry, the atomic claim, and a Slack retry after the per-cycle cap.

## [Unreleased] — 2026-11-20 (Federal bond-risk review fixes)

### Fixed
- **A date of birth confirms only the party it belongs to.** On a multi-defendant Florida federal docket, another defendant's date of birth no longer auto-links a name match. That row stays `possible` unless the matching party's own date of birth, or a case or agency number already on file, confirms it. The matching party's own conflicting date of birth still drops the row.
- **Recent filings are read inside a bounded window.** Search walks at most three pages of RECAP and docket results filed inside the last 45 days, ordered by filing date, and docket entries walk at most two pages. 429 responses still back off, detail calls still select fields, and a further `next` URL is not requested.
- **Each filing alerts on its own.** The dedupe key includes the docket entry id or RECAP document id, so two detention hearings on one docket each produce a staff row. The same filing does not alert twice.
- **Slack delivery is part of completion.** The CRM row is written once with `slack_delivered` false. The alert stays incomplete until `SlackNotifier.notify_alert` returns success. A later cycle retries Slack only and does not insert another notification.

### Tests
- `tests/test_federal_bond_risk.py` covers party-linked dates of birth, bounded search and entry pages, distinct filings, and a Slack retry without a second CRM row.

## [Unreleased] — 2026-11-19 (Florida federal bond-risk staff alerts)

### Added
- **Staff alert when an active client has a Florida federal criminal case with a bond-risk event.** `dashboard/services/federal_bond_risk.py` reuses the CourtListener v4 client for FLMD, FLSD, and FLND dockets, docket entries, and RECAP. Events are bond conditions set or changed, a detention hearing, failure to appear, a warrant, or revocation or modification of release.
- **Matching fails closed.** A row is confirmed and auto-linked only when the full name matches and the docket's date of birth matches a date we hold, or a case or agency number we already hold matches the docket. Full name alone is `possible` for staff review and is not auto-linked. A conflicting date of birth, a surname-only caption, or two confirmed clients on the same event is not auto-linked.
- **`FEDERAL_BOND_RISK_ALERTS` is off by default.** While it is off, the scan does not call CourtListener and does not write alerts. With the flag on and `COURTLISTENER_API_TOKEN` unset, the scan skips and `GET /api/docket-monitor/federal-bond-risk` (and the docket-monitor status payload) reports that anonymous v4 search and docket calls are rejected. Calls use field selection, back off on HTTP 429, and do not follow a second page.
- **Staff see the alert in the CRM notification center** (`type: federal_bond_risk`), on the docket monitor feed (LINKED or REVIEW), and on Slack `#alerts` through `SlackNotifier.notify_alert`. Nothing is texted, emailed, or iMessaged.

### Tests
- `tests/test_federal_bond_risk.py` (on the CI list).

## [Unreleased] — 2026-11-21 (Surety confirm: send-state CAS, atomic audit; SSRF redirect tests)

### Fixed
- **A surety confirmation can no longer change a packet that was sent or voided mid-request.** The compare-and-set in `packet_surety_confirm.confirm_packet_surety` now matches on the packet still being editable as well as the previous `surety_id`. The filter requires `voided` not true, no `docuseal_submission_id`, no `docuseal_status`, and a `status` outside sent, delivered, pending_signature, partially_signed, signed, completed, voided, cancelled/canceled, signnow_pending and filed. The read-time check uses the same set. When a DocuSeal send or a void lands between the read and the write, the update matches nothing, the packet is re-read, and the answer is 409 `surety_locked`. A surety race still answers 409 `surety_conflict`. The packet is not changed in either case.
- **A surety change is never written without its audit.** The same `update_one` that sets `surety_id` / `template` now `$push`es the `packet_surety_confirmed` entry (Event_ID, previous and new surety, actor, source, timestamp) onto the packet's `surety_audit` array, so the change and its audit are one atomic single-document write on any MongoDB. When the client supports transactions (replica set / Atlas, checked with `payment_plans._supports_transactions`), the packet update and the `audit_events` row run in one `with_transaction`; if either fails, nothing is saved and the caller gets 503 `surety_confirm_failed`. Without transactions, `audit_events` gets a copy with the same `Event_ID`, and a failed copy is logged. The packet's embedded entry still records the change. The old behavior of succeeding with a warning and no audit is gone. A failed packet update answers 503 `surety_confirm_failed` with nothing written. No new collections, indexes or schema migrations; walk-in auto-OSI (no-op confirm) is unchanged.

### Tests
- `tests/test_packet_surety_confirm.py`: a send, submission, DocuSeal status, sign, completion, delivery, cancel or void that lands between the read and the update answers 409 `surety_locked` and leaves the packet and `audit_events` untouched (agent and walk-in packets); the CAS filter carries the send state; the surety and its audit entry go in one update and share the `audit_events` Event_ID; without transactions, a failed `audit_events` copy still leaves the embedded audit; a failed packet update is 503 with nothing written; with a (fake) transaction client, both writes use the session and commit together, an audit failure rolls back the surety (503), and a send race aborts with 409. `tests/bb_fake_mongo.py` supports `$push` and ignores `session=`.
- `tests/test_agent_packet.py`: a redirect to `127.0.0.1`, `169.254.169.254`, `[::ffff:127.0.0.1]`, `[::1]`, decimal or hex IPv4, a host with mixed public and private answers, or a host whose pin lookup answers private is refused without a request to it; IPv6 addresses are pinned with the original `Host` and SNI.

## [Unreleased] — 2026-11-20 (Write Bond DocuSeal prefill)

### Fixed
- **The second power is no longer dropped.** `prefill_values_from_bond` builds `all_poa_numbers`, `bond_numbers`, and `poa_numbers` from `poa_numbers`, then a printed charge-row POA that is already one of those case powers, then `poa_number`. Duplicates are removed and the first spelling is kept. A singular `poa_number` no longer replaces the rest of the list. `resolve_case_context` copies the bonded case's `poa_numbers` or `POA_Numbers` onto the packet before that filter runs. An empty `poa_numbers` list does not hide `POA_Numbers`. A singular `poa_number` that is not in that list blocks the packet instead of being merged into the printed powers. Charge POAs come from the same source the form prints. A later stale list is not read, and a request charge row cannot add a power that is not already on the case, including the per-charge `poa_number_N` fields.
- **The printed defendant name is Last, First, with no middle name.** `defendant_name` and `DefName` use structured first and last when both were stored on the defendant or arrest, not when `resolve_case_context` only split the raw name. A comma-form roster name and a space-delimited first name with only single-letter initials are printed as Last, First. An all-caps roster name is title-cased. A mixed-case name is left as written. Hyphens and apostrophes stay intact. McDonald stays McDonald. A surname that only begins with Mac, such as Macias, is capitalized normally. A leading `TEST-` marker stays uppercase. A longer space-delimited name is not split, so a compound surname is not cut down to its last word. A two-token name is still Last, First when the first token is also a common given name. A trailing Jr/Sr/II/III/IV/V is not the last name, including on `DefLastName` and `DefMiddleName`. A stored last name is kept when the first name is missing, even if the raw full name is stale. A raw compound surname does not fill `DefFirstName`, `DefMiddleName`, or `DefLastName`. When the bonded case has a power list and no singular power, that list supplies the singular power instead of an intake or packet value.
- **Court type no longer repeats the word Court.** A trailing `Court` is removed, so `Circuit Court` prints as `Circuit` on a form that already says Court. `Circuit` is unchanged.
- **Printed bond dates use America/New_York.** `today_date` and the long date follow the office calendar, the same way Schedule A does. A time after midnight UTC still shows the previous local day. The packet-builder preview uses the same clock.
- **A DocuSeal packet create sets `send_sms` false.** `create_submission_for_packet` sets `send_sms` false on the submission body and on each submitter, next to `send_email` false. This path does not text a signer.

### Tests
- `tests/test_docuseal_prefill_defects.py`.

## [Unreleased] — 2026-11-19 (Chat-agent packet staging hardening)

### Fixed
- **`/api/agent/stage-packet` no longer writes the `arrests` collection.** The endpoint inserted an arrests row (including `Booking_Number`, bond, and charges) from chat-agent input, deduped on booking number alone. Packet context treats an arrests row as scraper-recorded bond and charges, so agent-supplied facts could hydrate as source data. Arrest records now come only from source scrapers; the staged intake and packet still carry the defendant fields for staff to verify in Super CRM. Packet context already resolves from the packet and intake.
- **Booking-URL fetches from the agent endpoints refuse non-public hosts and connect only to the address that was checked.** `/api/agent/stage-packet` and `/api/agent/parse-booking-url` resolve the host and require every address to be globally routable. That closes decimal, hex, and short IPv4 (`2130706433`, `0x7f000001`, `127.1`), wildcard DNS (`169.254.169.254.nip.io`), CGNAT, and URLs carrying credentials. `ingest_url(..., public_only=True)` sends the generic and PBSO fetches through `PinnedPublicTransport` (new `dashboard/services/public_url_guard.py`). For each request, redirect hops included, the transport resolves the host once, requires every address to be public, and connects to that checked IP. The `Host` header and TLS SNI keep the original name, and so does the certificate hostname check when `verify` is on. A DNS answer that changes after the check (rebinding) cannot move the connection to an internal address, because the connection never looks the name up again. The pinned clients ignore environment proxies (`trust_env=False`), because a proxy would resolve the name itself. TLS verification stays as it was in this module (`verify=False`). Other `ingest_url` callers are unchanged (`public_only` defaults to `False`).
- **Bearer machine keys reach the agent-packet routes.** The PIN middleware answered 401 to `Authorization: Bearer <machine key>` before the router could accept it, so Custom GPT Actions could not call the endpoints. `PinAuthMiddleware` now lets Bearer through only on `/api/agent/stage-packet`, `/api/agent/issue-packet`, and `/api/agent/parse-booking-url` (exact paths). The token is compared in constant time against the same keys the router accepts (`GAS_API_KEY`, `LEADS_INTERNAL_TOKEN`, `INTERNAL_API_TOKEN`), and the shared helper is `pin_middleware.machine_key_name`. A missing, empty, or wrong token, or no configured key, still gets 401. Bearer on any other route still gets 401. `X-API-Key` / `X-Internal-Token` behavior is unchanged.
- **Stage-packet accepts only configured sureties and never defaults to OSI.** `surety` goes through `surety_registry.optional_surety`: case-insensitive and normalized to the canonical id (`osi`, `palmetto`, or a surety with a published template). An unknown or inactive value answers 422 `surety_unsupported` before any fetch or write. A missing surety (owner-approved change, Brendan, 2026-11-20) is staged unset (`surety_id` and `template` are `null`), and the response carries `surety_confirmed: false` and a `surety_unconfirmed` warning. So the Super CRM readiness chain keeps "Surety Confirmed" red, and DocuSeal paths that call `require_surety` fail closed until staff confirm one. `POST /api/paperwork/{packet_id}/docuseal` answers 422 `surety_required` for a chat-agent packet (`staged_by_agent`) with no surety, instead of falling back to OSI. The paperwork list labels those packets "Surety?" instead of OSI. The walk-in auto-OSI path and other packets are unchanged.
- **Staff confirm the surety from the Super CRM packet screen.** When the resolved case has no surety (a chat-agent packet), the screen's OSI/Palmetto picker gets a blank "— Confirm surety —" option, selected by default. It stays usable while the other authoritative fields are locked, and Send stays disabled because the readiness rail's "Surety Confirmed" step is red. Picking a surety calls the new `POST /api/paperwork/packets/{packet_id}/confirm-surety` (`dashboard/services/packet_surety_confirm.py`). The value goes through `surety_registry.optional_surety` and is stored as the canonical id. A missing value gets 422 `surety_required`, and an unknown or inactive one gets 422 `surety_unsupported`. On success the packet gets `surety_id` and `template`, plus `surety_confirmed_by` / `_at` / `_source`, and `audit_events` gets an append-only `packet_surety_confirmed` row with the previous value. After that, Send uses the confirmed surety. Confirming the surety a packet already has writes nothing. Packets that already have a surety, including walk-in auto-OSI, are preselected and locked exactly as before, with no extra click.
  - Changing to a different surety is allowed only while the packet is unsent, and is audited with the previous value. It answers 409 `surety_locked` once the packet has a DocuSeal submission or is sent, signed, completed, or voided. It answers 409 `surety_poa_mismatch` when the assigned POA belongs to the other surety. The update is compare-and-set on the stored value, so two people confirming at once get 409 `surety_conflict` instead of a lost update.
  - For chat-agent packets, `POST /api/paperwork/{packet_id}/docuseal` and `POST /api/paperwork/packet/finalize` run the same confirm (persisted and audited) when the request carries a `surety_id`. With none picked and none stored, they answer 422 `surety_required`. Other packets keep their existing push and finalize behavior.
- **Stage-packet idempotency.** An optional `Idempotency-Key` header or `idempotency_key` body field can be sent. If both are sent, they must match. The key is scoped by caller: the machine key's env name (never its value), or the staff session's tenant and email. It is stored as a SHA-256 hash on the intake (`agent_idempotency_key`, plus a payload fingerprint) and on the packet. The claim is one `find_one_and_update($setOnInsert, upsert=True)` on `intake_queue`, created with `idempotency_state: "pending"`, a claim token (`idempotency_attempt`), and `idempotency_claimed_at`. Only the request that inserted the intake writes the packet. The packet is upserted on its `packet_id` after an existence check, so a write that landed before an error is not duplicated. The claim becomes `complete` only after that write. If the write raises, the claim is marked `failed` (`idempotency_error: "packet_write_failed"`, `idempotency_failed_at`), and the caller gets 503 `packet_write_failed` (retryable, `Retry-After`) with no packet id. Nothing is deleted.
  - Replays with the same key and payload: `complete` with an existing packet returns the original `intake_id` / `packet_id` (`idempotent_replay: true`), with no fetch, no OCR, and no write. `complete` without its packet, `failed`, or `pending` older than 120 s is retaken atomically: `find_one_and_update` conditioned on the same intake, fingerprint, state, and claim token. The packet is then rewritten from the stored intake, reusing the same ids (`idempotency_recovered: true`). A fresh `pending` claim, or a retake another request won first, answers 409 `idempotency_in_progress` with `Retry-After`. The same key with a different payload answers 409 `idempotency_key_conflict`.
  - There are no new collections and no index changes. Limitation: without a unique index on `agent_idempotency_key`, two exactly simultaneous first requests can both insert an intake. That leaves two intakes and two packets for one key, the same as today's behavior with no key. Requests without a key are unchanged.
- **Agent responses do not echo exception text.** Fetch and ID-scan failures return fixed warnings and log only the exception type.
- **Oversized ID images are skipped.** `id_image_base64` longer than 16,000,000 characters is not decoded or scanned; the packet is still staged with a warning.

### Tests
- `tests/test_agent_packet.py` is on the CI list. New cases: numeric-IP and wildcard-DNS SSRF forms answer 400 on both endpoints without calling `ingest_url`; a redirect to `127.0.0.1` is refused under `public_only=True`; a resolver that answers public on the check and `127.0.0.1` afterwards never reaches the inner transport; the pinned request goes to the checked IP with the original `Host` and SNI (also through httpcore with a fake network backend: TCP to the pinned IP, TLS `server_hostname` = original host); each redirect hop is resolved and pinned again, and a hop to a private address is refused; `public_only` off leaves the client unpinned; staging writes no arrests row and no `Booking_Number`, and does not echo exception text; an oversized ID image is not scanned; Bearer at the middleware (correct key passes on the three agent paths; wrong, missing, empty, non-ASCII, or unconfigured key gets 401; Bearer on other routes gets 401; X-API-Key unchanged); surety normalization, the `osi` default, and 422 with no writes for unknown or inactive sureties; idempotent replay (header and body), the 409 conflict, the atomic claim when the pre-check races, caller scoping, and key validation; claim lifecycle: a failed packet write gives 503 and a `failed` claim with no phantom id, then a retry recovers with the same ids; a retry that fails again errors cleanly; a write that landed before the error is not duplicated; a fresh `pending` claim gives 409; a stale `pending` claim (naive datetime) is retaken; `complete` without a packet is retaken; a lost retake race gives 409; a retake needs a matching fingerprint; a missing surety is staged unset (context has no surety, so `require_surety` fails closed); explicit OSI and Palmetto are still confirmed; DocuSeal push refuses an agent packet with no surety. DNS is stubbed in tests. `tests/test_packet_surety_confirm.py` (on the CI list) covers confirming OSI and Palmetto (persisted plus audit), 422 for unknown, inactive, or missing surety, an unchanged walk-in OSI, a change audited while unsent, refusal once sent, signed, or voided or on a POA mismatch, 404, the compare-and-set conflict, the DocuSeal push using the confirmed surety (DocuSeal mocked), push fail-closed, the finalize hook, and the picker in `sl-paperwork.js` via a node DOM sim (`tests/js/paperwork_surety_picker_sim.js`).

## [Unreleased] — 2026-11-18 (Sarasota detail-page booking number)

### Added
- **Sarasota detail pages are keyed on the Court Case Number.** Owner ruling 2026-11-20, relayed by Chief of Staff: the key is that number exactly as published on `table#data-table`, with only end whitespace removed. One record per distinct case number on the detail page. Each charge row stays its own charge. Booking numbers and intake timestamps are lists on the record when a case spans more than one booking, and they are not the key. A row with no case number is skipped. The skip log is the county, the reason, and the count. The person PIN and the Booking Number are not fallback keys. `No Bond Available` stays text. A published `$0.00` stays 0. Blank release plus a Current Inmate Population listing is the only in-custody mark, and `status_source` says so.
- **Detail fetches are capped and paced** the same way as Hernando: 200 pages a run, 0.4 seconds before each page. The window moves one cap ahead each UTC day, so a stable list of about 1,065 people is not fetched from the same first page forever. A detail page with no desktop charge table, or without the booking columns, fails the walk instead of being skipped. `scrape()` still returns nothing. `SOURCE_CONTRACT_VALIDATED` stays false and Health stays `fail_closed`. The Mac relay, then stealth plus solver, then fail closed order is unchanged.

### Tests
- `tests/test_sarasota_detail_contract.py` on the CI list. Synthetic fixtures only. `test_detail_rows_are_keyed_on_the_court_case_number`, `test_row_without_a_case_number_is_skipped_and_logged`, `test_two_charges_on_one_case_stay_distinct`, and `test_booking_number_without_a_case_number_writes_nothing`.

## [Unreleased] — 2026-11-18 (Tests cannot post to live Slack or other send services)

### Fixed
- **Pytest no longer inherits live send credentials.** `tests/conftest.py` unsets Slack webhooks (`SLACK_WEBHOOK_*`, including `SLACK_WEBHOOK_LEADS` and `SLACK_WEBHOOK_URL`, plus `SLACK_BOT_TOKEN`), BlueBubbles (`BLUEBUBBLES_*` and the `BB_PASSWORD` alias), SwipeSimple live and credential variables (`SWIPESIMPLE_SESSION`, `SWIPESIMPLE_LIVE`, `SWIPESIMPLE_DISPATCH_LIVE`, `SWIPESIMPLE_AUTO_SEND_AFTER_SIGNING`, and the other SwipeSimple secrets and pay-link aliases the app reads), DocuSeal API key and URL variables, Gmail OAuth send credentials, and Twilio send credentials for every test. A test that sets one of those with `monkeypatch.setenv` still sees its own value.
- **Pytest refuses real outbound HTTP.** `httpx.Client.send`, `httpx.AsyncClient.send`, `requests.Session.send`, `urllib.request.urlopen`, and `aiohttp.ClientSession._request` raise for a non-localhost host on a real transport. `TestClient`, ASGI, and other in-process transports still run. respx or a monkeypatch of the client still replaces the guard. Production send behavior is unchanged.
- **Send credentials are cleared before test collection.** `config/settings.py` loads `.env` and copies Slack and Twilio values onto `Settings` at import. The test harness occupies those variables before test modules import, and a later `load_dotenv` cannot put them back, so `RearrestChecker` does not keep a live webhook from the host environment.

### Tests
- `test_poller_marks_gmail_read_only_after_commit` clears `SLACK_WEBHOOK_LEADS` and mocks `httpx`, matching `test_clean_poller_charge_posts_leads_note_once_after_commit`.
- `test_poller_clean_charge_makes_no_real_http_when_leads_webhook_is_set` proves a clean Gmail-poll charge does not make a real HTTP call when `SLACK_WEBHOOK_LEADS` is set in the environment.
- `test_settings_snapshot_and_dotenv_keep_send_credentials_empty` and `test_urllib_and_aiohttp_slack_posts_are_blocked` cover the import-time snapshot and the urllib/aiohttp Slack paths.

## [Unreleased] — 2026-11-17 (Mac relay fetch_failed stderr)

### Fixed
- **`scripts/mac_roster_relay.py` logs why `/fetch` returned 502.** When `read_allowlisted` raises, stderr gets one line: `[mac-relay] fetch_failed county=<allowlisted county> error_type=<ExcClass> detail=omitted`. `detail` is the fixed code `omitted`. Exception text is never written. The line does not include the token, request headers, the request line, or the page body. The HTTP body is still `{"error":"fetch_failed","error_type":...}`. A successful fetch still logs only `[mac-relay] request`.
- **The browser worker is visible at startup.** After the worker thread starts, stderr gets `[mac-relay] browser_worker started`. If that thread fails to start, the line is `[mac-relay] browser_worker failed error_type=<ExcClass> detail=omitted`. That line does not include the exception text. Manatee and Sarasota stay `fail_closed`.
- **The redaction marker cannot hang the request.** The whole stderr line is redacted before it is written, including the static words `mac`, `relay`, `fetch`, and `error_type`, and the browser-worker lines. The logger strips the env token the same way startup does, so a padded value such as `" relay "` does not leave `relay` in the line. The usual marker is `[redacted]`. When the token is a substring of that word, the marker is eight copies of a character the token does not contain, chosen with a bounded scan. The marker is not applied to exception text, because that text is not logged. A token such as `redacted` still returns 502.

### Tests
- `tests/test_jail_access_strategy.py` (already on the CI list): the failure line has county and error_type; the token is absent from stderr when the exception text contains it; the success path logs only the bare request line.

## [Unreleased] — 2026-11-12 (Tenant scope for the iMessage SMS fallback log)

### Fixed
- **`bb_sms_fallback_log` is tenant-owned.** The BlueBubbles delivery-failure fallback writes that collection. The tenant-scope contract now lists it with the other outreach logs, so each agency's fallback rows stay on that agency's book. SMS/RCS fallback behavior is unchanged.

### Tests
- `tests/test_tenant_scope.py` known-collection count is 127.

## [Unreleased] — 2026-11-12 (Atomic unbound scan role claim)

### Fixed
- **The first confirm of a blank ID scan claims that role once.** Two confirms of the same unbound scan no longer each read the blank role and write their own. The write matches the role that was just read. One confirm keeps that role. The other is refused and does not continue into case creation under a second role. A scan that already has the requested role can still be confirmed again.
- **That claim writes an `audit_events` row.** The row records the old role, the new role, the actor (`portal_client`), and the reason. A refused conflicting role writes its own row and does not change the stored role. The audit does not include the phone, the session token, or the ID fields.
- **A same-role retry writes that claim audit when the first insert failed.** The compare-and-swap records that the blank role was claimed. If the audit insert then fails, the role stays claimed and the request errors. The next confirm of that same role inserts the missing `id_scan_role_claimed` row, then continues. A scan that was stored with a role already set does not gain that row.

### Tests
- `tests/test_scan_role_claim.py`

## [Unreleased] — 2026-11-12 (Portal role scoping and BlueBubbles Tailscale retry)

### Fixed
- **Signer identity stays on the role that owns it.** Deferred intake reads defendant, indemnitor, and co-indemnitor fields only from that role. A co-indemnitor name, license, email, or employer no longer falls through to the primary indemnitor keys, and a defendant intake no longer copies a cosigner's identity. Confirmed packet fields are filtered the same way before they are merged, so one signer cannot replace another signer's name, license, or employer. Co-indemnitor values are also kept on `coindemnitor_fields`. DocuSeal is updated only on the submitter for that role. There is no fallback to the first signer, and no phone match onto a different role. The co-indemnitor's own DocuSeal copy still receives `indemnitor_*` aliases.
- **An unbound self-serve scan can be confirmed as defendant or co-indemnitor once.** When the PIN session has no role yet, the scan is not stamped indemnitor. The first confirm claims that role. A scan that already has a different role is refused. A session that already has a role keeps that role.
- **The launchpad writes employer and relationship under the selected role**, including `coindemnitor_employer` and `coindemnitor_relationship`.
- **A selfie is recorded only for a verified session that uploaded an image.** The token is read from the multipart body or JSON body. Query strings and headers are ignored. JSON with only a token does not set `selfie_captured_at`, and the photo bytes are not stored.
- **After PIN verification with self-serve prefill on and no signing link, the ID scan tab stays open** and the status text tells the client to scan. A case file with no link says to scan or call.
- **BlueBubbles Tailscale recovery runs only for the 0178 line.** A non-tailscale 0314 URL is not probed and its runtime override is not deleted. A failed probe, or a probe that does not actually switch 0178 to a Tailscale host, waits 60 seconds before trying again. The current URL is kept when Tailscale is down.

### Tests
- `tests/test_pin_portal.py`, `tests/test_deferred_client_intake.py`, `tests/test_paperwork_id_prefill.py`, and `tests/test_bb_tailscale_fallback.py`.

## [Unreleased] — 2026-11-11 (Manatee Clerk smoke note: deploy is done, smoke is not)

### Changed
- **Manatee Clerk write smoke is waiting on Leads Ops, not a disk-full deploy.** `docs/recon/smoke_evidence.json` `blocked_on` no longer says Hetzner was full as of 2026-11-03. #308 is merged (`0e845b1`) and main `badcf2a` is deployed (Hetzner run `43025037940`, success Nov 11 2026). The row stays `write_smoke` / `requested`.
- **SWFL queue matches the registry.** Manatee jail is `fail_closed` since 2026-10-09 on the 403 Cloudflare challenge. The residential-proxy / APE path is retired. Manatee Clerk stays `unverified` pending the write smoke. No source state was changed.

### Tests
- `test_manatee_clerk_smoke_row_is_not_promoted` in `tests/test_home_county_smoke_evidence.py` (already on the CI list). It fails if that smoke row is not `requested`, `passed`, or `failed`, or if it claims `verified_public` without a passed row.

## [Unreleased] — 2026-11-13 (Manatee and Sarasota jail fetch strategy)

### Added
- **Per-county fetch plan (owner directive, Brendan, 2026-11-13).** Manatee jail and Sarasota jail may use a solver and a stealth browser. The order is the owner Mac residential relay, then stealth browser + the existing SolveCaptcha helper if the relay is unreachable and `SOLVECAPTCHA_KEY` is set, then fail closed with nothing emitted. Hillsborough does not use a solver. Other counties are unchanged.
- **`scripts/mac_roster_relay.py`.** The Mac relay fetches the Manatee bookings page and the Sarasota listing with one headed Patchright Chromium window (live check 2026-11-13: urllib and headless Chromium both get HTTP 403; headed Chromium gets HTTP 200). It waits out a "Just a moment" / "Attention Required" title and returns non-200 if the challenge stays. A real 404, 429, or 5xx whose title is not a challenge keeps that status. `--headless` defaults off. No solver on the relay. The Mac needs a logged-in GUI session and a user LaunchAgent, not a LaunchDaemon.
- **A blocked Mac relay does not fall through to the solver (Codex on 6ac6cd9, tightened on 58101fd and 4d8d15c).** If the relay answers at all with a non-success (403, 429, 503, a challenge page, 401, 404, 500, or 502), the run stops and emits nothing. The solver fallback remains only when the relay is not configured or the connection fails. The Mac install command for this relay is `python -m patchright install chromium`.
- **The Mac relay opens a new browser after a crash.** If the headed page or context is closed during a fetch, the next request creates a new persistent context instead of reusing the dead handle.

### Changed
- Both scrapers stay `SOURCE_CONTRACT_VALIDATED=False` and Health `fail_closed`. `scrape()` still returns `[]` and does not request the source. Sarasota's listing person id is still not a booking number.

### Tests
- `tests/test_jail_access_strategy.py` (on the CI list): strategy selection, missing solver, relay success, relay unreachable then stealth, all paths failing, parsers still closed.

## [Unreleased] — 2026-11-10 (Portal handoff + self-serve prefill coexistence guard)

### Fixed
- **Handoff sessions (`auth_method == "handoff"`) stay on the bound handoff path when `PAPERWORK_SELF_SERVE_PREFILL=true`.** In `dashboard/routers/pin_portal.py`, `portal_id_ocr` and `portal_remaining_fields` now check `session.get("auth_method") != "handoff"` before taking the phone-based self-serve prefill branch, so enabling both `PAPERWORK_HANDOFF_ENABLED` and `PAPERWORK_SELF_SERVE_PREFILL` simultaneously preserves `append_signer_scan` and `save_handoff_fields` for Wix portal handoff sessions.
- **Secrets audit manifest (`scripts/check_ecosystem_secrets.py`).** Added `SELF_INDEMNITOR_PIN` and `PAPERWORK_HANDOFF_SECRET` to `LEADS_RECOMMENDED` and `LEADS_API_KEY / PORTAL_HANDOFF_SECRET` to `PORTAL_DOCUMENTED`.

### Tests
- Added `test_handoff_ocr_and_remaining_fields_work_when_self_serve_prefill_is_enabled` in `tests/test_paperwork_handoff_token.py`.

## [Unreleased] — 2026-10-29 (auth hardening follow-ups: no hardcoded PIN, admin guards and SECRET_KEY fail closed)

Merged onto main `e79aab52` (merge commit only). Payment, ID prefill, and scraper commits on main are unchanged. The fail-closed rules below still apply.

### Security
- **Merge precondition (`SECRET_KEY` presence verification):** prod must have `SECRET_KEY` set before merging. Confirm by name and presence only (never print the value):
  1. `GET /api/crm/health` (with staff session or `X-API-Key: $GAS_API_KEY`) → verify `integrations.secret_key` is `true`.
  2. Container env check (boolean presence + length threshold only): `docker exec shamrock-dashboard python3 -c 'import os; v = os.getenv("SECRET_KEY", "").strip(); print({"SECRET_KEY_present": bool(v), "len_ge_32": len(v) >= 32})'`.
  3. Repo secrets auditor: `python3 scripts/check_ecosystem_secrets.py` → checks `SECRET_KEY` presence in `.env` without outputting secret values.
  Without `SECRET_KEY`, every protected route and the login POST return 503 after this change.
- **No hardcoded PIN defaults.** `dashboard/config.py` `DASHBOARD_PIN` and `packet_builder_service.SELF_INDEMNITOR_PIN` have no default. An unset PIN fails closed: the middleware returns 503, and `verify_self_indemnitor_pin` returns False. The retired literal is removed from README, the staff-chain runbook, `.env.example`, a docstring and the tests. `scripts/check_brand_contacts.py` now keeps only a SHA-256 of it (`contains_retired_pin`, `is_pin_shaped_phone`), and a test checks that no tracked text file contains it. Rotate that PIN if any system still accepts it.
- **One dev rule for every unconfigured credential** (`dashboard/auth/dev_mode.py`). A missing PIN, admin key, webhook secret or session key is tolerated only when `ENV` (or, if unset, `ENVIRONMENT`) is exactly `development` and the matching `REQUIRE_*` flag is not set. Unset, `production`, `prod`, `staging`, `test`, `dev` and typos are closed. `no_pin_passthrough_allowed()` moved here and is re-exported from `pin_middleware`.
- **Admin / PIN guards fail closed when unconfigured.**
  - AR `require_staff`: no PIN outside dev is now 401. Before, any non-prod ENV passed.
  - OSINT `_require_admin`, ALPR `_require_staff` and booking-intake `_require_booking_intake_staff`: no key and no PIN is now 503. Before, they were open in every ENV.
  - `POST /api/admin-pin-override`: no PIN is now 503. Before, any override was approved. The PIN comparison is now constant-time.
  - Twilio / SwipeSimple webhooks without a secret: 503 unless dev. Before, they were open in any non-prod ENV.
  - Traccar / DocuSeal webhooks: same rule.
  - Adobe webhook: `DEBUG` alone no longer opens it.
  - The portal OTP `debug_pin` echo now happens only in explicit dev. Before, an unset ENV echoed it.
  - Session, admin-key and machine-key (`GAS_API_KEY` / `LEADS_INTERNAL_TOKEN`) paths are unchanged.
- **No `SECRET_KEY` means session routes fail closed (503), not a startup failure.**
  - `PinAuthMiddleware` answers 503 `Session signing not configured` on protected routes once the PIN check passes.
  - The login POST and kiosk scan tokens return 503, and no cookie is issued or trusted.
  - `/health`, public paths, webhooks and machine keys are unaffected.
  - Refusing to start was rejected: it would also take down `/health`, the public paperwork portal and the inbound webhooks, and cause restart loops.
  - `deps.Settings.secret_key` is no longer derived from the PIN or a fixed string. It is empty outside dev. The fixed dev-only key is used only under `ENV=development` (and `REQUIRE_SECRET_KEY` unset).

### Tests
- `tests/test_auth_harden_followups.py` (added to the `ci.yml` list) covers:
  - dev vs unset / production / prod / staging / test / `dev` / typos, each with and without keys;
  - `REQUIRE_*` flags, `ENVIRONMENT` fallback, machine keys, and admin keys and PIN tokens on OSINT / ALPR / booking intake;
  - the bonds override (no DB writes on rejection);
  - webhook secrets: Twilio, payment, Traccar, DocuSeal, Adobe;
  - missing `SECRET_KEY`: 503 on protected routes, login and kiosk; `/health` 200; public paths unchanged; dev fallback;
  - `deps` never PIN-derived, no `config.py` PIN default, self-indemnitor unset returns False, and the retired-PIN tree scan.
- `tests/conftest.py` sets a synthetic `SECRET_KEY` via `setdefault`, as in prod. Tests of the missing-key path delete it.
- `tests/test_prod_auth_allowlist.py` (payment payload validation) and `tests/test_workflow_endpoints.py` (Twilio SMS) now set `ENV=development` explicitly for their unsigned-webhook dev path. Their assertions are unchanged.
- The retired literal was replaced with synthetic PINs in `test_pin_portal`, `test_packet_builder_service` (plus an unset-fails-closed test), `test_packet_pay_and_court_seed`, `test_checkin_evidence_pack`, `test_staff_chain_ensure`, `test_new_osi_poa_format` and `test_brand_contacts`.

## [Unreleased] — 2026-10-29 (Upgrade FastAPI, Starlette 1.x, and sse-starlette 3.x)

### Changed
- **Upgraded `fastapi`, `starlette`, and `sse-starlette` across `requirements.txt` and `requirements-dashboard.txt`.** Because `dashboard/main.py` already uses `@asynccontextmanager def lifespan(app)` instead of the removed `on_startup` hook, the legacy `<0.120.0`, `<0.41.0`, and `<2.2` caps are lifted to `fastapi>=0.136.0`, `starlette>=1.0.0`, and `sse-starlette>=3.0.0` so current security and compatibility releases install cleanly.

### Tests
- Added `tests/test_fastapi_starlette_upgrade.py` (wired into `.github/workflows/ci.yml`) verifying both requirement manifests lift the legacy upper caps and `dashboard/main.py` uses `lifespan=lifespan` without `on_startup`/`on_shutdown`/`.on_event()`.

## [Unreleased] — 2026-11-10 (Lee co-signer discovery: Codex review of d31e06a on #280)

## [Unreleased] — 2026-10-29 (Dependabot ignores scoped to incompatible ranges)

### Changed
- **Scoped Dependabot pip ignores for `starlette` and `sse-starlette` to incompatible release ranges.** `.github/dependabot.yml` now ignores `starlette >= 0.41.0` and `sse-starlette >= 2.2.0` (matching the `<0.41.0` and `<2.2` caps required by the `fastapi>=0.115.0,<0.120.0` pin in `requirements.txt` and `requirements-dashboard.txt`) so compatible patch and security releases within `<0.41.0` and `<2.2.0` remain eligible for Dependabot updates.

### Tests
- `tests/test_dependabot_config.py` (added to the CI list): verifies `.github/dependabot.yml` parses as valid YAML and scopes `starlette` (`>= 0.41.0`) and `sse-starlette` (`>= 2.2.0`) ignore rules by version range rather than blocking all versions.

## [Unreleased] — 2026-10-29 (Production readiness runbooks: Lee County, public endpoints manifest, Mongo & proxy)

### Added
- **`docs/runbooks/lee-county-scraper-failure.md`:** Triage and recovery runbook for Lee County (`Lee (FL)`), covering all `core/lee_freshness.py` findings (`no_status`, `stale`, `records_write_failed`, `repeated_errors`, `zero_rows_site_has_bookings`, `window_gap`) and `core/scheduler.py` `max_instances` missed-run alerts under plain-HTTPS, fail-closed rules.
- **`docs/runbooks/public-endpoints-security-manifest.md`:** Complete security gate manifest for every route in `OPEN_PATHS`, `OPEN_PREFIXES`, and `/api/webhooks/*` in `dashboard/auth/pin_middleware.py`.
- **`docs/runbooks/mongo-backup-restore-and-proxy.md`:** MongoDB Atlas `mongodump`/`mongorestore` runbook (preserving immutable `audit_events` and stored ID scans), `MONGO_PROXY_V2_URL` failure recovery procedure, and proposed hot-path index specifications for human review.

### Tests
- Added `tests/test_prod_readiness_runbooks.py` (wired into `.github/workflows/ci.yml`).

## [Unreleased] — 2026-11-10 (Manatee Clerk smoke gate: Codex review of 176b381 on #308)

### Fixed
- **A passed smoke cannot carry an impossible bond bucket (P2).** The identity gate never read `bond`, so `{"negative": rows}` or `{"text": rows}` could be recorded as a passed Manatee Clerk smoke. The gate now allows only `empty`, `zero`, and `positive`, and those counts must add up to `rows`.
- **`--state Florida` selects the Manatee gate (P2).** The query treated `Florida` as a state spelling, but the label became `Manatee Clerk (FLORIDA)` and skipped the gate. `Florida` is now `FL` before the label is built, before the gate is chosen, and before the county query runs.

### Tests
- `test_codex_1110_d_florida_alias_and_bond_buckets` in `tests/test_home_county_smoke_evidence.py` (already on the CI list). It fails on `176b381`. The row stays `requested`.

## [Unreleased] — 2026-11-10 (Manatee Clerk smoke gate: Codex review of 8a016ba on #308)

### Fixed
- **A falsy status is not a blank custody bucket (P2).** `summarize` used `str(status or "")`, so `0`, `false`, `[]` and `{}` were counted as `""`. Those rows could still produce `status_buckets` of `{"": rows}` and pass the Manatee gate. Only `None` and a blank string count as blank. Any other type is `malformed` and the gate fails. The shapes rule is unchanged and the row stays `requested`.

### Tests
- `test_codex_1110_c_falsy_status_is_not_a_blank_bucket` in `tests/test_home_county_smoke_evidence.py` (already on the CI list). It fails on `8a016ba`.

## [Unreleased] — 2026-11-10 (Manatee Clerk smoke gate: Codex review of a4b35de on #308)

### Fixed
- **A Manatee key must be the digest of that row's case number (P2).** `internal_key_valid` counted any well-shaped `mc_case_v1` value, so a key from a different case still passed. `summarize` now counts `internal_key_matches_case` by comparing the stored key with a locally derived digest. The identity gate requires that count to equal `rows`. The key, the digest and the case number are not printed.
- **A padded state still selects the gate (P2).** `--state " FL "` built the label `Manatee Clerk ( FL )`, which missed `Manatee Clerk (FL)`, so invalid counters could exit 0. The printed label and the gate lookup now strip whitespace inside the state parentheses.

### Tests
- `test_codex_1110_b_key_must_match_its_case_and_state_label_is_stripped` in `tests/test_home_county_smoke_evidence.py` (already on the CI list). It fails on `a4b35de`. The row stays `requested`.

## [Unreleased] — 2026-11-10 (Manatee Clerk smoke gate: Codex 11/10 on #308)## [Unreleased] — 2026-11-10 (Lee co-signer discovery: Codex review of d31e06a on #280)
### Fixed
- **A blank state on a Florida county still opens that tracking card (P2).** `history_place_query` treated a missing state as no place, so a legacy Lee card shared with another booking returned `booking_scope_ambiguous`. A blank state is Florida only when the county is a registered Florida county. A blank state on any other county still refuses a shared booking.
- **Tracking pings and court dates follow the selected card (P2).** Location history, check-ins, devices, and court reminders were still read by booking number after the bond itself was scoped, so the second card showed the first arrest's records. Those lookups now use the same county and state.

### Tests
- `test_codex_1110_d_legacy_florida_history_stays_on_that_card` in `tests/test_lee_indemnitor_discovery.py` (already on the CI list). It fails on `d31e06a`.

## [Unreleased] — 2026-11-10 (Lee co-signer discovery: Codex review of c4e0098 on #280)

### Fixed
- **A missing DOB or ZIP digest is not a match (P1).** `review_pin` hashed the `uncompared` sentinel, and `review_pin_matches` then compared that digest with the word `uncompared`, so an approved phone-plus-DOB row with no anchor evidence still cleared outreach. The sentinel is stored as itself and is rejected.
- **Tracking history follows the selected card (P2).** Two bonds that share a booking number both opened the first bond, and Discover Contacts then used that bond's county and state. The card passes its county and state into the history lookup. A booking-only request with more than one bond returns 409.

### Tests
- `test_codex_1110_c_uncompared_anchor_is_not_an_outreach_match` and `test_codex_1110_c_tracking_history_uses_the_selected_card` in `tests/test_lee_indemnitor_discovery.py` (already on the CI list). The tracking sim checks the history URL. Both fail on `c4e0098`.

## [Unreleased] — 2026-11-10 (Lee co-signer discovery: Codex review of 0815522 on #280)

### Fixed
- **Adding an arrest keeps its state (P1).** `addFromArrest` posted booking, name and county only. A Lee, GA lead then fell through the Florida fallback. The search result's state is posted and stored, and the arrest snapshot for a posted county and state does not read another state's row.
- **An approval pins the DOB and ZIP values, not just the anchor labels (P1).** The same phone with a different DOB kept the old approval because the pin recorded `dob` as a label. The candidate now stores a digest of the DOB and ZIP that justified those anchors. A different digest, or an anchor with no digest, resets the review. The values are not stored or logged.

### Tests
- `test_codex_1110_b_arrest_snapshot_query_pins_state`, `test_codex_1110_b_dob_digest_change_resets_review`, and the `from_arrest` case in `tests/js/add_lead_discover_sim.js`. They fail on `0815522`.

## [Unreleased] — 2026-11-10 (Lee co-signer discovery: Codex 11/10 findings on #280)
### Changed
- **Merged `origin/main` at `12c64e8`.** Merge commit only. Main's optional GPS compose profile is taken as-is. This file had no conflict.

### Fixed
- **The Manatee Clerk identity gate follows the county spelling (P2).** `--county "manatee clerk"` still selects the rows, but the gate looked up `manatee clerk (FL)` and was skipped. The lookup now ignores case and extra whitespace, so that spelling still runs `manatee_clerk_identity_problems`. The counters are unchanged: `booking_number_shapes` must be exactly `{mc_case_v1:<sha256>: rows}` and `status_buckets` must be exactly `{"": rows}` with an integer count. The row stays `requested`.

### Tests
- `test_codex_1110_manatee_clerk_gate_ignores_label_case_and_space` in `tests/test_home_county_smoke_evidence.py` (already on the CI list). It fails on `82cf77a` because the messy label skips the gate.

## [Unreleased] — 2026-11-09 (merge origin/main into #308)

### Changed
- **Merged `origin/main` at `93ab053`.** Merge commit only (no rebase). The only conflict was this file. Every entry from both sides is kept.
- **Manatee Clerk identity gate rechecked and left as-is.** `booking_number_shapes` must be exactly `{mc_case_v1:<sha256>: rows}` and `status_buckets` must be exactly `{"": rows}` with an integer count. The row stays `requested`. No source status change.

- **A booking-only contacts doc is adopted only when the unique arrest is that place (P1).** `_booking_is_unique` counted arrests and ignored county and state, so a scoped request could adopt a legacy contacts doc for a different arrest and a review could rewrite it onto the caller's identity. The sole arrest's place must match. A mismatch, a failed read, or more than one arrest fails closed (`contacts_legacy_ambiguous`) and nothing is written.
- **An explicit scope that misses, while the booking exists elsewhere, is not a manual lead (P1).** `run_discovery` used the caller's name and address and wrote a new contacts doc. It now returns `booking_scope_conflict` with no providers and no write. The discover route answers 409. A booking with no arrest is still a manual lead. The Lee queue passes the claimed arrest, so arrest writes are unchanged.

### Tests
- `test_codex_1110_p1_*` in `tests/test_lee_indemnitor_discovery.py` (already on the CI list). Four fail on `adae38c`. The absent-booking guard passes on both.

## [Unreleased] — 2026-11-09 (merge origin/main into #280)

### Changed
- **Merged `origin/main` at `93ab053`.** Merge commit only (no rebase). Conflicts were only this file. Every entry from both sides is kept. `ci.yml` merged with both test lists kept.
## [Unreleased] — 2026-11-04 (Paperwork self-serve ID prefill)

### Fixed
- **In-person ID confirm can open the signer's packet.** On `paperwork.shamrockbailbonds.biz`, Step 1 stored the scan on the PIN session and Step 2 looked for a packet by phone. With no packet, the parsed ID never reached the indemnitor, co-indemnitor, or defendant, and the page stopped. `PAPERWORK_SELF_SERVE_PREFILL` (default off) keeps that behavior. When it is on, a confirmed scan reuses a BondCase for the same phone, name, and date of birth, or inserts one draft (`source=self_serve`, `status=pending_owner_review`, actor `auto`). Bond, premium, and POA stay empty unless they were already on the case. The packet is built with `DocuSealService.prefill_values_from_bond` and `create_submission` (`send_email` and `send_sms` false). A validated case that already has a POA, case number, and premium still uses `create_submission_for_packet`. If that build fails, the confirmed fields stay on the case and no signing URL is returned. `get_pending_id_prefill(case_id, role, person_id)` is the fallback read for the later auto-packet builder. The flag is not added to compose or deploy env files.

- **A self-serve draft still opens signing, and the packet is marked pending owner review.** The draft path is unchanged: no validated match, case number, or POA is required before the signing URL. The packet is stored as `pending_owner_review` with `self_serve_unvalidated_draft`, and an audit row records that a signing URL was issued. A voided or unverified signer, a missing scan, and a pay link still produce no URL.
- **An existing packet is reused only for the same signer.** The exact `self_serve_packet_key` wins. Otherwise the packet must match the person id and, when those values are already on the packet, the phone and email. A role match alone does not return another person's URL.
- **Reusing a BondCase writes an identity audit.** The event records the actor, the prior contact fields, and the reason. Older audit rows stay in place.
- **A person is matched only in the role they are scanning as.** A defendant on one bond does not become the indemnitor on that bond when they later scan as an indemnitor.
- **A signed or completed packet is not edited.** A new packet is inserted and the replacement is audited. The finalized packet is left as it was.
- **A defendant or co-indemnitor scan does not overwrite the primary indemnitor's phone or email** when a booking is sent through `ensure_match_bondcase`.
- **Two workers share one draft and one packet.** The draft ``_id`` and the packet ``_id`` are deterministic. The second insert loses on the collection's existing unique ``_id`` index and finishes that row. No index is created. A legacy case is reused when the role lookup sees it. A DocuSeal submission that was started and never stored is not started again. Confirmed fields stay.
- **A stored role phone that differs from the verified phone is not overwritten.** The case is left as it was and no signing URL is returned.
- **The first DocuSeal response uses the same signing-URL rule as recovery.** A hostile `embed_src` is not kept or returned. The call already happened, so the packet stays `recovery_required` instead of being compensated or submitted again.
- **A client booking is phone-checked before `ensure_match_bondcase`.** A different phone on that booking does not restamp the match, case source or status, or POA.
- **A recovered signing URL is not granted from a provider id that merely exists.** Submitter id and submission id are compared only after this packet stored them from an accepted response. Before that, they are not a pre-dispatch identity. A lookup row with a different external id, or a signing URL with a query, fragment, userinfo, or a different `/s/{slug}` path, stays `recovery_required`.
- **A recovered signing URL has to be one open, bound DocuSeal submitter.** Recovery uses `list_submitters(external_id=...)` only when `pagination.count` equals the page and `pagination.next` is null. The row must match the role, email, phone, and external id stored before the call, use status `awaiting`, `sent`, or `opened`, and use this server's `https` `/s/{slug}` URL. Anything else stays `recovery_required`. A packet that becomes signed or completed during the lookup is not rewritten.
- **A failed self-serve handoff compensates only what that attempt created.** A packet shell is marked compensated before DocuSeal is called, and only a saga-owned draft case moves to compensated with an audit. Scans, audits, signed packets, and preexisting cases stay. After DocuSeal may have accepted a submission, the packet is `recovery_required` and is not submitted again. A later retry can store the signing URL only when `list_submitters` returns exactly one matching `external_id`. No message is sent and no payment is refunded.
- **A new walk-in draft with no surety uses OSI.** The session channel has to be `inperson`, `ipad`, or `kiosk`, recorded by the server from a signed launch proof or a handoff token. An existing case is left alone, including an unassigned one and one already on Palmetto or OSI. An explicit invalid carrier is not replaced. A remote or ambiguous session still gets no surety and no packet. Bond, premium, POA, and booking stay empty.
- **The fully bound packet path requires a positive bond amount and a positive premium separately.** A case that has the other binding ids but no bond amount stays on the owner-review path.
- **A later successful ID scan is visible to the identity check.** The older failed `id_scan` stays. The new row is appended to `id_scan_records`, which the verifier now reads.

### Tests
- `tests/test_paperwork_id_prefill.py` (on the CI list). Signer email is `admin@shamrockbailbonds.biz`. Records are `TEST-` prefixed. No DocuSeal send and no SwipeSimple charge.
- `tests/test_self_serve_multiprocess_claim.py` runs two OS processes. The shared store is SQLite `PRIMARY KEY` plus `BEGIN IMMEDIATE`, and the test records the duplicate-key conflict. It does not start mongod. The production path is the same ``_id`` insert.
- `tests/test_self_serve_mongo_workers.py` runs the same production functions against an isolated loopback MongoDB when `SHAMROCK_TEST_MONGODB_URI` is set, and skips otherwise. It does not read `MONGODB_URI`.
- `tests/test_self_serve_saga.py` covers compensation, recovery, and a second-submission block. No DocuSeal send.

## [Unreleased] — 2026-11-07 (BB_CONFIG_API_KEY fail-closed contract test)

### Security
- No new credential and no fallback key. `0d5534a` already removed the hardcoded `BB_CONFIG_API_KEY`. `POST /api/config/bluebubbles-url` and `PATCH /api/bb-health/update-url` still require an admin session, machine auth (`GAS_API_KEY` / `LEADS_INTERNAL_TOKEN`), or an explicitly configured `BB_CONFIG_API_KEY` compared with `secrets.compare_digest`. A presented key when that setting is unset is `503`. A non-string `api_key` on the health route is the same denial (`503` when unset, `401` when a key is configured) instead of a `500`. An admin session or machine key still wins over a junk body key.

### Tests
- Added `tests/test_bb_config_key_fail_closed.py` to the CI contract list. It covers the unset-key `503`, a wrong key `401`, a matching configured key, machine auth, an admin session with no frontend key, and the absence of a fallback key in the dashboard script and URL-sync files.

## [Unreleased] — 2026-11-07 (merge origin/main into #308)

### Changed
- **Merged `origin/main` at `1efc45d`.** Merge commit only (no rebase). The only conflict was this file. Every entry from both sides is kept.
- **Manatee Clerk identity gate rechecked after the merge and left as-is.** `manatee_clerk_identity_problems` still requires `booking_number_shapes == {mc_case_v1:<sha256>: rows}` (full SHA shape only, no other family) and `status_buckets == {"": rows}` with an integer count. `{}`, `{"": 0}`, and `{"": "invalid"}` still fail. The row stays `requested`. No source status change.

## [Unreleased] — 2026-11-07 (Lee co-signer discovery: Codex 11/7 findings on #280)

### Fixed
- **The Lee clerk provider stays on Lee, FL (P2).** With public HTTP on, `_provider_clerk` sent any arrest's case number to `matrix.leeclerk.org` without checking county or state. Case numbers are not unique, so a matching Lee case could add unrelated parties to a Collier or Lee (GA) contact document. The provider now uses the same Lee, FL guard as the property appraiser (`is_lee_florida`, blank state only as the legacy Florida default) and returns `skipped` before any request. Lee arrest writes and the queue are unchanged.
- **A blank bond state is Florida only for a Florida county (P2).** `_samePlaceBond` treated a missing state as a match for every requested state, so an explicit Lee, GA card could open a state-less Lee row, show that defendant, and (for a manual booking with no arrest) use that name under the GA scope. A blank state now matches an explicit `FL` request only when the bond's county is one of the 67 Florida counties. Any other explicit state fails closed. Booking-only fallbacks in the drawer, the prospective-bond search, and discovery run only when the caller gave no place.

### Tests
- `test_codex_1107_p2_clerk_provider_skips_non_lee_florida` (Collier FL, Lee GA, Lee SC) and `test_codex_1107_p2_clerk_provider_still_queries_lee_florida` in `tests/test_lee_indemnitor_discovery.py`. The skip cases fail on `6a27f7f` (the clerk URL is requested). The Lee, FL guard passes on both.
- `test_codex_1107_p2_blank_state_is_florida_only_for_a_registry_county` + `tests/js/candidate_scope_sim.js`. On `6a27f7f` a state-less Lee row resolves for Lee, GA (including a search result) and a state-less Chatham row resolves for GA and FL. After the fix, Lee, FL still opens the state-less Lee row and Lee, GA opens only an explicit GA row.

## [Unreleased] — 2026-11-07 (merge origin/main into #280)

### Changed
- **Merged `origin/main` at `1efc45d`.** Merge commit only (no rebase). The only conflict was this file. Every entry from both sides is kept.

## [Unreleased] — 2026-11-05 (Auto-send indemnitor only; ambiguous staff premium)

### Fixed
- **The automatic pay-link text after signing goes only to the indemnitor.** With both `SWIPESIMPLE_AUTO_SEND_AFTER_SIGNING` and `SWIPESIMPLE_DISPATCH_LIVE` on, DocuSeal `auto_send` called `dispatch_invoice` without `indemnitor_only`, so a bond with no indemnitor phone and a `defendant_phone` texted the defendant. It now uses the same indemnitor-only path as portal `send_copy`. A missing or conflicting indemnitor contact is `needs_review` (`dispatch_missing_indemnitor` or `indemnitor_contact_mismatch`), nothing is claimed or sent, and the defendant is never the recipient. The 2026-11-04 owner exception is unchanged: one text, both switches default off, no retry.
- **Auto-confirm does not overwrite ambiguous staff premium fields.** `PREMIUM_AUTO_CONFIRM` treated every `resolve_locked_premium` error as "no premium" because `_bond_premium` returns None. Differing `premium_cents` and `premium_amount` (or a non-numeric, fractional, zero, or negative staff amount) was then replaced by the auto 10%. Those cases now skip as `staff_premium_ambiguous`: nothing is confirmed, signing stamps `needs_review`, and the portal returns `409 needs_review`. A blank premium and an intake estimate still auto-confirm. One readable staff premium still waits as `staff_premium_unconfirmed`.

### Tests
- `tests/test_indemnitor_self_pay.py`: auto-send indemnitor-only (defendant not texted; conflict not texted), ambiguous and malformed staff premiums not auto-confirmed, estimate still auto-confirmed. No SwipeSimple session, no live send.

## [Unreleased] — 2026-11-05 (Indemnitor self-pay P1: recipient, case id, paid status)

### Fixed
- **`send_copy` texts only the validated indemnitor.** With `SWIPESIMPLE_DISPATCH_LIVE` on, `POST /api/portal/{token}/invoice-link` no longer falls back to `defendant_phone` or `defendant_email` when the indemnitor contact is missing. The recipient is the indemnitor phone or email on the bond (both spellings and the nested `indemnitor` map). Two different indemnitor values is `409 indemnitor_contact_mismatch`. None is `409 dispatch_missing_indemnitor`. Neither path sends. A dry run with the dispatch switch off is unchanged and still sends nothing.
- **Legacy `Bond_Case_ID` mismatches fail closed.** Bond lookup reads `bond_case_id` and legacy `Bond_Case_ID` on each document. A populated disagreement, including one document that stores both spellings with different values, or `bond_cases` holding only `Bond_Case_ID: A` while `active_bonds` holds only `Bond_Case_ID: B`, is `bond_case_id_mismatch`. `Bond_Case_ID` is read only.
- **A handled installment refreshes `premium_paid`.** Plan posting (`post_gateway_event` → `apply_plan_payment`) does not call `record_provider_payment`, so the last installment left `premium_paid` false. The plan-payment transaction now refreshes it after the installment row is written, and a plan refund refreshes it again. `premium_paid` is set only when clean collected cents reach the confirmed premium. A partial installment does not set it. A reversed installment row counts as zero (it is the same row, not a second refund).
- **A settled down-payment invoice is not offered again.** After the down payment, `premium_paid` stays false and `payment_status` can stay `sent` while `last_payment_status` is `approved`. The portal no longer returns that invoice link, and it does not create another one for the same reference (`409 invoice_settled`). An unpaid invoice is still returned. A charge whose reference is the booking stamps `settled_invoice_number` / `settled_invoice_status` / `settled_invoice_transaction_id`. A reversal of that transaction marks the invoice `reversed`.

### Security
- **The one automatic pay-link text after signing stays.** Brendan O'Neal approved it on 2026-11-04. `SWIPESIMPLE_AUTO_SEND_AFTER_SIGNING` and `SWIPESIMPLE_DISPATCH_LIVE` both default off. When both are on, DocuSeal completion texts the staged invoice link once through `dispatch_invoice`'s one-send claim. A failure is `needs_review` and is not retried. Documented in `AGENTS.md` (prime directive 6 and the env table) and on `step_auto_send`. It does not authorize any other automated client outreach.

### Tests
- `tests/test_indemnitor_self_pay.py`: legacy case-id mismatch, indemnitor-only `send_copy` (defendant never chosen; missing contact does not send), settled vs unpaid down-payment invoice, partial vs final installment `premium_paid`. No SwipeSimple session, no live send.

## [Unreleased] — 2026-11-04 (Indemnitor self-pay invoice link from the portal)

### Added
- **`POST /api/portal/{token}/invoice-link` (indemnitor self-pay, §2.2).** An indemnitor token gets the bond's own locked SwipeSimple invoice link. The amount comes only from the bond's confirmed premium (`premium_confirmed_amount`, or the confirmed down payment on a financed plan); anything in the body is ignored. An existing verified link (`/invoices/` path on swipesimple.com, bound to this bond, matching cents) is returned as is; otherwise one invoice is created through the existing one-invoice-per-bond claim. Errors are `{ok:false, error}` and never carry a URL: 401 `token_invalid_or_expired`, 403 `role_not_indemnitor`, 404 `bond_not_found`, 409 `bond_ambiguous` / `missing_booking_number` / `premium_unconfirmed` / `premium_estimate_unconfirmed` / `amount_mismatch` / `already_paid` / `needs_review` / `staff_test_case_invoice_disabled`, 202 `in_progress`, 503 `invoicing_unavailable` / `session_expired`, 429 `rate_limited` (5 per minute per token, `Retry-After: 60`). `send_copy` texts the link only when `SWIPESIMPLE_DISPATCH_LIVE` is on and otherwise logs a dry run.
- **`PREMIUM_AUTO_CONFIRM` (default off).** When on, the invoice-link endpoint confirms an unconfirmed premium at max($100, 10% of the filed bond) with `premium_confirmed_by: "auto"`, paid in full, through the same transaction and audit as staff confirmation. It never overwrites a staff confirmation and is idempotent.
- **Auto-confirm at signing (same `PREMIUM_AUTO_CONFIRM` switch).** New DocuSeal completion step `auto_confirm`, run before `share_invoice`, confirms the same max($100, 10%) premium, paid in full (`confirmed_by: "auto"`, audit reason `auto_10pct`, audit source `auto_10pct_signing`). The after-signing link text therefore no longer depends on the portal being opened. It never overwrites a staff confirmation (`skipped` / `already_confirmed`) and is idempotent with the completion lease: guarded writes plus a lease-owned step stamp. If the bond is not found, ambiguous, or does not match the packet's bond id, or the bond amount is missing, zero or negative, unparseable, or disagrees across the bond case, active bond, and packet, the step is stamped `needs_review`. In that case the premium stays unconfirmed, so no invoice is staged and no text is sent. Transient write errors retry up to 3 times, and `share_invoice` waits for them, before the step goes to `needs_review`. With the switch off the step writes nothing. It is not a required step, and staff test packets and historical packets skip it.
- **New auto-confirm skip codes** `bond_amount_unparseable` and `bond_amount_ambiguous`, for both the portal endpoint and signing. Before, an unparseable amount was treated as missing, and only the first non-blank amount was used. On the portal endpoint, either code now returns `409 needs_review` instead of `premium_unconfirmed`.
- **`confirmed_by` in the invoice-link response is now `"auto"` or `"staff"`**, never the staff member's name or email.
- **`SWIPESIMPLE_AUTO_SEND_AFTER_SIGNING` (default off).** New DocuSeal completion step `auto_send`: after signing and the share step, text the bond's invoice link once. It runs only when this switch and `SWIPESIMPLE_DISPATCH_LIVE` are both on, uses the existing one-send dispatch claim, and moves a failed send to `needs_review` (never retried automatically). `DOCUSEAL_COMPLETION_LEGACY_PAYMENT_LINK` is unchanged and stays off.
- **`premium_paid` from recorded payments.** When clean recorded charges minus refunds for a booking reach the single agreed confirmed premium, `premium_paid` is set on `bond_cases` and the `active_bonds` mirror (`premium_paid_at`, `premium_paid_source: "payments_total"`, `premium_paid_transaction_id`) inside the payment-log transaction, and the audit event records `premium_paid_change`. A refund that drops the total below the premium reopens it (`premium_paid_reopened_at`, `premium_paid_reopened_transaction_id`); a charge never clears a flag staff set. Audit history is kept.
- **`scripts/installment_invoices_pause.py` (read only).** Reads the `installment_invoices` automation switch and counts due installments with `SHAMROCK_MONGO_RO_URI`, then prints the staff toggle (`POST /api/automation/toggle/installment_invoices`) that pauses or resumes installment invoices and texts. It writes nothing.

### Changed
- **The client portal never shows a static payment link.** `GET /api/portal/{token}/payment-link` and the portal status return only the bond's own verified invoice link with the confirmed amount due; with no link the portal shows "Call (239) 332-2245". The portal's Pay button calls the new invoice-link endpoint.
- **Bond lookup by booking number is alias-aware.** `_load_bond_by_id` and the portal read `booking_number` and, only when it is blank, the legacy `Booking_Number` (read only, never written), match whitespace-padded values, dedupe by `_id`, and fail closed with `bond_ambiguous` on more than one match.
- **The dispatch text quotes the invoice amount due**, and a dispatch held as `needs_review` is never re-claimed or resent (`dispatch_needs_review`).
- **Payment-webhook receipt texts are dry runs unless `SWIPESIMPLE_DISPATCH_LIVE` is on.**

### Security
- **Staff portal routes need a staff session or machine key.** `POST /api/portal/generate`, `GET /api/portal/tokens/{booking}`, `POST /api/portal/revoke` and `POST /api/portal/send-link` answer `401 {"error": "staff_auth_required"}` otherwise (`pin_middleware` leaves `/api/portal` open for the token routes). Recovery sessions are refused. `created_by` comes from the session, never the body.

### Tests
- `tests/test_indemnitor_self_pay.py` (added to the CI list): lookup, link verification, every endpoint error, rate limit, create-once, auto-confirm (portal and at signing: 10% and the $100 floor, never over staff, idempotent rerun, every needs_review path, transient retry, no invoice or text on review), the auto-send step, staff auth, `premium_paid` set/reopen/idempotent, and the read-only pause script.
- `tests/test_payment_log_claims.py`: receipt text is a dry run with `SWIPESIMPLE_DISPATCH_LIVE` off. `tests/test_swipesimple_locked_amount_e2e.py`: portal prefers the staged invoice and never falls back to a static link.
- `tests/_fake_mongo.py`: `$regex`/`$options`, `sort`, `to_list`, and `insert_one(session=...)`.

## [Unreleased] — 2026-11-04 (Paperwork /done shows the pay step)

### Added
- **The paperwork completion page is no longer a dead end.** `/done` on paperwork.shamrockbailbonds.biz loads the packet and bond and shows what this role finished, which roles still need to sign (role only), and the next steps after release. Office contact stays on the page as a supplement: call (239) 332-2245, text (239) 955-0178, walk-in Mon-Fri 9-5, phones 24/7.
- **The pay button uses the existing locked-amount SwipeSimple invoice.** It is rendered only when that role's signature is recorded, the signer is not voided or unverified, identity verification passes, and the payments-code invoice checks accept the stored link (amount, booking, bond id, host). The dollars shown are the confirmed down payment on the bond. Query-string amounts are ignored. A missing packet, a database error, or a bond lookup failure shows a generic message and no pay link. The page does not call SwipeSimple or send DocuSeal email or SMS.

### Tests
- `tests/test_paperwork_done.py`: pay step hidden when unsigned, unverified, or voided; shown with the server amount when allowed; pending co-signers listed by role; load-failure path. No SwipeSimple charge and no DocuSeal send.

## [Unreleased] — 2026-11-04 (Paperwork handoff token skips the second PIN)

### Added
- **A verified indemnitor, co-indemnitor, or defendant can open paperwork with a single-use handoff token instead of a second PIN.** The portal opens `paperwork.shamrockbailbonds.biz/?role=&case=&mode=&ht=<token>`. `POST /api/portal/handoff/consume` checks the signature, the 15-minute window, the case, and the signer, then consumes the `jti` once. The signed claims are authoritative. A `role` or `case` query hint that disagrees falls back to the PIN and grants nothing. `mode=add-cosigner` opens the existing co-indemnitor ID step and does not revoke a co-signer link or a DocuSeal packet. `mode=id-upload` is passed through only when that handler is already present. Contract: `docs/contracts/paperwork-handoff-token.md`.
- **The path is off unless `PAPERWORK_HANDOFF_ENABLED` is on.** The HMAC key is `PAPERWORK_HANDOFF_SECRET`. Neither value is added to compose, deploy, or `.env`. Minting stays `POST /api/portal/handoff-token` (`{case_id, role, person_id}` → `{token, expires_at}`) and is not implemented in this change. A POA number is not part of the token. Signer ID scans are insert-only. Handoff audits are insert-only and do not store a name, phone, email, or the token. No ID scan means no DocuSeal URL. A voided or unverified signer gets no session and no DocuSeal URL. This response never includes a pay link.

### Tests
- `tests/test_paperwork_handoff_token.py` (on the CI list): bad signature, expired, over-long lifetime, missing secret, flag off, replay, voided signer, unverified identity, unverified submitter, person mismatch, role hint mismatch, case hint mismatch, mode hint ignored, happy path for each role, no scan means no DocuSeal URL, POA change, add-cosigner routing, id-upload passthrough, OCR only after a consumed token, insert-only scans, audit retention, PIN fallback, and query params without `ht`.

## [Unreleased] — 2026-11-05 (id-upload attempt cap and persist gate)

### Fixed
- **An id-upload that loses its session during OCR is not saved.** The scan row is written only when the portal pin is still verified, not voided, not revoked, and `expires_at` is still later than the write. A revocation or expiration while OCR is running appends nothing and returns no signing URL.
- **Id-upload OCR uses the co-signer attempt cap and cooldown.** `SCAN_ATTEMPT_CAP` and `SCAN_COOLDOWN` are reserved with one conditional update before the scanner runs. The next try is `429` `scan_attempt_cap` or `scan_cooldown`, and that try does not call OCR. A read that finds no name still consumes the attempt and does not save a row.
- **Audit counts come from the update that stored the row.** Each `id_upload_saved` event uses the array length returned by that update, so two overlapping uploads record `0→1` and `1→2` rather than two copies of `0→1`. Events are inserted. Earlier audit rows are not removed.
- **A PDF is rasterized before OCR.** The first page is turned into a PNG with PyMuPDF, which this repo already depends on. A PDF that cannot be read, and any upload that yields no name, returns `scan_unreadable` with `saved: false` and does not append a scan. The page says to upload a photo of the ID.

### Tests
- `tests/test_paperwork_id_upload.py`: revocation and expiration during OCR, the attempt cap and the `429`, an unreadable scan that still counts, a PDF rasterized before OCR, and concurrent uploads whose audit transitions match the stored rows. No DocuSeal send and no SwipeSimple charge.

## [Unreleased] — 2026-11-05 (id-upload fails closed on bad sessions)

### Fixed
- **An id-upload session with a missing or unparsable `expires_at` is refused before OCR.** `POST /api/portal/id-upload` no longer treats a `ValueError` from `datetime.fromisoformat` as a still-valid bearer, and a session with no expiration is expired. Neither case runs OCR or appends a scan.
- **A superseded packet is closed for id-upload.** The check uses the same closed-packet rule as the co-signer lifecycle (`superseded: true`, or `status` / `docuseal_status` / `packet_status` of `superseded`). OCR does not run, and the obsolete packet does not gain a scan. The packet is still matched by `packet_id`, so a POA number change does not void the link.
- **The id-upload audit records the session count and the packet count separately.** `old_state` and `new_state` store `session_id_scan_records` and `packet_id_scan_records`. The event also stores `session_id` from the portal pin `_id`, not the bearer token. A packet that already has another signer's scan is not described as `0→1`. The audit row is inserted. Earlier audit rows are not removed.

### Tests
- `tests/test_paperwork_id_upload.py`: `test_garbage_or_missing_expiration_is_rejected_before_ocr`, `test_superseded_packet_is_rejected_before_ocr`, `test_audit_records_session_and_packet_scan_counts_separately`. No DocuSeal send and no SwipeSimple charge.

## [Unreleased] — 2026-11-04 (Paperwork launch mode id-upload)

### Added
- **`mode=id-upload` on the paperwork launchpad opens only the ID upload step.** `paperwork.shamrockbailbonds.biz` (`dashboard/routers/pin_portal.py`) treats `mode=id-upload` as its own page. The page posts the photo to `POST /api/portal/id-upload`. It does not show the phone PIN, the signing-link box, the in-person signer, or a completion screen. `inperson`, `ipad`, and `kiosk` are unchanged. Any other `mode` still opens the normal flow.
- **Each upload is inserted.** A verified portal session is required before the server runs OCR. A missing, unverified, expired, voided, or revoked session is refused, and so is a session whose packet is voided. The photo is read on the server. A JSON body is not a scan. The new row is appended to `id_scan_records` on the session and, when the packet is still active, on that packet. `id_scan`, `id_ocr`, `id_extracted`, `id_scan_history`, and other signers' scans are left as they were. An `id_upload_saved` audit row is inserted. Older audit rows are not removed. The packet is matched by `packet_id`. A POA number change does not void the link.
- **This mode does not issue a signing URL or a pay link.** The page and the JSON response do not include a DocuSeal URL or a SwipeSimple URL. Client-supplied name or ID number fields are ignored. The stored row keeps the scanned name and issuing state only. No DocuSeal send and no SwipeSimple charge.

### Tests
- `tests/test_paperwork_id_upload.py` (on the CI list): id-upload shows only the ID step, a second upload appends, invalid and voided tokens are refused before OCR, no DocuSeal URL or pay link is returned, a POA change still accepts the upload, and an unknown mode falls back. Signer email is `admin@shamrockbailbonds.biz`. Records are `TEST-` prefixed.

## [Unreleased] — 2026-11-03 (Manatee Clerk write smoke: checkable aggregates)

### Added
- **`scripts/smoke_evidence_check.py` now reports what the Manatee Clerk write smoke expects.** It adds these PII-free counts: `booking_key_internal`, `internal_key_valid` (the exact `mc_case_v1` / `md_dedupe_v2` pattern from `core/booking_identity.py`), `with_case_number`, `with_obts_number` and `booking_equals_case_number`. A valid internal key appears in `booking_number_shapes` as `mc_case_v1:<sha256>` and the digest is never printed. The read-only projection adds `booking_key_internal`, `case_number` and `obts_number`. No name, DOB, key, case or OBTS value is printed, and the script still never writes. Before this change, the requested Manatee Clerk smoke could not be confirmed from the script's output.

### Changed
- **The Manatee Clerk (FL) smoke request (`docs/recon/smoke_evidence.json`) is updated.**
  - `expect` now names the new counters.
  - `blocked_on` now says the scraper is merged (#177 2026-10-14, #256 2026-10-16) and is waiting on a VPS deploy. Hetzner deploys are blocked by a full disk as of 2026-11-03.
  - `COUNTY_SOURCE_CONTRACT_MATRIX.md` is regenerated.
  - The status stays `requested`, and Health stays `unverified`. No county or source state changes, and no fail_closed scope is touched.
- **`docs/recon/FL_MANATEE_CLERK_SCRAPER_2026-10-10.md` is updated.**
  - `Status` is now documented as `""`, which matches #256 (it was `Unknown`).
  - A new "Leads Ops write smoke" section gives the run commands and the expected aggregates.

### Fixed (Codex 11/5 on #308)
- Tests: `test_codex_1105_*` in `tests/test_home_county_smoke_evidence.py` (wrong family, blank-status count, helper names). Fail on `e1dc403` for the cases the old gate accepted.
- **Manatee Clerk smoke accepts only the Manatee key family (P2).** `internal_key_valid` counted any internal family, so a result with only valid Miami-Dade `md_dedupe_v2` keys still passed. The gate now requires `booking_number_shapes` to be exactly `{mc_case_v1:<sha256>: rows}`.
- **Blank status evidence must count every row (P2).** `status_buckets: {}`, `{"": 0}` or `{"": "invalid"}` used to pass. The gate now requires exactly `{"": rows}` with an integer count.

### Fixed (Codex 11/4 on #308)
- **Manatee Clerk identity counters are enforced (P2).** A `passed` Manatee Clerk row was accepted with `booking_key_internal: 0`, `internal_key_valid: 0`, no case numbers and `booking_equals_case_number: 1`, because `prod_mongo_aggregate` checked only rows and blank/duplicate keys and `one_shot_run` only writer stats. `smoke_evidence_check.py` now has `IDENTITY_GATES` with `manatee_clerk_identity_problems()`: rows >= 1; blank, duplicate, booking_equals_case_number and with_booking_date all 0; booking_key_internal, internal_key_valid, with_case_number and with_charges all == rows; `status_buckets` blank only. Missing or non-integer counters fail closed. The script prints `identity_gate` and `identity_problems` (counter names only) and exits 3 with `result: identity_failed`. `build_recon_matrix.py` applies the same gate to a passed Manatee Clerk write row for either method. Other sources are unchanged. The Manatee Clerk row stays `requested`; its `expect` and the recon doc name the gate.
- Tests: `test_codex_1104_*` in `tests/test_home_county_smoke_evidence.py` (34 cases); 32 fail on `f5cac40`, and the 2 good-counter guards pass on both.

### Fixed (Codex 11/3 on #308)
- **The internal-key check now requires a full match.** `internal_key_valid` and the masked `<family>:<sha256>` shape now use `pattern.fullmatch()`, the same check as the writer's `internal_natural_key()`. Before, `re.match` with `$` accepted a key with a trailing newline and counted it as valid evidence.

### Tests
- `tests/test_home_county_smoke_evidence.py`:
  - `test_smoke_evidence_check_reports_manatee_clerk_internal_key_fields`
  - `test_smoke_evidence_check_internal_key_needs_a_full_match`
  - `test_manatee_clerk_smoke_row_names_the_checkable_fields`

## [Unreleased] — 2026-11-05 (Lee co-signer discovery: Codex 11/5 findings on #280)

### Fixed
- **Drawer scopes candidates to the selected arrest (P1).** When two pipeline bonds share a booking number across counties, `loadCandidates` used a booking-only `_data.find()`, so opening either card loaded and approved against the first bond's county/state. Cards now carry `data-county` / `data-state`; `openDetailFromCard` passes that identity into `_currentScope`. Bond lookup prefers the place match (`_findBondByIdentity`), candidate GETs include that county/state, and the scope cache is keyed by booking|county|state. Approval still posts the returned county/state, so it can no longer validate against the wrong contact doc. Lee arrest writes and the queue are unchanged.

### Tests
- `test_codex_1105_p1_drawer_scopes_candidates_to_selected_arrest` + `tests/js/candidate_scope_sim.js` (on the CI list via `test_lee_indemnitor_discovery.py`). Fails on `fa76e88`.

## [Unreleased] — 2026-11-04 (Lee co-signer discovery: Codex 11/4 findings on #280)

### Fixed
- **Contact retention runs when discovery is off (P2).** `purge_unreviewed_candidates` was only called from the `lee_indemnitor_discovery` batch, so disabling that service stopped the purge and expired unreviewed/rejected rows on mixed docs (no doc-level TTL) kept PII. A new `contact_candidate_retention` cron (hourly) runs the purge on its own. It is `always_on` (a new `CronDef` field, default `False`) and is not gated by `automation_config` or `INDEMNITOR_DISCOVERY`. Every other cron keeps its gate. The batch still purges too (idempotent).
- **Same-address provider matches the address before capping (P2).** The ZIP-only query was limited to 25 unsorted rows before the normalized-address check, so a household row outside the first 25 in a busy ZIP was missed. `_same_address_rows()` now scans the ZIP in `_id` order, keeps only rows whose `address_key` matches, and caps the matches at 25. The scan is bounded at 5,000 rows so a huge ZIP cannot stall the worker.
- **The discover wrapper propagates a typed failure (P2).** `ContactDiscoveryService.discover()` always returned `success: true` and dropped `discovery_error`, so `POST /api/contacts/discover` answered 200 and the UI said "Discovery finished" when nothing ran. A `failed` run now returns `success: false`, `discovery_error` and `error` (the typed code, e.g. `ARREST_READ_FAILED`), and the route returns 503 with the code only. Both UIs already show an error when `error` is set. Complete runs are unchanged.

### Tests
- 9 `test_codex_1104_*` cases in `tests/test_lee_indemnitor_discovery.py` (already on the CI list). 7 fail on `e15d78b`; the 2 guards (gated crons still skip when disabled; a complete run stays `success: true`) pass on both.

## [Unreleased] — 2026-11-04 (Lee co-signer discovery: Codex 11/3 findings on #280)

### Fixed
- **A failed arrests read no longer falls through to caller identity (P1).** `_resolve_arrest()` returned `None` for both "no arrest" and "the read failed", so a transient arrests read error on a real booking ran providers with the caller's name and address and stored them under that arrest. A failed read now raises `ArrestReadFailed`. `run_discovery` returns `failed` / `ARREST_READ_FAILED` with no provider run and no write, and the log carries the code only. The ambiguous no-county path previously returned terminal `identity_ambiguous` here; it now also returns retryable `failed`. A genuinely absent arrest (a `MANUAL-*` lead) still uses caller input. The Lee cron passes the claimed arrest, so arrest writes and the queue are unchanged.
- **Status-less legacy candidate rows expire (P2).** `unreviewed_expire_at()`, `_expired_row_conditions()` and `_row_is_expired()` treated a row with no `review_status` as non-expiring, so pre-review rows could keep PII indefinitely. A missing, `null` or `""` status now counts as unreviewed. The `$pull` matches `review_status: {$in: [rejected, unreviewed, null, ""]}`, and Mongo's `null` also matches a missing field. Reviewed and approved rows are never purged. No migration and no data change outside the normal purge.

### Tests
- `tests/test_lee_indemnitor_discovery.py`:
  - `test_codex_1103_p1_failed_arrest_read_fails_closed` (with county + state, county only, and no place)
  - `test_codex_1103_p1_failed_arrest_read_logs_no_identity`
  - `test_codex_1103_p1_route_with_failed_arrest_read_writes_nothing`
  - `test_codex_1103_p1_absent_manual_arrest_still_uses_caller_identity` (guard)
  - `test_codex_1103_p2_status_less_legacy_rows_expire`
  - `test_codex_1103_p2_status_less_rows_get_a_ttl_and_reviewed_never_do`
  - `test_purge_removes_only_expired_unreviewed_rows` is updated: it had asserted the old keep-status-less behavior.

## [Unreleased] — 2026-11-03 (Lee co-signer discovery: Codex 11/2 findings on #280)

### Changed
- **Merged `origin/main` at `d9f3760` (#283 co-signer bond mirror fields and blocked down payment).** It is a merge commit with no rebase. The only conflict was this file, and both entries are kept.

### Fixed
- **P1: the resolved arrest's defendant name is kept (`run_discovery`, `_fill_blank_identity`).** When county and state resolve a stored arrest, the arrest's `full_name`/`defendant_name`, `address`, `dob` and `zip` win. A caller value (drawer, manual request, Add Lead) fills a field only when the arrest leaves it blank, for example a `MANUAL-*` lead with no arrest row. A blank caller value never clears anything. When a caller value differs, it is dropped and only the code `caller_identity_ignored` and the field names are logged, never values. The property, skip-trace and prior searches and the saved candidates therefore always belong to the arrest's own defendant. Address is included because the 10/30 `defendant_link` anchor is the booking address. County, state and booking handling is unchanged.
- **P2: transient public-provider failures are retried, not marked complete.** The property appraiser, clerk and skip-trace providers now return typed statuses: `source_timeout`, `source_connection_error` and `source_http_5xx` (transient), and `source_http_4xx`. Before, a 5xx page was parsed as an empty result. When any provider is transient, the run is `failed` with error `public_source_transient`. A public provider that raised something unexpected gives `public_source_failed`. Both use the existing bounded retry: `status: retry` with 15/30 min backoff, then terminal `failed` after `MAX_DISCOVERY_ATTEMPTS` (3). Earlier rows from that provider are kept, and the contacts doc is not cached as complete, so a manual refresh runs again. Hard 4xx, `egress_block` (401/403/429 or a challenge page) and `tls_cert_invalid` stay visible in `providers_run`. They are not retried or worked around: there are no proxies, UA changes or CAPTCHA.
- **P2: booking matches are read before the name-match limit (`_provider_prior`).** Each prior collection is read twice: first exact-booking clauses (`PRIOR_READ_LIMIT` = 25), then name clauses (25), de-duplicated by `_id`. A common name with more than 25 historical rows can no longer push the booking-linked co-signer out of the result. Family collections are still read by booking only. A failed read still raises `prior_read_failed`.

### Tests
- `tests/test_lee_indemnitor_discovery.py`, `test_codex_1102_*` (18 cases):
  - **P1:** a caller name never replaces the arrest name (route, cron and direct); a caller address can't link a stranger; blank caller values never clear the arrest; a caller name is used only when no arrest exists.
  - **P2 transient:** timeout, connection error and 503 give `retry`, not `complete`; retries are bounded and then terminal; transient-then-success completes; a manual refresh after a transient failure is not served from cache; 404 and 403 blocks are visible and not retried; an unexpected provider error is retried.
  - **P2 prior:** a booking match survives 30 name-only rows in `indemnitors` and in `intakes`; booking reads run first and name reads stay bounded.
- Against the `5963871` sources (with only the three new constant names shimmed in), 15 of the 18 fail on assertions. The 3 that pass are guards for behavior that was already correct: blank caller values, the `MANUAL-*` name, and the 403 block.
- All Lee arrest-write stall and failure tests stay green.

## [Unreleased] — 2026-11-02 (Lee co-signer discovery: Codex 10/30 findings on #280)

### Fixed
- **P1: public-record candidates must be tied to the defendant (`dashboard/services/contact_discovery.py`).** A property-appraiser or clerk page can list many people. A person on it is kept only when their published address is the defendant's own: same house number and street, same ZIP as the booking address. The row then carries `defendant_link: "shared_address_zip"`. The candidate's own phone or address is no longer treated as a link. Without a defendant address and ZIP on the booking, these providers return no candidates. Each person's text window now ends where the next name starts, so a row can't borrow the next row's address. Unlinked public-record rows are fail-closed everywhere: they are dropped on merge (including rows stored before this fix), hidden from `GET /api/contacts/{booking}`, refused on approve with 409 `candidate_unlinked` (reject is still allowed), and skipped by outreach (`defendant_link_ok`). Drops are logged as a count and the code `defendant_link_missing` only.
- **P2: conflicting or unregistered county/state labels are refused (`place_problem`).** A county label that names its own state (`Lee (GA)`, `Lee County, GA`, `Lee, Georgia`) and differs from the separate state, or a label that isn't a state, gives `county_state_conflict`. A Florida place whose county isn't one of the 67 (`Manatee Clerk`, a typo) gives `county_not_in_registry`. `canonical_place` returns no place, so `contact_identity` is `None`. `run_discovery` returns that `discovery_status` with no contacts read or write and no queue row. The contacts GET, discover and review routes return 400 with the code. The cron marks the booking terminal. The dashboard shows a message for each code. The 67-county list is a pure `FL_COUNTIES` tuple in `dashboard/services/place_identity.py`, tested against `REGISTERED_COUNTIES` minus `NON_COUNTY_SOURCE_SCOPES`. The Lee arrest write path is unchanged.

### Tests
- `tests/test_lee_indemnitor_discovery.py`, `test_codex_p1_*`: multi-result page with an unrelated owner and a name-only row; no defendant address; different house or ZIP; merge drops unlinked rows; an unlinked row can't be approved (409) or texted, and reject still works; GET hides it.
- `test_codex_p2_*`: six conflict labels and four non-registry places fail closed through `place_problem`, `canonical_place` and `contact_identity`; ten consistent places still resolve; registry parity (67); `run_discovery` refuses with no write, for both arguments and a stored arrest; GET, discover and review return a typed 400 and write nothing.
- `test_enabled_http_uses_plain_request_and_keeps_anchor` now gives the defendant address the fixture owner shares, and asserts `defendant_link`.
- Against the `cb48dc8` sources, 24 of these tests fail (all except the registry-parity guard).

## [Unreleased] — 2026-10-30 (Lee co-signer discovery: merge main 2833a40 and prove Lee writes never stall on the queue, #280)

### Changed
- **Merged `origin/main` at `2833a40` (#305 ingestion-log wiring, #300 Lee County HQ staff auth).** The #305 `log_ingestion` call in `BaseScraper.run()` and the co-signer marker in `MongoWriter.write_records` touch different code, and both run on every Lee scrape. The marker rides in the arrest upsert's `$setOnInsert`. The ingestion-log entry is written after the writers return. A queue failure leaves the run `ok`, with the row counted in `ingestion_log`. No runtime code changed: the write path already fails open and has no await, thread, sleep, socket or extra Mongo call to time out.

### Tests
- `tests/test_lee_indemnitor_discovery.py` runs a whole Lee `BaseScraper.run()` through the real `MongoWriter.write_records` and `log_ingestion`:
  - `test_lee_run_queues_cosigner_marker_and_logs_ingestion`: a normal run carries the marker and logs one `ok` ingestion entry with count 1.
  - `test_arrest_write_survives_cosigner_queue_failure`: the hook raises, the place check raises, the hook import fails, or the hook returns a non-dict. The row is still upserted with no marker. The run is `ok`, with 1 scraped and 1 new, and is logged with count 1. Logs carry no booking or name.
  - `test_arrest_write_survives_cosigner_queue_mongo_error`: the marker path or a queue collection raises `ServerSelectionTimeoutError`, `AutoReconnect` or `OperationFailure`. The row is still written and the run counted. The cron's own claim on a Mongo error returns `failed=1` without raising.
  - `test_arrest_write_does_not_stall_on_cosigner_queue`: the hook runs with socket connect, `Thread.start`, `time.sleep` and event-loop entry made to fail. The hook module has no `async`, `await`, sleep, thread, socket or Mongo client.
  - Mutation check: with the `try/except` guards removed, the failure and Mongo-error cases fail. With a `time.sleep` in the hook, the stall test fails.

## [Unreleased] — 2026-10-29 (Lee co-signer discovery: read prospective_bonds & active_bonds, Codex round 7 on #280)

### Fixed
- **Prior-Shamrock discovery now reads `prospective_bonds` and `active_bonds` in `_provider_prior`.** Co-signers attached to a booking via `POST /api/indemnitors/create` or stored directly on bond rows (`indemnitors[]`, nested `indemnitor`, and top-level `indemnitor_*` fields) are parsed by `_bond_prior_rows` and returned as `prior_shamrock` candidates on both same-booking refreshes (when the bond carries the arrest's county and state) and subsequent re-arrests (when the defendant name and a shared defendant anchor match). `POST /api/indemnitors/create` also persists the arrest's `state` and defendant anchor fields (`defendant_dob`, `defendant_phone`, `defendant_address`, `defendant_zip`) when starting a new `prospective_bonds` record from an arrest lead.
- **Manual discovery retains state across Add Lead, candidate loading, and Refresh discovery (`dashboard/sl-prospective.js`, `dashboard/routers/prospective_bonds.py`).** `submitAddLead` sends the resolved state (`FL` for registered Florida counties or explicit `alState`) to `POST /api/prospective-bonds`, which persists `state` on the prospective bond document; `loadCandidates` and `discoverContacts` cache and reuse the county/state/name scope so subsequent **Refresh discovery** clicks on `MANUAL-*` bookings never omit `state`.

### Tests
- `tests/test_lee_indemnitor_discovery.py`: `test_prospective_and_active_bonds_cosigners_surface_on_refresh_and_rearrest`, `test_indemnitor_create_endpoint_persists_bond_cosigner_visible_to_discovery`, and `prospective_bonds`/`active_bonds` coverage in `test_partial_prior_read_failure_marks_the_run_failed`.

## [Unreleased] — 2026-10-29 (Lee co-signer discovery: durable review audit and Add Lead name, Codex round 6 on #280)

### Fixed
- **A candidate review never lands without its immutable audit record.** `review_candidate` writes the contacts update (status, `review_pin`, `review_log` entry, `discovery_rev` bump) and the `audit_events` record (`contact_candidate_reviewed`, deterministic `_id` `contact-review:<doc>:<candidate>:<rev>`, linked from the row as `review_audit_id`) in one multi-document transaction, re-reading the doc and re-checking `discovery_rev` inside it. If the audit insert or the commit fails, the transaction aborts, the status is unchanged and the route returns 503 `audit_failed`. Without a replica set or Atlas the route returns 503 `audit_unavailable` and writes nothing (fail closed). The best-effort audit copy and `audit_mirrored` are gone. Logs carry only codes and error types.
- **Add Lead discovery sends the defendant name.** `addLeadDiscoverBody` now sends `full_name` with the booking, county and state, so a `MANUAL-*` booking (no arrest record) can still be searched by name. With no name it does not run and staff see why. The name is sent in the body only and is never logged. The drawer shows a clear message for the new 503 codes.

### Tests
- `tests/test_lee_indemnitor_discovery.py`: an audit insert failure rolls the status back (no `review_log`, no audit, not an outreach target, 503, no PII in logs); no transactions or no client fails closed with nothing written; the review and audit commit together with a linked id that survives a refresh; a revision change before the transaction gives 409 with nothing written; the route returns 503 `audit_failed`; the discover route passes the name for a `MANUAL-*` booking and never logs it; Add Lead (JS sim) sends `full_name` for FL, form-state and `MANUAL-*` leads, refuses with `name_required` when blank, and shows the audit error message. The fake DB now has a transaction client that rolls back on error.

## [Unreleased] — 2026-10-28 (Lee co-signer discovery: staff review action and pinned approvals, Codex round 5 on #280)

### Added
- **Staff approve/reject for discovered candidates.** `POST /api/contacts/{booking}/candidates/{candidate_id}/review` with `{county, state, decision: approve|reject, rev}`. It is behind the existing dashboard auth (not in `OPEN_PREFIXES`/`OPEN_PATHS`) and needs a staff cookie session with role `god_admin`, `admin` or `staff`; machine auth and no-session calls get 401, `sub_agent`/`recovery` get 403. The write is the same compare-and-swap on `discovery_rev` as the refresh: a stale `rev` gets 409 `stale_revision` and nothing is written. Approving or rejecting pins the reviewed phone, email, address and anchors as per-field SHA-256 digests (`review_pin`), never the values. Each decision is `$push`ed atomically into the doc's `review_log` (pseudonymous staff session id, time, old and new status, revisions; no PII) and mirrored best-effort to `audit_events`. The lead drawer shows each candidate's review status with Approve/Reject buttons that send the drawer's county, state and `discovery_rev`, and shows 409s and other errors to staff.

### Fixed
- **A refresh only carries a review forward when the contact data is unchanged.** A reviewed, approved or rejected row keeps its status only if its phone, email, address and anchors, compared after normalizing, equal the pinned values. If any of them changed, the row goes back to `unreviewed` with `review_reset = {reason: contact_changed, fields, previous_status, at}`; the log line has the field names and previous status only. Outreach (`_resolve_phone`) also requires the pin to match the row, so a changed number is never texted, even in `full_auto`, and a legacy `approved` row without a pin is not used until staff approve it again.
- **Rejected candidates are never outreach targets** and expire on the same 30-day TTL and purge as unreviewed rows, so family contact data is not kept indefinitely.
- **`GET /api/contacts/{booking}` with county and state reads a legacy booking-only doc** through the same `find_contact_doc` fallback as discovery (one legacy doc and one arrest with that booking). If it is ambiguous it returns 409 `legacy_contacts_ambiguous` and writes nothing. The response now carries `discovery_rev` and hides `review_log`.
- **Add Lead discovery always sends a state.** It uses the form's state if there is one, else `FL` only when the county is one of the 67 FL registry counties; otherwise discovery is not run and staff see why. A 409 or other error is shown to staff instead of being dropped.

### Tests
- `tests/test_lee_indemnitor_discovery.py`: pin normalization; an unchanged approval survives a refresh and stays a target; a changed phone or email resets the review, records the reason, and logs no PII; a changed number in `full_auto` is never texted; the review action writes the audit entry without PII; a stale revision is rejected and writes nothing; reject excludes the candidate from outreach and survives an unchanged refresh; old rejected rows are purged; the review route requires a staff session (open lists, 401/403, success, stale 409); bad input writes nothing; GET reads a unique legacy doc and returns 409 for ambiguous legacy docs without writing; the Add Lead state rule and error toasts via `tests/js/add_lead_discover_sim.js`, with FL list parity against the county registry.

## [Unreleased] — 2026-10-28 (Lee co-signer discovery: atomic purge and guarded refresh, Codex on #280)

### Fixed
- **The purge no longer rewrites the candidate array.** `purge_unreviewed_candidates` removes expired rows with one atomic `$pull` per contacts doc (`review_status` exactly `unreviewed` and `discovered_at` at or before the 30-day cutoff, as an ISO-date string or a BSON date). Candidates a refresh adds or reviews between the purge's read and its write are kept. Reviewed and approved rows never match the condition. A blank or garbled string stamp is never purged. The pull bumps the doc's `discovery_rev`; the TTL date and arrest candidate count are then recomputed from the doc as it is after the pull, and the TTL write is skipped if the doc has moved on again.
- **A discovery refresh no longer overwrites a concurrent change.** The refresh merge-and-write is a compare-and-swap on `discovery_rev`: if the doc changed after the run read it (another refresh, a purge, or a doc that appeared since), nothing is written, the doc is re-read, and the merge is redone on top of it, up to 3 attempts. If it is still contended, nothing is written and the run is `failed` with `discovery_error = contacts_write_conflict`, which the batch retries. A purge can no longer be undone by a refresh that read before it.

### Tests
- `tests/test_lee_indemnitor_discovery.py`: a refresh that adds rows between the purge read and write keeps them; only expired unreviewed rows are removed (ISO and BSON-date stamps; fresh, blank, garbled and status-less rows stay); reviewed and approved rows are never removed; the purge never `$set`s the array; the purge TTL write does not overwrite a newer refresh; a refresh re-merges when the doc changed after its read; a refresh does not put back rows a purge removed; a refresh that keeps losing writes nothing and goes to `retry`; a guarded insert refuses a doc that appeared after the read. The more-than-200 and paging purge tests and the Lee arrest-write queue tests are unchanged and green.

## [Unreleased] — 2026-10-28 (Lee co-signer discovery: Codex round 3 on #280)

### Fixed
- **A booking number alone never links a prior row to an arrest.** `indemnitors`/`intakes` and `intake_queue` rows matched on the booking number now need arrest-scoped county AND state equal to the arrest's. A legacy row missing either one no longer matches. The co-signer's own home `state` is still never compared.
- **Family rows need the full arrest identity.** `family_graph` and `family_relationships` rows are read by booking number only and linked only when they carry the arrest's county and state. A matching defendant name or `person_id` slug no longer links a row. FamilyTreeService rows (person name/id only) are therefore skipped.
- **Legacy booking-only contacts docs are updated in place.** Before a new scoped doc is created, a contacts doc keyed by booking only (no county or state, which is how every pre-#280 doc was written) is updated in place and given state + county; its reviewed rows are kept. This happens only when there is exactly one such doc and exactly one arrest with that booking number. Otherwise nothing is read or written, `contacts_legacy_ambiguous` is logged (code only), the batch marks the booking terminal `failed`, and the discover route returns 409 `legacy_contacts_ambiguous`. No migration, no data change outside the normal discovery write.
- **County and state are canonical before the identity and `_id`.** `lee` / `LEE` / `Lee County` / `Lee (FL)` give `Lee`; `fl` / `Florida` / `Fla` give `FL`; an unknown state gives no identity. Canonical input (`Lee`/`FL`) gives the same `contacts:v1:` id as before. `_resolve_arrest` and `GET /api/contacts/{booking}` accept the same spellings.
- **A partial read failure is a failed run, not "nothing found".** If any prior-Shamrock or same-address collection read raises, the run is `failed` with `discovery_error = prior_read_failed`, earlier rows are kept, and the batch sets the booking to `retry`. A booking whose identity cannot be resolved (`identity_ambiguous`) is marked terminal `failed` instead of being re-claimed.

### Tests
- `tests/test_lee_indemnitor_discovery.py`: booking-only rows without arrest county or state do not match; name-only, booking-only, other-county and no-state family rows are rejected and scoped ones accepted; one legacy doc updated in place keeping reviewed rows; a legacy doc for another county is not reused; two legacy docs, a booking on two arrests, or a capped scan write nothing and log only the code; batch and route handling of the ambiguous case; nine county/state spellings give the same identity and the v1 id; partial read failure gives `failed`/`prior_read_failed` and a batch `retry`; unresolvable identity is terminal; `_resolve_arrest` and the GET route accept `Lee County`/`Florida`. Lee arrest-write queue tests unchanged and green.

## [Unreleased] — 2026-10-28 (Lee co-signer discovery: Codex round 2 on #280)

### Fixed
- **An out-of-state co-signer is no longer dropped from a Lee (FL) booking.** Prior-Shamrock `indemnitors`/`intakes` rows are place-checked only on arrest-scoped fields (`defendant_*`, `matched_*`, `bond_*`, `booking_*` county/state). The bare `state`/`county` on an indemnitor row is the co-signer's home address and is no longer compared.
- **A transient failure leaves the booking retryable.** When a discovery run raises (or every provider fails), the arrest is set to `indemnitor_discovery.status = retry` with `attempts` and a `retry_after` backoff of 15, 30, 60 … minutes. The claim query picks up due `retry` rows. After `MAX_DISCOVERY_ATTEMPTS` (3) runs the booking becomes terminal `failed` and a `retry limit reached` warning is logged (counts and error type only).
- **The purge reaches every expired unreviewed candidate.** The purge query now selects only contacts docs with an unreviewed row at or before the 30-day cutoff (ISO-string or BSON-date stamp), pages through them `limit` docs at a time, and skips docs it has already read. Expired rows past the first 200 docs are removed.
- **Discover Contacts in the tracking drawer sends county and state.** `sl-tracking.js` passes the record's county and state (as the prospective drawer does), and the tracking `history`/`map-data` responses now include `state`, so a booking number shared by two counties no longer always returns 409.

## [Unreleased] — 2026-10-28 (Lee co-signer discovery: state match, idempotent contacts, TTL)

### Fixed
- **Intake rows must match the booking's state as well as its county.** `intake_queue` rows compare `defendant_state` (or the nested defendant state) and `matched_state` against the arrest. A Lee, GA intake can no longer add a candidate to a Lee, FL arrest. State names and two-letter codes compare equal ("Georgia" = GA).
- **Concurrent or repeated contacts upserts make one document.** A new contacts doc gets a deterministic `_id` from state + county + booking (`contact_doc_id`). Mongo's built-in unique `_id` index rejects a second concurrent insert, and that write is retried as an update. No new index. Legacy ObjectId docs are still found by their identity fields and updated in place; they are not migrated or duplicated.
- **An all-unreviewed contacts doc expires 30 days after its newest candidate**, not its oldest, so a fresh row is never deleted with an old one.

### Tests
- `tests/test_lee_indemnitor_discovery.py`: another-state intake excluded; concurrent, repeated, and legacy-ObjectId upserts each leave one doc; duplicate-key insert applied as an update; doc id scoped to the full identity; TTL from the newest candidate. Lee arrest-write queue tests unchanged and green.

## [Unreleased] — 2026-10-28 (Lee co-signer discovery: review fixes)

### Fixed
- **The queue marker is durable and cannot block or fail the Lee write.** The post-write daemon thread is gone. A new Lee (FL) upsert carries `indemnitor_discovery: queued` in its own `$setOnInsert`, so the marker is stored with the arrest before a one-shot run exits. A marker error is logged by type and the arrest is still written.
- **Unreviewed candidates never reach automatic outreach.** `OutreachSequencer._resolve_phone` uses only `reviewed` / `approved` discovery candidates, read on state + county + booking.
- **Contacts are scoped to the full arrest identity.** Discovery, the cache, the arrest marker, and `GET /api/contacts/{booking}` use state + county + booking. A booking that exists in two counties without a county returns `identity_ambiguous` (409) and writes nothing. The lead drawer passes county and state.
- **A refresh keeps reviewed candidates** (and their review fields) even when the run did not return them, and keeps prior rows from a provider that did not finish.
- **`intake_queue` rows are matched** on `defendant_booking_number` + `defendant_county` or `matched_booking_number` + `matched_county`, reading the nested indemnitor block.
- **Public HTTP and skip-trace run off the event loop** (`asyncio.to_thread`). The request gap is slept out, not skipped. A rate-limited or gapped provider defers the booking with `retry_after` (up to 4 times) instead of finishing it empty.
- **`family_graph` and `family_relationships` use their real schemas** (relative name, phone, relation type; soft-deleted rows skipped).
- **Skip-trace anchors are recomputed** from the fields the vendor returned; a vendor `matched_anchors` claim alone adds no confidence.
- `lee_indemnitor_discovery` is listed in Service Control.

### Tests
- `tests/test_lee_indemnitor_discovery.py` (on the CI list): marker in the Lee FL upsert only, a marker exception still writes the arrests, no thread/wait on the write path, outreach review gate and identity scope, two-county booking, ambiguous identity, reviewed rows kept, intake_queue and family schemas, off-loop HTTP with a slept gap, deferral and re-claim, skip-trace anchor recompute.

## [Unreleased] — 2026-10-21 (Lee co-signer discovery)

### Added
- **New Lee (FL) bookings queue co-signer discovery with the arrest write.** The queue marker rides in the upsert and cannot fail or stall the scraper write. Candidates are stored on the existing `contacts` collection and shown on the lead drawer for staff review. Nothing is texted, called, or emailed.
- **A candidate requires a name plus at least one anchor** (phone, DOB, or normalized address + ZIP). `matched_anchors` is stored. Confidence is the sum of fixed anchor weights. A display name alone is dropped.
- **Public HTTP and the optional skip-trace provider stay off** unless `INDEMNITOR_DISCOVERY_HTTP` or both `INDEMNITOR_SKIPTRACE_URL` and `INDEMNITOR_SKIPTRACE_API_KEY` are set. HTTP uses plain verified HTTPS. Sheriff hosts honor the existing Lee cooldown.
- **Unreviewed candidate documents expire after 30 days** via `contacts.unreviewed_expire_at`. A purge pass drops expired unreviewed rows and keeps reviewed ones.

### Tests
- `tests/test_lee_indemnitor_discovery.py` (on the CI list).
## [Unreleased] — 2026-11-02 (Co-signer hold audits keep the prior review)

### Fixed
- **A payment hold no longer replaces a saved unrelated review, and the hold audit records that saved review.** When a co-signer link already has a non-payment `needs_review`, the first hold still stores it in `paid_block_prior_needs_review` and `paid_block_prior_review_reason`. A later hold does not overwrite those fields with the hold's own flag or reason. `paid_blocked`, `paid_hold_released`, and `paid_block_cleared` include the prior-review fields in `review_before` and `review_after`. Clearing the last hold restores the original review and appends the clear audit. Earlier audits are left in place. No pay link is returned while the hold stands. No DocuSeal send and no SwipeSimple charge.

### Tests
- `tests/test_cosigner_link.py`: `test_hold_audit_keeps_prior_review_and_a_second_flag_does_not_clobber`.

## [Unreleased] — 2026-10-29 (Wire BaseScraper.run() into MongoWriter.log_ingestion)

### Fixed
- **Every scraper run now records an entry in `ingestion_log` (`scrapers/base_scraper.py`, `writers/mongo_writer.py`).** Previously `MongoWriter.log_ingestion` was defined on `writers/mongo_writer.py` (line 591) but never called from `BaseScraper.run()`, leaving `ingestion_log` at 0 documents in production. `BaseScraper.run()` now invokes `_log_ingestion_run` after persisting `scraper_status` on both normal completions (`ok`/`empty`/`write_failed`) and classified failures (`error`/`auto_disabled`), recording `source` (`scraper_id` or `County (ST)`), `count`, `error_class`, `duration`, `status`, `county`, `county_label`, and `state`. `SOURCE_CONTRACT_VALIDATED = False` fail-closed preflight runs remain untouched and do not write to `ingestion_log`.

### Tests
- Added `tests/test_ingestion_log_wiring.py` (wired into `.github/workflows/ci.yml`) covering `MongoWriter.log_ingestion`, `BaseScraper.run()` on `ok`, `empty`, and classified error runs (`parse_drift`), and verifying `fail_closed` scrapers do not write to `ingestion_log`.

## [Unreleased] — 2026-10-29 (Co-signer payment holds preserve unrelated review warnings)

### Fixed
- **Adding and clearing a payment hold on a co-signer link preserves any unrelated staff review warning.** When a link already has `needs_review` set for a non-payment reason before `_flag_paid_blocked` adds a payment hold (`bond_mirror_mismatch`, `bond_ambiguous`, or `packet_ambiguous`), the prior non-payment review flag and reason are saved in `paid_block_prior_needs_review` and `paid_block_prior_review_reason`. When the final payment hold is released in `_clear_paid_block`, that prior review state is restored instead of clearing `needs_review` completely.

### Tests
- `tests/test_cosigner_link.py`: `test_paid_hold_preserves_and_restores_preexisting_unrelated_review_flag`.
## [Unreleased] — 2026-10-28 (Lee County HQ API needs a staff session)

### Security
- **`/api/lee-county/` is no longer on the no-PIN allowlist.** It was added to `OPEN_PREFIXES` in `8ee4491` (2026-09-14), which left the whole Lee County HQ router open without a session: overview, leads, defendant family contacts, `POST /outreach/send`, autopilot config read/write, and `POST /autopilot/sweep`. Every route now needs a staff session (or `GAS_API_KEY` / `LEADS_INTERNAL_TOKEN`) and answers `401 {"error": "Authentication required"}` without one, like other protected `/api` routes.
- **The calculator is not kept public.** Nothing public calls `/api/lee-county/calculator`: no page in this repo outside the staff Lee County HQ script, and no caller in `shamrock-bail-portal-site` (its bail calculator runs in Wix and GAS).

### Tests
- `tests/test_lee_county_hq_auth.py` (added to the CI list): every route on the router returns 401 with no session and with a bad cookie and 200 with a staff session, with sends, sweeps, and Mongo mocked; the calculator is not public; no open path or prefix may cover any `/api/lee-county` route.

## [Unreleased] — 2026-10-28 (Co-signer links find legacy Booking_Number bonds)

### Fixed
- **A co-signer link can be issued for a bond stored only under the legacy `Booking_Number` field.** When a paperwork packet has no case id, `cosigner_link_service._find_bond()` looked the bond up by `booking_number` only, so a bond in `bond_cases` or `active_bonds` that carries only `Booking_Number` was never found and the link failed closed with `bond_required`. The booking lookup now matches `booking_number` or `Booking_Number`, tenant-scoped as before. A document that carries both counts once (deduped by `_id`). `booking_number` stays canonical: a stale `Booking_Number` on a bond whose `booking_number` is different does not match. Two distinct cases across the two spellings still fail closed (`bond_ambiguous`).
- The same gap is closed on the rest of the link path for such a bond: `_issued_case_drifted()` reads the bond's booking under either field (so a link issued on a legacy bond is not refused as `bond_mismatch`), `_one_case_id()` resolves the case for the down-payment stamp under either field with the same canonical rule, the issued link stores the bond's canonical booking, and `_bond_scan_filter()` for a bond with no case id filters on the field the booking is actually stored under plus the bond's `_id` (it no longer filters on a missing `booking_number`, which could match a different bond). `Booking_Number` is only read, never written. No index, schema, or migration change. DocuSeal paperwork generation is unchanged.
- **A legacy-only bond's co-signer link is marked paid by a real SwipeSimple receipt.** The payment recorder (`payment_log_claims._matching_bonds()`), which both the payment webhook and the Gmail receipt poller run before `note_cosigner_paid`, matched bonds by `booking_number` only. A charge on a `Booking_Number`-only bond found no bond, was stored `needs_review`, and both paths skipped the paid note, so the link stayed at Pay. The recorder now matches `booking_number` or `Booking_Number` with the same canonical rule (trimmed; `Booking_Number` counts only when `booking_number` is blank, so a stale alias is ignored), counts a document once per `_id`, and still fails closed when the booking is more than one case. The bond stamp and review-flag writes filter on `_id` plus the raw value stored in the field the bond matched on, so a padded stored value is still written. The recorder change itself landed with #301 (which also fails closed on a bond write that matches nothing); this entry adds the co-signer end-to-end coverage on top of it. `Booking_Number` is only read, never written. No index, schema, or migration change.
- **A bond whose only booking is a whitespace-padded value gets a co-signer link and its paid stamp.** `cosigner_link_service._booking_query()` matched exact values only, so a bond stored as `Booking_Number=" BK-1 "` (or a padded `booking_number`) was never found: no link was issued for a packet without a case id, and `_one_case_id()` could not resolve the case for the paid stamp. The query now keeps the exact branches and adds the same anchored, escaped, whitespace-tolerant regex branches for both spellings that the payment recorder uses (`^\s*<escaped booking>\s*$`). `_canonical_booking()` still decides the match on trimmed values, so a stale alias is ignored, rows are deduped by `_id`, and a padded value shared with another bond fails closed. A blank booking matches nothing. The scan filter still writes on `_id` plus the exact stored value. Tenant scope is unchanged. `Booking_Number` is only read, never written. No index or schema change.

### Tests
- `tests/test_cosigner_link.py` (on the CI list): `test_legacy_booking_bond_without_packet_case_id_gets_a_link`, `test_legacy_booking_bond_without_any_case_id_scans_onto_that_bond`, `test_booking_shared_across_both_spellings_fails_closed`, `test_bond_with_both_booking_spellings_counts_once`, `test_stale_legacy_booking_does_not_match_a_reassigned_bond`, `test_lowercase_booking_bond_without_packet_case_id_is_unchanged`, `test_legacy_booking_bond_link_is_stamped_paid`, and end to end through the webhook and the poller: `test_legacy_booking_bond_webhook_marks_link_paid_once`, `test_legacy_booking_bond_poller_marks_link_paid_once`, `test_padded_canonical_booking_with_legacy_alias_marks_paid`, `test_booking_shared_across_spellings_does_not_mark_paid[webhook|poller]`, `test_stale_legacy_booking_does_not_mark_paid[webhook|poller]`; padded and escaping: `test_recorder_finds_a_padded_only_legacy_bond`, `test_padded_only_legacy_bond_without_case_id_gets_a_link`, `test_padded_only_legacy_bond_webhook_marks_link_paid_once`, `test_padded_only_legacy_bond_poller_marks_link_paid_once`, `test_padded_booking_shared_with_another_bond_fails_closed`, `test_padded_booking_shared_after_issue_does_not_mark_paid[webhook|poller]`, `test_booking_regex_is_escaped`, `test_blank_booking_matches_no_bond`. The test store's `_match` fake gains `$regex`. All mocked: no SwipeSimple, DocuSeal, Gmail, BlueBubbles, or Slack call.

## [Unreleased] — 2026-10-28 (Payment recorder matches legacy Booking_Number bonds)

### Fixed
- **A card payment now stamps a bond stored only under the legacy `Booking_Number` field.** `record_provider_payment` (the `POST /api/webhooks/payment` webhook and the SwipeSimple receipt poller) looked up bonds by `booking_number` only. A bond in `bond_cases` or `active_bonds` that carries only `Booking_Number` never matched, so the charge was stored with `needs_review` / `booking_not_unique` and `last_payment_*` was never stamped. The lookup now matches `booking_number` or `Booking_Number`. A document that carries both counts once. `booking_number` stays canonical: a stale `Booking_Number` on a bond whose `booking_number` is different does not match. The stamp, the review flag, and the later-booking enrichment write to the matched document by `_id` and its existing booking field. No field is added, renamed, or migrated, and no index or schema change is made. Two distinct bonds that share a booking across the two spellings still fail closed (`booking_not_unique`, no stamp). The old behavior never marked a bond paid by mistake; it only left the charge for staff review. Split out of #283 (Codex P1 r4400899959) to ship first.
- **A bond write that matches nothing is never reported as stamped.** The stamp, the review flag, and the enrichment write filter by `_id` plus the raw value stored in the field the bond matched on, so a dual-spelling bond such as `booking_number: " BK-1 "` with `Booking_Number: "BK-1"` is written, not missed. Each write's `matched_count` is checked. A charge whose stamp matches nothing is held with `needs_review` / `bond_write_missed`, its audit has `stamped: false`, staff get the usual review alert, and any mirror copy already stamped in that attempt is put back. A later booking whose stamp misses is refused (409, nothing written) and the blank charge stays in review. A refund or failure flag that misses is recorded in the audit as `write_missed` instead of claiming the bond was flagged. Codex P2 r4401071985.
- **A stored booking with surrounding whitespace is found.** The lookup also matches a `booking_number` or `Booking_Number` that equals the booking once trimmed (an anchored, escaped regex beside the exact matches), so a legacy-only `Booking_Number: " BK-1 "` or a lowercase-only `booking_number: " BK-1 "` is stamped by a `BK-1` payment. The stored value is not rewritten and the write still filters on `_id` plus that raw value. `booking_number` still wins when it is non-blank after trimming, a document is still counted once, and two distinct bonds that share the trimmed booking still fail closed. No index or schema change. Codex P2 r4401319252.

### Tests
- `tests/test_payment_log_claims.py` (on the CI list): `test_recorder_stamps_a_bond_under_either_booking_spelling` (lowercase and legacy), `test_payment_webhook_stamps_a_legacy_booking_bond`, `test_receipt_poller_stamps_a_legacy_booking_bond`, `test_bond_with_both_booking_spellings_counts_once`, `test_two_bonds_sharing_a_booking_across_spellings_fail_closed`, `test_legacy_mirror_pair_with_matching_case_ids_is_one_case`, `test_stale_legacy_booking_does_not_match_a_reassigned_bond`, `test_later_booking_enriches_blank_charge_on_a_legacy_bond`, `test_dual_spelling_bond_with_padded_lowercase_value_stamps`, `test_bond_stamp_that_matches_nothing_goes_to_review_not_stamped`, `test_mirror_stamp_miss_restores_the_first_document`, `test_enrichment_stamp_miss_writes_nothing`, `test_review_flag_that_matches_nothing_is_not_claimed_in_the_audit`, `test_padded_single_spelling_bond_matches_and_stamps` (legacy and lowercase), `test_padded_legacy_bond_and_a_lowercase_bond_fail_closed`, `test_padded_canonical_value_still_wins_over_a_stale_legacy_value`, `test_booking_regex_is_escaped`. All mocked: no SwipeSimple, Gmail, BlueBubbles, or Slack call.

## [Unreleased] — 2026-10-28 (co-signer paid recovered without a pending marker)

### Fixed
- A co-signer down payment is no longer lost when every locked paid attempt fails **and** the out-of-transaction pending-marker write also raises (Codex review on #283, r4401127178). `_reconcile` (page read and booking heal) now has a no-marker charge fallback, matching the existing no-marker reversal fallback: for a link that is not paid, it reads the saved, tenant-scoped `payments` rows for the link's booking (`booking_number` or `Booking_Number`) and replays exactly one candidate charge through `note_cosigner_paid` (same lock, re-read rows, case/packet scope, exact down-payment amount, `_cas_mark_paid`).
- A candidate is one settled charge on this booking with no refund or failure row, not `needs_review`, no pending paid key or paid hold on the link, not already another link's paid charge, saved after the link was issued, from an event the paid note would have taken (webhook reference equal to the booking, or a non-plan Gmail receipt), and an amount equal to the link's confirmed down payment. Anything else fails closed: amount mismatch, refund/failure, review hold, unsettled status, installment or missing reference, plan receipt, another source, a charge older than the link, another booking, another tenant, no tenant with the flag on, or more than one candidate charge.
- A recovered stamp writes the normal `paid` audit once (the CAS) plus one `payment_transition_recovered` audit, owed on the link and inserted with `_id` = `audit_key` (one per link and charge), so a replay or a racing reconcile does not write it twice. No index or schema change; no audit history is removed.

### Tests
- Outage: three failed locked attempts plus a failed marker write leave the link unpaid with no marker; the next reconcile stamps it paid with one `paid` and one recovered audit, and a second reconcile/page read is a no-op. Also: two racing reconciles from a stale link, a legacy `Booking_Number` payment row, a recovered Gmail-receipt charge, fail-closed cases (low/high amount, refund, failure, review hold, unsettled, other booking, two charges, installment, no reference, plan receipt, other source, charge before the link, charge already on another link), and tenant isolation (own tenant pays, other tenant's row does not, no tenant does nothing).

## [Unreleased] — 2026-10-28 (co-signer pending audits: atomic flag, one audit per key, own snapshots)

### Fixed
- **Resolving the last pending payment transition clears `payment_transition_pending` in the same update.** The update that removes a pending key also sets the flag from the keys that are left, as a compare-and-set on the keys it read. A failure after that update can no longer leave the flag true with nothing pending. A failure before it keeps the key and the flag.
- **Concurrent owed-audit flushes write one audit.** The owed `payment_transition_pending` / `payment_transition_resolved` audit is inserted with `_id` set to its `audit_key`. A duplicate-key error means the audit is already written, so the flush counts it as written and pulls the marker. No new index is added. Audits written earlier with an auto `_id` are still found by their `audit_key` field and are not changed or removed.
- **Each owed audit records its own transition's before/after.** The pending and resolved updates store that transition's `pending_before` and `pending_after` on the owed marker when it is created. The flush writes those values, so two transitions owed at once no longer contradict each other. Markers without a stored snapshot keep the previous derivation. No payment, plan balance, or SwipeSimple call is involved.

### Tests
- `tests/test_cosigner_link.py`: `test_resolution_clears_the_flag_even_when_the_next_step_fails`, `test_resolution_update_failure_keeps_the_key_and_the_flag`, `test_concurrent_owed_audit_flushes_write_one_audit`, `test_legacy_owed_audit_with_auto_id_is_not_rewritten`, `test_owed_audits_keep_each_transitions_own_snapshot`. The test store now rejects a duplicate `_id` like MongoDB does.

## [Unreleased] — 2026-10-28 (Indemnitor ID scan is kept)

### Fixed
- **Saving an indemnitor no longer replaces a stored ID scan with an empty one.** `POST /api/indemnitors/create` keeps the existing `id_scan` when the body omits it or sends an empty object. A new scan becomes the current scan, and the previous scan is appended to `id_scan_history`. A portrait-only history row is kept. Replacing a scan or portrait writes an `audit_events` row with the time, actor, agent, record id, old and new presence, confidence, and reason. The audit row does not store the scan or the portrait. The same rule applies when the phone matches an unlinked indemnitor. No DocuSeal send and no payment.

### Tests
- `tests/test_indemnitor_id_scan.py` (on the CI list): `test_bond_update_keeps_id_scan_when_the_body_omits_it`, `test_bond_update_archives_the_prior_id_scan`, `test_unlinked_update_keeps_id_scan_when_the_body_omits_it`, `test_portrait_only_history_survives_a_later_save`.

## [Unreleased] — 2026-10-23 (Palmetto template 7: co-indemnitor and Schedule A)

### Added
- **Palmetto DocuSeal template 7 can be selected without changing template 5.** Template 7 is the draft clone "Palmetto – Co-Indemnitor + 7 Charges (DRAFT 2026-10-22)". When `DOCUSEAL_TEMPLATE_ID_PALMETTO` is `7`, the paperwork prefill fills the co-indemnitor name, phone, email, and block label, POA slots 1–7, and Schedule A (up to 7 charges, each POA, total bond, premium, amount paid, and balance due). The co-indemnitor is a submitter, so the FAQ initials, the two new co-indemnitor signatures, and the Schedule A initials stay on that role. A `charges_summary` join longer than 200 characters is replaced with `See Schedule A`. Eight or more charges still fail closed. Signature and initials widgets are not given a default value.
- **Schedule A amount paid is a confirmed receipt.** The amount, method, and date come from a collected `financial_ledger` row or a completed `payments` / `transactions` row, including a completed `down_payment` receipt. The write-time `down_payment_amount` and the Write Bond `write-bond-down:` placeholder are not printed. With no confirmed payment the line is `Amount paid: $0.00` and the balance due is the full premium. A receipt bound to another county, state, case, or bond case under the same booking number is excluded; if that collision is present, rows with no case fields are excluded too. A packet with no county, case number, or bond case id shows `$0.00` paid. The receipt date is the America/New_York calendar day. A read of the ledger does not write a payment.
- **In-person packets lock co-indemnitor identity.** `coindemnitor_name`, `coindemnitor_phone`, and `coindemnitor_email` are in `IDENTITY_READONLY_FIELD_NAMES`, same as the primary indemnitor and defendant identity fields.
- **The bonded case's co-indemnitor is hydrated onto the packet.** `resolve_case_context` copies `active_bonds.indemnitors` (primary first) so template 7 gets a co-indemnitor submitter on the normal finalize path. The co-indemnitor comes only from that bonded case. Another county, case, or booking that shares a booking number or defendant is not copied, and two matches fail closed with no co-indemnitor.
- **A voided packet or an unverified signer does not return a DocuSeal URL.** The portal lookup no longer falls back to a voided row. An automatic SwipeSimple pay link is skipped with `packet_unsigned` until the packet or bond records a signature. A submitter update that omits the slug keeps the existing co-signer URL; that URL is keyed by packet id, not by POA number.
- **Template 5 is unchanged while the setting stays `5`.** The same case still uses the 200-character `charges_summary` cap, omits Schedule A and POA slots 5–7, and keeps the combined indemnitor header. `.env.example` remains `DOCUSEAL_TEMPLATE_ID_PALMETTO=5`. The switch is that one variable, set to `7` on the leads process. It still wins over a published surety template version.
- **Template 7 fails closed above one co-indemnitor.** A case with more than two indemnitors does not get a DocuSeal submission on a template that has a single co-indemnitor block. Template 5 still puts the extra names in the combined indemnitor header.
- **Schedule A counts a collected installment and packet cash.** A completed `payments` row with type `installment` is amount paid. A completed cash receipt stored with `packet_id` and no booking number is loaded with that packet and printed. A receipt for a different packet is excluded. Neither path writes a payment or contacts DocuSeal.

### Tests
- `tests/test_packet_builder_service.py`: `test_coindemnitor_comes_only_from_this_bonded_case`, `test_coindemnitor_fails_closed_when_two_cases_share_the_booking`, `test_coindemnitor_not_taken_from_another_booking`.
- `tests/test_palmetto_template_7.py` (on the CI list). Template 5 inventory and a 7-charge rejection, template 7 prefill and finalize for a 7-charge `TEST-` case, a fitting 6-charge join, 8 charges failing closed, and send flags left false. Schedule A prints a confirmed ledger or completed payment row, including a completed down-payment receipt and a completed installment, and leaves amount paid at `$0.00` with the full premium still due when the only figure is the write-time down payment. A cash receipt with `packet_id` and no booking number is included; another packet's cash is not. Another county's receipt under the same booking number is excluded. An evening UTC timestamp prints the Eastern calendar day. A third indemnitor fails closed on template 7 and stays in template 5's combined header. In-person packets lock the co-indemnitor name, phone, and email. Signer email is `admin@shamrockbailbonds.biz`. No DocuSeal submission is created against the live server.
- A payment-source read that times out or raises stops packet generation (`DocuSealPacketValidationError`) and creates no DocuSeal submission. A successful read with no receipts still generates the packet at `$0.00` paid. County matching case-folds, collapses whitespace, and strips a trailing County or Co., so `Lee`, `Lee County`, and ` lee  county ` are the same county. `Lee` and `Collier` still conflict. `test_payment_read_failure_does_not_create_a_packet`, `test_empty_payment_read_still_creates_a_packet`, `test_schedule_a_matches_county_name_spellings`.

## [Unreleased] — 2026-10-27 (co-signer paid: Booking_Number bonds, unreadable locked read, owed pending audits)

### Fixed
- **The paid step finds a bond stored with `Booking_Number` (#291).** `_one_case_id` matches `booking_number` or `Booking_Number`, and the link's drift check reads the bond's booking under either field. A booking that maps to more than one case under either field still returns no case, so nothing is stamped.
- **A heal keeps its pending paid transition when the locked payment-row read fails (Codex P1).** An unreadable read inside `payment_txn_locks` now raises `PaymentRowsUnreadable` instead of counting as a refusal. The lock reports `LOCK_FAILED`, `note_cosigner_paid` returns False, and the pending key stays for the next read. An empty, readable row set is still a refusal.
- **Pending state and its audit are no longer split (Codex P1).** `_record_pending_transition` and `_resolve_pending` push an owed-audit marker (`pending_payment_audits_owed`, `payment_audit_owed`) in the same document update as the pending-key change. The audit is then written with a stable `audit_key` and the marker is pulled. If the audit write fails, the marker stays and the next page read, heal or record writes it once. A retry that finds the `audit_key` already written only pulls the marker. No new index and no transaction are added.

### Tests
- `tests/test_cosigner_link.py`: `test_paid_finds_a_bond_stored_with_booking_number_alias`, `test_paid_fails_closed_when_the_alias_booking_is_two_cases`, `test_heal_keeps_pending_when_the_locked_row_read_fails`, `test_pending_state_and_its_audit_are_not_split`, `test_resolved_state_and_its_audit_are_not_split`, `test_owed_audit_is_not_written_twice_when_the_marker_pull_fails`.

## [Unreleased] — 2026-10-27 (signer emails must agree)

### Fixed
- **A bond email and a different packet email for the same signer are refused.** Comparison trims and lowercases. Matching emails, and an email stored on only one side, still open the sign step. No DocuSeal URL or pay link is returned for a conflict.

### Tests
- `tests/test_cosigner_link.py`: `test_conflicting_signer_emails_get_no_sign_link`, `test_matching_or_one_sided_signer_email_still_signs`.

## [Unreleased] — 2026-10-27 (co-signer record must name that signer)

### Fixed
- **A co-signer's indemnitor record has to be that signer.** After the co-indemnitor id resolves, its full name must equal the expected signer, case-insensitively, with whitespace collapsed. A different person's record gets no link, no DocuSeal URL, and no pay link.

### Tests
- `tests/test_cosigner_link.py`: `test_cosigner_record_must_name_the_selected_signer`.

## [Unreleased] — 2026-10-28 (zero down payment is not a stored paid stamp)

### Fixed
- **A confirmed zero down payment is finished only while the confirmed amount is still zero.** The link is paid only when it has a real `paid_transaction_id`. The zero-down audit stays as history and does not keep the pay link hidden after the amount is reconfirmed above zero.
- **A pay URL on the configured SwipeSimple host with a different port is hidden.** An omitted port and port 443 are the same origin.

### Tests
- `tests/test_cosigner_link.py`: `test_zero_down_reconfirm_shows_the_pay_link`, `test_invoice_url_on_another_port_is_hidden`. `test_zero_down_payment_audits_paid_without_a_charge` now expects no stored paid stamp.

## [Unreleased] — 2026-10-27 (zero down payment writes a paid audit)

### Fixed
- **A confirmed zero down payment still writes the paid timeline step and a paid audit.** The audit stores `old_state` and `new_state` and does not store the bearer token. No charge is recorded and the amount due stays zero.

### Tests
- `tests/test_cosigner_link.py`: `test_zero_down_payment_audits_paid_without_a_charge`.

## [Unreleased] — 2026-10-27 (co-signer must have their own indemnitor)

### Fixed
- **A co-signer link is issued only when the packet and the bond name that co-signer's own indemnitor id, and that row already exists.** A missing id, more than one id, an id that does not match, or the primary indemnitor's id is refused. A name match is not enough. No DocuSeal URL or pay link is returned.

### Tests
- `tests/test_cosigner_link.py`: `test_cosigner_bound_to_their_own_indemnitor_record`, `test_cosigner_without_their_own_record_gets_no_link`, `test_cosigner_record_of_the_primary_indemnitor_gets_no_link`.

## [Unreleased] — 2026-10-27 (failed co-signer issuance audit leaves no link)

### Fixed
- **A co-signer link is removed when its issuance audit cannot be written.** A delete failure revokes the row instead. The rollback audit stores a hash of the bearer, not the bearer itself. The failed token cannot be opened.

### Tests
- `tests/test_cosigner_link.py`: `test_failed_issuance_audit_leaves_no_link`.

## [Unreleased] — 2026-10-27 (co-signer mirror must share party ids)

### Fixed
- **A bond and its active mirror must name the same defendant and indemnitor.** The ids are read from either field spelling. A different id is `bond_mirror_mismatch`. The DocuSeal URL is not returned, and the scan does not run OCR.

### Tests
- `tests/test_cosigner_link.py`: `test_mirror_party_ids_must_match`.

## [Unreleased] — 2026-10-27 (co-signer scan is not the indemnitor scan)

### Fixed
- **A co-signer ID scan stored on the bond is not treated as the primary indemnitor's scan.** The bond's indemnitor id stays on the bond. The indemnitor still needs their own scan.

### Tests
- `tests/test_cosigner_link.py`: `test_cosigner_different_from_indemnitor` still expects `no_scan` for the indemnitor. `test_confirmed_zero_down_payment_finishes_after_signing` expects no DocuSeal URL once the step is paid.

## [Unreleased] — 2026-10-27 (co-signer pay URL is escaped)

### Fixed
- **The public co-signer page escapes the pay URL before placing it in the link.** A quote in a stored invoice path cannot become an HTML attribute. The sign link is escaped the same way.

### Tests
- `tests/test_cosigner_link.py`: `test_payment_url_is_escaped_on_the_page`.

## [Unreleased] — 2026-10-27 (completed co-signer hides the sign URL)

### Fixed
- **The public co-signer status returns the DocuSeal URL only on the sign step.** Pay and paid keep the payment view and do not include the signing URL.

### Tests
- `tests/test_cosigner_link.py`: `test_completed_packet_hides_the_sign_url`.

## [Unreleased] — 2026-10-27 (expired co-signer claim can be replaced)

### Fixed
- **A second co-signer link is refused while the verification claim still belongs to an open link.** An expired, revoked, or missing claim is cleared, and the stored ID scans are left in place. The replacement link can be scanned.

### Tests
- `tests/test_cosigner_link.py`: `test_expired_verification_claim_can_be_replaced`.

## [Unreleased] — 2026-10-27 (co-signer link requires stored parties)

### Fixed
- **A co-signer link is issued only when the packet and the bond name the same defendant and indemnitor, and both rows already exist.** Missing ids, disagreeing ids, and ids that do not resolve are refused. A later request fails closed the same way. No party row is created.

### Tests
- `tests/test_cosigner_link.py`: `test_link_requires_bound_party_records`.

## [Unreleased] — 2026-10-26 (unsigned co-signer gets no pay link)

### Tests
- `tests/test_cosigner_link.py`: `test_unsigned_packet_hides_the_pay_link`. A verified signer stays on the sign step, and a stored SwipeSimple URL is not returned, until the packet is signed.

## [Unreleased] — 2026-10-27 (Scheduler: Lee alerts on max-instances skips too)

### Fixed
- **Lee now alerts when a run is skipped because the previous one is still going.** With `max_instances=1`, APScheduler rejects an overlapping tick with `EVENT_JOB_MAX_INSTANCES`, not `EVENT_JOB_MISSED`, so the Lee missed-run alert from #292 never fired for it.
  - **Listener:** `ScraperScheduler` now subscribes `_on_job_missed` to `EVENT_JOB_MISSED | EVENT_JOB_MAX_INSTANCES`.
  - **Distinct reason:** the alert carries a reason, `misfire` or `max_instances`. The title says "previous run still running" for a max-instances skip, and `details.reason` names the reason.
  - **Throttle:** still 30 min, now per `(job_id, reason)`, so one kind of skip doesn't hide the other. It advances only when `notify_alert` returns truthy; False or a raise is retried on the next skip.
  - Only `alert_on_miss` jobs (Lee) alert. Other jobs only log.

### Tests
- `tests/test_lee_harden_spof.py` (on the ci.yml list):
  - `test_missed_listener_subscribed_to_max_instances`
  - `test_max_instances_skip_fires_lee_alert`
  - `test_max_instances_skip_fires_through_real_scheduler`
  - `test_max_instances_alert_not_throttled_when_notify_fails` (False and raise)
  - `test_max_instances_skip_ignored_for_non_lee_jobs`

  `test_scheduler_miss_alert_retries_when_notify_fails` now checks the `(job_id, "misfire")` throttle key.

### Docs (AGENTS.md "Document Everything"; Codex P1 on #293)
- `STATUS.md`: new section on the Lee (FL) missed-run alert covering max-instances skips.
- `docs/recon/county_source_contract_evidence.json`: the Lee (FL 071) `evidence_note` now describes the `max_instances` reason ("previous run still running") and the delivered-only, per-job/per-reason throttle.
- `docs/recon/COUNTY_SOURCE_CONTRACT_MATRIX.md`: regenerated with `scripts/build_recon_matrix.py`; `--check` passes. Lee stays `candidate_productive` / Health `unverified`.
- `docs/COUNTY_REGISTRY.md`: note under the Tier 1 table.

## [Unreleased] — 2026-10-27 (Lee: #292 review follow-ups — heartbeat gated on the Mongo write, alerts off the event loop, throttle after delivery)

### Fixed
- **The Lee heartbeat no longer advances when a run's rows did not reach Mongo.** `BaseScraper.run` stamps `last_success_at` / `last_records_at` and merges `status_extra_fields()` only when the system-of-record writer (the one that owns `scraper_status`) wrote the run's rows without raising. Otherwise it stamps `records_write_failed_at` and logs the error class only. `_persist_status` now returns whether the `scraper_status` upsert succeeded, and a new optional `on_status_persisted()` hook runs only after both writes succeeded. Lee uses it to advance its remembered listing window, so `status_extra_fields()` no longer changes state. `evaluate_freshness` raises a critical `records_write_failed` finding when `records_write_failed_at` is newer than `last_success_at`. A doc carrying that stamp no longer falls back to `last_run` as the last success.
- **The Lee freshness cron no longer blocks the dashboard event loop.** `run_lee_freshness_check` runs `LeeFreshnessAlerter.process`, which makes the blocking `SlackNotifier.notify_alert` call, through `asyncio.to_thread`, just as the listing probe already ran. A lock serialises `process`. The Slack path itself is unchanged.
- **Undelivered alerts are not throttled.** `notify_alert` returns `False` instead of raising when Slack is unset, times out or returns non-200. The throttle timestamp now advances only after a delivered post, so the next tick retries. This covers three throttles:
  - the Lee ops alerts (`_ops_alerted`, 1 h);
  - the scheduler missed-run alert (`_miss_alerted_at`, 30 min);
  - the freshness alerter (`_active`, 60 min re-alert).

  A recovery notice clears its findings only after it is delivered. The alerter result gains a `failed` list, which the cron logs.

### Docs
- **`docs/recon/COUNTY_SOURCE_CONTRACT_MATRIX.md` FL 071 (Lee)** now records the 2026-10-23 hardening. It was regenerated from `county_source_contract_evidence.json` with `scripts/build_recon_matrix.py`, and `--check` passes. The recorded changes:
  - an unknown listing shape → `ParseDriftError`;
  - partial paging is not success;
  - a failed listing is not swallowed;
  - the key is the published `bookingNumber` only;
  - the `page_cap` alert at `LEE_MAX_PAGES`;
  - the `window_gap` alert;
  - the `lee_freshness` cron (N=75 min, `LEE_FRESHNESS_MAX_AGE_MIN`);
  - the 25-min misfire grace window.

  Health stays `unverified`.

### Tests
- `tests/test_lee_harden_spof.py` (already on the ci.yml list) gains these tests:
  - `test_failed_status_write_does_not_advance_heartbeat`
  - `test_failed_status_upsert_does_not_commit_window`
  - `test_persisted_run_commits_window`
  - `test_freshness_flags_records_write_failure`
  - `test_write_failure_disables_legacy_last_run_fallback`
  - `test_ops_alert_not_throttled_when_notify_fails` (False and raise)
  - `test_scheduler_miss_alert_retries_when_notify_fails` (False and raise)
  - `test_freshness_alerter_retries_when_notify_fails` (False and raise)
  - `test_freshness_recovery_retried_when_notify_fails`
  - `test_freshness_cron_does_not_block_event_loop`

## [Unreleased] — 2026-10-23 (Lee: single-point-of-failure hardening + freshness heartbeat)

### Fixed
- **Lee (FL) no longer turns a wrong-shaped response into a quiet 0-row run.** `LeeCountyScraper._extract_records` raises `LeeParseDriftError` (a `ParseDriftError`, classified `parse_drift`, alerted to #scraper-errors and not retried) when a 200 JSON page is not a list or a known wrapper, or its rows are not objects. Listing rows that all lack a published `bookingNumber` raise the same error; a partial loss raises a `partial` drift alert and keeps the keyed rows.
- **Lee keys only on the published `bookingNumber`.** `_normalize_record`, the cross-variant dedupe in `_fetch_arrests` and the enrichment sort no longer fall back to `id` (14-digit internal row id), `booking_id` or `bookingNo`. Rows without a booking number are not merged by some other id; they reach the drift check instead.
- **Lee pagination failures are typed and bounded.** Each listing page gets one retry with backoff (`LEE_PAGE_RETRIES`=1, `LEE_PAGE_RETRY_BACKOFF_S`=5) on no response, 5xx or bad JSON; never on 429 or during the cooldown, and never on 4xx. When no listing variant pages through cleanly, `_scrape_once` raises `LeeFetchIncomplete` so the existing outer retry runs; on the last attempt it keeps the rows it has and posts an #alerts warning instead of storing a silent partial run.
- **Lee pagination guards.** A page that only repeats booking numbers already seen (offset ignored) stops paging. A full last page at `LEE_MAX_PAGES` is flagged and alerted (`page_cap`) instead of truncating silently.
- **Listing window overlap guard.** Each successful Lee run stores `source_window` (row count and booking-number range) on its `scraper_status` doc. If the oldest booking number listed now is more than one past the newest seen on the previous run, the run alerts #alerts (`window_gap`) with the unseen range and stores `source_window_gap`. Counts and booking-number ranges only, no names or DOBs.

### Added
- **Lee freshness heartbeat** (`core/lee_freshness.py`, dashboard cron `lee_freshness`, every 5 min, enabled by default). It reads Lee's `scraper_status` doc and posts through `SlackNotifier.notify_alert` (#alerts) when there has been no successful run in N = 75 min (`LEE_FRESHNESS_MAX_AGE_MIN`), the last run stored 0 rows while one plain GET of the public listing (honest UA, `trust_env=False`, skipped during the cooldown) shows bookings, there are 3+ consecutive failures (`LEE_FRESHNESS_MAX_FAILURES`), or a window gap was recorded. Alerts are de-duplicated (re-alert every 60 min) and a recovery notice is sent when they clear. Registered in Service Control and `DEFAULT_CONFIG`.
- **`last_success_at` / `last_records_at` on `scraper_status`.** `BaseScraper.run` stamps them on every ok/empty run (not on failures or an auto-disabled canary), and merges an optional per-scraper `status_extra_fields()` hook. `MongoWriter.get_scraper_status_fields` reads selected fields back.
- **Scheduler misfire grace + missed-run alert.** `register_scraper` accepts `misfire_grace_time` and `alert_on_miss`; an `EVENT_JOB_MISSED` listener posts to #alerts (throttled to 30 min per job). Lee registers with a 25-minute grace instead of the 300s default, so a saturated 8-thread pool delays its run rather than dropping it.

### Docs
- **Miami-Dade key note** in `docs/COUNTY_REGISTRY.md`: the source publishes no booking number and the ArcGIS GlobalID / ObjectId change on every republish, so they are not keys. The internal `md_dedupe` key (sha256 of defendant + DOB + BookDate; charges added as a flagged `md_key_fallback` when DOB is missing) is live by owner decision, `Booking_Number` stays blank, and draft #173 was dropped. Docs only, no code change.

### Not changed
- No fallback Lee source is wired: none was verified (see the PR). The fetch transport, bond default and single-booking path are left to #147 / #157 / #158. No deploy workflow, compose or secret changes.

### Tests
- `tests/test_lee_harden_spof.py` (new, on the ci.yml list). The fake schedulers in `tests/test_fl_gap_queue.py` and `tests/test_source_state_drift.py` accept the new `register_scraper` keyword arguments.

## [Unreleased] — 2026-10-15 (Citrus: unpublished bond is "", published 0 kept; no invented custody; honest HTTPS)

### Fixed
- **Citrus (FL) no longer invents a `$0` bond.** `_parse_bond` returned `0.0` for blank, NO BOND, HOLD, N/A or text bonds, and the record stored `"0"`. A positive amount was stored as `"1000.0"`. It now uses `published_bond.charge_bond_amount`: a published amount is stored as `"1000"` / `"250.50"`, a published `0` stays `"0"`, and anything unpublished is `""`.
- **Custody is no longer invented.** `Status` was hard-coded `"In Custody"`. The source is a recent-arrests PDF that never states custody, so it is now `""`.
- **Chrome disguise removed.** The Chrome `User-Agent` is gone, and the landing and PDF requests go through `scrapers.plain_http` (honest UA, certificate verified). A block raises `egress_block:` and a real certificate failure raises `tls_cert_invalid:`, with no workaround. There was no `verify=False` to remove. The one honest probe from the agent box (2026-10-15) got **HTTP 403**, so it now fails visibly as `egress_block: Citrus HTTP 403` from that network.

- **Registries record the blocked Citrus source (Codex P1 on 98811b3).** `docs/COUNTY_REGISTRY.md` no longer shows Citrus as ✅ Active (2026-10-07). It now records the 2026-10-15 honest probe (HTTP 403, `egress_block`) and says VPS / Leads Ops validation plus a write smoke are needed before it is treated as available. The FL 017 evidence row moves from `candidate_productive` to `recon_only` with the 403 result, the matrix was regenerated (FL candidate 20→19, recon only 18→19), and `FL_67_STATUS_2026-10-08.md` row 32 matches. Health stays `unverified`. No stored rows change.

### Tests
- `tests/test_fl_citrus_bond_custody_defaults.py` (added to the `ci.yml` list).
- `test_registries_record_the_403_probe_not_available`; `tests/test_home_county_smoke_evidence.py` FL matrix counts updated.

## [Unreleased] — 2026-10-22 (Volusia: custody only from the published InCustody column)

### Fixed
- **Volusia (FL) no longer invents "In Custody".** The old rule read every row without a release date and without `InCustody = N` as in custody, including a blank cell. Status now comes from the published `InCustody` column (`Y` gives In Custody, `N` gives Released; `status_source` is `published_in_custody_column`), otherwise from a published Release Date (`published_release_date`), otherwise `""`. An honest agent-box read on 2026-10-22 confirmed the column and its agreement with Release Date (`docs/recon/FL_VOLUSIA_HONEST_2026-10-22.md`).
- **Volusia failures are visible.** The per-booking `except Exception` that logged and skipped detail-page errors is gone, and so is the outer catch-all. A block raises `egress_block`, a bad certificate raises `tls_cert_invalid`, a non-200 on the list flow raises `VolusiaHTTPError` (classified by status), and missing ViewState, a missing Recent Bookings table or changed columns raise `ParseDriftError` instead of an empty run. Columns are checked against the published header instead of fixed indexes, which also fixes the `IndexError` on 10- or 11-cell rows. The debug line that logged the person's name is gone.
- **Stored invented custody can be cleared, but the switch is off (Codex P1).** `MongoWriter` still leaves a blank scraped status out of `$set`, so rows saved by the old fallback keep their stored "In Custody". The new `CLEAR_UNPUBLISHED_STATUS` setting (`config/settings.py`) takes comma-separated `ST/County` entries and is **empty by default and enabled nowhere** (not in deploy, compose or `.env.example`). For a listed county, a scrape that publishes a blank status sets the stored status to `""` only where it is `"In Custody"` with no recorded `extra.status_source`. That runs in a separate pre-bulk update with `upsert=False`. A sourced status, a stored "Released" and other states are untouched. Turning it on changes stored prod rows and needs a Leads Ops count plus the owner's OK (tracked in #264). Tests: `tests/test_mongo_clear_unpublished_status.py` (flag off, flag on, scoping, default empty; on the ci.yml list).
- Booking keys stay the published `Booking #` (Inmate ID only as Person_ID). Bond stays the per-charge sum only when every charge publishes an amount; a published `$0` is kept, otherwise `""`. The FL 127 evidence row records the read; the matrix was regenerated and Volusia stays unverified (`recon_only`) until a Leads Ops write smoke. `docs/COUNTY_REGISTRY.md` and `docs/agents/scraper-agent.md` no longer describe a DrissionPage or vcso.us source. Tests: `tests/test_fl_volusia_honest_status.py` (new, on the ci.yml list).

## [Unreleased] — 2026-10-22 (Polk: typed errors, no catch-all handlers)

### Fixed
- **Polk (FL) no longer swallows failures.** The four `except Exception` handlers in `polk.py` are gone: per booking, the profile page, GetCharges, and the per-date search loop, which turned any search error into an empty day. Blocks (`egress_block`) and bad certificates (`tls_cert_invalid`) were already re-raised and still are. A non-200 SearchJail now raises the new `PolkHTTPError`, which carries `status_code` and is classified by status (404 `url_changed`, 5xx `network`) instead of being logged and skipped. A SearchJail or GetCharges payload that isn't a JSON list of objects raises `ParseDriftError`. Network errors such as timeouts propagate instead of being logged.
- **Polk network errors carry no booking numbers (Codex P2 on f6f6acd).** A non-block network failure on SearchJail, the profile page or GetCharges (a refused connection, a timeout) is re-raised as `PolkNetworkError`, whose message names only the step and the exception type (`Polk: network error on inmate-profile (ConnectionError)`). requests/urllib3 messages embed the URL (`/inmate-profile/<booking>`), and `BaseScraper` logs and alerts `str(e)`. The original exception stays on `__cause__`. `PolkNetworkError` subclasses `requests.exceptions.ConnectionError`, so Health still classifies it as `network` (retryable). Blocks and TLS failures are not re-wrapped. Tests: `tests/test_fl_polk_typed_errors.py`.
- **Per-booking detail misses are counted, not itemised.** A profile page that isn't 200, a missing anti-forgery token, or a GetCharges response that isn't 200 JSON leaves that record's charges and bond `""`. All misses in a run go into one warning with no names or booking numbers. The per-booking warnings that logged booking numbers and exception text are gone.
- Status and transport are unchanged: a published ReleaseDate gives Released, otherwise `""`, and it now records `status_source` (`published_release_date` / `published_status_field`). Bond is still the per-charge sum only when every charge publishes `BondAmountDue` (a published 0 is kept). The FL 105 evidence row records the 2026-10-22 honest read (`docs/recon/FL_POLK_TYPED_ERRORS_2026-10-22.md`); the matrix was regenerated and Polk stays unverified (`recon_only`). `docs/COUNTY_REGISTRY.md` and `docs/agents/scraper-agent.md` no longer describe DrissionPage. Tests: `tests/test_fl_polk_typed_errors.py` (new, on the ci.yml list).

## [Unreleased] — 2026-10-23 (FA watcher query test: stale county list, now on the ci.yml list)

### Fixed
- **`test_watcher_query_uses_fa_watch_counties` was stale, not flaky.** It failed on main (f1d0042) both alone and in a full run, in a clean checkout, so this is not order dependence or leaked state. The test hard-coded which watch counties are fail_closed. Two documented Health decisions had since moved: Miami-Dade (FL) was reopened unverified on the owner-approved internal key (#168), and DeSoto (FL) went fail_closed (#222). The watcher was right both times: it drops exactly the Health fail_closed counties. Nobody saw the drift because the file was not on the ci.yml pytest list. The test now derives the expected in/out sets from `config.source_guard` and asserts both branches. It keeps explicit anchors for today's decisions (closed: Hendry, Charlotte, Manatee, Sarasota, DeSoto; open: Miami-Dade, Broward, St. Lucie). `tests/test_write_counties_fa_union.py` is now on the ci.yml list, so the next Health change has to update it in the same PR. No runtime code changed.

## [Unreleased] — 2026-10-23 (co-signer rollback audit omits bearer tokens)

### Fixed
- **A rolled-back verification records a hash of each restored link, not the bearer token.** The sibling link is still restored. The audit row cannot be used as the public link.

### Tests
- `tests/test_cosigner_link.py`: `test_failed_verification_removes_the_stored_scan`.

## [Unreleased] — 2026-10-23 (co-signer scan updates the aliased case)

### Fixed
- **An ID scan is written to the bond named by `bond_case_id` or `Bond_Case_ID`.** A second case that only shares the booking number is not updated.

### Tests
- `tests/test_cosigner_link.py`: `test_scan_writes_the_bond_named_by_bond_case_id`.

## [Unreleased] — 2026-10-23 (co-signer claim is released when the audit write fails)

### Fixed
- **A verification that cannot write its audit still releases the packet claim.** The customer can retry the same link after the audit store fails. The claim is released even when the compensating audit write fails.

### Tests
- `tests/test_cosigner_link.py`: `test_audit_outage_releases_the_verification_claim`.

## [Unreleased] — 2026-10-23 (co-signer payment rows are tenant-scoped; pending audits show before/after)

### Fixed
- **The co-signer paid, reopen and heal steps read only this tenant's payment rows.** `_payment_rows` (and the heal step through `_stored_rows`) adds the active `tenant_id` when multi-tenancy is on, so a transaction id reused by another tenant cannot stamp or reopen this tenant's link. Flag on with no tenant: the rows count as unreadable and nothing is stamped. Flag off is unchanged. Closes #287.
- **`payment_transition_pending` and `payment_transition_resolved` audits record the pending values before and after.** Each carries `pending_before` / `pending_after` with `payment_transition_pending`, `pending_payment_keys` and `pending_payment_transitions`. Closes #288.

### Tests
- `tests/test_cosigner_link.py`: `test_payment_rows_are_scoped_to_the_active_tenant`, `test_heal_does_not_replay_another_tenants_charge`, `test_pending_and_resolved_audits_record_before_and_after`.

## [Unreleased] — 2026-10-23 (co-signer revalidation reads Bond_Case_ID)

### Fixed
- **A co-signer link stays valid when the case id is stored as `Bond_Case_ID` or `bond_case_id`.** Revalidation fails closed when neither field is the issued case. A POA number change does not revoke the link or the packet.

### Tests
- `tests/test_cosigner_link.py`: `test_bond_case_id_alias_revalidates_and_rejects_a_mismatch`, `test_poa_number_change_keeps_the_cosigner_link`, `test_poa_number_change_keeps_the_link_and_docuseal_packet`.

## [Unreleased] — 2026-10-22 (co-signer pay URL stays on SwipeSimple)

### Fixed
- **The co-signer page returns a pay URL only when its host is the configured SwipeSimple origin.** Any other URL, including another https host, is omitted and the payment view reports `invoice_origin`.

### Tests
- `tests/test_cosigner_link.py`: `test_off_site_invoice_url_is_hidden`.

## [Unreleased] — 2026-10-22 (co-signer rollback keeps the audit)

### Fixed
- **A failed verification no longer deletes its audit rows.** The `id_verified` and `link_revoked` events stay. A `verification_rolled_back` event records the sibling links that were restored.

### Tests
- `tests/test_cosigner_link.py`: `test_failed_verification_removes_the_stored_scan`.

## [Unreleased] — 2026-10-22 (co-signer link finds Bond_Case_ID)

### Fixed
- **A bond stored only as `Bond_Case_ID` can still get a co-signer link.** The case lookup reads that field and `bond_case_id`.

### Tests
- `tests/test_cosigner_link.py`: `test_bond_stored_as_bond_case_id_alias_issues_a_link`.

## [Unreleased] — 2026-10-22 (co-signer down payment held by bond mirror drift is flagged)

### Fixed
- **Case and spacing are not mirror drift.** The `bond_cases` / `active_bonds` mirror check compares status, surety, booking, case number, POA, and match status trimmed and casefolded. Signer and defendant names compare without case, punctuation, or extra spaces (first and last name still decide). `match_id` compares trimmed only. A really different value still fails closed. The co-signer page and the paid path use the same check.
- **A settled down payment that cannot mark the pay step is visible to staff.** When `note_cosigner_paid` is refused by `bond_mirror_mismatch`, `bond_ambiguous`, or two open packets on the case (`packet_ambiguous`), and the charge equals the packet's down payment, the link gets `needs_review` with `needs_review_reason`. The transaction is added to `paid_blocked_transaction_ids`. One `paid_blocked` audit event records the reason, transaction, and cents. A replay of the same transaction does not flag or audit again, even when it alternates with another held charge. A charge that is not the down payment is not flagged. Each hold is also kept in `paid_blocked_holds` with its own reason, and the `paid_blocked` audit records `review_before` and `review_after` (`needs_review`, `needs_review_reason`, held transactions), so a hold that replaces another one keeps both in history. Writes are conditional on `paid_block_version`, so concurrent holds are not lost. Nothing is sent. The payment row, the lock, and the compare-and-set stamp are unchanged.
- **A paid stamp releases only its own hold.** When charge B marks paid, B is added to `paid_block_released_transaction_ids`. If another held charge (A) is still recorded on the link, `needs_review` stays set with A's reason and one `paid_hold_released` audit records the before/after review values with `hold_kept: true`. Only when no held charge is left is `needs_review` cleared, with one `paid_block_cleared` audit. A review reason that is not a paid hold is left alone.
- **A failed co-signer paid or reopen write is retried and then healed from the payment rows.** `_with_payment_lock` retries a failed transaction up to three times inside the lock (not a co-signer refusal and not a server without transactions). If every attempt fails, the affected links get `payment_transition_pending`, `pending_payment_keys` and `pending_payment_transitions` (`paid:<txn>` or `reversed:<txn>`) with one `payment_transition_pending` audit, written outside the failed transaction. `reconcile_cosigner_payment_state` replays the pending transition through `note_cosigner_paid` / `note_cosigner_reversed` with the amount and status from the stored payment row, so the same rules apply (`SETTLED_CHARGE_STATUSES`, `REVERSAL_KINDS`, exact `invoice_due_cents`, `needs_review` rows excluded) with the same lock and compare-and-set. It runs on the next paid or refund event for the booking and on the co-signer page read. A paid link whose stored rows include a refund or failure is reopened on page read even when the pending marker could not be written. The heal marks once, audits once, writes one `payment_transition_resolved` audit, and does not touch plan balances, `last_payment` fields or payment rows. `webhooks.py`, the receipt poller and `payment_log_claims` are unchanged.

### Tests
- `tests/test_cosigner_link.py`: `test_blocked_down_payment_is_flagged_without_a_pay_link_or_outbound_charge`, `test_paid_path_reconciles_a_mirror_that_differs_only_in_case_and_spacing`, `test_mirror_drift_blocks_paid_and_flags_review_once`, `test_ambiguous_mirror_blocks_paid_and_flags_review_once`, `test_two_open_packets_block_paid_and_flag_each_link_once`, `test_mirror_normalization_keeps_real_differences`, `test_alternating_blocked_transactions_audit_once_each`, `test_held_charge_that_is_not_the_down_payment_is_not_flagged`, `test_paid_keeps_the_hold_while_another_held_charge_remains`, `test_hold_audits_record_review_before_and_after`, `test_transient_paid_lock_failure_is_retried_inside_the_lock`, `test_persistent_paid_lock_failure_leaves_pending_then_heals_once`, `test_persistent_reversal_lock_failure_leaves_pending_then_reopens_once`.

## [Unreleased] — 2026-10-22 (co-signer email reads coindemnitor_email)

### Fixed
- **The signer check reads the kiosk `coindemnitor_email` field.** A DocuSeal row with another email is `sign_link_mismatch` and its URL is not returned.

### Tests
- `tests/test_cosigner_link.py`: `test_coindemnitor_email_blocks_a_different_docuseal_row`.

## [Unreleased] — 2026-10-22 (failed same-role scan restores the prior pointer)

### Fixed
- **A failed retry by the same signer puts the previous scan pointer back.** The new scan row stays. A first scan that does not finish still drops only the pointer it added.

### Tests
- `tests/test_cosigner_link.py`: `test_failed_same_role_retry_restores_the_previous_pointer`.

## [Unreleased] — 2026-10-22 (co-signer scan rollback is registered first)

### Fixed
- **A scan rollback is recorded before the packet or bond is written.** If a later pointer write fails, the pointer from that attempt is removed. The stored scan row stays.

### Tests
- `tests/test_cosigner_link.py`: `test_failed_pointer_write_rolls_back_the_party_scan`.

## [Unreleased] — 2026-10-22 (co-signer ID scans are append-only)

### Fixed
- **An ID scan is stored as a new row and is not overwritten or deleted.** Each passing scan, for either signer role, is appended to `id_scan_records` on the packet and the bond with the signer, the bond, and a timestamp. The current pointer is that newest row for the role that owns it. Rollback of a verification that does not finish removes only the pointer that attempt added.

### Tests
- `tests/test_cosigner_link.py`: `test_concurrent_scans_both_survive`, `test_newer_scan_keeps_the_older_record`, `test_rollback_removes_only_the_pointer_it_added`.

## [Unreleased] — 2026-10-22 (co-signer pay link must be this bond's invoice)

### Fixed
- **The pay step does not show a SwipeSimple URL from another bond.** After the stored cents match the amount due, `swipesimple_invoice_number` must equal this booking and `swipesimple_invoice_bond_id` must equal this bond. A missing or different binding hides the URL and returns `invoice_unbound`. A wrong amount still returns `invoice_amount_unproven`.

### Tests
- `tests/test_cosigner_link.py`: `test_invoice_url_must_belong_to_this_bond`.

## [Unreleased] — 2026-10-22 (bond mirror must match the whole case chain)

### Fixed
- **A bond and its active mirror must carry the same case chain.** Status and signer were already compared. Booking, defendant, match id, match status, case number, surety, and POA are compared too. A cleared or reassigned field is 409 `bond_mirror_mismatch`. The DocuSeal URL is not returned, and the scan does not run OCR.

### Tests
- `tests/test_cosigner_link.py`: `test_mirror_chain_must_match`.

## [Unreleased] — 2026-10-22 (booking fallback reconciles a bond mirror)

### Fixed
- **A packet with no case id accepts one bond and its agreeing mirror.** Rows in `bond_cases` and `active_bonds` are one case only when their case ids match, and that pair is reconciled. A mirror that does not match is 409 `bond_mirror_mismatch`. Any other pair is 409 `bond_ambiguous`.

### Tests
- `tests/test_cosigner_link.py`: `test_booking_fallback_reconciles_a_bond_mirror`.

## [Unreleased] — 2026-10-21 (Duval: plain honest HTTPS, fail closed on tls_cert_invalid)

### Changed
- **Duval (FL) no longer drives a DrissionPage browser.** The shared browser options sent a Chrome UA and injected stealth JS, and the module intercepted the SPA's API traffic. `duval.py` now has one fetch path through `scrapers.plain_http` (honest UA, certificate verified). A block raises `egress_block`, a bad certificate raises `tls_cert_invalid`, the ATIMS robot gate raises `captcha_gate` (never clicked), any other non-200 raises `DuvalHTTPError` (classified by status), and a page or payload that doesn't match raises `ParseDriftError`. The swallowed `except Exception` blocks around DOM parsing, API packets and form submission are gone.
- **Duval is fail closed (CoS decision to reopen).** One honest probe from the agent box (2026-10-21 08:17 EDT) got `tls_cert_invalid`. The host sends only its leaf certificate (Network Solutions RSA OV SSL CA 3 intermediate missing, openssl verify error 21), the same as on 2026-10-15. `SOURCE_CONTRACT_VALIDATED = False`, `SCRAPER_SOURCE_STATES["Duval (FL)"] = "fail_closed"`, and the FL 031 evidence row is updated, with `COUNTY_SOURCE_CONTRACT_MATRIX.md` regenerated. `FL_67_STATUS_2026-10-08.md`, `docs/COUNTY_REGISTRY.md` and `docs/agents/scraper-agent.md` are updated too. Recon: `docs/recon/FL_DUVAL_HONEST.md`.
- **Duval records are published-only.** Booking keys come only from a published booking-number field: the `id` / `inmateId` / `jacketNumber` fallbacks and the DOM path's "any 4+ digit number" are removed. Bond comes only from a published bond field or a labelled bond value (a published 0 is kept), never the first dollar figure in a row. Status is a published release date (`Released`) or a published status field, otherwise `""`, with `status_source` recorded. Tests: `tests/test_fl_duval_plain_https.py` (new, on the ci.yml list), `tests/test_fl_duval_no_robot_click.py`, `tests/test_fl_duval_honest_status.py`; the FL matrix count in `tests/test_home_county_smoke_evidence.py` moves from 19 recon_only / 24 fail_closed to 18 / 25.

## [Unreleased] — 2026-10-21 (co-signer paid audit reads inside the transaction)

### Fixed
- **The paid and reversal audits read the link on the payment session.** After the compare-and-set, the follow-up read uses the same transaction session, so the audit's new state is the write that just happened.

### Tests
- `tests/test_cosigner_link.py`: `test_paid_audit_reads_the_link_on_the_payment_session`.

## [Unreleased] — 2026-10-20 (co-signer bearer rechecks a complete bond)

### Fixed
- **Every bearer request rechecks the bond completeness required at issuance.** A validated match, a case number, a surety, and a POA must still be on the bond. A missing piece is 409. The DocuSeal URL is not returned, and the scan does not run OCR.

### Tests
- `tests/test_cosigner_link.py`: `test_bearer_request_rechecks_bond_completeness`.

## [Unreleased] — 2026-10-20 (signed mismatch still shows the invoice)

### Tests
- **After the packet is signed, a submitter name or email mismatch leaves pay and paid open.** Both return 200 with the proven invoice link and `sign_url` null.
- `tests/test_cosigner_link.py`: `test_signed_signer_mismatch_keeps_the_invoice_link`.

## [Unreleased] — 2026-10-20 (co-signer bond mirror must agree)

### Fixed
- **A bearer link fails closed when the bonded case is not a single current row.** More than one `bond_cases` row for the case, or more than one `active_bonds` mirror, is 409 `bond_ambiguous`. A mirror whose status or signer does not match the case row is 409 `bond_mirror_mismatch`. The DocuSeal URL is not returned, and the scan does not run OCR.

### Tests
- `tests/test_cosigner_link.py`: `test_bond_mirror_and_duplicate_rows_fail_closed`.

## [Unreleased] — 2026-10-20 (co-signer pay link must match the amount due)

### Fixed
- **The pay step does not show a SwipeSimple link whose amount is unproven.** The stored `swipesimple_invoice_amount_cents` must equal `invoice_due_cents`. A missing value, a non-integer, or a different amount hides the URL and returns `invoice_amount_unproven`.

### Tests
- `tests/test_cosigner_link.py`: `test_unproven_invoice_amount_hides_the_pay_link`.

## [Unreleased] — 2026-10-20 (co-signer pay step stays open without a sign link)

### Fixed
- **A missing DocuSeal URL does not block the pay step after the packet is signed.** While the step is still `sign`, an unbound or mismatched URL is 409 and is not shown. On `pay` or `paid`, the page returns with `sign_url` null.

### Tests
- `tests/test_cosigner_link.py`: `test_pay_step_hides_an_unbound_sign_url`.

## [Unreleased] — 2026-10-20 (co-signer sign link must name this signer)

### Fixed
- **A DocuSeal URL is returned only when the submitter is this link's verified signer.** The row name must match with the same name check as the ID scan. A stored role or email that belongs to someone else is 409 `sign_link_mismatch`. Another party's row is not returned.

### Tests
- `tests/test_cosigner_link.py`: `test_sign_url_matches_the_verified_signer`.

## [Unreleased] — 2026-10-20 (co-signer link requires a complete bond)

### Fixed
- **A public co-signer link is issued only for a complete bonded case.** The bond must have a validated match, a case number, a surety, and a POA. A missing piece is 409 and creates no token and no link.

### Tests
- `tests/test_cosigner_link.py`: `test_incomplete_bond_does_not_get_a_link`.

## [Unreleased] — 2026-10-20 (co-signer scan attempts are capped)

### Fixed
- **A bearer token cannot run paid OCR without a limit.** Each upload increments `scan_attempts` on the link before the scanner runs. Failed scans count. The next attempt waits 30 seconds. After 5 attempts the route returns 429 `scan_attempt_cap`, writes an audit row, and does not call OCR.

### Tests
- `tests/test_cosigner_link.py`: `test_scan_attempts_stop_before_another_ocr_charge`.

## [Unreleased] — 2026-10-20 (co-signer sign link must be bound to DocuSeal)

### Fixed
- **A stored DocuSeal URL is returned only when it belongs to this packet.** The host must be the configured DocuSeal host. The submitter's packet id, submission id, and external id must match. A wrong host, a wrong submission, or a wrong external id is 409 `sign_link_unbound`. The stored URL is not returned.

### Tests
- `tests/test_cosigner_link.py`: `test_unbound_docuseal_url_is_not_returned`.

## [Unreleased] — 2026-10-20 (co-signer scan keeps another party's ID)

### Fixed
- **A co-signer scan does not erase an indemnitor scan already stored.** The new scan is written on that party's record. The top-level `id_ocr` is replaced only when it is empty or already belongs to the same role. A verification that does not finish removes the new scan and restores the previous one.

### Tests
- `tests/test_cosigner_link.py`: `test_cosigner_scan_keeps_an_existing_indemnitor_scan`.

## [Unreleased] — 2026-10-20 (co-signer link stays on the issued bond)

### Fixed
- **A bearer link does not follow a packet onto a different bond.** Revalidation compares the current packet and bond with the case id and booking stored at issuance. A mismatch is 409 `bond_mismatch`. The DocuSeal URL is not returned, and the scan is refused before OCR.

### Tests
- `tests/test_cosigner_link.py`: `test_reassigned_packet_does_not_keep_the_issued_link`.

## [Unreleased] — 2026-10-20 (co-signer booking fallback still records the down payment)

### Fixed
- **A packet with no case id still gets its down payment recorded.** Link issuance stores the bond case id resolved from the unambiguous booking. The payment lookup also finds an older link whose case id is empty when that booking is exactly one case.

### Tests
- `tests/test_cosigner_link.py`: `test_booking_fallback_link_records_the_down_payment`.

## [Unreleased] — 2026-10-20 (co-signer bearer link expires)

### Fixed
- **Every issued co-signer link expires after 7 days.** `expires_at` is set at creation. After that time the bearer is `link_expired` and is not an OCR endpoint.

### Tests
- `tests/test_cosigner_link.py`: `test_issued_link_expires_in_seven_days`.

## [Unreleased] — 2026-10-20 (co-signer link is not issued for an inactive packet)

### Fixed
- **Staff cannot issue a public link for a voided, canceled, or superseded packet.** Creation returns 409 `packet_inactive`. No token and no `link_issued` audit are written.

### Tests
- `tests/test_cosigner_link.py`: `test_inactive_packet_does_not_get_a_public_link`.

## [Unreleased] — 2026-10-20 (co-signer scan rollback removes a partial verification)

### Fixed
- **A verification that does not finish removes its partial writes.** If the scan store, the audit, or the link save fails after the claim, the stored `id_ocr` is removed, sibling revocations are restored, partial audits from that attempt are removed, and the claim is released.

### Tests
- `tests/test_cosigner_link.py`: `test_failed_verification_removes_the_stored_scan`.

## [Unreleased] — 2026-10-20 (co-signer sibling revocation is audited)

### Fixed
- **Revoking a sibling link writes a `link_revoked` audit.** The audit stores the actor, the reason, and the old-to-new workflow state, including `revoked`. The bearer token is not stored.

### Tests
- `tests/test_cosigner_link.py`: `test_sibling_revocation_writes_an_audit`.

## [Unreleased] — 2026-10-20 (co-signer scan save leaves the payment stamp alone)

### Fixed
- **A scan, language, or signed-state save does not write payment fields.** `paid_transaction_id` and `payment_reversed` stay on the compare-and-set inside `payment_txn_locks`. A stale link copy cannot clear a payment or undo a reversal.

### Tests
- `tests/test_cosigner_link.py`: `test_stale_link_save_keeps_the_payment_stamp`.

## [Unreleased] — 2026-10-20 (co-signer pay step fails closed without a payment row)

### Fixed
- **A down payment is stamped only when the charge row can be read.** Inside `payment_txn_locks`, a read error, a missing row, or an empty row set does not mark the pay step and writes no paid audit.
- **The Gmail receipt poller skips a `needs_review` charge.** That matches the payment webhook. A review hold is not passed to `note_cosigner_paid`.

### Tests
- `tests/test_cosigner_link.py`: `test_unreadable_or_empty_payment_rows_do_not_mark_paid`.

## [Unreleased] — 2026-10-20 (co-signer link is not issued after signing)

### Fixed
- **Staff cannot issue a public link for a packet that is already signed.** A packet status of `signed`, `completed`, or `complete` returns 409 `packet_signed`. No token and no `link_issued` audit are written.

### Tests
- `tests/test_cosigner_link.py`: `test_signed_packet_does_not_get_a_public_link`.

## [Unreleased] — 2026-10-20 (co-signer scan claim is released on failure)

### Fixed
- **A scan claim that does not finish verification is cleared.** If revoking a sibling, storing the scan, writing the audit, or saving the link fails after the packet claim, `cosigner_verified_token` is released. The same token can be uploaded again.

### Tests
- `tests/test_cosigner_link.py`: `test_failed_verification_releases_the_scan_claim`.

## [Unreleased] — 2026-10-20 (co-signer link stays on an open bond)

### Fixed
- **A public link stays open only for a canonical open bond.** The status must be `active`, `monitoring`, `alert`, or `reinstated`. A missing, unknown, or `inactive` status is `bond_inactive`. The page does not include a DocuSeal URL, and the scan is refused before the upload is read.

### Tests
- `tests/test_cosigner_link.py`: `test_only_an_open_bond_status_keeps_the_link`.

## [Unreleased] — 2026-10-20 (co-signer down payment follows the payment row)

### Fixed
- **A charge stored with `needs_review` does not mark the co-signer pay step.** That includes a refund that arrived before the charge, and a booking that is not one bond. `note_cosigner_paid` re-reads `payments` and refuses the stamp when that charge is `needs_review` or the transaction has a refund or failure row.
- **A refund or failure with no `reference_id` reopens the pay step.** The link is found by `paid_transaction_id`. A different transaction id does not clear the stamp.
- **The co-signer pay stamp is taken inside `payment_txn_locks`.** The link update is conditional, so one charge writes one paid audit. A charge and its refund cannot leave the step paid.
- **A down payment is scoped to the bond case's one open packet.** A link on another packet that only shares the booking number is not stamped. Two open packets on the same case stamp nothing. Two links on that one packet are stamped together.
- **The pay step uses the recorder's settled and reversal sets.** `SETTLED_CHARGE_STATUSES` decides a charge, including `paid`, `captured`, and `succeeded`. `REVERSAL_KINDS` decides a refund or failure.
- **The Gmail receipt poller marks the co-signer pay step through the same note as the webhook.** A receipt whose amount is the confirmed down payment, whose status is settled, and whose row is not `needs_review` stamps the bond case's one open packet inside `payment_txn_locks`. A review hold, a wrong amount, and a reversed transaction do not.

### Tests
- `tests/test_cosigner_link.py`: `test_refund_before_charge_does_not_mark_paid`, `test_refund_without_reference_reopens_by_transaction_id`, `test_charge_refund_race_does_not_leave_step_paid`, `test_down_payment_is_scoped_to_one_packet`, `test_settled_charge_status_marks_the_pay_step`, `test_poller_down_payment_marks_paid_once`, `test_poller_review_hold_wrong_amount_and_reversal_do_not_mark_paid`.

## [Unreleased] — 2026-10-20 (co-signer issuer, poller, claim, and zero down payment)

### Fixed
- **A US address state copied into `dl_state` does not unlock a foreign ID.** When the scanner copies the address state because no issuer was read, and the country is not the United States, the co-signer route drops that value before the jurisdiction check. A US issuer is unchanged.
- **The Gmail receipt poller notes the co-signer down payment.** A clean charge for the booking marks the link paid once. A review hold, an installment, and a wrong amount do not. No receipt is added by this note.
- **The packet scan claim is empty-to-owned.** A second upload for the same token, including one that overlaps before `id_verified` is saved, is `scan_closed` before the scanner runs and does not write another `id_ocr` or verification audit.
- **A confirmed down payment of `$0.00` finishes the signed link.** The page moves to the paid step and does not offer an invoice link. A missing confirmation stays on the pay step.

### Tests
- `tests/test_cosigner_link.py`: `test_foreign_address_state_does_not_unlock_signing`, `test_receipt_poller_marks_the_down_payment`, `test_in_flight_claim_refuses_a_second_scan`, `test_confirmed_zero_down_payment_finishes_after_signing`.

## [Unreleased] — 2026-10-20 (co-signer link rechecks the bond and records issuance)

### Fixed
- **Every scan and state request rechecks the bonded case.** A deleted bond is `bond_required`. An exonerated, forfeited, surrendered, or otherwise closed bond is `bond_inactive`. A signer or role that no longer matches the packet and the link is `signer_mismatch`. Those responses do not include a DocuSeal URL, and the scan is refused before the upload is read.
- **The first successful scan claims the packet and revokes sibling links.** A second token cannot run OCR, overwrite `id_ocr`, or write another verification audit. A token that does not own `cosigner_verified_token` is `scan_closed` before the scanner runs.
- **Issuing a public link writes a `link_issued` audit.** The audit stores the staff actor, confidence, and the old-to-new workflow state. The bearer token is not stored. A refused link writes neither a token nor an audit.

### Tests
- `tests/test_cosigner_link.py`: `test_scan_and_state_recheck_the_current_bond`, `test_first_verified_scan_closes_sibling_links`, `test_link_creation_writes_an_issuance_audit`.

## [Unreleased] — 2026-10-19 (co-signer link requires the bond, the signature, and the down payment)

### Fixed
- **A co-signer link is issued only for a bonded case whose signer matches the packet.** No bond row is `bond_required`. A packet signer that disagrees with the bond signer on name or role is `signer_mismatch`. Neither writes a token.
- **An approved charge is not the down payment.** `premium_paid` is the only bond flag that counts. `last_payment_status` / `payment_status` do not move the page to paid and do not write a paid audit.
- **The signer stays on the sign step until the packet is signed.** A down payment already collected still shows the DocuSeal URL after the ID scan. The paid step requires the scan, the signature, and the payment.
- **A second ID upload is refused once the link is verified or the packet is signed.** The refusal is `scan_closed` and it runs before the upload is scanned. The state and pay pages stay open for a signed packet.
- **A refund or failure of the stamped down payment reopens the pay step.** The link records `payment_reversed`, clears that transaction, and keeps the amount due. A replay does not audit twice. A different transaction id does not clear the stamp. The full premium flag is not changed and no receipt is sent.

### Tests
- `tests/test_cosigner_link.py`: `test_link_requires_a_matching_bond`, `test_approved_charge_is_not_the_down_payment`, `test_paid_bond_still_requires_a_signature`, `test_verified_or_signed_packet_refuses_another_scan`, `test_refund_reopens_the_down_payment`.

## [Unreleased] — 2026-10-19 (co-signer link fails closed on OCR, void, and bond identity)

### Fixed
- **The public scan route checks the bearer link before it reads or scans an upload.** An unknown, revoked, or expired token returns an error and does not call the ID scanner.
- **A voided, canceled, or superseded packet fails closed on every state and scan request.** The response has no DocuSeal URL, and the scan is refused.
- **Bond lookup uses the packet's `bond_case_id` first** (`bond_cases`, then `active_bonds`). Booking number is used only when the packet has no case id. More than one booking match fails closed.
- **`id_verified`, `signed`, and `paid` audits store `old_state` and `new_state`.** The snapshot is the workflow step and timeline. Full ID numbers are not stored.

### Tests
- `tests/test_cosigner_link.py`: `test_unknown_token_does_not_run_ocr`, `test_voided_packet_hides_the_sign_url_and_refuses_scan`, `test_case_id_wins_and_ambiguous_booking_fails_closed`, `test_link_audits_record_old_and_new_state`.

## [Unreleased] — 2026-10-19 (co-signer link: US-state ID, then DocuSeal, then down payment)

### Added
- **One co-signer link.** Staff `POST /api/paperwork/cosigner-link` returns `/cosigner/{token}`. The public page is open in English and Spanish. The public scan route accepts only an uploaded ID photo; a JSON extract is `scan_image_required` and the server runs the in-house scanner. Signing stays locked until a verified ID scan matches the co-signer and the issuer is a US state, DC, or territory. No scan, a failed scan, a wrong name (O'Neill does not match O'Neal), and a country-only scan (US/USA) do not write `id_ocr` and do not reveal a DocuSeal URL. When the co-signer is a different person from the indemnitor, only the co-signer's scan unlocks the link, the stored scan role is `co_indemnitor`, and the page reveals that party's DocuSeal URL from `docuseal_submitters`. A case that exists only on `active_bonds` is read and updated there. After the packet is signed, the page shows the confirmed down payment and the case invoice link (`invoice_payment_link`, `share_invoice_link`, or `payment_link`, not the website estimate). `SWIPESIMPLE_DISPATCH_LIVE` off leaves that amount undispatched.
- **A down-payment webhook notes the co-signer timeline only when the charge equals the confirmed down payment.** `POST /api/webhooks/payment` still records the charge through the fail-closed provider recorder. When `reference_id` is the booking number and not an installment, and the amount matches `invoice_due_cents`, the co-signer link is marked paid once. A smaller charge, including $1 against a $500 down payment, does not mark the timeline paid and does not set `premium_paid`. A replay of the matching charge does not write a second paid audit.
- **`cosigner_links` is tenant-owned.** It is in `dashboard/tenancy/constants.py`. The known-collection count is 125.

### Tests
- `tests/test_cosigner_link.py`.

## [Unreleased] — 2026-10-15 (Palm Beach: plain honest HTTPS, no browser disguise)

### Changed
- **Palm Beach (FL) no longer drives a Chrome browser or sends a Chrome User-Agent.** `palm_beach.py` reads the PBSO blotter with `scrapers.plain_http` (honest UA, certificate verified). It submits the page's own date-search form, parses cards with `parse_pbso_html`, and follows the page's own pagination links. The hCaptcha wait loop is gone: a challenge page (including hCaptcha) or 401/403/429 raises `egress_block:`, a dropped handshake raises `egress_block: ... connection_reset:`, a certificate failure raises `tls_cert_invalid:`, and a missing search form raises `PalmBeachSourceChanged`. `_fetch_single_booking` uses the same honest session, and a block now raises instead of reading as "not found". The one honest probe from the agent box (2026-10-15) got **connection_reset**. Tests: `tests/test_fl_palmbeach_plain_https.py`.
- **Palm Beach review fixes (Codex review on fdc6a77).** Roster pages are parsed only from `div[id^=allresults_]` cards; a page with no cards and no "0 matches"/"no results" notice raises `PalmBeachSourceChanged` instead of being read as one card that could merge several people's charges and bonds. A card whose booking number is published only as its numeric link text keeps that number (as the old card parser did). Pagination pauses `PAGE_PAUSE_S` (3 s) before each next-page GET. The FL 099 evidence row (`docs/recon/county_source_contract_evidence.json`, regenerated into `COUNTY_SOURCE_CONTRACT_MATRIX.md`) now records the blotter URL, the plain-HTTPS implementation and the failed honest probe; the state stays `recon_only`/unverified. Tests: `tests/test_fl_palmbeach_plain_https.py`.
- **Palm Beach layout drift is classified as parse drift (Codex review on 738e790, #265).** `PalmBeachSourceChanged` now subclasses `ParseDriftError`, so a missing date-search form or a results page with no `allresults_` cards and no "no matches" notice reaches `BaseScraper`'s parse-drift alert path and shows as `parse_drift` in Health, not `unknown`. A non-200 response that isn't a block raises the new `PalmBeachHTTPError`, which carries `status_code` and is classified by status (404/410 `url_changed`, 5xx `network`), never as drift. `docs/COUNTY_REGISTRY.md` (row 22) and `docs/agents/scraper-agent.md` no longer describe the old DrissionPage contract. Tests: `tests/test_fl_palmbeach_plain_https.py`.
- **Palm Beach records never default status to "In Custody".** `_row_to_arrest_record` uses `row.get("status") or ""`, so an unknown status is `""` and a published one (e.g. `Released` from a card release date via `pbso_parse`) is kept. The blotter isn't custody-only (#233).
## [Unreleased] — 2026-10-19 (PyMuPDF 2.x keeps Palmetto widget names)

### Fixed
- **Re-stamped Palmetto and surety widgets keep `/T` and `/V` on the annotation under PyMuPDF 2.x.** PyMuPDF 2.0 `Page.add_widget` always runs `_adjust_widget` and builds a one-kid parent field, then moves the field name and value off the page annotation. `widget.field_name` still resolves through that parent. pdfplumber reads the annotation `/T` only, so `app_defendant_name`, `app_agent_name`, and the other re-stamped packet fields were missing. `restore_classic_widget_field` copies the field keys back onto the annotation and points AcroForm at that widget. On PyMuPDF 1.28.x the annotation already holds `/T` and `/V`, and the helper leaves it unchanged. A dotted field name or a parent with more than one kid stays a hierarchy.

### Changed
- **`PyMuPDF>=1.24.0,<3.0`** in `requirements.txt` and `requirements-dashboard.txt`.

### Tests
- `tests/test_palmetto_packet_fields.py`: `test_added_text_widget_keeps_its_name_on_the_annotation` (this file is already on the CI list). Palmetto, OSI, and golden suites pass on 1.28.2 and 2.0.0.

## [Unreleased] — 2026-10-19 (e2e covers merged #187 and #182)

### Tests
- `tests/test_e2e_write_bond_to_installment.py`: `test_poller_dupe_counts_once_and_refund_does_not_stamp_last_payment`. On the same `TEST-` bond after installment 1, the Gmail receipt poller records that installment again (booking only, then with the plan reference) and no second `payments` row is written. The payment-agent KPIs count it once (`$250.00`). A down-payment charge webhook (`$500.00`) stamps `last_payment_*` on both bond mirrors. Its refund webhook records a reversal, flags `needs_review`, leaves `last_payment_*` exactly as the charge stamped it, and does not move the plan balance. The refunded down payment drops out of the KPIs. The staff review alert (Slack) is mocked. Amounts are the test's fixture constants. No product code changes.

## [Unreleased] — 2026-10-16 (Write Bond to one installment, mocked)

### Added
- **Mocked end-to-end test** `tests/test_e2e_write_bond_to_installment.py` (on the `ci.yml` list). A `TEST-` Write Bond capture, `POST /api/paperwork/confirm-premium` with a financed balance, one down-payment invoice, and one installment-paid webhook. Asserts one plan, one down-payment invoice, the installment recorded once, cent balances, the audit rows, and a webhook replay that does not apply twice. SwipeSimple, Gmail, Slack, and BlueBubbles are mocked. `SWIPESIMPLE_DISPATCH_LIVE` stays unset. In-memory Mongo only.

## [Unreleased] — 2026-10-19 (pin PyMuPDF below 2.0)

### Fixed
- **`PyMuPDF>=1.24.0,<2.0`** in `requirements.txt` and `requirements-dashboard.txt`. PyMuPDF 2.0 breaks the Palmetto packet field tests (`test_required_palmetto_fields_match_context`, `test_agent_license_matches_the_writing_agent_pair`): the Palmetto PDF widgets such as `app_defendant_name` and `app_agent_name` are not found. 1.28.2 passes. The 2.0 migration is tracked separately by Paperwork Desk.

## [Unreleased] — 2026-10-16 (down payment refuses a review hold or a reversal sibling)

### Fixed
- **Plan create will not link a down payment that needs review or was reversed.** Inside the payment lock, a `payments` row with `needs_review`, or a charge whose transaction has a refund or failure sibling (`row_kind` in `REVERSAL_KINDS`), returns 409 `payment_needs_review`. No plan, claim, or link is kept.

### Tests
- `tests/test_payment_plan_create_down_payment_claim.py`: `test_down_payment_refuses_needs_review_or_reversed_row`.

## [Unreleased] — 2026-10-16 (failure siblings drop a transaction; down payments accept settled events)

### Fixed
- **`summarize_settled_payments` drops a transaction that has a failure or refund sibling.** The check uses the recorder's `row_kind` and `REVERSAL_KINDS`, so a later `payment.failed` or declined row excludes that transaction's settled charge. Refunds still do too.
- **Plan create accepts every recorder-settled down-payment event.** A logged `payment.captured`, `payment.succeeded`, or `payment.settled` charge (and the other `SETTLED_CHARGE_STATUSES` event names) can be linked. A refund or failure event is still `logged_payment_not_settled`.

### Tests
- `tests/test_agent_analytics_payment_agent.py`: `test_kpi_excludes_txn_with_failure_or_refund_sibling`.
- `tests/test_payment_plan_create_down_payment_claim.py`: `test_down_payment_accepts_all_recorder_settled_events`.

## [Unreleased] — 2026-10-16 (payment KPIs use the recorder's settled charge statuses)

### Fixed
- **`summarize_settled_payments` counts the charge statuses the provider recorder writes.** The set is `payment_log_claims.SETTLED_CHARGE_STATUSES`: `approved`, `paid`, `completed`, `complete`, `success`, `succeeded`, `captured`, `settled`. A webhook event the recorder classifies as a charge counts with that status, including `payment.captured`. Refunds, failures, and rows stored with `needs_review` stay out.

### Tests
- `tests/test_agent_analytics_payment_agent.py`: `test_kpi_settled_statuses_match_recorder`. `test_conflicting_amounts_for_one_transaction_are_excluded` still passes.

## [Unreleased] — 2026-10-16 (plan create shares the payment lock; rollback audit matches the claim)

### Fixed
- **`POST /api/payments/plans` with `down_payment_transaction_id` takes #187's `payment_txn_locks` lock.** Inside the transaction the first write is `acquire_txn_lock` on `(tenant_id, txn_key)`, the same writer the webhook and the receipt poller use. A concurrent webhook, poller, and plan-create for one transaction id leave one `payments` row. No index is added on `payments`.
- **The compensating plan-create audit is written after the claim is finalized.** `_undo_plan_create` deletes the claim or stores it `failed`, then writes `payment_plan_create_rolled_back` with that `claim_status`. A delete that raises leaves the claim `failed` and the audit says `failed`.

### Tests
- `tests/test_payment_log_claims.py`: `test_concurrent_webhook_and_poller_inserts_leave_one_row`.
- `tests/test_payment_plan_create_down_payment_claim.py`: `test_rollback_audit_matches_final_claim_state`.
- `tests/test_agent_analytics_payment_agent.py`: `test_conflicting_amounts_for_one_transaction_are_excluded` still counts a transaction once, and leaves it out when the settled amounts disagree.

## [Unreleased] — 2026-10-15 (payment KPIs drop a transaction whose amounts disagree)

### Fixed
- **`summarize_settled_payments` leaves out a transaction whose settled rows disagree on the amount.** A plan-linked row and a SwipeSimple poller or webhook row that share a transaction id but not the cents are no longer reported as the plan amount. The transaction is omitted (`amount_conflicts`). Rows that agree on the cents still count once, preferring the plan-linked row, then a `completed` row.

### Tests
- `tests/test_agent_analytics_payment_agent.py`: `test_conflicting_amounts_for_one_transaction_are_excluded`.

## [Unreleased] — 2026-10-14 (plan create audits a transaction down payment)

### Fixed
- **`POST /api/payments/plans` with `down_payment_transaction_id` audits an inserted down payment.** When no poller or webhook row exists yet, the route inserts the completed payment inside `ClientSession.with_transaction` and writes one `audit_events` row (`payment_plan_down_payment_recorded`) with the signed-in actor, the plan id, the payment id, the transaction id, the amount, and `old_state` / `new_state`. The `_id` follows the #185 rule: `plan-create:{plan_id}:{transaction_id}`, or `plan-create:{tenant_id}:{plan_id}:{transaction_id}` when `SAAS_MULTI_TENANT` is on. If that audit cannot be saved, the transaction aborts and the claim is released.
- **A failed plan-create finalization writes a compensating audit.** `_undo_plan_create` appends `payment_plan_create_rolled_back` (`plan-create-rollback:...`, same tenant rule) after the link or insert audit was attempted and the claim could not be marked applied. The event records the actor, the record ids, the amount, and the transition from the attempted completed payment to `undone`, `retained`, or `incomplete`. If that audit cannot be saved, the claim stays `failed` and the route returns 500 `payment_needs_review`.
- **The same transaction and lock as a provider charge.** The probe runs first. A standalone server or a failed probe returns 503 `transactions_unavailable` and writes nothing (no claim, no plan, no payment, no lock, no audit). Inside the transaction the first write is the `payment_txn_locks` upsert (`tenant_id` + `txn_key`, `$inc` version), the same lock #187 uses, and the driver retries a transient transaction error. No index is added on `payments`. Cash down payments with no transaction id are unchanged.

### Tests
- `tests/test_payment_plan_create_down_payment_claim.py`: `test_inserted_down_payment_audit_is_tenant_scoped` and `test_plan_create_undo_writes_compensating_audit`. The same file covers 503 with no writes and a transient-error retry. No SwipeSimple, Gmail, or Slack calls.

## [Unreleased] — 2026-10-12 (payment agent KPIs: settled and deduplicated)

### Fixed
- **`GET /api/analytics/agent-performance`, "the_payment_agent" `payments_recorded` and `total_collected`.** These used to count and sum every `payments` row with a recent `created_at`, whatever its status. That included declined and refunded webhook rows, and one card payment counted twice when both the poller and the webhook logged it. Plan `/pay` rows were missed entirely because they have `timestamp`, not `created_at`. Now:
  - Rows in the window by `timestamp` or by `created_at` both count, so plan `/pay`, AR and poller/webhook rows are all included. The window is closed on both ends (`start` through `end` of the requested period). A future `paid_at` that AR stores on `payments.timestamp`, or a future `created_at`, is not in the current period (Codex P2 @c0cbce7).
  - Only settled statuses count: approved, paid, completed or success, case-insensitive (so `"Completed"` from `/api/payments` counts). This is the same rule as the plan-payment link in #181. A webhook row also needs `event_type` `payment.completed`.
  - Each transaction id counts once. The preferred row is the one linked to a plan, then a `completed` row, and only when every settled row for that id has the same cents. Settled rows that disagree on the amount are left out (`amount_conflicts`) instead of reporting the plan amount (Codex P2). Rows with no transaction id count on their own.

  - **Refunds and chargebacks (Codex P2):** rows are grouped by transaction id first. If any row for a transaction is a refund, void, chargeback, reversal or dispute (by status or webhook `event_type`), the whole transaction is left out, including a plan-linked row. A partial refund also drops the transaction from these KPIs (conservative).
  - **Card down payments (Codex P2):** `POST /api/payments/plans` now saves `down_payment_transaction_id` as the down-payment row's `transaction_id`, so it dedupes against the poller or webhook row for the same charge. Older down-payment rows have no transaction id. Such a row is suppressed when a settled poller or webhook row has the same booking, the exact same amount and a time within 3 days; each card row can absorb only one down payment.
  - **Only card down payments are matched (Codex P2 @e975130):** a down payment with no transaction id is matched only when its `method` is a card (card, credit, debit or swipe, case-insensitive). Cash, check, other or missing methods are always counted, so a separate cash payment is never dropped. `method` is now loaded by the KPI query.
  - **Refunded card down payments (Codex P2 @e975130):** if such a card down payment matches a provider charge that was refunded, voided or charged back, the down payment is left out too (`down_payments_reversed`), instead of still counting.

  The logic is in `agent_analytics.summarize_settled_payments`.

- **`POST /api/payments/plans` with `down_payment_transaction_id`: one application per transaction id.** The down payment's transaction id is now claimed in `payment_plan_payment_claims` (unique index `uniq_tenant_txn`, the same claim as plan `/pay` in #179) before the plan is created. Two plans created at the same time with the same id get exactly one winner; the rest get 409 `transaction_id_used_on_other_plan`. It is also 409 when the id is already claimed, or already on a payment row that belongs to a plan. If an unlinked poller or webhook row has the id, the plan links that row instead of writing a second one, under the #181 rules: it must be settled (and a webhook row must be `payment.completed`), have the same amount and the same booking, and be the only such row (409 `logged_payment_not_settled`, `transaction_id_amount_mismatch`, `logged_payment_booking_mismatch` or `logged_payment_ambiguous`). The link is a conditional update; if the row changed in between, the request returns 409 `logged_payment_changed`. If anything fails after the claim (plan insert, payment row, link, marking the claim applied), the plan, the payment row or link, and the claim are all undone and the route returns 500 `payment_record_failed`, so nothing is left half-written and the id can be used again. That full undo is skipped when the linked payment was changed by a newer write and can no longer be detached (see below). 503 `payment_dedupe_unavailable` if the claim index can't be ensured. Plans without a transaction id behave as before.
  - Linking writes an `audit_events` record (`payment_plan_logged_payment_linked`, with `reason`, `confidence: 1.0`, `match_method: exact_transaction_id`); if it can't be saved, everything is rolled back. `actor` and `agent_name` come from the signed session (`agent_name`, then `email`, then `role`). A trusted machine key with no session is recorded as `machine_key`. A `created_by` value in the request body is not copied into the audit (Codex P1 @c0cbce7).
  - After the link or insert, the route checks for any other `payments` row with the same id (a poller or webhook row that arrived meanwhile). If one appeared, everything is rolled back and the route returns 409 `logged_payment_ambiguous`.
  - **Codex @bbee713:** the conditional link also pins the validated `booking_number`, so a booking reassigned in between returns 409 `logged_payment_changed` instead of being overwritten (P1). A linked row with no `timestamp` gets the provider's `created_at`, not the link time (P2). Following the #181 rule, an unmatched logged row (blank booking) returns 409 `logged_payment_unowned` and is never attached.
  - Undoing a link only matches while every field this request wrote is unchanged, so a newer write (for example `reconciled`) is kept. In that case the claim is kept as `failed` (`plan_create_rollback_incomplete`) so the id stays blocked for review. The plan is not deleted: it is marked `needs_review` with the same reason, so the payment's `plan_id` still points at a plan. The route returns 500 `payment_needs_review` instead of saying nothing was recorded. Another plan for that booking is refused with 409 `payment_needs_review` until this one is reviewed (Codex P1 @dfb48de).
  - The same review response is used when the rollback itself does not finish (Codex P2 @60fdc19). If deleting the inserted payment or the plan throws, or `delete_one` matches nothing while that row is still there, any plan that remains is marked `needs_review`, the claim stays `failed`, and the route returns 500 `payment_needs_review` (`transaction_id` and `plan_id`). It does not say nothing was recorded. A delete of a payment row that was never inserted still counts as cleared, so a failed insert can roll the plan back.

### Tests
- New `tests/test_agent_analytics_payment_agent.py` (added to `ci.yml`): poller+webhook and poller+plan duplicates, which row is preferred, declined/refunded/voided/pending/blank statuses, webhook failed/refunded events, plan `/pay` rows, rows with no transaction id, and the KPIs from the endpoint itself, refund/void/chargeback cancellation, down-payment matching (matched, not matched, one-to-one, transaction id, refunded card row), and the analytics side of down payments. Future `paid_at` / `created_at` rows are outside the 30-day KPIs. New `tests/test_payment_plan_create_down_payment_claim.py` (added to `ci.yml`): claim and row on a new id, concurrent creates with the same id (one winner, also when linking the same poller row), 409 when claimed or on a plan row, linking settled poller and webhook rows, refusing unsettled/refunded/wrong-amount/wrong-booking/ambiguous rows, rollback when the plan insert, payment write, link or claim update fails, and 503 when dedupe is unavailable. The link audit names the signed-in agent, or `machine_key` for a trusted machine call, and ignores `created_by` on the body. When a newer write blocks unlinking, the plan is kept as `needs_review` and a second plan for that booking is refused. An incomplete undo (delete throws, or delete matches nothing while the row remains) also leaves the plan `needs_review` and keeps the claim.
## [Unreleased] — 2026-10-14 (fail-closed payment reversal recording)

### Added
- **Provider charges, the SwipeSimple receipt poller, and `POST /api/webhooks/payment` record a payment in one MongoDB transaction.** The first write is an upsert on `payment_txn_locks` keyed by `tenant_id` + `txn_key` (`$inc` version). The unique index is on that collection. No index is added on `payments`. A charge then inserts its `payments` row, a tenant-scoped `payment_log_claims` row, and one deterministic audit. If the server cannot run a transaction, the webhook returns 503 `transactions_unavailable` and the poller leaves the Gmail message unread. Nothing is written.
- **`last_payment_*` is stamped only for a clean explicit booking.** The booking must be on the event (staff assign bookings; a blank booking is not inferred), exactly one logical bond must match it, and no refund or failure sibling may exist. A `bond_cases` document and an `active_bonds` document for that same booking are one case only when both have a BondCase id and those ids match, and both are stamped. A missing BondCase id, two documents in one collection, or two different BondCase ids stay `booking_not_unique` with no stamp, `needs_review` on the charge, and one audit. Any other blocked charge is stored with `needs_review` and the bond is not stamped. Out-of-order reversals and cross-booking follow that rule. When a stamp is written, the audit stores the old and new `last_payment_*` values. The poller marks Gmail read only after the commit (or when the receipt was already committed). A charge committed with `needs_review` sends one staff Slack alert after that commit, including the transaction id and the booking when one is known, so the receipt is not the only copy of the review.
- **A webhook refund or failure records only its own row.** `event_kind` is `refund` or `failure`. The same lock is taken, then the row, an audit, and `needs_review` on the one matched bond and the one originating plan when each is unambiguous. It does not write `last_payment_*`, a plan balance, or claim state. The audit stores the old and new `needs_review` and `needs_review_reason` for the payment row, that bond, and that plan. One staff Slack alert is sent after the commit. A Slack failure does not roll the payment back.
- **`POST /api/payments/plans/{plan_id}/pay` takes the same lock and reads the claim, then refund and failure siblings, inside that transaction,** including an idempotent retry of an applied claim. Any sibling returns 409 `payment_needs_review` and does not change the balance.
- **A later charge event that supplies a booking for a blank charge is not a silent duplicate.** When the ownership rules pass, the row is updated, `needs_review` is cleared, the bond is stamped, and a separate audit records the old and new booking, review state, and `last_payment_*`. When they do not, the event returns 409 `payment_conflict` and the blank row is left unchanged.
- **Review alerts and the payment-received Slack note pass through `redact_internal_keys`.** An internal booking key is removed from the message and the details. A normal booking is unchanged.
- **A later booking is checked against the recorded amount and status before enrichment.** A mismatch returns 409 `payment_needs_review`. The bond is not stamped and no enrichment audit is written.
- **A clean charge committed by the receipt poller posts one payment-received note to `SLACK_WEBHOOK_LEADS` after that commit.** A charge that stays `needs_review`, and a replay of a charge already committed, do not post it.
- **One BlueBubbles receipt per transaction.** The poller and the webhook claim an atomic `bb_receipt_sending` marker on the charge claim before calling BlueBubbles. `bb_receipt_sent` is set only after BlueBubbles accepts the send. A failed send clears the sending marker so a retry can send. A second caller that loses the claim does not send.
- **An installment updates the plan only.** The webhook and the receipt poller post it through `post_gateway_event` and do not stamp `last_payment_*` on the bond.
- **A retried charge is not a clean duplicate when that transaction already has a refund or failure.** The sibling is read under the same lock. The caller gets `needs_review`, no second payment row, and no second staff alert.

### Tests
- `tests/test_payment_log_claims.py` (added to `ci.yml`): charge then refund, refund then charge, `/pay` then refund, refund then `/pay` retry, a forced write-conflict retry on the charge and on `/pay`, a cross-booking charge, a blank booking that does not stamp, refund and failure rows that do not move a balance or stamp, the review-state audit's before and after values, a staff-chain mirror that stamps both bond documents, a needs-review charge alert before the poller marks Gmail read, an applied `/pay` retry that sees a reversal inside the lock, a later booking that enriches or conflicts, a review alert that drops an internal booking key, an amount or status mismatch that blocks enrichment, one poller payment-received note after a clean commit, one BlueBubbles receipt whether the poller or the webhook records first, `bb_receipt_sent` only after BlueBubbles accepts, a failed send that clears the sending marker and succeeds on retry, two racing paths that send once, a mirrored pair with a missing BondCase id that does not stamp and writes `needs_review` plus an audit, and a retried charge with a refund or failure sibling that returns `needs_review` without a second alert. No SwipeSimple, Gmail, or live Slack calls.

## 2026-10-16 — Hillsborough/Marion FL: strip impersonation, proxy, solver and invented defaults (still fail_closed)
- Hillsborough: curl_cffi impersonation, Chrome UA, proxy resolver, login/cookie code and the SolveCaptcha client removed. Its only path is login-gated, so there is no public request to move to plain_http; `scrape` makes no source request and returns []. The kept parser sets Status only from a published RELEASE DATE (status_source recorded), else "" (was "In Custody"); bond is the per-charge sum only when every cell publishes an amount, else "" (was "0").
- Marion: residential/Tailscale proxy, curl_cffi Chrome impersonation and the Chrome UA removed; the fetch path is plain_http with the honest UA (typed blocks), still behind the guard. Status from the published InCustody column or Release Date (status_source), else ""; bond "" when unknown (was "0"), published 0 kept.
- Both stay fail_closed in Health, the source guard and the matrix.

## 2026-10-16 — Re-confirm joins the payment plan to the confirmation session
- A second `POST /api/paperwork/confirm-premium` with the same amounts calls `ensure_payment_plan_for_confirmation` with the confirmation Mongo session. Matching terms return the existing plan (`plan_created` false) and do not insert another `payment_plans` row or audit row. A different amount is still 409 `premium_change_requires_reason`.
- The plan function is not called without that session. Tests stay in `tests/test_premium_confirmation.py` (already on the `ci.yml` list).

## 2026-10-16 — Manatee FL status only from a published Released label or date
- A blank, "No", "N/A" or "-" Released cell now gives Status "" (it was "In Custody"). The published label "In Custody" gives In Custody; "Yes"/"Released" or a release date gives Released. status_source is recorded (`published_released_cell_label` / `published_release_date`). Unrecognised values still raise ParseDriftError.


## 2026-10-16 — Manatee Clerk FL status "" instead of "Unknown"
- Court filings publish no custody field, so Status is "" (was "Unknown"); no status_source.

## 2026-10-16 — Pasco FL status provenance; no PII in logs
- Status is tied to the source's custody-only view (JMC `/inCustody` route, `custody/GetInCustody` endpoint, distinct from `/pastArrests`) and recorded as `status_source=published_in_custody_view`; no longer an unexplained constant.
- Removed a debug log that printed the full name; charge/roster failure logs carry the exception type only. Bond rules unchanged (published 0 kept, unknown "").

## 2026-10-16 — Brevard FL honest identity
- Requests go through plain_http with the honest UA and TLS verified; Chrome UA removed. 401/403/429/challenge/reset raise EgressBlocked (detail fetches no longer swallow blocks). Detail logs carry the exception type only (no URL). Status/bond/booking rules unchanged.

## 2026-10-16 — Collier FL bond from the published bond span only
- Bond_Amount comes only from this person's own lblBondAmount/lblBondSummary `$` figure; never from charge text; "" when none. A published $0 is now kept as "0" (it was dropped to ""). Format "1500" (was "1500.0").
- Record-parse warnings log the exception type only. Status stays "" (no hard-coded In Custody).

## 2026-10-16 — Miami-Dade FL honest identity; no invented status
- ArcGIS queries now go through plain_http with the honest UA and TLS verified; Chrome UA removed. EgressBlocked/SourceTLSInvalid propagate typed instead of being wrapped in MiamiDadeContractError.
- Status is "" (was "Unknown"): the layer publishes no custody field. Bond stays "", and the owner-approved internal natural key is unchanged.

## 2026-10-15 — Mecklenburg NC honest identity; typed errors; published-only status, bond and charges
- plain_http (`make_session` + `request`) with the honest UA, TLS verified; Chrome UA removed.
- Swallowed errors removed: the landing and roster pages raise typed errors (EgressBlocked/SourceTLSInvalid, HTTPError, ParseDriftError on non-JSON) instead of returning []. Per-booking detail failures keep "" fields and log the exception type only; blocks always raise.
- All three hard-coded "In Custody" values removed: Status is "" (the `activeOnly=true` roster scope is not proven custody-only and no per-person custody field is published).
- Bond is the ActualBailAmount sum only when every charge publishes a numeric amount; otherwise "" (was "0"). A published 0 is kept. Unknown charges are "" (was "Unknown").

## 2026-10-15 — SC Lancaster/York honest identity; published-only status, bond and charges
- Lancaster: plain_http via the shared New World `_HonestSession` (honest UA, TLS verified); Chrome UA removed; EgressBlocked/SourceTLSInvalid propagate. Hard-coded "In Custody" removed: status only when the listing echoes the source's InCustody checkbox as checked (`status_source=published_in_custody_filter`) or a published InCustody column; else "". Unknown bond/charges are "" (no "0"/"Unknown"); published $0 kept; per-charge bonds summed only when every charge publishes one. Bond format "1500". Detail logs carry no URL.
- York: plain_http with the honest UA; 403/challenge/reset raise typed blocks. Status "In Custody" from the published "In Jail" release cell (`published_release_cell_in_jail`), "Released" from a published release date (`published_release_date`), else "" (was "Unknown"). Blank Total Bond is "" (was "0"); published 0 kept.

## 2026-10-15 — Orange NC honest identity; published-only charges, bond and status

- `scrapers/counties_nc/orange.py`: every request goes through `scrapers.plain_http` (honest UA, certificate verified, Chrome UA removed). Egress/TLS blocks are re-raised from the PDF loop instead of being skipped.
- Bond_Amount sums the printed per-charge `$` amounts only when every charge prints one (a printed `$0` is kept); blank or `NOBD` makes it "" (was "0" or a partial sum). Charges is "" when none are printed (was "Unknown").
- Status is "In Custody" only under the source's own current-only report title ("Daily In Custody Report" / "Detainees In Confinement Report"), recorded as `extra_data.status_source = "published_in_custody_report_label"`; otherwise "".
- Booking keys stay the source `Bk #`. Tests: `tests/test_nc_orange_honest.py` (on the ci.yml list). Recon: `docs/recon/NC_ORANGE_ROSTER_SCOPE_2026-10-15.md`.

## 2026-10-15 — plain_http: connection reset/abort/EOF before response is egress_block connection_reset

- `scrapers/plain_http.py`: `http.client.RemoteDisconnected`, `ConnectionResetError`/`ConnectionAbortedError`, urllib3 `ProtocolError('Connection aborted.')` (raw or wrapped in `requests.ConnectionError`) and EOF before any response now raise `EgressBlocked("egress_block: <county> connection_reset: ...")`, so Health records them as egress-blocked (anti_bot, egress_block, not retried) instead of a generic network error.
- `tls_cert_invalid` stays limited to a certificate that was presented and rejected. Timeouts (`requests.Timeout`, urllib3/socket timeouts) are re-raised unchanged under their existing network label; DNS and refused connections are unchanged. Nothing is retried, with weaker settings or otherwise.
- Tests: `tests/test_plain_http_connection_reset_mapping.py` (on the ci.yml list) covers each exception path and the Health classification.

## 2026-10-15 — Seminole FL honest plain HTTPS (supersedes #208)

- `scrapers/counties/seminole.py`: curl_cffi `chrome131` impersonation and the Chrome UA are removed. All requests go through `scrapers.plain_http` (honest UA, TLS verified). Blocks (`AntiBotBlocked`: egress_block / tls_cert_invalid) are re-raised past the per-letter and per-detail handlers.
- Bond is the published Total Bond only: "" when blank, NO BOND, HOLD or text, and a published $0 stays "0". Charges are "" when no charge rows are published.
- Status comes only from the published detail Status label, recorded as `extra_data.status_source = "published_detail_status"`. Otherwise it is "" (no more default "In Custody"). Detail-error logs no longer include names.
- The box probe got a Cloudflare 403 (`docs/recon/FL_SEMINOLE_HONEST_2026-10-15.md`). Health stays `unverified`; fail_closed is a CoS call after a Leads Ops read. Tests: `tests/test_fl_seminole_plain_https.py` (on the ci.yml list).

## 2026-10-15 — Southern Software Citizen Connect base: honest identity; published-only bond, charges and status

- `scrapers/southern_sw_base.py`: every request goes through `scrapers.plain_http` (honest UA, certificate verified; the Chrome UA is removed). Blocks raise. The whole-run `except Exception: return []` and the per-endpoint swallow are removed, so failures are visible.
- Bond_Amount is the published Bond Total (a 0 is kept); else the per-charge Bond sum only when every charge publishes one; else "". It was "0". Charges come from published charge items only, "" when none (was "Unknown"; the free-text heuristic is removed).
- Status: "In Custody" only for the source's "Current Confinements" view (`extra_data.status_source = "published_current_confinements_view"`). The last-7-days admits fallback gives "" (was "Unknown").
- Affects 38 live subclasses: SC Dorchester, Chesterfield; 24 NC; 12 GA. The 12 AL/TN fail-closed guards are unchanged. Tests: `tests/test_southern_sw_honest.py` (on the ci.yml list), plus updated SSW parser tests. Recon: `docs/recon/SSW_CITIZEN_CONNECT_HONEST_2026-10-15.md`.

## 2026-10-15 — FL New World (Flagler, Walton): honest identity; published-only status

- `scrapers/fl_newworld.py`: every request goes through `scrapers.plain_http` (honest UA, certificate verified; the Chrome UA is removed). Blocks raise and are re-raised past the per-detail handler. Detail-fetch logs no longer include the URL or error text.
- Status is no longer hard-coded "In Custody". It is set only for an open booking, and only from the listing's published per-row In Custody column (Walton, `status_source = "published_in_custody_column"`) or, without that column, from the source's own echoed "In Custody" filter (Flagler, `"published_in_custody_filter"`). Otherwise it is "".
- Bond, charges and booking keys are unchanged (published only; source `YYYY-NNNNNNNN`). Tests: `tests/test_fl_newworld_honest.py` (on the ci.yml list). Recon: `docs/recon/FL_NEWWORLD_HONEST_2026-10-15.md`.

## 2026-10-15 — Okaloosa FL: honest identity; no invented custody status

- `scrapers/counties/okaloosa.py`: requests go through `scrapers.plain_http` (honest UA, certificate verified; the Chrome UA is removed). Blocks raise as typed errors (not wrapped as contract errors).
- Status is "" (was hard-coded "In Custody"). The roster `status` code is never shown by the official app, so it isn't a published custody label, and the roster isn't custody-only (9/100 rows were "0"). The `status == "1"` filter is kept. The detail `releaseDate` ("Released Date" in the app) is recorded as Release_Date when published.
- Bond (CoS: $0 is unpublished), charges and booking keys are unchanged. Tests: `tests/test_fl_okaloosa_honest.py` (on the ci.yml list); the existing Okaloosa API tests' fake sessions now route through `request`. Recon: `docs/recon/FL_OKALOOSA_HONEST_2026-10-15.md`.

## 2026-10-15 — Pinellas FL: status only from the published booking-cell custody line

- `scrapers/counties/pinellas.py` `_row_to_record`: a blank custody line in the row's booking cell now gives Status "" (it was "In Custody"). A published line gives "Released" (contains "released"), "In Custody" ("in custody" / "in jail"), or the published text verbatim, recorded as `extra_data.status_source = "published_booking_cell_custody"`. The booking-date search is not a proven custody-only view.
- Relay-only setup, modal flow, bond, charges and keys are unchanged. No live probe (relay-only). Tests: `tests/test_fl_pinellas_status_only.py` (on the ci.yml list). Recon: `docs/recon/FL_PINELLAS_STATUS_2026-10-15.md`.

## [Unreleased] — 2026-10-15 (Gaston NC: honest identity; published-only charges/bond/status)

### Fixed
- **Gaston (NC) drops the Chrome User-Agent.** `gaston.py` sends every request through `scrapers.plain_http` via `_HonestSession` (honest UA, certificate verified). A block or bad certificate raises `egress_block:` / `tls_cert_invalid:`, including on a detail page, where other single-detail failures still skip.
- **Published-only fields.** `Charges` is `""` when none are published (was `"Unknown"`). Bond is the published Total Bond Amount, else the per-bond sum when every amount is published, else `""`; a published `$0.00` is kept as `"0"` (was `"0"` for unknown). Status comes from the listing's own **"In Custody"** column: `Yes` gives "In Custody" for the unreleased booking (`extra_data.status_source="published_in_custody_column"`), and anything else is `""`. Booking keys are unchanged (detail heading `YYYY-NNNNNNNN` only), with tests rejecting Subject Number and other non-source keys. One honest probe (2026-10-15) got **HTTP 200**, with 14/14 rows `In Custody = Yes` (`docs/recon/NC_GASTON_ROSTER_SCOPE_2026-10-15.md`). Tests: `tests/test_nc_gaston_honest.py`; the gap-queue Gaston tests now patch `_HonestSession`.

## [Unreleased] — 2026-10-15 (Pitt NC: honest identity; no invented charges/bond/status)

### Fixed
- **Pitt (NC) drops the Chrome User-Agent.** `pitt.py` sends every request through `scrapers.plain_http` via `_HonestSession` (honest UA, certificate verified). Blocks raise `egress_block:` / `tls_cert_invalid:`, and other transport errors propagate.
- **No invented fields.** `Charges="Unknown"` becomes `""` and `Bond_Amount="0"` becomes `""` (the public listing publishes neither). `Status="In Custody"` becomes `""`: the source is titled "Detainee Search" with no current-only label or view, no release column and no population figure, so custody-only isn't proven. A published grid status would win (`extra_data.status_source`). Only digit `Booking Number` keys are kept, as before. The one honest probe (2026-10-15) got **ConnectionError (remote closed the connection)** (`docs/recon/NC_PITT_ROSTER_SCOPE_2026-10-15.md`). Tests: `tests/test_nc_pitt_honest.py`; `tests/test_gap_queue_nc_tx_sc.py` now expects `""` for charges/bond.

## [Unreleased] — 2026-10-15 (Newberry SC: honest identity; published-only bond/status)

### Fixed
- **Newberry (SC) drops the Chrome User-Agent and `verify=False`.** `newberry.py` sends the inmate-search page and PDF requests through `scrapers.plain_http` via `_HonestSession` (honest UA, certificate verified). A block or bad certificate raises `egress_block:` / `tls_cert_invalid:`, and a missing PDF or unreadable text raises `NewberryContractError` instead of returning `[]`.
- **Bond is published-only.** It's the explicit `Bond $N` line only; with none it's `""`, and a printed `$0.00` is kept. It never defaults to `"0"` (both layouts).
- **Status is never invented.** The PDF is "Prisoners/Charges Booked In by Date Range" and lists released people (21 `Released` lines across 32 bookings on 2026-10-15), so it's **not custody-only** and has no current-only label or view. A published `Released <date>` line gives `Released` + `Release_Date` (`status_source="published_release_line"`); anything else is `""`. `Booking_Date` is no longer back-filled from the release date. Probe: page and PDF **HTTP 200** (`docs/recon/SC_NEWBERRY_ROSTER_SCOPE_2026-10-15.md`). Tests: `tests/test_sc_newberry_honest.py`.

## [Unreleased] — 2026-10-15 (Florence SC: honest identity; published-only bond; no invented custody)

### Fixed
- **Florence (SC) drops the Chrome User-Agent and `verify=False`.** `florence.py` sends every request through `scrapers.plain_http` via `_HonestSession` (honest UA, certificate verified; the `urllib3` warning suppression is gone). A block or bad certificate raises `egress_block:` / `tls_cert_invalid:` instead of the old `return []`, and every letter failing raises `FlorenceContractError`.
- **Bond is published-only.** It's the per-charge `Bond` cells summed via `total_published_bond`: blank or "No Bond" on any charge gives `""`, and a published `$0.00` gives `"0"`. It never defaults to `"0"`, and the format now matches other counties (`1250`, not `1250.00`).
- **Status comes from the portal's own view, never a hard-coded "In Custody".** CoS decision (b): rows parsed from the county's **Current** view (`/index`, plus `inmates`/`charges`, judged by the response URL) get "In Custody" with `extra_data.status_source="published_current_label"`. Rows from `index-released` / `inmates-released` / `charges-released`, or of unknown origin, get `""`. A published detail `Status` wins (`published_status`). The county publishes no population figure to compare against (`docs/recon/SC_FLORENCE_ROSTER_SCOPE_2026-10-15.md`). One honest probe (2026-10-15) got **HTTP 200**. Tests: `tests/test_sc_florence_honest.py`.

## [Unreleased] — 2026-10-15 (Hernando FL: honest identity; no roster custody default)

### Fixed
- **Hernando (FL) drops the Chrome User-Agent and the roster "In Custody" default.** Every request (search GET/POST, detail GETs, and the #156 `fetch_bond_recheck`) goes through `scrapers.plain_http` via `_HonestSession`: honest UA, certificate verified. A 401/403/429, challenge page, dropped handshake or bad certificate raises `egress_block:` / `tls_cert_invalid:` instead of being counted as a skipped booking. In the re-check the worker records `fetch_error:<type>` and writes nothing. Roster rows start with `Status=""`: the search is **not custody-only** (the form's own "Include Released?" box is ticked). Custody still comes only from the detail page's published `Release Date/Time` (#149). Bond (published-only), the detail pacing (`REQUEST_PAUSE_S`) and `MAX_DETAILS_PER_RUN` cap are unchanged. One honest probe (2026-10-15) got **HTTP 200** (`docs/recon/FL_HERNANDO_ROSTER_SCOPE_2026-10-15.md`). Tests: `tests/test_fl_hernando_honest_identity.py`; re-check hook tests now patch `_HonestSession.get`.

## [Unreleased] — 2026-10-15 (Polk FL: no In Custody default)

### Fixed
- **Polk (FL) no longer defaults status to "In Custody".** `polk.py` uses `published_status(row, release_date)`: a published `ReleaseDate` gives `Released`, a published status field is kept as written, and anything else is `""`. SearchJail is a booking-date search whose rows carry `ReleaseDate`, so it's **not custody-only**. The one honest probe (2026-10-15) got `connection_reset` (`docs/recon/FL_POLK_ROSTER_SCOPE_2026-10-15.md`). Bonds stay published-only. Tests: `tests/test_fl_polk_honest_status.py`.

## [Unreleased] — 2026-10-15 (Duval FL: no invented custody)

### Fixed
- **Duval (FL) no longer invents custody status.** `duval.py` drops the `"Released" if release_date else "In Custody"` rule on the API path and the hard-coded `Status="In Custody"` on the DOM fallback. A published release date gives `Released`, a published status field (`published_status`) is kept as written, and anything else is `""`. The JSO inmate search is **not proven custody-only**: the API contract carries release-date fields, and the one honest probe (2026-10-15) failed TLS verification (`docs/recon/FL_DUVAL_ROSTER_SCOPE_2026-10-15.md`). The DrissionPage/ATIMS gate is unchanged (later PR). Tests: `tests/test_fl_duval_honest_status.py`.

## [Unreleased] — 2026-10-15 (Palm Beach pbso_parse: no In Custody default)

### Fixed
- **`scrapers/pbso_parse.py` no longer defaults status to "In Custody".** Both the card default and `row_to_ingest_dict`'s `or "In Custody"` are gone. A published release date gives `Released`, a published `Status:` / `Custody Status:` line is kept as written, and anything else is `""`. The PBSO blotter is **not proven custody-only**: it's a booking-date-range search (`#start_date`/`#end_date`) and its cards publish a `Release Date`, so released people are listed. Parse-only; the request path (#224) and `palm_beach.py` are untouched. Tests: `tests/test_pbso_parse_status.py`.

## [Unreleased] — 2026-10-15 (Orange FL: honest UA; status published or roster presence)

### Fixed
- **Orange (FL) no longer sends a Chrome User-Agent or invents "In Custody".** `orange.py` uses `scrapers.plain_http` (honest UA, certificate verified) for every BestJail JSON GET. Status is a published custody field if there is one (`published_status`); otherwise "In Custody" from roster presence, because the roster is proven custody-only. The county page reads "Current Inmate Database ... people currently in jail" and "When a person is released from jail, they will no longer appear in these listings". Roster rows carry no release fields. 2,919 roster bookings vs the county's published daily population of 2,976 (`docs/recon/FL_ORANGE_ROSTER_SCOPE_2026-10-15.md`). `extra_data.status_origin` records `published` or `roster_presence`. Bond was already published-only (blank cell → `""`; published `0.00` kept). Blocks raise `egress_block:` / `tls_cert_invalid:` with no stealth, proxy or `verify=False`. One honest probe (2026-10-15) of the inmate portal got **HTTP 200**. Tests: `tests/test_fl_orange_honest_status.py`.

## [Unreleased] — 2026-10-15 (one financed plan per premium confirmation)

### Added
- **`ensure_payment_plan_for_confirmation` writes one `payment_plans` row per confirmation.** `dashboard/services/payment_plan_creation.py`. The row uses the premium-confirmation fallback shape (`source: premium_confirmation`, installment `amount_cents`, remainder on the last installment). `_id` and `plan_id` are `sha256(tenant_id|confirmation_id)`, so a row already stored under that key is reused (`created: false`). A fallback row found by booking number and that source is the same plan. Different financed terms raise `PlanTermsConflict`. A passed session joins the caller's transaction. With no session, the plan and the `payment_plan_created` audit row run in `with_transaction`; no replica set raises `transactions_unavailable` and writes nothing. The audit `_id` is `payment-plan-created:{tenant}:{plan_id}`. No index is created on `payments`.

### Tests
- `tests/test_payment_plan_creation.py` (mocked Mongo only). `tests/test_payment_plan_link_core.py`, which `ci.yml` already names, runs that file in CI.

## [Unreleased] — 2026-10-14 (financed installment invoices)

### Added
- **Due installments stage one SwipeSimple invoice.** The hourly `installment_invoices` cron writes a send-once claim for each `premium_confirmation` installment whose due date is today or earlier. The reference is `{booking}-I{n}` and the amount is that row's `amount_cents`. `SWIPESIMPLE_LIVE` off records a dry-run and does not call SwipeSimple. LIVE without a session leaves the row unstaged so the next run can retry. `SWIPESIMPLE_DISPATCH_LIVE` off does not text. A second run the same day stages nothing. Staff `TEST-` bookings do not HTTP unless `SWIPESIMPLE_TEST_CASE_INVOICES=1`.
- **Paid, failed, and refunded gateway events post to the plan.** `POST /api/webhooks/payment` (HMAC unchanged) and the Gmail receipt poller call `apply_plan_payment` / `reverse_plan_payment`. A paid installment drops `balance_remaining_cents` once; a replay does not. A booking that does not match the plan is 409 and writes nothing. A decline writes one `payment_plan_payment_failed` audit and does not move the balance. A refund restores the balance once and marks the row reversed. The down-payment invoice (reference = booking number, no installment) does not consume the financed balance. Production flags are not changed.

### Fixed
- **A paid installment against a confirmation plan increments numeric balances.** `ensure_payment_plan_for_confirmation` stores `balance_remaining` and `total_paid` as decimal strings (`1000.00`). Posting rewrites those strings to numbers in the same transaction, then `$inc`s them. `balance_remaining_cents` stays the integer source of truth. A string that is not an amount, and has no cent field, posts nothing.

### Tests
- `tests/test_installment_invoices.py`. `installment_invoice_claims` is tenant-owned in `dashboard/tenancy/constants.py` (known-collection count 122).

## [Unreleased] — 2026-10-15 (Aiken SC: plain honest HTTPS; published-only bond/status)

### Fixed
- **Aiken (SC) no longer uses curl_cffi, Chrome impersonation, or `verify=False`.** `aiken.py` reads DTNSearch with `scrapers.plain_http` (honest UA, certificate verified). Blocks raise `egress_block:` / `connection_reset:` / `tls_cert_invalid:` with no verify-off fallback. Bond is published-only (`""` when unknown; a published 0 is kept). Status is never hard-coded "In Custody". Charges default to `""` instead of "Unknown". One honest probe (2026-10-15) of the DTNSearch form got **connection_reset**. Tests: `tests/test_sc_aiken_plain_https.py`.

## [Unreleased] — 2026-10-15 (Lake: honest UA, published-only status/bond; SolveCaptcha kept)

### Fixed
- **Lake (FL) no longer sends a Chrome User-Agent or invents "In Custody".** `lake.py` uses `scrapers.plain_http` (honest UA, certificate verified) for the inmate-search landing GET and the recent_data API POST. The owner-approved SolveCaptcha Turnstile path is unchanged. Status comes only from a published custody field/flag (`published_status`); otherwise `""`. Bond is published-only (`total_bond_amount` missing/blank → `""`; explicit 0 kept; negative → `NO BOND` + `""`). One honest probe of the landing page (2026-10-15) got **connection_reset**. Tests: `tests/test_fl_lake_honest_status.py`.

## [Unreleased] — 2026-10-15 (DCN base: honest identity, published-only bond/status, bid-only keys)

### Fixed
- **`scrapers/dcn_base.py` no longer invents bond, custody status or booking keys, and drops the Chrome disguise.** Shared by Carteret / Lee / Halifax / Richmond / Moore (NC), Darlington (SC) and DeSoto (FL). HTTP goes through an honest `plain_http` session (verified certs; 401/403/429 / challenge / TLS failures raise). Bond uses `charge_bond_amount` / `total_published_bond` (`""` when unknown; a published 0 is kept). Status is `""` (never hard-coded "In Custody"). Roster rows without a URL `bid` are dropped (no name/date hash, no person `id`). DeSoto's fail_closed `scrape()` is unchanged. Tests: `tests/test_dcn_base_cleanup.py`.

## [Unreleased] — 2026-10-15 (Lee bulk roster: unknown status is "")

### Fixed
- **`LeeCountyScraper._normalize_record` no longer defaults every roster row to "In Custody".** The roster merges `/public-api/bookings?inCustody=true` with a `startBooking`/`endBooking` date range that also lists released and bonded rows (per the scraper's own variant comment and the 2026-10-08 source contract: rows publish `inCustody` and `releaseDate`). Status is now "In Custody" only when the row publishes `inCustody: true`, "Released" on a release date or `inCustody: false`, the published `status`/`currentStatus` when present, else `""`. `""` is blocked by the #220 outreach guard. Stored rows are not touched. Tests: `tests/test_lee_roster_status_unknown.py`.

## [Unreleased] — 2026-10-15 (Lee scraper refresh: missing inCustody flag is "")

### Fixed
- **`LeeCountyScraper._fetch_single_booking` no longer turns a missing `inCustody` flag into "In Custody".** It reuses `url_ingest_service.published_custody_status` (published status string, else an explicit flag mapped to "In Custody"/"Released", else `""`). A `""` status is not in `IN_CUSTODY_STATUSES`, so the #220 outreach guard keeps blocking it. Stored rows are not touched. Tests: `tests/test_lee_scraper_incustody_unknown.py`.

## [Unreleased] — 2026-10-15 (Lee URL ingest: missing inCustody flag is "")

### Fixed
- **`url_ingest_service._ingest_lee_county_api` no longer turns a missing `inCustody` flag into "In Custody".** New `published_custody_status()`: a published status string wins; an explicit `inCustody` (bool or "true"/"false") maps to "In Custody"/"Released"; a missing, null or unrecognized flag is `""`. Stored rows are not touched. Tests: `tests/test_url_ingest_incustody_unknown.py`.

## [Unreleased] — 2026-10-15 (status-fallback writers: unknown custody status is "")

### Fixed
- **The bookmarklet merge and the PBSO Mongo ingest fallback no longer invent "In Custody".** `booking_extract_merge.merge_booking_extract` keeps the stored status, else the status the page published (`published_status`), else `""`. That applies to both the scoring record and the newly inserted arrest row. `url_ingest_service._ingest_pbso_from_mongo` returns the stored `status`/`Status` or `""`. Stored rows are not rewritten. Tests: `tests/test_status_fallback_writers.py`.

## [Unreleased] — 2026-10-15 (Duval and Palm Beach: unknown bond is "", published 0 kept)

### Fixed
- Duval and Palm Beach: an unknown bond is now "" instead of a counted "0". PBSO cards sum only published Current/Original Bond amounts (any NO BOND/blank line gives ""); a published $0.00 stays "0". Duval JSON bond values are normalized through `charge_bond_amount`, and the DOM fallback is "". Stored rows and prod data are not touched. Tests: `tests/test_fl_duval_palmbeach_bond_defaults.py`.

## [Unreleased] — 2026-10-15 (DeSoto: plain honest HTTPS, no browser stealth / cert bypass; bond published-only; custody only from source)

### Fixed
- **DeSoto (FL) no longer drives a stealth browser with certificate checks off.** `desoto.py` used DrissionPage via `BaseScraper._get_browser_options()` (a stealth Chrome UA and `--ignore-certificate-errors`). It now reads the DCN roster with `scrapers.plain_http` (honest UA, certificate verified), using the `DCNBaseScraper` roster parser and the grid's own DevExpress pager callback (the path documented in `FL_HOME_COUNTIES_SOURCE_CONTRACT_2026-10-08.md`). Every request, including the pager POST and the detail GETs, raises `egress_block:` on a block and `tls_cert_invalid:` on a real certificate failure, with no workaround. The one honest probe from the agent box (2026-10-15) got **HTTP 403**; on 2026-10-08 it was 200.
- **Bond:** it used to sum only the numeric cells and default to `"0"`, and stored amounts as `"1500.0"`. It now uses a per-charge `published_bond` slot: the sum only when every charge shows an amount, a published `0` stays `"0"`, and otherwise `""` (including when no detail page was fetched).
- **Status:** it was `"In Custody"` unless a release date was shown. It is now `"Released"` only when the source publishes a release date, and `""` otherwise.
- **Booking key unchanged:** the URL `bid`, as before. Rows without a `bid` are dropped and never synthesized. **Health stays `unverified` / matrix `recon_only`**; the 2026-10-08 CoS finding (`bid` is an internal record id, not a booking number) still stands, and there is no new evidence.

### Changed
- **DeSoto (FL) is now `fail_closed` (CoS option 1 on #222, 2026-10-15): no source request and no writes.** The DCN roster publishes no booking number; the only key is the site's internal `bid` (CoS 2026-10-08).
  - `desoto.py` is `SOURCE_CONTRACT_VALIDATED=False` and `scrape()` returns `[]` before any request. The plain-HTTPS rewrite above is kept in `_fetch_and_parse()`, ready to lift.
  - Health `SCRAPER_SOURCE_STATES["DeSoto (FL)"]="fail_closed"`.
  - `source_guard.SOURCE_HOST_LABELS` adds `desotosheriff.org`. The existing entry was `.com`, but the roster lives on `jail.desotosheriff.org`, so re-checks and detail fetches were not actually being refused.
  - Evidence files, the matrix (`--check` ok; fail_closed 133 → 134), `FL_67_STATUS` row 49 (counts 33/24) and the new `docs/recon/FL_DESOTO_FAIL_CLOSED_2026-10-15.md` are updated.

### Tests
- `tests/test_fl_desoto_bond_custody_defaults.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-15 (SmartWEB: honest plain HTTPS; blocks fail visibly)

### Fixed
- **`scrapers/fl_smartweb.py` no longer sends a Chrome User-Agent.** The shared fetch now uses `scrapers.plain_http` (honest UA, certificate verified) for the form GET, the form POST and the `AddMoreResults` POSTs. A 401/403/429 or a challenge page raises `egress_block:`, a real certificate failure raises `tls_cert_invalid:`, and a dropped handshake raises `egress_block: … connection_reset`. Nothing works around a block. This affects Bradford, Dixie, Escambia, Gilchrist, Glades, Hamilton, Madison, Putnam, Santa Rosa, Sumter and Taylor; no county module had its own disguise. The honest probe from the agent box (2026-10-15): 8 of 11 returned 200 with the search form; Santa Rosa got a dropped TLS handshake (connection_reset); Bradford and Taylor (plain-HTTP hosts) timed out on connect. They are flagged only, not switched off.

### Tests
- `tests/test_fl_smartweb_plain_https.py` (added to the `ci.yml` list). The `test_fl_smartweb_legacy_paging` / `_unknown_bond` fakes gained `request()` and response headers for the plain_http path.

## [Unreleased] — 2026-10-15 (Lee outreach / bounty alerts: a missing or unknown status is never in custody)

### Fixed
- **`core/lee_county_master.py`:**
  - The Lee overview's "in custody" count also counted docs with **no** `status` (`$exists: False`). It now counts only recognised in-custody statuses (`IN_CUSTODY_FILTER`).
  - The Lee leads list showed a missing status as `"In Custody"`. It now shows `""` and adds an `in_custody` boolean.
  - The **autopilot outreach sweep** had no custody condition at all. It now requires `IN_CUSTODY_FILTER` in the query and also skips any candidate that isn't `is_in_custody_status`, so a lead with an unknown status is never auto-contacted as in custody.
  - The manual send path is unchanged (staff choice).
- **`dashboard/services/bounty_hunter_service.py`:** the high-value Slack alert treated a blank `custody_status` (`""`) as in custody. Blank is now excluded.

### Tests
- `tests/test_lee_outreach_unknown_status.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-15 (SmartWEB: Status only from the source; unknown is "")

### Fixed
- **`scrapers/fl_smartweb.py` no longer invents custody.** A card with no recognised `Status:` token fell through to `"In Custody"`. The new `status_from_source()` uses a whole-token lookup with no substring tests: `In Jail`/`In Custody` give `"In Custody"`, `Out of Jail`/`Released` give `"Released"`, and anything else or no status gives `""`. It is the same mapping as Suwannee (#218). It affects every SmartWEB county: Bradford, Dixie, Escambia, Gilchrist, Glades, Hamilton, Madison, Putnam, Santa Rosa, Sumter and Taylor. An honest probe of Hamilton (2026-10-15) confirmed the source tokens are `Status: In Jail` and `Status: Released`; the separate `Visitation Status:` line is not matched.
- Downstream checks: the re-check predicates (`is_in_custody` / `is_released`), lead scoring, feature engineering, the Mongo round trip and the sheet row all treat `""` as unknown or neutral. The custody-filtered re-check queries skip a blank-status row rather than assuming custody.

### Tests
- `tests/test_fl_smartweb_status_from_source.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-15 (Suwannee: unpublished bond is "", published 0 kept; custody only from source; honest HTTPS)

### Fixed
- **Suwannee (FL) no longer invents a `$0` bond.** The charge loop started each booking at `0.0` and added only numeric bonds, so blank, NO BOND or HOLD bonds, a missing bond, or no charges gave `"0"` or a partial sum. Each charge now gets a slot from `published_bond.charge_bond_amount`, and the total uses `total_published_bond`: the sum only when every charge shows an amount, otherwise `""`. A published `$0.00` stays `"0"`.
- **Custody only from the source.** A missing `Status:` used to default to `"In Custody"`, and the greedy status match treated `"Out of Jail"` as in custody because it contains "jail". The status is now read as a bounded token: `In Jail`/`In Custody` give `"In Custody"`, `Out of Jail`/`Released` give `"Released"`, and anything else, or no status, gives `""`.
- **Chrome disguise removed.** The Chrome `User-Agent` is gone, and the form GET/POST and `AddMoreResults` calls go through `scrapers.plain_http` (honest UA, certificate verified). A block raises `egress_block:` and a real certificate failure raises `tls_cert_invalid:`. There was no `verify=False` to remove.

### Tests
- `tests/test_fl_suwannee_bond_custody_defaults.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-15 (Bay: unpublished bond is "", published 0 kept; no invented custody; honest HTTPS)

### Fixed
- **Bay (FL) no longer invents a `$0` bond.** `parse_store_row` summed only the numeric `Bond:` lines and started from `0.0`, so a booking with no bond shown, `NO BOND`/`HOLD`, or a charge missing its bond came out as `"0"` (or as a partial sum). Each charge now has its own slot, filled by `published_bond.charge_bond_amount`, and the booking total uses `total_published_bond`. It is the sum only when every charge shows an amount; otherwise it is `""`. A published `$0` stays `"0"`.
- **Custody is no longer invented.** `Status` was hard-coded `"In Custody"`, but the source never states custody, so it is now `""`.
- **Chrome disguise removed.** The Chrome `User-Agent` is gone and every request goes through `scrapers.plain_http` (honest UA, certificate verified). A block raises `egress_block:` and a real certificate failure raises `tls_cert_invalid:`. There was no `verify=False` to remove.

### Tests
- `tests/test_fl_bay_bond_custody_defaults.py` (added to the `ci.yml` list). `tests/test_fl_gap_queue.py`'s landing-drift fake now stubs `session.request` (the plain_http path).

## [Unreleased] — 2026-10-15 (Highlands / Monroe: plain HTTPS, no stealth; no invented $0 or custody)

### Fixed
- **Highlands (FL) and Monroe (FL) no longer disguise themselves or turn off certificate checks.** Both used curl_cffi `impersonate="chrome131"`, a Chrome User-Agent, a "Stealth Stack" header block and `verify=False` (with urllib3 warnings silenced). Both now use `scrapers.plain_http` (honest UA, TLS verified). A block fails visibly with `egress_block:` and a TLS failure with `tls_cert_invalid:`; nothing works around it. Plain verified GETs from the box returned 200 JSON for both (the keysso.net chain now verifies).
- **Highlands bond:** `NO BOND` (319 of 469 live rows) was stored as `"0"`; it is now `Bond_Type="NO BOND"` with the amount `""`. Blank or text is `""`; a published `$0.00` stays `"0"`.
- **Monroe bond:** missing / `NO BOND` / text is `""` (was `"0"`); a published `0` stays `"0"`.
- **Custody:** both hard-coded `Status="In Custody"`. Highlands' feed has no custody field and Monroe's is an arrest log, so Status is `""`.

### Changed
- **Monroe (FL) is now `fail_closed` (CoS 2026-10-15), with no source request and no writes.** The Keys SO arrest log has no booking number. Rows were keyed on the MNI in the mugshot filename (a person-level Master Name Index id, the Hendry problem) or a synthesized `MONROE-{OffenseNo|CADno}`, and the offense number is not proven to be one-per-booking. `monroe.py` is `SOURCE_CONTRACT_VALIDATED=False` and `scrape()` returns `[]` before any request. The parser cleanup above is kept in `_fetch_and_parse()`. Health `SCRAPER_SOURCE_STATES["Monroe (FL)"]="fail_closed"`, `keysso.net` is added to `source_guard.SOURCE_HOST_LABELS`, the evidence files and the matrix are updated (`build_recon_matrix.py --check` ok), and the reasoning is in `docs/recon/FL_MONROE_FAIL_CLOSED_2026-10-15.md`. Highlands stays `unverified`.

### Tests
- `tests/test_fl_highlands_monroe_plain_https.py` and `tests/test_monroe_scraper.py` (both added to the `ci.yml` list; the latter now patches `plain_http.request` and asserts NO BOND is `""`).

## [Unreleased] — 2026-10-15 (plain_http: a dropped handshake is connection_reset, not tls_cert_invalid)

### Fixed
- **`scrapers/plain_http.py` no longer labels every `SSLError` as `tls_cert_invalid`.** `tls_cert_invalid:` (SourceTLSInvalid) is used only when a certificate was presented and failed verification (`SSLCertVerificationError`, verify failed, hostname mismatch, self-signed, expired, missing issuer). A handshake the far side drops or resets before any certificate is verified (unexpected EOF, connection reset) now raises `EgressBlocked` with `egress_block: <county> connection_reset: ...`, so it is reported as a connection/egress failure (still never retried, never bypassed). Shared with Polk, Volusia, Pasco, Collier, Osceola, St. Lucie, Martin and Indian River; all their tests pass.

### Tests
- `tests/test_plain_http_tls_vs_connection_reset.py` (added to the `ci.yml` list): unexpected EOF and reset give `egress_block`/`connection_reset`; real certificate failures still give `tls_cert_invalid`.

## [Unreleased] — 2026-10-15 (Indian River: honest UA via plain_http; per-record bond guard; card-header guard)

### Fixed
- **Indian River (FL) no longer sends a Chrome User-Agent.** `scrapers/counties/indian_river.py` used plain `requests` (TLS verification was already on) with a Chrome UA. It now uses `scrapers.plain_http` (honest UA, `verify=True` on every call; a block raises `EgressBlocked`, a TLS failure raises `SourceTLSInvalid`). The custody/bond re-check re-raises those instead of swallowing them; the watcher and bond re-check worker already handle them without writing.
- **Per-record bond guard:** booking-scoped fields (Booking Number, Booking/Arrest/Release Date, Agency, Case Number, Bond) are read only from the page's `Booking Info` table. Before, the first matching label anywhere on the page won, so a `Bond` row in the `Bookings` history table could bleed into this booking. A Booking Info table that repeats one of those labels with different values is skipped (scrape and re-check) instead of guessed. Unknown bond stays `""`; a published `$0.00` stays `"0.00"`.
- **Card-header guard:** only top-level cards in the Charges section are charges; a card nested inside a charge card is no longer a separate charge.

### Tests
- `tests/test_fl_indian_river_tls_bond_guard.py` (added to the `ci.yml` list); `tests/test_fl_indian_river_booking_search.py` session fake gains `request()` for plain_http.

## [Unreleased] — 2026-10-15 (ArrestRecord bond default is "" (unknown), never an invented "0")

### Fixed
- **`core/models.py`: `ArrestRecord.Bond_Amount` defaults to `""`.** It used to default to `"0"`, so every scraper that never sets a bond (21 modules, listed in the PR, plus Broward rows whose detail page shows no bond) stored an invented $0 and took the scorer's -50 "$0 bond" penalty. A published amount, including a real `"0"`, is still set by the scraper and kept.
- **`ArrestRecord.from_mongo`** reads the stored `bond_amount_raw` when present (a stored published `"0"` is kept). A legacy doc with only a numeric `0` reads back as unknown (`""`), and a positive numeric is kept.
- **`core/staff_edits.py`** staff re-score no longer falls back to `"0"` when there is no staff amount.
- **`writers/rearrest_checker.py`** notifications carry `bond_amount_raw` and `bond_known`, so an unknown bond is no longer indistinguishable from $0 (numeric `bond_amount` stays `0.0` for existing readers; the $1K Slack gate is unchanged).
- **Bond sanity-cap log** no longer prints a person's name (county only).

### Tests
- `tests/test_models_bond_unknown_default.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-15 (St. Lucie: plain HTTPS, no assumed custody, no invented bond)

### Fixed
- **St. Lucie (FL) no longer disguises itself as Chrome or turns off certificate checks.** `scrapers/counties/st_lucie.py` used curl_cffi `impersonate="chrome131"`, a Chrome User-Agent and `verify=False`. It now uses `scrapers.plain_http` (honest UA, TLS verified; a block raises `EgressBlocked`, a bad certificate raises `SourceTLSInvalid`). A plain verified POST from the box returned 200 with the full list.
- **Status is no longer assumed "In Custody".** A published Release Date gives `"Released"` and is now stored (it was dropped); otherwise Status is `""`.
- **Bond is `""`** (the list publishes none), never `"0"`.
- **No name-keyed rows:** a row without an Inmate Id is skipped instead of being de-duplicated on the name.

### Tests
- `tests/test_fl_st_lucie_plain_https.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-15 (Martin: plain HTTPS; published bond only; State always FL)

### Fixed
- **Martin (FL) no longer disguises itself as Chrome or turns off certificate checks.** `scrapers/counties/martin.py` used curl_cffi `impersonate="chrome131"`, a Chrome User-Agent, `verify=False` and silenced urllib3 warnings. It now uses `scrapers.plain_http` (honest UA, TLS verified). A plain verified GET from the box returned 200 JSON.
- **Bond is published-only:** the old code summed only the bonds that had an amount and wrote `"0"` when none did. The total is now set only when every bond publishes an amount, else `""`; a published `0` stays `"0"`.
- **Status only from the published `IsReleased` flag:** `""` when the flag is absent (was defaulted to `"In Custody"`).
- **State is always `FL`.** It was taken from the defendant's address, so out-of-state addresses (3 of 100 on the live page) produced rows with State `NE` / `AK` / `MH`.
- **No fallback booking key:** a row without `soNumber` is skipped instead of keyed on the API's internal `id`.
- **Booking date** comes from the source `bookingDate` (falls back to the latest arrest date as before).

### Tests
- `tests/test_fl_martin_plain_https.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-15 (premium confirmation fail-closed)

### Fixed
- **One confirmation transaction, including paid in full.** `POST /api/paperwork/confirm-premium` writes the packet, bond case, active bond, payment plan, and `premium_confirmed` audit row in one MongoDB transaction. No replica set or Atlas means 503 `transactions_unavailable` and nothing is saved. A failed audit or plan write rolls the confirmation back.
- **#165 identity gate on confirm.** An unverified indemnitor gets 422 `indemnitor_identity_unverified`. A `TEST-` booking is not exempt on this route. Nothing is written.
- **Plan adapter.** When `dashboard.services.payment_plan_creation.ensure_payment_plan_for_confirmation` is present and callable, confirmation calls it inside the same transaction. `PlanTermsConflict` is 409. `ValueError` is 400. `NotImplementedError` is 503 `plan_unavailable` and the confirmation rolls back. If that module or function is missing or not callable and the financed balance is greater than zero, the route returns 503 `plan_unavailable` and writes nothing: no `payment_plans` row, no confirmation stamps, and no audit row. Paid in full does not need the plan function.
- **Signing invoice follows the bond case.** DocuSeal completion reads a confirmed bond case or active bond when the packet itself has no trio, so a packet created after confirmation is not stamped `premium_unconfirmed`. An unconfirmed case still stamps `premium_unconfirmed`.
- **Existing SwipeSimple link must match the confirmed amount.** A stored link with no `swipesimple_invoice_amount_cents` after a staff confirmation, or cents that differ from the confirmed down payment, is not returned. The error is `invoice_amount_unproven` or `invoice_amount_mismatch`. No SwipeSimple call is made. A link with no confirmation and no stored cents still returns as before.
- **`SAAS_MULTI_TENANT` off still confirms.** Shamrock writes the bond with the flag off. Tenant scope applies only when the flag is on, and another agency's row is not updated.
- **Completion never dispatches.** DocuSeal completion stages the signing invoice with `dispatch=False` even when `SWIPESIMPLE_DISPATCH_LIVE` is on. A result that reports a send is refused. Confirmation does not call SwipeSimple, DocuSeal, email, or SMS.
- **Down payment is not the full premium.** `resolve_locked_premium` stays the confirmed premium. `resolve_invoice_due` is the down payment on the signing invoice. A receipt for the down payment is `receipt_partial_payment` and does not set `premium_paid`.
- **One case per confirmation.** A packet, booking number, and bond case that do not name the same case return 422 `case_identity_conflict`. Nothing is written.

### Tests
- `tests/test_premium_confirmation.py` (already on the `ci.yml` list). Covers identity 422 with zero writes, paid-in-full rollback, plan conflict 409, a missing or non-callable plan function returning 503 with nothing written, plan stub 503, no SwipeSimple / DocuSeal / email / SMS calls, confirmation before a packet exists, the invoice amount fail-closed, a down-payment receipt that does not mark the premium paid, and mixed case identifiers.
- `tests/test_docuseal_completion_handler.py` (already on the `ci.yml` list). Completion with `SWIPESIMPLE_DISPATCH_LIVE` on still passes `dispatch=False` and does not call dispatch or SwipeSimple HTTP.

## [Unreleased] — 2026-10-15 (Osceola: plain HTTPS with TLS verified; no invented $0; blank cells keep the day)

### Fixed
- **Osceola (FL) no longer disguises itself as Chrome or turns off certificate checks.** `scrapers/counties/osceola.py` used curl_cffi `impersonate="chrome131"`, a Chrome User-Agent and `verify=False`. It now uses `scrapers.plain_http` (honest User-Agent, TLS always verified). The daily CSV now redirects to legacy-apps.osceola.org, whose server omits its intermediate certificate, so runs raise `SourceTLSInvalid` (`tls_cert_invalid:`), re-raised past the per-day handler so Health records it (same handling as the Nassau TLS chain hold). Nothing works around it.
- **Osceola bond is `""`, never the model's `"0"` default.** The CSV publishes no bond, and rows previously took `ArrestRecord.Bond_Amount = "0"`.
- **Blank CSV cells no longer drop a whole day.** pandas read blank cells (e.g. no middle name) as NaN, `.strip()` raised, and the per-day handler discarded every row for that date. `keep_default_na=False` keeps them as `""`.

### Tests
- `tests/test_fl_osceola_plain_https.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-15 (Marion SC host/proxy cleanup; Sarasota evidence matches Health)

### Fixed
- **Marion (SC) no longer has a source host or proxy path.** `scrapers/counties_sc/marion.py` fetched `jail.marionso.com` (the Marion County FL jail host, not South Carolina's) with an optional SOCKS/residential proxy, `verify=False`, a browser User-Agent, name-hash booking keys and `"0"` bonds. All of that is removed. The module stays `SOURCE_CONTRACT_VALIDATED=False` + Health `fail_closed`, makes no request and guesses no replacement source.
- **Sarasota (FL) evidence row is `fail_closed`**, matching `SCRAPER_SOURCE_STATES` (was `recon_only`). The matrix rebuild is byte-identical (it already showed `fail_closed`) and `--check` passes.

### Tests
- `tests/test_marion_sc_sarasota_cleanup.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-14 (FL rule-conflict fail_closed: Hillsborough, Marion)

### Changed
- **Hillsborough (FL) and Marion (FL) fail closed** (`SOURCE_CONTRACT_VALIDATED = False` + Health `fail_closed`), found in the 2026-10-14 health snapshot. Hillsborough's only path was an account login plus SolveCaptcha reCAPTCHA v2 plus a proxy fallback (CAPTCHA solving is owner-approved only for Broward and Lake). Marion reached its AWS WAF listing only through a residential proxy with TLS impersonation. Each `scrape()` now returns `[]` before any request, and `config.source_guard` maps both source hosts so refetch / recheck / manual paths stay closed too. Evidence, live-emitter rows and the matrix are updated; `docs/recon/FL_RULE_CONFLICT_FAIL_CLOSED_2026-10-14.md` has the reopen path. No stored data touched.

### Tests
- `tests/test_fl_rule_conflict_fail_closed.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-14 (Polk / Volusia / Pasco: unpublished bond is "", never a counted 0)

### Fixed
- **Polk, Volusia and Pasco (FL) no longer store an unpublished bond as `"0"`.** Each started its total at `0.0`, read a missing bond as `"0"` / `"0.00"`, and counted NO BOND / HOLD / blank / unparseable text as 0. New `scrapers/published_bond.py` (`charge_bond_amount`, `total_published_bond`) follows the SmartWEB convention. A charge counts only when the source shows a dollar amount, and a real published `0` / `$0.00` is kept as `"0"`. The booking total is the sum only when every charge has a published amount; any unknown charge, no charges, or no charge fetch (Pasco bookings older than the 5-day detail window; Polk with no profile token) gives `""`. Stacked on the Polk/Volusia/Pasco plain-HTTPS PR. Stored rows already written with an invented `"0"` are not touched; a correction needs Leads Ops and the owner's OK.

### Tests
- `tests/test_fl_pvp_bond_unknown.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-14 (Collier: plain verified HTTPS, custody unknown)

### Changed
- **Collier (FL) uses plain `requests` with an honest User-Agent and TLS verified** (`scrapers/plain_http.py`, same helper as the Polk/Volusia/Pasco PR). The curl_cffi `impersonate="chrome120"` calls and the Chrome User-Agent are gone. A bad certificate (`tls_cert_invalid:`) or a 401/403/429 (`egress_block:`) is raised at once and never retried; 429 is no longer retried. The UpdatePanel `pageRedirect` -> `errorpage.aspx` answer now raises `EgressBlocked` instead of parsing as an empty roster.
- **Collier no longer hard-codes `Status="In Custody"`.** The arrest report publishes no custody field, so `Status` is `""` (unknown).
- **A blocked Collier refetch stops the First Appearance watcher for that booking.** `_fetch_single_booking` re-raises `AntiBotBlocked`, and the watcher returns no record instead of falling through to its generic browser-UA refetch, so a block is never worked around.
- **`MongoWriter` never `$set`s a blank `status`.** A blank status means not published, so a stored status (e.g. "Released" from a recheck) is kept. A published status still updates.
- **Collier stays `unverified`** (CoS 2026-10-14). Two plain reads from the agent box (8:22 / 8:23 AM ET) got the page, but the grid postback redirected to `errorpage.aspx`. Until a plain read works (next: Leads Ops relay), each run fails visibly with `egress_block` rather than being switched off. See `docs/recon/FL_COLLIER_PLAIN_HTTPS_2026-10-14.md`. No stored data touched.

### Tests
- `tests/test_fl_collier_plain_custody.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-14 (staff TEST identity opt-in)

### Added
- **`enforce_identity` on Write Bond finalize and the DocuSeal push.** Field name: `enforce_identity`. Endpoints: `POST /api/paperwork/packet/finalize` and `POST /api/paperwork/{packet_id}/docuseal`. A staff-authenticated request, with staff test mode on, for a `TEST-` booking and a `PKT-TEST-` packet, still skips the #165 indemnitor identity gate when the field is false or absent. `enforce_identity: true` turns that skip off. The normal gate then runs, and an unverified indemnitor gets 422 `indemnitor_identity_unverified` before a packet is built, a POA is reserved, or DocuSeal is called. The flag cannot loosen the gate. A real booking, a request that is not staff-authorized, and a request while staff test mode is off ignore it and stay gated. Gate order is unchanged (identity, then binding, then POA and charge capacity). `self_indemnitor` is unchanged.
- **A staff DocuSeal push of an existing `TEST-` / `PKT-TEST-` packet follows that same skip.** It did not before. The skip applies only while staff test mode is on and the caller is staff-authorized. `enforce_identity: true` turns it off. Any other push is still gated.

### Tests
- `tests/test_enforce_identity_flag.py` (added to the `ci.yml` list, which names files explicitly). Mocked Mongo and a stubbed DocuSeal. A staff TEST case with `enforce_identity` and no scan or attestation returns 422, with zero `create_submission` calls and zero POA reservations, on both the DocuSeal push and finalize. The same case without the flag still takes the exempt path. A passed scan with the flag proceeds. A real booking with the flag false or absent is still 422. A non-staff request and a test-mode-off request ignore the flag.

## [Unreleased] — 2026-10-14 (Polk / Volusia / Pasco: plain verified HTTPS)

### Changed
- **Polk, Volusia and Pasco (FL) use plain `requests` with an honest User-Agent and certificate checks on.** The curl_cffi Chrome impersonation, the browser User-Agent and `verify=False` are gone. New `scrapers/plain_http.py` (`make_session`, `request`) always verifies TLS. A bad certificate raises `SourceTLSInvalid` (`tls_cert_invalid: <county> ...`) and a 401 / 403 / 429 or challenge page raises `EgressBlocked` (`egress_block: <county> ...`). Both are `AntiBotBlocked`, so they are never retried and never worked around, and the per-row `except Exception` handlers now re-raise them instead of swallowing them. A plain verified read from the agent box on 2026-10-14 got HTTP 200 from all three (Polk SearchJail JSON, Volusia disclaimer page, Pasco GetInCustody JSON), so no county is moved to fail_closed here. If a block or bad certificate shows up in prod, the run fails with that error class and the county goes to fail_closed in a follow-up PR. States are unchanged (all three `unverified`).

### Tests
- `tests/test_fl_plain_https_polk_volusia_pasco.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-14 (powers pack saved to generated reports)

### Added
- **`GET /api/reports/powers-pack/{pack}` archives a successful pack on `generated_reports`.** After the pack builds, one row is inserted with `surety_id`, pack, date range, filename, section counts, `history_complete` taken from the built pack, the session actor, `created_at`, and the XLSX blob (`xlsx_b64`, same 12MB cap as the bond report). `GET /api/reports/generated` lists it, and the existing generated-report download returns that blob. The streamed XLSX or JSON body and headers are unchanged, including `Cache-Control: no-store`. A failed build (unknown or inactive surety, a bad pack, or a build error) writes no row. The actor is the session email, or the session agent name when the email is blank. It is not read from the query string or from headers.

### Tests
- `tests/test_powers_pack_archive.py` (added to `ci.yml`): one successful build inserts one row and the list returns it; the stored blob matches the stream; a second download is byte-identical; a failed build inserts nothing; the actor comes from the session. Mocked Mongo and `TEST-` rows only.

## [Unreleased] — 2026-10-14 (powers pack transfer history banner)

### Changed
- **The powers-pack partial-history banner follows the rows in range.** Each transfer row has `evidence_complete`. It is true when that row is backed by an `audit_events` action `poa_reassigned`, or by a `poa_inventory.release_history` or `released_at` stamp. The banner is on the pack contract, the transfer section, and the XLSX cover only when at least one row in range is legacy: a string `reassigned_from`, or a release with neither stamp. `history_complete` is true when no row in range is legacy. `X-History-Complete` and `X-Transfer-Partial` on `GET /api/reports/powers-pack/{pack}` follow that flag.

### Tests
- `tests/test_powers_pack_history_banner.py` (added to the `ci.yml` list). Mocked Mongo only, `TEST-` powers. A range of post-#172 reassigns and releases has no banner and `history_complete` true. One legacy string row brings the banner back and sets `history_complete` false. Per-row `evidence_complete` matches the backing evidence. An audit-only release with no stamp is legacy.

## [Unreleased] — 2026-10-09 (Miami-Dade key never printed in outbound alerts, rendered pages or the browser; stacked on #168)

### Changed
- **Browser guard covers Manatee Clerk keys (2026-10-14).** `sl-booking-guard.js` now hides, masks and routes `mc_case_vN:<sha256>` keys exactly like `md_dedupe_vN:` keys: text-node and attribute redaction, `slBookingLabel` / `slRedactKeys`, key-only free-standing inputs (shown blank, read as the key, dropped on reset), and masked form-bound fields that still post the real key. A non-key string such as `mc_case_v1:abc` is left alone. Test: `test_booking_guard_hides_manatee_clerk_keys_too` (`tests/js/booking_guard_sim.js` case 10).
- **Booking guard: no stale routing key after a reset (Codex P1 follow-up, 2026-10-14).** 5309ac9 dropped the cached `data-internal-key` when the app assigned a new value (the Bulk Assign `value = ''` reset). Two reset paths that skip the setter could still read or post the previous defendant's key: the user clearing the field by typing (the `input` listener only dropped the key on a non-empty edit), and `form.reset()`. Any user edit now drops the cached key unless the field holds a key itself, and a capture-phase `reset` listener clears every cached key in the reset form. Test: `test_booking_guard_user_clear_and_form_reset_drop_cached_routing_key` (`tests/js/booking_guard_sim.js` cases 8 and 9).
- **Outbound alerts and messages never print a Miami-Dade internal key.** They use `redact_internal_keys` from #168.
  - **Slack and Telegram:** every `json=` payload is redacted. That covers the notifier and `/api/notifications`, the automation digest, DocuSeal completion, the court email scheduler, SwipeSimple receipts, intake fan-out, paperwork chase, the error tracker, the docket monitor, webhooks, the re-arrest detector, data retention, intake, Shannon ID, BB health, the ALPR matcher, the POA inventory alert, iMessage automation and the Telegram service.
  - **Senders:** Twilio `send_sms`, BlueBubbles `send_imessage` / `send_message_universal` / attachments / private API, and Gmail `send_email` redact where the message is sent.
  - **Notifications:** dashboard notification title and message, and the geofence alert title.
  - **Google Sheets:** the Apps Script intake ledger (`appendIntakeLedger`) payload and the `SheetsWriter` row inserts.
- **`BookingKeyRedactMiddleware`** (`dashboard/booking_key_middleware.py`), with a narrow scope for safety and speed:
  - It rewrites only single-message `text/html`, `text/csv` and `text/plain` bodies, and recomputes `Content-Length` only when a body changed.
  - JSON, XML, binary and streaming responses (StreamingResponse, FileResponse, SSE) are untouched.
  - Bodies over 2 MB pass through unchanged and are logged (size only).
  - Only the `Content-Disposition` header (the download filename) is rewritten; `Location` and other headers are left alone, so redirects keep working.
  - A body without the `md_dedupe_v` marker is forwarded as the same bytes object.
- **`sl-booking-guard.js`** loads first on every dashboard page except the recovery portal: index, mobile, tablet, portal, start_bond_packet and the four platform pages.
  - It blanks a key in page text, attributes, desktop Notifications, alert/confirm/prompt and clipboard copies.
  - **Form-bound controls** (a form owner or a `name` attribute) never have `.value` changed. Only their presentation is masked (`[data-sl-masked]`, transparent text; native copy/cut redacted; focusing selects the hidden key so typing replaces it), so a native submit or `FormData` posts the real key. Belt-and-braces: capture-phase `submit` and `formdata` listeners put back a key an app kept in `data-internal-key` when the named field would post blank.
  - Free-standing text controls (no form, no name) show a key blank, including on programmatic `.value =`. Reading `.value` while blank returns the routing id, and typing clears it. Checkbox, radio, hidden and button values are never touched (Bulk Exonerate keeps working). Codex #171 P1/P2; a node simulation is in `tests/js/booking_guard_sim.js`. Any non-key assignment, including a reset to `''`, drops a cached key, so a cleared field (e.g. the Bulk Assign reset) never reads or posts a previous record's key (Codex #171).
  - The mobile and tablet bond lists and the start-bond-packet header use the label directly.
- **Server guard:** `protect_internal_booking_key` (in `core/booking_identity.py`) drops a blank/whitespace/None `booking_number` / `Booking_Number` from any update to a record whose stored booking number is an internal key. It's applied to update-lead-details, the admin-hygiene arrest patch and the paperwork packet bind. update-lead-details already rejects a blank `booking_number` with 400, so a form can never blank a stored Miami-Dade key.
- **`recovery_portal.html`:** its recovery scope serves no scripts, so it carries an inline `bkl()` label. Selecting a Miami-Dade case keeps the key hidden for the share request.
- **Tests:** `tests/test_booking_key_outbound_and_middleware.py`, added to the CI list.
  - Slack, Telegram and Twilio payloads; the middleware's rewrite scope, size cap, JSON/stream/Location pass-through and byte-identical output for non-Miami-Dade bodies and headers.
  - Byte-identical pass-through of every redact helper on non-Miami-Dade values.
  - Native form submit on a Miami-Dade record posts the real key (node simulation); a blank booking from a form never overwrites a stored key (server tests); checkbox, radio and hidden behaviour from P1.
  - Guards on Slack/Telegram `json=`, message entry points, Sheets/notification text, middleware registration, guard-first page loading and recovery portal labels.

## [Unreleased] — 2026-10-14 (Duval: never click the ATIMS robot gate)

### Fixed
- **Duval (FL) no longer clicks the ATIMS "I'm not a robot" button.** Clicking a CAPTCHA gate is CAPTCHA solving, which is owner-approved only for Broward and Lake. When the gate shows, the run now stops with `AntiBotBlocked("captcha_gate: ...")`, so Health records an anti-bot block instead of an empty run. Found in the 2026-10-14 health snapshot. Runs without the gate are unchanged. Duval stays `unverified`.

### Tests
- `tests/test_fl_duval_no_robot_click.py` (added to the `ci.yml` list).

## [Unreleased] — 2026-10-10 (Manatee Clerk court-filing scraper; owner exception)

### Added
- **Manatee Clerk (FL)**: a new, separate scraper (`scrapers/counties/manatee_clerk.py`) for court filings on records.manateeclerk.com (FELONY 10, MISDEMEANOR 35/37; list GET by filing date, detail anti-forgery POST). Owner exception (Brendan, 2026-10-10). Staff see the source as "Manatee Clerk (court filing)". The Manatee (FL) jail scraper is untouched and stays `fail_closed`.
  - Plain HTTPS, honest UA, 2.5 s pacing, 80 detail POSTs per run, one session per case type, every 120 min. `config/source_guard.py` is checked first; `manateeclerk.com` maps to `Manatee Clerk (FL)`.
  - A challenge / CAPTCHA / 401 / 403 / 429 stops the run with `EgressBlocked` (classified non-retryable, so never retried). Transient 5xx / timeouts keep the base retry. Structural drift raises `ParseDriftError`.
  - Multi-defendant cases fail closed: case-wide charges, bond and OBTS can't be attributed to one person, so a case with more than one Defendant (on the list or the detail) is skipped and counted. DOB and sex come only from the detail Defendant whose name matches the list row; no match leaves them blank.
  - The list walk fails loudly (`ParseDriftError`) when the published count is over the page cap, when a page repeats rows already listed, or when the walk ends short of the count.
  - No booking number: `Booking_Number` stays blank and never holds the case number. Internal key `mc_case_v1:` + sha256(normalised case number) only: upper-case, every character other than A-Z / 0-9 dropped, so case and space/dash/dot variants share one key. OBTS is not in the key; `obts_number` is a plain field that a later scrape fills when the Clerk adds one (same record, no duplicate) and a later blank never clears. `case_number`, `obts_number`, `filing_date`, `case_status` and `source_label` are their own fields.
  - Charges verbatim; per-charge offense date, statute, degree, citation and Arrest Summons Served in `charge_details`; `Arrest_Date` from Arrest Summons Served; next court event; agency code.
  - Bond only from the Bonds table's bond rows; the `N Bond(s)` totals row is ignored, so no bond rows gives `""` (never `"0"`), and a published `$0.00` bond row counts.
- Manatee Clerk detail cap (Codex P2, revised 2026-10-12 per CoS): the fail-the-run cap is replaced by a durable detail queue. Each run lists every eligible case, sorts them oldest first by filing date, and fetches at most `MAX_DETAILS_PER_RUN` (80) details. Those cases are written whole; the rest stay queued. The queue lives in Mongo `scraper_status.cursors.detail_queue` (the same doc and identity as the resilience state; new `MongoWriter.get_scraper_cursor` / `set_scraper_cursor`). It holds internal case keys, filing dates and counts only. `BaseScraper.run` calls the new `after_records_written` hook, and the cursor advances there only after the system-of-record writer wrote without raising. A crash, a block (challenge / 401 / 403 / 429 still stops at once), or a failed write leaves the queue intact. A half-parsed case (no charges or no usable defendant) is never written and stays queued. Each run logs the backlog count. If the backlog grows on 3 consecutive runs, it alerts once through `notify_scraper_error` (#scraper-errors, counts only). The list window widens back to the oldest queued case, up to `MAX_LOOKBACK_DAYS` (7), and `MAX_LIST_PAGES` rises from 4 to 8. Tests: `test_200_cases_drain_over_3_runs_oldest_first_no_dupes_no_skips`, `test_partial_parse_case_is_not_written_and_stays_queued`, `test_crash_mid_batch_resumes_without_skips`, `test_backlog_growth_alert_fires_on_third_growing_run_not_before`, `test_blocked_run_does_not_advance_the_cursor`, `test_cursor_lives_in_scraper_status_and_holds_no_case_numbers`.
- Manatee Clerk bond attribution (Codex P1, 2026-10-14): the Bonds table is case-level, so it now becomes a record's `Bond_Amount` / `Bond_Type` only when the detail lists exactly one Defendant and that Defendant matches the list row. With no parsed Defendant or a name mismatch, the bond stays `""` (unknown, never a guess), `extra_data.bond_attribution` reads `ambiguous_left_blank`, and the run logs `bond_unattributed` as a count. Multi-defendant cases are still skipped before any detail fetch (list) or after it (detail Parties). Tests: `test_bond_kept_only_for_the_sole_matching_defendant`, `test_bond_left_blank_when_the_defendant_cannot_be_tied`, `test_co_defendant_case_never_yields_a_bonded_record`.
- Manatee Clerk queue, no silent drops (CoS, 2026-10-12): the cursor now keeps each queued case's internal key and filing date (`pending`). When a queued case ages out of the list window, the run logs the count and sends one alert to #scraper-errors through `notify_scraper_error` (class `queue_aged_out`, count only: no keys, case numbers or names), on the run whose write succeeds. Queued cases still inside the window that the Clerk no longer lists are logged as a count. `MAX_LOOKBACK_DAYS` goes from 7 to 14: at the observed ~11 rows per case type per 2-day window, 14 days is about 77 rows per type, well under the 400-row (8 x 50) cap, and the walk still fails loudly above it. No live read was needed. Tests: `test_aged_out_queued_cases_alert_with_count_only`, `test_list_window_boundary_is_14_days`.
- Manatee (FL) jail relay smokes withdrawn: the `relay_read` / `relay_write` requests are removed from `docs/recon/smoke_evidence.json` and the matrix, because the county is `fail_closed` (2026-10-09). The home-county runbook and the Manatee ops note are marked accordingly; `tests/test_home_county_smoke_evidence.py` now asserts no Manatee (FL) smoke row. Charlotte's requests are unchanged.
- `MongoWriter` internal key on the record (Codex P1): with no source booking number, the written `ArrestRecord.Booking_Number` now carries the stored internal key (Miami-Dade or Manatee Clerk) so RearrestChecker, `lead_subscriptions._record_pointer` and SheetsWriter dedupe get a unique identity. Scraper output stays blank, and a re-write recomputes the key. Display paths blank it: `to_sheet_row`, the Slack `Booking #` fields and the dashboard `new_arrest` / `hot_lead` events go through `public_booking_number`. SheetsWriter skips internal-key records (Mongo only), since a blank sheet column can't dedupe across runs. Tests: `test_writer_keeps_internal_key_on_record_for_downstream_but_displays_blank`, `test_slack_and_dashboard_events_blank_the_internal_key`, plus the updated Miami-Dade `test_key_never_reaches_booking_number_fields`.
- `core/booking_identity.py`: `MC_KEY_PREFIX` / `MC_INTERNAL_KEY_RE`, scope `("FL", "Manatee Clerk")`, and `INTERNAL_NATURAL_KEY_FIELDS` (each scope reads its own extra field). Every internal-key regex (Python and `sl-core.js`) now also matches `mc_case_v\d+:`, so the key prints blank everywhere the Miami-Dade key does. `MongoWriter` stores `mc_case_key` (not `md_dedupe`) for this scope and promotes `obts_number` / `filing_date` / `case_status` / `source_label`. Every other county's blank-booking guard is unchanged.
- Health `unverified` (no `SCRAPER_SOURCE_STATES` entry, with a comment); `REGISTERED_COUNTIES`, FL/081 evidence note, a requested write smoke in `smoke_evidence.json`, the regenerated matrix, `COUNTY_REGISTRY.md`, the FL 67-status doc, `STATUS.md` and `docs/recon/FL_MANATEE_CLERK_SCRAPER_2026-10-10.md` (with the 2026-10-10 live read: status, labels and counts only).
- Tests: `tests/test_manatee_clerk_scraper.py` (synthetic fixtures).

## [Unreleased] — 2026-10-14 (plan /pay tenant guard and audit id)

### Fixed
- **`POST /api/payments/plans/{plan_id}/pay` in-flight guard is per tenant.** With `SAAS_MULTI_TENANT` on, the process-local hold was only the transaction id. Two agencies could each insert a claim (the unique index is `tenant_id` + `transaction_id`), and the second then lost the hold and returned 409 `payment_in_progress` with its claim left `claimed`. A later retry will not resume a `claimed` row. The hold key is now `(tenant_id, transaction_id)`. Flag off still uses one hold per transaction id.
- **The plan-payment `audit_events` `_id` includes the tenant when multi-tenant is on.** It is `plan-pay:{tenant_id}:{plan_id}:{transaction_id}`. Two agencies with the same plan id and transaction id each get an audit row, and the second transaction is not aborted by a duplicate `_id`. Flag off stays `plan-pay:{plan_id}:{transaction_id}`. No index is added on `payments`.

### Tests
- `tests/test_payment_plan_link_core.py`: with `SAAS_MULTI_TENANT` on, two tenants posting the same transaction id both commit, each with its own claim and audit. A same-tenant replay stays idempotent. The single-tenant audit `_id` is unchanged. No SwipeSimple, Gmail, or Slack calls.

## [Unreleased] — 2026-10-13 (plan /pay links a committed payment)

### Fixed
- **`POST /api/payments/plans/{plan_id}/pay` links one committed `payments` row, or inserts one, through a single serialized path.** A `transaction_id` that already has a logged row is applied only when that row is committed (no `log_claim_token`, `claim_token`, or `payment_claim_token`), settled (`approved`, `paid`, `completed`, `complete`, `success`, `succeeded`, `captured`, `settled`, and a settled `event_type` when one is stored), the same exact cents as the request, and the same non-blank `booking_number` as the plan. Anything else returns 409 and does not change the balance. The link sets `plan_id`, `type: installment`, and `status: completed` (the original status is kept on `logged_status`, and a `timestamp` is added when the row has none) so `GET /payments/summary` counts it once. The update is pinned to the status, amount, booking number, and absent `plan_id` read beforehand. No index is created on `payments`.
- **The claim is taken first** in `payment_plan_payment_claims` (unique `tenant_id` + `transaction_id`), and only after the server is confirmed to be a replica set or Atlas. A failed transaction probe, or a standalone server, returns 503 `transactions_unavailable` and writes nothing (no claim, no payment row, no balance change). Inside the transaction, booking, settled status, exact cents, and claim state are read before any write. A plan with a blank booking number and no logged row returns 409 and leaves no payment row and no claim. The row write, the plan balance `$inc` (including the paid-in-full clamp), and the `audit_events` insert then run in that same `ClientSession.with_transaction` (the driver retries transient transaction errors). The audit event records `old_state` and `new_state` (balance and status before the increment and after the paid-in-full clamp). There is no non-transactional fallback and no step resume. The claim is marked `applied` only after those writes finish. When no logged row exists, the payment row is inserted inside that same transaction. Rows written here do not carry claim or log tokens.
- **Not in this change:** refund and reversal lifecycle, county or state backfill, email-only bond matching, and poller or webhook claim changes.

### Tests
- `tests/test_payment_plan_link_core.py` (added to `ci.yml`): link happy path, each 409 refusal, a blank booking with no logged row writes nothing, transactions unavailable returns 503 with no writes, transaction abort leaves the balance and the row untouched, idempotent replay, and paid-in-full. The in-memory double plus a transaction shim stands in for Mongo. No SwipeSimple, Gmail, or Slack calls.

## [Unreleased] — 2026-10-12 (plan payments: exact cents)

### Fixed
- **`POST /api/payments/plans/{plan_id}/pay` amounts are exact cents.** This is the follow-up to Codex P2 on #179, whose fix missed the #179 merge. Before this, the route accepted fractional cents such as `100.001` and changed the balance by that amount. A retry with `100.004` then rounded to the same cents and came back as an idempotent success for a different amount. Now the amount is parsed as a decimal and must be positive, finite and have at most two decimal places; otherwise it returns 400 `invalid_amount`. Cents are worked out with exact integer arithmetic on the decimal's digits and exponent, never Decimal multiplication, because the default 28-digit context would round away fractional cents (Codex P2: `"1.00000000000000000000000000001"` was accepted as $1.00). Amounts over 64 characters or over $1 trillion are refused. The request body is parsed with JSON numbers read as `Decimal` from the raw text, so an unquoted number such as `1.00000000000000000000000000001` is checked exactly instead of first becoming the float `1.0` (Codex P2). Idempotent replays compare exact integer cents with no rounding.

### Tests
- `tests/test_payment_plan_pay_dedupe.py`: refuses `100.001`, `100.004`, `1e-3`, `NaN`, `Infinity`, booleans and blanks; accepts a retry with the exact same cents (`"100.10"` vs `100.1`) and refuses `"100.11"`; refuses an older payment row with fractional cents.

## [Unreleased] — 2026-10-12 (payment webhook fails closed; plan payments deduped)

### Fixed
- **`POST /api/webhooks/payment` with no `SWIPESIMPLE_WEBHOOK_SECRET`.** It now returns 503 (`Webhook secret not configured`) before the body is read, in every environment except `ENV` exactly `development`. Precedence is the same as the no-PIN gate (#176): `ENV`, then `ENVIRONMENT` when `ENV` is unset or blank, and `REQUIRE_DASHBOARD_PIN` closes development too. The value match is exact and case-sensitive, so `staging`, `test`, `dev`, `Development`, blank and unset all fail closed. Before this, only `production`/`prod` failed closed and every other value processed unsigned requests. When the secret is set, the HMAC check is unchanged.
- **`POST /api/payments/plans/{plan_id}/pay` applies each transaction once.** `transaction_id` is now required (400 `transaction_id_required`; for cash or check, send the receipt number). A transaction id is one real payment, so it is applied once per tenant across all plans. A claim row in the new `payment_plan_payment_claims` collection is inserted before anything is written. Its unique index on `(tenant_id, transaction_id)` (`uniq_tenant_txn`; tenant indexes aren't applied yet, so today this means one claim per transaction id) is created lazily and idempotently on first use; there is no migration. If the index can't be ensured, the request returns 503 and records nothing. A repeat or concurrent duplicate with the same plan and amount returns `idempotent: true` with no second `payments` row and no balance change. Reusing the id on another plan returns 409 `transaction_id_used_on_other_plan`. Reusing it with a different amount returns 409 `transaction_id_amount_mismatch`. A receipt-poller `payments` row with no `plan_id` does not block applying that card payment to a plan. A `payments` row recorded before this change with the same plan and transaction id also counts as applied, but only when no claim exists for it; when a claim exists, the claim's status decides. Only a finished (`applied`) claim counts as already paid. If an attempt fails after its claim, a retry returns 409 `payment_needs_review`. A claim still marked `claimed` (another request is mid-write, or a worker died after claiming) returns 409 `payment_in_progress`, never success. The balance, total paid and payment count now use `$inc`, so two different payments at once can't overwrite each other. An amount of zero, a negative amount or a non-number is refused.

### Tests
- `tests/test_payment_webhook.py` (now in the `ci.yml` list): unset-secret cases for each `ENV`/`ENVIRONMENT` value, precedence, rejection before the body is read, `REQUIRE_DASHBOARD_PIN`, and the HMAC check in every environment. `tests/test_prod_auth_allowlist.py` now uses `ENV=development` for its no-secret payload test.
- `tests/test_payment_plan_pay_dedupe.py` (added to `ci.yml`): repeat and concurrent same-transaction requests, concurrent different transactions, missing transaction id, bad amounts, legacy rows, index unavailable, failed write, and overpayment.
- `tests/test_tenant_scope.py`: the known-collection count is now 121 (`payment_plan_payment_claims` is tenant-owned).

## [Unreleased] — 2026-10-09 (Miami-Dade reopen on an internal natural key; owner exception)

### Changed
- **No row data in any log or alert path (Codex P1 re-check, 2026-10-14).** Miami-Dade now logs the ObjectId only when it is an integer (otherwise `?`), because a malformed row can carry a name or DOB in that slot. ArcGIS failures raise with the exception type and HTTP status only, never the response text or `str(exc)`, and with the cause suppressed. An ArcGIS `error` field reports only an integer code. `BaseScraper.run` logs writer, hybrid-score, rearrest, SSE and Slack failures by exception type only, because pymongo's `BulkWriteError` / `DuplicateKeyError` text embeds the failing documents (names, DOBs, booking and internal keys). `MongoWriter` lead fan-out failures log the type instead of a traceback. Tests: `test_malformed_row_run_leaks_no_dob_booking_or_internal_key_in_logs_or_alerts` (a full `run()` with a malformed row and a writer whose error embeds the documents; captured logs and the real Slack payloads carry no DOB, key or `md_dedupe_v`), and `test_arcgis_failure_messages_never_echo_the_response`.
- **Miami-Dade (FL) reopened as `unverified`.** It had been `fail_closed` since #166. Owner exception (Brendan, 2026-10-09 9:32 AM ET): the ArcGIS jail layer has no booking, jail or case number, and the owner approved an internal natural key. The county runs on the same 60-minute schedule. `SOURCE_CONTRACT_VALIDATED=True`. The exception is recorded in Health (no `SCRAPER_SOURCE_STATES` entry, with a comment like Pinellas), evidence FL/086 (`recon_only`), the regenerated matrix, `COUNTY_REGISTRY.md`, `STATUS.md` and the FL 67-status doc (now 39 unverified / 18 fail_closed). It is not `verified_public` until a Leads Ops write smoke after the cleanup.
- **Key:** `md_dedupe_v2:` + sha256 of the normalised defendant, DOB and BookDate.
  - Charges are not in the key, so an amended charge updates the same record.
  - Without a DOB, the key falls back to defendant + BookDate + full verbatim charges, and the record is flagged `md_key_fallback`. Logs carry counts only, never names.
  - Two rows with the same key in one snapshot (same person and DOB, same BookDate, e.g. a same-day re-booking) are merged into one record with the union of their charges, never written as two rows.
  - `DOB` is now fetched (stored as `dob`, YYYY-MM-DD); address and ZIP are still excluded.
- **`Booking_Number` stays blank.** The scraper never sets it to the key.
- **`MongoWriter` narrow path** (`core/booking_identity.py`):
  - A record with a blank `Booking_Number` is written only when (state, county) is in `INTERNAL_NATURAL_KEY_SCOPES` (only `("FL", "Miami-Dade")`) and `extra.md_dedupe` exactly matches `^md_dedupe_v2:[0-9a-f]{64}$`.
  - The arrests collection is uniquely indexed on (state, county, booking_number) and the dashboard addresses records by `booking_number`, so the stored doc's `booking_number` carries the key as its record id. The doc also gets `booking_key_internal: true`, `md_dedupe` and `md_key_fallback`.
  - Staff edits are preserved (`protect_scraped_update`), the charges/bond pair guard is unchanged, and unknown bond stays `""`.
  - Every other county or state, and any malformed key, is skipped exactly as before.
  - `BaseScraper.ALLOWS_INTERNAL_NATURAL_KEY` (default False; True only on `MiamiDadeCountyScraper`) applies the same check to the pre-write filter.
  - The writer's skip log no longer prints a name.
  - The scraper's parse-failure warning logs only the ObjectId and the error type. The row now carries a DOB, and an exception message may echo a field value.
- **The key is never printed or hydrated as a booking number:**
  - `build_adaptive_field_map` blanks it.
  - DocuSeal `create_submission` scrubs submitter values and fields.
  - The PDF fills (`_apply_field_values`, OSI/Palmetto builders, packet filename) blank it.
  - `serialize_doc` adds `booking_key_internal` and `booking_number_display` (blank for the key) while `booking_number` stays the record id.
  - The dashboard's `slBookingLabel` shows it blank in the lead table, defendant cards, lead detail, arrest search, Record Bond and the paperwork seed (Record Bond keeps it as a hidden link). Script `?v=` cache-bust versions are bumped.
- **The key is never printed in dashboard displays, documents or exports (CoS rule, 2026-10-09).** The shared rule (`core/booking_identity.py`: `public_booking_number` / `booking_number_display`, `redact_internal_keys`; JS twins `slBookingLabel` / `slRedactKeys` in `sl-core.js`) is used directly at each site:
  - **Dashboard lists:** tasks, relationships, indemnitors (card 🔖 and toast), active bonds (rows, header, risk title, CSV row, check-in evidence filename) and active-bonds-ext views use `slBookingLabel`.
  - **JS downloads:** every text `Blob` (reports, active bonds, prospective, inventory, paperwork exports) passes `slRedactKeys` from `sl-core.js`.
  - **CSV exports:** every `csv.writer` / `csv.DictWriter` in dashboard/core/writers/services is now `redacting_csv_writer` / `redacting_dict_writer` (leads/stats streamers, accounting, surety bordereau, OSINT).
  - **XLSX:** the official bond report and powers pack call `redact_workbook` before saving.
  - **PDF/ZIP:** the check-in evidence pack prints and names the file with the public booking number only.
  - Outbound alerts and messages (Slack, Telegram, SMS, iMessage, email, Sheets, notifications), the response-rewriting middleware and the global JS guard moved to the stacked follow-up PR (#170).
  - Tests: `tests/test_booking_key_never_printed.py` (helpers, CSV/XLSX, evidence filename) plus grep-style guards that fail on any raw `csv.writer`, unredacted `wb.save`, list view without the label, or JS text download without `slRedactKeys`. Added to the CI list.

### Added
- `scripts/miami_dade_dedupe_report.py` now groups stored rows by the runtime key function: the stored internal key, else DOB + BookDate, else the fallback on the saved source charges. Cleanup and runtime therefore agree.
  - Legacy GlobalID rows carry no DOB, so in-window rows without a DOB are counted (`rows_in_runtime_window_without_dob`). The cleanup must set those survivors' key from the source DOB, or the next run stores them again.
  - `--with-source-dob` reads the public layer for the runtime window (read-only) and counts how many resolve to exactly one runtime key.
  - It stays read-only and counts-only: no names, DOBs, keys or hashes are printed.

### Tests
- New `tests/test_fl_miami_dade_natural_key.py` (added to the `ci.yml` list):
  - two snapshots with regenerated ObjectId/GlobalID add 0 rows
  - a charge change updates in place
  - staff bond and charge edits survive
  - the DOB-missing fallback is flagged and logged as counts only
  - two people on the same BookDate don't collide
  - a same-person same-day pair is merged
  - the key never reaches booking fields (API doc, field map, OSI/Palmetto PDF values, DocuSeal submission)
  - the blank-booking guard is unchanged for other counties/states and malformed keys, and in the BaseScraper filter
  - unknown bond stays `""` and a stored positive bond is kept
  - the report groups by the runtime key and keeps the stored `md_key_fallback` flag for runtime-written rows
  - parse-failure logs carry no person data
- Updated `tests/test_fl_miami_dade_no_row_id_key.py` (#166's hash-display test kept and extended to the stored doc), `tests/test_miami_dade_scraper.py`, `tests/test_fl_miami_dade_arcgis_contract.py` and the FL matrix summary in `tests/test_home_county_smoke_evidence.py`, and the Miami-Dade field-list check in `tests/test_fl_bond_charges_hydrate.py` (DOB now fetched; Address/Zip still excluded).

## [Unreleased] — 2026-10-10 (dashboard auth fails closed without a PIN)

### Security
- **No `DASHBOARD_PIN` now means 503 on protected routes, unless `ENV=development` is set explicitly** (CoS-approved hardening after #175). Before, any non-production `ENV`, including an unset one, let every protected route through when the PIN was missing. `PinAuthMiddleware` now calls `no_pin_passthrough_allowed()`. It is true only when `ENV` (or `ENVIRONMENT`) is exactly `development` and `REQUIRE_DASHBOARD_PIN` is not set. Production, staging, test, `dev` and an unset `ENV` are all closed. `/health`, the `OPEN_PATHS` / `OPEN_PREFIXES` allowlist, static assets, inbound webhooks, Traccar status tokens and machine keys are checked before the PIN gate, so they behave as before. With a PIN set, 401 (API / `openapi.json`) and 302 to `/login` (pages) are unchanged. `docker-compose.yml` is untouched.
- Docs: `CONTRIBUTING.md` local-run note, `.env.example` auth block and `docs/SUPER_CRM.md` ops checklist now say a PIN-less local run needs `ENV=development`.

### Tests
- `tests/test_auth_no_pin_fail_closed.py` (added to the `ci.yml` list): missing PIN with `ENV` unset, `production`, `prod`, `staging`, `test` or `dev` returns 503 on `/api/stats`, `/openapi.json`, `/docs`, Traccar device status and `/`, and `/health` stays 200. `ENVIRONMENT=production` returns 503. `ENV=development` (or `ENVIRONMENT=development`) passes through. `ENV=development` with `REQUIRE_DASHBOARD_PIN=true` returns 503. A PIN set keeps 401 / 302 under every `ENV`. Public allowlist statuses are the same with and without a PIN. Synthetic values only.
- `tests/test_bb_webhook_register_auth.py`: the two route-guard tests that rely on an open middleware now set `ENV=development` explicitly. Their 401 assertions are unchanged.

## [Unreleased] — 2026-10-09 (Write Bond identity gate)

### Added
- **Write Bond refuses an unverified indemnitor.** OSI and Palmetto packets (finalize, packet start, DocuSeal submission, Shannon email, packet push, and bond-packet send) require every indemnitor and co-indemnitor to be verified before a DocuSeal payload is built, before any DocuSeal call, and before a POA lookup. The machine code is `indemnitor_identity_unverified` (HTTP 422). The message names the person and the gap: no scan and no attestation, scan failed, name mismatch, or a failed lookup. The identity gate runs first. `validate_docuseal_packet_binding` is unchanged and runs immediately after it.
- **Passed scan.** The scanner `success` flag is the pass/fail result (`passed` / `status` when that is what was stored). A bare extract is a pass only when a successful read was stored. Scans are read from `intake_queue.id_extracted`, `portal_pins.id_extracted`, `paperwork_packets.id_ocr` / `id_ocr_fields`, `indemnitors.id_scan`, and nested scans on `active_bonds`, `prospective_bonds`, and `bond_cases`. The issuing state must be a US state, DC, or territory. Empty is no scan. `success: false` is a failed scan.
- **Name rule.** Case, whitespace, and punctuation are normalized. `Last, First` is reordered. Suffixes and middle names or initials are ignored. First and last must both match on letters. O'Neal does not match O'Neill.
- **Self-indemnitor.** A passed defendant-role scan verifies the indemnitor only when the packet or case is explicitly marked `self_indemnitor` (the boolean from `apply_self_indemnitor`, stored on `paperwork_packets` and read from `bond_cases` / `active_bonds` when present; true, 1, or yes). The scanned first and last name must match. The mark is not inferred from the name or from relationship Self. Co-indemnitors and every unmarked packet still ignore defendant-role scans. The open-BondCase count uses the same rule.
- **Staff in-person attestation.** `POST /api/paperwork/attest-id` (PIN session; staff, admin, god_admin, and sub-agents who can already Write Bond; recovery denied). The staff user comes from the session. The body may carry ID type, issuing state, and the last 4 only. A full ID number is rejected and nothing is stored. The row is `audit_events` action `staff_id_attestation`.
- **Synthetic staff test packets stay on the old path.** `STAFF_TEST_CASE_MODE` with a `TEST-` booking and a `PKT-TEST-` packet still skips this gate, because those packets never reserve a live power and never contact a real signer. A real booking is not exempt.
- **Read-only tally.** `scripts/count_unverified_open_bondcases.py` uses only `SHAMROCK_MONGO_RO_URI`. Open BondCases are status `active`, `monitoring`, `alert`, or `reinstated`. It prints counts only.

### Tests
- `tests/test_write_bond_identity_gate.py` and `tests/test_count_unverified_open_bondcases.py` (added to the `ci.yml` list). No Mongo, DocuSeal, or network.

### Fixed
- **Staff attestation lookup reads the nested link.** `staff_id_attestation` rows keep `bond_case_id`, `booking_number`, `packet_id`, and `indemnitor_id` under `details`, with `entity_id` at the top. The Write Bond gate and the read-only open-BondCase tally query those paths. A top-level-only filter never saw the row, so a saved attestation still failed closed as unverified.
- **Conflicting bond-case ids are a 422.** A shared booking number, packet id, or indemnitor id does not verify the case when another row carries a different `bond_case_id`. The gate does not pick the matching row. A different county on that weaker key is the same refusal (`bond case conflict`), unless both rows name the same bond-case id.
- **A country is not an issuing state.** `country` / `issuing_country` (`US`, `USA`) does not verify a scan. An address `state` does not count when a country field is set and no explicit issuer (`dl_state`, `issuing_state`, `id_state`) is a US state, DC, or territory. The 422 says `no US issuing state`. A lone `state` with no country still counts when that value is a US jurisdiction, because portal extracts store the issuer there.
- **A matched deferred intake is evidence. An unmatched one is not.** Portal intakes store the scan at `_raw.id_extracted` and the booking at `matched_booking_number` after staff match. The gate reads that scan and still applies the name, state, and `self_indemnitor` rules. An intake with no booking is not attached to a case. Disagreeing `booking_number` and `matched_booking_number` values are not a match: the 422 says `deferred intake is not tied to this booking`. A non-document `_raw` is ignored and does not crash the gate.

## [Unreleased] — 2026-10-09 (pre-existing test failures outside the CI list)

### Fixed
- **`GET /api/poa/next` validates the surety before opening the POA inventory.** An unknown or inactive surety still gets the same 400. The handler no longer opens the `poa_inventory` collection first, so the check needs no database. This order dates from the original import (8ee4491) and was kept by 6f108fe (single surety registry). No PDF, POA tier or OSI/Palmetto rule changes.

### Tests
- `tests/test_hendry_dedup.py` (stale since #143 / 06f58e5): #143 removed `HendryCountyScraper._parse_inmate` because the feed's only id is a person (MNI) id. The old tests called the removed parser and expected `inmateID` to become the booking key, which #143 forbids. They now check the stricter rule: no parser, `scrape()` returns `[]` with the network blocked, and the reason names MNI. The `County:Booking` dedup key format is unchanged. No key or dedupe rule was loosened.
- `tests/test_new_osi_poa_format.py`: the unknown-surety test passed only with `MONGODB_URI` set. It now also asserts that the inventory is never opened for an unknown or empty surety.
- `tests/test_prod_auth_allowlist.py` (environment-dependent, not a code change): the 401 / 302 / Traccar token tests passed only on a machine whose `.env` set `DASHBOARD_PIN` and `SECRET_KEY`. Without a PIN, the middleware's non-production dev path lets requests through. An autouse fixture now sets synthetic `DASHBOARD_PIN` / `SECRET_KEY` and clears machine keys. `/health` tests mock the DB ping. Every auth assertion is unchanged. New: `ENV=production` without a PIN returns 503 on `/api/stats`, `/openapi.json` and Traccar device status, while `/health` stays 200.
- All three files are added to the `ci.yml` pytest list.

## [Unreleased] — 2026-10-09 (Charlotte + Manatee fail_closed; relay skips fail_closed counties)

### Fixed
- **Charlotte (FL) and Manatee (FL) are `fail_closed`.** The 2026-10-09 relay runs (stock Playwright Chromium, honest UA, code at ad35dc0) got a Cloudflare 403 (`cf-mitigated: challenge`) on roster page 1 from both T-Mobile AS21928 and Comcast AS7922. Nothing was written. From the agent box, every path on both Revize hosts was challenged as well: `/`, `/bookings`, `robots.txt`, `sitemap.xml` and JSON/RSS/CSV-style URLs. Both sheriff sites embed that same roster as an iframe (`ccso.org` Local Arrest Database, `manateesheriff.com` Arrest Inquiries); it is their only roster. Charlotte's Clerk Benchmark case search is behind reCAPTCHA. Manatee's Clerk court records are plain HTTPS with charges, a Bonds table and an OBTS number, but no booking number, and cases appear only after filing, so they do not meet the booking-roster contract. That route is ranked for a CoS/owner decision. Evidence: `docs/recon/FL_CHARLOTTE_SOURCE_RECON_2026-10-09.md` and `docs/recon/FL_MANATEE_SOURCE_RECON_2026-10-09.md`.
- `SOURCE_CONTRACT_VALIDATED = False` with a documented reason on both scrapers. `scrape()` returns `[]` before the egress check, the browser and any source request. The Revize parser and contract are unchanged, so reopening is flipping the flag after a relay read and write smoke. Health `SCRAPER_SOURCE_STATES` and evidence FL/015 and FL/081 are now `fail_closed`. The matrix is regenerated (FL recon_only 24→22, fail_closed 19→21). COUNTY_REGISTRY, FL_67_STATUS, STATUS and REVIZE_RELAY_RUN are updated. Both counties stay in `config/relay_only.py`, so the VPS still never runs them.
- **The Mac relay never attempts a fail_closed county.** `ScraperScheduler.run_relay_only()` (`python main.py --relay-only`) skips any relay-only scraper with `SOURCE_CONTRACT_VALIDATED = False`, with no `run()`, no browser, no request and no scraper_status failure. It reports `{"status": "fail_closed", "skipped": true}`, which is not an error, so the relay exit code stays 0 when Pinellas succeeds. `scripts/charlotte_residential_smoke.py` and `scripts/manatee_residential_smoke.py` exit `4` (`result: fail_closed`) without fetching. `python main.py Charlotte` already stopped at the `BaseScraper.run` source-contract guard.

- **Every refetch, recheck, ingest and trigger path honours `fail_closed` before any request (Codex P1 on #174).** New shared guard `config/source_guard.py` (`fail_closed_reason(county, state, scraper=, url=)`): a county is closed when Health `SCRAPER_SOURCE_STATES` says `fail_closed`, its scraper has `SOURCE_CONTRACT_VALIDATED = False`, or the detail URL host maps to a closed county (including the Revize hosts `inmates.charlottecountyfl.revize.com` and `manatee-sheriff.revize.com`). An unreadable Health map counts as closed, as in the pending-bond recheck. Guarded paths: FirstAppearanceWatcher (candidate query drops closed watch counties; `_refetch_record` and the `requests.get` fallback `_generic_refetch` check every record), pending-bond recheck (`county_exclusion` and a per-booking backstop in `_recheck_one`), scheduler trigger poll (run-now, custody recheck and health check are marked `fail_closed`, not run) and `_handle_custody_recheck` (county and per-booking detail host), `url_ingest_service.ingest_url` (optional `county`/`state` hint; covers legal-NLP URL ingest, Lee clerk watch and booking intake), `/leads/refresh-from-source` (no immediate fetch, no queued recheck), and dashboard `/scraper/run-now`, `/scraper/custody-recheck`, `/scraper/health-check` (HTTP 409) and `/scraper/run-all` (skips closed counties).
- **Registry and FL 67 status docs agree with Health (Codex P2 on #174).** `docs/COUNTY_REGISTRY.md` Charlotte and Manatee rows now read fail closed in the Status, Interval and Last Verified columns, and the DrissionPage list no longer calls them active. `FL_67_STATUS_2026-10-08.md` rows 16 and 28 read `fail_closed` in the Matrix and Health columns, and the parity, coordination, scheduler-cadence and relay-cadence prose is updated. `docs/ops/MANATEE_RESIDENTIAL_RUN.md` gets a fail_closed banner.

### Tests
- `tests/test_fl_charlotte_manatee_fail_closed.py`: flag and reason; `scrape()` makes no egress check, browser or request; `run()` stops at the guard; Health, evidence and relay-only label; smoke scripts exit 4 without touching the source; `run_relay_only` skips Charlotte and Manatee (fakes and the real scrapers) and still runs Pinellas; skipped results are not counted as relay failures.
- `tests/test_source_guard_fail_closed_paths.py` (added to the `ci.yml` list): with socket, requests, httpx and urllib mocked to fail, each guarded path makes zero requests for Charlotte, Manatee, a generic Health fail_closed county (Levy) and a generic `SOURCE_CONTRACT_VALIDATED = False` scraper; an open county still reaches the (blocked) network as a control. Synthetic data only. `test_relay_only_scheduling.py` now uses Pinellas for the `relay_only` trigger case; `test_staff_edits_survive_rescrape.py` fakes accept the new `ingest_url` keywords. `test_write_counties_fa_union.py` now expects fail_closed counties (Hendry, Miami-Dade, Charlotte, Manatee, Sarasota) to be dropped from the watcher's county filter.
- Existing parser and no-proxy tests for both counties now set `SOURCE_CONTRACT_VALIDATED = True` (the reopen path) and still pass unchanged. The home-county matrix and Health expectations are updated.

## [Unreleased] — 2026-10-09 (Palmetto A4 offense rows)

### Added
- **Palmetto paperwork-header offense rows.** Four bondsman text fields, `offense_1` through `offense_4`, on the shared header page. Each box is x=90, w=432, h=20, at y=446 / 468 / 490 / 512, with `preferences.font_size` 7. The rows sit between the logo (ink bottom y=434.6) and the header defendant block, with a 2pt gap between rows. Recorded from the template 6 review clone and checked against TEST render submission #52 (0.000pt render-vs-model). Templates 1 and 5 are not edited here.
- The apply plan keeps the live header fields and adds these four rows. Inventory slug `paperwork-header` now lists the fields. A 7pt worst-case glyph mix fits 104 characters on one line and 209 on two. A 20pt row does not hold a third line.
- **Template 6 charge capacity.** `tests/fixtures/docuseal_charge_capacity.json` has a template 6 record. It lists `offense_1`..`offense_4` and `offense_rows` for the paperwork-header page. Template 5 and template 1 records are unchanged. A template 6 submission keeps those four values. A template 5 submission still omits `offense_*`. One row longer than 209 characters returns 422 `charge_capacity_exceeded` (`capacity_unit` `characters`, capacity 209, and the row name). A fifth charge on the four rows returns 422. The charge text is not shortened. Charges still split only on `|`, `;`, or a newline. Template 5's 200-character `charges_summary` cap is unchanged.

### Tests
- `tests/test_palmetto_header_offense_rows.py` (added to the `ci.yml` list). Areas, preferences, gaps, the logo-to-defendant band, fill by field name, and the 7pt fit limits. Synthetic charges only. No DocuSeal call.
- `tests/test_palmetto_t6_offense_capacity.py` (added to the `ci.yml` list). A template 6 finalize sends four offense values to the stubbed DocuSeal client unchanged. The same payload to template 5 sends no `offense_*` key. 209 characters pass and 210 returns 422. Five charges return 422. Mongo is mocked. No live DocuSeal call.
- `tests/golden/write_bond_palmetto_spec.json` regenerated with `WRITE_BOND_REGEN_GOLDEN=1 python scripts/regen_write_bond_goldens.py` on top of the verbatim-charge merge. The file matches main. Template 5's payload omits `offense_1`..`offense_4`, and this golden is a projection of that payload, so the new rows are not emitted. Empty values are dropped, so a two-charge case would also omit `offense_3` and `offense_4`.

## [Unreleased] — 2026-10-09 (POA reassign audit and release stamps)

### Added
- **`POST /api/poa/reassign` keeps every prior holder and writes an audit row.** The route appends `poa_inventory.reassigned_from` (prior holder, case, UTC timestamp, and actor). A second reassign appends; it does not replace the list. A legacy last-write string is kept as the first entry. The audit row is `action: poa_reassigned` with the power id and number, from-case / from-agent, to-case / to-agent, timestamp, and actor. The actor is the session email, else the session agent name. A body `actor`, `email`, `agent_name`, or `released_by` is ignored. No session returns 401 and writes nothing. Status, `bond_case_id`, `used_at`, and the success message are otherwise unchanged. The holder on the power is still the stored `assigned_to_agent`.

### Fixed
- **`POST /api/poa/release` stamps who released the power and when.** `released_at` is UTC and `released_by` is the session actor, never a body field. If the power was released before, that stamp is appended to `release_history` and the existing list is kept. Status returns to available, `bond_case_id` and `used_at` clear, and void fields still unset. No session returns 401.

### Tests
- `tests/test_poa_reassign_release_audit.py` (added to the `ci.yml` list). Mocked Mongo only, `TEST-` powers. Covers the audit row, `reassigned_from` across two reassigns, the session actor, 401 without a session, the release timestamp and actor (including prior release history), and the previous success / 400 / 404 / 409 behavior.

## [Unreleased] — 2026-10-09 (verbatim bond charge text)

### Fixed
- **Bond paperwork charge text is verbatim and complete.** Clerks reject a packet for a one-character difference. Finalize now passes request `charge_details` into `build_bond_data_from_dashboard` (it was called with `body={}`, so only the plain `charges` string was used). Precedence is documented in `dashboard/services/charge_verbatim.py`: request body `charge_details` / `charge_list`, then case-context rows (arrest `charge_details`, then `arrest.extra.charge_details`, then BondCase `charge_details` / `charge_list`, then the plain `charges` string), then the intake rows, then the plain `charges` string (context, then intake, then the body). Each charge's text, statute, degree, per-charge bond, and case number are carried on the stored row. Leading and trailing whitespace is stripped, which is the same edge strip the fillers already used. Apostrophes, em dashes, and section signs are not rewritten. A comma never splits a charge: `BATTERY, DOMESTIC` is one charge. `|`, a newline, and `;` still split a roster string.
- **No "(see case file)" truncation.** `charges_summary` joins every charge with `", "`. The text is not shortened. Capacity comes from the live DocuSeal field inventory (`tests/fixtures/docuseal_charge_capacity.json`, template 1 and template 5 exports on 2026-10-09; the repo snapshot's per-template field lists are still `pending_live_capture`).
- **Fail closed when the live template cannot print every charge.** `DocuSealService.create_submission` posts `template_id` and `submitters` only. `create_template_from_pdf` creates a different template. `get_submission_documents` downloads a finished submission. None of those attaches an overflow page to the template 1 or template 5 packet the signer sees, and DocuSeal drops a field name the template does not have. There is no addendum path. Finalize and Write Bond return HTTP 422 `charge_capacity_exceeded` (charge count, capacity, and `capacity_unit`) instead of sending a partial grid. `allow_charge_addendum` does not turn that off.
- **OSI template 1** (228 unique names, including 3 unnamed boxes) prints each charge on `offense_1`..`offense_4` and the full join on `charges_summary`. More than 4 charges is 422 with `capacity_unit` `rows` and capacity 4. A `charges_summary` box that cannot show the join at 5.5pt is a layout note (`charge_layout_notes`); the field value stays the full join. The narrowest OSI summary box is the collateral receipt, 87 characters. Individual offense boxes may clip a long charge; that is a layout note too, because the row still carries the full value.
- **Palmetto template 5** (157 unique names, including 2 unnamed boxes) has no offense grid. The only charge text field is `charges_summary` (`defendant_prior_offense` is a prior-offense blank). Render proof on template 6 with template 5's application-box geometry, worst-case glyph mix, 2026-10-09 submissions 46–51: 218 characters auto-shrink to 5pt, wrap to 2 lines, and stay fully legible; 219 characters go to 3 lines and overflow the box by 6.9pt. Across all 6 orderings the first failure is 219–225. The model matched every render (0.000pt). The collateral-receipt box is wider, predicted limit 232, so the application box is the limit. The fail-closed cap is **200** characters (218 proven, minus a margin). Above 200, finalize and Write Bond return 422 `charge_capacity_exceeded` with `capacity_unit` `characters` and capacity 200. The 0.45 character-width estimate at 5.5pt is a cross-check only and must stay at or below 218. It is not the cap. The #161 two-charge join is 140 characters, so the Palmetto success goldens are regenerated.
- **Payload guard.** Charge prefill names that are not on the target template are omitted from the submission. That includes `charge_N`, `charge_line_N`, `charges`, `statute_N`, `degree_N`, `case_N`, `poa_N`, `numeric_bond_amount_N`, and any `*addendum*` key. `charge_line_2` stays assigned in prefill so the Palmetto rebuild spec can still read `offense_2`, and it is left off the template 1 and template 5 payload because neither live template has that widget. OSI keeps `offense_1`..`offense_4`, `case_number_1`..`case_number_4`, `poa_number_1`..`poa_number_4`, `bond_amount_1`..`bond_amount_4`, and `charges_summary`. Palmetto keeps `charges_summary` and `poa_number_1`..`poa_number_4`. The OSI Write Bond golden drops `charge_1`, `charge_2`, `charge_line_2`, and `charges` for that reason; `offense_1`, `offense_2`, and `charges_summary` stay byte-identical. `statute_1`..`statute_4` and `degree_1`..`degree_4` were removed from the hydration-key snapshot because those assignments are gone.
- **Per-template goldens.** The 140-character Write Bond join fits the 200-character Palmetto cap, so `write_bond_palmetto.json`, `write_bond_palmetto_t5_live.json`, and `write_bond_palmetto_spec.json` are regenerated through `scripts/regen_write_bond_goldens.py`. Charge names template 5 does not have stay off that payload. The full-case goldens keep the same filled fields; charge aliases the template does not have are omitted from `dropped_payload_keys` because they are no longer sent. OSI appearance and live-template goldens are regenerated only when their field maps change.
- Stored arrest rows are no longer silently capped at 8, and statute and degree are kept on those rows. An OSI appearance bond still prints one local PDF per charge (`DefCharge1`); a Palmetto appearance bond does the same (`chargestField1`). Those PDFs are not the DocuSeal signing packet.

### Tests
- `tests/test_verbatim_bond_charges.py` (already on the `ci.yml` pytest list). Synthetic TEST data only. Covers OSI counts 2, 3, and 4 byte-identical, OSI 5 and 8 fail closed at 4 rows, Palmetto summary byte-identical when it fits, 200 characters passing and 201 returning 422 with capacity 200, the comma rule, live-template field names on the submission, non-ASCII text, and finalize for both sureties.

## [Unreleased] — 2026-10-14 (Write Bond premium confirmation)

### Added
- **Staff premium confirmation at Write Bond.** `POST /api/paperwork/confirm-premium` records `premium_confirmed_amount`, `premium_confirmed_at`, and `premium_confirmed_by` on the packet, the bond case, and the active bond. The actor is the session user (god_admin, admin, staff, or sub_agent). Recovery is refused. A body `premium_confirmed_by` is ignored. Amounts use the same exact-cents parser as plan payments. A second amount is 409 unless `reason` is set; the prior value stays on `premium_confirmation_history` and a new `premium_confirmed` audit row is written. A premium under the filed floor (10% of the bond, minimum $100) needs a reason.
- **One financed plan.** When the financed balance is greater than zero, exactly one `payment_plans` row is created (`source: premium_confirmation`) whose installments sum to that balance. A replay does not create another plan and does not mark the down payment paid.
- **Signing invoice uses the confirmed down payment.** DocuSeal completion skips `share_invoice` with `premium_unconfirmed` until the trio is set. With the trio, the invoice amount is `down_payment_amount`. `SWIPESIMPLE_LIVE` off stages that amount and does not call SwipeSimple. `SWIPESIMPLE_DISPATCH_LIVE` off does not dispatch. Both flags on, the existing send-once claim still applies. Production env values are not changed in this change.

### Tests
- `tests/test_premium_confirmation.py`.

## [Unreleased] — 2026-10-09 (Pinellas modal fix + diagnostics; relay egress blocks never auto-disable)

### Fixed
- **Pinellas (FL) charge-report modals: root cause of the 0/10 relay smoke.** The relay smoke on Brendan's Mac (main 6c9303d, Comcast, gate passed) loaded the roster, then logged "10/10 charge-report modals did not render" and raised "every Subject Charge Report modal failed to render". The row-click script in `_read_detail_modal` held `split(/\n/)` in a non-raw Python string. Python turned `\n` into a real newline, so the browser got a regex literal with a line break, a JavaScript SyntaxError on every call. The exception was logged only at DEBUG and the booking was skipped, so no modal was ever opened. The script is gone. A test checks that no JS string in the module has a raw newline inside a regex literal (plus `node --check` when node is installed).
- **Modal handling** (`scrapers/counties/pinellas.py`), stock Playwright only, no stealth:
  - The exact row link is marked by booking number and opened with a trusted Playwright click, with a DOM `click()` as the fallback.
  - The wait is on the modal's own content. The container (`.modal, [role=dialog], dialog[open], .modal-dialog, .blazored-modal, .mud-dialog`, not Blazor's reconnect overlay) must be visible and carry Offense Description / Bond Assessed, with the text unchanged across two polls.
  - Per-attempt timeout is `PINELLAS_MODAL_TIMEOUT_MS`: default 20000 (was a fixed 8s), clamped to 2000–45000. Each booking gets one retry, then a 0.5s pause.
  - Any open modal is closed (Escape plus its own Close button, up to 3s) before each click and after each read.
  - After 5 bookings in a row fail twice, the rest of the run skips modals (`skipped_after_consecutive_failures`) instead of spending up to 90s per booking.
  - When every modal fails, the run still raises `RuntimeError` ("every Subject Charge Report modal failed to render (reasons: …)"). The reason names avoid "timeout" so it is not retried as a network error.
- **Names-free failure reasons in normal logs.** Each failed attempt logs a WARNING line with booking number, attempt, reason (`click_target_not_found`, `selector_not_found`, `empty_content`, `no_charge_fields_by_deadline`, `circuit_disconnected`, `exception`), wait condition, selector, timeout, elapsed ms, click mode, and exception type/text. The first 3 failures per run also log a DOM shape (tag/class counts and modal-candidate summaries). The run summary line lists reason counts. Exception text has roster names removed.
- **Relay-only counties are never auto-disabled by egress-blocked failures.** The threshold is 5 consecutive counted failures (`auto_disable_threshold()` in `scrapers/scraper_resilience.py`, env `SCRAPER_AUTO_DISABLE_THRESHOLD`). Charlotte and Manatee were already in `AUTO_DISABLE_EXEMPT_LABELS` (count and alert, never skipped), but their streaks grew from Comcast-exit Cloudflare 403s. Pinellas is not exempt, so 5 relay exit-gate failures would have disabled it. For labels in `config/relay_only.py`, a failure where `is_egress_blocked(verdict)` is true (`EgressBlocked`, i.e. exit gate or challenge page, or any non-cooldown `anti_bot` such as 401/403/429/Cloudflare) now leaves `consecutive_failures` unchanged. It increments a separate `egress_blocked_failures` instead, with `last_error_class = "egress_blocked"`, and `scraper_status` gets `egress_blocked: true`. It never trips auto-disable or the exempt threshold alert. The per-run error notification is still sent. Parser drift and other failures on relay counties still count, alert and (for Pinellas) auto-disable. A successful run resets both counters. `MongoWriter.get_scraper_resilience` reads the new field and `reenable_scraper` zeroes it.

### Added
- `PINELLAS_MODAL_DEBUG=1` (or `scripts/pinellas_relay_smoke.py --debug`), off by default. It writes `logs/pinellas-modal-debug-<timestamp>.jsonl` on the relay and nothing else. Per modal attempt it records the selector, wait condition, timeout ms, elapsed ms, click mode, exception type/text, page console errors/warnings, page errors, failed requests, websocket (SignalR) open/close/error events (URLs without query strings), the DOM shape, and a names-free modal structure (tags/classes and field labels only; values become `#text(len)`). Everything goes through name redaction.
- The smoke JSON now has `modal_failure_reasons`, `modal_timeout_ms`, `modal_debug` and `debug_log`. When every modal fails it exits 3 (`modals_not_rendered`) as documented, instead of 1.

### Tests
- `tests/test_pinellas_modal_wait.py` uses fake page objects and a fake clock, no Playwright. It covers late render, never render (`selector_not_found`, retried once), empty modal, text without charge fields, success after one retry, circuit disconnect, a missing row link (not retried), the trusted-click fallback, redacted exception text, the timeout clamp and budget, the 5-in-a-row stop, the all-failed RuntimeError (not retryable), and the debug JSONL (names, SignalR token absent; ws/console events present). It also checks the smoke `--debug` flag and the JS regex-newline guard.
- `tests/test_relay_egress_auto_disable.py` covers the state machine and `BaseScraper.run()`: Pinellas exit-gate failures ×8 do not disable it, while real modal failures ×5 do. For Charlotte and Manatee, Cloudflare 403s ×6 leave the streak at 4 with no exempt alert, and the next parser failure counts and alerts at 5. A success clears both counters. Non-relay 403s still count. The threshold is 5.

## [Unreleased] — 2026-10-09 (Write Bond full-case goldens)

### Added
- **Fully populated synthetic Write Bond case.** A second staff-test case sets every defendant, indemnitor, co-indemnitor, spouse, reference, employer, vehicle, attorney, prior-history, premium, payment, collateral, and court fact the prefill already reads. Values are obvious placeholders (`TEST DEFENDANT`, `1900-01-01`, `000-00-0000`, `TEST-DL-0000`, `555-0100`, `test` addresses). The case keeps two charges. Phones and payment or premium fields are still removed by the staff-test contact scrub before DocuSeal sees the payload.
- **Full-case live goldens.** `tests/golden/write_bond_osi_t1_full.json` and `tests/golden/write_bond_palmetto_t5_full.json` record the filled template fields, the dropped payload keys, and the template fields that stayed blank.
- **Same-name template aliases.** Template 5 names that are the same fact as an existing prefill key are copied when that source is present: eye color, hair color, boss name, license number, license state (from the party record, not the FL default), nickname (alias), attorney name/address/phone, prior arrests, prior offense, prior convictions (both free-text), remarks, how long at the current and former address, how long at the current and previous job, best friend, car, auto loan, tattoos, parents, spouse employment, spouse's parents, sibling name/address/phone, work phone, indemnitor alternate phone, and the two children name/age lines plus child 2's school. `court_time` and `court_type` are copied from the case context. A spouse-parent name on the defendant is no longer overwritten by the spouse name. `defendant_social_media_password` is never copied. `spouse_employment_phone_number` stays unmapped because the widget does not name the party.
- **Payment-plan due dates are case data.** `first_payment_due_date`, `final_payment_due_date`, and `payment_due_date_1` through `_4` are class `payment` in the golden report. The staff-test scrub still removes them.

### Tests
- `tests/test_write_bond_template_goldens.py` and `tests/test_docuseal_service.py`. Regen stays opt-in: `WRITE_BOND_REGEN_GOLDEN=1 python scripts/regen_write_bond_goldens.py`.

## [Unreleased] — 2026-10-09 (Palmetto collateral receipt payment boxes)

### Fixed
- **Collateral receipt boxes use `collateral_payment_method`, not the premium.** `cr_cash`, `cr_check`, `cr_money_order`, `cr_credit_card`, and `cr_other` stay blank until staff record how the collateral itself was paid. `down_payment_method` and `payment_method` are the premium and no longer check a box.
- Staff capture it on the collateral vault. `POST /api/collateral/add` and `POST /api/collateral/payment-method/{collateral_id}` accept cash, check, money order, credit card, or other, plus an optional other-description. The Collateral Vault Ledger modal (`#colPayMethod`, `#colPayOther` in `dashboard/index.html`, saved from `dashboard/sl-features.js`) is that select. Anything else is rejected. Setting or changing the method writes an `audit_events` row (`collateral_payment_method_set`) with the old and new values. The audit `actor` is the session email, else the session agent name (`agent_identity`). A body `actor` or `received_by` is ignored for that row. `received_by` remains the business field on the collateral item. No session returns 401. Both routes are on the staff PIN middleware with the rest of the vault: staff, admin, and god_admin may call them; a sub-agent may call them; a recovery session is denied. A blank method stays unset. Staff-test contact scrubbing still blanks amounts and card fields. It leaves `collateral_payment_method` and `collateral_other_description` in place so a test packet can check the receipt box.
- The receipt checks one box from that stored field. After strip, lower, and folding `_` / `-` to spaces: `cash` → Cash; `check` and `cheque` → Check; `card` and `credit card` → Credit Card; `money order` → Money Order; `swipesimple`, `swipe`, `swipe simple`, and `card present` → Credit Card; `financing` and `other` → Other. Unknown tokens, a missing method, and disagreeing vault rows leave all five boxes blank. Nothing defaults to cash. Vault `item_type` (Cash Deposit, Jewelry, and the rest) is not a payment method. The finalize request body and intake cannot override the stored method.
- **Templates with no Other box.** Live template 5 has the four `collateral_*_checkbox` fields and no Other box. Other sends no Other value and the finalize / Write Bond response includes `warnings: [{code: collateral_other_box_missing, ...}]`. The same note is stored on the packet (`warnings` and `layout_notes`). Template 6's Other box is `cr_other`, and that box is checked. The submission builder does not send a collateral checkbox name the target template lacks. When the caller passes a template field inventory, it also drops every other prefill name that inventory does not list. DocuSeal still leaves `collateral_description` blank. The local PDF Item 1 line uses the optional other-description only when the method is other.
- Placement areas and the bondsman role are unchanged. A checked box is prefilled and read-only. Receipt numbering is unchanged (Palmetto: last 6 digits of the first POA).
- **OSI collateral receipt is unchanged.** `templates/osi/collateral-receipt.pdf` has no placed payment checkboxes (only a zero-size Signature 1). The printed, unplaced boxes are not the same five-way mapping: a "paid by way of" row (Cash / Check / Other) near y≈229, and a bullet row (CASH / CHECK / CREDIT CARD / MONEY ORDER) near y≈832. No OSI field spec exists for them.

### Tests
- `tests/test_palmetto_collateral_payment.py`: each method checks one box; an unset method leaves every box blank even when `down_payment_method` is set; the aliases above map as ruled; other on the attached template 5 inventory warns and sends no Other value, and on template 6 checks `cr_other`; the server rejects a bad method; an audit row is written when the method is set and when it changes, and its actor is the session user even when the body sends `actor` or `received_by`; a request with no session returns 401 and writes nothing; recovery is denied and a sub-agent is allowed, matching the rest of the vault; the request body cannot override the stored value; a passed template inventory never sends a field name that template lacks. The #161 Write Bond golden field set stays green because an absent method adds no checkbox and the template-5 inventory is not applied to the rest of the prefill.

## [Unreleased] — 2026-10-09 (Miami-Dade: no row-id booking keys; fail_closed)

### Fixed
- **Miami-Dade (FL) stops writing; Booking_Number is no longer a map row id.** Until now the hourly scheduled scraper keyed rows on the ArcGIS GlobalID (or ObjectId), and it was Health `unverified`, so it wrote to Mongo. The 2026-10-09 08:03 ET republish reissued those ids. Of the 841 rows in the 2026-10-08 snapshot, 840 got a new GlobalID, 1 dropped out and only 2 kept their ObjectId (118 new rows). So every republish stored the same bookings again under new keys. The layer metadata and an `outFields=*` sample (field names and value shapes only) show no booking, jail or case number. Its fields are BookDate (date only), Defendant, Address, CityStateZip, DOB, ChargeCode1-3 (statute codes), Charge1/Code2/Charge3, Zip, Filler (always null), City, State, Zip1, ObjectId and GlobalID.
- `scrapers/counties/miami_dade.py`:
  - `Booking_Number` is left blank. It is never filled with a row id or a derived value.
  - A new `md_dedupe_key(Full_Name, Booking_Date, Charges)` (sha256 of the normalised defendant, booking date and full verbatim charge list) is stored as `extra.md_dedupe` and labelled "internal dedupe key, NOT a booking number". Hydrate, PDF/DocuSeal and UI booking-number fields stay empty.
  - GlobalID is no longer fetched; ObjectId is only used to check paging within one run.
  - Bond stays `""` (no bond field), never `"0"`.
- **Fail closed:** `SOURCE_CONTRACT_VALIDATED = False` and Health `"Miami-Dade (FL)": "fail_closed"`. Under the source-contract rule there is no real source booking id, and the writer keys on `booking_number` (it skips blank keys). So the scheduled run makes no source request and writes nothing until an owner decision on keying by `md_dedupe` and a backed-up cleanup of the stored duplicates. Evidence JSON FL/086 is now `fail_closed`, the matrix is regenerated, and COUNTY_REGISTRY and FL_67_STATUS are updated.

### Added
- `scripts/miami_dade_dedupe_report.py`: read-only and counts only, for Leads Ops. It reports total Miami-Dade rows, stored key shapes (GlobalID / ObjectId / blank), duplicate groups under `md_dedupe`, rows that would merge, group sizes, and groups with staff edits or differing status/bond. Staff-edited charges are keyed by the saved source list (`scraped_charges`, else `staff_edits.charges.baseline`) so they are not split from their duplicates; a legacy staff charge edit with no saved list is counted as `rows_staff_charges_unresolvable`. It never merges, deletes or prints names, keys or hashes.
- `STATUS.md`: the Miami-Dade entries now say `fail_closed` (no longer emitting; no write telemetry to request).

### Tests
- New `tests/test_fl_miami_dade_no_row_id_key.py` (added to the `ci.yml` list): fail_closed state and a run with no request or write; blank Booking_Number with the labelled key; the key survives a republish that reissues row ids; full charges, spacing and date handling; the key can be recomputed from the stored doc; the hash never reaches the hydrate field map; the writer refuses a blank-key row; report counts (including staff-edited charges grouped by source charges); and the report main is read-only and names-free.
- Updated `tests/test_miami_dade_scraper.py` and `tests/test_fl_miami_dade_arcgis_contract.py` for the blank key, and the FL matrix summary row in `tests/test_home_county_smoke_evidence.py` (recon_only 24, fail_closed 19); FL 67-status counts now 38 unverified / 19 fail_closed.

## [Unreleased] — 2026-10-09 (Write Bond per-template goldens)

### Added
- **Live template field inventories.** `tests/fixtures/docuseal_t1_fields.json` (OSI template 1, 227 named fields) and `tests/fixtures/docuseal_t5_fields.json` (Palmetto template 5, 156 named fields) keep field name, type, and readonly only. Blank-name widgets, geometry, and template default values are omitted.
- **Live per-template Write Bond goldens.** `tests/test_write_bond_template_goldens.py` runs the same synthetic staff test case through `POST /api/paperwork/packet/finalize` with the DocuSeal client stubbed to raise. It goldens every submission value whose name exists on that live template (`tests/golden/write_bond_osi_t1_live.json`, `tests/golden/write_bond_palmetto_t5_live.json`), plus the payload keys the template would drop and the template fields that match case-data name patterns but received no value.
- **Secondary maps, labelled as such.** The seeded OSI appearance-bond map stays in `tests/golden/write_bond_osi_appearance.json`. `PALMETTO_FIELDS` (the template 6 rebuild spec) stays in `tests/golden/write_bond_palmetto_spec.json`. Neither file is the live widget list.
- **`offense_2` copied to `charge_line_2`.** Palmetto appearance `chargesField2` is named `charge_line_2`. Prefill copies the second charge string under that name, and the field is staff-readonly like `offense_2`. Live template 1 and template 5 have no `charge_line_2` widget, so the submission payload omits it. The rebuild spec still fills `charge_line_2` from `offense_2`.

### Tests
- `tests/test_write_bond_template_goldens.py` (already on the `ci.yml` list). Regen stays opt-in: `WRITE_BOND_REGEN_GOLDEN=1 python scripts/regen_write_bond_goldens.py`.

## [Unreleased] — 2026-10-09 (Write Bond golden smoke)

### Added
- **Offline Write Bond golden smoke** for OSI (template 1) and Palmetto (template 5). `tests/test_write_bond_golden_smoke.py` runs one synthetic staff test case through `POST /api/paperwork/packet/finalize` with `STAFF_TEST_CASE_MODE` set only inside the test. It compares the DocuSeal submission fields, including charge text, to `tests/golden/write_bond_osi.json` and `tests/golden/write_bond_palmetto.json`. A mismatch prints missing, extra, and changed fields.
- **No DocuSeal network.** The HTTP client raises. The test asserts zero POST/PUT/DELETE calls, `send_email` and `send_sms` false, submitter email `admin@shamrockbailbonds.biz`, a `TEST-` power only, and `is_test` on the in-memory audit rows.
- **Identity refusal.** The same synthetic case with an indemnitor name the binding gate treats as non-identity (`Unknown`, `test`) returns 422 `docuseal_packet_binding_invalid` for both sureties, with no payload and no packet.
- **Regen is opt-in.** `WRITE_BOND_REGEN_GOLDEN=1 python scripts/regen_write_bond_goldens.py`. The script refuses to run without that flag. CI does not set it.

### Tests
- `tests/test_write_bond_golden_smoke.py` (added to the `ci.yml` list). Synthetic data only. No Mongo and no DocuSeal.

## [Unreleased] — 2026-10-09 (Write Bond to PAID, SwipeSimple)

### Fixed
- **Receipt reconciliation (`swipesimple_invoice_service.reconcile_payment`).** A bond is marked PAID only when the receipt carries the invoice # (`reference_id` / `invoice_number`), a bond exists whose booking # and stored `swipesimple_invoice_number` both equal it, the vendor invoice id agrees when both sides have one, the receipt carries a paid status (a missing or blank `status` / `payment_status` is refused as `receipt_status_missing`), a transaction id is present, and the amount is exact cents equal to the locked BondCase premium. A lower amount is refused as `receipt_partial_payment`. Any other difference is refused as `receipt_amount_mismatch`. The same transaction again does nothing. A different transaction on a bond already PAID is refused for review (`bond_already_paid_different_transaction`). The PAID update is conditional (`premium_paid != True`), so two copies of one receipt arriving together write one ledger entry. The earlier lookup by bond id or vendor id is removed, and so is the fallback that accepted a receipt with no amount or no premium.
- **Legacy `SwipeSimpleReconciliationService`.** It matches by defendant name only and is not called anywhere. It no longer sets `premium_paid`; it records the amount as `last_payment_amount_unverified`.
- **Premium in two collections.** When the bond loads from `bond_cases`, the `active_bonds` row for the same booking # (where Write Bond saves `premium_cents`) must resolve to the same premium. If it does not, no invoice is created and no receipt is reconciled (`premium_mismatch_across_collections`). A 10%-of-bond estimate from intake promote that was copied into `bond_cases` is now blocked as well.
- **Staff test cases (PR #137).** `POST /api/ar/write-capture` tags a new `TEST-` booking `is_test` / `test_case`, so test-mode finalize accepts it instead of refusing it as `real_bond_refused`. A `TEST-` or `is_test` bond never creates a SwipeSimple invoice unless `SWIPESIMPLE_TEST_CASE_INVOICES=1` is set (default off).

### Added
- `tests/test_writebond_to_paid_e2e.py` (added to CI) walks one test case through Write Bond money capture, test-mode finalize, the BondCase, exactly one locked invoice (reference = booking #, cents = premium; a second run creates nothing and reuses the claim), and reconciliation to PAID. It covers the failure cases too: partial or mismatched amount, wrong invoice # or invoice id, declined or refunded status, a missing transaction id, a bond with no staged invoice, a stale `bond_cases` premium, and duplicate or concurrent receipts. Everything runs offline: SwipeSimple HTTP, Mongo, DocuSeal, and the ledger are mocked, and nothing is sent.

## [Unreleased] — 2026-10-08 (Pinellas relay-only, non-stealth browser; patchright removed)

### Changed
- **Pinellas (FL) runs only on the Leads Ops home residential relay.** Owner exception, recorded like the Broward/Lake SolveCaptcha one: **Brendan, 2026-10-08 1:38 PM ET** ("we will connect at home, with residential egress"), CoS agreed. Who's In Jail is a Blazor Server app: a plain-requests read from the box (2026-10-08 ~11:42 AM ET) got HTTP 200 with only the 5,971-byte JS shell (0 forms, inputs, tables or booking numbers; `/api` the same shell, `/swagger` and `/robots.txt` 404, legacy `InmateBooking` 503), so the roster needs a browser. The exception allows a **non-stealth** browser on the relay only.
- `scrapers/counties/pinellas.py`: **patchright removed** (and `channel="chrome"` / `chromium_flags`). `scrape()` first verifies this host's own exit is US residential (`PINELLAS_EGRESS_MODE=direct`, the only mode, shared `resolve_egress`); otherwise it raises `EgressBlocked` before any browser start or source request. On the relay it launches the shared stock Playwright Chromium (`launch_plain_browser`: headless, `--no-proxy-server`, proxy env vars stripped) with an honest bot User-Agent (`USER_AGENT`, `ShamrockLeadsBot/1.0 (+https://shamrockbailbonds.biz; ...)`). No stealth, proxy, impersonation or challenge solving. The #142 parser and bond rules are unchanged (unknown bond `""`, never `"0"`; published `$0.00` kept; unrendered modals skipped).
- `config/relay_only.py` adds `Pinellas (FL)`; `main.py` registers it without an interval, so a scheduled VPS/Hetzner run makes zero requests and a dashboard trigger there is marked `relay_only`. `python main.py --relay-only` on the relay now runs Manatee, Charlotte and Pinellas.
- New `scripts/pinellas_relay_smoke.py` (read only, aggregates, no names) and `docs/ops/PINELLAS_RELAY_RUN.md` (relay setup: `pip install -r requirements.txt`, `python -m playwright install chromium`). `requirements.txt` comments: patchright no longer used by Pinellas.
- **Relay egress gate accepts US mobile carriers** (owner-approved: Brendan's T-Mobile hotspot, AS21928, 2026-10-09; Charlotte/Manatee ran on it 2026-09-22). `scrapers/cf_browser.check_exit_ip` already passed a known US org with no datacenter marker, so T-Mobile was accepted before this change too. This change makes it explicit and tightens the rejects. The mixed-case `coloCrossing` marker never matched a lowercased org, so it is now matched case-insensitively. New markers: hosting, colocation, datacenter / data center, Cloudflare (WARP), Mullvad, NordVPN, ExpressVPN, Private Internet Access and Proton AG. This applies to the shared Manatee/Charlotte gate too. An exit whose org/country can't be looked up is still refused.
- Status: Pinellas Health stays `unverified` (not `verified_public`, not `fail_closed`) until a Leads Ops write smoke goes through the relay. Evidence JSON (FL/103) `recon_only` with the relay posture and owner exception; live-emitter row stays `live_write` with a relay note; matrix regenerated; `FL_67_STATUS` (Pinellas now among the 18 contract-PR unverified rows) and `COUNTY_REGISTRY` updated. `docs/recon/FL_PINELLAS_FAIL_CLOSED_2026-10-08.md` is renamed to `FL_PINELLAS_RELAY_ONLY_2026-10-08.md`, keeping the plain-HTTP evidence. No prod data changes.

### Tests
- `tests/test_pinellas_relay_only.py` (added to the `ci.yml` list): off-relay exits (datacenter, unverified, lookup failure) raise before any browser start, with network blocked; only `direct` egress is accepted; Pinellas is relay-only with no VPS interval job, in the scheduler and in `main.register_scrapers`; on the relay the stock launcher is used with the honest User-Agent (no browser-UA spoofing) and closed afterwards, with patchright/stealth imports blocked; the module imports no patchright/stealth/proxy/captcha helper; bond rules; Health, evidence JSON, emitter row, matrix and docs agree.
- `tests/test_relay_only_scheduling.py`: the relay-only set now includes Pinellas.
- `tests/test_cf_browser.py` (already in the `ci.yml` list): US mobile carriers (T-Mobile AS21928, Verizon Wireless, AT&T Mobility) pass `check_exit_ip`, and the Pinellas, Manatee and Charlotte gates accept a T-Mobile exit. Datacenter/hosting, VPN and proxy orgs are rejected even with a US country, and so is a non-US carrier.

## [Unreleased] — 2026-10-09 (bond re-check: unreadable source state fails closed)

### Fixed
- **Pending-bond re-check fails closed when the Health source state can't be read.** `core/pending_bond_recheck._source_state` returned `unverified` when `dashboard.extensions` failed to import or `scraper_source_state` raised, so a `fail_closed` county would have looked eligible. It now returns `fail_closed` and logs the label and error class only. No county is fetched and nothing is written.

### Tests
- `tests/test_pending_bond_recheck.py` (already in the `ci.yml` list): an import failure and a lookup error both exclude the county as `fail_closed`, and nothing is fetched or written. Both cases fail on main.

## [Unreleased] — 2026-10-08 (pending-bond re-check worker)

### Added
- **Pending-bond re-check worker** (`core/pending_bond_recheck.py`, Brendan 2026-10-08). A blank, not-final `"0"`, or no-bond / not-set bond on an in-custody booking usually means the bond is still pending. The worker re-reads those bookings daily on days 1-3 after booking (at least 20 h apart), then weekly while the person is in custody. Day 0 is left to the regular scrape and the first-appearance watcher; a booking with no usable date is never guessed at.
- **Stops** when a real bond is published (positive, or a `0` the parser marks as published in `extra.bond_published`, e.g. Hernando ROR), the person is released, or a sentencing status shows up (status, bond type or charges). A `0` the parser can't vouch for stays pending. The stop is decided from the doc as persisted, so a bond the writer held back (e.g. published with no charges) keeps the booking on cadence. A fetch that returns nothing or raises writes nothing, is never treated as released and never stops the re-check (a `None` can be an outage, not just a missing booking); the outcome and a `no_result_streak` are recorded, and a county where every re-check in a run comes back empty logs a warning.
- **Alerts:** a newly published bond sends the existing `notify_bond_set` alert, plus `notify_hot_lead` when the re-scored record is Hot with a bond of at least $2,500 (same rule as a scrape run).
- **Targets:** stored `arrests` docs in custody, with a source booking key, a pending bond and no staff bond edit, in counties whose scraper is registered, not `fail_closed`, `SOURCE_CONTRACT_VALIDATED`, not auto-disabled, not relay-only (unless run on the relay), and opted in with `fetch_bond_recheck(booking_id, detail_url)`. Opted in: Hernando (new hook on the existing `JailSearchDetails.aspx?BookNo=` detail path and parser) and Indian River (the existing custody-recheck single fetch). Lee and Collier are not opted in because their single-booking paths use stealth / TLS impersonation / a proxy.
- **Writes** go only through `MongoWriter.write_records`, so the charges/bond pair rule and staff-edit protections apply. Fields the detail page does not return (name, DOB, booking date, lead score, ...) are filled from the stored doc first, so a detail-only refresh never blanks them. Unknown bond stays `""`; no bond is invented.
- **State** per booking (`last_checked_at`, `check_count`, `no_result_streak`, `stop_reason`, `last_outcome`) lives in a new global `bond_rechecks` collection (classified in `dashboard/tenancy/constants.py`), so arrests docs and staff edits are never touched by the bookkeeping.
- **Caps and pacing:** global `PENDING_BOND_RECHECK_MAX_PER_RUN` (default 60) and per county the smaller of `PENDING_BOND_RECHECK_PER_COUNTY` (default 25) and the county module's `MAX_DETAILS_PER_RUN` / `MAX_DETAILS`. Due bookings over a cap are skipped and picked up by a later run (never-checked first). The pause between fetches is the slower of the county's `REQUEST_PAUSE_S` and `PENDING_BOND_RECHECK_PAUSE_S` (default 1 s).
- **Scheduling:** `main.py` registers `pending_bond_recheck` on the existing APScheduler every `PENDING_BOND_RECHECK_INTERVAL_HOURS` (default 6), first run 15 min after start, one instance at a time. Kill switch: `PENDING_BOND_RECHECK_ENABLED=0`. No deploy workflow change.
- Logs carry county labels, booking keys, field names and counts only, never person data.

### Tests
- `tests/test_pending_bond_recheck.py` (added to the `ci.yml` list): cadence math, pending detection, stop conditions (published, final zero, released, sentenced), stop from the persisted doc, bond-set / hot-lead alerts, no-result and fetch errors never stop or write, county-wide no-result warning, target selection (staff bond, no key, not in custody), fail_closed / relay-only / unvalidated / auto-disabled / no-path exclusion, global and per-county caps with catch-up, pacing, kill switch, writes through MongoWriter without blanking stored fields, no names in logs, the Hernando hook (existing detail URL, `$0.00` unknown, ROR final, drift / unreadable / no grid / HTTP error return `None`, non-source key makes no request), job registration, and collection classification. Synthetic data only. `tests/test_tenant_scope.py` counts the new global collection (120 known / 13 global).

## [Unreleased] — 2026-10-08 (Indian River charge headers + Bond-row guard)

### Fixed
- **Indian River charges.** `parse_detail` collected every `card-header` after the Charges heading, including footer cards further down the page. It now reads only `card-header`s inside charge cards in the Charges section and stops at the next page heading (live: Visitation / Employee Services), so footer cards are never read as charges.
- **Missing Bond row.** A booking-details page with no Bond label is now skipped on scrape, and `_fetch_single_booking` (custody recheck) returns `None` for it, so a stored bond is never overwritten with `""`. A recheck `None` is recorded as a `source_found: False` note only (status, bond and charges unchanged). The run raises `IndianRiverContractError` if no fetched page has a Bond row (label drift), and logs how many were skipped otherwise. An unrecognised Bond value still yields an unknown bond (`""`), and `No Bond` still sets `Bond_Type="NO BOND"` with an empty amount. No bond is ever invented.

### Tests
- `tests/test_fl_indian_river_booking_search.py` (already in the `ci.yml` list): charge headers stop at the next section, a scrape skips a detail with no Bond row, the recheck returns `None` for one, and the run-level mix is updated. The new cases fail on main without the fix.

## [Unreleased] — 2026-10-08 (Hernando detail cap)

### Changed
- **Hernando detail fetches are capped per run** (`MAX_DETAILS_PER_RUN = 200`), in addition to the existing 0.4 s pause before every `JailSearchDetails` GET. A live 7-day window holds about 82 bookings, so the cap is headroom. Rows past it are skipped (not written, so nothing stored is blanked) and are picked up on a later run.
- Tests: `tests/test_fl_hernando_detail_pacing.py`.

## [Unreleased] — 2026-10-08 (writer keeps stored charges/bond over empty scrapes)

### Fixed
- **`MongoWriter.write_records` never blanks stored charges or bond.** The upsert `$set`s the whole doc, so a run that emitted empty `charges` or bond (Orange or Okaloosa with a source `charges: []`, or any missed detail) overwrote the stored values. Now `keep_stored_source_values` makes one read per (state, county), for only the bookings with an empty side. Charges and bond are one pair: if either scraped side is empty while the stored side has a value (non-empty charges, or a positive bond), the whole stored pair (`charges`, `charge_details`, `bond_amount`, `bond_amount_raw`, `bond_type`) is kept, so a doc never mixes old charges with a new blank bond or the reverse. Any published value, including a real `"0"`, still replaces the stored pair. A stored zero bond is not protected, because most historic scraped `"0"` values were invented for unpublished bonds. A failed read raises instead of writing blind. A stored side with nothing to protect (empty charges, or a missing or zero bond) holds nothing back, and the incoming values are written. Each skip is logged with only the booking key and field names, never person names. The log gives `reason=partial_pair` when the other incoming side was published and is held back (for the bond re-check worker), or `reason=empty_pair` when both incoming sides were empty. Staff-edit protection is unchanged and runs after this.
- Tests: `tests/test_mongo_writer_keeps_stored_values.py`.

## [Unreleased] — 2026-10-08 (Glades plain requests via the shared SmartWEB helper)

### Changed
- **Glades (FL) drops curl_cffi impersonation.** `scrapers/counties/glades.py` now reads the SmartWEB JAIL View through the shared plain-`requests` `scrapers/fl_smartweb.py` helper (booking-date window of 365 days + Current Inmates Only, then AddMoreResults). Live 2026-10-08: plain GET 200, no challenge, 28/28 current cards keyed on the source `GCSO<YY>JBN<NNNNNN>`, 28 with charges and booking date, 10 positive bonds, 18 unknown, none "0". The bond rules are unchanged from #139: a printed charge `$0.00` is a real 0, a card-level `$0.00` stays unknown, and any NO BOND charge makes the total unknown.

### Tests
- `tests/test_glades_no_impersonation_path.py` (added to the `ci.yml` list). The shared card-boundary fix this branch carried is dropped in favour of main's version from #150.

## [Unreleased] — 2026-10-08 (SmartWEB bond bleed: card text bound to its own card)

### Fixed
- **SmartWEB JAIL View (FL shared helper `scrapers/fl_smartweb.py`):** the card text walk read up to 15 following table rows, past the next inmate's photo row. A card with no charge grid (and no money on its own `Bond Amount:` label) fell back to the next card's `Bond Amount:`, so that booking was written with someone else's bond. The card is now the photo row plus following rows up to the next `bookno=` photo (`_card_rows`), and the header, card-level bond and charge grid all read only those rows. A card with no published bond stays `""`. Folds in the earlier unmerged branch `fix/smartweb-bound-card-bond` (88ab5e5). Affects every county on the helper: Bradford, Dixie, Escambia, Gilchrist, Hamilton, Madison, Putnam, Santa Rosa, Sumter, Taylor (and Glades once it moves onto the helper); stored rows already written with a bled bond need a Leads Ops correction (read-only key list prepared separately, no data changed here).

### Tests
- `tests/test_fl_smartweb_unknown_bond.py` (already in the `ci.yml` list): empty card next to a rich card stays `""`; card-level `$0.00` stays unknown when the next card is positive; a `NO BOND` card with no charges does not take the next card's `$15,000`. The first and third fail on main; the `$0.00` one is a guard that already passes.

## [Unreleased] — 2026-10-08 (Collier/Glades bond cleanup prep, NOT RUN)

### Added
- **`scripts/collier_glades_bad_bond_count.py`.** A read-only count of Collier and Glades rows whose stored bond the source never published. Collier: every non-empty bond, split into `"0"` and positive values taken from charge text. Glades: `"0"` / `"0.00"`, with positive values counted as unattributable (stored rows keep no per-charge bonds, so a next-card figure cannot be traced). Staff-provenance rows and rows scraped after the #139 deploy are skipped. It prints counts only and needs `MONGODB_URI`. `--print-filter` prints the affected-rows filter used by the plan.
- **`docs/ops/COLLIER_GLADES_BOND_CLEANUP_PLAN.md`** (NOT RUN, awaiting Brendan's OK). The plan: count, `mongoexport` backup, blank to `""` while keeping the old values in `bond_cleanup_2026_10`, skip `staff_edits` rows, verify the counts, and a rollback.

## [Unreleased] — 2026-10-08 (Hendry fail closed: person id only)

### Fixed
- **Hendry (FL) fail closed.** The public MyOCV `inmates.json` identifies rows only by `inmateID` = `HCSO<YY>MNI<NNNNNN>`, a Master Name Index person id, not a booking number. Its year runs 00-26 whatever the booked year is, so a re-booking collides with the person's old row. CoS approved on 2026-10-08. `hendry.py` is now `SOURCE_CONTRACT_VALIDATED=False` with no fetch, Health is `fail_closed`, the evidence row and a `hold` row are recorded, and the matrix, `FL_67_STATUS` and `COUNTY_REGISTRY` are updated. Rows already stored under MNI keys are not touched; any cleanup waits on Brendan. Hendry also drops out of the sellable lead-subscription seed, and with #133 out of the default lead list (picking it by name still shows its rows).

## [Unreleased] — 2026-10-08 (Collier and Glades publish-only bonds)

### Fixed
- **Collier bond.** The daily report publishes no bond amount, but `collier.py` added `$` figures from offense text into the bond (for example "GRAND THEFT PROPERTY VALUE $750-$5K" became a $750 bond; 2 of 7 live rows on 2026-10-08) and wrote `"0"` for the rest. A bond now counts only when this person's own `lblBondAmount` / `lblBondSummary` span prints a `$` figure. Unknown bond is `""`. Bond spans are read by the person's own `gvReport_ctlNN_ReportUC_` id, so a neighbour's span is never used. With no id prefix, no bond span is read and the bond is `""`.
- **Glades bond.** `glades.py` read the first "Bond...: <number>" in a 15-row window that ran into the next inmates, so a "NO BOND" card took the next card's figure and a card with $245,000 in charge bonds was saved as `0.00`. The bond now comes only from this card's own charge grid. Any "NO BOND" charge (a hold) or an unreadable bond cell makes the total `""`. Otherwise the printed figures are summed, and a printed charge `$0.00` is a real `"0"`. With no charge grid, the card's own "Bond Amount:" counts only when positive: the card prints `$0.00` there even when its charges publish $15,000 to $245,000 (live check, 2026-10-08), so that `$0.00` stays `""`.
- The Collier and Glades write smokes in `docs/recon/smoke_evidence.json` (#138) are on hold until this merges and deploys.

### Docs
- **Glades $0.00 evidence** (`docs/recon/FL_GLADES_BOND_ZERO_2026-10-08.md`, matrix + `county_source_contract_evidence.json`): live 2026-10-08, 20 cards, counts only. Card-level Bond Amount was NO BOND on 14 (all with NO BOND charges) and $0.00 on 6 (all with positive charge bonds, $15k–$245k); never a positive card figure; charge-level $0.00 once, beside a positive charge. CoS: card-level $0.00 → `""`; charge-level $0.00 stays `0`.

## [Unreleased] — 2026-10-08 (fail-closed counties out of the default lead list)

### Fixed
- **Default lead views.** A county whose source contract is `fail_closed` in `SCRAPER_SOURCE_STATES` (Sarasota, Alachua, Hardee, St. Johns, Lee SC and the rest) no longer shows in the default `/api/leads` list, its CSV export, the bond-ready queue (`/api/ops/defendants`, Command Center), the per-state cards and strip, or the Write Book, SWFL and Florida presets. The rule is generic (`dashboard/services/source_state_filter.py`); there is no Sarasota special case. Rows are not deleted. Staff still see them by picking the county in the county filter or passing `include_fail_closed=true`. `WRITE_ELIGIBLE_COUNTIES`, which gates where the agency may write paper, is unchanged; only the preset list sent to the dashboard drops fail-closed counties. The lead-subscription seed already skipped fail-closed counties at runtime and now has a test.
- **Presets load the fail_closed list first.** The SWFL, Florida and Write Book presets (Lead Explorer and Defendants) now load `/api/leads/fail-closed-counties` before seeding the county filter, so opening Defendants first no longer sends Sarasota or Hardee by name. Naming `Sarasota County (FL)` is now an opt-in like `Sarasota (FL)`.

## [Unreleased] — 2026-10-08 (home counties out of recon_only)

### Changed
- **Home counties source checks.** Lee, Collier and Glades now show as `candidate_productive` in the recon matrix. Each was checked live from the box on 2026-10-08 with plain HTTPS: Lee has a 7-digit and Collier a 12-digit public booking number, and Glades has `GCSO<YY>JBN<6>` booking numbers. Health is unchanged, so none of them is `verified_public` before a Leads Ops write smoke. DeSoto stays `recon_only`: its DCN `bid` is the jail site's internal record id, not a booking number. Hendry stays `recon_only` because `inmateID` is a person ID (MNI). Charlotte and Manatee stay `recon_only`; the box still gets a Cloudflare 403 (8:07 AM ET). The Collier and Glades write smokes are on hold until the bond fix for those two scrapers (#139) merges.

### Added
- **Smoke and relay evidence slot.** `docs/recon/smoke_evidence.json` holds dated Leads Ops requests and results: Lee, Collier and Glades write smokes, Charlotte and Manatee relay read and relay write. The matrix builder refuses a result with no run date, commit, egress or method, a write with no Mongo writer result (a `prod_mongo_aggregate` write instead needs rows >= 1 in a window of 48 hours or less, with no blank or duplicate booking numbers), a relay row that did not run from the residential relay, a relay read with no live header set, a passed write on a `fail_closed` county, and a listed `verified_public` county with no passed write. The matrix shows the slot as a new table.
- **`scripts/smoke_evidence_check.py`.** A read-only Mongo aggregate for one county: key shapes, duplicates, bond buckets (empty, zero, positive), charges, dates and status. It prints no names or other PII.
- **Relay header set.** The Revize walk meta for Charlotte and Manatee now carries the page-1 column names so relay evidence can show the live table shape.
- `docs/recon/FL_HOME_COUNTIES_SOURCE_CONTRACT_2026-10-08.md` with per-county results and the Leads Ops handoff.

## [Unreleased] — 2026-10-08 (Hernando real custody status and per-case bonds)

### Fixed
- **Hernando released bookings were written "In Custody".** The search includes released bookings, so every keyed row is now enriched from its `JailSearchDetails.aspx?BookNo=` page.
  - `Release Date/Time: -` → In Custody. A date → Released, with `Release_Date`. Anything else is unknown: the booking is skipped, never defaulted to In Custody.
  - Charges, court case numbers and per-charge bonds now come from the detail page (`extra.charge_details`).
  - The total is set only when every charge publishes a positive amount. `$0.00` is the jail's "no bond set" placeholder (live: 29 of 30 all-$0.00 bookings were still in custody, on VOP and hold charges), so it is unknown. A `$0.00` charge marked ROR is a real $0.
  - A detail fetch failure or a drifted detail page skips that booking, so nothing blank is written over stored data. The run raises when every detail fetch fails, when no detail page is usable, or when no page in the run has a charge grid. Detail requests are paced (0.4 s) and use plain requests.
  - A row whose roster Offenses cell is blank and whose detail page has no charge grid is skipped, instead of `$set`ting blank charges over stored ones.
- Tests: `tests/test_fl_hernando_detail_status.py`.

## [Unreleased] — 2026-10-08 (Pinellas unknown bond)

### Fixed
- **Pinellas (FL):** an unread charge-report modal, a modal with no `Bond Assessed`, or any blank or non-numeric charge bond (`NO BOND`, `HOLD`) was written as a $0 bond. Now the booking total is `""` (unknown) unless every charge publishes an amount. Real published `$0.00` values are kept: 33 of 82 cells in the 2026-10-06/07 live check were `$0.00`, so they stay `"0"`, and old Pinellas `"0"` rows still hydrate as a known $0. Live re-check (2026-10-07, 25 bookings): 13 positive, 10 published $0, 2 unknown. A booking whose charge-report modal did not render is now skipped for the run instead of being written roster-only, which would `$set` a blank bond and abbreviated charges over stored values. The run raises if every modal fails or every date search fails. Details in `docs/recon/FL_PINELLAS_BOND_2026-10-08.md`.

## [Unreleased] — 2026-10-08 (SmartWEB unknown bond stays empty)

### Fixed
- **SmartWEB JAIL View bond** (`scrapers/fl_smartweb.py`). This covers Escambia, Santa Rosa, Putnam, Sumter, Bradford, Dixie, Taylor, Gilchrist, Hamilton and Madison.
  - Each charge row's bond cell is now a published amount or unknown. NO BOND, HOLD, blank and non-money text were read as `0.0`; they are now unknown.
  - The booking total is set only when every charge row publishes an amount. A real published `$0.00` is kept, both alone (`"0"`) and in a sum. Otherwise the total is `""`; before, it was a partial sum or an invented `"0"`.
  - The card-level `Bond Amount:` is used only when the card has no charge rows, and only when it is positive. A card-level `$0.00` is the JAIL View default (live: bookings with no charges entered yet), so it stays unknown.
  - A run in which no booking has charges raises instead of `$set`ting blank charges over stored rows.
  - These counties publish real `$0.00`, so they are **not** added to `NO_BOND_ROSTER_COUNTIES`.
- Tests: `tests/test_fl_smartweb_unknown_bond.py`.

## [Unreleased] — 2026-10-08 (Palmetto application header placement)

### Changed
- **Palmetto application.** The header DEFENDANT line (`app_defendant_name`) is `468, 0, 138, 12.87` with no preferences, so it auto-sizes to 7pt and the baseline stays clear of the underline. POWER NO. (`app_power_number`) is `466, 27.2, 140, 14` with `valign: bottom` and no locked font size, so the 14pt box auto-sizes to 11pt. Bond No. (`app_bond_no`) keeps its box and sets the same `valign: bottom`, because both boxes are the `poa_number` field and DocuSeal stores preferences once per field. CASE NO. (`app_case_number`) is `458, 42, 148, 11.9` with `valign: bottom` and no locked font size, so the box stays under 13.98pt and auto-sizes to 7pt. An 11pt box would cross into POWER NO. `app_def_name`, the AGENT line, and the indemnity case number are unchanged. Templates 1 and 5 are not changed by this commit.

## [Unreleased] — 2026-10-08 (Hernando unknown bond)

### Fixed
- **Hernando (FL):** the JailSearch results grid publishes no bond, yet every row was written with `Bond_Amount="0"`. Now it is `""` (unknown), and old Hernando `"0"` rows hydrate as unknown (`NO_BOND_ROSTER_COUNTIES`). Rows without a source `HCSO<YY>JBN<NNNNNN>` booking number are skipped instead of being keyed on the name. A response without the results table, or with no keyed rows, raises instead of returning an empty success. The scraper uses plain `requests` (curl_cffi impersonation retired). Live 7-day read: 82/82 rows with source keys, 81 with offenses, 0 bonds (`docs/recon/FL_HERNANDO_BOND_2026-10-08.md`).

## [Unreleased] — 2026-10-08 (Indian River FL booking search)

### Fixed
- **Indian River (FL):** rows were keyed on the `/booking-details/<id>` **portal id**, not the booking number, had no booking date, and wrote bond `0` when none was shown. The scraper now uses the IRCSO site's own booking-date search (form POST with its `_token`, then `?page=N`) for the last 7 days. It reads each booking's detail `Booking Info`: the source `Booking Number` (`YYYY-NNNNNNNN`), a Booking Date that must equal the searched date, Arrest Date, Agency, Case Number, Bond (`$amount`; `No Bond` gives `Bond_Type=NO BOND` with the amount left empty; absent means unknown), Charges cards, and Release Date (→ Released). It uses plain `requests` with TLS verification on; curl_cffi, `verify=False` and the DrissionPage fallback are retired. `_fetch_single_booking` (custody recheck) now returns a record only when the page still shows the same source Booking Number. Legacy portal-id rows are reported as not found, and nothing is deleted. Box read smoke: 59 rows / 59 unique over 7 days, 0 dropped. Health stays `unverified` until a Leads Ops write smoke (`docs/recon/FL_INDIAN_RIVER_BOOKING_SEARCH_2026-10-08.md`). Legacy rows keyed on the portal id now get `None` from the custody recheck. That is recorded as a `source_found: False` note only, and the arrest's status, bond, charges and the record itself are unchanged (pinned by a test). Codex follow-up: a first results page with no result ids is accepted only when it carries the site's "No results found" text, and result links without `inmate-list` cards raise, so a changed or maintenance page is never read as "no bookings". A detail request failure now raises (BaseScraper retry and alert) instead of dropping the booking. Read smoke at 08:35 EDT: 60/60 rows, 15 with a bond, 15 No Bond, 23 released, 50 s. Shape guards (CoS): a booking-details page without the `Booking Info` table or the `Charges` heading raises `IndianRiverContractError`, and the run raises if no record in it has charges or a recognized `Bond` value (`$amount` / `No Bond`; `extra_data.bond_published`). A renamed heading, card class or Bond label can therefore never `$set` blank charges or bond over stored values. Live read at 08:50 EDT: 60 rows, 59 with charges, 30 with a recognized bond.

## [Unreleased] — 2026-10-08 (Okaloosa FL Inmate Locator API)

### Fixed
- **Okaloosa (FL):** rows were saved with no booking date, because the legacy `Default.aspx` grid publishes none and was parsed by walking flattened cells. The scraper now uses the official Inmate Locator's public JSON API with plain `requests`. The roster comes from `/api/Inmates/search`, paged to the source `total` (it raises on a short walk or duplicate keys) and keyed on the source 10-digit `bookingNo`, with `custodyDate` as the booking timestamp. The bond is the sum of the detail `bailAmt` only when every charge publishes one (a published 0 counts). If any charge is blank, which can mean a hold, the total is unknown (`""`). The roster `totalBondAmt` is never used, because it is only the sum of the published charges (on 2026-10-08, 9 of 60 sampled bookings mixed a blank charge with a positive total), so bookings without a detail (outside the window) have an unknown bond. Charges, statute, degree and per-charge bond come from `/api/Inmates/<bookingNo>` for the last 7 days. Only status `1` (in custody) is emitted. Box read smoke: 781 rows / 781 unique, booking date on all, 11 s. Health stays `unverified` until a Leads Ops write smoke (`docs/recon/FL_OKALOOSA_API_2026-10-08.md`). Codex follow-up: only in-custody bookings from the last 7 days that have a fetched detail are emitted, so an older booking is never rewritten with blank charges, case or bond. A detail request failure raises (BaseScraper retry and alert), and a detail naming another booking skips that booking (if every detail does, the run raises). `Bond_Type` joins the distinct published `bailType` values (for example `CASH`). A `bailAmt` of 0 is read as unpublished (the source uses null, 82 of 82 sampled, and the roster's 0 means none). Paced read smoke at 08:33 EDT: 70/70 rows, all with charges, 15 complete bonds, 55 unknown, 24 `CASH`, 11 s. Shape drift in a detail now raises `OkaloosaContractError` instead of blanking every booking's charges: a missing or non-list `charges`, or a charge row that is not an object with `chargeDesc`/`charge`/`bailAmt`/`bailType` (all 71 live rows had those keys). An explicit empty `charges` list is still accepted.

## [Unreleased] — 2026-10-08 (Orange FL BestJail contract)

### Fixed
- **Orange (FL):** the BestJail scraper timed out (it fetched details and charges for all ~2,400 current-year inmates). It also wrote `$0.00` when no bond was published and stored the age (`BIRTH`) as the DOB. It now uses plain `requests` (curl_cffi impersonation retired) on the county's public JSON endpoints: a 26-letter roster (any failed letter raises), deduped on the source 8-digit `bookingNumber` (the roster repeats a booking once per alias). It walks the newest bookings first and stops after the 7-day window. The booking's total bond is the sum of `BondAmount` only when every charge publishes an amount (a published `0.00` counts). If any charge cell is blank or unparsed, which can mean a hold, the total is empty, never a partial sum. Per-charge known amounts stay in `charge_details`. Charges come with per-charge `charge_details`, and the age goes to `Age_At_Arrest`. Box read smoke: 303 rows / 303 unique in 37 s. Codex follow-up: a successful `getCharges` response with a changed shape (not a list, or a row without `Charge`/`BondAmount`) now raises `OrangeContractError` instead of blanking known charges and bonds. A failed per-booking `getCharges` fetch skips that booking for the run, so its stored charges and bond are never overwritten with blanks (the writer `$set`s every field). The run raises only if every charges fetch fails. Roster calls are paced 0.5 s apart and detail/charges calls 0.25 s apart (paced read smoke: 302/302 rows in 189 s). Health stays `unverified` until a Leads Ops write smoke (`docs/recon/FL_ORANGE_BESTJAIL_2026-10-08.md`).

## [Unreleased] — 2026-10-08 (Palmetto agent license boxes)

### Added
- **Palmetto application and indemnity.** Each AGENT line keeps `agent_name` and adds `agent_license` on the same row, filled from that same `BOND_AGENTS` pair. The boxes are the template 6 placement verified at 08:27 ET (`AGENT_LINE_BOXES`). The application name and license set `valign: bottom` and `font_size: 11`. Both license boxes set `align: right`. An omitted `preferences` dict leaves the field unchanged. Templates 1 and 5 are not changed by this commit.

## [Unreleased] — 2026-10-08 (staff test-case Write Bond smoke)

### Added
- **Staff test-case mode for Write Bond finalize** (`POST /api/paperwork/packet/finalize`). Off unless `STAFF_TEST_CASE_MODE=1` and the request sets `test_case` true, and only for a PIN admin/staff session, a dashboard PIN header, or a machine token. A test booking and case must be prefixed `TEST-`, and the packet id `PKT-TEST-`. Those rows are stored with `is_test`. A real booking or a real arrest cannot be flagged as a test. Without the flag, finalize is unchanged.
- **No customer contact and no inventory draw.** Every DocuSeal submitter email is `admin@shamrockbailbonds.biz`. Phones are removed. `send_email` and `send_sms` are false. Initial DocuSeal link delivery, SwipeSimple, and other customer notifications are skipped. The power is a fake `TEST-` number. Inventory is not read, reserved, or consumed.
- **Test audit tags.** Finalize audit rows and DocuSeal webhook audit rows for a `PKT-TEST-` or `is_test` packet include `is_test`, `test_case`, and the `PKT-TEST-` packet id. Completion side effects (Drive, payment link, share invoice, court sync, Slack) are skipped for those packets. Bordereau, the daily ledger, and dashboard counts do not read these packet or audit rows today; filtering every reader is a follow-up. See `docs/runbooks/STAFF_TEST_CASE_WRITE_BOND.md`.

## [Unreleased] — 2026-10-08 (Miami-Dade unknown bond, fail loud)

### Fixed
- **Miami-Dade (FL):** the ArcGIS jail-bookings layer has no bond field, but the scraper wrote `Bond_Amount="0"` on every row, so Write Bond showed $0. It also wrote `UNKNOWN CHARGE` when no charge was listed. Now the bond is `""` (unknown, `bond_published: False`) and the charge is empty. `NO_BOND_ROSTER_COUNTIES` includes Miami-Dade, so legacy docs with a scraped `"0"` hydrate as unknown, and a staff amount still wins. The fetch uses plain `requests` (curl_cffi impersonation retired). It pages to the server's `returnCountOnly` total and raises `MiamiDadeContractError` on an HTTP or ArcGIS error, field drift, a repeated ObjectId or a short walk. Before, it logged and returned a truncated batch. Box read smoke on 2026-10-08: 360/360 rows (Oct 5–7), 353 with charges, 0 bonds, 3.7 s. The matrix stays `recon_only` and Health stays `unverified`: the `GlobalID` key is not a source booking number, and it is unproven whether it survives the layer's daily overwrite (`docs/recon/FL_MIAMI_DADE_ARCGIS_2026-10-08.md`).

## [Unreleased] — 2026-10-08 (SwipeSimple locked amount from the BondCase)

### Fixed
- **Locked SwipeSimple invoice amount.** `create_locked_invoice` and `dispatch_invoice` take the premium from one resolver, `resolve_locked_premium`. Order: the staff-confirmed trio (`premium_confirmed_amount/_at/_by`), then `premium_cents` from Write Bond / Record Bond, then the older dollar fields. No invoice is created, and SwipeSimple is not called, when the premium is missing, `$0`, negative, not a number, has fractions of a cent (the stored value is no longer rounded), or when two premium fields disagree. Each case returns its own reason code. The 10%-of-bond figure that intake promote writes is now flagged `premium_is_estimate` and is never invoiced (`premium_estimate_unconfirmed`). Bonds promoted before this change, identified by `source: intake_promotion`, are blocked the same way until staff enter the premium in Write Bond.
- **Indemnitor "generate payment link".** The endpoint no longer works out 10% of the bond, no longer builds a `shamrockbailbonds.biz/payment?amount=` URL, and no longer writes `payment_link` onto the bond. It returns the same link as every other source: the bond's own staged SwipeSimple invoice (locked premium) if there is one, otherwise the per-source SwipeSimple link with no amount. A `shamrockbailbonds.biz/payment` link already saved on a bond is not treated as the case's invoice link.
- **Client portal pay link.** If the bond already has a staged SwipeSimple invoice, the portal shows that invoice.
- **Staff "send SwipeSimple link".** When the bond has a staged invoice, the text and email quote the locked premium. If staff type a different amount, nothing is sent (`amount_mismatch_locked_invoice`). The static-link behavior for bonds without an invoice is unchanged.

### Added
- `tests/test_swipesimple_locked_amount_e2e.py` (added to CI). For every lead source (website/Wix indemnitor, Telegram bot and mini-app, walk-in or manual entry, scraper, ID scan, kiosk, Shannon, SMS, and the DocuSeal completed hook), it proves that the invoice amount in cents equals the BondCase premium, that the reference is the exact booking #, that only one create is made per bond, that the invoice is staged only, and that nothing is sent without `SWIPESIMPLE_DISPATCH_LIVE`. It also covers every way the path fails closed. All of it runs offline against a mocked SwipeSimple.

## [Unreleased] — 2026-10-08 (FL matrix/Health parity + FL 67 status)

### Fixed
- **Nassau (FL) fail closed.** Nassau is an owner hold, but Health showed `unverified` and the matrix `recon_only`, while the module still ran every 120 min with `verify=False` and curl_cffi impersonation and keyed every row on the `Booking History` heading (`History`). Re-checked 2026-10-08: the portal still sends only its leaf certificate (GoDaddy G2 intermediate missing). `nassau.py` is now `SOURCE_CONTRACT_VALIDATED=False` with no source fetch, Health `fail_closed`, evidence + live-evidence hold row added, matrix regenerated and Nassau added to the drift-test `HOLD_LABELS`. Prod rows keyed `History` need a Leads Ops cleanup; nothing was deleted.

### Docs
- **`docs/recon/FL_67_STATUS_2026-10-08.md`:** one status for each of the 67 FL counties (4 `verified_public`, 40 unverified awaiting Leads Ops smoke with source PR, 17 `fail_closed`, 6 no source), ranked by Census 2024 population, with the matrix-vs-Health parity findings, today's live Sarasota/Manatee/Charlotte checks (the Sarasota listing root is now Cloudflare-challenged too), the relay cadence gap (Leads Ops must schedule `python main.py --relay-only`), rule conflicts in older modules, and the next-PR queue. `tests/test_fl_67_status.py` (in CI) keeps the table consistent with Health.

## [Unreleased] — 2026-10-08 (name without license falls back)

### Fixed
- **Palmetto appearance bonds.** A name that is not in `BOND_AGENTS` and has no license is not printed with a blank license. Resolution continues to the signed-in sub-agent, then the house pair (Brendan O'Neal / P139768). A short label such as Kayla L on Kayla Lukesic's session prints Kayla Lukesic / G356764, and the same label on a PIN-admin or machine path prints the house pair. A non-registry name is kept only when a non-registry license is also present. DocuSeal prefill, the bondsman submitter, the appearance bond, the print route, and the packet forms use that same pair. OSI appearance bonds are unchanged.

## [Unreleased] — 2026-10-08 (license-only agent pair)

### Fixed
- **Palmetto appearance bonds.** A license with no name prints that `BOND_AGENTS` holder on the appearance bond, the print route, and the packet forms. `G356764` is Kayla Lukesic and `W214323` is Jason Taylor. An unregistered license with no usable name is dropped, and the signed-in sub-agent or the house pair (Brendan O'Neal / P139768) is printed, including on DocuSeal. A filtered label such as Shamrock Bail Bonds or Master Admin is skipped, and the next name field is used, so Kayla Lukesic on `agent_name` is kept when `writing_agent_name` is the business label. OSI appearance bonds are unchanged.

## [Unreleased] — 2026-10-08 (writing agent pair)

### Fixed
- **DocuSeal packets.** Write Bond finalize, push to DocuSeal, and Shannon voice no longer send a blank agent. The bondsman name and license are one pair: the explicit writing agent when that name or license is a `BOND_AGENTS` entry, otherwise the signed-in sub-agent's own entry, otherwise the house row (Brendan O'Neal / P139768). `BOND_AGENT_NAME` and `BOND_AGENT_LICENSE` override the house row only when both are set. A filtered label such as Master Admin or Shamrock Bail Bonds is not printed. The template sample `Brendan ONeal` is not used. A name that is not in `BOND_AGENTS` does not keep a registered license: that license's own row is printed (a typo of Kayla with Jason's license prints Jason Taylor / W214323). An unregistered license can still keep the name on the record. Palmetto appearance bonds no longer print P139768 under a different name; OSI appearance bonds are unchanged.

## [Unreleased] — 2026-10-08 (Intake upsert keeps lifecycle fields)

### Fixed
- Repeat `POST /api/intake/submit` still updates identity fields. `status`, `created_at`, match fields, `paperwork_packet_id`, `paperwork_status`, `surety_id`, and `surety_unrecognized` are written with `$setOnInsert`, so a second save cannot revert a promoted or linked intake. Indemnitor and defendant sections are dotted paths (`indemnitor.email`, `defendant.charges`). Only a non-empty value is `$set`, so a thinner later submit cannot erase an email, address, date of birth, license, employer, reference, charge, or bond stored earlier. A new non-empty value still updates, and the first insert still stores the full document, including blanks. The same split is used by the Wix webhook normalizer.

## [Unreleased] — 2026-10-08 (OSI local stitch positions)

### Fixed
- **OSI local one-PDF stitch:** the application, promissory note, disclosure, surety terms, collateral receipt, and indemnity agreement place each value in a measured blank. The promissory note Defendant's Name cell receives the defendant. A form with no blank for a value is left empty. The stamp does not cover body text, the agent block, or print raw `{{ }}` tags.

## [Unreleased] — 2026-10-07 (Palmetto packet fields)

### Fixed
- **Palmetto appearance bond:** the writer now uses the blank's real widget names. Charge line 1 goes to `chargestField1`, the written premium goes to `writtenPremiumAmountField`, and both `AgentField` lines get the writing agent already on the bond or session. An empty agent clears the baked-in sample `Brendan ONeal`. The published Palmetto v1 recipe (`build_palmetto_field_values` / `fill_published_appearance`) uses those same keys.
- **Palmetto application, indemnity, collateral receipt, and bail bond information sheet:** AcroForm widgets were added on the measured blanks and filled from the same sources OSI prefill uses. Disclosure, a separate premium receipt, check-in, and a Palmetto mortgage blank are not in the carrier PDFs and were not invented.
- **Form 704 (template 5 document `surety-terms-palmetto`):** the spec name is `bail-bond-information-sheet-palmetto`. Defendant name, two power-of-attorney lines (`poa_1`, `poa_2`), both SIGN lines, and the unlabeled line under the right SIGN sit on the measured rules. OSI is unchanged; the repo has no OSI Form 704.
- **DocuSeal apply:** a field update keeps every area on documents the spec does not cover. A text field that also has areas on a covered document is split: the uncovered areas stay on the original field (same uuid, name, and role) and the covered areas are replaced. Signature, initials, and date-signed boxes are copied from live template 5 (same uuid, role, and area), including when they also sit on a covered document. `today_date` is still the prefilled execution date. `SIGNATURE_GEOMETRY_EXCEPTIONS` is empty: no signature box is moved or dropped. Rebuilt text and date boxes stay on the live bondsman submitter (`ROLE_CHANGES` is empty). Covered text, date, and number boxes keep the live template 5 names `prefill_values_from_bond` already sends (`defendant_name`, `poa_number`, `numeric_full_bond_amount`, and the rest). A live synonym the prefill does not send is renamed to that prefill key. Boxes with no source (social password, contacted-by, and the other blank-by-design names) stay empty. The indemnity WHEREAS, notary, and application premium boxes are sized to the line. On the collateral receipt the Receipt Date prefill is not stacked on the live defendant date, and the Received By name and In Trust for name are not placed on the signature or the palm logo. Dry-run (`--live`) lists fields added, moved, removed, and kept per document. `--clone` copies template 5 and writes the merge onto the copy. `DOCUSEAL_URL` is the origin `https://sign.shamrockbailbonds.biz`; the script appends `/api`. The committed spec JSON is regenerated from this placement. A new field is stored with a fresh uuid; a field uuid that already exists is left as it is. Every area cites a document uuid on the template being written, including a clone whose documents have new uuids. The OSI one-PDF stitch is unchanged from main.

## [Unreleased] — 2026-10-07 (Telegram and Shannon intake tags)

### Added
- `POST /api/intake/submit` keeps `telegram_miniapp` and `shannon_voice` as their own source tags. Older `telegram`, `telegram_mini_app`, `shannon`, and `elevenlabs_voice` values stay as they were. `shannon_voice` uses the same voice match skip as Shannon (the matcher runs from the desk, not inside the call) and the website pay-by-card link. `telegram_miniapp` still uses the Telegram pay link and still runs match-review on submit.

## [Unreleased] — 2026-10-08 (packet versions and first-appearance marker)

### Fixed
- **Start bond packet (`SAAS_MULTI_TENANT` still default off).** Each send stores a new `PKT-<bond case>-v<n>` packet and keeps the `packet_id` upsert. A second send returns 409 while a non-voided packet from this flow is sent or signed, and tells staff to void it first. A sent, signed, or voided packet is not edited.
- **First Appearance watcher.** The failure and no-change timestamp writes go through `protect_scraped_update`, so a legacy `MANUAL_CHARGE_BONDS` marker is recorded on `staff_edits` before `last_checked_mode` moves on.

## [Unreleased] — 2026-10-08 (start bond packet key)

### Fixed
- **Start bond packet (`SAAS_MULTI_TENANT` still default off).** The `paperwork_packets` upsert is keyed on `packet_id` (`idx_pkt_packet_id`), with `created_at` only in `$setOnInsert`. A signed or voided packet that shares the bond case is left in place.

## [Unreleased] — 2026-10-08 (start bond packet upsert)

### Fixed
- **Start bond packet (`SAAS_MULTI_TENANT` still default off).** The `paperwork_packets` write is one `update_one` upsert, so a second submission for the same packet updates that row instead of inserting another.

## [Unreleased] — 2026-10-08 (lead fan-out Motor retry)

### Fixed
- **Lead fan-out retry (`SAAS_MULTI_TENANT` still default off).** The cron sweep runs on the Motor database. Tenant lookup and the lead pointer write are awaited, so a due outbox row is written before it is marked delivered. The arrest writer still uses the sync helpers.

## [Unreleased] — 2026-10-08 (lead fan-out retry job)

### Fixed
- **Lead fan-out outbox (`SAAS_MULTI_TENANT` still default off).** `lead_fanout_retry` on the dashboard cron retries due `lead_fanout_outbox` rows with backoff. After five attempts a row is `dead` and is not retried. Dead letters, and an open outbox that is too deep or too old, post to `SLACK_WEBHOOK_ALERTS`. The job does nothing when the flag is off.

## [Unreleased] — 2026-10-07 (start bond packet review)

### Fixed
- **Start bond packet (`SAAS_MULTI_TENANT` still default off).** Send passes the bond's binding fields into `create_submission_for_packet`, uses the chosen surety's published template for the current agency, and refuses a power that does not match preflight. After submission it creates or updates `paperwork_packets` and reads signer URLs from `submitters[].sign_url`. The screen shows the sign and pay links. It still does not text, charge, or mark the power used.

## [Unreleased] — 2026-10-07 (lead subscription review)

### Fixed
- **Lead subscriptions (`SAAS_MULTI_TENANT` still default off).** A tenant lead write that fails after the arrest upsert is queued on `lead_fanout_outbox` (booking pointer only, no defendant name) and retried; the arrest row stays. Exclusive county assignment uses a unique `(state, county)` claim, and a duplicate-key race returns `exclusive_taken`. Subscription saves write an `audit_events` row with the actor, reason, and old and new list. The console keeps a configured `price_cents` on save.

## [Unreleased] — 2026-10-07 (Relay-only Manatee + Charlotte)

### Changed
- **Manatee + Charlotte (FL) are relay-only** (`config/relay_only.py`). The VPS/Hetzner scheduler keeps them registered but gives them no interval job. A dashboard run-now or custody-recheck trigger for either county is marked `relay_only` and is not run on the VPS. The new relay entry point `python main.py --relay-only` runs both once and exits non-zero on any failure; `python main.py <County>` still works. Ops: `docs/ops/REVIZE_RELAY_RUN.md`.
- **Charlotte (FL):** got the same cleanup as Manatee #121. The APE/Warren + office SOCKS resolver (`CHARLOTTE_EGRESS_MODE=auto`, now a config error) and the Patchright stealth launcher / stealth context are removed. Charlotte now runs stock headless Playwright with `--no-proxy-server` and proxy env vars stripped. The exit check uses `trust_env=False`; an unknown exit is refused; egress blocks fail loud with nothing written. `tests/test_charlotte_no_proxy_path.py` proves no proxy or stealth path is reachable.

### Removed
- Dead code with no users left: `cf_browser.launch_cf_browser`, `new_stealth_context`, `wait_past_cloudflare`, `_launch_sync_playwright`, `require_residential_exit`, and `socks_proxy.to_playwright_proxy`, `to_httpx_proxy`, `require_socks_or_raise`. The shared resolver (`resolve_residential_proxy`, `validate_residential_proxy`, `curl_cffi_proxies`) stays for Marion and Hillsborough. `check_exit_ip` stays.
- `docs/COUNTY_REGISTRY.md`: Manatee/Charlotte no longer list the APE/office SOCKS path.

## [Unreleased] — 2026-10-07 (Staff edits survive rescrapes)

### Fixed
- **All counties:** a staff-set bond (update-bond-amount, update-charge-bonds, update-lead-details, admin patch) and staff-edited charge rows (per-charge amounts, case numbers, POAs, added or removed charges) now survive every rescrape. One module, `core/staff_edits.py`, protects each write path that puts source data on an existing arrest: the shared MongoWriter (every county, including the SSW and SmartWEB helpers), the First Appearance watcher, the custody recheck, the Lee jail refresh, refresh-from-source, the bookmarklet merge and the confirmed-booking refresh. Source values that disagree are kept in `scraped_bond_amount` / `scraped_bond_type` / `scraped_charges` / `scraped_charge_details`. A scraped charge that staff have not seen, removed or replaced is still added. A staff-entered $0 is stored in `staff_edits.bond` and hydrates as a known $0. Existing records are read under their `bond_override` / `MANUAL_CHARGE_BONDS` flags; there is no backfill. In the Write Bond modal a blank per-charge amount stays unknown (it used to be saved as $0), and a POA the modal does not send is kept. Two related fixes. First, the custody recheck read every live field as blank, because `ArrestRecord` has no `to_dict()`, so a recheck could wipe status, bond and charges. It now compares against `to_mongo_doc()` and never writes a value the source did not publish. Second, refresh-from-source no longer writes an unparsed bond as $0. Design note: `docs/STAFF_EDITS_SURVIVE_RESCRAPE.md`.

## [Unreleased] — 2026-10-07 (surety entitlement review)

### Fixed
- **Surety checklist (`SAAS_MULTI_TENANT` still default off).** `POST /api/paperwork/generate/{intake_id}`, the paperwork preview, DocuSeal prefill and push, booking hydrate, and the appearance-bond print routes refuse a surety the agency is not enabled for before any carrier PDF is rendered. Changing the checklist writes an `audit_events` row with the actor, reason, and old and new enabled set.

## [Unreleased] — 2026-10-07 (agency billing review)

### Fixed
- **Stripe test-mode billing (`SAAS_MULTI_TENANT` still default off).** Recurring Checkout puts `tenant_id` on `subscription_data[metadata]` so later invoice and subscription events resolve the agency. One Stripe Customer is reused. County, state, usage, and any later recurring plan are added as items on that subscription instead of a second Customer or subscription. An add-on is refused while the agency is past due, suspended, or canceled. A webhook for a different subscription does not change status or MRR, and deleting it does not cancel the agency. `livemode: true` events are rejected unless `STRIPE_ALLOW_LIVEMODE=1`, which stays unset. Comps and billing transitions write an `audit_events` row with the actor, reason, and old and new state. Suspension is enforced in the BlueBubbles client on every outbound send path, including a direct `send_human_like`.

## [Unreleased] — 2026-10-07 (agency onboarding review)

### Fixed
- **Agency onboarding (`SAAS_MULTI_TENANT` still default off).** `tenants.tenant_id` and `tenants.slug` each have a unique index, and a duplicate-key error from a concurrent insert is `slug_taken`. Approve and reject are a single compare-and-set on `status: pending_approval`; a second decision returns `not_pending`. The declared owner stays `owner` when that email is also submitted as a coworker. The platform queue has Approve and Reject controls plus a rejection reason. Each decision writes an `audit_events` row with the actor, reason, and old and new state.

## [Unreleased] — 2026-10-07 (tenant host membership and backfill)

### Fixed
- **Multi-tenant foundation (`SAAS_MULTI_TENANT` still default off).** A customer host `{slug}.app.shamrockbailbonds.biz` is routing only. The request binds that agency only when the signed-in email has an active `tenant_memberships` row for that slug. A signed-in caller on a Shamrock host must be a member of the tenant that host selects. Anonymous webhook and machine calls on Shamrock hosts still bind Shamrock. Flag off does not check membership and does not change filters.
- **Backfill.** `scripts/backfill_tenant_id.py` stamps every tenant-owned collection the app opens, including `family_relationships`, `persons`, `osint_scans`, `docket_events`, and `intake_fanout_outbox`. A connected run also stamps any other present collection that is not on the global or platform allowlist. `tests/test_tenant_scope.py` fails if application code uses a collection that is neither tenant-owned nor allowlisted.
- **Startup.** POA seeding and core index creation run inside a Shamrock tenant context, so a flag-on boot does not call the tenant proxy with no context. Flag off still writes the same unstamped seed.

## [Unreleased] — 2026-10-07 (multi-tenant foundation through start bond packet)

### Added
- **`SAAS_MULTI_TENANT` flag, default off.** `get_collection()` is the tenant chokepoint: tenant-owned collections are scoped by `tenant_id`, and an explicit global allowlist (jail rosters and scraper health) stays shared. A request or job with no tenant fails closed only when the flag is on. Shamrock routes are unchanged while the flag is off. The offline backfill script and the tenant index specs are in the repo and are not applied to production. The 90-day audit TTL is unchanged.
- **Agency onboarding** (`/platform`, `/signup`). A super-admin records the agency, Florida license numbers, branding, staff invites, and `env:` secret refs. Invites are stored and are not emailed. Self-serve signup stays pending until that super-admin approves it.
- **Stripe test-mode billing** (`/platform/billing`). Checkout refuses a live key and refuses a price that is not configured. MRR is the sum of stored cents from signed `invoice.paid` events on active agencies. The second failed invoice suspends packet send and texting. Shamrock is not billed. No card number is stored.
- **Surety checklist** (`/platform/sureties`). OSI and Palmetto stay on for Shamrock. Inactive carriers cannot be enabled. Private templates are labels only. When the flag is on, packet finalize refuses a surety the agency is not enabled for.
- **Lead subscriptions** (`/platform/leads`). Fail-closed counties, including the Ohio pilot, are not sold. Shared is the default. An exclusive county rejects a second subscriber. New arrests fan out only when the flag is on, as booking pointers without the defendant name. Shamrock's unsaved list is the key Florida desk.
- **Start bond packet** (`/bond-packet`), four steps. It hydrates the roster, suggests an available power, and runs the existing write-bond preflight and DocuSeal with email off. It does not text, charge a card, or mark the power used. `POST /api/write-bond` stays retired (HTTP 410).

## [Unreleased] — 2026-10-07 (Charlotte FL Revize hardening)

### Fixed
- **Charlotte (FL):** moved onto the shared Revize roster contract (`scrapers/revize_roster.py`, same as Manatee #113). Columns are mapped by header (Booking # / Last / First / Middle / Charge / Arrest Date / Released); the source `Booking #` is checked against the row's `/bookings/<id>` link; a row with a blank or unrecognised booking number (or too few cells) and a booking that names two people both fail closed. Every charge row for a booking is kept (`Charges` joined with ` | `, plus `extra_data.charge_details`). `Bond_Amount`/`Bond_Type` are `""` (the roster publishes no bond), no longer `"0"`. `Released` is required and an unrecognised value fails closed. Paging fails closed on a missing table or column, an empty first page, an empty or repeated page, hitting `MAX_PAGES` with a next page still offered, or a walked count that differs from a published total. A Cloudflare challenge/block, or no verified US residential exit, raises `EgressBlocked` and writes nothing (`CHARLOTTE_EGRESS_MODE=direct` for Leads Ops residential runs; default `auto` keeps the existing resolver). Live check from the box: `/`, `/bookings` and `?page=2` → 403 CF challenge (`docs/recon/FL_CHARLOTTE_REVIZE_2026-10-07.md`). Health stays `unverified`.
- **Hydrate:** legacy Charlotte/Manatee docs that carry a scraped `"0"` for a bond the roster never published now hydrate as unknown (blank), not `$0`. A staff `bond_override` / `MANUAL_CHARGE_BONDS` flag left behind a rescrape that rewrote `bond_amount` to `0.0` also stays unknown; a staff-set positive amount still wins.

## [Unreleased] — 2026-10-07 (Sarasota / Manatee FL audit)

### Fixed
- **Manatee (FL):** the roster parser maps columns by header (Booking # / Last / First / Middle / Charge / Arrest Date / Released) and keys on the source `Booking #`, checked against the row's `/bookings/<id>` link; one booking number naming two people raises `ParseDriftError`. Charge rows for the same booking are grouped into one record (`Charges` joined with ` | `, plus `extra_data.charge_details` for hydrate) instead of keeping only the first charge. `Bond_Amount`/`Bond_Type` are `""` (the roster publishes no bond), no longer `"0"`. `Released` is a required column, and an unrecognised value fails closed. Paging fails closed on a missing table or column, an empty first page, an empty or repeated page, hitting `MAX_PAGES` with a next page still offered, or a walked count that differs from a published total. Previously a repeated page or a Cloudflare page ended the walk silently and wrote what it had.
- **Manatee egress:** a Cloudflare challenge/block page, or no usable residential exit, raises the new `EgressBlocked` (classified `anti_bot` with `egress_block=True`, never retried) instead of returning an empty or partial roster. New `MANATEE_EGRESS_MODE=direct` runs from the Leads Ops Mac / home ISP / iPhone hotspot without any proxy and refuses a non-residential host. `auto` (the default) keeps the existing resolver. No proxy, CAPTCHA or stealth path added. Ops note: `docs/ops/MANATEE_RESIDENTIAL_RUN.md`; read smoke: `scripts/manatee_residential_smoke.py`.
- **Residential preflight (`scrapers/cf_browser.check_exit_ip`):** an exit whose org/country lookup came back empty (IP-info APIs rate-limited) was treated as residential. A datacenter box passed this check on 2026-10-07. Unknown exits are now `exit_unverified` and not residential.
- **One-click hydrate (`packet_builder_service`):** an arrest saved with an unknown bond (`bond_amount_raw=""`, numeric `bond_amount=0.0`) no longer hydrates as a $0 bond. The context carries `bond_amount_known=False` and per-charge rows carry `bond_amount=None` (blank in Write Bond). A source-published `0` stays `0.0`. Staff bond edits (`bond_override` from update-bond-amount, `MANUAL_CHARGE_BONDS` from update-charge-bonds) win over the stale blank `bond_amount_raw`, and top-level `charge_details` (the writer's copy or the staff-edited rows) now takes precedence over the scraped `extra.charge_details`, so staff amounts, case numbers and POAs survive rehydrate.
- **Sarasota (FL):** stays fail closed. The 2026-10-07 live check found the official current-inmate listing (1,081 entries) carries only an opaque per-person link id, name and date of birth, with no booking number or booking timestamp; detail and search pages return a Cloudflare challenge. The reopen gate is encoded in `scrapers/counties/sarasota_contract.py`: every listing entry must itself carry a source booking number and a booking date/time (page-wide labels do not count). Evidence, matrix and registry updated (`docs/recon/FL_SARASOTA_MANATEE_AUDIT_2026-10-07.md`). Health: Sarasota `fail_closed`, Manatee `unverified`.

### Removed (Manatee follow-up, owner decision via CoS)
- **Manatee (FL):** removed the APE/Warren + office SOCKS proxy resolver (`MANATEE_EGRESS_MODE=auto`, now a config error) and the Patchright stealth launcher / stealth context. Manatee runs only on the Leads Ops home relay's own residential exit (`MANATEE_EGRESS_MODE=direct`, the default and only mode) with stock Playwright Chromium (`--no-proxy-server`, proxy env vars stripped). The exit-IP check ignores proxy env vars (`check_exit_ip(..., trust_env=False)`, a new backward-compatible option). Egress blocks still fail loud with nothing written. `tests/test_manatee_no_proxy_path.py` proves no proxy or stealth path is reachable. Ops note `docs/ops/MANATEE_RESIDENTIAL_RUN.md` updated, including the detail-page fixture capture request. Also, a roster row with a blank or unrecognised booking number (or too few cells) now fails closed instead of being dropped. Charlotte and the shared resolver/launcher are unchanged (still used by Charlotte, Marion and Hillsborough).

## [Unreleased] — 2026-10-07 (Bond workflow fail-closed)

### Fixed
- **Intake match:** a name and date of birth with no county stays in staff review. The matcher no longer auto-links the first arrest in the file that shares that name and date, including when only one arrest matches.
- **Sheets ledger:** fan-out reloads the intake after the match, so a matched row keeps status, county, state, strategy, and timestamp.
- **Promote:** a blank or $0 bond amount returns 422 and does not allocate a power.
- **Forfeiture:** the power is still released, and one recovery case opens at `pending_review` for staff to confirm. Recovery agents do not see it until that confirm, and no message is sent. If that insert fails, repeating the forfeited status opens the missing review.
- **Bond Desk:** a name and date of birth with no county shows each possible arrest and links one only after staff confirm. A suggested booking is not treated as a match.

### Changed
- **Workflow map:** Telegram and Shannon are a gap. `shamrock-telegram-app` does not call `/api/intake/submit`. The map lists the Telegram and Shannon callers that exist in this repo.

## [Unreleased] — 2026-10-07 (Production uptime watchdog)

### Added
- **Production uptime** GitHub Action (`.github/workflows/prod-uptime.yml`). Every 15 minutes at :07/:22/:37/:52 UTC, plus `workflow_dispatch`, it probes the public `/health` and `/health/live` routes on `leads` and `paperwork`. A failure opens one `prod-down` issue (or comments on the open one). Recovery closes it. Disable from the Actions tab.
- **Workflow lint** (actionlint on PRs that touch `.github/`), a **changelog** check when `scrapers/` or `dashboard/` change (skip with the `skip-changelog` label), and a **weekly Python CodeQL** scan (Monday 05:41 UTC).
- **Brand-contact guard** (`scripts/check_brand_contacts.py`, in the CI pytest list). Fails on the known-wrong lookalike hostnames and on phones shaped like the canonical Shamrock numbers (239-332-2245, 727-295-2245, 239-955-0178) that are not those numbers.

### Fixed
- Obvious brand typos in the overdue check-in email, social help, and the ops manual now use the canonical office line 239-332-2245. Prospecting's fallback intake URL uses the `.biz` apex. The active-bond payment SMS fallback uses that office line instead of the dashboard PIN.

## [Unreleased] — 2026-10-07 (York SC source Booking Number)

### Changed
- **York (SC):** the official Inmates in Jail roster (`inmatesinjail.yorkcountygov.com`) answers plain HTTPS again. The earlier timeout hold no longer reproduces. The scraper now walks every `dgJackets` page (29 pages, 435 rows, matching `Results Count`). `Booking_Number` is the published Booking Number (`DC<YYYY><NNNNN>`) and is cross-checked against the photo key. Booking date/time, `*In Jail` status, `Total Bond`, and charges come from source fields only. An incomplete walk fails closed with `ParseDriftError` instead of writing partial records: a unique row count that differs from `Results Count`, a repeated page or postback, or hitting `MAX_PAGES` before the last page. The old parser read the facility header as the person's name and saw page 1 only; both are fixed. `SOURCE_CONTRACT_VALIDATED=True` and Health `fail_closed` is lifted, but Health stays **unverified** until a write smoke. Evidence and matrix are updated (`docs/recon/SC_YORK_INMATES_IN_JAIL_2026-10-07.md`). Richland, Sumter, Hampton, Marlboro, Oconee, and Pickens are untouched.

## [Unreleased] — 2026-10-07 (Alachua FL fail closed)

### Fixed
- **Alachua (FL):** the View All roster publishes no booking number. The old parser read the FirstName column as `Booking_Number` and the Full Name column as `Booking_Date`, so ~984 rows collapsed onto ~618 first-name keys. The only other identifier is the person-level `MNI #`, and person IDs are not booking keys (same policy as Durham NC and Clay FL). This resolves the owner-decision note from #106. `alachua.py` is now `SOURCE_CONTRACT_VALIDATED=False` with no source fetch, Health `fail_closed`, and the matrix, registry and evidence are updated (`docs/recon/FL_ALACHUA_FAIL_CLOSED_2026-10-07.md`). Existing prod rows keyed on first names need a Leads Ops cleanup. Nothing was deleted here.

## [Unreleased] — 2026-10-07 (FL Brevard + New World booking keys)

### Fixed
- **Brevard (FL):** the results parser read column 0 as the name, so it stored the source `Booking #` as the name, the name as the booking number and the DOB as the booking date. Columns are now mapped by header. The plain-requests path posts the public form to `/?handler=Search` with its antiforgery token and the form's `max` date, and bonds/charges come from the detail page for in-custody rows only. `curl_cffi`, `verify=False` and the DrissionPage fallback are retired. Health stays unverified.
- **Brevard / Walton / Flagler (FL) review fixes:** unknown bond stays unknown. A released Brevard row, or a detail fetch that fails, times out, returns non-200 or names another booking, now emits `Bond_Amount=""` instead of an invented `0`, so the scorer applies no $0 penalty; New World does the same for a blank Total Bond Amount. `0` is emitted only when the source publishes $0. Brevard `Bond_Type` comes from bond rows with a positive amount, so a `$2,500 Surety` row is no longer masked by a `$0 No Bond` row (previously scored NO BOND -50). `Released` is now a required Brevard results column and only `Yes`/`No` are accepted; header or value drift raises. `tests/test_fl_brevard_newworld.py` added to CI.
- **Walton / Flagler (FL):** the New World detail parsers took the `Booking History` heading as the booking number, so every row shared one key. New shared `scrapers/fl_newworld.py` emits the newest open booking (`YYYY-NNNNNNNN`, empty Release Date) with its source Total Bond Amount and charges. Walton no longer walks `InCustody=False`. Health stays unverified.

## [Unreleased] — 2026-10-07 (post-merge cleanup)

### Fixed
- **SmartWEB JAIL View (`scrapers/fl_smartweb.py`):** status is a bounded token (`In Jail` / `Released` / `Out of Jail`). The old greedy capture stored `Released Booking No` and classified `Out of Jail` as in custody. Charge-grid cells like `$2,500.00 SURETY` keep the published dollars. A photo whose `bookno` does not match `Booking No` no longer consumes that booking key, so a later matching card can still emit.
- **OSI appearance bond PDF:** an empty `CaseNum` (booking number rejected as a court case) now clears the template sample `26MM020844`. PyMuPDF was leaving the stored `/V` when the fill wrote `""`.
- **Hardee (FL) / St. Johns (FL):** #104 documented both as holds, but Health stayed the unverified default and the matrix still said generic `recon_only`. Both are now `SOURCE_CONTRACT_VALIDATED=False` and Health `fail_closed` (403 SmartWEB path / OCV app only). Matrix regenerated.

### Changed
- Restored Unreleased notes that never landed for the 2026-10-07 merges below. `curl_cffi` stays in `requirements.txt` because Lee, Marion, and the stealth stack still import it; the SmartWEB counties no longer do.
- **#104 Putnam / Sumter:** legacy vs modern `AddMoreResults` is chosen from the results page. Putnam and Sumter use shared `fl_smartweb` and source Booking No. Health stays unverified.
- **#103 Bradford / Dixie / Taylor / Escambia / Santa Rosa:** SmartWEB JAIL View Booking No contracts. Invented name/date keys and the county `curl_cffi` paths are retired. Health stays unverified.
- **#95 Citrus / Gilchrist / Hamilton / Madison / Okaloosa:** public contracts revived, Health unverified. Clay, Columbia, and Okeechobee stay fail_closed.
- **#93 Pinellas / Marion / Charlotte / Manatee / Miami-Dade:** bond and charges hydrate from published source fields only.
- **BailSafe P0:** Book Watch review (A1), OSI/Palmetto powers packs (C1), fail-closed Recovery role (B1), staff missed check-in evidence pack (A2). No automatic indemnitor text.

## [Unreleased] — 2026-10-07 (NC SSW ADPST Citizen Connect BookingID)

### Changed
- **Anson / Duplin / Polk / Scotland / Transylvania (NC):** proved ordinary public Southern Software Citizen Connect rosters (`AgencyID=AnsonCoNC` / `DuplinCoNC` / `PolkCoNC` / `ScotlandCoNC` / `TransylvaniaCoNC`). `Booking_Number` is source **BookingID** (href / `data-bookingid` / mugshot debug) — never invent keys; never use person `NameID` alone. Live scrapes 82 / 161 / 43 / 157 / 79 unique bookings; charges/bond only when the card publishes them. `SOURCE_CONTRACT_VALIDATED=True`; Scotland lifted from Health `fail_closed`. Health stays **unverified** until write smoke. Evidence + matrix updated (`docs/recon/NC_SSW_ADPST_CITIZEN_CONNECT_2026-10-07.md`). Empty CC agencies and Brunswick Zuercher / Durham / Wayne / P2C holds untouched.

## [Unreleased] — 2026-10-07 (NC SSW five Citizen Connect BookingID)

### Changed
- **Henderson / Sampson / Stokes / Surry / Edgecombe (NC):** proved ordinary public Southern Software Citizen Connect rosters (`AgencyID=HendersonCoNC` / `SampsonCoNC` / `StokesCoNC` / `SurryCoNC` / `EdgecombeCoNC`). `Booking_Number` is source **BookingID** (href / `data-bookingid` / mugshot debug) — never invent keys; never use person `NameID` alone. Live scrapes 196 / 275 / 106 / 317 / 261 unique bookings; charges/bond only when the card publishes them. `SOURCE_CONTRACT_VALIDATED=True`; Health stays **unverified** until write smoke. Evidence + matrix updated (`docs/recon/NC_SSW_FIVE_CITIZEN_CONNECT_2026-10-07.md`). Empty CC agencies and Brunswick Zuercher / Durham / Wayne / P2C holds untouched.

## [Unreleased] — 2026-10-07 (NC Harnett Citizen Connect BookingID)

### Changed
- **Harnett (NC):** proved ordinary public Southern Software Citizen Connect roster (`AgencyID=HarnettCoNC`, JMS `NC0430000`). `Booking_Number` is source **BookingID** (href / `data-bookingid` / mugshot debug) — never invent keys; never use person `NameID` alone. Live scrape 306 unique bookings; charges/bond only when the card publishes them. `SOURCE_CONTRACT_VALIDATED=True`; Health stays **unverified** until write smoke. Evidence + matrix updated (`docs/recon/NC_HARNETT_CITIZEN_CONNECT_2026-10-07.md`). Brunswick Zuercher (no booking/inmate ID) and empty Citizen Connect agencies (Robeson/Rockingham/Vance/Warren/Wilkes/Granville/Nash) stay held; other proven NC SSW counties (Henderson/Sampson/Stokes/Surry/Edgecombe) deferred to follow-on PRs.

## [Unreleased] — 2026-10-07 (NC Davidson DCInmates ashx)

### Fixed
- **Davidson (NC):** lifted fail_closed after proving ordinary public `inmate_data.ashx` roster (`total_count≈311`) with source booking **YY-######** in cell[11]; detail `inmate_details.ashx` supplies Incarceration Date, offenses, and Bail Bonds Remaining. Removed historical `DAV_` invented-key fallback. `SOURCE_CONTRACT_VALIDATED=True`; Health stays **unverified** until write smoke. Evidence + matrix updated (`docs/recon/NC_DAVIDSON_DCINMATES_2026-10-07.md`). Durham (person offender ID only, no booking ID) and Wayne (Citizen Connect AgencyID missing) stay held — no fluff PR.

## [Unreleased] — 2026-10-07 (SC Oconee + Pickens Zuercher fail_closed)

### Changed
- **Oconee (SC) / Pickens (SC):** explicit `SOURCE_CONTRACT_VALIDATED=False` guards on the Zuercher thin wrappers (public roster, **no** source booking/inmate ID — same hold as Colleton/Kershaw). `SCRAPER_SOURCE_STATES` → `fail_closed`. Evidence + matrix + `docs/recon/SC_OCONEE_PICKENS_ZUERCHER_2026-10-07.md`. No invented keys.

## [Unreleased] — 2026-10-07 (NC Mecklenburg Inmate Inquiry JSON)

### Changed
- **Mecklenburg (NC):** replaced HTML letter-walk + invented `MECK_` MD5 booking keys with ordinary public Knockout JSON (`GET /Inmate/_Search?activeOnly=true`, `_Summary`, `_GetCharges`). `Booking_Number` is source **JID** (`YY-######`); `Charges` / `Bond_Amount` from published `ActualBailAmount` sum only. `SOURCE_CONTRACT_VALIDATED=True`; Health stays **unverified** until write smoke. Evidence + matrix updated (`docs/recon/NC_MECKLENBURG_INMATE_API_2026-10-07.md`). Option A (promote Buncombe/Carteret/Catawba/Craven/Johnston/Lee/Lincoln/Moore/Richmond/Stanly to `verified_public`) deferred — those ten appear as Palmetto `live_write` labels but lack `live_emitter_evidence.json` write-smoke rows. Durham/Onslow/Rowan/Wayne and P2C holds untouched.

## [Unreleased] — 2026-10-07 (SC Lancaster NewWorld contract)

### Changed
- **Lancaster (SC):** replaced thin `NewWorldBaseScraper` wrapper with a plain-HTTPS InmateInquiry scraper (`SC0290000`). `Booking_Number` is the detail **Booking** `YYYY-########` (URL Detail ids and invented `NW_` keys rejected). `Charges` from the BookingCharges grid; `Bond_Amount` from **Total Bond Amount** only (per-charge Bond cells may be reference ids, not dollars). `SOURCE_CONTRACT_VALIDATED=True`; Health stays **unverified** until write smoke (not `verified_public`). Evidence + matrix updated (`docs/recon/SC_LANCASTER_NEWWORLD_2026-10-07.md`). SC fail_closed holds (Richland/Sumter/Hampton/Marlboro/Oconee/Pickens/…) untouched.

## [Unreleased] — 2026-10-07 (SC Florence + Newberry field completeness)

### Changed
- **Florence (SC):** letter-walk roster now enriches each inmate from `inmate-details`; `Booking_Number` is the source **Name ID** (no `FLO_` keys); `Charges` / `Bond_Amount` / `Bond_Type` come from the detail Charge grid only.
- **Newberry (SC):** current Sheriff bookings PDF parser extracts charge lines; accepts source ids `SO`/`NP`/`HP`/`PP`/`HA`/`SL`/`GS`; `Bond_Amount` only when an explicit `Bond $…` line is printed (statute `$` text and `BOND POSTED` are not bonds).
- Promoted both to Health `verified_public` with live_write evidence from 2026-09-23 plus this field probe (`docs/recon/SC_FLORENCE_NEWBERRY_FIELDS_2026-10-07.md`). Fail_closed SC counties untouched.

## [Unreleased] — 2026-10-07 (NC Pitt listing-only hydrate note)

### Changed
- **Pitt County (NC 147):** Select-detail probe confirmed the public Detainee Search does not publish charges or bond amounts (detail has demographics/date confined only; Charge/Sentence/Print bounce to search; bond link is instructions PDF). Scraper stays `verified_public` on source 6-digit Booking Number, keeps Charges=`Unknown` / Bond_Amount=`0` (no invented amounts), and records an honest `extra.hydrate_limitation` / `listing_only_for_hydrate` flag for Write Bond / DocuSeal. Matrix + gap-queue evidence updated. NC fail_closed holds unchanged; optional Buncombe/Carteret/… verified_public promotions deferred (matrix still `unverified`).

## [Unreleased] — 2026-10-05 (Dependency updates)

### Changed
- Bumped `uvicorn` from >=0.30.0 to >=0.54.0 (#79).
- Bumped `firebase-admin` from >=6.4.0 to >=7.7.0 (#78).
- Bumped `openpyxl` from >=3.1.0 to >=3.1.5 (#77).
- Bumped `httpx` from >=0.27.0 to >=0.28.1 (#76).
- Bumped `jellyfish` from >=1.0.0 to >=1.2.1 (#75).

## [Unreleased] — 2026-10-01 (Crawl hygiene, robots.txt & noindex)

### Added
- Public `robots.txt` endpoint served directly with `User-agent: * Disallow: /` for GET and HEAD requests, exempt from PIN authentication allowlist.
- Added `<meta name="robots" content="noindex, nofollow">` to `/` and `/login` headers to prevent search crawlers from indexing staff CRM pages.
- Regression test suite `tests/test_crawl_hygiene.py` verifying public accessibility of `/robots.txt` and noindex meta tags on CRM surfaces.

## [Unreleased] — 2026-09-30 (Tennessee scrapers wave 2 expansion)

### Added
- **Washington County (TN 179):** Official 30-day rolling booking sheet PDF parser (`scrapers/counties_tn/washington.py`) extracting official 5–10 digit booking numbers via `pypdf`/`pdfplumber`. Plain HTTPS, 509+ live records.
- **Hamilton County (TN 065):** HCSO Daily Booking API + Inmates Roster (`scrapers/counties_tn/hamilton.py`) extracting official Record GUID (`R_ID`) and SPN. Plain HTTPS, 101+ live records.
- **Sevier County (TN 155):** SCSO Next.js / MyOCV public roster (`scrapers/counties_tn/sevier.py`) extracting numeric Inmate ID. Plain HTTPS, 100+ live records.
- **Hamblen County (TN 063):** ISOMS public portal (`scrapers/counties_tn/hamblen.py`) with deterministic surrogate key. Plain HTTPS, 351+ live records.
- Promoted all four to `verified_public` in `dashboard/extensions.py` (`SCRAPER_SOURCE_STATES`); added contract evidence to `docs/recon/county_source_contract_evidence.json` and `docs/recon/live_emitter_evidence.json`. Documentation in `docs/recon/TENNESSEE_SCRAPERS_EXPANSION_2026-09-30.md`.
- Expanded test suite `tests/test_tennessee_scrapers.py` with synthetic fixtures for Hamilton, Sevier, Washington, and Hamblen.

## [Unreleased] — 2026-09-29 (Tennessee scrapers wave 1 promotion)

### Added
- Promoted four high-volume Tennessee scrapers from `fail_closed` to `verified_public` with direct official county portal integrations without synthetic keys, CAPTCHA bypasses, or TLS circumvention:
  - **Davidson County (TN 037):** DCSO RecentBookings + Details with official 7-digit DCSO JMS number.
  - **Knox County (TN 093):** Knox Sheriff 24h arrests + inmate population with official 7-digit Knox IDN#.
  - **Sumner County (TN 165):** MyOCV `inmatesV3` real-time S3 feed with official 6-digit Inmate ID.
  - **Shelby County (TN 157):** Memphis 201 Poplar IML portal with official 8-digit booking number.
- Documentation in `docs/recon/TENNESSEE_SCRAPERS_PROMOTION_2026-09-29.md`.
- Test suite in `tests/test_tennessee_scrapers.py`.

## [Unreleased] — 2026-09-27 (Wix intake, kiosk, surety registry, pay links — Merged in PR #72)

### Added
- `POST /api/webhooks/wix-intake` now accepts the Wix wizard payload via `wix_wizard_adapter` (no county/state/surety defaults), is idempotent on `clientNonce`, auto-matches, and returns `payment_link`.
- `intake_fanout`: after the Mongo save, a non-blocking, retried copy to the GAS "Intake Ledger" sheet and Slack (`intake_fanout_outbox`, cron `intake_fanout_retry`).
- `surety_registry` (OSI + Palmetto active; Lexington/Roche/Universal/Bankers inactive) and `GET /api/paperwork/sureties`; greyed-out "coming soon" pills in Write Bond.
- `payment_links` (one place for pay-by-card links) and `GET /api/paperwork/payment-links`.
- Kiosk: `/kiosk`, `POST /api/portal/kiosk-id-confirm`, idle wipe, `/done?kiosk=1` reset.

### Fixed
- Co-indemnitor kiosk ID scan overwrote the primary indemnitor's CRM record.
- Unknown sureties silently became OSI in PDF/DocuSeal/Drive paths (now fail closed).
- Applicant data was kept in the browser's localStorage on the shared tablet.

## [Unreleased] — 2026-09-25 (TnCIS fail closed)

### Changed
- **TnCIS (TN): Obscura fallback OFF, fail closed (owner decision).** The Cloudflare-protected statewide portal has no proven public contract. The curl_cffi + residential/mobile proxy, Patchright stealth, and Obscura fallback chain was removed from `tennessee_tncis_v2_ape.py`. The scope is now `SOURCE_CONTRACT_VALIDATED = False` and `fail_closed` in `SCRAPER_SOURCE_STATES`, is added to `OBSCURA_HARD_DENY_LABELS`, and has a `hold` row in the live emitter evidence. A Cloudflare or anti-bot answer raises `AntiBotBlocked` (`anti_bot`, never retried). Rows without a source identifier are never emitted. The matrix was regenerated (TN unverified → fail_closed for the TnCIS scope). Tests: `tests/test_tncis_fail_closed.py`.

## [Unreleased] — 2026-09-25 (Scraper self-heal / fail-loud)

### Added
- **BaseScraper resilience** (`scrapers/scraper_resilience.py`): transient `network` retry with 2s/4s/8s backoff (never 429, anti-bot, or an active per-county cooldown; Lee opts out), fixed error classes (`network`, `anti_bot`, `url_changed`, `parse_drift`, `unknown`), and immediate `#scraper-errors` schema-drift alerts.
- **Auto-disable** after 5 consecutive failures, stored on `scraper_status`. Health shows ⛔ Auto-disabled. Re-enable happens through a successful canary (≥1 record), the Health button / `POST /api/scraper/enable`, or `scripts/scraper_reenable.py`. KEY FL counties alert but are never skipped.
- **Obscura routing policy:** `OBSCURA_ROUTE_COUNTIES` opt-in, verified_public only; hard deny list for holds and fail_closed scopes. No county is routed by default.
- **Matrix drift gate:** `scripts/build_recon_matrix.py --check`, `docs/recon/live_emitter_evidence.json`, and `tests/test_source_state_drift.py`, which run in CI through a bridge test in `test_source_contract_run_guard.py` until `ci.yml` lists them directly.
- Runbook `docs/ops/SCRAPER_SELF_HEALING.md`.

### Fixed
- The Slack webhook URL could leak into logs through `requests` exception strings (`SlackNotifier`, `ErrorTracker`). Only the exception class is logged now. ErrorTracker no longer double-posts failures.
- **Health registry drift:** 30 code-guarded scrapers added as `fail_closed`, and Broward (FL) added as `verified_public`.
- **Hampton / Marlboro (SC):** now actually fail closed (they were fetching through proxy paths into a 403 and synthesizing keys).
- `COUNTY_SOURCE_CONTRACT_MATRIX.md` regenerated from versioned evidence (SC verified_public 1 → 5).
- Self-healing docs (AGENTS, README, ARCHITECTURE, Watchdog) now describe what exists. The URL pre-flight check, failure history, and `force_enable()` never existed.

## [Unreleased] — 2026-09-23

### Fixed
- **Broward County, FL** — Turnstile Arrest Search path live after Mac write smoke (30 new). Pass `action=arrest_search` to SolveCaptcha; Health fail_closed lifted; requires `SOLVECAPTCHA_KEY`.
- **Charleston County, SC** — ListView parser uses the source Inmate # (no `CHS_` hash keys). reCAPTCHA or navigation failure is `status=error`; only a loaded results page with zero Inmate # rows is empty. Health `verified_public`.
- **Richland County, SC** and **Sumter County, SC** — fail closed. Richland JMSOnline is on a maintenance page and its list view has no source booking key. Sumter SmartCOP still synthesizes a booking number from name+date.
- **Southern Software roster cards** — keep going when the index page is non-200 (agency id fallback), accept hyphen-less booking attributes and `BookingID=` comments, and drop agency text that is really the next field label.

## [Unreleased] — 2026-08-28 (P0 gate update)

### Changed
- **D2** marked staff-confirmed working (dashboard iMessage).
- **C3** recorded as owner-deferred, not a formal Stage 2 blocker; rotation still pending.
- **B3** remains open until a real BondCase smoke is logged. Operator reports the path has worked.
- D3 7-day `review` clock starts 2026-08-28. Do not enable `full_auto`.

## [Unreleased] — 2026-08-28 (Clipboard / docs alignment)

### Changed
- **Docs:** `SECURITY.md` now lists DocuSeal (not SignNow) as the active e-sign secret and auth path. Public blog copy no longer names SignNow or the retired (239) 552-1349 CTA; voice NAP is (239) 332-2245.
- **Platform truth:** `docs/PLATFORM.md` and `docs/ECOSYSTEM_PROD_CHECKLIST.md` C4 record the sibling portal factory as **V468 / @468**. Wix remains a non-issuing clipboard; Super CRM is the only packet authority.
- This does **not** close B3/B5, C3, or D2, or mark Stage 2 production-hardened.

## [Unreleased] — 2026-08-21 (Confirmed Lee booking intake)

### Added
- **Staff-confirmed Lee booking intake** — Palantir now accepts one official HTTPS Lee County booking URL, projects a minimized public booking preview, and requires staff acknowledgement plus exact booking-number re-entry before it creates or refreshes an **ArrestLead only**.
- **Fail-closed source and write controls** — the route allows only the official Lee host and numeric booking ID, expires previews after 15 minutes, uses a server-side preview ID, protects the canonical booking/county/state identity, stops cross-jurisdiction collisions, and refuses protected downstream records.
- **Data-minimization and audit controls** — the booking path removes address, DOB, phone, email, relative, household, raw-response, and enrichment data. It records only non-PII confirmation metadata and never starts an OSINT, bond, paperwork, signature, payment, outreach, surety, or POA flow.

### Verified
- Commits [`f1a151c`](https://github.com/Shamrock2245/shamrock-leads/commit/f1a151c1a1e297ddfecfb6cf41023213d96a4b01) and cache-safe asset revision [`bb1a1a8`](https://github.com/Shamrock2245/shamrock-leads/commit/bb1a1a83b0e478ee1773e774f306b04f3e15aef0) deployed successfully through Hetzner workflows [`32487310626`](https://github.com/Shamrock2245/shamrock-leads/actions/runs/32487310626) and [`32487698386`](https://github.com/Shamrock2245/shamrock-leads/actions/runs/32487698386).
- Focused confirmed-booking and Palantir fail-closed tests passed (**11**); JavaScript syntax and diff checks passed. Final probes returned `200` for Auto-CRM `/health`, cache-safe Palantir v6 CSS/JavaScript, DocuSeal, Bail School, paperwork, and Postiz `/auth`.
- The stable GAS URL is unavailable in this clean checkout, so GAS health was not re-probed. The strict local secrets check remains red without production environment files and sibling repositories; it is not treated as green. No real booking record, CRM record, bond, packet, signature, payment, or client message was created during implementation or validation.
- This release does **not** close B3/B5, C3, or D2, enable `full_auto` outreach, or mark the platform production-hardened.

## [Unreleased] — 2026-08-20 (Palantir Command HUD)

### Added
- **Palantir reactor HUD** — rebuilt the intelligence workspace as an interactive, read-only holographic command surface with exact CRM entity resolution, selectable relationship nodes, provenance and confidence inspection, and visual-layer filtering.
- **Operational intelligence controls** — added OSIRIS county filtering, feed refresh, and stream-to-map focus; SPECTRA scan state rendering that distinguishes no result, provider unavailability, and absent verified geotags; and a CRM-bounded dossier command surface.

### Verified
- Commit `913d4ce` deployed successfully through Hetzner workflow [`32397812988`](https://github.com/Shamrock2245/shamrock-leads/actions/runs/32397812988). The v5 Palantir CSS and JavaScript assets returned `200`; final `/health`, DocuSeal, Bail School, paperwork, and Postiz `/auth` probes returned `200`.
- The focused Palantir fail-closed suite passed (**6**); JavaScript syntax and diff checks passed. The stable GAS URL is unavailable in this clean checkout, so GAS health was not re-probed. The strict local secrets check remains red without production environment files and sibling repositories; it is not treated as green.
- This user-interface release does **not** close B3/B5, C3, or D2, enable `full_auto` outreach, or mark the platform production-hardened. No person-level record, intake, bond, packet, signature, payment, or client contact was created during implementation or validation.

## [Unreleased] — 2026-08-19 (Ohio source-contract guard pilot)

### Added
- **Ohio guarded pilot scopes** — registered Clermont, Clinton, and Huron under `scrapers/counties_oh/` with state-qualified scheduler IDs and dashboard labels. Each module is explicitly `fail_closed` and returns before source retrieval, scoring, persistence, alerts, outreach, matching, paperwork, signatures, payments, or bond-writing activity.
- **Ohio contract and regression coverage** — added a non-PII source-contract record plus runtime, scheduler-key, registry, dashboard-state, and documentation tests. The separate Ohio guard inventory does not expand the existing ten-state 947-scope reconnaissance matrix or claim an OSI/Palmetto writing footprint.

### Verified
- Commit `3b3bee0` deployed successfully through Hetzner workflow `32290521634`.
- Focused source-contract, scheduler, registry, source-key, and documentation tests passed (**32**, plus six subtests). Post-deploy public checks returned `200` for Auto-CRM `/health`, DocuSeal, Bail School, paperwork portal, and Postiz `/auth`.
- The stable GAS URL was not available in the clean checkout, and the strict local secrets check remains red without production `.env` files and sibling repositories. Neither limitation is treated as green; no secret, person-level record, bond, packet, payment, signature, or client contact was created.
- This release does **not** close B3/B5, C3, or D2, enable `full_auto` outreach, or mark the platform production-hardened.

## [Unreleased] — 2026-08-19 (Dashboard completeness audit)

### Fixed
- **Client Portal check-in KPI completed** — the staff portal now renders the backed seven-day completed check-in count from `checkins_7d`; it no longer targets a nonexistent DOM node or leaves the card at a permanent placeholder value.
- **FTA surrender guidance corrected** — the Level 3 surrender confirmation and result message no longer promise a retired SignNow authorization. They now state the actual path: `surrender_pending`, no e-sign packet, manual staff document review, and conditional iMessage delivery outcome.

### Added
- **Dashboard regression contracts** — focused API and source-contract coverage protects the seven-day portal metric and prevents the retired signature-provider copy from returning.

### Verified
- Commit `3c46234` deployed successfully through Hetzner workflow `32268562642`.
- Focused dashboard, portal, and source-contract tests passed (**23**); updated JavaScript parsed successfully.
- Post-deploy public checks returned `200` for Auto-CRM health, DocuSeal, Bail School, paperwork portal, and Postiz `/auth`.
- This dashboard correction does **not** satisfy the still-open B3/B5, C3, or D2 human production gates.

## [Unreleased] — 2026-08-18 (DocuSeal initial iMessage delivery gate)

### Changed
- **Packet delivery hardened** — commit `cd74b00` requires trusted direct self-hosted DocuSeal signer URLs, exact packet/role/external-ID bindings, and one evaluation per packet. Manual iMessage delivery now requires an authenticated staff session, active DocuSeal submission, and the exact role-bound signer; it returns no signing link and retains no phone or URL in delivery audit details.
- **Defendant delivery gated** — the approved defendant template is staged, but `include_defendant=false` remains live. A future defendant automatic notice also requires an immutable packet snapshot of a staff-recorded `verified_opt_in` authorization bound to the exact `Defendant_ID`; phone or generic-packet data cannot satisfy this gate.
- **Indemnitor/co-indemnitor delivery enabled** — the approved initial DocuSeal iMessage template is active for explicitly packet-bound indemnitors and co-indemnitors. Defendant delivery is explicitly disabled; its approved template is staged but cannot send while the role switch is off. The change was made through the protected Automations editor; it did not send a client message.
- **Protected editor delivered** — the Initial DocuSeal Notice card now exposes a role-specific configuration modal rather than a generic toggle. Activation is rejected without an approved `{signing_link}` template, and defendant inclusion is rejected without separately approved defendant copy.

### Added
- **Narrow initial DocuSeal delivery exception** — after a valid packet is persisted, the platform can send one **iMessage-only** signing notice to each explicitly DocuSeal-bound indemnitor or co-indemnitor. The exception is disabled by default and requires approved recipient-specific copy containing `{signing_link}`. A defendant requires a separate opt-in and separate approved copy.
- **Fail-closed delivery binding** — the sender requires a non-voided `pending_signature` packet, active DocuSeal submission, exact packet metadata plus external-ID binding, a signer-specific link, and a validated signer phone. It never falls back to generic packet phones, SMS, retries, or chase automation.
- **Auditable control path** — authorized staff can configure the narrowly allowed settings through the automation control surface; unsupported fields and templates without `{signing_link}` are rejected.

### Verified
- Commits `cda89f9`, `97d3f17`, and `8819625` deployed successfully through Hetzner workflows `32146659635`, `32174712655`, and `32174980615`.
- Focused DocuSeal, authorization, automation-control, paperwork, and portal tests passed (**62**). Public Auto-CRM health, DocuSeal, school, paperwork, and Postiz `/auth` each returned `200`; the established GAS deployment returned `success:true`, `V409`.
- **No client message was sent** during configuration, hardening, or defendant-template staging. This is not a replacement for the staff-confirmed write-bond → paperwork (B3/B5) or outbound dashboard iMessage (D2) production smokes.

## [Unreleased] — 2026-08-16 (Legacy e-sign retirement and DocuSeal binding gate)

### Changed
- **Legacy SignNow execution retired** — removed the Auto-CRM service modules, direct callbacks, direct signing-link delivery, release-stage generation, lifecycle poller/scheduler, and Node-RED tracking flows. Historical provider fields remain read-only for existing records.
- **DocuSeal packet creation is fail closed** — a new submission now requires validated Match, bound BondCase, explicit OSI/Palmetto surety, assigned POA in the matching inventory tier, canonical recipient name/email, and a new packet ID. Packet-time identity, recipient, case, POA, and financial overrides are rejected.
- **Signed-record safety** — packet ID collisions now return a conflict instead of replacing an existing packet version.

### Verified
- Focused DocuSeal service tests passed (**19**); commit `00c112c` deployed successfully through Hetzner workflow `31976473879`.
- Public probes returned `200` for Auto-CRM, stable factory health, DocuSeal, school, paperwork, and Postiz `/auth`.
- The platform is **not** marked production-hardened: staff workflow smoke tests and historical secret rotation remain open, and the strict local secrets check has no production environment files to inspect.

## [Unreleased] — 2026-08-16 (August wave leftover guards)

### Changed
- **East Baton Rouge and Jefferson Parish, LA fail-closed** — removed residential stealth, Cloudflare/disclaimer browser walks, TLS fingerprinting, and name-derived `EBR_` / `JEF_` booking fallbacks.
- **Lafayette Parish, LA fail-closed** — captcha-gated 365Labs path no longer probes Azure with TLS off, opens a browser, or invents `LAF_` keys.
- **Ascension, Caddo, Livingston, and Ouachita Parish fail-closed** — speculative `/api/...` inmate endpoints are no longer fetched.
- **Dashboard source-state registry** — those Louisiana jobs plus already-gated Forsyth (NC), Madison (AL), and Mobile (AL) are explicit `fail_closed` labels.
- **Indemnitor save** — an unknown or ambiguous booking number no longer inserts a stub `prospective_bonds` card. The indemnitor is saved `unlinked`. Save & Do Paperwork does not open DocuSeal from an unlinked save.
- **OCV inmate parser** — Lincoln and other OCV counties now require a source `inmateID` and booked date/time. A Mongo `_id` is not accepted as a booking number.

## [Unreleased] — 2026-08-15 (Verified-public scraper health review)

### Documented
- **No working scraper implementation changed** — aggregate-only checks covered every `verified_public` path without writers, scoring, alerts, persistence, or PII output. Bossier, Tangipahoa, St. Mary, Lee (AL), Marshall, Etowah, and Rankin emitted records with source booking keys in the bounded checks. Putnam remained source-reachable but exceeded the bounded budget; Randall and St. Clair emitted zero records without exceptions, with St. Clair’s ordinary direct source check receiving HTTP `403`. These are observability findings only; no scraper was disabled, patched, or reclassified.

## [Unreleased] — 2026-08-15 (Connecticut judicial-docket guard)

### Changed
- **Connecticut court dockets fail-closed** — the Statewide, Bridgeport, Hartford, New Haven, and Stamford judicial-docket jobs now stop before source access. A criminal docket number and hearing date are not a source-issued arrest booking identifier or arrest-time contract, so court cases cannot be emitted as arrest intelligence.

## [Unreleased] — 2026-08-15 (South Carolina source-contract guard batch)

### Changed
- **Fourteen South Carolina county paths fail-closed** — Anderson, Bamberg, Beaufort, Berkeley, Greenville, Horry, Jasper, Kershaw, Laurens, Lee, Marion, Saluda, Union, and York now make no source request and emit no records while their complete public broad-listing contracts remain unproven. Existing guards are reflected in the dashboard source-state registry; the remaining modules use the shared pre-scrape gate.

## [Unreleased] — 2026-08-15 (North Carolina source-contract guard batch)

### Changed
- **Ten North Carolina county paths fail-closed** — Caldwell, Chatham, Cumberland, Davidson, Guilford, Halifax, Randolph, Scotland, Union, and Wake now make no source request and emit no records while their complete public broad-listing contracts remain unproven. Union’s existing P2C guard is now represented explicitly in the dashboard source-state registry; the other nine paths use the shared pre-scrape gate.

## [Unreleased] — 2026-08-15 (Tennessee source-contract guard batch)

### Changed
- **Shared pre-scrape source-contract gate** — `BaseScraper.run()` now exits before any source fetch, scoring, persistence, broadcast, or alert when a county explicitly declares `SOURCE_CONTRACT_VALIDATED = False`.
- **Nine Tennessee county paths fail-closed** — Davidson, Hamilton, Knox, Montgomery, Rutherford, Shelby, Sumner, Williamson, and Wilson now make no source request and emit no records while their complete public broad-listing contracts remain unproven. The decision is documented in the 947-scope matrix and Tennessee validation note.

## [Unreleased] — 2026-08-15 (Orleans and St. Tammany source-contract guards)

### Changed
- **Orleans Parish, LA fail-closed** — removed speculative endpoint probing, browser navigation, TLS-bypass behavior, and name-derived booking fallbacks after the reachable OPSO public origin did not establish a compliant broad booking roster through ordinary access.
- **St. Tammany Parish, LA fail-closed** — retired the prior `/api/inmates/recent` path after it returned public HTTP `403`. The registered scraper now makes no source request and emits no records until a booking-safe broad roster contract is revalidated.

## [Unreleased] — 2026-08-15 (Calcasieu source-contract guard)

### Changed
- **Calcasieu Parish, LA fail-closed** — retired the prior `/api/inmates/roster` request path after it returned public HTTP `404`. The registered scraper now performs no source fetch and emits no records until the current public API, complete displayed name, source-issued identifier, booking time, and bounded pagination are revalidated. Scraper Health and the 947-scope matrix now state `fail_closed`.

## [Unreleased] — 2026-08-15 (complete source-contract reconnaissance)

### Added
- **Runtime-inclusive source-contract matrix** — added `docs/recon/COUNTY_SOURCE_CONTRACT_MATRIX.md` covering **947 scopes**: all 942 Census county-equivalents across the ten repository states plus five registered non-county scopes. The matrix separates repository registration from source posture: `verified_public`, `candidate_productive`, `recon_only`, `unverified`, and deployed `fail_closed` guards.
- **Versioned non-PII reconnaissance evidence** — added the Census-based inventory, 942-row evidence file, reproducible inventory/evidence/matrix scripts, and contract tests. Evidence contains source-contract posture and public source references only; it does not contain arrest records, images, profiles, or contact data.
- **Louisiana bounded validation note** — recorded ordinary-public-listing contract findings for Beauregard, Calcasieu, and St. Mary. These findings do not create new runtime parsers or claim persistence, alert, payment, or bond telemetry.

### Changed
- **Active coverage documentation synchronized** — README, AGENTS, and the multi-state roadmap now reflect the canonical **358** registered labels and active surety policy: OSI in Florida; Palmetto in FL, SC, NC, TN, TX, CT, LA, and MS. Georgia and Alabama are correctly distinguished as adjacent repository coverage rather than Palmetto license assertions.

## [Unreleased] — 2026-08-15 (scraper registry integrity)

### Added
- **Registered-county scaffold contract test** — statically validates all **358** canonical `County (ST)` labels (67 FL, 85 GA, 60 NC, 46 SC, 34 TX, 22 TN, 16 AL, 13 LA, 9 MS, and 6 CT) have a local scraper module and a corresponding `main.register_scrapers` entry. The test does not import modules or contact county sources.
- **Hendry source-key regression tests** — verify that an OCV row without the source-issued inmate identifier is skipped and that a present source identifier is preserved as the immutable `County + Booking_Number` key.

### Fixed
- **Hendry and Monroe booking-key safety** — removed name, date, and document-derived booking fallbacks. Hendry now requires the official OCV `inmateID`; Monroe requires an MNI from the source mugshot filename, the official offense number, or the official CAD number. Rows that lack these identifiers fail closed before a record is returned.
- **Florida coverage documentation and regression expectation** — corrected the stale “not yet scraped” wording to distinguish full 67-county scaffold/scheduler coverage from source-contract validation, and aligned the legacy total-fleet test with the current 358 registered labels.

## [Unreleased] — 2026-08-15 (Paperwork from recorded bond)

### Added
- **Do Paperwork** on Edit Bond, Active Bonds rows/cards, and New Indemnitor (`Save & Do Paperwork`). Opens the OSI/Palmetto DocuSeal packet builder with booking, POA, case #, and names filled — for cases re-added after a scraper purge.

## [Unreleased] — 2026-08-14 (OpenCut overlay)

### Added
- **OpenCut editor overlay** — transitions, stylize/glow effects, text presets, timeline drag types, and an Auto/AI assets tab. Copied onto `opencut-classic` at image build (`opencut/overlay/`).

## [Unreleased] — 2026-08-14 (Bond Intelligence)

### Changed
- **Bond Intelligence tab rebuilt** as a work desk: estimated statutory premium, in-custody writable count, hot leads, capture rate, a 48-hour write queue, state money map, and counties ranked by premium. Old stacked KPI dump and white filter pills are gone. Stylesheet is now actually linked.

## [Unreleased] — 2026-08-14 (Record Bond)

### Fixed
- **Record Bond premium** — $100 minimum per criminal charge; 10% of penal when a charge is above $1,000. A $500 single-charge bond is $100, not $50.
- **Lee URL auto-fill** — DOB and defendant address now populate from the sheriff booking API (`dob` / composed street+city+state+zip). The modal was only reading `date_of_birth` and never set the address field.

## [Unreleased] — 2026-08-14 (OSINT)

### Added
- **Holehe** OSINT chip — email → registered accounts on 120+ sites (same pattern as Ignorant for phones). Auto-selects when an email is entered. Single-engine test accepts `user@domain`. Does not notify the target.
- **HIBF** OSINT chip — license plate → public Flock LE *search audit* logs via Have I Been Flocked (`POST /api/search/text` with SHA-256 plate prefixes). Incomplete FOIA data, not a live camera hit. Does not log the raw plate.

### Changed
- Removed unused **Snoop** from the OSINT matrix, worker probe, and valid-engine list (package was never installed). Not adding OpenOSINT / bbot / social-analyzer — they overlap Maigret/Sherlock or are too heavy for this VPS.

## [Unreleased] — 2026-08-14 (disk)

### Added
- **St. Mary Parish, LA public-roster scraper** — parses the official sheriff-site current roster with source-issued booking numbers, booking timestamps, public-card charges and bond amounts, bounded pagination, and no profile-page collection or access-control workaround. Registered as `scraper_la_st_mary` every 120 minutes and added to `REGISTERED_COUNTIES`.
- **St. Mary Parish parser regression tests** — verify public-card mapping, source-issued booking-key handling, fail-closed missing fields, and explicit pagination. A bounded local two-page official-source smoke parsed 40 records on 2026-08-14. The `4a6fe7f` rollout subsequently completed successfully and public host checks passed; St. Mary-specific Mongo upsert and alert delivery remain unclaimed until telemetry is observed.
- **Bossier Parish, LA public-roster scraper** — added a bounded parser for the official Sheriff public listing. It reads only public Flight-card fields: complete source name, source-issued Inmate ID, and Booked Date/time. It requires all source fields, preserves booking date/time, uses listing-only pagination, omits images and profile access, and stops on empty or duplicate-only pages. Registered as `scraper_la_bossier` every 120 minutes with a state-qualified dashboard label. Deterministic tests passed and a bounded two-page aggregate-only official-source smoke parsed 20 unique records with state, parish, source-key, booking date/time, deduplication, and listing-only invariants passing. Deployment run `31852987527` completed successfully; public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy. Parish-specific persistence and alert delivery remain unproven.
- **Rapides Parish, LA source revalidation** — rechecked the Sheriff-linked NewWorld public inmate inquiry through normal access. Broad results still expose only complete name, Subject Number, custody, and facility; they do not provide a source-issued booking key or booking date/time. Booking-related form fields are search controls rather than bulk listing data. Rapides remains recon-only and unregistered; no profile access, synthetic identity, source scraper, scheduler job, dashboard label, write, or alert was added.
- **St. Landry Parish, LA source revalidation** — verified the Sheriff-branded public Show All roster through normal access. Its broad rows expose complete name, DOB, race, gender, and an empty arrest-date column, but no source-issued booking/inmate identifier or usable booking/arrest timestamp. St. Landry remains recon-only and unregistered; no DOB collection, profile access, inferred identity, source scraper, scheduler job, dashboard label, write, or alert was added.
- **Terrebonne Parish, LA source revalidation** — verified the Sheriff-published CentralSquare public Inmates portal through normal access. Broad results expose mugshot, complete name, race, sex, arrest date, held-for agency, age, and charge/bond text, but no labelled source-issued booking or inmate identifier. The arrest date cannot be used to manufacture an identity key. Terrebonne remains recon-only and unregistered; no profile collection, inferred identity, source scraper, scheduler job, dashboard label, write, or alert was added.
- **Grant and Union Parish, LA source revalidation** — verified the current official LCLE LA VINE parish roster directory and each parish sheriff public site. Neither parish is listed in the directory, and the sheriff public pages expose no alternate broad roster or booking-safe field contract. Both remain recon-only and unregistered; no source scraper, scheduler job, dashboard label, inferred identity, write, or alert was added.
- **Adams County, MS source revalidation** — rechecked the official public ISOMS portal through normal access. It continues to expose identity and intake timing but no verified broad source-issued booking or inmate identifier. Intake timing cannot be used to manufacture an identity key. Adams remains recon-only and unregistered; no profile collection, inferred identity, source scraper, scheduler job, dashboard label, write, or alert was added.
- **Lafayette County, MS source revalidation** — rechecked the official sheriff public page through normal access. It confirms jail administration but publishes no broad inmate or booking roster link and no booking-safe fields. A single integrated-AI classification was run only on non-PII source-contract facts and independently returned `recon_only`; it did not retrieve or infer any person data. Lafayette remains recon-only and unregistered; no source scraper, scheduler job, dashboard label, write, or alert was added.
- **Lowndes County, MS source revalidation** — verified the official Tyler Jail Records page through normal access. The portal requires a known Defendant or Booking Number and offers DOB, booking-date, and release-date filters, but no broad current roster. A blank search was not submitted. Lowndes remains recon-only and unregistered; no source scraper, scheduler job, dashboard label, inferred identity, write, or alert was added.
- **Oktibbeha County, MS source revalidation** — verified the official paginated roster through normal access. Listing rows expose names plus View Charges and notification actions, but not a source-issued booking/inmate identifier or booking timestamp. Those individual actions were not used to construct a bulk contract. Oktibbeha remains recon-only and unregistered; no source scraper, scheduler job, dashboard label, inferred identity, write, or alert was added.
- **Warren County, MS source revalidation** — verified the official sheriff page through normal access. It publishes office information only and exposes no current inmate roster, booking list, or booking-safe public fields. Warren remains recon-only and unregistered; no source scraper, scheduler job, dashboard label, inferred identity, write, or alert was added.
- **St. Clair County, AL public-roster scraper** — added a source-faithful parser for the official sheriff current roster using complete public names, source-issued Booking # values, and booking timestamps. The scraper uses bounded public pagination, does not collect profile details or mugshot URLs, and fails closed when a required source field is absent. Registered as `scraper_al_st_clair` every 120 minutes and added to the state-qualified dashboard registry. A bounded two-page local smoke parsed 40 unique records with state/county, booking-number, booking-date, and deduplication invariants passing. The `445edba` rollout completed successfully and all required public host checks returned 200; St. Clair persistence and alert delivery remain unproven until telemetry is observed.
- **Etowah County, AL official-roster repair** — replaced the unsupported CAPTCHA-solving JailTracker path with the official sheriff current-roster parser. The repaired path uses only roster-card data, source-issued Booking # values, booking timestamps, bounded `grp` pagination, and no profile or image collection. A two-page aggregate smoke parsed 20 unique records with state/county, booking-number, booking-date, and deduplication invariants passing. The `2389a78` rollout completed successfully and required public host checks returned 200; production persistence and alert delivery remain unproven.
- **Sarasota County, FL source-safety repair** — retired the third-party mirror, residential-proxy, CAPTCHA/JailTracker, Revize profile, DOB, mugshot, and synthetic-identifier paths because no official booking-safe broad roster contract is verified through normal access. `scraper_sarasota` now fails closed without making a network request. Added deterministic no-network regression tests. Deployment run `31843789326` completed successfully; public leads `/health`, sign, school, paperwork, and social `/auth` probes returned healthy responses. Sarasota-specific persistence and alert delivery remain unproven, and the guard intentionally emits no records.

### Changed
- **South Carolina Zuercher source-safety hardening** — hardened `ZuercherBaseScraper` to reject synthetic name-and-arrest-date booking keys, require source-issued booking/inmate IDs plus source booking dates, and preserve custody as unknown unless explicitly supplied. Anderson, Cherokee, Colleton, Kershaw, and Laurens now fail closed before any network request because their official portals are search-only, unavailable, or lack a booking-safe source boundary. Added deterministic no-network and source-issued mapping tests; see `docs/SC_ZUERCHER_SOURCE_SAFETY.md`. The `7718bf8` rollout completed successfully and all required public host checks returned 200; per-scraper persistence and alert telemetry remain unproven.
- **Southern Software Citizen Connect source-safety hardening** — removed the shared parser’s synthetic `SSW_*` booking-key construction, requires complete identity plus a source-issued booking/inmate ID and `Booked` value, and preserves custody as unknown unless the official source supplies it. All 51 dependent wrappers now fail closed per-card when those source boundaries are absent. Baldwin AL’s county-linked Citizen Connect route currently exposes an unsupported warning response instead of a usable booking-card contract, so its aggregate smoke returned zero records without generating a synthetic identity. Added deterministic source-key, labelled-key, and fail-closed regression tests; see `docs/SOUTHERN_SW_SOURCE_SAFETY.md`. The `4d58f29` rollout completed successfully and public host checks passed; production persistence and alert delivery remain unproven.
- **JailTracker source-safety hardening** — removed shared CAPTCHA solving, OCR, paid solver use, browser/API harvesting, sensitive-field collection, and unsourced DOM/API identity fallback from the JailTracker base. Twenty-four inherited wrappers across FL, AL, GA, MS, SC, and TN now fail closed before any network access pending a county-specific public roster contract with complete identity, source-issued booking/inmate ID, and booking date/time. Sarasota’s separate `scrape()` override is excluded for a dedicated source audit. Added deterministic no-network coverage; see `docs/JAILTRACKER_SOURCE_SAFETY.md`. The `0a75169` rollout completed successfully and required public host checks returned 200; production persistence and alert delivery remain unproven.
- **Madison County, AL source-safety repair** — removed residential-proxy discovery, broad endpoint harvesting, and synthetic `MAD_*` booking IDs from the registered path. The official inmate-information surface has not established a supported public booking-safe broad roster through normal access, so `scraper_al_madison` now fails closed without making a network request. Added deterministic no-network regression tests. The `b975c3c` rollout completed successfully and required public host checks returned 200; no Madison writes or alerts are expected from the guard.
- **Mobile County, AL source-safety repair** — removed residential-proxy access, DOB retention, and synthetic `MOB_*` booking IDs from the registered path. The official current-inmates portal has not established a supported public booking-safe broad roster through normal access, so `scraper_al_mobile` now fails closed without making a network request. Added deterministic no-network regression tests. The `931eb77` rollout completed successfully and required public host checks returned 200; no Mobile writes or alerts are expected from the guard.
- **Montgomery County, AL source-safety repair** — removed unverified direct API ingestion after the official public inmates endpoint returned HTTP 403 through normal access. `scraper_al_montgomery` now fails closed without making a network request until a supported booking-safe broad roster is verified. Added deterministic no-network regression tests. The `962587d` rollout completed successfully and required public host checks returned 200; no Montgomery writes or alerts are expected from the guard.
- **Tuscaloosa County, AL source-safety repair** — removed a legacy path that targeted Tulsa County, Oklahoma, fell back to an unsourced `id`, and constructed records with non-canonical schema fields. Tuscaloosa’s official Sheriff ‘Who’s in Jail’ route requires human verification and does not establish a broad booking-safe public roster through normal access. `scraper_al_tuscaloosa` now fails closed without making a network request. Added deterministic no-network regression tests. Deployment run `31851444734` completed successfully; public leads `/health`, sign, school, paperwork, and social `/auth` probes returned healthy responses. The guard intentionally emits no records; county-specific persistence and alert delivery remain unproven.
- **Cross-state legacy P2C source-safety hardening** — added a shared `SOURCE_CONTRACT_VALIDATED` guard to `P2CBaseScraper` and marked fifteen audited GA, NC, and SC wrappers fail closed before any HTTP request or form submission. Their official sources are restricted, search-only, or lack a booking-safe identity boundary. Added deterministic no-network coverage for every guarded wrapper and documented all decisions in `docs/LEGACY_P2C_SOURCE_SAFETY.md`. Lincoln NC is excluded because its verified OCV repair is productive; Johnson TX remains recon-only without code changes. The `0de5f79` rollout completed successfully; the initial Leads `/health` probe returned a transient 502, then recovered to 200 while all other required public hosts returned 200. Per-scraper persistence and alert telemetry remain unproven.
- **Gwinnett County, GA source-safety repair** — removed the unsafe empty SmartWEB form submission and record construction that omitted source booking numbers and complete identities. The official public last-24-hours view abbreviates given names, so `scraper_ga_gwinnett` now fails closed with zero emitted records until a supported bulk identity contract is available. Added deterministic no-network regression tests. The `482939f` rollout subsequently completed successfully and public host checks passed; no Gwinnett writes or alerts are expected from the safety guard.
- **Mississippi registry reconciliation** — added `docs/MS_COUNTY_REGISTRY.md` as the state source of truth for the nine registered jobs. Official-source validation of Adams, Lafayette, Lowndes, Oktibbeha, and Warren found no safe broad booking-identity contract; all five remain recon-only, with no scraper or scheduler registration added.
- **Lincoln County, NC OCV source repair** — replaced the stale P2C wrapper with the official sheriff-linked OCV roster (`a46428092`). The public feed exposes complete names, source-issued Inmate IDs, and Booked Dates; the bounded aggregate smoke parsed 175 records with unique source IDs and booking timestamps. Added deterministic mapping and fail-closed identity tests. The `a7c3fd8` rollout completed successfully and public host checks passed; production persistence and alert delivery remain unproven until observed.
- **Jefferson County, TX source-safety repair** — replaced the stale P2C wrapper with the official sheriff inmate-search reference. The public Next.js page exposes opaque detail routes and PDF links but no verified booking-safe broad roster contract, so the registered path fails closed instead of collecting detail records or relying on unknown source keys. It remains silent until a supported bulk contract exposes complete identity, source-issued booking or inmate ID, and booking date or timestamp. Added deterministic no-network regression tests. The `e0fc47e` rollout completed successfully and public host checks passed; no Jefferson writes or alerts are expected from the safety guard.
- **Guadalupe County, TX source-safety repair** — replaced the stale P2C wrapper with the official Tyler Public Access Jail Records route. The route requires human verification before any jail search or roster data is available, so the registered path fails closed rather than bypassing the control. It remains silent until the county provides a supported public bulk contract with complete identity, a source-issued booking or inmate ID, and booking date or timestamp. Added deterministic no-network regression tests. The `c32b1cf` rollout completed successfully and public host checks passed; no Guadalupe writes or alerts are expected from the safety guard.
- **Ellis County, TX source-safety repair** — replaced the stale P2C wrapper with the county-linked LL Hosting inmate-search reference. The public page did not expose a server-rendered broad roster or supported API configuration, then returned a 403 challenge during normal validation. The registered path therefore fails closed until a stable official bulk contract exposes complete identity, source-issued booking or inmate ID, and booking date or timestamp. Added deterministic no-network regression tests. The `0b481e0` rollout completed successfully and public host checks passed; no Ellis writes or alerts are expected from the safety guard.
- **Bell County, TX source-safety repair** — replaced the stale P2C wrapper with the current official Tyler New World portal reference. The public landing page exposes only a search form, so the registered path does not submit blank or fabricated criteria and fails closed until an official broad roster contract exposes complete identity, a source-issued booking ID, and booking date or timestamp. Added deterministic no-network regression tests. The `769e8ce` rollout completed successfully and public host checks passed; no Bell writes or alerts are expected from the safety guard.
- **Broward County, FL source-safety repair** — retired sequential inmate-detail ID probing, browser impersonation, disabled-TLS requests, DOB retention, and assumed custody status. The official BSO arrest application is Turnstile-protected and its bulk booking contract is unverified, so the existing registered path now fails closed until a supported public roster exposes complete identity, source-issued booking ID, and booking date or timestamp. Added deterministic no-network regression tests. The `16004c6` rollout completed successfully and public host checks passed; no Broward writes or alerts are expected from the safety guard.
- **Connecticut DOC source-safety repair** — retired the legacy statewide A–Z broad-search path after the official CT inmate portal returned BITS BOT access rejection. The prior implementation disabled TLS verification, retained DOB, and could emit records without a booking/admission date. `scraper_ct_doc` remains registered but now fails closed until a supported public bulk contract exposes complete identity, source-issued ID, and booking/admission date. Added deterministic no-network regression tests. The `9c01489` rollout completed successfully and public host checks passed; no CT DOC writes or alerts are expected from the safety guard.
- **York County, SC source-faithful roster repair** — replaced the generic JSON/table parser, disabled-TLS request, assumed custody status, and synthesized booking-key fallback with a public ASP.NET card parser. It maps only the source-issued Booking Number and booking timestamp, preserves unknown custody status, parses public charge descriptions, and fails closed on missing identity fields. Deterministic parser tests passed; a bounded official one-page smoke parsed 15 records with unique source booking keys. The `7e1b561` rollout completed successfully and public host checks passed; York-specific persistence and alert telemetry remain unclaimed until observed.
- **Durham County, NC source-safety repair** — replaced the stale legacy ASP.NET A–Z broad-search path, which disabled TLS verification and could emit records without a booking-date boundary, with a fail-closed guard. `scraper_nc_durham` remains registered but emits no records until a supported public bulk roster exposes complete identity plus source-issued booking fields. Added deterministic no-network regression tests. The rebased `7d07d29` rollout completed successfully and public host checks passed; no Durham writes or alerts are expected from the safety guard.
- **Fulton, GA Socrata source-safety repair** — hardened the shared Socrata parser to reject incomplete identities, missing source-issued booking identifiers, and missing booking dates; removed synthetic name/time booking keys and stopped assuming custody status. Fulton’s official Socrata endpoint returned HTTP 403 during aggregate-only validation, so the registered path now produces a clean zero-record fail-closed result until access is restored. Deterministic shared-base tests passed. The `569441c` rollout completed successfully; after one transient Paperwork 502 recovered, all required public production probes returned 200. No Fulton writes or alerts are expected while the source remains inaccessible.
- **Miami-Dade, FL ArcGIS scraper repair** — replaced broad `outFields=*` retrieval with the minimum official public fields (`ObjectId`, `GlobalID`, `BookDate`, `Defendant`, `Charge1`, `Charge3`), removed address/ZIP/DOB collection, fails closed without complete identity, source key, or booking date, and records custody as unknown instead of assuming it. Deterministic parser tests passed and a bounded official-source smoke parsed 426 records on 2026-08-14. The `7b10bda` rollout subsequently completed successfully and public host checks passed; Miami-Dade-specific Mongo upsert and alert delivery remain unclaimed until telemetry is observed.
- Dashboard image installs `requirements-dashboard.txt` (no Playwright/Selenium/Chromium stack). Daily `docker-prune.sh` now clears unused BuildKit cache (`-a`, older than 24h).

## [Unreleased] — 2026-08-13 (CCX33)

### Added
- **Per-party paperwork links** — staff get Indemnitor + Defendant copy/send cards after finalize. Branded URLs `https://paperwork.shamrockbailbonds.biz/sign/{packet}/{role}` redirect to the live DocuSeal slug. Deliver uses the party’s stored phone, fail-closes on BlueBubbles failure, and refuses unknown numbers.

### Changed
- **Paperwork chain fail-closed** — ID scan no longer creates an unassigned DocuSeal packet; cached clients receive `409 validated_bond_case_required` and continue through the staff-created packet + PIN flow. Super CRM/signature docs now identify DocuSeal as the only provider for new packets.
- **ID scan** now extracts 50-state DL/ID, US/foreign passports, organ donor, height/eyes/hair, dates, REAL ID/veteran flags, and a cropped portrait. Bondsman can scan defendant and indemnitor IDs separately; indemnitor + portal forms hydrate the extra fields.
- **SPECTRA** uses Hudson Rock’s free infostealer OSINT API (email/username). Paid Have I Been Pwned is no longer a SPECTRA dependency. Fake Ft. Myers/Naples geotag clusters were removed.
- **Hetzner CCX33 resource ceilings** — `shamrock-leads` 4g/2cpu → 8g/4cpu, dashboard 2g/1.5 → 3g/2.0, Obscura 512m → 1g, OSINT 1g → 2g, Postiz 2g → 3g, Traccar 512m → 768m, OpenCut 2g → 1.5g. Runbook: `docs/runbooks/vps-ccx33-resize.md`. `SCRAPER_MAX_CONCURRENT` stays 8 until a full cycle is green.
- Daily `maintenance/docker-prune.sh` now ages BuildKit cache at 24h and vacuums runner diag / journal / apt cache (root disk was not grown with the RAM resize).
- **Chromium RAM** — shared `scrapers/chromium_flags.py` (low-end mode, renderer limit 2, site-isolation off) wired into DrissionPage, Playwright/Patchright, JailTracker, Seminole. Scraper image sets `MALLOC_ARENA_MAX=2`.
- Deploy no longer recreates Postiz on a compose-wide mem_limit tweak (Mastra 1600-col crash). Recreate only when `social/` or the repair script changes.

### Fixed
- **OSINT Intel “not hooked up”** — `osint-worker` engines were installed (Maigret, Tookie, Sherlock, Blackbird, SpiderFoot, Ignorant, Instaloader, ExifTool) but `OSINT_WORKER_KEY` was empty, so `/status` 503’d and the UI painted every engine UNAVAILABLE. Shared key is now minted once (`scripts/ensure_osint_worker_key.py`), persisted on the VPS `.env`, and recreated into worker + dashboard. Status probe distinguishes worker-down vs auth-fail vs engine-missing. Trape lure uses dashboard `/track/{session}` (open prefix) with `TRAPE_SERVER_URL=https://leads.shamrockbailbonds.biz`. Toutatis stays gated until `INSTAGRAM_SESSION_ID` is set.
- **Add Indemnitor ID scan 413** — live HTTPS nginx had no `client_max_body_size` (default 1MB), so phone DL photos never reached OCR. Limit raised to 50MB; the modal now EXIF-orients, compresses, and retries OCR at 0/90/180/270° before hydrating name, address, DOB, and DL #.

## [Unreleased] — 2026-08-12 (production closeout)

### Added
- **Marshall County, AL public-roster scraper** — parses the official sheriff-site current roster with source-issued booking numbers, booking timestamps, explicit Next-page handling, and no detail-page collection or access-control workaround. Registered as `scraper_al_marshall` every 120 minutes and added to `REGISTERED_COUNTIES`.
- **Marshall Alabama parser regression tests** — verify public-card mapping, source-issued booking-key handling, fail-closed missing fields, and pagination guards. A bounded local two-page official-source smoke parsed 40 records on 2026-08-14. The `9ed467e` rollout subsequently completed successfully and public host checks passed; Marshall-specific Mongo upsert and alert delivery remain unclaimed until telemetry is observed.
- **Tangipahoa Parish, LA public-roster scraper** — parses the official sheriff-linked, paginated public roster without detail-page collection or access-control workarounds. The roster ID is not labelled as a booking number, so the scraper uses a clearly labelled deterministic key composed only of its public numeric roster ID plus booking timestamp and fails closed when either is absent. Registered as `scraper_la_tangipahoa` every 120 minutes and added to `REGISTERED_COUNTIES`.
- **Tangipahoa Parish parser regression tests** — verify public-table mapping, source-key stability, fail-closed identity handling, and pagination. A bounded local two-page official-source smoke parsed 20 records on 2026-08-14. The `f456205` rollout subsequently completed successfully and public host checks passed; Tangipahoa-specific Mongo upsert and alert delivery remain unclaimed until telemetry is observed.
- **Lee County, AL public-roster scraper** — parses the official Lee County Sheriff Next.js roster response and documented public pagination without browser-control workarounds or generic OCV-feed access. The source does not label a booking number, so the scraper uses only a clearly labelled deterministic key composed of its public `NameID` plus booking timestamp, failing closed when either is absent. Registered as `scraper_al_lee` every 120 minutes and added to `REGISTERED_COUNTIES`; its `Lee (AL)` label remains distinct from Lee jobs in GA, NC, and SC.
- **Lee Alabama parser regression tests** — verify public-card mapping, state-scoped source-key stability, fail-closed identity behavior, and pagination. A bounded local two-page official-source smoke parsed 20 records on 2026-08-14. The `6109410` rollout subsequently completed successfully and public host checks passed; Lee-specific Mongo upsert and alert delivery remain unclaimed until their telemetry is observed.
- **Randall County, TX public-roster scraper** — renders and parses the official public OCV/Next.js jail roster with bounded `?page=<n>` pagination. It deliberately does not use the direct OCV S3 feed after that feed returned HTTP 403. The source does not label a booking number, so the scraper emits a clearly labelled deterministic key only from its public Inmate ID plus booking timestamp and fails closed if either value is absent. Registered as `scraper_tx_randall` every 120 minutes and added to `REGISTERED_COUNTIES`.
- **Randall parser regression tests** — verify official-card mapping, fail-closed identifier/date handling, source-key stability, and pagination. A bounded local two-page source smoke parsed 10 records on 2026-08-14; production Mongo upsert and alert delivery remain unclaimed until their telemetry is observed.
- **Putnam County, TN public-roster scraper** — paginated ISOMS parser with source-faithful custody, release, charge, and per-charge bond mapping; uses a clearly labeled deterministic surrogate only where the public roster does not expose a booking number. Registered as `scraper_tn_putnam` every 120 minutes and added to `REGISTERED_COUNTIES`.
- **Putnam parser regression tests** — verify public-field mapping, custody status, surrogate-key stability, and pagination. A local public-source smoke parsed 482 records on 2026-08-12. The committed rollout subsequently succeeded and public CRM/host health checks passed; Putnam-specific Mongo upsert and alert delivery remain unclaimed until their telemetry is observed.

### Fixed
- **SC/NC source identity hardening:** added a shared pre-scoring guard that rejects known historical synthetic booking-number formats before writes, alerts, or health metrics. Buncombe and Johnston, NC now require source-provided identifiers rather than name-hash fallbacks. Rebuilt Newberry, SC to discover the current official Sheriff bookings PDF dynamically and retain only its visible `SO`-prefixed source identifiers. Focused source-key and PDF-parser tests cover the new safeguards. Source validation is documented in `docs/recon/SC_NC_SOURCE_VALIDATION_2026-08-14.md`.
- **Deploy timeout budget** — increased the Hetzner job limit to 45 minutes and SSH command limit to 40 minutes after the verified 30-minute cutoff interrupted the `df24815` cold build before restart verification. This is a pending-code fix until its deployment run succeeds.
- **Production checklist truth** — C2 is now live-verified at `$649` from public JSON-LD; B3 write-bond → paperwork and D2 outbound iMessage are explicitly open human-gated smokes rather than partial checkmarks.
- **Scraper identity safeguards:** removed the stale Georgia EAS batch from scheduler registration; it is now an explicit manual reconnaissance utility pending endpoint and source booking-ID revalidation. `P2CBaseScraper` now drops rows that lack a source-provided booking identifier instead of synthesizing a name-derived key, preserving the immutable `County + Booking_Number` deduplication rule. Added focused EAS and P2C identity regression tests, plus Georgia source-validation documentation.
- **Postiz `/auth` 500** — Mastra `mastra_ai_spans` hit Postgres 1600-column limit after every deploy force-recreated `:latest` (postiz-app#1473). Dropped bloated telemetry tables; backend listening on `:3000` again (`/auth` 200, `/api/mcp` 401 without key).
- Deploy no longer `pull` + `--force-recreate` Postiz on every CRM push. Recreate only when `docker-compose.yml` / `social/` change; otherwise repair if `:3000` is down (`scripts/repair_postiz_mastra.sh`).
- Paperwork nginx in repo now matches live: dashboard `:8088` host-aware PIN portal (was a stale `:5310` origin that `setup_nginx_vhosts.sh` would have overwritten).
- DocuSeal healthcheck uses Ruby TCP (image has no `bash`).
- Paperwork portal routes accept HEAD so probes are not 404.
- SwipeSimple link unit test no longer requires a live `MONGODB_URI`.

## [2.20.0] — 2026-08-12 (official host inventory + edit on VPS)

### Added
- Canonical hostname registry `config/subdomains.py` + `docs/SUBDOMAINS.md`
- OpenCut on the VPS: `opencut/Dockerfile` + compose profile `edit` (postgres / redis / web)
- `nginx/edit.shamrockbailbonds.biz.conf` → `127.0.0.1:5320` (full HTTPS, Docker, not laptop Tailscale)
- `setup_nginx_vhosts.sh` now replaces TLS vhosts when the source already has cert paths (unblocks Tailscale → Docker origin cutover)
- OpenCut Docker build patches archived `opencut-classic` (`isShortcutKey` + TS ignore) so `next build` succeeds
- OpenCut runtime now supplies Marble + Freesound env strings so `/editor/*` does not 500 on Zod validation
- `nginx/` holds every VPS vhost (`leads` `sign` `paperwork` `social` `edit` `trape` `bb`)
- `scripts/check_subdomains.py` · `scripts/setup_nginx_vhosts.sh` · `tests/test_subdomains.py`

---

## [2.19.1] — 2026-08-04 (Mem0 long-term memory for Shannon)

### Added
- `dashboard/services/mem0_service.py` — Mem0 REST integration (httpx), GAS-compatible
  - Env: **`MEMO_API_KEY`** (same as GAS Script Property) or alias `MEM0_API_KEY`
  - `user_id` = last 10 phone digits (shares memories with voice Shannon / ElevenLabs)
  - Fail-open when key missing or API errors
- Agent Brain: search Mem0 before auto-reply; inject KNOWN FACTS; store exchange after reply
- `GET /api/agent-brain/memory/status` · suggest/summary prompts enriched with Mem0 facts
- Tests: `tests/test_mem0_service.py`

### Ops
- Copy `MEMO_API_KEY` from portal GAS Script Properties into leads production env (not in repo)

---

## [2.19.0] — 2026-08-04 (NC waves 4–7 · CT harden · fleet 269 · data hygiene)

### Added
- **NC waves 4–7** → **47** NC scrapers: Pitt, DCN cluster (Moore/Lee/Halifax/Richmond/Carteret), Craven, Randolph, Catawba, Caldwell PDF, Chatham/Stanly OCV, Orange PDF
- Shared bases: `scrapers/dcn_base.py` (DevExpress), `scrapers/ocv_inmates_base.py` (OCV S3 inmates.json)
- Superadmin **Data Hygiene** API + UI (`/api/admin/hygiene/*`) — purge test junk, repair mismatches
- Mongo M0 oldest-first retention + upsert validation (`last_seen` / `scraped_at`)

### Hardened
- **CT Statewide dockets** + **CT DOC** (`curl_cffi`, list-first DOC A–Z, record caps)
- Multi-State Ops / Scraper Health / stats **registry-first** live KPIs (all 10 states)

### Docs
- Authoritative scale **269** (GA74 · FL67 · SC46 · NC47 · TX15 · TN9 · LA4 · AL3 · CT2 · MS2) in `STATUS.md`, `AGENTS.md`, `ROADMAP.md`, `README.md`, registries, `MULTI_STATE_SCRAPER_ROADMAP.md`

### Scale
- `REGISTERED_COUNTIES` → **269** (was 256 at 2.18.0)

---

## [2.18.0] — 2026-07-26 (Wave-3 NC/TN/TX scrapers → 256)

### Added — 9 county scrapers (registered + scheduled)
| County | State | Platform | Smoke (one-shot) |
|--------|-------|----------|-----------------:|
| **Johnston** | NC | ColdFusion jailsearch | ~296 |
| **Buncombe** | NC | Police-to-Citizen SPA | browser/SPA (strict parse) |
| **Onslow** | NC | P2C + FingerprintJS | 0 when portal dead/sinkhole (fail closed) |
| **Montgomery** | TN | MCSO JSON inmates | ~600 |
| **Sumner** | TN | MyOCV `SumnerInmates.json` | ~702 (charges+bond) |
| **Williamson** | TN | JailTracker | CAPTCHA/browser on VPS |
| **Cameron** | TX | CCSO HTML roster | ~963 |
| **Galveston** | TX | P2C jqGrid `jqHandler.ashx?op=s` `t=ii` | ~1155 |
| **Brazoria** | TX | Tyler Odyssey JailAccess `*/*` wildcard | ~198 |

- `main.py` registers `scraper_nc_*` / `scraper_tn_*` / `scraper_tx_*` jobs
- `REGISTERED_COUNTIES` labels for Scraper Health / Multi-State Ops (**256** total)
- Registry docs: NC / TN / TX · regression test wave-3 set

### Fixed
- **Galveston**: was thin P2C HTML wrapper (0 rows); now paginated jqGrid JSON POST
- **Sumner**: HTML list was only ~10/page; now full OCV S3 JSON with charge/bond parse
- **Brazoria**: Odyssey requires first+last; `*/*` wildcard + parse name from sibling cells

---

## [2.17.1] — 2026-07-26 (FL Wave-2 counties on registry + frontend)

### Fixed — Finished FL scrapers missing from dashboard fleet UI
Sixteen Wave-2 FL counties were **scheduled in `main.py`** but absent from
`REGISTERED_COUNTIES`, so Scraper Health / Multi-State Ops / dropdowns never
listed them (ops could not Run / Pause / see health).

**Added to registry (now FL 67/67 · total 247):** Baker, Bradford, Calhoun,
Franklin, Gilchrist, Gulf, Hamilton, Holmes, Jefferson, Lafayette, Levy,
Liberty, Madison, Union, Wakulla, Washington.

Also:
- Normalize `St. Johns` / `St. Lucie` slugs to `st_johns` / `st_lucie` (strip
  periods) in `scraper_id`, trigger keys, and `_resolve_job_id` so Run-Now
  matches the scheduler job id.
- Regression test: `tests/test_registered_counties_coverage.py`.

---

## [2.17.0] — 2026-07-26 (iMessage replies + Family Tree + scraper Run JSON)

### Fixed — iMessage replies not showing on desktop
Root causes (verified against live BlueBubbles **Server v1.9.9**):
- Inbox poller used **`GET /api/v1/message`** which returns **404** on modern BB Server.
  Official path is **`POST /api/v1/message/query`** (same as BB client / community guides).
- Webhook handler expected nested `data.message`; BB posts the message **as** `data`.
- Background poller only ran when auto-reply `enabled=true` (default **false**), so inbound
  was never ingested when AI auto-reply was off.
- Optional `BB_WEBHOOK_SECRET` rejected unsigned BB webhooks (BB does not send HMAC by default).

Fixes:
- `bb_private_api.py` — `get_messages` / `get_chats` / `get_chat_messages` use POST query APIs.
- `bb_webhook_receiver.py` — `_extract_bb_message()`, soft HMAC, better handle/phone parsing.
- `imessage_automation.py` — always poll inbound; thread endpoint **hydrates from BB** into Mongo.
- `sl-imessage.js` — debounced SSE refresh; cache bump `?v=7`.

**Versioning note:** BlueBubbles **App** `v2.0.0+89` is the phone/desktop *client* rewrite —
it is **not** a server upgrade. Mac server latest remains **1.9.9** (already deployed). See
`docs/BLUEBUBBLES_VERSIONING.md`.

### Added — Family / Relationship Network (1st–2nd degree)
- Models + service + API: `family_tree.py`, `family_tree_service.py`, `family_tree_api.py`
  (`GET /api/family-tree/graph/{name}`, `POST/DELETE /relationship`, list relationships).
- Frontend: Intelligence → **Family Tree** tab (`sl-family-tree.js`); Active Bonds edit drawer
  panel + open-tree actions. Soft-delete, session dismiss, bond co-indemnitor discovery.

### Fixed — Scraper Health / Multi-State **Run** button JSON errors
- `/api/scraper/run-now` and `run-all` always return JSON on failure (no plain-text 500).
- County+state matching for bare names (`Lee` + `FL` → `Lee (FL)`).
- Global unhandled exception handler returns JSON for API routes.
- `sl-health.js` / `sl-multi-state.js` safe JSON parse; pass `state` on Run.

### Fixed / improved — OSINT + collateral + health tab wiring
- OSINT: optional subject ID (ad-hoc scans), always-visible phone/email, PDF export per scan row.
- `collateral_api.py` — FastAPI `Request` typing so the router imports (was silent-missing).
- Scraper Health tab now loads `SLHealth` fleet table + Service Control.

---

## [2.16.1] — 2026-07-20 (SSE publisher coverage — dead listeners wired)

### Fixed — Frontend SSE listeners with no backend publisher
The dashboard subscribed to several named events that no backend code ever published,
leaving those real-time flows dark even after the 2.16.0 named-dispatch fix:
- **`message_received` + `new_reply`** — published from `bb_webhook_receiver.py` on inbound
  BlueBubbles messages (matched replies fire both; unmatched inbound fires
  `message_received` for triage). Live iMessage inbox refresh + prospect badge now work.
- **`bond_written`** — published from `bonds.py` on `/bonds/record` (retro entry) and on
  successful `/write-bond` GAS forwarding.
- **`new_intake`** — published from the Wix intake webhook after `_normalize_intake`.
- **`rearrest_detected`** — published from `rearrest_detector.py` per new alert.
- **`court_reminder_sent`** — published from `court_reminder_service.py` per delivered
  reminder.
- **`bond_fta_detected`** — published from `fta_alert_service.py` per new FTA.
- `tests/test_sse_publisher_coverage.py` — contract test failing the build if any frontend
  listener ever loses its backend publisher again (documented exemptions for the scraper
  webhook relay and the `payment_confirmed` legacy alias).

### Fixed — PII + misc
- Court reminder logs and the bond-recorded log line now mask phone numbers (last-4).
- `bond_lifecycle.py` deprecated naive `datetime.utcnow()` → timezone-aware UTC.
- `STATUS.md` last-verified refreshed.

---

## [2.16.0] — 2026-07-20 (Ecosystem data-flow hardening)

### Fixed — Critical scraper crashes (38 GA/SC counties)
- `scrapers/interopweb_base.py` + `scrapers/smartcop_base.py` built `ArrestRecord` with
  lowercase kwargs the dataclass rejects (`TypeError`), silently zeroing out ~35 InteropWeb
  GA counties and 3 SmartCOP counties every run. Now use canonical PascalCase schema with
  `Full_Name`, `Status`, `Detail_URL`, and stringified `Bond_Amount`.
- `BaseScraper.__init__` now provides `self.logger` — both bases called `self.logger.*`
  which raised `AttributeError` even inside their own error handlers.
- `tests/test_platform_base_parsers.py` — raw-HTML payload regression tests for both bases.

### Fixed — Real-time SSE layer was silently dead
- `dashboard/routers/events.py` published every domain event as generic SSE `event: message`,
  but `sl-core.js` subscribes with named listeners (`addEventListener('new_arrest')` …) which
  only fire on a matching event name — so no toasts/badges/activity ever reached the UI.
  Events now dispatch under their domain name; keep-alive renamed `ping` → `heartbeat` to
  match the frontend listener. `tests/test_sse_named_events.py` locks the contract.

### Changed — Uniform scraper → dashboard event flow
- Promoted Lee County's private webhook broadcast into `BaseScraper.run()`:
  every scraper now emits `new_arrest` / `hot_lead` SSE events for genuinely NEW records
  (writer-confirmed upserts, capped per run) and `scraper_error` on failure, with `state` +
  `county_label` for multi-state display. Removed the Lee-only `_broadcast_new_arrests`.
- `MongoWriter.write_records` returns `new_record_indexes` so only fresh bookings broadcast.

### Changed — State-aware idempotency (Idempotent Writes axiom)
- Arrests natural key is now `(state, county, booking_number)` — the legacy
  `(county, booking_number)` unique index let Lee (GA)/Lee (SC) records collide with
  Lee (FL). Legacy index dropped automatically; docs missing `state` backfilled to FL.
- `scraper_status` unique index now `(state, county)` — the bare-county unique index threw
  `DuplicateKeyError` for GA/SC counties sharing an FL name, dropping their status writes.
- State propagation fixed in `eas_base` (30 GA counties defaulted to FL), `jailtracker_base`
  (hardcoded FL for SC Chester/Greenwood + GA Dawson/Pickens), `socrata_base`,
  `xml_feed_base`, and `counties_ga/eas_batch_runner` (`state="GA"`).
- `tests/test_state_aware_dedup.py` locks filter shape, FL default, and upsert reporting.

### Fixed — Router registration observability
- `dashboard/routers/__init__.py` records import failures in `FAILED_ROUTER_MODULES` and
  logs CRITICAL (a failed module silently removes its whole endpoint group from the API).
- `/health` returns 503 `degraded` with the failed-module map — previously `geo`, `tracking`,
  and `wix_cms` could vanish without any signal (missing `aiohttp`/`python-multipart` deps).
- Missing `JSONResponse` imports fixed in `geo.py`, `tracking.py`, `wix_cms.py` (error paths
  crashed with `NameError` instead of returning their intended 4xx/5xx JSON).

### Fixed — SOC II / PII logging + misc
- New `mask_phone()` helper (`dashboard/routers/helpers.py`); full phone numbers no longer
  written to logs in `bonds.py` (release flow), `paperwork.py` (packet delivery), and
  `bb_client.py` (9 log sites now last-4-digits only).
- `accounting.py` SwipeSimple→ledger mirror used a fragile `locals()` probe for
  `booking_number` that could bind an unrelated variable — now uses the txn document value.
- Removed duplicate `publish_event` import in `webhooks.py` (F811).

## [2.15.0] — 2026-07-16 (APE + Lead Explorer / scraper-status harmony)

### Added — Autonomous Proxy Engine (APE)
- `scrapers/proxy_engine.py` — Warren residential, S5W2C mobile, Stormsia free fallback with health gating.
- `scrapers/proxy_validator.py` — proxy validation helpers.
- `deployment/warren_hub_deploy.sh` / `warren_node_enroll.sh` — real Warren v0.4.x tarball assets + correct CLI.
- `docs/APE_INTEGRATION_GUIDE.md`, `docs/SELF_HOSTED_PROXY_ARCHITECTURE.md` — production VPS `178.156.179.237`.
- `.env.example` APE vars (`WARREN_*`, `S5W2C_*`, `STORMSIA_*`).
- `tests/test_ape_integration.py` — 29 unit tests (Warren/S5W2C/Stormsia/BaseScraper).

### Fixed — Dashboard reflects live scrapers
- `/api/status` + `/api/scraper-health` join bare Mongo keys (`Lee`) to `County (ST)` labels without cross-state collisions.
- Multi-State Ops KPIs use the same multi-key status index (FL/GA/SC/NC/TN/TX/LA).
- Lead Explorer defaults to `scraped_at` desc, shows scrape freshness, auto-refreshes, county options as labels.
- `MongoWriter.upsert_scraper_status` stores `state` + `county_label` + `scraper_id` (BaseScraper passes them).

## [2.14.0] — 2026-07-15 (TN / TX / LA wave-1 scrapers)

### Added — Scrapers
- **TN wave-1:** Davidson (DCSO live ~2.8k), Knox (letter roster), Shelby (IML TLS-hardened stub).
- **TX wave-1:** Bexar (Central Magistrate 24h), Dallas (official jaillookup grid), Harris (browser A–Z).
- **LA wave-1:** Orleans (OPSO partial), Lafayette (365Labs captcha-aware scaffold).
- Registries: `docs/TN_COUNTY_REGISTRY.md`, `docs/TX_COUNTY_REGISTRY.md`, `docs/LA_COUNTY_REGISTRY.md`.

### Changed — Core / Dashboard
- `main.py` registers TN/TX/LA scrapers (`tn_*`, `tx_*`, `la_*` CLI keys).
- `REGISTERED_COUNTIES` → **206** (was 198); Multi-State Ops `ACTIVE_STATES` includes TN/TX/LA.
- Lead Explorer + Bond Intel + Multi-State UI surface TN/TX/LA filters and colors.

## [2.13.0] — 2026-07-14 (Docs truth sync + multi-state harmony)

### Changed — Documentation
- **Authoritative scale:** 198 registered scrapers (51 FL, 74 GA, 46 SC, 27 NC) in `STATUS.md`, `AGENTS.md`, `ROADMAP.md`, `README.md`, `DATA_MODEL.md`, `GEMINI.md`.
- Roadmap phases **1d–1g** (SC full register, NC wave-1, Multi-State Ops, remaining Palmetto scaffolds).
- Multi-state identity rules documented for agents (`scraper_<st>_<county>`, CLI prefixes).

## [2.12.0] — 2026-07-14 (Dashboard multi-state + NC visibility)

### Added — Dashboard
- **North Carolina** on Multi-State Ops (KPI cards, registry filter, charts) and Bond Intelligence.
- Lead Explorer **state** filter + column (FL/GA/SC/NC).
- `REGISTERED_COUNTIES` expanded to full SC (46) + NC wave-1 (27); `parse_registered_county` / trigger-key helpers.
- `/api/ops` registry scans `counties_nc/`; state summary always surfaces FL/GA/SC/NC.

### Changed — Core
- Scraper run-now/run-all emit state-prefixed trigger keys (`nc_mecklenburg`, `sc_lee`).
- Scheduler `_resolve_job_id` accepts `County (ST)` labels.
- Leads query parses `Mecklenburg (NC)` → `{county, state}`.

## [2.11.0] — 2026-07-14 (SC full coverage + NC wave-1 + state-prefixed IDs)

### Added — Scrapers
- **SC:** remaining counties → **46/46** modules; hardened Charleston, Greenville, Richland, Florence, York, Horry, etc.
- **NC wave-1:** 27 counties (Southern SW, Zuercher, P2C, Mecklenburg/Durham scaffolds).
- Platform bases: `kologik_base.py`, `new_world_base.py`, `odyssey_base.py`; Southern SW / Zuercher / P2C hardening.
- Scaffold packages: `counties_tn/`, `counties_tx/`, `counties_ct/`, `counties_la/`, `counties_ms/`.
- Docs: `MULTI_STATE_SCRAPER_ROADMAP.md`, `SC_COUNTY_REGISTRY.md`, `NC_COUNTY_REGISTRY.md`, `NC_RECON_RESULTS.md`.

### Changed — Core
- `BaseScraper.state` + non-FL `scraper_id` form `scraper_<st>_<county>` (FL legacy preserved).
- `main.py` state-aliased imports (GA_/SC_/NC_); scheduler multi-state `run_now` resolution.

### Added — Dashboard (prior same week)
- Multi-State Ops tab + `/api/ops/*`; Bond Intelligence tab; Beaufort XML live path; defendants `booking_number` TypeError fix.

## [2.10.0] — 2026-07-11 (South Carolina Expansion Phase 1e)
### Added — Scrapers
- **SC Custom HTML Stubs**: Built and registered 15 custom HTML scraper stubs for the remaining confirmed SC portals:
  - Tier 1 (High Value): Greenville, Charleston, Richland, Horry, York, Beaufort, Aiken
  - Tier 2: Florence, Darlington, Marion, Newberry, Berkeley, Bamberg, Hampton, Jasper
### Changed — Core
- **Scheduler**: Registered 15 new SC scrapers in `main.py` (now tracking 31 SC counties total).
### Changed — Documentation
- **Scale Update**: System now tracks 191 total active scrapers (52 FL, 108 GA, 31 SC).

## [2.9.0] — 2026-07-11 (South Carolina Expansion Phase 1d)
### Added — Scrapers
- **South Carolina Recon**: Executed parallel recon across all 46 SC counties.
- **Base Class Reuse (SC)**: Built 16 new South Carolina scrapers leveraging existing base classes:
  - Zuercher (8): Anderson, Cherokee, Colleton, Kershaw, Laurens, Oconee, Pickens, Union
  - JailTracker (2): Chester, Greenwood
  - Southern Software (2): Chesterfield, Dorchester
  - P2C (2): Lee, Lexington
  - New World (1): Lancaster
  - SmartCOP (1): Sumter
### Changed — Core
- **Scheduler**: Registered 16 new SC scrapers in `main.py`.
### Changed — Documentation
- **Scale Update**: System now tracks 176 total active scrapers (52 FL, 108 GA, 16 SC).
- **Registry**: Added `SC_RECON_RESULTS.md` documenting the portal status of all 46 counties.

## [2.8.0] — 2026-07-11 (Georgia Expansion Phase 1c - Track C)
### Added — Scrapers
- **Track C (Deep Recon)**: Built 60 new Georgia county scrapers based on parallel recon results.
- **InteropWeb Base Class**: Created `interopweb_base.py` to handle the standard HTML table format used by 35 rural Georgia counties.
- **SmartCOP Base Class**: Created `smartcop_base.py` to handle ASP.NET ViewState POSTs for Putnam, Sumter, and Taylor counties.
- **EAS Batch Expansion**: Added McDuffie, Meriwether, and Warren to `eas_batch_runner.py` (now 30 counties).
- **Base Class Reuse**: Added 10 Tyler/New World counties, 3 Zuercher counties, 4 P2C counties, and 2 JailTracker counties.
### Changed — Core
- **Scheduler**: Registered 57 new standalone scrapers in `main.py`.
### Changed — Documentation
- **Scale Update**: System now tracks 160 total active scrapers (52 FL, 108 GA).
- **Registry**: Updated `GEORGIA_COUNTY_REGISTRY.md` and added `GEORGIA_RECON_TRACK_C.md` with full discovery results.

## [2.7.0] — 2026-07-11 (Georgia Expansion Phase 1c - Track A & B)
### Added — Scrapers
- **Track A (Base Class Reuse)**: Added 6 new Georgia counties using existing base classes:
  - Houston, Floyd, Catoosa (Zuercher)
  - Decatur, Lee, Oglethorpe (Southern Software)
- **Track B (Custom HTML)**: Added 4 high-value Georgia county custom parsers:
  - Gwinnett (SmartWebClient ASP.NET ViewState POST)
  - Richmond (ColdFusion POST)
  - Glynn (Custom HTML)
  - Cobb (Stubbed pending backend recovery)
### Changed — Core
- **Scheduler**: Added `run_eas_batch` as a standalone APScheduler job for the 27 EAS counties. Registered all 10 new Track A & B scrapers with tier-appropriate intervals (30-120 mins).
### Changed — Documentation
- **Registry**: Updated `GEORGIA_COUNTY_REGISTRY.md` to mark 10 new counties as Active.
- **Core Docs**: Updated `README.md`, `ROADMAP.md`, `STATUS.md`, `AGENTS.md`, `DATA_MODEL.md`, and `GEMINI.md` to reflect the new scale: 100 total scrapers (52 FL, 48 GA).

## [2.7.0] — 2026-07-08 (Super CRM hub + security hygiene + docs truth)

### Added
- `/api/crm/health`, `/api/crm/overview`, `/api/crm/pipeline`, `/api/crm/search` — Super CRM hub.
- Omnibar uses CRM search (fallback to match-manager).
- `scripts/check_ecosystem_secrets.py` — cross-repo env presence + shared key fingerprints.
- `docs/SUPER_CRM.md`, `docs/ECOSYSTEM.md`, `STATUS.md`.
- Expanded Mongo indexes for active_bonds, intake, indemnitors, tasks, payments, matches.

### Security
- Scrubbed hardcoded Mongo URIs and BlueBubbles passwords from one-off scripts.
- Removed tracked session cookie dumps; tightened `.gitignore`.
- Wix intake + scraper event webhooks **fail closed** if secrets missing.
- Production can require `DASHBOARD_PIN` / `SECRET_KEY` (no open dashboard by default when configured).

### Docs
- Clarified product boundary: this repo is bond Auto-CRM; school LMS is separate.
- Phase 18 roadmap: true phone→autopilot with explicit human gates (next).

### Ops still required
- VPS deploy of this release; BlueBubbles office reliability; rotate any previously leaked credentials.

---

## [2.6.0] — 2026-05-27 (Dashboard Nesting Fix + Surety Normalization + Doc Refresh)

### Fixed — Dashboard

- **Tab nesting bug (Command Center)** — Removed 4 orphan HTML lines (duplicate "No repeat offender alerts" block) that prematurely closed `#tabCommand`, causing the Bond-Ready Queue, In-Custody by County, and Activity Feed to render on every tab instead of just Command Center.
- **Tab nesting bug (Analytics)** — Removed extra `</div>` in the Analytics tab's County Performance Table panel that prematurely closed `.container`, causing the ApexCharts row (Sparkline, Treemap, Risk Heatmap) to float outside the tab. This also threw off div depth for all 11 subsequent tabs (Intelligence through Enrichment), rendering them at depth 0 instead of 1.
- **Surety normalization** — Fixed `$switch` + `$regexMatch` aggregation in `analytics.py` and `reports.py` to map all "OSI" and "Palmetto" variants (case-insensitive) to canonical surety names. Prevents "osi" and "OSI" from appearing as separate sureties in analytics.

### Fixed — Scrapers

- **Sarasota County scraper** — Fixed `scrape()` to properly navigate to the "Current Inmates" tab, handle AJAX-loaded table data, parse the detail-page link structure, and extract all 39 ArrestRecord fields.

### Changed — Documentation

- **`README.md`** — Complete rewrite with accurate metrics: 52 scrapers, 66 API modules, 45 services, 45 JS modules, 9 CSS files, 21 dashboard tabs, 36 agent skills. Updated architecture diagram, project structure, codebase metrics table, and all tab descriptions.
- **`GEMINI.md`** — Updated all codebase metrics to current counts.
- **`ROADMAP.md`** — Updated scraper count (51→52), corrected remaining counties (17→15).
- **`CHANGELOG.md`** — Added v2.6.0 entry (this).

### Verified

- HTML nesting: all 21 `tab-content` divs open at depth 1, final depth 0, zero negative-depth lines.
- Zero duplicate HTML IDs across 718 unique IDs.
- All 42 local script references resolve to existing files.
- All 66 router files + 45 service files compile cleanly (zero syntax errors).
- All 9 CSS files have balanced braces.

### Metrics Standardized

All documentation now consistently references: 52 scrapers · 66 API modules · 45 services · 45 JS modules · 21 dashboard tabs · 36 agent skills · 16 MongoDB collections

---

## [2.5.0] — 2026-05-15 (Documentation Suite Standardization)

### Added — Documentation

- **`CONTRIBUTING.md`** — Development workflow, code conventions (Python/JS/CSS), commit format, PR process, deployment guide
- **`docs/README.md`** — Documentation index mapping all 30+ docs to purpose and audience
- **`docs/ARCHITECTURE.md`** — System architecture: Docker services, data flow diagrams, external integrations, security model, codebase metrics
- **`docs/API_REFERENCE.md`** — REST API reference covering 200+ endpoints across 61 API modules
- **`docs/DEPLOYMENT.md`** — Production operations: 3 deploy methods, Docker ops, Nginx, health checks, troubleshooting, backup/recovery
- **Agent docs (6 new):** `analyst-agent.md`, `watchdog-agent.md`, `discharge-monitor-agent.md`, `outreach-agent.md`, `court-clerk-agent.md`, `shannon-agent.md`, `rearrest-detector-agent.md`, `contact-finder-agent.md`, `data-retention-agent.md` — all 15 agents now have dedicated documentation

### Changed — Documentation

- **`README.md`** — Complete rewrite: accurate metrics (51 scrapers, 61 API modules, 36 services, 42 JS modules, 15 tabs), updated architecture diagram with Traccar GPS, comprehensive project structure tree
- **`SECURITY.md`** — Complete rewrite: secrets management, PII protection, authentication, network security, audit trails, scraping ethics, data retention, incident response
- **`AGENTS.md`** — Updated metrics (49→61 API, 21→36 services, 32→42 JS), restored architecture diagram, added Traccar
- **`GEMINI.md`** — Updated all metrics, added Traccar Docker service row
- **`ROADMAP.md`** — Updated scraper count (50→51), updated timestamp
- **`DATA_MODEL.md`** — Updated timestamp

### Archived

- Moved stale root-level docs to `docs/archive/2026-05/`: `Antigravity_Handoff_May06.md`, `BlueBubblesApp_Recommendations.md`, `DEPLOY_COMMANDS.md`, `DEPLOY_NOTES.md`

### Metrics Standardized

All documentation now consistently references: 51 scrapers · 61 API modules · 36 services · 42 JS modules · 15 dashboard tabs · 34 agent skills · 16 MongoDB collections

---

## [2.4.0] — 2026-05-08 (Documentation Overhaul + POA Modal Fix)

### Fixed

- **POA Inventory Modal** (`styles.css`) — Fixed CSS specificity conflict where `.inv-overlay:not(.active)` forced `display: none !important`, but JS uses `.show` class. Changed selector to `:not(.show)`. The "Click to manage POA inventory" banner now correctly opens the modal.
- **`.env.example`** — Corrected `BLUEBUBBLES_URL_0178` to actual ngrok permanent tunnel URL (`pseudospherical-etta-untactually.ngrok-free.dev`). Removed incorrect Cloudflare Tunnel references.

### Added — Frontend (via Manus commit `9881188`)

- **Destructive drop confirmation** (`sl-active-bonds.js`) — FORFEITED / SURRENDERED Kanban drops now show a confirmation modal before the API call. Optimistic update reverts on cancel or API failure.
- **Kanban CSS animations** (`sl-overhaul.css`) — Card enter animation with 0.04s per-child stagger, dragging card rotates -1deg, drop zone pulses, alert cards pulse left border, column count badge pops on update.
- **Mobile Kanban** (`sl-overhaul.css`) — Scroll-snap (85vw per column, touch-friendly).
- **Post-save Kanban re-render** (`sl-record-bond.js`) — `SLKanban.render()` called after successful bond save.

### Changed — Documentation

Comprehensive audit and rewrite of all 7 coordination documents to reflect actual codebase state:

- **`GEMINI.md`** — Updated all counts (50 scrapers, 49 API modules, 32 frontend modules, 34 skills, ~25,700 frontend LOC), corrected BlueBubbles to ngrok tunnel.
- **`AGENTS.md`** — Added 3 new agents (Shannon, Re-Arrest Detector, Data Retention), updated all statuses to Live, corrected architecture diagram (Quart not Flask), expanded env vars table.
- **`ROADMAP.md`** — Added Phases 13–15 (Kanban, Court Automation, Dashboard Overhaul), updated all phase descriptions with current file references.
- **`DATA_MODEL.md`** — Complete rewrite with 16 MongoDB collections, full schema definitions, key indexes, and data flow rules.
- **`BRAND.md`** — Updated agent table (all 14 agents Live), added public URL + ngrok tunnel to identity table, corrected frontend LOC.
- **`README.md`** — Major rewrite: 15 tabs (was 10), 32 JS modules (was 11), ~25,700 frontend LOC (was 17,600), 49 API modules (was 30+), 34 skills (was 16), 15 phases all complete, expanded project structure tree.
- **`CHANGELOG.md`** — Added v2.4.0 entry (this).

---

## [2.3.0] — 2026-05-08 (Kanban Board + POA Inline Edit + Status Audit Trail)

### Added — Frontend

- **Bond Kanban Board** (`sl-active-bonds.js` → `SLKanban` IIFE module) — full drag-and-drop view with 6 status columns (Active, Monitoring, Alert, Exonerated, Surrendered, Forfeited). Drag a card to change status; touch-device fallback via tap-and-hold. Toggle between Table and Kanban via the new `☰ Table / ⬛ Kanban` button group in the Active Bonds toolbar.
- **POA Inline Edit** — new `POA` column in the table view shows the current POA number with a `⇄` swap button. Kanban cards also display the POA badge with a swap button.
- **POA Quick-Swap Modal** (`SLKanban.openPoaSwap`) — fetches available POA inventory for the bond's surety, displays a scrollable list of available POAs, and calls `PATCH /api/poa/reassign` on confirm.
- **Status History Modal** (`SLKanban.loadStatusHistory`) — fetches `GET /api/active-bonds/<booking>/status-history` and renders a timeline of all status transitions with timestamp, actor, and optional note.
- **Reinstated status** — added to the status dropdown in the table row and as a Kanban column.
- **View toggle buttons** (`☰ Table` / `⬛ Kanban`) added to the Active Bonds toolbar.
- **Status History button** (`📋 History`) added to each table row's action group.
- **Kanban CSS** appended to `sl-overhaul.css` — columns, cards, drag-over indicators, POA badge, score pills, risk badges, touch-drag fallback, and responsive scroll.

### Added — Backend (`app.py`)

- **`PATCH /api/active-bonds/<booking>/status`** — now appends to `status_history` array (timestamp, old status, new status, actor, note), auto-releases POA inventory on `exonerated`/`surrendered`/`forfeited`, and accepts optional `note` and `actor` fields.
- **`GET /api/active-bonds/<booking>/status-history`** — new endpoint returning the full `status_history` array for a bond.
- **`PATCH /api/poa/reassign`** — enhanced to also clear `poa_number` on the old bond when `old_booking_number` is provided.

### Fixed

- Table `colspan` updated from 13 to 14 to account for the new POA column.
- `SLKanban.setView()` wired to the view toggle buttons for explicit table/kanban switching.
- `SLKanban` public API now exports `setView` in addition to `render`, `toggle`, `openPoaSwap`, `_confirmPoaSwap`, `loadStatusHistory`, and `init`.

---

## [2.2.0] — 2026-05-08 (BlueBubbles Tunnel Fix)

### Fixed

- **ngrok tunnel** — corrected port from 1880 (Node-RED) to 1234 (BlueBubbles). Configured permanent ngrok static domain (`pseudospherical-etta-untactually.ngrok-free.dev`). iMessage tab now shows Online.
- **`docker-compose.yml`** — added `dns: [8.8.8.8, 1.1.1.1]` to both services to ensure external DNS resolution.
- **`TUNNEL_FIX.md`** — updated to document the ngrok permanent domain setup.
- **`.env.example`** — updated `BLUEBUBBLES_URL_0178` to use the permanent ngrok tunnel domain.

---

## [2.1.0] — 2026-05-01 (Antigravity Tier 1-3 + Library Upgrade Sprint)

### Added — Backend

- **`dashboard/api/discharge_monitor.py`** — Gmail OAuth2 discharge email parser. Scans inbox for court-issued exoneration notices, matches to active bonds by booking number, queues for discharge. Returns `501` stub when Gmail credentials are not configured. See `docs/GMAIL_DISCHARGE_SETUP.md`.
- **`dashboard/api/bonds.py`** — `POST /api/bonds/bulk-exonerate` endpoint. Accepts an array of booking numbers, exonerates all in a single transaction, optionally notifies indemnitors, cancels pending reminders, and releases POA inventory.
- **`dashboard/api/calendar.py`** — `POST /api/calendar/sync-gcal` endpoint. Pushes upcoming court dates to Google Calendar with color-coding, 48h/24h reminders, and full defendant metadata. Returns `501` stub when GCal credentials are not configured. See `docs/GCAL_SYNC_SETUP.md`.
- **`dashboard/api/court_reminders.py`** — `POST /api/court-reminders/auto-scan` endpoint. Scans all active bonds, schedules SMS reminders for court dates within the configured window, skips already-scheduled bonds.
- **`dashboard/services/court_reminder_service.py`** — `auto_scan_and_schedule()` method. Iterates active bonds, calculates days-to-court, schedules Twilio SMS at 7d/3d/1d intervals. Skips bonds already scheduled or with no court date.
- **`scripts/create_indexes.py`** — MongoDB index creation script. Creates compound indexes on `court_date + status`, `booking_number` (unique), `defendant_name`, and `risk_score` across all relevant collections for query performance.

### Added — Frontend

- **`dashboard/sl-active-bonds-ext.js`** — Extended Active Bonds module:
  - Court countdown column with color-coded badges (TODAY/red/orange/yellow/neutral)
  - Column sort on all headers (defendant, county, bond amount, court date, days to court, risk score)
  - CSV export with 14 columns including indemnitor phone and days-to-court
  - Bulk Exonerate modal with select-all, per-bond countdown badges, note field, and notify-indemnitor checkbox
  - Has Indemnitor filter chip (injected into filter bar)
  - Duplicate indemnitor phone detection (alert dialog)
  - Indemnitor cross-link (`openIndemInDefendants`) — navigates to Defendants tab and pre-fills search
- **`dashboard/sl-calendar-ext.js`** — Extended Court Calendar module:
  - Vanilla Calendar Pro mini date-picker sidebar (jump to any date)
  - GCal Sync button → `POST /api/calendar/sync-gcal`
  - Auto-Scan Reminders button → `POST /api/court-reminders/auto-scan`
  - Check Discharge Emails button → `POST /api/discharge/scan`
- **`dashboard/sl-analytics-apex.js`** — ApexCharts advanced analytics (3 new charts):
  - ⚡ Live Revenue Sparkline (30-second auto-refresh, daily average annotation)
  - 🌳 Bond Amount Treemap by county (drill-down: click county → jumps to Calendar tab filtered by county)
  - 🗺️ Risk Score Heatmap by county (4 risk buckets × top 10 counties)
- **`dashboard/sl-lifecycle.js`** — Bond lifecycle timeline panel (slide-in from any tab). Shows full journey: Arrest → Contact → Negotiate → Paperwork → Bond → Court → Discharge.
- **`dashboard/api/lifecycle_timeline.py`** — `GET /api/lifecycle/<booking_number>`. Aggregates all MongoDB collections into a unified chronological event list with stage progression.

### Changed — Frontend

- **`dashboard/sl-defendant-lifecycle.js`** — Fixed iOS Safari touch bug in `openShamrockNotes()`. Added `requestAnimationFrame` + `setTimeout(0)` double-flush before adding `.active` class to prevent touch events being swallowed on first tap.
- **`dashboard/styles.css`** — Added `will-change:opacity`, `isolation:isolate`, `-webkit-transform:translateZ(0)`, `transform:translateZ(0)` to `.slc-modal-overlay` for GPU compositing layer on iOS. Ensures modal opens reliably on touchscreen devices.
- **`dashboard/sl-inventory.js`** — Added `_checkLowStockBanner()`. Shows a fixed-position banner (red for critical ≤2, orange for low ≤5) when any POA tier is running low. Auto-dismisses after 12 seconds. Clicking the banner opens POA Inventory modal.
- **`dashboard/index.html`** — Added CDN links for ApexCharts 3.49.2 and Vanilla Calendar Pro 2.9.10. Added court countdown column header and CSV/Bulk Exonerate toolbar buttons to Active Bonds table. Added ApexCharts row (3 panels) to Analytics tab. Added Bulk Exonerate modal HTML.
- **`dashboard/__init__.py`** — Registered `discharge_monitor_bp` at `/api`.

### Added — Documentation

- **`docs/GMAIL_DISCHARGE_SETUP.md`** — Step-by-step Gmail OAuth2 setup for discharge monitor
- **`docs/GCAL_SYNC_SETUP.md`** — Step-by-step Google Calendar API setup for court date sync
- **`CHANGELOG.md`** — This file
- **`.env.example`** — Updated with all new environment variables

---

## [2.0.0] — 2026-04-27 (Lifecycle Panel + iOS Touch Fixes)

### Added

- `sl-lifecycle.js` — Bond lifecycle timeline panel
- `api/lifecycle_timeline.py` — Lifecycle event aggregation API
- iOS Safari touch fixes across all modal overlays
- Lifecycle button on every defendant card in Active Bonds

---

## [1.x.x] — Prior Releases

See git log for full history of Phase 1 (scraper), Phase 2 (lead scoring), Phase 3 (dashboard MVP), and Phase 4 (bonded case management).

- **Hinds County, MS source-safety repair** — replaced the unverified profile-enriching parser with a registered fail-closed guard after aggregate normal-access validation returned no current listing rows or source IDs. The removed path collected DOB, address, and individual detail pages; the guard emits no records until a listing-only public contract provides complete identity, a source-issued booking/inmate key, and booking date/time. Deterministic no-network safety tests passed locally. Deployment run `31855121732` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Hinds-specific persistence and alert delivery remain unproven.

- **DeSoto County, MS JailTracker source revalidation** — verified the official landing page still requires image-character human verification. The deployed shared JailTracker guard attempts no CAPTCHA solving, proxying, profile retrieval, sensitive-field collection, or synthetic identity construction and emits no records until a listing-only booking-safe contract is separately proven.

- **Forrest County, MS source-safety repair** — replaced the configured official API parser after its endpoint returned HTTP 404 and its implementation used an unsafe `id` fallback without a verified booking timestamp. The registered fail-closed guard emits no records until an official source-issued booking-safe API contract is revalidated. Deterministic no-network safety tests passed locally. Deployment run `31855583732` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Forrest-specific persistence and alert delivery remain unproven.

- **Harrison County, MS source-safety repair** — replaced the opaque configured API parser after its HTTP 200 response exposed no parseable public field contract and its implementation used an unsafe `id` fallback without a verified booking timestamp. The registered fail-closed guard emits no records until an official source-issued booking-safe API contract is revalidated. Deterministic no-network safety tests passed locally. Deployment run `31855845579` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Harrison-specific persistence and alert delivery remain unproven.

- **Jackson County, MS source-safety repair** — retired the prohibited residential-proxy stealth session, CAPTCHA path, profile routes, DOB collection, and synthetic identifiers after direct normal access to the configured official list returned HTTP 403 with access-control markers. The registered fail-closed guard emits no records until an official booking-safe public contract is verified without bypassing controls. Deterministic no-network safety tests passed locally. Deployment run `31856142991` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Jackson-specific persistence and alert delivery remain unproven.

- **Jones County, MS JailTracker source revalidation** — verified the official landing page still requires image-character human verification. The deployed shared JailTracker guard attempts no CAPTCHA solving, proxying, profile retrieval, sensitive-field collection, or synthetic identity construction and emits no records until a listing-only booking-safe contract is separately proven.

- **Lauderdale County, MS JailTracker source revalidation** — verified the official landing page still requires image-character human verification. The deployed shared JailTracker guard attempts no CAPTCHA solving, proxying, profile retrieval, sensitive-field collection, or synthetic identity construction and emits no records until a listing-only booking-safe contract is separately proven.

- **Madison County, MS JailTracker source revalidation** — verified the official landing page still requires image-character human verification. The deployed shared JailTracker guard attempts no CAPTCHA solving, proxying, profile retrieval, sensitive-field collection, or synthetic identity construction and emits no records until a listing-only booking-safe contract is separately proven.

- **Rankin County, MS official-roster repair** — replaced the stale configured API parser, whose domain failed DNS and whose implementation used an unsafe `id` fallback, with a listing-only parser for the official current roster. It requires complete public name, labelled source-issued `ID`, and `Intake` timestamp; it discards age, charges, bond, and profiles. Deterministic tests passed and an aggregate normal-access smoke validated 389 unique booking identities. Deployment run `31857115459` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Rankin-specific persistence and alert delivery remain unproven.

- **DeKalb County, AL source-safety repair** — added a county-level fail-closed guard after the configured Citizen Connect agency `DeKalbCoAL` resolved to the generic directory rather than a DeKalb booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31857452207` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; DeKalb-specific persistence and alert delivery remain unproven.

- **Houston County, AL source-safety repair** — added a county-level fail-closed guard after direct normal access to configured Citizen Connect agency `HoustonCoAL` returned HTTP 403 and exposed no booking-safe broad roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31857743667` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Houston-specific persistence and alert delivery remain unproven.

- **Jackson County, AL source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `JacksonCoAL` resolved to the generic directory rather than a Jackson booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31857994743` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Jackson-specific persistence and alert delivery remain unproven.

- **Jefferson County, AL source-safety repair** — retired the declared residential-proxy stealth path after direct normal access to the configured official New World portal returned HTTP 403. The registered fail-closed guard emits no records until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time without bypassing controls. Deterministic no-network safety tests passed locally. Deployment run `31858284205` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Jefferson-specific persistence and alert delivery remain unproven.

- **Shelby County, AL JailTracker source revalidation** — verified the official landing page still requires image-character human verification. The deployed shared JailTracker guard attempts no CAPTCHA solving, proxying, profile retrieval, sensitive-field collection, or synthetic identity construction and emits no records until a listing-only booking-safe contract is separately proven.

- **Baldwin County, AL source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `BaldwinCoAL` resolved to the generic directory rather than a Baldwin booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31858750433` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Baldwin-specific persistence and alert delivery remain unproven.

- **Cullman County, AL source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `CullmanCoAL` resolved to the generic directory rather than a Cullman booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31859015946` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Cullman-specific persistence and alert delivery remain unproven.

- **Morgan County, AL source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `MorganCoAL` resolved to the generic directory rather than a Morgan booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31859289675` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Morgan-specific persistence and alert delivery remain unproven.

- **Talladega County, AL source revalidation** — verified the Sheriff-branded public Citizen Connect Current Confinements listing through normal access. It exposes booking timing but no visible source-issued booking or inmate identifier on broad cards. No profile route was opened; Talladega remains recon-only and unregistered until a booking-safe listing contract is published.

- **Autauga County, AL source revalidation** — confirmed through the Sheriff’s official site and app announcement that the current Jail Roster is provided through the mobile app, while normal public web access exposes no booking-safe broad roster contract. Autauga remains recon-only and unregistered; no app reverse engineering, proxying, or inferred identity work was performed.

- **Limestone County, AL source revalidation** — verified the Sheriff-linked public Zuercher roster through normal access. Its broad table exposes sensitive fields and arrest timing but no visible source-issued booking or inmate identifier. No profile route was opened; Limestone remains recon-only and unregistered until a booking-safe listing contract is published.

- **Sullivan County, TN source revalidation** — verified the Sheriff-hosted OCV public roster through normal access. Broad cards expose booking time but no visible source-issued booking or inmate identifier and include sensitive content. No detail route, app, or denied feed was used; Sullivan remains recon-only and unregistered until a booking-safe listing contract is published.

- **Bradley County, TN source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `BradleyCoTN` resolved to the generic directory rather than a Bradley booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31860512979` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Bradley-specific persistence and alert delivery remain unproven.

- **Blount County, TN JailTracker source revalidation** — verified the official landing page still requires image-character human verification. The deployed shared JailTracker guard attempts no CAPTCHA solving, proxying, profile retrieval, sensitive-field collection, or synthetic identity construction and emits no records until a listing-only booking-safe contract is separately proven.

- **Sevier County, TN source-safety repair** — added a county-level fail-closed guard after the configured Zuercher hostname failed normal DNS resolution and the currently accessible official ISOMS listing did not expose a verified source-issued booking or inmate identity contract. The guard emits no records until a compliant broad roster is validated. Deterministic no-network safety tests passed locally. Deployment run `31861048094` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Sevier-specific persistence and alert delivery remain unproven.

- **Washington County, TN source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `WashingtonCoTN` resolved to the generic directory rather than a Washington booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31861360339` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Washington-specific persistence and alert delivery remain unproven.

- **Maury County, TN JailTracker source revalidation** — normal public access to the configured official JailTracker landing page returned service-unavailable. The deployed shared guard attempts no CAPTCHA solving, proxying, profile retrieval, sensitive-field collection, or synthetic identity construction and emits no records until a listing-only booking-safe contract is separately proven.

- **Robertson County, TN source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `RobertsonCoTN` resolved to the generic directory rather than a Robertson booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31861791340` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Robertson-specific persistence and alert delivery remain unproven.

- **Hamblen County, TN source-safety repair** — added a county-level fail-closed guard after the configured Zuercher hostname failed normal DNS resolution and the currently accessible official ISOMS listing exposed intake timing but no verified source-issued booking or inmate identity contract. The guard emits no records until a compliant broad roster is validated. Deterministic no-network safety tests passed locally. Deployment run `31862118252` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Hamblen-specific persistence and alert delivery remain unproven.

- **Bedford County, TN source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `BedfordCoTN` resolved to the generic directory rather than a Bedford booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31862395762` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Bedford-specific persistence and alert delivery remain unproven.

- **Coffee County, TN source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `CoffeeCoTN` resolved to the generic directory rather than a Coffee booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31862690586` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Coffee-specific persistence and alert delivery remain unproven.

- **Lincoln County, TN source-safety repair** — added a county-level fail-closed guard after configured Citizen Connect agency `LincolnCoTN` resolved to the generic directory rather than a Lincoln booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed locally. Deployment run `31862982383` completed successfully and public leads `/health`, sign, school, paperwork, and social `/auth` checks were healthy; Lincoln-specific persistence and alert delivery remain unproven.

- **Giles County, TN source-safety repair** — deployed a county-level fail-closed guard after configured Citizen Connect agency `GilesCoTN` resolved to the generic directory rather than a Giles booking roster. The guard emits no records and does not invoke the shared parser until an official broad roster supplies complete identity, a source-issued booking/inmate identifier, and booking time. Deterministic no-network safety tests passed; deployment run `31885691719` completed successfully and public host checks returned 200. Giles-specific persistence and alert delivery remain unproven.

- **Scraper Health dashboard truthfulness** — deployed a source-contract indicator independent of run health. The dashboard now labels explicitly mapped county jobs as **Verified public**, **Fail closed**, **Unverified**, or **History only**; guarded jobs display zero-output intent and no manual-run action. The `/api/scraper-health` response now carries the non-PII `source_state` field. Deployment run `31886059597` succeeded, followed by asset-cache refresh run `31886146568`.
