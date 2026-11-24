const mState = {
  scope: 'institute',
  days: 14,
  cohort: null,
  currentPatientId: 1,
  currentRecord: null,
  chatHistory: [],
  charts: { agp: null, tir: null, radar: null },
};

function switchMedicoView(view) {
  ['cohort', 'record', 'ai'].forEach(v => {
    document.getElementById(`view-${v}`).classList.toggle('hidden', v !== view);
    const btn = document.getElementById(`med-tab-${v}`);
    btn.className = v === view
      ? 'px-3 py-1.5 rounded-lg bg-indigo-500/25 text-indigo-200 font-medium'
      : 'px-3 py-1.5 rounded-lg text-slate-400 hover:text-white';
  });
  if (view === 'record' && !mState.currentRecord) {
    openPatientRecord(mState.currentPatientId);
  }
}

async function loadOllamaModels() {
  try {
    const res = await fetch('/api/ollama/models');
    const data = await res.json();
    const opts = (data.available && data.models.length)
      ? data.models.map(m => `<option value="${m.name}">🦙 ${m.name}</option>`).join('')
      : '<option value="gemma4:31b-cloud">🦙 gemma4:31b-cloud</option>';
    document.getElementById('rec-ollama-model').innerHTML = opts;
    document.getElementById('ai-ollama-model').innerHTML = opts;
  } catch {}
}

async function setScope(scope) {
  mState.scope = scope;
  document.getElementById('scope-inst').className = scope === 'institute'
    ? 'px-3 py-1.5 rounded-lg bg-cyan-500/20 text-cyan-300 font-medium'
    : 'px-3 py-1.5 rounded-lg text-slate-400 hover:text-white';
  document.getElementById('scope-mine').className = scope === 'my_patients'
    ? 'px-3 py-1.5 rounded-lg bg-cyan-500/20 text-cyan-300 font-medium'
    : 'px-3 py-1.5 rounded-lg text-slate-400 hover:text-white';
  await loadCohort();
}

async function refreshCohortAndRecord() {
  mState.days = Number(document.getElementById('med-days-select').value || 14);
  await loadCohort();
  if (!document.getElementById('view-record').classList.contains('hidden')) {
    await openPatientRecord(mState.currentPatientId);
  }
}

async function loadCohort() {
  const res = await fetch(`/api/doctor/cohort?scope=${mState.scope}&days=${mState.days}`);
  const data = await res.json();
  mState.cohort = data;
  const s = data.summary;

  document.getElementById('cohort-heading').textContent = mState.scope === 'institute'
    ? `Dashboard Cumulata Istituto — ${s.institute}`
    : `I Miei Pazienti — ${s.physician}`;

  const kpis = [
    { label: 'Pazienti Totali', val: s.total_patients, color: 'text-white', sub: `${s.patients_with_alerts} con alert` },
    { label: 'Alert Critici', val: s.critical_alerts_total, color: s.critical_alerts_total > 0 ? 'text-rose-400' : 'text-emerald-300', sub: 'Priorità alta' },
    { label: 'A Target (TIR ≥70%)', val: `${s.patients_on_target_pct}%`, color: 'text-emerald-300', sub: `Media TIR ${s.avg_tir}%` },
    { label: 'Media TITR (70–140)', val: `${s.avg_titr}%`, color: 'text-cyan-300', sub: `CV medio ${s.avg_cv}%` },
    { label: 'Media GMI / GRI', val: `${s.avg_gmi}%`, color: 'text-indigo-300', sub: `GRI medio ${s.avg_gri}` },
    { label: 'Copertura Sensore', val: `${s.avg_sensor_active}%`, color: 'text-sky-300', sub: 'Media coorte' },
  ];
  document.getElementById('cohort-kpis').innerHTML = kpis.map(k => `
    <div class="glass-card p-3.5">
      <p class="text-[11px] text-slate-400">${k.label}</p>
      <p class="font-mono-num text-2xl font-bold ${k.color} mt-0.5">${k.val}</p>
      <p class="text-[10px] text-slate-500 mt-0.5">${k.sub}</p>
    </div>
  `).join('');

  const zBadges = Object.entries(s.gri_zone_distribution).map(([z, cnt]) => `
    <span class="px-2.5 py-1 rounded-lg bg-slate-900 border border-slate-800 text-slate-300 font-mono-num">${z}: <strong>${cnt}</strong></span>
  `).join('');
  document.getElementById('gri-zone-badges').innerHTML = zBadges;

  renderPatientsTable();
}

function renderPatientsTable() {
  const tbody = document.getElementById('patients-tbody');
  if (!tbody || !mState.cohort) return;
  const q = (document.getElementById('patient-search').value || '').toLowerCase();
  const f = document.getElementById('patient-filter').value;

  const list = mState.cohort.patients.filter(p => {
    if (q) {
      const hay = `${p.full_name} ${p.diabetes_type} ${p.physician} ${p.unit_ward}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (f === 'critical' && p.risk_status !== 'critical') return false;
    if (f === 'warning' && p.alerts.length === 0) return false;
    if (f === 'stable' && p.alerts.length > 0) return false;
    return true;
  });

  tbody.innerHTML = list.map(p => {
    const dot = p.risk_status === 'critical' ? 'bg-rose-500' : (p.risk_status === 'warning' ? 'bg-amber-400' : 'bg-emerald-400');
    const alertsHtml = p.alerts.length
      ? p.alerts.map(a => `<span class="inline-block px-2 py-0.5 rounded-md border ${a.priority === 'high' ? 'border-rose-500/40 bg-rose-500/10 text-rose-300' : 'border-amber-500/40 bg-amber-500/10 text-amber-300'} text-[10px] mr-1 mb-1">${a.title}</span>`).join('')
      : '<span class="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 text-[10px]">Stabile</span>';

    return `
      <tr class="hover:bg-slate-900/60 transition cursor-pointer" onclick="openPatientRecord(${p.id})">
        <td class="py-3 pr-3">
          <div class="flex items-center gap-2">
            <span class="w-2.5 h-2.5 rounded-full ${dot} shrink-0"></span>
            <div>
              <p class="font-semibold text-white">${p.full_name} ${p.is_live_patient ? '<span class="text-[10px] text-cyan-400">(LIVE)</span>' : ''}</p>
              <p class="text-[10px] text-slate-400">${p.age}a • ${p.diabetes_type} • ${p.physician}</p>
            </div>
          </div>
        </td>
        <td class="py-3 px-2 font-mono-num font-bold text-slate-100">${Math.round(p.current_glucose)} ${p.trend_arrow}</td>
        <td class="py-3 px-2 font-mono-num">${p.tir}% / <span class="text-cyan-300">${p.titr}%</span></td>
        <td class="py-3 px-2 font-mono-num"><span class="${p.tbr >= 4 ? 'text-rose-400 font-bold' : ''}">${p.tbr}%</span> / ${p.cv}%</td>
        <td class="py-3 px-2 font-mono-num">${p.gmi}% / <span class="${p.gri > 40 ? 'text-amber-300 font-bold' : 'text-indigo-300'}">${p.gri}</span></td>
        <td class="py-3 px-2 text-[11px] text-slate-300">Stress ${p.stress_level}<br/>Sonno ${p.sleep_hours}h</td>
        <td class="py-3 px-2 max-w-xs">${alertsHtml}</td>
        <td class="py-3 pl-2 text-right">
          <button onclick="event.stopPropagation(); openPatientRecord(${p.id})" class="px-3 py-1.5 rounded-lg bg-indigo-500/20 hover:bg-indigo-500/35 border border-indigo-500/30 text-indigo-200 text-xs font-medium">Apri Cartella →</button>
        </td>
      </tr>
    `;
  }).join('');
}

async function openPatientRecord(patientId) {
  mState.currentPatientId = patientId;
  const res = await fetch(`/api/doctor/patients/${patientId}?days=${mState.days}`);
  const data = await res.json();
  mState.currentRecord = data;
  const p = data.patient;
  const lr = data.live_report;
  const lv = data.latest_vital;

  document.getElementById('rec-title').textContent = `Cartella Clinica — ${p.full_name}`;
  document.getElementById('rec-subtitle').textContent = `${p.diabetes_type} • ${p.age} anni • ${p.physician} (${p.unit_ward})`;
  document.getElementById('rec-live-badge').classList.toggle('hidden', !p.is_live_patient);

  // Alerts
  const alertsBox = document.getElementById('rec-alerts-box');
  alertsBox.innerHTML = (p.alerts && p.alerts.length)
    ? p.alerts.map(a => `
        <div class="glass-card p-3 border ${a.priority === 'high' ? 'border-rose-500/40 bg-rose-500/10 text-rose-200' : 'border-amber-500/40 bg-amber-500/10 text-amber-200'} text-xs flex items-center justify-between">
          <div><strong>⚠️ ${a.title}</strong> — ${a.detail}</div>
        </div>
      `).join('')
    : '';

  // Sensor & Wearable Grid
  const endo = lr?.endocrinology_kpis;
  const sensorItems = [
    { label: 'Glicemia Attuale', val: `${Math.round(p.current_glucose)} ${p.trend_arrow}`, sub: 'mg/dL' },
    { label: 'TIR / TITR', val: `${p.tir}% / ${p.titr}%`, sub: 'Target 70-180 / 70-140' },
    { label: 'GMI / GRI', val: `${p.gmi}% / ${p.gri}`, sub: p.gri_zone },
    { label: 'CV% / TBR', val: `${p.cv}% / ${p.tbr}%`, sub: 'Variabilità / Ipo' },
    { label: 'TDD Insulina', val: `${p.tdd} U/die`, sub: endo ? `Basale ${endo.basal_pct}%` : `Basale ${p.basal_units}U` },
    { label: 'Sensore Attivo', val: `${p.sensor_active_pct}%`, sub: 'Copertura CGM' },
    { label: 'FC / HRV', val: `${lv?.heart_rate ?? p.hr} / ${lv?.hrv ?? p.hrv}`, sub: 'bpm / ms' },
    { label: 'Stress Wearable', val: `${lv?.stress_level ?? p.stress_level}/100`, sub: 'Smartwatch' },
    { label: 'Sonno Notturno', val: `${lv?.sleep_hours ?? p.sleep_hours}h`, sub: lv ? `Score ${lv.sleep_score}/100` : 'Wearable' },
    { label: 'SpO2 / PA', val: `${lv?.spo2 ?? p.spo2}%`, sub: `${lv?.systolic_bp ?? p.bp_sys}/${lv?.diastolic_bp ?? p.bp_dia} mmHg` },
    { label: 'MODD / CONGA-2h', val: endo ? `${endo.modd} / ${endo.conga_2h}` : '24.5 / 28.0', sub: 'mg/dL' },
    { label: 'Δ Post-Prandiale', val: endo ? `+${endo.post_prandial_delta}` : '+42.0', sub: 'mg/dL a 2h' },
  ];
  document.getElementById('rec-sensor-grid').innerHTML = sensorItems.map(it => `
    <div class="bg-slate-900/80 border border-slate-800 rounded-xl p-3">
      <p class="text-[10px] text-slate-400">${it.label}</p>
      <p class="font-mono-num text-base font-bold text-white mt-0.5">${it.val}</p>
      <p class="text-[10px] text-slate-500 mt-0.5">${it.sub}</p>
    </div>
  `).join('');

  // Editable form
  document.getElementById('ed-name').value = p.full_name;
  document.getElementById('ed-age').value = p.age;
  document.getElementById('ed-type').value = p.diabetes_type;
  document.getElementById('ed-doc').value = p.physician;
  document.getElementById('ed-ward').value = p.unit_ward;
  document.getElementById('ed-tlow').value = p.target_low;
  document.getElementById('ed-thigh').value = p.target_high;
  document.getElementById('ed-ic').value = p.carb_ratio;
  document.getElementById('ed-isf').value = p.isf;
  document.getElementById('ed-basal').value = p.basal_units;
  document.getElementById('ed-notes').value = p.clinical_notes || '';

  // Medications
  const medsBox = document.getElementById('rec-meds-list');
  medsBox.innerHTML = data.medications.length
    ? data.medications.map(m => `
        <div class="bg-slate-900/80 border ${m.active ? 'border-slate-800' : 'border-slate-800/40 opacity-55'} rounded-xl p-2.5 flex items-center justify-between gap-2 text-xs">
          <div>
            <p class="font-semibold text-white">${m.name} <span class="text-[10px] px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-300">${m.category}</span></p>
            <p class="text-[11px] text-slate-400">${m.dosage} • ${m.schedule}</p>
          </div>
          <div class="flex gap-1.5">
            <button onclick="toggleMedication(${m.id}, ${m.active ? 'false' : 'true'})" class="px-2 py-1 rounded bg-slate-800 text-[11px] text-slate-300">${m.active ? 'Sospendi' : 'Attiva'}</button>
            <button onclick="deleteMedication(${m.id})" class="px-2 py-1 rounded bg-rose-500/15 text-[11px] text-rose-300">✕</button>
          </div>
        </div>
      `).join('')
    : '<p class="text-xs text-slate-500">Nessun medicinale registrato.</p>';

  // Labs
  const labsBox = document.getElementById('rec-labs-list');
  labsBox.innerHTML = data.labs.length
    ? data.labs.map(l => `
        <div class="bg-slate-900/80 border border-slate-800 rounded-xl p-2.5 flex items-center justify-between gap-2 text-xs">
          <div>
            <p class="font-semibold text-white">${l.test_name}: <span class="font-mono-num text-emerald-300">${l.value} ${l.unit}</span></p>
            <p class="text-[10px] text-slate-400">Data: ${l.test_date} • Rif: ${l.ref_range || 'N/D'}</p>
          </div>
          <button onclick="deleteLab(${l.id})" class="px-2 py-1 rounded bg-rose-500/15 text-[11px] text-rose-300">✕</button>
        </div>
      `).join('')
    : '<p class="text-xs text-slate-500">Nessuna analisi registrata.</p>';

  // Therapeutic Decision Support Cards
  const ds = data.decision_support;
  const cdssBox = document.getElementById('rec-cdss-cards');
  if (cdssBox && ds?.options) {
    const pCol = {
      high: 'border-rose-500/40 bg-rose-500/10',
      medium: 'border-amber-500/40 bg-amber-500/10',
      low: 'border-emerald-500/40 bg-emerald-500/10',
    };
    cdssBox.innerHTML = ds.options.map(o => `
      <div class="rounded-xl border p-3.5 ${pCol[o.priority] || pCol.low} text-xs space-y-1.5">
        <div class="flex items-center justify-between">
          <span class="font-bold text-white">${o.title}</span>
          <span class="text-[10px] px-2 py-0.5 rounded-full bg-black/30 text-slate-200">${o.category}</span>
        </div>
        <p class="text-slate-300"><strong>Razionale:</strong> ${o.rationale}</p>
        <p class="text-cyan-200"><strong>Indicazione:</strong> ${o.action}</p>
        <p class="text-[10px] text-slate-400">Evidenza: ${o.evidence}</p>
      </div>
    `).join('');
  }

  switchMedicoView('record');
  renderRecordCharts(p, ds);
}

function renderRecordCharts(p, ds) {
  // 1. 24h AGP Chart
  const agp = ds?.modal_agp || [];
  const agpCtx = document.getElementById('recAgpChart').getContext('2d');
  if (mState.charts.agp) mState.charts.agp.destroy();
  mState.charts.agp = new Chart(agpCtx, {
    type: 'line',
    data: {
      labels: agp.map(a => a.label),
      datasets: [
        { label: 'P90', data: agp.map(a => a.p90), borderColor: 'transparent', backgroundColor: 'rgba(99, 102, 241, 0.16)', fill: '+1', pointRadius: 0, tension: 0.35 },
        { label: 'P10', data: agp.map(a => a.p10), borderColor: 'transparent', pointRadius: 0, fill: false, tension: 0.35 },
        { label: 'Mediana P50', data: agp.map(a => a.p50), borderColor: '#22d3ee', borderWidth: 2.5, pointRadius: 0, tension: 0.35 },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { labels: { color: '#94a3b8', filter: i => i.text.includes('Mediana') } } },
      scales: {
        x: { ticks: { color: '#64748b', maxTicksLimit: 8 }, grid: { color: 'rgba(148,163,184,0.06)' } },
        y: { min: 40, suggestedMax: 240, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
      },
    },
  });

  // 2. ATTD Distribution Doughnut
  const tirCtx = document.getElementById('recTirChart').getContext('2d');
  if (mState.charts.tir) mState.charts.tir.destroy();
  mState.charts.tir = new Chart(tirCtx, {
    type: 'doughnut',
    data: {
      labels: ['TBR (<70)', 'TIR (70-180)', 'TAR (>180)'],
      datasets: [{
        data: [p.tbr, p.tir, p.tar],
        backgroundColor: ['#f43f5e', '#10b981', '#f59e0b'],
        borderColor: '#0f172a',
        borderWidth: 2,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: '62%',
      plugins: { legend: { position: 'bottom', labels: { color: '#94a3b8', boxWidth: 10, font: { size: 11 } } } },
    },
  });

  // 3. Health & Metabolic Radar
  const radarCtx = document.getElementById('recRadarChart').getContext('2d');
  if (mState.charts.radar) mState.charts.radar.destroy();
  const stability = Math.max(0, Math.min(100, 100 - p.cv));
  const stressRes = Math.max(0, Math.min(100, 100 - p.stress_level));
  const sleepPct = Math.max(0, Math.min(100, (p.sleep_hours / 8.0) * 100));
  mState.charts.radar = new Chart(radarCtx, {
    type: 'radar',
    data: {
      labels: ['TIR', 'TITR', 'Stabilità', 'Sonno', 'Resilienza Stress', 'Sensore %'],
      datasets: [{
        label: p.full_name,
        data: [p.tir, p.titr, stability, sleepPct, stressRes, p.sensor_active_pct],
        backgroundColor: 'rgba(99, 102, 241, 0.22)',
        borderColor: '#818cf8',
        borderWidth: 2,
        pointBackgroundColor: '#22d3ee',
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        r: {
          min: 0,
          max: 100,
          ticks: { display: false },
          grid: { color: 'rgba(148,163,184,0.15)' },
          angleLines: { color: 'rgba(148,163,184,0.15)' },
          pointLabels: { color: '#cbd5e1', font: { size: 10 } },
        },
      },
    },
  });
}

async function savePatientRecord(e) {
  e.preventDefault();
  await fetch(`/api/doctor/patients/${mState.currentPatientId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      full_name: document.getElementById('ed-name').value,
      age: Number(document.getElementById('ed-age').value),
      diabetes_type: document.getElementById('ed-type').value,
      physician: document.getElementById('ed-doc').value,
      unit_ward: document.getElementById('ed-ward').value,
      target_low: Number(document.getElementById('ed-tlow').value),
      target_high: Number(document.getElementById('ed-thigh').value),
      carb_ratio: Number(document.getElementById('ed-ic').value),
      isf: Number(document.getElementById('ed-isf').value),
      basal_units: Number(document.getElementById('ed-basal').value),
      clinical_notes: document.getElementById('ed-notes').value,
    }),
  });
  await refreshCohortAndRecord();
  alert('Cartella clinica salvata con successo!');
}

async function addMedication(e) {
  e.preventDefault();
  await fetch(`/api/doctor/patients/${mState.currentPatientId}/medications`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      name: document.getElementById('med-name').value,
      category: document.getElementById('med-cat').value,
      dosage: document.getElementById('med-dose').value,
      schedule: document.getElementById('med-sched').value,
    }),
  });
  e.target.reset();
  await openPatientRecord(mState.currentPatientId);
}

async function toggleMedication(medId, active) {
  await fetch(`/api/doctor/medications/${medId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ active }),
  });
  await openPatientRecord(mState.currentPatientId);
}

async function deleteMedication(medId) {
  await fetch(`/api/doctor/medications/${medId}`, { method: 'DELETE' });
  await openPatientRecord(mState.currentPatientId);
}

async function addLab(e) {
  e.preventDefault();
  await fetch(`/api/doctor/patients/${mState.currentPatientId}/labs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      test_name: document.getElementById('lab-name').value,
      test_date: document.getElementById('lab-date').value,
      value: document.getElementById('lab-val').value,
      unit: document.getElementById('lab-unit').value,
    }),
  });
  e.target.reset();
  await openPatientRecord(mState.currentPatientId);
}

async function deleteLab(labId) {
  await fetch(`/api/doctor/labs/${labId}`, { method: 'DELETE' });
  await openPatientRecord(mState.currentPatientId);
}

async function generateRecordAdvice(customPrompt = '') {
  const model = document.getElementById('rec-ollama-model').value || 'gemma4:31b-cloud';
  const box = document.getElementById('rec-ai-box');
  const btn = document.getElementById('rec-ai-btn');
  const p = mState.currentRecord?.patient;
  btn.disabled = true;
  btn.textContent = '⏳ Analisi...';
  box.innerHTML = '<span class="text-cyan-300">Analisi cartella clinica in corso con Ollama...</span>';

  const baseInfo = p
    ? `Paziente: ${p.full_name} (${p.diabetes_type}, Glicemia ${p.current_glucose}, TIR ${p.tir}%, TITR ${p.titr}%, TBR ${p.tbr}%, TAR ${p.tar}%, GRI ${p.gri}, TDD ${p.tdd}U, I:C 1:${p.carb_ratio}, ISF ${p.isf}, Stress ${p.stress_level}/100, Sonno ${p.sleep_hours}h). `
    : '';
  const query = customPrompt
    ? `${baseInfo}${customPrompt}`
    : `${baseInfo}Analizza nello specifico la cartella clinica e suggerisci modifiche terapeutiche su insulina, farmaci, possibili integrazioni e stile di vita.`;

  try {
    const res = await fetch('/api/doctor/recommendations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model, query, days: mState.days, save_note: true }),
    });
    const data = await res.json();
    box.innerHTML = typeof marked !== 'undefined' ? marked.parse(data.recommendation || '') : data.recommendation;
  } catch (err) {
    box.innerHTML = `<span class="text-rose-400">Errore: ${err.message}</span>`;
  } finally {
    btn.disabled = false;
    btn.textContent = '✨ Analizza Paziente';
  }
}

function sendAiQuick(text) {
  const inp = document.getElementById('med-chat-input');
  inp.value = text;
  inp.form.dispatchEvent(new Event('submit', { cancelable: true }));
}

async function handleMedChatSubmit(e) {
  e.preventDefault();
  const inp = document.getElementById('med-chat-input');
  const model = document.getElementById('ai-ollama-model').value || 'gemma4:31b-cloud';
  const msg = inp.value.trim();
  if (!msg) return;

  inp.value = '';
  const btn = document.getElementById('med-chat-btn');
  btn.disabled = true;

  const box = document.getElementById('med-chat-messages');
  const uDiv = document.createElement('div');
  uDiv.className = 'flex justify-end';
  uDiv.innerHTML = `<div class="bg-indigo-500/20 border border-indigo-500/30 text-slate-100 rounded-2xl px-4 py-2.5 max-w-[85%]">${msg}</div>`;
  box.appendChild(uDiv);

  const aDiv = document.createElement('div');
  aDiv.className = 'flex justify-start';
  aDiv.innerHTML = `<div class="bg-slate-900 border border-slate-800 text-slate-200 rounded-2xl px-4 py-3 max-w-[92%] ai-prose"><span class="text-cyan-300">⏳ Interrogazione coorte & cartelle...</span></div>`;
  box.appendChild(aDiv);
  const prose = aDiv.querySelector('.ai-prose');
  box.scrollTop = box.scrollHeight;

  let fullReply = '';
  try {
    const res = await fetch('/api/doctor/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model,
        message: msg,
        scope: mState.scope,
        days: mState.days,
        history: mState.chatHistory.slice(-6),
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
    mState.chatHistory.push({ role: 'user', content: msg }, { role: 'assistant', content: fullReply });
  } catch (err) {
    prose.innerHTML = `<span class="text-rose-400">Errore: ${err.message}</span>`;
  } finally {
    btn.disabled = false;
  }
}

(async function initMedico() {
  await loadOllamaModels();
  await loadCohort();
})();
