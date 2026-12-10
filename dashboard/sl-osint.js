/* ═══════════════════════════════════════════════════════════════════
   ShamrockLeads — OSINT Intelligence Workstation v2
   Admin-Only · Multi-Engine Platform
   Maigret · Sherlock · Blackbird · SpiderFoot · Ignorant · Holehe · Toutatis
   ═══════════════════════════════════════════════════════════════════ */
/* global SL */
(function () {
  'use strict';

  const API = window.API || '';
  const ADMIN_KEY = window.OSINT_ADMIN_KEY || '';

  // ── State ──────────────────────────────────────────────────────────
  let _scans = [];
  let _activeScan = null;
  let _pollTimer = null;
  let _toolStatus = null;
  let _activeTab = 'summary';
  let _activeSubtab = 'scan';
  let _accountFilter = { source: 'all', category: 'all' };
  let _sweepFilter = { status: 'found', source: 'all', sort: 'confidence', hideFp: true };
  let _sightingsMap = null;
  let _sightingsLayer = null;
  let _selectedEngines = new Set(['maigret']);
  let _testImageFile = null;
  let _testImageThumbUrl = null;
  let _exifImageFile = null;
  let _exifImageThumbUrl = null;
  let _scanImageFile = null;
  let _testPollTimer = null;
  let _exifPollTimer = null;
  let _uiBound = false;
  let _pkgFilter = 'all';
  let _lookupResults = [];
  let _loadedSubject = null;
  let _phoneMode = 'single';
  let _phoneLastResults = null;
  let _skipPhoneByDigits = new Map();
  let _phoneMap = null;
  let _phoneMapLayer = null;
  let _ignorantPlatforms = new Set(['instagram', 'snapchat', 'amazon']);
  let _cliOptions = {
    maigret_site_timeout: 12,
    maigret_all_sites: false,
    tookie_webscrape: false,
    tookie_threads: 10,
    sherlock_timeout: 10,
    sherlock_nsfw: false,
    blackbird_nsfw: false,
    holehe_all_modules: false,
    spiderfoot_profile: 'passive',
  };

  // ── Public API ─────────────────────────────────────────────────────
  window.SLOSINT = {
    init,
    load,
    runScan,
    openScan,
    closeScan,
    toggleEngine,
    switchTab,
    switchSubtab,
    onTestEngineChange,
    clearTestImage,
    clearExifImage,
    clearScanImage,
    runSingleEngineTest,
    analyzeExifUrl,
    createTrapeSession,
    onTrapeLureTemplateChange,
    sendTrapeViaIMessage,
    exportJSON,
    exportCSV,
    exportPDF,
    exportPDFForId,
    attachToSubject,
    importToActiveForm,
    markRelevant,
    markIrrelevant,
    deleteScan,
    clearAllScans,
    saveGhuntLogin,
    applyPlaybook,
    pivotToScan,
    testEngineFromMatrix,
    refreshHealth,
    setPackageFilter,
    setScanPreset,
    setTopSites,
    setCliOption,
    toggleCliOption,
    toggleSpiderfootProfile,
    copyCliCommand,
    selectAllReadyEngines,
    autoSelectMatchingEngines,
    clearScanForm,
    loadSubjectFromLookup,
    clearLoadedSubject,
    setPhoneMode,
    applyPhonePreset,
    toggleIgnorantPlatform,
    loadSkipPhoneBatch,
    runPhoneSuite,
    exportPhoneResultsCSV,
    exportPhoneResultsJSON,
    sendPhoneToTrape,
    applySweepFilter,
    exportSweepCsv,
    applySightingsFilter,
  };

  // ── Helpers ────────────────────────────────────────────────────────
  const $ = id => document.getElementById(id);
  const toast = (msg, type) => { if (window.SL?.toast) SL.toast(msg, type); else console.log(msg); };
  const fmt = ts => ts ? new Date(ts).toLocaleString() : '—';
  const headers = () => {
    const h = { 'Content-Type': 'application/json' };
    if (ADMIN_KEY) h['X-Admin-Key'] = ADMIN_KEY;
    return h;
  };
  const authHeaders = () => {
    const h = {};
    if (ADMIN_KEY) h['X-Admin-Key'] = ADMIN_KEY;
    return h;
  };
  const _formatBytes = (bytes) => {
    if (!bytes && bytes !== 0) return '';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  };

  // ── Init ───────────────────────────────────────────────────────────
  async function init() {
    _bindUI();
    onTestEngineChange();
    await _checkToolStatus();
    await load();
  }

  function _bindUI() {
    if (_uiBound) return;
    _uiBound = true;
    const scanBtn = $('osintScanBtn');
    if (scanBtn) scanBtn.addEventListener('click', runScan);

    // Engine chips
    document.querySelectorAll('.osint-engine-chip').forEach(chip => {
      chip.addEventListener('click', () => {
        const engine = chip.dataset.engine;
        if (engine) toggleEngine(engine);
      });
    });

    // Search/filter
    const searchInput = $('osintSearchInput');
    if (searchInput) {
      searchInput.addEventListener('input', _debounce(() => load(), 400));
    }
    const sortSelect = $('osintSortSelect');
    if (sortSelect) sortSelect.addEventListener('change', () => load());
    const statusFilter = $('osintStatusFilter');
    if (statusFilter) statusFilter.addEventListener('change', () => load());

    const phoneInput = $('osintPhone');
    if (phoneInput) {
      phoneInput.addEventListener('input', _debounce(() => _updateAdaptiveFields(), 300));
      phoneInput.addEventListener('change', () => _updateAdaptiveFields());
    }
    const emailInput = $('osintEmail');
    if (emailInput) {
      emailInput.addEventListener('input', _debounce(() => _updateAdaptiveFields(), 300));
      emailInput.addEventListener('change', () => _updateAdaptiveFields());
    }
    const plateInput = $('osintPlate');
    if (plateInput) {
      plateInput.addEventListener('input', _debounce(() => _updateAdaptiveFields(), 300));
      plateInput.addEventListener('change', () => _updateAdaptiveFields());
    }
    const userInput = $('osintUsernames');
    if (userInput) {
      userInput.addEventListener('input', _debounce(() => _updateAdaptiveFields(), 300));
      userInput.addEventListener('change', () => _updateAdaptiveFields());
    }
    const imgInput = $('osintImageUrl');
    if (imgInput) {
      imgInput.addEventListener('input', _debounce(() => _updateAdaptiveFields(), 300));
      imgInput.addEventListener('change', () => _updateAdaptiveFields());
    }
    const testEngineSel = $('osintTestEngineSelect');
    if (testEngineSel) {
      testEngineSel.addEventListener('change', () => onTestEngineChange());
    }
    const testTargetInput = $('osintTestTargetInput');
    if (testTargetInput) {
      testTargetInput.addEventListener('input', _debounce(() => _updateSingleTestCliPreview(), 120));
    }
    const subjectSearch = $('osintSubjectSearch');
    if (subjectSearch) {
      subjectSearch.addEventListener('input', _debounce(() => _runSubjectLookup(subjectSearch.value), 250));
      subjectSearch.addEventListener('focus', () => {
        if ((subjectSearch.value || '').trim().length >= 2 && _lookupResults.length) {
          const dd = $('osintSubjectSearchResults');
          if (dd) dd.hidden = false;
        }
      });
    }
    document.addEventListener('click', (e) => {
      const box = document.querySelector('.osint-quickload-box');
      const dd = $('osintSubjectSearchResults');
      if (dd && box && !box.contains(e.target)) {
        dd.hidden = true;
      }
    });
    document.addEventListener('click', (e) => {
      const btn = e.target.closest && e.target.closest('[data-osint-act]');
      if (!btn) return;
      const act = btn.getAttribute('data-osint-act');
      const val = btn.getAttribute('data-osint-value') || '';
      const extra = btn.getAttribute('data-osint-extra') || '';
      if (act === 'pivot') {
        pivotToScan(btn.getAttribute('data-osint-kind') || 'username', val);
      } else if (act === 'open-url') {
        if (/^https?:\/\//i.test(val)) window.open(val, '_blank', 'noopener');
      } else if (act === 'copy') {
        navigator.clipboard.writeText(val).then(() => toast('Copied', 'success')).catch(() => {});
      } else if (act === 'trape-phone') {
        sendPhoneToTrape(val, extra);
        const kind = btn.getAttribute('data-osint-kind');
        if ($('trapeSubjectType') && (kind === 'indemnitor' || kind === 'defendant')) {
          $('trapeSubjectType').value = kind;
        }
      } else if (act === 'open-scan') {
        switchSubtab('scan');
        openScan(val);
      } else if (act === 'trape-imessage') {
        sendTrapeViaIMessage(val, extra, btn.getAttribute('data-osint-lure') || '');
      } else if (act === 'export-sweep') {
        exportSweepCsv();
      }
    });
    _bindImageDropzone({
      inputId: 'osintTestImageFile',
      dropzoneId: 'osintTestDropzone',
      onFile: (file) => _setTestImageFile(file),
    });
    _bindImageDropzone({
      inputId: 'osintExifImageFile',
      dropzoneId: 'osintExifDropzone',
      onFile: (file) => _setExifImageFile(file),
    });
    _bindImageDropzone({
      inputId: 'osintScanImageFile',
      dropzoneId: null,
      onFile: (file) => _setScanImageFile(file),
    });
    ['osintSightSource', 'osintSightFrom', 'osintSightTo', 'osintSightArea'].forEach(id => {
      const el = $(id);
      if (el) el.addEventListener('change', () => applySightingsFilter());
    });
    const batchFileInput = $('osintPhoneBatchFile');
    if (batchFileInput) {
      batchFileInput.addEventListener('change', () => {
        const f = batchFileInput.files && batchFileInput.files[0];
        if (!f) return;
        const reader = new FileReader();
        reader.onload = () => {
          const text = String(reader.result || '').trim();
          if ($('osintPhoneBatchInput') && text) {
            $('osintPhoneBatchInput').value = text;
            toast(`Loaded phone list from ${f.name}`, 'success');
          }
        };
        reader.readAsText(f);
        batchFileInput.value = '';
      });
    }
    document.addEventListener('paste', (e) => {
      const tab = $('tabOSINT');
      if (!tab || tab.offsetParent === null) return;
      const items = e.clipboardData?.items || [];
      let pastedFile = null;
      for (const item of items) {
        if (item.kind === 'file') {
          pastedFile = item.getAsFile();
          if (pastedFile) break;
        }
      }
      if (!pastedFile) return;
      if (_activeSubtab === 'engines' && ($('osintTestEngineSelect')?.value === 'exiftool')) {
        e.preventDefault();
        _setTestImageFile(pastedFile);
        toast(`Pasted ${pastedFile.name || 'image'} for ExifTool`, 'success');
      } else if (_activeSubtab === 'geo') {
        e.preventDefault();
        _setExifImageFile(pastedFile);
        toast(`Pasted ${pastedFile.name || 'image'} for ExifTool`, 'success');
      } else if (_activeSubtab === 'scan' && _selectedEngines.has('exiftool')) {
        e.preventDefault();
        _setScanImageFile(pastedFile);
        toast(`Pasted ${pastedFile.name || 'image'} for ExifTool`, 'success');
      }
    });
    onTestEngineChange();
    _syncCliFlagButtons();
    _updateLaunchCta();
    ['osintFullName', 'osintTopSites', 'osintDeepScan', 'osintSecondOpinion', 'osintDeriveUsernames'].forEach(id => {
      const el = $(id);
      if (el) {
        el.addEventListener('input', _debounce(() => { _syncCliFlagButtons(); _updateCliPreview(); }, 150));
        el.addEventListener('change', () => { _syncCliFlagButtons(); _updateCliPreview(); });
      }
    });
    _updateCliPreview();
  }

  async function refreshHealth() {
    toast('Refreshing OSINT worker engine status…', 'info');
    await _checkToolStatus();
    toast('Worker status updated', 'success');
  }

  // ── Quick-Load Skip / Active Bond Search ───────────────────────────
  async function _runSubjectLookup(rawQuery) {
    const q = (rawQuery || '').trim();
    const dd = $('osintSubjectSearchResults');
    if (!dd) return;
    if (q.length < 2) {
      _lookupResults = [];
      dd.hidden = true;
      dd.innerHTML = '';
      return;
    }
    dd.hidden = false;
    dd.innerHTML = `<div style="padding:10px;font-size:0.74rem;color:var(--osint-muted);display:flex;align-items:center;gap:8px"><span class="osint-spinner" aria-hidden="true"></span> Searching active bonds &amp; subjects…</div>`;
    try {
      const r = await fetch(`${API}/api/osint/subject-lookup?q=${encodeURIComponent(q)}&limit=8`, {
        headers: headers(),
        credentials: 'same-origin',
      });
      if (!r.ok) {
        dd.innerHTML = `<div style="padding:10px;font-size:0.72rem;color:var(--osint-danger)">Lookup unavailable (HTTP ${r.status})</div>`;
        return;
      }
      const data = await r.json();
      _lookupResults = data.results || [];
      if (!_lookupResults.length) {
        dd.innerHTML = `<div style="padding:10px;font-size:0.72rem;color:var(--osint-muted)">No matching skips, bonds, or indemnitors found for "${_esc(q)}".</div>`;
        return;
      }
      dd.innerHTML = _lookupResults.map((item, idx) => {
        const st = String(item.status || item.source || '').toLowerCase();
        const clues = [];
        if (item.phone) clues.push('📞 Phone');
        if (item.email) clues.push('✉️ Email');
        if (item.usernames?.length) clues.push(`👤 ${item.usernames.length} Handle`);
        if (item.license_plate) clues.push('🚗 Plate');
        return `<button type="button" class="osint-ql-item" onclick="SLOSINT.loadSubjectFromLookup(${idx})">
          <div class="osint-ql-item-top">
            <span class="osint-ql-name">${_esc(item.full_name)}</span>
            <span class="osint-ql-status ${_esc(st)}">${_esc(item.status || item.source)}</span>
          </div>
          <div class="osint-ql-meta">
            ${item.county ? `<span>📍 ${_esc(item.county)}</span>` : ''}
            ${item.case_number ? `<span>#${_esc(item.case_number)}</span>` : ''}
            ${clues.length ? `<span>${clues.join(' · ')}</span>` : '<span>Name-only lookup</span>'}
          </div>
        </button>`;
      }).join('');
    } catch (e) {
      dd.innerHTML = `<div style="padding:10px;font-size:0.72rem;color:var(--osint-danger)">Search error: ${_esc(e.message)}</div>`;
    }
  }

  function loadSubjectFromLookup(idx) {
    const item = _lookupResults[idx];
    if (!item) return;
    _loadedSubject = item;
    if ($('osintSubjectType')) $('osintSubjectType').value = item.subject_type || 'defendant';
    if ($('osintSubjectId')) $('osintSubjectId').value = item.subject_id || '';
    if ($('osintFullName')) $('osintFullName').value = item.full_name || '';
    if ($('osintPhone')) $('osintPhone').value = item.phone || '';
    if ($('osintEmail')) $('osintEmail').value = item.email || '';
    if ($('osintUsernames')) $('osintUsernames').value = (item.usernames || []).join(', ');
    if ($('osintPlate')) $('osintPlate').value = item.license_plate || '';

    // Pre-fill Trape Lure & Phone Intel Suite too for instant skip-trace handoff
    if ($('trapeSubjectId')) $('trapeSubjectId').value = item.full_name || item.subject_id || '';
    if ($('trapeSubjectType')) $('trapeSubjectType').value = item.subject_type || 'defendant';
    if ($('trapeSubjectPhone') && item.phone) $('trapeSubjectPhone').value = item.phone;
    if ($('osintPhoneSingleInput') && item.phone) $('osintPhoneSingleInput').value = item.phone;
    if ($('osintPhoneSingleLabel')) $('osintPhoneSingleLabel').value = item.full_name || '';

    const dd = $('osintSubjectSearchResults');
    if (dd) dd.hidden = true;
    const inp = $('osintSubjectSearch');
    if (inp) inp.value = '';

    const badge = $('osintLoadedSubjectBadge');
    if (badge) {
      badge.hidden = false;
      badge.innerHTML = `<span>🎯 Loaded: <strong>${_esc(item.full_name)}</strong>${item.county ? ' · ' + _esc(item.county) : ''}</span>
        <button type="button" aria-label="Clear loaded subject" onclick="SLOSINT.clearLoadedSubject()">✕</button>`;
    }

    autoSelectMatchingEngines();
    onTestEngineChange();
    toast(`Loaded ${item.full_name} into Skip-Trace Studio & Trape Lure`, 'success');
  }

  function clearLoadedSubject() {
    _loadedSubject = null;
    const badge = $('osintLoadedSubjectBadge');
    if (badge) { badge.hidden = true; badge.innerHTML = ''; }
  }

  function clearScanForm() {
    clearLoadedSubject();
    ['osintSubjectId', 'osintFullName', 'osintUsernames', 'osintEmail', 'osintPhone', 'osintPlate', 'osintImageUrl', 'osintNotes'].forEach(id => {
      const el = $(id);
      if (el) el.value = '';
    });
    clearScanImage();
    _selectedEngines = new Set(['maigret']);
    _updateEngineChips();
    _updateCliPreview();
    document.querySelectorAll('.osint-mission-card').forEach(b => b.classList.remove('active'));
    toast('Cleared scan inputs', 'info');
  }

  function _debounce(fn, ms) {
    let t;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  }

  // ── Tool Status ────────────────────────────────────────────────────
  async function _checkToolStatus() {
    try {
      const r = await fetch(`${API}/api/osint/status`, { headers: headers(), credentials: 'same-origin' });
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        _toolStatus = {
          worker_reachable: false,
          worker_auth_ok: false,
          ready_for_scans: false,
          error: err.detail || `status HTTP ${r.status}`,
        };
        _renderToolStatus();
        return;
      }
      _toolStatus = await r.json();
      _renderToolStatus();
    } catch (e) {
      console.warn('OSINT status check failed:', e);
      _toolStatus = {
        worker_reachable: false,
        worker_auth_ok: false,
        ready_for_scans: false,
        error: e.message || 'network error',
      };
      _renderToolStatus();
    }
  }

  function _engineAvailable(info) {
    return !!(info && (info.available === true || info.available === 'true'));
  }

  function _renderConnectionBanner() {
    const banner = $('osintConnectionBanner');
    if (!banner || !_toolStatus) return;

    const reachable = _toolStatus.worker_reachable === true;
    const authOk = _toolStatus.worker_auth_ok === true;
    const ready = _toolStatus.ready_for_scans === true;
    const trape = _toolStatus.trape || {};
    const engines = ['maigret', 'whatsmyname', 'tookie', 'sherlock', 'blackbird', 'spiderfoot', 'ignorant', 'phone_intel', 'holehe', 'hibf', 'toutatis', 'instaloader', 'exiftool', 'ghunt', 'h8mail'];
    const live = engines.filter(id => _engineAvailable(_toolStatus[id]));
    const pending = [];
    if ((_toolStatus.toutatis || {}).package_installed && !_engineAvailable(_toolStatus.toutatis)) {
      pending.push('Toutatis needs INSTAGRAM_SESSION_ID');
    }
    if ((_toolStatus.ghunt || {}).package_installed && !_engineAvailable(_toolStatus.ghunt)) {
      pending.push('GHunt needs worker login (ghunt login)');
    }
    if ((_toolStatus.holehe || {}).error && !_engineAvailable(_toolStatus.holehe)) {
      pending.push('Holehe not installed');
    }

    let cls = 'ok';
    let text = `Worker connected · ${live.length} engines live`;
    if (trape.available) text += ' · Trape lure on dashboard /track';
    if (!reachable) {
      cls = 'down';
      text = `OSINT worker unreachable${_toolStatus.error ? ' — ' + _esc(_toolStatus.error) : ''}`;
    } else if (!authOk) {
      cls = 'auth';
      text = `Worker is up but not authenticated (${_esc(_toolStatus.error || 'OSINT_WORKER_KEY missing or mismatch')})`;
    } else if (!ready) {
      cls = 'warn';
      text = `Worker authenticated but no scan engines reported available`;
    }
    if (pending.length && cls === 'ok') {
      text += ` · ${pending.join(' · ')}`;
    }

    banner.hidden = false;
    banner.className = `osint-connection-banner ${cls}`;
    banner.textContent = text;

    const scanBtn = $('osintScanBtn');
    if (scanBtn) {
      const blocked = !ready;
      scanBtn.disabled = blocked;
      scanBtn.title = blocked ? text : 'Run OSINT Scan';
    }
  }

  function _renderToolStatus() {
    _renderConnectionBanner();

    const container = $('osintEnginePills');
    if (!container || !_toolStatus) return;

    const engines = ['maigret', 'whatsmyname', 'tookie', 'sherlock', 'blackbird', 'spiderfoot', 'ignorant', 'phone_intel', 'holehe', 'hibf', 'toutatis', 'instaloader', 'exiftool', 'ghunt', 'h8mail'];
    container.innerHTML = engines.map(eng => {
      const info = _toolStatus[eng] || {};
      const available = _engineAvailable(info);
      const needsSession = (eng === 'toutatis' && info.session_configured === false)
        || (eng === 'ghunt' && info.creds_configured === false);
      const cls = available ? 'available' : (needsSession ? 'needs-config' : 'unavailable');
      const version = info.version ? ` v${info.version}` : '';
      const note = info.note ? ` — ${info.note}` : '';
      const sess = needsSession ? (eng === 'ghunt' ? ' — needs ghunt login' : ' — needs INSTAGRAM_SESSION_ID') : '';
      const label = eng === 'tookie'
        ? '🚀 Tookie-OSINT'
        : (eng === 'phone_intel' ? '📞 Phone Intel' : eng.charAt(0).toUpperCase() + eng.slice(1));
      return `<span class="osint-engine-pill ${cls}" title="${eng}${version}${info.error ? ' — ' + info.error : ''}${note}${sess}">
        <span class="dot"></span>${label}${version}
      </span>`;
    }).join('');

    // Queue info
    const queueEl = $('osintQueueInfo');
    if (queueEl && _toolStatus.queue) {
      const q = _toolStatus.queue;
      queueEl.textContent = `${q.running || 0} running · ${q.total_scans || 0} scans`;
    }

    const badgeEl = $('osintEngineCountBadge');
    if (badgeEl) {
      const liveCnt = engines.filter(id => _engineAvailable(_toolStatus[id])).length;
      badgeEl.textContent = `${liveCnt}/${engines.length}`;
    }

    _renderEngineMatrix();
  }

  function setPackageFilter(cat) {
    _pkgFilter = cat || 'all';
    document.querySelectorAll('.osint-pkg-filter-btn').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.cat === _pkgFilter);
    });
    _renderEngineMatrix();
  }

  function _renderEngineMatrix() {
    const matrixEl = $('osintEngineMatrix');
    if (!matrixEl || !_toolStatus) return;

    const engineMeta = [
      { id: 'tookie', cat: 'username', needs: 'Username / Handle', name: '🚀 Tookie-OSINT V4', rank: '#1 Top Rank', desc: 'High-speed username discovery across 300+ platforms with optional -W deep web scrape.' },
      { id: 'sherlock', cat: 'username', needs: 'Username / Handle', name: '🔎 Sherlock', rank: '#2 Rank', desc: 'Cross-checks username registrations across 400+ major social & forum networks.' },
      { id: 'maigret', cat: 'username', needs: 'Username / Handle', name: '🕵️ Maigret', rank: 'Core Engine', desc: 'Deep profile search across up to 1,500+ sites with bio parsing & linked ID extraction.' },
      { id: 'whatsmyname', cat: 'username', needs: 'Username / Handle', name: '🪪 WhatsMyName', rank: 'Dataset', desc: 'Checks the pinned WhatsMyName dataset. Hits are scored with Maigret and flagged when sources disagree.' },
      { id: 'blackbird', cat: 'username', needs: 'Username or Email', name: '🐦 Blackbird', rank: 'Email/User', desc: 'WhatsMyName rapid username & email footprinting with zero-noise filtering.' },
      { id: 'spiderfoot', cat: 'phone', needs: 'Email / Phone / Name', name: '🕷️ SpiderFoot', rank: 'OSINT Suite', desc: 'Multi-source entity graph linking emails, phones, names, domains, and profiles.' },
      { id: 'ignorant', cat: 'phone', needs: 'Phone Number', name: '📱 Ignorant', rank: 'Phone Check', desc: 'Silent phone check on Instagram, Snapchat & Amazon (never texts the subject).' },
      { id: 'phone_intel', cat: 'phone', needs: 'Phone Number', name: '📞 Phone Intel Suite', rank: 'All-in-One', desc: 'Unified PhoneInfoga + PhoneIntel + SearchPhone + phonsint: carrier, VoIP/burner risk, 5-category dorks, Reddit/GitHub/HudsonRock/Tellows & OSM region map.' },
      { id: 'holehe', cat: 'email', needs: 'Email Address', name: '✉️ Holehe', rank: 'Email Check', desc: 'Silent email registration check across 120+ websites & apps (never emails the subject).' },
      { id: 'ghunt', cat: 'email', needs: 'Gmail / Google Email', name: '🔎 GHunt', rank: 'Google Account', desc: 'Gmail → Google Maps reviews, GAIA ID, photos & linked Google services.' },
      { id: 'h8mail', cat: 'email', needs: 'Email Address', name: '🕳️ h8mail', rank: 'Breach Hunt', desc: 'Checks email against breach/dump sources & Hunter.io (passwords never logged).' },
      { id: 'hibf', cat: 'plate', needs: 'License Plate', name: '🚘 HIBF', rank: 'Plate Audit', desc: 'Queries public Flock law-enforcement search audit logs (Have I Been Flocked).' },
      { id: 'toutatis', cat: 'username', needs: 'Instagram Handle', name: '📸 Toutatis', rank: 'IG Enrichment', desc: 'Extracts public & obfuscated email, phone number & WhatsApp links from Instagram.' },
      { id: 'instaloader', cat: 'username', needs: 'Instagram Handle', name: '🖼️ Instaloader', rank: 'IG Media', desc: 'Pulls Instagram bio text, HD profile avatar, external links & follower metrics.' },
      { id: 'exiftool', cat: 'media', needs: 'Photo Upload or URL', name: '🔍 ExifTool', rank: 'EXIF / GPS', desc: 'Extracts GPS coordinates, street address, camera model & timestamps from photos.' },
      { id: 'trape', cat: 'media', needs: 'Phone or Link', name: '📍 Trape Lure', rank: 'Skip-Trace', desc: 'Generates tracked court/portal redirect links to capture IP, device & location.' },
    ];

    const filtered = _pkgFilter === 'all'
      ? engineMeta
      : engineMeta.filter(m => m.cat === _pkgFilter || (m.id === 'blackbird' && _pkgFilter === 'email'));

    matrixEl.innerHTML = filtered.map(item => {
      const info = _toolStatus[item.id] || {};
      const avail = _engineAvailable(info);
      const needsCfg = (item.id === 'toutatis' && info.session_configured === false && info.package_installed)
        || (item.id === 'ghunt' && info.creds_configured === false && info.package_installed);
      const isTop = item.id === 'tookie';
      const badgeCls = isTop && avail ? 'top-rank' : (avail ? 'ready' : (needsCfg ? 'needs-config' : 'offline'));
      const badgeText = isTop && avail ? '🚀 Top Pick' : (avail ? 'READY' : (needsCfg ? (item.id === 'ghunt' ? 'NEEDS LOGIN' : 'NEEDS COOKIE') : (_toolStatus.worker_auth_ok === false ? 'NO AUTH' : 'OFFLINE')));
      const pathText = item.id === 'trape'
        ? (info.server_url || 'https://leads.shamrockbailbonds.biz') + '/track/{session}'
        : (info.path || (needsCfg ? (item.id === 'ghunt' ? 'Installed — run ghunt login on worker' : 'Installed — set INSTAGRAM_SESSION_ID') : (_toolStatus.worker_auth_ok === false ? 'Worker not authenticated' : 'Not installed')));

      const ghuntLogin = (item.id === 'ghunt' && needsCfg) ? `
        <div class="ghunt-login" style="margin-top:8px;padding:10px;border:1px dashed rgba(245,158,11,0.45);border-radius:8px;background:rgba(245,158,11,0.06)">
          <div style="font-size:12px;font-weight:700;color:#fcd34d;margin-bottom:6px">GHunt worker login (one-time)</div>
          <ol style="margin:0 0 8px 18px;padding:0;font-size:11px;color:var(--muted,#94a3b8);line-height:1.5">
            <li>Chrome → <code>chrome://extensions</code> → Developer mode → <strong>Load unpacked</strong> → folder <code>tools/ghunt-companion</code> in this repo (Chrome Web Store listing is gone).</li>
            <li>Sign into a <strong>dedicated research Google account</strong> in that Chrome profile.</li>
            <li>Click the Companion icon → <strong>Synchronize to GHunt</strong> → finish Google sign-in → <strong>Copy blob</strong> (Method 2).</li>
            <li>Paste the blob below and save. Do not paste it into Slack.</li>
          </ol>
          <textarea id="ghuntCompanionBlob" rows="3" placeholder="Paste Companion Method 2 blob here…" style="width:100%;box-sizing:border-box;font-family:monospace;font-size:11px;padding:8px;border-radius:6px;border:1px solid var(--border,#334155);background:var(--panel,#0f172a);color:var(--text,#e2e8f0)"></textarea>
          <button type="button" class="osint-btn matrix-run-btn" style="margin-top:8px" onclick="SLOSINT.saveGhuntLogin()">Save GHunt session</button>
          <div id="ghuntLoginStatus" style="font-size:11px;margin-top:6px;color:var(--muted)"></div>
        </div>` : '';

      const actionBtn = item.id === 'trape'
        ? `<button type="button" class="matrix-run-btn" onclick="SLOSINT.switchSubtab('trape')">📍 Open Lure Studio</button>`
        : (item.id === 'phone_intel'
          ? `<button type="button" class="matrix-run-btn" onclick="SLOSINT.switchSubtab('phone')">📞 Open Phone Suite</button>`
          : `<button type="button" class="matrix-run-btn" ${avail ? '' : 'disabled'} onclick="SLOSINT.testEngineFromMatrix('${item.id}')">▶ Run Tool</button>`);

      return `<div class="osint-matrix-card ${isTop ? 'ranked-top' : ''}">
        <div class="matrix-header">
          <div class="matrix-title">${item.name}</div>
          <span class="matrix-badge ${badgeCls}">${badgeText}</span>
        </div>
        <div class="matrix-needs-row">
          <span class="matrix-needs-pill">Needs: ${_esc(item.needs)}</span>
        </div>
        <div class="matrix-desc">${item.desc}</div>
        ${ghuntLogin}
        <div class="matrix-card-footer">
          <span class="matrix-path" title="${_esc(pathText)}" style="max-width:58%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${_esc(info.version || (avail ? 'online' : 'offline'))}</span>
          ${actionBtn}
        </div>
      </div>`;
    }).join('');
  }

  // ── Engine Toggle ──────────────────────────────────────────────────
  async function saveGhuntLogin() {
    const box = $('ghuntCompanionBlob');
    const status = $('ghuntLoginStatus');
    const blob = (box && box.value || '').trim();
    if (!blob) {
      if (status) status.textContent = 'Paste the Companion Method 2 blob first.';
      return;
    }
    if (status) status.textContent = 'Saving GHunt session to the worker…';
    try {
      const r = await fetch(`${API}/api/osint/ghunt/login`, {
        method: 'POST',
        headers: headers(),
        credentials: 'same-origin',
        body: JSON.stringify({ companion_b64: blob }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || d.success === false) {
        const err = d.detail || d.error || r.statusText;
        if (status) status.textContent = 'Login failed: ' + err;
        return;
      }
      if (box) box.value = '';
      const who = d.account_email ? (' as ' + d.account_email) : '';
      if (status) status.textContent = 'GHunt session saved' + who + '. Refreshing engines…';
      await _checkToolStatus();
      await load();
    } catch (e) {
      if (status) status.textContent = 'Network error saving GHunt session.';
    }
  }

  function toggleEngine(engine) {
    if (_selectedEngines.has(engine)) {
      if (_selectedEngines.size > 1) _selectedEngines.delete(engine);
    } else {
      _selectedEngines.add(engine);
    }
    _updateEngineChips();
    _updateAdaptiveFields();
    _updateCliPreview();
  }

  function _spotlightFields(fieldIds) {
    document.querySelectorAll('.osint-field.field-spotlight').forEach(el => el.classList.remove('field-spotlight'));
    (fieldIds || []).forEach(id => {
      const el = $(id);
      if (el) el.classList.add('field-spotlight');
    });
    setTimeout(() => {
      document.querySelectorAll('.osint-field.field-spotlight').forEach(el => el.classList.remove('field-spotlight'));
    }, 3500);
  }

  function applyPlaybook(mode) {
    const phone = ($('osintPhone')?.value || '').trim();
    const email = ($('osintEmail')?.value || '').trim();
    const plate = ($('osintPlate')?.value || '').trim();
    const img = ($('osintImageUrl')?.value || '').trim();
    const users = ($('osintUsernames')?.value || '').trim();
    const name = ($('osintFullName')?.value || '').trim();

    document.querySelectorAll('.osint-mission-card').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.mission === mode);
    });

    if (mode === 'full') {
      _selectedEngines.clear();
      if (users || name) ['maigret', 'whatsmyname', 'tookie', 'sherlock', 'blackbird'].forEach(e => _selectedEngines.add(e));
      if (email && email.includes('@')) {
        ['holehe', 'h8mail', 'blackbird'].forEach(e => _selectedEngines.add(e));
        if (_engineAvailable(_toolStatus?.ghunt)) _selectedEngines.add('ghunt');
      }
      if (phone && phone.replace(/\D/g, '').length >= 10) ['ignorant', 'phone_intel', 'spiderfoot'].forEach(e => _selectedEngines.add(e));
      if (plate) _selectedEngines.add('hibf');
      if (img || _scanImageFile) _selectedEngines.add('exiftool');
      if (!_selectedEngines.size) _selectedEngines.add('maigret');
      toast('Armed Full Skip-Trace packages for your entered clues', 'success');
    } else if (mode === 'alias') {
      _selectedEngines = new Set(['maigret', 'whatsmyname', 'tookie', 'sherlock', 'blackbird', 'instaloader']);
      if (_engineAvailable(_toolStatus?.toutatis)) _selectedEngines.add('toutatis');
      _spotlightFields(['osintUsernamesField']);
      $('osintUsernames')?.focus();
      toast('Armed Social & Alias Hunt (300+ sites + IG)', 'success');
    } else if (mode === 'email') {
      _selectedEngines = new Set(['holehe', 'h8mail', 'blackbird']);
      if (_engineAvailable(_toolStatus?.ghunt)) _selectedEngines.add('ghunt');
      _spotlightFields(['osintEmailField']);
      $('osintEmail')?.focus();
      toast('Armed Email → Maps, Logins & Breaches', 'success');
    } else if (mode === 'phone') {
      _selectedEngines = new Set(['ignorant', 'phone_intel', 'spiderfoot']);
      _spotlightFields(['osintPhoneField']);
      $('osintPhone')?.focus();
      toast('Armed Silent Phone Pivot (Phone Intel + Ignorant + SpiderFoot)', 'success');
    } else if (mode === 'plate') {
      _selectedEngines = new Set(['hibf']);
      _spotlightFields(['osintPlateField']);
      $('osintPlate')?.focus();
      toast('Armed HIBF Flock Plate Audit', 'success');
    } else if (mode === 'photo') {
      _selectedEngines = new Set(['exiftool']);
      _spotlightFields(['osintImageUrlField']);
      toast('Armed Photo EXIF & GPS Extractor — upload a photo or paste URL', 'success');
      $('osintImageUrlField')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    _updateEngineChips();
    _updateCliPreview();
  }

  function autoSelectMatchingEngines() {
    applyPlaybook('full');
  }

  function selectAllReadyEngines() {
    const engines = ['maigret', 'whatsmyname', 'tookie', 'sherlock', 'blackbird', 'spiderfoot', 'ignorant', 'phone_intel', 'holehe', 'hibf', 'toutatis', 'instaloader', 'exiftool', 'ghunt', 'h8mail'];
    const ready = engines.filter(e => !_toolStatus || _engineAvailable(_toolStatus[e]));
    _selectedEngines = new Set(ready.length ? ready : ['maigret']);
    _updateEngineChips();
    _updateCliPreview();
    toast(`Selected ${ _selectedEngines.size } ready packages`, 'success');
  }

  function setScanPreset(preset) {
    document.querySelectorAll('.osint-depth-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.preset === preset);
    });
    const deepEl = $('osintDeepScan');
    const secEl = $('osintSecondOpinion');
    const topEl = $('osintTopSites');

    if (preset === 'fast') {
      if (deepEl) deepEl.checked = false;
      if (secEl) secEl.checked = false;
      if (topEl) topEl.value = '80';
      _cliOptions.maigret_all_sites = false;
      _cliOptions.maigret_site_timeout = 12;
      _cliOptions.tookie_webscrape = false;
      _cliOptions.tookie_threads = 10;
      _cliOptions.sherlock_timeout = 10;
      _cliOptions.holehe_all_modules = false;
      _cliOptions.spiderfoot_profile = 'passive';
    } else if (preset === 'standard') {
      if (deepEl) deepEl.checked = false;
      if (secEl) secEl.checked = false;
      if (topEl) topEl.value = '250';
      _cliOptions.maigret_all_sites = false;
      _cliOptions.maigret_site_timeout = 12;
      _cliOptions.tookie_webscrape = false;
      _cliOptions.tookie_threads = 15;
      _cliOptions.sherlock_timeout = 15;
      _cliOptions.holehe_all_modules = false;
      _cliOptions.spiderfoot_profile = 'passive';
    } else if (preset === 'deep') {
      if (deepEl) deepEl.checked = true;
      if (secEl) secEl.checked = true;
      if (topEl) topEl.value = '800';
      _cliOptions.maigret_all_sites = false;
      _cliOptions.maigret_site_timeout = 20;
      _cliOptions.tookie_webscrape = true;
      _cliOptions.tookie_threads = 15;
      _cliOptions.sherlock_timeout = 15;
      _cliOptions.holehe_all_modules = true;
      _cliOptions.spiderfoot_profile = 'deep';
    }
    _syncCliFlagButtons();
    _updateCliPreview();
    _renderSingleTestCliOptions();
    _updateSingleTestCliPreview();
  }

  function setTopSites(val) {
    const topEl = $('osintTopSites');
    if (val === 'all') {
      _cliOptions.maigret_all_sites = true;
      if (topEl) topEl.value = '';
    } else {
      _cliOptions.maigret_all_sites = false;
      if (topEl) topEl.value = String(val || '');
    }
    _syncCliFlagButtons();
    _updateCliPreview();
    _renderSingleTestCliOptions();
    _updateSingleTestCliPreview();
  }

  function setCliOption(key, val) {
    _cliOptions[key] = val;
    _syncCliFlagButtons();
    _updateCliPreview();
    _renderSingleTestCliOptions();
    _updateSingleTestCliPreview();
  }

  function toggleCliOption(key) {
    _cliOptions[key] = !_cliOptions[key];
    _syncCliFlagButtons();
    _updateCliPreview();
    _renderSingleTestCliOptions();
    _updateSingleTestCliPreview();
  }

  function toggleSpiderfootProfile() {
    _cliOptions.spiderfoot_profile = _cliOptions.spiderfoot_profile === 'deep' ? 'passive' : 'deep';
    _syncCliFlagButtons();
    _updateCliPreview();
    _renderSingleTestCliOptions();
    _updateSingleTestCliPreview();
  }

  function _syncCliFlagButtons() {
    const topVal = _cliOptions.maigret_all_sites ? 'all' : ($('osintTopSites')?.value || '');
    document.querySelectorAll('[data-cli-group="top_sites"] .osint-flag-pill').forEach(b => {
      b.classList.toggle('active', b.dataset.val === topVal);
    });
    document.querySelectorAll('[data-cli-group="maigret_site_timeout"] .osint-flag-pill').forEach(b => {
      b.classList.toggle('active', Number(b.dataset.val) === Number(_cliOptions.maigret_site_timeout));
    });
    document.querySelectorAll('[data-cli-group="tookie_threads"] .osint-flag-pill[data-val]').forEach(b => {
      b.classList.toggle('active', Number(b.dataset.val) === Number(_cliOptions.tookie_threads));
    });
    document.querySelectorAll('[data-cli-group="sherlock_timeout"] .osint-flag-pill[data-val]').forEach(b => {
      b.classList.toggle('active', Number(b.dataset.val) === Number(_cliOptions.sherlock_timeout));
    });
    $('osintFlagTookieW')?.classList.toggle('active', !!_cliOptions.tookie_webscrape);
    $('osintFlagSherlockNsfw')?.classList.toggle('active', !!_cliOptions.sherlock_nsfw);
    $('osintFlagBlackbirdNsfw')?.classList.toggle('active', !!_cliOptions.blackbird_nsfw);
    $('osintFlagHoleheAll')?.classList.toggle('active', !!_cliOptions.holehe_all_modules);
    $('osintFlagSfDeep')?.classList.toggle('active', _cliOptions.spiderfoot_profile === 'deep');
  }

  function _buildCliOptionsPayload() {
    return {
      maigret_site_timeout: _cliOptions.maigret_site_timeout,
      maigret_all_sites: !!_cliOptions.maigret_all_sites,
      tookie_webscrape: !!_cliOptions.tookie_webscrape,
      tookie_threads: _cliOptions.tookie_threads,
      sherlock_timeout: _cliOptions.sherlock_timeout,
      sherlock_nsfw: !!_cliOptions.sherlock_nsfw,
      blackbird_nsfw: !!_cliOptions.blackbird_nsfw,
      holehe_all_modules: !!_cliOptions.holehe_all_modules,
      spiderfoot_profile: _cliOptions.spiderfoot_profile || 'passive',
      ignorant_platforms: Array.from(_ignorantPlatforms),
    };
  }

  function copyCliCommand(elId) {
    const text = ($(elId)?.textContent || '').trim();
    if (!text) return;
    navigator.clipboard?.writeText(text).then(
      () => toast('Copied terminal command to clipboard', 'success'),
      () => toast('Could not access clipboard', 'error')
    );
  }

  function _updateLaunchCta() {
    const btn = $('osintScanBtn');
    if (!btn || btn.classList.contains('running')) return;
    const n = _selectedEngines.size || 1;
    btn.textContent = `🔍 Launch Skip-Trace · ${n} ${n === 1 ? 'Package' : 'Packages'}`;
  }

  function pivotToScan(kind, value) {
    const val = String(value || '').trim();
    if (!val) return;
    switchSubtab('scan');
    if (kind === 'email' && $('osintEmail')) {
      $('osintEmail').value = val;
      ['holehe', 'h8mail', 'blackbird'].forEach(e => _selectedEngines.add(e));
      if (_engineAvailable(_toolStatus?.ghunt)) _selectedEngines.add('ghunt');
    } else if (kind === 'phone' && $('osintPhone')) {
      $('osintPhone').value = val;
      _selectedEngines.add('ignorant');
      _selectedEngines.add('spiderfoot');
    } else if (kind === 'plate' && $('osintPlate')) {
      $('osintPlate').value = val;
      _selectedEngines.add('hibf');
    } else if (kind === 'username' && $('osintUsernames')) {
      const existing = ($('osintUsernames').value || '').split(',').map(s => s.trim()).filter(Boolean);
      if (!existing.includes(val)) existing.push(val);
      $('osintUsernames').value = existing.join(', ');
      ['maigret', 'whatsmyname', 'tookie', 'instaloader'].forEach(e => _selectedEngines.add(e));
      if (_engineAvailable(_toolStatus?.toutatis)) _selectedEngines.add('toutatis');
    }
    _updateEngineChips();
    _updateCliPreview();
    toast(`Pivoted ${kind}: ${val} into scanner`, 'success');
    $('osintScanBtn')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  function testEngineFromMatrix(engine) {
    const sel = $('osintTestEngineSelect');
    if (sel) {
      sel.value = engine;
      onTestEngineChange();
      // Auto-prefill clue from Skip-Trace Studio if target box is empty
      const targetEl = $('osintTestTargetInput');
      if (targetEl && !targetEl.value.trim()) {
        const prefillMap = {
          ignorant: $('osintPhone')?.value,
          phone_intel: $('osintPhone')?.value,
          holehe: $('osintEmail')?.value,
          ghunt: $('osintEmail')?.value,
          h8mail: $('osintEmail')?.value,
          hibf: $('osintPlate')?.value,
          exiftool: $('osintImageUrl')?.value,
          spiderfoot: $('osintEmail')?.value || $('osintPhone')?.value || $('osintFullName')?.value,
        };
        const candidate = (prefillMap[engine] || ($('osintUsernames')?.value || '').split(',')[0] || '').trim();
        if (candidate) targetEl.value = candidate;
      }
      _updateSingleTestCliPreview();
      ($('osintQuickRunnerCard') || sel).scrollIntoView({ behavior: 'smooth', block: 'center' });
      if (engine === 'exiftool') {
        $('osintTestImageFile')?.focus();
      } else {
        $('osintTestTargetInput')?.focus();
      }
    }
  }

  function _bindImageDropzone({ inputId, dropzoneId, onFile }) {
    const input = $(inputId);
    if (input) {
      input.addEventListener('change', () => {
        const f = input.files && input.files[0];
        if (f) onFile(f);
        input.value = '';
      });
    }
    const dz = dropzoneId ? $(dropzoneId) : null;
    if (dz) {
      ['dragenter', 'dragover'].forEach(evt => {
        dz.addEventListener(evt, (e) => {
          e.preventDefault();
          e.stopPropagation();
          dz.classList.add('drag-over');
        });
      });
      ['dragleave', 'drop'].forEach(evt => {
        dz.addEventListener(evt, (e) => {
          e.preventDefault();
          e.stopPropagation();
          dz.classList.remove('drag-over');
        });
      });
      dz.addEventListener('drop', (e) => {
        const f = e.dataTransfer?.files?.[0];
        if (f) onFile(f);
      });
    }
  }

  function _validateSelectedImageFile(file) {
    if (!file) return false;
    const maxBytes = 20 * 1024 * 1024;
    if (file.size === 0) {
      toast('Selected file is empty', 'error');
      return false;
    }
    if (file.size > maxBytes) {
      toast('Image exceeds the 20 MB upload limit', 'error');
      return false;
    }
    if (file.type === 'image/svg+xml' || /\.svg$/i.test(file.name || '')) {
      toast('SVG files are not supported for EXIF analysis. Choose a photo (JPG, PNG, HEIC, WebP, TIFF, RAW) or PDF/MP4.', 'error');
      return false;
    }
    return true;
  }

  function _renderUploadPreview(previewId, file, thumbUrl, clearFnName) {
    const el = $(previewId);
    if (!el) return;
    if (!file) {
      el.hidden = true;
      el.innerHTML = '';
      return;
    }
    const thumbHtml = thumbUrl
      ? `<img src="${thumbUrl}" alt="Selected image preview" class="osint-upload-thumb" />`
      : `<div class="osint-upload-thumb" style="display:flex;align-items:center;justify-content:center;font-size:1.1rem">🖼️</div>`;
    el.hidden = false;
    el.innerHTML = `${thumbHtml}
      <div class="osint-upload-meta">
        <span class="osint-upload-name" title="${_esc(file.name)}">${_esc(file.name)}</span>
        <span class="osint-upload-size">${_formatBytes(file.size)}${file.type ? ' · ' + _esc(file.type) : ''}</span>
      </div>
      <button type="button" class="osint-upload-clear-btn" onclick="SLOSINT.${clearFnName}()">✕ Remove</button>`;
  }

  function _setTestImageFile(file) {
    if (!_validateSelectedImageFile(file)) return;
    if (_testImageThumbUrl) { URL.revokeObjectURL(_testImageThumbUrl); _testImageThumbUrl = null; }
    _testImageFile = file;
    if ((file.type || '').startsWith('image/')) {
      _testImageThumbUrl = URL.createObjectURL(file);
    }
    _renderUploadPreview('osintTestFilePreview', _testImageFile, _testImageThumbUrl, 'clearTestImage');
    _updateSingleTestCliPreview();
  }

  function clearTestImage() {
    _testImageFile = null;
    if (_testImageThumbUrl) { URL.revokeObjectURL(_testImageThumbUrl); _testImageThumbUrl = null; }
    const input = $('osintTestImageFile');
    if (input) input.value = '';
    _renderUploadPreview('osintTestFilePreview', null, null, 'clearTestImage');
    _updateSingleTestCliPreview();
  }

  function _setExifImageFile(file) {
    if (!_validateSelectedImageFile(file)) return;
    if (_exifImageThumbUrl) { URL.revokeObjectURL(_exifImageThumbUrl); _exifImageThumbUrl = null; }
    _exifImageFile = file;
    if ((file.type || '').startsWith('image/')) {
      _exifImageThumbUrl = URL.createObjectURL(file);
    }
    _renderUploadPreview('osintExifFilePreview', _exifImageFile, _exifImageThumbUrl, 'clearExifImage');
  }

  function clearExifImage() {
    _exifImageFile = null;
    if (_exifImageThumbUrl) { URL.revokeObjectURL(_exifImageThumbUrl); _exifImageThumbUrl = null; }
    const input = $('osintExifImageFile');
    if (input) input.value = '';
    _renderUploadPreview('osintExifFilePreview', null, null, 'clearExifImage');
  }

  function _setScanImageFile(file) {
    if (!_validateSelectedImageFile(file)) return;
    _scanImageFile = file;
    const chip = $('osintScanFilePreview');
    if (chip) {
      chip.hidden = false;
      chip.innerHTML = `<span title="${_esc(file.name)}">📎 ${_esc(file.name)} (${_formatBytes(file.size)})</span>
        <button type="button" aria-label="Remove uploaded photo" onclick="SLOSINT.clearScanImage()">✕</button>`;
    }
    if (!_selectedEngines.has('exiftool')) {
      _selectedEngines.add('exiftool');
      _updateEngineChips();
    }
    _updateCliPreview();
  }

  function clearScanImage() {
    _scanImageFile = null;
    const input = $('osintScanImageFile');
    if (input) input.value = '';
    const chip = $('osintScanFilePreview');
    if (chip) {
      chip.hidden = true;
      chip.innerHTML = '';
    }
    _updateCliPreview();
  }

  function onTestEngineChange() {
    const engine = $('osintTestEngineSelect')?.value || 'tookie';
    const label = $('osintTestTargetLabel');
    const input = $('osintTestTargetInput');
    const uploadWrap = $('osintTestImageUploadWrap');
    const helpEl = $('osintTestEngineHelp');
    const runBtn = $('osintTestRunBtn');
    const isExif = engine === 'exiftool';

    if (uploadWrap) uploadWrap.hidden = !isExif;

    const meta = {
      tookie: ['Username / Handle', 'e.g. jsmith239', '🚀 Tookie-OSINT V4 sweeps 300+ social sites for a username. Toggle -W below for deeper web scraping.'],
      sherlock: ['Username / Handle', 'e.g. jsmith239', '🔎 Sherlock cross-checks a username across 400+ platforms. Adjust timeout or include NSFW sites below.'],
      maigret: ['Username / Handle', 'e.g. jsmith239', '🕵️ Maigret runs deep profile searches & bio parsing across up to 1,500+ sites. Pick site coverage below.'],
      whatsmyname: ['Username / Handle', 'e.g. jsmith239', '🪪 WhatsMyName checks the pinned public dataset. Each site is marked found, absent, rate-limited, or uncertain. Unverified lead.'],
      blackbird: ['Username or Email', 'e.g. jsmith239 or subject@email.com', '🐦 Blackbird checks WhatsMyName sources using either a username or email address.'],
      spiderfoot: ['Email, Phone, Name, or Handle', 'e.g. subject@email.com or +12395550100', '🕷️ SpiderFoot builds a multi-source entity graph linking accounts, emails, phones & names.'],
      ignorant: ['Target Phone Number', 'e.g. +12395550100', '📱 Ignorant checks Instagram, Snapchat & Amazon phone registrations silently — never texts the subject.'],
      phone_intel: ['Target Phone Number', 'e.g. +12395550100', '📞 Unified Phone Intel Suite checks carrier, VoIP/burner risk, Reddit/GitHub/Hudson Rock/Tellows, area-code region & 5-category dorks.'],
      holehe: ['Target Email Address', 'e.g. subject@email.com', '✉️ Holehe runs as its own program. Quick mode skips password-recovery sites. Every answered site shows registered, absent, rate-limited, or error. It never emails the subject.'],
      ghunt: ['Target Google / Gmail Address', 'e.g. subject@gmail.com', '🔎 GHunt checks Google Maps reviews, GAIA ID & linked Google services for a Gmail address.'],
      h8mail: ['Target Email Address', 'e.g. subject@email.com', '🕳️ h8mail checks data breach & dump sources for an email address (passwords are never logged).'],
      hibf: ['Target License Plate', 'e.g. ABC1234', '🚘 HIBF queries Have I Been Flocked public law-enforcement search audit logs for a plate.'],
      toutatis: ['Instagram Username / Handle', 'e.g. jsmith239', '📸 Toutatis extracts public & obfuscated email, phone, and WhatsApp links from an Instagram handle.'],
      instaloader: ['Instagram Username / Handle', 'e.g. jsmith239', '🖼️ Instaloader pulls Instagram bio text, HD profile avatar, external links & follower counts.'],
      exiftool: ['Image URL (Optional if Image Uploaded Below)', 'https://.../photo.jpg (or upload image below)', '🔍 ExifTool extracts hidden GPS coordinates, street address, camera model, software & timestamps from any photo.'],
    };
    const [lblText, placeholder, helpText] = meta[engine] || [
      'Target Clue (Username / Phone / Email / URL)',
      'e.g. jsmith239 or +12395550100',
      'Select any package, enter your clue, and click Run.',
    ];
    if (label) label.textContent = lblText;
    if (input) input.placeholder = placeholder;
    if (helpEl) helpEl.textContent = helpText;
    if (runBtn && !runBtn.disabled) {
      const cleanName = engine === 'tookie' ? 'Tookie-OSINT' : engine.charAt(0).toUpperCase() + engine.slice(1);
      runBtn.textContent = `⚡ Run ${cleanName} Now`;
    }
    _renderSingleTestCliOptions();
    _updateSingleTestCliPreview();
  }

  function _renderSingleTestCliOptions() {
    const wrap = $('osintTestCliOptions');
    if (!wrap) return;
    const engine = $('osintTestEngineSelect')?.value || 'tookie';
    const topVal = _cliOptions.maigret_all_sites ? 'all' : ($('osintTopSites')?.value || '80');

    if (engine === 'maigret') {
      wrap.innerHTML = `<div class="osint-cli-group">
        <div class="osint-cli-group-head"><strong>Maigret CLI Options</strong><code>--top-sites / --all-sites / --timeout</code></div>
        <div class="osint-pill-row">
          ${[['80', '80 Fast'], ['250', '250 Std'], ['500', '500 Ext'], ['800', '800 Deep'], ['all', 'All Sites']].map(([v, lbl]) =>
            `<button type="button" class="osint-flag-pill ${topVal === v ? 'active' : ''}" onclick="SLOSINT.setTopSites('${v}')">${lbl}</button>`
          ).join('')}
          <span class="osint-pill-label" style="margin-left:6px">Timeout:</span>
          ${[8, 12, 20].map(t =>
            `<button type="button" class="osint-flag-pill ${Number(_cliOptions.maigret_site_timeout) === t ? 'active' : ''}" onclick="SLOSINT.setCliOption('maigret_site_timeout', ${t})">${t}s</button>`
          ).join('')}
        </div>
      </div>`;
    } else if (engine === 'tookie') {
      wrap.innerHTML = `<div class="osint-cli-group">
        <div class="osint-cli-group-head"><strong>Tookie-OSINT CLI Options</strong><code>-W / -t &lt;threads&gt;</code></div>
        <div class="osint-pill-row">
          <button type="button" class="osint-flag-pill ${_cliOptions.tookie_webscrape ? 'active' : ''}" onclick="SLOSINT.toggleCliOption('tookie_webscrape')">🌐 Deep Web-Scrape (-W)</button>
          <span class="osint-pill-label" style="margin-left:6px">Threads:</span>
          ${[10, 15, 25].map(t =>
            `<button type="button" class="osint-flag-pill ${Number(_cliOptions.tookie_threads) === t ? 'active' : ''}" onclick="SLOSINT.setCliOption('tookie_threads', ${t})">${t}</button>`
          ).join('')}
        </div>
      </div>`;
    } else if (engine === 'sherlock') {
      wrap.innerHTML = `<div class="osint-cli-group">
        <div class="osint-cli-group-head"><strong>Sherlock CLI Options</strong><code>--timeout / --nsfw</code></div>
        <div class="osint-pill-row">
          <span class="osint-pill-label">Timeout:</span>
          ${[10, 15, 25].map(t =>
            `<button type="button" class="osint-flag-pill ${Number(_cliOptions.sherlock_timeout) === t ? 'active' : ''}" onclick="SLOSINT.setCliOption('sherlock_timeout', ${t})">${t}s</button>`
          ).join('')}
          <button type="button" class="osint-flag-pill ${_cliOptions.sherlock_nsfw ? 'active' : ''}" onclick="SLOSINT.toggleCliOption('sherlock_nsfw')">🔞 Include NSFW (--nsfw)</button>
        </div>
      </div>`;
    } else if (engine === 'blackbird') {
      wrap.innerHTML = `<div class="osint-cli-group">
        <div class="osint-cli-group-head"><strong>Blackbird CLI Options</strong><code>--no-nsfw</code></div>
        <div class="osint-pill-row">
          <button type="button" class="osint-flag-pill ${_cliOptions.blackbird_nsfw ? 'active' : ''}" onclick="SLOSINT.toggleCliOption('blackbird_nsfw')">🔞 Include NSFW Sites</button>
        </div>
      </div>`;
    } else if (engine === 'holehe') {
      wrap.innerHTML = `<div class="osint-cli-group">
        <div class="osint-cli-group-head"><strong>Holehe Coverage</strong><code>35 quick vs 120+ all</code></div>
        <div class="osint-pill-row">
          <button type="button" class="osint-flag-pill ${!_cliOptions.holehe_all_modules ? 'active' : ''}" onclick="SLOSINT.setCliOption('holehe_all_modules', false)">⚡ Quick — skip password recovery</button>
          <button type="button" class="osint-flag-pill ${_cliOptions.holehe_all_modules ? 'active' : ''}" onclick="SLOSINT.setCliOption('holehe_all_modules', true)">🔥 Include password-recovery sites</button>
        </div>
      </div>`;
    } else if (engine === 'spiderfoot') {
      wrap.innerHTML = `<div class="osint-cli-group">
        <div class="osint-cli-group-head"><strong>SpiderFoot Scan Depth</strong><code>passive vs full graph</code></div>
        <div class="osint-pill-row">
          <button type="button" class="osint-flag-pill ${_cliOptions.spiderfoot_profile !== 'deep' ? 'active' : ''}" onclick="SLOSINT.setCliOption('spiderfoot_profile', 'passive')">⚡ Passive Safe Modules</button>
          <button type="button" class="osint-flag-pill ${_cliOptions.spiderfoot_profile === 'deep' ? 'active' : ''}" onclick="SLOSINT.setCliOption('spiderfoot_profile', 'deep')">🔥 Full Deep Graph</button>
        </div>
      </div>`;
    } else {
      wrap.innerHTML = '';
    }
  }

  function _formatEngineCliLine(engine, ctx) {
    const { handle, email, phone, plate, img, deep, topSites } = ctx;
    const sfTarget = email !== '<email>' ? email : (phone !== '<phone>' ? phone : handle);
    const mgTimeout = _cliOptions.maigret_site_timeout || 12;
    const mgScope = _cliOptions.maigret_all_sites ? '--all-sites' : `--top-sites ${topSites}`;
    const tkThreads = _cliOptions.tookie_threads || (deep ? 15 : 10);
    const tkW = (_cliOptions.tookie_webscrape || deep) ? ' -W' : '';
    const shTimeout = _cliOptions.sherlock_timeout || (deep ? 15 : 10);
    const shNsfw = _cliOptions.sherlock_nsfw ? ' --nsfw' : '';
    const bbNsfw = _cliOptions.blackbird_nsfw ? '' : ' --no-nsfw';
    const hhAll = _cliOptions.holehe_all_modules || deep;
    const sfDeep = _cliOptions.spiderfoot_profile === 'deep' || deep;

    switch (engine) {
      case 'maigret': return `maigret ${handle} -J simple --timeout ${mgTimeout} --no-recursion --no-autoupdate ${mgScope}`;
      case 'tookie': return `python brib.py -u ${handle} -o json -t ${tkThreads}${tkW}`;
      case 'sherlock': return `sherlock --csv --no-color --timeout ${shTimeout}${shNsfw} ${handle}`;
      case 'blackbird': return `python blackbird.py --json --no-update${bbNsfw} ${email !== '<email>' ? '--email ' + email : '--username ' + handle}`;
      case 'spiderfoot': return `sf.py -s ${sfTarget} -o json -q${sfDeep ? '' : ' -m sfp_accounts,sfp_social_media,sfp_names,sfp_phone,…'}`;
      case 'ignorant': return `ignorant <country_code> <national> --no-color --no-clear -T 20  # ${Array.from(_ignorantPlatforms).join(' / ')}; no SMS`;
      case 'phone_intel': return `phoneinfoga scan -n ${phone}  # merged into phone intel; no call or text`;
      case 'whatsmyname': return `# dataset WhatsMyName ${handle} (pinned CC BY-SA 4.0, concurrency 6)`;
      case 'holehe': return `holehe ${email} --no-color --no-clear -C -T ${hhAll ? '12' : '8'}${hhAll ? '' : ' --no-password-recovery'}`;
      case 'ghunt': return `ghunt email ${email} --json <out.json>`;
      case 'h8mail': return `h8mail -t ${email} -j <out.json>`;
      case 'hibf': return `# HTTPS   POST haveibeenflocked.com/api/search/text (plate ${plate} hashed)`;
      case 'toutatis': return `# module  toutatis.core.getInfo(${handle}, $INSTAGRAM_SESSION_ID)`;
      case 'instaloader': return `# module  instaloader.Profile.from_username(${handle})`;
      case 'exiftool': return `exiftool -j -n ${img}`;
      default: return '';
    }
  }

  function _updateSingleTestCliPreview() {
    const el = $('osintTestCliPreview');
    if (!el) return;
    const engine = $('osintTestEngineSelect')?.value || 'tookie';
    const raw = ($('osintTestTargetInput')?.value || '').trim();
    const topSites = $('osintTopSites')?.value || '80';
    const img = _testImageFile ? _testImageFile.name : (raw || '<uploaded_photo_or_url>');
    const ctx = {
      handle: raw || '<handle>',
      email: (raw.includes('@') ? raw : '<email>'),
      phone: raw || '<phone>',
      plate: raw || '<plate>',
      img,
      deep: false,
      topSites,
    };
    el.textContent = _formatEngineCliLine(engine, ctx);
  }

  function _updateCliPreview() {
    const el = $('osintCliPreview');
    if (!el) return;
    const handle = ($('osintUsernames')?.value || '').split(',').map(s => s.trim()).filter(Boolean)[0] || '<handle>';
    const email = ($('osintEmail')?.value || '').trim() || '<email>';
    const phone = ($('osintPhone')?.value || '').trim() || '<phone>';
    const plate = ($('osintPlate')?.value || '').trim() || '<plate>';
    const img = _scanImageFile ? _scanImageFile.name : (($('osintImageUrl')?.value || '').trim() || '<image_url_or_upload>');
    const deep = $('osintDeepScan')?.checked || false;
    const topSites = $('osintTopSites')?.value || (deep ? '800' : '80');
    const ctx = { handle, email, phone, plate, img, deep, topSites };
    const order = ['maigret', 'whatsmyname', 'tookie', 'sherlock', 'blackbird', 'spiderfoot', 'ignorant', 'phone_intel', 'holehe', 'ghunt', 'h8mail', 'hibf', 'toutatis', 'instaloader', 'exiftool'];
    const cmds = order.filter(e => _selectedEngines.has(e)).map(e => _formatEngineCliLine(e, ctx)).filter(Boolean);
    el.textContent = cmds.length ? cmds.join('\n') : '# Select at least one package';
  }

  function _updateEngineChips() {
    document.querySelectorAll('.osint-engine-chip').forEach(chip => {
      const eng = chip.dataset.engine;
      chip.classList.toggle('active', _selectedEngines.has(eng));
    });
    _updateLaunchCta();
  }

  function _updateAdaptiveFields() {
    const emailField = $('osintEmailField');
    const phoneField = $('osintPhoneField');
    if (emailField) emailField.style.display = '';
    if (phoneField) phoneField.style.display = '';

    // Auto-suggest Ignorant + Phone Intel when a phone is present
    const phone = ($('osintPhone')?.value || '').trim();
    if (phone && phone.replace(/\D/g, '').length >= 10) {
      let phChanged = false;
      for (const eng of ['ignorant', 'phone_intel']) {
        if (!_selectedEngines.has(eng)) {
          _selectedEngines.add(eng);
          phChanged = true;
        }
      }
      if (phChanged) _updateEngineChips();
    }

    const email = ($('osintEmail')?.value || '').trim();
    if (email && email.includes('@')) {
      let changed = false;
      const extras = ['holehe', 'h8mail'];
      if (_engineAvailable(_toolStatus && _toolStatus.ghunt)) extras.push('ghunt');
      for (const eng of extras) {
        if (!_selectedEngines.has(eng)) {
          _selectedEngines.add(eng);
          changed = true;
        }
      }
      if (changed) _updateEngineChips();
    }

    const plate = ($('osintPlate')?.value || '').trim();
    if (/^[A-Za-z0-9-]{2,10}$/.test(plate) && !_selectedEngines.has('hibf')) {
      _selectedEngines.add('hibf');
      _updateEngineChips();
    }

    const img = ($('osintImageUrl')?.value || '').trim();
    if (/^https?:\/\//i.test(img) && !_selectedEngines.has('exiftool')) {
      _selectedEngines.add('exiftool');
      _updateEngineChips();
    }
    _updateCliPreview();

    // Toutatis hammers Instagram — only when staff explicitly enables it.
  }

  // ── Load Scans ─────────────────────────────────────────────────────
  async function load() {
    const search = $('osintSearchInput')?.value || '';
    const sort = $('osintSortSelect')?.value || 'newest';
    const status = $('osintStatusFilter')?.value || '';

    let url = `${API}/api/osint/scans?limit=30&sort=${sort}`;
    if (search) url += `&search=${encodeURIComponent(search)}`;
    if (status) url += `&status=${status}`;

    try {
      const r = await fetch(url, { headers: headers(), credentials: 'same-origin' });
      if (!r.ok) return;
      const data = await r.json();
      _scans = data.scans || [];
      _renderScanList();
      _renderGeoPointsList();
    } catch (e) {
      console.warn('Failed to load scans:', e);
    }
  }

  function _renderScanList() {
    const container = $('osintScanList');
    if (!container) return;

    if (!_scans.length) {
      container.innerHTML = `<div class="osint-empty">
        <div class="empty-icon">🔍</div>
        <div class="empty-text">No scans yet. Run your first OSINT scan to begin intelligence gathering.</div>
      </div>`;
      return;
    }

    container.innerHTML = _scans.map(scan => {
      const id = scan._id;
      const name = scan.full_name || (scan.scan_params?.email || scan.scan_params?.usernames?.[0] || scan.scan_params?.image_filename || 'Ad-Hoc Subject');
      const engines = (scan.engines_requested || []).join(', ');
      const status = scan.status || 'unknown';
      const count = scan.total_accounts || 0;
      const date = fmt(scan.created_at);
      const active = _activeScan && _activeScan._id === id ? 'active' : '';

      return `<div class="osint-report-row ${active}" onclick="SLOSINT.openScan('${id}')">
        <div class="report-info">
          <div class="report-name">${_esc(name)}</div>
          <div class="report-meta">${_esc(engines)} · ${date}</div>
        </div>
        <div class="report-row-right">
          <span class="report-count" title="${count} accounts found">${count}</span>
          <span class="report-status ${status}">${status}</span>
          <button class="osint-row-pdf-btn" onclick="event.stopPropagation();SLOSINT.exportPDFForId('${id}')" title="Download PDF Report">📄 PDF</button>
          <button class="osint-row-del-btn" onclick="event.stopPropagation();SLOSINT.deleteScan('${id}')" title="Delete scan permanently">🗑️</button>
        </div>
      </div>`;
    }).join('');
  }

  // ── Run Scan ───────────────────────────────────────────────────────
  async function runScan() {
    const btn = $('osintScanBtn');
    if (!btn || btn.disabled) return;

    const subjectType = $('osintSubjectType')?.value || 'defendant';
    let subjectId = $('osintSubjectId')?.value?.trim();
    const fullName = $('osintFullName')?.value?.trim();
    const usernames = ($('osintUsernames')?.value || '').split(',').map(s => s.trim()).filter(Boolean);
    const email = $('osintEmail')?.value?.trim() || null;
    const phone = $('osintPhone')?.value?.trim() || null;
    const licensePlate = $('osintPlate')?.value?.trim() || null;
    const imageUrl = $('osintImageUrl')?.value?.trim() || null;
    const deepScan = $('osintDeepScan')?.checked || false;
    const secondOpinion = $('osintSecondOpinion')?.checked || false;
    const topSitesRaw = $('osintTopSites')?.value || '';
    const topSites = topSitesRaw ? parseInt(topSitesRaw, 10) : null;
    const deriveUsernames = $('osintDeriveUsernames') ? $('osintDeriveUsernames').checked : true;
    const notes = $('osintNotes')?.value?.trim() || null;

    if (!fullName && !usernames.length && !email && !phone && !licensePlate && !imageUrl && !_scanImageFile) {
      toast('At least one identifier required (name, username, email, phone, plate, or image)', 'error');
      return;
    }

    if (!subjectId) {
      subjectId = 'adhoc_' + Date.now();
    }

    const engines = Array.from(_selectedEngines);
    if (_scanImageFile && !engines.includes('exiftool')) {
      engines.push('exiftool');
    }

    btn.disabled = true;
    btn.classList.add('running');
    btn.textContent = '⟳ Scanning...';

    try {
      let r;
      if (_scanImageFile) {
        const fd = new FormData();
        fd.append('file', _scanImageFile);
        fd.append('subject_type', subjectType);
        fd.append('subject_id', subjectId);
        if (fullName) fd.append('full_name', fullName);
        if (usernames.length) fd.append('usernames', usernames.join(','));
        if (email) fd.append('email', email);
        if (phone) fd.append('phone', phone);
        if (licensePlate) fd.append('license_plate', licensePlate);
        fd.append('engines', engines.join(','));
        fd.append('deep_scan', String(deepScan));
        fd.append('second_opinion', String(secondOpinion));
        if (topSites !== null) fd.append('top_sites', String(topSites));
        fd.append('derive_usernames', String(deriveUsernames));
        fd.append('cli_options_json', JSON.stringify(_buildCliOptionsPayload()));
        if (notes) fd.append('notes', notes);
        r = await fetch(`${API}/api/osint/scan/upload`, {
          method: 'POST',
          headers: authHeaders(),
          credentials: 'same-origin',
          body: fd,
        });
      } else {
        r = await fetch(`${API}/api/osint/scan`, {
          method: 'POST',
          headers: headers(),
          credentials: 'same-origin',
          body: JSON.stringify({
            subject_type: subjectType,
            subject_id: subjectId,
            full_name: fullName || null,
            usernames: usernames.length ? usernames : null,
            email,
            phone,
            license_plate: licensePlate,
            image_url: imageUrl,
            engines,
            deep_scan: deepScan,
            second_opinion: secondOpinion,
            top_sites: topSites,
            derive_usernames: deriveUsernames,
            cli_options: _buildCliOptionsPayload(),
            notes,
          }),
        });
      }

      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        toast(err.detail || `Scan failed (${r.status})`, 'error');
        return;
      }

      const data = await r.json();
      toast(`Scan initiated (${engines.join(', ')})`, 'success');

      // Poll for results
      setTimeout(() => {
        load();
        if (data.scan_id) openScan(data.scan_id);
      }, 1000);
    } catch (e) {
      toast(`Network error: ${e.message}`, 'error');
    } finally {
      btn.disabled = false;
      btn.classList.remove('running');
      _updateLaunchCta();
    }
  }

  // ── Open Scan Detail ───────────────────────────────────────────────
  async function openScan(scanId) {
    _stopPoll();

    try {
      const r = await fetch(`${API}/api/osint/scan/${scanId}`, { headers: headers(), credentials: 'same-origin' });
      if (!r.ok) return;
      _activeScan = await r.json();
      _renderDetail();
      _renderScanList(); // Update active state

      // Poll if still running
      if (['running', 'queued'].includes(_activeScan.status)) {
        _startPoll(scanId);
      }
    } catch (e) {
      console.warn('Failed to open scan:', e);
    }
  }

  function closeScan() {
    _stopPoll();
    _activeScan = null;
    const panel = $('osintDetailPanel');
    const empty = $('osintDetailEmpty');
    if (panel) panel.style.display = 'none';
    if (empty) empty.style.display = '';
    _renderScanList();
  }

  function _startPoll(scanId) {
    _pollTimer = setInterval(async () => {
      try {
        const r = await fetch(`${API}/api/osint/scan/${scanId}`, { headers: headers(), credentials: 'same-origin' });
        if (!r.ok) return;
        _activeScan = await r.json();
        _renderDetail();
        if (!['running', 'queued'].includes(_activeScan.status)) {
          _stopPoll();
          load(); // Refresh list
        }
      } catch (e) { /* ignore */ }
    }, 3000);
  }

  function _stopPoll() {
    if (_pollTimer) { clearInterval(_pollTimer); _pollTimer = null; }
  }

  // ── Render Detail ──────────────────────────────────────────────────
  function _renderDetail() {
    const panel = $('osintDetailPanel');
    const empty = $('osintDetailEmpty');
    if (!panel || !_activeScan) return;

    panel.style.display = '';
    if (empty) empty.style.display = 'none';

    const scan = _activeScan;
    const name = scan.full_name || 'Unknown Subject';
    const status = scan.status || 'unknown';

    panel.innerHTML = `
      <div class="osint-detail-header">
        <div>
          <h3>${_esc(name)} <span class="report-status ${status}">${status}</span></h3>
          <div style="font-size:0.68rem;color:var(--osint-muted);margin-top:2px">
            ${(scan.engines_requested || []).join(' · ')} · ${fmt(scan.created_at)}
          </div>
        </div>
        <div class="osint-detail-actions">
          <button class="primary" onclick="SLOSINT.exportPDF()" title="Recovery dossier: leads, next steps, accounts, engine log">📄 PDF Report</button>
          <button onclick="SLOSINT.exportCSV()" title="Sectioned spreadsheet (opens in Excel / Google Sheets)">📊 CSV</button>
          <button onclick="SLOSINT.exportJSON()" title="Full raw data">JSON</button>
          <button onclick="SLOSINT.attachToSubject()">Attach</button>
          <button class="danger" onclick="SLOSINT.deleteScan('${scan._id}')" style="background:rgba(248,81,73,0.15);color:#f85149;border:1px solid rgba(248,81,73,0.3)" title="Delete scan record permanently">🗑️ Delete</button>
          <button onclick="SLOSINT.closeScan()">✕</button>
        </div>
      </div>
      <div class="osint-detail-tabs">
        <div class="osint-detail-tab ${_activeTab === 'summary' ? 'active' : ''}" onclick="SLOSINT.switchTab('summary')">Summary</div>
        <div class="osint-detail-tab ${_activeTab === 'accounts' ? 'active' : ''}" onclick="SLOSINT.switchTab('accounts')">Sites (${(scan.site_results || scan.accounts || []).length})</div>
        <div class="osint-detail-tab ${_activeTab === 'sightings' ? 'active' : ''}" onclick="SLOSINT.switchTab('sightings')">Sightings (${(scan.sightings || scan.geo_points || []).length})</div>
        <div class="osint-detail-tab ${_activeTab === 'entities' ? 'active' : ''}" onclick="SLOSINT.switchTab('entities')">Entities (${scan.total_entities || 0})</div>
        <div class="osint-detail-tab ${_activeTab === 'risk' ? 'active' : ''}" onclick="SLOSINT.switchTab('risk')">Risk</div>
        <div class="osint-detail-tab ${_activeTab === 'progress' ? 'active' : ''}" onclick="SLOSINT.switchTab('progress')">Engines</div>
      </div>
      <div class="osint-detail-content" id="osintDetailContent">
        ${_renderTabContent()}
      </div>
    `;
    if (_activeTab === 'sightings') _mountDetailSightingsMap();
  }

  function switchTab(tab) {
    const srcSel = $('osintAcctSrcSel');
    const catSel = $('osintAcctCatSel');
    if (srcSel) _accountFilter.source = srcSel.value;
    if (catSel) _accountFilter.category = catSel.value;
    _activeTab = tab;
    _renderDetail();
  }

  function _renderTabContent() {
    const scan = _activeScan;
    if (!scan) return '';

    switch (_activeTab) {
      case 'summary': return _renderSummary(scan);
      case 'accounts': return _renderAccounts(scan);
      case 'sightings': return _renderSightingsDetail(scan);
      case 'entities': return _renderEntities(scan);
      case 'risk': return _renderRisk(scan);
      case 'progress': return _renderProgress(scan);
      default: return '';
    }
  }

  function _renderSummary(scan) {
    const accounts = scan.total_accounts || 0;
    const entities = scan.total_entities || 0;
    const risk = scan.osint_risk_score || 0;
    const platforms = (scan.platforms_found || []).length;

    let html = `<div class="osint-kpi-grid">
      <div class="osint-kpi"><div class="kpi-value">${accounts}</div><div class="kpi-label">Accounts</div></div>
      <div class="osint-kpi"><div class="kpi-value">${entities}</div><div class="kpi-label">Entities</div></div>
      <div class="osint-kpi"><div class="kpi-value">${platforms}</div><div class="kpi-label">Platforms</div></div>
      <div class="osint-kpi"><div class="kpi-value">+${risk}</div><div class="kpi-label">Risk (Advisory)</div></div>
    </div>`;

    // Fugitive Recovery Intelligence Dossier (actionable leads first)
    const allEntities = scan.entities || [];
    const allAccounts = scan.accounts || [];
    const geoPts = scan.geo_points || [];
    const locEntities = allEntities.filter(e => e.type === 'location' || e.type === 'address');
    const contactEntities = allEntities.filter(e => e.type === 'phone' || e.type === 'email');
    const breachEntities = allEntities.filter(e => e.type === 'breach');
    const uniqueHandles = [...new Set(allAccounts.map(a => a.username).filter(Boolean))].slice(0, 6);

    if (geoPts.length || locEntities.length || contactEntities.length || breachEntities.length || uniqueHandles.length) {
      html += `<div class="osint-dossier-card">
        <div class="osint-dossier-title">🎯 Fugitive Recovery Leads &amp; Pivot Targets</div>
        <div class="osint-dossier-grid">`;

      if (geoPts.length || locEntities.length) {
        html += `<div class="osint-dossier-col">
          <div class="dossier-col-head">📍 Locations / GPS / Sightings</div>`;
        geoPts.slice(0, 5).forEach(pt => {
          const mapUrl = `https://www.google.com/maps?q=${encodeURIComponent(pt.latitude + ',' + pt.longitude)}`;
          html += `<div class="dossier-chip-row">
            <span>${_esc(pt.label || `${pt.latitude}, ${pt.longitude}`)}</span>
            <a href="${mapUrl}" target="_blank" rel="noopener" class="dossier-act-btn">🗺️ Map</a>
          </div>`;
        });
        locEntities.slice(0, 5).forEach(le => {
          const mapUrl = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(le.value)}`;
          html += `<div class="dossier-chip-row">
            <span>${_esc(le.value)} <small>(${_esc(le.source)})</small></span>
            <a href="${mapUrl}" target="_blank" rel="noopener" class="dossier-act-btn">🗺️ Map</a>
          </div>`;
        });
        html += `</div>`;
      }

      if (contactEntities.length || uniqueHandles.length) {
        html += `<div class="osint-dossier-col">
          <div class="dossier-col-head">📞 Contacts &amp; Handles (1-Click Pivot)</div>`;
        contactEntities.slice(0, 6).forEach(ce => {
          const kind = ce.type === 'phone' ? 'phone' : 'email';
          html += `<div class="dossier-chip-row">
            <span>${_esc(ce.value)} <small>(${_esc(ce.source)})</small></span>
            <button type="button" class="dossier-act-btn" data-osint-act="pivot" data-osint-kind="${_attr(kind)}" data-osint-value="${_attr(ce.value)}">🔄 Pivot</button>
          </div>`;
        });
        uniqueHandles.forEach(h => {
          html += `<div class="dossier-chip-row">
            <span>@${_esc(h)}</span>
            <button type="button" class="dossier-act-btn" data-osint-act="pivot" data-osint-kind="username" data-osint-value="${_attr(h)}">🔄 Pivot</button>
          </div>`;
        });
        html += `</div>`;
      }

      if (breachEntities.length) {
        html += `<div class="osint-dossier-col">
          <div class="dossier-col-head">🕳️ Breach &amp; Dump Sources (${breachEntities.length})</div>`;
        breachEntities.slice(0, 5).forEach(be => {
          html += `<div class="dossier-chip-row"><span>${_esc(be.value)}</span></div>`;
        });
        html += `</div>`;
      }

      html += `</div></div>`;
    }

    // Engine progress
    const progress = scan.progress || {};
    if (Object.keys(progress).length) {
      html += `<div class="osint-engine-progress">`;
      for (const [engine, info] of Object.entries(progress)) {
        const st = info.status || 'pending';
        const count = (info.accounts_found || 0) + (info.entities_found || 0);
        html += `<div class="osint-ep-item">
          <span class="ep-dot ${st}"></span>
          <span class="ep-name">${engine}</span>
          <span class="ep-count">${count} found</span>
        </div>`;
      }
      html += `</div>`;
    }

    // ExifTool metadata card when EXIF analysis ran
    if (scan.tool_results && scan.tool_results.exiftool) {
      html += `<div style="margin-top:12px;padding:12px;border-radius:8px;background:var(--osint-bg);border:1px solid var(--osint-border)">
        ${_renderExifResultHtml(scan, { includeRawDetails: false })}
      </div>`;
    }

    // AI Summary
    if (scan.ai_summary) {
      html += `<div style="background:rgba(163,113,247,0.08);border:1px solid rgba(163,113,247,0.2);border-radius:8px;padding:12px;margin-top:10px">
        <div style="font-size:0.63rem;font-weight:600;color:var(--osint-purple);text-transform:uppercase;margin-bottom:6px">AI Analysis</div>
        <div style="font-size:0.78rem;color:var(--osint-text);line-height:1.5">${_esc(scan.ai_summary)}</div>
      </div>`;
    }

    // Warnings
    if (scan.warnings?.length) {
      html += `<div style="margin-top:10px">`;
      scan.warnings.forEach(w => {
        html += `<div style="font-size:0.68rem;color:var(--osint-warning);padding:4px 0">⚠ ${_esc(w)}</div>`;
      });
      html += `</div>`;
    }

    return html;
  }

  function _sweepRows(scan) {
    const sites = Array.isArray(scan.site_results) ? scan.site_results : [];
    if (sites.length) return sites;
    return (scan.accounts || []).map(acct => ({
      site: acct.platform,
      url: acct.url || '',
      identifier: acct.username || '',
      identifier_kind: acct.username ? 'username' : 'other',
      status: 'found',
      confidence: acct.confidence === 'uncertain' ? 40 : 70,
      source: acct.source,
      sources: [acct.source].filter(Boolean),
      category: acct.category || 'other',
      false_positive: false,
    }));
  }

  function applySweepFilter() {
    _sweepFilter.status = $('osintSweepStatus')?.value || 'found';
    _sweepFilter.source = $('osintSweepSource')?.value || 'all';
    _sweepFilter.sort = $('osintSweepSort')?.value || 'confidence';
    _sweepFilter.hideFp = !!$('osintSweepHideFp')?.checked;
    _activeTab = 'accounts';
    _renderDetail();
  }

  function exportSweepCsv() {
    const scan = _activeScan;
    if (!scan) { toast('Open a scan first', 'error'); return; }
    const rows = _filterSweepRows(_sweepRows(scan));
    const escCsv = (v) => {
      let s = String(v ?? '').replace(/\r?\n/g, ' ');
      if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
      return '"' + s.replace(/"/g, '""') + '"';
    };
    const header = ['Site', 'Status', 'Confidence', 'Sources', 'URL', 'Category', 'False_Positive', 'Reason'];
    const lines = rows.map(r => [
      r.site, r.status, r.confidence, (r.sources || [r.source]).join('|'),
      r.url || '', r.category || '', r.false_positive ? 'yes' : 'no', r.false_positive_reason || '',
    ].map(escCsv).join(','));
    const csv = [header.join(','), ...lines].join('\n');
    const blob = new Blob([(window.slRedactKeys ? window.slRedactKeys(csv) : csv)], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `shamrock_osint_sites_${Date.now()}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  }

  function _filterSweepRows(rows) {
    const status = _sweepFilter.status || 'found';
    const source = _sweepFilter.source || 'all';
    let filtered = rows.slice();
    if (status !== 'all') filtered = filtered.filter(r => r.status === status);
    if (source !== 'all') filtered = filtered.filter(r => r.source === source || (r.sources || []).includes(source));
    if (_sweepFilter.hideFp) filtered = filtered.filter(r => !r.false_positive);
    const sort = _sweepFilter.sort || 'confidence';
    filtered.sort((a, b) => {
      if (sort === 'site') return String(a.site || '').localeCompare(String(b.site || ''));
      if (sort === 'source') return String(a.source || '').localeCompare(String(b.source || ''));
      return (Number(b.confidence) || 0) - (Number(a.confidence) || 0);
    });
    return filtered;
  }

  function _renderAccounts(scan) {
    const rows = _sweepRows(scan);
    if (!rows.length) {
      return `<div class="osint-empty"><div class="empty-icon">📭</div><div class="empty-text">No site checks yet. Run Maigret, WhatsMyName, or Holehe to fill this list.</div></div>`;
    }
    const sources = [...new Set(rows.flatMap(r => r.sources || [r.source]).filter(Boolean))];
    const statuses = ['found', 'uncertain', 'not_found', 'rate_limited', 'error', 'skipped', 'all'];
    const filtered = _filterSweepRows(rows);
    let html = `<p class="osint-unverified-note">Unverified leads. A found row is a site claim, not proof of identity. Disagreeing sources are marked false-positive candidates.</p>
    <div class="osint-accounts-toolbar osint-sweep-toolbar">
      <label>Status
        <select id="osintSweepStatus" onchange="SLOSINT.applySweepFilter()">
          ${statuses.map(s => `<option value="${s}" ${_sweepFilter.status === s ? 'selected' : ''}>${s === 'all' ? 'All statuses' : s.replace('_', ' ')}</option>`).join('')}
        </select>
      </label>
      <label>Source
        <select id="osintSweepSource" onchange="SLOSINT.applySweepFilter()">
          <option value="all">All sources</option>
          ${sources.map(s => `<option value="${_esc(s)}" ${_sweepFilter.source === s ? 'selected' : ''}>${_esc(s)}</option>`).join('')}
        </select>
      </label>
      <label>Sort
        <select id="osintSweepSort" onchange="SLOSINT.applySweepFilter()">
          <option value="confidence" ${_sweepFilter.sort === 'confidence' ? 'selected' : ''}>Confidence</option>
          <option value="site" ${_sweepFilter.sort === 'site' ? 'selected' : ''}>Site</option>
          <option value="source" ${_sweepFilter.sort === 'source' ? 'selected' : ''}>Source</option>
        </select>
      </label>
      <label class="osint-sight-check"><input type="checkbox" id="osintSweepHideFp" ${_sweepFilter.hideFp ? 'checked' : ''} onchange="SLOSINT.applySweepFilter()" /> Hide likely false positives</label>
      <button type="button" class="dossier-act-btn" data-osint-act="export-sweep">Export CSV</button>
      <span class="osint-sweep-count">${filtered.length} of ${rows.length}</span>
    </div>
    <div class="osint-accounts-grid">`;
    filtered.slice(0, 150).forEach(row => {
      const icon = _platformIcon(row.site);
      const sourcesLabel = (row.sources || [row.source]).filter(Boolean).join(' + ');
      const pivotKind = row.identifier_kind === 'email' ? 'email' : (row.identifier_kind === 'phone' ? 'phone' : 'username');
      const pivotValue = row.identifier || '';
      html += `<div class="osint-account-card osint-site-card status-${_esc(row.status || 'unknown')}${row.false_positive ? ' is-fp' : ''}">
        <div class="acct-icon">${icon}</div>
        <div class="acct-info">
          <div class="acct-platform">${_esc(row.site || 'Site')} <span class="osint-status-pill status-${_esc(row.status || 'unknown')}">${_esc(row.status || 'unknown')}</span></div>
          <div class="acct-url" title="${_attr(row.url)}">${_esc(row.url || row.identifier || '')}</div>
          <div class="osint-site-meta">Confidence ${Number(row.confidence) || 0} · ${_esc(sourcesLabel)}${row.false_positive_reason ? ' · ' + _esc(row.false_positive_reason) : ''}</div>
        </div>
        <div class="acct-actions">
          ${pivotValue ? `<button type="button" data-osint-act="pivot" data-osint-kind="${_attr(pivotKind)}" data-osint-value="${_attr(pivotValue)}" title="Pivot into another search">Pivot</button>` : ''}
          ${/^https?:\/\//i.test(row.url || '') ? `<button type="button" data-osint-act="open-url" data-osint-value="${_attr(row.url)}" title="Open">Open</button>` : ''}
          <button type="button" data-osint-act="copy" data-osint-value="${_attr(row.url || row.site || '')}" title="Copy">Copy</button>
        </div>
      </div>`;
    });
    html += `</div>`;
    if (filtered.length > 150) {
      html += `<div class="osint-sweep-count">Showing 150 of ${filtered.length}. Export CSV for the full list.</div>`;
    }
    return html;
  }

  function _renderEntities(scan) {
    const entities = scan.entities || [];
    if (!entities.length) {
      return `<div class="osint-empty"><div class="empty-icon">📭</div><div class="empty-text">No entities discovered. SpiderFoot returns entities like emails, phones, and addresses.</div></div>`;
    }

    let html = `<div class="osint-entity-list">`;
    entities.forEach(ent => {
      const t = String(ent.type || '').toLowerCase();
      let actionBtn = '';
      if (t === 'email' || t === 'phone') {
        actionBtn = `<button type="button" class="dossier-act-btn" data-osint-act="pivot" data-osint-kind="${_attr(t)}" data-osint-value="${_attr(ent.value)}">🔄 Pivot</button>`;
      } else if (t === 'location' || t === 'address') {
        const mapUrl = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(ent.value || '')}`;
        actionBtn = `<a href="${mapUrl}" target="_blank" rel="noopener" class="dossier-act-btn">🗺️ Map</a>`;
      }
      html += `<div class="osint-entity-row">
        <span class="entity-type">${_esc(ent.type)}</span>
        <span class="entity-value">${_esc(ent.value)}</span>
        <span class="entity-source">${_esc(ent.module || ent.source)}</span>
        ${actionBtn}
      </div>`;
    });
    html += `</div>`;
    return html;
  }

  function _renderRisk(scan) {
    const signals = scan.risk_signals || [];
    const score = scan.osint_risk_score || 0;

    let html = `<div class="osint-kpi-grid" style="margin-bottom:14px">
      <div class="osint-kpi"><div class="kpi-value" style="color:${score > 20 ? 'var(--osint-danger)' : score > 10 ? 'var(--osint-warning)' : 'var(--osint-accent)'}">+${score}</div><div class="kpi-label">Risk Delta (Advisory)</div></div>
    </div>`;

    if (!signals.length) {
      html += `<div style="font-size:0.75rem;color:var(--osint-muted)">No risk signals detected.</div>`;
      return html;
    }

    html += `<div class="osint-signal-list">`;
    signals.forEach(sig => {
      const sev = sig.severity || 'medium';
      html += `<div class="osint-signal-card ${sev}">
        <div class="signal-header">
          <span class="signal-severity ${sev}">${sev}</span>
          <span class="signal-type">${_esc(sig.signal_type)}</span>
        </div>
        <div class="signal-detail">${_esc(sig.detail)}</div>
      </div>`;
    });
    html += `</div>`;
    return html;
  }

  function _renderProgress(scan) {
    const progress = scan.progress || {};
    if (!Object.keys(progress).length) {
      return `<div style="font-size:0.75rem;color:var(--osint-muted)">No engine progress data available.</div>`;
    }

    let html = `<div style="display:flex;flex-direction:column;gap:10px">`;
    for (const [engine, info] of Object.entries(progress)) {
      const st = info.status || 'pending';
      const stColor = st === 'completed' ? 'var(--osint-accent)' : st === 'failed' ? 'var(--osint-danger)' : st === 'running' ? 'var(--osint-warning)' : 'var(--osint-muted)';
      html += `<div style="background:var(--osint-bg);border:1px solid var(--osint-border);border-radius:8px;padding:12px">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
          <span class="ep-dot ${st}" style="width:8px;height:8px;border-radius:50%;background:${stColor}"></span>
          <span style="font-size:0.8rem;font-weight:600;color:var(--osint-text)">${engine.charAt(0).toUpperCase() + engine.slice(1)}</span>
          <span style="font-size:0.65rem;color:${stColor};margin-left:auto;text-transform:uppercase">${st}</span>
        </div>
        <div style="font-size:0.68rem;color:var(--osint-muted)">
          Accounts: ${info.accounts_found || 0} · Entities: ${info.entities_found || 0}
          ${info.started_at ? ` · Started: ${fmt(info.started_at)}` : ''}
          ${info.completed_at ? ` · Completed: ${fmt(info.completed_at)}` : ''}
        </div>
        ${info.error ? `<div style="font-size:0.65rem;color:var(--osint-danger);margin-top:4px">${_esc(info.error)}</div>` : ''}
        ${info.warning ? `<div style="font-size:0.65rem;color:var(--osint-warning);margin-top:4px">${_esc(info.warning)}</div>` : ''}
      </div>`;
    }
    html += `</div>`;
    return html;
  }

  // ── Export Actions ─────────────────────────────────────────────────
  function exportJSON() {
    if (!_activeScan) return;
    _downloadFile(`${API}/api/osint/scan/${_activeScan._id}/export/json`, `osint_${_activeScan._id}.json`);
  }

  function exportCSV() {
    if (!_activeScan) return;
    _downloadFile(`${API}/api/osint/scan/${_activeScan._id}/export/csv`, `osint_${_activeScan._id}.csv`);
  }

  function exportPDF() {
    if (!_activeScan) return;
    _downloadFile(`${API}/api/osint/scan/${_activeScan._id}/export/pdf`, `osint_report_${_activeScan._id}.pdf`);
  }

  function exportPDFForId(scanId) {
    if (!scanId) return;
    _downloadFile(`${API}/api/osint/scan/${scanId}/export/pdf`, `osint_report_${scanId}.pdf`);
  }

  async function _downloadFile(url, filename) {
    try {
      const r = await fetch(url, { headers: headers(), credentials: 'same-origin' });
      if (!r.ok) { toast('Export failed', 'error'); return; }
      const blob = await r.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = filename;
      a.click();
      URL.revokeObjectURL(a.href);
      toast('Export downloaded', 'success');
    } catch (e) {
      toast(`Export error: ${e.message}`, 'error');
    }
  }

  async function attachToSubject() {
    if (!_activeScan) return;
    try {
      const r = await fetch(`${API}/api/osint/scan/${_activeScan._id}/attach`, {
        method: 'POST',
        headers: headers(),
        credentials: 'same-origin',
      });
      if (!r.ok) { toast('Attach failed', 'error'); return; }
      const data = await r.json();
      if (data.success) {
        const count = (data.hydrated_fields || []).length;
        const detail = count ? ` (${data.hydrated_fields.join(', ')})` : '';
        toast(`✅ OSINT summary attached & ${count} fields hydrated${detail}`, 'success');
      } else {
        toast('Attach failed: ' + (data.error || 'unknown'), 'error');
      }
    } catch (e) {
      toast(`Error: ${e.message}`, 'error');
    }
  }

  async function importToActiveForm(scanId) {
    const id = scanId || _activeScan?._id;
    if (!id) return null;
    try {
      const r = await fetch(`${API}/api/osint/scan/${id}/import-fields`, {
        headers: headers(),
        credentials: 'same-origin',
      });
      if (!r.ok) return null;
      return await r.json();
    } catch (e) {
      console.warn('Import fields failed:', e);
      return null;
    }
  }

  // ── Scan Deletion ──────────────────────────────────────────────────
  async function deleteScan(scanId) {
    const id = scanId || _activeScan?._id;
    if (!id) return;

    if (!confirm('Are you sure you want to permanently delete this scan history record? It will be removed from the database completely.')) {
      return;
    }

    try {
      const r = await fetch(`${API}/api/osint/scan/${id}`, {
        method: 'DELETE',
        headers: headers(),
        credentials: 'same-origin',
      });
      if (r.ok) {
        toast('Scan deleted permanently', 'success');
        if (_activeScan && _activeScan._id === id) {
          closeScan();
        }
        await load();
      } else {
        const data = await r.json().catch(() => ({}));
        toast('Delete failed: ' + (data.detail || 'unknown error'), 'error');
      }
    } catch (e) {
      toast(`Delete error: ${e.message}`, 'error');
    }
  }

  async function clearAllScans() {
    if (!_scans || !_scans.length) {
      toast('No scan history to clear', 'info');
      return;
    }

    if (!confirm('Are you sure you want to permanently delete ALL scan history? All past subject searches will be completely erased from the database.')) {
      return;
    }

    try {
      const r = await fetch(`${API}/api/osint/scans`, {
        method: 'DELETE',
        headers: headers(),
        credentials: 'same-origin',
      });
      if (r.ok) {
        const data = await r.json().catch(() => ({}));
        toast(`Cleared ${data.deleted_count || 0} scans from database`, 'success');
        closeScan();
        await load();
      } else {
        const data = await r.json().catch(() => ({}));
        toast('Clear history failed: ' + (data.detail || 'unknown error'), 'error');
      }
    } catch (e) {
      toast(`Clear error: ${e.message}`, 'error');
    }
  }

  // ── Relevance Marking ──────────────────────────────────────────────
  async function markRelevant(indices) {
    await _updateRelevance(indices, [], 'relevant');
  }

  async function markIrrelevant(indices) {
    await _updateRelevance(indices, [], 'irrelevant');
  }

  async function _updateRelevance(accountIndices, entityIndices, relevance) {
    if (!_activeScan) return;
    try {
      await fetch(`${API}/api/osint/scan/${_activeScan._id}/findings`, {
        method: 'PATCH',
        headers: headers(),
        credentials: 'same-origin',
        body: JSON.stringify({ account_indices: accountIndices, entity_indices: entityIndices, relevance }),
      });
      toast('Updated', 'success');
      openScan(_activeScan._id);
    } catch (e) {
      toast('Update failed', 'error');
    }
  }

  // ── Utilities ──────────────────────────────────────────────────────
  function _esc(s) {
    if (!s) return '';
    const d = document.createElement('div');
    d.textContent = String(s);
    return d.innerHTML;
  }

  // Attribute-safe escape. innerHTML of a text node does not escape quotes,
  // so names like O'Neal break out of inline onclick handlers.
  function _attr(s) {
    return _esc(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function _platformIcon(platform) {
    const p = (platform || '').toLowerCase();
    if (p.includes('twitter') || p.includes('x.com')) return '🐦';
    if (p.includes('facebook')) return '📘';
    if (p.includes('instagram')) return '📷';
    if (p.includes('linkedin')) return '💼';
    if (p.includes('github') || p.includes('gitlab')) return '🐙';
    if (p.includes('reddit')) return '🤖';
    if (p.includes('tiktok')) return '🎵';
    if (p.includes('youtube')) return '▶️';
    if (p.includes('pinterest')) return '📌';
    if (p.includes('snapchat')) return '👻';
    if (p.includes('telegram')) return '✈️';
    if (p.includes('discord')) return '💬';
    if (p.includes('binance') || p.includes('coinbase') || p.includes('kraken') || p.includes('crypto')) return '🪙';
    if (p.includes('steam') || p.includes('twitch') || p.includes('epic')) return '🎮';
    if (p.includes('spotify') || p.includes('soundcloud') || p.includes('bandcamp')) return '🎧';
    if (p.includes('medium') || p.includes('substacks') || p.includes('wordpress')) return '✍️';
    if (p.includes('keybase') || p.includes('signal')) return '🔑';
    return '🌐';
  }

  // ── Workstation Subtab Switcher ────────────────────────────────────
  function switchSubtab(subtab) {
    _activeSubtab = subtab;

    // Toggle subtab buttons + ARIA selected state
    document.querySelectorAll('.osint-subtab-btn').forEach(btn => {
      const isSelected = btn.dataset.subtab === subtab;
      btn.classList.toggle('active', isSelected);
      btn.setAttribute('aria-selected', isSelected ? 'true' : 'false');
    });

    // Toggle view elements
    const subtabs = ['scan', 'phone', 'engines', 'geo', 'trape'];
    subtabs.forEach(st => {
      const view = $('osintSubtabView' + st.charAt(0).toUpperCase() + st.slice(1));
      if (view) {
        const isCurrent = st === subtab;
        view.classList.toggle('active', isCurrent);
        view.hidden = !isCurrent;
        view.style.display = isCurrent ? 'block' : 'none';
      }
    });

    if (subtab === 'engines') {
      _checkToolStatus();
      _renderSingleTestCliOptions();
      _updateSingleTestCliPreview();
    } else if (subtab === 'phone') {
      if (_phoneMap) {
        setTimeout(() => { try { _phoneMap.invalidateSize(); } catch (_) {} }, 120);
      }
    } else if (subtab === 'geo') {
      _renderGeoPointsList();
      if (_sightingsMap) {
        setTimeout(() => { try { _sightingsMap.invalidateSize(); } catch (_) {} }, 120);
      }
    } else if (subtab === 'trape') {
      _loadTrapeSessions();
    }
  }

  // ── Unified Phone Intelligence Suite (PhoneInfoga + Ignorant + phonsint + SearchPhone + PhoneIntel + SpiderFoot) ──
  function setPhoneMode(mode) {
    _phoneMode = mode === 'batch' ? 'batch' : 'single';
    document.querySelectorAll('[data-phone-mode]').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.phoneMode === _phoneMode);
    });
    const singleWrap = $('osintPhoneSingleWrap');
    const batchWrap = $('osintPhoneBatchWrap');
    if (singleWrap) singleWrap.hidden = _phoneMode !== 'single';
    if (batchWrap) batchWrap.hidden = _phoneMode !== 'batch';
  }

  function applyPhonePreset(preset) {
    document.querySelectorAll('[data-phone-preset]').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.phonePreset === preset);
    });
    const setChk = (id, val) => { const el = $(id); if (el) el.checked = !!val; };
    if (preset === 'burner') {
      setChk('piChkCarrier', true);
      setChk('piChkIgnorant', true);
      setChk('piChkDorks', true);
      setChk('piChkGeo', true);
      setChk('piChkReddit', false);
      setChk('piChkGithub', false);
      setChk('piChkHudsonRock', false);
      setChk('piChkReputation', true);
      setChk('piChkSpiderfoot', false);
      setChk('piChkSerpApi', false);
      toast('Armed Burner / VoIP Audit preset', 'success');
    } else if (preset === 'deep') {
      setChk('piChkCarrier', true);
      setChk('piChkIgnorant', true);
      setChk('piChkDorks', true);
      setChk('piChkGeo', true);
      setChk('piChkReddit', true);
      setChk('piChkGithub', true);
      setChk('piChkHudsonRock', true);
      setChk('piChkReputation', true);
      setChk('piChkSpiderfoot', true);
      setChk('piChkSerpApi', true);
      toast('Armed Full Max Recon preset (+SpiderFoot)', 'success');
    } else {
      setChk('piChkCarrier', true);
      setChk('piChkIgnorant', true);
      setChk('piChkDorks', true);
      setChk('piChkGeo', true);
      setChk('piChkReddit', true);
      setChk('piChkGithub', true);
      setChk('piChkHudsonRock', true);
      setChk('piChkReputation', true);
      setChk('piChkSpiderfoot', false);
      setChk('piChkSerpApi', false);
      toast('Armed Standard Silent Recon preset', 'success');
    }
  }

  function toggleIgnorantPlatform(plat) {
    if (_ignorantPlatforms.has(plat)) {
      if (_ignorantPlatforms.size > 1) _ignorantPlatforms.delete(plat);
    } else {
      _ignorantPlatforms.add(plat);
    }
    document.querySelectorAll('[data-ig-plat]').forEach(btn => {
      btn.classList.toggle('active', _ignorantPlatforms.has(btn.dataset.igPlat));
    });
    _updateCliPreview();
  }

  async function loadSkipPhoneBatch() {
    setPhoneMode('batch');
    toast('Loading active & forfeited bond phones…', 'info');
    try {
      const r = await fetch(`${API}/api/osint/phone/skip-batch?limit=20`, {
        headers: headers(),
        credentials: 'same-origin',
      });
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        toast(err.detail || `Failed to load skip phones (${r.status})`, 'error');
        return;
      }
      const data = await r.json();
      const items = data.items || [];
      if (!items.length) {
        toast('No active bond phone numbers found in database', 'info');
        return;
      }
      _rememberSkipPhones(items);
      const lines = items.map(it => `${it.phone}, ${it.label || 'Defendant'}${it.status ? ' [' + it.status + ']' : ''}${it.county ? ' · ' + it.county : ''}`);
      if ($('osintPhoneBatchInput')) $('osintPhoneBatchInput').value = lines.join('\n');
      toast(`Loaded ${items.length} prioritized skip / bond phone(s)`, 'success');
    } catch (e) {
      toast(`Error loading skip phones: ${e.message}`, 'error');
    }
  }

  function _phoneDigits(raw) {
    return String(raw || '').replace(/\D/g, '');
  }

  function _rememberSkipPhones(items) {
    _skipPhoneByDigits = new Map();
    for (const it of items || []) {
      const digits = _phoneDigits(it.phone);
      if (digits.length >= 7) _skipPhoneByDigits.set(digits, it);
    }
  }

  function _withSkipMeta(phone, label, fallbackSubjectId, fallbackSubjectType) {
    const known = _skipPhoneByDigits.get(_phoneDigits(phone)) || {};
    const subjectType = known.subject_type || known.role || fallbackSubjectType || null;
    const role = (subjectType === 'indemnitor' || subjectType === 'defendant') ? subjectType : null;
    return {
      phone,
      label: label || known.label || null,
      subject_id: fallbackSubjectId || known.subject_id || null,
      subject_type: role,
      role,
      county: known.county || null,
      status: known.status || null,
    };
  }

  function _parsePhoneBatchItems() {
    if (_phoneMode === 'single') {
      const phone = ($('osintPhoneSingleInput')?.value || '').trim();
      const label = ($('osintPhoneSingleLabel')?.value || '').trim();
      if (!phone) return [];
      return [_withSkipMeta(
        phone,
        label || _loadedSubject?.full_name || null,
        _loadedSubject?.subject_id || null,
        _loadedSubject?.subject_type || null,
      )];
    }
    const raw = ($('osintPhoneBatchInput')?.value || '').trim();
    if (!raw) return [];
    const items = [];
    for (const line of raw.split(/\r?\n/)) {
      const clean = line.trim();
      if (!clean || clean.startsWith('#')) continue;
      const parts = clean.split(',');
      const phone = (parts[0] || '').trim();
      const label = parts.slice(1).join(',').trim() || null;
      if (_phoneDigits(phone).length >= 7) {
        items.push(_withSkipMeta(phone, label));
      }
      if (items.length >= 25) break;
    }
    return items;
  }

  async function runPhoneSuite() {
    const items = _parsePhoneBatchItems();
    if (!items.length) {
      toast(_phoneMode === 'single' ? 'Enter a valid phone number first' : 'Enter or load at least one phone number', 'error');
      return;
    }

    const btn = $('osintPhoneRunBtn');
    const outBox = $('osintPhoneResults');
    const sumBar = $('osintPhoneSummaryBar');
    const mapCard = $('osintPhoneMapCard');

    if (btn) {
      btn.disabled = true;
      btn.textContent = `⟳ Scanning ${items.length} Phone${items.length > 1 ? 's' : ''}…`;
    }
    if (outBox) {
      outBox.innerHTML = `<div class="osint-empty" style="padding:36px 16px">
        <span class="osint-spinner" aria-hidden="true" style="width:24px;height:24px"></span>
        <div class="empty-text" style="margin-top:12px">Checking format, carrier, line type, and public footprint for ${items.length} number${items.length > 1 ? 's' : ''}. No call or text is sent.</div>
      </div>`;
    }

    const payload = {
      items,
      run_phone_intel: true,
      run_ignorant: !!$('piChkIgnorant')?.checked,
      ignorant_platforms: Array.from(_ignorantPlatforms),
      run_spiderfoot: !!$('piChkSpiderfoot')?.checked,
      spiderfoot_deep: _cliOptions.spiderfoot_profile === 'deep',
      phone_intel_options: {
        check_carrier_api: !!$('piChkCarrier')?.checked,
        check_reddit: !!$('piChkReddit')?.checked,
        check_github: !!$('piChkGithub')?.checked,
        check_hudsonrock: !!$('piChkHudsonRock')?.checked,
        check_reputation: !!$('piChkReputation')?.checked,
        check_serpapi: !!$('piChkSerpApi')?.checked,
        geocode_region: !!$('piChkGeo')?.checked,
        generate_dorks: !!$('piChkDorks')?.checked,
      },
    };

    try {
      const r = await fetch(`${API}/api/osint/phone/recon`, {
        method: 'POST',
        headers: headers(),
        credentials: 'same-origin',
        body: JSON.stringify(payload),
      });
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        if (outBox) outBox.innerHTML = `<div style="color:var(--osint-danger);padding:12px">❌ Phone recon failed: ${_esc(err.detail || r.statusText)}</div>`;
        return;
      }
      const data = await r.json();
      _phoneLastResults = data;
      _renderPhoneSuiteResults(data, sumBar, mapCard, outBox);
      const s = data.summary || {};
      toast(`Phone Intel complete: ${s.total || 0} checked · ${s.high_burner_risk || 0} VoIP/burner · ${s.silent_social_hits || 0} social hit(s)`, 'success');
    } catch (e) {
      if (outBox) outBox.innerHTML = `<div style="color:var(--osint-danger);padding:12px">❌ Network error: ${_esc(e.message)}</div>`;
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = '📞 Run Phone Intelligence';
      }
    }
  }

  function _renderPhoneMap(results) {
    const mapCard = $('osintPhoneMapCard');
    const mapEl = $('osintPhoneMap');
    if (!mapCard || !mapEl) return;

    const markers = [];
    for (const row of (results || [])) {
      for (const gp of (row.geo_points || [])) {
        if (gp && gp.latitude != null && gp.longitude != null) {
          markers.push({
            lat: Number(gp.latitude),
            lon: Number(gp.longitude),
            label: row.label || row.phone,
            phone: row.phone_intel?.metadata?.international || row.phone,
            carrier: row.phone_intel?.metadata?.carrier || 'Unknown / Ported',
            risk: row.burner_risk || 'low',
            place: gp.label || '',
          });
        }
      }
    }

    if (!markers.length || typeof window.L === 'undefined') {
      mapCard.style.display = 'none';
      return;
    }

    mapCard.style.display = 'block';
    if (!_phoneMap) {
      _phoneMap = window.L.map('osintPhoneMap', { zoomControl: true }).setView([markers[0].lat, markers[0].lon], 7);
      window.L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 18,
        attribution: '&copy; OpenStreetMap contributors',
      }).addTo(_phoneMap);
      _phoneMapLayer = window.L.layerGroup().addTo(_phoneMap);
    } else {
      _phoneMapLayer.clearLayers();
    }

    const bounds = [];
    markers.forEach(m => {
      if (!Number.isFinite(m.lat) || !Number.isFinite(m.lon)) return;
      const color = m.risk === 'high' ? '#f87171' : (m.risk === 'medium' ? '#fbbf24' : '#10b981');
      const marker = window.L.circleMarker([m.lat, m.lon], {
        radius: 9,
        color,
        fillColor: color,
        fillOpacity: 0.7,
        weight: 2,
      });
      marker.bindPopup(`<strong>${_esc(m.label)}</strong><br/>${_esc(m.phone)}<br/>Carrier: ${_esc(m.carrier)}<br/>Burner Risk: <strong>${_esc(m.risk.toUpperCase())}</strong><br/><small>${_esc(m.place)}</small>`);
      marker.addTo(_phoneMapLayer);
      bounds.push([m.lat, m.lon]);
    });

    setTimeout(() => {
      try {
        _phoneMap.invalidateSize();
        if (bounds.length === 1) _phoneMap.setView(bounds[0], 9);
        else if (bounds.length > 1) _phoneMap.fitBounds(bounds, { padding: [28, 28], maxZoom: 10 });
      } catch (_) {}
    }, 100);
  }

  function _renderPhoneSuiteResults(data, sumBar, mapCard, outBox) {
    const results = data?.results || [];
    const s = data?.summary || {};
    if (sumBar) {
      sumBar.style.display = 'block';
      const kpiEl = $('osintPhoneKpis');
      if (kpiEl) {
        kpiEl.innerHTML = `
          <div class="osint-kpi"><div class="kpi-value">${s.total || results.length}</div><div class="kpi-label">Phones Scanned</div></div>
          <div class="osint-kpi"><div class="kpi-value" style="color:${(s.high_burner_risk || 0) ? 'var(--osint-danger)' : 'var(--osint-accent)'}">${s.high_burner_risk || 0}</div><div class="kpi-label">VoIP / Burner Risk</div></div>
          <div class="osint-kpi"><div class="kpi-value" style="color:var(--osint-info)">${s.silent_social_hits || 0}</div><div class="kpi-label">Social Accounts</div></div>
          <div class="osint-kpi"><div class="kpi-value">${s.geo_points_count || 0}</div><div class="kpi-label">Mapped Regions</div></div>`;
      }
    }

    _renderPhoneMap(results);
    if (!outBox) return;

    const dorkCatLabels = {
      social: '👤 Social Media',
      people: '📋 People & Records',
      reputation: '🛡️ Reputation & Spam',
      disposable: '🔥 Burner / Temp SMS',
      web: '🌐 Web & Classifieds',
    };

    outBox.innerHTML = results.map(row => {
      const pi = row.phone_intel || {};
      const meta = pi.metadata || {};
      const checks = pi.checks || {};
      const risk = ['high', 'medium', 'low'].includes(row.burner_risk) ? row.burner_risk : 'low';
      const riskLabel = risk === 'high' ? '🚨 HIGH VOIP / BURNER RISK' : (risk === 'medium' ? '⚠️ MEDIUM RISK' : '✅ LOW BURNER RISK');
      const displayNum = meta.international || meta.e164 || row.phone;
      const igAccts = (row.ignorant && row.ignorant.accounts) || [];
      const reddit = checks.reddit || {};
      const github = checks.github || {};
      const hr = checks.hudsonrock || {};
      const rep = checks.reputation || {};
      const dorks = pi.dorks || {};

      const kvCards = [
        ['E.164 / Valid', `${meta.e164 || row.phone} · ${meta.valid ? 'Valid' : 'Check'}`],
        ['Line Type', (meta.line_type || 'unknown').replace(/_/g, ' ')],
        ['Carrier', meta.carrier || 'Unknown / Ported'],
        ['Area-Code Region', meta.location || meta.region_code || '—'],
        ['Timezone', (meta.timezones || []).join(', ') || '—'],
        ['Carrier Source', meta.carrier_provider || 'phonenumbers'],
        ['PhoneInfoga', (checks.phoneinfoga && checks.phoneinfoga.status) || 'not run'],
        ['Carrier agreement', (checks.phoneinfoga && checks.phoneinfoga.agreement) || '—'],
      ].map(([k, v]) => `<div class="osint-exif-kv"><div class="osint-exif-kv-label">${_esc(k)}</div><div class="osint-exif-kv-val">${_esc(String(v))}</div></div>`).join('');

      const igHtml = row.ignorant
        ? `<div class="osint-phone-source-box">
            <div class="osint-phone-source-head"><span>📱 Silent Social (Ignorant)</span><span>${igAccts.length} found</span></div>
            ${igAccts.length
              ? igAccts.map(a => `<div style="color:var(--osint-accent-bright)">✓ Registered on <strong>${_esc(a.platform)}</strong></div>`).join('')
              : `<div style="color:var(--osint-muted)">${_esc(row.ignorant.warning || row.ignorant.error || 'No silent registrations detected')}</div>`}
          </div>`
        : '';

      const hrHtml = checks.hudsonrock
        ? `<div class="osint-phone-source-box">
            <div class="osint-phone-source-head"><span>🕳️ Hudson Rock Infostealer</span><span>${hr.stealers || 0} hit(s)</span></div>
            ${hr.stealers
              ? `<div style="color:#fca5a5;font-weight:600">⚠️ Found in ${hr.stealers} infostealer log(s)</div>`
              : `<div style="color:var(--osint-muted)">${hr.status === 'no_hits' ? 'No infostealer exposure found' : _esc(hr.status || 'checked')}</div>`}
          </div>`
        : '';

      const repHtml = checks.reputation
        ? `<div class="osint-phone-source-box">
            <div class="osint-phone-source-head"><span>🛡️ Tellows / SpamCalls</span><span>${rep.tellows_score != null ? `Score ${rep.tellows_score}/9` : 'Links Ready'}</span></div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">
              ${rep.tellows_url ? `<a href="${_attr(rep.tellows_url)}" target="_blank" rel="noopener" class="osint-dork-pill">Tellows ↗</a>` : ''}
              ${rep.spamcalls_url ? `<a href="${_attr(rep.spamcalls_url)}" target="_blank" rel="noopener" class="osint-dork-pill">SpamCalls ↗</a>` : ''}
            </div>
          </div>`
        : '';

      const pinfo = checks.phoneinfoga || {};
      const piHtml = `<div class="osint-phone-source-box">
            <div class="osint-phone-source-head"><span>📡 PhoneInfoga footprint</span><span>${_esc(pinfo.status || 'unavailable')}</span></div>
            <div style="color:var(--osint-muted)">Carrier ${ _esc(pinfo.carrier || '—') } · line ${ _esc(pinfo.line_type || '—') } · ${pinfo.footprint_count || 0} footprint link(s) · ${pinfo.reputation_count || 0} reputation link(s)</div>
            <div class="osint-site-meta">${pinfo.agreement === 'conflict' ? 'Carrier disagrees with the offline parse. Both values are kept.' : 'Merged into this card. No call or text.'}</div>
          </div>`;

      const mentionsHtml = (checks.reddit || checks.github)
        ? `<div class="osint-phone-source-box">
            <div class="osint-phone-source-head"><span>🔍 Public Mentions</span><span>${(reddit.hits?.length || 0) + (github.hits?.length || 0)} hit(s)</span></div>
            ${[...(reddit.hits || []).map(h => `<div><a href="${_attr(h.url)}" target="_blank" rel="noopener" style="color:#7dd3fc">Reddit: ${_esc(h.title)}</a></div>`),
               ...(github.hits || []).map(h => `<div><a href="${_attr(h.url)}" target="_blank" rel="noopener" style="color:#7dd3fc">GitHub (${_esc(h.repo)}): ${_esc(h.title)}</a></div>`)].join('')
              || `<div style="color:var(--osint-muted)">Reddit: ${_esc(reddit.status || 'off')} · GitHub: ${_esc(github.status || 'off')}</div>`}
          </div>`
        : '';

      const dorkBlocks = Object.keys(dorks).length
        ? `<details class="osint-cli-drawer" ${results.length === 1 ? 'open' : ''}>
            <summary>🔎 1-Click Categorized Search Dorks (${Object.values(dorks).reduce((a, b) => a + b.length, 0)} links)</summary>
            <div class="osint-dork-grid" style="margin-top:10px">
              ${Object.entries(dorks).map(([cat, links]) => `
                <div class="osint-dork-cat">
                  <div class="osint-dork-cat-title">${dorkCatLabels[cat] || _esc(cat)}</div>
                  <div class="osint-dork-links">
                    ${links.map(l => `<a href="${_attr(l.url)}" target="_blank" rel="noopener" class="osint-dork-pill" title="${_attr(l.engine)}">${_esc(l.label)} ↗</a>`).join('')}
                  </div>
                </div>`).join('')}
            </div>
          </details>`
        : '';

      const riskReasonsHtml = (pi.risk_reasons || []).length
        ? `<div style="font-size:0.7rem;color:${risk === 'high' ? '#fca5a5' : 'var(--osint-warning)'}">• ${(pi.risk_reasons || []).map(r => _esc(r)).join(' · ')}</div>`
        : '';

      return `<div class="osint-phone-result-card risk-${_esc(risk)}">
        <div class="osint-phone-result-head">
          <div>
            <div style="font-size:0.92rem;font-weight:700;color:var(--osint-text)">📞 ${_esc(displayNum)}${row.label ? ` <span style="color:var(--osint-muted);font-weight:500">· ${_esc(row.label)}</span>` : ''}</div>
            ${riskReasonsHtml}
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <span class="osint-burner-badge ${_esc(risk)}">${riskLabel}</span>
            <button type="button" class="dossier-act-btn" data-osint-act="pivot" data-osint-kind="phone" data-osint-value="${_attr(meta.e164 || row.phone)}">🔄 Full Skip-Trace</button>
            <button type="button" class="dossier-act-btn" data-osint-act="trape-phone" data-osint-kind="${_attr(row.subject_type || row.role || '')}" data-osint-value="${_attr(meta.e164 || row.phone)}" data-osint-extra="${_attr(row.label || '')}">📍 Location Lure</button>
          </div>
        </div>
        <div class="osint-exif-summary-grid">${kvCards}</div>
        <div class="osint-phone-mentions-grid">${piHtml}${igHtml}${hrHtml}${repHtml}${mentionsHtml}</div>
        ${dorkBlocks}
      </div>`;
    }).join('');
  }

  function sendPhoneToTrape(phone, label) {
    if ($('trapeSubjectPhone')) $('trapeSubjectPhone').value = phone || '';
    if ($('trapeSubjectId') && label) $('trapeSubjectId').value = label;
    switchSubtab('trape');
    toast(`Loaded ${phone} into Trape Location Lure`, 'success');
  }

  function exportPhoneResultsJSON() {
    if (!_phoneLastResults) { toast('Run a phone recon scan first', 'error'); return; }
    const jsonText = JSON.stringify(_phoneLastResults, null, 2);
    const blob = new Blob([(window.slRedactKeys ? window.slRedactKeys(jsonText) : jsonText)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `shamrock_phone_intel_${Date.now()}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  }

  function exportPhoneResultsCSV() {
    if (!_phoneLastResults?.results?.length) { toast('Run a phone recon scan first', 'error'); return; }
    const escCsv = (v) => {
      let s = String(v ?? '').replace(/\r?\n/g, ' ');
      if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
      return '"' + s.replace(/"/g, '""') + '"';
    };
    const header = ['Label', 'Phone_E164', 'Valid', 'Line_Type', 'Carrier', 'Region', 'Burner_Risk', 'Silent_Social_Platforms', 'HudsonRock_Stealers', 'Tellows_Score'];
    const rows = _phoneLastResults.results.map(r => {
      const m = r.phone_intel?.metadata || {};
      const c = r.phone_intel?.checks || {};
      const socials = ((r.ignorant?.accounts) || []).map(a => a.platform).join('; ');
      return [
        r.label || '', m.e164 || r.phone, m.valid ? 'true' : 'false', m.line_type || '',
        m.carrier || '', m.location || m.region_code || '', r.burner_risk || '',
        socials, c.hudsonrock?.stealers || 0, c.reputation?.tellows_score ?? '',
      ].map(escCsv).join(',');
    });
    const csv = [header.join(','), ...rows].join('\n');
    const blob = new Blob([(window.slRedactKeys ? window.slRedactKeys(csv) : csv)], { type: 'text/csv;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `shamrock_phone_intel_${Date.now()}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  }

  function _scanSightings(scan) {
    const rows = Array.isArray(scan.sightings) && scan.sightings.length
      ? scan.sightings
      : (scan.geo_points || []);
    return rows.map(pt => ({
      ...pt,
      subject_type: pt.subject_type || scan.subject_type || '',
      subject_id: pt.subject_id || scan.subject_id || '',
      subject: scan.full_name || scan.subject_id || 'Scan',
      scanId: scan._id,
      source: pt.source || 'exiftool',
      kind: pt.kind || (pt.source === 'phone_intel' ? 'area_code' : (pt.source === 'exiftool' ? 'photo_gps' : 'post')),
      confidence: pt.confidence || (pt.source === 'exiftool' ? 'high' : (pt.source === 'phone_intel' ? 'low' : 'medium')),
      confidence_score: pt.confidence_score || (pt.source === 'exiftool' ? 90 : (pt.source === 'phone_intel' ? 25 : 55)),
    }));
  }

  function _sightingFilters() {
    return {
      source: $('osintSightSource')?.value || 'all',
      from: $('osintSightFrom')?.value || '',
      to: $('osintSightTo')?.value || '',
      includeArea: !!$('osintSightArea')?.checked,
    };
  }

  function _filterSightings(rows) {
    const f = _sightingFilters();
    const loadedType = $('osintSubjectType')?.value || '';
    const loadedId = ($('osintSubjectId')?.value || '').trim();
    return rows.filter(pt => {
      if (loadedId && String(pt.subject_id || '') && String(pt.subject_id) !== loadedId) return false;
      if (loadedId && loadedType && pt.subject_type && pt.subject_type !== loadedType) return false;
      if (pt.kind === 'area_code' && !f.includeArea) return false;
      if (f.source !== 'all' && String(pt.source || '') !== f.source) return false;
      const observed = _observedDay(pt.observed_at);
      if ((f.from || f.to) && !observed) return false;
      if (f.from && observed && observed < f.from) return false;
      if (f.to && observed && observed > f.to) return false;
      return true;
    });
  }

  function applySightingsFilter() {
    _renderSightingsBoard();
    if (_activeTab === 'sightings' && _activeScan) _renderDetail();
  }

  function _plotCoords(pt) {
    if (!pt || pt.plotted === false || pt.kind === 'address') return null;
    const rawLat = pt.latitude;
    const rawLon = pt.longitude;
    if (rawLat === null || rawLat === undefined || rawLat === '') return null;
    if (rawLon === null || rawLon === undefined || rawLon === '') return null;
    const lat = Number(rawLat);
    const lon = Number(rawLon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
    if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
    return { lat, lon };
  }

  function _observedDay(value) {
    let text = String(value || '').trim();
    if (text.length >= 10 && text[4] === ':' && text[7] === ':') {
      text = text.slice(0, 4) + '-' + text.slice(5, 7) + '-' + text.slice(8);
    }
    return text.slice(0, 10);
  }

  function _sightingCard(pt) {
    const coordsPair = _plotCoords(pt);
    const lat = coordsPair ? coordsPair.lat : NaN;
    const lon = coordsPair ? coordsPair.lon : NaN;
    const plotted = !!coordsPair;
    const coords = plotted ? `${lat.toFixed(5)}, ${lon.toFixed(5)}` : 'No coordinates';
    const observedDay = _observedDay(pt.observed_at);
    const when = observedDay.length === 10 ? observedDay : 'Time unknown';
    const who = `${pt.subject_type || 'subject'} ${pt.subject_id || ''}`.trim();
    const mapUrl = plotted
      ? `https://www.google.com/maps?q=${encodeURIComponent(`${lat},${lon}`)}`
      : (pt.label ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(pt.label)}` : '');
    return `<div class="osint-exif-gps-card">
      <div style="min-width:0;flex:1">
        <div class="osint-sight-title">${_esc(pt.label || coords)} <span class="osint-status-pill">${_esc(pt.confidence || 'unknown')}</span></div>
        <div class="osint-site-meta">${_esc(coords)} · ${_esc(pt.source || 'unknown')} · ${_esc(pt.kind || 'point')} · ${_esc(when)}</div>
        <div class="osint-site-meta">${_esc(who)}${pt.context ? ' · ' + _esc(pt.context) : ''}</div>
      </div>
      <div class="acct-actions">
        ${mapUrl ? `<a href="${_attr(mapUrl)}" target="_blank" rel="noopener" class="dossier-act-btn">Map</a>` : ''}
        ${pt.scanId ? `<button type="button" class="dossier-act-btn" data-osint-act="open-scan" data-osint-value="${_attr(pt.scanId)}">Open scan</button>` : ''}
      </div>
    </div>`;
  }

  function _mountLeaflet(elementId, points) {
    if (typeof window.L === 'undefined') return null;
    const el = $(elementId);
    if (!el) return null;
    const plotted = points.map(pt => ({ pt, coords: _plotCoords(pt) })).filter(row => row.coords);
    if (!plotted.length) {
      el.innerHTML = '<div class="osint-empty"><div class="empty-text">No coordinates to plot for this filter. Address-only leads stay in the list.</div></div>';
      return null;
    }
    const map = window.L.map(elementId, { zoomControl: true }).setView([plotted[0].coords.lat, plotted[0].coords.lon], 8);
    window.L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 18,
      attribution: '&copy; OpenStreetMap',
    }).addTo(map);
    const bounds = [];
    plotted.forEach(({ pt, coords }) => {
      const lat = coords.lat;
      const lon = coords.lon;
      const color = pt.confidence === 'high' ? '#34d399' : (pt.confidence === 'low' ? '#fbbf24' : '#60a5fa');
      const marker = window.L.circleMarker([lat, lon], {
        radius: 8, color, weight: 2, fillColor: color, fillOpacity: 0.85,
      }).addTo(map);
      marker.bindPopup(
        `<strong>${_esc(pt.label || 'Sighting')}</strong><br>${_esc(pt.source || '')} · ${_esc(pt.kind || '')}<br>${_esc(String(pt.observed_at || 'time unknown'))}<br>Confidence ${_esc(String(pt.confidence || ''))}`
      );
      bounds.push([lat, lon]);
    });
    if (bounds.length > 1) map.fitBounds(bounds, { padding: [24, 24] });
    setTimeout(() => { try { map.invalidateSize(); } catch (_) {} }, 80);
    return map;
  }

  function _renderSightingsBoard() {
    const container = $('osintGeoPointsList');
    const points = _filterSightings((_scans || []).flatMap(_scanSightings));
    if (_sightingsMap) {
      try { _sightingsMap.remove(); } catch (_) {}
      _sightingsMap = null;
    }
    const mapEl = $('osintSightingsMap');
    if (mapEl) mapEl.innerHTML = '';
    if (!points.length) {
      if (container) {
        container.innerHTML = `<div class="osint-empty"><div class="empty-icon">📍</div><div class="empty-text">No sightings for this subject and filter. Upload a GPS-tagged photo or run a sweep that returns coordinates.</div></div>`;
      }
      return;
    }
    if (container) {
      container.innerHTML = points.map(_sightingCard).join('');
    }
    _sightingsMap = _mountLeaflet('osintSightingsMap', points);
  }

  function _renderSightingsDetail(scan) {
    const points = _filterSightings(_scanSightings(scan));
    const note = `<p class="osint-unverified-note">Unverified location leads for this ${ _esc(scan.subject_type || 'subject') }. They are not attached to the other party on the bond.</p>`;
    if (!points.length) {
      return note + `<div class="osint-empty"><div class="empty-text">This scan has no sightings for the current filter.</div></div><div id="osintDetailSightingsMap" class="osint-sightings-map"></div>`;
    }
    return note + `<div id="osintDetailSightingsMap" class="osint-sightings-map"></div><div class="osint-sightings-list">${points.map(_sightingCard).join('')}</div>`;
  }

  function _mountDetailSightingsMap() {
    if (_activeTab !== 'sightings' || !_activeScan) return;
    const points = _filterSightings(_scanSightings(_activeScan));
    _mountLeaflet('osintDetailSightingsMap', points);
  }

  function _renderGeoPointsList() {
    _renderSightingsBoard();
  }

  // ── Structured EXIF Report Renderer ───────────────────────────────
  function _renderExifResultHtml(scan, { includeRawDetails = true } = {}) {
    const tr = scan?.tool_results?.exiftool || {};
    const meta = tr.metadata || {};
    const gps = tr.gps || (scan?.geo_points?.[0] ? {
      latitude: scan.geo_points[0].latitude,
      longitude: scan.geo_points[0].longitude,
    } : null);
    const address = tr.address || scan?.geo_points?.[0]?.label || null;
    const exifTags = tr.exif || {};
    const tagEntries = Object.entries(exifTags).filter(([, v]) => v !== null && v !== undefined && v !== '');
    const errMsg = tr.error || scan?.progress?.exiftool?.error || scan?.error;

    if (scan?.status === 'failed' || tr.ok === false) {
      const rawBlock = includeRawDetails
        ? `<details class="osint-exif-raw-details"><summary>View raw diagnostic JSON</summary><pre>${_esc(JSON.stringify(scan, null, 2))}</pre></details>`
        : '';
      return `<div class="osint-exif-report">
        <div style="color:var(--osint-danger);font-weight:600">❌ ExifTool Error: ${_esc(errMsg || 'Analysis failed')}</div>
        ${rawBlock}
      </div>`;
    }

    const fileName = tr.file_name || meta.file_name || scan?.scan_params?.image_filename || scan?.scan_params?.image_url || 'Analyzed Image';
    const camera = [meta.make, meta.model].filter(Boolean).join(' ') || '—';
    const dims = (meta.image_width && meta.image_height)
      ? `${meta.image_width} × ${meta.image_height}${meta.megapixels ? ` (${meta.megapixels} MP)` : ''}`
      : '—';

    let gpsHtml = '';
    if (gps && gps.latitude != null && gps.longitude != null) {
      const lat = Number(gps.latitude);
      const lon = Number(gps.longitude);
      const coords = (Number.isFinite(lat) && Number.isFinite(lon))
        ? `${lat.toFixed(6)}, ${lon.toFixed(6)}`
        : `${gps.latitude}, ${gps.longitude}`;
      const mapUrl = `https://www.google.com/maps?q=${encodeURIComponent(`${gps.latitude},${gps.longitude}`)}`;
      gpsHtml = `<div class="osint-exif-gps-card">
        <div>
          <div style="font-size:0.74rem;font-weight:700;color:var(--osint-accent)">📍 GPS Coordinates Found: ${_esc(coords)}</div>
          ${address ? `<div style="font-size:0.72rem;color:var(--osint-text);margin-top:2px">${_esc(address)}</div>` : ''}
          ${gps.altitude != null ? `<div style="font-size:0.66rem;color:var(--osint-muted);margin-top:2px">Altitude: ${_esc(String(gps.altitude))}</div>` : ''}
        </div>
        <a href="${mapUrl}" target="_blank" rel="noopener" class="dossier-act-btn">🗺️ Open in Maps</a>
      </div>`;
    } else {
      gpsHtml = `<div class="osint-exif-gps-card no-gps">
        <div style="font-size:0.72rem;color:var(--osint-warning)">📍 No embedded GPS coordinates found (social apps and screenshots often strip GPS EXIF).</div>
      </div>`;
    }

    const summaryItems = [
      ['Camera / Device', camera],
      ['Lens', meta.lens_model || '—'],
      ['Captured', meta.create_date || '—'],
      ['Modified', meta.modify_date || '—'],
      ['Software / App', meta.software || '—'],
      ['Format / Size', [meta.file_type || meta.mime_type, meta.file_size].filter(Boolean).join(' · ') || '—'],
      ['Dimensions', dims],
      ['Author / Artist', meta.artist || meta.copyright || '—'],
    ];

    const summaryGrid = `<div class="osint-exif-summary-grid">${summaryItems.map(([k, v]) => `
      <div class="osint-exif-kv">
        <div class="osint-exif-kv-label">${_esc(k)}</div>
        <div class="osint-exif-kv-val">${_esc(String(v))}</div>
      </div>`).join('')}</div>`;

    let tagsHtml = '';
    if (tagEntries.length) {
      tagsHtml = `<div style="font-size:0.7rem;font-weight:600;color:var(--osint-muted)">Extracted EXIF Tags (${tagEntries.length})</div>
        <div class="osint-exif-tags-wrap">
          <table class="osint-exif-tags-table">
            <tbody>
              ${tagEntries.map(([k, v]) => `<tr><th>${_esc(k)}</th><td>${_esc(typeof v === 'object' ? JSON.stringify(v) : String(v))}</td></tr>`).join('')}
            </tbody>
          </table>
        </div>`;
    } else if ((scan?.entities || []).length) {
      tagsHtml = `<div class="osint-exif-tags-wrap">
        <table class="osint-exif-tags-table">
          <tbody>
            ${scan.entities.map(e => `<tr><th>${_esc(e.module || e.type)}</th><td>${_esc(e.value)}${e.context ? ' · ' + _esc(e.context) : ''}</td></tr>`).join('')}
          </tbody>
        </table>
      </div>`;
    }

    const rawDetails = includeRawDetails
      ? `<details class="osint-exif-raw-details"><summary>View raw diagnostic JSON</summary><pre>${_esc(JSON.stringify(scan, null, 2))}</pre></details>`
      : '';

    return `<div class="osint-exif-report">
      <div class="osint-exif-header">
        <div class="osint-exif-title">🔍 ExifTool Analysis — ${_esc(fileName)}</div>
        <span class="osint-exif-badge">${tagEntries.length} tags · ${scan?.total_entities || 0} findings</span>
      </div>
      ${gpsHtml}
      ${summaryGrid}
      ${tagsHtml}
      ${rawDetails}
    </div>`;
  }

  // ── Human-Readable Single-Package Result Renderer ──────────────────
  function _renderQuickTestSummaryHtml(engine, scan) {
    const accounts = scan?.accounts || [];
    const entities = scan?.entities || [];
    const geoPts = scan?.geo_points || [];
    const prog = scan?.progress?.[engine] || {};
    const errMsg = prog.error || scan?.error;
    const warnMsg = prog.warning;
    const status = scan?.status || 'completed';

    let html = `<div class="osint-exif-report">
      <div class="osint-exif-header">
        <div class="osint-exif-title">⚡ ${_esc(engine.toUpperCase())} Results — <span class="report-status ${_esc(status)}">${_esc(status)}</span></div>
        <span class="osint-exif-badge">${accounts.length} accounts · ${entities.length} entities${geoPts.length ? ` · ${geoPts.length} GPS` : ''}</span>
      </div>`;

    if (errMsg) {
      html += `<div style="padding:9px 12px;border-radius:8px;background:rgba(248,113,113,0.12);border:1px solid rgba(248,113,113,0.35);color:#fca5a5;font-size:0.74rem">❌ ${_esc(errMsg)}</div>`;
    } else if (warnMsg) {
      html += `<div style="padding:8px 12px;border-radius:8px;background:rgba(251,191,36,0.1);border:1px solid rgba(251,191,36,0.3);color:#fde68a;font-size:0.72rem">⚠️ ${_esc(warnMsg)}</div>`;
    }

    if (accounts.length) {
      html += `<div class="osint-accounts-grid" style="max-height:260px">${accounts.slice(0, 40).map(a => `
        <div class="osint-account-card">
          <div class="acct-icon">${_platformIcon(a.platform)}</div>
          <div class="acct-info">
            <div class="acct-platform">${_esc(a.platform)}</div>
            <div class="acct-url" title="${_esc(a.url || '')}">${_esc(a.url || a.username || '')}</div>
          </div>
          <div class="acct-actions">
            ${a.username ? `<button type="button" data-osint-act="pivot" data-osint-kind="username" data-osint-value="${_attr(a.username)}" title="Pivot into Skip-Trace Studio">🔄</button>` : ''}
            ${/^https?:\/\//i.test(a.url || '') ? `<button type="button" data-osint-act="open-url" data-osint-value="${_attr(a.url)}" title="Open link">↗</button>` : ''}
          </div>
        </div>`).join('')}</div>`;
    }

    if (entities.length) {
      html += `<div class="osint-entity-list">${entities.slice(0, 25).map(e => {
        const t = String(e.type || '').toLowerCase();
        let act = '';
        if (t === 'email' || t === 'phone') {
          act = `<button type="button" class="dossier-act-btn" data-osint-act="pivot" data-osint-kind="${_attr(t)}" data-osint-value="${_attr(e.value)}">🔄 Pivot</button>`;
        } else if (t === 'location' || t === 'address') {
          act = `<a href="https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(e.value || '')}" target="_blank" rel="noopener" class="dossier-act-btn">🗺️ Map</a>`;
        }
        return `<div class="osint-entity-row">
          <span class="entity-type">${_esc(e.module || e.type)}</span>
          <span class="entity-value">${_esc(e.value)}${e.context ? ' · ' + _esc(e.context) : ''}</span>
          ${act}
        </div>`;
      }).join('')}</div>`;
    }

    if (!accounts.length && !entities.length && !errMsg) {
      html += `<div style="font-size:0.74rem;color:var(--osint-muted);padding:6px 0">No matching accounts or entities found for this clue.</div>`;
    }

    html += `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
      ${scan?._id ? `<button type="button" class="dossier-act-btn" data-osint-act="open-scan" data-osint-value="${_attr(scan._id)}">📋 Open Full Case Dossier</button>` : ''}
    </div>
    <details class="osint-exif-raw-details"><summary>View raw JSON response</summary><pre>${_esc(JSON.stringify(scan, null, 2))}</pre></details>
    </div>`;
    return html;
  }

  // ── Single-Engine Test Tool ────────────────────────────────────────
  async function runSingleEngineTest() {
    const engine = $('osintTestEngineSelect')?.value || 'tookie';
    const target = ($('osintTestTargetInput')?.value || '').trim();
    const box = $('osintTestResultBox');
    const runBtn = $('osintTestRunBtn');
    const useUploadedImage = engine === 'exiftool' && !!_testImageFile;

    if (!useUploadedImage && !target) {
      toast(
        engine === 'exiftool'
          ? 'Please upload an image file or enter an image HTTP/HTTPS URL for ExifTool'
          : 'Please enter a target username, phone number, email, or plate',
        'error'
      );
      return;
    }
    if (engine === 'exiftool' && !useUploadedImage && !/^https?:\/\//i.test(target)) {
      toast('Enter a valid http(s):// image URL or upload an image file below', 'error');
      return;
    }

    if (box) {
      box.style.display = 'block';
      box.innerHTML = `<div style="display:flex;align-items:center;gap:10px;font-size:0.78rem;color:var(--osint-text)">
        <span class="osint-spinner" aria-hidden="true"></span>
        <span>${useUploadedImage
          ? `Uploading ${_esc(_testImageFile.name)} (${_formatBytes(_testImageFile.size)}) and running ExifTool…`
          : `Running ${_esc(engine)} on ${_esc(target)}…`}</span>
      </div>`;
    }
    if (runBtn) runBtn.disabled = true;

    try {
      let r;
      if (useUploadedImage) {
        const fd = new FormData();
        fd.append('file', _testImageFile);
        fd.append('subject_type', 'defendant');
        fd.append('subject_id', 'test_' + Date.now());
        fd.append('full_name', `EXIF: ${_testImageFile.name}`);
        fd.append('engines', 'exiftool');
        fd.append('deep_scan', 'false');
        fd.append('cli_options_json', JSON.stringify(_buildCliOptionsPayload()));
        fd.append('notes', `Diagnostic ExifTool upload (${_testImageFile.name})`);

        r = await fetch(`${API}/api/osint/scan/upload`, {
          method: 'POST',
          headers: authHeaders(),
          credentials: 'same-origin',
          body: fd,
        });
      } else {
        const isEmail = target.includes('@') && !target.startsWith('http');
        const isPhone = !isEmail && target.replace(/\D/g, '').length >= 10;
        const isUrl = target.startsWith('http://') || target.startsWith('https://');
        const isPlate = engine === 'hibf' || (!isEmail && !isPhone && !isUrl && /^[A-Za-z0-9-]{2,8}$/.test(target) && /[0-9]/.test(target));
        const topSitesRaw = $('osintTopSites')?.value || '';
        const topSites = topSitesRaw ? parseInt(topSitesRaw, 10) : null;

        const payload = {
          subject_type: 'defendant',
          subject_id: 'test_' + Date.now(),
          full_name: _loadedSubject?.full_name || target,
          usernames: (!isPhone && !isUrl && !isEmail && !isPlate) ? [target] : null,
          phone: (isPhone || engine === 'ignorant' || engine === 'phone_intel') ? target : null,
          email: (isEmail || engine === 'holehe' || engine === 'ghunt' || engine === 'h8mail') ? target : null,
          image_url: (isUrl || engine === 'exiftool') ? target : null,
          license_plate: (isPlate || engine === 'hibf') ? target : null,
          engines: [engine],
          deep_scan: false,
          top_sites: topSites,
          cli_options: _buildCliOptionsPayload(),
          notes: `Single-package run (${engine})`,
        };

        r = await fetch(`${API}/api/osint/scan`, {
          method: 'POST',
          headers: headers(),
          credentials: 'same-origin',
          body: JSON.stringify(payload),
        });
      }

      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        if (box) box.innerHTML = `<div style="color:var(--osint-danger)">❌ Error starting package: ${_esc(err.detail || r.statusText)}</div>`;
        if (runBtn) runBtn.disabled = false;
        return;
      }

      const data = await r.json();
      const scanId = data.scan_id;

      if (box) {
        box.innerHTML = `<div style="display:flex;align-items:center;gap:10px;font-size:0.78rem;color:var(--osint-text)">
          <span class="osint-spinner" aria-hidden="true"></span>
          <span>Package launched (<code>${_esc(scanId)}</code>). Gathering intelligence from worker…</span>
        </div>`;
      }

      // Poll until complete
      if (_testPollTimer) { clearInterval(_testPollTimer); _testPollTimer = null; }
      let attempts = 0;
      _testPollTimer = setInterval(async () => {
        attempts++;
        try {
          const res = await fetch(`${API}/api/osint/scan/${scanId}`, { headers: headers(), credentials: 'same-origin' });
          if (!res.ok) return;
          const scan = await res.json();
          const done = ['completed', 'failed', 'partial'].includes(scan.status);
          if (done || attempts >= 24) {
            clearInterval(_testPollTimer);
            _testPollTimer = null;
            if (runBtn) runBtn.disabled = false;
            if (box) {
              if (!done) {
                box.innerHTML = `<div style="color:var(--osint-warning);font-size:0.76rem">⏳ Scan <code>${_esc(scanId)}</code> is still running (${_esc(scan.status)}). <button type="button" class="dossier-act-btn" data-osint-act="open-scan" data-osint-value="${_attr(scanId)}">Open in Dossier</button></div>`;
              } else if (engine === 'exiftool') {
                box.innerHTML = _renderExifResultHtml(scan, { includeRawDetails: true });
              } else {
                box.innerHTML = _renderQuickTestSummaryHtml(engine, scan);
              }
            }
            if (done && engine === 'exiftool') {
              const tags = scan?.tool_results?.exiftool?.tag_count || 0;
              toast(`ExifTool analysis complete (${tags} EXIF tags extracted)`, scan.status === 'failed' ? 'error' : 'success');
              load();
            } else if (done) {
              toast(`${engine} complete (${scan.total_accounts || 0} accounts, ${scan.total_entities || 0} entities)`, scan.status === 'failed' ? 'error' : 'success');
              load();
            }
          } else if (box) {
            box.innerHTML = `<div style="display:flex;align-items:center;gap:10px;font-size:0.78rem;color:var(--osint-text)">
              <span class="osint-spinner" aria-hidden="true"></span>
              <span>Running <strong>${_esc(engine)}</strong> (${_esc(scan.status)})… check ${attempts}/24</span>
            </div>`;
          }
        } catch (e) {
          clearInterval(_testPollTimer);
          _testPollTimer = null;
          if (runBtn) runBtn.disabled = false;
          if (box) box.innerHTML = `<div style="color:var(--osint-danger)">❌ Error polling scan: ${_esc(e.message)}</div>`;
        }
      }, 2500);

    } catch (e) {
      if (runBtn) runBtn.disabled = false;
      if (box) box.innerHTML = `<div style="color:var(--osint-danger)">❌ Network error: ${_esc(e.message)}</div>`;
    }
  }

  // ── Image EXIF Analyzer ────────────────────────────────────────────
  async function analyzeExifUrl() {
    const url = ($('osintExifUrlInput')?.value || '').trim();
    const box = $('osintExifOutput');
    const btn = $('osintExifAnalyzeBtn');
    const useUploadedImage = !!_exifImageFile;

    if (!useUploadedImage && (!url || !/^https?:\/\//i.test(url))) {
      toast('Please upload an image file or enter a valid HTTP/HTTPS image URL', 'error');
      return;
    }

    if (box) {
      box.style.display = 'block';
      box.innerHTML = `<div style="font-size:0.75rem;color:var(--osint-muted)">⏳ ${useUploadedImage ? `Uploading ${_esc(_exifImageFile.name)} and analyzing` : 'Analyzing'} EXIF metadata via ExifTool...</div>`;
    }
    if (btn) btn.disabled = true;

    try {
      let r;
      if (useUploadedImage) {
        const fd = new FormData();
        fd.append('file', _exifImageFile);
        fd.append('subject_type', 'defendant');
        fd.append('subject_id', 'exif_' + Date.now());
        fd.append('full_name', `EXIF: ${_exifImageFile.name}`);
        fd.append('engines', 'exiftool');
        fd.append('notes', `Geo/EXIF upload (${_exifImageFile.name})`);

        r = await fetch(`${API}/api/osint/scan/upload`, {
          method: 'POST',
          headers: authHeaders(),
          credentials: 'same-origin',
          body: fd,
        });
      } else {
        const payload = {
          subject_type: 'defendant',
          subject_id: 'exif_' + Date.now(),
          image_url: url,
          engines: ['exiftool'],
          notes: 'Geo/EXIF URL analysis',
        };

        r = await fetch(`${API}/api/osint/scan`, {
          method: 'POST',
          headers: headers(),
          credentials: 'same-origin',
          body: JSON.stringify(payload),
        });
      }

      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        if (btn) btn.disabled = false;
        if (box) box.innerHTML = `<div style="color:var(--osint-danger)">EXIF analysis request failed: ${_esc(err.detail || r.statusText)}</div>`;
        return;
      }

      const data = await r.json();
      const scanId = data.scan_id;

      if (_exifPollTimer) { clearInterval(_exifPollTimer); _exifPollTimer = null; }
      let attempts = 0;
      _exifPollTimer = setInterval(async () => {
        attempts++;
        try {
          const res = await fetch(`${API}/api/osint/scan/${scanId}`, { headers: headers(), credentials: 'same-origin' });
          if (!res.ok) return;
          const scan = await res.json();
          const done = ['completed', 'failed', 'partial'].includes(scan.status);
          if (done || attempts >= 20) {
            clearInterval(_exifPollTimer);
            _exifPollTimer = null;
            if (btn) btn.disabled = false;
            if (box) {
              box.innerHTML = done
                ? _renderExifResultHtml(scan, { includeRawDetails: true })
                : `<div style="font-size:0.74rem;color:var(--osint-warning)">⏳ EXIF scan ${_esc(scanId)} is still running on the worker. Check Scan History shortly.</div>`;
            }
            load();
          }
        } catch (e) {
          clearInterval(_exifPollTimer);
          _exifPollTimer = null;
          if (btn) btn.disabled = false;
          if (box) box.innerHTML = `<div style="color:var(--osint-danger)">Error polling EXIF scan: ${_esc(e.message)}</div>`;
        }
      }, 2000);
    } catch (e) {
      if (btn) btn.disabled = false;
      if (box) box.innerHTML = `<div style="color:var(--osint-danger)">Network error: ${_esc(e.message)}</div>`;
    }
  }

  // ── Trape Session Helpers & 1-Click iMessage Dispatch ─────────────
  function onTrapeLureTemplateChange() {
    const sel = $('trapeLureTemplateSelect')?.value;
    const customRow = $('trapeCustomUrlRow');
    const urlInput = $('trapeLureUrl');

    if (sel === 'custom') {
      if (customRow) customRow.style.display = 'block';
    } else {
      if (customRow) customRow.style.display = 'none';
      if (urlInput && sel) urlInput.value = sel;
    }
  }

  async function createTrapeSession(sendIMessage = false) {
    const subjectId = ($('trapeSubjectId')?.value || '').trim();
    const subjectType = $('trapeSubjectType')?.value || 'defendant';
    const selTemplate = $('trapeLureTemplateSelect')?.value;
    const lureUrl = (selTemplate === 'custom' ? $('trapeLureUrl')?.value : selTemplate) || 'https://www.shamrockbailbonds.biz/portal-defendant';
    const phone = ($('trapeSubjectPhone')?.value || '').trim();

    if (!subjectId) {
      toast('Subject Name / ID required for Trape tracking session', 'error');
      return;
    }

    if (sendIMessage && !phone) {
      toast('Subject Phone Number required to dispatch via iMessage', 'error');
      return;
    }

    try {
      const r = await fetch(`${API}/api/osint/trape/session`, {
        method: 'POST',
        headers: headers(),
        credentials: 'same-origin',
        body: JSON.stringify({
          subject_type: subjectType,
          subject_id: subjectId,
          lure_url: lureUrl,
          notes: phone ? `Target Phone: ${phone}` : null,
        }),
      });

      if (!r.ok) {
        toast('Trape session creation failed', 'error');
        return;
      }

      const session = await r.json();
      const trackUrl = session.tracking_url || `${window.location.origin}/track/${session.session_id}`;
      toast(`✅ Trape lure link generated!`, 'success');

      if (sendIMessage && phone) {
        await sendTrapeViaIMessage(phone, trackUrl, lureUrl);
      }

      _loadTrapeSessions();
    } catch (e) {
      toast(`Error: ${e.message}`, 'error');
    }
  }

  async function sendTrapeViaIMessage(phone, trackingUrl, lureUrl = '') {
    const cleanPhone = (phone || '').trim();
    if (!cleanPhone) {
      toast('Phone number required for iMessage dispatch', 'error');
      return;
    }

    let defaultMsg = `Shamrock Bail Bonds Notice: Please verify your scheduled appearance status and case records at: ${trackingUrl}`;
    if (lureUrl.includes('paperwork.shamrockbailbonds.biz') || lureUrl.includes('client-portal')) {
      defaultMsg = `Shamrock Bail Bonds Portal: Please complete your required bond document sign-off here: ${trackingUrl}`;
    } else if (lureUrl.includes('portal-landing') || lureUrl.includes('verify-checkin')) {
      defaultMsg = `Shamrock Bail Bonds Alert: Complete your weekly GPS verification check-in here: ${trackingUrl}`;
    }

    const msg = prompt(`Confirm iMessage text to dispatch to ${cleanPhone}:`, defaultMsg);
    if (!msg) return;

    toast(`💬 Sending iMessage via BlueBubbles to ${cleanPhone}...`, 'info');

    try {
      const r = await fetch(`${API}/api/imessage/send`, {
        method: 'POST',
        headers: headers(),
        credentials: 'same-origin',
        body: JSON.stringify({ phone: cleanPhone, message: msg }),
      });

      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        toast(`❌ Failed to send iMessage: ${err.detail || r.statusText}`, 'error');
        return;
      }

      toast(`✅ iMessage dispatched to ${cleanPhone} via BlueBubbles!`, 'success');
    } catch (e) {
      toast(`Network error sending iMessage: ${e.message}`, 'error');
    }
  }

  async function _loadTrapeSessions() {
    const listEl = $('trapeSessionList');
    if (!listEl) return;

    try {
      const r = await fetch(`${API}/api/osint/trape/sessions`, { headers: headers(), credentials: 'same-origin' });
      if (!r.ok) return;
      const data = await r.json();
      const sessions = data.sessions || [];

      if (!sessions.length) {
        listEl.innerHTML = `<div class="osint-empty"><div class="empty-icon">🎯</div><div class="empty-text">No active Trape tracking sessions. Create a new lure link above.</div></div>`;
        return;
      }

      listEl.innerHTML = `<div style="font-size:0.78rem;font-weight:700;color:var(--osint-text);margin-bottom:10px">Active Skip-Trace Sessions (${sessions.length}):</div>` +
        `<div style="display:flex;flex-direction:column;gap:10px">` +
        sessions.map(s => {
          const trackUrl = s.tracking_url || `${window.location.origin}/track/${s.session_id}`;
          const isTriggered = s.status === 'triggered' || s.ip_address;
          const statusCls = isTriggered ? 'color:var(--osint-accent)' : 'color:var(--osint-warning)';
          const phoneMatch = (s.notes || '').match(/Target Phone:\s*(\+?[\d\s\-()]+)/i);
          const phone = phoneMatch ? phoneMatch[1].trim() : '';
          const lureHref = /^https?:\/\//i.test(String(s.lure_url || '')) ? s.lure_url : '';

          return `<div style="background:var(--osint-bg);border:1px solid ${isTriggered ? 'rgba(0,200,83,0.4)' : 'var(--osint-border)'};padding:12px 14px;border-radius:8px;box-shadow:0 2px 6px rgba(0,0,0,0.2)">
            <div style="font-size:0.78rem;font-weight:700;color:var(--osint-text);display:flex;justify-content:space-between;align-items:center">
              <span>🎯 Subject: ${_esc(s.subject_id)} (${_esc(s.subject_type)})</span>
              <span style="${statusCls};font-size:0.68rem;text-transform:uppercase;font-weight:700;padding:2px 8px;background:rgba(255,255,255,0.05);border-radius:10px">● ${_esc(s.status)}</span>
            </div>
            <div style="font-size:0.7rem;color:var(--osint-muted);margin-top:6px">Lure: ${lureHref ? `<a href="${_attr(lureHref)}" target="_blank" rel="noopener" style="color:var(--osint-info)">${_esc(s.lure_url)}</a>` : _esc(s.lure_url)}</div>
            <div style="font-size:0.72rem;font-family:monospace;color:var(--osint-accent);margin-top:4px;word-break:break-all">Tracking URL: ${_esc(trackUrl)}</div>
            ${s.ip_address ? `<div style="font-size:0.72rem;font-weight:700;color:var(--osint-warning);margin-top:6px;padding:4px 8px;background:rgba(255,109,0,0.1);border:1px solid rgba(255,109,0,0.3);border-radius:4px">🎯 Target IP Captured: ${_esc(s.ip_address)}${s.geolocation ? ' · Geo: ' + _esc(JSON.stringify(s.geolocation)) : ''}</div>` : ''}
            <div style="display:flex;gap:8px;margin-top:10px">
              <button type="button" data-osint-act="copy" data-osint-value="${_attr(trackUrl)}" style="font-size:0.68rem;padding:4px 10px;background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.15);color:#fff;border-radius:4px;cursor:pointer">📋 Copy Link</button>
              <button type="button" data-osint-act="trape-imessage" data-osint-value="${_attr(phone)}" data-osint-extra="${_attr(trackUrl)}" data-osint-lure="${_attr(s.lure_url)}" style="font-size:0.68rem;padding:4px 10px;background:rgba(37,99,235,0.2);border:1px solid #3b82f6;color:#60a5fa;border-radius:4px;cursor:pointer;font-weight:600">📱 Dispatch via iMessage</button>
            </div>
          </div>`;
        }).join('') + `</div>`;
    } catch (e) {
      console.warn('Failed to load Trape sessions:', e);
    }
  }
})();
