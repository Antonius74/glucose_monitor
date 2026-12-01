const MGDL_PER_MMOLL = 18.0182;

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
  settingsDirty: false,
  ollamaAvailable: false,
  latestOpenAnomalyId: null,
};

let toastTimer = null;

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

function toDisplayGlucose(valMgDl, unit = state.unit) {
  if (valMgDl === null || valMgDl === undefined || valMgDl === '' || typeof valMgDl === 'boolean') return null;
  const num = Number(valMgDl);
  if (!Number.isFinite(num)) return null;
  return unit === 'mmol/L' ? Number((num / MGDL_PER_MMOLL).toFixed(2)) : num;
}

function fmtGlucose(valMgDl, unit = state.unit) {
  if (valMgDl === null || valMgDl === undefined || valMgDl === '' || typeof valMgDl === 'boolean') return '--';
  const num = Number(valMgDl);
  if (!Number.isFinite(num)) return '--';
  if (unit === 'mmol/L') return (num / MGDL_PER_MMOLL).toFixed(1);
  return Math.round(num).toString();
}

function fmtGlucosePrecise(valMgDl, unit = state.unit) {
  if (valMgDl === null || valMgDl === undefined || valMgDl === '' || typeof valMgDl === 'boolean') return '--';
  const num = Number(valMgDl);
  if (!Number.isFinite(num)) return '--';
  if (unit === 'mmol/L') return (num / MGDL_PER_MMOLL).toFixed(1);
  return num.toFixed(1);
}

function formatRate(rateMgDlMin, unit = state.unit) {
  if (rateMgDlMin === '' || typeof rateMgDlMin === 'boolean') return `-- ${unit}/min`;
  const raw = Number(rateMgDlMin ?? 0);
  if (!Number.isFinite(raw)) return `-- ${unit}/min`;
  const r = unit === 'mmol/L' ? (raw / MGDL_PER_MMOLL) : raw;
  return `${r >= 0 ? '+' : ''}${r.toFixed(2)} ${unit}/min`;
}

function fmtTime(isoStr) {
  if (!isoStr) return '--';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  return d.toLocaleTimeString('it-IT', { hour: '2-digit', minute: '2-digit' });
}

function fmtDateTime(isoStr) {
  if (!isoStr) return '--';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  return d.toLocaleString('it-IT', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function showToast(message, type = 'error') {
  const el = document.getElementById('app-toast');
  if (!el) return;
  const styles = {
    error: 'border-rose-500/40 bg-slate-950/95 text-rose-200',
    success: 'border-emerald-500/40 bg-slate-950/95 text-emerald-200',
    info: 'border-cyan-500/40 bg-slate-950/95 text-cyan-200',
  };
  el.className = `fixed top-4 right-4 z-50 max-w-md rounded-xl border px-4 py-3 text-xs font-medium shadow-xl backdrop-blur-md no-print ${styles[type] || styles.info}`;
  el.textContent = String(message ?? '');
  el.classList.remove('hidden');
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.classList.add('hidden');
  }, 5000);
}

function setApiErrorBanner(message = '') {
  const banner = document.getElementById('api-error-banner');
  const txt = document.getElementById('api-error-banner-text');
  if (!banner || !txt) return;
  if (!message) {
    banner.classList.add('hidden');
    txt.textContent = '';
    return;
  }
  txt.textContent = message;
  banner.classList.remove('hidden');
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

function getAskButtonLabel() {
  const fullName = state.profile?.name ? String(state.profile.name).trim() : '';
  const firstName = fullName ? fullName.split(/\s+/)[0] : '';
  return firstName ? `🤖 Chiedi a ${firstName} via LLM` : '🤖 Chiedi via LLM';
}

// --- Navigation ---
function switchTab(tabName) {
  const sec = document.getElementById(`tab-${tabName}`);
  if (!sec) return;
  document.querySelectorAll('.tab-section').forEach(el => el.classList.add('hidden'));
  sec.classList.remove('hidden');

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
  if (tabName === 'settings' && !state.settingsDirty) populateSettingsForm(true);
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
    const [dashRes, predRes, anRes] = await Promise.allSettled([
      apiFetch(`/api/dashboard?hours=${state.hours}`),
      apiFetch('/api/predict?horizon=120'),
      apiFetch(`/api/analytics?days=${state.analyticsDays}`),
    ]);

    const errors = [];
    if (dashRes.status === 'fulfilled') {
      state.dashboard = dashRes.value;
      state.profile = state.dashboard.profile;
      state.unit = state.profile?.unit || 'mg/dL';
      state.countdown = state.dashboard.next_reading_in_seconds ?? 30;
    } else {
      errors.push(`Dashboard: ${dashRes.reason?.message || 'errore'}`);
    }

    if (predRes.status === 'fulfilled') {
      state.prediction = predRes.value;
    } else {
      state.prediction = null;
      errors.push(`Previsioni ML: ${predRes.reason?.message || 'errore'}`);
    }

    if (anRes.status === 'fulfilled') {
      state.analytics = anRes.value;
    } else {
      state.analytics = { error: anRes.reason?.message || 'Analisi non disponibile' };
      errors.push(`Analisi: ${anRes.reason?.message || 'errore'}`);
    }

    setApiErrorBanner(errors.length ? `Errore sincronizzazione API: ${errors.join(' | ')}` : '');

    if (state.dashboard) {
      renderDashboard();
      renderMainChart();
      populateSettingsForm(false);
    }
  } catch (err) {
    console.error('Errore aggiornamento dashboard:', err);
    setApiErrorBanner(`Errore aggiornamento dashboard: ${err.message}`);
  }
}

function renderDashboard() {
  if (!state.dashboard) return;
  const { latest_reading: latest, profile, events, latest_vital } = state.dashboard;
  const an = state.analytics;
  const pred = state.prediction;

  if (profile) {
    document.getElementById('sidebar-patient-name').textContent = `${profile.name} • ${profile.diabetes_type}`;
    document.getElementById('scenario-select').value = profile.simulation_scenario || 'normal';
    const pauseBtn = document.getElementById('btn-sim-pause');
    pauseBtn.textContent = profile.simulation_paused ? '▶ Riprendi' : '⏸ Pausa';
  }

  const askBtn = document.getElementById('anomaly-ask-btn');
  if (askBtn && !askBtn.disabled) {
    askBtn.textContent = getAskButtonLabel();
  }

  const gmiLabelEl = document.getElementById('card-gmi-label');
  if (gmiLabelEl) gmiLabelEl.textContent = `GMI / eA1c (${state.analyticsDays}g)`;
  const tirTitleEl = document.getElementById('tir-window-title');
  if (tirTitleEl) tirTitleEl.textContent = `Time in Range (${state.analyticsDays} giorni)`;

  const tLow = profile?.target_low ?? 70;
  const tHigh = profile?.target_high ?? 180;
  const subtitleEl = document.getElementById('main-chart-subtitle');
  if (subtitleEl) {
    subtitleEl.textContent = `Fascia target ${fmtGlucose(tLow)}–${fmtGlucose(tHigh)} ${state.unit} • Banda viola = confidenza P10–P90 (+120 min)`;
  }

  if (latest) {
    const style = getGlucoseColor(latest.glucose, profile);
    const heroG = document.getElementById('hero-glucose');
    heroG.textContent = fmtGlucose(latest.glucose);
    heroG.className = `font-mono-num text-6xl md:text-7xl font-extrabold tracking-tight ${style.text}`;
    document.getElementById('hero-unit').textContent = state.unit;
    document.getElementById('hero-rate').textContent = formatRate(latest.trend_rate);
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
  } else {
    const heroG = document.getElementById('hero-glucose');
    heroG.textContent = '--';
    heroG.className = 'font-mono-num text-6xl md:text-7xl font-extrabold tracking-tight text-white';
    document.getElementById('hero-unit').textContent = state.unit;
    document.getElementById('hero-rate').textContent = `-- ${state.unit}/min`;
    document.getElementById('hero-arrow').textContent = '→';
    document.getElementById('hero-arrow').className = 'text-4xl font-bold text-slate-400';
    document.getElementById('hero-arrow-circle').className = 'w-20 h-20 rounded-full border-4 border-slate-700 bg-slate-800/60 flex items-center justify-center shadow-lg';

    const badge = document.getElementById('cgm-status-badge');
    badge.textContent = '--';
    badge.className = 'px-2.5 py-0.5 rounded-full text-xs font-semibold bg-slate-800 text-slate-400 border border-slate-700';
    document.getElementById('cgm-last-time').textContent = 'Aggiornato --';

    const mobBadge = document.getElementById('mobile-header-glucose');
    mobBadge.textContent = `-- ${state.unit}`;
    mobBadge.className = 'font-mono-num text-sm font-bold px-2.5 py-1 rounded-full bg-slate-800 text-slate-400 border border-slate-700';

    document.getElementById('card-iob').textContent = '--';
    document.getElementById('card-cob').textContent = '--';
  }

  if (pred && pred.points && pred.points.length > 0) {
    const p60 = pred.points.find(p => p.minutes_ahead === 60) || pred.points[pred.points.length - 1];
    document.getElementById('card-ml-60').textContent = `${fmtGlucose(p60.predicted)} ${state.unit}`;
    document.getElementById('card-ml-band').textContent = `[${fmtGlucose(p60.p10)}–${fmtGlucose(p60.p90)}]`;
    document.getElementById('card-hypo-risk').textContent = `${pred.hypo_risk_pct}%`;
    document.getElementById('card-hyper-risk').textContent = `${pred.hyper_risk_pct}%`;
  } else {
    document.getElementById('card-ml-60').textContent = '--';
    document.getElementById('card-ml-band').textContent = '[--]';
    document.getElementById('card-hypo-risk').textContent = '--%';
    document.getElementById('card-hyper-risk').textContent = '--%';
  }

  const bar = document.getElementById('tir-stacked-bar');
  const legend = document.getElementById('tir-legend');
  if (an && !an.error) {
    document.getElementById('card-gmi').textContent = `${an.gmi}%`;
    document.getElementById('card-tir-mini').textContent = `TIR ${an.tir.in_range}%`;
    document.getElementById('card-cv-mini').textContent = `CV ${an.cv}% (target <36%)`;
    document.getElementById('mini-mean').textContent = `${fmtGlucose(an.mean_glucose)} ${state.unit}`;
    document.getElementById('mini-cv').textContent = `${an.cv}%`;

    const isMmol = state.unit === 'mmol/L';
    const segs = isMmol
      ? [
          { key: 'very_low', label: `<${fmtGlucose(54, 'mmol/L')}`, color: 'bg-rose-600', text: 'text-rose-400' },
          { key: 'low', label: `${fmtGlucose(54, 'mmol/L')}-${(Number(fmtGlucose(70, 'mmol/L')) - 0.1).toFixed(1)}`, color: 'bg-rose-400', text: 'text-rose-300' },
          { key: 'in_range', label: `${fmtGlucose(70, 'mmol/L')}-${fmtGlucose(180, 'mmol/L')}`, color: 'bg-emerald-500', text: 'text-emerald-300' },
          { key: 'high', label: `${(Number(fmtGlucose(180, 'mmol/L')) + 0.1).toFixed(1)}-${fmtGlucose(250, 'mmol/L')}`, color: 'bg-amber-400', text: 'text-amber-300' },
          { key: 'very_high', label: `>${fmtGlucose(250, 'mmol/L')}`, color: 'bg-orange-600', text: 'text-orange-400' },
        ]
      : [
          { key: 'very_low', label: '<54', color: 'bg-rose-600', text: 'text-rose-400' },
          { key: 'low', label: '54-69', color: 'bg-rose-400', text: 'text-rose-300' },
          { key: 'in_range', label: '70-180', color: 'bg-emerald-500', text: 'text-emerald-300' },
          { key: 'high', label: '181-250', color: 'bg-amber-400', text: 'text-amber-300' },
          { key: 'very_high', label: '>250', color: 'bg-orange-600', text: 'text-orange-400' },
        ];
    bar.innerHTML = segs.map(s => `<div class="${s.color} h-full" style="width:${Number(an.tir[s.key] ?? 0)}%" title="${escapeHtml(s.label)}: ${Number(an.tir[s.key] ?? 0)}%"></div>`).join('');
    legend.innerHTML = segs.map(s => `
      <div class="bg-slate-900/60 rounded-lg py-1.5 px-1">
        <p class="font-mono-num font-bold ${s.text}">${Number(an.tir[s.key] ?? 0)}%</p>
        <p class="text-[10px] text-slate-400">${escapeHtml(s.label)}</p>
      </div>
    `).join('');
  } else {
    document.getElementById('card-gmi').textContent = '--%';
    document.getElementById('card-tir-mini').textContent = 'TIR --%';
    document.getElementById('card-cv-mini').textContent = 'CV --% (target <36%)';
    document.getElementById('mini-mean').textContent = '--';
    document.getElementById('mini-cv').textContent = '--%';
    if (bar) bar.innerHTML = '';
    if (legend) legend.innerHTML = '';
  }

  if (latest_vital) {
    document.getElementById('mini-steps').textContent = Number(latest_vital.steps ?? 0).toLocaleString('it-IT');
  } else {
    document.getElementById('mini-steps').textContent = '--';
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
        ? `${Number(ev.carbs ?? 0)}g CHO (${ev.glycemic_index || 'medium'})`
        : ev.event_type === 'insulin'
          ? `${Number(ev.insulin_units ?? 0)} U (${ev.insulin_type || 'rapid'})`
          : `${Number(ev.duration_min ?? 0)} min (${ev.intensity || 'moderate'})`;
      return `
        <div class="flex items-center justify-between bg-slate-900/70 border border-slate-800/80 rounded-xl px-3 py-2 text-xs">
          <div class="flex items-center gap-2.5">
            <span class="text-base">${icon}</span>
            <div>
              <p class="font-medium text-slate-200">${escapeHtml(ev.title)}</p>
              <p class="text-[11px] text-slate-400">${escapeHtml(detail)}</p>
            </div>
          </div>
          <span class="font-mono-num text-[11px] text-slate-400">${escapeHtml(fmtDateTime(ev.timestamp))}</span>
        </div>
      `;
    }).join('');
  }
}

function renderMainChart() {
  if (typeof Chart === 'undefined') {
    if (state.charts.main) {
      state.charts.main.destroy();
      state.charts.main = null;
    }
    renderChartFallback('mainGlucoseChart', 'Grafico non disponibile offline (Chart.js CDN non raggiungibile). I valori live restano attivi nelle schede.');
    return;
  }
  clearChartFallback('mainGlucoseChart');

  const canvas = document.getElementById('mainGlucoseChart');
  const ctx = canvas.getContext('2d');
  const readings = state.dashboard?.readings || [];
  const predPoints = state.prediction?.points || [];
  const tLow = state.profile?.target_low ?? 70;
  const tHigh = state.profile?.target_high ?? 180;
  const isMmol = state.unit === 'mmol/L';

  // Downsample if very large window (e.g. 14d) for crisp rendering
  const step = readings.length > 450 ? Math.ceil(readings.length / 450) : 1;
  const sampled = readings.filter((_, idx) => idx % step === 0 || idx === readings.length - 1);

  const histLabels = sampled.map(r => fmtTime(r.timestamp));
  const histData = sampled.map(r => toDisplayGlucose(r.glucose));

  const predLabels = predPoints.map(p => `+${p.minutes_ahead}m`);
  const allLabels = [...histLabels, ...predLabels];

  const histSeries = [...histData, ...new Array(predPoints.length).fill(null)];
  const padNulls = new Array(Math.max(0, histData.length - 1)).fill(null);
  const lastHistVal = histData.length ? histData[histData.length - 1] : null;

  const predSeries = [...padNulls, lastHistVal, ...predPoints.map(p => toDisplayGlucose(p.predicted))];
  const p10Series = [...padNulls, lastHistVal, ...predPoints.map(p => toDisplayGlucose(p.p10))];
  const p90Series = [...padNulls, lastHistVal, ...predPoints.map(p => toDisplayGlucose(p.p90))];

  if (state.charts.main) state.charts.main.destroy();

  const pluginsConfig = {
    legend: {
      labels: { color: '#94a3b8', boxWidth: 12, filter: item => !item.text.includes('Confidenza') },
    },
  };
  if (Chart.registry?.plugins?.get('annotation')) {
    pluginsConfig.annotation = {
      annotations: {
        targetBox: {
          type: 'box',
          yMin: toDisplayGlucose(tLow),
          yMax: toDisplayGlucose(tHigh),
          backgroundColor: 'rgba(16, 185, 129, 0.08)',
          borderColor: 'rgba(16, 185, 129, 0.25)',
          borderWidth: 1,
        },
      },
    };
  }

  state.charts.main = new Chart(ctx, {
    type: 'line',
    data: {
      labels: allLabels,
      datasets: [
        {
          label: `Glicemia CGM (${state.unit})`,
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
      plugins: pluginsConfig,
      scales: {
        x: { ticks: { color: '#64748b', maxTicksLimit: 10 }, grid: { color: 'rgba(148, 163, 184, 0.06)' } },
        y: {
          min: isMmol ? 2.0 : 40,
          suggestedMax: isMmol ? 15.0 : 260,
          title: { display: true, text: state.unit, color: '#64748b' },
          ticks: { color: '#94a3b8' },
          grid: { color: 'rgba(148, 163, 184, 0.08)' },
        },
      },
    },
  });
}

function clearAnalyticsView(message) {
  if (state.charts.agp) {
    state.charts.agp.destroy();
    state.charts.agp = null;
  }
  if (state.charts.a1c) {
    state.charts.a1c.destroy();
    state.charts.a1c = null;
  }
  document.getElementById('an-gmi').textContent = '--%';
  document.getElementById('an-ea1c').textContent = 'eA1c: --% (-- mmol/mol)';
  document.getElementById('an-a1c-90').textContent = '--%';
  document.getElementById('an-a1c-trend').textContent = 'Trend: --';
  document.getElementById('an-cv').textContent = '--%';
  document.getElementById('an-sd-mage').textContent = `SD: -- | MAGE: --`;
  document.getElementById('an-risk-idx').textContent = '-- / --';
  document.getElementById('patterns-grid').innerHTML = '';

  const emptyEl = document.getElementById('analytics-empty-state');
  if (emptyEl) {
    emptyEl.textContent = message || 'Nessun dato CGM disponibile per la finestra selezionata.';
    emptyEl.classList.remove('hidden');
  }
}

// --- Analytics Tab ---
async function loadAnalytics(days = 14) {
  state.analyticsDays = Number(days);
  const gmiLabelEl = document.getElementById('card-gmi-label');
  if (gmiLabelEl) gmiLabelEl.textContent = `GMI / eA1c (${state.analyticsDays}g)`;
  const tirTitleEl = document.getElementById('tir-window-title');
  if (tirTitleEl) tirTitleEl.textContent = `Time in Range (${state.analyticsDays} giorni)`;

  let an;
  try {
    an = await apiFetch(`/api/analytics?days=${state.analyticsDays}`);
  } catch (err) {
    state.analytics = { error: err.message };
    clearAnalyticsView(`Errore caricamento analisi: ${err.message}`);
    showToast(err.message, 'error');
    return;
  }

  state.analytics = an;
  if (!an || an.error) {
    clearAnalyticsView(an?.error || 'Nessun dato disponibile per la finestra selezionata.');
    return;
  }

  const emptyEl = document.getElementById('analytics-empty-state');
  if (emptyEl) {
    emptyEl.classList.add('hidden');
    emptyEl.textContent = '';
  }

  document.getElementById('an-gmi').textContent = `${an.gmi}%`;
  document.getElementById('an-ea1c').textContent = `eA1c: ${an.ea1c}% (${an.a1c_ifcc} mmol/mol)`;
  document.getElementById('an-a1c-90').textContent = `${an.a1c_projection.projected_90d}%`;
  const dirMap = { improving: 'In miglioramento 📉', rising: 'In aumento 📈', stable: 'Stabile ➡️' };
  document.getElementById('an-a1c-trend').textContent = `Trend: ${dirMap[an.a1c_projection.trend_direction] || 'Stabile'}`;
  document.getElementById('an-cv').textContent = `${an.cv}%`;
  document.getElementById('an-sd-mage').textContent = `SD: ${fmtGlucosePrecise(an.sd)} ${state.unit} | MAGE: ${fmtGlucosePrecise(an.mage)} ${state.unit}`;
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
      <p class="font-semibold text-sm">${escapeHtml(p.title)}</p>
      <p class="text-xs opacity-90 mt-1">${escapeHtml(p.description)}</p>
    </div>
  `).join('');

  if (typeof Chart === 'undefined') {
    if (state.charts.agp) { state.charts.agp.destroy(); state.charts.agp = null; }
    if (state.charts.a1c) { state.charts.a1c.destroy(); state.charts.a1c = null; }
    renderChartFallback('agpChart', 'Grafico AGP non disponibile offline (Chart.js CDN non raggiungibile).');
    renderChartFallback('a1cChart', 'Grafico traiettoria A1c non disponibile offline (Chart.js CDN non raggiungibile).');
    return;
  }
  clearChartFallback('agpChart');
  clearChartFallback('a1cChart');

  const isMmol = state.unit === 'mmol/L';

  // AGP Chart
  const agpCtx = document.getElementById('agpChart').getContext('2d');
  if (state.charts.agp) state.charts.agp.destroy();
  state.charts.agp = new Chart(agpCtx, {
    type: 'line',
    data: {
      labels: an.agp.map(a => a.label),
      datasets: [
        { label: 'P90', data: an.agp.map(a => toDisplayGlucose(a.p90)), borderColor: 'transparent', backgroundColor: 'rgba(56, 189, 248, 0.12)', fill: '+1', pointRadius: 0, tension: 0.35 },
        { label: 'P10', data: an.agp.map(a => toDisplayGlucose(a.p10)), borderColor: 'transparent', pointRadius: 0, fill: false, tension: 0.35 },
        { label: 'P75', data: an.agp.map(a => toDisplayGlucose(a.p75)), borderColor: 'transparent', backgroundColor: 'rgba(56, 189, 248, 0.25)', fill: '+1', pointRadius: 0, tension: 0.35 },
        { label: 'P25', data: an.agp.map(a => toDisplayGlucose(a.p25)), borderColor: 'transparent', pointRadius: 0, fill: false, tension: 0.35 },
        { label: `Mediana (P50) ${state.unit}`, data: an.agp.map(a => toDisplayGlucose(a.p50)), borderColor: '#38bdf8', borderWidth: 2.5, pointRadius: 0, tension: 0.35 },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { labels: { color: '#94a3b8', filter: i => i.text.includes('Mediana') } } },
      scales: {
        x: { ticks: { color: '#64748b' }, grid: { color: 'rgba(148,163,184,0.06)' } },
        y: {
          min: isMmol ? 2.0 : 40,
          suggestedMax: isMmol ? 14.0 : 240,
          title: { display: true, text: state.unit, color: '#64748b' },
          ticks: { color: '#94a3b8' },
          grid: { color: 'rgba(148,163,184,0.08)' },
        },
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
    if (!devGrid.dataset.boundClick) {
      devGrid.dataset.boundClick = '1';
      devGrid.addEventListener('click', (e) => {
        const btn = typeof e.target?.closest === 'function'
          ? e.target.closest('button[data-device-action]')
          : (e.target?.dataset?.deviceAction ? e.target : null);
        if (!btn) return;
        const action = btn.dataset?.deviceAction;
        const provider = btn.dataset?.provider;
        if (!provider) return;
        if (action === 'sync') syncDevice(provider);
        else if (action === 'toggle') toggleDevice(provider);
      });
    }
    const devIcons = { apple_watch: '⌚', garmin: '🧭', oura: '💍', fitbit: '🏃' };
    devGrid.innerHTML = devices.map(d => {
      const safeProvider = escapeHtml(d.provider);
      return `
      <div class="bg-slate-900/80 border ${d.connected ? 'border-emerald-500/40' : 'border-slate-800'} rounded-xl p-3.5 flex flex-col justify-between gap-2.5">
        <div>
          <div class="flex items-center justify-between">
            <span class="text-lg">${devIcons[d.provider] || '⌚'}</span>
            <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold ${d.connected ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-800 text-slate-400'}">${d.connected ? 'Connesso' : 'Disconnesso'}</span>
          </div>
          <p class="text-xs font-semibold text-white mt-1.5">${escapeHtml(d.device_name)}</p>
          <p class="text-[10px] text-slate-400 mt-0.5">${escapeHtml(d.capabilities)}</p>
          <p class="text-[10px] text-slate-500 mt-1">Ultimo sync: ${d.last_sync ? escapeHtml(fmtTime(d.last_sync)) : 'Mai'}</p>
        </div>
        <div class="flex gap-1.5 pt-1 no-print">
          <button type="button" data-device-action="sync" data-provider="${safeProvider}" class="flex-1 py-1.5 rounded-lg bg-cyan-500/20 hover:bg-cyan-500/30 text-cyan-300 text-[11px] font-medium">🔄 Sync</button>
          <button type="button" data-device-action="toggle" data-provider="${safeProvider}" class="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-[11px]">${d.connected ? 'Scollega' : 'Collega'}</button>
        </div>
      </div>
    `;
    }).join('');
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
        <p class="text-[11px] text-slate-400">${escapeHtml(it.label)}</p>
        <p class="font-mono-num text-2xl font-bold ${it.color} mt-1">${escapeHtml(it.val)} <span class="text-xs text-slate-400 font-normal">${escapeHtml(it.unit)}</span></p>
      </div>
    `).join('');
  } else if (grid) {
    grid.innerHTML = '<div class="col-span-full glass-card p-4 text-xs text-slate-500">Nessun dato vitale disponibile.</div>';
  }

  // Anomalies List
  const anomList = document.getElementById('anomalies-list');
  if (anomList) {
    if (!anomalies.length) {
      anomList.innerHTML = '<p class="text-xs text-slate-500">Nessuna anomalia rilevata. Tutti i parametri sono nella norma.</p>';
    } else {
      anomList.innerHTML = anomalies.map(a => {
        const aid = Number(a.id);
        return `
        <div class="bg-slate-900/70 border ${a.status === 'open' ? 'border-amber-500/40' : 'border-slate-800'} rounded-xl p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
          <div>
            <div class="flex items-center gap-2">
              <span class="font-semibold text-white">${escapeHtml(a.title)}</span>
              <span class="px-2 py-0.5 rounded-full text-[10px] ${a.status === 'open' ? 'bg-amber-500/20 text-amber-300' : 'bg-slate-800 text-slate-400'}">${a.status === 'open' ? 'Aperta' : 'Gestita'}</span>
            </div>
            <p class="text-slate-400 mt-1">${escapeHtml(a.metrics_summary)}</p>
          </div>
          <div class="flex gap-2 shrink-0 no-print">
            <button data-anom-ask="${aid}" onclick="askLlmAboutLatestAnomaly(${aid}, this)" class="px-3 py-1.5 rounded-lg bg-purple-500/20 hover:bg-purple-500/30 text-purple-300 font-medium disabled:opacity-50">🤖 Chiedi via LLM</button>
            ${a.status === 'open' ? `<button data-anom-ack="${aid}" onclick="ackLatestAnomaly(${aid}, this)" class="px-2.5 py-1.5 rounded-lg bg-slate-800 text-slate-300 disabled:opacity-50">Chiudi</button>` : ''}
          </div>
        </div>
      `;
      }).join('');
    }
  }

  if (typeof Chart === 'undefined') {
    if (state.charts.vitals) { state.charts.vitals.destroy(); state.charts.vitals = null; }
    renderChartFallback('vitalsChart', 'Grafico parametri vitali non disponibile offline (Chart.js CDN non raggiungibile).');
    return;
  }
  clearChartFallback('vitalsChart');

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
  try {
    await apiFetch(`/api/devices/${encodeURIComponent(provider)}/toggle`, { method: 'POST' });
    await refreshAll();
    renderVitalsTab();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function syncDevice(provider) {
  try {
    await apiFetch('/api/devices/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider }),
    });
    await refreshAll();
    renderVitalsTab();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function simulateWearableAnomaly() {
  try {
    await apiFetch('/api/devices/sync', {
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
    await apiFetch('/api/ingest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ glucose: 218, source: 'cgm_sim' }),
    });
    await refreshAll();
    renderVitalsTab();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function askLlmAboutLatestAnomaly(anomalyId = state.latestOpenAnomalyId, triggerBtn = null) {
  if (!anomalyId) return;
  const sel = document.getElementById('ollama-model-select');
  const model = sel?.value || 'gemma4:31b-cloud';
  const bannerBtn = document.getElementById('anomaly-ask-btn');
  const buttons = [bannerBtn, triggerBtn].filter((b, idx, arr) => b && arr.indexOf(b) === idx);
  const originalTexts = buttons.map(b => b.textContent);
  buttons.forEach(b => {
    b.disabled = true;
    b.textContent = '⏳ Generazione...';
  });
  try {
    await apiFetch(`/api/anomalies/${anomalyId}/ask-llm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model }),
    });
    await loadChatHistory();
    switchTab('assistant');
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    buttons.forEach((b, idx) => {
      b.disabled = false;
      b.textContent = b === bannerBtn ? getAskButtonLabel() : originalTexts[idx];
    });
  }
}

async function ackLatestAnomaly(anomalyId = state.latestOpenAnomalyId, triggerBtn = null) {
  if (!anomalyId) return;
  if (triggerBtn) triggerBtn.disabled = true;
  try {
    await apiFetch(`/api/anomalies/${anomalyId}/ack`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_feedback: 'Verificato da utente' }),
    });
    await refreshAll();
    if (!document.getElementById('tab-vitals').classList.contains('hidden')) {
      renderVitalsTab();
    }
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    if (triggerBtn) triggerBtn.disabled = false;
  }
}

// --- Simulation Controls ---
async function triggerManualSim() {
  try {
    await apiFetch('/api/ingest', { method: 'POST' });
    await refreshAll();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function toggleSimulation() {
  const paused = !state.profile?.simulation_paused;
  try {
    await apiFetch('/api/profile', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ simulation_paused: paused }),
    });
    await refreshAll();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function changeScenario(scenario) {
  try {
    await apiFetch('/api/profile', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ simulation_scenario: scenario }),
    });
    await refreshAll();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

// --- Quick Log Modals ---
function setModalError(msg = '') {
  const errEl = document.getElementById('modal-error');
  if (!errEl) return;
  if (!msg) {
    errEl.classList.add('hidden');
    errEl.textContent = '';
    return;
  }
  errEl.textContent = msg;
  errEl.classList.remove('hidden');
}

function openLogModal(type) {
  state.modalType = type;
  setModalError('');
  const form = document.getElementById('modal-form');
  const title = document.getElementById('modal-title');
  if (type === 'meal') {
    title.textContent = '🍽️ Registra Pasto';
    form.innerHTML = `
      <input name="title" placeholder="Descrizione (es. Pasta integrale & pollo)" minlength="1" maxlength="120" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="text-xs text-slate-400">Carboidrati (g)</label>
          <input name="carbs" type="number" step="any" min="0" max="500" value="50" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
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
      <button type="submit" class="w-full py-2.5 rounded-xl bg-amber-500 text-slate-950 font-semibold disabled:opacity-50">Salva Pasto</button>
    `;
  } else if (type === 'insulin') {
    title.textContent = '💉 Registra Insulina';
    form.innerHTML = `
      <input name="title" placeholder="Descrizione (es. Bolo Pre-Pranzo)" value="Bolo Rapido" minlength="1" maxlength="120" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="text-xs text-slate-400">Unità (U)</label>
          <input name="insulin_units" type="number" step="any" min="0" max="100" value="5.0" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
        </div>
        <div>
          <label class="text-xs text-slate-400">Tipo</label>
          <select name="insulin_type" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white">
            <option value="rapid" selected>Rapida (Bolo)</option>
            <option value="basal">Basale (Lenta)</option>
          </select>
        </div>
      </div>
      <button type="submit" class="w-full py-2.5 rounded-xl bg-sky-500 text-slate-950 font-semibold disabled:opacity-50">Salva Insulina</button>
    `;
  } else if (type === 'exercise') {
    title.textContent = '🏃 Registra Attività Fisica';
    form.innerHTML = `
      <input name="title" placeholder="Attività (es. Corsa leggera)" value="Camminata Veloce" minlength="1" maxlength="120" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="text-xs text-slate-400">Durata (min)</label>
          <input name="duration_min" type="number" step="1" min="0" max="600" value="35" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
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
      <button type="submit" class="w-full py-2.5 rounded-xl bg-emerald-500 text-slate-950 font-semibold disabled:opacity-50">Salva Attività</button>
    `;
  } else if (type === 'reading') {
    title.textContent = '🩸 Inserisci Lettura Manuale';
    const isMmol = state.unit === 'mmol/L';
    form.innerHTML = `
      <div>
        <label class="text-xs text-slate-400">Glicemia (${escapeHtml(state.unit)})</label>
        <input name="glucose" type="number" step="any" min="${isMmol ? '1.2' : '20'}" max="${isMmol ? '33.2' : '600'}" value="${isMmol ? '6.7' : '120'}" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" required />
      </div>
      <button type="submit" class="w-full py-2.5 rounded-xl bg-purple-500 text-white font-semibold disabled:opacity-50">Invia Lettura</button>
    `;
  } else if (type === 'vitals') {
    title.textContent = '❤️ Registra Parametri Vitali';
    form.innerHTML = `
      <div class="grid grid-cols-2 gap-3">
        <div><label class="text-xs text-slate-400">FC (bpm)</label><input name="heart_rate" type="number" required min="30" max="220" step="1" value="72" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">HRV (ms)</label><input name="hrv" type="number" required min="5" max="200" step="1" value="52" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">PA Sistolica</label><input name="systolic_bp" type="number" required min="70" max="240" step="1" value="118" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">PA Diastolica</label><input name="diastolic_bp" type="number" required min="40" max="140" step="1" value="76" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">SpO2 (%)</label><input name="spo2" type="number" required min="70" max="100" step="any" value="98.5" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
        <div><label class="text-xs text-slate-400">Temp (°C)</label><input name="body_temp" type="number" required min="34" max="42" step="any" value="36.6" class="w-full bg-slate-900 border border-slate-700 rounded-xl px-3 py-2 text-white" /></div>
      </div>
      <button type="submit" class="w-full py-2.5 rounded-xl bg-rose-500 text-white font-semibold disabled:opacity-50">Salva Vitali</button>
    `;
  }
  document.getElementById('log-modal').classList.remove('hidden');
}

function closeLogModal() {
  setModalError('');
  document.getElementById('log-modal').classList.add('hidden');
}

async function submitLogModal(e) {
  e.preventDefault();
  setModalError('');
  const form = e.target;
  const submitBtn = form.querySelector('button[type="submit"]');
  const fd = new FormData(form);
  const data = Object.fromEntries(fd.entries());

  if (submitBtn) submitBtn.disabled = true;
  try {
    if (state.modalType === 'reading') {
      const rawVal = Number(data.glucose);
      const glucoseMgDl = state.unit === 'mmol/L'
        ? Number((rawVal * MGDL_PER_MMOLL).toFixed(1))
        : rawVal;
      if (!Number.isFinite(glucoseMgDl) || glucoseMgDl < 20 || glucoseMgDl > 600) {
        throw new Error(`Valore glicemico fuori intervallo consentito (20–600 mg/dL / 1.2–33.2 mmol/L).`);
      }
      await apiFetch('/api/ingest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ glucose: glucoseMgDl, source: 'manual_fingerstick' }),
      });
    } else if (state.modalType === 'vitals') {
      const latestSteps = state.dashboard?.latest_vital?.steps;
      const latestSleep = state.dashboard?.latest_vital?.sleep_score;
      await apiFetch('/api/vitals', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          heart_rate: Number(data.heart_rate),
          hrv: Number(data.hrv),
          systolic_bp: Number(data.systolic_bp),
          diastolic_bp: Number(data.diastolic_bp),
          spo2: Number(data.spo2),
          body_temp: Number(data.body_temp),
          steps: latestSteps !== null && latestSteps !== undefined ? Number(latestSteps) : 5000,
          sleep_score: latestSleep !== null && latestSleep !== undefined ? Number(latestSleep) : 82,
        }),
      });
    } else {
      const title = String(data.title ?? '').trim();
      if (!title) {
        throw new Error('Inserisci una descrizione valida.');
      }
      await apiFetch('/api/events', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          event_type: state.modalType,
          title,
          carbs: data.carbs !== undefined && data.carbs !== '' ? Number(data.carbs) : 0,
          glycemic_index: data.glycemic_index || 'medium',
          insulin_units: data.insulin_units !== undefined && data.insulin_units !== '' ? Number(data.insulin_units) : 0,
          insulin_type: data.insulin_type || 'rapid',
          duration_min: data.duration_min !== undefined && data.duration_min !== '' ? Number(data.duration_min) : 0,
          intensity: data.intensity || 'moderate',
        }),
      });
    }

    const savedType = state.modalType;
    closeLogModal();
    await refreshAll();
    if (savedType === 'vitals') renderVitalsTab();
    showToast('Registrato con successo.', 'success');
  } catch (err) {
    setModalError(err.message);
  } finally {
    if (submitBtn) submitBtn.disabled = false;
  }
}

// --- Settings ---
function setProfileFeedback(message = '', type = 'info') {
  const el = document.getElementById('profile-feedback');
  if (!el) return;
  if (!message) {
    el.classList.add('hidden');
    el.textContent = '';
    return;
  }
  const styles = {
    error: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
    success: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
    info: 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300',
  };
  el.className = `sm:col-span-2 rounded-xl border text-xs px-3 py-2 ${styles[type] || styles.info}`;
  el.textContent = message;
  el.classList.remove('hidden');
}

function populateSettingsForm(force = false) {
  const p = state.profile;
  if (!p) return;
  const settingsTab = document.getElementById('tab-settings');
  const isSettingsActive = settingsTab && !settingsTab.classList.contains('hidden');
  const form = document.getElementById('profile-form');
  const formFocused = form && form.contains(document.activeElement);
  if (!force && (state.settingsDirty || isSettingsActive || formFocused)) {
    return;
  }

  document.getElementById('prof-name').value = p.name;
  document.getElementById('prof-age').value = p.age;
  document.getElementById('prof-type').value = p.diabetes_type;
  document.getElementById('prof-unit').value = p.unit;
  document.getElementById('prof-tlow').value = p.target_low;
  document.getElementById('prof-thigh').value = p.target_high;
  document.getElementById('prof-ic').value = p.carb_ratio;
  document.getElementById('prof-isf').value = p.isf;

  state.settingsDirty = false;
  document.getElementById('settings-dirty-badge')?.classList.add('hidden');
}

function resetSettingsForm() {
  state.settingsDirty = false;
  populateSettingsForm(true);
  setProfileFeedback('');
}

async function saveProfile(e) {
  e.preventDefault();
  setProfileFeedback('');

  const name = document.getElementById('prof-name').value.trim();
  const age = Number(document.getElementById('prof-age').value);
  const diabetesType = document.getElementById('prof-type').value;
  const unit = document.getElementById('prof-unit').value;
  const targetLow = Number(document.getElementById('prof-tlow').value);
  const targetHigh = Number(document.getElementById('prof-thigh').value);
  const carbRatio = Number(document.getElementById('prof-ic').value);
  const isf = Number(document.getElementById('prof-isf').value);

  if (!name) {
    setProfileFeedback('Il nome paziente è obbligatorio.', 'error');
    return;
  }
  if (!Number.isFinite(targetLow) || !Number.isFinite(targetHigh) || targetLow >= targetHigh) {
    setProfileFeedback('Target Minimo deve essere strettamente inferiore al Target Massimo.', 'error');
    return;
  }

  const saveBtn = document.getElementById('prof-save-btn');
  if (saveBtn) saveBtn.disabled = true;
  try {
    const resData = await apiFetch('/api/profile', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name,
        age,
        diabetes_type: diabetesType,
        unit,
        target_low: targetLow,
        target_high: targetHigh,
        carb_ratio: carbRatio,
        isf,
      }),
    });
    if (resData?.profile) {
      state.profile = resData.profile;
      state.unit = resData.profile.unit || state.unit;
    }
    state.settingsDirty = false;
    populateSettingsForm(true);
    setProfileFeedback('Impostazioni salvate con successo.', 'success');
    showToast('Impostazioni salvate!', 'success');
    await refreshAll();
  } catch (err) {
    setProfileFeedback(`Errore salvataggio: ${err.message}`, 'error');
    showToast(err.message, 'error');
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

// --- Ollama Virtual Assistant ---
async function loadOllamaModels() {
  const sel = document.getElementById('ollama-model-select');
  const badge = document.getElementById('ollama-status-badge');
  const prevVal = sel ? sel.value : '';
  try {
    const data = await apiFetch('/api/ollama/models');
    if (!data.available || !Array.isArray(data.models) || !data.models.length) {
      state.ollamaAvailable = false;
      if (sel) sel.innerHTML = '<option value="">Ollama offline (nessun modello)</option>';
      if (badge) {
        badge.textContent = '🔴 Ollama Offline';
        badge.title = data.error || 'Servizio Ollama locale non raggiungibile';
        badge.className = 'px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-rose-500/15 text-rose-300 border border-rose-500/30';
        badge.classList.remove('hidden');
      }
      return;
    }
    state.ollamaAvailable = true;
    const names = data.models.map(m => String(m.name));
    if (sel) {
      sel.innerHTML = names.map(name => `<option value="${escapeHtml(name)}">🦙 ${escapeHtml(name)}</option>`).join('');
      if (prevVal && names.includes(prevVal)) sel.value = prevVal;
    }
    if (badge) {
      badge.textContent = `🟢 Online (${names.length})`;
      badge.title = 'Ollama locale attivo';
      badge.className = 'px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30';
      badge.classList.remove('hidden');
    }
  } catch (err) {
    state.ollamaAvailable = false;
    if (sel) sel.innerHTML = '<option value="">Ollama offline (nessun modello)</option>';
    if (badge) {
      badge.textContent = '🔴 Ollama Offline';
      badge.title = err.message;
      badge.className = 'px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-rose-500/15 text-rose-300 border border-rose-500/30';
      badge.classList.remove('hidden');
    }
  }
}

async function loadChatHistory() {
  try {
    const data = await apiFetch('/api/assistant/history');
    const box = document.getElementById('chat-messages');
    if (!data.messages || data.messages.length === 0) return;
    box.innerHTML = '';
    data.messages.forEach(m => appendChatBubble(m.role, m.content, m.model));
  } catch (err) {
    showToast(`Errore caricamento chat: ${err.message}`, 'error');
  }
}

async function clearChatHistory() {
  try {
    await apiFetch('/api/assistant/history', { method: 'DELETE' });
    document.getElementById('chat-messages').innerHTML = `
      <div class="bg-slate-900/70 border border-slate-800 rounded-2xl p-4 text-xs text-slate-300 max-w-2xl">
        Cronologia azzerata. Chiedimi pure qualsiasi consiglio su pasti, insulina o trend!
      </div>
    `;
    showToast('Cronologia chat azzerata.', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  }
}

async function previewAssistantContext() {
  try {
    const data = await apiFetch('/api/assistant/context');
    document.getElementById('context-preview-text').textContent = data.context || '';
    document.getElementById('context-modal').classList.remove('hidden');
  } catch (err) {
    showToast(err.message, 'error');
  }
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
    const rendered = renderMarkdownSafe(content);
    bubble.innerHTML = `${model ? `<div class="text-[10px] text-purple-400 font-mono-num mb-1">Modello: ${escapeHtml(model)}</div>` : ''}<div class="prose-body">${rendered}</div>`;
  }
  wrap.appendChild(bubble);
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;
  return bubble;
}

function sendQuickPrompt(text) {
  if (document.getElementById('chat-send-btn')?.disabled) return;
  document.getElementById('chat-input').value = text;
  document.getElementById('chat-input').form.dispatchEvent(new Event('submit', { cancelable: true }));
}

async function handleChatSubmit(e) {
  e.preventDefault();
  const sendBtn = document.getElementById('chat-send-btn');
  if (sendBtn?.disabled) return;
  const input = document.getElementById('chat-input');
  const model = document.getElementById('ollama-model-select').value;
  const msg = input.value.trim();
  if (!msg) return;
  if (!model) {
    showToast('Ollama offline o nessun modello disponibile. Avvia Ollama o premi 🔄.', 'error');
    return;
  }

  input.value = '';
  if (sendBtn) sendBtn.disabled = true;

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
    const result = await consumeSseResponse(res, {
      onToken: (token) => {
        fullText += token;
        proseBody.innerHTML = renderMarkdownSafe(fullText);
        const box = document.getElementById('chat-messages');
        box.scrollTop = box.scrollHeight;
      },
      onError: (errMsg) => {
        const errHtml = `<div class="mt-2 text-rose-400 text-xs">${escapeHtml(errMsg)}</div>`;
        proseBody.innerHTML = fullText.trim()
          ? `${renderMarkdownSafe(fullText)}${errHtml}`
          : `<span class="text-rose-400">${escapeHtml(errMsg)}</span>`;
      },
    });
    if (!result.hadError && !result.receivedAnyToken) {
      proseBody.innerHTML = '<span class="text-amber-300">Nessuna risposta ricevuta dal modello Ollama.</span>';
    }
  } catch (err) {
    const errHtml = `<div class="mt-2 text-rose-400 text-xs">Errore di rete: ${escapeHtml(err.message)}</div>`;
    proseBody.innerHTML = fullText.trim()
      ? `${renderMarkdownSafe(fullText)}${errHtml}`
      : `<span class="text-rose-400">Errore di rete: ${escapeHtml(err.message)}</span>`;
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
  const profileForm = document.getElementById('profile-form');
  if (profileForm) {
    const markDirty = () => {
      state.settingsDirty = true;
      document.getElementById('settings-dirty-badge')?.classList.remove('hidden');
      setProfileFeedback('');
    };
    profileForm.addEventListener('input', markDirty);
    profileForm.addEventListener('change', markDirty);
  }

  await refreshAll();
  await loadOllamaModels();
  await loadChatHistory();
})();
