const mState = {
  scope: 'institute',
  days: 14,
  cohort: null,
  currentPatientId: 1,
  currentRecord: null,
  chatHistory: [],
  ollamaAvailable: false,
  charts: { agp: null, tir: null, radar: null },
};

let noticeTimer = null;

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function isSafeSanitizedUrl(rawUrl) {
  const decoded = String(rawUrl ?? '')
    .replace(/&#(\d+);?/gi, (_, d) => String.fromCharCode(Number(d)))
    .replace(/&#x([0-9a-f]+);?/gi, (_, h) => String.fromCharCode(parseInt(h, 16)))
    .replace(/&tab;/gi, '\t')
    .replace(/&newline;/gi, '\n')
    .replace(/&colon;/gi, ':');
  const cleanVal = decoded.replace(/[\u0000-\u0020\u007f]+/g, '').toLowerCase();
  if (!cleanVal) return true;
  if (
    cleanVal.startsWith('javascript:') ||
    cleanVal.startsWith('vbscript:') ||
    cleanVal.startsWith('data:text/html') ||
    cleanVal.startsWith('data:image/svg+xml') ||
    cleanVal.startsWith('data:')
  ) {
    return false;
  }
  if (/^(https?:|mailto:|\/|#)/.test(cleanVal)) return true;
  return !/^[a-z][a-z0-9+.-]*:/.test(cleanVal);
}

const SANITIZE_BLOCKED_TAGS = new Set(['script', 'iframe', 'object', 'embed', 'link', 'style', 'meta', 'base', 'form', 'svg', 'math', 'template', 'noscript', 'noembed', 'noframes', 'xmp', 'plaintext', 'textarea', 'title']);
const SANITIZE_BLOCKED_CONTAINER_TAGS = new Set(['script', 'iframe', 'object', 'style', 'form', 'svg', 'math', 'template', 'noscript', 'noembed', 'noframes', 'xmp', 'plaintext', 'textarea', 'title']);
const SANITIZE_URL_ATTRS = new Set(['href', 'src', 'xlink:href', 'formaction', 'action', 'poster', 'data']);

function sanitizeHtmlTagAttributes(tagText) {
  const m = tagText.match(/^<\s*(\/?)\s*([a-zA-Z0-9:-]+)([\s\S]*?)(\/?)\s*>$/);
  if (!m) return '';
  const isClosing = m[1] === '/';
  const tagName = m[2];
  const attrStr = m[3] || '';
  const selfClose = m[4] === '/' ? ' /' : '';
  if (isClosing) return `</${tagName}>`;

  let outAttrs = '';
  let i = 0;
  const len = attrStr.length;
  while (i < len) {
    while (i < len && /[\s/]/.test(attrStr[i])) i++;
    if (i >= len) break;
    const nameStart = i;
    while (i < len && !/[\s=/>]/.test(attrStr[i])) i++;
    const rawName = attrStr.slice(nameStart, i);
    if (!rawName) {
      i++;
      continue;
    }
    const lowerName = rawName.toLowerCase();

    let ws = i;
    while (ws < len && /\s/.test(attrStr[ws])) ws++;

    let hasVal = false;
    let rawVal = '';
    let quotedVal = '';
    if (ws < len && attrStr[ws] === '=') {
      hasVal = true;
      let vIdx = ws + 1;
      while (vIdx < len && /\s/.test(attrStr[vIdx])) vIdx++;
      if (vIdx < len && (attrStr[vIdx] === '"' || attrStr[vIdx] === "'")) {
        const q = attrStr[vIdx];
        vIdx++;
        const valStart = vIdx;
        while (vIdx < len && attrStr[vIdx] !== q) vIdx++;
        rawVal = attrStr.slice(valStart, vIdx);
        if (vIdx < len && attrStr[vIdx] === q) vIdx++;
        quotedVal = `${q}${rawVal}${q}`;
        i = vIdx;
      } else {
        const valStart = vIdx;
        while (vIdx < len && !/[\s>]/.test(attrStr[vIdx])) {
          if (attrStr[vIdx] === '/' && /^[a-zA-Z-]+\s*=/.test(attrStr.slice(vIdx + 1))) {
            break;
          }
          vIdx++;
        }
        rawVal = attrStr.slice(valStart, vIdx);
        quotedVal = rawVal;
        i = vIdx;
      }
    } else {
      i = ws;
    }

    if (lowerName.startsWith('on') || lowerName === 'style' || lowerName === 'srcdoc') {
      continue;
    }
    if (SANITIZE_URL_ATTRS.has(lowerName) && !isSafeSanitizedUrl(rawVal)) {
      continue;
    }
    outAttrs += hasVal ? ` ${rawName}=${quotedVal}` : ` ${rawName}`;
  }

  return `<${tagName}${outAttrs}${selfClose}>`;
}

function sanitizeHtmlNonDom(raw) {
  let cur = String(raw ?? '');
  for (let pass = 0; pass < 10; pass++) {
    const prev = cur;
    let out = '';
    let i = 0;
    const len = cur.length;
    while (i < len) {
      const lt = cur.indexOf('<', i);
      if (lt === -1) {
        out += cur.slice(i);
        break;
      }
      out += cur.slice(i, lt);
      if (cur.startsWith('<!--', lt)) {
        const endComment = cur.indexOf('-->', lt + 4);
        i = endComment === -1 ? len : endComment + 3;
        continue;
      }
      const nextCh = cur[lt + 1] || '';
      if (!/[a-zA-Z/!?]/.test(nextCh)) {
        out += '&lt;';
        i = lt + 1;
        continue;
      }
      let j = lt + 1;
      let quote = null;
      let nestedLt = -1;
      while (j < len) {
        const ch = cur[j];
        if (quote) {
          if (ch === quote) quote = null;
        } else if (ch === '"' || ch === "'") {
          quote = ch;
        } else if (ch === '<') {
          nestedLt = j;
          break;
        } else if (ch === '>') {
          break;
        }
        j++;
      }
      if (nestedLt !== -1) {
        out += `&lt;${cur.slice(lt + 1, nestedLt)}`;
        i = nestedLt;
        continue;
      }
      if (j >= len) {
        i = len;
        break;
      }
      const tag = cur.slice(lt, j + 1);
      const tm = tag.match(/^<\s*(\/?)\s*([a-zA-Z0-9:-]+)/);
      if (!tm) {
        i = j + 1;
        continue;
      }
      const isClose = tm[1] === '/';
      const tagLower = tm[2].toLowerCase();
      if (SANITIZE_BLOCKED_TAGS.has(tagLower)) {
        if (!isClose && SANITIZE_BLOCKED_CONTAINER_TAGS.has(tagLower) && !/\/\s*>$/.test(tag)) {
          const closeRe = new RegExp(`</\\s*${tagLower}\\s*>`, 'i');
          const rest = cur.slice(j + 1);
          const cm = closeRe.exec(rest);
          i = cm ? j + 1 + cm.index + cm[0].length : len;
        } else {
          i = j + 1;
        }
        continue;
      }
      out += sanitizeHtmlTagAttributes(tag);
      i = j + 1;
    }
    cur = out;
    if (cur === prev) break;
  }
  return cur;
}

function sanitizeHtml(html) {
  const raw = String(html ?? '');
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') {
    return sanitizeHtmlNonDom(raw);
  }
  const nodeProto = typeof Node !== 'undefined' ? Node.prototype : null;
  const elemProto = typeof Element !== 'undefined' ? Element.prototype : null;
  const htmlElemProto = typeof HTMLElement !== 'undefined' ? HTMLElement.prototype : null;
  const tplProto = typeof HTMLTemplateElement !== 'undefined' ? HTMLTemplateElement.prototype : null;
  const attrProto = typeof Attr !== 'undefined' ? Attr.prototype : null;
  const isProto = Object.prototype.isPrototypeOf;

  const nodeTypeDesc = nodeProto ? Object.getOwnPropertyDescriptor(nodeProto, 'nodeType') : null;
  const nodeNameDesc = nodeProto ? Object.getOwnPropertyDescriptor(nodeProto, 'nodeName') : null;
  const childNodesDesc = nodeProto ? Object.getOwnPropertyDescriptor(nodeProto, 'childNodes') : null;
  const nodeRemoveChild = nodeProto && typeof nodeProto.removeChild === 'function' ? nodeProto.removeChild : null;

  const tagNameDesc = elemProto ? Object.getOwnPropertyDescriptor(elemProto, 'tagName') : null;
  const attrsDesc = elemProto ? Object.getOwnPropertyDescriptor(elemProto, 'attributes') : null;
  const innerHtmlProto = elemProto && Object.getOwnPropertyDescriptor(elemProto, 'innerHTML')
    ? elemProto
    : (htmlElemProto && Object.getOwnPropertyDescriptor(htmlElemProto, 'innerHTML') ? htmlElemProto : null);
  const innerHtmlDesc = innerHtmlProto ? Object.getOwnPropertyDescriptor(innerHtmlProto, 'innerHTML') : null;
  const elemRemove = elemProto && typeof elemProto.remove === 'function' ? elemProto.remove : null;
  const elemRemoveAttr = elemProto && typeof elemProto.removeAttribute === 'function' ? elemProto.removeAttribute : null;

  const tplContentDesc = tplProto ? Object.getOwnPropertyDescriptor(tplProto, 'content') : null;
  const attrNameDesc = attrProto ? Object.getOwnPropertyDescriptor(attrProto, 'name') : null;
  const attrValueDesc = attrProto ? Object.getOwnPropertyDescriptor(attrProto, 'value') : null;

  const getNodeType = (n) => (nodeTypeDesc?.get && nodeProto && isProto.call(nodeProto, n) ? nodeTypeDesc.get.call(n) : n.nodeType);
  const getNodeName = (n) => (nodeNameDesc?.get && nodeProto && isProto.call(nodeProto, n) ? nodeNameDesc.get.call(n) : n.nodeName);
  const getChildNodes = (n) => (childNodesDesc?.get && nodeProto && isProto.call(nodeProto, n) ? childNodesDesc.get.call(n) : n.childNodes);
  const getTagName = (el) => (tagNameDesc?.get && elemProto && isProto.call(elemProto, el) ? tagNameDesc.get.call(el) : el.tagName);
  const getAttributes = (el) => (attrsDesc?.get && elemProto && isProto.call(elemProto, el) ? attrsDesc.get.call(el) : el.attributes);
  const getAttrName = (a) => (attrNameDesc?.get && attrProto && isProto.call(attrProto, a) ? attrNameDesc.get.call(a) : a.name);
  const getAttrValue = (a) => (attrValueDesc?.get && attrProto && isProto.call(attrProto, a) ? attrValueDesc.get.call(a) : a.value);
  const removeNode = (parent, child) => {
    if (elemRemove && elemProto && isProto.call(elemProto, child)) {
      elemRemove.call(child);
    } else if (nodeRemoveChild && nodeProto && isProto.call(nodeProto, parent)) {
      nodeRemoveChild.call(parent, child);
    } else if (typeof child.remove === 'function') {
      child.remove();
    } else if (typeof parent.removeChild === 'function') {
      parent.removeChild(child);
    }
  };
  const removeAttr = (el, name) => {
    if (elemRemoveAttr && elemProto && isProto.call(elemProto, el)) {
      elemRemoveAttr.call(el, name);
    } else if (typeof el.removeAttribute === 'function') {
      el.removeAttribute(name);
    }
  };

  const tpl = document.createElement('template');
  if (innerHtmlDesc?.set && innerHtmlProto && isProto.call(innerHtmlProto, tpl)) {
    innerHtmlDesc.set.call(tpl, raw);
  } else {
    tpl.innerHTML = raw;
  }

  const blockedTags = new Set(Array.from(SANITIZE_BLOCKED_TAGS, (t) => t.toUpperCase()));
  const walk = (node) => {
    if (!node) return;
    const rawChildren = getChildNodes(node);
    if (!rawChildren) return;
    const children = Array.from(rawChildren);
    for (const child of children) {
      if (getNodeType(child) === 1) {
        const tagUpper = String(getTagName(child) || getNodeName(child) || '').toUpperCase();
        const isFormEl = typeof HTMLFormElement !== 'undefined' && child instanceof HTMLFormElement;
        if (blockedTags.has(tagUpper) || isFormEl) {
          removeNode(node, child);
          continue;
        }
        for (const attr of Array.from(getAttributes(child) || [])) {
          const rawAttrName = String(getAttrName(attr) || '');
          const name = rawAttrName.toLowerCase();
          if (name.startsWith('on') || name === 'style' || name === 'srcdoc') {
            removeAttr(child, rawAttrName);
            continue;
          }
          if (SANITIZE_URL_ATTRS.has(name) && !isSafeSanitizedUrl(getAttrValue(attr))) {
            removeAttr(child, rawAttrName);
          }
        }
        walk(child);
      }
    }
  };
  const rootNode = (tplContentDesc?.get && tplProto && isProto.call(tplProto, tpl) ? tplContentDesc.get.call(tpl) : tpl.content) || tpl;
  walk(rootNode);
  return innerHtmlDesc?.get && innerHtmlProto && isProto.call(innerHtmlProto, tpl) ? innerHtmlDesc.get.call(tpl) : tpl.innerHTML;
}

function renderMarkdownSafe(md) {
  const text = String(md ?? '');
  if (typeof marked !== 'undefined' && typeof marked.parse === 'function') {
    return sanitizeHtml(marked.parse(text));
  }
  return escapeHtml(text).replace(/\r?\n/g, '<br/>');
}

function fmtDateTime(isoStr) {
  if (!isoStr) return '--';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  return d.toLocaleString('it-IT', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function showMedicoNotice(message, type = 'info') {
  const el = document.getElementById('medico-notice');
  if (!el) return;
  const styles = {
    error: 'border-rose-500/40 bg-slate-950/95 text-rose-200',
    success: 'border-emerald-500/40 bg-slate-950/95 text-emerald-200',
    info: 'border-cyan-500/40 bg-slate-950/95 text-cyan-200',
  };
  el.className = `fixed bottom-5 right-5 z-50 max-w-md rounded-xl border px-4 py-3 text-xs font-medium shadow-xl backdrop-blur-md no-print ${styles[type] || styles.info}`;
  el.textContent = String(message ?? '');
  el.classList.remove('hidden');
  if (noticeTimer) clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => {
    el.classList.add('hidden');
  }, 5000);
}

function setSaveStatus(message = '', type = 'info') {
  const el = document.getElementById('rec-save-status');
  if (!el) return;
  if (!message) {
    el.classList.add('hidden');
    el.textContent = '';
    return;
  }
  const color = type === 'error' ? 'text-rose-300' : (type === 'success' ? 'text-emerald-300' : 'text-cyan-300');
  el.className = `text-[11px] font-medium ${color}`;
  el.textContent = message;
  el.classList.remove('hidden');
}

async function parseApiError(res) {
  const fallback = `Errore HTTP ${res.status}${res.statusText ? ' ' + res.statusText : ''}`;
  try {
    const text = await res.text();
    if (!text) return fallback;
    try {
      const data = JSON.parse(text);
      if (typeof data?.detail === 'string') return data.detail;
      if (Array.isArray(data?.detail)) {
        return data.detail
          .map(e => {
            const loc = Array.isArray(e?.loc) ? e.loc.slice(1).join('.') : '';
            const msg = e?.msg ? String(e.msg) : JSON.stringify(e);
            return loc ? `${loc}: ${msg}` : msg;
          })
          .join('; ');
      }
      if (data?.error) return String(data.error);
      return text.slice(0, 200);
    } catch {
      return text.slice(0, 200) || fallback;
    }
  } catch {
    return fallback;
  }
}

async function apiFetch(url, options = {}) {
  const { raw = false, ...fetchOpts } = options;
  const res = await fetch(url, fetchOpts);
  if (!res.ok) {
    throw new Error(await parseApiError(res));
  }
  if (raw) return res;
  const text = await res.text();
  return text ? JSON.parse(text) : {};
}

async function consumeSseResponse(res, { onToken, onError }) {
  if (!res.ok) {
    const msg = await parseApiError(res);
    onError(msg);
    return { hadError: true, receivedAnyToken: false };
  }
  if (!res.body || typeof res.body.getReader !== 'function') {
    onError('Stream non disponibile dal server.');
    return { hadError: true, receivedAnyToken: false };
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let hadError = false;
  let receivedAnyToken = false;

  const processLine = (rawLine) => {
    const line = rawLine.trim();
    if (!line.startsWith('data:')) return;
    const jsonStr = line.slice(5).trim();
    if (!jsonStr) return;
    let payload;
    try {
      payload = JSON.parse(jsonStr);
    } catch {
      return;
    }
    if (payload.error) {
      hadError = true;
      onError(String(payload.error));
    } else if (payload.token) {
      receivedAnyToken = true;
      onToken(String(payload.token));
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split(/\r?\n/);
    buffer = lines.pop() ?? '';
    for (const line of lines) processLine(line);
  }
  buffer += decoder.decode();
  if (buffer.trim()) {
    for (const line of buffer.split(/\r?\n/)) processLine(line);
  }
  return { hadError, receivedAnyToken };
}

function renderChartFallback(canvasId, message) {
  const canvas = document.getElementById(canvasId);
  if (!canvas || !canvas.parentElement) return;
  canvas.classList.add('hidden');
  let note = canvas.parentElement.querySelector('.chart-cdn-fallback');
  if (!note) {
    note = document.createElement('div');
    note.className = 'chart-cdn-fallback h-full flex items-center justify-center text-xs text-slate-400 border border-dashed border-slate-700 rounded-xl p-4 text-center';
    canvas.parentElement.appendChild(note);
  }
  note.textContent = message;
}

function clearChartFallback(canvasId) {
  const canvas = document.getElementById(canvasId);
  if (!canvas || !canvas.parentElement) return;
  canvas.classList.remove('hidden');
  const note = canvas.parentElement.querySelector('.chart-cdn-fallback');
  if (note) note.remove();
}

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

function updateOllamaStatusUI(available, modelsCount = 0, errorDetail = '') {
  mState.ollamaAvailable = available;
  const recBadge = document.getElementById('rec-ollama-status');
  const aiBadge = document.getElementById('ai-ollama-status');
  const offlineBanner = document.getElementById('ai-offline-banner');

  const cls = available
    ? 'px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'
    : 'px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-500/15 text-rose-300 border border-rose-500/30';
  const label = available ? `🟢 Online (${modelsCount})` : '🔴 Ollama Offline';
  const tip = available ? 'Ollama locale attivo' : (errorDetail || 'Ollama non raggiungibile');

  [recBadge, aiBadge].forEach(badge => {
    if (!badge) return;
    badge.className = cls;
    badge.textContent = label;
    badge.title = tip;
  });
  if (offlineBanner) {
    offlineBanner.classList.toggle('hidden', available);
  }
}

async function loadOllamaModels() {
  const recSel = document.getElementById('rec-ollama-model');
  const aiSel = document.getElementById('ai-ollama-model');
  const prevRec = recSel ? recSel.value : '';
  const prevAi = aiSel ? aiSel.value : '';

  try {
    const data = await apiFetch('/api/ollama/models');
    if (data.available && Array.isArray(data.models) && data.models.length) {
      const names = data.models.map(m => String(m.name));
      const opts = names.map(name => `<option value="${escapeHtml(name)}">🦙 ${escapeHtml(name)}</option>`).join('');
      if (recSel) {
        recSel.innerHTML = opts;
        if (prevRec && names.includes(prevRec)) recSel.value = prevRec;
      }
      if (aiSel) {
        aiSel.innerHTML = opts;
        if (prevAi && names.includes(prevAi)) aiSel.value = prevAi;
      }
      updateOllamaStatusUI(true, names.length);
    } else {
      const offlineOpt = '<option value="">Ollama offline (nessun modello)</option>';
      if (recSel) recSel.innerHTML = offlineOpt;
      if (aiSel) aiSel.innerHTML = offlineOpt;
      updateOllamaStatusUI(false, 0, data.error || '');
    }
  } catch (err) {
    const offlineOpt = '<option value="">Ollama offline (nessun modello)</option>';
    if (recSel) recSel.innerHTML = offlineOpt;
    if (aiSel) aiSel.innerHTML = offlineOpt;
    updateOllamaStatusUI(false, 0, err.message);
  }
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
    await openPatientRecord(mState.currentPatientId, { preserveAiBox: true });
  }
}

async function loadCohort() {
  try {
    const data = await apiFetch(`/api/doctor/cohort?scope=${encodeURIComponent(mState.scope)}&days=${mState.days}`);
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
        <p class="text-[11px] text-slate-400">${escapeHtml(k.label)}</p>
        <p class="font-mono-num text-2xl font-bold ${k.color} mt-0.5">${escapeHtml(k.val)}</p>
        <p class="text-[10px] text-slate-500 mt-0.5">${escapeHtml(k.sub)}</p>
      </div>
    `).join('');

    const zBadges = Object.entries(s.gri_zone_distribution || {}).map(([z, cnt]) => `
      <span class="px-2.5 py-1 rounded-lg bg-slate-900 border border-slate-800 text-slate-300 font-mono-num">${escapeHtml(z)}: <strong>${escapeHtml(cnt)}</strong></span>
    `).join('');
    document.getElementById('gri-zone-badges').innerHTML = zBadges;

    renderPatientsTable();
  } catch (err) {
    showMedicoNotice(`Errore caricamento coorte: ${err.message}`, 'error');
  }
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
    const pid = Number(p.id);
    const dot = p.risk_status === 'critical' ? 'bg-rose-500' : (p.risk_status === 'warning' ? 'bg-amber-400' : 'bg-emerald-400');
    const alertsHtml = p.alerts.length
      ? p.alerts.map(a => `<span class="inline-block px-2 py-0.5 rounded-md border ${a.priority === 'high' ? 'border-rose-500/40 bg-rose-500/10 text-rose-300' : 'border-amber-500/40 bg-amber-500/10 text-amber-300'} text-[10px] mr-1 mb-1">${escapeHtml(a.title)}</span>`).join('')
      : '<span class="px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 text-[10px]">Stabile</span>';

    return `
      <tr class="hover:bg-slate-900/60 transition cursor-pointer" onclick="openPatientRecord(${pid})">
        <td class="py-3 pr-3">
          <div class="flex items-center gap-2">
            <span class="w-2.5 h-2.5 rounded-full ${dot} shrink-0"></span>
            <div>
              <p class="font-semibold text-white">${escapeHtml(p.full_name)} ${p.is_live_patient ? '<span class="text-[10px] text-cyan-400">(LIVE)</span>' : ''}</p>
              <p class="text-[10px] text-slate-400">${escapeHtml(p.age)}a • ${escapeHtml(p.diabetes_type)} • ${escapeHtml(p.physician)}</p>
            </div>
          </div>
        </td>
        <td class="py-3 px-2 font-mono-num font-bold text-slate-100">${Math.round(p.current_glucose)} ${escapeHtml(p.trend_arrow)}</td>
        <td class="py-3 px-2 font-mono-num">${p.tir}% / <span class="text-cyan-300">${p.titr}%</span></td>
        <td class="py-3 px-2 font-mono-num"><span class="${p.tbr >= 4 ? 'text-rose-400 font-bold' : ''}">${p.tbr}%</span> / ${p.cv}%</td>
        <td class="py-3 px-2 font-mono-num">${p.gmi}% / <span class="${p.gri > 40 ? 'text-amber-300 font-bold' : 'text-indigo-300'}">${p.gri}</span></td>
        <td class="py-3 px-2 text-[11px] text-slate-300">Stress ${p.stress_level}<br/>Sonno ${p.sleep_hours}h</td>
        <td class="py-3 px-2 max-w-xs">${alertsHtml}</td>
        <td class="py-3 pl-2 text-right no-print">
          <button type="button" onclick="event.stopPropagation(); openPatientRecord(${pid})" class="px-3 py-1.5 rounded-lg bg-indigo-500/20 hover:bg-indigo-500/35 border border-indigo-500/30 text-indigo-200 text-xs font-medium">Apri Cartella →</button>
        </td>
      </tr>
    `;
  }).join('');
}

function renderPatientNotes(notes) {
  const notesBox = document.getElementById('rec-notes-list');
  if (!notesBox) return;
  if (!notes || !notes.length) {
    notesBox.innerHTML = '<p class="text-xs text-slate-500">Nessuna nota o raccomandazione salvata per questo paziente.</p>';
    return;
  }
  notesBox.innerHTML = notes.map(n => `
    <div class="bg-slate-900/70 border border-slate-800 rounded-xl p-2.5 text-xs space-y-1">
      <div class="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-400">
        <span>${escapeHtml(n.author || 'Medico')}${n.model ? ` (${escapeHtml(n.model)})` : ''}</span>
        <span>${escapeHtml(fmtDateTime(n.timestamp))}</span>
      </div>
      <div class="text-slate-200 ai-prose">${renderMarkdownSafe(n.content || '')}</div>
    </div>
  `).join('');
}

async function openPatientRecord(patientId, options = {}) {
  const { preserveAiBox = false } = options;
  let data;
  try {
    data = await apiFetch(`/api/doctor/patients/${patientId}?days=${mState.days}`);
  } catch (err) {
    showMedicoNotice(`Errore caricamento cartella: ${err.message}`, 'error');
    return;
  }

  mState.currentPatientId = patientId;
  mState.currentRecord = data;
  const p = data.patient;
  const lr = data.live_report;
  const lv = data.latest_vital;

  setSaveStatus('');
  document.getElementById('rec-title').textContent = `Cartella Clinica — ${p.full_name}`;
  document.getElementById('rec-subtitle').textContent = `${p.diabetes_type} • ${p.age} anni • ${p.physician} (${p.unit_ward})`;
  document.getElementById('rec-live-badge').classList.toggle('hidden', !p.is_live_patient);

  if (!preserveAiBox) {
    const aiBox = document.getElementById('rec-ai-box');
    if (aiBox) {
      aiBox.innerHTML = 'Premi <strong>✨ Analizza Paziente</strong> per generare consigli terapeutici mirati su terapia insulinica, farmaci, analisi e dati dei sensori.';
    }
  }

  // Alerts
  const alertsBox = document.getElementById('rec-alerts-box');
  alertsBox.innerHTML = (p.alerts && p.alerts.length)
    ? p.alerts.map(a => `
        <div class="glass-card p-3 border ${a.priority === 'high' ? 'border-rose-500/40 bg-rose-500/10 text-rose-200' : 'border-amber-500/40 bg-amber-500/10 text-amber-200'} text-xs flex items-center justify-between">
          <div><strong>⚠️ ${escapeHtml(a.title)}</strong> — ${escapeHtml(a.detail)}</div>
        </div>
      `).join('')
    : '';

  // Sensor & Wearable Grid
  const endo = lr?.endocrinology_kpis;
  const sensorItems = [
    { label: 'Glicemia Attuale', val: `${Math.round(p.current_glucose)} ${p.trend_arrow}`, sub: 'mg/dL' },
    { label: 'TIR / TITR', val: `${p.tir}% / ${p.titr}%`, sub: `Target ${p.target_low ?? 70}-${p.target_high ?? 180} / 70-140` },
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
      <p class="text-[10px] text-slate-400">${escapeHtml(it.label)}</p>
      <p class="font-mono-num text-base font-bold text-white mt-0.5">${escapeHtml(it.val)}</p>
      <p class="text-[10px] text-slate-500 mt-0.5">${escapeHtml(it.sub)}</p>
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
    ? data.medications.map(m => {
        const mid = Number(m.id);
        return `
        <div class="bg-slate-900/80 border ${m.active ? 'border-slate-800' : 'border-slate-800/40 opacity-55'} rounded-xl p-2.5 flex items-center justify-between gap-2 text-xs">
          <div>
            <p class="font-semibold text-white">${escapeHtml(m.name)} <span class="text-[10px] px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-300">${escapeHtml(m.category)}</span></p>
            <p class="text-[11px] text-slate-400">${escapeHtml(m.dosage)} • ${escapeHtml(m.schedule)}</p>
          </div>
          <div class="flex gap-1.5 no-print">
            <button type="button" onclick="toggleMedication(${mid}, ${m.active ? 'false' : 'true'})" class="px-2 py-1 rounded bg-slate-800 text-[11px] text-slate-300">${m.active ? 'Sospendi' : 'Attiva'}</button>
            <button type="button" onclick="deleteMedication(${mid})" class="px-2 py-1 rounded bg-rose-500/15 text-[11px] text-rose-300">✕</button>
          </div>
        </div>
      `;
      }).join('')
    : '<p class="text-xs text-slate-500">Nessun medicinale registrato.</p>';

  // Labs
  const labsBox = document.getElementById('rec-labs-list');
  labsBox.innerHTML = data.labs.length
    ? data.labs.map(l => {
        const lid = Number(l.id);
        return `
        <div class="bg-slate-900/80 border border-slate-800 rounded-xl p-2.5 flex items-center justify-between gap-2 text-xs">
          <div>
            <p class="font-semibold text-white">${escapeHtml(l.test_name)}: <span class="font-mono-num text-emerald-300">${escapeHtml(l.value)} ${escapeHtml(l.unit)}</span></p>
            <p class="text-[10px] text-slate-400">Data: ${escapeHtml(l.test_date)} • Rif: ${escapeHtml(l.ref_range || 'N/D')}</p>
          </div>
          <button type="button" onclick="deleteLab(${lid})" class="px-2 py-1 rounded bg-rose-500/15 text-[11px] text-rose-300 no-print">✕</button>
        </div>
      `;
      }).join('')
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
          <span class="font-bold text-white">${escapeHtml(o.title)}</span>
          <span class="text-[10px] px-2 py-0.5 rounded-full bg-black/30 text-slate-200">${escapeHtml(o.category)}</span>
        </div>
        <p class="text-slate-300"><strong>Razionale:</strong> ${escapeHtml(o.rationale)}</p>
        <p class="text-cyan-200"><strong>Indicazione:</strong> ${escapeHtml(o.action)}</p>
        <p class="text-[10px] text-slate-400">Evidenza: ${escapeHtml(o.evidence)}</p>
      </div>
    `).join('');
  }

  // Patient-scoped saved doctor notes
  renderPatientNotes(data.notes || []);

  switchMedicoView('record');
  renderRecordCharts(p, ds, lv);
}

function renderRecordCharts(p, ds, lv = mState.currentRecord?.latest_vital) {
  const tLow = Number(p?.target_low ?? 70);
  const tHigh = Number(p?.target_high ?? 180);
  const agpSub = document.getElementById('rec-agp-subtitle');
  if (agpSub) {
    agpSub.textContent = `Mediana (P50) e fascia P10–P90 rispetto al target ${tLow}–${tHigh} mg/dL`;
  }

  if (typeof Chart === 'undefined') {
    ['agp', 'tir', 'radar'].forEach(k => {
      if (mState.charts[k]) {
        mState.charts[k].destroy();
        mState.charts[k] = null;
      }
    });
    renderChartFallback('recAgpChart', 'Grafico AGP non disponibile offline (Chart.js CDN non raggiungibile).');
    renderChartFallback('recTirChart', 'Grafico ATTD non disponibile offline (Chart.js CDN non raggiungibile).');
    renderChartFallback('recRadarChart', 'Radar non disponibile offline (Chart.js CDN non raggiungibile).');
    return;
  }

  clearChartFallback('recAgpChart');
  clearChartFallback('recTirChart');
  clearChartFallback('recRadarChart');

  // 1. 24h AGP Chart
  const agp = ds?.modal_agp || [];
  const agpCtx = document.getElementById('recAgpChart').getContext('2d');
  if (mState.charts.agp) mState.charts.agp.destroy();

  const agpPlugins = {
    legend: { labels: { color: '#94a3b8', filter: i => i.text.includes('Mediana') } },
  };
  if (Chart.registry?.plugins?.get('annotation')) {
    agpPlugins.annotation = {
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
    };
  }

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
      plugins: agpPlugins,
      scales: {
        x: { ticks: { color: '#64748b', maxTicksLimit: 8 }, grid: { color: 'rgba(148,163,184,0.06)' } },
        y: { min: 40, suggestedMax: 240, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
      },
    },
  });

  // 2. ATTD Distribution Doughnut (4 mutually exclusive segments summing to 100%)
  const tirCtx = document.getElementById('recTirChart').getContext('2d');
  if (mState.charts.tir) mState.charts.tir.destroy();
  const toFinite = (v) => (Number.isFinite(Number(v)) ? Math.max(0, Number(v)) : 0);
  const tbrVal = toFinite(p.tbr);
  const titrVal = toFinite(p.titr);
  const tirTotal = toFinite(p.tir);
  const titrSeg = Math.max(0, Math.min(titrVal, tirTotal));
  const tirNonTight = Math.max(0, Number((tirTotal - titrSeg).toFixed(1)));
  const tarVal = toFinite(p.tar);

  mState.charts.tir = new Chart(tirCtx, {
    type: 'doughnut',
    data: {
      labels: ['TBR (<70)', 'TITR (70-140)', 'TIR (141-180)', 'TAR (>180)'],
      datasets: [{
        data: [tbrVal, titrSeg, tirNonTight, tarVal],
        backgroundColor: ['#f43f5e', '#22d3ee', '#10b981', '#f59e0b'],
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
  const stressVal = toFinite(lv?.stress_level ?? p.stress_level);
  const sleepVal = toFinite(lv?.sleep_hours ?? p.sleep_hours);
  const stability = Math.max(0, Math.min(100, 100 - toFinite(p.cv)));
  const stressRes = Math.max(0, Math.min(100, 100 - stressVal));
  const sleepPct = Math.max(0, Math.min(100, (sleepVal / 8.0) * 100));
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
  setSaveStatus('');

  const fullName = document.getElementById('ed-name').value.trim();
  const age = Number(document.getElementById('ed-age').value);
  const diabetesType = document.getElementById('ed-type').value.trim();
  const physician = document.getElementById('ed-doc').value.trim();
  const unitWard = document.getElementById('ed-ward').value.trim();
  const targetLow = Number(document.getElementById('ed-tlow').value);
  const targetHigh = Number(document.getElementById('ed-thigh').value);
  const carbRatio = Number(document.getElementById('ed-ic').value);
  const isf = Number(document.getElementById('ed-isf').value);
  const basalUnits = Number(document.getElementById('ed-basal').value);
  const clinicalNotes = document.getElementById('ed-notes').value;

  if (!fullName || !diabetesType || !physician || !unitWard) {
    const msg = 'Compila tutti i campi obbligatori della cartella clinica.';
    setSaveStatus(msg, 'error');
    showMedicoNotice(msg, 'error');
    return;
  }
  if (!Number.isFinite(targetLow) || !Number.isFinite(targetHigh) || targetLow >= targetHigh) {
    const msg = 'Target Min deve essere strettamente inferiore a Target Max.';
    setSaveStatus(msg, 'error');
    showMedicoNotice(msg, 'error');
    return;
  }

  const saveBtn = document.getElementById('rec-save-btn');
  if (saveBtn) saveBtn.disabled = true;
  try {
    await apiFetch(`/api/doctor/patients/${mState.currentPatientId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        full_name: fullName,
        age,
        diabetes_type: diabetesType,
        physician,
        unit_ward: unitWard,
        target_low: targetLow,
        target_high: targetHigh,
        carb_ratio: carbRatio,
        isf,
        basal_units: basalUnits,
        clinical_notes: clinicalNotes,
      }),
    });
    await refreshCohortAndRecord();
    setSaveStatus('Salvato!', 'success');
    showMedicoNotice('Cartella clinica salvata con successo!', 'success');
  } catch (err) {
    setSaveStatus(err.message, 'error');
    showMedicoNotice(`Errore salvataggio cartella: ${err.message}`, 'error');
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

async function addMedication(e) {
  e.preventDefault();
  const name = document.getElementById('med-name').value.trim();
  const category = document.getElementById('med-cat').value;
  const dosage = document.getElementById('med-dose').value.trim();
  const schedule = document.getElementById('med-sched').value.trim();
  if (!name || !dosage || !schedule) {
    showMedicoNotice('Compila nome, dosaggio e orario del medicinale.', 'error');
    return;
  }

  const btn = e.target.querySelector('button[type="submit"]');
  if (btn) btn.disabled = true;
  try {
    await apiFetch(`/api/doctor/patients/${mState.currentPatientId}/medications`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, category, dosage, schedule }),
    });
    e.target.reset();
    await openPatientRecord(mState.currentPatientId, { preserveAiBox: true });
    showMedicoNotice('Medicinale aggiunto alla terapia.', 'success');
  } catch (err) {
    showMedicoNotice(`Errore aggiunta medicinale: ${err.message}`, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function toggleMedication(medId, active) {
  try {
    await apiFetch(`/api/doctor/medications/${medId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ active }),
    });
    await openPatientRecord(mState.currentPatientId, { preserveAiBox: true });
  } catch (err) {
    showMedicoNotice(`Errore aggiornamento medicinale: ${err.message}`, 'error');
  }
}

async function deleteMedication(medId) {
  try {
    await apiFetch(`/api/doctor/medications/${medId}`, { method: 'DELETE' });
    await openPatientRecord(mState.currentPatientId, { preserveAiBox: true });
  } catch (err) {
    showMedicoNotice(`Errore rimozione medicinale: ${err.message}`, 'error');
  }
}

async function addLab(e) {
  e.preventDefault();
  const testName = document.getElementById('lab-name').value.trim();
  const testDate = document.getElementById('lab-date').value;
  const val = document.getElementById('lab-val').value.trim();
  const unit = document.getElementById('lab-unit').value.trim();
  if (!testName || !testDate || !val || !unit) {
    showMedicoNotice('Compila tutti i campi dell\'analisi di laboratorio.', 'error');
    return;
  }

  const btn = e.target.querySelector('button[type="submit"]');
  if (btn) btn.disabled = true;
  try {
    await apiFetch(`/api/doctor/patients/${mState.currentPatientId}/labs`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        test_name: testName,
        test_date: testDate,
        value: val,
        unit,
      }),
    });
    e.target.reset();
    await openPatientRecord(mState.currentPatientId, { preserveAiBox: true });
    showMedicoNotice('Analisi di laboratorio registrata.', 'success');
  } catch (err) {
    showMedicoNotice(`Errore aggiunta analisi: ${err.message}`, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function deleteLab(labId) {
  try {
    await apiFetch(`/api/doctor/labs/${labId}`, { method: 'DELETE' });
    await openPatientRecord(mState.currentPatientId, { preserveAiBox: true });
  } catch (err) {
    showMedicoNotice(`Errore rimozione analisi: ${err.message}`, 'error');
  }
}

async function generateRecordAdvice(customPrompt = '', triggerBtn = null) {
  const targetPatientId = mState.currentPatientId;
  const sel = document.getElementById('rec-ollama-model');
  const model = (sel && sel.value) ? sel.value : 'gemma4:31b-cloud';
  const box = document.getElementById('rec-ai-box');
  const triggers = Array.from(document.querySelectorAll('.rec-advice-trigger'));
  const prevLabels = triggers.map(b => b.textContent);

  triggers.forEach(b => {
    b.disabled = true;
    if (b.id === 'rec-ai-btn' || b === triggerBtn) {
      b.textContent = '⏳ Analisi...';
    }
  });
  box.innerHTML = `<span class="text-cyan-300">Analisi cartella clinica in corso${mState.ollamaAvailable ? ' con Ollama' : ' (modalità fallback deterministica)'}...</span>`;

  const p = mState.currentRecord?.patient;
  const baseInfo = p
    ? `Paziente: ${p.full_name} (${p.diabetes_type}, Glicemia ${p.current_glucose}, TIR ${p.tir}%, TITR ${p.titr}%, TBR ${p.tbr}%, TAR ${p.tar}%, GRI ${p.gri}, TDD ${p.tdd}U, I:C 1:${p.carb_ratio}, ISF ${p.isf}, Stress ${p.stress_level}/100, Sonno ${p.sleep_hours}h). `
    : '';
  const query = customPrompt
    ? `${baseInfo}${customPrompt}`
    : `${baseInfo}Analizza nello specifico la cartella clinica e suggerisci modifiche terapeutiche su insulina, farmaci, possibili integrazioni e stile di vita.`;

  try {
    const data = await apiFetch('/api/doctor/recommendations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model,
        query,
        days: mState.days,
        save_note: true,
        patient_id: targetPatientId,
      }),
    });

    if (mState.currentPatientId === targetPatientId) {
      const offlineNote = !mState.ollamaAvailable
        ? '<div class="mb-2 px-2.5 py-1.5 rounded-lg bg-amber-500/10 border border-amber-500/30 text-amber-200 text-[11px]">ℹ️ Ollama offline: sintesi generata in modalità clinica deterministica sul record del paziente.</div>'
        : '';
      box.innerHTML = offlineNote + renderMarkdownSafe(data.recommendation || '');

      try {
        const fresh = await apiFetch(`/api/doctor/patients/${targetPatientId}?days=${mState.days}`);
        if (mState.currentPatientId === targetPatientId) {
          if (mState.currentRecord) {
            mState.currentRecord.notes = fresh.notes || [];
          }
          renderPatientNotes(fresh.notes || []);
        }
      } catch (noteErr) {
        showMedicoNotice(`Raccomandazione generata, ma aggiornamento note fallito: ${noteErr.message}`, 'error');
      }
    }
  } catch (err) {
    if (mState.currentPatientId === targetPatientId) {
      box.innerHTML = `<span class="text-rose-400">Errore: ${escapeHtml(err.message)}</span>`;
    }
    showMedicoNotice(err.message, 'error');
  } finally {
    triggers.forEach((b, idx) => {
      b.disabled = false;
      b.textContent = prevLabels[idx];
    });
  }
}

function sendAiQuick(text) {
  if (document.getElementById('med-chat-btn')?.disabled) return;
  const inp = document.getElementById('med-chat-input');
  inp.value = text;
  inp.form.dispatchEvent(new Event('submit', { cancelable: true }));
}

async function handleMedChatSubmit(e) {
  e.preventDefault();
  const btn = document.getElementById('med-chat-btn');
  if (btn?.disabled) return;
  const inp = document.getElementById('med-chat-input');
  const model = document.getElementById('ai-ollama-model').value;
  const msg = inp.value.trim();
  if (!msg) return;
  if (!model) {
    showMedicoNotice('Ollama offline o nessun modello disponibile. Avvia Ollama o premi 🔄.', 'error');
    return;
  }

  inp.value = '';
  if (btn) btn.disabled = true;

  const box = document.getElementById('med-chat-messages');
  const uDiv = document.createElement('div');
  uDiv.className = 'flex justify-end';
  uDiv.innerHTML = `<div class="bg-indigo-500/20 border border-indigo-500/30 text-slate-100 rounded-2xl px-4 py-2.5 max-w-[85%]">${escapeHtml(msg)}</div>`;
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
    const result = await consumeSseResponse(res, {
      onToken: (token) => {
        fullReply += token;
        prose.innerHTML = renderMarkdownSafe(fullReply);
        box.scrollTop = box.scrollHeight;
      },
      onError: (errMsg) => {
        const errHtml = `<div class="mt-2 text-rose-400 text-xs">${escapeHtml(errMsg)}</div>`;
        prose.innerHTML = fullReply.trim()
          ? `${renderMarkdownSafe(fullReply)}${errHtml}`
          : `<span class="text-rose-400">${escapeHtml(errMsg)}</span>`;
      },
    });
    if (!result.hadError && !result.receivedAnyToken) {
      prose.innerHTML = '<span class="text-amber-300">Nessuna risposta ricevuta dal modello Ollama.</span>';
    } else if (!result.hadError && fullReply.trim().length > 0) {
      mState.chatHistory.push({ role: 'user', content: msg }, { role: 'assistant', content: fullReply });
    }
  } catch (err) {
    const errHtml = `<div class="mt-2 text-rose-400 text-xs">Errore: ${escapeHtml(err.message)}</div>`;
    prose.innerHTML = fullReply.trim()
      ? `${renderMarkdownSafe(fullReply)}${errHtml}`
      : `<span class="text-rose-400">Errore: ${escapeHtml(err.message)}</span>`;
  } finally {
    btn.disabled = false;
  }
}

(async function initMedico() {
  await loadOllamaModels();
  await loadCohort();
})();
