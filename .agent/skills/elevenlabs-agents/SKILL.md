---
name: elevenlabs-agents
description: "Build, audit, and upgrade Shamrock's ElevenLabs Conversational AI voice agents (Brendan, Sofia, Eric) and their Hetzner FastAPI / Netlify voice tools. Covers telephony settings (ulaw_8000, scribe_realtime, turn_v3), English-to-Spanish handoff, DocuSeal-only compliance, BlueBubbles client texting, and staff lead alerts."
source: "Shamrock Bail Bonds internal (aligned 2026-12-10)"
compatibility: Requires ELEVENLABS_API_KEY and ELEVENLABS_TOOL_SECRET in .env.
---

# ElevenLabs Conversational AI Agents (ShamrockLeads)

## Active Production Agents (`+1 727-295-2245`)

| Agent | Agent ID | Language / Role | Audio / ASR / Turn |
|-------|----------|-----------------|--------------------|
| **Brendan — Shamrock Paperwork Assistant** | `agent_2001kjth4na5ftqvdf1pp3gfb1cb` | `en` (Default inbound answer; auto-transfers to Sofia on Spanish) | `ulaw_8000` · `scribe_realtime` · `turn_v3` · `45s` silence timeout |
| **Sofia — Spanish Intake Agent** | `agent_9601kjzhjr9sfrct4c40c0eat5rz` | `es` (Spanish transfer target from Brendan) | `ulaw_8000` · `scribe_realtime` · `turn_v3` · `45s` silence timeout · Spanish filler `"Un momento."` |
| **Eric** | `agent_5601kjwvbc4pf92snj0yr44fbpvd` | `en` (Optional rotation agent behind `SHANNON_ROTATE_ERIC`) | `ulaw_8000` · `scribe_realtime` · `turn_v3` · `45s` silence timeout |

## Architecture & Tool Routing

- **Inbound Call Router:** Twilio `(727) 295-2245` → Netlify Edge `https://shamrock-telegram.netlify.app/api/twilio-voice` (`twilio-voice-inbound.js`) → ElevenLabs `register-call` + Mem0 lookup via Super CRM `/api/agent-brain/memory/lookup`.
- **Fast Direct Hetzner FastAPI Voice Tools (`https://leads.shamrockbailbonds.biz/api/paperwork/shannon/*`, auth `X-API-Key: ELEVENLABS_TOOL_SECRET`):**
  - `POST /inmate-status` (`check_inmate_status`, `lookup_defendant`) — live MongoDB lookup with Unicode accent folding (`Gómez`, `Sánchez`), Hispanic double-surname fallback, and non-PII `intake_queue`/`paperwork_packets` awareness.
  - `POST /calculate-premium` (`calculate_premium`) — instant FL Stat. §648.44 estimate (`10%`, `$100`/charge min, `$100` transfer fee outside Lee/Charlotte).
  - `POST /notify-bondsman` (`notify_bondsman`) & `POST /schedule-callback` (`schedule_callback`) — persists to `intake_queue`, runs `intake_fanout`, and alerts staff (`+12397849365`, `+12393197008`, `+12399550178`) via BlueBubbles (Twilio fallback for internal staff only).
  - `POST /create-intake` (`create_intake`) — fast MongoDB `intake_queue` upsert + durable fan-out (Sheets, Slack, Staff SMS).
  - `POST /request-id-photo` (`request_id_photo`) & `POST /id-status` (`check_id_upload`) — mints 48h ID-upload token and texts link via BlueBubbles (8s bounded timeout to prevent HTTP 504).
  - `POST /post-call` — receives full JSON post-call webhooks from Netlify `elevenlabs-postcall.mjs` (avoiding GAS GET URL-length truncation) and fires deduplicated staff alerts for substantive calls.
- **Remaining Legacy GAS Tools (migration candidates):** `save_paperwork_answers`, `email_paperwork_to_indemnitor`, `check_client_account`, `schedule_office_visit`, `send_directions`, `send_payment_link`, `transfer_to_bondsman`.

## Non-Negotiable Rules

1. **DocuSeal Only (SignNow Retired):** Never mention SignNow. Paperwork is DocuSeal (`https://sign.shamrockbailbonds.biz`) and staff-verified inside Super CRM.
2. **Always Speak Office Line `(239) 332-2245`:** Before transferring or confirming a callback, the agent must speak `(239) 332-2245` out loud and **never** tell callers to call `(727) 295-2245`.
3. **BlueBubbles Only for Client Texts:** Client-facing SMS/iMessage links (ID upload, payment links) go strictly via BlueBubbles and never text `+17272952245` or email jail domains.
4. **Safe Live Updates:** Always use `scripts/upgrade_elevenlabs_agents.py` (which strips `prompt.tools` when `prompt.tool_ids` is set, supports `--dry-run`, and probes live FastAPI endpoints before switching tool URLs). Back up agent JSON before any PATCH.
5. **Verbatim Charge Integrity & No Legal Advice:** Never invent bond amounts, court dates, or release times; never offer discounts below statutory 10% (FL Stat. §648.44); never accept P2P payments (CashApp/Venmo/Zelle).
