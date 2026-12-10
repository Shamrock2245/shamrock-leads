/* ShamrockLeads — Revenue Analytics Module
   Requires Chart.js (loaded via CDN in index.html)
   Namespace: window.SLAnalytics
*/
(function() {
  'use strict';

  let _charts = {};
  let _currentDays = 30;
  let _data = {};

  // ── Color palette aligned with CSS custom properties ────────────────────
  function getColors() {
    const style = getComputedStyle(document.documentElement);
    return {
      accent:  style.getPropertyValue('--accent').trim()  || '#10b981',
      accent2: style.getPropertyValue('--accent2').trim() || '#6366f1',
      panel:   style.getPropertyValue('--panel').trim()   || '#1e293b',
      border:  style.getPropertyValue('--border').trim()  || '#334155',
      text:    style.getPropertyValue('--text').trim()    || '#f1f5f9',
      muted:   style.getPropertyValue('--muted').trim()   || '#94a3b8',
    };
  }

  function chartDefaults() {
    const c = getColors();
    return {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { labels: { color: c.text, font: { family: 'Inter', size: 12 } } },
        tooltip: {
          backgroundColor: c.panel,
          borderColor: c.border,
          borderWidth: 1,
          titleColor: c.text,
          bodyColor: c.muted,
          padding: 10,
        }
      },
      scales: {
        x: { ticks: { color: c.muted, font: { size: 11 } }, grid: { color: c.border } },
        y: { ticks: { color: c.muted, font: { size: 11 } }, grid: { color: c.border } }
      }
    };
  }

  function destroyChart(id) {
    if (_charts[id]) { _charts[id].destroy(); delete _charts[id]; }
  }

  // ── Format helpers ───────────────────────────────────────────────────────
  function fmtMoney(n) {
    if (!n) return '$0';
    if (n >= 1_000_000) return '$' + (n / 1_000_000).toFixed(2) + 'M';
    if (n >= 1_000)     return '$' + (n / 1_000).toFixed(1) + 'K';
    return '$' + Math.round(n).toLocaleString();
  }

  function fmtNum(n) {
    if (!n) return '0';
    return Number(n).toLocaleString();
  }

  function esc(v) {
    if (v == null) return '';
    return String(v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // ── Animated counter ─────────────────────────────────────────────────────
  function animateCounter(el, target, prefix = '', suffix = '', duration = 800) {
    if (!el) return;
    const start = 0;
    const startTime = performance.now();
    function step(now) {
      const elapsed = now - startTime;
      const progress = Math.min(elapsed / duration, 1);
      const eased = 1 - Math.pow(1 - progress, 3); // ease-out cubic
      const current = Math.round(start + (target - start) * eased);
      el.textContent = prefix + current.toLocaleString() + suffix;
      if (progress < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  }

  function animateMoney(el, target, duration = 900) {
    if (!el) return;
    const startTime = performance.now();
    function step(now) {
      const elapsed = now - startTime;
      const progress = Math.min(elapsed / duration, 1);
      const eased = 1 - Math.pow(1 - progress, 3);
      const current = target * eased;
      el.textContent = fmtMoney(current);
      if (progress < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  }

  // ── Safe fetch wrapper — prevents .json() on non-JSON responses ─────────
  async function safeFetch(url) {
    try {
      const r = await fetch(url);
      if (!r.ok) {
        console.warn(`[Analytics] ${url} → HTTP ${r.status}`);
        return { success: false, error: `HTTP ${r.status}` };
      }
      const ct = r.headers.get('content-type') || '';
      if (!ct.includes('application/json')) {
        console.warn(`[Analytics] ${url} → non-JSON: ${ct.slice(0, 60)}`);
        return { success: false, error: 'Non-JSON response' };
      }
      return await r.json();
    } catch (e) {
      console.warn(`[Analytics] ${url} → fetch error:`, e.message);
      return { success: false, error: e.message };
    }
  }

  // ── Load all analytics data ──────────────────────────────────────────────
  async function load(days) {
    if (days !== undefined) _currentDays = days;
    const container = document.getElementById('tabAnalytics');
    if (!container) return;

    // Show loading state
    document.querySelectorAll('.analytics-kpi-value').forEach(el => {
      el.innerHTML = '<span class="spinner-sm"></span>';
    });

    const errEl = document.getElementById('analyticsError');
    if (errEl) errEl.style.display = 'none';

    // allSettled: one failing endpoint doesn't crash the whole panel
    const results = await Promise.allSettled([
      safeFetch(`/api/analytics/revenue?days=${_currentDays}`),
      safeFetch('/api/analytics/funnel'),
      safeFetch(`/api/analytics/county-performance?days=${_currentDays}`),
      safeFetch('/api/analytics/surety-breakdown'),
      safeFetch('/api/analytics/forecast'),
      safeFetch('/api/analytics/bond-distribution'),
      safeFetch(`/api/analytics/attribution-roi?days=${_currentDays}`),
      safeFetch('/api/analytics/client-errors?days=7'),
    ]);

    const extract = (i) => results[i].status === 'fulfilled' ? results[i].value : { success: false };
    const revRes = extract(0), funnelRes = extract(1), countyRes = extract(2);
    const suretyRes = extract(3), forecastRes = extract(4), distRes = extract(5);
    const attrRes = extract(6), clientErrRes = extract(7);

    _data = { revRes, funnelRes, countyRes, suretyRes, forecastRes, distRes, attrRes, clientErrRes };

    // Count failures for user feedback
    const failures = results.filter(r => r.status !== 'fulfilled' || !r.value?.success).length;

    renderKPIs(revRes, forecastRes);
    renderRevenueChart(revRes);
    renderFunnelChart(funnelRes);
    renderCountyChart(countyRes);
    renderSuretyChart(suretyRes);
    renderDistributionChart(distRes);
    renderCountyTable(countyRes);
    renderAttributionROI(attrRes);
    renderClientErrors(clientErrRes);
    if (window.SLAnalyticsApex && window.SLAnalyticsApex.load) {
      window.SLAnalyticsApex.load(_currentDays);
    }

    if (failures === results.length) {
      if (errEl) {
        errEl.textContent = 'Analytics data unavailable — check server connectivity.';
        errEl.style.display = 'block';
      }
    } else if (failures > 0) {
      console.warn(`[Analytics] ${failures}/${results.length} endpoints returned errors`);
    }
  }

  // ── KPI Cards ────────────────────────────────────────────────────────────
  function renderKPIs(rev, forecast) {
    if (!rev.success) return;
    const k = rev.kpis;

    const setKpi = (id, val, isAnimated = true) => {
      const el = document.getElementById(id);
      if (!el) return;
      if (isAnimated) {
        animateMoney(el, val);
      } else {
        el.textContent = val;
      }
    };

    setKpi('anlKpiCollected', k.total_collected);
    setKpi('anlKpiCollected30', k.collected_30d);
    setKpi('anlKpiCollected7', k.collected_7d);
    setKpi('anlKpiLiability', k.total_liability);
    setKpi('anlKpiAvgPremium', k.avg_premium);

    const convEl = document.getElementById('anlKpiConversion');
    if (convEl) animateCounter(convEl, k.conversion_rate, '', '%');

    const bondsEl = document.getElementById('anlKpiBonds');
    if (bondsEl) animateCounter(bondsEl, k.total_bonds);

    // Forecast
    if (forecast.success) {
      const fEl = document.getElementById('anlKpiForecast');
      if (fEl) animateMoney(fEl, forecast.forecast);
      const mtdEl = document.getElementById('anlKpiMTD');
      if (mtdEl) animateMoney(mtdEl, forecast.mtd);
      const pctEl = document.getElementById('anlForecastPct');
      if (pctEl) pctEl.textContent = `${forecast.pct_complete}% of month elapsed`;
    }
  }

  // ── Revenue Over Time Chart ──────────────────────────────────────────────
  function renderRevenueChart(rev) {
    if (!rev.success || !rev.time_series) return;
    destroyChart('revenue');
    const ctx = document.getElementById('revenueChart');
    if (!ctx) return;
    const c = getColors();
    const labels = rev.time_series.map(d => {
      const dt = new Date(d.date);
      return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
    });
    const amounts = rev.time_series.map(d => d.amount);

    _charts.revenue = new Chart(ctx, {
      type: 'line',
      data: {
        labels,
        datasets: [{
          label: 'Revenue',
          data: amounts,
          borderColor: c.accent,
          backgroundColor: c.accent + '22',
          fill: true,
          tension: 0.4,
          pointRadius: 3,
          pointHoverRadius: 6,
          borderWidth: 2,
        }]
      },
      options: {
        ...chartDefaults(),
        plugins: {
          ...chartDefaults().plugins,
          tooltip: {
            ...chartDefaults().plugins.tooltip,
            callbacks: {
              label: ctx => ' ' + fmtMoney(ctx.parsed.y)
            }
          }
        },
        scales: {
          x: { ...chartDefaults().scales.x },
          y: {
            ...chartDefaults().scales.y,
            ticks: {
              ...chartDefaults().scales.y.ticks,
              callback: v => fmtMoney(v)
            }
          }
        }
      }
    });
  }

  // ── Funnel Chart ─────────────────────────────────────────────────────────
  function renderFunnelChart(funnel) {
    if (!funnel.success || !funnel.stages) return;
    destroyChart('funnel');
    const ctx = document.getElementById('funnelChart');
    if (!ctx) return;
    const c = getColors();
    const stages = funnel.stages;

    _charts.funnel = new Chart(ctx, {
      type: 'bar',
      data: {
        labels: stages.map(s => s.stage),
        datasets: [{
          label: 'Count',
          data: stages.map(s => s.count),
          backgroundColor: stages.map(s => s.color + 'cc'),
          borderColor: stages.map(s => s.color),
          borderWidth: 1,
          borderRadius: 6,
        }]
      },
      options: {
        ...chartDefaults(),
        indexAxis: 'y',
        plugins: {
          ...chartDefaults().plugins,
          legend: { display: false }
        },
        scales: {
          x: { ...chartDefaults().scales.x, ticks: { ...chartDefaults().scales.x.ticks, callback: v => fmtNum(v) } },
          y: { ...chartDefaults().scales.y }
        }
      }
    });
  }

  // ── County Revenue Chart ─────────────────────────────────────────────────
  function renderCountyChart(county) {
    if (!county.success || !county.counties) return;
    destroyChart('county');
    const ctx = document.getElementById('countyRevenueChart');
    if (!ctx) return;
    const c = getColors();
    const top = county.counties.slice(0, 12);

    _charts.county = new Chart(ctx, {
      type: 'bar',
      data: {
        labels: top.map(c => c.county),
        datasets: [{
          label: 'Premium Collected',
          data: top.map(c => c.total_premium),
          backgroundColor: c.accent + 'bb',
          borderColor: c.accent,
          borderWidth: 1,
          borderRadius: 4,
        }, {
          label: 'Lead Volume',
          data: top.map(c => c.leads),
          backgroundColor: c.accent2 + 'bb',
          borderColor: c.accent2,
          borderWidth: 1,
          borderRadius: 4,
          yAxisID: 'y2',
        }]
      },
      options: {
        ...chartDefaults(),
        indexAxis: 'y',
        plugins: { ...chartDefaults().plugins },
        scales: {
          x: { ...chartDefaults().scales.x, ticks: { ...chartDefaults().scales.x.ticks, callback: v => fmtMoney(v) } },
          y: { ...chartDefaults().scales.y },
          y2: {
            type: 'linear',
            position: 'right',
            ticks: { color: c.muted, font: { size: 11 } },
            grid: { drawOnChartArea: false },
          }
        }
      }
    });
  }

  // ── Surety Donut Chart ───────────────────────────────────────────────────
  function renderSuretyChart(surety) {
    if (!surety.success || !surety.sureties) return;
    destroyChart('surety');
    const ctx = document.getElementById('suretyChart');
    if (!ctx) return;
    const c = getColors();
    const colors = ['#10b981', '#6366f1', '#f59e0b', '#ec4899', '#3b82f6'];

    _charts.surety = new Chart(ctx, {
      type: 'doughnut',
      data: {
        labels: surety.sureties.map(s => s.surety),
        datasets: [{
          data: surety.sureties.map(s => s.count),
          backgroundColor: surety.sureties.map((_, i) => colors[i % colors.length] + 'cc'),
          borderColor: surety.sureties.map((_, i) => colors[i % colors.length]),
          borderWidth: 2,
        }]
      },
      options: {
        ...chartDefaults(),
        cutout: '65%',
        plugins: {
          ...chartDefaults().plugins,
          legend: { position: 'bottom', labels: { color: c.text, padding: 16 } },
          tooltip: {
            ...chartDefaults().plugins.tooltip,
            callbacks: {
              label: ctx => ` ${ctx.label}: ${ctx.parsed} bonds`
            }
          }
        },
        scales: {}
      }
    });

    // Render surety stats below chart
    const statsEl = document.getElementById('suretyStats');
    if (statsEl) {
      statsEl.innerHTML = surety.sureties.map((s, i) => `
        <div class="surety-stat-row">
          <span class="surety-dot" style="background:${colors[i % colors.length]}"></span>
          <span class="surety-name">${esc(s.surety)}</span>
          <span class="surety-val">${s.count} bonds · ${fmtMoney(s.total_premium)}</span>
        </div>
      `).join('');
    }
  }

  // ── Bond Distribution Histogram ──────────────────────────────────────────
  function renderDistributionChart(dist) {
    if (!dist.success || !dist.buckets) return;
    destroyChart('distribution');
    const ctx = document.getElementById('distributionChart');
    if (!ctx) return;
    const c = getColors();

    _charts.distribution = new Chart(ctx, {
      type: 'bar',
      data: {
        labels: dist.buckets.map(b => b.label),
        datasets: [{
          label: 'Bonds',
          data: dist.buckets.map(b => b.count),
          backgroundColor: c.accent2 + 'bb',
          borderColor: c.accent2,
          borderWidth: 1,
          borderRadius: 6,
        }]
      },
      options: {
        ...chartDefaults(),
        plugins: { ...chartDefaults().plugins, legend: { display: false } },
        scales: {
          x: { ...chartDefaults().scales.x },
          y: { ...chartDefaults().scales.y, ticks: { ...chartDefaults().scales.y.ticks, stepSize: 1 } }
        }
      }
    });
  }

  // ── County Performance Table ─────────────────────────────────────────────
  function renderCountyTable(county) {
    if (!county.success || !county.counties) return;
    const tbody = document.getElementById('countyPerfBody');
    if (!tbody) return;
    tbody.innerHTML = county.counties.map(c => `
      <tr>
        <td><strong>${esc(c.county)}</strong></td>
        <td>${fmtNum(c.leads)}</td>
        <td>${fmtNum(c.bonds)}</td>
        <td>${fmtMoney(c.total_premium)}</td>
        <td>${fmtMoney(c.avg_bond)}</td>
        <td>
          <div class="conv-bar-wrap">
            <div class="conv-bar" style="width:${Math.min(c.conversion, 100)}%"></div>
            <span>${c.conversion}%</span>
          </div>
        </td>
      </tr>
    `).join('');
  }

  // ── Attribution ROI & Offline Conversions & Client Errors ────────────────
  function renderAttributionROI(res) {
    if (!res || !res.success) return;
    const s = res.summary || {};
    const setText = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.textContent = val;
    };
    setText('anlAttrIntakes', `${fmtNum(s.attributed_intakes)} / ${fmtNum(s.total_intakes)}`);
    setText('anlAttrClickIds', fmtNum(s.click_id_intakes));
    setText('anlAttrBonds', fmtNum(s.written_bonds));
    setText('anlAttrRevenue', fmtMoney(s.total_collected || s.total_premium || 0));
    setText('anlGoogleConvCount', String(s.google_click_conversions || 0));
    setText('anlMetaConvCount', String(s.meta_click_conversions || 0));

    const srcBody = document.getElementById('attrSourceBody');
    if (srcBody) {
      const rows = (res.by_campaign && res.by_campaign.length ? res.by_campaign : res.by_source) || [];
      if (!rows.length) {
        srcBody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--muted);padding:16px">No attributed intakes in this range yet</td></tr>';
      } else {
        srcBody.innerHTML = rows.slice(0, 15).map(r => `
          <tr>
            <th scope="row"><strong>${esc(r.utm_source || '(direct)')}</strong> <span style="color:var(--muted);font-size:11px">/ ${esc(r.utm_medium || '(none)')}</span></th>
            <td>${esc(r.utm_campaign || '(none)')}</td>
            <td>${fmtNum(r.intakes)}</td>
            <td>${fmtNum(r.written_bonds)}</td>
            <td>${r.conversion_rate ?? 0}%</td>
            <td>${fmtMoney(r.total_collected || r.total_premium || 0)}</td>
          </tr>
        `).join('');
      }
    }

    const coBody = document.getElementById('attrCountyBody');
    if (coBody) {
      const rows = res.by_county || [];
      if (!rows.length) {
        coBody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--muted);padding:16px">No county landing data in this range yet</td></tr>';
      } else {
        coBody.innerHTML = rows.slice(0, 15).map(r => `
          <tr>
            <th scope="row"><strong>${esc(r.landing_county || '(unspecified)')}</strong></th>
            <td>${fmtNum(r.intakes)}</td>
            <td>${fmtNum(r.matched)}</td>
            <td>${fmtNum(r.written_bonds)}</td>
            <td>${r.conversion_rate ?? 0}%</td>
            <td>${fmtMoney(r.total_collected || r.total_premium || 0)}</td>
          </tr>
        `).join('');
      }
    }

    const chBody = document.getElementById('attrChannelBody');
    if (chBody) {
      const rows = res.by_referral_source || [];
      if (!rows.length) {
        chBody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--muted);padding:16px">No referral channel intakes in this range yet</td></tr>';
      } else {
        chBody.innerHTML = rows.slice(0, 15).map(r => `
          <tr>
            <th scope="row"><strong>${esc(r.channel || r.source_key || 'Direct')}</strong></th>
            <td>${fmtNum(r.intakes)}</td>
            <td>${fmtNum(r.matched)}</td>
            <td>${fmtNum(r.written_bonds)}</td>
            <td>${r.conversion_rate ?? 0}%</td>
            <td>${fmtMoney(r.total_collected || r.total_premium || 0)}</td>
          </tr>
        `).join('');
      }
    }
  }

  function renderClientErrors(res) {
    const el = document.getElementById('clientErrorSummary');
    if (!el) return;
    if (!res || !res.success) {
      el.innerHTML = '<span style="color:var(--muted);font-size:12px">Client telemetry unavailable.</span>';
      return;
    }
    const surfaces = Object.entries(res.by_surface || {});
    const surfacePills = surfaces.length
      ? surfaces.map(([k, v]) => `<span style="background:rgba(245,158,11,.14);color:#fcd34d;border:1px solid rgba(245,158,11,.35);padding:2px 8px;border-radius:10px;font-size:11px;font-weight:600">${esc(k)}: ${fmtNum(v)}</span>`).join('')
      : '<span style="background:rgba(16,185,129,.15);color:#6ee7b7;border:1px solid rgba(16,185,129,.35);padding:2px 8px;border-radius:10px;font-size:11px;font-weight:600">0 client errors (last 7d)</span>';

    const top = (res.top_errors || []).slice(0, 5);
    const listHtml = top.length
      ? `<div style="margin-top:10px;display:flex;flex-direction:column;gap:6px">${top.map(e => `
          <div style="display:flex;justify-content:space-between;gap:12px;font-size:12px;padding:6px 10px;border-radius:8px;background:rgba(0,0,0,.18);border:1px solid var(--border)">
            <span><strong>${esc(e.surface)}</strong> · <code style="font-size:11px">${esc(e.error_type)}</code> — ${esc(e.message)}</span>
            <span style="white-space:nowrap;color:var(--muted)">${fmtNum(e.count)}×</span>
          </div>
        `).join('')}</div>`
      : '';

    el.innerHTML = `<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">${surfacePills}</div>${listHtml}`;
  }

  async function exportConversions(format) {
    const fmt = format === 'meta_csv' ? 'meta_csv' : 'google_ads_csv';
    const url = `/api/analytics/offline-conversions?days=${_currentDays}&format=${encodeURIComponent(fmt)}`;
    try {
      const r = await fetch(url);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const text = await r.text();
      const blob = new Blob([window.slRedactKeys ? window.slRedactKeys(text) : text], { type: 'text/csv;charset=utf-8;' });
      const dlUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = dlUrl;
      a.download = fmt === 'meta_csv'
        ? `shamrock-meta-conversions-${_currentDays}d.csv`
        : `shamrock-google-ads-conversions-${_currentDays}d.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(dlUrl), 1000);
      if (typeof SL !== 'undefined' && SL.toast) SL.toast('✅ Exported offline conversions CSV', 'success');
    } catch (err) {
      if (typeof SL !== 'undefined' && SL.toast) SL.toast(`Export error: ${err.message}`, 'error');
    }
  }

  // ── Date range toggle ────────────────────────────────────────────────────
  function setDays(days, btn) {
    _currentDays = days;
    document.querySelectorAll('.anl-range-btn').forEach(b => b.classList.remove('active'));
    if (btn) btn.classList.add('active');
    load(days);
  }

  // ── Public API ───────────────────────────────────────────────────────────
  window.SLAnalytics = { load, setDays, exportConversions };

})();
