# 🗺️ Florida County Registry — All 67 Counties
> Master reference for every Florida county jail roster. Updated as scrapers are built and validated.
> **Last Updated:** 2026-12-11 (Collier bot User-Agent; still unverified) | 2026-10-07 (SmartWEB paging, idle-eight, SmartWEB-five) | Original body largely 2026-08-04 | **Active Scrapers:** **67 FL** (full state on `REGISTERED_COUNTIES` + scheduler) · multi-state total **361** (FL **67**) — see root `STATUS.md`. **Architecture note:** FL uses custom scrapers + shared APE proxy / SmartWEB JAIL View helper — not wholesale multi-state platform wrappers. Registration is not `verified_public`.

---

## Legend
| Status | Meaning |
|--------|---------|
| ✅ Active | Scraper running in production (Hetzner VPS, registered in `main.py`) |
| 🔄 Building | Scraper file exists, not yet validated / commented out |
| 🔵 Validated | URL confirmed, scraper not yet built |
| 🟡 Needs Recon | URL unconfirmed, needs manual investigation |
| 🔴 Blocked | Anti-bot, reCAPTCHA, or no public roster |

---

## Tier 1 — SWFL Core (7 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 1 | **Lee** | curl_cffi GET + origin DNS pin (`lee_origin`) + durable cooldown + honest empty/error — sheriffleefl.org public-api | `lee.py` | ✅ Active | 30 min | 2026-09-23 (Mac write smoke 53 ok; self-heal branch) |
| 2 | **Collier** | Arrest report (ASP.NET UpdatePanel), plain verified HTTPS, Collier-only self-identifying bot User-Agent `Mozilla/5.0 (compatible; ShamrockLeadsBot/1.0; +https://www.shamrockbailbonds.biz; public arrest records)`. Owner-approved 2026-12-11 because the grid postback redirects to errorpage.aspx unless the User-Agent starts with `Mozilla/5.0`. `verify=True`, no proxy, no stealth, no browser fingerprint. Bond only from this person's published bond span (charge-text dollars are not a bond; unknown stays blank; a published $0 stays 0). Custody only from this person's published `lblInCustody`, with `status_source` `published_lblInCustody` | `collier.py` | ⏳ **Unverified** until a Leads Ops write smoke. Not `verified_public`. A refused postback still raises `egress_block`. See `docs/recon/FL_COLLIER_BOT_UA_2026-12-11.md` | 75 min | 2026-12-11 |
| 3 | **Charlotte** | **fail_closed 2026-10-09** (Revize roster Cloudflare-challenged from every exit; Clerk search behind reCAPTCHA; `docs/recon/FL_CHARLOTTE_SOURCE_RECON_2026-10-09.md`; relay skips it). Was: Shared Revize roster contract (`revize_roster.py`), **relay-only**: Leads Ops home relay's own residential exit (`CHARLOTTE_EGRESS_MODE=direct`, the only mode), stock Playwright, no proxy / SOCKS / APE / stealth; CF / unverified exit → `EgressBlocked`, nothing written; not on the VPS scheduler (`python main.py --relay-only`, `docs/ops/REVIZE_RELAY_RUN.md`) | `charlotte.py` | 🔴 **Fail closed** (`SOURCE_CONTRACT_VALIDATED=False` + Health `fail_closed`, 2026-10-09). No source request from any path: scheduled/relay runs, FirstAppearanceWatcher, pending-bond recheck, custody recheck, URL ingest / refresh-from-source, dashboard run-now / health check (`config/source_guard.py`). Reopen only with a public roster and a real source booking number; see `docs/recon/FL_CHARLOTTE_SOURCE_RECON_2026-10-09.md` | none (fail_closed; relay `--relay-only` skips it; was 90 min on VPS) | 2026-10-09 recon: Revize roster 403 CF challenge on every path from box, T-Mobile and Comcast; still closed |
| 4 | **Manatee** | **fail_closed 2026-10-09** (Revize roster Cloudflare-challenged from every exit; Clerk court records have case/OBTS numbers, no booking number; `docs/recon/FL_MANATEE_SOURCE_RECON_2026-10-09.md`; relay skips it). Owner directive 2026-11-13: fetch plan is Mac relay, then stealth browser + SolveCaptcha, then fail closed (`scrapers/access_strategy.py`). The flag stays False, so no request is made. Was: Revize roster, **relay-only**: Leads Ops home relay's own residential exit (`MANATEE_EGRESS_MODE=direct`, the only mode), stock Playwright, no proxy / SOCKS / APE / stealth; not on the VPS scheduler (`python main.py --relay-only`, `docs/ops/REVIZE_RELAY_RUN.md`); header-mapped Booking # / Last / First / Middle / Charge / Arrest Date / Released; CF challenge or non-residential exit raises `EgressBlocked` | `manatee.py` | 🔴 **Fail closed** (`SOURCE_CONTRACT_VALIDATED=False` + Health `fail_closed`, 2026-10-09). No source request from any path: scheduled/relay runs, FirstAppearanceWatcher, pending-bond recheck, custody recheck, URL ingest / refresh-from-source, dashboard run-now / health check (`config/source_guard.py`). Reopen only with a public roster and a real source booking number; see `docs/recon/FL_MANATEE_SOURCE_RECON_2026-10-09.md` | none (fail_closed; relay `--relay-only` skips it; was 75 min on VPS) | 2026-10-09 recon: Revize roster 403 CF challenge on every path from box, T-Mobile and Comcast; residential smoke not possible; still closed. 2026-12-02: Released value In Custody (Hold) is In Custody and status_source records that published label; other unknown Released values still fail closed; bond from the listing stays blank; still closed. 2026-12-02: a detail page can store Date of Birth and each desktop Bond Amt. exactly as published, including a published 0; a blank bond stays empty; the mobile table is ignored; still closed |
| 4b | **Manatee Clerk** (separate scope, `Manatee Clerk (FL)`) | Clerk CourtRecords case-type browse (records.manateeclerk.com), plain HTTPS `requests`, honest UA, 2.5 s pacing, 80 detail POSTs per run; FELONY (10) and MISDEMEANOR (35/37) filed yesterday/today; detail is an anti-forgery POST. Court filings, not a booking roster: no booking number. Owner exception (Brendan 2026-10-10). `Booking_Number` blank; internal key `mc_case_v1` = sha256(normalised case number: upper-case, A-Z0-9 only); OBTS is a plain field (filled when it appears, never cleared by a later blank); multi-defendant cases are skipped through the narrow writer path (`core/booking_identity.py`); `case_number` and `obts_number` are their own fields. Charges verbatim, offense / Arrest Summons Served dates per charge, filing date, next court event. Bond only from the Bonds table's bond rows (`""` when none, a published $0 counts). Staff see the source as "Manatee Clerk (court filing)" | `manatee_clerk.py` | 🟡 **Unverified** (Health `unverified`; no `SCRAPER_SOURCE_STATES` entry, with a comment). A challenge / CAPTCHA / 401 / 403 / 429 stops the run (`EgressBlocked`, non-retryable; 5xx / timeouts keep the base retry; no stealth, proxy or impersonation) | 120 min | 2026-10-10 live read from the box: list 200 (11 felony, 11 misdemeanor rows for 10/07–10/08), detail 200, labels as recon; write smoke requested |
| 5 | **Sarasota** | Listing (`cms.revize.com/revize/apps/sarasota/`) is still only `viewInmate.php?id=` (10-digit person PIN) plus name. 2026-11-18 detail recon: `table#data-table` publishes a Court Case Number, a 12-digit Booking Number, and an Intake Date/Time. Owner ruling 2026-11-20: the key is the Court Case Number exactly as published. The Booking Number and the PIN are not keys. Owner directive 2026-11-13: fetch plan is Mac relay, then stealth browser + SolveCaptcha, then fail closed (`scrapers/access_strategy.py`). The flag stays False, so no request is made. Third-party mirror and JailTracker paths stay retired. | `sarasota.py` | ⏳ **Fail closed** (`SOURCE_CONTRACT_VALIDATED=False` + Health `fail_closed`) — detail reopen gate in `scrapers/counties/sarasota_contract.py`; see `docs/recon/FL_SARASOTA_DETAIL_RECON_2026-11-18.md` | 90 min | 2026-11-30: case number is still the key; relay detail URL is viewInmate.php?id=digits only; still closed. 2026-12-02: the detail Date of Birth label maps to DOB; a blank or missing label stays empty; still closed. 2026-12-02: the live panel Date of Birth label in div.col-sm-5 / div.col-sm-7 also maps to DOB; the table-row path remains; still closed |
| 6 | **DeSoto** | DevExpress grid (DrissionPage) — **not** JailTracker | `desoto.py` | ✅ Active | 60 min | 2026-07-16 |
| 7 | **Hendry** | Official OCV S3 `inmates.json`; only id is `inmateID` = `HCSO<YY>MNI<NNNNNN>`, a person (MNI) id, not a booking number | `hendry.py` | 🔴 Fail closed (`SOURCE_CONTRACT_VALIDATED=False`; no person-id keys). See `docs/recon/FL_HENDRY_FAIL_CLOSED_2026-10-08.md` | 120 min | 2026-10-08 |

> **Lee co-signer discovery queue (2026-10-28, PR #280).** A new Lee (FL) arrest upsert sets `indemnitor_discovery.status = queued` inside the same `$setOnInsert`, so the scraper write is never blocked or delayed and a marker error never fails the run (the arrest is still written). The dashboard cron `lee_indemnitor_discovery` claims queued rows later. Candidates are keyed on state + county + booking and are never used for outreach until staff approve them in the lead drawer, and an approval lapses if the candidate's phone, email, address or anchors change. Health stays `unverified` (matrix `candidate_productive`).

> **Lee missed-run alert (2026-10-27, PR #293).** The scheduler alerts when a Lee run is skipped for either of two reasons: `misfire`, when no worker was free within the 25-min grace window, or `max_instances`, when the previous run is still going. The 30-min throttle is per reason and only advances after Slack delivery. Health stays `unverified` (matrix `candidate_productive`).

---

## Tier 2 — Tampa Bay / I-4 Corridor (8 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 8 | **Hillsborough** | httpx direct-first + reCAPTCHA + SOLVECAPTCHA (HCSO login) | `hillsborough.py` | 🔴 Fail closed (`SOURCE_CONTRACT_VALIDATED=False` + Health `fail_closed`): login + CAPTCHA solving + proxy are not allowed. See `docs/recon/FL_RULE_CONFLICT_FAIL_CLOSED_2026-10-14.md` | 90 min | 2026-10-14 |
| 9 | **Pinellas** | Who's In Jail (Blazor Server) booking-date search + Subject Charge Report modal, **relay-only**: stock Playwright Chromium on the Leads Ops home relay's own residential exit (`PINELLAS_EGRESS_MODE=direct`, the only mode), honest bot User-Agent, no patchright / stealth / proxy / impersonation / challenge solving; owner exception (Brendan 2026-10-08 1:38 PM ET); a non-residential exit raises `EgressBlocked` before any browser start | `pinellas.py` | ⚠️ Contract **unverified** (Health default) until a Leads Ops write smoke through the relay; plain HTTP gets only the JS shell (see `docs/recon/FL_PINELLAS_RELAY_ONLY_2026-10-08.md`, `docs/ops/PINELLAS_RELAY_RUN.md`) | relay-only (Leads Ops; was 90 min on VPS) | 2026-10-08 |
| 10 | **Seminole** | NorthPointe Custody Portal DoSearch + detail, plain HTTPS (honest UA, TLS verified, no impersonation; a 403 fails loud as `egress_block`) | `seminole.py` | ⚠️ unverified: box egress gets Cloudflare 403 (2026-10-15); needs a Leads Ops/VPS direct read, else fail_closed. See `docs/recon/FL_SEMINOLE_HONEST_2026-10-15.md` | 90 min | 2026-10-15 |
| 11 | **Orange** | BestJail public JSON — getInmates/<letter> roster + getInmateDetails/getCharges per booking (plain requests, newest first, 7-day window) | `orange.py` | ✅ Active (unverified until write smoke; source `bookingNumber` 8 digits). Published `CourtLocation` is stored on `charge_details.court_location` and booking `Court_Location` (2026-12-08); blank stays empty and a published 0 is kept. Health stays unverified. See `docs/recon/FL_ORANGE_BESTJAIL_2026-10-08.md` | 90 min | 2026-10-08 |
| 12 | **Pasco** | DrissionPage — Cloudflare bypass | `pasco.py` | ✅ Active | 90 min | 2026-04-27 |
| 13 | **Lake** | requests POST `recent_data` + Turnstile token (SolveCaptcha, owner-approved; shared `scrapers/solvecaptcha.py`) | `lake.py` | ✅ `verified_public` (Mac write smoke 17 new; needs SOLVECAPTCHA_KEY) | 90 min | 2026-09-25 |
| 14 | **Hernando** | Custom HTML | `hernando.py` | ✅ Active | 90 min | 2026-04-27 |
| 15 | **Citrus** | Public recent-arrest PDF (source `AR #`) — plain_http + pdfplumber | `citrus.py` | ⚠️ Blocked from the agent box: honest probe HTTP 403 (`egress_block`) on 2026-10-15; needs VPS / Leads Ops validation + write smoke before treating as available (unverified, `recon_only`) | 120 min | 2026-10-15 |

---

## Tier 3 — Central FL / Heartland (6 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 16 | **Polk** | Direct Kendo UI JSON API (SearchJail + GetCharges), plain HTTPS via `plain_http` (honest UA, TLS verified); typed errors, nothing swallowed | `polk.py` | ✅ Active (unverified until write smoke) | 120 min | 2026-10-22 |
| 17 | **Osceola** | Corrections Daily Arrest Report CSV, plain HTTPS (honest UA, TLS verified, no impersonation). The download redirects to legacy-apps.osceola.org, which omits its intermediate certificate, so runs fail loud as `tls_cert_invalid` until the county fixes the chain | `osceola.py` | ✅ Active (unverified; TLS chain hold) | 120 min | 2026-10-15 |
| 18 | **Sumter** | SmartWEB JAIL View (`SCSO<YY>JBN######`, modern AddMoreResults) — plain requests | `sumter.py` | ✅ Active (unverified until write smoke) | 180 min | 2026-10-07 |
| 19 | **Highlands** | Direct OCV JSON API | `highlands.py` | ✅ Active | 120 min | 2026-05-24 |
| 20 | **Glades** | JailTracker | `glades.py` | ✅ Active | 180 min | 2026-04-27 |
| 21 | **Hardee** | Stub — `hardee.py` returns no rows; hardeeso.com inmate search links only the OCV mobile app; OCV `inmates.json` buckets return 403 | `hardee.py` | 🔴 No public web roster (hold) | 120 min | 2026-10-07 |

---

## Tier 4 — Southeast / Treasure Coast (6 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 22 | **Palm Beach** | PBSO ColdFusion blotter, plain HTTPS (honest UA, TLS verified, no browser or impersonation): submits the page's own date form, parses `allresults_` cards only, follows its own pagination with a 3 s pause. Layout drift raises `ParseDriftError`; blocks raise `egress_block`. Honest box probe 2026-10-15: `connection_reset` | `palm_beach.py` | ✅ Active (unverified; `recon_only`) | 120 min | 2026-10-15 |
| 23 | **Broward** | Official BSO arrest search | `broward.py` | ✅ Live — Turnstile Arrest Search name-prefix + paged grid; Mac smoke 2026-09-23 (30 new / status=ok; action=arrest_search); needs `SOLVECAPTCHA_KEY` | 60 min | Writes enabled after contract validation |
| 24 | **Martin** | Direct Tyler Technologies REST API, plain HTTPS (honest UA, TLS verified, no impersonation) | `martin.py` | ✅ Active (unverified) | 120 min | 2026-10-15 |
| 25 | **St. Lucie** | plain HTTPS POST — PHP inmate list (honest UA, TLS verified, no impersonation; source Inmate Id as key, not yet proven to be a booking number) | `st_lucie.py` | ✅ Active (unverified) | 90 min | 2026-10-15 |
| 26 | **Indian River** | IRCSO booking-date search (form POST + `?page=N`) → `/booking-details/<id>` Booking Info (source Booking Number `YYYY-NNNNNNNN`) — plain requests | `indian_river.py` | ✅ Active (unverified until write smoke). See `docs/recon/FL_INDIAN_RIVER_BOOKING_SEARCH_2026-10-08.md` | 180 min | 2026-10-08 |
| 27 | **Okeechobee** | Wix shell page — no public data source | `okeechobee.py` | 🔴 No public roster URL | 120 min | 2026-07-24 |

---

## Tier 5 — East Coast / Space Coast (3 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 28 | **Volusia** | Direct ASP.NET Postback (volusiamug.vcgov.org), plain HTTPS via `plain_http` (honest UA, TLS verified). Status from the published InCustody column; typed errors, nothing swallowed | `volusia.py` | ✅ Active (unverified until write smoke) | 90 min | 2026-10-22 |
| 29 | **Brevard** | BCSO Inmate Search (`/?handler=Search` date window → `Booking #` `YYYY-NNNNNNNN`; detail Bonds/Charges for in-custody rows) — plain requests | `brevard.py` | ✅ Active (unverified until write smoke) | 120 min | 2026-10-07 |
| 30 | **Flagler** | New World InmateInquiry (`InCustody=True` + detail open `Booking` `YYYY-NNNNNNNN`; shared `fl_newworld`) — plain requests | `flagler.py` | ✅ Active (unverified until write smoke) | 120 min | 2026-10-07 |

---

## Tier 6 — North Central FL (5 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 31 | **Alachua** | ASP.NET View All GridView — names/Book Date only, no source booking ID (per-person page shows `MNI #` person ID, not a booking key) | `alachua.py` | 🔴 Fail closed (`SOURCE_CONTRACT_VALIDATED=False`; no invented name keys). See `docs/recon/FL_ALACHUA_FAIL_CLOSED_2026-10-07.md` | 90 min | 2026-10-07 |
| 32 | **Putnam** | SmartWEB JAIL View (`PCSO<YY>JBN######`, legacy AddMoreResults) — plain requests | `putnam.py` | ✅ Active (unverified until write smoke) | 180 min | 2026-10-07 |
| 33 | **Columbia** | Legacy SmartWEB IP returns 503; no replacement public roster URL | `columbia.py` | 🔴 Fail closed (`SOURCE_CONTRACT_VALIDATED=False`) | 120 min | 2026-10-07 |
| 34 | **Suwannee** | SmartWEB JAIL View (`SCSO<YY>JBN######`, modern AddMoreResults) — plain requests | `suwannee.py` | ✅ `verified_public` (Mac write smoke 44 new) | 180 min | 2026-09-25 |
| 35 | **Marion** | curl_cffi + **required residential** (Warren/Tailscale) — jail.marionso.com AWS WAF | `marion.py` | 🔴 Fail closed (`SOURCE_CONTRACT_VALIDATED=False` + Health `fail_closed`): residential proxy + TLS impersonation are not allowed. See `docs/recon/FL_RULE_CONFLICT_FAIL_CLOSED_2026-10-14.md` | 90 min | 2026-10-14 |

> **Note:** Marion fails closed without US residential exit (APE Warren / Tailscale SOCKS). Direct VPS IP is always 403.

---

## Tier 7 — NE FL / First Coast (4 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 36 | **Duval** | JSO / ATIMS inmate search, plain HTTPS via `plain_http` (honest UA, TLS verified; DrissionPage retired). Host omits its intermediate cert, so the honest GET fails `tls_cert_invalid`; SPA behind an ATIMS robot gate (never clicked) | `duval.py` | 🔴 Fail closed (2026-10-21, `docs/recon/FL_DUVAL_HONEST.md`; CoS decision to reopen) | 90 min | 2026-10-21 |
| 37 | **St. Johns** | Stub — `st_johns.py` returns no rows; sjso.org links `/smartwebclient/jail.aspx` but it answers **403** (Cloudflare/nginx) to ordinary access | `st_johns.py` | 🔴 No reachable public roster (hold; no WAF bypass) | 120 min | 2026-10-07 |
| 38 | **Nassau** | New World InmateInquiry — portal serves an incomplete TLS chain (leaf only, GoDaddy G2 intermediate missing); old module used `verify=False` and keyed every row `History` | `nassau.py` | 🔴 Fail closed (`SOURCE_CONTRACT_VALIDATED=False`; owner hold until the chain is fixed or the intermediate is approved). See `docs/recon/FL_67_STATUS_2026-10-08.md` | 120 min | 2026-10-08 |
| 39 | **Clay** | Public detention listing has Name/Booking Date only — no source booking ID | `clay.py` | 🔴 Fail closed (no invented name keys) | 120 min | 2026-10-07 |

---

## Tier 8 — Panhandle (7 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 40 | **Escambia** | SmartWEB JAIL View (`ECC<YY>JBN######`) — plain requests | `escambia.py` | ✅ Active (unverified until write smoke) | 120 min | 2026-10-07 |
| 41 | **Okaloosa** | Inmate Locator public JSON API (`/InmateLocatorAPI/api/Inmates/search` + `/api/Inmates/<bookingNo>`; source bookingNo 10-digit, custodyDate) — plain requests | `okaloosa.py` | ✅ Active (unverified until write smoke). See `docs/recon/FL_OKALOOSA_API_2026-10-08.md` | 120 min | 2026-10-08 |
| 42 | **Bay** | Custom HTML | `bay.py` | ✅ Active | 120 min | 2026-04-27 |
| 43 | **Santa Rosa** | SmartWEB JAIL View (`SRSO<YY>JBN######`) — plain requests | `santa_rosa.py` | ✅ Active (unverified until write smoke) | 120 min | 2026-10-07 |
| 44 | **Walton** | New World InmateInquiry (`InCustody=True` + detail open `Booking` `YYYY-NNNNNNNN`; shared `fl_newworld`) — plain requests | `walton.py` | ✅ Active (unverified until write smoke) | 120 min | 2026-10-07 |
| 45 | **Jackson** | Stub — no public roster | `jackson.py` | ✅ Active | 360 min | 2026-04-27 |
| 46 | **Gadsden** | SmartWEB iframe → `69.21.72.195` (server dead) | `gadsden.py` | 🔴 Upstream dead | 180 min | 2026-07-24 |

---

## Tier 9 — North FL / Rural (4 Counties)
| # | County | JMS / Method | Scraper File | Status | Interval | Last Verified |
|---|--------|-------------|--------------|--------|----------|---------------|
| 47 | **Leon** | requests POST — A-Z iteration | `leon.py` | 🔴 Broken Target (500 Error) | 90 min | 2026-05-24 |
| 48 | **Taylor** | SmartWEB JAIL View (`TCSO<YY>JBN######`) — plain requests | `taylor.py` | ✅ Active (unverified until write smoke) | 240 min | 2026-10-07 |
| 49 | **Dixie** | SmartWEB JAIL View (`DCSO<YY>JBN######`) — plain requests | `dixie.py` | ✅ Active (unverified until write smoke) | 240 min | 2026-10-07 |
| 50 | **Monroe** | JSON API `data.keysso.net/api/arrests` (v2) | `monroe.py` | ✅ Active | 120 min | 2026-07-24 |

---

## Statewide Scaffold Coverage and Source Recon

**All 67 Florida counties now have a local module, a unique `County (FL)` dashboard label, and a runtime scheduler registration.** That operational scaffold is intentionally separate from source-contract validation: registration alone must never be represented as a successful county ingest, Mongo write, or alert.

### Miami-Dade
| County | Module | Runtime state | Source posture |
|---|---|---|---|
| **Miami-Dade** | `miami_dade.py` | Registered, **unverified** (Health `unverified`; matrix `recon_only`; owner exception, Brendan 2026-10-09 9:32 AM ET) | ArcGIS FeatureServer table `miamidade_jail_data` (plain `requests`, every 60 min). It publishes no booking, jail or case number, and its ObjectId/GlobalID are reissued on republish (2026-10-09 08:03 ET: 840 of 841 snapshot rows got a new GlobalID). `Booking_Number` stays blank. Rows are keyed on the approved internal natural key `md_dedupe_v2` = sha256 of normalised defendant + DOB + BookDate (charges excluded, so an amended charge updates in place; without a DOB: defendant + BookDate + full verbatim charges, flagged `md_key_fallback`). `MongoWriter` upserts on it through a narrow allow-listed path (`core/booking_identity.py`); every other county keeps the blank-booking guard. The key is the stored record id only and is printed blank in hydrate, PDF/DocuSeal and the dashboard. No bond field, so bond is `""`, never `$0`. No custody field, so Status stays `""`. `ChargeCode1`, `ChargeCode2` and `ChargeCode3` are stored on `charge_details.statute`; `Charges` stays the description text (`Charge1` / `Code2` / `Charge3`) so the no-DOB fallback key does not move. Address and ZIP stay off the query. Stored GlobalID duplicates are counted read-only by `scripts/miami_dade_dedupe_report.py`; cleanup is Leads Ops, backed up. |

> **Miami-Dade key (2026-10-23).** The source publishes no booking number, and the ArcGIS GlobalID and ObjectId change on every republish, so neither can be a key. The workaround is the internal `md_dedupe` key: sha256 of defendant + DOB + BookDate, with the full verbatim charges added as a flagged fallback (`md_key_fallback`) when DOB is missing. `Booking_Number` stays blank. The workaround is live by owner decision; draft #173 was dropped.

### Rural source-recon queue — scaffolded and registered

The following counties are **not missing implementations**. Their modules and scheduler entries are present, but public source contracts still require county-by-county confirmation before any record-emitting behavior can be relied on: **Wakulla, Baker, Levy, Lafayette, Union, Calhoun, Gulf, Holmes, Jefferson, Liberty, Washington, and Franklin** (Bradford / Hamilton / Madison / Gilchrist SmartWEB contracts proven 2026-10-07 — Health unverified until write smoke).

> A scaffold must return no arrest records whenever a source row lacks a complete identity and a source-issued immutable booking identifier. Do not synthesize a key from a name, date, profile URL, or document ID. Record the final source decision in `SCRAPER_SOURCE_STATES` and this registry only after a bounded validation.

---

## Miami-Dade Recon Notes

The MDCR inmate search uses a DevExpress ASP.NET app with **Google reCAPTCHA v2** on every search, making form POST automation infeasible without a CAPTCHA-solving service.

**Recommended approach — ArcGIS Open Data polling:**
```
Dataset ID: c2275711ced240c6bc4e998ee1910e85
Hub URL:    https://gis-mdc.opendata.arcgis.com/datasets/c2275711ced240c6bc4e998ee1910e85/about
Note:       opendata.miamidade.gov now redirects to hub.arcgis.com (legacy Socrata gone)
Update freq: Daily (not real-time)
Approach:   Query the anonymous FeatureServer directly with `ObjectId,BookDate,Defendant,DOB,ChargeCode1,Charge1,ChargeCode2,Code2,ChargeCode3,Charge3`; exclude address and ZIP fields (DOB is part of the approved internal natural key, owner exception 2026-10-09). Store each ChargeCode on charge_details.statute. Charges stays the description text. Drop rows without a complete name or booking date. ObjectId/GlobalID are never keys (reissued on republish). The source is date-granular, so it must not fabricate a booking time or custody status. Bond stays "" (no bond field).
```

---

## Captcha OCR Stack (JailTracker)

> File: `scrapers/captcha_ocr.py` · Wired into `scrapers/jailtracker_base.py`
> CLI bench: `python -m scrapers.captcha_ocr <image.png> [--answers ANSWER] [--engines ddddocr,tesseract]`

### Engine Priority (all optional — soft-skip on missing deps)

| Priority | Engine | Install | Notes |
|----------|--------|---------|-------|
| 1 | **ddddocr** | `pip install ddddocr` | Captcha-specialized; always-on when installed |
| 2 | **Tesseract** | `apt install tesseract-ocr` (in Dockerfile) | CLI-based, no Python dep; PSM 7/8/13 variants |
| 3 | **PaddleOCR** | `pip install -r requirements-ocr-extra.txt` | Heavy; disable with `CAPTCHA_OCR_PADDLE=0` |
| 4 | **EasyOCR** | Same as above | Heavy; disable with `CAPTCHA_OCR_EASYOCR=0` |
| 5 | **SolveCaptcha** | `SOLVECAPTCHA_KEY` env var | Paid fallback (~$0.50/1000); kicks in after local OCR exhausted |
| 6 | **OpenAI GPT-4o** | `OPENAI_API_KEY` env var | Last resort paid fallback |

**Env overrides:** `CAPTCHA_OCR_ENGINES=ddddocr,tesseract` (comma-separated) overrides engine selection globally.

### Bench Results (2026-07-17, `scratch/sarasota_captcha.png`, answer=`WLKd`)

| Stack | Best Guess | Result | Notes |
|-------|-----------|--------|-------|
| ddddocr only | `Wkd` | ✗ | Missed `L` — 3-char read of 4-char captcha |
| ddddocr + tesseract | `WLka` | ✗ | All 4 chars found; `a` vs `d` confusion (case-perm covers case, not char errors) |
| + SolveCaptcha/OpenAI | `WLKd` | ✓ | Paid solver closes char-level confusion |

**Case-permutation multi-try:** JailTracker is case-sensitive but wrong codes keep the same `captchaKey`. Up to 48 case variants are tried per captcha image via `POST /Captcha/validatecaptcha` before consuming the key. Covers case errors; paid solver covers char-level errors.

### FL JailTracker `POST /Offender` 400 — Known Issue

> **Do not re-probe FL JT agencies aggressively.** The captcha is solvable; the agency backend rejects the roster POST with an empty HTTP 400. Confirmed for `SARASOTA_COUNTY_FL`, `MANATEE_COUNTY_FL`, and `CHARLOTTE_COUNTY_FL`. SC/GA agencies (Greenwood ~210, Chester ~104) work correctly with the same flow. **`sarasota.py` no longer uses JailTracker as a fallback** — it fail-closes with `SOURCE_CONTRACT_VALIDATED=False` until an official booking-safe broad roster is validated. Charlotte/Manatee use Revize+residential, not JT.

---
## JMS Vendor Scraping Patterns

### Odyssey (Tyler Technologies)
- **Pattern**: REST API with JSON responses
- **Auth**: None (public inmate search)
- **Pagination**: Offset-based (`?page=1&size=50`)
- **Active Counties**: Lee, Collier, Brevard. Escambia moved to SmartWEB JAIL View (2026-10-07). Sarasota is fail_closed.

### JailTracker (Black Creek ISC)
- **Pattern**: Paginated HTML tables or JSON API
- **Auth**: None; occasional CAPTCHA / rate limiting
- **Active Counties**: Highlands, Glades. Citrus is the sheriff PDF roster, not JailTracker (2026-10-07); an honest probe got HTTP 403 on 2026-10-15, so it is not available until VPS / Leads Ops validation (see the Citrus row). Baker/Calhoun/Gulf/Holmes/Levy/Wakulla/Washington stay fail_closed.

### New World / InmateInquiry (Tyler Technologies)
- **Pattern**: Server-rendered HTML listing + detail pages (GET)
- **Active Counties**: Walton, Flagler. Hillsborough is fail closed (login + CAPTCHA + proxy, 2026-10-14). Nassau is fail closed (TLS chain hold, 2026-10-08).

### SmartWeb (Black Creek ISC)
- **Pattern**: ASP.NET POST form with ViewState, returns HTML table
- **Active Counties**: Putnam, Suwannee, Santa Rosa, Sumter, Taylor, Bradford, Dixie, Escambia, Hamilton, Madison, Gilchrist. Health stays unverified until write smoke except Suwannee (`verified_public`).

### DrissionPage (Browser Automation)
- **Pattern**: Chromium headless — JS rendering or Cloudflare bypass required
- **Active Counties**: Palm Beach, Volusia, Duval, Pasco, Pinellas, Polk, Osceola, Lake, Martin. Fail closed, not active emitters: Charlotte and Manatee (2026-10-09, Revize roster Cloudflare-challenged), Sarasota.

### Custom / In-House
- **Pattern**: Varies — GET requests, HTML parsing, API reverse-engineering
- **Active Counties**: Orange, Seminole, St. Lucie, Indian River, Bay, Monroe, Hernando. Fail closed or held, not active emitters: Okeechobee, Columbia, Clay, Gadsden, Leon, St. Johns, Hardee, Alachua. Dixie and Okaloosa are listed under SmartWEB / Inmate Locator above. Broward is live (`verified_public`) on the Turnstile Arrest Search path since 2026-09-23; sequential identifier probing remains prohibited.

---

## Self-Healing URL Patterns
| Vendor | Common URL Pattern | Fallback Pattern |
|--------|-------------------|------------------|
| Odyssey | `https://[county]sheriff.org/api/inmates` | `https://[county].tylerhost.net/api/inmates` |
| JailTracker | `https://omsweb.public-safety-cloud.com/jtclientweb/jailtracker/index/[ID]` | Google: `site:public-safety-cloud.com [county]` |
| New World | `https://[county]sheriff.org/inmates` | Check for `InmateInquiry` path |
| SmartWeb | `https://smartcop.[county]sheriff.org/smartwebclient/Jail.aspx` | `https://smartweb.[county]so.net/SmartWebClient/jail.aspx` |
| Custom | `https://[county]sheriff.org/inmate-search` | Google: `[county] florida sheriff inmate search` |

**HTTPS Migration Note**: Many counties migrate from HTTP to HTTPS without redirect. Always try HTTPS first.

---

## Adding a New County
See `.agent/workflows/add-county-scraper.md` for the detailed procedure.

```bash
# 1. Recon: Find roster URL → Identify JMS vendor
# 2. Copy closest template scraper
# 3. Adapt parsing logic
# 4. Test: python main.py <county_name>
# 5. Register in main.py with interval
# 6. Update this file: mark Active
```
