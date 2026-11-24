const state = {
  hours: 24,
  analyticsDays: 14,
  unit: 'mg/dL',
  profile: null,
  dashboard: null,
  analytics: null,
  prediction: null,
  countdown: 30,
  charts: {
    main: null,
    agp: null,
    a1c: null,
    vitals: null,
  },
  modalType: null,
  doctorScope: 'institute',
  cohortData: null,
  doctorChatHistory: [],
};

function fmtGlucose(valMgDl, unit = state.unit) {
  if (valMgDl === null || valMgDl === undefined || isNaN(valMgDl)) return '--';
  if (unit === 'mmol/L') return (valMgDl / 18.0182).toFixed(1);
  return Math.round(valMgDl).toString();
}

function fmtTime(isoStr) {
  const d = new Date(isoStr);
  return d.toLocaleTimeString('it-IT', { hour: '2-digit', minute: '2-digit' });
}

function fmtDateTime(isoStr) {
  const d = new Date(isoStr);
  return d.toLocaleString('it-IT', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function getGlucoseColor(val, prof) {
  const tLow = prof?.target_low ?? 70;
  const tHigh = prof?.target_high ?? 180;
  const uLow = prof?.urgent_low ?? 54;
  const uHigh = prof?.urgent_high ?? 250;
  if (val < uLow) return { text: 'text-rose-400', border: 'border-rose-500', bg: 'bg-rose-500/15', label: 'Ipoglicemia Severa' };
  if (val < tLow) return { text: 'text-rose-300', border: 'border-rose-400', bg: 'bg-rose-500/15', label: 'Basso (Ipo)' };
  if (val <= tHigh) return { text: 'text-emerald-300', border: 'border-emerald-500/70', bg: 'bg-emerald-500/15', label: 'In Range' };
  if (val <= uHigh) return { text: 'text-amber-300', border: 'border-amber-500/70', bg: 'bg-amber-500/15', label: 'Alto (Iper)' };
  return { text: 'text-orange-400', border: 'border-orange-500', bg: 'bg-orange-500/15', label: 'Iperglicemia Severa' };
}

// --- Navigation ---
function switchTab(tabName) {
  document.querySelectorAll('.tab-section').forEach(el => el.classList.add('hidden'));
  document.getElementById(`tab-${tabName}`).classList.remove('hidden');

  document.querySelectorAll('.nav-btn').forEach(btn => {
    const active = btn.dataset.tab === tabName;
    btn.className = active
      ? 'nav-btn w-full flex items-center gap-3 px-3.5 py-2.5 rounded-xl text-sm font-medium transition bg-cyan-500/15 text-cyan-300 border border-cyan-500/30'
      : 'nav-btn w-full flex items-center gap-3 px-3.5 py-2.5 rounded-xl text-sm font-medium transition text-slate-400 hover:bg-slate-800/60 hover:text-slate-100';
  });

  document.querySelectorAll('.mob-nav-btn').forEach(btn => {
    const active = btn.dataset.tab === tabName;
    btn.className = active
      ? 'mob-nav-btn flex flex-col items-center gap-0.5 text-[11px] font-medium text-cyan-400'
      : 'mob-nav-btn flex flex-col items-center gap-0.5 text-[11px] font-medium text-slate-400';
  });

  if (tabName === 'analytics') loadAnalytics(state.analyticsDays);
  if (tabName === 'vitals') renderVitalsTab();
  if (tabName === 'doctor') loadDoctorOverview(state.analyticsDays);
}

document.querySelectorAll('[data-tab]').forEach(btn => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

document.querySelectorAll('.tf-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    state.hours = Number(btn.dataset.hours);
    document.querySelectorAll('.tf-btn').forEach(b => {
      b.className = b === btn
        ? 'tf-btn px-2.5 py-1 rounded-lg text-xs font-medium bg-cyan-500/20 text-cyan-300'
        : 'tf-btn px-2.5 py-1 rounded-lg text-xs font-medium text-slate-400 hover:text-white';
    });
    refreshAll();
  });
});

// --- Data Fetching ---
async function refreshAll() {
  try {
    const [dashRes, predRes, anRes] = await Promise.all([
      fetch(`/api/dashboard?hours=${state.hours}`),
      fetch('/api/predict?horizon=120'),
      fetch(`/api/analytics?days=${state.analyticsDays}`),
    ]);
    state.dashboard = await dashRes.json();
    state.prediction = await predRes.json();
    state.analytics = await anRes.json();

    state.profile = state.dashboard.profile;
    state.unit = state.profile?.unit || 'mg/dL';
    state.countdown = state.dashboard.next_reading_in_seconds ?? 30;

    renderDashboard();
    renderMainChart();
    populateSettingsForm();
  } catch (err) {
    console.error('Errore aggiornamento dashboard:', err);
  }
}

function renderDashboard() {
  const { latest_reading: latest, profile, events, latest_vital } = state.dashboard;
  const an = state.analytics;
  const pred = state.prediction;

  if (profile) {
    document.getElementById('sidebar-patient-name').textContent = `${profile.name} • ${profile.diabetes_type}`;
    document.getElementById('scenario-select').value = profile.simulation_scenario || 'normal';
    const pauseBtn = document.getElementById('btn-sim-pause');
    pauseBtn.textContent = profile.simulation_paused ? '▶ Riprendi' : '⏸ Pausa';
  }

  if (latest) {
    const style = getGlucoseColor(latest.glucose, profile);
    const heroG = document.getElementById('hero-glucose');
    heroG.textContent = fmtGlucose(latest.glucose);
    heroG.className = `font-mono-num text-6xl md:text-7xl font-extrabold tracking-tight ${style.text}`;
    document.getElementById('hero-unit').textContent = state.unit;
    document.getElementById('hero-rate').textContent = `${latest.trend_rate >= 0 ? '+' : ''}${latest.trend_rate.toFixed(2)} mg/dL/min`;
    document.getElementById('hero-arrow').textContent = latest.trend_arrow;
    document.getElementById('hero-arrow').className = `text-4xl font-bold ${style.text}`;
    document.getElementById('hero-arrow-circle').className = `w-20 h-20 rounded-full border-4 ${style.border} ${style.bg} flex items-center justify-center shadow-lg`;

    const badge = document.getElementById('cgm-status-badge');
    badge.textContent = style.label;
    badge.className = `px-2.5 py-0.5 rounded-full text-xs font-semibold ${style.bg} ${style.text} border ${style.border}`;
    document.getElementById('cgm-last-time').textContent = `Aggiornato ${fmtTime(latest.timestamp)}`;

    const mobBadge = document.getElementById('mobile-header-glucose');
    mobBadge.textContent = `${fmtGlucose(latest.glucose)} ${state.unit} ${latest.trend_arrow}`;
    mobBadge.className = `font-mono-num text-xs font-bold px-2.5 py-1 rounded-full ${style.bg} ${style.text} border ${style.border}`;

    document.getElementById('card-iob').textContent = Number(latest.iob).toFixed(2);
    document.getElementById('card-cob').textContent = Number(latest.cob).toFixed(1);
  }

  if (pred && pred.points && pred.points.length > 0) {
    const p60 = pred.points.find(p => p.minutes_ahead === 60) || pred.points[pred.points.length - 1];
    document.getElementById('card-ml-60').textContent = `${fmtGlucose(p60.predicted)} ${state.unit}`;
    document.getElementById('card-ml-band').textContent = `[${fmtGlucose(p60.p10)}–${fmtGlucose(p60.p90)}]`;
    document.getElementById('card-hypo-risk').textContent = `${pred.hypo_risk_pct}%`;
    document.getElementById('card-hyper-risk').textContent = `${pred.hyper_risk_pct}%`;
  }

  if (an && !an.error) {
    document.getElementById('card-gmi').textContent = `${an.gmi}%`;
    document.getElementById('card-tir-mini').textContent = `TIR ${an.tir.in_range}%`;
    document.getElementById('card-cv-mini').textContent = `CV ${an.cv}% (target <36%)`;
    document.getElementById('mini-mean').textContent = `${fmtGlucose(an.mean_glucose)} ${state.unit}`;
    document.getElementById('mini-cv').textContent = `${an.cv}%`;

    // TIR Stacked Bar
    const bar = document.getElementById('tir-stacked-bar');
    const legend = document.getElementById('tir-legend');
    const segs = [
      { key: 'very_low', label: '<54', color: 'bg-rose-600', text: 'text-rose-400' },
      { key: 'low', label: '54-69', color: 'bg-rose-400', text: 'text-rose-300' },
      { key: 'in_range', label: '70-180', color: 'bg-emerald-500', text: 'text-emerald-300' },
      { key: 'high', label: '181-250', color: 'bg-amber-400', text: 'text-amber-300' },
      { key: 'very_high', label: '>250', color: 'bg-orange-600', text: 'text-orange-400' },
    ];
    bar.innerHTML = segs.map(s => `<div class="${s.color} h-full" style="width:${an.tir[s.key]}%" title="${s.label}: ${an.tir[s.key]}%"></div>`).join('');
    legend.innerHTML = segs.map(s => `
      <div class="bg-slate-900/60 rounded-lg py-1.5 px-1">
        <p class="font-mono-num font-bold ${s.text}">${an.tir[s.key]}%</p>
        <p class="text-[10px] text-slate-400">${s.label}</p>
      </div>
    `).join('');
  }

  if (latest_vital) {
    document.getElementById('mini-steps').textContent = latest_vital.steps.toLocaleString('it-IT');
  }

  // Open Anomaly Banner
  const openAnom = (state.dashboard?.anomalies || []).find(a => a.status === 'open');
  const banner = document.getElementById('anomaly-banner');
  if (openAnom) {
    state.latestOpenAnomalyId = openAnom.id;
    document.getElementById('anomaly-banner-title').textContent = openAnom.title;
    document.getElementById('anomaly-banner-desc').textContent = openAnom.metrics_summary;
    banner.classList.remove('hidden');
  } else {
    state.latestOpenAnomalyId = null;
    banner.classList.add('hidden');
  }

  // Recent events list
  const evList = document.getElementById('recent-events-list');
  if (!events || events.length === 0) {
    evList.innerHTML = '<p class="text-xs text-slate-500">Nessun evento registrato in questa finestra.</p>';
  } else {
    evList.innerHTML = events.slice(0, 15).map(ev => {
      const icon = ev.event_type === 'meal' ? '🍽️' : ev.event_type === 'insulin' ? '💉' : '🏃';
      const detail = ev.event_type === 'meal'
        ? `${ev.carbs}g CHO (${ev.glycemic_index})`
        : ev.event_type === 'insulin'
          ? `${ev.insulin_units} U (${ev.insulin_type})`
          : `${ev.duration_min} min (${ev.intensity})`;
      return `
        <div class="flex items-center justify-between bg-slate-900/70 border border-slate-800/80 rounded-xl px-3 py-2 text-xs">
          <div class="flex items-center gap-2.5">
            <span class="text-base">${icon}</span>
            <div>
              <p class="font-medium text-slate-200">${ev.title}</p>
              <p class="text-[11px] text-slate-400">${detail}</p>
            </div>
          </div>
          <span class="font-mono-num text-[11px] text-slate-400">${fmtDateTime(ev.timestamp)}</span>
        </div>
      `;
    }).join('');
  }
}

function renderMainChart() {
  const ctx = document.getElementById('mainGlucoseChart').getContext('2d');
  const readings = state.dashboard?.readings || [];
  const predPoints = state.prediction?.points || [];
  const tLow = state.profile?.target_low ?? 70;
  const tHigh = state.profile?.target_high ?? 180;

  // Downsample if very large window (e.g. 14d) for crisp rendering
  const step = readings.length > 450 ? Math.ceil(readings.length / 450) : 1;
  const sampled = readings.filter((_, idx) => idx % step === 0 || idx === readings.length - 1);

  const histLabels = sampled.map(r => fmtTime(r.timestamp));
  const histData = sampled.map(r => r.glucose);

  const predLabels = predPoints.map(p => `+${p.minutes_ahead}m`);
  const allLabels = [...histLabels, ...predLabels];

  const histSeries = [...histData, ...new Array(predPoints.length).fill(null)];
  const padNulls = new Array(Math.max(0, histData.length - 1)).fill(null);
  const lastHistVal = histData.length ? histData[histData.length - 1] : null;

  const predSeries = [...padNulls, lastHistVal, ...predPoints.map(p => p.predicted)];
  const p10Series = [...padNulls, lastHistVal, ...predPoints.map(p => p.p10)];
  const p90Series = [...padNulls, lastHistVal, ...predPoints.map(p => p.p90)];

  if (state.charts.main) state.charts.main.destroy();

  state.charts.main = new Chart(ctx, {
    type: 'line',
    data: {
      labels: allLabels,
      datasets: [
        {
          label: 'Glicemia CGM',
          data: histSeries,
          borderColor: '#22d3ee',
          backgroundColor: 'rgba(34, 211, 238, 0.08)',
          borderWidth: 2.5,
          pointRadius: sampled.length < 80 ? 2.5 : 0,
          tension: 0.3,
          fill: false,
        },
        {
          label: 'Previsione ML',
          data: predSeries,
          borderColor: '#c084fc',
          borderDash: [6, 4],
          borderWidth: 2.5,
          pointRadius: 3,
          tension: 0.3,
        },
        {
          label: 'Confidenza P90',
          data: p90Series,
          borderColor: 'transparent',
          backgroundColor: 'rgba(192, 132, 252, 0.16)',
          pointRadius: 0,
          fill: '+1',
          tension: 0.3,
        },
        {
          label: 'Confidenza P10',
          data: p10Series,
          borderColor: 'transparent',
          pointRadius: 0,
          fill: false,
          tension: 0.3,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: {
          labels: { color: '#94a3b8', boxWidth: 12, filter: item => !item.text.includes('Confidenza') },
        },
        annotation: {
          annotations: {
            targetBox: {
              type: 'box',
              yMin: tLow,
              yMax: tHigh,
              backgroundColor: 'rgba(16, 185, 129, 0.08)',
              borderColor: 'rgba(16, 185, 129, 0.25)',
              borderWidth: 1,
            },
          },
        },
      },
      scales: {
        x: { ticks: { color: '#64748b', maxTicksLimit: 10 }, grid: { color: 'rgba(148, 163, 184, 0.06)' } },
        y: {
          min: 40,
          suggestedMax: 260,
          ticks: { color: '#94a3b8' },
          grid: { color: 'rgba(148, 163, 184, 0.08)' },
        },
      },
    },
  });
}

// --- Analytics Tab ---
async function loadAnalytics(days = 14) {
  state.analyticsDays = Number(days);
  const res = await fetch(`/api/analytics?days=${days}`);
  const an = await res.json();
  state.analytics = an;
  if (an.error) return;

  document.getElementById('an-gmi').textContent = `${an.gmi}%`;
  document.getElementById('an-ea1c').textContent = `eA1c: ${an.ea1c}% (${an.a1c_ifcc} mmol/mol)`;
  document.getElementById('an-a1c-90').textContent = `${an.a1c_projection.projected_90d}%`;
  const dirMap = { improving: 'In miglioramento 📉', rising: 'In aumento 📈', stable: 'Stabile ➡️' };
  document.getElementById('an-a1c-trend').textContent = `Trend: ${dirMap[an.a1c_projection.trend_direction] || 'Stabile'}`;
  document.getElementById('an-cv').textContent = `${an.cv}%`;
  document.getElementById('an-sd-mage').textContent = `SD: ${an.sd} | MAGE: ${an.mage}`;
  document.getElementById('an-risk-idx').textContent = `${an.lbgi} / ${an.hbgi}`;

  // Patterns
  const patGrid = document.getElementById('patterns-grid');
  const sevStyle = {
    danger: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
    warning: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
    success: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
    info: 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300',
  };
  patGrid.innerHTML = (an.patterns || []).map(p => `
    <div class="rounded-xl border p-3.5 ${sevStyle[p.severity] || sevStyle.info}">
      <p class="font-semibold text-sm">${p.title}</p>
      <p class="text-xs opacity-90 mt-1">${p.description}</p>
    </div>
  `).join('');

  // AGP Chart
  const agpCtx = document.getElementById('agpChart').getContext('2d');
  if (state.charts.agp) state.charts.agp.destroy();
  state.charts.agp = new Chart(agpCtx, {
    type: 'line',
    data: {
      labels: an.agp.map(a => a.label),
      datasets: [
        { label: 'P90', data: an.agp.map(a => a.p90), borderColor: 'transparent', backgroundColor: 'rgba(56, 189, 248, 0.12)', fill: '+1', pointRadius: 0, tension: 0.35 },
        { label: 'P10', data: an.agp.map(a => a.p10), borderColor: 'transparent', pointRadius: 0, fill: false, tension: 0.35 },
        { label: 'P75', data: an.agp.map(a => a.p75), borderColor: 'transparent', backgroundColor: 'rgba(56, 189, 248, 0.25)', fill: '+1', pointRadius: 0, tension: 0.35 },
        { label: 'P25', data: an.agp.map(a => a.p25), borderColor: 'transparent', pointRadius: 0, fill: false, tension: 0.35 },
        { label: 'Mediana (P50)', data: an.agp.map(a => a.p50), borderColor: '#38bdf8', borderWidth: 2.5, pointRadius: 0, tension: 0.35 },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { labels: { color: '#94a3b8', filter: i => i.text.includes('Mediana') } } },
      scales: {
        x: { ticks: { color: '#64748b' }, grid: { color: 'rgba(148,163,184,0.06)' } },
        y: { min: 40, suggestedMax: 240, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
      },
    },
  });

  // A1c Trajectory Chart
  const a1cCtx = document.getElementById('a1cChart').getContext('2d');
  if (state.charts.a1c) state.charts.a1c.destroy();
  const dailyLabels = an.daily_series.map(d => d.date.slice(5));
  const projLabels = ['+30g', '+60g', '+90g'];
  const dailyGmi = an.daily_series.map(d => d.gmi);
  const projVals = [
    ...new Array(Math.max(0, dailyGmi.length - 1)).fill(null),
    dailyGmi[dailyGmi.length - 1],
    an.a1c_projection.projected_30d,
    an.a1c_projection.projected_60d,
    an.a1c_projection.projected_90d,
  ];
  state.charts.a1c = new Chart(a1cCtx, {
    type: 'line',
    data: {
      labels: [...dailyLabels, ...projLabels],
      datasets: [
        { label: 'GMI Giornaliero (%)', data: [...dailyGmi, null, null, null], borderColor: '#10b981', borderWidth: 2, tension: 0.3 },
        { label: 'Proiezione ML A1c (%)', data: projVals, borderColor: '#c084fc', borderDash: [5, 4], borderWidth: 2.5, tension: 0.3 },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { labels: { color: '#94a3b8' } } },
      scales: {
        x: { ticks: { color: '#64748b' }, grid: { color: 'rgba(148,163,184,0.06)' } },
        y: { suggestedMin: 5.5, suggestedMax: 8.5, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
      },
    },
  });
}

// --- Vitals & Smart Devices Tab ---
function renderVitalsTab() {
  const v = state.dashboard?.latest_vital;
  const hist = state.dashboard?.vitals_history || [];
  const devices = state.dashboard?.devices || [];
  const anomalies = state.dashboard?.anomalies || [];

  // Smart Devices Grid
  const devGrid = document.getElementById('smart-devices-grid');
  if (devGrid) {
    const devIcons = { apple_watch: '⌚', garmin: '🧭', oura: '💍', fitbit: '🏃' };
    devGrid.innerHTML = devices.map(d => `
      <div class="bg-slate-900/80 border ${d.connected ? 'border-emerald-500/40' : 'border-slate-800'} rounded-xl p-3.5 flex flex-col justify-between gap-2.5">
        <div>
          <div class="flex items-center justify-between">
            <span class="text-lg">${devIcons[d.provider] || '⌚'}</span>
            <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold ${d.connected ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-800 text-slate-400'}">${d.connected ? 'Connesso' : 'Disconnesso'}</span>
          </div>
          <p class="text-xs font-semibold text-white mt-1.5">${d.device_name}</p>
          <p class="text-[10px] text-slate-400 mt-0.5">${d.capabilities}</p>
          <p class="text-[10px] text-slate-500 mt-1">Ultimo sync: ${d.last_sync ? fmtTime(d.last_sync) : 'Mai'}</p>
        </div>
        <div class="flex gap-1.5 pt-1">
          <button onclick="syncDevice('${d.provider}')" class="flex-1 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 text-cyan-300 text-[11px] font-medium">🔄 Sync</button>
          <button onclick="toggleDevice('${d.provider}')" class="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-[11px]">${d.connected ? 'Scollega' : 'Collega'}</button>
        </div>
      </div>
    `).join('');
  }

  const grid = document.getElementById('vitals-cards-grid');
  if (v) {
    const items = [
      { label: 'Freq. Cardiaca', val: `${v.heart_rate}`, unit: 'bpm', color: 'text-rose-400' },
      { label: 'FC a Riposo', val: `${v.resting_hr ?? 60}`, unit: 'bpm', color: 'text-rose-300' },
      { label: 'HRV (Variabilità)', val: `${v.hrv}`, unit: 'ms', color: 'text-cyan-300' },
      { label: 'Stress Wearable', val: `${v.stress_level ?? 28}`, unit: '/100', color: (v.stress_level ?? 28) >= 65 ? 'text-amber-400' : 'text-emerald-300' },
      { label: 'Sonno Notturno', val: `${v.sleep_hours ?? 7.4}`, unit: 'ore', color: (v.sleep_hours ?? 7.4) < 6 ? 'text-rose-300' : 'text-purple-300' },
      { label: 'Deep Sleep', val: `${v.deep_sleep_min ?? 95}`, unit: 'min', color: 'text-indigo-300' },
      { label: 'Sleep Score', val: `${v.sleep_score}`, unit: '/100', color: 'text-purple-300' },
      { label: 'Calorie Attive', val: `${v.active_calories ?? 320}`, unit: 'kcal', color: 'text-amber-300' },
      { label: 'Saturazione SpO2', val: `${v.spo2}`, unit: '%', color: 'text-emerald-300' },
      { label: 'Pressione Art.', val: `${v.systolic_bp}/${v.diastolic_bp}`, unit: 'mmHg', color: 'text-sky-300' },
    ];
    grid.innerHTML = items.map(it => `
      <div class="glass-card p-3.5">
        <p class="text-[11px] text-slate-400">${it.label}</p>
        <p class="font-mono-num text-2xl font-bold ${it.color} mt-1">${it.val} <span class="text-xs text-slate-400 font-normal">${it.unit}</span></p>
      </div>
    `).join('');
  }

  // Anomalies List
  const anomList = document.getElementById('anomalies-list');
  if (anomList) {
    if (!anomalies.length) {
      anomList.innerHTML = '<p class="text-xs text-slate-500">Nessuna anomalia rilevata. Tutti i parametri sono nella norma.</p>';
    } else {
      anomList.innerHTML = anomalies.map(a => `
        <div class="bg-slate-900/70 border ${a.status === 'open' ? 'border-amber-500/40' : 'border-slate-800'} rounded-xl p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
          <div>
            <div class="flex items-center gap-2">
              <span class="font-semibold text-white">${a.title}</span>
              <span class="px-2 py-0.5 rounded-full text-[10px] ${a.status === 'open' ? 'bg-amber-500/20 text-amber-300' : 'bg-slate-800 text-slate-400'}">${a.status === 'open' ? 'Aperta' : 'Gestita'}</span>
            </div>
            <p class="text-slate-400 mt-1">${a.metrics_summary}</p>
          </div>
          <div class="flex gap-2 shrink-0">
            <button onclick="askLlmAboutLatestAnomaly(${a.id})" class="px-3 py-1.5 rounded-lg bg-purple-500/20 hover:bg-purple-500/30 text-purple-300 font-medium">🤖 Chiedi via LLM</button>
            ${a.status === 'open' ? `<button onclick="ackLatestAnomaly(${a.id})" class="px-2.5 py-1.5 rounded-lg bg-slate-800 text-slate-300">Chiudi</button>` : ''}
          </div>
        </div>
      `).join('');
    }
  }

  const ctx = document.getElementById('vitalsChart').getContext('2d');
  if (state.charts.vitals) state.charts.vitals.destroy();
  state.charts.vitals = new Chart(ctx, {
    type: 'line',
    data: {
      labels: hist.slice(-24).map(h => fmtTime(h.timestamp)),
      datasets: [
        { label: 'Frequenza Cardiaca (bpm)', data: hist.slice(-24).map(h => h.heart_rate), borderColor: '#fb7185', tension: 0.3 },
        { label: 'HRV (ms)', data: hist.slice(-24).map(h => h.hrv), borderColor: '#22d3ee', tension: 0.3 },
        { label: 'Stress (/100)', data: hist.slice(-24).map(h => h.stress_level ?? 28), borderColor: '#fbbf24', tension: 0.3 },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { labels: { color: '#94a3b8' } } },
      scales: {
        x: { ticks: { color: '#64748b' }, grid: { color: 'rgba(148,163,184,0.06)' } },
        y: { ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
      },
    },
  });
}

async function toggleDevice(provider) {
  await fetch(`/api/devices/${provider}/toggle`, { method: 'POST' });
  await refreshAll();
  renderVitalsTab();
}

async function syncDevice(provider) {
  await fetch('/api/devices/sync', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider }),
  });
  await refreshAll();
  renderVitalsTab();
}

async function simulateWearableAnomaly() {
  // Push elevated stress, low HRV, short sleep + elevated glucose to trigger multimodal anomaly
  await fetch('/api/devices/sync', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      provider: 'garmin',
      heart_rate: 96,
      hrv: 22,
      stress_level: 82,
      sleep_hours: 4.8,
      sleep_score: 52,
      active_calories: 540,
    }),
  });
  await fetch('/api/ingest', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ glucose: 218, source: 'cgm_sim' }),
  });
  await refreshAll();
  renderVitalsTab();
}

async function askLlmAboutLatestAnomaly(anomalyId = state.latestOpenAnomalyId) {
  if (!anomalyId) return;
  const model = document.getElementById('ollama-model-select').value || 'gemma4:31b-cloud';
  const btn = document.getElementById('anomaly-ask-btn');
  if (btn) {
    btn.disabled = true;
    btn.textContent = '⏳ Generazione domanda LLM...';
  }
  try {
    await fetch(`/api/anomalies/${anomalyId}/ask-llm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model }),
    });
    await loadChatHistory();
    switchTab('assistant');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '🤖 Chiedi ad Antonio via LLM';
    }
  }
}

async function ackLatestAnomaly(anomalyId = state.latestOpenAnomalyId) {
  if (!anomalyId) return;
  await fetch(`/api/anomalies/${anomalyId}/ack`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_feedback: 'Verificato da utente' }),
  });
  await refreshAll();
  if (!document.getElementById('tab-vitals').classList.contains('hidden')) {
    renderVitalsTab();
  }
}

// --- Simulation Controls ---
async function triggerManualSim() {
  await fetch('/api/ingest', { method: 'POST' });
  await refreshAll();
}

async function toggleSimulation() {
  const paused = !state.profile?.simulation_paused;
  await fetch('/api/profile', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ simulation_paused: paused }),
  });
  await refreshAll();
}

async function changeScenario(scenario) {
  await fetch('/api/profile', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ simulation_scenario: scenario }),
  });
  await refreshAll();
}

// --- Quick Log Modals ---
function openLogModal(type) {
  state.modalType = type;
  const form = document.getElementById('modal-form');
  const title = document.getElementById('modal-title');
  if (type === 'meal') {
    title.textContent = '🍽️ Registra Pasto';
    form.innerHTML = `
      <input name="title" placeholder="Descrizione (es. Pasta integrale & pollo)" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="text-xs text-slate-400">Carboidrati (g)</label>
          <input name="carbs" type="number" step="1" value="50" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
        </div>
        <div>
          <label class="text-xs text-slate-400">Indice Glicemico</label>
          <select name="glycemic_index" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white">
            <option value="low">Basso</option>
            <option value="medium" selected>Medio</option>
            <option value="high">Alto</option>
          </select>
        </div>
      </div>
      <button type="submit" class="w-full py-2.5 rounded-xl bg-amber-500 text-slate-950 font-semibold">Salva Pasto</button>
    `;
  } else if (type === 'insulin') {
    title.textContent = '💉 Registra Insulina';
    form.innerHTML = `
      <input name="title" placeholder="Descrizione (es. Bolo Pre-Pranzo)" value="Bolo Rapido" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="text-xs text-slate-400">Unità (U)</label>
          <input name="insulin_units" type="number" step="0.5" value="5.0" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
        </div>
        <div>
          <label class="text-xs text-slate-400">Tipo</label>
          <select name="insulin_type" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white">
            <option value="rapid" selected>Rapida (Bolo)</option>
            <option value="basal">Basale (Lenta)</option>
          </select>
        </div>
      </div>
      <button type="submit" class="w-full py-2.5 rounded-xl bg-sky-500 text-slate-950 font-semibold">Salva Insulina</button>
    `;
  } else if (type === 'exercise') {
    title.textContent = '🏃 Registra Attività Fisica';
    form.innerHTML = `
      <input name="title" placeholder="Attività (es. Corsa leggera)" value="Camminata Veloce" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="text-xs text-slate-400">Durata (min)</label>
          <input name="duration_min" type="number" value="35" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
        </div>
        <div>
          <label class="text-xs text-slate-400">Intensità</label>
          <select name="intensity" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white">
            <option value="light">Leggera</option>
            <option value="moderate" selected>Moderata</option>
            <option value="vigorous">Intensa</option>
          </select>
        </div>
      </div>
      <button type="submit" class="w-full py-2.5 rounded-xl bg-emerald-500 text-slate-950 font-semibold">Salva Attività</button>
    `;
  } else if (type === 'reading') {
    title.textContent = '🩸 Inserisci Lettura Manuale';
    form.innerHTML = `
      <div>
        <label class="text-xs text-slate-400">Glicemia (mg/dL)</label>
        <input name="glucose" type="number" step="1" min="20" max="600" value="120" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
      </div>
      <button type="submit" class="w-full py-2.5 rounded-xl bg-purple-500 text-white font-semibold">Invia Lettura</button>
    `;
  } else if (type === 'vitals') {
    title.textContent = '❤️ Registra Parametri Vitali';
    form.innerHTML = `
      <div class="grid grid-cols-2 gap-3">
        <div><label class="text-xs text-slate-400">FC (bpm)</label><input name="heart_rate" type="number" value="72" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">HRV (ms)</label><input name="hrv" type="number" value="52" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">PA Sistolica</label><input name="systolic_bp" type="number" value="118" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">PA Diastolica</label><input name="diastolic_bp" type="number" value="76" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">SpO2 (%)</label><input name="spo2" type="number" step="0.1" value="98.5" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">Temp (°C)</label><input name="body_temp" type="number" step="0.1" value="36.6" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
      </div>
      <button type="submit" class="w-full py-2.5 rounded-xl bg-rose-500 text-white font-semibold">Salva Vitali</button>
    `;
  }
  document.getElementById('log-modal').classList.remove('hidden');
}

function closeLogModal() {
  document.getElementById('log-modal').classList.add('hidden');
}

async function submitLogModal(e) {
  e.preventDefault();
  const fd = new FormData(e.target);
  const data = Object.fromEntries(fd.entries());

  if (state.modalType === 'reading') {
    await fetch('/api/ingest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ glucose: Number(data.glucose), source: 'manual_fingerstick' }),
    });
  } else if (state.modalType === 'vitals') {
    await fetch('/api/vitals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        heart_rate: Number(data.heart_rate),
        hrv: Number(data.hrv),
        systolic_bp: Number(data.systolic_bp),
        diastolic_bp: Number(data.diastolic_bp),
        spo2: Number(data.spo2),
        body_temp: Number(data.body_temp),
        steps: state.dashboard?.latest_vital?.steps || 5000,
        sleep_score: state.dashboard?.latest_vital?.sleep_score || 82,
      }),
    });
  } else {
    await fetch('/api/events', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        event_type: state.modalType,
        title: data.title,
        carbs: Number(data.carbs || 0),
        glycemic_index: data.glycemic_index || 'medium',
        insulin_units: Number(data.insulin_units || 0),
        insulin_type: data.insulin_type || 'rapid',
        duration_min: Number(data.duration_min || 0),
        intensity: data.intensity || 'moderate',
      }),
    });
  }
  closeLogModal();
  await refreshAll();
  if (state.modalType === 'vitals') renderVitalsTab();
}

// --- Settings ---
function populateSettingsForm() {
  const p = state.profile;
  if (!p) return;
  document.getElementById('prof-name').value = p.name;
  document.getElementById('prof-age').value = p.age;
  document.getElementById('prof-type').value = p.diabetes_type;
  document.getElementById('prof-unit').value = p.unit;
  document.getElementById('prof-tlow').value = p.target_low;
  document.getElementById('prof-thigh').value = p.target_high;
  document.getElementById('prof-ic').value = p.carb_ratio;
  document.getElementById('prof-isf').value = p.isf;
}

async function saveProfile(e) {
  e.preventDefault();
  await fetch('/api/profile', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      name: document.getElementById('prof-name').value,
      age: Number(document.getElementById('prof-age').value),
      diabetes_type: document.getElementById('prof-type').value,
      unit: document.getElementById('prof-unit').value,
      target_low: Number(document.getElementById('prof-tlow').value),
      target_high: Number(document.getElementById('prof-thigh').value),
      carb_ratio: Number(document.getElementById('prof-ic').value),
      isf: Number(document.getElementById('prof-isf').value),
    }),
  });
  await refreshAll();
  alert('Impostazioni salvate!');
}

// --- Ollama Virtual Assistant ---
async function loadOllamaModels() {
  const sel = document.getElementById('ollama-model-select');
  const docSel = document.getElementById('doc-ollama-model');
  const docChatSel = document.getElementById('doc-chat-model');
  try {
    const res = await fetch('/api/ollama/models');
    const data = await res.json();
    if (!data.available || !data.models.length) {
      sel.innerHTML = '<option value="">Ollama non raggiungibile / nessun modello</option>';
      if (docSel) docSel.innerHTML = '<option value="">Nessun modello</option>';
      if (docChatSel) docChatSel.innerHTML = '<option value="">Nessun modello</option>';
      return;
    }
    const opts = data.models.map(m => `<option value="${m.name}">🦙 ${m.name}</option>`).join('');
    sel.innerHTML = opts;
    if (docSel) docSel.innerHTML = opts;
    if (docChatSel) docChatSel.innerHTML = opts;
  } catch {
    sel.innerHTML = '<option value="">Errore caricamento modelli</option>';
    if (docSel) docSel.innerHTML = '<option value="">Errore</option>';
    if (docChatSel) docChatSel.innerHTML = '<option value="">Errore</option>';
  }
}

// --- Endocrinology Physician Backoffice ---
async function setDoctorScope(scope) {
  state.doctorScope = scope;
  const instBtn = document.getElementById('scope-institute-btn');
  const myBtn = document.getElementById('scope-my-btn');
  if (scope === 'institute') {
    instBtn.className = 'px-3 py-1 rounded-lg bg-indigo-500/25 text-indigo-200 font-medium';
    myBtn.className = 'px-3 py-1 rounded-lg text-slate-400 hover:text-white';
  } else {
    myBtn.className = 'px-3 py-1 rounded-lg bg-indigo-500/25 text-indigo-200 font-medium';
    instBtn.className = 'px-3 py-1 rounded-lg text-slate-400 hover:text-white';
  }
  const days = Number(document.getElementById('doc-days-select').value || 14);
  await loadCohortDashboard(days);
}

async function loadCohortDashboard(days = 14) {
  const res = await fetch(`/api/doctor/cohort?scope=${state.doctorScope}&days=${days}`);
  const data = await res.json();
  state.cohortData = data;
  const s = data.summary;

  document.getElementById('cohort-title').textContent = state.doctorScope === 'institute'
    ? `🏥 Dashboard Cumulativa Istituto — ${s.institute}`
    : `👨‍⚕️ I Miei Pazienti — ${s.physician}`;

  const kpis = [
    { label: 'Pazienti Monitorati', val: s.total_patients, color: 'text-white', sub: `${s.patients_with_alerts} con alert` },
    { label: 'Alert Critici Attivi', val: s.critical_alerts_total, color: s.critical_alerts_total > 0 ? 'text-rose-400' : 'text-emerald-300', sub: 'Priorità alta' },
    { label: 'A Target (TIR ≥70%)', val: `${s.patients_on_target_pct}%`, color: 'text-emerald-300', sub: `Media TIR ${s.avg_tir}%` },
    { label: 'Media TITR (70–140)', val: `${s.avg_titr}%`, color: 'text-cyan-300', sub: `Media CV ${s.avg_cv}%` },
    { label: 'Media GMI / GRI', val: `${s.avg_gmi}%`, color: 'text-indigo-300', sub: `GRI medio ${s.avg_gri}` },
    { label: 'Copertura Sensore', val: `${s.avg_sensor_active}%`, color: 'text-sky-300', sub: 'Media coorte' },
  ];
  document.getElementById('cohort-kpis-grid').innerHTML = kpis.map(k => `
    <div class="bg-slate-900/80 border border-slate-800 rounded-xl p-3">
      <p class="text-[10px] text-slate-400">${k.label}</p>
      <p class="font-mono-num text-xl font-bold ${k.color} mt-0.5">${k.val}</p>
      <p class="text-[10px] text-slate-500 mt-0.5">${k.sub}</p>
    </div>
  `).join('');

  renderCohortTable();
}

function renderCohortTable() {
  const tbody = document.getElementById('cohort-patients-tbody');
  if (!tbody || !state.cohortData) return;
  const q = (document.getElementById('cohort-search')?.value || '').toLowerCase();
  const filter = document.getElementById('cohort-filter')?.value || 'all';

  const rows = state.cohortData.patients.filter(p => {
    if (q && !p.full_name.toLowerCase().includes(q) && !p.physician.toLowerCase().includes(q)) return false;
    if (filter === 'critical' && p.risk_status !== 'critical') return false;
    if (filter === 'warning' && p.alerts.length === 0) return false;
    return true;
  });

  tbody.innerHTML = rows.map(p => {
    const statusDot = p.risk_status === 'critical' ? 'bg-rose-500' : (p.risk_status === 'warning' ? 'bg-amber-400' : 'bg-emerald-400');
    const alertBadges = p.alerts.length
      ? p.alerts.map(a => `
          <div class="px-2 py-1 rounded-lg border ${a.priority === 'high' ? 'border-rose-500/40 bg-rose-500/10 text-rose-300' : 'border-amber-500/40 bg-amber-500/10 text-amber-300'} text-[11px] mb-1">
            <strong>${a.title}</strong>
          </div>
        `).join('')
      : '<span class="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 text-[10px]">Stabile</span>';

    return `
      <tr class="hover:bg-slate-900/60 transition">
        <td class="py-2.5 pr-3">
          <div class="flex items-center gap-2">
            <span class="w-2 h-2 rounded-full ${statusDot} shrink-0"></span>
            <div>
              <p class="font-semibold text-white">${p.full_name} ${p.is_live_patient ? '<span class="text-[10px] text-cyan-400">(LIVE)</span>' : ''}</p>
              <p class="text-[10px] text-slate-400">${p.diabetes_type} • ${p.physician}</p>
            </div>
          </div>
        </td>
        <td class="py-2.5 px-2 font-mono-num font-bold text-slate-100">${Math.round(p.current_glucose)} ${p.trend_arrow}</td>
        <td class="py-2.5 px-2 font-mono-num">${p.tir}% / <span class="text-cyan-300">${p.titr}%</span></td>
        <td class="py-2.5 px-2 font-mono-num"><span class="${p.tbr >= 4 ? 'text-rose-400 font-bold' : ''}">${p.tbr}%</span> / ${p.cv}%</td>
        <td class="py-2.5 px-2 font-mono-num">${p.gmi}% / <span class="${p.gri > 40 ? 'text-amber-300 font-bold' : 'text-indigo-300'}">${p.gri}</span></td>
        <td class="py-2.5 px-2 text-[11px] text-slate-300">Stress ${p.stress_level}<br/>Sonno ${p.sleep_hours}h</td>
        <td class="py-2.5 pl-2">${alertBadges}</td>
      </tr>
    `;
  }).join('');
}

function sendDoctorQuickPrompt(text) {
  const inp = document.getElementById('doc-chat-input');
  inp.value = text;
  inp.form.dispatchEvent(new Event('submit', { cancelable: true }));
}

async function handleDoctorChatSubmit(e) {
  e.preventDefault();
  const inp = document.getElementById('doc-chat-input');
  const model = document.getElementById('doc-chat-model').value || 'gemma4:31b-cloud';
  const msg = inp.value.trim();
  if (!msg) return;

  inp.value = '';
  const btn = document.getElementById('doc-chat-send-btn');
  btn.disabled = true;

  const box = document.getElementById('doc-chat-messages');
  const uDiv = document.createElement('div');
  uDiv.className = 'flex justify-end';
  uDiv.innerHTML = `<div class="bg-indigo-500/20 border border-indigo-500/30 text-slate-100 rounded-xl px-3 py-2 max-w-[85%]">${msg}</div>`;
  box.appendChild(uDiv);

  const aDiv = document.createElement('div');
  aDiv.className = 'flex justify-start';
  aDiv.innerHTML = `<div class="bg-slate-900 border border-slate-800 text-slate-200 rounded-xl px-3 py-2 max-w-[92%] ai-prose"><span class="text-cyan-300">⏳ Analisi coorte e dati clinici...</span></div>`;
  box.appendChild(aDiv);
  const prose = aDiv.querySelector('.ai-prose');
  box.scrollTop = box.scrollHeight;

  let fullReply = '';
  const days = Number(document.getElementById('doc-days-select').value || 14);

  try {
    const res = await fetch('/api/doctor/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model,
        message: msg,
        scope: state.doctorScope,
        days,
        history: state.doctorChatHistory.slice(-6),
      }),
    });
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      const chunk = decoder.decode(value, { stream: true });
      for (const line of chunk.split('\n')) {
        if (!line.startsWith('data: ')) continue;
        try {
          const p = JSON.parse(line.slice(6));
          if (p.error) prose.innerHTML = `<span class="text-rose-400">${p.error}</span>`;
          else if (p.token) {
            fullReply += p.token;
            prose.innerHTML = typeof marked !== 'undefined' ? marked.parse(fullReply) : fullReply;
            box.scrollTop = box.scrollHeight;
          }
        } catch {}
      }
    }
    state.doctorChatHistory.push({ role: 'user', content: msg }, { role: 'assistant', content: fullReply });
  } catch (err) {
    prose.innerHTML = `<span class="text-rose-400">Errore: ${err.message}</span>`;
  } finally {
    btn.disabled = false;
  }
}

// --- Endocrinology Physician Backoffice ---
async function loadDoctorOverview(days = 14) {
  await loadCohortDashboard(days);
  const res = await fetch(`/api/doctor/overview?days=${days}`);
  const data = await res.json();
  const rep = data.report;
  if (!rep || rep.error) return;

  const p = rep.patient;
  const b = rep.base_metrics;
  const k = rep.endocrinology_kpis;
  const w = rep.wearable_summary;

  document.getElementById('doc-patient-header').textContent = `Cartella Endocrinologica — ${p.name} (${p.diabetes_type}, ${p.age} anni)`;
  document.getElementById('doc-sensor-active').textContent = `Sensore Attivo ${k.sensor_active_pct}%`;
  document.getElementById('doc-gri').textContent = k.gri;
  document.getElementById('doc-gri-zone').textContent = k.gri_zone;
  document.getElementById('doc-titr').textContent = `${k.titr_70_140}%`;
  document.getElementById('doc-tir-tbr').textContent = `${b.tir.in_range}% / ${(b.tir.low + b.tir.very_low).toFixed(1)}%`;
  document.getElementById('doc-gmi').textContent = `${b.gmi}%`;
  document.getElementById('doc-ifcc').textContent = `${b.a1c_ifcc} mmol/mol • 90g: ${b.a1c_projection.projected_90d}%`;
  document.getElementById('doc-tdd').textContent = `${k.tdd} U/die`;
  document.getElementById('doc-tdd-split').textContent = `Basale ${k.basal_pct}% / Bolo ${k.bolus_pct}%`;

  const matrix = [
    { label: 'CV% (Target <36%)', val: `${b.cv}%`, sub: `SD ${b.sd} mg/dL` },
    { label: 'MAGE', val: `${b.mage}`, sub: 'mg/dL escursione' },
    { label: 'MODD (Inter-day)', val: `${k.modd}`, sub: 'mg/dL variabilità' },
    { label: 'CONGA-2h', val: `${k.conga_2h}`, sub: 'mg/dL intra-day' },
    { label: 'LBGI / HBGI', val: `${b.lbgi} / ${b.hbgi}`, sub: `BGRI ${k.bgri}` },
    { label: 'ADRR (Kovatchev)', val: `${k.adrr}`, sub: 'Rischio giornaliero' },
    { label: 'Δ Post-Prandiale 2h', val: `+${k.post_prandial_delta}`, sub: 'mg/dL picco medio' },
    { label: 'Notte (00–06) Media', val: `${k.nocturnal_mean}`, sub: `Min ${k.nocturnal_min} • CV ${k.nocturnal_cv}%` },
    { label: 'TAR >180 / >250', val: `${(b.tir.high + b.tir.very_high).toFixed(1)}%`, sub: `L2 (>250): ${b.tir.very_high}%` },
    { label: 'TBR <70 / <54', val: `${(b.tir.low + b.tir.very_low).toFixed(1)}%`, sub: `L2 (<54): ${b.tir.very_low}%` },
    { label: 'Ratio I:C / ISF', val: `1:${p.carb_ratio}g`, sub: `ISF ${p.isf} mg/dL/U` },
    { label: 'Wearable Stress/Sonno', val: `${w.avg_stress}/100`, sub: `${w.avg_sleep_hours}h • HRV ${w.avg_hrv}ms` },
  ];
  document.getElementById('doc-kpi-matrix').innerHTML = matrix.map(m => `
    <div class="bg-slate-900/80 border border-slate-800 rounded-xl p-3">
      <p class="text-[10px] text-slate-400">${m.label}</p>
      <p class="font-mono-num text-base font-bold text-white mt-0.5">${m.val}</p>
      <p class="text-[10px] text-slate-500 mt-0.5">${m.sub}</p>
    </div>
  `).join('');

  const notifList = document.getElementById('doc-notifications-list');
  const pStyle = {
    high: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
    medium: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
    info: 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300',
  };
  if (!rep.notifications.length) {
    notifList.innerHTML = '<p class="text-xs text-slate-500">Nessuna notifica clinica prioritaria.</p>';
  } else {
    notifList.innerHTML = rep.notifications.map(n => `
      <div class="rounded-xl border p-3 ${pStyle[n.priority] || pStyle.info} text-xs">
        <div class="flex items-center justify-between">
          <span class="font-bold">${n.title}</span>
          <span class="text-[10px] uppercase px-1.5 py-0.5 rounded bg-black/30">${n.category}</span>
        </div>
        <p class="mt-1 opacity-90">${n.detail}</p>
      </div>
    `).join('');
  }

  const notesList = document.getElementById('doc-notes-list');
  if (!data.notes || !data.notes.length) {
    notesList.innerHTML = '<p class="text-xs text-slate-500">Nessuna nota salvata.</p>';
  } else {
    notesList.innerHTML = data.notes.map(n => `
      <div class="bg-slate-900/70 border border-slate-800 rounded-xl p-2.5 text-xs">
        <div class="flex justify-between text-[10px] text-slate-400 mb-1">
          <span>${n.author} ${n.model ? `(${n.model})` : ''}</span>
          <span>${fmtDateTime(n.timestamp)}</span>
        </div>
        <div class="text-slate-200 line-clamp-3">${n.content}</div>
      </div>
    `).join('');
  }
}

async function generateDoctorAdvice() {
  const model = document.getElementById('doc-ollama-model').value || 'gemma4:31b-cloud';
  const query = document.getElementById('doc-custom-query').value;
  const days = Number(document.getElementById('doc-days-select').value || 14);
  const btn = document.getElementById('doc-gen-btn');
  const box = document.getElementById('doc-advice-box');

  btn.disabled = true;
  btn.textContent = '⏳ Analisi AI in corso...';
  box.innerHTML = '<span class="text-indigo-300">Elaborazione KPI endocrinologici con Ollama...</span>';

  try {
    const res = await fetch('/api/doctor/recommendations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model, query, days, save_note: true }),
    });
    const data = await res.json();
    box.innerHTML = typeof marked !== 'undefined' ? marked.parse(data.recommendation || '') : data.recommendation;
    await loadDoctorOverview(days);
  } catch (err) {
    box.innerHTML = `<span class="text-rose-400">Errore: ${err.message}</span>`;
  } finally {
    btn.disabled = false;
    btn.textContent = '✨ Genera Consigli';
  }
}

async function loadChatHistory() {
  const res = await fetch('/api/assistant/history');
  const data = await res.json();
  const box = document.getElementById('chat-messages');
  if (!data.messages || data.messages.length === 0) return;
  box.innerHTML = '';
  data.messages.forEach(m => appendChatBubble(m.role, m.content, m.model));
}

async function clearChatHistory() {
  await fetch('/api/assistant/history', { method: 'DELETE' });
  document.getElementById('chat-messages').innerHTML = `
    <div class="bg-slate-900/70 border border-slate-800 rounded-2xl p-4 text-xs text-slate-300 max-w-2xl">
      Cronologia azzerata. Chiedimi pure qualsiasi consiglio su pasti, insulina o trend!
    </div>
  `;
}

async function previewAssistantContext() {
  const res = await fetch('/api/assistant/context');
  const data = await res.json();
  document.getElementById('context-preview-text').textContent = data.context;
  document.getElementById('context-modal').classList.remove('hidden');
}

function appendChatBubble(role, content, model = '') {
  const box = document.getElementById('chat-messages');
  const wrap = document.createElement('div');
  wrap.className = role === 'user' ? 'flex justify-end' : 'flex justify-start';

  const bubble = document.createElement('div');
  if (role === 'user') {
    bubble.className = 'bg-cyan-500/20 border border-cyan-500/30 text-slate-100 rounded-2xl rounded-tr-sm px-4 py-2.5 text-sm max-w-[85%] md:max-w-xl';
    bubble.textContent = content;
  } else {
    bubble.className = 'bg-slate-900/85 border border-slate-800 text-slate-200 rounded-2xl rounded-tl-sm px-4 py-3 text-sm max-w-[92%] md:max-w-2xl ai-prose';
    const rendered = typeof marked !== 'undefined' ? marked.parse(content) : content;
    bubble.innerHTML = `${model ? `<div class="text-[10px] text-purple-400 font-mono-num mb-1">Modello: ${model}</div>` : ''}<div class="prose-body">${rendered}</div>`;
  }
  wrap.appendChild(bubble);
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;
  return bubble;
}

function sendQuickPrompt(text) {
  document.getElementById('chat-input').value = text;
  document.getElementById('chat-input').form.dispatchEvent(new Event('submit', { cancelable: true }));
}

async function handleChatSubmit(e) {
  e.preventDefault();
  const input = document.getElementById('chat-input');
  const model = document.getElementById('ollama-model-select').value;
  const msg = input.value.trim();
  if (!msg) return;
  if (!model) {
    alert('Seleziona un modello Ollama disponibile.');
    return;
  }

  input.value = '';
  const sendBtn = document.getElementById('chat-send-btn');
  sendBtn.disabled = true;

  appendChatBubble('user', msg);
  const aiBubble = appendChatBubble('assistant', '⏳ Analisi dei dati CGM e generazione risposta...', model);
  const proseBody = aiBubble.querySelector('.prose-body');
  let fullText = '';

  try {
    const res = await fetch('/api/assistant/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model, message: msg }),
    });
    const reader = res.body.getReader();
    const decoder = new TextDecoder();

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      const chunk = decoder.decode(value, { stream: true });
      for (const line of chunk.split('\n')) {
        if (!line.startsWith('data: ')) continue;
        try {
          const payload = JSON.parse(line.slice(6));
          if (payload.error) {
            proseBody.innerHTML = `<span class="text-rose-400">${payload.error}</span>`;
          } else if (payload.token) {
            fullText += payload.token;
            proseBody.innerHTML = typeof marked !== 'undefined' ? marked.parse(fullText) : fullText;
            const box = document.getElementById('chat-messages');
            box.scrollTop = box.scrollHeight;
          }
        } catch {}
      }
    }
  } catch (err) {
    proseBody.innerHTML = `<span class="text-rose-400">Errore di rete: ${err.message}</span>`;
  } finally {
    sendBtn.disabled = false;
  }
}

// --- Live 1-second Countdown & 30-second Auto-Refresh ---
setInterval(() => {
  if (state.profile?.simulation_paused) return;
  state.countdown = Math.max(0, state.countdown - 1);
  document.getElementById('hero-countdown').textContent = `${state.countdown}s`;
  document.getElementById('sidebar-countdown').textContent = `${state.countdown}s`;
  document.getElementById('sidebar-progress').style.width = `${(state.countdown / 30) * 100}%`;
  if (state.countdown === 0) {
    state.countdown = 30;
    setTimeout(refreshAll, 1200);
  }
}, 1000);

// Periodic sync every 15s to stay aligned with backend 30s ticker
setInterval(refreshAll, 15000);

// Initial Boot
(async function init() {
  await refreshAll();
  await loadOllamaModels();
  await loadChatHistory();
})();
