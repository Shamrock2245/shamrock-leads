/* ShamrockLeads Core — State, Theme, Tabs, County Select, SSE, Notifications
   Enhanced: Full SSE event routing, badge counters, desktop notifications,
   sound alerts, activity feed auto-update, keyboard shortcuts
*/
// Booking number as printed. Internal natural keys (core/booking_identity.py,
// Miami-Dade and Manatee Clerk: no source booking number) stay the record's routing id but are
// shown blank, never as a booking number.
// Shared label/redact helpers (JS twin of core/booking_identity.py).
window.slBookingLabel = window.slBookingLabel || function (v) {
  if (v === null || v === undefined) return '';
  var s = String(v);
  return /(?:md_dedupe_v\d+|mc_case_v\d+):[0-9a-f]{16,}/.test(s) ? '' : s;
};
window.slRedactKeys = window.slRedactKeys || function (t) {
  return t === null || t === undefined ? t : String(t).replace(/(?:md_dedupe_v\d+|mc_case_v\d+):[0-9a-f]{16,64}/g, '');
};
window.SL_STATE = {
  counties: [], writeCounties: [], failClosedCounties: [], selectedCounties: [], days: 0, custody: '', status: '',
  stateCode: '', minBond: 0, search: '', sort: 'scraped_at', order: 'desc',
  page: 1, limit: 50, leads: [], total: 0, pages: 1,
  defSort: 'lead_score', defOrder: 'desc', defCustody: 'true', defState: '', defMinScore: 1, defNeedsBond: false, defView: 'actionable', defCounty: '', defSelectedCounties: [], defBond: 500, defPage: 1, defLimit: 24,
  scraperData: {}, mongoData: {}, prevHotCount: -1,
  // Badge counters (incremented by SSE, reset on tab visit)
  badges: {
    leads: 0, prospective: 0, activeBonds: 0, tracking: 0,
    intake: 0, indemnitor: 0, calendar: 0
  },
  // Activity feed (live-updated via SSE)
  activityFeed: [],
  // Notification permission state
  notifGranted: false,
};

/* ═══════════════════════════════════════════════════════════
   Device Auto-Detection & Mode Override Engine (Desktop, iPad Pro, iPhone, Android)
   ═══════════════════════════════════════════════════════════ */
const SLDevice = (() => {
  function detectDevice() {
    const ua = (navigator.userAgent || '').toLowerCase();
    const touchPoints = navigator.maxTouchPoints || 0;

    // iPadOS 13+ identifies as Macintosh in userAgent but has touchPoints > 1
    const isIPad = ua.includes('ipad') || (ua.includes('macintosh') && touchPoints > 1);
    const isIPhone = ua.includes('iphone') || ua.includes('ipod');
    const isAndroid = ua.includes('android');
    const isAndroidTablet = isAndroid && !ua.includes('mobile');
    const isAndroidPhone = isAndroid && ua.includes('mobile');

    if (isIPad) return 'ipad';
    if (isIPhone) return 'iphone';
    if (isAndroidTablet) return 'android-tablet';
    if (isAndroidPhone) return 'android-phone';
    return 'desktop';
  }

  function applyDeviceMode(targetMode) {
    const mode = (targetMode && targetMode !== 'auto') ? targetMode : detectDevice();
    document.documentElement.dataset.deviceMode = mode;

    // Update body classes for explicit CSS hooks
    const root = document.documentElement;
    root.className = root.className.replace(/\bdevice-mode-\S+/g, '').trim() + ` device-mode-${mode}`;

    const badge = document.getElementById('deviceModeBadge');
    if (badge) {
      const icons = { 'ipad': '📱', 'iphone': '📱', 'android-tablet': '🤖', 'android-phone': '🤖', 'desktop': '🖥️' };
      badge.textContent = icons[mode] || '⚡';
    }
    console.log(`[SLDevice] Active Device Mode: ${mode} (Selection: ${targetMode || 'auto'})`);
  }

  function setMode(mode) {
    localStorage.setItem('sl_device_mode', mode);
    applyDeviceMode(mode);
    if (typeof toast === 'function') {
      const labels = { 'auto': '⚡ Auto-Detect', 'ipad': '📱 iPad Pro / iPad Mode', 'iphone': '📱 iPhone Mode', 'android-tablet': '🤖 Android Tablet Mode', 'android-phone': '🤖 Android Phone Mode', 'desktop': '🖥️ Desktop Mode' };
      toast(`Formatted for ${labels[mode] || mode}`, 'info');
    }
  }

  function init() {
    const saved = localStorage.getItem('sl_device_mode') || 'auto';
    const sel = document.getElementById('deviceModeSelect');
    if (sel) sel.value = saved;
    applyDeviceMode(saved);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    setTimeout(init, 50);
  }

  return { detectDevice, applyDeviceMode, setMode, init };
})();
window.SLDevice = SLDevice;

const API = location.origin;
const PRESETS = {
  swfl: ['Lee (FL)','Collier (FL)','Charlotte (FL)','DeSoto (FL)','Hendry (FL)','Sarasota (FL)','Manatee (FL)'],
  fl: null, // filled dynamically from SL_STATE.counties with (FL)
  write_book: null, // filled from /api/leads write_counties
  all: [], none: []
};

/** Presets never seed fail_closed source counties (no proven booking key).
 *  Picking the county by hand still shows its rows. */
function dropFailClosed(labels) {
  const closed = (SL_STATE.failClosedCounties || []).map(function(c) { return String(c).toLowerCase(); });
  if (!closed.length) return labels;
  return labels.filter(function(c) {
    const s = String(c);
    const labeled = /\([A-Za-z]{2}\)$/.test(s) ? s : s + ' (FL)';
    return closed.indexOf(labeled.toLowerCase()) === -1;
  });
}

/** Load fail_closed labels once, before any preset is applied. A preset sends
 *  its counties by name, and a named county is an opt-in on /api/leads, so the
 *  list must be known even when Lead Explorer has not loaded yet. */
let _failClosedLoad = null;
function ensureFailClosedCounties() {
  if (SL_STATE.failClosedLoaded) return Promise.resolve();
  if (!_failClosedLoad) {
    _failClosedLoad = fetch(`${API}/api/leads/fail-closed-counties`, { credentials: 'same-origin' })
      .then(function(r) { return r.ok ? r.json() : null; })
      .then(function(d) {
        if (d && Array.isArray(d.fail_closed_counties)) {
          SL_STATE.failClosedCounties = d.fail_closed_counties;
          SL_STATE.failClosedLoaded = true;
        }
      })
      .catch(function() {})
      .then(function() { _failClosedLoad = null; });
  }
  return _failClosedLoad;
}

function writeBookLabels() {
  const names = (SL_STATE.writeCounties && SL_STATE.writeCounties.length)
    ? SL_STATE.writeCounties
    : ['Lee','Charlotte','Collier','Sarasota','Manatee','Hendry','DeSoto','Glades','Palm Beach','Broward','Miami-Dade','Monroe','Martin','St. Lucie','Indian River','Okeechobee','Highlands','Hardee'];
  const counties = SL_STATE.counties || [];
  return dropFailClosed(names.map(function(n) {
    const labeled = n + ' (FL)';
    if (counties.indexOf(labeled) !== -1) return labeled;
    if (counties.indexOf(n) !== -1) return n;
    return labeled;
  }));
}
const SWFL_COUNTIES_LIST = ['Lee', 'Collier', 'Charlotte', 'DeSoto', 'Hendry', 'Sarasota', 'Manatee'];
/** Per-county cooldown so clicking the same county doesn't spam the trigger bus */
const _scraperTriggerCooldownMs = 3 * 60 * 1000;
const _scraperLastTriggered = Object.create(null);
const _scraperRefreshTimers = [];

function isSwflCountyName(county) {
  if (!county) return false;
  const bare = String(county).replace(/\s*\([A-Za-z]{2}\)$/, '').trim().toLowerCase();
  return SWFL_COUNTIES_LIST.map(c => c.toLowerCase()).includes(bare);
}

function _clearScraperRefreshTimers() {
  while (_scraperRefreshTimers.length) {
    clearTimeout(_scraperRefreshTimers.pop());
  }
}

/** Soft-refresh lead/defendant views after an on-demand scrape catch-up. */
function scheduleLeadsRefreshAfterScrape(countyLabel) {
  _clearScraperRefreshTimers();
  const delays = [12000, 35000, 70000]; // scraper engine polls triggers within ~60s
  delays.forEach((ms) => {
    const t = setTimeout(() => {
      try {
        if (typeof applyFilters === 'function') applyFilters();
        if (typeof loadDefendants === 'function') {
          const defTab = document.getElementById('tabDefendants');
          if (defTab && defTab.classList.contains('active')) loadDefendants();
        }
        if (window.SL && typeof SL.toast === 'function' && countyLabel && ms === delays[delays.length - 1]) {
          SL.toast(`Refreshed ${countyLabel} after catch-up scrape`, 'info');
        }
      } catch (e) {
        console.warn('[AutoScraper] refresh after scrape failed:', e);
      }
    }, ms);
    _scraperRefreshTimers.push(t);
  });
}

/**
 * Queue an on-demand scraper run so the county catches up on any arrests
 * the schedule may have missed. Rate-limited per county.
 */
async function triggerCountyScraperAuto(county, opts = {}) {
  if (!county) return false;
  const countyClean = String(county).trim();
  const force = !!(opts && opts.force);
  const key = countyClean.toLowerCase();
  const now = Date.now();
  if (!force && _scraperLastTriggered[key] && (now - _scraperLastTriggered[key]) < _scraperTriggerCooldownMs) {
    console.log(`[AutoScraper] Skip ${countyClean} — cooldown active`);
    return false;
  }
  _scraperLastTriggered[key] = now;
  try {
    const res = await fetch('/api/scraper/run-now', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ county: countyClean })
    });
    const data = await res.json().catch(() => ({}));
    console.log(`[AutoScraper] Queued catch-up scrape for ${countyClean}:`, data.message || data);
    if (data.ok !== false) {
      scheduleLeadsRefreshAfterScrape(data.county || countyClean);
      return true;
    }
  } catch (err) {
    console.warn(`[AutoScraper] Could not auto-trigger scraper for ${countyClean}:`, err);
  }
  return false;
}
window.isSwflCountyName = isSwflCountyName;
window.triggerCountyScraperAuto = triggerCountyScraperAuto;
window.scheduleLeadsRefreshAfterScrape = scheduleLeadsRefreshAfterScrape;

let searchTimer = null;

// ── Auth-aware fetch (session cookie + 401 → re-login) ───────────────────
// After SECRET_KEY / PIN rotation, old sl_session cookies are invalid. The SPA
// shell can stay open while /api/* returns 401. Same-origin fetch already sends
// cookies; we still force credentials and bounce to /login on 401.
(function () {
  const _nativeFetch = window.fetch.bind(window);
  let _redirecting = false;
  window.fetch = function (input, init) {
    const opts = init ? { ...init } : {};
    if (opts.credentials == null) opts.credentials = 'same-origin';
    return _nativeFetch(input, opts).then((res) => {
      if (res.status !== 401 || _redirecting) return res;
      let path = '';
      try {
        if (typeof input === 'string') path = input;
        else if (input && typeof input.url === 'string') path = input.url;
      } catch (_) { /* ignore */ }
      // Only force re-login for app API calls (not third-party / public probes)
      if (path.includes('/api/') && !path.includes('/login') && !path.includes('/api/webhooks/')) {
        _redirecting = true;
        const next = encodeURIComponent(location.pathname + location.search + location.hash);
        location.href = '/login?reason=session_expired&next=' + next;
      }
      return res;
    });
  };
})();

// ── Theme ────────────────────────────────────────────────────────────────
function toggleTheme() {
  const t = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = t;
  localStorage.setItem('sl-theme', t);
}
(function(){ document.documentElement.dataset.theme = localStorage.getItem('sl-theme') || 'dark'; })();

// ── Sidebar nav groups (Twenty-style collapsible folders) ─────────────────
function toggleNavGroup(btn) {
  if (!btn) return;
  const group = btn.dataset.group;
  if (!group) return;
  const body = document.querySelector(`[data-group-body="${group}"]`);
  const open = btn.getAttribute('aria-expanded') === 'true';
  const next = !open;
  btn.setAttribute('aria-expanded', next ? 'true' : 'false');
  if (body) {
    if (next) body.removeAttribute('hidden');
    else body.setAttribute('hidden', '');
  }
  try { localStorage.setItem('sl-nav-group-' + group, next ? '1' : '0'); } catch (_) {}
}

function restoreNavGroups() {
  document.querySelectorAll('.sidebar-group-toggle[data-group]').forEach((btn) => {
    const group = btn.dataset.group;
    let saved = null;
    try { saved = localStorage.getItem('sl-nav-group-' + group); } catch (_) {}
    // Default: Intelligence collapsed (saved null → closed)
    const open = saved === '1';
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    const body = document.querySelector(`[data-group-body="${group}"]`);
    if (body) {
      if (open) body.removeAttribute('hidden');
      else body.setAttribute('hidden', '');
    }
  });
}

// Expand parent Intelligence group if a hidden tab becomes active
function _ensureNavGroupVisible(tabId) {
  const tabBtn = document.querySelector(`.sidebar-btn[data-tab="${tabId}"]`);
  if (!tabBtn) return;
  const body = tabBtn.closest('.sidebar-group-body');
  if (!body || !body.hasAttribute('hidden')) return;
  const group = body.getAttribute('data-group-body');
  const toggle = document.querySelector(`.sidebar-group-toggle[data-group="${group}"]`);
  if (toggle) {
    toggle.setAttribute('aria-expanded', 'true');
    body.removeAttribute('hidden');
  }
}

// ── Tab Switching ─────────────────────────────────────────────────────────
function switchTab(btn) {
  // Accept either a DOM element or a string tab ID (e.g. 'tabImessage')
  if (typeof btn === 'string') {
    const tabId = btn;
    btn = document.querySelector(`.tab-btn[data-tab="${tabId}"], .sidebar-btn[data-tab="${tabId}"]`);
    if (!btn) { console.warn('[switchTab] No tab button found for:', tabId); return; }
  }
  document.querySelectorAll('.tab-btn, .sidebar-btn').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
  btn.classList.add('active');
  const tabId = btn.dataset.tab;
  const panel = document.getElementById(tabId);
  if (panel) {
    panel.classList.add('active');
    // Scroll main page container to top so tab content is never off-screen
    const pc = document.querySelector('.page-container');
    if (pc) pc.scrollTop = 0;
  } else {
    console.warn('[switchTab] No panel found for tab id:', tabId);
  }
  // Close sticky overlays that can paint over other tabs (POA assign, inventory)
  try {
    document.querySelectorAll('.inv-overlay').forEach((el) => {
      if (el.style.display !== 'none') el.style.display = 'none';
    });
  } catch (_) { /* ignore */ }
  _ensureNavGroupVisible(tabId);

  // Reset badge for this tab on visit
  const badgeMap = {
    tabLeads: 'leads', tabProspective: 'prospective', tabActiveBonds: 'activeBonds',
    tabTracking: 'tracking', tabIntake: 'intake', tabIndemnitor: 'indemnitor',
    tabCalendar: 'calendar', tabFTA: 'fta'
  };
  if (badgeMap[tabId]) {
    SL_STATE.badges[badgeMap[tabId]] = 0;
    _updateBadgeEl(badgeMap[tabId], 0);
  }

  // Always refresh Lead Explorer on tab visit so it mirrors live scrapes
  if (tabId === 'tabLeads') applyFilters();
  if (tabId === 'tabDefendants') loadDefendants();
  if (tabId === 'tabHealth') renderHealth();
  if (tabId === 'tabAnalytics') { if (typeof SLAnalytics !== 'undefined') SLAnalytics.load(); }
  if (tabId === 'tabCalendar') { if (typeof SLCalendar !== 'undefined') SLCalendar.load(); }
  if (tabId === 'tabLeeCounty') { if (typeof SLLeeCounty !== 'undefined') SLLeeCounty.init(); }

  // Re-trigger GSAP counter animation for Multi-State Ops state-card metrics
  // when the tab becomes visible (metrics are injected dynamically after init).
  if (tabId === 'tabMultiState') {
    requestAnimationFrame(() => {
      if (typeof SLAnimations !== 'undefined' && typeof SLAnimations.animateCounters === 'function') {
        SLAnimations.animateCounters('.ms-metric-val');
      }
    });
  }
}

// ── Badge Helpers ─────────────────────────────────────────────────────────
const _badgeIds = {
  leads: 'leadsBadge', prospective: 'prospectiveBadge', activeBonds: 'activeBondsBadge',
  tracking: 'trackingBadge', intake: 'intakeBadge', indemnitor: 'indemnitorBadge',
  calendar: 'calendarBadge', fta: 'ftaBadge'
};

function _updateBadgeEl(key, count) {
  const el = document.getElementById(_badgeIds[key]);
  if (!el) return;
  if (count > 0) {
    el.textContent = count > 99 ? '99+' : count;
    el.classList.add('badge-live');
  } else {
    el.textContent = '—';
    el.classList.remove('badge-live');
  }
}

function _decrementBadge(key) {
  if (SL_STATE.badges[key] > 0) {
    SL_STATE.badges[key]--;
    _updateBadgeEl(key, SL_STATE.badges[key]);
  }
}

function _incrementBadge(key) {
  // Only increment if the tab is NOT currently active
  const tabMap = {
    leads: 'tabLeads', prospective: 'tabProspective', activeBonds: 'tabActiveBonds',
    tracking: 'tabTracking', intake: 'tabIntake', indemnitor: 'tabIndemnitor',
    calendar: 'tabCalendar', fta: 'tabFTA'
  };
  const tabEl = document.getElementById(tabMap[key]);
  if (tabEl && tabEl.classList.contains('active')) return;
  SL_STATE.badges[key] = (SL_STATE.badges[key] || 0) + 1;
  _updateBadgeEl(key, SL_STATE.badges[key]);
}

// ── Activity Feed ─────────────────────────────────────────────────────────
function _addActivity(icon, text, type = 'info') {
  const item = { icon, text, type, ts: new Date().toISOString() };
  SL_STATE.activityFeed.unshift(item);
  if (SL_STATE.activityFeed.length > 50) SL_STATE.activityFeed.pop();
  _renderActivityFeed();
}

function _renderActivityFeed() {
  // SSE-driven feed targets the global activity element; Command Center uses
  // #cmdRecentActivity (populated by loadDashboard) to avoid overwrite collision.
  const el = document.getElementById('sseActivityFeed') || document.getElementById('recentActivity');
  if (!el) return;
  if (SL_STATE.activityFeed.length === 0) {
    el.innerHTML = '<div class="activity-empty">No recent activity</div>';
    return;
  }
  el.innerHTML = SL_STATE.activityFeed.slice(0, 20).map(item => `
    <div class="activity-item activity-${item.type}">
      <span class="activity-icon">${item.icon}</span>
      <span class="activity-text">${item.text}</span>
      <span class="activity-time">${timeAgo(item.ts)}</span>
    </div>
  `).join('');
}

// ── Desktop Notifications ─────────────────────────────────────────────────
function _requestNotifPermission() {
  if (!('Notification' in window)) return;
  if (Notification.permission === 'granted') {
    SL_STATE.notifGranted = true;
  } else if (Notification.permission !== 'denied') {
    Notification.requestPermission().then(p => {
      SL_STATE.notifGranted = p === 'granted';
    });
  }
}

function _desktopNotif(title, body, icon = '🍀') {
  if (!SL_STATE.notifGranted || document.hasFocus()) return;
  try {
    new Notification(title, { body, icon: '/favicon.ico', tag: 'shamrock-lead' });
  } catch(e) {}
}

// ── Sound Alerts ──────────────────────────────────────────────────────────
function playHotAlert() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    // Two-tone ascending alert
    [[880, 0], [1100, 0.12], [1320, 0.24]].forEach(([freq, when]) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain); gain.connect(ctx.destination);
      osc.frequency.value = freq;
      osc.type = 'sine';
      gain.gain.setValueAtTime(0.12, ctx.currentTime + when);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + when + 0.25);
      osc.start(ctx.currentTime + when);
      osc.stop(ctx.currentTime + when + 0.25);
    });
  } catch(e) {}
}

function playPaymentAlert() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.connect(gain); gain.connect(ctx.destination);
    osc.frequency.setValueAtTime(523, ctx.currentTime);
    osc.frequency.setValueAtTime(659, ctx.currentTime + 0.1);
    osc.frequency.setValueAtTime(784, ctx.currentTime + 0.2);
    osc.type = 'sine';
    gain.gain.setValueAtTime(0.1, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.5);
    osc.start(ctx.currentTime);
    osc.stop(ctx.currentTime + 0.5);
  } catch(e) {}
}

// ── SSE Real-time Events ──────────────────────────────────────────────────
let _sseRetries = 0;
let _sseInstance = null;

function initSSE() {
  if (_sseInstance) { try { _sseInstance.close(); } catch(e) {} }
  const es = new EventSource('/api/events/stream');
  _sseInstance = es;

  // ── New arrest ──────────────────────────────────────────────────────────
  es.addEventListener('new_arrest', (e) => {
    try {
      const data = JSON.parse(e.data);
      let chargeStr = 'Unknown charge';
      if (Array.isArray(data.charges) && data.charges.length > 0) chargeStr = data.charges[0];
      else if (typeof data.charges === 'string' && data.charges) chargeStr = data.charges;
      if (chargeStr.length > 35) chargeStr = chargeStr.substring(0, 35) + '...';
      
      const bondStr = data.bond_amount && data.bond_amount !== "0" ? `$${data.bond_amount}` : 'No Bond';
      
      const richMsg = `
        <div style="display:flex; flex-direction:column; gap:4px;">
          <strong>${data.full_name}</strong>
          <span style="font-size:0.85em; opacity:0.9;">📍 ${data.county} County</span>
          <span style="font-size:0.85em; opacity:0.9;">⚖️ ${chargeStr}</span>
          <span style="font-size:0.85em; font-weight:600; color:var(--accent);">💰 ${bondStr}</span>
        </div>
      `;
      toast(richMsg, 'info');
      _addActivity('🚨', `New arrest: ${data.full_name} — ${data.county}`, 'info');
      _incrementBadge('leads');
      _desktopNotif('🚨 New Arrest!', `${data.full_name} in ${data.county}`);
    } catch(_) {}
  });

  // ── Hot lead ────────────────────────────────────────────────────────────
  es.addEventListener('hot_lead', (e) => {
    try {
      const data = JSON.parse(e.data);
      toast(`🔥 Hot lead: ${data.full_name} — Score ${data.lead_score}`, 'warning');
      _addActivity('🔥', `Hot lead: ${data.full_name} (${data.county}) · Score ${data.lead_score}`, 'warning');
      _incrementBadge('leads');
      playHotAlert();
      _desktopNotif('🔥 Hot Lead!', `${data.full_name} — Score ${data.lead_score} in ${data.county}`);
    } catch(_) {}
  });

  // ── Rearrest ────────────────────────────────────────────────────────────
  es.addEventListener('rearrest_detected', (e) => {
    try {
      const data = JSON.parse(e.data);
      toast(`🚨 Repeat offender: ${data.full_name}`, 'error');
      _addActivity('🚨', `Repeat offender detected: ${data.full_name}`, 'error');
      if (typeof SLRearrest !== 'undefined') SLRearrest.onSSE(data);
      _desktopNotif('🚨 Repeat Offender!', `${data.full_name} has been rearrested`);
    } catch(_) {}
  });

  // ── Bond written ────────────────────────────────────────────────────────
  es.addEventListener('bond_written', (e) => {
    try {
      const data = JSON.parse(e.data);
      toast(`✅ Bond written: ${data.defendant_name}`, 'success');
      _addActivity('✅', `Bond written: ${data.defendant_name} — ${data.county}`, 'success');
      _incrementBadge('activeBonds');
      if (typeof SLTracking !== 'undefined') SLTracking.onBondWritten(data);
    } catch(_) {}
  });

  // ── Bond exonerated (discharge email or manual) ──────────────────────────
  es.addEventListener('bond_exonerated', (e) => {
    try {
      const data = JSON.parse(e.data);
      const name = data.defendant_name || data.booking_number || 'Defendant';
      const src  = data.source === 'court_email' ? ' via court discharge email'
                 : data.source === 'manual'       ? ' (manual)' : '';
      toast(`✅ Bond exonerated: ${name}${src} — tracking stopped`, 'success');
      _addActivity('✅', `Bond exonerated: ${name}${src}`, 'success');
      _desktopNotif('✅ Bond Exonerated', `${name} — tracking stopped${src}`);
      _decrementBadge('activeBonds');
      if (typeof SLTracking !== 'undefined') SLTracking.onBondExonerated(data);
      if (typeof loadActiveBonds === 'function') loadActiveBonds();
    } catch(_) {}
  });

  // ── Bond status changed (Kanban live sync) ──────────────────────────────
  es.addEventListener('bond_status_changed', (e) => {
    try {
      const data = JSON.parse(e.data);
      if (typeof loadActiveBonds === 'function') loadActiveBonds();
      // If the Kanban board is active and has a reload function
      if (typeof window.SLKanban !== 'undefined' && window.SLKanban.reload) {
        window.SLKanban.reload();
      }
      if (typeof SLActivityFeed !== 'undefined') {
        const title = data.defendant_name || data.booking_number;
        SLActivityFeed.addEvent(`🔄 <strong>${title}</strong> status changed to <span style="color:var(--accent)">${data.status}</span>`);
      }
    } catch(_) {}
  });

  // ── Presence Updates ────────────────────────────────────────────────────
  es.addEventListener('presence_update', (e) => {
    try {
      const data = JSON.parse(e.data);
      // We look for a card or element with data-booking="RECORD_ID"
      // and toggle a presence indicator
      const cards = document.querySelectorAll(`[data-booking="${data.record_id}"]`);
      cards.forEach(card => {
        let presenceBadge = card.querySelector('.sl-presence-badge');
        if (data.action === 'viewing') {
          if (!presenceBadge) {
            presenceBadge = document.createElement('div');
            presenceBadge.className = 'sl-presence-badge';
            presenceBadge.style.cssText = 'position:absolute; top:-8px; right:-8px; background:#10b981; color:#fff; font-size:10px; padding:2px 6px; border-radius:10px; z-index:10; box-shadow:0 0 5px rgba(16,185,129,0.5);';
            card.style.position = 'relative';
            card.appendChild(presenceBadge);
          }
          presenceBadge.textContent = `👁 ${data.user} viewing`;
          presenceBadge.style.display = 'block';
        } else {
          if (presenceBadge) presenceBadge.style.display = 'none';
        }
      });
    } catch(_) {}
  });

  // ── Global Helper for Reporting Presence ────────────────────────────────
  window.reportPresence = async function(recordId, action) {
    try {
      // Assuming a simple agent identifier, fallback to "Agent"
      const agent = localStorage.getItem('sl_agent_name') || 'Agent';
      await fetch('/api/events/presence', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: String(recordId), user: agent, action: action })
      });
    } catch(e) { console.error('Failed to report presence', e); }
  };

  // ── Payment confirmed ───────────────────────────────────────────────────
  es.addEventListener('payment_confirmed', (e) => {
    try {
      const data = JSON.parse(e.data);
      const amt = data.amount ? `$${Number(data.amount).toLocaleString()}` : '';
      toast(`💰 Payment received: ${amt} — ${data.defendant_name || data.customer_name || ''}`, 'success');
      _addActivity('💰', `Payment received: ${amt} for ${data.defendant_name || data.booking_number || ''}`, 'success');
      playPaymentAlert();
      _desktopNotif('💰 Payment Received!', `${amt} — ${data.defendant_name || ''}`);
    } catch(_) {}
  });

  // ── Payment received (legacy event name) ────────────────────────────────
  es.addEventListener('payment_received', (e) => {
    try {
      const data = JSON.parse(e.data);
      const amt = data.amount ? `$${Number(data.amount).toLocaleString()}` : '';
      toast(`💰 Payment: ${amt}`, 'success');
      _addActivity('💰', `Payment: ${amt}`, 'success');
      playPaymentAlert();
    } catch(_) {}
  });

  // ── Document signed ─────────────────────────────────────────────────────
  es.addEventListener('document_signed', (e) => {
    try {
      const data = JSON.parse(e.data);
      toast(`📝 Document signed: ${data.document_name || data.booking_number || ''}`, 'success');
      _addActivity('📝', `Document signed: ${data.document_name || ''} for ${data.defendant_name || data.booking_number || ''}`, 'success');
      _desktopNotif('📝 Document Signed', `${data.document_name || 'Bond document'} completed`);
    } catch(_) {}
  });

  // ── New intake ──────────────────────────────────────────────────────────
  es.addEventListener('new_intake', (e) => {
    try {
      const data = JSON.parse(e.data);
      toast(`📥 New intake: ${data.defendant_name || data.source || 'Unknown'}`, 'info');
      _addActivity('📥', `New intake: ${data.defendant_name || ''} via ${data.source || ''}`, 'info');
      _incrementBadge('intake');
      if (typeof SLIntake !== 'undefined') SLIntake.load();
    } catch(_) {}
  });

  // ── Incoming message ────────────────────────────────────────────────────
  es.addEventListener('message_received', (e) => {
    try {
      const data = JSON.parse(e.data);
      const who = data.phone || data.from || 'unknown';
      const preview = data.message || data.preview || data.text || data.body || '';
      toast(`📱 Message from …${String(who).slice(-4)}`, 'info');
      _addActivity('📱', `iMessage from …${String(who).slice(-4)}: ${String(preview).slice(0, 60)}`, 'info');
      _incrementBadge('prospective');
      if (typeof SLProspective !== 'undefined') SLProspective.handleSSEEvent('message_received', data);
      // Live-update the iMessage Control Center thread + sidebar
      if (typeof SLiMessage !== 'undefined' && typeof SLiMessage.onInboundMessage === 'function') {
        SLiMessage.onInboundMessage(data);
      }
      _desktopNotif('📱 New iMessage', `From …${String(who).slice(-4)}: ${String(preview).slice(0, 80)}`);
    } catch(_) {}
  });

  es.addEventListener('sms_received', (e) => {
    try {
      const data = JSON.parse(e.data);
      toast(`💬 SMS from ${data.from || data.phone || 'unknown'}`, 'info');
      _addActivity('💬', `SMS from ${data.from || data.phone || ''}: ${(data.body || data.message || '').slice(0, 60)}`, 'info');
      _incrementBadge('prospective');
      if (typeof SLProspective !== 'undefined') SLProspective.handleSSEEvent('sms_received', data);
      if (typeof SLiMessage !== 'undefined' && typeof SLiMessage.onInboundMessage === 'function') {
        SLiMessage.onInboundMessage(data);
      }
      _desktopNotif('💬 New SMS', `From ${data.from || data.phone || 'contact'}: ${(data.body || data.message || '').slice(0, 80)}`);
    } catch(_) {}
  });

  // ── New reply (explicit reply event) ────────────────────────────────────
  es.addEventListener('new_reply', (e) => {
    try {
      const data = JSON.parse(e.data);
      const name = data.defendant_name || data.from || data.phone || 'contact';
      toast(`🔔 New reply from ${name}`, 'success');
      _addActivity('🔔', `New reply: ${name} — ${(data.message || data.text || data.preview || '').slice(0, 60)}`, 'success');
      _incrementBadge('prospective');
      if (typeof SLProspective !== 'undefined') SLProspective.handleSSEEvent('new_reply', data);
      if (typeof SLiMessage !== 'undefined' && typeof SLiMessage.onInboundMessage === 'function') {
        SLiMessage.onInboundMessage(data);
      }
      playHotAlert();
      _desktopNotif('🔔 New Reply!', `${name}: ${(data.message || data.text || data.preview || '').slice(0, 80)}`);
    } catch(_) {}
  });

  // ── FTA detected ────────────────────────────────────────────────────────
  es.addEventListener('bond_fta_detected', (e) => {
    try {
      const data = JSON.parse(e.data);
      const name = data.defendant_name || data.booking_number || 'Defendant';
      const level = data.escalation_level || 1;
      const levelLabel = level >= 3 ? '🆘 Level 3' : level >= 2 ? '🔴 Level 2' : '⚠️ Level 1';
      toast(`🚨 FTA ${levelLabel}: ${name}`, 'error');
      _addActivity('🚨', `FTA detected (${levelLabel}): ${name} — ${data.county || ''}`, 'error');
      _incrementBadge('fta');
      playHotAlert();
      _desktopNotif('🚨 FTA Alert!', `${levelLabel} — ${name}`);
      // Refresh FTA tab if open
      if (typeof SLFTA !== 'undefined') SLFTA.load();
    } catch(_) {}
  });

  // ── Bond renewed ────────────────────────────────────────────────────────
  es.addEventListener('bond_renewed', (e) => {
    try {
      const data = JSON.parse(e.data);
      const name = data.defendant_name || data.booking_number || 'Bond';
      toast(`🔄 Bond renewed: ${name} — new court date set`, 'success');
      _addActivity('🔄', `Bond renewed: ${name} (${data.renewal_reason || ''})`, 'success');
    } catch(_) {}
  });

  // ── Missed payment ───────────────────────────────────────────────────────
  es.addEventListener('payment_missed', (e) => {
    try {
      const data = JSON.parse(e.data);
      const name = data.defendant_name || data.booking_number || 'Defendant';
      const amt = data.amount_due ? `$${Number(data.amount_due).toLocaleString()}` : '';
      toast(`💸 Missed payment: ${name} ${amt}`, 'error');
      _addActivity('💸', `Missed payment: ${name} — ${amt} overdue`, 'error');
      _desktopNotif('💸 Missed Payment', `${name} — ${amt} overdue`);
    } catch(_) {}
  });

  // ── Scraper error ───────────────────────────────────────────────────────
  es.addEventListener('scraper_error', (e) => {
    try {
      const data = JSON.parse(e.data);
      toast(`⚠️ Scraper error: ${data.county || data.scraper || ''}`, 'error');
      _addActivity('⚠️', `Scraper error: ${data.county || data.scraper || ''} — ${data.error || ''}`, 'error');
    } catch(_) {}
  });

  // ── Court reminder sent ─────────────────────────────────────────────────
  es.addEventListener('court_reminder_sent', (e) => {
    try {
      const data = JSON.parse(e.data);
      _addActivity('📅', `Court reminder sent to ${data.defendant_name || ''} (${data.county || ''})`, 'info');
      _incrementBadge('calendar');
    } catch(_) {}
  });

  // ── Heartbeat (keep connection alive) ───────────────────────────────────
  es.addEventListener('heartbeat', () => {
    _sseRetries = 0; // Reset retry counter on heartbeat
  });

  es.onerror = () => {
    es.close();
    _sseInstance = null;
    _sseRetries++;
    if (_sseRetries <= 5) {
      const delays = [5000, 15000, 30000, 60000, 120000];
      const delay = delays[Math.min(_sseRetries - 1, delays.length - 1)];
      setTimeout(initSSE, delay);
    }
    // Never reload the page — SSE is optional enhancement
  };
}

// Request notification permission on first user interaction
document.addEventListener('click', function _firstClick() {
  _requestNotifPermission();
  document.removeEventListener('click', _firstClick);
}, { once: true });

// Only attempt SSE if browser supports it
try { initSSE(); } catch(_) {}

// ── Keyboard Shortcuts ────────────────────────────────────────────────────
document.addEventListener('keydown', function(e) {
  // Ignore if typing in an input
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.isContentEditable) return;

  // Cmd/Ctrl+K — Quick search
  if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
    e.preventDefault();
    const searchInput = document.getElementById('searchInput');
    if (searchInput) {
      // Switch to leads tab first
      const leadsBtn = document.querySelector('[data-tab="tabLeads"]');
      if (leadsBtn) { leadsBtn.click(); }
      setTimeout(() => { searchInput.focus(); searchInput.select(); }, 100);
    }
    return;
  }

  // Number keys 1-9 for tab switching (no modifier)
  if (!e.metaKey && !e.ctrlKey && !e.altKey && e.key >= '1' && e.key <= '9') {
    const tabBtns = document.querySelectorAll('.tab-btn:not(.inv-tab-trigger), .sidebar-btn');
    const idx = parseInt(e.key) - 1;
    if (tabBtns[idx]) tabBtns[idx].click();
    return;
  }

  // R — Refresh
  if (!e.metaKey && !e.ctrlKey && e.key === 'r') {
    if (typeof SL !== 'undefined' && SL.refresh) SL.refresh();
    return;
  }
});

// ── County Multi-Select (Lead Explorer) ───────────────────────────────────
function toggleCountyDropdown() {
  const dd = document.getElementById('countyDropdown');
  const tr = document.querySelector('#countySelect .multi-select-trigger');
  if (!dd) return;
  const open = dd.classList.toggle('show');
  if (tr) tr.classList.toggle('open', open);
  // Close defendants multi-select if open
  document.getElementById('defCountyDropdown')?.classList.remove('show');
  document.getElementById('defCountyTrigger')?.classList.remove('open');
}

// ── County Multi-Select (Defendants tab) ──────────────────────────────────
function toggleDefCountyDropdown() {
  const dd = document.getElementById('defCountyDropdown');
  const tr = document.getElementById('defCountyTrigger');
  if (!dd) return;
  const open = dd.classList.toggle('show');
  if (tr) tr.classList.toggle('open', open);
  document.getElementById('countyDropdown')?.classList.remove('show');
  document.querySelector('#countySelect .multi-select-trigger')?.classList.remove('open');
}

function buildDefCountyOptions(counties) {
  counties = dedupeCountyList(counties || SL_STATE.counties || []);
  const el = document.getElementById('defCountyOptions');
  if (!el) return;
  const selected = SL_STATE.defSelectedCounties || [];
  el.innerHTML = counties.map(c => {
    const safe = String(c).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    const chk = selected.includes(c) ? 'checked' : '';
    return `<label class="multi-select-option ${chk ? 'checked' : ''}"><input type="checkbox" value="${c.replace(/"/g, '&quot;')}" ${chk} onchange="SL.toggleDefCounty('${safe}', this.checked)" onclick="event.stopPropagation()">${c}</label>`;
  }).join('');
  updateDefCountyLabel();
}

function toggleDefCounty(county, checked) {
  if (!Array.isArray(SL_STATE.defSelectedCounties)) SL_STATE.defSelectedCounties = [];
  if (checked && !SL_STATE.defSelectedCounties.includes(county)) {
    SL_STATE.defSelectedCounties.push(county);
  } else if (!checked) {
    SL_STATE.defSelectedCounties = SL_STATE.defSelectedCounties.filter(c => c !== county);
  }
  // Keep actionable lead_score ranking when picking a county (or respect current sort)
  SL_STATE.defSort = document.getElementById('defSort')?.value || SL_STATE.defSort || 'lead_score';
  SL_STATE.defOrder = (SL_STATE.defSort === 'full_name' || SL_STATE.defSort === 'county') ? 'asc' : 'desc';
  SL_STATE.defPage = 1;

  updateDefCountyLabel();
  buildDefCountyOptions(SL_STATE.counties);
  // Mirror into hidden field for legacy code paths
  const hidden = document.getElementById('defCountyFilter');
  if (hidden) hidden.value = SL_STATE.defSelectedCounties.join(',');
  if (typeof loadDefendants === 'function') loadDefendants();

  // Any county selection triggers catch-up scrape
  if (checked) {
    triggerCountyScraperAuto(county);
  }
}

function updateDefCountyLabel() {
  const el = document.getElementById('defCountyLabel');
  if (!el) return;
  const selected = SL_STATE.defSelectedCounties || [];
  const n = selected.length;
  if (n === 0) el.innerHTML = 'All Counties';
  else if (n <= 2) el.innerHTML = selected.join(', ');
  else el.innerHTML = `${n} counties <span class="multi-select-count">${n}</span>`;
}

function filterDefCountyOptions(q) {
  const needle = (q || '').toLowerCase();
  document.querySelectorAll('#defCountyOptions .multi-select-option').forEach(o => {
    o.style.display = o.textContent.toLowerCase().includes(needle) ? '' : 'none';
  });
}

async function applyDefCountyPreset(name) {
  await ensureFailClosedCounties();
  const counties = SL_STATE.counties || [];
  if (name === 'clear' || name === 'all' || name === 'none') {
    SL_STATE.defSelectedCounties = [];
  } else if (name === 'fl') {
    SL_STATE.defSelectedCounties = counties.filter(c => /\(FL\)$/i.test(c));
  } else if (name === 'write_book') {
    SL_STATE.defSelectedCounties = writeBookLabels().filter(function(c) {
      return counties.indexOf(c) !== -1 || counties.some(function(x) {
        return String(x).toLowerCase().indexOf(c.split(' (')[0].toLowerCase()) === 0;
      });
    });
  } else if (name === 'swfl') {
    SL_STATE.defSelectedCounties = [...(PRESETS.swfl || [])].filter(c =>
      counties.includes(c) || counties.some(x => x.toLowerCase().startsWith(c.split(' (')[0].toLowerCase()))
    );
    // Prefer labeled forms present in county list
    if (!SL_STATE.defSelectedCounties.length) {
      const swflBare = ['Lee', 'Collier', 'Charlotte', 'DeSoto', 'Hendry', 'Sarasota', 'Manatee'];
      SL_STATE.defSelectedCounties = counties.filter(c => {
        const bare = c.replace(/\s*\([A-Za-z]{2}\)$/, '');
        return swflBare.some(b => bare.toLowerCase() === b.toLowerCase() && (/\(FL\)$/i.test(c) || !/\([A-Za-z]{2}\)$/.test(c)));
      });
    }
  } else {
    SL_STATE.defSelectedCounties = [...(PRESETS[name] || [])];
  }
  SL_STATE.defSelectedCounties = dropFailClosed(SL_STATE.defSelectedCounties);
  // Preserve chosen actionable sort instead of forcing raw scraped_at
  SL_STATE.defSort = document.getElementById('defSort')?.value || SL_STATE.defSort || 'lead_score';
  SL_STATE.defOrder = (SL_STATE.defSort === 'full_name' || SL_STATE.defSort === 'county') ? 'asc' : 'desc';
  SL_STATE.defPage = 1;

  updateDefCountyLabel();
  buildDefCountyOptions(counties);
  const hidden = document.getElementById('defCountyFilter');
  if (hidden) hidden.value = SL_STATE.defSelectedCounties.join(',');
  if (typeof loadDefendants === 'function') loadDefendants();

  // Catch-up scrapes for focused presets only (avoid firing all FL at once)
  if (name === 'swfl') {
    const swflList = ['Lee (FL)', 'Collier (FL)', 'Charlotte (FL)', 'DeSoto (FL)', 'Hendry (FL)', 'Sarasota (FL)', 'Manatee (FL)'];
    swflList.forEach(c => triggerCountyScraperAuto(c));
  } else if (SL_STATE.defSelectedCounties.length && SL_STATE.defSelectedCounties.length <= 8) {
    SL_STATE.defSelectedCounties.forEach(c => triggerCountyScraperAuto(c));
  }
}
/** De-dupe bare names against labeled forms: keep "Lee (FL)", drop bare "Lee" when labeled exists. */
function dedupeCountyList(counties) {
  const list = Array.isArray(counties) ? counties.filter(Boolean) : [];
  const labeled = new Set();
  const bareFromLabeled = new Set();
  list.forEach(c => {
    const m = String(c).match(/^(.+?)\s*\(([A-Za-z]{2})\)$/);
    if (m) {
      labeled.add(c);
      bareFromLabeled.add(m[1].trim().toLowerCase());
    }
  });
  const out = [];
  const seen = new Set();
  list.forEach(c => {
    const s = String(c).trim();
    if (!s || seen.has(s)) return;
    const m = s.match(/^(.+?)\s*\(([A-Za-z]{2})\)$/);
    if (!m && bareFromLabeled.has(s.toLowerCase())) return; // bare absorbed by labeled
    seen.add(s);
    out.push(s);
  });
  return out.sort((a, b) => a.localeCompare(b));
}

function buildCountyOptions(counties) {
  counties = dedupeCountyList(counties);
  SL_STATE.counties = counties;
  const selectedState = (document.getElementById('stateFilter')?.value || SL_STATE.stateCode || '').toUpperCase();
  let displayCounties = counties;
  if (selectedState) {
    const stRegex = new RegExp(`\\(${selectedState}\\)$`, 'i');
    const filtered = counties.filter(c => stRegex.test(c));
    if (filtered.length) displayCounties = filtered;
  }
  const el = document.getElementById('countyOptions');
  if (el) {
    el.innerHTML = displayCounties.map(c => {
      const safe = String(c).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
      const chk = SL_STATE.selectedCounties.includes(c) ? 'checked' : '';
      return `<label class="multi-select-option ${chk?'checked':''}"><input type="checkbox" value="${c.replace(/"/g, '&quot;')}" ${chk} onchange="toggleCounty('${safe}',this.checked)" onclick="event.stopPropagation()">${c}</label>`;
    }).join('');
  }
  updateCountyLabel();
  // Keep Defendants multi-select in sync (checkboxes, not single <select>)
  buildDefCountyOptions(displayCounties);
  // Populate calendar county filter (single-select still OK)
  const cf = document.getElementById('calCountyFilter');
  if (cf && cf.options.length <= 1) {
    counties.forEach(c => { const o = document.createElement('option'); o.value = c; o.textContent = c; cf.appendChild(o); });
  }
}
function toggleCounty(county, checked) {
  if (checked && !SL_STATE.selectedCounties.includes(county)) SL_STATE.selectedCounties.push(county);
  else SL_STATE.selectedCounties = SL_STATE.selectedCounties.filter(c => c !== county);

  // Newest first: scraped_at surfaces catch-up fills; arrest_date is secondary UI label
  SL_STATE.sort = 'scraped_at';
  SL_STATE.order = 'desc';
  SL_STATE.page = 1;

  updateCountyLabel(); buildCountyOptions(SL_STATE.counties); applyFilters();

  // Any county selection triggers catch-up scrape so roster is not stale
  if (checked) {
    triggerCountyScraperAuto(county);
  }
}
function updateCountyLabel() {
  const el = document.getElementById('countyLabel');
  const n = SL_STATE.selectedCounties.length;
  if (n === 0) el.innerHTML = 'All Counties';
  else if (n <= 3) el.innerHTML = SL_STATE.selectedCounties.join(', ');
  else el.innerHTML = `${n} counties <span class="multi-select-count">${n}</span>`;
}
function filterCountyOptions(q) {
  document.querySelectorAll('#countyOptions .multi-select-option').forEach(o => {
    o.style.display = o.textContent.toLowerCase().includes(q.toLowerCase()) ? '' : 'none';
  });
}
async function applyPreset(name) {
  const clicked = (typeof event !== 'undefined' && event && event.target) ? event.target.closest('.preset-btn') : null;
  await ensureFailClosedCounties();
  document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('active'));
  if (name === 'all' || name === 'none') {
    SL_STATE.selectedCounties = [];
  } else if (name === 'fl') {
    SL_STATE.selectedCounties = dropFailClosed((SL_STATE.counties || []).filter(c => /\(FL\)$/i.test(c)));
  } else if (name === 'write_book') {
    SL_STATE.selectedCounties = writeBookLabels();
  } else {
    SL_STATE.selectedCounties = dropFailClosed([...(PRESETS[name] || [])]);
  }
  if (clicked) clicked.classList.add('active');

  // Newest first (scraped_at = live catch-up order)
  SL_STATE.sort = 'scraped_at';
  SL_STATE.order = 'desc';
  SL_STATE.page = 1;

  buildCountyOptions(SL_STATE.counties); applyFilters();

  // Catch-up scrapes: SWFL always; other presets only when small enough to not stampede
  if (name === 'swfl') {
    const swflList = ['Lee (FL)', 'Collier (FL)', 'Charlotte (FL)', 'DeSoto (FL)', 'Hendry (FL)', 'Sarasota (FL)', 'Manatee (FL)'];
    swflList.forEach(c => triggerCountyScraperAuto(c));
  } else if (SL_STATE.selectedCounties.length && SL_STATE.selectedCounties.length <= 8) {
    SL_STATE.selectedCounties.forEach(c => triggerCountyScraperAuto(c));
  }
}

// ── Filter Helpers ────────────────────────────────────────────────────────
function setDays(d) {
  SL_STATE.days = d; SL_STATE.page = 1;
  document.querySelectorAll('#dateRange button').forEach(b => b.classList.remove('active'));
  event.target.classList.add('active'); applyFilters();
}
function setBond(v) {
  SL_STATE.minBond = v; SL_STATE.page = 1;
  document.querySelectorAll('#bondRange button').forEach(b => b.classList.remove('active'));
  event.target.classList.add('active'); applyFilters();
}
function setDefBond(v, btnEl) {
  SL_STATE.defBond = Number(v) || 0;
  SL_STATE.defNeedsBond = false;
  SL_STATE.defPage = 1;
  document.querySelectorAll('#defBondRange button').forEach(b => {
    const bv = Number(b.dataset.bond);
    b.classList.toggle('active', btnEl ? b === btnEl : bv === SL_STATE.defBond);
  });
  loadDefendants();
}
function sortBy(field) {
  if (SL_STATE.sort === field) SL_STATE.order = SL_STATE.order === 'desc' ? 'asc' : 'desc';
  else { SL_STATE.sort = field; SL_STATE.order = 'desc'; }
  SL_STATE.page = 1;
  document.querySelectorAll('th[data-sort]').forEach(th => th.classList.remove('sort-asc','sort-desc'));
  const th = document.querySelector(`th[data-sort="${field}"]`);
  if (th) th.classList.add(SL_STATE.order === 'desc' ? 'sort-desc' : 'sort-asc');
  applyFilters();
}
function debounceSearch() { clearTimeout(searchTimer); searchTimer = setTimeout(() => { SL_STATE.search = document.getElementById('searchInput').value; SL_STATE.page = 1; applyFilters(); }, 350); }
function debounceDefSearch() { clearTimeout(searchTimer); searchTimer = setTimeout(loadDefendants, 350); }

// ── SL namespace is defined in sl-features.js ─────────────────────────────

// ── Utilities ─────────────────────────────────────────────────────────────
function fmt(n) { return n >= 1000000 ? (n/1000000).toFixed(1)+'M' : n >= 1000 ? (n/1000).toFixed(1)+'K' : n.toString(); }
function timeAgo(iso) {
  if(!iso) return '—';
  const d=(Date.now()-new Date(iso).getTime())/1000;
  if(d<60) return Math.round(d)+'s ago';
  if(d<3600) return Math.round(d/60)+'m ago';
  if(d<86400) return Math.round(d/3600)+'h ago';
  return Math.round(d/86400)+'d ago';
}
function fmtDate(d) {
  if(!d) return '—';
  try {
    const s = String(d).trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
      const [y, m, day] = s.split('-').map(Number);
      return new Date(y, m - 1, day).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: '2-digit' });
    }
    const dt = new Date(s);
    return isNaN(dt) ? d : dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: '2-digit' });
  } catch(e) { return d; }
}
function isCourtSoon(d) {
  if(!d) return false;
  try { const dt=new Date(d); const diff=(dt-Date.now())/(1000*60*60*24); return diff>=0&&diff<=3; } catch(e) { return false; }
}

// ── Toast Notifications ───────────────────────────────────────────────────
const _toastQueue = [];
let _toastActive = false;

function toast(msg, type='info') {
  _toastQueue.push({ msg, type });
  if (!_toastActive) _processToastQueue();
}
window.toast = toast;
// Compat for modules that call SL.toast(...)
if (typeof window.SL === 'undefined') window.SL = {};
window.SL.toast = toast;

function _processToastQueue() {
  if (_toastQueue.length === 0) { _toastActive = false; return; }
  _toastActive = true;
  const { msg, type } = _toastQueue.shift();
  const t = document.getElementById('toast');
  if (!t) { _toastActive = false; return; }
  const icons = { success: '✅', error: '❌', info: 'ℹ️', warning: '⚠️' };
  t.querySelector('.toast-icon').textContent = icons[type] || 'ℹ️';
  // Use innerHTML to support premium multi-line rich text toasts
  t.querySelector('.toast-message').innerHTML = msg;
  t.className = `toast-notification toast-${type} show`;
  setTimeout(() => {
    t.classList.remove('show');
    setTimeout(_processToastQueue, 300);
  }, 4500);
}

/* ═══════════════════════════════════════════════════════════
   Rapid Keyboard Navigation (Double-Space & Double-Tab to Next Field)
   + Native Handwriting to Text & Emoji Helper
   ═══════════════════════════════════════════════════════════ */
const SLFormNav = (() => {
  let lastKey = '';
  let lastKeyTime = 0;
  const DOUBLE_KEY_THRESHOLD = 350; // ms

  const EMOJI_MAP = {
    ':shamrock:': '☘️', ':clover:': '☘️', '☘': '☘️',
    ':scale:': '⚖️', ':scales:': '⚖️', ':court:': '🏛️',
    ':bond:': '📜', ':money:': '💵', ':phone:': '📞',
    ':write:': '✍️', ':warning:': '⚠️', ':alert:': '⏰',
    ':check:': '✅', ':cross:': '❌', ':star:': '⭐',
    ':thumb:': '👍', ':thumbsup:': '👍', ':)': '😊', ':(': '🙁'
  };

  function getFocusableFields(container = document) {
    const selector = 'input:not([type="hidden"]):not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled])';
    return Array.from(container.querySelectorAll(selector)).filter(el => {
      return el.offsetWidth > 0 && el.offsetHeight > 0 && getComputedStyle(el).visibility !== 'hidden';
    });
  }

  function focusNextField(currentEl) {
    const scope = currentEl.closest('.modal, .slc-modal-box, .panel, .filters, form') || document.body;
    const fields = getFocusableFields(scope);
    const index = fields.indexOf(currentEl);
    if (index >= 0 && index < fields.length - 1) {
      const next = fields[index + 1];
      next.focus();
      if (typeof next.select === 'function' && next.type !== 'button') {
        try { next.select(); } catch (_) {}
      }
    }
  }

  function handleKeydown(e) {
    const target = e.target;
    if (!target || !['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return;

    const now = Date.now();
    const key = e.key;

    // Check for Rapid Double-Space (Spacebar) or Rapid Double-Tab
    if (key === ' ' || key === 'Tab') {
      if (lastKey === key && (now - lastKeyTime) <= DOUBLE_KEY_THRESHOLD) {
        e.preventDefault();
        e.stopPropagation();
        // Trim trailing space if double-space was pressed
        if (key === ' ' && typeof target.value === 'string' && target.value.endsWith(' ')) {
          target.value = target.value.slice(0, -1);
        }
        focusNextField(target);
        lastKey = '';
        lastKeyTime = 0;
        return;
      }
      lastKey = key;
      lastKeyTime = now;
    } else {
      lastKey = '';
      lastKeyTime = 0;
    }
  }

  function handleInput(e) {
    const target = e.target;
    if (!target || !['INPUT', 'TEXTAREA'].includes(target.tagName) || typeof target.value !== 'string') return;

    let val = target.value;
    let modified = false;

    for (const [shortcut, emoji] of Object.entries(EMOJI_MAP)) {
      if (val.includes(shortcut)) {
        val = val.replace(shortcut, emoji);
        modified = true;
      }
    }

    if (modified) {
      target.value = val;
    }
  }

  function init() {
    document.addEventListener('keydown', handleKeydown, true);
    document.addEventListener('input', handleInput, true);
    console.log('[SLFormNav] Rapid Double-Space & Double-Tab Field Navigation Active');
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    setTimeout(init, 100);
  }

  return { init, focusNextField };
})();
window.SLFormNav = SLFormNav;
