/**
 * ShamrockLeads — Unified Live Inbound Triage Queue (Command Center)
 * ==================================================================
 * Surfaces every active inbound lead (Website Wizard, Contact Form, PIN Portal,
 * ElevenLabs Voice AI, Telegram, Walk-In) with live SLA timers, 1-click Claim,
 * and 1-click BlueBubbles Paperwork Portal link dispatch.
 */
(function () {
  'use strict';

  const API = window.API || '';
  let _items = [];
  let _filter = 'all';
  let _pollTimer = null;

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function toast(msg, type) {
    if (window.SL && typeof SL.toast === 'function') SL.toast(msg, type);
    else console.log('[Triage]', msg);
  }

  function fmtElapsed(secs) {
    const n = Math.max(0, Number(secs || 0));
    if (n < 60) return `${n}s ago`;
    const m = Math.floor(n / 60);
    if (m < 60) return `${m}m ago`;
    const h = Math.floor(m / 60);
    if (h < 24) return `${h}h ${m % 60}m ago`;
    return `${Math.floor(h / 24)}d ago`;
  }

  function slaPill(item) {
    if (item.claimed_by) {
      return `<span style="background:rgba(16,185,129,0.16);color:#34d399;border:1px solid rgba(16,185,129,0.35);padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700">✓ ${esc(item.claimed_by)}</span>`;
    }
    if (item.sla_level === 'urgent') {
      return `<span style="background:rgba(239,68,68,0.18);color:#fca5a5;border:1px solid rgba(239,68,68,0.45);padding:2px 8px;border-radius:999px;font-size:11px;font-weight:800">🔥 Unclaimed · ${fmtElapsed(item.elapsed_seconds)}</span>`;
    }
    if (item.sla_level === 'warn') {
      return `<span style="background:rgba(245,158,11,0.18);color:#fcd34d;border:1px solid rgba(245,158,11,0.45);padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700">⏱ Unclaimed · ${fmtElapsed(item.elapsed_seconds)}</span>`;
    }
    return `<span style="background:rgba(56,189,248,0.16);color:#7dd3fc;border:1px solid rgba(56,189,248,0.4);padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700">✨ New · ${fmtElapsed(item.elapsed_seconds)}</span>`;
  }

  function render() {
    const body = document.getElementById('inboundTriageBody');
    const badge = document.getElementById('inboundTriageCount');
    if (!body) return;

    const unclaimed = _items.filter((x) => !x.claimed_by).length;
    if (badge) {
      badge.textContent = String(unclaimed);
      badge.style.background = unclaimed > 0 ? '#ef4444' : '#10b981';
    }

    const visible = _filter === 'unclaimed' ? _items.filter((x) => !x.claimed_by) : _items;
    if (!visible.length) {
      body.innerHTML = `
        <div class="ra-empty">
          <span class="ra-empty-icon">✅</span>
          <div class="ra-empty-text">${_filter === 'unclaimed' ? 'All inbound leads are claimed' : 'No active inbound leads right now'}</div>
          <div class="ra-empty-sub">Website applications, contact forms, PIN portal, Voice AI, and Telegram leads appear here live</div>
        </div>`;
      return;
    }

    body.innerHTML = visible
      .slice(0, 12)
      .map((it) => {
        const who = it.defendant_name || it.indemnitor_name || 'Inbound Caller';
        const subParts = [];
        if (it.indemnitor_name && it.indemnitor_name !== who) subParts.push(`Contact: ${it.indemnitor_name}`);
        if (it.county) subParts.push(`${it.county} County`);
        if (it.bond_amount) subParts.push(`Bond: ${it.bond_amount.startsWith('$') ? it.bond_amount : '$' + it.bond_amount}`);
        if (it.phone_last4) subParts.push(`•••${it.phone_last4}`);
        if (it.utm_source) subParts.push(`UTM: ${it.utm_source}`);

        const portalBtn = it.has_phone
          ? `<button type="button" onclick="SLTriage.sendPortalLink('${esc(it.intake_id)}', this)" style="min-height:38px;padding:6px 11px;border-radius:8px;border:1px solid rgba(16,185,129,0.45);background:rgba(16,185,129,0.16);color:#6ee7b7;font-size:12px;font-weight:700;cursor:pointer">${it.portal_link_sent_at ? '✓ Resend Portal' : '📲 Text Portal Link'}</button>`
          : '';

        const claimBtn = it.claimed_by
          ? `<button type="button" onclick="SLTriage.claim('${esc(it.intake_id)}', 'unclaim', this)" style="min-height:38px;padding:6px 10px;border-radius:8px;border:1px solid rgba(148,163,184,0.3);background:rgba(148,163,184,0.1);color:#cbd5e1;font-size:12px;font-weight:600;cursor:pointer">Release</button>`
          : `<button type="button" onclick="SLTriage.claim('${esc(it.intake_id)}', 'claim', this)" style="min-height:38px;padding:6px 11px;border-radius:8px;border:1px solid rgba(59,130,246,0.5);background:rgba(59,130,246,0.18);color:#93c5fd;font-size:12px;font-weight:700;cursor:pointer">✋ Claim</button>`;

        return `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;padding:11px 14px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid ${!it.claimed_by && it.sla_level === 'urgent' ? 'rgba(239,68,68,0.45)' : 'rgba(148,163,184,0.16)'};margin-bottom:8px">
          <div style="min-width:220px;flex:1">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <strong style="color:#f8fafc;font-size:14px">${esc(who)}</strong>
              <span style="background:rgba(99,102,241,0.18);color:#c7d2fe;border:1px solid rgba(99,102,241,0.35);padding:2px 7px;border-radius:6px;font-size:11px;font-weight:700">${esc(it.source_label)}</span>
              ${slaPill(it)}
            </div>
            <div style="font-size:12px;color:#94a3b8;margin-top:4px">${esc(subParts.join(' · ') || it.intake_id)}</div>
            ${it.notes ? `<div style="font-size:11px;color:#cbd5e1;margin-top:3px;opacity:0.85">${esc(it.notes)}</div>` : ''}
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            ${claimBtn}
            ${portalBtn}
            <button type="button" onclick="SLTriage.openIntake()" style="min-height:38px;padding:6px 10px;border-radius:8px;border:1px solid rgba(148,163,184,0.25);background:rgba(255,255,255,0.05);color:#e2e8f0;font-size:12px;font-weight:600;cursor:pointer">📂 Intake</button>
          </div>
        </div>`;
      })
      .join('');
  }

  async function load() {
    try {
      const r = await fetch(`${API}/api/triage/queue?limit=25`, { credentials: 'same-origin' });
      if (!r.ok) return;
      const data = await r.json();
      _items = Array.isArray(data.items) ? data.items : [];
      render();
    } catch (e) {
      console.warn('[Triage] load failed:', e);
    }
  }

  function setFilter(next) {
    _filter = next === 'unclaimed' ? 'unclaimed' : 'all';
    const bAll = document.getElementById('triageFilterAll');
    const bUn = document.getElementById('triageFilterUnclaimed');
    if (bAll) bAll.style.opacity = _filter === 'all' ? '1' : '0.6';
    if (bUn) bUn.style.opacity = _filter === 'unclaimed' ? '1' : '0.6';
    render();
  }

  async function claim(intakeId, action, btn) {
    if (btn) btn.disabled = true;
    try {
      const r = await fetch(`${API}/api/triage/${encodeURIComponent(intakeId)}/claim`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action }),
      });
      const data = await r.json().catch(() => ({}));
      if (r.status === 409 && data.error === 'already_claimed') {
        const who = data.claimed_by || 'another bondsman';
        toast(`Already claimed by ${who} — refreshing queue`, 'warn');
        await load();
        return;
      }
      if (r.status === 403) {
        toast('Only the claiming agent or a God-Admin can release this lead', 'error');
        return;
      }
      if (!r.ok || !data.success) throw new Error(data.error || `HTTP ${r.status}`);
      toast(action === 'unclaim' ? 'Lead released back to queue' : `Claimed ${intakeId}`, 'ok');
      await load();
    } catch (e) {
      toast(e.message || 'Claim update failed', 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function sendPortalLink(intakeId, btn) {
    const orig = btn ? btn.textContent : '';
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Sending…';
    }
    try {
      const r = await fetch(`${API}/api/triage/${encodeURIComponent(intakeId)}/send-portal-link`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok || !data.success) throw new Error(data.message || data.error || `HTTP ${r.status}`);
      toast(data.message || 'Paperwork Portal link texted via BlueBubbles', 'ok');
      await load();
    } catch (e) {
      toast(e.message || 'Could not send portal link', 'error');
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = orig || '📲 Text Portal Link';
      }
    }
  }

  function openIntake() {
    const tabBtn = document.querySelector('.sidebar-btn[data-tab="tabIntake"]');
    if (tabBtn && window.SL && typeof SL.switchTab === 'function') {
      SL.switchTab(tabBtn);
      if (window.SLIntake && typeof SLIntake.load === 'function') SLIntake.load();
    } else {
      window.location.hash = '#intake';
    }
  }

  function init() {
    load();
    if (_pollTimer) clearInterval(_pollTimer);
    _pollTimer = setInterval(() => {
      if (document.visibilityState === 'visible') load();
    }, 30000);
  }

  window.SLTriage = { init, load, setFilter, claim, sendPortalLink, openIntake };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
