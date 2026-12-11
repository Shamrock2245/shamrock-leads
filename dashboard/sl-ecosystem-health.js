/**
 * ShamrockLeads — Top-Bar Ecosystem Health Strip + 1-Click Outbox Replay
 * =======================================================================
 * Shows live 4-bridge health (BlueBubbles, DocuSeal, Voice AI, Fan-out Outbox)
 * in the Super CRM header and opens a drawer with 1-click failed-delivery replay.
 */
(function () {
  'use strict';

  const API = window.API || '';
  let _open = false;
  let _lastData = null;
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
    else console.log('[EcoHealth]', msg);
  }

  function dotColor(status) {
    if (status === 'ok') return '#10b981';
    if (status === 'warn') return '#f59e0b';
    return '#ef4444';
  }

  function badgeBg(status) {
    if (status === 'ok') return 'rgba(16,185,129,0.14)';
    if (status === 'warn') return 'rgba(245,158,11,0.16)';
    return 'rgba(239,68,68,0.18)';
  }

  function renderPill(data) {
    const pill = document.getElementById('ecosystemHealthPill');
    if (!pill || !data || !data.bridges) return;
    const b = data.bridges;
    const items = [
      { key: 'BB', st: b.bluebubbles?.status || 'warn', tip: `BlueBubbles: ${b.bluebubbles?.detail || ''}` },
      { key: 'DS', st: b.docuseal?.status || 'warn', tip: `DocuSeal: ${b.docuseal?.detail || ''}` },
      { key: 'AI', st: b.voice?.status || 'warn', tip: `Voice AI: ${b.voice?.detail || ''}` },
      { key: 'OB', st: b.outbox?.status || 'warn', tip: `Outbox: ${b.outbox?.detail || ''}` },
    ];
    const attn = Number(b.outbox?.attention_count || 0);
    const overall = data.overall || 'ok';
    pill.style.borderColor =
      overall === 'error'
        ? 'rgba(239,68,68,0.55)'
        : overall === 'warn'
        ? 'rgba(245,158,11,0.5)'
        : 'rgba(16,185,129,0.35)';

    const dotsHtml = items
      .map(
        (it) =>
          `<span title="${esc(it.tip)}" style="display:inline-flex;align-items:center;gap:4px;font-size:11px;font-weight:700;color:#cbd5e1">` +
          `<span style="width:7px;height:7px;border-radius:50%;background:${dotColor(it.st)};box-shadow:0 0 6px ${dotColor(it.st)}"></span>` +
          `${esc(it.key)}</span>`
      )
      .join('');

    const badgeHtml =
      attn > 0
        ? `<span style="background:#ef4444;color:#fff;font-size:10px;font-weight:800;padding:1px 6px;border-radius:999px;margin-left:2px">${attn}</span>`
        : '';

    pill.innerHTML = `${dotsHtml}${badgeHtml}`;
  }

  function renderDrawer(data) {
    const body = document.getElementById('ecosystemHealthBody');
    if (!body) return;
    if (!data || !data.bridges) {
      body.innerHTML = `<div style="padding:16px;color:#94a3b8;font-size:13px">Checking live bridge health…</div>`;
      return;
    }
    const b = data.bridges;
    const cards = [b.bluebubbles, b.docuseal, b.voice, b.outbox]
      .filter(Boolean)
      .map(
        (c) => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:10px 12px;border-radius:10px;background:${badgeBg(c.status)};border:1px solid rgba(148,163,184,0.16)">
          <div style="display:flex;align-items:center;gap:8px">
            <span style="width:9px;height:9px;border-radius:50%;background:${dotColor(c.status)};flex-shrink:0"></span>
            <div>
              <div style="font-size:13px;font-weight:700;color:#f1f5f9">${esc(c.label)}</div>
              <div style="font-size:11px;color:#94a3b8">${esc(c.detail || '')}</div>
            </div>
          </div>
          <span style="font-size:10px;font-weight:800;text-transform:uppercase;color:${dotColor(c.status)}">${esc(c.status)}</span>
        </div>`
      )
      .join('');

    const outboxItems = Array.isArray(b.outbox?.items) ? b.outbox.items : [];
    const isSubAgent = Boolean(window.SL_RBAC && SL_RBAC.loaded && SL_RBAC.isSubAgent);
    const hasReplayable = outboxItems.length > 0 && !isSubAgent;
    const rowsHtml = outboxItems.length
      ? outboxItems
          .map(
            (it) => `
          <div style="padding:8px 10px;border-radius:8px;background:rgba(15,23,42,0.7);border:1px solid rgba(148,163,184,0.15);display:flex;justify-content:space-between;align-items:center;gap:8px">
            <div style="min-width:0;flex:1">
              <div style="font-size:12px;font-weight:700;color:#e2e8f0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
                <code>${esc(it.intake_id)}</code> · <span style="color:#38bdf8">${esc(it.target)}</span>
              </div>
              <div style="font-size:11px;color:#f87171;margin-top:2px;word-break:break-word">
                ${esc(it.status)} (try ${it.attempts})${it.last_error ? ` — ${esc(it.last_error)}` : ''}
              </div>
            </div>
            ${
              !isSubAgent
                ? `<button type="button" onclick="SLEcoHealth.replayOne('${esc(it.intake_id)}')" style="min-height:34px;padding:4px 10px;border-radius:8px;border:1px solid rgba(56,189,248,0.45);background:rgba(56,189,248,0.14);color:#7dd3fc;font-size:11px;font-weight:700;cursor:pointer;flex-shrink:0">Replay</button>`
                : ''
            }
          </div>`
          )
          .join('')
      : `<div style="padding:10px 12px;border-radius:8px;background:rgba(16,185,129,0.08);border:1px solid rgba(16,185,129,0.2);color:#6ee7b7;font-size:12px">✅ All website, portal, Slack, and staff SMS deliveries are clear.</div>`;

    const checkedLabel = data.checked_at ? new Date(data.checked_at).toLocaleTimeString() : '';
    body.innerHTML = `
      <div style="display:grid;gap:8px">${cards}</div>
      <div style="margin-top:14px;display:flex;justify-content:space-between;align-items:center;gap:8px">
        <span style="font-size:12px;font-weight:700;color:#cbd5e1">Fan-Out Outbox Queue (${outboxItems.length})</span>
        ${
          hasReplayable
            ? `<button type="button" id="btnReplayAllOutbox" onclick="SLEcoHealth.replayAll()" style="min-height:44px;padding:6px 12px;border-radius:8px;border:1px solid rgba(245,158,11,0.5);background:rgba(245,158,11,0.16);color:#fcd34d;font-size:12px;font-weight:700;cursor:pointer">↻ Replay Failed Deliveries</button>`
            : ''
        }
      </div>
      <div id="ecoReplayStatus" style="font-size:11px;color:#94a3b8;margin:6px 0"></div>
      <div style="display:grid;gap:6px;max-height:220px;overflow-y:auto">${rowsHtml}</div>
      <div style="margin-top:10px;font-size:11px;color:#64748b;display:flex;justify-content:space-between;align-items:center">
        <span>Updated ${esc(checkedLabel)}</span>
        <button type="button" onclick="SLEcoHealth.refresh(true)" style="background:none;border:none;color:#38bdf8;font-size:11px;font-weight:700;cursor:pointer">↻ Refresh Now</button>
      </div>`;
  }

  async function refresh(force = false) {
    try {
      const url = `${API}/api/ops/ecosystem-strip${force ? '?refresh=1' : ''}`;
      const r = await fetch(url, { credentials: 'same-origin' });
      if (!r.ok) return;
      const data = await r.json();
      _lastData = data;
      renderPill(data);
      if (_open) renderDrawer(data);
    } catch (e) {
      console.warn('[EcoHealth] refresh failed:', e);
    }
  }

  function toggle() {
    const panel = document.getElementById('ecosystemHealthPanel');
    if (!panel) return;
    _open = !_open;
    panel.style.display = _open ? 'block' : 'none';
    if (_open) {
      renderDrawer(_lastData);
      refresh(true);
    }
  }

  function close() {
    const panel = document.getElementById('ecosystemHealthPanel');
    if (panel) panel.style.display = 'none';
    _open = false;
  }

  async function _runReplay(payload) {
    const statusEl = document.getElementById('ecoReplayStatus');
    const btn = document.getElementById('btnReplayAllOutbox');
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Replaying…';
    }
    if (statusEl) statusEl.textContent = 'Replaying unsent deliveries…';
    try {
      const r = await fetch(`${API}/api/ops/outbox/replay`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload || {}),
      });
      const data = await r.json().catch(() => ({}));
      if (r.status === 403) {
        throw new Error('God-Admin access required to replay outbox deliveries');
      }
      if (!r.ok || data.success === false) {
        throw new Error(data.error || `HTTP ${r.status}`);
      }
      const msg = data.message || `Replayed ${data.replayed_intakes || 0} item(s)`;
      if (statusEl) statusEl.textContent = `✅ ${msg}`;
      toast(msg, 'ok');
      await refresh(true);
    } catch (e) {
      const msg = e.message || 'Replay failed';
      if (statusEl) statusEl.textContent = `❌ ${msg}`;
      toast(msg, 'error');
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = '↻ Replay Failed Deliveries';
      }
    }
  }

  function replayAll() {
    return _runReplay({ include_dead: true, limit: 25 });
  }

  function replayOne(intakeId) {
    return _runReplay({ intake_id: intakeId, include_dead: true });
  }

  function init() {
    refresh(false);
    if (_pollTimer) clearInterval(_pollTimer);
    _pollTimer = setInterval(() => {
      if (document.visibilityState === 'visible') refresh(false);
    }, 60000);
    document.addEventListener('click', (ev) => {
      if (!_open) return;
      const panel = document.getElementById('ecosystemHealthPanel');
      const pill = document.getElementById('ecosystemHealthPill');
      if (panel && !panel.contains(ev.target) && pill && !pill.contains(ev.target)) {
        close();
      }
    });
  }

  window.SLEcoHealth = { init, refresh, toggle, close, replayAll, replayOne };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
