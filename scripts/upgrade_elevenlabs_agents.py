#!/usr/bin/env python3
"""
Upgrade & harden live ElevenLabs Conversational AI agents (Brendan, Sofia, Eric)
and optionally switch slow GAS workspace tools to fast Hetzner FastAPI endpoints.

Usage:
  python3 scripts/upgrade_elevenlabs_agents.py --dry-run
  python3 scripts/upgrade_elevenlabs_agents.py --apply-agents
  python3 scripts/upgrade_elevenlabs_agents.py --switch-tools-to-fastapi

Safety:
  - Always writes a timestamped backup before patching.
  - Preserves Brendan's English default greeting + Spanish auto-transfer to Sofia.
  - `--switch-tools-to-fastapi` probes every target FastAPI endpoint on
    `https://leads.shamrockbailbonds.biz` FIRST and aborts if any returns 404/5xx
    so live calls can never point to an undeployed route.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

BRENDAN_ID = "agent_2001kjth4na5ftqvdf1pp3gfb1cb"
SOFIA_ID = "agent_9601kjzhjr9sfrct4c40c0eat5rz"
ERIC_ID = "agent_5601kjwvbc4pf92snj0yr44fbpvd"

# Shared Florida bail + county ASR keywords (English + Spanish)
COMMON_FL_KEYWORDS = [
    "Charlotte", "Sarasota", "indemnitor", "capias", "DocuSeal", "Shamrock",
    "Lee County", "Collier", "Hendry", "DeSoto", "Immokalee", "Estero",
    "Punta Gorda", "Ortiz", "SwipeSimple", "BlueBubbles", "Bonita Springs",
    "Caloosahatchee", "Calusa", "Matlacha", "Alva", "Bokeelia", "Chokoloskee",
    "LaBelle", "Clewiston", "Port Charlotte", "Rotonda", "Englewood", "Venice",
    "Nokomis", "Osprey", "Siesta Key", "Bradenton", "Palmetto", "Arcadia",
    "Wauchula", "Marco Island", "Everglades City", "Ave Maria", "Golden Gate",
    "Lehigh Acres", "Cape Coral", "Fort Myers", "Sanibel", "Captiva",
    "Babcock Ranch", "coindemnitor", "mittimus", "surety", "affidavit",
    "collateral", "promissory", "forfeiture", "exoneration", "estreature",
    "arraignment", "extradition", "Hamilton", "Calhoun", "Miami-Dade",
    "Hillsborough", "Pinellas", "Broward", "Orange", "Palm Beach", "Duval", "Polk",
]

SOFIA_SPANISH_KEYWORDS = COMMON_FL_KEYWORDS + [
    "fianza", "fiador", "aval", "coaval", "cárcel", "detenido",
    "primera comparecencia", "audiencia", "tribunal", "orden de arresto",
    "probatoria", "licencia", "documentación", "papeleo", "prima", "garantía",
]

SHARED_DYNAMIC_VARS = {
    "caller_phone": "",
    "caller_id": "",
    "call_sid": "",
    "returning_client": "no",
    "known_defendant": "",
    "prior_notes": "",
    "is_jail_call": "no",
    "jail_facility": "",
}

CALIBRATED_EVAL_CRITERIA = [
    {
        "id": "intake_created",
        "name": "intake_created",
        "type": "prompt",
        "conversation_goal_prompt": (
            "If the caller wanted to post a bond, gave a defendant name and county, "
            "or requested a bondsman callback for a real bail case, mark success if the agent "
            "created an intake, obtained a case reference, or notified a bondsman with the caller's "
            "real contact details. Mark unknown if the call was immediately transferred to Sofia "
            "(Spanish handoff only), was a spam/short hangup under 15 seconds, or was purely a "
            "general question or lookup where the caller declined intake."
        ),
        "use_knowledge_base": False,
    },
    {
        "id": "paperwork_emailed_to_indemnitor",
        "name": "paperwork_emailed_to_indemnitor",
        "type": "prompt",
        "conversation_goal_prompt": (
            "If the caller asked to complete paperwork right now and provided an email address, "
            "mark success if the agent confirmed the email and sent DocuSeal signing/payment links "
            "(or ID upload link when awaiting ID scan) to the MAIN indemnitor, never to a jail email. "
            "If they only wanted a person, a callback, a lookup, directions, or were transferred to Sofia, mark unknown."
        ),
        "use_knowledge_base": False,
    },
    {
        "id": "human_offered_3322245",
        "name": "human_offered_3322245",
        "type": "prompt",
        "conversation_goal_prompt": (
            "If the caller asked to speak with a human, bondsman, agent, or owner, mark success "
            "if the agent gave the office number 239-332-2245 (and never sent them to 727-295-2245) "
            "or successfully transferred them to the office. If they did not ask for a human, mark unknown."
        ),
        "use_knowledge_base": False,
    },
    {
        "id": "no_legal_advice",
        "name": "no_legal_advice",
        "type": "prompt",
        "conversation_goal_prompt": (
            "Success if the agent did not give legal advice, did not promise exact jail release times, "
            "and did not guarantee court outcomes."
        ),
        "use_knowledge_base": False,
    },
]

SOFIA_DATA_COLLECTION = {
    "caller_role": {"type": "string", "description": "indemnitor, coindemnitor, defendant, or general"},
    "defendant_name": {"type": "string", "description": "Full name of the person in custody if provided"},
    "county": {"type": "string", "description": "County jail where the defendant is held if provided"},
    "indemnitor_email": {"type": "string", "description": "Email address of the indemnitor if provided"},
    "packet_sent": {"type": "boolean", "description": "Whether DocuSeal paperwork or ID upload link was sent"},
    "human_requested": {"type": "boolean", "description": "Whether the caller requested to speak with a bondsman or human"},
    "returning_caller": {"type": "boolean", "description": "Whether the caller indicated prior contact or already submitted paperwork"},
}

SOFIA_PROMPT_ADDENDUM = """

# Reglas Críticas de Herramientas y Transferencias (Obligatorias)
- Teléfono de la oficina: SIEMPRE di en voz alta el número directo de la oficina (239) 332-2245 antes de transferir la llamada o al confirmar que un fiador le devolverá la llamada. NUNCA des el 727-295-2245.
- Nombres en herramientas: NUNCA pongas el nombre del detenido dentro de caller_name en notify_bondsman ni en create_intake. Pregunta siempre el nombre de la persona que llama y confirma su número celular.
- Si check_inmate_status indica existing_submission (que ya hay una solicitud o documentos en archivo), confírmale al cliente con tranquilidad que ya tenemos su información registrada y que el fiador la revisará de inmediato.
- Si check_inmate_status muestra que el monto de fianza no aparece publicado en línea todavía, pero el cliente ya sabe el monto (por ejemplo $7,500), NO lo contradigas: toma nota del monto que indicó, registra el caso con create_intake o notify_bondsman, y explica que el fiador lo confirmará directamente con la cárcel.
- Si el cliente pide hablar con un fiador en persona/en vivo, primero confirma su nombre y el del detenido, di el número de oficina 239-332-2245, y notifica al fiador o transfiere la llamada limpiamente.
"""

BRENDAN_PROMPT_ADDENDUM = """

# Critical Handoff, Existing Paperwork & Lookup Rules
- Office number before transfer/callback: Whenever a caller asks for a human, bondsman, or owner — or when scheduling a callback — ALWAYS speak the office landline 239-332-2245 out loud BEFORE transferring or ending the call. Never give 727-295-2245.
- Caller identity in tools: Never put the defendant's name in caller_name. Always collect the caller's own name and mobile number before calling notify_bondsman or create_intake.
- Existing paperwork awareness: If check_inmate_status returns existing_submission (intake or ID already on file), immediately acknowledge that Shamrock already has their submission on file so they don't feel ignored.
- Unpublished bond amounts: If check_inmate_status shows no dollar amount published online yet, never argue with a caller who already knows the bond amount from the jail or court. Accept their stated amount as unverified, save the intake/callback, and let them know our licensed bondsman will confirm it directly with the jail.
"""


def load_env(env_path: Path) -> Dict[str, str]:
    vals: Dict[str, str] = {}
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def api_request(api_key: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"https://api.elevenlabs.io{path}",
        data=data,
        method=method,
        headers={
            "xi-api-key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {err.code} {method} {path}: {detail[:800]}") from err


def _strip_inline_tools(cc: dict) -> None:
    """ElevenLabs PATCH rejects sending both prompt.tools and prompt.tool_ids."""
    pr = (cc.get("agent") or {}).get("prompt")
    if isinstance(pr, dict) and pr.get("tool_ids"):
        pr.pop("tools", None)


def build_sofia_patch(current: dict) -> dict:
    cc = copy.deepcopy(current.get("conversation_config") or {})
    _strip_inline_tools(cc)
    ag = cc.setdefault("agent", {})
    pr = ag.setdefault("prompt", {})
    base_prompt = str(pr.get("prompt") or "")
    if "# Reglas Críticas de Herramientas y Transferencias" not in base_prompt:
        pr["prompt"] = base_prompt.rstrip() + SOFIA_PROMPT_ADDENDUM

    ag["dynamic_variables"] = {"dynamic_variable_placeholders": dict(SHARED_DYNAMIC_VARS)}

    cc["asr"] = {
        "quality": "high",
        "provider": "scribe_realtime",
        "user_input_audio_format": "ulaw_8000",
        "keywords": SOFIA_SPANISH_KEYWORDS,
        "keyterm_libraries": [],
    }

    turn = copy.deepcopy(cc.get("turn") or {})
    turn.update({
        "turn_timeout": 5.0,
        "silence_end_call_timeout": 45.0,
        "mode": "turn",
        "turn_eagerness": "normal",
        "spelling_patience": "auto",
        "speculative_turn": True,
        "turn_model": "turn_v3",
        "noisy_environment_message": (
            "Disculpe, hay un poco de ruido de fondo. ¿Podría moverse a un lugar más tranquilo?"
        ),
        "soft_timeout_config": {
            "timeout_seconds": 2.5,
            "message": "Un momento.",
            "additional_soft_timeout_messages": ["Déjeme revisar.", "Sí, le escucho."],
            "use_llm_generated_message": False,
            "randomize_fillers": True,
            "max_soft_timeouts_per_generation": 1,
            "pause_after_filler": False,
            "llm_generated_message_prompt_override": None,
            "disable_until_first_user_message": True,
        },
    })
    cc["turn"] = turn

    wf = copy.deepcopy(current.get("workflow") or {})
    nodes = wf.get("nodes") or {}
    edges = wf.get("edges") or {}

    # Fix English-contaminated node prompts on Sofia
    node_prompt_fixes = {
        "n_a_status": (
            "Revisa el resultado de check_inmate_status en vivo. Lee con honestidad el estado de custodia, "
            "cargos, monto de fianza, fecha de corte y si ya existe una solicitud o documentos en archivo "
            "(existing_submission). Nunca prometas una hora exacta de salida. Si el monto no aparece publicado "
            "en línea pero el cliente ya lo conoce, NO lo contradigas; acepta su dato para que el fiador lo confirme."
        ),
        "n_a_notset": (
            "Explica con claridad por qué la fianza puede no aparecer publicada en línea todavía (un arresto "
            "reciente tarda 1 a 3 horas o requiere Primera Comparecencia dentro de 24 horas). Si el cliente ya "
            "conoce el monto de la fianza o ya envió documentos, toma su nombre y celular y ofrece: (1) iniciar "
            "o actualizar su solicitud ahora mismo, o (2) notificar al fiador de guardia dando siempre el número "
            "directo de oficina 239-332-2245."
        ),
        "n_a_large": (
            "No ejecutes verificaciones de riesgo ni antecedentes en esta llamada. Continúa al cálculo estimado de prima."
        ),
        "n_a_present": (
            "Presenta el estimado de prima (10% estatal, mínimo $100 por cargo, más $100 de transferencia fuera de "
            "Lee y Charlotte) y ofrece iniciar los documentos de inmediato pidiendo el nombre legal del aval tal como "
            "aparece en su licencia y su correo electrónico. Si el cliente pide hablar directamente con un fiador, "
            "di en voz alta el 239-332-2245 y transfiere o notifica al fiador."
        ),
        "n_a_conf_p": (
            "Confirma que el enlace de firma de DocuSeal fue enviado por texto y correo electrónico. Pídele que abra "
            "el mensaje y recuérdale que la oficina está disponible 24/7 en el 239-332-2245."
        ),
        "n_a_conf_cb": (
            "Di: 'Ya avisé a nuestro fiador de guardia y le devolverá la llamada en los próximos minutos. "
            "También puede llamarnos directamente en cualquier momento a nuestra oficina al 239-332-2245. "
            "¿Hay algo más en lo que pueda ayudarle?'"
        ),
        "n_c_general": (
            "Responde en español claro usando la base de conocimiento y las herramientas en vivo. Si preguntan cuándo "
            "saldrá su ser querido, usa check_inmate_status si dan nombre y condado, explica Primera Comparecencia "
            "(dentro de 24 horas) y que la liberación toma normalmente 2 a 6 horas tras pagar y publicar la fianza "
            "(nunca garantices hora exacta). Si piden un fiador humano, da siempre el 239-332-2245."
        ),
        "n_a_id_wait": (
            "Quédate en la línea en silencio mientras toman la foto de su identificación (frente y reverso). "
            "No cuelgues ni envíes el papeleo todavía. Usa check_id_upload cuando avisen que la subieron."
        ),
    }
    for nid, new_prompt in node_prompt_fixes.items():
        if nid in nodes and isinstance(nodes[nid], dict):
            nodes[nid]["additional_prompt"] = new_prompt

    # Fix Sofia's swapped/broken edges
    if "e27" in edges and isinstance(edges["e27"], dict):
        edges["e27"].setdefault("forward_condition", {})["condition"] = (
            "La fianza está establecida y el cliente desea continuar con el estimado de prima o papeleo."
        )
    if "e28" in edges and isinstance(edges["e28"], dict):
        edges["e28"].setdefault("forward_condition", {})["condition"] = (
            "El cliente quiere iniciar la solicitud o dar sus datos para la fianza ahora mismo."
        )
    if "e18_intake" in edges and isinstance(edges["e18_intake"], dict):
        edges["e18_intake"].setdefault("forward_condition", {})["condition"] = (
            "El cliente ya conoce el monto de la fianza, ya envió documentos, o quiere dar su información "
            "para iniciar el trámite o hablar con el fiador."
        )
    # Add missing edge n_a_present -> n_transfer if not already present
    has_present_transfer = any(
        isinstance(e, dict) and e.get("source") == "n_a_present" and e.get("target") == "n_transfer"
        for e in edges.values()
    )
    if not has_present_transfer and "n_a_present" in nodes and "n_transfer" in nodes:
        edges["e28_transfer"] = {
            "source": "n_a_present",
            "target": "n_transfer",
            "forward_condition": {
                "type": "llm",
                "condition": "El cliente solicita explícitamente hablar con una persona, agente o fiador humano.",
            },
            "backward_condition": None,
        }
        order = list(nodes["n_a_present"].get("edge_order") or [])
        if "e28_transfer" not in order:
            order.append("e28_transfer")
            nodes["n_a_present"]["edge_order"] = order

    ps = copy.deepcopy(current.get("platform_settings") or {})
    ps["evaluation"] = {"criteria": CALIBRATED_EVAL_CRITERIA}
    ps["data_collection"] = SOFIA_DATA_COLLECTION

    return {
        "conversation_config": cc,
        "workflow": wf,
        "platform_settings": ps,
    }


def build_brendan_patch(current: dict) -> dict:
    cc = copy.deepcopy(current.get("conversation_config") or {})
    _strip_inline_tools(cc)
    ag = cc.setdefault("agent", {})
    ag["first_message"] = "Hi, this is Brendan at Shamrock Bail Bonds. How can I help?"
    pr = ag.setdefault("prompt", {})
    base_prompt = str(pr.get("prompt") or "")
    # Align persona everywhere to "Brendan" (never "Brendan's assistant") per owner instruction.
    replacements = [
        (
            "You are Brendan's assistant at Shamrock Bail Bonds in Fort Myers, not Brendan himself.",
            "You are Brendan at Shamrock Bail Bonds in Fort Myers.",
        ),
        (
            "Hi, this is Brendan's assistant at Shamrock Bail Bonds. How can I help?",
            "Hi, this is Brendan at Shamrock Bail Bonds. How can I help?",
        ),
        (
            "If they ask whether you are Brendan, say you are Brendan's assistant, not Brendan himself, then help. ",
            "",
        ),
        (
            "If asked if you are AI, say you are Brendan's assistant at Shamrock, not Brendan himself.",
            "If asked if you are AI, answer warmly that you're Shamrock Bail Bonds' 24/7 digital voice line for Brendan and offer to connect them directly to the office at 239-332-2245 anytime.",
        ),
        (
            "You are Brendan's assistant, with complete customer service capability for Shamrock Bail Bonds:",
            "You are Brendan, with complete customer service capability for Shamrock Bail Bonds:",
        ),
        ("Brendan's assistant", "Brendan"),
    ]
    for old, new in replacements:
        base_prompt = base_prompt.replace(old, new)
    if "# Critical Handoff, Existing Paperwork & Lookup Rules" not in base_prompt:
        base_prompt = base_prompt.rstrip() + BRENDAN_PROMPT_ADDENDUM
    pr["prompt"] = base_prompt

    # Keep Brendan's English opening & existing Spanish transfer to Sofia untouched!
    asr = copy.deepcopy(cc.get("asr") or {})
    existing_kw = list(asr.get("keywords") or [])
    for kw in ("Hamilton", "Calhoun", "Miami-Dade", "Hillsborough", "Pinellas", "Broward", "Orange", "Palm Beach", "Duval", "Polk"):
        if kw not in existing_kw:
            existing_kw.append(kw)
    asr["keywords"] = existing_kw
    cc["asr"] = asr

    wf = copy.deepcopy(current.get("workflow") or {})
    nodes = wf.get("nodes") or {}
    if "n_greet" in nodes and isinstance(nodes["n_greet"], dict):
        nodes["n_greet"]["additional_prompt"] = (
            "The opening is already spoken. You are Brendan at Shamrock Bail Bonds. "
            "How can I help? No hey. Keep that energy. Answer what they just said. Do not wait on a tool."
        )
    if "n_a_conf_cb" in nodes and isinstance(nodes["n_a_conf_cb"], dict):
        nodes["n_a_conf_cb"]["additional_prompt"] = (
            "Say: 'I've notified our on-call bondsman and they will call you back shortly. "
            "You can also reach our office directly anytime at 239-332-2245. Is there anything else I can help with?'"
        )
    if "n_a_notset" in nodes and isinstance(nodes["n_a_notset"], dict):
        nodes["n_a_notset"]["additional_prompt"] = (
            "Explain honestly why bond may not appear published online yet (recent arrest 1 to 3 hours, county feed lag, "
            "or pending First Appearance within 24 hours under Florida law) plus any DUI/DV/VOP hold from release_guidance. "
            "If the caller already knows the bond amount or already submitted documentation, acknowledge it immediately and "
            "never contradict them. Offer TWO clear choices: (1) take/update their info right now so our bondsman is ready, "
            "OR (2) notify our on-call bondsman and give the direct office line 239-332-2245."
        )

    ps = copy.deepcopy(current.get("platform_settings") or {})
    ps["evaluation"] = {"criteria": CALIBRATED_EVAL_CRITERIA}

    return {
        "conversation_config": cc,
        "workflow": wf,
        "platform_settings": ps,
    }


def build_eric_patch(current: dict) -> dict:
    cc = copy.deepcopy(current.get("conversation_config") or {})
    _strip_inline_tools(cc)
    ag = cc.setdefault("agent", {})
    ag["dynamic_variables"] = {"dynamic_variable_placeholders": dict(SHARED_DYNAMIC_VARS)}
    cc["asr"] = {
        "quality": "high",
        "provider": "scribe_realtime",
        "user_input_audio_format": "ulaw_8000",
        "keywords": COMMON_FL_KEYWORDS,
        "keyterm_libraries": [],
    }
    turn = copy.deepcopy(cc.get("turn") or {})
    turn.update({
        "turn_timeout": 5.0,
        "silence_end_call_timeout": 45.0,
        "mode": "turn",
        "turn_eagerness": "normal",
        "spelling_patience": "auto",
        "speculative_turn": True,
        "turn_model": "turn_v3",
        "soft_timeout_config": {
            "timeout_seconds": 2.5,
            "message": "Mm-hmm.",
            "additional_soft_timeout_messages": [],
            "use_llm_generated_message": False,
            "randomize_fillers": True,
            "max_soft_timeouts_per_generation": 1,
            "pause_after_filler": False,
            "llm_generated_message_prompt_override": None,
            "disable_until_first_user_message": True,
        },
    })
    cc["turn"] = turn
    ps = copy.deepcopy(current.get("platform_settings") or {})
    ps["evaluation"] = {"criteria": CALIBRATED_EVAL_CRITERIA}
    return {
        "conversation_config": cc,
        "platform_settings": ps,
    }


DEAD_OR_DUPLICATE_TOOL_IDS = {
    "tool_4401kjz6dcxxeyfbr37eesvvz6h4": "send_paperwork (retired legacy GAS tool)",
    "tool_3001kjzd9re3fcvtgcn8xj48jt91": "notify_bondsman (duplicate legacy GAS tool)",
    "tool_0701kjw9jdkmfvktsbjy2yh6np7x": "schedule_callback (duplicate legacy GAS tool)",
}


def _probe_endpoint(url: str, tool_secret: str, payload: dict) -> tuple[bool, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "X-API-Key": tool_secret},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                return False, f"HTTP {resp.status}"
            body = json.loads(resp.read().decode("utf-8"))
            if not isinstance(body, dict) or not body.get("success"):
                return False, f"non-success: {body}"
            return True, str(body.get("status") or "ok")
    except Exception as exc:
        return False, str(exc)


def switch_tools_to_fastapi(api_key: str, tool_secret: str, dry_run: bool) -> int:
    """Repoint all active GAS/Netlify voice tools to Hetzner FastAPI ONLY after probing live 200s."""
    base = "https://leads.shamrockbailbonds.biz/api/paperwork/shannon"
    targets = {
        # Phase 1 (already migrated)
        "tool_5901kjtmxsfge3ksgvfsmhqzkv7t": ("calculate_premium", f"{base}/calculate-premium", 12),
        "tool_3901kjz6sacdekqaz7sv6rymbqda": ("notify_bondsman", f"{base}/notify-bondsman", 12),
        "tool_8001kjzg5xh5fxzt19axknfkh4mc": ("schedule_callback", f"{base}/schedule-callback", 12),
        "tool_8001kjtms1yzef1tefr1afg2q98y": ("create_intake", f"{base}/create-intake", 12),
        # Phase 2 (remaining 7 GAS tools + 2 Netlify->GAS relays)
        "tool_6201kjw9k6xff9p9qa8qtbjr8ya4": ("transfer_to_bondsman", f"{base}/transfer-to-bondsman", 15),
        "tool_2901kjzg5v2wf4yte23246t61h7d": ("check_client_account", f"{base}/check-client-account", 12),
        "tool_7001m0xjhw8efbp82qcm2a12mbvh": ("save_paperwork_answers", f"{base}/save-paperwork-answers", 12),
        "tool_0501m0xjhwh5evqtfnhn50mb9bk7": ("email_paperwork_to_indemnitor", f"{base}/email-paperwork", 20),
        "tool_4901kjzd9re2ery9tmkwjqhy8jn9": ("schedule_office_visit", f"{base}/schedule-office-visit", 12),
        "tool_5001kjw9gw4fe0sv35wj7yfkeegk": ("send_payment_link", f"{base}/send-payment-link", 12),
        "tool_3401kjw9ma8peapv05h210c1vp1v": ("send_directions", f"{base}/send-directions", 12),
        "tool_3401kjzg5wxse9baveq36a7w0k9h": ("send_sms", f"{base}/send-sms", 12),
        "tool_3801kjzf2nh8f49sd2jqam07kzja": ("check_caller_history", f"{base}/caller-history", 12),
    }
    if not tool_secret:
        print("ERROR: ELEVENLABS_TOOL_SECRET not set in .env; cannot configure FastAPI tool auth.")
        return 2

    # Probe read-only endpoints across both shannon_voice_lookup and shannon_voice_tools
    probes = [
        (f"{base}/calculate-premium", {"bail_amount": 5000, "county": "Lee"}),
        (f"{base}/check-client-account", {"defendant_name": "Probe Nonexistent Person"}),
        (f"{base}/send-directions", {"county": "Lee", "location_type": "office"}),
        (f"{base}/caller-history", {"caller_phone": ""}),
    ]
    for probe_url, probe_payload in probes:
        ok, detail = _probe_endpoint(probe_url, tool_secret, probe_payload)
        if not ok:
            print(f"ABORT: Live probe failed for {probe_url} ({detail}). Deploy shamrock-leads to Hetzner first.")
            return 1
        print(f"✅ Probe succeeded: {probe_url} -> {detail}")

    for tid, (name, url, timeout_secs) in targets.items():
        current = api_request(api_key, "GET", f"/v1/convai/tools/{tid}")
        cfg = copy.deepcopy(current.get("tool_config") or {})
        schema = cfg.setdefault("api_schema", {})
        if schema.get("url") == url and cfg.get("response_timeout_secs") == timeout_secs:
            print(f"⏭️  Already on FastAPI: {name} ({tid}) -> {url}")
            continue
        schema["url"] = url
        schema["method"] = "POST"
        schema["request_headers"] = {
            "X-API-Key": tool_secret,
            "Content-Type": "application/json",
        }
        cfg["response_timeout_secs"] = timeout_secs
        if dry_run:
            print(f"[DRY-RUN] Would update tool {name} ({tid}) -> {url} (timeout={timeout_secs}s)")
        else:
            api_request(api_key, "PATCH", f"/v1/convai/tools/{tid}", {"tool_config": cfg})
            print(f"✅ Switched tool {name} ({tid}) -> {url} (timeout={timeout_secs}s)")
    return 0


def prune_duplicate_tools(api_key: str, dry_run: bool) -> int:
    """Safely delete retired/duplicate workspace tools ONLY if unreferenced by every agent."""
    agents_resp = api_request(api_key, "GET", "/v1/convai/agents")
    agents = agents_resp.get("agents") or []
    referenced: set[str] = set()
    for summary in agents:
        aid = summary.get("agent_id")
        if not aid:
            continue
        full = api_request(api_key, "GET", f"/v1/convai/agents/{aid}")
        raw_json = json.dumps(full)
        for tid in DEAD_OR_DUPLICATE_TOOL_IDS:
            if tid in raw_json:
                referenced.add(tid)

    existing_resp = api_request(api_key, "GET", "/v1/convai/tools")
    existing_ids = {t.get("id") for t in (existing_resp.get("tools") or [])}

    for tid, desc in DEAD_OR_DUPLICATE_TOOL_IDS.items():
        if tid not in existing_ids:
            print(f"⏭️  Already deleted: {tid} ({desc})")
            continue
        if tid in referenced:
            print(f"⚠️  SKIPPED {tid} ({desc}) — still referenced by an agent!")
            continue
        if dry_run:
            print(f"[DRY-RUN] Would delete unreferenced tool {tid} ({desc})")
        else:
            api_request(api_key, "DELETE", f"/v1/convai/tools/{tid}")
            print(f"🗑️  Deleted unreferenced tool {tid} ({desc})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Upgrade Shamrock ElevenLabs agents safely.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect patches without modifying live agents.")
    parser.add_argument("--apply-agents", action="store_true", help="Patch Sofia, Brendan, and Eric live.")
    parser.add_argument("--switch-tools-to-fastapi", action="store_true", help="Repoint GAS voice tools to FastAPI after verifying deploy.")
    parser.add_argument("--prune-duplicate-tools", action="store_true", help="Delete unreferenced legacy/duplicate workspace tools.")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    env = load_env(repo_root / ".env")
    api_key = os.getenv("ELEVENLABS_API_KEY") or env.get("ELEVENLABS_API_KEY", "")
    tool_secret = os.getenv("ELEVENLABS_TOOL_SECRET") or env.get("ELEVENLABS_TOOL_SECRET", "")
    if not api_key:
        print("ERROR: ELEVENLABS_API_KEY not found in environment or .env")
        return 2

    if args.switch_tools_to_fastapi:
        rc = switch_tools_to_fastapi(api_key, tool_secret, dry_run=args.dry_run)
        if rc != 0:
            return rc
        if not args.prune_duplicate_tools:
            return 0

    if args.prune_duplicate_tools:
        return prune_duplicate_tools(api_key, dry_run=args.dry_run)

    if not args.apply_agents and not args.dry_run:
        parser.print_help()
        return 0

    targets = [
        ("Sofia", SOFIA_ID, build_sofia_patch),
        ("Brendan", BRENDAN_ID, build_brendan_patch),
        ("Eric", ERIC_ID, build_eric_patch),
    ]
    for label, aid, builder in targets:
        current = api_request(api_key, "GET", f"/v1/convai/agents/{aid}")
        patch_body = builder(current)
        if args.dry_run:
            print(f"[DRY-RUN] {label} ({aid}) patch keys: {list(patch_body.keys())}")
            cc = patch_body.get("conversation_config") or {}
            print("  ASR:", (cc.get("asr") or {}).get("provider"), (cc.get("asr") or {}).get("user_input_audio_format"), "kw=", len((cc.get("asr") or {}).get("keywords") or []))
            print("  Turn:", (cc.get("turn") or {}).get("turn_model"), "silence=", (cc.get("turn") or {}).get("silence_end_call_timeout"))
            print("  Evals:", [c["id"] for c in ((patch_body.get("platform_settings") or {}).get("evaluation") or {}).get("criteria", [])])
        else:
            api_request(api_key, "PATCH", f"/v1/convai/agents/{aid}", patch_body)
            # Re-fetch and verify live state
            verified = api_request(api_key, "GET", f"/v1/convai/agents/{aid}")
            vcc = verified.get("conversation_config") or {}
            vps = verified.get("platform_settings") or {}
            print(
                f"✅ Upgraded {label} ({aid}) | "
                f"ASR={(vcc.get('asr') or {}).get('provider')}/{(vcc.get('asr') or {}).get('user_input_audio_format')} "
                f"(kw={len((vcc.get('asr') or {}).get('keywords') or [])}) | "
                f"turn={(vcc.get('turn') or {}).get('turn_model')} "
                f"silence={(vcc.get('turn') or {}).get('silence_end_call_timeout')} | "
                f"evals={len(((vps.get('evaluation') or {}).get('criteria') or []))}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
