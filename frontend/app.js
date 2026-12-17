/* Kasten // Master Scheduler — vanilla JS frontend */
'use strict';

const DAY = 1440, SLOT = 5;
const ST = {
  view: null, me: null, hidden: new Set(JSON.parse(localStorage.getItem('ks-hidden') || '[]')),
  pending: new Map(), tz: 0, tzLabel: 'UTC', scope: 'same_cluster',
  showPolicies: true, showActual: true, edit: false, profiles: {}, drag: null,
};
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

/* ─── API / UI helpers ─────────────────────────────────────── */
async function api(method, path, body) {
  const r = await fetch(path, {method, headers: body ? {'Content-Type': 'application/json'} : {},
    body: body ? JSON.stringify(body) : undefined, credentials: 'same-origin'});
  if (r.status === 401) { location.href = '/login'; throw new Error('not authenticated'); }
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('json') ? await r.json() : await r.text();
  if (!r.ok) { const e = new Error(data.error || data || r.statusText); e.detail = data.detail; e.status = r.status; throw e; }
  return data;
}
function toast(msg, type = 'ok', ms = 4500) {
  const t = document.createElement('div');
  t.className = 'toast ' + (type === 'ok' ? '' : type);
  t.innerHTML = msg;
  $('#toasts').appendChild(t);
  setTimeout(() => t.remove(), ms);
}
const mod = m => ((m % DAY) + DAY) % DAY;
const hm = m => { m = mod(m); return String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0'); };
const dhm = m => hm(m + ST.tz);                      // UTC minute → display tz
const fromDisp = s => { const [h, m] = s.split(':').map(Number); return mod(h * 60 + m - ST.tz); };
const dur = m => m == null ? '–' : m < 60 ? `${m.toFixed(m < 10 ? 1 : 0)}m` : `${Math.floor(m / 60)}h ${String(Math.round(m % 60)).padStart(2, '0')}m`;
function ts(iso) {
  if (!iso) return '–';
  const d = new Date(new Date(iso).getTime() + ST.tz * 60000);
  return d.toISOString().slice(0, 16).replace('T', ' ');
}
const stateBadge = s => `<span class="badge ${s === 'Complete' ? 'b-ok' : s === 'Running' || s === 'Pending' ? 'b-info' : s ? 'b-bad' : 'b-mute'}">${esc(s || 'never')}</span>`;
const fitBadge = f => !f || f.util_pct == null ? '<span class="badge b-mute">n/a</span>'
  : `<span class="badge ${f.status === 'ok' ? 'b-ok' : f.status === 'warn' ? 'b-warn' : 'b-bad'}">${f.util_pct}%</span>`;
const meter = f => !f || f.util_pct == null ? '' :
  `<div class="meter ${f.status}"><div style="width:${Math.min(100, f.util_pct)}%"></div></div>`;

/* ─── schedule maths (mirror of backend schedule.py) ───────── */
function wrapSeg(s, e) {
  const len = e - s; if (len <= 0) return []; if (len >= DAY) return [[0, DAY]];
  s = mod(s); e = s + len; return e <= DAY ? [[s, e]] : [[s, DAY], [0, e - DAY]];
}
function merge(segs) {
  const out = []; for (const [s, e] of [...segs].sort((a, b) => a[0] - b[0])) {
    if (out.length && s <= out[out.length - 1][1]) out[out.length - 1][1] = Math.max(out[out.length - 1][1], e);
    else out.push([s, e]);
  } return out;
}
const winLen = (s, e) => { const l = mod(e - s); return l === 0 ? DAY : l; };
const TYPES = ['s3', 'vbr', 'azure', 'gcs', 'objectstore', 'nfs', 'profile'];
function targetKey(t) {        // mirror of schedule.target_key: host, or host/repo for VBR
  let s = String(t || '').trim().toLowerCase(), m = s.match(/^([a-z0-9]+):(?!\/\/)/);
  if (m && TYPES.includes(m[1])) {
    if (['nfs', 'profile'].includes(m[1])) return s;
    s = s.slice(m[0].length);
    if (m[1] === 'vbr') { const i = s.indexOf('/'), host = (i < 0 ? s : s.slice(0, i)).split(':')[0], repo = i < 0 ? '' : s.slice(i + 1).trim(); return repo ? `${host}/${repo}` : host; }
  }
  s = s.replace(/^[a-z][a-z0-9+.-]*:\/\//, '');
  return s.split('/')[0].split(':')[0] || String(t);
}
const keysMatch = (a, b) => a === b || b.startsWith(a + '/') || a.startsWith(b + '/');
function sharedTargets(ta, tb) {
  const ka = [...new Set((ta || []).map(targetKey))], kb = [...new Set((tb || []).map(targetKey))], out = new Set();
  for (const x of ka) for (const y of kb) if (keysMatch(x, y)) out.add(x.length >= y.length ? x : y);
  return [...out];
}
function epLabel(key, labels, kind) {   // keep original case for VBR repo names
  if (kind === 'server') return `${key} — VBR server, all repos`;
  const l = [...labels].find(x => /^vbr:/i.test(x) && x.includes('/'));
  if (kind === 'repo' && l) { const [h, ...r] = l.slice(4).split('/'); return `${h.split(':')[0]} › ${r.join('/')}`; }
  return key;
}
const gid = r => r.cluster_id ?? 'ext';
function intersections(a, b) {
  const out = []; for (const [s1, e1] of a) for (const [s2, e2] of b) { const s = Math.max(s1, s2), e = Math.min(e1, e2); if (e > s) out.push([s, e]); }
  return merge(out);
}
function concurrency(rows) {
  const c = new Array(DAY / SLOT).fill(0);
  for (const r of rows) for (const [s, e] of r.segments) for (let i = Math.floor(s / SLOT); i < Math.ceil(e / SLOT); i++) c[i % c.length]++;
  return c;
}
function overlaps(rows) {
  const out = [];
  for (let i = 0; i < rows.length; i++) for (let j = i + 1; j < rows.length; j++) {
    const a = rows[i], b = rows[j], spans = intersections(a.segments, b.segments);
    if (!spans.length) continue;
    const shared = sharedTargets(a.targets, b.targets);
    out.push({a, b, spans, minutes: spans.reduce((t, [s, e]) => t + e - s, 0), same: a.cluster_id != null && a.cluster_id === b.cluster_id, shared,
      conditional: ['@weekly', '@monthly', '@yearly'].includes(a.frequency) || ['@weekly', '@monthly', '@yearly'].includes(b.frequency)});
  }
  return out.sort((x, y) => (x.same === y.same ? y.minutes - x.minutes : x.same ? -1 : 1));
}
const inScope = o => ST.scope === 'all' || o.same || (ST.scope === 'shared_target' && o.shared.length);
const shift = segs => segs.flatMap(([s, e]) => wrapSeg(s + ST.tz, e + ST.tz));

function effectiveRows() {
  if (!ST.view) return [];
  return ST.view.rows
    .filter(r => !ST.hidden.has(gid(r)) && (ST.showPolicies || r.source !== 'policy'))
    .map(r => {
      const p = ST.pending.get(r.key);
      if (!p) return r;
      const len = winLen(p.start, p.end);
      const fitPct = r.fit && r.fit.longest ? Math.round(1000 * r.fit.longest / len) / 10 : null;
      const warn = ST.view.settings.fit_warn_pct || 80;
      return {...r, pendingChange: true, kind: 'window', window: {start: p.start, end: p.end}, window_len: len,
        segments: wrapSeg(p.start, p.start + len),
        fit: {...r.fit, util_pct: fitPct, status: fitPct == null ? 'unknown' : fitPct < warn ? 'ok' : fitPct <= 100 ? 'warn' : 'over'}};
    });
}

/* ─── boot ─────────────────────────────────────────────────── */
async function boot() {
  ST.me = await api('GET', '/api/me');
  if (ST.me.demo) $('#demo-pill').classList.remove('hidden');
  if (ST.me.auth) $('#btn-logout').classList.remove('hidden');
  $$('#nav button').forEach(b => b.onclick = () => showView(b.dataset.view));
  $('#btn-theme').onclick = () => {
    const t = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    document.documentElement.dataset.theme = t; localStorage.setItem('ks-theme', t); renderSchedule();
  };
  $('#btn-logout').onclick = async () => { await api('POST', '/api/logout'); location.href = '/login'; };
  $('#btn-refresh').onclick = forceRefresh;
  $('#opt-policies').onchange = e => { ST.showPolicies = e.target.checked; renderSchedule(); };
  $('#opt-actual').onchange = e => { ST.showActual = e.target.checked; renderSchedule(); };
  $('#opt-scope').onchange = e => { ST.scope = e.target.value; renderSchedule(); };
  $('#opt-edit').onchange = e => { ST.edit = e.target.checked; renderSchedule(); };
  $('#btn-pdf').onclick = exportPdf;
  $('#btn-new').onclick = () => openPresetForm({mode: 'new'});
  $('#btn-ext').onclick = () => openExternalForm();
  $('#btn-new2').onclick = () => openPresetForm({mode: 'master-new'});
  $('#btn-import').onclick = openImport;
  $('#btn-add-cluster').onclick = () => openClusterForm();
  $('#btn-rbac').onclick = openRbacHelp;
  $('#btn-discard').onclick = () => { ST.pending.clear(); renderSchedule(); };
  $('#btn-apply').onclick = applyPending;
  buildTzSelect();
  window.addEventListener('resize', () => renderGantt());
  await loadView();
  ST.scope = ST.view.settings.overlap_scope || 'same_cluster';
  $('#opt-scope').value = ST.scope;
  renderSchedule();
  setInterval(() => loadView().then(renderSchedule).catch(() => {}), 60000);
}

function buildTzSelect() {
  const local = -new Date().getTimezoneOffset();
  const fmt = o => `UTC${o >= 0 ? '+' : '−'}${Math.floor(Math.abs(o) / 60)}${Math.abs(o) % 60 ? ':' + String(Math.abs(o) % 60).padStart(2, '0') : ''}`;
  const opts = [['0', 'UTC'], [String(local), `Browser (${fmt(local)})`]];
  for (let h = -12; h <= 14; h++) if (h) opts.push([String(h * 60), fmt(h * 60)]);
  opts.push(['330', fmt(330)], ['570', fmt(570)]);
  $('#opt-tz').innerHTML = opts.map(([v, l]) => `<option value="${v}">${l}</option>`).join('');
  const saved = localStorage.getItem('ks-tz');
  $('#opt-tz').value = saved ?? '0';
  const apply = () => { ST.tz = Number($('#opt-tz').value); ST.tzLabel = $('#opt-tz').selectedOptions[0].text.replace(/^Browser \((.*)\)$/, '$1'); };
  apply();
  $('#opt-tz').onchange = () => { localStorage.setItem('ks-tz', $('#opt-tz').value); apply(); renderSchedule(); };
}

function showView(v) {
  $$('#nav button').forEach(b => b.classList.toggle('active', b.dataset.view === v));
  $$('.view').forEach(s => s.classList.toggle('active', s.id === 'view-' + v));
  $('#pending').classList.toggle('hidden', v !== 'schedule' || !ST.pending.size);
  ({schedule: renderSchedule, library: renderLibrary, clusters: renderClusters, audit: renderAudit, settings: renderSettings})[v]();
}

async function loadView() {
  ST.view = await api('GET', '/api/view?policies=1');
  const g = ST.view.generated_at;
  $('#refresh-txt').textContent = g ? 'Updated ' + ts(g).slice(11) + ' ' + ST.tzLabel : 'Collecting…';
  $('#refresh-pill').classList.toggle('busy', !!ST.view.refreshing || !g);
  if (!g) setTimeout(() => loadView().then(renderSchedule), 3000);
}
async function forceRefresh() {
  $('#refresh-pill').classList.add('busy');
  try { ST.view = await api('POST', '/api/refresh'); await loadView(); renderSchedule(); toast('All clusters refreshed'); }
  catch (e) { toast(esc(e.message), 'err'); }
  finally { $('#refresh-pill').classList.remove('busy'); }
}

/* ─── schedule view ────────────────────────────────────────── */
function renderSchedule() {
  if (!ST.view) return;
  renderChips(); renderStats(); renderGantt(); renderEndpoints(); renderOverlapTable(); renderFitTable(); renderPending();
}

function renderChips() {
  $('#cluster-chips').innerHTML = ST.view.clusters.map(c =>
    `<span class="chip ${ST.hidden.has(c.id) ? 'off' : 'on'} ${c.ok ? '' : 'err'}" data-id="${c.id}" title="${esc(c.error || c.k8s_version || '')}">
      <span class="sw" style="background:${c.colour}"></span>${esc(c.name)}${c.ok ? '' : ' ⚠'}</span>`).join('') +
    (ST.view.manual_count ? `<span class="chip ${ST.hidden.has('ext') ? 'off' : 'on'}" data-id="ext" title="Manually entered external jobs">
      <span class="sw" style="background:transparent;border:1.5px solid var(--text2);border-radius:2px;transform:rotate(45deg)"></span>External (${ST.view.manual_count})</span>` : '') ||
    '<span class="muted">No clusters yet — add one under Clusters.</span>';
  $$('#cluster-chips .chip').forEach(ch => ch.onclick = () => {
    const id = ch.dataset.id === 'ext' ? 'ext' : Number(ch.dataset.id); ST.hidden.has(id) ? ST.hidden.delete(id) : ST.hidden.add(id);
    localStorage.setItem('ks-hidden', JSON.stringify([...ST.hidden])); renderSchedule();
  });
}

function renderStats() {
  const rows = effectiveRows(), conc = concurrency(rows), ovs = overlaps(rows).filter(inScope);
  const peak = Math.max(0, ...conc), peakAt = conc.indexOf(peak) * SLOT;
  const cl = ST.view.clusters.filter(c => !ST.hidden.has(c.id)), up = cl.filter(c => c.ok).length;
  const warn = rows.filter(r => ['warn', 'over'].includes(r.fit.status)).length;
  const over = rows.filter(r => r.fit.status === 'over').length;
  const s = (k, v, sub, cls = '') => `<div class="stat ${cls}"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${sub}</div></div>`;
  $('#stats').innerHTML =
    s('Schedules', rows.length, `${rows.filter(r => r.source === 'preset').length} presets · ${rows.filter(r => r.source === 'policy').length} policies · ${rows.filter(r => r.source === 'manual').length} external`) +
    s('Clusters online', `${up}/${cl.length}`, cl.filter(c => !c.ok).map(c => esc(c.name)).join(', ') || 'all reachable', up < cl.length ? 'bad' : 'good') +
    s('Peak concurrency', peak, peak ? `at ${dhm(peakAt)} ${ST.tzLabel}` : '—', peak >= 4 ? 'warn' : '') +
    s('Overlaps in scope', ovs.length, `${ovs.reduce((t, o) => t + o.minutes, 0)} overlapping minutes`, ovs.length ? 'warn' : 'good') +
    s('Window warnings', warn, over ? `${over} schedule(s) exceed their window` : `≥ ${ST.view.settings.fit_warn_pct}% utilisation`, over ? 'bad' : warn ? 'warn' : 'good');
}

function cssVar(n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }

function renderGantt() {
  const svg = $('#gantt'); if (!ST.view) return;
  const rows = effectiveRows();
  const W = Math.max(1000, $('#gantt-wrap').clientWidth), LW = 300, CW = W - LW - 18;
  const px = m => LW + CW * m / DAY;
  const AX = 24, CONC = 22, TOP = AX + CONC + 10, RH = 32, GH = 26;
  const ovs = overlaps(rows).filter(inScope), ospans = {};
  for (const o of ovs) for (const r of [o.a, o.b]) (ospans[r.key] ||= []).push(...o.spans);
  const conc = concurrency(rows), peak = Math.max(1, ...conc);
  const C = {grid: cssVar('--grid'), major: cssVar('--grid-major'), t2: cssVar('--text2'), t3: cssVar('--text3'),
    text: cssVar('--text'), acc: cssVar('--accent'), red: cssVar('--red'), alt: cssVar('--row-alt'), s2: cssVar('--surface2'), yel: cssVar('--yellow')};
  const groups = [];
  for (const c of ST.view.clusters) if (!ST.hidden.has(c.id)) groups.push({c, rows: rows.filter(r => r.cluster_id === c.id)});
  const ext = rows.filter(r => r.source === 'manual');
  if (ext.length) groups.push({ext: true, c: {id: 'ext', name: 'External schedules', colour: C.t2, ok: true}, rows: ext});
  let H = TOP; for (const g of groups) H += GH + Math.max(1, g.rows.length) * RH;
  H += 8;
  const o = [];
  o.push(`<defs><pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
    <rect width="3" height="6" fill="${C.red}" opacity=".85"/></pattern>
    <pattern id="stag" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(-45)">
    <rect width="1.5" height="8" fill="#fff" opacity=".22"/></pattern>
    <pattern id="obs" width="4" height="4" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r=".9" fill="${C.text}" opacity=".55"/></pattern></defs>`);
  // axis
  for (let h = 0; h < 24; h++) o.push(`<text x="${px(h * 60) + CW / 48}" y="16" text-anchor="middle" font-size="11" fill="${h % 6 ? C.t2 : C.text}">${String(mod(h * 60) / 60 | 0).padStart(2, '0')}</text>`);
  o.push(`<text x="${LW - 10}" y="16" text-anchor="end" font-size="10" fill="${C.t3}">${esc(ST.tzLabel)}</text>`);
  // concurrency strip (display-shifted)
  o.push(`<text x="${LW - 10}" y="${AX + 15}" text-anchor="end" font-size="10" fill="${C.t2}">CONCURRENCY</text>`);
  const n = conc.length, sh = ST.tz / SLOT, modN = x => ((x % n) + n) % n;
  for (let i = 0; i < n; i++) {
    const v = conc[modN(i - sh)]; if (!v) continue;
    const col = v >= 3 ? C.red : v === 2 ? C.yel : C.t2;
    o.push(`<rect x="${px(i * SLOT)}" y="${AX + 2}" width="${CW / n + .4}" height="${CONC - 4}" fill="${col}" opacity="${.25 + .75 * v / peak}"><title>${dhm(modN(i - sh) * SLOT)} — ${v} active</title></rect>`);
  }
  // grid
  for (let h = 0; h <= 24; h++) o.push(`<line x1="${px(h * 60)}" x2="${px(h * 60)}" y1="${AX}" y2="${H - 6}" stroke="${h % 6 ? C.grid : C.major}" stroke-width="1"/>`);
  let y = TOP;
  for (const g of groups) {
    const c = g.c;
    o.push(`<rect x="0" y="${y}" width="${W}" height="${GH}" fill="${C.s2}"/>
      <rect x="0" y="${y}" width="4" height="${GH}" fill="${c.colour}"/>
      <text x="14" y="${y + 17}" font-size="12.5" fill="${C.text}" letter-spacing="1">${esc(c.name.toUpperCase())}</text>
      <text x="${LW - 10}" y="${y + 17}" text-anchor="end" font-size="10.5" fill="${c.ok ? C.t2 : C.red}">${g.ext ? `${g.rows.length} manual job${g.rows.length > 1 ? 's' : ''}` : c.ok ? `${c.preset_count} presets · ${c.policy_count} policies` : 'UNREACHABLE'}</text>`);
    if (!c.ok) o.push(`<text x="${px(0) + 10}" y="${y + 17}" font-size="11" fill="${C.red}">${esc((c.error || '').slice(0, 140))}</text>`);
    y += GH;
    if (!g.rows.length && c.ok) { o.push(`<text x="${LW + 10}" y="${y + 20}" font-size="11" fill="${C.t3}">no scheduled presets or policies</text>`); y += RH; }
    g.rows.forEach((r, i) => {
      if (i % 2) o.push(`<rect x="0" y="${y}" width="${W}" height="${RH}" fill="${C.alt}"/>`);
      const editable = ST.edit && r.source !== 'policy' && r.kind === 'window';
      const marks = (r.master ? ' ★' : '') + (r.staggering ? ' ⇶' : '') + (['warn', 'over'].includes(r.fit.status) ? ' ⚠' : '') + (r.pendingChange ? ' ✎' : '');
      const when = r.window ? `${dhm(r.window.start)}–${dhm(r.window.end)}` : r.kind === 'observed' ? (r.segments.length ? 'observed' : 'no recent runs') : r.frequency === '@hourly' ? 'hourly' : (r.points || []).slice(0, 3).map(dhm).join(',');
      o.push(`<g class="g-row-label" data-key="${esc(r.key)}">
        <rect x="0" y="${y}" width="${LW - 4}" height="${RH}" fill="transparent"/>
        ${r.source === 'manual' ? `<rect x="10" y="${y + RH / 2 - 4}" width="8" height="8" transform="rotate(45 14 ${y + RH / 2})" fill="${r.colour}"/>` :
          `<circle cx="14" cy="${y + RH / 2}" r="4" fill="${r.source === 'preset' ? r.colour : 'none'}" stroke="${r.colour}" stroke-width="1.5"/>`}
        <text class="nm" x="26" y="${y + 13}" font-size="12" fill="${C.text}">${esc(r.name)}<tspan fill="${r.fit.status === 'over' ? C.red : C.acc}">${marks}</tspan></text>
        <text x="26" y="${y + 26}" font-size="10" fill="${C.t2}">${r.source === 'manual' ? `${esc(r.category_label)} · ${esc(r.days)}`.slice(0, 34)
          : `${esc(r.days)} · ${r.policy_count} pol${r.source === 'policy' ? ' · standalone' : ''}`}</text>
        <text x="${LW - 10}" y="${y + 20}" text-anchor="end" font-size="10.5" fill="${C.t2}">${when}</text></g>`);
      const segs = shift(r.segments);
      for (const [s, e] of segs) {
        const w = Math.max(2, px(e) - px(s));
        if (r.kind === 'window') {
          o.push(`<rect class="g-bar ${editable ? 'editable' : ''}" data-key="${esc(r.key)}" x="${px(s)}" y="${y + 6}" width="${w}" height="${RH - 14}" rx="3"
            fill="${r.colour}" opacity="${r.pendingChange ? .95 : .78}" stroke="${r.pendingChange ? C.acc : r.colour}" stroke-width="${r.pendingChange ? 2 : 1}" ${r.pendingChange ? 'stroke-dasharray="4 2"' : ''}/>`);
          if (r.staggering) o.push(`<rect x="${px(s)}" y="${y + 6}" width="${w}" height="${RH - 14}" rx="3" fill="url(#stag)" pointer-events="none"/>`);
        } else if (r.kind === 'observed') {
          o.push(`<rect class="g-bar" data-key="${esc(r.key)}" x="${px(s)}" y="${y + 8}" width="${w}" height="${RH - 18}" rx="2"
            fill="url(#obs)" stroke="${r.colour}" stroke-width="1" stroke-dasharray="1 2" style="color:${r.colour}"/>`);
        } else {
          o.push(`<rect class="g-bar" data-key="${esc(r.key)}" x="${px(s)}" y="${y + 8}" width="${w}" height="${RH - 18}" rx="2"
            fill="${r.colour}" fill-opacity=".22" stroke="${r.colour}" stroke-dasharray="3 2"/>`);
        }
      }
      if (r.kind === 'window' && r.window_len >= 60) {
        const s0 = segs.reduce((a, b) => (b[1] - b[0] > a[1] - a[0] ? b : a));
        const bw = px(s0[1]) - px(s0[0]), full = `${dur(r.window_len)}${r.fit.util_pct != null ? ' · ' + r.fit.util_pct + '%' : ''}`;
        const lbl = full.length * 6.3 + 12 < bw ? full : dur(r.window_len).length * 6.3 + 12 < bw ? dur(r.window_len) : '';
        if (lbl) o.push(`<text x="${px(s0[0]) + 6}" y="${y + RH / 2 + 3.5}" font-size="10" fill="#000" opacity=".75" pointer-events="none">${lbl}</text>`);
      }
      for (const [s, e] of shift(ospans[r.key] || [])) o.push(`<rect x="${px(s)}" y="${y + 6}" width="${Math.max(2, px(e) - px(s))}" height="${RH - 14}" fill="url(#hatch)" pointer-events="none"/>`);
      if (editable) {
        const ex = px(mod(r.window.end + ST.tz) || DAY);
        o.push(`<rect class="g-handle" data-key="${esc(r.key)}" x="${ex - 6}" y="${y + 6}" width="8" height="${RH - 14}" fill="${C.acc}" opacity=".9" rx="2"/>`);
      }
      if (ST.showActual) for (const a of r.actual || []) for (const [s, e] of wrapSeg(a.start + ST.tz, a.end + ST.tz))
        o.push(`<rect x="${px(s)}" y="${y + RH - 6}" width="${Math.max(1.5, px(e) - px(s))}" height="3.5" fill="${a.state === 'Complete' ? C.text : C.red}" opacity=".85"><title>${esc(a.policy)} — ${a.state} — ${ts(a.at)}</title></rect>`);
      y += RH;
    });
  }
  const nx = px(mod(ST.view.now_minute + ST.tz));
  o.push(`<line x1="${nx}" x2="${nx}" y1="${AX - 2}" y2="${H - 6}" stroke="${C.acc}" stroke-width="2"/>
    <rect x="${nx - 20}" y="${AX - 2}" width="40" height="14" rx="2" fill="${C.acc}"/>
    <text x="${nx}" y="${AX + 8}" text-anchor="middle" font-size="10" fill="#000">NOW</text>`);
  svg.setAttribute('width', W); svg.setAttribute('height', H); svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.innerHTML = o.join('');
  $('#gantt-wrap').classList.toggle('edit-mode', ST.edit);
  ST.geom = {px, CW, LW};
}

/* gantt interactions (delegated; svg element itself persists between renders) */
(function ganttEvents() {
  const svg = document.getElementById('gantt'), tip = document.getElementById('tip');
  const rowByKey = k => effectiveRows().find(r => r.key === k);
  svg.addEventListener('mousemove', e => {
    if (ST.drag) return;
    const el = e.target.closest('[data-key]');
    if (!el) { tip.classList.add('hidden'); return; }
    const r = rowByKey(el.dataset.key); if (!r) return;
    tip.innerHTML = `<h4>${esc(r.cluster)} / ${esc(r.name)}</h4>
      <div class="r"><span>Type</span><span>${r.source === 'preset' ? 'Policy preset' : r.source === 'manual' ? 'External · ' + esc(r.category_label) : 'Standalone policy'}</span></div>
      ${r.source_system ? `<div class="r"><span>Source</span><span>${esc(r.source_system)}</span></div>` : ''}
      <div class="r"><span>Frequency</span><span>${esc(r.days)}</span></div>
      <div class="r"><span>${r.window ? 'Window' : r.kind === 'observed' ? 'Ran during (7d)' : 'Runs at'}</span><span>${r.window ? `${dhm(r.window.start)} – ${dhm(r.window.end)} (${dur(r.window_len)})` : r.kind === 'observed' ? (r.segments.slice(0, 5).map(([s, e]) => dhm(s) + '–' + dhm(e)).join(', ') || 'no runs recorded') : (r.points || []).slice(0, 6).map(dhm).join(', ') + ((r.points || []).length > 6 ? '…' : '')}</span></div>
      ${r.kind === 'observed' ? '<div class="r"><span>Schedule</span><span>@onDemand — triggered externally (CI/CD, RunAction)</span></div>' : ''}
      ${r.staggering ? '<div class="r"><span>Staggering</span><span>enabled</span></div>' : ''}
      ${r.source !== 'manual' ? `<div class="r"><span>Policies</span><span>${r.policy_count}</span></div>
      <div class="r"><span>Longest recent run</span><span>${dur(r.fit.longest)}</span></div>` : ''}
      ${r.comment && r.source === 'manual' ? `<div class="r"><span>Notes</span><span>${esc(r.comment)}</span></div>` : ''}
      ${r.fit.util_pct != null ? `<div class="r"><span>Window used</span><span>${r.fit.util_pct}%</span></div>` : ''}
      ${r.targets.length ? `<div class="r"><span>Targets</span><span>${r.targets.map(esc).join('<br>')}</span></div>` : ''}
      ${r.pendingChange ? '<div class="r"><span style="color:var(--accent2)">Pending change</span><span>not applied</span></div>' : ''}
      <div class="dim" style="margin-top:4px;font-size:11px">${ST.edit && r.kind === 'window' && r.source !== 'policy' ? 'Drag to move · drag orange edge to resize' : r.source === 'manual' ? 'Click to edit' : 'Click for details'}</div>`;
    tip.classList.remove('hidden');
    const x = Math.min(e.clientX + 16, innerWidth - 360), y = Math.min(e.clientY + 14, innerHeight - tip.offsetHeight - 10);
    tip.style.left = x + 'px'; tip.style.top = y + 'px';
  });
  svg.addEventListener('mouseleave', () => tip.classList.add('hidden'));
  svg.addEventListener('pointerdown', e => {
    const el = e.target.closest('.editable, .g-handle');
    if (!ST.edit || !el) return;
    const r = rowByKey(el.dataset.key); if (!r || !r.window) return;
    ST.drag = {key: r.key, mode: el.classList.contains('g-handle') ? 'resize' : 'move', x0: e.clientX,
      s: r.window.start, e: r.window.end, moved: false, row: r};
    svg.setPointerCapture(e.pointerId); tip.classList.add('hidden'); e.preventDefault();
  });
  let raf = 0;
  svg.addEventListener('pointermove', e => {
    const d = ST.drag; if (!d) return;
    const dm = Math.round((e.clientX - d.x0) / ST.geom.CW * DAY / SLOT) * SLOT;
    if (Math.abs(e.clientX - d.x0) > 3) d.moved = true;
    let s = d.s, en = d.e;
    if (d.mode === 'move') { s = mod(d.s + dm); en = mod(d.e + dm); }
    else { const len = Math.min(DAY - SLOT, Math.max(SLOT, winLen(d.s, d.e) + dm)); en = mod(d.s + len); }
    const orig = ST.view.rows.find(r => r.key === d.key).window;
    if (orig && orig.start === s && orig.end === en) ST.pending.delete(d.key);
    else ST.pending.set(d.key, {start: s, end: en, cluster_id: d.row.cluster_id, name: d.row.name, orig,
      ...(d.row.source === 'manual' ? {manual_id: d.row.item_id} : {})});
    if (!raf) raf = requestAnimationFrame(() => { raf = 0; renderGantt(); renderPending(); });
  });
  svg.addEventListener('pointerup', () => {
    const d = ST.drag; ST.drag = null; if (!d) return;
    if (!d.moved) openDetail(d.key);
    renderSchedule();
  });
  svg.addEventListener('click', e => {
    if (ST.edit && e.target.closest('.editable, .g-handle')) return;
    const el = e.target.closest('[data-key]'); if (el) openDetail(el.dataset.key);
  });
})();

function renderPending() {
  const n = ST.pending.size, onSched = $('#view-schedule').classList.contains('active');
  $('#pending').classList.toggle('hidden', !n || !onSched);
  $('#pending-cnt').textContent = `${n} pending change${n === 1 ? '' : 's'}`;
  $('#pending-list').textContent = [...ST.pending.values()].map(p => `${p.name}: ${dhm(p.start)}–${dhm(p.end)}`).join(' · ');
}

async function applyPending() {
  const ch = [...ST.pending.entries()].map(([k, p]) => ({key: k, ...p}));
  const names = Object.fromEntries(ST.view.clusters.map(c => [c.id, c.name])); names[null] = 'External (app only)';
  const ok = await confirmBox('Apply schedule changes',
    `<p class="muted" style="margin-bottom:10px">Presets are patched on their clusters (times in ${esc(ST.tzLabel)}); every policy using a preset picks up the new window. External jobs are only updated in this app — change the real job in VBR / the agent console to match.</p>
     <table class="tbl"><tr><th>Cluster</th><th>Preset</th><th>Current</th><th>New</th></tr>
     ${ch.map(c => `<tr><td>${esc(names[c.cluster_id])}</td><td>${esc(c.name)}</td><td class="mono">${c.orig ? dhm(c.orig.start) + '–' + dhm(c.orig.end) : '–'}</td><td class="mono" style="color:var(--accent2)">${dhm(c.start)}–${dhm(c.end)}</td></tr>`).join('')}</table>`,
    `Apply ${ch.length} change${ch.length === 1 ? '' : 's'}`);
  if (!ok) return;
  try {
    const res = await api('POST', '/api/schedule/apply', {changes: ch.map(({orig, ...c}) => c)});
    const bad = res.results.filter(r => !r.ok);
    res.results.filter(r => r.ok).forEach(r => ST.pending.delete(r.key));
    bad.forEach(b => toast(`<b>${esc(b.name)}</b>: ${esc(b.error)}`, 'err', 9000));
    if (res.results.length - bad.length) toast(`${res.results.length - bad.length} preset(s) updated`);
    await loadView(); renderSchedule();
  } catch (e) { toast(esc(e.message), 'err'); }
}

function renderOverlapTable() {
  const ovs = overlaps(effectiveRows()).filter(inScope);
  $('#ov-count').textContent = ovs.length ? `${ovs.length}` : '';
  $('#tbl-overlaps').innerHTML = ovs.length ? `<tr><th>Schedule A</th><th>Schedule B</th><th class="num">Min</th><th>When (${esc(ST.tzLabel)})</th><th>Scope</th></tr>` +
    ovs.map(o => `<tr class="click" data-key="${esc(o.a.key)}">
      <td><span class="sw-dot" style="background:${o.a.colour}"></span>${esc(o.a.cluster)}/${esc(o.a.name)}</td>
      <td><span class="sw-dot" style="background:${o.b.colour}"></span>${esc(o.b.cluster)}/${esc(o.b.name)}</td>
      <td class="num">${o.minutes}</td>
      <td class="mono">${o.spans.slice(0, 3).map(([s, e]) => dhm(s) + '–' + dhm(e)).join(', ')}${o.spans.length > 3 ? '…' : ''}</td>
      <td>${o.same ? '<span class="badge b-bad">same cluster</span>' : o.shared.length ? `<span class="badge b-warn" title="${esc(o.shared.join(', '))}">shared target</span>` : '<span class="badge b-mute">cross-cluster</span>'}
          ${o.conditional ? '<span class="badge b-info" title="weekly/monthly/on-demand: only collides on matching days or when it is actually triggered">days</span>' : ''}</td></tr>`).join('')
    : '<tr><td class="empty">No overlaps in the selected scope ✓</td></tr>';
  $$('#tbl-overlaps tr.click').forEach(tr => tr.onclick = () => openDetail(tr.dataset.key));
}

function renderFitTable() {
  const rows = effectiveRows().filter(r => r.window && r.source !== 'manual').sort((a, b) => (b.fit.util_pct ?? -1) - (a.fit.util_pct ?? -1));
  $('#tbl-fit').innerHTML = rows.length ? `<tr><th>Schedule</th><th class="num">Window</th><th class="num">Longest</th><th style="width:28%">Use</th><th></th></tr>` +
    rows.map(r => `<tr class="click" data-key="${esc(r.key)}"><td><span class="sw-dot" style="background:${r.colour}"></span>${esc(r.cluster)}/${esc(r.name)}</td>
      <td class="num">${dur(r.window_len)}</td><td class="num">${dur(r.fit.longest)}</td><td>${meter(r.fit)}</td><td>${fitBadge(r.fit)}</td></tr>`).join('')
    : '<tr><td class="empty">No windowed presets</td></tr>';
  $$('#tbl-fit tr.click').forEach(tr => tr.onclick = () => openDetail(tr.dataset.key));
}

function exportPdf() {
  const ids = ST.view.clusters.filter(c => !ST.hidden.has(c.id)).map(c => c.id).join(',');
  const q = new URLSearchParams({tz_offset: ST.tz, tz_label: ST.tzLabel, clusters: ids, scope: ST.scope, policies: ST.showPolicies ? 1 : 0});
  if (ST.pending.size) toast('PDF shows live schedules — pending changes are not included', 'warn');
  window.open('/api/report.pdf?' + q, '_blank');
}

/* ─── endpoint load ────────────────────────────────────────── */
function renderEndpoints() {
  const rows = effectiveRows(), groups = new Map();
  const add = (k, label, r, kind) => {
    if (!groups.has(k)) groups.set(k, {key: k, labels: new Set(), rows: [], kind});
    const g = groups.get(k); if (label) g.labels.add(label); if (!g.rows.includes(r)) g.rows.push(r);
  };
  for (const r of rows) for (const t of r.targets || []) {
    const k = targetKey(t); add(k, t, r, k.includes('/') ? 'repo' : 'host');
    if (k.includes('/')) add(k.split('/')[0], null, r, 'server');
  }
  for (const [k, g] of groups) if (!k.includes('/')) for (const [k2, g2] of groups) if (k2.startsWith(k + '/')) g2.rows.forEach(r => { if (!g.rows.includes(r)) g.rows.push(r); });
  for (const [k, g] of [...groups]) if (g.kind === 'server' && !g.labels.size) {
    const repos = [...groups.entries()].filter(([k2]) => k2.startsWith(k + '/'));
    if (repos.length === 1 && repos[0][1].rows.length === g.rows.length) groups.delete(k);
  }
  const eps = [...groups.values()].map(g => { const conc = concurrency(g.rows), peak = Math.max(0, ...conc);
    return {...g, conc, peak, peakAt: conc.indexOf(peak) * SLOT, contended: conc.filter(c => c > 1).length * SLOT}; })
    .sort((a, b) => b.peak - a.peak || b.contended - a.contended || a.key.localeCompare(b.key));
  $('#ep-count').textContent = eps.length ? `${eps.length} endpoint${eps.length > 1 ? 's' : ''}` : '';
  $('#ep-wrap').querySelector('.empty')?.remove();
  const svg = $('#ep-svg');
  if (!eps.length) { svg.setAttribute('height', 0); svg.innerHTML = ''; $('#ep-wrap').insertAdjacentHTML('afterbegin', '<div class="empty">No targets known yet. Presets with export profiles, and external jobs with a target, show up here.</div>'); return; }
  const W = Math.max(1000, $('#ep-wrap').clientWidth), LW = 300, CW = W - LW - 18, px = m => LW + CW * m / DAY, RH = 40, n = DAY / SLOT, sh = ST.tz / SLOT;
  const modN = x => ((x % n) + n) % n, H = eps.length * RH + 10;
  const C = {t2: cssVar('--text2'), text: cssVar('--text'), acc: cssVar('--yellow'), red: cssVar('--red'), grid: cssVar('--grid'), major: cssVar('--grid-major'), alt: cssVar('--row-alt'), green: cssVar('--green')};
  const o = [];
  for (let h = 0; h <= 24; h++) o.push(`<line x1="${px(h * 60)}" x2="${px(h * 60)}" y1="0" y2="${H}" stroke="${h % 6 ? C.grid : C.major}"/>`);
  eps.forEach((e, i) => {
    const y = i * RH + 4, maxH = RH - 14;
    if (i % 2) o.push(`<rect x="0" y="${y - 2}" width="${W}" height="${RH}" fill="${C.alt}"/>`);
    const ext = e.rows.filter(r => r.source === 'manual').length;
    o.push(`<text x="12" y="${y + 14}" font-size="12" fill="${C.text}">${e.kind === 'server' ? '⊞ ' : e.kind === 'repo' ? '  ' : ''}${esc(epLabel(e.key, e.labels, e.kind))}</text>
      <text x="12" y="${y + 29}" font-size="10" fill="${C.t2}">${e.rows.length - ext} kasten · ${ext} external · peak <tspan fill="${e.peak >= 3 ? C.red : e.peak === 2 ? C.acc : C.green}">${e.peak}</tspan>${e.peak > 1 ? ' @ ' + dhm(e.peakAt) : ''}</text>`);
    for (let k = 0; k < n; k++) {
      const v = e.conc[modN(k - sh)]; if (!v) continue;
      const bh = Math.max(3, maxH * Math.min(v, 4) / 4);
      o.push(`<rect x="${px(k * SLOT)}" y="${y + maxH - bh + 4}" width="${CW / n + .4}" height="${bh}" fill="${v === 1 ? C.green : v === 2 ? C.acc : C.red}" opacity="${v === 1 ? .55 : .9}"><title>${dhm(modN(k - sh) * SLOT)} — ${v} writing: ${esc(e.rows.filter(r => r.segments.some(([s, en]) => modN(k - sh) * SLOT >= s && modN(k - sh) * SLOT < en)).map(r => (r.source === 'manual' ? '◆ ' : r.cluster + '/') + r.name).join(', '))}</title></rect>`);
    }
  });
  svg.setAttribute('width', W); svg.setAttribute('height', H); svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.innerHTML = o.join('');
}

/* ─── external (manual) schedule items ─────────────────────── */
const CATS = [['vmware', 'VMware (VBR)', '#00b336'], ['ove', 'OpenShift Virt / OVE', '#f06292'], ['hyperv', 'Hyper-V', '#4dd0e1'],
  ['ahv', 'Nutanix AHV', '#26a69a'], ['agent', 'Physical / Agent', '#ffc040'], ['desktop', 'Desktop / Endpoint', '#ffb74d'],
  ['database', 'Database', '#9575cd'], ['nas', 'NAS / File share', '#a1887f'], ['saas', 'M365 / SaaS', '#64b5f6'], ['other', 'Other', '#90a4ae']];

function openExternalForm(it) {
  const isNew = !it;
  it = it || {name: '', category: 'vmware', colour: '#00b336', frequency: '@daily', start: 22 * 60, end: 2 * 60, weekdays: [0], days: [1], targets: [], source_system: '', notes: '', enabled: true};
  const known = [...new Set(ST.view.rows.flatMap(r => r.targets || []))].sort();
  const m = modal({title: isNew ? 'Add external schedule' : `Edit external schedule — ${esc(it.name)}`, size: 'md', body: `
    <div class="info-box">For backups that Kasten doesn't run, such as VBR VMware/OVE jobs, agents, desktops and NAS. They are stored only in this app and are used for overlaps, endpoint load and slot suggestions. Nothing is pushed anywhere.</div>
    <div class="grid2"><div class="field"><label class="lbl">Name</label><input type="text" id="x-name" value="${esc(it.name)}" placeholder="VBR — VMware production"></div>
      <div class="field"><label class="lbl">Category</label><select id="x-cat">${CATS.map(([v, l]) => `<option value="${v}" ${v === it.category ? 'selected' : ''}>${l}</option>`).join('')}</select></div></div>
    <div class="grid3"><div class="field"><label class="lbl">Frequency</label><select id="x-freq">${['@daily', '@weekly', '@monthly'].map(f => `<option ${f === it.frequency ? 'selected' : ''}>${f}</option>`).join('')}</select></div>
      <div class="field"><label class="lbl">Start (${esc(ST.tzLabel)})</label><input type="time" id="x-s" value="${dhm(it.start)}"></div>
      <div class="field"><label class="lbl">End (${esc(ST.tzLabel)})</label><input type="time" id="x-e" value="${dhm(it.end)}"></div></div>
    <div class="field" id="x-wd-wrap"><label class="lbl">Weekdays</label><div class="hourgrid" style="grid-template-columns:repeat(7,1fr)">${['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].map((d, i) =>
      `<label><input type="checkbox" class="x-wd" value="${i}" ${(it.weekdays || []).includes(i) ? 'checked' : ''}>${d}</label>`).join('')}</div></div>
    <div class="field" id="x-days-wrap"><label class="lbl">Days of month (comma separated)</label><input type="text" id="x-days" value="${esc((it.days || [1]).join(','))}"></div>
    <div class="field"><label class="lbl">Writes to (comma separated — host, URL or a known Kasten target)</label>
      <input type="text" id="x-tg" list="x-known" value="${esc((it.targets || []).join(', '))}" placeholder="vbr01.lab.home, s3.kodu.uk">
      <datalist id="x-known">${known.map(k => `<option value="${esc(k)}">`).join('')}</datalist>
      <div class="dim" style="font-size:11.5px;margin-top:5px">S3 targets match by host, so <span class="mono">s3.kodu.uk</span> matches Kasten's <span class="mono">S3:https://s3.kodu.uk</span>. For a VBR repository use <span class="mono">VBR:host/Repo name</span>; a bare VBR host counts against all its repos. Include copy-job targets too.</div>
      <div id="x-match" style="font-size:12px;margin-top:6px"></div></div>
    <div class="grid2"><div class="field"><label class="lbl">Source system / job</label><input type="text" id="x-src" value="${esc(it.source_system)}" placeholder="vbr01 / job VMware-Prod"></div>
      <div class="field"><label class="lbl">Colour</label><input type="color" id="x-col" value="${it.colour}" style="width:100%;height:34px;background:none;border:1px solid var(--border2);border-radius:4px"></div></div>
    <div class="field"><label class="lbl">Notes</label><input type="text" id="x-notes" value="${esc(it.notes)}"></div>
    <label class="chk"><input type="checkbox" id="x-en" ${it.enabled ? 'checked' : ''}> Include in the timeline</label>
    <div class="err-box hidden" id="x-err" style="margin-top:12px"></div>`,
    footer: `${isNew ? '' : '<button class="btn btn-danger" id="x-del">✕ Delete</button>'}<span class="spacer"></span><button class="btn" data-a="cancel">Cancel</button><button class="btn btn-primary" id="x-save">Save</button>`});
  const q = m.q;
  const sync = () => {
    const f = q('#x-freq').value;
    q('#x-wd-wrap').classList.toggle('hidden', f !== '@weekly'); q('#x-days-wrap').classList.toggle('hidden', f !== '@monthly');
    const keys = q('#x-tg').value.split(',').map(s => s.trim()).filter(Boolean).map(targetKey);
    q('#x-match').innerHTML = keys.map(k => { const n = ST.view.rows.filter(r => r.key !== `ext/manual/${it.id}` && (r.targets || []).some(t => keysMatch(targetKey(t), k))).length;
      return `<span class="badge ${n ? 'b-warn' : 'b-mute'}" style="margin-right:6px">${esc(k)} · ${n ? n + ' other schedule' + (n > 1 ? 's' : '') : 'no other schedules'}</span>`; }).join('');
  };
  q('#x-cat').onchange = () => { const c = CATS.find(c => c[0] === q('#x-cat').value); if (c) q('#x-col').value = c[2]; };
  m.el.addEventListener('input', sync); m.el.addEventListener('change', sync); sync();
  q('[data-a=cancel]').onclick = m.close;
  q('#x-save').onclick = async () => {
    const body = {name: q('#x-name').value.trim(), category: q('#x-cat').value, colour: q('#x-col').value, frequency: q('#x-freq').value,
      start: fromDisp(q('#x-s').value), end: fromDisp(q('#x-e').value),
      weekdays: m.qa('.x-wd:checked').map(x => +x.value), days: q('#x-days').value.split(',').map(s => parseInt(s)).filter(n => n >= 1 && n <= 31),
      targets: q('#x-tg').value.split(',').map(s => s.trim()).filter(Boolean), source_system: q('#x-src').value.trim(),
      notes: q('#x-notes').value.trim(), enabled: q('#x-en').checked};
    try {
      await api(isNew ? 'POST' : 'PUT', isNew ? '/api/external' : `/api/external/${it.id}`, body);
      if (!isNew) ST.pending.delete(`ext/manual/${it.id}`);
      toast(`External schedule ${isNew ? 'added' : 'saved'}`); m.close(); await loadView(); renderSchedule();
    } catch (e) { q('#x-err').textContent = e.message; q('#x-err').classList.remove('hidden'); }
  };
  const del = q('#x-del');
  if (del) del.onclick = async () => {
    m.el.remove();
    if (!await confirmBox('Delete external schedule', `<p>Remove <b>${esc(it.name)}</b> from the timeline? This only affects this app.</p>`, 'Delete', true)) return;
    try { await api('DELETE', `/api/external/${it.id}`); ST.pending.delete(`ext/manual/${it.id}`); toast('External schedule removed'); await loadView(); renderSchedule(); }
    catch (e) { toast(esc(e.message), 'err'); }
  };
}

/* ─── modal helpers ────────────────────────────────────────── */
function modal({title, body, footer = '', size = '', onClose}) {
  const bg = document.createElement('div');
  bg.className = 'modal-bg';
  bg.innerHTML = `<div class="modal ${size}"><div class="modal-hdr"><h2>${title}</h2><button class="x">×</button></div>
    <div class="modal-body">${body}</div>${footer ? `<div class="modal-ftr">${footer}</div>` : ''}</div>`;
  const close = () => { bg.remove(); onClose && onClose(); };
  bg.querySelector('.x').onclick = close;
  bg.addEventListener('mousedown', e => { if (e.target === bg) close(); });
  $('#modal-root').appendChild(bg);
  return {el: bg, close, q: s => bg.querySelector(s), qa: s => [...bg.querySelectorAll(s)]};
}
function confirmBox(title, html, okLabel = 'Confirm', danger = false) {
  return new Promise(res => {
    const m = modal({title, size: 'md', body: html, onClose: () => res(false),
      footer: `<button class="btn" data-a="no">Cancel</button><button class="btn ${danger ? 'btn-danger' : 'btn-primary'}" data-a="yes">${okLabel}</button>`});
    m.q('[data-a=no]').onclick = () => { m.close(); };
    m.q('[data-a=yes]').onclick = () => { m.el.remove(); res(true); };
  });
}

function sparkline(hist, windowLen) {
  const h = hist.filter(x => x.duration != null).slice(0, 20).reverse();
  if (!h.length) return '<span class="dim">no history</span>';
  const W = 170, H = 34, max = Math.max(windowLen || 0, ...h.map(x => x.duration)) * 1.05, bw = W / h.length;
  let s = `<svg class="spark" width="${W}" height="${H}">`;
  h.forEach((x, i) => {
    const bh = Math.max(1.5, H * x.duration / max);
    s += `<rect x="${i * bw + 1}" y="${H - bh}" width="${bw - 2}" height="${bh}" fill="${x.state === 'Complete' ? 'var(--green)' : 'var(--red)'}" opacity=".8"><title>${ts(x.start)} · ${dur(x.duration)} · ${x.state}</title></rect>`;
  });
  if (windowLen) { const y = H - H * windowLen / max; s += `<line x1="0" x2="${W}" y1="${y}" y2="${y}" stroke="var(--accent)" stroke-dasharray="3 2"><title>window ${dur(windowLen)}</title></line>`; }
  return s + '</svg>';
}

/* ─── preset detail ────────────────────────────────────────── */
async function openDetail(key) {
  document.getElementById('tip').classList.add('hidden');
  if (key.startsWith('ext/')) { const r = ST.view.rows.find(x => x.key === key); return openExternalForm(r && r.manual); }
  const [cid, source, ...rest] = key.split('/'); const name = rest.join('/');
  let d;
  try { d = await api('GET', `/api/clusters/${cid}/${source}/${encodeURIComponent(name)}`); }
  catch (e) { toast(esc(e.message), 'err'); return; }
  const r = d.row, isPreset = source === 'preset';
  const pend = ST.pending.get(key);
  const win = pend ? {start: pend.start, end: pend.end} : r.window;
  const ret = Object.entries(r.retention || {}).map(([k, v]) => `${v} ${k}`).join(' · ') || '–';
  const exps = (r.exports || []).map(e => `${esc((e.profile || {}).name)}${e.exportData && e.exportData.enabled ? ' (data)' : ''}`).join(', ') || 'none';
  const pols = d.policies.map((p, i) => `
    <tr class="click" data-i="${i}">
      <td><b>${esc(p.name)}</b>${p.paused ? ' <span class="badge b-warn">paused</span>' : ''}<div class="dim" style="font-size:11px">${esc((p.targets || []).join(', ') || '—')}</div></td>
      <td>${esc((p.actions || []).join(' + '))}</td>
      <td class="mono">${ts(p.last_start)}</td><td class="mono">${ts(p.last_end)}</td>
      <td class="num">${dur(p.last_duration)}</td><td class="num">${dur(p.median_duration)}</td>
      <td>${stateBadge(p.last_state)}</td>
      <td style="min-width:180px">${sparkline(p.history, r.window_len)}</td></tr>
    <tr class="hidden" data-x="${i}"><td colspan="8" style="background:var(--bg)">
      ${p.last_phases.length ? `<div class="section-t">Last run phases</div><table class="tbl"><tr><th>Action</th><th>Name</th><th>Start</th><th>End</th><th class="num">Duration</th><th>State</th></tr>
        ${p.last_phases.map(a => `<tr><td>${esc(a.kind)}</td><td class="mono">${esc(a.name)}</td><td class="mono">${ts(a.start)}</td><td class="mono">${ts(a.end)}</td><td class="num">${dur(a.duration)}</td><td>${stateBadge(a.state)}</td></tr>`).join('')}</table>` : ''}
      <div class="section-t">Run history (${p.history.length})</div>
      <div style="max-height:260px;overflow:auto"><table class="tbl"><tr><th>Run</th><th>Start</th><th>End</th><th class="num">Duration</th><th>State</th></tr>
      ${p.history.map(h => `<tr><td class="mono">${esc(h.name)}</td><td class="mono">${ts(h.start)}</td><td class="mono">${ts(h.end)}</td><td class="num">${dur(h.duration)}</td><td>${stateBadge(h.state)}</td></tr>`).join('') || '<tr><td class="empty" colspan="5">No runs recorded yet</td></tr>'}</table></div>
    </td></tr>`).join('');
  const body = `
   <div class="detail-grid">
    <div>
      <div class="card">
        <div class="section-t">Schedule</div>
        <div class="kv">
          <div>Type</div><div>${isPreset ? 'Policy preset' : 'Standalone policy (no preset)'} ${r.master ? '<span class="badge b-acc">★ master</span>' : ''}</div>
          <div>Frequency</div><div>${esc(r.days)} <span class="dim mono">${esc(r.frequency)}</span></div>
          <div>${r.window ? 'Window' : r.kind === 'observed' ? 'Observed' : 'Runs at'}</div><div class="mono">${r.window ? `${dhm(r.window.start)} – ${dhm(r.window.end)} (${dur(r.window_len)})` : r.kind === 'observed' ? (r.segments.map(([s, e]) => dhm(s) + '–' + dhm(e)).join(', ') || 'no runs in the last 7 days') : (r.points || []).slice(0, 8).map(dhm).join(', ')} <span class="dim">${esc(ST.tzLabel)}</span>${r.kind === 'observed' ? '<div class="dim" style="font-family:var(--sans);font-size:11.5px;margin-top:3px">@onDemand policy — no Kasten schedule. Times are when it actually ran over the last 7 days (e.g. CI/CD-triggered RunActions).</div>' : ''}</div>
          <div>Staggering</div><div>${r.staggering ? 'enabled' : 'off'}</div>
          <div>Retention</div><div>${esc(ret)}</div>
          <div>Exports</div><div>${exps}</div>
          <div>Targets</div><div>${(r.targets || []).map(esc).join('<br>') || '–'}</div>
          <div>Validation</div><div>${r.validation === 'Success' ? '<span class="badge b-ok">Success</span>' : `<span class="badge b-bad">${esc(r.validation || '?')}</span> ${esc(r.error || '')}`}</div>
        </div>
      </div>
      <div class="card">
        <div class="section-t">Window fit</div>
        <div class="kv"><div>Window</div><div>${dur(r.window_len)}</div><div>Longest run</div><div>${dur(r.fit.longest)}</div>
          <div>Utilisation</div><div>${fitBadge(r.fit)}</div></div>
        <div style="margin-top:10px">${meter(r.fit)}</div>
        ${r.fit.status === 'over' ? '<div class="err-box" style="margin-top:10px">The longest policy run is longer than the window — runs started late in the window will overrun.</div>' :
          r.fit.status === 'warn' ? '<div class="info-box" style="margin-top:10px">Little headroom left. Consider widening the window or splitting the policies across presets.</div>' : ''}
      </div>
      ${isPreset ? `<div class="card">
        <div class="section-t">Change window (${esc(ST.tzLabel)})</div>
        <div class="grid2"><div class="field"><label class="lbl">Start</label><input type="time" step="300" id="d-start" value="${win ? dhm(win.start) : '01:00'}"></div>
          <div class="field"><label class="lbl">End</label><input type="time" step="300" id="d-end" value="${win ? dhm(win.end) : '03:00'}"></div></div>
        <label class="chk"><input type="checkbox" id="d-stag" ${r.staggering ? 'checked' : ''}> Enable staggering</label>
        ${!r.window ? '<div class="info-box" style="margin-top:10px">This preset has no window. Saving adds one and removes the hour/minute sub-frequency.</div>' : ''}
        <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn btn-sm" id="d-suggest">✦ Suggest quiet slot</button>
          <button class="btn btn-sm btn-primary" id="d-save">Apply window</button></div>
        <div class="slots" id="d-slots"></div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        ${!r.master ? '<button class="btn btn-sm" id="d-import">★ Add to library</button>' : ''}
        <button class="btn btn-sm" id="d-clone">⧉ Clone to other clusters</button>
        <button class="btn btn-sm btn-danger" id="d-del">✕ Delete preset</button></div>` : ''}
    </div>
    <div>
      <div class="section-t">Policies using this ${isPreset ? 'preset' : 'schedule'} (${d.policies.length}) <span class="dim" style="text-transform:none;letter-spacing:0">— click a row for run history and phase breakdown</span></div>
      <div style="overflow-x:auto"><table class="tbl" id="d-pols"><tr><th>Policy / targets</th><th>Actions</th><th>Last start</th><th>Last end</th><th class="num">Last</th><th class="num">Median</th><th>State</th><th>Recent durations vs window</th></tr>
        ${pols || '<tr><td class="empty" colspan="8">No policies reference this preset</td></tr>'}</table></div>
      <div class="section-t">Overlaps</div>
      ${d.overlaps.length ? `<table class="tbl"><tr><th>With</th><th class="num">Minutes</th><th>When</th><th>Scope</th></tr>
        ${d.overlaps.map(o => `<tr><td>${esc(o.other)}</td><td class="num">${o.minutes}</td><td class="mono">${o.spans.map(([s, e]) => dhm(s) + '–' + dhm(e)).join(', ')}</td>
        <td>${o.same_cluster ? '<span class="badge b-bad">same cluster</span>' : o.shared_targets.length ? '<span class="badge b-warn">shared target</span>' : '<span class="badge b-mute">cross-cluster</span>'}</td></tr>`).join('')}</table>`
        : '<div class="empty">No overlaps</div>'}
    </div>
   </div>`;
  const m = modal({title: `<span class="sw-dot" style="background:${r.colour}"></span>${esc(r.cluster)} / <span style="color:var(--accent2)">${esc(r.name)}</span>`, body, size: 'xl'});
  m.qa('#d-pols tr.click').forEach(tr => tr.onclick = () => m.q(`[data-x="${tr.dataset.i}"]`).classList.toggle('hidden'));
  if (!isPreset) return;
  m.q('#d-suggest').onclick = async () => {
    const len = winLen(fromDisp(m.q('#d-start').value), fromDisp(m.q('#d-end').value));
    const s = await api('GET', `/api/suggest?duration=${len}&cluster_ids=${cid}&exclude=${encodeURIComponent(key)}`);
    m.q('#d-slots').innerHTML = s.slots.map(x => `<span class="slot" data-s="${x.start}" data-e="${x.end}">${dhm(x.start)}–${dhm(x.end)} · load ${x.load}</span>`).join('');
    m.qa('.slot').forEach(el => el.onclick = () => { m.q('#d-start').value = dhm(+el.dataset.s); m.q('#d-end').value = dhm(+el.dataset.e); });
  };
  m.q('#d-save').onclick = async () => {
    const s = fromDisp(m.q('#d-start').value), e = fromDisp(m.q('#d-end').value), stag = m.q('#d-stag').checked;
    if (s % 5 || e % 5) return toast('Times must be on 5-minute boundaries', 'err');
    const ok = await confirmBox('Change preset window', `<p>Patch <b>${esc(r.cluster)}/${esc(r.name)}</b>:</p>
      <p class="mono" style="margin:10px 0">${r.window ? dhm(r.window.start) + '–' + dhm(r.window.end) : 'no window'} → <span style="color:var(--accent2)">${dhm(s)}–${dhm(e)}</span> ${esc(ST.tzLabel)} · staggering ${stag ? 'on' : 'off'}</p>
      <p class="muted">${d.policies.length} polic${d.policies.length === 1 ? 'y' : 'ies'} will follow the new window from their next run.${r.master ? ' This preset is a library master — it will show as drifted until the master is updated.' : ''}</p>`, 'Apply');
    if (!ok) return;
    try {
      await api('PATCH', `/api/clusters/${cid}/presets/${encodeURIComponent(name)}/schedule`, {window: {start: s, end: e}, enableStaggering: stag});
      ST.pending.delete(key); toast('Window updated'); m.close(); await loadView(); renderSchedule();
    } catch (err) { toast(esc(err.message), 'err', 9000); }
  };
  m.q('#d-del').onclick = async () => {
    if (d.policies.length) return toast(`Can't delete: ${d.policies.length} policies still reference this preset. Reassign them in Kasten first.`, 'err', 8000);
    if (!await confirmBox('Delete preset', `<p>Delete <b>${esc(r.name)}</b> from <b>${esc(r.cluster)}</b>? This removes the PolicyPreset resource from the cluster and can't be undone from here${r.master ? ' (the library master is kept)' : ''}.</p>`, 'Delete', true)) return;
    try { await api('DELETE', `/api/clusters/${cid}/presets/${encodeURIComponent(name)}`); toast('Preset deleted'); m.close(); await loadView(); renderSchedule(); }
    catch (err) { toast(esc(err.message), 'err'); }
  };
  const imp = m.q('#d-import');
  if (imp) imp.onclick = async () => {
    try { await api('POST', '/api/masters/import', {cluster_id: +cid, name}); toast('Added to library'); m.close(); await loadView(); renderSchedule(); }
    catch (err) { toast(esc(err.message), 'err'); }
  };
  m.q('#d-clone').onclick = () => {
    m.close();
    const spec = d.spec || {};
    openPresetForm({mode: 'new', prefill: {name: r.name, comment: spec.comment || '', backup: spec.backup || {}, exports: (spec.exports || (spec.export ? [spec.export] : []))}, exclude: +cid});
  };
}

/* ─── preset create / master edit / deploy form ────────────── */
async function loadProfiles(cid) {
  if (!ST.profiles[cid]) { try { ST.profiles[cid] = await api('GET', `/api/clusters/${cid}/profiles`); } catch { ST.profiles[cid] = []; } }
  return ST.profiles[cid];
}

function toYaml(v, ind = 0) {
  const p = '  '.repeat(ind);
  if (Array.isArray(v)) return v.length ? v.map(x => (typeof x === 'object' && x !== null)
    ? `${p}- ${toYaml(x, ind + 1).trimStart()}` : `${p}- ${JSON.stringify(x)}`).join('\n') : `${p}[]`;
  if (v && typeof v === 'object') return Object.entries(v).map(([k, x]) => (x && typeof x === 'object')
    ? (Array.isArray(x) && !x.length ? `${p}${k}: []` : `${p}${k}:\n${toYaml(x, ind + 1)}`)
    : `${p}${k}: ${typeof x === 'string' ? (/^[\w.\-@/]+$/.test(x) ? x : JSON.stringify(x)) : x}`).join('\n');
  return p + JSON.stringify(v);
}

async function openPresetForm({mode, master, prefill, exclude}) {
  const src = master ? {...master.template, name: master.name} : prefill || {};
  const b = src.backup || {frequency: '@daily', backupWindow: {start: {hour: 1, minute: 0}, end: {hour: 3, minute: 0}}, retention: {daily: 7, weekly: 4, monthly: 12}};
  const ex = (src.exports || [])[0];
  const clusters = ST.view.clusters;
  await Promise.all(clusters.filter(c => c.ok).map(c => loadProfiles(c.id)));
  const deps = Object.fromEntries((master?.deployments || []).map(d => [d.cluster_id, d.overrides]));
  const sub = b.subFrequency || {};
  const hasWin = !!b.backupWindow || (!sub.hours && !sub.minutes && !b.subFrequency);
  const ws = b.backupWindow ? b.backupWindow.start.hour * 60 + b.backupWindow.start.minute : 60;
  const we = b.backupWindow ? b.backupWindow.end.hour * 60 + b.backupWindow.end.minute : 180;
  const title = {new: 'New policy preset', 'master-new': 'New library master', 'master-edit': `Edit master — ${esc(master?.name)}`, 'master-deploy': `Deploy master — ${esc(master?.name)}`}[mode];
  const profOpts = (cid, sel, filt = () => true, vbr = false) => `<option value="">— none —</option>` + (ST.profiles[cid] || []).filter(filt).map(p =>
    `<option value="${esc(p.name)}" ${p.name === sel ? 'selected' : ''}>${esc(p.name)} (${vbr && p.vbr_repo ? esc(p.vbr_repo) : esc(p.type)})</option>`).join('');
  const hours = sub.hours || [0], mins = sub.minutes || [0], wd = sub.weekdays || [0];
  const body = `
  <div class="grid2" style="grid-template-columns:1.1fr 1fr;gap:26px">
   <div>
    <div class="section-t">Identity</div>
    <div class="grid2"><div class="field"><label class="lbl">Name</label><input type="text" id="f-name" value="${esc(src.name || '')}" placeholder="gold-daily"></div>
      <div class="field"><label class="lbl">Frequency</label><select id="f-freq">${['@hourly', '@daily', '@weekly', '@monthly', '@yearly'].map(f => `<option ${f === b.frequency ? 'selected' : ''}>${f}</option>`).join('')}</select></div></div>
    <div class="field"><label class="lbl">Comment</label><input type="text" id="f-comment" value="${esc(src.comment || '')}"></div>
    <div class="section-t">When (${esc(ST.tzLabel)} — stored as UTC)</div>
    <div style="display:flex;gap:18px;margin-bottom:12px">
      <label class="chk"><input type="radio" name="f-mode" value="win" ${hasWin ? 'checked' : ''}> Backup window</label>
      <label class="chk"><input type="radio" name="f-mode" value="times" ${hasWin ? '' : 'checked'}> Specific times</label></div>
    <div id="f-win" class="${hasWin ? '' : 'hidden'}">
      <div class="grid3"><div class="field"><label class="lbl">Window start</label><input type="time" step="300" id="f-ws" value="${dhm(ws)}"></div>
        <div class="field"><label class="lbl">Window end</label><input type="time" step="300" id="f-we" value="${dhm(we)}"></div>
        <div class="field"><label class="lbl">&nbsp;</label><label class="chk" style="padding-top:7px"><input type="checkbox" id="f-stag" ${b.enableStaggering ? 'checked' : ''}> Staggering</label></div></div></div>
    <div id="f-times" class="${hasWin ? 'hidden' : ''}">
      <div class="field" id="f-hours-wrap"><label class="lbl">Hours (${esc(ST.tzLabel)})</label><div class="hourgrid">${Array.from({length: 24}, (_, h) =>
        `<label><input type="checkbox" class="f-h" value="${h}" ${hours.map(x => mod(x * 60 + ST.tz) / 60 | 0).includes(h) ? 'checked' : ''}>${String(h).padStart(2, '0')}</label>`).join('')}</div></div>
      <div class="field"><label class="lbl">Minutes past the hour</label><div class="hourgrid">${Array.from({length: 12}, (_, i) =>
        `<label><input type="checkbox" class="f-m" value="${i * 5}" ${mins.includes(i * 5) ? 'checked' : ''}>:${String(i * 5).padStart(2, '0')}</label>`).join('')}</div></div></div>
    <div class="field" id="f-wd-wrap"><label class="lbl">Weekdays (weekly)</label><div class="hourgrid" style="grid-template-columns:repeat(7,1fr)">${['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].map((d, i) =>
      `<label><input type="checkbox" class="f-wd" value="${i}" ${wd.includes(i) ? 'checked' : ''}>${d}</label>`).join('')}</div></div>
    <div class="field" id="f-days-wrap"><label class="lbl">Days of month (comma separated)</label><input type="text" id="f-days" value="${esc((sub.days || [1]).join(','))}"></div>
    <div class="section-t">Snapshot retention</div>
    <div class="grid5">${['hourly', 'daily', 'weekly', 'monthly', 'yearly'].map(k => `<div><label class="lbl">${k}</label><input type="number" min="0" class="f-ret" data-k="${k}" value="${(b.retention || {})[k] || 0}"></div>`).join('')}</div>
    <div class="section-t">Export</div>
    <label class="chk"><input type="checkbox" id="f-exp" ${ex ? 'checked' : ''}> Export restore points to a location profile</label>
    <div id="f-exp-wrap" class="${ex ? '' : 'hidden'}" style="margin-top:10px">
      <label class="chk"><input type="checkbox" id="f-expdata" ${!ex || (ex.exportData || {}).enabled !== false ? 'checked' : ''}> Export snapshot data (not just metadata)</label>
      <div class="grid5" style="grid-template-columns:repeat(4,1fr);margin-top:10px">${['daily', 'weekly', 'monthly', 'yearly'].map(k => `<div><label class="lbl">export ${k}</label><input type="number" min="0" class="f-eret" data-k="${k}" value="${((ex || {}).retention || {})[k] || 0}"></div>`).join('')}</div>
      <div class="dim" style="font-size:11.5px;margin-top:6px">Leave export retention at 0 to inherit the snapshot retention.</div></div>
   </div>
   <div>
    <div class="section-t">Target clusters</div>
    <div class="target-row" style="padding-top:0"><span class="lbl" style="margin:0">Cluster</span><span class="lbl" style="margin:0">Snapshot profile</span><span class="lbl" style="margin:0" id="f-exphdr">Export profile</span><span class="lbl f-bcol" style="margin:0" title="Kasten exports snapshot data in block mode to a VBR repository; the export profile above keeps the rest of the restore point">VBR repo (block mode)</span></div>
    ${clusters.map(c => { const ov = deps[c.id] || {}; const on = mode === 'master-deploy' ? !!deps[c.id] : mode === 'new' && !!exclude && c.id !== exclude && c.ok;
      return `<div class="target-row"><label class="chk" ${c.ok ? '' : 'title="cluster unreachable"'}><input type="checkbox" class="f-t" value="${c.id}" ${on ? 'checked' : ''} ${c.ok ? '' : 'disabled'}>
        <span class="sw-dot" style="background:${c.colour}"></span>${esc(c.name)}${deps[c.id] ? ' <span class="badge b-acc">deployed</span>' : ''}</label>
        <select class="f-sp" data-c="${c.id}">${profOpts(c.id, ov.profile)}</select>
        <select class="f-ep" data-c="${c.id}">${profOpts(c.id, (ov.export_profiles || [])[0] || ((ex || {}).profile || {}).name, p => p.type !== 'VBR')}</select>
        <select class="f-bp f-bcol" data-c="${c.id}">${profOpts(c.id, (ov.block_profiles || [])[0] || ((ex || {}).blockModeProfile || {}).name, p => p.type === 'VBR', true)}</select></div>`; }).join('')}
    <div style="display:flex;gap:18px;margin:14px 0 4px;flex-wrap:wrap">
      <label class="chk"><input type="checkbox" id="f-master" ${mode !== 'new' ? 'checked disabled' : 'checked'}> Save to preset library</label>
      <label class="chk"><input type="checkbox" id="f-over" ${mode.startsWith('master') ? 'checked' : ''}> Overwrite if it already exists</label></div>
    <div class="section-t">Impact preview — selected clusters</div>
    <svg id="f-prev" width="100%" height="70"></svg>
    <div style="display:flex;gap:8px;align-items:center;margin-top:8px">
      <label class="lbl" style="margin:0;white-space:nowrap">Expected run (min)</label><input type="number" id="f-est" value="${hasWin ? winLen(ws, we) : 30}" style="width:90px">
      <button class="btn btn-sm" id="f-suggest">✦ Suggest quiet slot</button></div>
    <div class="slots" id="f-slots"></div>
    <div class="section-t">YAML preview <select id="f-ycl" style="width:auto;margin-left:8px;font-size:11px;padding:2px 6px">${clusters.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join('')}</select></div>
    <pre class="yaml" id="f-yaml"></pre>
    <div class="err-box hidden" id="f-err"></div>
   </div>
  </div>`;
  const m = modal({title, body, footer: `<button class="btn" data-a="cancel">Cancel</button><button class="btn btn-primary" data-a="go">Deploy</button>`});
  const q = m.q;
  const syncVis = () => {
    const f = q('#f-freq').value, win = q('input[name=f-mode]:checked').value === 'win';
    q('#f-win').classList.toggle('hidden', !win); q('#f-times').classList.toggle('hidden', win);
    q('#f-hours-wrap').classList.toggle('hidden', f === '@hourly');
    q('#f-wd-wrap').classList.toggle('hidden', f !== '@weekly');
    q('#f-days-wrap').classList.toggle('hidden', !['@monthly', '@yearly'].includes(f));
    const rank = ['@hourly', '@daily', '@weekly', '@monthly', '@yearly'].indexOf(f);
    m.qa('.f-ret').forEach((el, i) => { el.disabled = i < rank; if (i < rank) el.value = 0; });
    const exp = q('#f-exp').checked;
    q('#f-exp-wrap').classList.toggle('hidden', !exp);
    m.qa('.f-ep').forEach(s => s.disabled = !exp); q('#f-exphdr').style.opacity = exp ? 1 : .35;
    m.qa('.f-bcol').forEach(el => el.classList.toggle('hidden', !exp));
    m.el.querySelectorAll('.target-row').forEach(el => el.style.gridTemplateColumns = exp ? '170px 1fr 1fr 1fr' : '');
    const targets = m.qa('.f-t:checked').length;
    q('[data-a=go]').textContent = targets ? `Deploy to ${targets} cluster${targets > 1 ? 's' : ''}` : 'Save to library';
  };
  const collect = () => {
    const f = q('#f-freq').value, win = q('input[name=f-mode]:checked').value === 'win';
    const backup = {frequency: f, retention: {}};
    m.qa('.f-ret').forEach(el => { if (+el.value > 0) backup.retention[el.dataset.k] = +el.value; });
    const sub = {};
    if (win) {
      const s = fromDisp(q('#f-ws').value), e = fromDisp(q('#f-we').value);
      backup.backupWindow = {start: {hour: s / 60 | 0, minute: s % 60}, end: {hour: e / 60 | 0, minute: e % 60}};
      if (q('#f-stag').checked) backup.enableStaggering = true;
    } else {
      const mins = m.qa('.f-m:checked').map(x => +x.value);
      if (f !== '@hourly') {
        // hours are entered in display tz → convert to UTC hours (only whole-hour offsets keep minutes intact)
        const hs = m.qa('.f-h:checked').map(x => mod(+x.value * 60 - ST.tz) / 60 | 0);
        if (hs.length) sub.hours = [...new Set(hs)].sort((a, b) => a - b);
      }
      if (mins.length) sub.minutes = mins;
    }
    if (f === '@weekly') sub.weekdays = m.qa('.f-wd:checked').map(x => +x.value);
    if (['@monthly', '@yearly'].includes(f)) sub.days = q('#f-days').value.split(',').map(s => parseInt(s)).filter(n => n >= 1 && n <= 31);
    if (Object.keys(sub).length) backup.subFrequency = sub;
    const exports = [];
    if (q('#f-exp').checked) {
      const e = {exportData: {enabled: q('#f-expdata').checked}, retention: {}};
      m.qa('.f-eret').forEach(el => { if (+el.value > 0) e.retention[el.dataset.k] = +el.value; });
      exports.push(e);
    }
    const targets = m.qa('.f-t:checked').map(el => {
      const cid = +el.value;
      return {cluster_id: cid, profile: q(`.f-sp[data-c="${cid}"]`).value,
        export_profiles: q('#f-exp').checked ? [q(`.f-ep[data-c="${cid}"]`).value] : [],
        block_profiles: q('#f-exp').checked ? [q(`.f-bp[data-c="${cid}"]`).value] : []};
    });
    return {name: q('#f-name').value.trim(), comment: q('#f-comment').value.trim(), backup, exports, targets,
      save_master: q('#f-master').checked, overwrite: q('#f-over').checked, master_id: master?.id};
  };
  const renderYaml = () => {
    const d = collect(), cid = +q('#f-ycl').value, c = clusters.find(x => x.id === cid);
    const t = d.targets.find(x => x.cluster_id === cid) || {profile: q(`.f-sp[data-c="${cid}"]`).value, export_profiles: [q(`.f-ep[data-c="${cid}"]`).value], block_profiles: [q(`.f-bp[data-c="${cid}"]`).value]};
    const ns = 'kasten-io';
    const spec = {...(d.comment ? {comment: d.comment} : {}), backup: {...d.backup, ...(t.profile ? {profile: {name: t.profile, namespace: ns}} : {})}};
    if (d.exports.length) spec.exports = d.exports.map((e, i) => ({profile: {name: (t.export_profiles || [])[i] || '<choose profile>', namespace: ns},
      ...((t.block_profiles || [])[i] ? {blockModeProfile: {name: t.block_profiles[i], namespace: ns}} : {}), ...e,
      ...(Object.keys(e.retention).length ? {} : {retention: undefined})})).map(e => JSON.parse(JSON.stringify(e)));
    const doc = {apiVersion: 'config.kio.kasten.io/v1alpha1', kind: 'PolicyPreset', metadata: {name: d.name || '<name>', namespace: ns,
      ...(d.save_master ? {labels: {'kasten-scheduler/master': d.name || '<name>'}} : {})}, spec};
    q('#f-yaml').textContent = `# ${c ? c.name : ''}\n` + toYaml(doc);
  };
  const renderPrev = () => {
    const d = collect(), svg = q('#f-prev'), W = svg.clientWidth || 480, H = 70, LW = 0;
    const tids = d.targets.map(t => t.cluster_id);
    const rows = ST.view.rows.filter(r => (tids.includes(r.cluster_id) || r.source === 'manual') && !(master && r.name === master.name && r.source === 'preset'));
    const conc = concurrency(rows), peak = Math.max(1, ...conc), n = conc.length, sh = ST.tz / SLOT, px = mm => LW + (W - LW) * mm / DAY, modN = x => ((x % n) + n) % n;
    let o = '';
    for (let i = 0; i < n; i++) { const v = conc[modN(i - sh)]; if (v) o += `<rect x="${px(i * SLOT)}" y="${34 - 30 * v / peak}" width="${(W - LW) / n + .5}" height="${30 * v / peak}" fill="var(--text3)"/>`; }
    let segs = [];
    const est = +q('#f-est').value || 30;
    if (d.backup.backupWindow) { const w = d.backup.backupWindow, s = w.start.hour * 60 + w.start.minute, e = w.end.hour * 60 + w.end.minute; segs = wrapSeg(s, s + winLen(s, e)); }
    else { const sub = d.backup.subFrequency || {}, hs = d.backup.frequency === '@hourly' ? [...Array(24).keys()] : (sub.hours || [0]);
      for (const h of hs) for (const mi of (sub.minutes || [0])) segs.push(...wrapSeg(h * 60 + mi, h * 60 + mi + est)); segs = merge(segs); }
    for (const [s, e] of shift(segs)) o += `<rect x="${px(s)}" y="40" width="${Math.max(2, px(e) - px(s))}" height="14" rx="2" fill="var(--accent)"/>`;
    for (const [s, e] of shift(intersections(segs, merge(rows.flatMap(r => r.segments))))) o += `<rect x="${px(s)}" y="40" width="${Math.max(2, px(e) - px(s))}" height="14" fill="url(#hatch2)"/>`;
    for (let h = 0; h <= 24; h += 3) o += `<line x1="${px(h * 60)}" x2="${px(h * 60)}" y1="0" y2="56" stroke="var(--border2)"/><text x="${px(h * 60) + 2}" y="67" font-size="9" fill="var(--text2)" font-family="var(--mono)">${String(h).padStart(2, '0')}</text>`;
    svg.innerHTML = `<defs><pattern id="hatch2" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="3" height="6" fill="var(--red)"/></pattern></defs>` + o;
  };
  let lastTargets = '';
  const upd = () => {
    syncVis();
    const t = m.qa('.f-t:checked').map(x => x.value), sig = t.join(',');
    if (sig !== lastTargets) { lastTargets = sig; if (t.length && !t.includes(q('#f-ycl').value)) q('#f-ycl').value = t[0]; }
    renderYaml(); renderPrev();
  };
  m.el.addEventListener('input', upd); m.el.addEventListener('change', upd);
  upd();
  q('#f-suggest').onclick = async () => {
    const d = collect(), cids = d.targets.map(t => t.cluster_id);
    const est = +q('#f-est').value || 30;
    const res = await api('GET', `/api/suggest?duration=${est}` + (cids.length ? `&cluster_ids=${cids.join(',')}` : ''));
    q('#f-slots').innerHTML = res.slots.map(x => `<span class="slot" data-s="${x.start}" data-e="${x.end}">${dhm(x.start)}–${dhm(x.end)} · load ${x.load}</span>`).join('');
    m.qa('.slot').forEach(el => el.onclick = () => {
      m.q('input[name=f-mode][value=win]').checked = true; q('#f-ws').value = dhm(+el.dataset.s); q('#f-we').value = dhm(+el.dataset.e); upd();
    });
  };
  q('[data-a=cancel]').onclick = m.close;
  q('[data-a=go]').onclick = async () => {
    const d = collect(), err = q('#f-err');
    const problems = [];
    if (!/^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$/.test(d.name)) problems.push('Name must be lowercase letters, digits, "-" or "." (DNS-1123).');
    if (!Object.keys(d.backup.retention).length) problems.push('Set at least one retention value.');
    if (d.exports.length) d.targets.forEach(t => { if (!t.export_profiles[0]) problems.push(`Choose an export profile for ${clusters.find(c => c.id === t.cluster_id).name}.`); });
    if (!d.targets.length && !d.save_master) problems.push('Select at least one target cluster or save to the library.');
    if (d.backup.frequency === '@weekly' && !(d.backup.subFrequency || {}).weekdays?.length) problems.push('Pick at least one weekday.');
    if (problems.length) { err.innerHTML = problems.map(esc).join('<br>'); err.classList.remove('hidden'); return; }
    err.classList.add('hidden');
    const names = d.targets.map(t => clusters.find(c => c.id === t.cluster_id).name);
    if (d.targets.length && !await confirmBox('Deploy preset', `<p>Deploy <b>${esc(d.name)}</b> to:</p>
      <ul style="margin:10px 0 10px 20px">${names.map(n => `<li>${esc(n)}</li>`).join('')}</ul>
      <p class="muted">${d.overwrite ? 'Existing presets with this name will be <b>replaced</b> — every policy using them picks up the new settings.' : 'Clusters that already have this preset will be skipped.'}
      ${d.save_master ? '<br>The definition is also saved to the preset library.' : ''}</p>`, 'Deploy')) return;
    try {
      const res = await api('POST', '/api/presets/deploy', d);
      const bad = res.results.filter(r => !r.ok);
      res.results.filter(r => r.ok).forEach(r => toast(`<b>${esc(r.cluster)}</b>: preset ${r.action}`));
      bad.forEach(r => toast(`<b>${esc(r.cluster)}</b>: ${esc(r.error)}`, 'err', 10000));
      if (!res.results.length) toast('Saved to library');
      if (!bad.length) m.close();
      ST.profiles = {}; await loadView(); renderSchedule(); if ($('#view-library').classList.contains('active')) renderLibrary();
    } catch (e) { err.textContent = e.message; err.classList.remove('hidden'); }
  };
}

/* ─── library ──────────────────────────────────────────────── */
function presetSummary(t) {
  const b = t.backup || {}, w = b.backupWindow, sub = b.subFrequency || {};
  const when = w ? `${dhm(w.start.hour * 60 + w.start.minute)}–${dhm(w.end.hour * 60 + w.end.minute)}` :
    b.frequency === '@hourly' ? `hourly at :${(sub.minutes || [0]).map(x => String(x).padStart(2, '0')).join(',:')}` :
    (sub.hours || [0]).map(h => dhm(h * 60 + (sub.minutes || [0])[0])).join(', ');
  const ret = Object.entries(b.retention || {}).map(([k, v]) => `${v}${k[0]}`).join(' ');
  return `<span class="badge b-info">${esc(b.frequency)}</span> <span class="mono">${when}</span> <span class="dim">${esc(ST.tzLabel)}</span>
    ${b.enableStaggering ? '<span class="badge b-pur">staggered</span>' : ''} <span class="badge b-mute">ret ${ret || '–'}</span>
    ${(t.exports || []).length ? '<span class="badge b-ok">export</span>' : ''}`;
}

async function renderLibrary() {
  let ms;
  try { ms = await api('GET', '/api/masters'); } catch (e) { toast(esc(e.message), 'err'); return; }
  const stCls = {'in-sync': 'b-ok', drift: 'b-warn', missing: 'b-bad', unknown: 'b-mute'};
  $('#lib-grid').innerHTML = ms.length ? ms.map(mst => `
    <div class="panel lib-card"><div class="panel-body">
      <div style="display:flex;align-items:center;gap:10px"><h3>★ ${esc(mst.name)}</h3><span class="spacer"></span>
        <span class="dim mono" style="font-size:11px">updated ${ts(mst.updated)}</span></div>
      <div class="muted" style="margin:4px 0 10px">${esc(mst.comment) || '&nbsp;'}</div>
      <div>${presetSummary(mst.template)}</div>
      <div class="section-t" style="margin-top:14px">Deployments</div>
      <div>${mst.deployments.map(d => `<span class="dep" title="${esc(d.diffs.length ? 'differs at: ' + d.diffs.join(', ') : d.status)}"><span class="sw-dot" style="background:${d.colour};margin:0"></span>${esc(d.cluster)} <span class="badge ${stCls[d.status]}">${d.status}</span></span>`).join('') || '<span class="dim">not deployed</span>'}</div>
      <div style="display:flex;gap:8px;margin-top:14px;flex-wrap:wrap">
        <button class="btn btn-sm" data-act="edit" data-id="${mst.id}">✎ Edit</button>
        <button class="btn btn-sm btn-primary" data-act="deploy" data-id="${mst.id}">⇪ Deploy…</button>
        ${mst.deployments.some(d => ['drift', 'missing'].includes(d.status)) ? `<button class="btn btn-sm btn-green" data-act="sync" data-id="${mst.id}">⟲ Re-sync drifted</button>` : ''}
        <span class="spacer"></span><button class="btn btn-sm btn-danger" data-act="del" data-id="${mst.id}">✕</button></div>
    </div></div>`).join('') : '<div class="panel empty">Library is empty. Create a master, or import an existing preset from a cluster.</div>';
  $$('#lib-grid [data-act]').forEach(b => b.onclick = async () => {
    const mst = ms.find(x => x.id === +b.dataset.id);
    if (b.dataset.act === 'edit') openPresetForm({mode: 'master-edit', master: mst});
    if (b.dataset.act === 'deploy') openPresetForm({mode: 'master-deploy', master: mst});
    if (b.dataset.act === 'sync') {
      const ds = mst.deployments.filter(d => ['drift', 'missing'].includes(d.status));
      if (!await confirmBox('Re-sync drifted presets', `<p>Push master <b>${esc(mst.name)}</b> back over the live preset on:</p>
        <ul style="margin:10px 0 10px 20px">${ds.map(d => `<li>${esc(d.cluster)} — ${d.status}${d.diffs.length ? ` <span class="dim mono">(${esc(d.diffs.join(', '))})</span>` : ''}</li>`).join('')}</ul>
        <p class="muted">Changes made directly on those clusters will be overwritten.</p>`, 'Re-sync')) return;
      try {
        const r = await api('POST', `/api/masters/${mst.id}/deploy`, {targets: ds.map(d => ({cluster_id: d.cluster_id, ...d.overrides})), overwrite: true});
        r.results.forEach(x => toast(`<b>${esc(x.cluster)}</b>: ${x.ok ? x.action : esc(x.error)}`, x.ok ? 'ok' : 'err'));
        await loadView(); renderLibrary();
      } catch (e) { toast(esc(e.message), 'err'); }
    }
    if (b.dataset.act === 'del') {
      if (!await confirmBox('Delete master', `<p>Remove <b>${esc(mst.name)}</b> from the library? Presets already on clusters are <b>not</b> touched.</p>`, 'Delete', true)) return;
      await api('DELETE', `/api/masters/${mst.id}`); toast('Master removed'); renderLibrary();
    }
  });
}

function openImport() {
  const presets = ST.view.rows.filter(r => r.source === 'preset' && !r.master);
  const m = modal({title: 'Import preset into library', size: 'sm',
    body: presets.length ? `<div class="field"><label class="lbl">Live preset</label><select id="i-sel">${presets.map(r => `<option value="${esc(r.key)}">${esc(r.cluster)} / ${esc(r.name)}</option>`).join('')}</select></div>
      <div class="info-box">The preset becomes a master, the cluster is recorded as a deployment with its current profile mapping, and the preset is labelled <span class="mono">kasten-scheduler/master</span> (if the token allows it).</div>`
      : '<div class="empty">Every live preset is already in the library.</div>',
    footer: presets.length ? '<button class="btn btn-primary" id="i-go">Import</button>' : ''});
  const go = m.q('#i-go');
  if (go) go.onclick = async () => {
    const [cid, , ...n] = m.q('#i-sel').value.split('/');
    try { await api('POST', '/api/masters/import', {cluster_id: +cid, name: n.join('/')}); toast('Imported'); m.close(); await loadView(); renderLibrary(); }
    catch (e) { toast(esc(e.message), 'err'); }
  };
}

/* ─── clusters ─────────────────────────────────────────────── */
async function renderClusters() {
  const cs = await api('GET', '/api/clusters');
  $('#tbl-clusters').innerHTML = `<tr><th></th><th>Name</th><th>API server</th><th>Kasten ns</th><th>Auth</th><th>TLS</th><th>Status</th><th class="num">Presets</th><th class="num">Policies</th><th>Collected</th><th></th></tr>` +
    (cs.map(c => `<tr>
      <td><span class="sw-dot" style="background:${c.colour}"></span></td><td><b>${esc(c.name)}</b>${c.enabled ? '' : ' <span class="badge b-mute">disabled</span>'}</td>
      <td class="mono">${c.in_cluster ? '<span class="badge b-info">in-cluster SA</span>' : esc(c.api_url)}</td><td class="mono">${esc(c.kasten_ns)}</td>
      <td>${c.in_cluster ? 'service account' : c.has_token ? '<span class="badge b-ok">token stored</span>' : '<span class="badge b-bad">no token</span>'}</td>
      <td>${c.in_cluster ? 'cluster CA' : c.verify_tls ? (c.ca_cert ? 'custom CA' : 'verify') : '<span class="badge b-warn">skip verify</span>'}</td>
      <td>${!c.status ? '<span class="badge b-mute">pending</span>' : c.status.ok ? `<span class="badge b-ok">ok</span> <span class="dim mono" style="font-size:11px">${esc(c.status.k8s_version || '')}</span>` : `<span class="badge b-bad" title="${esc(c.status.error)}">error</span> <span class="dim" style="font-size:11px">${esc((c.status.error || '').slice(0, 60))}</span>`}</td>
      <td class="num">${c.status ? c.status.presets : '–'}</td><td class="num">${c.status ? c.status.policies : '–'}</td>
      <td class="mono" style="font-size:11.5px">${c.status ? ts(c.status.collected_at).slice(5) : '–'}</td>
      <td style="white-space:nowrap"><button class="btn btn-sm" data-e="${c.id}">✎</button> <button class="btn btn-sm btn-danger" data-d="${c.id}">✕</button></td></tr>`).join('') ||
      '<tr><td colspan="11" class="empty">No clusters configured</td></tr>');
  $$('#tbl-clusters [data-e]').forEach(b => b.onclick = () => openClusterForm(cs.find(c => c.id === +b.dataset.e)));
  $$('#tbl-clusters [data-d]').forEach(b => b.onclick = async () => {
    const c = cs.find(x => x.id === +b.dataset.d);
    if (!await confirmBox('Remove cluster', `<p>Stop managing <b>${esc(c.name)}</b>? The stored token and run history are deleted from this app. Nothing on the cluster changes.</p>`, 'Remove', true)) return;
    await api('DELETE', `/api/clusters/${c.id}`); toast('Cluster removed'); await loadView(); renderClusters();
  });
}

function openClusterForm(c) {
  const isNew = !c; c = c || {kasten_ns: 'kasten-io', enabled: true, verify_tls: false, colour: ['#1a9fff', '#00c896', '#bb86fc', '#ffc040', '#4dd0e1'][ST.view.clusters.length % 5]};
  const m = modal({title: isNew ? 'Add cluster' : `Edit cluster — ${esc(c.name)}`, size: 'md', body: `
    <div class="grid2"><div class="field"><label class="lbl">Display name</label><input type="text" id="c-name" value="${esc(c.name || '')}" placeholder="rke2-prod"></div>
      <div class="field"><label class="lbl">Colour</label><input type="color" id="c-col" value="${c.colour}" style="width:100%;height:34px;background:none;border:1px solid var(--border2);border-radius:4px"></div></div>
    <label class="chk" style="margin-bottom:14px"><input type="checkbox" id="c-in" ${c.in_cluster ? 'checked' : ''}> This is the cluster the app runs on (use its own service account)</label>
    <div id="c-remote">
      <div class="field"><label class="lbl">Kubernetes API URL</label><input type="url" id="c-url" value="${esc(c.in_cluster ? '' : c.api_url || '')}" placeholder="https://192.168.1.99:6443"></div>
      <div class="field"><label class="lbl">Bearer token ${isNew ? '' : '<span class="dim">(leave blank to keep the stored token)</span>'}</label>
        <textarea id="c-tok" rows="3" placeholder="${isNew ? 'eyJhbGciOi…' : '••••••• stored, encrypted'}"></textarea></div>
      <label class="chk" style="margin-bottom:10px"><input type="checkbox" id="c-tls" ${c.verify_tls ? 'checked' : ''}> Verify TLS certificate</label>
      <div class="field" id="c-ca-wrap"><label class="lbl">CA certificate (PEM, optional)</label><textarea id="c-ca" rows="3" placeholder="-----BEGIN CERTIFICATE-----">${esc(c.ca_cert || '')}</textarea></div>
    </div>
    <div class="grid2"><div class="field"><label class="lbl">Kasten namespace</label><input type="text" id="c-ns" value="${esc(c.kasten_ns)}"></div>
      <div class="field"><label class="lbl">&nbsp;</label><label class="chk" style="padding-top:7px"><input type="checkbox" id="c-en" ${c.enabled ? 'checked' : ''}> Enabled (collect from this cluster)</label></div></div>
    <div class="checks" id="c-checks"></div>`,
    footer: `<button class="btn" id="c-test">⚡ Test connection</button><span class="spacer"></span><button class="btn" data-a="cancel">Cancel</button><button class="btn btn-primary" id="c-save">Save</button>`});
  const q = m.q;
  const sync = () => { q('#c-remote').classList.toggle('hidden', q('#c-in').checked); q('#c-ca-wrap').classList.toggle('hidden', !q('#c-tls').checked); };
  q('#c-in').onchange = sync; q('#c-tls').onchange = sync; sync();
  const data = () => ({id: c.id, name: q('#c-name').value.trim(), colour: q('#c-col').value, in_cluster: q('#c-in').checked,
    api_url: q('#c-url').value.trim(), token: q('#c-tok').value.trim(), verify_tls: q('#c-tls').checked,
    ca_cert: q('#c-ca').value.trim(), kasten_ns: q('#c-ns').value.trim() || 'kasten-io', enabled: q('#c-en').checked});
  q('[data-a=cancel]').onclick = m.close;
  q('#c-test').onclick = async () => {
    q('#c-checks').innerHTML = '<div class="dim">Testing…</div>';
    try {
      const r = await api('POST', '/api/clusters/test', data());
      q('#c-checks').innerHTML = `<div class="section-t">Result ${r.kasten_version ? `<span class="dim" style="text-transform:none">— Kasten ${esc(r.kasten_version)}</span>` : ''}</div>` +
        r.checks.map(ch => `<div><span style="color:var(--${ch.ok ? 'green' : ch.name.startsWith('RBAC') ? 'yellow' : 'red'})">${ch.ok ? '✔' : '✘'}</span> ${esc(ch.name)} <span class="dim">— ${esc(ch.detail)}</span></div>`).join('');
    } catch (e) { q('#c-checks').innerHTML = `<div class="err-box">${esc(e.message)}</div>`; }
  };
  q('#c-save').onclick = async () => {
    try {
      await api(isNew ? 'POST' : 'PUT', isNew ? '/api/clusters' : `/api/clusters/${c.id}`, data());
      toast(`Cluster ${isNew ? 'added' : 'saved'}`); m.close(); ST.profiles = {}; await loadView(); renderClusters();
    } catch (e) { toast(esc(e.message), 'err'); }
  };
}

function openRbacHelp() {
  const cmd = `# Run against each REMOTE cluster (RKE2 / K3s). Creates a least-privilege
# service account + long-lived token for the scheduler.
kubectl apply -f https://<your-git>/kasten-scheduler/deploy/remote-cluster/scheduler-rbac.yaml
#   (or: kubectl apply -f deploy/remote-cluster/scheduler-rbac.yaml)

# API server URL
kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}'; echo

# Token (paste into "Bearer token")
kubectl -n kasten-io get secret kasten-scheduler-token -o jsonpath='{.data.token}' | base64 -d; echo

# CA certificate (optional, for "Verify TLS")
kubectl -n kasten-io get secret kasten-scheduler-token -o jsonpath='{.data.ca\\.crt}' | base64 -d`;
  modal({title: 'Remote cluster token & RBAC', size: 'md', body: `<p class="muted" style="margin-bottom:10px">The scheduler only needs to read policies, profiles and run history, and to manage PolicyPresets. Leave out the write verbs in the ClusterRole for a read-only cluster.</p><pre class="yaml">${esc(cmd)}</pre>`});
}

/* ─── audit / settings ─────────────────────────────────────── */
async function renderAudit() {
  const rows = await api('GET', '/api/audit');
  $('#tbl-audit').innerHTML = `<tr><th>Time (${esc(ST.tzLabel)})</th><th>User</th><th>Action</th><th>Target</th><th>Detail</th></tr>` +
    (rows.map(r => `<tr><td class="mono">${ts(r.ts)}</td><td>${esc(r.user)}</td><td><span class="badge ${/delete/.test(r.action) ? 'b-bad' : /create|import/.test(r.action) ? 'b-ok' : 'b-acc'}">${esc(r.action)}</span></td>
      <td class="mono">${esc(r.target)}</td><td class="mono dim" style="font-size:11px;max-width:600px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(r.detail)}">${esc(r.detail)}</td></tr>`).join('') ||
      '<tr><td colspan="5" class="empty">No changes yet</td></tr>');
}

async function renderSettings() {
  const s = await api('GET', '/api/settings');
  const f = (k, label, type = 'number', extra = '') => `<div class="field"><label class="lbl">${label}</label><input type="${type}" id="s-${k}" value="${esc(s[k])}" ${extra}></div>`;
  $('#settings-form').innerHTML = `
    <div class="grid2">${f('refresh_seconds', 'Collection interval (seconds)', 'number', 'min="30"')}${f('history_days', 'Run history retention (days)')}</div>
    <div class="grid2">${f('fit_warn_pct', 'Window utilisation warning (%)')}${f('default_est_minutes', 'Estimated run length when no history (min)')}</div>
    <div class="field"><label class="lbl">Default overlap scope</label><select id="s-overlap_scope">
      ${[['same_cluster', 'Same cluster'], ['shared_target', 'Same cluster + shared target'], ['all', 'All clusters']].map(([v, l]) => `<option value="${v}" ${s.overlap_scope === v ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
    <div class="section-t">PDF report</div>
    <div class="grid2">${f('report_title', 'Report title', 'text')}${f('report_org', 'Organisation / customer', 'text')}</div>
    <button class="btn btn-primary" id="s-save">Save settings</button>`;
  $('#s-save').onclick = async () => {
    const v = {};
    for (const k of ['refresh_seconds', 'history_days', 'fit_warn_pct', 'default_est_minutes']) v[k] = Number($('#s-' + k).value);
    for (const k of ['overlap_scope', 'report_title', 'report_org']) v[k] = $('#s-' + k).value;
    try { await api('PUT', '/api/settings', v); toast('Settings saved'); await loadView(); } catch (e) { toast(esc(e.message), 'err'); }
  };
}

boot().catch(e => toast('Failed to load: ' + esc(e.message), 'err', 15000));
