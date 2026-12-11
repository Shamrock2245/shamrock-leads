# Collier (FL): self-identifying bot User-Agent (2026-12-11)

The daily arrest report is `https://www2.colliersheriff.org/arrestsearch/Report.aspx`.

## Access

A plain verified GET still returns the ASP.NET page. The timerLoad UpdatePanel
postback redirects to `errorpage.aspx` (the scraper raises `egress_block`)
whenever the User-Agent does not start with `Mozilla/5.0`. That is what the
2026-10-14 honest-UA reads saw (`docs/recon/FL_COLLIER_PLAIN_HTTPS_2026-10-14.md`).

Owner-approved 2026-12-11, Collier only:

`Mozilla/5.0 (compatible; ShamrockLeadsBot/1.0; +https://www.shamrockbailbonds.biz; public arrest records)`

The token names ShamrockLeadsBot. It is not a browser fingerprint. Requests
stay on `scrapers.plain_http` with `verify=True`, no proxy, no stealth, and
no CAPTCHA solver. Every other scraper keeps `HONEST_USER_AGENT`.

A live read on 2026-12-11 with that token returned the roster grid (booking
numbers, bond summaries, and custody fields). No names or dates are recorded
here.

## Parser

- Bond (#251 / `6f6467ed`): only this person's `lblBondAmount` or
  `lblBondSummary` `$` figure. Charge-text dollars are not a bond. Unknown
  stays `""`. A published `$0` stays `"0"`.
- Custody: only this person's published `lblInCustody` text, stored verbatim,
  with `status_source` `published_lblInCustody`. A missing span, a blank span,
  or no id prefix leaves `Status` `""`.

## State

Health stays `unverified` (matrix `candidate_productive`). This note does not
promote Collier to `verified_public`. That waits on a Leads Ops write smoke
in a separate change.
