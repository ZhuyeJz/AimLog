'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const GAME_LABEL = { aimlabs: 'Aimlabs', kovaaks: "KovaaK's" };
const VIEW_TITLES = {
  overview: ['训练日志', '总览'], records: ['每一局都算数', '记录'], trends: ['把变化看清楚', '趋势'],
  summary: ['回头看看这一程', '总结'], training: ['下一次，练什么', '训练'],
  coach: ['把复盘讲透', 'AI 复盘'], settings: ['按你的方式工作', '设置'],
};
const PERIOD_LABEL = { day: '日', week: '周', month: '月', year: '年' };
const METRIC_FALLBACK = { score: { label: '分数', unit: '分', decimals: 0, direction: 'higher' } };

const state = {
  view: 'overview',
  game: localStorage.getItem('aimlog.game') || 'all',
  boot: null,
  projects: [],
  overviewRange: localStorage.getItem('aimlog.overviewRange') || '30r',
  projectId: null,
  overview: null,
  records: { status: 'all', projectId: '', q: '', tag: '', favorite: false, selected: [], current: [] },
  trend: { projectId: null, metric: 'score', range: '90d' },
  summary: { period: 'week', anchor: null, game: 'all' },
  training: { draftPlanItems: [], anchor: null, guideId: null, editingReflection: null, guideData: null,
    goals: [], goalCtx: null, goalModalPeriod: null, goalDialogSeq: 0 },
  retentionDraft: null,
  _summaryAnchor: null,
  coach: { roundId: null, reviewId: null, reviews: [], config: null, rounds: [], pollTimer: null, refreshTimer: null, busy: false,
    tab: 'single', groupActiveId: null, groupPollTimer: null, groupBusy: false, workspace: null,
    auto: { data: null, sig: '', pollTimer: null }, openReport: null,
    coachGuideId: null, coachDays: 7, coachPreview: null, coachReports: [], coachActiveId: null,
    coachPollTimer: null, coachBusy: false, hasGuide: false,
    guidesLoaded: false, guides: [], guideId: null, useGuide: null,
    period: { projectId: null, type: 'week', options: [] }, periodDueShown: false },
};

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function pad2(n) { return String(n).padStart(2, '0'); }
function localToday() {
  const d = new Date();
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}
function parseLocalDate(s) { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); }
function isoDate(d) { return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`; }
function weekdayName(s) { return ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][parseLocalDate(s).getDay()]; }
function shortDate(s) { return s ? s.slice(5) : ''; }
function dateTimeParts(iso) {
  if (!iso) return { date: '—', time: '' };
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return { date: iso.slice(0, 10), time: iso.slice(11, 16) };
  return { date: `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`, time: `${pad2(d.getHours())}:${pad2(d.getMinutes())}` };
}
function fmtDate(iso) { return dateTimeParts(iso).date; }
function fmtDateTime(iso) { const p = dateTimeParts(iso); return `${p.date} ${p.time}`; }
function fmtShortAxis(iso) { const p = dateTimeParts(iso); return `${p.date.slice(5)} ${p.time}`; }
function fmtWeekday(iso) { const p = dateTimeParts(iso); return `${p.date.slice(5)} ${weekdayName(p.date)} ${p.time}`; }
function fmtDuration(ms) {
  ms = Number(ms || 0);
  const mins = Math.round(ms / 60000);
  if (mins < 1) return '不足 1 分钟';
  if (mins < 60) return `${mins} 分钟`;
  const h = Math.floor(mins / 60), m = mins % 60;
  return m ? `${h} 小时 ${m} 分钟` : `${h} 小时`;
}
function fmtDurationCompact(ms) {
  ms = Number(ms || 0);
  const mins = ms / 60000;
  if (mins < 1) return '<1 分';
  if (mins < 60) return `${Math.round(mins)} 分`;
  const h = mins / 60;
  return h >= 10 ? `${Math.round(h)} 小时` : `${h.toFixed(1)} 小时`;
}
function fmtNum(n, decimals = 0) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: decimals, minimumFractionDigits: 0 }).format(Number(n));
}
function fmtFixed(n, decimals = 2) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
  return new Intl.NumberFormat('zh-CN', { minimumFractionDigits: decimals, maximumFractionDigits: decimals }).format(Number(n));
}
function fmtScore(n, game) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
  return game === 'kovaaks' ? fmtFixed(n, 2) : fmtNum(n, 0);
}
function fmtMetricValue(v, m) {
  if (v === null || v === undefined) return '—';
  const decimals = Number(m?.decimals ?? 2);
  if (m?.fixed_decimals !== undefined && m?.fixed_decimals !== null) return fmtFixed(v, Math.min(6, Number(m.fixed_decimals)));
  if (m?.key === 'avg_kill_time' && Number(v) >= 1) return `${Number(v).toFixed(3)}`;
  return fmtNum(v, Math.min(4, decimals));
}
function withUnit(text, m) {
  const unit = m?.unit || '';
  if (!unit) return text;
  if (unit === '%') return `${text}%`;
  return `${text} ${unit}`;
}
function fmtCompact(n) {
  if (n === null || n === undefined) return '';
  if (Math.abs(n) >= 10000) return new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(n);
  return fmtNum(n, Math.abs(n) < 10 ? 2 : 0);
}
function fmtBytes(n) {
  n = Number(n || 0);
  if (!n) return '0 MB';
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(1) + ' GB';
  return Math.max(1, Math.round(n / 1024 ** 2)) + ' MB';
}
function pctText(delta) { return delta === null || delta === undefined ? '暂无对比' : `${delta >= 0 ? '+' : ''}${delta.toFixed(1)}%`; }

function sourceLabel(source) {
  return { aimlabs_json: 'Aimlabs 文件', kovaaks_csv: 'KovaaK\'s CSV', ocr: '结算画面识别', user: '手动确认', capture: '录像' }[source] || source || '未知';
}
function stateLabel(s) { return { confirmed: '已确认', pending: '待确认', missing: '未识别' }[s] || s; }
function statusTag(r) {
  if (r.status === 'pending') return '<span class="tag-review">待确认</span>';
  if (r.status === 'incomplete') return '<span class="tag-muted">缺分数</span>';
  return '';
}
const KEEP_REASON_LABEL = {
  best: '最高分', worst: '最低分',
  day_best: '每日最高', day_worst: '每日最低',
  week_best: '每周最高', week_worst: '每周最低',
  month_best: '每月最高', month_worst: '每月最低',
  pb_breakthrough: '历史最高分突破', daily_best_lock: '每日最佳录像',
  recent: '最近训练',
};
const EXTRA_KEEP_CARDS = [
  { key: 'breakthroughs', title: '历史最高分突破', badge: '每次刷新纪录都保留', desc: '每个项目每次严格超过此前最高分的对局都会长期保留，包括以前的和以后的突破。每个项目的首个已确认分数算首次纪录（界面标为「首次纪录」）；之后必须严格大于此前最高分才标「突破」（同分不算），两者都按本规则保留。是否破纪录按项目全部已确认分数判断（没有录像的旧高分也算基线）；只保留其中现在仍有录像的局，已清理或本来没有录像的不会补回视频。' },
  { key: 'daily_best', title: '每日项目最佳（锁定）', badge: '每天每项目自动锁定一局', desc: '每个项目每个自然日只保留当天已确认分数中的最高分那一局，自动长期保护（按规则锁定，不是手动收藏）。与分数走势图（全部范围）的“每日最佳”同口径：如果当天最高分那局没有录像，不会用更低分的录像顶替；同分取最早。只保留最高，不含最低；改分、删局或补录后重新判断。' },
];
function keepReasonLabel(k) { return KEEP_REASON_LABEL[k] || k; }
function keepReasonLabelFor(r, k) {
  // 首条已确认分数仍属于 pb_breakthrough 保留链，但界面显示为「首次纪录」而非「突破」。
  if (k === 'pb_breakthrough' && r?.is_first_record) return '首次纪录';
  return keepReasonLabel(k);
}
function extraKeepKeys(r) {
  const direct = Array.isArray(r.extra_keep) ? r.extra_keep : [];
  if (direct.length) return direct;
  return (r.auto_keep || []).filter(x => x === 'pb_breakthrough' || x === 'daily_best_lock');
}
function keepReasonTags(r, compact = false) {
  const out = [];
  if (r.is_best) out.push(`<span class="tag-muted tag-extreme" title="项目当前最高分录像">${compact ? '最高' : '最高分录像'}</span>`);
  if (r.is_worst) out.push(`<span class="tag-muted tag-extreme tag-extreme-worst" title="项目当前最低分录像">${compact ? '最低' : '最低分录像'}</span>`);
  for (const x of r.period_keep || []) {
    const raw = String(x);
    const pt = raw.split('_')[0];
    const low = raw.endsWith('_worst');
    const high = raw.endsWith('_best');
    const name = pt === 'day' ? '日' : pt === 'week' ? '周' : '月';
    // 周期极值区分最高/最低：最低用红色系，最高保持绿色；未知后缀保留旧文案。
    out.push(`<span class="tag-muted tag-extreme${low ? ' tag-extreme-worst' : ''}" title="${esc(keepReasonLabel(raw))}">${name}${low ? '最低' : high ? '最高' : '极值'}</span>`);
  }
  for (const x of extraKeepKeys(r)) {
    const first = x === 'pb_breakthrough' && Boolean(r.is_first_record);
    const title = first ? '项目首个已确认分数（首次纪录）' : keepReasonLabel(x);
    const text = first ? '首次纪录' : keepReasonLabel(x);
    const shortText = x === 'pb_breakthrough' ? (first ? '首次纪录' : '突破') : '每日最佳';
    out.push(`<span class="tag-muted tag-extreme extra-keep-tag" title="${esc(title)}">${compact ? shortText : esc(text)}</span>`);
  }
  return out.join('');
}
function keepTags(r, compact = false) {
  const out = [];
  if (r.pinned) out.push('<span class="tag-muted tag-pin">已收藏</span>');
  out.push(keepReasonTags(r, compact));
  return out.join('');
}
function extraKeepCardsHtml(selected) {
  const on = new Set(selected || []);
  return EXTRA_KEEP_CARDS.map(x => `<label class="extra-keep-opt${on.has(x.key) ? ' checked' : ''}"><input type="checkbox" data-extra-keep value="${x.key}" ${on.has(x.key) ? 'checked' : ''}><span class="extra-keep-body"><span class="extra-keep-head"><span class="extra-keep-title">${esc(x.title)}</span><span class="extra-keep-badge">${esc(x.badge)}</span></span><span class="extra-keep-desc">${esc(x.desc)}</span></span></label>`).join('');
}

function toast(message, type = 'info', ms = 3500) {
  const root = $('#toast-root');
  const el = document.createElement('div');
  el.className = 'toast' + (type === 'error' ? ' error' : '');
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => el.remove(), ms);
}

function applyThemeColor(theme) {
  const meta = document.getElementById('theme-color-meta');
  if (meta) meta.setAttribute('content', theme === 'light' ? '#EFEFEB' : '#0A0C10');
}

/** 与整体界面一致的主题化确认框：不依赖浏览器原生 confirm()。 */
function uiConfirm(message, options = {}) {
  return new Promise((resolve) => {
    const layer = document.createElement('div');
    layer.className = 'confirm-layer';
    layer.innerHTML = `
      <div class="modal xnarrow confirm-modal" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-desc">
        <div class="modal-head"><h2 id="confirm-title">${esc(options.title || '请确认')}</h2></div>
        <div class="modal-body">
          <p class="confirm-text" id="confirm-desc">${esc(message)}</p>
          <div class="modal-foot">
            <button type="button" class="btn" data-confirm-cancel>${esc(options.cancelText || '取消')}</button>
            <button type="button" class="btn primary" data-confirm-ok>${esc(options.confirmText || '确定')}</button>
          </div>
        </div>
      </div>`;
    const finish = (value) => {
      document.removeEventListener('keydown', onKey, true);
      layer.remove();
      resolve(value);
    };
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); }
      else if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); finish(true); }
    };
    layer.addEventListener('pointerdown', (e) => { if (e.target === layer) finish(false); });
    layer.querySelector('[data-confirm-cancel]').addEventListener('click', () => finish(false));
    layer.querySelector('[data-confirm-ok]').addEventListener('click', () => finish(true));
    document.body.appendChild(layer);
    document.addEventListener('keydown', onKey, true);
    layer.querySelector('[data-confirm-ok]').focus();
  });
}

async function api(url, options = {}) {
  const opts = { ...options };
  if (opts.body && typeof opts.body !== 'string') {
    opts.headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
    opts.body = JSON.stringify(opts.body);
  }
  let res;
  try { res = await fetch(url, opts); }
  catch (e) { throw new Error('无法连接 AimLog 本地服务'); }
  let data;
  try { data = await res.json(); } catch (e) { throw new Error(`服务返回异常（${res.status}）`); }
  if (!res.ok || data.ok === false) throw new Error(data.error || `请求失败（${res.status}）`);
  return data;
}

function gameOf(r) { return r.game || (r.project && r.project.game) || "kovaaks"; }
function gameTag(game) { return `<span class="game-tag ${esc(game)}">${esc(GAME_LABEL[game] || game)}</span>`; }
function filteredProjects() { return (state.projects || []).filter(p => state.game === 'all' || p.game === state.game); }
function projectName(id) { const p = (state.projects || []).find(p => p.id === Number(id)); return p ? p.name : `项目 #${id}`; }

function updateCapturePill(s) {
  const dot = $('#capture-dot'), title = $('#capture-title'), sub = $('#capture-sub');
  if (!dot) return;
  dot.className = 'status-dot';
  if (s.recording) {
    dot.classList.add('live');
    title.textContent = `正在录制 · ${GAME_LABEL[s.active?.game] || '游戏'}`;
    const audio = s.audio || {};
    if (audio.active) sub.textContent = audio.source === 'game' ? '仅游戏声音 · 结束后封存本局' : '含整个桌面声音 · 结束后封存本局';
    else if (audio.enabled === false) sub.textContent = '仅录画面 · 结束后封存本局';
    else if (audio.state === 'failed') sub.textContent = '声音不可用 · 仅录画面';
    else sub.textContent = '游戏结束后自动封存本局';
  } else if (!s.enabled) {
    title.textContent = '录制已暂停';
    sub.textContent = '可在设置中重新开启';
  } else {
    dot.classList.add('idle');
    title.textContent = '正在等待游戏';
    sub.textContent = '后台静默运行';
  }
}
async function pollCapture() {
  try { updateCapturePill(await api('/api/capture/status')); } catch (e) { /* local server may be restarting */ }
}

function setNavCount(n) {
  const el = $('#nav-pending');
  if (!el) return;
  el.hidden = !n;
  el.textContent = n > 99 ? '99+' : String(n);
}
function setUpdatedNow() {
  const el = $('#updated-label');
  if (el) el.textContent = '刚刚扫描';
}

function setActiveNav(view) {
  $$('.nav-item').forEach(a => a.classList.toggle('active', a.dataset.view === view));
  const pair = VIEW_TITLES[view] || VIEW_TITLES.overview;
  $('#top-kicker').textContent = pair[0];
  $('#page-title').textContent = pair[1];
}

async function loadBoot() {
  const boot = await api('/api/bootstrap');
  state.boot = boot;
  state.projects = boot.projects || [];
  if (!['all', 'aimlabs', 'kovaaks'].includes(state.game)) state.game = 'all';
  $('#game-filter').value = state.game;
  const theme = localStorage.getItem('aimlog.theme') || boot.settings?.theme || 'dark';
  document.documentElement.dataset.theme = theme;
  applyThemeColor(theme);
  window.AimSelect?.sync($('#game-filter'));
  return boot;
}

function bindStatic() {
  $('#game-filter').addEventListener('change', e => {
    state.game = e.target.value;
    localStorage.setItem('aimlog.game', state.game);
    state.projectId = null;
    state.trend.projectId = null;
    state.records.projectId = '';
    state.training.guideId = null; state.training.editingReflection = null; state.training.guideData = null;
    renderView();
  });
  $('#theme-toggle').addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    applyThemeColor(next);
    localStorage.setItem('aimlog.theme', next);
    const conn = state.boot ? null : null;
    if (state.boot) state.boot.settings.theme = next;
    api('/api/settings', { method: 'POST', body: { values: { theme: next } } }).catch(() => {});
  });
  $('#open-data-btn').addEventListener('click', async () => {
    try { await api('/api/ui/open-data', { method: 'POST', body: {} }); } catch (e) { toast(e.message, 'error'); }
  });
  $('#scan-btn').addEventListener('click', scanNow);
  window.addEventListener('hashchange', () => {
    const next = location.hash.replace('#', '') || 'overview';
    if (!VIEW_TITLES[next]) { location.hash = 'overview'; return; }
    state.view = next;
    renderView();
  });
  $$('.nav-item').forEach(a => a.addEventListener('click', () => {
    const wasGuide = Boolean(state.training.guideId);
    state.training.guideId = null; state.training.editingReflection = null; state.training.guideData = null;
    if (a.dataset.view === 'training' && state.view === 'training' && wasGuide) renderTraining();
  }));
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') closeModal();
  });
  const refreshTrainingOnDayChange = () => {
    if (document.hidden || !state.training.goalCtx) return;
    if (state.training.goalCtx.today === localToday() || document.querySelector('#goal-modal')) return;
    if (state.view === 'training') renderTraining();
    else if (state.view === 'overview') renderOverview();
  };
  window.addEventListener('focus', refreshTrainingOnDayChange);
  document.addEventListener('visibilitychange', refreshTrainingOnDayChange);
  setInterval(refreshTrainingOnDayChange, 60000);
}

async function scanNow() {
  const btn = $('#scan-btn');
  if (btn) btn.disabled = true;
  try {
    const res = await api('/api/scan', { method: 'POST', body: { force: true } });
    toast(res.inserted ? `已扫描：新增 ${res.inserted} 局，已有 ${res.existing} 局` : `已扫描 ${res.scanned} 份记录，没有新增对局`);
    await loadBoot();
    setUpdatedNow();
    await renderView();
  } catch (e) { toast(e.message, 'error'); }
  finally { if (btn) btn.disabled = false; }
}

function formatCountStats(ov) {
  setNavCount((ov.totals?.pending || 0) + (ov.totals?.incomplete || 0));
  const meta = $('#game-meta');
  if (meta) {
    const aim = ov.games.find(g => g.game === 'aimlabs')?.rounds || 0;
    const kov = ov.games.find(g => g.game === 'kovaaks')?.rounds || 0;
    meta.textContent = `Aimlabs ${aim} 局 · KovaaK's ${kov} 局`;
  }
}

/* ------------------------------------------------------------------ charts */

function drawLineChart(container, points, opts = {}) {
  if (!container) return;
  if (!points || !points.length) { container.innerHTML = ''; return; }
  const W = 760, H = opts.height || 225;
  const pad = { l: 54, r: 20, t: 18, b: 31 };
  const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
  const vals = points.map(p => Number(p.value));
  const rolling = points.map(p => (p.rolling === undefined ? null : Number(p.rolling)));
  const best = opts.best !== null && opts.best !== undefined ? Number(opts.best) : null;
  const dailyBest = (opts.dailyBest || [])
    .map(p => ({ date: p.date, value: Number(p.value), ended_at: p.ended_at || null }))
    .filter(p => p.date && Number.isFinite(p.value));
  const dayBestByDate = new Map(dailyBest.map(p => [p.date, p.value]));
  const domain = vals.slice();
  if (opts.showRolling) rolling.forEach(v => { if (v !== null) domain.push(v); });
  if (best !== null) domain.push(best);
  dailyBest.forEach(p => domain.push(p.value));
  let lo = Math.min(...domain), hi = Math.max(...domain);
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) lo = 0, hi = 1;
  if (lo === hi) { const d = Math.abs(lo) * 0.09 || 1; lo -= d; hi += d; } else { const d = (hi - lo) * 0.13; lo -= d; hi += d; }
  if (lo < 0 && Math.min(...vals) >= 0) lo = 0;
  const y = v => pad.t + (hi - v) / (hi - lo) * ph;
  const times = points.map(p => { const t = Date.parse(p.ended_at || p.date); return Number.isFinite(t) ? t : 0; });
  let tmin = Math.min(...times), tmax = Math.max(...times);
  let x;
  if (tmax === tmin) x = () => pad.l + pw / 2;
  else x = t => pad.l + (t - tmin) / (tmax - tmin) * pw;
  const xy = (v, i) => [x(times[i]), y(v)];
  const rawPts = points.map((p, i) => xy(p.value, i)).map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');

  let grid = '', yLabels = '';
  const ticks = 4;
  const fixedDigits = opts.metric?.fixed_decimals !== undefined && opts.metric?.fixed_decimals !== null ? Number(opts.metric.fixed_decimals) : 0;
  for (let i = 0; i <= ticks; i++) {
    const v = lo + (hi - lo) * i / ticks;
    const yy = y(v);
    grid += `<line class="chart-grid" x1="${pad.l}" y1="${yy.toFixed(1)}" x2="${W - pad.r}" y2="${yy.toFixed(1)}"></line>`;
    yLabels += `<text class="axis-text" x="${pad.l - 9}" y="${(yy + 3).toFixed(1)}" text-anchor="end">${esc(fixedDigits ? fmtFixed(v, fixedDigits) : fmtCompact(v))}</text>`;
  }
  const labelIdx = points.length === 1 ? [0] : [0, Math.floor((points.length - 1) / 2), points.length - 1];
  let xLabels = '';
  const xFormat = (tmax - tmin) < 2 * 86400000 && (tmax > tmin) ? (p => fmtShortAxis(p.ended_at || p.date)) : (p => shortDate(p.date));
  [...new Set(labelIdx)].forEach((i, k, arr) => {
    const px = x(times[i]);
    const anchor = arr.length === 1 ? 'middle' : (k === 0 ? 'start' : (k === arr.length - 1 ? 'end' : 'middle'));
    xLabels += `<text class="axis-text" x="${px.toFixed(1)}" y="${H - 8}" text-anchor="${anchor}">${esc(xFormat(points[i]))}</text>`;
  });
  let area = '';
  if (points.length > 1) {
    const pts = points.map((p, i) => xy(p.value, i));
    area = `<polygon class="chart-area" points="${pts.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ')} ${(pad.l + pw).toFixed(1)},${(pad.t + ph).toFixed(1)} ${pad.l},${(pad.t + ph).toFixed(1)}"></polygon>`;
  }
  let rollingPath = '';
  if (opts.showRolling) {
    const segs = [];
    points.forEach((p, i) => { if (p.rolling !== null && p.rolling !== undefined) segs.push(`${x(times[i]).toFixed(1)},${y(p.rolling).toFixed(1)}`); });
    if (segs.length > 1) rollingPath = `<polyline class="chart-rolling" points="${segs.join(' ')}"></polyline>`;
    else if (segs.length === 1) { const [px, py] = segs[0].split(','); rollingPath = `<circle cx="${px}" cy="${py}" r="2.2" fill="var(--blue)"></circle>`; }
  }
  let pbLine = '';
  if (best !== null) {
    pbLine = `<line class="chart-pb" x1="${pad.l}" y1="${y(best).toFixed(1)}" x2="${W - pad.r}" y2="${y(best).toFixed(1)}"></line>`;
  }
  let dailyPath = '', dailyMarks = '';
  if (dailyBest.length) {
    // 每日最佳点都加紫色外圈：跨午夜时两天的点可能几乎同 x（例如 23:58 与次日 00:11），
    // 仅靠细虚线容易看不清连接到了哪几个点，外圈能把每个被选中的点标出来。
    const dailyCoords = dailyBest.map(p => {
      const t = Date.parse(p.ended_at || p.date);
      return [Number.isFinite(t) ? x(t) : pad.l, y(p.value)];
    });
    dailyMarks = dailyCoords.map(([px, py]) => `<circle class="chart-daily-mark" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="5.8"></circle>`).join('');
    if (dailyBest.length > 1) {
      dailyPath = `<polyline class="chart-daily" points="${dailyCoords.map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`).join(' ')}"></polyline>`;
    }
  }
  const dots = points.map((p, i) => {
    const [px, py] = xy(p.value, i);
    const special = p.is_best || p.is_worst;
    return `<circle class="chart-dot${p.is_best ? ' best' : (p.is_worst ? ' worst' : '')}" data-i="${i}" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${special ? 4.2 : 3}" tabindex="0" role="button" aria-label="${esc(fmtDateTime(p.ended_at))}"></circle>`;
  }).join('');

  container.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="${esc(opts.label || '趋势图')}">
      ${grid}${yLabels}${xLabels}
      <line x1="${pad.l}" y1="${pad.t + ph}" x2="${W - pad.r}" y2="${pad.t + ph}" stroke="var(--border)" stroke-width="1"></line>
      ${area}${pbLine}${rollingPath}
      ${points.length > 1 ? `<polyline class="chart-line" points="${rawPts}"></polyline>` : ''}
      ${dailyPath}
      ${dots}
      ${dailyMarks}
      <rect x="${pad.l}" y="${pad.t}" width="${pw}" height="${ph}" fill="transparent" data-hit="1"></rect>
    </svg>
    <div class="chart-tip"></div>`;

  const svg = $('svg', container), tip = $('.chart-tip', container);
  const width = W, height = H;
  function nearest(ev) {
    const rect = svg.getBoundingClientRect();
    // 按二维距离选点：同一时刻竖向叠着多局时（例如跨午夜），只比 x 会选到别的局。
    const scale = Math.min(rect.width / width, rect.height / height) || 1;
    const ox = (rect.width - width * scale) / 2, oy = (rect.height - height * scale) / 2;
    const vx = (ev.clientX - rect.left - ox) / scale, vy = (ev.clientY - rect.top - oy) / scale;
    let bestI = 0, bestD = Infinity;
    points.forEach((p, i) => {
      const dx = x(times[i]) - vx, dy = y(Number(p.value)) - vy;
      const d = dx * dx + dy * dy;
      if (d < bestD) { bestD = d; bestI = i; }
    });
    return bestI;
  }
  function showTip(i, ev) {
    const p = points[i];
    if (!p) return;
    const t = p.ended_at ? fmtDateTime(p.ended_at) : p.date;
    tip.innerHTML = `<div><span class="muted">${esc(t)}</span></div>
      <div><b>${esc(fmtMetricValue(p.value, opts.metric))} ${esc(opts.metric?.unit || '')}</b> <span class="muted">${esc(opts.metric?.label || '')}</span></div>
      ${p.rolling !== undefined ? `<div class="muted">近 5 局均值：${esc(fmtMetricValue(p.rolling, opts.metric))}</div>` : ''}
      ${dayBestByDate.has(p.date) ? `<div class="muted" style="color:var(--daily)">当日最佳：${esc(fmtMetricValue(dayBestByDate.get(p.date), opts.metric))}${Number(dayBestByDate.get(p.date)) === Number(p.value) ? '（本局）' : ''}</div>` : ''}
      ${p.accuracy !== null && p.accuracy !== undefined ? `<div class="muted">准确率：${esc(fmtMetricValue(p.accuracy, { decimals: 2 }))}%</div>` : ''}
      ${p.video ? '<div class="muted">有录像 · 点击打开这一局</div>' : '<div class="muted">点击打开这一局</div>'}`;
    tip.classList.add('show');
    const cr = container.getBoundingClientRect();
    let left = ev.clientX - cr.left + 14;
    let top = ev.clientY - cr.top - 12;
    const tw = tip.offsetWidth || 180;
    if (left + tw > container.clientWidth - 4) left = ev.clientX - cr.left - tw - 14;
    tip.style.left = Math.max(4, left) + 'px';
    tip.style.top = Math.max(4, top) + 'px';
  }
  svg.addEventListener('mousemove', ev => { showTip(nearest(ev), ev); });
  svg.addEventListener('mouseleave', () => tip.classList.remove('show'));
  svg.addEventListener('click', ev => { const p = points[nearest(ev)]; if (p?.round_id) openRound(p.round_id); });
  svg.addEventListener('keydown', ev => { if (ev.key === 'Enter') { const p = points[0]; if (p?.round_id) openRound(p.round_id); } });
}

function drawVolumeChart(container, days) {
  if (!container) return;
  if (!days || !days.length) { container.innerHTML = '<div class="empty-mini">暂无训练量数据</div>'; return; }
  const W = 680, H = 142, pad = { l: 30, r: 8, t: 10, b: 23 };
  const pw = W - pad.l - pad.r, ph = H - pad.t - pad.b;
  const max = Math.max(1, ...days.map(d => d.rounds));
  const bw = pw / days.length;
  let bars = '';
  days.forEach((d, i) => {
    const h = d.rounds ? Math.max(2, d.rounds / max * ph) : 0;
    const xx = pad.l + i * bw + Math.max(0.6, bw * 0.16);
    const ww = Math.max(0.7, bw * 0.68);
    bars += d.rounds
      ? `<rect class="bar-rect" x="${xx.toFixed(1)}" y="${(pad.t + ph - h).toFixed(1)}" width="${ww.toFixed(1)}" height="${h.toFixed(1)}" rx="1.2"><title>${esc(d.date)} · ${d.rounds} 局</title></rect>`
      : `<rect class="bar-empty" x="${xx.toFixed(1)}" y="${(pad.t + ph - 1).toFixed(1)}" width="${ww.toFixed(1)}" height="1"></rect>`;
  });
  const labels = [0, Math.floor((days.length - 1) / 2), days.length - 1].filter((v, i, a) => a.indexOf(v) === i).map(i =>
    `<text class="axis-text" x="${(pad.l + i * bw + bw / 2).toFixed(1)}" y="${H - 7}" text-anchor="middle">${esc(shortDate(days[i].date))}</text>`).join('');
  const grid = [0, .5, 1].map(k => {
    const yy = pad.t + ph * (1 - k);
    return `<line class="chart-grid" x1="${pad.l}" y1="${yy}" x2="${W - pad.r}" y2="${yy}"></line><text class="axis-text" x="${pad.l - 5}" y="${yy + 3}" text-anchor="end">${Math.round(max * k)}</text>`;
  }).join('');
  container.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="每日训练局数">${grid}${bars}${labels}</svg>`;
}

/* --------------------------------------------------------------- overview */

function statusFromRound(r) {
  return r.status === 'complete' ? '' : (r.status === 'pending' ? '<span class="tag-review">待确认</span>' : '<span class="tag-muted">缺分数</span>');
}

function recentRow(r) {
  const dt = dateTimeParts(r.ended_at);
  const [mm, dd] = dt.date.split('-').slice(1);
  const acc = r.metrics?.accuracy?.state === 'confirmed' ? r.metrics.accuracy.value : null;
  const tags = [];
  if (r.status === 'pending') tags.push('<span class="tag-review">待确认</span>');
  else if (r.status === 'incomplete') tags.push('<span class="tag-muted">缺分数</span>');
  if (r.pinned) tags.push('<span class="tag-muted tag-pin">已收藏</span>');
  if (r.is_best) tags.push('<span class="tag-muted tag-extreme">最高</span>');
  if (r.is_worst) tags.push('<span class="tag-muted tag-extreme tag-extreme-worst">最低</span>');
  if (!r.video_state || r.video_state === 'none') tags.push('<span class="tag-muted">无视频</span>');
  return `<li><div class="recent-row" data-round="${r.id}" tabindex="0" role="button">
    <div class="date-badge"><div class="d">${esc(dd)}</div><div class="m">${esc(mm)} 月</div></div>
    <div style="min-width:0"><div class="recent-title">${gameTag(r.game)}<span class="project">${esc(r.project_name)}</span></div>
      <div class="recent-sub">${esc(dt.time)} · ${esc(fmtDurationCompact(r.duration_ms))}${r.tags?.length ? ' · ' + r.tags.slice(0, 2).map(esc).join(' / ') : ''}</div></div>
    <div class="recent-num"><div class="v">${esc(fmtScore(r.score_value, r.game))}</div><div class="k">分数</div></div>
    <div class="recent-num"><div class="v">${acc !== null ? esc(fmtNum(acc, 1) + '%') : '—'}</div><div class="k">准确率</div></div>
    <div>${tags.join(' ')}</div>
  </div></li>`;
}

/* --------------------------------------------- 最近 AI 复盘（总览卡） */

const AI_REVIEW_KIND_LABEL = { single: '单局复盘', selected: '对比复盘', period: '周期复盘', auto: '自动复盘', coach: '教练对照' };

function aiReviewKindLabel(kind) { return AI_REVIEW_KIND_LABEL[kind] || 'AI 复盘'; }

function aiReviewContextText(r) {
  if (!r) return '';
  const name = r.project_name || '';
  const rounds = r.round_count ? `${r.round_count} 局` : '';
  if (r.kind === 'auto') {
    if (r.mode === 'all') return ['全部项目', rounds].filter(Boolean).join(' · ');
    return [name, rounds].filter(Boolean).join(' · ');
  }
  if (r.kind === 'single' || r.kind === 'coach') return name;
  return [name, rounds].filter(Boolean).join(' · ');
}

function aiReviewTarget(r) {
  if (!r) return null;
  if (r.kind === 'single') return { kind: 'single', id: Number(r.id), roundId: Number(r.round_id) || null };
  if (r.kind === 'coach') return { kind: 'coach', id: Number(r.id) };
  return { kind: 'group', id: Number(r.id), groupKind: r.kind };
}

function overviewAiCardHtml(data) {
  const latest = data?.latest || null;
  const active = data?.active || null;
  const shown = latest || active;
  const target = aiReviewTarget(shown);
  const attrs = target
    ? ` data-ai-review-kind="${esc(target.kind)}" data-ai-review-id="${target.id}" data-ai-round-id="${target.roundId || ''}" data-ai-group-kind="${esc(target.groupKind || '')}"`
    : '';
  if (!shown) {
    return `<div class="card stat-card stat-ai stat-ai-empty" id="ov-ai-report" role="button" tabindex="0" aria-label="AI 复盘报告：还没有报告，点击去 AI 复盘页生成"${attrs}>
      <div><div class="stat-label">AI 复盘报告</div><div class="ai-stat-empty">还没有 AI 复盘</div></div>
      <div class="stat-sub">点这里去生成第一份 →</div>
    </div>`;
  }
  const kind = aiReviewKindLabel(shown.kind);
  const ctx = aiReviewContextText(shown);
  const live = active && latest ? '新报告生成中' : '';
  const summary = latest ? String(latest.summary || '').trim() : '';
  const dt = dateTimeParts(shown.created_at || shown.finished_at);
  const meta = [live, kind, `${dt.date.slice(5)} ${dt.time}`.trim(), ctx, shown.stale ? '来源已变' : ''].filter(Boolean).join(' · ');
  return `<div class="card stat-card stat-ai" id="ov-ai-report" role="button" tabindex="0" aria-label="最近 AI 复盘报告：${esc(kind)}${ctx ? '，' + esc(ctx) : ''}，点击查看完整报告"${attrs}>
    <div><div class="stat-label ai-stat-label">AI 复盘报告<span class="ai-stat-go">查看 →</span></div>
      <div class="ai-stat-summary">${esc(summary || '正在复盘，稍后回来看结论…')}</div></div>
    <div class="stat-sub">${esc(meta)}</div>
  </div>`;
}

function openAiReport(target = null) {
  clearCoachTimers();
  state.coach.openReport = target || null;
  if (!target) { state.coach.tab = 'single'; state.coach.reviewId = null; }
  if (location.hash === '#coach') renderView();
  else location.hash = 'coach';
}

function scrollToReport(sel) {
  setTimeout(() => $(sel)?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 60);
}

/* 总览「今日目标」卡：只显示焦点目标的大概进度，点击/回车打开今日目标浮层查看与增删。 */
function overviewDailyGoalCardHtml(goals) {
  const list = (goals || []).filter(g => goalPeriod(g) === 'day');
  const done = list.filter(g => g.done).length;
  const focus = list.find(g => !g.done) || list[0];
  if (!focus) {
    return `<div class="card stat-card stat-goal stat-goal-empty" id="ov-daily-goal" data-open-goal="day" role="button" tabindex="0" aria-label="今日目标：还没有目标，点击添加今日目标">
      <div><div class="stat-label goal-stat-label">今日目标<span class="goal-stat-go">添加 →</span></div><div class="goal-stat-empty">还没有今日目标</div></div>
      <div class="stat-sub">点这里添加一个看得见的下一步</div>
    </div>`;
  }
  const pct = goalPct(focus);
  const { cur, tgt } = goalProgressTexts(focus);
  const more = list.length > 1 ? `另 ${list.length - 1} 个` : '';
  const aria = `今日目标，已达成 ${done}/${list.length}${more ? '，' + more : ''}，${focus.title} ${pct}%，点击查看或设置`;
  return `<div class="card stat-card stat-goal" id="ov-daily-goal" data-open-goal="day" role="button" tabindex="0" aria-label="${esc(aria)}">
    <div><div class="stat-label goal-stat-label">今日目标<span class="goal-stat-go">查看 →</span></div>
      <div class="goal-stat-focus"><span class="goal-stat-title">${esc(focus.title)}</span><b>${pct}%</b></div>
      <div class="progress ${focus.done ? 'good' : ''} goal-stat-progress"><i style="width:${pct}%"></i></div></div>
    <div class="stat-sub">已达成 ${done}/${list.length}${more ? ' · ' + more : ''} · ${esc(cur)} / ${esc(tgt)}</div>
  </div>`;
}

async function renderOverview() {
  const gameQ = state.game === 'all' ? '' : '?game=' + encodeURIComponent(state.game);
  const [ov, latestData, goalsData] = await Promise.all([
    api('/api/overview?_=1' + (state.game === 'all' ? '' : `&game=${encodeURIComponent(state.game)}`)),
    api('/api/ai/latest-report').catch(() => null),
    api('/api/goals' + gameQ).catch(() => null),
  ]);
  state.overview = ov;
  if (goalsData) {
    const today = goalsData.today || localToday();
    const week = localWeekBounds(today);
    state.training.goals = goalsData.goals || [];
    state.training.goalCtx = { today, weekStart: goalsData.week_start || week.start, weekEnd: goalsData.week_end || week.end };
  }
  formatCountStats(ov);
  const filtered = filteredProjects();
  if (!state.projectId || !filtered.some(p => p.id === state.projectId)) state.projectId = ov.default_project_id || filtered[0]?.id || null;
  let trend = null;
  if (state.projectId) {
    try { trend = await api(`/api/trend?project_id=${state.projectId}&metric=score&range=${state.overviewRange}`); } catch (e) { trend = null; }
  }
  const today = ov.today, week = ov.week, totals = ov.totals;
  const projectOptions = filtered.map(p => `<option value="${p.id}" ${p.id === state.projectId ? 'selected' : ''}>${esc(p.name)}</option>`).join('');
  const ranges = [['30r', '近 30 局'], ['30d', '30 天'], ['90d', '90 天'], ['1y', '一年'], ['all', '全部']];
  const heroBest = today.best
    ? `<div class="hero-best"><div class="trophy"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0V4zM7 6H4v2a3 3 0 0 0 3 3M17 6h3v2a3 3 0 0 1-3 3"/></svg></div>
        <div><div class="hero-best-label">今日最高分 · ${esc(today.best.project)}</div><div class="hero-best-value">${esc(fmtScore(today.best.value, today.best.game))} <span class="muted small" style="font-family:inherit;font-weight:400">分</span></div></div></div>`
    : `<div class="hero-best"><div class="trophy"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0V4zM7 6H4v2a3 3 0 0 0 3 3M17 6h3v2a3 3 0 0 1-3 3"/></svg></div>
        <div><div class="hero-best-label">今日最高分</div><div class="hero-best-value" style="font-size:12px;font-weight:400;color:var(--muted)">今天还没有可比较的分数</div></div></div>`;
  const projectRows = ov.projects.length ? ov.projects.map(p => {
    const best = fmtScore(p.best, p.game);
    const median = fmtScore(p.median, p.game);
    const width = p.best && p.median !== null && p.best > 0 ? Math.min(100, Math.max(3, p.median / p.best * 100)) : 0;
    return `<div class="project-item" data-project="${p.project_id}" tabindex="0" role="button">
      <div class="project-line">${gameTag(p.game)}<span class="project-name">${esc(p.project_name)}</span><span class="right">${p.rounds} 局</span></div>
      <div class="meter"><i style="width:${width.toFixed(1)}%"></i></div>
      <div class="project-foot"><span>最佳 <b class="num" style="color:var(--text)">${esc(best)}</b> · 中位 ${esc(median)}</span><span>${esc(fmtWeekday(p.last_played).slice(6))}</span></div>
    </div>`;
  }).join('') : '<div class="empty-mini">还没有训练记录，先点击右上角“扫描记录”。</div>';
  $('#view').innerHTML = `
    <div class="ov-top">
      <section class="card hero-card">
        <div class="hero-eyebrow"><span class="mini-dot"></span>今日训练 · ${esc(weekdayName(ov.date))} ${esc(ov.date.slice(5))}</div>
        <div class="hero-main"><div class="hero-number">${today.rounds}</div><div class="hero-unit">局</div></div>
        <div class="hero-note">${today.rounds ? `共 ${esc(fmtDuration(today.duration_ms))}${today.scored ? ` · ${today.scored} 局有有效成绩` : ''}` : '今天还没有开始训练。打完一局，这里会自动出现总结。'}</div>
        ${heroBest}
        <div class="mini-stats">
          <div class="mini-stat"><div class="label">本周训练</div><div class="value">${week.rounds} <span style="font:10px 'Microsoft YaHei UI';font-weight:400;color:var(--muted)">局</span></div></div>
          <div class="mini-stat"><div class="label">本周新纪录</div><div class="value good">${week.pbs}</div></div>
          <div class="mini-stat"><div class="label">待确认 · 缺分数</div><div class="value">${totals.pending}<span style="color:var(--faint);font-size:12px"> · </span>${totals.incomplete}</div></div>
        </div>
      </section>
      <section class="card chart-card">
        <div class="card-head" style="margin-bottom:8px">
          <div><h2>分数走势</h2><div class="card-sub">${trend ? `${esc(trend.project.name)} · ${esc(trend.project.game_label)}` : '还没有可用的项目'}</div></div>
          <div class="chart-controls">
            <select class="input" id="ov-project" aria-label="走势项目">${projectOptions || '<option>暂无项目</option>'}</select>
            <div class="seg" role="group" aria-label="走势范围">${ranges.map(([k, l]) => `<button type="button" data-range="${k}" class="${state.overviewRange === k ? 'active' : ''}">${l}</button>`).join('')}</div>
          </div>
        </div>
        <div class="chart-box" id="ov-chart"></div>
        <div class="chart-foot" id="ov-chart-foot"></div>
      </section>
    </div>
    <div class="stat-row">
      <div class="card stat-card"><div><div class="stat-label">今日局数</div><div class="stat-value">${today.rounds}<small>局</small></div></div><div class="stat-sub">本周 ${week.rounds} 局</div></div>
      <div class="card stat-card"><div><div class="stat-label">今日时长</div><div class="stat-value">${esc(fmtDurationCompact(today.duration_ms).replace(' ', ''))}</div></div><div class="stat-sub">累计 ${esc(fmtDurationCompact(totals.duration_ms))}</div></div>
      <div class="card stat-card"><div><div class="stat-label">本周新纪录</div><div class="stat-value good">${week.pbs}<small>次</small></div></div><div class="stat-sub">${esc(shortDate(week.start))} – ${esc(shortDate(week.end))}</div></div>
      <div class="card stat-card"><div><div class="stat-label">累计与项目</div><div class="stat-value">${totals.rounds}<small>局</small></div></div><div class="stat-sub">${totals.projects} 个训练项目</div></div>
      ${overviewDailyGoalCardHtml(goalsData?.goals || [])}
      ${overviewAiCardHtml(latestData)}
    </div>
    <div class="ov-bottom">
      <section class="card card-pad">
        <div class="card-head"><div><h2>最近对局</h2><div class="card-sub">最近完成 ${ov.recent.length} 局</div></div><a href="#records" class="text-link">查看全部 →</a></div>
        ${ov.recent.length ? `<ul class="recent-list">${ov.recent.map(recentRow).join('')}</ul>` : "<div class=\"empty-state\"><strong>还没有记录</strong>打开 Aimlabs 或 KovaaK's 完成一局，或在设置里指定数据目录后重新扫描。</div>"}
      </section>
      <section class="card card-pad">
        <div class="card-head"><div><h2>项目表现</h2><div class="card-sub">按最近练习排序</div></div><a href="#trends" class="text-link">趋势 →</a></div>
        <div class="project-list">${projectRows}</div>
      </section>
    </div>`;

  // chart
  const chartEl = $('#ov-chart');
  if (trend && trend.points.length) {
    drawLineChart(chartEl, trend.points, { metric: trend.metric, best: trend.best, dailyBest: trend.daily_best || [], showRolling: true, height: 205, label: `${trend.project.name} 的${trend.metric.label}走势` });
    const p0 = trend.points[0], pn = trend.points[trend.points.length - 1];
    $('#ov-chart-foot').innerHTML = `<span>${esc(p0.date)}</span><span class="chart-legend"><span class="legend-line"></span> 每局 <span style="margin-left:8px" class="legend-dash"></span> 近 5 局均值${trend.best !== null ? ' <span style="margin-left:8px;color:var(--good)">┄ 个人最佳</span>' : ''}${(trend.daily_best || []).length ? ' <span style="margin-left:8px;color:var(--daily)">┄ 每日最佳</span>' : ''}</span><span>${esc(pn.date)}</span>`;
  } else {
    chartEl.innerHTML = `<div class="chart-empty"><strong>还没有可画的分数曲线</strong><span>${state.projectId ? '这个项目还没有确认的分数。完成一局并核对结算后，这里会开始形成曲线。' : '先在记录页选择或完成一局训练。'}</span></div>`;
    $('#ov-chart-foot').innerHTML = '';
  }
  $('#ov-project')?.addEventListener('change', e => { state.projectId = Number(e.target.value); renderOverview(); });
  $$('[data-range]', $('.ov-top')).forEach(btn => btn.addEventListener('click', () => {
    state.overviewRange = btn.dataset.range;
    localStorage.setItem('aimlog.overviewRange', state.overviewRange);
    renderOverview();
  }));
  $$('#view [data-round]').forEach(el => bindRoundTrigger(el));
  $$('#view .project-item').forEach(el => {
    el.addEventListener('click', () => openProjectTrend(Number(el.dataset.project)));
    el.addEventListener('keydown', e => { if (e.key === 'Enter') openProjectTrend(Number(el.dataset.project)); });
  });
  const aiCard = $('#ov-ai-report');
  if (aiCard) {
    const open = () => {
      if (!aiCard.dataset.aiReviewKind) { openAiReport(null); return; }
      const kind = aiCard.dataset.aiReviewKind;
      const id = Number(aiCard.dataset.aiReviewId);
      const roundId = Number(aiCard.dataset.aiRoundId) || null;
      let target = null;
      if (kind === 'single') target = { kind: 'single', id, roundId };
      else if (kind === 'coach') target = { kind: 'coach', id };
      else target = { kind: 'group', id, groupKind: aiCard.dataset.aiGroupKind || 'auto' };
      openAiReport(target);
    };
    aiCard.addEventListener('click', open);
    aiCard.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
  }
  const goalCard = $('#ov-daily-goal');
  if (goalCard) {
    const open = () => openGoalModal('day');
    goalCard.addEventListener('click', open);
    goalCard.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
  }
  setNavCount(totals.pending + totals.incomplete);
}

function bindRoundTrigger(el) {
  el.addEventListener('click', () => openRound(Number(el.dataset.round)));
  el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openRound(Number(el.dataset.round)); } });
}
function openProjectTrend(projectId) {
  state.trend.projectId = projectId;
  state.trend.metric = 'score';
  location.hash = '#trends';
}

/* ---------------------------------------------------------------- records */

async function renderRecords() {
  const f = state.records;
  const filtered = filteredProjects();
  if (f.projectId && !filtered.some(p => p.id === Number(f.projectId))) f.projectId = '';
  const qs = new URLSearchParams();
  qs.set('limit', '500');
  if (state.game !== 'all') qs.set('game', state.game);
  if (f.status !== 'all') qs.set('status', f.status);
  if (f.projectId) qs.set('project_id', f.projectId);
  if (f.q) qs.set('q', f.q);
  if (f.favorite) qs.set('favorite', '1');
  const data = await api('/api/rounds?' + qs.toString());
  const rounds = data.rounds;
  f.current = rounds;
  const selected = new Set(f.selected || []);
  const projectOpts = filtered.map(p => `<option value="${p.id}" ${Number(f.projectId) === p.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('');
  const exportQs = new URLSearchParams();
  if (state.game !== 'all') exportQs.set('game', state.game);
  if (f.projectId) exportQs.set('project_id', f.projectId);
  const exportHref = '/api/export/rounds.csv' + (exportQs.toString() ? '?' + exportQs.toString() : '');
  const rows = rounds.map(r => {
    const dt = dateTimeParts(r.ended_at);
    const acc = r.metrics?.accuracy?.state === 'confirmed' ? r.metrics.accuracy.value : null;
    const fav = Boolean(r.favorite ?? r.pinned);
    return `<div class="records-row" data-round="${r.id}" tabindex="0">
      <div data-row-control><input type="checkbox" class="row-check" data-select-round="${r.id}" aria-label="选择对局 ${esc(r.project_name)}" ${selected.has(Number(r.id)) ? 'checked' : ''}></div>
      <div class="records-time"><b>${esc(dt.date.slice(5))} ${esc(dt.time)}</b><span>${esc(weekdayName(dt.date))} · ${esc(fmtDurationCompact(r.duration_ms))}</span></div>
      <div class="records-project"><div class="title">${gameTag(r.game)} ${esc(r.project_name)}</div><div class="meta">${r.status === 'pending' ? '<span class="tag-review">待确认</span>' : r.status === 'incomplete' ? '<span class="tag-muted">缺分数</span>' : '<span class="muted">已完成</span>'}${r.tags?.slice(0, 3).map(t => `<span class="tag-muted">${esc(t)}</span>`).join('')}${r.video_state === 'available' ? '<span class="muted small">有视频</span>' : ''}</div></div>
      <div><div class="cell-value">${esc(fmtScore(r.score_value, r.game))}</div><div class="cell-label">分数</div></div>
      <div><div class="cell-value">${acc !== null ? esc(fmtNum(acc, 1) + '%') : '—'}</div><div class="cell-label">准确率</div></div>
      <div>${r.status === 'complete' ? '<span class="muted small">已确认</span>' : r.status === 'pending' ? '<span class="tag-review">待确认</span>' : '<span class="tag-muted">缺分数</span>'}</div>
      <div>${keepReasonTags(r, true) || '<span class="muted small">—</span>'}</div>
      <div data-row-control><button type="button" class="star-btn ${fav ? 'active' : ''}" data-star-round="${r.id}" aria-pressed="${fav}" aria-label="${fav ? '取消收藏' : '收藏这一局'}" title="${fav ? '取消收藏' : '收藏并保护录像，不自动清理'}"><svg width="18" height="18" viewBox="0 0 24 24" fill="${fav ? 'currentColor' : 'none'}" stroke="currentColor" stroke-width="1.6"><path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9L12 3z"/></svg></button></div>
      <div class="row-chevron"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="m9 6 6 6-6 6"/></svg></div>
    </div>`;
  }).join('');
  $('#view').innerHTML = `
    <div class="card card-pad">
      <div class="toolbar">
        <div class="filters">
          <div class="seg" role="group" aria-label="确认状态">
            ${[['all', '全部'], ['pending', '待确认'], ['incomplete', '缺分数']].map(([k, l]) => `<button type="button" data-rstatus="${k}" class="${f.status === k ? 'active' : ''}">${l}</button>`).join('')}
          </div>
          <button type="button" class="btn small ${f.favorite ? 'primary' : ''}" id="rec-fav" aria-pressed="${f.favorite}">★ 只看收藏</button>
          <select id="rec-project" class="input" aria-label="按项目筛选"><option value="">全部项目</option>${projectOpts}</select>
          <div class="search-wrap"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/></svg><input id="rec-search" class="input" type="search" placeholder="搜索项目或备注" value="${esc(f.q)}"></div>
        </div>
        <div class="filters">
          <button type="button" class="btn small primary" id="records-batch-btn" disabled>AI 对比所选（0）</button>
          <a class="btn small" href="${exportHref}" title="下载当前筛选结果的 CSV">导出 CSV</a>
          <a class="btn small" href="/api/export/backup.zip" title="下载数据库和明细的完整备份">完整备份</a>
        </div>
      </div>
    </div>
    <section class="card records-card">
      <div class="records-head"><span><input type="checkbox" id="records-select-all" aria-label="全选当前列表"></span><span>时间</span><span>项目</span><span>分数</span><span>准确率</span><span>状态</span><span>标记</span><span>收藏</span><span></span></div>
      ${rows || '<div class="empty-state" style="margin:18px 0"><strong>没有符合条件的对局</strong>可以调整筛选，或点击右上角“扫描记录”重新读取本地文件。</div>'}
      <div class="records-foot"><span>显示 ${rounds.length} 局${data.total !== rounds.length ? `（共匹配 ${data.total}）` : ''} · <b id="records-batch-count">已选 ${selected.size} 局</b></span><span>待确认 ${data.status_counts.pending} · 缺分数 ${data.status_counts.incomplete}</span></div>
    </section>`;
  $$('[data-rstatus]').forEach(btn => btn.addEventListener('click', () => { f.status = btn.dataset.rstatus; renderRecords(); }));
  $('#rec-fav').addEventListener('click', () => { f.favorite = !f.favorite; renderRecords(); });
  $('#rec-project').addEventListener('change', e => { f.projectId = e.target.value; renderRecords(); });
  let searchTimer = null;
  $('#rec-search').addEventListener('input', e => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { f.q = e.target.value.trim(); if (document.activeElement === e.target) { renderRecords(); } }, 450);
  });
  $('#rec-search').addEventListener('keydown', e => { if (e.key === 'Enter') { f.q = e.target.value.trim(); renderRecords(); } });
  $$('#view [data-round]').forEach(row => {
    row.addEventListener('click', e => { if (!e.target.closest('[data-row-control]')) openRound(Number(row.dataset.round)); });
    row.addEventListener('keydown', e => {
      if ((e.key === 'Enter' || e.key === ' ') && e.target === row) { e.preventDefault(); openRound(Number(row.dataset.round)); }
    });
  });
  $$('[data-star-round]').forEach(btn => btn.addEventListener('click', async e => {
    e.stopPropagation();
    const rid = Number(btn.dataset.starRound), r = f.current.find(x => Number(x.id) === rid);
    if (!r) return;
    const value = !Boolean(r.favorite ?? r.pinned);
    btn.disabled = true;
    try {
      const res = await api(`/api/rounds/${rid}/favorite`, { method: 'POST', body: { value } });
      r.pinned = res.round.pinned; r.favorite = Boolean(res.round.favorite ?? res.round.pinned);
      const now = Boolean(r.favorite);
      btn.classList.toggle('active', now);
      btn.setAttribute('aria-pressed', String(now));
      btn.setAttribute('aria-label', now ? '取消收藏' : '收藏这一局');
      btn.title = now ? '取消收藏' : '收藏并保护录像，不自动清理';
      btn.querySelector('svg')?.setAttribute('fill', now ? 'currentColor' : 'none');
      toast(now ? '已收藏；这局录像不会自动清理' : '已取消收藏；仍按保留方式处理');
    } catch (err) { toast(err.message, 'error'); }
    btn.disabled = false;
  }));
  $$('[data-select-round]').forEach(cb => cb.addEventListener('change', () => {
    const rid = Number(cb.dataset.selectRound);
    const set = new Set(f.selected || []);
    if (cb.checked) set.add(rid); else set.delete(rid);
    f.selected = Array.from(set);
    updateRecordSelectionUI();
  }));
  $('#records-select-all')?.addEventListener('change', e => {
    const set = new Set(f.selected || []);
    $$('[data-select-round]').forEach(cb => {
      cb.checked = e.target.checked;
      if (cb.checked) set.add(Number(cb.dataset.selectRound)); else set.delete(Number(cb.dataset.selectRound));
    });
    f.selected = Array.from(set);
    updateRecordSelectionUI();
  });
  $('#records-batch-btn')?.addEventListener('click', openBatchReviewModal);
  updateRecordSelectionUI();
  setNavCount(data.status_counts.pending + data.status_counts.incomplete);
}

function updateRecordSelectionUI() {
  const f = state.records;
  const selected = new Set(f.selected || []), total = selected.size;
  const cbs = $$('[data-select-round]');
  const visible = cbs.length ? cbs.filter(cb => cb.checked).length : 0;
  const all = $('#records-select-all');
  if (all) { all.checked = cbs.length > 0 && visible === cbs.length; all.indeterminate = visible > 0 && visible < cbs.length; }
  const count = $('#records-batch-count');
  if (count) count.textContent = `已选 ${total} 局${total > visible ? `（${total - visible} 局不在当前筛选结果中）` : ''}`;
  const btn = $('#records-batch-btn');
  if (btn) { btn.disabled = total === 0 || total > 20; btn.textContent = `AI 对比所选（${total}）${total > 20 ? ' · 最多 20 局' : ''}`; }
}

/* ----------------------------------------------------------------- trends */

async function renderTrends() {
  const ps = filteredProjects();
  if (!ps.length) { $('#view').innerHTML = '<div class="empty-state"><strong>还没有训练项目</strong>请先扫描本地记录。</div>'; return; }
  if (!state.trend.projectId || !ps.some(p => p.id === state.trend.projectId)) {
    state.trend.projectId = (state.projectId && ps.some(p => p.id === state.projectId)) ? state.projectId : ps[0].id;
    state.trend.metric = 'score';
  }
  let data = await api(`/api/trend?project_id=${state.trend.projectId}&metric=${encodeURIComponent(state.trend.metric)}&range=${state.trend.range}`);
  if (!data.available_metrics.some(m => m.key === state.trend.metric) && state.trend.metric !== 'score') {
    state.trend.metric = 'score';
    data = await api(`/api/trend?project_id=${state.trend.projectId}&metric=score&range=${state.trend.range}`);
  }
  const volQs = new URLSearchParams({ days: '30' });
  if (state.game !== 'all') volQs.set('game', state.game);
  const volume = await api('/api/volume?' + volQs.toString());
  const projectOpts = ps.map(p => `<option value="${p.id}" ${p.id === state.trend.projectId ? 'selected' : ''}>${esc(p.name)}${state.game === 'all' ? ` · ${GAME_LABEL[p.game]}` : ''}</option>`).join('');
  const metricOpts = data.available_metrics.map(m => `<option value="${esc(m.key)}" ${m.key === state.trend.metric ? 'selected' : ''}>${esc(m.label)}${m.unit ? `（${esc(m.unit)}）` : ''}${m.n ? ` · ${m.n} 局` : ''}</option>`).join('');
  const ranges = [['30r', '近 30 局'], ['30d', '30 天'], ['90d', '90 天'], ['1y', '一年'], ['all', '全部']];
  const pts = data.points;
  const vals = pts.map(p => Number(p.value)).sort((a, b) => a - b);
  const median = vals.length ? (vals.length % 2 ? vals[Math.floor(vals.length / 2)] : (vals[vals.length / 2 - 1] + vals[vals.length / 2]) / 2) : null;
  const latest = pts.length ? pts[pts.length - 1] : null;
  const ma = pts.length ? [...pts].reverse().find(p => p.rolling !== undefined)?.rolling : null;
  const volTotal = volume.points.reduce((s, p) => s + p.rounds, 0);
  const volMinutes = volume.points.reduce((s, p) => s + (p.duration_ms || 0), 0) / 60000;
  const metricRows = data.available_metrics.map(m => `<div class="project-item" data-choose-metric="${esc(m.key)}" role="button" tabindex="0"><div class="project-line"><span class="project-name">${esc(m.label)}</span><span class="right"><b>${m.n}</b> 局</span></div><div class="project-foot"><span>单位：${esc(m.unit || '无')}</span><span>${m.direction === 'lower' ? '越低越好' : (m.direction === 'neutral' ? '看数量' : '越高越好')}</span></div></div>`).join('');
  $('#view').innerHTML = `
    <section class="card">
      <div class="trend-head">
        <div class="trend-selectors">
          <div class="field"><label for="tr-project">项目</label><select class="input" id="tr-project">${projectOpts}</select></div>
          <div class="field"><label for="tr-metric">指标</label><select class="input" id="tr-metric">${metricOpts || '<option value="score">分数（0 局）</option>'}</select></div>
        </div>
        <div class="seg" role="group" aria-label="时间范围">${ranges.map(([k, l]) => `<button type="button" data-trr="${k}" class="${state.trend.range === k ? 'active' : ''}">${l}</button>`).join('')}</div>
      </div>
      <div class="trend-main">
        <div class="trend-summary">
          <div class="trend-stat"><div class="k">最近一次 · ${latest ? esc(latest.date) : '暂无'}</div><div class="v">${latest ? esc(withUnit(fmtMetricValue(latest.value, data.metric), data.metric)) : '—'}</div></div>
          <div class="trend-stat"><div class="k">区间中位数</div><div class="v">${median !== null ? esc(withUnit(fmtMetricValue(median, data.metric), data.metric)) : '—'}</div></div>
          <div class="trend-stat"><div class="k">近 5 局均值</div><div class="v" style="color:var(--blue)">${ma !== null && ma !== undefined ? esc(withUnit(fmtMetricValue(ma, data.metric), data.metric)) : '—'}</div></div>
          <div class="trend-stat"><div class="k">个人最佳</div><div class="v" style="color:var(--good)">${data.best !== null ? esc(withUnit(fmtMetricValue(data.best, data.metric), data.metric)) : '—'}</div></div>
          <div class="trend-stat"><div class="k">有效样本</div><div class="v">${pts.length} <span style="font:11px 'Microsoft YaHei UI';color:var(--faint);font-weight:400">局</span></div></div>
        </div>
        <div class="chart-box" id="tr-chart" style="min-height:330px"></div>
        <div class="chart-foot" id="tr-chart-foot"></div>
      </div>
    </section>
    <div class="two-col">
      <section class="card card-pad">
        <div class="card-head"><div><h2>训练量 · 近 30 天</h2><div class="card-sub">${fmtDuration(volMinutes * 60000)} · ${volTotal} 局 · 只反映练了多少，不代表分数</div></div><a href="#training" class="text-link">日历 →</a></div>
        <div class="vol-chart" id="vol-chart"></div>
      </section>
      <section class="card card-pad">
        <div class="card-head"><div><h2>这个项目的指标</h2><div class="card-sub">点击切换右上角的曲线指标</div></div></div>
        <div class="project-list">${metricRows || '<div class="empty-mini">还没有已确认的指标</div>'}</div>
      </section>
    </div>`;
  if (pts.length) {
    drawLineChart($('#tr-chart'), pts, { metric: data.metric, best: data.best, dailyBest: data.daily_best || [], showRolling: true, height: 315, label: `${data.project.name} 的${data.metric.label}走势` });
    $('#tr-chart-foot').innerHTML = `<span>${esc(pts[0].date)}</span><span class="chart-legend"><span class="legend-line"></span> 每局 <span style="margin-left:8px" class="legend-dash"></span> 近 5 局均值${data.best !== null ? ' <span style="margin-left:8px;color:var(--good)">┄ 个人最佳</span>' : ''}${(data.daily_best || []).length ? ' <span style="margin-left:8px;color:var(--daily)">┄ 每日最佳</span>' : ''}</span><span>${esc(pts[pts.length - 1].date)}</span>`;
  } else {
    $('#tr-chart').innerHTML = `<div class="chart-empty"><strong>这个指标还没有可以画的数据</strong><span>${data.metric.key === 'score' ? 'KovaaK\'s 的分数会从本地 Stats CSV 自动读取；缺失时可在记录详情手动补录。也可以先选择准确率等本地 CSV 已有的指标。' : '完成一局并确认这个指标后，曲线才会开始生长。'}</span></div>`;
    $('#tr-chart-foot').innerHTML = '';
  }
  drawVolumeChart($('#vol-chart'), volume.points);
  $('#tr-project').addEventListener('change', e => { state.trend.projectId = Number(e.target.value); state.trend.metric = 'score'; renderTrends(); });
  $('#tr-metric').addEventListener('change', e => { state.trend.metric = e.target.value; renderTrends(); });
  $$('[data-trr]').forEach(b => b.addEventListener('click', () => { state.trend.range = b.dataset.trr; renderTrends(); }));
  $$('[data-choose-metric]').forEach(el => {
    el.addEventListener('click', () => { state.trend.metric = el.dataset.chooseMetric; renderTrends(); });
    el.addEventListener('keydown', e => { if (e.key === 'Enter') { state.trend.metric = el.dataset.chooseMetric; renderTrends(); } });
  });
}

/* ---------------------------------------------------------------- summary */

function shiftAnchor(kind, iso, delta) {
  const d = parseLocalDate(iso);
  if (kind === 'day') d.setDate(d.getDate() + delta);
  else if (kind === 'week') d.setDate(d.getDate() + delta * 7);
  else if (kind === 'month') {
    const day = d.getDate();
    d.setDate(1); d.setMonth(d.getMonth() + delta); d.setDate(Math.min(day, 28));
  } else if (kind === 'year') { const day = d.getDate(); d.setDate(1); d.setFullYear(d.getFullYear() + delta); d.setDate(Math.min(day, 28)); }
  return isoDate(d);
}
function periodRangeLabel(kind, start, end) {
  if (kind === 'day') return `${start.replace(/-/g, '.')} ${weekdayName(start)}`;
  if (kind === 'week') return `${start.replace(/-/g, '.')} – ${end.slice(5).replace(/-/g, '.')}`;
  if (kind === 'month') return `${start.slice(0, 4)} 年 ${Number(start.slice(5, 7))} 月`;
  return `${start.slice(0, 4)} 年`;
}

async function renderSummary() {
  if (!state.summary.anchor) state.summary.anchor = localToday();
  let s;
  try {
    s = await api(`/api/summary?period=${state.summary.period}&anchor=${state.summary.anchor}${state.game === 'all' ? '' : '&game=' + state.game}`);
  } catch (e) {
    state.summary.anchor = localToday();
    s = await api(`/api/summary?period=${state.summary.period}&anchor=${state.summary.anchor}${state.game === 'all' ? '' : '&game=' + state.game}`);
  }
  const p = s.period, c = s.current, word = PERIOD_LABEL[p] || p;
  const delta = c.rounds_delta, prevText = c.prev_rounds ? `较上一${word}${delta >= 0 ? '多' : '少'} ${Math.abs(delta)} 局` : '上一周期没有可比较的记录';
  let copy = `这一${word}完成了 <b class="num">${c.rounds}</b> 局，累计 <b class="num">${esc(fmtDuration(c.duration_ms))}</b>${c.active_days ? `，有 <b class="num">${c.active_days}</b> 天在训练` : ''}。${prevText}。`;
  if (c.new_pbs) copy += `刷新了 <b class="num" style="color:var(--good)">${c.new_pbs}</b> 次个人最佳。`;
  if (c.scored < c.rounds) copy += `其中 ${c.rounds - c.scored} 局还没有可比较的分数，已和有效成绩分开统计。`;
  if (!c.rounds) copy = `这一${word}还没有训练记录。${state.game !== 'all' ? '切换到“全部游戏”能看到其他记录，或' : ''}完成一局后回来看看。`;
  const pbList = s.pbs.length ? s.pbs.map(x => `<div class="pb-item"><span class="pb-mark">↑</span><div class="pb-proj"><span class="muted">${esc(shortDate(x.date))} · </span>${esc(x.project_name)}</div><span class="pb-score">${esc(fmtScore(x.score, x.game))}</span></div>`).join('') : '<div class="empty-mini">这一周期还没有新的个人最佳。<br>持续记录，突破会在这里留下标记。</div>';
  const projectRows = s.projects.length ? s.projects.map(x => {
    const deltaCls = x.delta_pct === null ? 'muted' : (x.delta_pct >= 0 ? 'delta-pos' : 'delta-neg');
    return `<tr class="clickable" data-project="${x.project_id}"><td><div style="display:flex;align-items:center;gap:7px">${gameTag(x.game)}<span>${esc(x.project_name)}</span></div></td>
      <td class="num">${x.rounds}</td><td class="num">${esc(fmtDurationCompact(x.duration_ms))}</td>
      <td class="num">${esc(fmtScore(x.median, x.game))}</td><td class="num">${esc(fmtScore(x.best, x.game))}</td>
      <td class="num">${x.accuracy_median !== null ? esc(fmtNum(x.accuracy_median, 1) + '%') : '—'}</td>
      <td class="num ${deltaCls}">${x.delta_pct === null ? '—' : esc(pctText(x.delta_pct))}${x.prev_rounds ? `<div class="sub">上期 ${x.prev_rounds} 局</div>` : ''}</td></tr>`;
  }).join('') : '';
  const roundRows = s.rounds.slice(0, 12);
  $('#view').innerHTML = `
    <div class="card card-pad">
      <div class="summary-nav">
        <div class="seg" role="group" aria-label="总结周期">${['day', 'week', 'month', 'year'].map(k => `<button type="button" data-speriod="${k}" class="${p === k ? 'active' : ''}">${PERIOD_LABEL[k]}</button>`).join('')}</div>
        <div class="summary-range">
          <button type="button" class="btn small" id="sum-prev" aria-label="上一个周期">‹</button>
          <div class="label">${esc(periodRangeLabel(p, s.start, s.end))}</div>
          <button type="button" class="btn small" id="sum-next" aria-label="下一个周期" ${state.summary.anchor >= localToday() ? 'disabled' : ''}>›</button>
          <button type="button" class="btn small ghost" id="sum-today">回到今天</button>
        </div>
      </div>
    </div>
    <div class="stat-row four">
      <div class="card stat-card"><div><div class="stat-label">完成局数</div><div class="stat-value">${c.rounds}<small>局</small></div></div><div class="stat-sub">${c.prev_rounds ? `上期 ${c.prev_rounds} 局` : '第一次记录'}</div></div>
      <div class="card stat-card"><div><div class="stat-label">训练时长</div><div class="stat-value">${esc(fmtDurationCompact(c.duration_ms).replace(' ', ''))}</div></div><div class="stat-sub">按游戏给出的时长统计</div></div>
      <div class="card stat-card"><div><div class="stat-label">有训练的天数</div><div class="stat-value">${c.active_days}<small>天</small></div></div><div class="stat-sub">${esc(shortDate(s.start))} – ${esc(shortDate(s.end))}</div></div>
      <div class="card stat-card"><div><div class="stat-label">新个人最佳</div><div class="stat-value good">${c.new_pbs}<small>次</small></div></div><div class="stat-sub">${c.pending ? `另有 ${c.pending} 局待确认` : '只统计已确认分数'}</div></div>
    </div>
    <div class="summary-highlight">
      <section class="card summary-copy"><h2>这一${word}，你留下了什么</h2><p>${copy}</p><div class="glance"><span>有效成绩<b>${c.scored}</b></span><span>待确认<b>${c.pending}</b></span><span>缺分数<b>${c.incomplete}</b></span></div></section>
      <section class="card"><div class="card-head" style="padding:15px 16px 0;margin-bottom:0"><h2>新纪录</h2><span class="card-sub">${c.new_pbs ? c.new_pbs + ' 次' : ''}</span></div><div class="pb-list">${pbList}</div></section>
    </div>
    <section class="card card-pad">
      <div class="card-head"><div><h2>各项目的小结</h2><div class="card-sub">只有分数可比的项目才放在一起；不同项目不相加，也不互相排名</div></div></div>
      ${projectRows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>项目</th><th class="num">局数</th><th class="num">时长</th><th class="num">分数中位数</th><th class="num">最高分</th><th class="num">准确率中位数</th><th class="num">较上期中位数</th></tr></thead><tbody>${projectRows}</tbody></table></div>` : '<div class="empty-box">这个周期还没有项目数据</div>'}
    </section>
    ${roundRows.length ? `<section class="card card-pad"><div class="card-head"><div><h2>这个周期的对局</h2><div class="card-sub">最新的 ${roundRows.length} 局 · 点击可看录像与结算</div></div></div><ul class="recent-list">${roundRows.map(recentRow).join('')}</ul></section>` : ''}`;
  $$('[data-speriod]').forEach(b => b.addEventListener('click', () => { state.summary.period = b.dataset.speriod; state.summary.anchor = localToday(); renderSummary(); }));
  $('#sum-prev').addEventListener('click', () => { state.summary.anchor = shiftAnchor(p, state.summary.anchor, -1); renderSummary(); });
  $('#sum-next').addEventListener('click', () => { const next = shiftAnchor(p, state.summary.anchor, 1); if (next <= localToday()) { state.summary.anchor = next; renderSummary(); } });
  $('#sum-today').addEventListener('click', () => { state.summary.anchor = localToday(); renderSummary(); });
  $$('#view [data-round]').forEach(bindRoundTrigger);
  $$('#view tr[data-project]').forEach(tr => tr.addEventListener('click', () => { state.trend.projectId = Number(tr.dataset.project); state.trend.metric = 'score'; location.hash = '#trends'; }));
}

/* --------------------------------------------------------------- training */

function heatLevel(count) {
  if (!count) return 0;
  if (count === 1) return 1;
  if (count <= 3) return 2;
  if (count <= 5) return 3;
  return 4;
}
function buildHeatmap(days) {
  const slice = days.slice(-182);
  if (!slice.length) return '';
  const first = parseLocalDate(slice[0].date);
  const offset = (first.getDay() + 6) % 7; // Monday = 0
  const cells = [];
  for (let i = 0; i < offset; i++) cells.push('<div class="heat-cell" style="opacity:0"></div>');
  for (const d of slice) {
    const lv = heatLevel(d.rounds);
    cells.push(`<div class="heat-cell${lv ? ' l' + lv : ''}${d.date === localToday() ? ' today' : ''}" title="${esc(d.date)} · ${d.rounds} 局 · ${esc(fmtDurationCompact(d.duration_ms))}"></div>`);
  }
  while (cells.length % 7 !== 0) cells.push('<div class="heat-cell" style="opacity:0"></div>');
  return `<div class="heatmap" role="img" aria-label="近半年每日训练热力图">${cells.join('')}</div>`;
}
const GOAL_KIND_OPTIONS = {
  week: [
    ['weekly_count', '每周局数'],
    ['weekly_minutes', '每周分钟'],
    ['weekly_avg_score', '项目平均分'],
    ['project_score', '项目最高分'],
    ['project_metric', '项目指标'],
  ],
  day: [
    ['daily_count', '今日局数'],
    ['daily_minutes', '今日分钟'],
    ['daily_avg_score', '项目平均分'],
    ['daily_score', '项目最高分'],
    ['daily_avg_accuracy', '项目平均命中率'],
    ['daily_accuracy', '项目最高命中率'],
    ['daily_metric', '项目指标'],
  ],
};
const GOAL_KIND_LABEL = Object.fromEntries(Object.values(GOAL_KIND_OPTIONS).flat());
const GOAL_METRIC_OPTIONS = [['score', '分数'], ['accuracy', '准确率'], ['kills', '击杀'], ['avg_kill_time', '平均击杀时间']];
const GOAL_METRIC_META = {
  score: { label: '分数', unit: '分', direction: 'higher' },
  accuracy: { label: '准确率', unit: '%', direction: 'higher' },
  kills: { label: '击杀', unit: '', direction: 'higher' },
  avg_kill_time: { label: '平均击杀时间', unit: '秒', direction: 'lower' },
};
const GOAL_PROJECT_KINDS = new Set(['project_score', 'weekly_avg_score', 'project_metric', 'daily_score', 'daily_avg_score', 'daily_metric', 'daily_accuracy', 'daily_avg_accuracy']);
const GOAL_METRIC_KINDS = new Set(['project_metric', 'daily_metric']);
const GOAL_AVG_KINDS = new Set(['weekly_avg_score', 'daily_avg_score']);
const GOAL_ACCURACY_KINDS = new Set(['daily_accuracy', 'daily_avg_accuracy']);
const GOAL_SCORE_KINDS = new Set(['project_score', 'weekly_avg_score', 'daily_score', 'daily_avg_score']);

function goalKindLabel(k) { return GOAL_KIND_LABEL[k] || k; }
function goalPeriod(g) { return g.period === 'day' || String(g.kind || '').startsWith('daily_') ? 'day' : 'week'; }
function goalIsScore(g) { return GOAL_SCORE_KINDS.has(g.kind) || (GOAL_METRIC_KINDS.has(g.kind) && (g.metric_key || 'score') === 'score'); }
function goalKindInfo(kind) {
  return { requiresProject: GOAL_PROJECT_KINDS.has(kind), usesMetric: GOAL_METRIC_KINDS.has(kind), isAvg: GOAL_AVG_KINDS.has(kind) || kind === 'daily_avg_accuracy' };
}
function goalValueText(g, value, precise = false) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—';
  if (GOAL_ACCURACY_KINDS.has(g.kind)) return fmtNum(value, precise ? 3 : 1);
  if (goalIsScore(g)) {
    if (precise) return fmtNum(value, 3);
    if (GOAL_AVG_KINDS.has(g.kind)) return fmtFixed(value, 2);
    return fmtScore(value, g.game);
  }
  const key = g.metric_key || 'score';
  if (GOAL_METRIC_KINDS.has(g.kind)) {
    if (key === 'accuracy') return fmtNum(value, 1);
    if (key === 'avg_kill_time') return fmtNum(value, 2);
    return fmtNum(value, Number.isInteger(Number(value)) ? 0 : 1);
  }
  if (g.unit === '分钟') return fmtNum(value, 1);
  return fmtNum(value, Number.isInteger(Number(value)) ? 0 : 1);
}
function goalAmountText(g, value, precise = false) {
  const text = goalValueText(g, value, precise);
  if (text === '—') return text;
  const unit = goalIsScore(g) ? '分' : (g.unit || '');
  if (!unit) return text;
  return unit === '%' ? `${text}%` : `${text} ${unit}`;
}
function goalProgressTexts(g) {
  let cur = goalAmountText(g, g.current);
  let tgt = goalAmountText(g, g.target);
  // 展示取整后若与目标看起来相等但实际未达成，临时提高精度，避免“80.00 / 80.00 分 99%”。
  if (!g.done && g.current !== null && g.current !== undefined && cur === tgt) {
    cur = goalAmountText(g, g.current, true);
    tgt = goalAmountText(g, g.target, true);
  }
  return { cur, tgt };
}
function goalMeta(g) {
  const day = goalPeriod(g) === 'day';
  const project = g.project_name || '未选项目';
  const sampleNum = Number(g.sample);
  const sample = Number.isFinite(sampleNum) ? ` · 已计入 ${sampleNum} 局` : '';
  if (g.kind === 'weekly_count' || g.kind === 'daily_count' || g.kind === 'weekly_minutes' || g.kind === 'daily_minutes') {
    return `${g.project_name || '全部项目'} · ${day ? '今日' : '本周'} · 已练 ${Number.isFinite(sampleNum) ? sampleNum : 0} 局`;
  }
  if (GOAL_AVG_KINDS.has(g.kind)) return `${project} · ${day ? '今日' : '本周'}平均分${sample}`;
  if (g.kind === 'project_score') return `${project} · 历史最高分${sample}`;
  if (g.kind === 'project_metric') return `${project} · 历史最佳${g.metric_label ? ' · ' + g.metric_label : ''}${sample}`;
  if (g.kind === 'daily_score') return `${project} · 今日最高分${sample}`;
  if (g.kind === 'daily_accuracy') return `${project} · 今日最高命中率${sample}`;
  if (g.kind === 'daily_avg_accuracy') return `${project} · 今日平均命中率${sample}`;
  if (g.kind === 'daily_metric') return `${project} · 今日最佳${g.metric_label ? ' · ' + g.metric_label : ''}${sample}`;
  return `${project} · ${day ? '今日' : '本周'}`;
}
function goalPct(g) {
  const pct = Math.max(0, Math.min(100, Number(g.progress) || 0));
  return g.done ? 100 : Math.min(99, Math.round(pct));
}
function goalCardHtml(g) {
  const pct = goalPct(g);
  const { cur, tgt } = goalProgressTexts(g);
  return `<div class="goal-card${g.done ? ' done' : ''}">
    <div class="goal-head"><div><div class="goal-title">${esc(g.title)}${g.done ? '<span class="goal-done-tag">已达成</span>' : ''}</div><div class="goal-meta">${esc(goalMeta(g))}</div></div><button type="button" class="btn small ghost goal-actions" data-del-goal="${g.id}" title="删除目标">删除</button></div>
    <div class="goal-progress-label"><span>${esc(cur)} / ${esc(tgt)}</span><b>${pct}%</b></div>
    <div class="progress ${g.done ? 'good' : ''}"><i style="width:${pct}%"></i></div>
  </div>`;
}
function goalMiniHtml(period, goals, week, todayStr) {
  const list = (goals || []).filter(g => goalPeriod(g) === period);
  const isDay = period === 'day';
  const done = list.filter(g => g.done).length;
  const title = isDay ? '今日目标' : '本周目标';
  const dateText = isDay ? `${shortDate(todayStr)} ${weekdayName(todayStr)}` : `${shortDate(week.start)} – ${shortDate(week.end)}`;
  const focus = list.find(g => !g.done) || list[0];
  const aria = `${title}，${list.length ? `${list.length} 个目标，${done} 个已达成` : '还没有目标'}，点击${list.length ? '展开设置' : '添加'}`;
  const body = focus ? (() => {
    const pct = goalPct(focus);
    const { cur, tgt } = goalProgressTexts(focus);
    return `<div class="goal-mini-focus">
      <div class="goal-mini-focus-head"><span class="goal-mini-focus-title">${esc(focus.title)}</span><b>${pct}%</b></div>
      <div class="progress ${focus.done ? 'good' : ''}"><i style="width:${pct}%"></i></div>
      <div class="goal-mini-focus-meta">${esc(cur)} / ${esc(tgt)}${list.length > 1 ? ` · 另 ${list.length - 1} 个目标` : ''}</div>
    </div>`;
  })() : `<div class="goal-mini-empty">还没有目标<span>点开添加 →</span></div>`;
  return `<div class="goal-mini goal-mini-${isDay ? 'day' : 'week'}" data-open-goal="${period}" role="button" tabindex="0" aria-label="${esc(aria)}">
    <div class="goal-mini-head"><div><h2>${title}</h2><div class="goal-mini-date">${esc(dateText)}${list.length ? ` · 已达成 ${done}/${list.length}` : ''}</div></div><span class="goal-mini-open">${list.length ? '展开' : '添加'} →</span></div>
    ${body}
  </div>`;
}
function localWeekBounds(dayStr) {
  const d = parseLocalDate(dayStr);
  const offset = (d.getDay() + 6) % 7;
  const start = new Date(d.getFullYear(), d.getMonth(), d.getDate() - offset);
  const end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 6);
  return { start: isoDate(start), end: isoDate(end) };
}
function goalContext() {
  const ctx = state.training.goalCtx || {};
  const today = ctx.today || localToday();
  const week = ctx.weekStart && ctx.weekEnd ? { start: ctx.weekStart, end: ctx.weekEnd } : localWeekBounds(today);
  return { today, weekStart: week.start, weekEnd: week.end };
}
function goalGameQuery() {
  return state.game === 'all' ? '' : '?game=' + encodeURIComponent(state.game);
}
async function refreshGoalsState() {
  const fresh = await api('/api/goals' + goalGameQuery());
  state.training.goals = fresh.goals || [];
  if (fresh.today) {
    const week = localWeekBounds(fresh.today);
    state.training.goalCtx = { today: fresh.today, weekStart: fresh.week_start || week.start, weekEnd: fresh.week_end || week.end };
  }
  return fresh;
}
function goalModalIsOpen(period) {
  return state.training.goalModalPeriod === period && Boolean(document.querySelector('#goal-modal'));
}
function goalTargetUnit(kind, metricKey) {
  if (kind === 'weekly_count' || kind === 'daily_count') return '局';
  if (kind === 'weekly_minutes' || kind === 'daily_minutes') return '分钟';
  if (GOAL_ACCURACY_KINDS.has(kind)) return '%';
  if (GOAL_SCORE_KINDS.has(kind)) return '分';
  if (GOAL_METRIC_KINDS.has(kind)) return (GOAL_METRIC_META[metricKey] || {}).unit || '';
  return '';
}
function goalTargetPlaceholder(kind, metricKey) {
  if (kind === 'weekly_count' || kind === 'daily_count') return '例如 20';
  if (kind === 'weekly_minutes' || kind === 'daily_minutes') return '例如 120';
  if (GOAL_ACCURACY_KINDS.has(kind)) return '例如 85';
  if (GOAL_AVG_KINDS.has(kind) || kind === 'project_score' || kind === 'daily_score') return '例如 80';
  if (metricKey === 'accuracy') return '例如 70';
  if (metricKey === 'avg_kill_time') return '例如 0.5';
  if (metricKey === 'kills') return '例如 100';
  return '例如 80';
}
function goalKindHint(kind, metricKey) {
  const day = kind.startsWith('daily_');
  if (kind === 'weekly_avg_score') return '按所选项目本周已确认分数求平均；不是最高分，也不是单局分数。';
  if (kind === 'daily_avg_score') return '按所选项目今天已确认分数求平均；不是最高分，也不是单局分数。';
  if (kind === 'daily_avg_accuracy') return '按所选项目今天已确认的命中率（记录页的准确率）求平均；不是最高命中率，也不是单局命中率。';
  if (kind === 'daily_accuracy') return '达到今天已确认的最高命中率即算完成；命中率取记录页的准确率。';
  if (kind === 'weekly_count' || kind === 'daily_count') return `按${day ? '今天' : '本周'}全部训练记录统计局数，不要求已确认分数。`;
  if (kind === 'weekly_minutes' || kind === 'daily_minutes') return `按${day ? '今天' : '本周'}全部训练记录的时长求和，不要求已确认分数。`;
  if (kind === 'project_score') return '达到历史已确认最高分即算完成（包含本周之前的全部记录）。';
  if (kind === 'daily_score') return '达到今天已确认最高分即算完成。';
  if (kind === 'project_metric') return `按历史最佳${GOAL_METRIC_META[metricKey]?.label || metricKey}判断；${GOAL_METRIC_META[metricKey]?.direction === 'lower' ? '越低越好' : '越高越好'}。`;
  if (kind === 'daily_metric') return `按今天最佳${GOAL_METRIC_META[metricKey]?.label || metricKey}判断；${GOAL_METRIC_META[metricKey]?.direction === 'lower' ? '越低越好' : '越高越好'}。`;
  return '';
}
function goalFormStateFromDom() {
  return {
    kind: $('#goal-kind')?.value || '',
    projectId: $('#goal-project')?.value || '',
    metricKey: $('#goal-metric')?.value || 'score',
    targetValue: $('#goal-target')?.value || '',
  };
}
function goalModalHtml(period, goals, formState = {}) {
  const isDay = period === 'day';
  const ctx = goalContext();
  const dateText = isDay ? `${shortDate(ctx.today)} ${weekdayName(ctx.today)}` : `${shortDate(ctx.weekStart)} – ${shortDate(ctx.weekEnd)}`;
  const list = (goals || []).filter(g => goalPeriod(g) === period);
  const projects = filteredProjects();
  const kinds = GOAL_KIND_OPTIONS[period] || GOAL_KIND_OPTIONS.week;
  const chosenKind = kinds.some(x => x[0] === formState.kind) ? formState.kind : kinds[0][0];
  const projectId = String(formState.projectId || projects[0]?.id || '');
  const metricKey = formState.metricKey || 'score';
  const gameNote = state.game === 'all' ? '' : ' · 仅统计当前游戏';
  const metricOpts = GOAL_METRIC_OPTIONS.map(([k, l]) => `<option value="${k}"${k === metricKey ? ' selected' : ''}>${esc(l)}</option>`).join('');
  const projectOpts = projects.length
    ? projects.map(p => `<option value="${p.id}"${String(p.id) === projectId ? ' selected' : ''}>${esc(p.name)}</option>`).join('')
    : '<option value="">没有可用项目</option>';
  return `<div class="modal-backdrop" data-goal-backdrop="1">
    <div class="modal narrow goal-modal" id="goal-modal" role="dialog" aria-modal="true" aria-labelledby="goal-modal-title">
      <div class="modal-head">
        <div><h2 id="goal-modal-title">${isDay ? '今日目标' : '本周目标'}</h2><div class="modal-sub">${esc(dateText)} · ${isDay ? '按今天记录计算进度，跨天自动重新开始' : '按本周记录计算进度'}${gameNote}</div></div>
        <button type="button" class="modal-close" id="goal-modal-close" aria-label="关闭">×</button>
      </div>
      <div class="modal-body">
        ${list.length ? `<div class="goal-modal-list">${list.map(goalCardHtml).join('')}</div>` : `<div class="empty-box goal-modal-empty">还没有${isDay ? '今日' : '本周'}目标。在下面添加一个看得见的下一步。</div>`}
        <div class="goal-modal-divider"></div>
        <form class="goal-form" id="goal-form" novalidate>
          <div class="goal-form-title">添加${isDay ? '今日' : '本周'}目标</div>
          <div class="goal-form-grid">
            <div class="field"><label for="goal-kind">目标类型</label><select id="goal-kind" class="input">${kinds.map(([k, l]) => `<option value="${k}"${k === chosenKind ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select></div>
            <div class="field"><label for="goal-target">目标值</label><div class="goal-target-wrap"><input id="goal-target" class="input" type="number" min="0" step="any" inputmode="decimal" placeholder="例如 20" value="${esc(formState.targetValue || '')}"><span id="goal-unit" class="goal-unit">分</span></div></div>
            <div class="field" id="goal-project-wrap" hidden><label for="goal-project">项目</label><select id="goal-project" class="input">${projectOpts}</select></div>
            <div class="field" id="goal-metric-wrap" hidden><label for="goal-metric">指标</label><select id="goal-metric" class="input">${metricOpts}</select></div>
          </div>
          <div class="goal-form-hint" id="goal-kind-hint"></div>
          <div class="goal-form-actions"><button type="submit" class="btn primary" id="goal-add">添加目标</button></div>
        </form>
      </div>
    </div>
  </div>`;
}
function paintGoalModal(period, goals, formState = {}, focusTarget = false) {
  const root = $('#modal-root');
  root.innerHTML = goalModalHtml(period, goals, formState);
  state.training.goalModalPeriod = period;
  const backdrop = $('[data-goal-backdrop]', root);
  const openedAt = performance.now();
  let backdropDown = false;
  backdrop.addEventListener('pointerdown', e => { backdropDown = e.target === backdrop; });
  backdrop.addEventListener('click', e => {
    const fromBackdrop = e.target === backdrop && backdropDown;
    backdropDown = false;
    // 小模块双击打开时，第二下会落在刚出现的遮罩上；刚打开的一小段时间不把遮罩点击当作关闭。
    if (fromBackdrop && performance.now() - openedAt > 250) closeModal();
  });
  $('#goal-modal-close', root).addEventListener('click', () => closeModal());
  const syncGoalForm = () => {
    const kind = $('#goal-kind').value;
    const info = goalKindInfo(kind);
    const metric = $('#goal-metric').value || 'score';
    $('#goal-project-wrap').hidden = !info.requiresProject;
    $('#goal-metric-wrap').hidden = !info.usesMetric;
    $('#goal-project-wrap').classList.toggle('field-wide', !info.usesMetric);
    const unit = goalTargetUnit(kind, metric);
    const unitEl = $('#goal-unit');
    unitEl.textContent = unit;
    unitEl.hidden = !unit;
    const targetEl = $('#goal-target');
    targetEl.placeholder = goalTargetPlaceholder(kind, metric);
    targetEl.max = GOAL_ACCURACY_KINDS.has(kind) ? '100' : '';
    $('#goal-kind-hint').textContent = goalKindHint(kind, metric);
  };
  $('#goal-kind').addEventListener('change', syncGoalForm);
  $('#goal-metric').addEventListener('change', syncGoalForm);
  syncGoalForm();
  $('#goal-form').addEventListener('submit', async e => {
    e.preventDefault();
    const kind = $('#goal-kind').value;
    const target = Number($('#goal-target').value);
    if (!Number.isFinite(target) || target <= 0) { toast('请填写大于 0 的目标值', 'error'); $('#goal-target').focus(); return; }
    const info = goalKindInfo(kind);
    if (GOAL_ACCURACY_KINDS.has(kind) && target > 100) { toast('命中率目标不能超过 100', 'error'); $('#goal-target').focus(); return; }
    const body = { kind, target };
    if (info.requiresProject) {
      const pid = Number($('#goal-project').value);
      if (!pid) { toast('请先选择项目', 'error'); return; }
      body.project_id = pid;
    }
    if (info.usesMetric) body.metric_key = $('#goal-metric').value || 'score';
    const keep = { kind, projectId: $('#goal-project')?.value || '', metricKey: body.metric_key || 'score' };
    const btn = $('#goal-add');
    btn.disabled = true; btn.textContent = '正在添加…';
    try {
      const res = await api('/api/goals', { method: 'POST', body });
      state.training.goals = res.goals || [];
      toast('目标已添加');
      try { await refreshGoalsState(); } catch (ignored) {}
      if (goalModalIsOpen(period)) paintGoalModal(period, state.training.goals, keep, true);
      else if (!document.querySelector('#goal-modal')) {
        if (state.view === 'training') renderTraining();
        else if (state.view === 'overview') renderOverview();
      }
    } catch (err) {
      toast(err.message, 'error');
      const again = $('#goal-add'); if (again) { again.disabled = false; again.textContent = '添加目标'; }
    }
  });
  $$('[data-del-goal]', root).forEach(btn => btn.addEventListener('click', async () => {
    const keep = goalFormStateFromDom();
    btn.disabled = true;
    try {
      const res = await api(`/api/goals/${btn.dataset.delGoal}/delete`, { method: 'POST', body: {} });
      state.training.goals = res.goals || [];
      toast('目标已删除');
      try { await refreshGoalsState(); } catch (ignored) {}
      if (goalModalIsOpen(period)) paintGoalModal(period, state.training.goals, keep, true);
      else if (!document.querySelector('#goal-modal')) {
        if (state.view === 'training') renderTraining();
        else if (state.view === 'overview') renderOverview();
      }
    } catch (err) {
      toast(err.message, 'error');
      btn.disabled = false;
    }
  }));
  if (focusTarget) setTimeout(() => $('#goal-target')?.focus(), 30);
}
async function openGoalModal(period) {
  const seq = (state.training.goalDialogSeq || 0) + 1;
  state.training.goalDialogSeq = seq;
  try {
    await refreshGoalsState();
    if (state.training.goalDialogSeq !== seq) return;
    state.training.goalModalPeriod = period;
    paintGoalModal(period, state.training.goals || [], {}, true);
  } catch (e) {
    if (state.training.goalDialogSeq === seq) toast(e.message, 'error');
  }
}

function guideRoundOptionLabel(r, unavailable = false) {
  const score = r.score_state === 'confirmed' && r.score !== null && r.score !== undefined
    ? `${fmtScore(r.score, r.game)} 分` : '无确认分数';
  return `${r.local_date} · ${r.project_name} · ${score} · #${r.id}${unavailable ? ' · 录像已不可用' : ''}`;
}

function guideRoundOptionsHtml(data, editing, selectedId) {
  const pool = (data.round_options || []).slice();
  if (editing) {
    for (const r of [editing.best_round, editing.worst_round]) {
      if (r && r.id && !pool.some(x => x.id === r.id)) pool.push({ ...r, video_available: false });
    }
  }
  const sel = Number(selectedId) || 0;
  return `<option value="">不选；也可以只写文字</option>` + pool.map(r =>
    `<option value="${r.id}"${sel === r.id ? ' selected' : ''}>${esc(guideRoundOptionLabel(r, r.video_available === false))}</option>`
  ).join('');
}

function guideReflectionRoundHtml(label, r) {
  if (!r) return '';
  return `<button type="button" class="guide-round-link" data-round="${r.id}">
    <span>${esc(label)}</span><b>${esc(r.project_name)} · ${esc(r.local_date)} · ${esc(fmtScore(r.score, r.game))} 分</b>
    <em class="${r.video_available ? 'good' : 'faint'}">${r.video_available ? '查看录像与这一局' : '录像已不可用，仍可打开记录'}</em>
  </button>`;
}

/* 教练示范视频精讲：只在本机训练法旁出现 sidecar 时渲染；不参与 AI 证据/指纹。 */
function vbClock(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}

function guideVideoBreakdownHtml(vb, taskLabel) {
  if (!vb || !Array.isArray(vb.chapters) || !vb.chapters.length) return '';
  const frames = vb.frames || {};
  const frameImg = (name, alt = '') => frames[name] ? `<img loading="lazy" src="${esc(frames[name])}" alt="${esc(alt)}">` : '';
  const video = vb.video || {};
  const stats = (vb.stats || []).length ? `<div class="vb-stats">${vb.stats.map(s => `
    <div class="vb-stat"><span>${esc(s.label)}</span><b>${esc(s.value)}</b>${s.note ? `<small>${esc(s.note)}</small>` : ''}</div>`).join('')}</div>` : '';
  const benchmarks = (vb.benchmarks || []).length ? `<div class="vb-bench-section"><div class="vb-subhead"><h3>这张示范，对照你的记录</h3><span>打开时实时读取本机已确认分数</span></div><div class="vb-bench-grid">${vb.benchmarks.map(b => `
    <div class="vb-bench${b.kind ? ' vb-bench-you' : ''}${b.missing ? ' is-missing' : ''}"><span>${esc(b.label)}${b.kind ? ' · 你' : ''}</span><b>${esc(b.value || '—')}</b>${b.note ? `<small>${esc(b.note)}</small>` : ''}</div>`).join('')}</div></div>` : '';
  const chapters = vb.chapters.map((ch, ci) => ({ ch, no: String(ci + 1).padStart(2, '0'), time: `${vbClock(ch.start)}–${vbClock(ch.end)}` }));
  const timeline = chapters.map(({ ch, no, time }) => `
    <button type="button" class="vb-chapter" data-vb-start="${ch.start}" data-vb-end="${ch.end}" data-vb-card="vb-${esc(ch.id)}" data-vb-title="${esc(no + ' ' + ch.title)}" title="跳到 ${esc(time)}">
      <span class="vb-ch-time">${esc(time)}</span><span class="vb-ch-title">${esc(no)} · ${esc(ch.title)}</span><span class="vb-ch-stage">${esc(ch.stage || '')}</span>
    </button>`).join('');
  const cards = chapters.map(({ ch, no, time }, i) => {
    const framesHtml = (ch.frames || []).filter(f => frameImg(f.file)).map(f => `
      <figure class="vb-frame${f.kind === 'strip' ? ' is-wide' : ''}">${frameImg(f.file, f.label || ch.title)}<figcaption>${f.at !== null && f.at !== undefined ? `<b>${esc(vbClock(f.at))}</b> · ` : ''}${esc(f.label || '')}</figcaption></figure>`).join('');
    const practice = ch.practice ? `
      <div class="vb-practice"><b>下一局只盯</b><span>${esc(taskLabel(ch.practice.task))}${ch.practice.rounds ? ` × ${ch.practice.rounds} 局` : ''}</span>${ch.practice.cue ? `<p>${esc(ch.practice.cue)}</p>` : ''}${ch.practice.done_when ? `<p class="vb-done">自检：${esc(ch.practice.done_when)}</p>` : ''}</div>` : '';
    return `
      <details class="vb-chapter-card" id="vb-${esc(ch.id)}" data-vb-start="${ch.start}" data-vb-end="${ch.end}"${i === 0 ? ' open' : ''}>
        <summary><span class="vb-num">${esc(no)}</span><span class="vb-time">${esc(time)}</span><b>${esc(ch.title)}</b>${ch.stage ? `<em class="vb-stage">${esc(ch.stage)}</em>` : ''}<span class="vb-caret" aria-hidden="true">⌄</span></summary>
        <div class="vb-chapter-body">
          ${ch.focus ? `<p class="vb-focus">${esc(ch.focus)}</p>` : ''}
          ${(ch.look_for || []).length ? `<div class="vb-look-wrap"><b>看什么</b><ul class="vb-look">${ch.look_for.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
          ${framesHtml ? `<div class="vb-frames">${framesHtml}</div>` : ''}
          ${practice}
        </div>
      </details>`;
  }).join('');
  const comparisons = (vb.comparisons || []).length ? `
    <div class="vb-compare-section"><div class="vb-subhead"><h3>关键帧对比：看得见与看不见</h3><span>只作观察，不作发力/按键证据</span></div>
      <div class="vb-compare-grid">${vb.comparisons.map(c => `
        <figure class="vb-compare">
          <div class="vb-compare-pair"><div>${frameImg(c.left.file, c.left.label || '')}<figcaption>${esc(c.left.label || '')}</figcaption></div><div>${frameImg(c.right.file, c.right.label || '')}<figcaption>${esc(c.right.label || '')}</figcaption></div></div>
          <b>${esc(c.title)}</b>${c.note ? `<p>${esc(c.note)}</p>` : ''}
        </figure>`).join('')}</div></div>` : '';
  const personal = vb.personal_note ? `<div class="vb-personal"><b>按你的记录，先这样练</b><p>${esc(vb.personal_note)}</p></div>` : '';
  const rx = (vb.prescription || []).length ? `
    <div class="vb-prescription" id="guide-video-rx"><div class="vb-subhead"><h3>照练处方</h3><span>不改教练局数，只分配每一次的注意力</span></div>
      ${vb.prescription_note ? `<p class="vb-rx-note">${esc(vb.prescription_note)}</p>` : ''}
      <div class="vb-rx-list">${vb.prescription.map((p, i) => `
        <div class="vb-rx"><div class="vb-rx-head"><span class="vb-rx-no">${String(i + 1).padStart(2, '0')}</span><b>${esc(p.title)}</b><span>${esc(taskLabel(p.task))}${p.rounds ? ` × ${p.rounds} 局` : ''}</span></div>${p.cue ? `<p>${esc(p.cue)}</p>` : ''}${p.done_when ? `<p class="vb-done">自检：${esc(p.done_when)}</p>` : ''}</div>`).join('')}</div></div>` : '';
  const limits = (vb.limits || []).length ? `<div class="vb-limits-wrap"><div class="vb-subhead"><h3>读之前先知道</h3></div><ul class="vb-limits">${vb.limits.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : '';
  const first = chapters[0];
  const player = vb.video_url
    ? `<video id="guide-video" controls preload="metadata" playsinline${vb.available && video.poster && frames[video.poster] ? ` poster="${esc(frames[video.poster])}"` : ''}><source src="${esc(vb.video_url)}" type="${String(video.file || '').toLowerCase().endsWith('.webm') ? 'video/webm' : 'video/mp4'}"></video>`
    : `<div class="vb-missing"><b>视频文件还没放到本机资料目录</b><br><span>把 ${esc(video.file || '视频')} 放到数据目录的「教练资料\\视频\\」后刷新本页；下面的章节要点仍可阅读。</span></div>`;
  return `
    <section class="card card-pad guide-section guide-video" id="guide-video-breakdown" aria-label="教练示范精讲">
      <div class="guide-section-head">
        <div><div class="guide-side-kicker">00 / 先看示范</div><h2>教练示范精讲</h2><div class="card-sub">${esc([vb.title, vb.subtitle].filter(Boolean).join(' · '))}</div></div>
        <span class="guide-count-pill">${chapters.length} 章 · ${esc(vbClock(video.duration))} · 仅本机</span>
      </div>
      ${vb.summary ? `<p class="vb-summary">${esc(vb.summary)}</p>` : ''}
      ${stats}
      ${benchmarks}
      <div class="vb-player-layout">
        <div class="vb-player">${player}<div class="vb-now">当前章节：<b class="vb-now-title">${esc(first.no + ' ' + first.ch.title)}</b><span class="vb-player-hint">点右侧章节目录跳转；视频无口播。</span></div></div>
        <nav class="vb-timeline" aria-label="精讲章节目录">${timeline}</nav>
      </div>
      <div class="vb-chapters">${cards}</div>
      ${comparisons}
      ${personal}
      ${rx}
      ${limits}
      <p class="vb-foot">示范视频与精讲只保存在本机教练资料，不随安装包分发，也不会自动发送给 AI；视频没有口播，讲解来自画面、HUD、手部机位与逐局数据。画面字幕只有直播叠加文字，未当作教学原话引用。</p>
    </section>`;
}

function bindGuideVideo() {
  const video = $('#guide-video');
  const buttons = $$('.vb-chapter');
  const cards = $$('.vb-chapter-card');
  if (!buttons.length) return;
  const now = $('.vb-now-title');
  let active = '';
  const setActive = t => {
    let cur = null;
    buttons.forEach(b => {
      const on = t >= Number(b.dataset.vbStart) && t < Number(b.dataset.vbEnd);
      b.classList.toggle('active', on);
      if (on) cur = b;
    });
    buttons.forEach(b => { if (!cur && b === buttons[buttons.length - 1] && t >= Number(b.dataset.vbEnd)) { b.classList.add('active'); cur = b; } });
    if (cur && cur.dataset.vbTitle !== active) { active = cur.dataset.vbTitle; if (now) now.textContent = active; }
  };
  const seek = (start, cardId) => {
    if (video) {
      try { video.currentTime = Math.max(0, Number(start) + 0.01); } catch (e) {}
      video.play().catch(() => {});
    }
    setActive(Number(start));
    if (cardId) {
      cards.forEach(c => { if (c.id !== cardId) c.open = false; });
      const c = document.getElementById(cardId); if (c) c.open = true;
    }
  };
  buttons.forEach(b => b.addEventListener('click', () => seek(b.dataset.vbStart, b.dataset.vbCard)));
  cards.forEach(card => {
    const sum = card.querySelector('summary');
    sum?.addEventListener('click', () => { if (!card.open && video) { try { video.currentTime = Number(card.dataset.vbStart) + 0.01; } catch (e) {} video.play().catch(() => {}); } });
  });
  video?.addEventListener('timeupdate', () => setActive(video.currentTime));
  video?.addEventListener('loadedmetadata', () => setActive(video.currentTime));
  video?.addEventListener('error', () => { if (now) now.textContent = '视频加载失败：检查 教练资料\\视频\\ 下的文件是否完整'; });
  setActive(video ? video.currentTime : 0);
}

async function renderTrainingGuide(id) {
  const data = await api('/api/training-guides/' + encodeURIComponent(id));
  if (state.training.guideId !== id) return;
  state.training.guideData = data;
  const g = data.guide;
  const taskByKey = Object.fromEntries(data.tasks.map(t => [t.key, t]));
  const editingId = Number(state.training.editingReflection) || 0;
  const editing = editingId ? data.reflections.find(r => r.id === editingId) || null : null;
  if (editingId && !editing) state.training.editingReflection = null;
  const taskLabel = key => taskByKey[key]?.label || key;

  const taskCards = data.tasks.map(t => {
    const projects = t.projects || [];
    const matched = projects.length ? projects.map(p => `
      <div class="guide-task-project">
        <div class="guide-task-name"><span class="guide-match-dot"></span><b>${esc(p.name)}</b></div>
        <div class="guide-task-count"><strong>${p.today_rounds}</strong> 局今天已导入<span> · 共 ${p.total_rounds} 局 · 最近 ${esc(p.last_round_date || '—')}</span></div>
      </div>`).join('') : `<div class="guide-task-missing">还没在 AimLog 找到这个项目。先在 KovaaK's 打一局并完成导入；这里不会自动创建项目。</div>`;
    return `<div class="guide-task-card">
      <div class="guide-task-head"><span class="guide-task-key">${esc(t.key)}</span>${gameTag(t.game)}</div>
      <div class="guide-task-label">${esc(t.label)}</div>
      ${t.description ? `<p>${esc(t.description)}</p>` : ''}
      ${matched}
    </div>`;
  }).join('');

  const routineHtml = g.routine.map((block, bi) => {
    const steps = block.steps.map((s, si) => {
      const no = `<span class="guide-step-num">${String(si + 1).padStart(2, '0')}</span>`;
      if (s.kind === 'rounds') {
        return `<div class="guide-step guide-step-rounds">${no}<div class="guide-step-copy">
          <div class="guide-step-title"><span>${esc(taskLabel(s.task))}</span><b>× ${s.count}</b></div>
          ${s.note ? `<p>${esc(s.note)}</p>` : ''}
        </div></div>`;
      }
      if (s.kind === 'rest') return `<div class="guide-step guide-step-rest">${no}<div class="guide-step-copy"><span>${esc(s.text)}</span></div></div>`;
      return `<div class="guide-step guide-step-text">${no}<div class="guide-step-copy"><p>${esc(s.text)}</p></div></div>`;
    }).join('');
    return `<div class="guide-routine-block">
      <div class="guide-block-head"><span class="guide-block-kicker">练法 ${String(bi + 1).padStart(2, '0')}</span><h3>${esc(block.title)}</h3>${block.subtitle ? `<p>${esc(block.subtitle)}</p>` : ''}</div>
      <div class="guide-step-list">${steps}</div>
    </div>`;
  }).join('');

  const principlesHtml = g.principles.length ? g.principles.map((p, i) => `
    <details class="guide-principle"${i === 0 ? ' open' : ''}>
      <summary><span class="guide-principle-num">${String(i + 1).padStart(2, '0')}</span><span class="guide-principle-head"><b>${esc(p.title)}</b>${p.summary ? `<small>${esc(p.summary)}</small>` : ''}</span><span class="guide-chevron" aria-hidden="true">⌄</span></summary>
      <div class="guide-principle-body">
        ${p.do.length ? `<div class="guide-do"><b>怎么做</b><ul>${p.do.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
        ${p.avoid.length ? `<div class="guide-avoid"><b>别这样做</b><ul>${p.avoid.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
      </div>
    </details>`).join('') : '';

  const notesHtml = g.notes.map((sec, i) => `
    <details class="guide-note"${i === 0 ? ' open' : ''}><summary>${esc(sec.title)}</summary><ul>${sec.items.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>`).join('');

  const sourceNotes = Array.isArray(g.source_notes) ? g.source_notes : [];
  const sourceNotesHtml = sourceNotes.length ? sourceNotes.map((doc, i) => `
    <details class="guide-source-note"${i === 0 ? ' open' : ''}>
      <summary>${esc(doc.title || '教练原文')}${doc.source ? `<span>${esc(doc.source)}</span>` : ''}</summary>
      <pre>${esc(doc.text || '')}</pre>
    </details>`).join('') : '';

  const reflectionsHtml = data.reflections.length ? data.reflections.map(r => `
    <article class="guide-reflection">
      <div class="guide-reflection-head"><div><b>${esc(r.local_date)}</b><span>记录于 ${esc(fmtDateTime(r.updated_at))}</span></div><div class="guide-reflection-actions"><button type="button" class="btn small ghost" data-guide-edit="${r.id}">编辑</button><button type="button" class="btn small ghost danger-text" data-guide-delete="${r.id}">删除</button></div></div>
      ${(r.best_round || r.worst_round) ? `<div class="guide-reflection-rounds">${guideReflectionRoundHtml('做得好的那一局', r.best_round)}${guideReflectionRoundHtml('走神的那一局', r.worst_round)}</div>` : ''}
      ${r.good_point ? `<div class="guide-reflect-copy"><span>打得好的片段</span><p>${esc(r.good_point)}</p></div>` : ''}
      ${r.distracted_point ? `<div class="guide-reflect-copy"><span>走神的片段</span><p>${esc(r.distracted_point)}</p></div>` : ''}
      ${r.next_cue ? `<div class="guide-reflect-cue"><span>下次只盯一件事</span><b>${esc(r.next_cue)}</b></div>` : ''}
    </article>`).join('') : `<div class="guide-empty">还没有复盘。练完后挑两局有录像的练习，把当时真正看见的东西写下来。</div>`;

  const gradHtml = g.graduation ? `<section class="card card-pad guide-side-card">
    <div class="guide-side-kicker">资料中的参考线</div><h3>${esc(g.graduation.title)}</h3>
    <div class="guide-grad-list">${g.graduation.items.map(it => `<div><span>${esc(it.label)}</span><b>${esc(it.value)}</b></div>`).join('')}</div>
    ${g.graduation.note ? `<p class="guide-side-note">${esc(g.graduation.note)}</p>` : ''}
  </section>` : '';
  const sourcesHtml = g.sources.length ? `<section class="card card-pad guide-side-card guide-sources">
    <details><summary>资料出处</summary><ul>${g.sources.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>
  </section>` : '';

  const todayLabel = shortDate(data.today);
  const optionEditing = editing;
  $('#view').innerHTML = `
    <div class="guide-topbar"><button type="button" class="btn small ghost" id="guide-back">← 回到训练</button><div class="guide-top-actions"><button type="button" class="btn small" id="guide-ai-compare">用 AI 对照训练法 →</button><span class="guide-local-badge"><span class="guide-match-dot"></span>仅本机资料 · 不随安装包分发</span></div></div>
    <section class="guide-hero">
      <div class="eyebrow">LOCAL TRAINING GUIDE · ${esc(g.version)}</div>
      <h1>${esc(g.title)}</h1>
      ${g.subtitle ? `<div class="guide-hero-sub">${esc(g.subtitle)}</div>` : ''}
      ${g.summary ? `<p class="guide-hero-summary">${esc(g.summary)}</p>` : ''}
      ${g.notice ? `<div class="guide-notice">${esc(g.notice)}</div>` : ''}
    </section>
    ${data.video_breakdown_error ? `<div class="guide-problem" role="status">视频精讲未加载：${esc(data.video_breakdown_error)}</div>` : ''}
    ${guideVideoBreakdownHtml(data.video_breakdown, taskLabel)}
    <div class="guide-layout">
      <div class="guide-main">
        <section class="card card-pad guide-section">
          <div class="guide-section-head"><div><div class="guide-side-kicker">01 / 照着练</div><h2>${esc('怎么练')}</h2></div><span class="guide-date-note">${esc(todayLabel)} · 仅显示已导入记录</span></div>
          ${routineHtml}
          ${g.routine_notes.length ? `<div class="guide-routine-notes"><b>做之前先知道</b><ul>${g.routine_notes.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
        </section>

        <section class="card card-pad guide-section" id="guide-review">
          <div class="guide-section-head"><div><div class="guide-side-kicker">02 / 练完回看</div><h2>${esc(g.review.title)}</h2></div><span class="guide-count-pill">${data.reflections.length} 条复盘</span></div>
          ${g.review.intro ? `<p class="guide-review-intro">${esc(g.review.intro)}</p>` : ''}
          ${g.review.steps.length ? `<ol class="guide-review-steps">${g.review.steps.map(x => `<li>${esc(x)}</li>`).join('')}</ol>` : ''}
          <form id="guide-review-form" class="guide-review-form">
            <div class="guide-form-head"><b>${editing ? '修改这条复盘' : '记下这次看见的东西'}</b>${editing ? `<button type="button" class="text-link button-link" id="guide-cancel-edit">取消编辑</button>` : ''}</div>
            <div class="guide-form-row three">
              <div class="field"><label for="guide-date">练习日期</label><input id="guide-date" class="input" type="date" max="${esc(data.today)}" value="${esc(editing?.local_date || data.today)}"></div>
              <div class="field"><label for="guide-best">做得好的那一局</label><select id="guide-best" class="input">${guideRoundOptionsHtml(data, optionEditing, optionEditing?.best_round_id)}</select></div>
              <div class="field"><label for="guide-worst">走神的那一局</label><select id="guide-worst" class="input">${guideRoundOptionsHtml(data, optionEditing, optionEditing?.worst_round_id)}</select></div>
            </div>
            <div class="guide-form-row two">
              <div class="field"><label for="guide-good">打得好的片段里，你在做什么？</label><textarea id="guide-good" class="input" rows="2" maxlength="500" placeholder="例如：先看清再移，到了近目标没有停死…">${esc(editing?.good_point || '')}</textarea></div>
              <div class="field"><label for="guide-bad">走神的那一段，当时发生了什么？</label><textarea id="guide-bad" class="input" rows="2" maxlength="500" placeholder="例如：看到新目标就急着甩，刹车太晚…">${esc(editing?.distracted_point || '')}</textarea></div>
            </div>
            <div class="field"><label for="guide-cue">下次只盯一件事</label><input id="guide-cue" class="input" type="text" maxlength="200" placeholder="只定一个能马上照做的提示，例如：先少移一点，不够再补。" value="${esc(editing?.next_cue || '')}"></div>
            <div class="guide-form-actions"><button type="submit" class="btn primary" id="guide-save">${editing ? '保存修改' : '保存这次复盘'}</button><span class="guide-form-hint">存到本机数据库，不分析视频；你写下的复盘文字会随「教练对照」一起发给 DeepSeek，帮助它判断你看见的问题。</span></div>
          </form>
          <div class="guide-reflection-list">${reflectionsHtml}</div>
        </section>

        <section class="card card-pad guide-section">
          <div class="guide-section-head"><div><div class="guide-side-kicker">03 / 技术笔记</div><h2>动作背后的原则</h2></div><span class="guide-date-note">点开每一条看具体做法</span></div>
          <div class="guide-principles">${principlesHtml}</div>
        </section>

        ${notesHtml ? `<section class="card card-pad guide-section"><div class="guide-section-head"><div><div class="guide-side-kicker">04 / 再看细一点</div><h2>设置、身体与补充说明</h2></div></div><div class="guide-notes">${notesHtml}</div></section>` : ''}
        ${sourceNotesHtml ? `<section class="card card-pad guide-section"><div class="guide-section-head"><div><div class="guide-side-kicker">05 / 教练原话</div><h2>教练原文（完整）</h2></div><span class="guide-date-note">AI 对照时会直接参考</span></div><div class="guide-source-notes">${sourceNotesHtml}</div></section>` : ''}
      </div>
      <aside class="guide-side">
        <section class="card card-pad guide-side-card">
          <div class="guide-side-kicker">AimLog 里对应的记录</div><h3>关联到的练习项目</h3>
          <div class="guide-task-list">${taskCards}</div>
          <p class="guide-side-note">只按完整的 KovaaK's 项目名关联；没有匹配时不创建项目，也不把其他模式算进来。</p>
        </section>
        ${gradHtml}
        <section class="card card-pad guide-side-card guide-limits">
          <div class="guide-side-kicker">重要边界</div><h3>AimLog 现在看不出来的事</h3>
          <ul>${g.limits.map(x => `<li>${esc(x)}</li>`).join('')}</ul>
        </section>
        ${sourcesHtml}
      </aside>
    </div>`;

  $('#guide-back').addEventListener('click', () => {
    state.training.guideId = null; state.training.editingReflection = null; state.training.guideData = null;
    renderTraining();
  });
  $('#guide-ai-compare')?.addEventListener('click', () => {
    state.coach.tab = 'coach';
    state.coach.coachGuideId = id;
    if (location.hash === '#coach') { state.view = 'coach'; renderView(); }
    else location.hash = 'coach';
  });
  $$('[data-guide-edit]').forEach(btn => btn.addEventListener('click', () => {
    state.training.editingReflection = Number(btn.dataset.guideEdit);
    renderTrainingGuide(id);
  }));
  $$('[data-guide-delete]').forEach(btn => btn.addEventListener('click', async () => {
    const rid = Number(btn.dataset.guideDelete);
    if (!(await uiConfirm('删除这条复盘记录？只删除你写的文字和关联，不会删除对局或录像。', { title: '删除复盘记录', confirmText: '删除' }))) return;
    try {
      const res = await api(`/api/training-guides/${encodeURIComponent(id)}/reflections/${rid}/delete`, { method: 'POST', body: {} });
      state.training.editingReflection = null;
      state.training.guideData = { ...data, reflections: res.reflections };
      toast('这条复盘已删除'); await renderTrainingGuide(id);
    } catch (e) { toast(e.message, 'error'); }
  }));
  $('#guide-cancel-edit')?.addEventListener('click', () => { state.training.editingReflection = null; renderTrainingGuide(id); });
  $$('.guide-round-link', $('#view')).forEach(btn => btn.addEventListener('click', () => openRound(Number(btn.dataset.round))));
  $('#guide-review-form').addEventListener('submit', async e => {
    e.preventDefault();
    const btn = $('#guide-save'); btn.disabled = true; btn.textContent = '正在保存…';
    const body = {
      local_date: $('#guide-date').value,
      best_round_id: $('#guide-best').value ? Number($('#guide-best').value) : null,
      worst_round_id: $('#guide-worst').value ? Number($('#guide-worst').value) : null,
      good_point: $('#guide-good').value.trim(),
      distracted_point: $('#guide-bad').value.trim(),
      next_cue: $('#guide-cue').value.trim(),
    };
    try {
      const rid = state.training.editingReflection;
      const url = `/api/training-guides/${encodeURIComponent(id)}/reflections` + (rid ? `/${rid}/update` : '');
      await api(url, { method: 'POST', body });
      state.training.editingReflection = null;
      toast(rid ? '复盘修改已保存' : '复盘已保存到本机');
      await renderTrainingGuide(id);
    } catch (err) { toast(err.message, 'error'); btn.disabled = false; btn.textContent = rid ? '保存修改' : '保存这次复盘'; }
  });
  bindGuideVideo();
}

/* 训练法任务投到训练主页：每日处方（今日进度）与每周清单（本周进度）。只读派生，不写 goals/plans。 */
function guideDailyPlanHtml(home) {
  const blocks = (home.routine || []).filter(b => b.has_rounds);
  if (!blocks.length) return '';
  return blocks.map(block => {
    let n = 0;
    const steps = block.steps.map(s => {
      n += 1;
      const no = `<span class="daily-step-no">${String(n).padStart(2, '0')}</span>`;
      if (s.kind === 'rounds') {
        const pct = Math.max(0, Math.min(100, s.progress || 0)).toFixed(0);
        const stateText = s.done ? '今日已达标' : (s.project_found === false ? '本地未匹配' : '今日进行中');
        return `<div class="daily-step daily-step-round${s.done ? ' done' : ''}">
          <div class="daily-step-head">${no}<span class="daily-step-state">${stateText}</span></div>
          <div class="daily-step-task"><span>${esc(s.label)}</span><b>× ${s.count}</b></div>
          ${s.note ? `<p class="daily-step-note">${esc(s.note)}</p>` : ''}
          <div class="daily-step-progress"><div class="progress ${s.done ? 'good' : ''}"><i style="width:${pct}%"></i></div><span>今日累计 ${s.today_rounds} / ${s.cumulative_target} 局</span></div>
        </div>`;
      }
      if (s.kind === 'rest') return `<div class="daily-step daily-step-rest">${no}<span>${esc(s.text)}</span></div>`;
      return `<div class="daily-step daily-step-text">${no}<p>${esc(s.text)}</p></div>`;
    }).join('');
    const status = block.done_today ? '今日处方已达标' : `今日 ${block.tasks_done} / ${block.tasks_total} 项达标`;
    return `<section class="card card-pad daily-plan" aria-label="今日训练计划">
      <div class="daily-plan-head">
        <div class="daily-plan-copy">
          <div class="guide-side-kicker">训练法 · 每日</div>
          <h2>今日训练计划<span class="daily-plan-title">${esc(block.title)}</span></h2>
          <div class="card-sub">${esc(shortDate(home.today))} · 今日已导入 ${block.rounds_today} / ${block.rounds_target} 局 · ${status}</div>
        </div>
        <div class="daily-plan-actions">
          <span class="guide-local-badge"><span class="guide-match-dot"></span>仅本机 · ${esc(home.title)}</span>
          <button type="button" class="btn small ghost" data-open-guide="${esc(home.guide_id)}">打开训练法 →</button>
        </div>
      </div>
      <div class="daily-plan-flow">${steps}</div>
      <div class="daily-plan-foot">按今日已导入记录计算：每个练习格显示当天累计局数，不能证明是同一次完成、动作顺序一致或休息时长达标。${block.subtitle ? ' ' + esc(block.subtitle) : ''}</div>
    </section>`;
  }).join('');
}

function guideWeeklyPlanHtml(home) {
  const w = home.weekly;
  if (!w || !w.items || !w.items.length) return '';
  const rows = w.items.map(it => {
    const pct = Math.max(0, Math.min(100, it.progress || 0)).toFixed(0);
    return `<div class="plan-item-line guide-plan-line${it.completed ? ' done' : ''}">
      <span class="pname" title="${esc(it.label)}"><span class="guide-plan-name">${esc(it.label)}</span>${it.project_found ? '' : '<em class="guide-plan-unmatched">未匹配</em>'}</span>
      <span class="progress ${it.completed ? 'good' : ''}"><i style="width:${pct}%"></i></span>
      <span class="pnum">${it.done} / ${it.target} 局</span>
    </div>`;
  }).join('');
  return `<div class="plan-card guide-plan-card">
    <div class="plan-head">
      <div><div class="plan-title">${esc(w.title)}<span class="guide-plan-tag">训练法 · 每周</span></div>
      <div class="goal-meta">${esc(shortDate(home.week_start))} – ${esc(shortDate(home.week_end))} · 按已导入记录统计 · ${w.items_done} / ${w.items_total} 项完成</div></div>
      <button type="button" class="btn small ghost" data-open-guide="${esc(home.guide_id)}">查看训练法</button>
    </div>
    <div class="plan-items">${rows}</div>
    <div class="guide-plan-foot"><span>清单进度 <b>${w.rounds_done} / ${w.rounds_target}</b> 局</span><span>${w.items_done} / ${w.items_total} 项达标${w.all_completed ? ' · 这一轮清单完成' : ''}</span></div>
    <div class="guide-plan-note">未匹配 = 本地还没有这个项目，不等于没练过；同项目本周已导入够局数即算该项完成，不能证明清单顺序。</div>
  </div>`;
}

async function renderTraining() {
  if (state.training.guideId) { await renderTrainingGuide(state.training.guideId); return; }
  const gameQ = state.game === 'all' ? '' : '?game=' + encodeURIComponent(state.game);
  const [cal, sessData, goalsData, plansData, ov, guideData] = await Promise.all([
    api('/api/calendar' + gameQ), api('/api/sessions' + gameQ), api('/api/goals' + gameQ), api('/api/plans'),
    api('/api/overview' + gameQ), api('/api/training-guides'),
  ]);
  const projects = filteredProjects();
  const todayStr = localToday();
  const week = ov.week;
  state.training.goals = goalsData.goals || [];
  state.training.goalCtx = { today: goalsData.today || todayStr, weekStart: goalsData.week_start || week.start, weekEnd: goalsData.week_end || week.end };
  const homeList = guideData.home || [];
  const dailyPlanHtml = homeList.map(guideDailyPlanHtml).filter(Boolean).join('');
  const guidePlanHtml = homeList.map(guideWeeklyPlanHtml).filter(Boolean).join('');
  const goalDockHtml = `<div class="goal-dock" aria-label="周目标与日目标">${goalMiniHtml('week', state.training.goals, week, todayStr)}${goalMiniHtml('day', state.training.goals, week, todayStr)}</div>`;
  const planRows = plansData.plans.map(p => `
    <div class="plan-card">
      <div class="plan-head"><div><div class="plan-title">${esc(p.title)}</div><div class="goal-meta">本周 ${esc(shortDate(p.week_start))} 开始 · 完成度 ${Math.round(p.progress)}%</div></div><button type="button" class="btn small ghost" data-del-plan="${p.id}">删除</button></div>
      <div class="plan-items">${p.items.map(it => `<div class="plan-item-line"><span class="pname">${esc(it.project_name)}</span><span class="progress"><i style="display:block;height:100%;width:${it.progress.toFixed(0)}%;background:var(--accent);border-radius:999px"></i></span><span class="pnum">${it.done} / ${it.target_rounds} 局</span></div>`).join('')}</div>
    </div>`).join('');
  const draft = state.training.draftPlanItems;
  const draftHtml = draft.map((it, i) => {
    const p = state.projects.find(p => p.id === it.project_id);
    return `<span class="chip">${esc(p?.name || ('项目 ' + it.project_id))} · ${it.target_rounds} 局 <button type="button" data-remove-draft="${i}" aria-label="移除">×</button></span>`;
  }).join('');
  const sessionRows = sessData.sessions.slice(0, 12).map(s => {
    const dt = dateTimeParts(s.start || s.end);
    return `<div class="session-item"><div class="session-date">${esc(dt.date.slice(5))}<small>${esc(dt.time)} 开始</small></div><div style="min-width:0"><div class="session-title">${esc(s.projects.slice(0, 3).join('、'))}${s.projects.length > 3 ? ` 等 ${s.projects.length} 个项目` : ''}</div><div class="session-meta"><span>${s.rounds} 局</span><span>${esc(fmtDurationCompact(s.duration_ms))}</span><span>${esc(s.games.join(' · '))}</span></div></div><div class="session-big">${s.best !== null ? esc(fmtScore(s.best, s.best_game)) + '<small>本时段最高</small>' : '—<small>无确认分数</small>'}</div></div>`;
  }).join('');
  const heat = buildHeatmap(cal.days);
  const guideEntries = (guideData.guides || []).map(g => `
    <section class="guide-entry">
      <div class="guide-entry-tag"><span class="guide-match-dot"></span>仅本机 · 训练法</div>
      <div class="guide-entry-copy"><h2>${esc(g.title)}</h2>${g.subtitle ? `<div class="guide-entry-sub">${esc(g.subtitle)}</div>` : ''}${g.summary ? `<p>${esc(g.summary)}</p>` : ''}${g.video_breakdown ? `<div class="guide-entry-video"><span>▶ 教练示范精讲</span>${esc(g.video_breakdown.title)} · ${g.video_breakdown.chapter_count} 章 · ${esc(vbClock(g.video_breakdown.duration_seconds))}</div>` : ''}</div>
      <button type="button" class="btn primary guide-entry-open" data-open-guide="${esc(g.id)}">${g.video_breakdown ? '看示范精讲 →' : '打开训练法 →'}</button>
    </section>`).join('');
  const guideProblems = (guideData.problems || []).length ? `<div class="guide-problem" role="status">有本地训练法包未能加载：${guideData.problems.map(esc).join('；')}</div>` : '';
  $('#view').innerHTML = `
    ${guideEntries}${guideProblems}${dailyPlanHtml}
    <div class="stat-row four">
      <div class="card stat-card"><div><div class="stat-label">连续训练</div><div class="stat-value">${cal.streak}<small>天</small></div></div><div class="stat-sub">最长连续 ${cal.best_streak} 天</div></div>
      <div class="card stat-card"><div><div class="stat-label">本周已练</div><div class="stat-value">${week.rounds}<small>局</small></div></div><div class="stat-sub">${esc(fmtDuration(week.duration_ms))}</div></div>
      <div class="card stat-card"><div><div class="stat-label">本周新纪录</div><div class="stat-value good">${week.pbs}<small>次</small></div></div><div class="stat-sub">只算已确认分数</div></div>
      <div class="card stat-card"><div><div class="stat-label">累计投入</div><div class="stat-value">${esc(fmtDurationCompact(ov.totals.duration_ms).replace(' ', ''))}</div></div><div class="stat-sub">${ov.totals.rounds} 局 · ${ov.totals.projects} 个项目</div></div>
    </div>
    <div class="training-top">
      <section class="card">
        <div class="card-head" style="padding:17px 18px 0;margin-bottom:0"><div><h2>训练日历</h2><div class="card-sub">近半年 · 每一格是一天 · 颜色越深，练得越多</div></div><span class="card-sub">连续 ${cal.streak} 天</span></div>
        <div class="heat-wrap">${heat}<div class="heat-legend"><span>少</span><span class="heat-cell"></span><span class="heat-cell l1"></span><span class="heat-cell l2"></span><span class="heat-cell l3"></span><span class="heat-cell l4"></span><span>多</span></div></div>
      </section>
      ${goalDockHtml}
    </div>
    <div class="two-col">
      <section class="card card-pad">
        <div class="card-head"><div><h2>本周训练计划</h2><div class="card-sub">${guidePlanHtml ? '训练法任务按已导入记录自动统计；也可以在下面自己再定一份本周计划' : '选好项目，再定每个项目要打几局；进度按本周实际记录计算'}</div></div></div>
        ${guidePlanHtml}
        ${guidePlanHtml && plansData.plans.length ? '<div class="plan-section-label">我的本周计划</div>' : ''}
        ${plansData.plans.length ? planRows : `<div class="empty-mini">${guidePlanHtml ? '还没有自定义计划。可以在下面选项目，定下每个项目要打的局数。' : '还没有本周计划。选一两个项目，定下每个项目要打的局数。'}</div>`}
        <div class="inline-form" id="plan-form">
          <div class="field" style="flex:1;min-width:150px"><label for="plan-title">计划名称</label><input id="plan-title" class="input" placeholder="例如：稳定点击 · 本周重点"></div>
          <div class="field"><label for="plan-project">项目</label><select id="plan-project" class="input" style="max-width:180px">${projects.map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join('')}</select></div>
          <div class="field"><label for="plan-rounds">目标局数</label><input id="plan-rounds" class="input" type="number" min="1" max="100" value="10" style="width:82px"></div>
          <button type="button" class="btn small" id="plan-add-item">加入项目</button>
          <div class="draft-chips">${draftHtml}</div>
          <button type="button" class="btn small primary" id="plan-create">创建本周计划</button>
        </div>
      </section>
      <section class="card card-pad">
        <div class="card-head"><div><h2>最近训练时段</h2><div class="card-sub">连续对局间隔不超过 30 分钟，自动归为一段</div></div></div>
        <div class="session-list">${sessionRows || '<div class="empty-mini">还没有训练时段。开始第一局吧。</div>'}</div>
      </section>
    </div>`;
  // 目标小模块：点击/回车展开浮层，在浮层里查看进度、增删目标。
  $$('#view [data-open-goal]').forEach(el => {
    const open = () => openGoalModal(el.dataset.openGoal);
    el.addEventListener('click', open);
    el.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
  });
  $('#plan-add-item').addEventListener('click', () => {
    const pid = Number($('#plan-project').value), n = Math.max(1, Math.min(100, Number($('#plan-rounds').value) || 1));
    if (!pid) return toast('请选择项目', 'error');
    const existing = state.training.draftPlanItems.find(i => i.project_id === pid);
    if (existing) existing.target_rounds = n; else state.training.draftPlanItems.push({ project_id: pid, target_rounds: n });
    renderTraining();
  });
  $$('[data-remove-draft]').forEach(b => b.addEventListener('click', () => { state.training.draftPlanItems.splice(Number(b.dataset.removeDraft), 1); renderTraining(); }));
  $('#plan-create').addEventListener('click', async () => {
    const title = $('#plan-title').value.trim();
    if (!title) return toast('请填写计划名称', 'error');
    if (!state.training.draftPlanItems.length) return toast('请先把至少一个项目加入计划', 'error');
    try { await api('/api/plans', { method: 'POST', body: { title, items: state.training.draftPlanItems } }); state.training.draftPlanItems = []; toast('本周计划已创建'); renderTraining(); } catch (e) { toast(e.message, 'error'); }
  });
  $$('[data-del-plan]').forEach(b => b.addEventListener('click', async () => {
    try { await api(`/api/plans/${b.dataset.delPlan}/delete`, { method: 'POST', body: {} }); renderTraining(); } catch (e) { toast(e.message, 'error'); }
  }));
  $$('[data-open-guide]').forEach(b => b.addEventListener('click', () => {
    state.training.guideId = b.dataset.openGuide; state.training.editingReflection = null; state.training.guideData = null;
    renderTraining();
  }));
  setNavCount(ov.totals.pending + ov.totals.incomplete);
}

/* --------------------------------------------------------------- settings */

const SETTING_LABEL = { extremes: '每个项目保留最高分和最低分', extremes_recent: '极值 + 最近训练', all: '全部保留' };

async function renderSettings() {
  const boot = await api('/api/bootstrap');
  state.boot = boot; state.projects = boot.projects || [];
  const ret = await api('/api/retention');
  const s = boot.settings;
  const counts = ret.counts || {};
  const periodic = ret.periodic || {};
  const keepPeriods = periodic.enabled || [];
  const extraOn = {
    breakthroughs: ret.keep_breakthroughs === undefined ? s.retention_keep_breakthroughs === '1' : Boolean(ret.keep_breakthroughs),
    daily_best: ret.keep_daily_best === undefined ? s.retention_keep_daily_best === '1' : Boolean(ret.keep_daily_best),
  };
  const extraSelected = ['breakthroughs', 'daily_best'].filter(k => extraOn[k]);
  const modeLabel = SETTING_LABEL[s.retention_mode] || s.retention_mode;
  const keptShown = s.retention_mode === 'all' ? (counts.all || 0) : (counts.kept || 0);
  $('#view').innerHTML = `
    <div class="settings-grid">
      <aside class="settings-nav" aria-label="设置分类">
        <a role="button" tabindex="0" data-scroll="set-data">数据位置</a>
        <a role="button" tabindex="0" data-scroll="set-scan">记录来源</a>
        <a role="button" tabindex="0" data-scroll="set-capture">录制与自启</a>
        <a role="button" tabindex="0" data-scroll="set-retention">录像保留</a>
        <a role="button" tabindex="0" data-scroll="set-backup">导出与备份</a>
        <a role="button" tabindex="0" data-scroll="set-about">关于</a>
      </aside>
      <div class="settings-sections">
        <section class="card setting-card" id="set-data">
          <h2>数据位置</h2><p class="setting-desc">数据库、录像、结算截图和日志都放在这里，默认与 AimLog 安装在同一磁盘（不放在程序目录里）。更换位置时会先把现有数据复制并核对到新的空目录，成功后才切换到新位置，并自动删除旧目录（含旧录像、数据库、日志和界面缓存）以释放磁盘空间；迁移成功后窗口会自动重新打开。</p>
          <div class="path-row"><input class="input" id="data-dir-path" value="${esc(boot.data_dir)}" aria-label="数据目录"><button type="button" class="btn small" id="open-data-2">打开文件夹</button></div>
          <div class="path-row" style="margin-top:9px"><input class="input" id="new-data-dir" placeholder="输入新的空白数据目录，例如 D:\\AimLog Data"><button type="button" class="btn small" id="move-data-btn">迁移到这里</button></div>
          <div class="info-box" style="margin-top:11px">当前数据文件夹：<b>${esc(boot.data_dir)}</b><br>默认保存在软件安装所在磁盘根目录的独立 AimLog Data 文件夹里（例如安装在 C 盘即 C:\\AimLog Data），不放在程序目录中。不要手动删除里面的数据库；需要换盘时用上方的“迁移到这里”，新目录必须是空文件夹或尚不存在，迁移完成后旧目录会自动清理。正在录制时不能迁移。</div>
        </section>
        <section class="card setting-card" id="set-scan">
          <h2>记录来源</h2><p class="setting-desc">Aimlabs 和 KovaaK's 会按默认位置自动发现。只有改了安装位置时才需要填写自定义目录；留空就会继续自动发现 Steam 库和默认数据位置。</p>
          <div class="field" style="margin-bottom:10px"><label for="set-aimlabs">Aimlabs Replay JSON 所在目录（可留空）</label><input class="input" id="set-aimlabs" value="${esc(s.aimlabs_replays_dir || '')}" placeholder="…\\LocalLow\\Statespace\\aimlab_tb\\Users\\…\\Replay"></div>
          <div class="field" style="margin-bottom:12px"><label for="set-kovaaks">KovaaK's stats 目录（可留空）</label><input class="input" id="set-kovaaks" value="${esc(s.kovaaks_stats_dir || '')}" placeholder="…\\FPSAimTrainer\\FPSAimTrainer\\stats"></div>
          <div class="toolbar"><div class="filters"><button type="button" class="btn primary" id="save-paths-btn">保存目录</button><button type="button" class="btn" id="scan-settings-btn">立即扫描</button></div><span class="muted small">已导入 Aimlabs ${boot.projects.filter(p => p.game === 'aimlabs').length} 个项目 / KovaaK's ${boot.projects.filter(p => p.game === 'kovaaks').length} 个项目</span></div>
        </section>
        <section class="card setting-card" id="set-capture">
          <h2>录制与开机自启</h2><p class="setting-desc">自动运行是默认状态：登录 Windows 后只出现托盘图标，不弹主窗口、选择框或其他提示。只有你双击快捷方式或点击托盘图标时，主窗口和首次保留选择才会出现。</p>
          <div class="setting-row"><div><div class="name">自动录制两个游戏</div><div class="desc">游戏窗口在前台时启动录制，离开游戏后只保留本局片段</div></div><label class="switch"><input type="checkbox" data-bool-setting="capture_enabled" ${s.capture_enabled === '1' ? 'checked' : ''}><span></span></label></div>
          <div class="setting-row"><div><div class="name">录制录像的声音</div><div class="desc">按下面的“录音来源”把声音录进新片段；关闭后完全静音。不含麦克风，下次开始录制生效</div></div><label class="switch"><input type="checkbox" data-bool-setting="capture_audio_enabled" ${s.capture_audio_enabled !== '0' ? 'checked' : ''}><span></span></label></div>
          <div class="setting-row"><div><div class="name">录音来源</div><div class="desc">默认只录当前游戏自己的声音；也可以改成整个桌面正在播放的全部声音混音。下次开始录制生效</div></div><div class="filters"><select id="set-audio-source" class="input" aria-label="录音来源" style="min-width:178px"><option value="game" ${s.capture_audio_source !== 'desktop' ? 'selected' : ''}>只录这个游戏的声音</option><option value="desktop" ${s.capture_audio_source === 'desktop' ? 'selected' : ''}>整个桌面的声音</option></select></div></div>
          <div class="setting-row"><div><div class="name">开机静默启动（放入托盘）</div><div class="desc">登录 Windows 后自动静默启动到托盘，不弹任何窗口。可以随时在这里关闭</div></div><label class="switch"><input type="checkbox" data-bool-setting="autostart_enabled" ${s.autostart_enabled === '1' ? 'checked' : ''}><span></span></label></div>
          <div class="setting-row"><div><div class="name">自动发现新的结算文件</div><div class="desc">每隔几秒检查 Aimlabs Replay JSON 和 KovaaK's stats CSV</div></div><label class="switch"><input type="checkbox" data-bool-setting="auto_import_enabled" ${s.auto_import_enabled === '1' ? 'checked' : ''}><span></span></label></div>
          <div class="setting-row"><div><div class="name">扫描间隔</div><div class="desc">2–300 秒。只在后台读取文件，不访问网络</div></div><div class="filters"><input id="set-interval" class="input" type="number" min="2" max="300" value="${esc(s.scan_interval_seconds || 5)}" style="width:74px"><span class="muted small">秒</span></div></div>
          <div class="info-box" style="margin-top:10px">画面只录游戏窗口（Windows Graphics Capture）。声音默认<b>只录当前游戏进程的声音</b>，可在上面改成<b>整个桌面的声音</b>（默认播放设备上所有应用的混音）；不采样麦克风、不上传。旧录像不会补音。当前捕获状态：<b id="setting-capture-state">读取中…</b>。首次成功录制后会出现“正在录制”的红色状态点。</div>
        </section>
        <section class="card setting-card" id="set-retention">
          <h2>录像保留</h2><p class="setting-desc">每一局都会先录制、提取和计入统计，再按这里的选择决定是否长期保留视频。统计、结算截图、备注不会随视频清理而消失；分数未确认的局会被保护，不参与清理。</p>
          <div class="setting-row"><div><div class="name">当前方式</div><div class="desc">${s.retention_confirmed === '1' ? '已经由你确认，自动执行下面规则' : '还没有确认：所有录像暂时保留，不会自动清理'}</div></div><div class="filters"><span class="chip">${esc(modeLabel)}</span><button type="button" class="btn small primary" id="set-retention-btn">更改保留方式</button></div></div>
          <div class="stat-row" style="grid-template-columns:repeat(4,minmax(0,1fr));margin:8px 0 2px">
            <div class="card stat-card" style="min-height:76px;background:var(--card-2)"><div><div class="stat-label">有录像的局</div><div class="stat-value" style="font-size:20px">${counts.all || 0}</div></div><div class="stat-sub">可供选择</div></div>
            <div class="card stat-card" style="min-height:76px;background:var(--card-2)"><div><div class="stat-label">规则保留</div><div class="stat-value" style="font-size:20px;color:var(--good)">${keptShown}</div></div><div class="stat-sub">${s.retention_mode === 'all' ? '全部保留' : '命中任一规则'}</div></div>
            <div class="card stat-card" style="min-height:76px;background:var(--card-2)"><div><div class="stat-label">待清理 / 已清理</div><div class="stat-value" style="font-size:20px">${counts.to_clean || 0}</div></div><div class="stat-sub">清掉视频，不删数据</div></div>
            <div class="card stat-card" style="min-height:76px;background:var(--card-2)"><div><div class="stat-label">等待可靠分数</div><div class="stat-value" style="font-size:20px;color:var(--warn)">${counts.held || 0}</div></div><div class="stat-sub">暂不清理</div></div>
          </div>
          <div class="setting-row"><div><div class="name">待清理缓冲期</div><div class="desc">非保留录像先留在待清理区，默认 24 小时后再删，给分数修正留出余地</div></div><div class="filters"><input class="input" id="set-grace" type="number" min="1" max="8760" value="${esc(s.retention_grace_hours || 24)}" style="width:74px"><span class="muted small">小时</span></div></div>
          <div class="setting-row"><div><div class="name">“极值 + 最近训练”的天数</div><div class="desc">最近 N 天内的视频不论分数都暂时保留</div></div><div class="filters"><input class="input" id="set-recent" type="number" min="1" max="3650" value="${esc(s.retention_recent_days || 7)}" style="width:74px"><span class="muted small">天</span></div></div>
          <div class="retention-divider"></div>
          <div class="setting-row"><div><div class="name">额外长期保留（可选，叠加在原方式上）</div><div class="desc">默认关闭。勾选后，命中的录像会在上面的主要保留方式和日/周/月极值之外额外保护；若某局已由其他规则保护，仍只占一份空间，不复制文件（命中不等于净新增）。改分、删局或补录后按当前已确认分数重新判断。</div></div></div>
          <div class="extra-keep-opts" id="extra-keep-opts">${extraKeepCardsHtml(extraSelected)}</div>
          <div class="info-box" style="margin-top:10px"><b>当前命中额外规则 ${counts.extra_kept || 0} 局：</b>历史最高分突破 ${counts.pb_breakthrough || 0} 局，每日最佳录像 ${counts.daily_best_lock || 0} 局。同一局可同时命中，只占一份空间；命中数不等于净新增，已开启“每日最高/最低”时，每日最佳通常已被其中最高覆盖。仅统计当前仍有录像的局；之前已清理或本来没有录像的旧纪录不会补回视频。${s.retention_mode === 'all' ? '当前主要方式为“全部保留”，额外规则不会改变保留数量。' : ''}${s.retention_mode === 'extremes_recent' ? '当前方式包含“最近训练”，近期录像本来就在保留期内；额外规则主要在录像超出近期天数后发挥作用。' : ''}</div>
          <div class="filters" style="margin-top:9px"><button type="button" class="btn primary" id="save-extra-keep">保存额外保留选项</button><span class="muted small">启用只会增加保护；停用后不会立即删除，仍按缓冲期处理。</span></div>
          <div class="retention-divider"></div>
          <div class="setting-row"><div><div class="name">按日 / 周 / 月保存极值录像</div><div class="desc">每个项目在自然日、周（周一到周日）、月里，各保留有录像且分数已确认的最高、最低一局；和上面的“每日项目最佳”不同，这里的“每日”按有录像的局同时保留最高和最低两局。多层同时命中只占一份空间，不会复制录像。每个周期都按当前已确认分数动态重算，周期结束不会冻结名单。</div></div></div>
          <div class="period-keep-opts" id="period-keep-opts">
            ${[['day', '每日最高/最低录像'], ['week', '每周最高/最低录像'], ['month', '每月最高/最低录像']].map(([k, l]) => `<label class="period-keep-opt"><input type="checkbox" value="${k}" ${keepPeriods.includes(k) ? 'checked' : ''}><span>${l}</span></label>`).join('')}
          </div>
          <div class="info-box" style="margin-top:10px"><b>当前周期极值保护 ${periodic.period_rounds || 0} 局（去重）。</b>${periodic.avg_clip_bytes ? `按最近录像平均约 ${fmtBytes(periodic.avg_clip_bytes)} 一段，估算每月新增约 ${periodic.estimated_monthly_clips || 0} 段、${fmtBytes(periodic.estimated_monthly_bytes || 0)}。` : '目前还没有带录像的对局可用于估算占用。'}这只是按最近 28 天节奏对周期极值的估算（不含历史突破与每日最佳），不是清理承诺。<b>周/月复盘若要包含每天保留的两段录像，必须启用“每日”；只开周/月不会补齐每天的录像。</b></div>
          <div class="filters" style="margin-top:9px"><button type="button" class="btn primary" id="save-period-keep">保存周期极值选项</button><span class="muted small">启用只会增加保护；停用后按原缓冲期处理，不会立刻删除。</span></div>
          <div class="note-box" style="margin-top:10px">当前有 ${counts.to_clean || 0} 个视频会在缓冲期后进入清理，${counts.held || 0} 个因为分数未确认而暂时受保护。已收藏的录像，以及命中任一已启用保留规则的录像，不会被自动清理；某项规则停用后，原受保护录像按缓冲期重新判断。</div>
        </section>
        <section class="card setting-card" id="set-backup">
          <h2>导出与备份</h2><p class="setting-desc">备份是你的数据保险。CSV 适合放进 Excel；完整备份包含数据库和全部明细，可选是否把录像一起打包。</p>
          <div class="filters"><a class="btn small primary" href="/api/export/rounds.csv">导出对局 CSV</a><a class="btn small" href="/api/export/backup.zip">备份数据库和明细</a><a class="btn small" href="/api/export/backup.zip?videos=1">完整备份（含录像）</a></div>
          <div class="info-box" style="margin-top:11px">退出软件时会再自动备份一次数据库，最多保留最近 10 份在数据目录的 <code>backups</code> 文件夹。录像文件较大，含录像的完整备份可能需要一些时间。</div>
        </section>
        <section class="card setting-card" id="set-about">
          <h2>关于 AimLog</h2><p class="setting-desc">本地优先的瞄准训练记录与复盘工具，支持 Aimlabs 和 KovaaK's。没有账号、云同步或遥测。</p>
          <div class="about-line"><span>AimLog 版本</span><span class="num">v${esc(boot.version)}</span></div>
          <div class="about-line" style="margin-top:6px"><span>离线识别</span><span>Windows 本地 OCR · 不发送截图</span></div>
        </section>
      </div>
    </div>`;
  $$('.settings-nav a').forEach(a => a.addEventListener('click', () => document.getElementById(a.dataset.scroll)?.scrollIntoView({ behavior: 'smooth', block: 'start' })));
  $('#open-data-2').addEventListener('click', async () => { try { await api('/api/ui/open-data', { method: 'POST', body: {} }); } catch (e) { toast(e.message, 'error'); } });
  $('#move-data-btn').addEventListener('click', async () => {
    const p = $('#new-data-dir').value.trim();
    if (!p) return toast('请输入新的数据目录', 'error');
    if (!(await uiConfirm('将把全部数据复制并核对到新的空目录，切换成功后自动删除旧目录（含旧录像、数据库、日志和界面缓存），以便释放磁盘空间；此操作不可撤销。正在录制时请先结束游戏。', { title: '迁移数据目录', confirmText: '迁移并清理旧目录' }))) return;
    try { const res = await api('/api/settings/data-dir', { method: 'POST', body: { path: p } }); toast('迁移成功，正在自动清理旧目录并重新打开窗口…'); await loadBoot(); renderSettings(); } catch (e) { toast(e.message, 'error'); }
  });
  $('#save-paths-btn').addEventListener('click', async () => {
    try { await api('/api/settings', { method: 'POST', body: { values: { aimlabs_replays_dir: $('#set-aimlabs').value.trim(), kovaaks_stats_dir: $('#set-kovaaks').value.trim() } } }); toast('目录设置已保存'); } catch (e) { toast(e.message, 'error'); }
  });
  $('#scan-settings-btn').addEventListener('click', scanNow);
  $$('[data-bool-setting]').forEach(cb => cb.addEventListener('change', async () => {
    const key = cb.dataset.boolSetting;
    try { await api('/api/settings', { method: 'POST', body: { values: { [key]: cb.checked } } }); toast((cb.checked ? '已开启 ' : '已关闭 ') + ({ capture_enabled: '自动录制', capture_audio_enabled: '录像声音', autostart_enabled: '开机静默启动', auto_import_enabled: '自动扫描' }[key] || key)); } catch (e) { cb.checked = !cb.checked; toast(e.message, 'error'); }
  }));
  $('#set-audio-source')?.addEventListener('change', async e => {
    try {
      await api('/api/settings', { method: 'POST', body: { values: { capture_audio_source: e.target.value } } });
      toast('录音来源已保存：' + (e.target.value === 'desktop' ? '整个桌面的声音' : '只录这个游戏的声音') + '（下次开始录制生效）');
    } catch (err) { toast(err.message, 'error'); }
  });
  const saveNumber = async (el, key, label) => {
    el.addEventListener('change', async () => {
      try { await api('/api/settings', { method: 'POST', body: { values: { [key]: el.value } } }); toast(label + '已保存'); } catch (e) { toast(e.message, 'error'); }
    });
  };
  saveNumber($('#set-interval'), 'scan_interval_seconds', '扫描间隔');
  saveNumber($('#set-grace'), 'retention_grace_hours', '缓冲期');
  saveNumber($('#set-recent'), 'retention_recent_days', '近期保留天数');
  $('#set-retention-btn').addEventListener('click', () => openRetentionModal(false));
  $('#extra-keep-opts')?.addEventListener('change', e => {
    if (e.target.matches('[data-extra-keep]')) e.target.closest('.extra-keep-opt')?.classList.toggle('checked', e.target.checked);
  });
  $('#save-extra-keep')?.addEventListener('click', async () => {
    const picked = $$('#extra-keep-opts [data-extra-keep]:checked').map(x => x.value);
    const body = { breakthroughs: picked.includes('breakthroughs'), daily_best: picked.includes('daily_best') };
    try {
      await api('/api/retention/options', { method: 'POST', body });
      state.boot = await api('/api/bootstrap');
      toast('额外保留选项已保存：' + (picked.length ? picked.map(k => k === 'breakthroughs' ? '历史最高分突破' : '每日项目最佳').join('、') : '已全部关闭'));
      await renderSettings();
    } catch (err) { toast(err.message, 'error'); }
  });
  $('#save-period-keep')?.addEventListener('click', async () => {
    const periods = $$('#period-keep-opts input:checked').map(x => x.value);
    try {
      const res = await api('/api/retention/periodic', { method: 'POST', body: { periods } });
      state.boot = await api('/api/bootstrap');
      toast('周期极值保存选项已保存：' + (periods.length ? periods.map(p => PERIOD_LABEL[p]).join('、') : '已全部关闭'));
      await renderSettings();
    } catch (err) { toast(err.message, 'error'); }
  });
  api('/api/capture/status').then(st => {
    const e = $('#setting-capture-state');
    if (!e) return;
    let text = st.recording ? (st.audio?.active ? (st.audio.source === 'game' ? '正在录制（仅游戏声音）' : '正在录制（整个桌面声音）') : '正在录制（仅画面）') : (st.enabled ? '等待游戏' : '已暂停');
    if (!st.recording && st.audio?.state === 'failed' && st.audio?.error) text += `；声音不可用：${st.audio.error}`;
    else if (st.enabled && st.audio?.enabled === false) text += '；录像声音已关闭';
    else if (st.enabled && st.audio?.enabled !== false) text += `；将录${st.audio?.source === 'desktop' ? '整个桌面声音' : '游戏声音'}`;
    e.textContent = text;
  }).catch(() => {});
}

/* ------------------------------------------------------------ round modal */

function metricInputValue(v, m, fixedDigits = null) {
  if (v === null || v === undefined) return '';
  const dec = Math.min(6, Math.max(0, Number(m.decimals ?? 2)));
  const digits = fixedDigits === null ? dec : Math.min(6, Math.max(0, Number(fixedDigits)));
  let s = Number(v).toFixed(digits);
  if (fixedDigits !== null) return s;
  if (s.includes('.')) s = s.replace(/0+$/, '').replace(/\.$/, '');
  return s;
}
function renderMetricCell(m, game) {
  const val = m.value !== null && m.value !== undefined ? metricInputValue(m.value, m, m.key === 'score' && game === 'kovaaks' ? 2 : null) : '';
  const conf = m.confidence !== null && m.confidence !== undefined ? ` · 置信 ${Math.round(m.confidence * 100)}%` : '';
  return `<div class="metric-cell ${m.state === 'pending' ? 'pending-cell' : ''}" title="${esc(m.raw_text || m.label)}">
    <div class="metric-name"><div class="metric-label">${esc(m.label)}</div><div class="metric-source ${m.state === 'pending' ? 'source-pending' : ''}">${esc(stateLabel(m.state))} · ${esc(sourceLabel(m.source))}${esc(conf)}</div></div>
    <div class="metric-input-wrap"><input class="metric-input ${m.state === 'pending' || m.state === 'missing' ? 'pending-value' : ''}" data-metric-key="${esc(m.key)}" inputmode="decimal" value="${esc(val)}" placeholder="未识别" aria-label="${esc(m.label)}"><span class="metric-unit">${esc(m.unit || '')}</span></div>
  </div>`;
}

/* ------------------------------------------------------- round performance */

function roundTimelineSvg(series, key, opts = {}) {
  const points = (series || []).map(p => ({ x: Math.max(0, Number(p.t_ms) || 0), y: Number(p[key]) }))
    .filter(p => Number.isFinite(p.y));
  if (!points.length) return '';
  const W = 860, H = 176, L = 50, R = 14, T = 14, B = 28;
  const plotW = W - L - R, plotH = H - T - B;
  const xMax = Math.max(1, points[points.length - 1].x);
  let yMin = opts.percent || opts.zero ? 0 : Math.min(...points.map(p => p.y));
  let yMax = Math.max(...points.map(p => p.y));
  if (opts.percent) { yMin = 0; yMax = 100; }
  if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) { yMin = 0; yMax = 1; }
  if (yMax <= yMin) yMax = yMin + 1;
  const sx = x => L + (Math.min(Math.max(0, x), xMax) / xMax) * plotW;
  const sy = y => T + plotH - ((Math.min(Math.max(y, yMin), yMax) - yMin) / (yMax - yMin)) * plotH;
  const grid = [];
  for (let i = 0; i <= 3; i++) {
    const value = yMin + (yMax - yMin) * (i / 3);
    const y = sy(value);
    grid.push(`<line class="timeline-grid" x1="${L}" y1="${y.toFixed(1)}" x2="${W - R}" y2="${y.toFixed(1)}"></line>`);
    grid.push(`<text class="timeline-axis-label" x="${L - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end">${esc(opts.fmtValue ? opts.fmtValue(value) : fmtNum(value, 1))}</text>`);
  }
  const xLabels = [0, 0.5, 1].map(frac => {
    const t = Math.round(xMax * frac);
    return `<text class="timeline-axis-label" x="${sx(t).toFixed(1)}" y="${H - 8}" text-anchor="${frac === 0 ? 'start' : frac === 1 ? 'end' : 'middle'}">${esc(fmtNum(t / 1000, 1))} 秒</text>`;
  }).join('');
  const poly = points.map(p => `${sx(p.x).toFixed(2)},${sy(p.y).toFixed(2)}`).join(' ');
  const markers = (opts.markers || []).map(ms => {
    const x = sx(Number(ms)).toFixed(1);
    return `<line class="timeline-kill-mark" x1="${x}" y1="${T + plotH}" x2="${x}" y2="${T + plotH - 7}"></line>`;
  }).join('');
  const last = points[points.length - 1];
  return `<svg class="timeline-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(opts.label || '局内表现时间线')}">
    ${grid.join('')}
    <line class="timeline-axis" x1="${L}" y1="${T + plotH}" x2="${W - R}" y2="${T + plotH}"></line>
    <line class="timeline-axis" x1="${L}" y1="${T}" x2="${L}" y2="${T + plotH}"></line>
    ${xLabels}
    ${markers}
    <polyline class="timeline-line ${esc(opts.className || '')}" points="${poly}"></polyline>
    <circle class="timeline-last" cx="${sx(last.x).toFixed(1)}" cy="${sy(last.y).toFixed(1)}" r="3">
      <title>${esc(opts.label || '')}：${esc(opts.fmtValue ? opts.fmtValue(last.y) : fmtNum(last.y, 1))}</title>
    </circle>
  </svg>`;
}

function renderRoundTimeline(box, data) {
  const statusLabels = { missing: '暂无可用时间线', error: '表现文件无法读取', unverified: '未通过结算校验', unsupported: '暂无这局的时间线' };
  if (!data || !data.available) {
    const reason = data?.reason || '找不到这一局可用的表现事件。';
    box.innerHTML = `<div class="timeline-title-row"><h3>这一局的游戏表现时间线</h3><span class="timeline-kicker">本机表现文件</span></div>
      <div class="timeline-unavailable"><b>${esc(statusLabels[data?.status] || '暂无可用时间线')}</b><span>${esc(reason)}</span></div>`;
    return;
  }
  const validation = data.validation || {};
  const sv = validation.score || {}, kv = validation.kills || {};
  const buckets = data.buckets || [];
  const scoreChart = roundTimelineSvg(data.series || [], 'score', {
    zero: true, label: '累计分数随时间变化', fmtValue: v => fmtNum(v, 1),
    markers: buckets.filter(b => Number(b.kills_delta) > 0).map(b => Number(b.end_ms)),
  });
  let accuracyChart = '';
  if (data.shot_counts_reconciled) {
    const accuracySeries = (data.series || []).filter(p => Number(p.shots) > 0)
      .map(p => ({ t_ms: p.t_ms, accuracy: Number(p.hits) / Number(p.shots) * 100 }));
    accuracyChart = roundTimelineSvg(accuracySeries, 'accuracy', {
      percent: true, label: '累计命中率随时间变化', fmtValue: v => `${fmtNum(v, 0)}%`, className: 'good',
    });
  }
  const rows = buckets.map(b => {
    const accuracy = b.accuracy_pct === null || b.accuracy_pct === undefined ? '—' : `${fmtNum(b.accuracy_pct, 1)}%`;
    return `<tr><td>${fmtNum(Number(b.start_ms) / 1000, 1)}–${fmtNum(Number(b.end_ms) / 1000, 1)} 秒</td><td class="num">${fmtScore(Number(b.score_delta), 'kovaaks')}</td><td class="num">${Number(b.kills_delta) || 0}</td>${data.shot_counts_reconciled ? `<td class="num">${accuracy}</td>` : ''}</tr>`;
  }).join('');
  const notes = (data.notes || []).map(note => `<li>${esc(note)}</li>`).join('');
  box.innerHTML = `<div class="timeline-title-row"><h3>这一局的游戏表现时间线</h3><span class="timeline-kicker">KovaaK's · 本机表现文件</span></div>
    <div class="timeline-facts"><span><b>${fmtNum(data.event_count || 0)}</b> 个事件</span><span>分数对账 ${sv.matches ? '✓ 一致' : '未通过'}</span><span>击杀对账 ${kv.matches ? '✓ 一致' : '未通过'}</span><span>${data.shot_counts_reconciled ? '射数 / 命中已对账' : '射数 / 命中未纳入'}</span></div>
    <div class="timeline-chart-block"><div class="timeline-chart-title">累计得分 <span>红色短刻线为击杀时间点</span></div>${scoreChart}</div>
    ${accuracyChart ? `<div class="timeline-chart-block"><div class="timeline-chart-title">累计命中率 <span>仅展示与结算对账成功的局</span></div>${accuracyChart}</div>` : ''}
    <details class="timeline-table-wrap"><summary>查看 ${buckets.length} 个时间桶</summary>
      <div class="timeline-table-scroll"><table class="timeline-table"><thead><tr><th>时间</th><th>分数增量</th><th>击杀</th>${data.shot_counts_reconciled ? '<th>命中率</th>' : ''}</tr></thead><tbody>${rows}</tbody></table></div>
    </details>
    <ul class="timeline-notes">${notes}</ul>`;
}

async function loadRoundTimeline(roundId) {
  const box = $('#round-timeline');
  if (!box) return;
  try {
    const data = await api('/api/rounds/' + roundId + '/performance');
    if (!box.isConnected || Number(box.dataset.roundId) !== Number(roundId)) return;
    renderRoundTimeline(box, data);
  } catch (e) {
    if (!box.isConnected) return;
    box.innerHTML = `<div class="timeline-title-row"><h3>这一局的游戏表现时间线</h3><span class="timeline-kicker">本机表现文件</span></div>
      <div class="timeline-unavailable"><b>暂时无法读取表现时间线</b><span>${esc(e.message || '请稍后重试')}</span></div>`;
  }
}

function motionStatText(s, unit = 'cm/s', digits = 1) {
  if (!s || !s.n || s.median === null || s.median === undefined) return '—';
  const p90 = s.p90 !== null && s.p90 !== undefined ? ` · P90 ${fmtFixed(s.p90, digits)}` : '';
  return `${fmtFixed(s.median, digits)} ${unit}${p90}`;
}

function renderRoundMotion(box, d) {
  const head = `<div class="timeline-title-row"><h3>鼠标动作 · Raw Input</h3><span class="timeline-kicker">本机相对位移 · 速度代理，不是物理力度</span></div>`;
  if (!d.available) {
    box.innerHTML = `${head}<div class="timeline-unavailable"><b>这一局没有鼠标动作证据</b><span>${esc(d.reason || '等待本机 Raw Input 数据')}</span></div>`;
    return;
  }
  const s = d.summary || {};
  const cal = d.calibration || {};
  const pre = s.pre_click_speed_cm_s || {};
  const peak = s.peak_speed_30ms_cm_s || {};
  const settle = s.settle_ms_when_stopped || {};
  const eff = s.path_efficiency || {};
  const dpiNote = cal.dpi_source === 'kovaaks_csv_footer' ? '按 CSV DPI' : 'CSV DPI 不可用，按默认 DPI';
  box.innerHTML = `${head}
    <div class="motion-grid">
      <div class="motion-metric"><span>左键次数</span><b>${fmtNum(s.clicks, 0)}</b><small>本局时间范围内收到的按下</small></div>
      <div class="motion-metric"><span>点击前仍在移动</span><b>${fmtFixed(s.clicks_moving_at_click_pct || 0, 1)}%</b><small>${fmtNum(s.clicks_moving_at_click || 0, 0)} / ${fmtNum(s.clicks, 0)} 次 · 前 40ms ≥ ${fmtNum(cal.moving_threshold_cm_s || 3, 0)}cm/s</small></div>
      <div class="motion-metric"><span>点击前 40ms 速度</span><b>${motionStatText(pre)}</b><small>中位数 · P90；停下才点的枪记 0</small></div>
      <div class="motion-metric"><span>动作峰值（30ms 窗口）</span><b>${motionStatText(peak)}</b><small>更高的速度≈更猛地移动；不是测力计</small></div>
      <div class="motion-metric"><span>停下到点击</span><b>${settle.n ? settleStat(settle) : '—'}</b><small>只统计按下前已低于阈值的枪</small></div>
      <div class="motion-metric"><span>路径效率 · 短时反向</span><b>${eff.n ? fmtFixed(eff.median, 2) : '—'} · ${fmtFixed(s.clicks_with_short_reversal_pct || 0, 1)}%</b><small>净位移/路径长度；反向≠一定过冲</small></div>
    </div>
    <div class="motion-meta">本局估算鼠标行程 <b>${fmtNum(s.total_mouse_travel_cm || 0, 1)} cm</b>（${dpiNote} ${fmtNum(cal.dpi || 1600, 0)} 估算；原始计数和实际鼠标垫距离未单独标定）。${d.raw_events ? `记录 ${fmtNum(d.raw_events, 0)} 条 Raw Input 消息。` : ''}</div>
    <details class="motion-details"><summary>这些数字能说明什么、不能说明什么</summary>
      <ul>${(d.limitations || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>
      <p>${esc(cal.note || '')}</p>
    </details>`;
}

function settleStat(s) {
  const v = s.median;
  if (v === null || v === undefined) return '—';
  return `${fmtNum(v, 0)} ms`;
}

async function loadRoundMotion(roundId) {
  const box = $('#round-motion');
  if (!box) return;
  try {
    const data = await api('/api/rounds/' + roundId + '/motion');
    if (!box.isConnected || Number(box.dataset.roundId) !== Number(roundId)) return;
    renderRoundMotion(box, data);
  } catch (e) {
    if (!box.isConnected) return;
    box.innerHTML = `<div class="timeline-title-row"><h3>鼠标动作 · Raw Input</h3></div><div class="timeline-unavailable"><b>暂时读不到本机鼠标动作证据</b><span>${esc(e.message || '请稍后重试')}</span></div>`;
  }
}

async function openRound(id) {
  const root = $('#modal-root');
  root.innerHTML = `<div class="modal-backdrop" data-close-overlay="1"><div class="modal narrow"><div class="modal-body"><div class="loading">正在打开这一局…</div></div></div></div>`;
  try {
    const data = await api('/api/rounds/' + id);
    renderRoundModal(data.round);
  } catch (e) { closeModal(false); toast(e.message, 'error'); }
}
function renderRoundModal(r) {
  const root = $('#modal-root');
  const mets = Object.values(r.metrics || {});
  mets.sort((a, b) => (b.primary - a.primary) || ((a.key === 'score' ? -1 : 0) - (b.key === 'score' ? -1 : 0)) || a.label.localeCompare(b.label));
  const primary = mets.filter(m => m.primary && m.key !== 'score');
  const scoreMetric = mets.find(m => m.key === 'score') || { key: 'score', label: '分数', unit: '分', direction: 'higher', decimals: 0, primary: true, value: null, state: 'missing', source: 'manual', confidence: null };
  const extras = mets.filter(m => !m.primary);
  const pendingMetrics = mets.filter(m => m.state === 'pending');
  const configEntries = Object.entries(r.config || {}).filter(([k, v]) => v !== '' && v !== null && v !== undefined && !['category'].includes(k));
  const cfgLabels = { input_device: '输入设备', dpi: 'DPI', fov: 'FOV', resolution: '分辨率', horizontal_sensitivity: '水平灵敏度', vertical_sensitivity: '垂直灵敏度', sensitivity_scale: '灵敏度换算', average_fps: '平均帧率', mode: '模式', task_id: '任务 ID', app_version: 'Aimlabs 版本', sensitivity_increment: '灵敏度步进' };
  const changes = (r.changes || []).slice(0, 6).map(c => `${esc(fmtDateTime(c.changed_at))} · ${esc(c.field_key)} · ${esc(sourceLabel(c.source))}${c.old_value !== null ? ' · 由 ' + esc(c.old_value) + ' 改为 ' + esc(c.new_value) : ' · ' + esc(c.new_value)}`).join('<br>');
  const videoBox = r.video_state === 'available' && r.video_path
    ? `<video controls preload="metadata" src="/media/${esc(r.video_path)}"></video>`
    : `<div class="video-empty"><strong>这一局没有可播放的录像</strong><br><span style="font-size:11px;color:var(--faint)">${r.video_state === 'removed' ? '录像已按你的保留策略清理；对局记录和结算仍在。' : '可能是游戏开始前 AimLog 还没运行，或这局来自历史导入。'}</span></div>`;
  const shot = r.screenshot_path ? `<img class="evidence-shot" src="/media/${esc(r.screenshot_path)}" alt="结算截图">` : '';
  root.innerHTML = `<div class="modal-backdrop" data-close-overlay="1"><div class="modal" role="dialog" aria-modal="true" aria-label="对局详情">
    <div class="modal-head"><div><h2>${esc(r.project_name)}</h2><div class="modal-sub">${gameTag(r.game)} <span>${esc(fmtDateTime(r.ended_at))}</span><span>·</span><span>${esc(fmtDuration(r.duration_ms))}</span>${statusTag(r)} ${keepTags(r)}</div></div><button type="button" class="modal-close" data-close="1" aria-label="关闭">×</button></div>
    <div class="modal-body"><div class="detail-grid">
      <div>
        <div class="video-box">${videoBox}</div>
        ${shot}
        <div class="evidence-note">${r.source === 'ocr' || r.screenshot_path ? '结算截图和对局记录一起保留；点击左侧指标数值可对照截图修改，修改后会立刻重算曲线和个人最佳。' : '修改指标时请以游戏结算页为准。输入新数值后按 Enter 或移开鼠标即可保存。'}</div>
        <div class="detail-actions">
          ${pendingMetrics.length ? `<button type="button" class="btn small primary" id="round-confirm-pending">对照截图，确认 ${pendingMetrics.length} 项待确认</button>` : ''}
          <button type="button" class="btn primary coach-cta" id="round-ai-coach">用 AI 复盘这一局</button>
          <button type="button" class="btn small" id="round-ocr">从当前结算窗口识别</button>
          <button type="button" class="btn small" id="round-favorite">${r.pinned ? '★ 取消收藏' : '☆ 收藏这局录像'}</button>
          <button type="button" class="btn small danger" id="round-delete">删除这一局</button>
        </div>
        <div class="detail-section">
          <h3>标签和复盘备注</h3>
          <div class="field"><input class="input" id="round-tags" placeholder="用逗号分隔，例如：热身，点击，本周目标" value="${esc((r.tags || []).join('，'))}"></div>
          <div class="field" style="margin-top:8px"><textarea class="input" id="round-notes" placeholder="记下这一局发现的问题、鼠标手感或下次要试的事…">${esc(r.notes || '')}</textarea></div>
          <div style="margin-top:8px"><button type="button" class="btn small primary" id="round-save-text">保存备注</button></div>
        </div>
      </div>
      <div>
        <div class="detail-section"><h3>游戏给出的总结 · 点击数值可修改</h3><div class="metric-grid">${renderMetricCell(scoreMetric, r.game)}${primary.map(m => renderMetricCell(m, r.game)).join('')}</div></div>
        ${extras.length ? `<details class="detail-section" style="margin-top:12px"><summary class="muted small" style="cursor:pointer">其他识别出的指标（${extras.length}）</summary><div class="metric-grid" style="margin-top:8px">${extras.map(m => renderMetricCell(m, r.game)).join('')}</div></details>` : ''}
        <div class="detail-section"><h3>这一局的信息</h3><div class="detail-meta">
          <div><span>来源</span><span>${esc(sourceLabel(r.source))}</span></div><div><span>状态</span><span>${esc(stateLabel(r.score_state || 'missing'))}</span></div>
          <div><span>开始</span><span>${esc(fmtDateTime(r.started_at))}</span></div><div><span>结束</span><span>${esc(fmtDateTime(r.ended_at))}</span></div>
          <div><span>录像</span><span>${r.video_state === 'available' ? '可播放' : r.video_state === 'removed' ? '已清理' : '无'}</span></div><div><span>收藏</span><span>${r.pinned ? '是（不会自动清理）' : '否'}</span></div>
          ${r.auto_keep?.length ? `<div><span>自动保留</span><span>${r.auto_keep.map(x => keepReasonLabelFor(r, x)).join('、')}</span></div>` : ''}
          ${configEntries.map(([k, v]) => `<div><span>${esc(cfgLabels[k] || k)}</span><span>${esc(String(v))}</span></div>`).join('')}
        </div></div>
        ${changes ? `<details class="detail-section"><summary class="muted small" style="cursor:pointer">修改记录（最近 ${Math.min(6, r.changes.length)} 条）</summary><div class="changes-list" style="margin-top:7px">${changes}</div></details>` : ''}
      </div>
    </div>
    <div class="detail-section round-timeline-section" id="round-timeline" data-round-id="${r.id}" aria-live="polite">
      <div class="timeline-title-row"><h3>这一局的游戏表现时间线</h3><span class="timeline-kicker">${r.game === 'kovaaks' ? "KovaaK's · 本机表现文件" : '本机表现文件'}</span></div>
      <div class="timeline-loading">正在读取本局表现事件…</div>
    </div>
    <div class="detail-section round-timeline-section" id="round-motion" data-round-id="${r.id}" aria-live="polite">
      <div class="timeline-title-row"><h3>鼠标动作 · Raw Input</h3><span class="timeline-kicker">本机相对位移 · 速度代理，不是物理力度</span></div>
      <div class="timeline-loading">正在读取本局鼠标输入…</div>
    </div></div>
  </div></div>`;
  const backdrop = $('.modal-backdrop', root);
  backdrop.addEventListener('click', e => { if (e.target === backdrop) closeModal(); });
  $('[data-close]', root).addEventListener('click', () => closeModal());
  $('#round-ai-coach', root).addEventListener('click', () => {
    state.coach.tab = 'single';
    state.coach.roundId = r.id;
    state.coach.reviewId = null;
    state.coach.reviews = [];
    closeModal(false);
    if (location.hash === '#coach') { renderView(); } else { location.hash = 'coach'; }
  });
  const saveMetric = async (input) => {
    const key = input.dataset.metricKey, val = input.value.trim();
    if (val === '') return;
    try {
      const res = await api(`/api/rounds/${r.id}/metric`, { method: 'POST', body: { key, value: val } });
      toast(`${res.round.metrics[key]?.label || key} 已更新，统计已重算`);
      renderRoundModal(res.round);
    } catch (e) { toast(e.message, 'error'); }
  };
  $$('.metric-input', root).forEach(inp => {
    inp.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); inp.blur(); } });
    let last = inp.value;
    inp.addEventListener('change', () => { if (inp.value.trim() !== last) saveMetric(inp); });
  });
  $('#round-save-text', root).addEventListener('click', async () => {
    try { const res = await api(`/api/rounds/${r.id}/update`, { method: 'POST', body: { tags: $('#round-tags', root).value, notes: $('#round-notes', root).value } }); toast('备注和标签已保存'); renderRoundModal(res.round); } catch (e) { toast(e.message, 'error'); }
  });
  $('#round-favorite', root).addEventListener('click', async () => {
    try { const res = await api(`/api/rounds/${r.id}/favorite`, { method: 'POST', body: { value: !r.pinned } }); toast(res.round.pinned ? '已收藏，这局录像不会自动清理' : '已取消收藏'); renderRoundModal(res.round); } catch (e) { toast(e.message, 'error'); }
  });
  $('#round-confirm-pending', root)?.addEventListener('click', async () => {
    if (!(await uiConfirm('确认这些用虚线标出的待确认数值与结算截图一致？确认后它们会进入统计和曲线。', { title: '确认待定数值', confirmText: '确认' }))) return;
    try { const res = await api(`/api/rounds/${r.id}/confirm`, { method: 'POST', body: {} }); toast('待确认数值已确认'); renderRoundModal(res.round); } catch (e) { toast(e.message, 'error'); }
  });
  $('#round-ocr', root).addEventListener('click', async e => {
    const btn = e.currentTarget; btn.disabled = true; btn.textContent = '正在识别…';
    try {
      const res = await api(`/api/ocr/${r.id}/window`, { method: 'POST', body: {} });
      const m = res.merge || {};
      if (res.fields?.length) toast(`识别完成：确认 ${m.accepted?.length || 0} 项，待确认 ${m.pending?.length || 0} 项${m.conflicts?.length ? `，与已有数据冲突 ${m.conflicts.length} 项` : ''}`);
      else toast(res.ocr_error || '当前结算窗口里没有识别到清晰的分数或指标，请用下方输入框手动填写', 'error');
      openRound(r.id);
    } catch (err) { toast(err.message, 'error'); btn.disabled = false; btn.textContent = '从当前结算窗口识别'; }
  });
  $('#round-delete', root).addEventListener('click', async () => {
    if (!(await uiConfirm('删除这一局？成绩和备注会从历史中移除，已保存的录像文件也会删除。此操作不能撤销。', { title: '删除这一局', confirmText: '删除' }))) return;
    try { await api(`/api/rounds/${r.id}/delete`, { method: 'POST', body: { delete_video: true, delete_screenshot: true } }); closeModal(false); toast('这一局已删除'); renderView(); } catch (e) { toast(e.message, 'error'); }
  });
  loadRoundTimeline(r.id);
  loadRoundMotion(r.id);
}

/* --------------------------------------------------------------- AI 复盘 */

const COACH_EFFORT_LABEL = { none: '关闭思考', low: '低', high: '高', max: '最高', default: '模型默认' };
const COACH_SEVERITY = { high: ['高', 'coach-sev-high'], medium: ['中', 'coach-sev-medium'], low: ['低', 'coach-sev-low'] };
const GROUP_KIND_LABEL = { progress: '进步', regression: '退步/风险', pattern: '重复模式', difference: '差异' };
const GROUP_CONFIDENCE = { high: '依据较强', medium: '中等把握', low: '初步观察' };

// 结论优先：数据依据与数据边界默认折叠，需要核对时再展开。
function reviewDataHtml(text) {
  const body = String(text == null ? '' : text).trim();
  if (!body) return '';
  return `<details class="review-data"><summary>查看数据依据</summary><div class="review-data-body">${esc(body)}</div></details>`;
}

function reviewLimitsHtml(label, items) {
  const list = (items || []).filter(x => String(x == null ? '' : x).trim());
  if (!list.length) return '';
  return `<details class="coach-limits review-limits"><summary><b>${esc(label)}</b></summary><ul>${list.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>`;
}

function reviewStaleLabel(r) {
  return ((r && r.stale_reasons) || []).join('；').includes('旧版') ? '旧版' : '来源已变';
}

function coachTabsHtml() {
  const tab = ['single', 'group', 'auto', 'coach'].includes(state.coach.tab) ? state.coach.tab : 'single';
  return `<div class="coach-tabs" role="tablist" aria-label="AI 复盘类型">
    <button type="button" role="tab" aria-selected="${tab === 'single'}" class="${tab === 'single' ? 'active' : ''}" data-coach-tab="single">单局复盘</button>
    <button type="button" role="tab" aria-selected="${tab === 'group'}" class="${tab === 'group' ? 'active' : ''}" data-coach-tab="group">对比 / 周期</button>
    <button type="button" role="tab" aria-selected="${tab === 'auto'}" class="${tab === 'auto' ? 'active' : ''}" data-coach-tab="auto">自动复盘</button>
    ${state.coach.hasGuide ? `<button type="button" role="tab" aria-selected="${tab === 'coach'}" class="${tab === 'coach' ? 'active' : ''}" data-coach-tab="coach">教练对照</button>` : ''}
  </div>`;
}

function bindCoachTabs(root = document) {
  $$('[data-coach-tab]', root).forEach(btn => btn.addEventListener('click', () => {
    const next = btn.dataset.coachTab;
    state.coach.tab = ['group', 'coach', 'auto'].includes(next) ? next : 'single';
    clearCoachTimers();
    renderCoach();
  }));
}

function clearCoachTimers() {
  if (state.coach?.pollTimer) { clearInterval(state.coach.pollTimer); state.coach.pollTimer = null; }
  if (state.coach?.groupPollTimer) { clearInterval(state.coach.groupPollTimer); state.coach.groupPollTimer = null; }
  if (state.coach?.coachPollTimer) { clearInterval(state.coach.coachPollTimer); state.coach.coachPollTimer = null; }
  if (state.coach?.refreshTimer) { clearInterval(state.coach.refreshTimer); state.coach.refreshTimer = null; }
  if (state.coach?.auto?.pollTimer) { clearInterval(state.coach.auto.pollTimer); state.coach.auto.pollTimer = null; }
}

function coachMoney(n) {
  if (n === null || n === undefined) return '—';
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 }).format(Number(n));
}

function coachWaitText(minutes) {
  minutes = Math.max(0, Number(minutes) || 0);
  const h = Math.floor(minutes / 60), m = minutes % 60;
  if (h && m) return `${h} 小时 ${m} 分钟`;
  if (h) return `${h} 小时`;
  return `${m} 分钟`;
}

function coachMinutesLeft(nextAt) {
  const t = new Date(nextAt).getTime();
  if (!Number.isFinite(t)) return 0;
  return Math.max(0, Math.ceil((t - Date.now()) / 60000));
}

function coachPricingHtml(pricing, selectedModelId) {
  if (!pricing || !pricing.current) return '';
  const c = pricing.current, known = pricing.known_models || {};
  const wait = coachMinutesLeft(c.next_change_at);
  const banner = c.is_peak
    ? `<div class="coach-period coach-period-peak">
        <div class="coach-period-title">⚠ 现在正处 DeepSeek 高峰价</div>
        <div class="coach-period-desc">当前：<b>${esc(c.reason)}</b>（北京时间 ${esc((c.now || '').slice(11, 16))}）。高峰价约为空闲时段的 <b>2 倍</b>；${esc(c.next_change_label)}（约 ${coachWaitText(wait)} 后）。<b>不着急的话，等到空闲时段再生成能省一半费用。</b></div>
      </div>`
    : `<div class="coach-period coach-period-offpeak">
        <div class="coach-period-title">✓ 现在是 DeepSeek 空闲时段（约 5 折）</div>
        <div class="coach-period-desc">当前：<b>${esc(c.reason)}</b>（北京时间 ${esc((c.now || '').slice(11, 16))}）。空闲价为高峰的一半；${esc(c.next_change_label)}（约 ${coachWaitText(wait)} 后）。现在生成更划算。</div>
      </div>`;
  const modelRows = Object.entries(known).map(([id, m]) => {
    const selected = id === selectedModelId;
    const rowCls = (period) => `class="${c.period === period ? 'coach-price-now ' : ''}${selected ? 'coach-price-selected' : ''}"`;
    return `<tr ${rowCls('peak')}><td rowspan="2" class="coach-price-model"><b>${esc(m.name)}</b><div class="coach-mono">${esc(id)}${selected ? ' · 当前选择' : ''}</div></td><td><span class="coach-price-tag peak">高峰</span></td><td class="num">¥${coachMoney(m.peak.input_cache_hit)}</td><td class="num">¥${coachMoney(m.peak.input_cache_miss)}</td><td class="num">¥${coachMoney(m.peak.output)}</td></tr>
      <tr ${rowCls('offpeak')}><td><span class="coach-price-tag offpeak">空闲</span></td><td class="num">¥${coachMoney(m.offpeak.input_cache_hit)}</td><td class="num">¥${coachMoney(m.offpeak.input_cache_miss)}</td><td class="num">¥${coachMoney(m.offpeak.output)}</td></tr>`;
  }).join('');
  const sel = known[selectedModelId], price = sel ? (c.is_peak ? sel.peak : sel.offpeak) : null;
  const selLine = selectedModelId
    ? (price
      ? `当前所选 <b>${esc(sel.name)}</b> 按${c.is_peak ? '高峰价' : '空闲价'}：输入（缓存命中）¥${coachMoney(price.input_cache_hit)} / 百万 tokens，输入（未命中）¥${coachMoney(price.input_cache_miss)} / 百万 tokens，输出 ¥${coachMoney(price.output)} / 百万 tokens。`
      : `当前所选模型（${esc(selectedModelId)}）暂无内置价格资料，请以 DeepSeek 官方价格页和实际账单为准。`)
    : '';
  return `<section class="card card-pad coach-pricing" id="coach-pricing">
    <div class="coach-card-head"><div><h2>DeepSeek 峰谷价提醒</h2><div class="card-sub">价格按官方公布（${esc(pricing.verified_at || '')} 核对），单位：${esc(pricing.unit || '元 / 百万 tokens')}；实际扣费以 DeepSeek 官方账单为准。</div></div></div>
    ${banner}
    ${selLine ? `<div class="coach-selected-price">${selLine}</div>` : ''}
    <div class="table-wrap"><table class="data-table coach-price-table"><thead><tr><th>模型</th><th>时段</th><th class="num">输入（缓存命中）</th><th class="num">输入（缓存未命中）</th><th class="num">输出</th></tr></thead><tbody>${modelRows}</tbody></table></div>
    <div class="coach-fine">${esc(pricing.note || '')}${c.calendar_note ? ' ' + esc(c.calendar_note) : ''} 价格来源：<a href="${esc(pricing.source_url || '')}" target="_blank" rel="noopener">DeepSeek 官方「模型 & 价格」</a>（${esc(pricing.verified_at || '')} 核对）。</div>
  </section>`;
}

function coachRoundOptions(selectedId) {
  const rounds = state.coach.rounds || [];
  if (!rounds.length) return '<option value="">暂无可复盘的对局</option>';
  return rounds.map(r => {
    const m = r.metrics || {};
    const sc = r.score !== null && r.score !== undefined && r.score_state === 'confirmed' ? ` · ${fmtScore(r.score, r.game)} 分` : ' · 未确认分数';
    const acc = m.accuracy?.value !== null && m.accuracy?.value !== undefined ? ` · 命中 ${fmtNum(m.accuracy.value, 1)}%` : '';
    return `<option value="${r.id}" ${Number(r.id) === Number(selectedId) ? 'selected' : ''}>${esc(fmtDateTime(r.ended_at))} · ${esc(r.project_name || '')}${esc(sc + acc)}</option>`;
  }).join('');
}

/* -------------------------------------------- 结合训练法（单局 / 对比 / 周期） */

const GUIDE_USE_KEY = 'aimlog.ai.useGuide';

function loadGuidePref() {
  try { return localStorage.getItem(GUIDE_USE_KEY) !== '0'; } catch (e) { return true; }
}

function saveGuidePref(on) {
  try { localStorage.setItem(GUIDE_USE_KEY, on ? '1' : '0'); } catch (e) { /* 本地偏好不可用时只影响下次默认 */ }
}

async function ensureCoachGuide() {
  if (state.coach.guidesLoaded) return;
  try {
    const data = await api('/api/training-guides');
    state.coach.guides = data.guides || [];
    state.coach.hasGuide = state.coach.guides.length > 0;
  } catch (e) {
    state.coach.guides = [];
    state.coach.hasGuide = false;
  }
  if (!state.coach.guideId || !state.coach.guides.some(g => g.id === state.coach.guideId)) {
    state.coach.guideId = state.coach.guides[0]?.id || null;
  }
  if (typeof state.coach.useGuide !== 'boolean') state.coach.useGuide = loadGuidePref();
  state.coach.guidesLoaded = true;
}

function activeGuideId() {
  return state.coach.hasGuide && state.coach.useGuide ? state.coach.guideId : null;
}

function guideToggleHtml(guides, guideId, useGuide, prefix = 'coach') {
  if (!guides?.length) return '';
  const cur = guides.find(g => g.id === guideId) || guides[0];
  const picker = guides.length > 1
    ? `<select class="input guide-select" id="${prefix}-guide-id" aria-label="选择训练法">${guides.map(g => `<option value="${esc(g.id)}" ${g.id === cur.id ? 'selected' : ''}>${esc(g.title || g.id)} · v${esc(g.version || '')}</option>`).join('')}</select>`
    : `<span class="guide-toggle-name">${esc(cur.title || cur.id)}<span class="guide-toggle-ver">v${esc(cur.version || '')}</span></span>`;
  return `<div class="guide-toggle-row" data-guide-toggle="${prefix}">
    <label class="guide-toggle"><input type="checkbox" id="${prefix}-use-guide" ${useGuide ? 'checked' : ''}><span>结合训练法</span></label>
    ${picker}
    <span class="guide-toggle-hint">${useGuide ? '会把训练法包（含教练原话全文）随本次证据一起发给 DeepSeek。' : '本次不发送训练法包。'}</span>
  </div>`;
}

function bindGuideToggle(root, prefix, rerender) {
  $(`#${prefix}-use-guide`, root)?.addEventListener('change', async (e) => {
    state.coach.useGuide = !!e.target.checked;
    saveGuidePref(state.coach.useGuide);
    await rerender();
  });
  $(`#${prefix}-guide-id`, root)?.addEventListener('change', async (e) => {
    state.coach.guideId = e.target.value || null;
    await rerender();
  });
}

function renderCoachShell() {
  const cfg = state.coach.config || {};
  const models = cfg.models || [];
  const sel = cfg.selected || null;
  const chosen = models.find(m => m.id === sel?.model) || null;
  const rec = cfg.recommended;
  const effNow = sel?.effort || chosen?.recommended_effort || 'default';
  let effOptions = '';
  if (chosen && (chosen.effort_levels || []).length) {
    effOptions += `<option value="none" ${effNow === 'none' ? 'selected' : ''}>关闭思考（更省、更快）</option>`;
    for (const lv of chosen.effort_levels) {
      effOptions += `<option value="${esc(lv)}" ${effNow === lv ? 'selected' : ''}>${esc(COACH_EFFORT_LABEL[lv] || lv)}${lv === chosen.recommended_effort ? '（推荐）' : ''}</option>`;
    }
  } else if (chosen) {
    effOptions += `<option value="default" selected>模型默认</option>`;
  }
  const modelOptions = models.map(m => `<option value="${esc(m.id)}" ${sel?.model === m.id ? 'selected' : ''}>${esc(m.name || m.id)}${m.name && m.name !== m.id ? `（${esc(m.id)}）` : ''}${m.is_recommended_model ? ' · 推荐' : ''}</option>`).join('');
  const recName = rec ? (models.find(m => m.id === rec.model)?.name || rec.model) : '';
  const guideOn = state.coach.hasGuide && state.coach.useGuide;
  const guideDisclosure = state.coach.hasGuide
    ? (guideOn
      ? ' 已开启「结合训练法」：会把本机训练法包（含教练原话全文）一起发给 DeepSeek；教练资料归你所有，点击生成即发送一次。'
      : ' 当前未开启「结合训练法」：本次不会带上本机训练法包。')
    : '';
  const keyBox = cfg.configured
    ? `<div class="coach-key-row">
         <span class="coach-status-ok">● 已连接 DeepSeek</span><span class="coach-key-hint">API Key 已加密保存（${esc(cfg.key_hint || '••••')}）</span>
         <span class="spacer"></span><button type="button" class="btn small" id="coach-key-toggle">更换 Key</button><button type="button" class="btn small danger" id="coach-key-clear">清除 Key</button>
       </div>
       <div class="path-row" id="coach-key-change-box" hidden style="margin-top:9px"><input type="password" class="input" id="coach-key-replace" placeholder="粘贴新的 DeepSeek API Key" autocomplete="off" spellcheck="false"><button type="button" class="btn small primary" id="coach-key-replace-save">保存并验证</button></div>`
    : `<div class="coach-setup-note">接入你自己的 DeepSeek API Key 后，AimLog 只会在你点击「让 DeepSeek 复盘这一局」时，把本局统计发送到官方 <b>api.deepseek.com</b>；按你的 DeepSeek 账户计费。<b>API Key 用 Windows DPAPI 加密，仅保存在本机配置目录，不写入数据库或备份、不回显、不上传。</b></div>
       <div class="path-row" style="margin-top:10px"><input type="password" class="input" id="coach-key" placeholder="粘贴 DeepSeek API Key" autocomplete="off" spellcheck="false"><button type="button" class="btn primary" id="coach-key-save">保存并验证</button></div>
       <div class="coach-inline-error" id="coach-key-error"></div>`;
  const modelBox = cfg.configured ? `
    <div class="coach-model-grid">
      <div class="field"><label for="coach-model">模型</label><select id="coach-model" class="input" ${models.length ? '' : 'disabled'}>${modelOptions || '<option value="">暂无模型，请刷新</option>'}</select></div>
      <div class="field"><label for="coach-effort">推理强度</label><select id="coach-effort" class="input" ${models.length ? '' : 'disabled'}>${effOptions || '<option value="">—</option>'}</select></div>
      <div class="field coach-refresh-field"><label>&nbsp;</label><button type="button" class="btn small" id="coach-refresh-models">刷新模型列表</button></div>
    </div>
    ${cfg.catalog_error ? `<div class="note-box" style="margin-top:9px">${esc(cfg.catalog_error)}</div>` : ''}
    ${rec ? `<div class="coach-recommend"><span class="coach-rec-tag">推荐</span> <b>${esc(recName)} · ${esc(COACH_EFFORT_LABEL[rec.effort] || rec.effort)}</b><div class="coach-rec-reason">${esc(rec.reason || '')}</div></div>` : ''}
    <div class="coach-fine">模型、推理强度与价格资料会随 DeepSeek 官方变化；模型列表更新于 ${esc(fmtDateTime(cfg.catalog_updated_at || '') || '—')}。高峰与空闲价见下方提醒。</div>` : '';
  $('#view').innerHTML = coachTabsHtml() + `<div class="coach-wrap">
    <section class="card card-pad coach-card">
      <div class="coach-card-head"><div><h2>DeepSeek 连接与模型</h2><div class="card-sub">自带 API Key；可选择模型和推理强度，也可以直接用软件推荐。</div></div></div>
      ${keyBox}${modelBox}
    </section>
    ${coachPricingHtml(cfg.pricing, sel?.model)}
    <section class="card card-pad coach-card">
      <h2>复盘哪一局</h2><div class="card-sub">AI 会收到：本局汇总指标、config 里的灵敏度/DPI/FOV/分辨率/平均帧率、标签与备注、同项目此前最多 10 局的汇总对比、由本局 CSV 算出的逐杀统计，以及由本机录像声音离线算出的逐枪计时统计（可用时）。<b>不上传视频、音频、截图、API Key 或本机路径。</b>${guideDisclosure}</div>
      ${guideToggleHtml(state.coach.guides, state.coach.guideId, state.coach.useGuide, 'coach')}
      <div class="field" style="margin-top:12px"><label for="coach-round">选择对局</label><select id="coach-round" class="input" ${(state.coach.rounds || []).length ? '' : 'disabled'}>${coachRoundOptions(state.coach.roundId)}</select></div>
      <div class="coach-generate-row"><button type="button" class="btn primary coach-cta" id="coach-generate">让 DeepSeek 复盘这一局</button><span class="coach-generate-hint" id="coach-generate-hint"></span></div>
    </section>
    <div id="coach-result" class="coach-result"></div>
  </div>`;
  bindCoachControls();
  bindCoachTabs();
  bindGuideToggle($('#view'), 'coach', renderCoach);
  updateCoachGenerateState();
}

function bindCoachControls() {
  const saveKey = (inputSel, btn) => {
    const input = $(inputSel), button = $(btn);
    if (!input || !button) return;
    button.addEventListener('click', async () => {
      const key = input.value.trim();
      const errEl = $('#coach-key-error');
      if (errEl) errEl.textContent = '';
      if (!key) { toast('请先粘贴 DeepSeek API Key', 'error'); input.focus(); return; }
      const old = button.textContent;
      button.disabled = true; button.textContent = '正在验证 Key…';
      try {
        const res = await api('/api/ai/key', { method: 'POST', body: { api_key: key } });
        input.value = '';
        state.coach.config = res;
        toast('API Key 已验证并用 Windows DPAPI 加密保存');
        await renderCoach();
      } catch (e) {
        if (errEl) errEl.textContent = e.message;
        toast(e.message, 'error');
        button.disabled = false; button.textContent = old;
      }
    });
  };
  saveKey('#coach-key', '#coach-key-save');
  saveKey('#coach-key-replace', '#coach-key-replace-save');
  $('#coach-key-toggle')?.addEventListener('click', () => {
    const box = $('#coach-key-change-box');
    if (box) { box.hidden = !box.hidden; if (!box.hidden) $('#coach-key-replace')?.focus(); }
  });
  $('#coach-key-clear')?.addEventListener('click', async () => {
    if (!(await uiConfirm('清除后 AimLog 将删除本机保存的 DeepSeek API Key；历史 AI 复盘报告仍保留。确定清除吗？', { title: '清除 API Key', confirmText: '清除' }))) return;
    try {
      const res = await api('/api/ai/key/clear', { method: 'POST', body: {} });
      state.coach.config = res;
      toast('API Key 已清除');
      await renderCoach();
    } catch (e) { toast(e.message, 'error'); }
  });
  $('#coach-refresh-models')?.addEventListener('click', async (e) => {
    const btn = e.currentTarget, old = btn.textContent;
    btn.disabled = true; btn.textContent = '正在刷新…';
    try {
      const res = await api('/api/ai/models/refresh', { method: 'POST', body: {} });
      state.coach.config = res;
      if (res.catalog_error) toast(res.catalog_error, 'error'); else toast('模型列表已更新');
      renderCoachShell();
    } catch (err) { toast(err.message, 'error'); btn.disabled = false; btn.textContent = old; }
  });
  $('#coach-model')?.addEventListener('change', async (e) => {
    const chosen = (state.coach.config.models || []).find(m => m.id === e.target.value);
    if (!chosen) return;
    try {
      const res = await api('/api/ai/preferences', { method: 'POST', body: { model: chosen.id, effort: chosen.recommended_effort } });
      state.coach.config = res;
      renderCoachShell();
    } catch (err) { toast(err.message, 'error'); renderCoachShell(); }
  });
  $('#coach-effort')?.addEventListener('change', async (e) => {
    const sel = state.coach.config.selected || {};
    try {
      const res = await api('/api/ai/preferences', { method: 'POST', body: { model: sel.model, effort: e.target.value } });
      state.coach.config = res;
      const p = $('#coach-pricing'); if (p) p.outerHTML = coachPricingHtml(res.pricing, res.selected?.model);
    } catch (err) { toast(err.message, 'error'); renderCoachShell(); }
  });
  $('#coach-round')?.addEventListener('change', async (e) => {
    state.coach.roundId = Number(e.target.value) || null;
    state.coach.reviewId = null;
    state.coach.reviews = [];
    if (state.coach.pollTimer) { clearInterval(state.coach.pollTimer); state.coach.pollTimer = null; }
    await refreshCoachReviews();
  });
  $('#coach-generate')?.addEventListener('click', generateCoachReview);
}

function coachCurrentReview() {
  const list = state.coach.reviews || [];
  return list.find(r => r.id === state.coach.reviewId) || list[0] || null;
}

function updateCoachGenerateState() {
  const btn = $('#coach-generate'), hint = $('#coach-generate-hint');
  if (!btn) return;
  const cfg = state.coach.config || {};
  const active = (state.coach.reviews || []).find(r => r.status === 'queued' || r.status === 'running');
  const done = (state.coach.reviews || []).some(r => r.status === 'done');
  btn.disabled = false;
  btn.textContent = done ? '重新生成 AI 复盘' : '让 DeepSeek 复盘这一局';
  let msg = '';
  if (!cfg.configured) { btn.disabled = true; btn.textContent = '先保存并验证 API Key'; msg = '在页面顶部填入 DeepSeek API Key 后即可生成。'; }
  else if (!state.coach.roundId) { btn.disabled = true; btn.textContent = '暂无可复盘的对局'; }
  else if (active || state.coach.busy) { btn.disabled = true; btn.textContent = 'DeepSeek 正在分析…'; msg = '已提交，可离开页面；回来时报告还在。生成前请看上方峰谷价提醒。'; }
  else if (cfg.pricing?.current?.is_peak) { msg = `现在是高峰时段，生成前会再次提醒；不着急可等到 ${cfg.pricing.current.next_change_text || '空闲时段'} 再复盘，价格约为高峰的 5 折。`; }
  else if (cfg.pricing?.current) { msg = '现在是空闲时段（约 5 折），生成会按 DeepSeek 当前价格计费。'; }
  if (hint) hint.textContent = msg;
}

async function refreshCoachReviews() {
  const rid = Number(state.coach.roundId);
  if (!rid) { state.coach.reviews = []; state.coach.reviewId = null; updateCoachResult(); updateCoachGenerateState(); return; }
  try {
    const data = await api(`/api/ai/reviews?round_id=${rid}&limit=10`);
    state.coach.reviews = data.reviews || [];
    // 从总览深链进来的报告可能早于最近 10 份：把目标报告补进列表，保证仍能定位到它。
    const wanted = Number(state.coach.reviewId) || null;
    if (wanted && !state.coach.reviews.some(r => Number(r.id) === wanted)) {
      try {
        const extra = (await api('/api/ai/reviews/' + wanted)).review;
        state.coach.reviews.unshift(extra);
      } catch (e) { /* 目标报告已不存在时退回最近一份 */ }
    }
    if (!state.coach.reviews.some(r => Number(r.id) === Number(state.coach.reviewId))) state.coach.reviewId = state.coach.reviews[0]?.id || null;
  } catch (e) {
    toast(e.message, 'error');
    state.coach.reviews = [];
  }
  updateCoachResult();
  scheduleCoachPoll();
}

function scheduleCoachPoll() {
  if (state.coach.pollTimer) { clearInterval(state.coach.pollTimer); state.coach.pollTimer = null; }
  const active = (state.coach.reviews || []).find(r => r.status === 'queued' || r.status === 'running');
  if (!active) return;
  const pollId = active.id;
  state.coach.pollTimer = setInterval(async () => {
    if (state.view !== 'coach') { clearCoachTimers(); return; }
    try {
      const data = await api('/api/ai/reviews/' + pollId);
      const i = state.coach.reviews.findIndex(r => r.id === pollId);
      if (i >= 0) state.coach.reviews[i] = data.review; else state.coach.reviews.unshift(data.review);
      if (!state.coach.reviewId) state.coach.reviewId = data.review.id;
      updateCoachResult();
      if (data.review.status !== 'queued' && data.review.status !== 'running') {
        clearInterval(state.coach.pollTimer); state.coach.pollTimer = null;
        if (data.review.status === 'failed') toast('AI 复盘没有完成：' + (data.review.error_message || '未知错误'), 'error');
      }
    } catch (e) {
      clearInterval(state.coach.pollTimer); state.coach.pollTimer = null;
      toast(e.message, 'error');
    }
  }, 1000);
}

function coachResultHtml(cur) {
  if (!cur) return '';
  const id = cur.id;
  if (cur.status === 'queued' || cur.status === 'running') {
    const start = new Date(cur.started_at || cur.created_at).getTime();
    const sec = Number.isFinite(start) ? Math.max(0, Math.round((Date.now() - start) / 1000)) : 0;
    const eff = COACH_EFFORT_LABEL[cur.reasoning_effort] || cur.reasoning_effort;
    return `<div class="coach-pending"><div class="coach-spinner"></div><div><b>${cur.status === 'queued' ? '已排队，马上开始…' : 'DeepSeek 正在分析这一局…'}</b><div class="coach-pending-sub">模型 ${esc(cur.model)} · 推理强度 ${esc(eff)} · 已用 ${sec} 秒。可以离开这个页面，结果会保存在本机；回来后还能看到。高峰时段可能会慢一点。</div></div></div>`;
  }
  if (cur.status === 'failed') {
    return `<div class="coach-fail"><b>AI 复盘没有完成</b><div class="coach-fail-msg">${esc(cur.error_message || 'DeepSeek 请求失败，请稍后重试')}</div><div class="coach-fail-sub">没有生成完整报告${cur.error_code === 'truncated' ? '（回答过长被截断，可降低推理强度后重试）' : ''}。可以在上方重新生成；不会自动重试，避免重复扣费。</div></div>`;
  }
  if (cur.status === 'done' && !cur.result) {
    return `<div class="coach-raw-wrap"><div class="coach-note">AI 返回了格式不规范的文本，下面原样显示（未渲染为 HTML）：</div><pre class="coach-raw">${esc(cur.raw_text || '（空回答）')}</pre></div>`;
  }
  if (cur.status !== 'done' || !cur.result) return '';
  const r = cur.result;
  const strengths = (r.strengths || []).map(x => `<div class="coach-point coach-point-good"><b>${esc(x.title)}</b>${reviewDataHtml(x.evidence)}</div>`).join('');
  const issues = (r.issues || []).map(x => {
    const sev = COACH_SEVERITY[x.severity] || COACH_SEVERITY.medium;
    return `<div class="coach-issue"><div class="coach-issue-head"><span class="coach-sev ${sev[1]}">${sev[0]}</span><b>${esc(x.title)}</b></div>
      ${x.cause ? `<div class="coach-issue-row"><span class="coach-label">原因</span><div>${esc(x.cause)}</div></div>` : ''}
      ${x.fix ? `<div class="coach-issue-row"><span class="coach-label">怎么改</span><div>${esc(x.fix)}</div></div>` : ''}
      ${reviewDataHtml(x.evidence)}</div>`;
  }).join('');
  const drills = (r.drills || []).map(x => `<div class="coach-drill"><b>${esc(x.name)}</b><div>${esc(x.how)}</div>${x.metric ? `<div class="coach-drill-metric">衡量：${esc(x.metric)}</div>` : ''}</div>`).join('');
  return `<div class="coach-report">
    ${cur.stale ? `<div class="note-box coach-stale">${esc((cur.stale_reasons || ['这份复盘可能已过期']).join('；'))}。建议重新生成一份。</div>` : ''}
    <div class="coach-summary"><div class="coach-sec-title">总体结论</div><div>${esc(r.summary || '')}</div></div>
    ${strengths ? `<div class="coach-block"><div class="coach-sec-title">做得好的地方</div>${strengths}</div>` : ''}
    ${issues ? `<div class="coach-block"><div class="coach-sec-title">主要问题</div>${issues}</div>` : ''}
    ${drills ? `<div class="coach-block"><div class="coach-sec-title">怎么练</div>${drills}</div>` : ''}
    ${reviewLimitsHtml('这份复盘看不到什么', r.data_limits)}
  </div>`;
}

function updateCoachResult() {
  const root = $('#coach-result');
  if (!root) return;
  const list = state.coach.reviews || [];
  let cur = coachCurrentReview();
  const hist = list.slice(0, 5).map(r => {
    const active = r.id === cur?.id;
    const stateTxt = r.status === 'done' ? '完成' : r.status === 'failed' ? '失败' : r.status === 'running' ? '分析中' : '排队中';
    return `<button type="button" class="coach-history-item ${active ? 'active' : ''}" data-coach-review="${r.id}"><span>${esc(fmtDateTime(r.created_at))}</span><span>${esc(r.model)} · ${esc(COACH_EFFORT_LABEL[r.reasoning_effort] || r.reasoning_effort)}${r.used_guide ? ' · <span class="coach-guide-tag">含训练法</span>' : ''}</span><span class="coach-history-state state-${esc(r.status)}">${esc(stateTxt)}</span></button>`;
  }).join('');
  let body = '';
  if (cur) {
    const eff = COACH_EFFORT_LABEL[cur.reasoning_effort] || cur.reasoning_effort;
    const usage = cur.usage || {};
    const parts = [];
    if (usage.prompt_tokens !== null && usage.prompt_tokens !== undefined) parts.push(`输入 ${fmtNum(usage.prompt_tokens, 0)}`);
    if (usage.completion_tokens !== null && usage.completion_tokens !== undefined) parts.push(`输出 ${fmtNum(usage.completion_tokens, 0)}`);
    if (usage.reasoning_tokens !== null && usage.reasoning_tokens !== undefined) parts.push(`其中思考 ${fmtNum(usage.reasoning_tokens, 0)}`);
    if (cur.latency_ms !== null && cur.latency_ms !== undefined) parts.push(`耗时 ${(Number(cur.latency_ms) / 1000).toFixed(1)} 秒`);
    body = `<div class="coach-result-head"><div><b>AI 复盘报告</b><div class="card-sub">${esc(fmtDateTime(cur.created_at))} · ${esc(cur.model)} · 强度：${esc(eff)} · ${cur.status === 'done' ? '已完成' : cur.status === 'failed' ? '失败' : '进行中'}${cur.used_guide ? ` · 结合训练法：${esc(cur.used_guide.title || '训练法')} v${esc(cur.used_guide.version || '')}` : ''}</div></div><span class="coach-ai-tag">AI 生成</span></div>
      ${coachResultHtml(cur)}
      ${cur.status === 'done' ? `<div class="coach-result-foot">${parts.length ? `本次用量：${esc(parts.join(' · '))}` : ''}<br>默认只显示结论与做法；需要核对时点开每条「查看数据依据」。<br>AI 生成内容可能有误，关键数字请以原始记录为准。DeepSeek 费用按你调用当时官方峰谷价从你的账户扣除。</div>` : ''}`;
  } else {
    body = `<div class="coach-empty">选好对局后点「让 DeepSeek 复盘这一局」，报告会显示在这里并保存在本机。</div>`;
  }
  root.innerHTML = `<section class="card card-pad coach-card">
    <div class="coach-card-head"><div><h2>复盘报告</h2><div class="card-sub">${list.length ? `本局最近 ${Math.min(list.length, 5)} 份记录；点击切换查看。` : '还没有这一局的 AI 复盘。'}</div></div></div>
    ${hist ? `<div class="coach-history">${hist}</div>` : ''}
    ${body}
  </section>`;
  $$('[data-coach-review]', root).forEach(b => b.addEventListener('click', () => {
    state.coach.reviewId = Number(b.dataset.coachReview);
    updateCoachResult();
  }));
  updateCoachGenerateState();
}

async function generateCoachReview() {
  if (state.coach.busy) return;
  const cfg = state.coach.config || {};
  if (!cfg.configured) { toast('请先在上方保存并验证 DeepSeek API Key', 'error'); $('#coach-key')?.focus(); return; }
  const rid = Number(state.coach.roundId);
  if (!rid) { toast('请先选择一局记录', 'error'); return; }
  const sel = cfg.selected;
  if (!sel?.model) { toast('模型列表尚未就绪，请刷新模型列表', 'error'); return; }
  const active = (state.coach.reviews || []).find(r => r.status === 'queued' || r.status === 'running');
  if (active) { state.coach.reviewId = active.id; updateCoachResult(); return; }
  const pricing = cfg.pricing || {}, curP = pricing.current || {};
  const price = (pricing.known_models || {})[sel.model];
  if (curP.is_peak) {
    const wait = coachWaitText(coachMinutesLeft(curP.next_change_at));
    const detail = price
      ? `当前模型 ${sel.model} 的高峰价：输入（缓存命中）¥${coachMoney(price.peak.input_cache_hit)}、输入（缓存未命中）¥${coachMoney(price.peak.input_cache_miss)}、输出 ¥${coachMoney(price.peak.output)} / 百万 tokens；空闲时段分别是 ¥${coachMoney(price.offpeak.input_cache_hit)}、¥${coachMoney(price.offpeak.input_cache_miss)}、¥${coachMoney(price.offpeak.output)}（约 5 折）。`
      : '当前模型暂无内置价格资料，费用以 DeepSeek 官方计费为准。';
    const ok = await uiConfirm(`现在是 DeepSeek 高峰时段（${curP.reason}），本次调用按高峰价计费，约为空闲时段的 2 倍。\n${detail}\n下一次切换：${curP.next_change_label}（约 ${wait} 后）。不着急的话，等到空闲时段再生成更省。\n\n仍要现在按高峰价生成吗？`, { title: '现在是高峰价，确认要生成？', confirmText: '仍要现在生成', cancelText: '等空闲再生成' });
    if (!ok) { toast('已取消：等空闲时段再生成更划算'); return; }
  }
  if ((state.coach.reviews || []).some(r => r.status === 'done')) {
    const ok = await uiConfirm('这一局已有完成的 AI 复盘。重新生成会再次调用 DeepSeek 并产生费用，确定继续吗？', { title: '重新生成？', confirmText: '继续生成' });
    if (!ok) return;
  }
  state.coach.busy = true;
  updateCoachGenerateState();
  try {
    const res = await api('/api/ai/reviews', { method: 'POST', body: { round_id: rid, model: sel.model, effort: sel.effort, guide_id: activeGuideId() } });
    state.coach.reviewId = res.review.id;
    state.coach.busy = false;
    toast(res.deduplicated ? '这一局已有进行中的复盘，已连接到它' : '已提交，DeepSeek 正在分析…');
    await refreshCoachReviews();
  } catch (e) {
    state.coach.busy = false;
    toast(e.message, 'error');
    updateCoachGenerateState();
  }
}

function startCoachAutoRefresh() {
  if (state.coach.refreshTimer) clearInterval(state.coach.refreshTimer);
  state.coach.refreshTimer = setInterval(async () => {
    if (state.view !== 'coach') return;
    try {
      const cfg = await api('/api/ai/config');
      state.coach.config = cfg;
      const p = $('#coach-pricing');
      if (p) p.outerHTML = coachPricingHtml(cfg.pricing, cfg.selected?.model);
      updateCoachGenerateState();
    } catch (e) { /* 本地服务暂时重启时不打扰 */ }
  }, 30000);
}

async function renderCoach() {
  // 从总览「AI 复盘报告」卡跳转：先消费目标报告，再决定打开哪个页签/报告。
  const target = state.coach.openReport;
  state.coach.openReport = null;
  const deepLink = Boolean(target);
  if (target) {
    if (target.kind === 'single') {
      state.coach.tab = 'single';
      state.coach.roundId = Number(target.roundId) || null;
      state.coach.reviewId = Number(target.id) || null;
    } else if (target.kind === 'coach') {
      state.coach.tab = 'coach';
      state.coach.coachActiveId = Number(target.id) || null;
    } else {
      state.coach.tab = 'group';
      state.coach.groupActiveId = Number(target.id) || null;
    }
  }
  if (state.coach.tab === 'group') { await renderCoachGroup(); if (deepLink) scrollToReport('#group-detail'); return; }
  if (state.coach.tab === 'coach') { await renderCoachCompare(); if (deepLink) scrollToReport('#coach-compare-report'); return; }
  if (state.coach.tab === 'auto') { await renderCoachAuto(); return; }
  const wrap = $('#view');
  if (!state.coach.reviews) state.coach.reviews = [];
  try {
    await ensureCoachGuide();
    const [cfg, roundsData] = await Promise.all([api('/api/ai/config'), api('/api/rounds?limit=100')]);
    state.coach.config = cfg;
    state.coach.rounds = roundsData.rounds || [];
    if (deepLink && state.coach.roundId && !state.coach.rounds.some(r => Number(r.id) === Number(state.coach.roundId))) {
      try {
        const extra = await api('/api/rounds/' + state.coach.roundId);
        if (extra.round) state.coach.rounds.unshift(extra.round);
      } catch (e) { /* 对局已不存在时使用默认选择 */ }
    }
    let rid = Number(state.coach.roundId);
    if (!state.coach.rounds.some(r => Number(r.id) === rid)) {
      const firstComplete = state.coach.rounds.find(r => r.status === 'complete' && r.score !== null) || state.coach.rounds[0];
      rid = firstComplete ? Number(firstComplete.id) : null;
    }
    state.coach.roundId = rid;
    renderCoachShell();
    await refreshCoachReviews();
    startCoachAutoRefresh();
    if (deepLink) scrollToReport('#coach-result');
  } catch (e) {
    wrap.innerHTML = `<div class="empty-state"><strong>AI 复盘页暂时没能打开</strong><span>${esc(e.message)}</span></div>`;
    toast(e.message, 'error');
  }
}

/* ------------------------------------------------- 教练训练法对照 */

const COACH_VERDICT = {
  done: ['做到', 'done'],
  partial: ['部分做到', 'partial'],
  missing: ['没做到', 'missing'],
  unclear: ['看不出', 'unclear'],
};

function coachRangeLabel(days) {
  return Number(days) === 0 ? '全部记录' : `最近 ${Number(days) || 7} 天`;
}

function coachWeekLabel(w) {
  const cs = w.counted_start || w.week_start, ce = w.counted_end || w.week_end;
  return `${shortDate(cs)}–${shortDate(ce)}${w.range_clipped ? '（所选范围只覆盖部分周）' : ''}`;
}

function coachCompareFactsHtml(p) {
  if (!p) return '';
  const f = p.facts || {}, s = f.summary || {}, routine = f.routine || {}, grad = f.graduation || null;
  const tasks = s.tasks || [];
  const taskRows = tasks.map(t => `<tr>
    <td>${esc(t.label)}</td>
    <td class="num">${fmtNum(t.rounds_in_range || 0, 0)}</td>
    <td class="num">${t.scores_in_range?.max == null ? '—' : esc(fmtScore(t.scores_in_range.max, t.game))}</td>
    <td class="num">${t.scores_in_range?.median == null ? '—' : esc(fmtScore(t.scores_in_range.median, t.game))}</td>
    <td class="num">${t.latest_in_range == null ? '—' : esc(fmtScore(t.latest_in_range, t.game))}</td>
    <td class="num">${t.scores_all_time?.max == null ? '—' : esc(fmtScore(t.scores_all_time.max, t.game))}</td>
  </tr>`).join('');
  const routineBlocks = (routine.blocks || []).map(b => {
    const expectedText = (b.expected || []).map(e => `${esc(e.label)} × ${e.rounds}`).join(' + ');
    const met = (routine.days || []).some(d => (b.expected || []).every(e => {
      const t = (d.tasks || []).find(x => x.task_key === e.task_key);
      return (t?.rounds || 0) >= e.rounds;
    }));
    const rows = (routine.days || []).map(d => {
      const parts = (b.expected || []).map(e => {
        const t = (d.tasks || []).find(x => x.task_key === e.task_key) || { rounds: 0, max_consecutive_rounds: 0 };
        const ok = t.rounds >= e.rounds;
        return `<span class="${ok ? 'fact-ok' : ''}">${esc(e.label)} <b>${t.rounds}</b>/${e.rounds} 局${t.rounds ? `（连续最多 ${t.max_consecutive_rounds}）` : ''}</span>`;
      }).join('；');
      return `<div class="coach-fact-row"><b>${esc(shortDate(d.date))} ${esc(weekdayName(d.date))}</b><span>${parts}</span></div>`;
    }).join('');
    return `<div class="coach-fact-sub">
      <div class="coach-fact-line"><b>${esc(b.title)}</b><span>${expectedText}</span><em class="${met ? 'fact-ok' : 'fact-miss'}">${met ? '有日子达到总量' : '按已导入局数，未达到过'}</em></div>
      <div class="coach-fact-days">${rows || '<span class="muted">所选范围内没有练习记录</span>'}</div>
    </div>`;
  }).join('');
  const gradRows = grad ? (grad.items || []).map(it => {
    const task = tasks.find(t => t.task_key === it.task_key);
    const game = task?.game || 'kovaaks';
    let txt;
    if (!it.comparison_available) txt = `参考 ${esc(it.value)}（未能映射到本机项目）`;
    else if (it.best_all_time == null) txt = `还没有已确认分数；参考 ${esc(it.value)}`;
    else txt = `最好 ${esc(fmtScore(it.best_all_time, game))} 分 · 参考 ${esc(it.value)} · ${it.reached ? '已达到参考下限' : '未达到'}${it.gap_best_all_time_to_min == null ? '' : `（距下限 ${esc(fmtScore(Math.abs(it.gap_best_all_time_to_min), game))} 分）`}`;
    return `<div class="coach-fact-row"><b>${esc(it.label)}</b><span class="${it.reached ? 'fact-ok' : 'fact-miss'}">${txt}</span></div>`;
  }).join('') : '';
  let weeklyHtml = '';
  if (!f.weekly?.available) weeklyHtml = `<div class="coach-note">${esc(f.weekly?.reason || '训练法包没有每周清单映射')}</div>`;
  else {
    weeklyHtml = (f.weekly.weeks || []).map(w => `<div class="coach-fact-sub">
      <div class="coach-fact-line"><b>${esc(coachWeekLabel(w))}</b><span>${w.items_completed}/${w.items_total} 项达标</span><em class="${w.all_completed ? 'fact-ok' : 'fact-miss'}">${w.all_completed ? '本周清单完成' : '本周清单未完成'}</em></div>
      <div class="coach-week-items">${(w.items || []).map(i => `<span class="coach-week-item ${i.completed ? 'done' : ''} ${i.project_found ? '' : 'nofound'}">${esc(i.label)} <b>${i.rounds}/${i.expected_rounds}</b>${i.completed ? ' ✓' : ''}${i.project_found ? '' : ' · 未导入/未匹配'}</span>`).join('')}</div>
    </div>`).join('');
    if (f.weekly.note_ai) weeklyHtml += `<div class="coach-fine">${esc(f.weekly.note_ai)}</div>`;
  }
  const motion = f.motion || {};
  const motionRows = (motion.by_task || []).filter(t => t.rounds_with_motion > 0).map(t => `<div class="coach-fact-row"><b>${esc(t.label)}</b><span>${t.rounds_with_motion} 局 · ${fmtNum(t.clicks, 0)} 次点击 · 点击时仍在移动 ${t.clicks_moving_at_click_pct == null ? '—' : fmtNum(t.clicks_moving_at_click_pct, 1) + '%'} · 停下到点击中位 ${t.median_settle_ms_when_stopped == null ? '—' : fmtNum(t.median_settle_ms_when_stopped, 0) + ' ms'} · 路径效率 ${t.median_path_efficiency == null ? '—' : fmtNum(t.median_path_efficiency, 2)} · 短时反向 ${t.clicks_with_short_reversal_pct == null ? '—' : fmtNum(t.clicks_with_short_reversal_pct, 1) + '%'}</span></div>`).join('');
  let motionHtml = `<div class="coach-fact-line"><b>Raw Input 覆盖</b><span>${motion.rounds_with_motion || 0}/${motion.rounds_checked || 0} 局可用</span></div>`;
  if (motion.available) motionHtml += motionRows; else motionHtml += `<div class="coach-note">${esc(motion.reason || '本范围没有可用的 Raw Input 动作数据')}</div>`;
  motionHtml += `<div class="coach-fine">${esc(motion.note || '')}</div>`;
  const cfgFields = f.config?.fields || {};
  const cfgChips = [
    ['FOV', cfgFields.fov], ['分辨率', cfgFields.resolution], ['DPI', cfgFields.dpi],
    ['灵敏度基准', cfgFields.sensitivity_scale], ['水平灵敏度', cfgFields.horizontal_sensitivity],
  ].filter(([, arr]) => arr && arr.length).map(([label, arr]) => `<span class="tag-muted">${esc(label)}：${arr.map(x => `${esc(x.value)}（${x.rounds} 局）`).join(' / ')}</span>`).join(' ');
  const refl = f.reflections?.summary || {};
  return `
    <div class="coach-fact-block">
      <h3>训练量 &amp; 分数（所选范围内）</h3>
      <div class="coach-fact-line"><b>总计</b><span>${fmtNum(s.rounds_in_range || 0, 0)} 局相关记录（训练法项目 ${fmtNum(s.guide_task_rounds || 0, 0)} 局 + 每周清单项目 ${fmtNum(s.weekly_only_rounds || 0, 0)} 局）· ${fmtNum(s.active_days || 0, 0)} 个活跃日 / 范围 ${fmtNum(s.range_days || 0, 0)} 天 · 已确认分数 ${fmtNum(s.score_confirmed_rounds || 0, 0)} 局</span></div>
      <div class="table-wrap"><table class="data-table coach-fact-table"><thead><tr><th>项目</th><th class="num">范围内局数</th><th class="num">范围内最好</th><th class="num">范围内中位</th><th class="num">最近一局</th><th class="num">历史最好</th></tr></thead><tbody>${taskRows || '<tr><td colspan="6" class="muted">没有已导入的关联项目</td></tr>'}</tbody></table></div>
    </div>
    <div class="coach-fact-block">
      <h3>处方执行（按天总量近似）</h3>
      ${routineBlocks || '<div class="coach-note">训练法没有可对照的按局数处方</div>'}
      ${routine.note ? `<div class="coach-fine">${esc(routine.note)}</div>` : ''}
    </div>
    <div class="coach-fact-block">
      <h3>教练毕业参考</h3>
      ${gradRows || '<div class="coach-note">训练法没有提供毕业参考</div>'}
      ${grad?.note ? `<div class="coach-fine">${esc(grad.note)}</div>` : ''}
    </div>
    <div class="coach-fact-block">
      <h3>每周清单</h3>
      ${weeklyHtml}
    </div>
    <div class="coach-fact-block">
      <h3>动作代理 &amp; 主观复盘</h3>
      ${motionHtml}
      <div class="coach-fact-line" style="margin-top:6px"><b>训练法复盘记录</b><span>本范围 ${fmtNum(refl.in_range || 0, 0)} 条 · 全部 ${fmtNum(refl.total_all_time || 0, 0)} 条${refl.in_range ? '' : '（AimLog 内没有记录；不等于没在别处回看）'}</span></div>
    </div>
    <div class="coach-fact-block">
      <h3>模式与设置</h3>
      <div class="coach-fact-line"><b>模式</b><span>Challenge ${fmtNum(s.challenge_rounds || 0, 0)} 局${s.other_mode_rounds ? ` · 其他模式 ${fmtNum(s.other_mode_rounds, 0)} 局` : ' · 没有 Free Play 等其他模式'}</span></div>
      <div class="filters" style="margin-top:6px">${cfgChips || '<span class="muted">没有配置记录</span>'}</div>
      ${f.other_projects?.length ? `<div class="coach-fine">清单之外的练习：${f.other_projects.map(x => `${esc(x.name)} × ${x.rounds}`).join('、')}。</div>` : ''}
    </div>`;
}

function coachCheckHtml(x) {
  const v = COACH_VERDICT[x.verdict] || COACH_VERDICT.unclear;
  return `<div class="coach-check verdict-${v[1]}">
    <div class="coach-check-head"><span class="coach-verdict ${v[1]}">${v[0]}</span><b>${esc(x.coach_point)}</b></div>
    ${x.next ? `<div class="coach-check-row"><span>下一步</span><div>${esc(x.next)}</div></div>` : ''}
    ${reviewDataHtml(x.evidence)}
  </div>`;
}

function coachCompareReportBodyHtml(cur) {
  if (!cur) return '<div class="coach-empty">点「生成本期教练对照」，报告会显示在这里并保存在本机。</div>';
  if (['queued', 'preparing', 'running'].includes(cur.status)) {
    const start = new Date(cur.started_at || cur.created_at).getTime();
    const sec = Number.isFinite(start) ? Math.max(0, Math.round((Date.now() - start) / 1000)) : 0;
    const sub = cur.status === 'preparing' ? '正在本机整理训练量与处方证据；这时还没有请求 DeepSeek，不产生费用。' : cur.status === 'queued' ? '已排队，稍后开始。' : 'DeepSeek 正在逐项对照，可离开页面；报告会保存在本机。';
    return `<div class="coach-pending"><div class="coach-spinner"></div><div><b>${esc(groupReviewStatus(cur))}…</b><div class="coach-pending-sub">${esc(cur.model)} · 强度 ${esc(COACH_EFFORT_LABEL[cur.reasoning_effort] || cur.reasoning_effort)} · 已用 ${sec} 秒。${esc(sub)}</div></div></div>`;
  }
  if (cur.status === 'failed') {
    return `<div class="coach-fail"><b>这份教练对照没有完成</b><div class="coach-fail-msg">${esc(cur.error_message || '请求失败，请稍后重试')}</div><div class="coach-fail-sub">不会自动重试，避免重复扣费。${['evidence_too_large', 'context_too_large'].includes(cur.error_code) ? '这次没有向模型发请求。' : ''}可以调整时间范围后重新生成。</div></div>`;
  }
  if (cur.status === 'done' && !cur.result) {
    return `<div class="coach-note">AI 返回了格式不规范的内容，下面原样显示（不渲染 HTML）：</div><pre class="coach-raw">${esc(cur.raw_text || '（空回答）')}</pre>`;
  }
  if (cur.status !== 'done' || !cur.result) return '';
  const r = cur.result;
  const counts = { done: 0, partial: 0, missing: 0, unclear: 0 };
  for (const x of r.checks || []) counts[x.verdict] = (counts[x.verdict] || 0) + 1;
  const summaryChips = ['missing', 'partial', 'unclear', 'done'].filter(k => counts[k]).map(k => {
    const v = COACH_VERDICT[k];
    return `<span class="coach-verdict ${v[1]}">${v[0]} ${counts[k]}</span>`;
  }).join('');
  const checks = (r.checks || []).map(coachCheckHtml).join('');
  const focus = (r.focus || []).map((x, i) => `<div class="coach-drill"><b>${i + 1}. ${esc(x.title || '下一步')}</b><div>${esc(x.how || '')}</div>${x.metric ? `<div class="coach-drill-metric">衡量：${esc(x.metric)}</div>` : ''}</div>`).join('');
  const usage = cur.usage || {};
  const parts = [];
  if (usage.prompt_tokens != null) parts.push(`输入 ${fmtNum(usage.prompt_tokens, 0)}`);
  if (usage.completion_tokens != null) parts.push(`输出 ${fmtNum(usage.completion_tokens, 0)}`);
  if (usage.reasoning_tokens != null) parts.push(`其中思考 ${fmtNum(usage.reasoning_tokens, 0)}`);
  if (cur.latency_ms != null) parts.push(`耗时 ${(Number(cur.latency_ms) / 1000).toFixed(1)} 秒`);
  return `${cur.stale ? `<div class="note-box coach-stale">${esc((cur.stale_reasons || ['来源数据已变化']).join('；'))}。这份报告保留生成当时的证据；可重新生成，不会自动调用。</div>` : ''}
    <div class="coach-summary"><div class="coach-sec-title">总体结论</div><div>${esc(r.summary || '')}</div></div>
    <div class="coach-verdict-summary">${summaryChips}</div>
    <div class="coach-block"><div class="coach-sec-title">逐项对照</div>${checks}</div>
    ${focus ? `<div class="coach-block"><div class="coach-sec-title">接下来先做什么</div>${focus}</div>` : ''}
    ${reviewLimitsHtml('这份对照看不到什么', r.data_limits)}
    <div class="coach-result-foot">${parts.length ? `本次用量：${esc(parts.join(' · '))}。` : ''}默认只显示结论与下一步；需要核对时点开每条「查看数据依据」。<br>AI 生成可能有误；训练量、分数和清单完成度以本机记录为准，动作技术原则多数无法由现有数据核验。费用按你调用时的 DeepSeek 官方价格从你的账户扣除。</div>`;
}

function currentCoachCompareReport() {
  const list = state.coach.coachReports || [];
  return list.find(r => Number(r.id) === Number(state.coach.coachActiveId)) || list[0] || null;
}

function coachCompareReportSectionHtml() {
  const all = state.coach.coachReports || [];
  const cur = currentCoachCompareReport();
  if (cur && !state.coach.coachActiveId) state.coach.coachActiveId = cur.id;
  const hist = all.length ? `<div class="group-history">${groupReportHistoryHtml(all, state.coach.coachActiveId)}</div>` : '';
  const head = cur ? `<div class="coach-result-head"><div><b>${esc(groupReviewTitle(cur))}</b><div class="card-sub">${esc(fmtDateTime(cur.created_at))} · ${esc(cur.model)} · ${esc(COACH_EFFORT_LABEL[cur.reasoning_effort] || cur.reasoning_effort)} · ${esc(groupReviewStatus(cur))}</div></div><span class="coach-ai-tag">AI 生成</span></div>` : '';
  return `<div class="coach-card-head"><div><h2>对照报告</h2><div class="card-sub">${all.length ? '点击历史切换。报告保存生成当时的训练法包与证据；来源变化只提示，不自动重调。' : '还没有教练对照报告。'}</div></div></div>
    ${hist}${head}${coachCompareReportBodyHtml(cur)}`;
}

function updateCoachCompareReport() {
  const root = $('#coach-compare-report');
  if (!root) return;
  root.innerHTML = coachCompareReportSectionHtml();
  $$('[data-group-review]', root).forEach(b => b.addEventListener('click', async () => {
    state.coach.coachActiveId = Number(b.dataset.groupReview);
    updateCoachCompareReport();
  }));
  updateCoachCompareButton();
}

function updateCoachCompareButton() {
  const btn = $('#coach-compare-generate'), hint = $('#coach-compare-hint');
  if (!btn) return;
  const cfg = state.coach.config || {};
  const active = (state.coach.coachReports || []).find(r => ['queued', 'preparing', 'running'].includes(r.status));
  const done = (state.coach.coachReports || []).some(r => r.status === 'done');
  const p = state.coach.coachPreview;
  let disabled = false, text = done ? '重新生成教练对照' : '生成本期教练对照', msg = '';
  if (!cfg.configured) { disabled = true; text = '先配置 DeepSeek API Key'; msg = '在「单局复盘」页填写并验证 Key 后再回来。'; }
  else if (!state.coach.coachGuideId || !p) { disabled = true; text = state.coach.coachPreviewError ? '所选范围没有记录' : '等待本地训练法'; msg = state.coach.coachPreviewError || '正在读取本机训练法与统计…'; }
  else if (!(p.rounds_count > 0)) { disabled = true; text = '所选范围没有记录'; msg = '先打一局，或把时间范围放宽。'; }
  else if (active || state.coach.coachBusy) { disabled = true; text = 'DeepSeek 正在对照…'; msg = '已提交；可以离开页面，报告会保存在本机。'; }
  else if (cfg.pricing?.current?.is_peak) { msg = '现在是高峰时段，生成前还会确认价格；不着急可等空闲（约 5 折）。'; }
  else if (cfg.pricing?.current) { msg = '现在是空闲时段（约 5 折），本次会请求 1 次模型。'; }
  btn.disabled = disabled; btn.textContent = text;
  if (hint) hint.textContent = msg;
}

function scheduleCoachComparePoll() {
  if (state.coach.coachPollTimer) { clearInterval(state.coach.coachPollTimer); state.coach.coachPollTimer = null; }
  const cur = currentCoachCompareReport();
  if (!cur || !['queued', 'preparing', 'running'].includes(cur.status)) return;
  const id = Number(cur.id);
  state.coach.coachPollTimer = setInterval(async () => {
    if (state.view !== 'coach' || state.coach.tab !== 'coach') { clearCoachTimers(); return; }
    try {
      const review = (await api('/api/ai/group-reviews/' + id)).review;
      const arr = state.coach.coachReports || [];
      const i = arr.findIndex(x => Number(x.id) === id);
      if (i >= 0) arr[i] = review; else arr.unshift(review);
      updateCoachCompareReport();
      if (!['queued', 'preparing', 'running'].includes(review.status)) {
        clearInterval(state.coach.coachPollTimer); state.coach.coachPollTimer = null;
        if (review.status === 'failed') toast('教练对照没有完成：' + (review.error_message || '未知错误'), 'error');
        else toast('教练对照已完成');
        await renderCoachCompare();
      }
    } catch (e) { clearInterval(state.coach.coachPollTimer); state.coach.coachPollTimer = null; toast(e.message, 'error'); }
  }, 1000);
}

async function generateCoachCompare() {
  if (state.coach.coachBusy) return;
  const cfg = state.coach.config || {};
  if (!cfg.configured) { toast('请先在「单局复盘」页保存并验证 DeepSeek API Key', 'error'); state.coach.tab = 'single'; renderCoach(); return; }
  const guideId = state.coach.coachGuideId;
  if (!guideId) { toast('没有可用的本机训练法包', 'error'); return; }
  const sel = cfg.selected || {};
  if (!sel.model) { toast('模型列表尚未就绪，请刷新模型列表', 'error'); return; }
  const active = (state.coach.coachReports || []).find(r => ['queued', 'preparing', 'running'].includes(r.status));
  if (active) { state.coach.coachActiveId = active.id; updateCoachCompareReport(); return; }
  if (!(await confirmGroupBilling(cfg, 1))) return;
  state.coach.coachBusy = true;
  updateCoachCompareButton();
  try {
    const days = Number(state.coach.coachDays ?? 7);
    const res = await api('/api/ai/group-reviews', { method: 'POST', body: { kind: 'coach', guide_id: guideId, days, model: sel.model, effort: sel.effort } });
    state.coach.coachActiveId = res.review.id;
    state.coach.coachBusy = false;
    toast(res.deduplicated ? '已有进行中的教练对照，已连接到它' : '已提交，DeepSeek 正在逐项对照…');
    await renderCoachCompare();
  } catch (e) {
    state.coach.coachBusy = false;
    toast(e.message, 'error');
    updateCoachCompareButton();
  }
}

async function renderCoachCompare() {
  const wrap = $('#view');
  try {
    const [cfg, guideData] = await Promise.all([api('/api/ai/config'), api('/api/training-guides')]);
    state.coach.config = cfg;
    const guides = guideData.guides || [];
    state.coach.hasGuide = guides.length > 0;
    if (!guides.length) {
      wrap.innerHTML = coachTabsHtml() + `<div class="coach-wrap"><section class="card card-pad coach-card"><div class="empty-state"><strong>没有检测到本机训练法包</strong><span>把训练法 JSON 放到数据目录的「教练资料」文件夹后刷新；教练对照只在本机有训练法包时出现。</span></div></section></div>`;
      bindCoachTabs(); return;
    }
    if (!guides.some(g => g.id === state.coach.coachGuideId)) state.coach.coachGuideId = guides[0].id;
    const gid = state.coach.coachGuideId;
    const days = [7, 14, 30, 0].includes(Number(state.coach.coachDays)) ? Number(state.coach.coachDays) : 7;
    state.coach.coachDays = days;
    let reports = [];
    try { reports = (await api('/api/ai/group-reviews?kind=coach&limit=10')).reviews || []; } catch (e) { /* 列表失败不挡本地事实 */ }
    if (state.coach.coachActiveId && !reports.some(r => Number(r.id) === Number(state.coach.coachActiveId))) {
      try {
        const extra = (await api('/api/ai/group-reviews/' + state.coach.coachActiveId)).review;
        if (extra && extra.kind === 'coach') reports.unshift(extra);
      } catch (e) { /* 目标报告不存在时退回最近一份 */ }
    }
    state.coach.coachReports = reports;
    if (state.coach.coachActiveId && !reports.some(r => Number(r.id) === Number(state.coach.coachActiveId))) state.coach.coachActiveId = null;
    if (!state.coach.coachActiveId) state.coach.coachActiveId = reports[0]?.id || null;
    let preview = null, previewError = '';
    try { preview = await api(`/api/ai/coach/preview?guide_id=${encodeURIComponent(gid)}&days=${days}`); }
    catch (e) { previewError = e.message; }
    state.coach.coachPreview = preview;
    state.coach.coachPreviewError = previewError;
    const guideOptions = guides.map(g => `<option value="${esc(g.id)}" ${g.id === gid ? 'selected' : ''}>${esc(g.title)} · ${esc(g.version || '')}</option>`).join('');
    const daysOptions = [[7, '最近 7 天'], [14, '最近 14 天'], [30, '最近 30 天'], [0, '全部记录']].map(([v, l]) => `<option value="${v}" ${Number(v) === days ? 'selected' : ''}>${l}</option>`).join('');
    const factsCard = preview
      ? `<section class="card card-pad coach-card">
          <div class="coach-card-head"><div><h2>本地先算出来的事实</h2><div class="card-sub">不调用 AI、不产生费用；这些数字和训练法包/教练原话就是随报告发送的证据。</div></div><span class="coach-ai-tag">${esc(coachRangeLabel(days))}</span></div>
          ${coachCompareFactsHtml(preview)}
          ${(preview.limitations || []).length ? `<div class="coach-limits"><b>数据边界</b><ul>${preview.limitations.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}
        </section>`
      : `<section class="card card-pad coach-card"><div class="coach-empty">${esc(previewError || '所选范围没有已导入的关联记录')}。可以先打一局，或把时间范围放宽。</div></section>`;
    wrap.innerHTML = coachTabsHtml() + `<div class="coach-wrap">
      ${!cfg.configured ? `<section class="card card-pad coach-card">${coachMissingKeyHtml()}</section>` : ''}
      <section class="card card-pad coach-card">
        <div class="coach-card-head"><div><h2>教练训练法对照</h2><div class="card-sub">先在本机算出训练量、模式、毕业参考、每周清单与可用动作代理，再让 DeepSeek 对照训练法包与教练原话逐项判断，并给出未来 3–5 天的训练建议。数据看不出来的动作技术，会标为「看不出」，不会硬判没做到。</div></div></div>
        <div class="coach-model-grid" style="margin-top:0">
          <div class="field"><label for="coach-compare-guide">本机训练法</label><select id="coach-compare-guide" class="input" ${guides.length > 1 ? '' : 'disabled'}>${guideOptions}</select></div>
          <div class="field"><label for="coach-compare-days">对照范围</label><select id="coach-compare-days" class="input">${daysOptions}</select></div>
          <div class="field coach-refresh-field"><label>&nbsp;</label><span class="card-sub">${preview ? `证据约 ${fmtNum(preview.evidence_chars || 0, 0)} 字符` : ''}</span></div>
        </div>
        <div class="coach-send-note">
          <b>点击生成时，DeepSeek 会收到：</b>本机训练法的标题/版本、处方、原则、毕业参考、每周清单、<b>教练原话原文</b>，以及所选范围的已导入对局统计、训练法复盘文字和 Raw Input 动作汇总（有则发）。<br>
          <b>不会发送：</b>视频、音频、原始轨迹、API Key、本机路径。<br>
          教练资料归你所有并授权使用；<b>点击即发送一次</b>，每次 1 次模型请求，按当前模型与时段计费。
        </div>
        <div class="coach-generate-row"><button type="button" class="btn primary coach-cta" id="coach-compare-generate" disabled>生成本期教练对照</button><span class="coach-generate-hint" id="coach-compare-hint"></span></div>
      </section>
      ${factsCard}
      <section class="card card-pad coach-card" id="coach-compare-report">${coachCompareReportSectionHtml()}</section>
    </div>`;
    bindCoachTabs();
    $('#coach-compare-guide')?.addEventListener('change', e => {
      state.coach.coachGuideId = e.target.value;
      renderCoachCompare();
    });
    $('#coach-compare-days')?.addEventListener('change', e => {
      state.coach.coachDays = Number(e.target.value);
      renderCoachCompare();
    });
    $('#coach-compare-generate')?.addEventListener('click', generateCoachCompare);
    updateCoachCompareButton();
    $$('[data-group-review]', $('#coach-compare-report')).forEach(b => b.addEventListener('click', () => {
      state.coach.coachActiveId = Number(b.dataset.groupReview);
      updateCoachCompareReport();
    }));
    scheduleCoachComparePoll();
  } catch (e) {
    wrap.innerHTML = coachTabsHtml() + `<div class="empty-state"><strong>教练对照页暂时没能打开</strong><span>${esc(e.message)}</span></div>`;
    bindCoachTabs();
    toast(e.message, 'error');
  }
}

/* ------------------------------------------------ 对比 / 周期复盘 */

function groupProjectName(r) {
  if (r.kind === 'auto') {
    const a = r.scope?.auto || {};
    if (a.mode === 'all') return '全部项目';
    return a.project_name || (r.scope?.rounds || [])[0]?.project_name || '项目';
  }
  const p = r.scope?.period || {};
  if (p.project_name) return p.project_name;
  if (r.kind === 'period') return p.project_name || '项目';
  const names = [...new Set((r.scope?.rounds || []).map(x => x.project_name).filter(Boolean))];
  return names.join('、') || '手动所选对局';
}

function groupReviewTitle(r) {
  if (r.kind === 'coach') {
    const c = r.scope?.coach || {};
    const range = c.range_start && c.range_end ? `${c.range_start} 至 ${c.range_end}` : '所选范围';
    return `教练对照 · ${c.guide_title || '训练法'} · ${range}`;
  }
  if (r.kind === 'auto') {
    const n = (r.scope?.rounds || []).length;
    return `自动复盘 · ${groupProjectName(r)} · ${n} 局${r.used_guide ? ' · 含训练法' : ''}`;
  }
  if (r.kind === 'period') return `${groupProjectName(r)} · ${PERIOD_LABEL[r.period_type] || ''}复盘 · ${r.scope?.period?.label || r.period_start || ''}${r.used_guide ? ' · 含训练法' : ''}`;
  return `手动对比 · ${(r.scope?.rounds || []).length} 局 · ${groupProjectName(r)}${r.used_guide ? ' · 含训练法' : ''}`;
}

function groupReviewStatus(r) {
  return { queued: '排队中', preparing: '整理本机证据', running: 'DeepSeek 分析中', done: '已完成', failed: '失败' }[r.status] || r.status;
}

function groupReportBodyHtml(cur) {
  if (!cur) return '<div class="coach-empty">选择一份对比报告，或从上方生成。报告会保存在本机。</div>';
  if (cur.status === 'queued' || cur.status === 'preparing' || cur.status === 'running') {
    const start = new Date(cur.started_at || cur.created_at).getTime();
    const sec = Number.isFinite(start) ? Math.max(0, Math.round((Date.now() - start) / 1000)) : 0;
    const sub = cur.status === 'preparing' ? '正在本机整理证据；这时还没有请求 DeepSeek，不会产生费用。证据较多时可能需要几秒。'
      : cur.status === 'queued' ? '已排队，稍后自动开始。多个周期任务按顺序执行。' : 'DeepSeek 正在对比分析，可离开页面；回来后报告还在。';
    return `<div class="coach-pending"><div class="coach-spinner"></div><div><b>${esc(groupReviewStatus(cur))}…</b><div class="coach-pending-sub">${esc(cur.model)} · 强度 ${esc(COACH_EFFORT_LABEL[cur.reasoning_effort] || cur.reasoning_effort)} · 已用 ${sec} 秒。${esc(sub)}</div></div></div>`;
  }
  if (cur.status === 'failed') {
    return `<div class="coach-fail"><b>${cur.kind === 'auto' ? '这份自动复盘没有完成' : '这份对比复盘没有完成'}</b><div class="coach-fail-msg">${esc(cur.error_message || '请求失败，请稍后重试')}</div><div class="coach-fail-sub">不会自动重试，避免重复扣费。${cur.error_code === 'evidence_too_large' || cur.error_code === 'context_too_large' ? '这次没有向模型发请求。' : ''}${cur.kind === 'auto' ? '可以点下方重新生成这一批；或等下一轮达到局数后自动触发。' : '可以调整选择后重新生成。'}</div></div>`;
  }
  if (cur.status === 'done' && !cur.result) {
    return `<div class="coach-note">AI 返回了格式不规范的文本，下面原样显示（不渲染 HTML）：</div><pre class="coach-raw">${esc(cur.raw_text || '（空回答）')}</pre>`;
  }
  if (cur.status !== 'done' || !cur.result) return '';
  const r = cur.result;
  const findings = (r.findings || []).map(x => `<div class="group-finding group-f-${esc(x.kind)}">
    <div class="group-finding-head"><span class="group-kind">${esc(GROUP_KIND_LABEL[x.kind] || '观察')}</span><b>${esc(x.title)}</b><span class="group-confidence">${esc(GROUP_CONFIDENCE[x.confidence] || '')}</span></div>
    ${x.interpretation ? `<div class="coach-issue-row"><span class="coach-label">解读</span><div>${esc(x.interpretation)}</div></div>` : ''}
    ${reviewDataHtml(x.evidence)}
  </div>`).join('');
  const actions = (r.actions || []).map((x, i) => `<div class="coach-drill"><b>${i + 1}. ${esc(x.name)}</b><div>${esc(x.how)}</div>${x.metric ? `<div class="coach-drill-metric">衡量：${esc(x.metric)}</div>` : ''}</div>`).join('');
  const usage = cur.usage || {};
  const parts = [];
  if (usage.prompt_tokens != null) parts.push(`输入 ${fmtNum(usage.prompt_tokens, 0)}`);
  if (usage.completion_tokens != null) parts.push(`输出 ${fmtNum(usage.completion_tokens, 0)}`);
  if (usage.reasoning_tokens != null) parts.push(`其中思考 ${fmtNum(usage.reasoning_tokens, 0)}`);
  if (cur.latency_ms != null) parts.push(`耗时 ${(Number(cur.latency_ms) / 1000).toFixed(1)} 秒`);
  return `${cur.stale ? `<div class="note-box coach-stale">${esc((cur.stale_reasons || ['来源数据已变化']).join('；'))}。这份报告保留的是生成当时的证据，可重新生成；不会自动调用。</div>` : ''}
    <div class="coach-summary"><div class="coach-sec-title">总体结论</div><div>${esc(r.summary || '')}</div></div>
    ${findings ? `<div class="coach-block"><div class="coach-sec-title">关键发现</div>${findings}</div>` : ''}
    ${actions ? `<div class="coach-block"><div class="coach-sec-title">接下来怎么练</div>${actions}</div>` : ''}
    ${reviewLimitsHtml('数据边界', r.data_limits)}
    <div class="coach-result-foot">${parts.length ? `本次用量：${esc(parts.join(' · '))}。` : ''}默认只显示结论与做法；需要核对时点开每条「查看数据依据」或末尾「数据边界」。<br>AI 生成可能有误；以原始记录为准。费用按你调用时的 DeepSeek 官方价格从你的账户扣除。</div>`;
}

function groupReportCardHtml(cur) {
  if (!cur) return '<div class="coach-empty">暂无对比报告。</div>';
  const regenText = cur.kind === 'auto' ? '重新生成这份自动复盘' : '重新生成这份对比';
  return `<div class="coach-result-head"><div><b>${esc(groupReviewTitle(cur))}</b><div class="card-sub">${esc(fmtDateTime(cur.created_at))} · ${esc(cur.model)} · ${esc(COACH_EFFORT_LABEL[cur.reasoning_effort] || cur.reasoning_effort)} · ${esc(groupReviewStatus(cur))}${cur.used_guide ? ` · 结合训练法：${esc(cur.used_guide.title || '训练法')} v${esc(cur.used_guide.version || '')}` : ''}</div></div><span class="coach-ai-tag">AI 生成</span></div>
    ${groupReportBodyHtml(cur)}
    ${cur.status === 'done' || cur.status === 'failed' ? `<div class="filters" style="margin-top:10px"><button type="button" class="btn small" id="group-regenerate">${regenText}</button><span class="muted small">会再次请求模型并计费；高峰时会确认。</span></div>` : ''}`;
}

function groupAllReports() {
  const w = state.coach.workspace || {};
  return [...(w.selected_reports || []), ...(w.auto_reports || []), ...(w.reports || [])]
    .sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')) || (Number(b.id) || 0) - (Number(a.id) || 0));
}

function currentGroupReport() {
  const all = groupAllReports();
  return all.find(r => Number(r.id) === Number(state.coach.groupActiveId)) || all[0] || null;
}

async function confirmGroupBilling(cfg, count = 1) {
  const curP = cfg?.pricing?.current || {};
  if (!curP.is_peak) return true;
  const sel = cfg.selected || {};
  const price = (cfg.pricing?.known_models || {})[sel.model];
  const wait = coachWaitText(coachMinutesLeft(curP.next_change_at));
  const detail = price ? `所选模型 ${sel.model} 的高峰价：输入（缓存命中）¥${coachMoney(price.peak.input_cache_hit)}、输入（缓存未命中）¥${coachMoney(price.peak.input_cache_miss)}、输出 ¥${coachMoney(price.peak.output)} / 百万 tokens；空闲约 5 折。` : '当前模型暂无内置价格资料，以 DeepSeek 官方计费为准。';
  return uiConfirm(`现在是 DeepSeek 高峰时段（${curP.reason}），本次${count > 1 ? ` ${count} 个任务、共 ${count} 次模型请求` : ' 1 次模型请求'}按高峰价计费。\n${detail}\n下一次切换：${curP.next_change_label}（约 ${wait} 后）。不着急可等空闲再生成。\n\n仍要现在生成吗？`, { title: '现在是高峰价，确认生成？', confirmText: '仍要现在生成', cancelText: '等空闲再生成' });
}

function coachMissingKeyHtml() {
  return '<div class="note-box">还没有配置并验证 DeepSeek API Key。先去“单局复盘”页填入 Key；本机加密保存，不会写入数据库或备份。</div>';
}

async function startGroupReview(body, count = 1) {
  const cfg = state.coach.config || await api('/api/ai/config');
  state.coach.config = cfg;
  if (!cfg.configured) throw new Error('请先在“单局复盘”页保存并验证 DeepSeek API Key');
  const sel = cfg.selected || {};
  if (!sel.model) throw new Error('模型列表尚未就绪，请刷新模型列表');
  await ensureCoachGuide();
  if (body.kind !== 'coach') body = { ...body, guide_id: activeGuideId() };
  if (!(await confirmGroupBilling(cfg, count))) return null;
  const res = await api('/api/ai/group-reviews', { method: 'POST', body: { ...body, model: sel.model, effort: sel.effort } });
  return res.review;
}

function afterGroupStarted(review) {
  if (!review) return;
  state.coach.groupActiveId = review.id;
  state.coach.tab = 'group';
  state.records.selected = [];
  if ($('#modal-root')?.innerHTML.trim()) closeModal(false);
  if (location.hash === '#coach') renderView(); else location.hash = 'coach';
}

async function openBatchReviewModal() {
  const ids = (state.records.selected || []).map(Number).filter(Number.isFinite);
  if (!ids.length) return;
  if (ids.length > 20) { toast('一次最多对比 20 局，请减少选择', 'error'); return; }
  let cfg, all;
  try { await ensureCoachGuide(); [cfg, all] = await Promise.all([api('/api/ai/config'), api('/api/rounds?limit=500')]); state.coach.config = cfg; }
  catch (e) { toast(e.message, 'error'); return; }
  const chosen = ids.map(id => (all.rounds || []).find(r => Number(r.id) === id)).filter(Boolean);
  const groups = {};
  for (const r of chosen) { const k = r.game + ':' + r.project_name; (groups[k] ||= { name: r.project_name, game: r.game, n: 0 }).n++; }
  const groupHtml = Object.values(groups).map(g => `<span class="tag-muted">${esc(g.name)} × ${g.n}</span>`).join(' ');
  const unavailable = ids.length - chosen.length;
  const root = $('#modal-root');
  root.innerHTML = `<div class="modal-backdrop"><div class="modal narrow" role="dialog" aria-modal="true" aria-labelledby="batch-title">
    <div class="modal-head"><div><h2 id="batch-title">对比所选 ${ids.length} 局</h2><div class="modal-sub">生成一份对比报告，不是按局分别收费；每份报告只请求 DeepSeek 一次。</div></div><button type="button" class="btn small ghost" data-batch-close>稍后</button></div>
    <div class="modal-body">
      <div class="path-row" style="flex-wrap:wrap;gap:6px">${groupHtml || '<span class="muted">没有可用的对局</span>'}</div>
      ${unavailable ? `<div class="note-box warn-note">有 ${unavailable} 局已不存在，提交前请重新选择。</div>` : ''}
      <div class="info-box" style="margin-top:11px">发给 DeepSeek 的是本机整理的<b>统计与备注</b>：已确认指标、可用的逐杀/声音计时统计、标签备注和配置变化；若开启「结合训练法」，还会发送训练法包（含教练原话全文）。<b>不上传视频、音频、截图、API Key 或本机路径。</b>手动多选不是随机样本；不同项目的分数不会互相比较。</div>
      ${guideToggleHtml(state.coach.guides, state.coach.guideId, state.coach.useGuide, 'batch')}
      ${cfg.configured ? `<div class="coach-recommend" style="margin-top:10px"><b>${esc((cfg.models || []).find(m => m.id === cfg.selected?.model)?.name || cfg.selected?.model)} · ${esc(COACH_EFFORT_LABEL[cfg.selected?.effort] || cfg.selected?.effort)}</b><div class="coach-rec-reason">沿用 AI 复盘页当前选择的模型和推理强度。${cfg.pricing?.current?.is_peak ? '现在是高峰时段，提交前还会再次确认价格。' : '现在不是高峰时段。'}</div></div>` : coachMissingKeyHtml()}
      <div class="modal-foot">${cfg.configured ? `<button type="button" class="btn primary" id="batch-confirm" ${unavailable ? 'disabled' : ''}>开始对比（1 次请求）</button>` : '<button type="button" class="btn primary" id="batch-config">去配置 API Key</button>'}</div>
    </div>
  </div></div>`;
  const close = () => closeModal(false);
  $('[data-batch-close]', root).addEventListener('click', close);
  bindGuideToggle(root, 'batch', openBatchReviewModal);
  $('#batch-config', root)?.addEventListener('click', () => { state.coach.tab = 'single'; close(); if (location.hash === '#coach') renderView(); else location.hash = 'coach'; });
  $('#batch-confirm', root)?.addEventListener('click', async e => {
    const btn = e.currentTarget; btn.disabled = true; btn.textContent = '正在提交…';
    try { const review = await startGroupReview({ kind: 'selected', round_ids: ids }, 1); afterGroupStarted(review); }
    catch (err) { toast(err.message, 'error'); btn.disabled = false; btn.textContent = '开始对比（1 次请求）'; }
  });
}

async function loadGroupWorkspace() {
  state.coach.workspace = await api('/api/ai/period-reviews/workspace');
  return state.coach.workspace;
}

function groupReportHistoryHtml(all, activeId) {
  return all.slice(0, 16).map(r => `<button type="button" class="group-history-item ${Number(r.id) === Number(activeId) ? 'active' : ''}" data-group-review="${r.id}">
    <span>${esc(fmtDateTime(r.created_at))}</span><span>${esc(groupReviewTitle(r))}</span><span class="coach-history-state state-${esc(r.status)}">${esc(groupReviewStatus(r))}${r.stale ? ' · ' + esc(reviewStaleLabel(r)) : ''}</span>
  </button>`).join('');
}

function periodOptionsHtml(options, game) {
  if (!options.length) return '<div class="coach-empty">这个项目还没有已结束且有已确认分数的周期。先训练几局，结束后再来复盘。</div>';
  return options.map(o => {
    const rep = o.report_id ? `<span class="coach-history-state state-${esc(o.report_status || '')}">${esc(groupReviewStatus({status:o.report_status}))}</span>` : (o.skipped ? '<span class="muted small">本期已跳过</span>' : '');
    return `<div class="period-option-row"><div><b>${esc(o.label)}</b><div class="card-sub">${o.rounds} 局 / ${o.active_days} 个活跃日 · 最高录像 ${esc(fmtScore(o.best?.score, game))} · 最低录像 ${esc(fmtScore(o.worst?.score, game))}${o.best ? '' : ' · 无可保留录像的极值'}</div></div><div class="filters">${rep}<button type="button" class="btn small ${o.report_id ? '' : 'primary'}" data-period-start="${esc(o.period_start)}">${o.report_id ? '查看报告' : '生成周期对比'}</button></div></div>`;
  }).join('');
}

async function renderCoachGroup() {
  const wrap = $('#view');
  try {
    await ensureCoachGuide();
    const [cfg] = await Promise.all([api('/api/ai/config')]);
    state.coach.config = cfg;
    const ws = await loadGroupWorkspace();
    state.projects = state.projects?.length ? state.projects : (await api('/api/projects')).projects || [];
    const periodState = state.coach.period;
    if (!periodState.projectId && state.projects.length) periodState.projectId = state.projects[0].id;
    let options = periodState.options || [];
    let optionsError = '';
    if (periodState.projectId) {
      try { options = (await api(`/api/ai/period-reviews/options?project_id=${periodState.projectId}&period_type=${periodState.type}&limit=12`)).periods || []; periodState.options = options; }
      catch (e) { optionsError = e.message; }
    }
    const planGame = (state.projects.find(p => Number(p.id) === Number(periodState.projectId)) || {}).game || null;
    let all = groupAllReports();
    if (state.coach.groupActiveId && !all.some(r => Number(r.id) === Number(state.coach.groupActiveId))) {
      try {
        const extra = (await api('/api/ai/group-reviews/' + state.coach.groupActiveId)).review;
        if (extra.kind === 'auto') {
          if (!Array.isArray(state.coach.workspace.auto_reports)) state.coach.workspace.auto_reports = [];
          state.coach.workspace.auto_reports.unshift(extra);
        } else {
          (extra.kind === 'period' ? state.coach.workspace.reports : state.coach.workspace.selected_reports).unshift(extra);
        }
        all = groupAllReports();
      } catch (e) { state.coach.groupActiveId = null; }
    }
    const current = currentGroupReport();
    if (current && !state.coach.groupActiveId) state.coach.groupActiveId = current.id;
    const subs = state.coach.workspace.subscriptions || [];
    const due = state.coach.workspace.due || [];
    const projOptions = (state.projects || []).map(p => `<option value="${p.id}">${esc(p.name)} · ${esc(GAME_LABEL[p.game] || p.game)}</option>`).join('');
    const subHtml = subs.length ? subs.map(s => `<span class="period-sub-chip">${esc(s.project_name)} · ${esc(PERIOD_LABEL[s.period_type] || s.period_type)}报 <button type="button" data-unsub="${s.project_id}:${s.period_type}" aria-label="关闭提醒">×</button></span>`).join('') : '<span class="muted small">还没有订阅。默认不提醒。</span>';
    const dueHtml = due.length ? due.map(d => `<div class="period-due-row"><div><b>${esc(d.project_name)} · ${esc(d.label)}</b><div class="card-sub">${d.rounds} 局 / ${d.days} 个活跃日。生成将进行 1 次模型请求。</div></div><button type="button" class="btn small primary" data-due-start="${d.project_id}:${d.period_type}:${esc(d.period_start)}">复盘这个周期</button></div>`).join('') : '<div class="muted small">当前没有到期的周期提醒。</div>';
    const groupGuideOn = state.coach.hasGuide && state.coach.useGuide;
    const groupGuideCard = state.coach.hasGuide ? `<section class="card card-pad coach-card">
        <div class="coach-card-head"><div><h2>结合训练法</h2><div class="card-sub">开启后，「对比 / 周期」会把本机训练法包（含教练原话全文）随所选对局或周期证据一起发给 DeepSeek。教练资料归你所有，点击生成即发送一次；只影响之后生成的报告，不改历史报告。</div></div></div>
        ${guideToggleHtml(state.coach.guides, state.coach.guideId, state.coach.useGuide, 'coach')}
        <div class="coach-fine">${groupGuideOn ? '当前已开启：训练法会参与本次对比/周期分析的解读与建议。' : '当前未开启：本次分析只使用对局统计，不发送训练法包。'}</div>
      </section>` : '';
    wrap.innerHTML = coachTabsHtml() + `<div class="coach-wrap">
      ${!cfg.configured ? `<section class="card card-pad coach-card">${coachMissingKeyHtml()}</section>` : ''}
      ${groupGuideCard}
      <section class="card card-pad coach-card">
        <div class="coach-card-head"><div><h2>周期提醒</h2><div class="card-sub">按项目订阅日/周/月。只在打开主窗口时检查到期项；<b>不会自动调用模型或扣费</b>，每次生成都要你点击。</div></div></div>
        <div class="filters" style="margin-bottom:8px"><select id="period-sub-project" class="input" aria-label="订阅项目">${projOptions || '<option value="">暂无项目</option>'}</select><select id="period-sub-type" class="input" aria-label="周期"><option value="day">日报</option><option value="week" selected>周报</option><option value="month">月报</option></select><button type="button" class="btn small" id="period-sub-add">开启提醒</button></div>
        <div class="period-sub-list">${subHtml}</div>
        <div class="group-due">${dueHtml}</div>
      </section>
      <section class="card card-pad coach-card">
        <h2>周期对比</h2><div class="card-sub">周报看整周每天的变化，月报比较月内各周；趋势来自<b>全部已确认对局</b>，最高/最低录像只作具体案例，不拿极值代替整体水平。只允许复盘已经结束的周期。</div>
        <div class="filters" style="margin-top:10px"><select id="period-plan-project" class="input" aria-label="周期项目">${(state.projects || []).map(p => `<option value="${p.id}" ${Number(periodState.projectId) === Number(p.id) ? 'selected' : ''}>${esc(p.name)} · ${esc(GAME_LABEL[p.game] || p.game)}</option>`).join('')}</select><select id="period-plan-type" class="input" aria-label="周期类型"><option value="day" ${periodState.type === 'day' ? 'selected' : ''}>日报</option><option value="week" ${periodState.type === 'week' ? 'selected' : ''}>周报</option><option value="month" ${periodState.type === 'month' ? 'selected' : ''}>月报</option></select></div>
        <div class="period-options">${optionsError ? `<div class="note-box">${esc(optionsError)}</div>` : periodOptionsHtml(options, planGame)}</div>
        <div class="coach-fine">周期结束后才会出现；没有可保留的录像时仍可基于已确认汇总做有限复盘。生成前会确认一次请求，高峰另确认。</div>
      </section>
      <section class="card card-pad coach-card" id="group-detail">
        <div class="coach-card-head"><div><h2>对比报告</h2><div class="card-sub">${all.length ? '点击下方历史切换。报告保存生成当时的证据；来源后来变化只提示，不自动重调。' : '还没有批量或周期报告。'}</div></div></div>
        ${all.length ? `<div class="group-history">${groupReportHistoryHtml(all, state.coach.groupActiveId)}</div>` : ''}
        ${groupReportCardHtml(current)}
      </section>
    </div>`;
    bindCoachTabs();
    bindGuideToggle($('#view'), 'coach', renderCoachGroup);
    $('#period-sub-add').addEventListener('click', async () => {
      const project_id = Number($('#period-sub-project').value), period_type = $('#period-sub-type').value;
      if (!project_id) return toast('请选择项目', 'error');
      try { await api('/api/ai/period-reviews/subscription', { method: 'POST', body: { project_id, period_type, enabled: true } }); toast('已开启周期提醒'); await renderCoachGroup(); } catch (e) { toast(e.message, 'error'); }
    });
    $$('[data-unsub]').forEach(b => b.addEventListener('click', async () => {
      const [pid, pt] = b.dataset.unsub.split(':');
      try { await api('/api/ai/period-reviews/subscription', { method: 'POST', body: { project_id: Number(pid), period_type: pt, enabled: false } }); toast('已关闭提醒，历史报告仍保留'); await renderCoachGroup(); } catch (e) { toast(e.message, 'error'); }
    }));
    $$('[data-due-start]').forEach(b => b.addEventListener('click', async () => {
      const [pid, pt, ps] = b.dataset.dueStart.split(':');
      try { const review = await startGroupReview({ kind: 'period', project_id: Number(pid), period_type: pt, period_start: ps }, 1); afterGroupStarted(review); }
      catch (e) { toast(e.message, 'error'); }
    }));
    $('#period-plan-project').addEventListener('change', e => { periodState.projectId = Number(e.target.value); periodState.options = []; renderCoachGroup(); });
    $('#period-plan-type').addEventListener('change', e => { periodState.type = e.target.value; periodState.options = []; renderCoachGroup(); });
    $$('[data-period-start]').forEach(b => b.addEventListener('click', async () => {
      const opt = options.find(o => o.period_start === b.dataset.periodStart); if (!opt) return;
      if (opt.report_id) { state.coach.groupActiveId = opt.report_id; await renderCoachGroup(); $('#group-detail')?.scrollIntoView({ behavior: 'smooth', block: 'start' }); return; }
      try { const review = await startGroupReview({ kind: 'period', project_id: periodState.projectId, period_type: periodState.type, period_start: opt.period_start }, 1); afterGroupStarted(review); }
      catch (e) { toast(e.message, 'error'); }
    }));
    $$('[data-group-review]').forEach(b => b.addEventListener('click', () => { state.coach.groupActiveId = Number(b.dataset.groupReview); updateGroupDetail(); }));
    bindGroupRegenerate();
    scheduleGroupPoll();
  } catch (e) {
    wrap.innerHTML = coachTabsHtml() + `<div class="empty-state"><strong>对比 / 周期页暂时没能打开</strong><span>${esc(e.message)}</span></div>`;
    bindCoachTabs();
    toast(e.message, 'error');
  }
}

function bindGroupRegenerate() {
  const btn = $('#group-regenerate');
  if (!btn) return;
  btn.addEventListener('click', async () => {
    const cur = currentGroupReport(); if (!cur) return;
    try {
      let body;
      if (cur.kind === 'auto') body = { kind: 'auto', round_ids: (cur.scope?.rounds || []).map(x => x.round_id), auto: cur.scope?.auto || {} };
      else if (cur.kind === 'period') body = { kind: 'period', project_id: cur.project_id, period_type: cur.period_type, period_start: cur.period_start };
      else body = { kind: 'selected', round_ids: (cur.scope?.rounds || []).map(x => x.round_id) };
      btn.disabled = true; btn.textContent = '正在提交…';
      const review = await startGroupReview(body, 1);
      if (review) { state.coach.groupActiveId = review.id; toast('已提交，DeepSeek 正在重新对比…'); await renderCoachGroup(); }
      else { btn.disabled = false; btn.textContent = cur.kind === 'auto' ? '重新生成这份自动复盘' : '重新生成这份对比'; }
    } catch (e) { toast(e.message, 'error'); btn.disabled = false; btn.textContent = cur.kind === 'auto' ? '重新生成这份自动复盘' : '重新生成这份对比'; }
  });
}

function updateGroupDetail() {
  const root = $('#group-detail');
  if (!root) return;
  const cur = currentGroupReport();
  root.innerHTML = `<div class="coach-card-head"><div><h2>对比报告</h2><div class="card-sub">报告保存生成当时的证据；来源后来变化只提示，不自动重调。</div></div></div>
    ${(state.coach.workspace && groupAllReports().length) ? `<div class="group-history">${groupReportHistoryHtml(groupAllReports(), state.coach.groupActiveId)}</div>` : ''}
    ${groupReportCardHtml(cur)}`;
  $$('[data-group-review]', root).forEach(b => b.addEventListener('click', () => { state.coach.groupActiveId = Number(b.dataset.groupReview); updateGroupDetail(); }));
  bindGroupRegenerate();
}

function scheduleGroupPoll() {
  if (state.coach.groupPollTimer) { clearInterval(state.coach.groupPollTimer); state.coach.groupPollTimer = null; }
  const cur = currentGroupReport();
  if (!cur || !['queued', 'preparing', 'running'].includes(cur.status)) return;
  const id = Number(cur.id);
  state.coach.groupPollTimer = setInterval(async () => {
    if (state.view !== 'coach' || state.coach.tab !== 'group') { clearCoachTimers(); return; }
    try {
      const review = (await api('/api/ai/group-reviews/' + id)).review;
      for (const key of ['reports', 'selected_reports', 'auto_reports']) {
        const arr = state.coach.workspace?.[key] || [];
        const i = arr.findIndex(x => Number(x.id) === id);
        if (i >= 0) arr[i] = review;
      }
      updateGroupDetail();
      if (!['queued', 'preparing', 'running'].includes(review.status)) {
        clearInterval(state.coach.groupPollTimer); state.coach.groupPollTimer = null;
        if (review.status === 'failed') toast('对比复盘没有完成：' + (review.error_message || '未知错误'), 'error');
        else toast('对比复盘已完成');
      }
    } catch (e) { clearInterval(state.coach.groupPollTimer); state.coach.groupPollTimer = null; toast(e.message, 'error'); }
  }, 1000);
}

async function maybeShowPeriodDue() {
  if (state.coach.periodDueShown) return;
  try {
    const ws = await api('/api/ai/period-reviews/workspace');
    const due = ws.due || [];
    if (!due.length) return;
    state.coach.periodDueShown = true;
    const cfg = await api('/api/ai/config'); state.coach.config = cfg;
    const rows = due.map((d, i) => `<label class="period-due-choice"><input type="checkbox" data-due-pick="${i}" checked><span><b>${esc(d.project_name)} · ${esc(d.label)}</b><small>${d.rounds} 局 / ${d.days} 个活跃日 · 每日最高/最低录像仅作案例；生成 1 次模型请求</small></span></label>`).join('');
    const root = $('#modal-root');
    root.innerHTML = `<div class="modal-backdrop"><div class="modal narrow" role="dialog" aria-modal="true" aria-labelledby="due-title">
      <div class="modal-head"><div><h2 id="due-title">这些周期结束了，要复盘吗？</h2><div class="modal-sub">打开窗口时才提醒一次。没有你点击，不会请求 DeepSeek，也不会产生费用。</div></div><button type="button" class="btn small ghost" id="due-later">稍后</button></div>
      <div class="modal-body"><div class="period-due-choices">${rows}</div>
        <div class="info-box" style="margin-top:11px">每项生成一份报告，各 1 次请求。模型：<b>${esc(cfg.selected?.model || '未配置')}</b> · 强度：<b>${esc(COACH_EFFORT_LABEL[cfg.selected?.effort] || cfg.selected?.effort || '未配置')}</b>。${cfg.configured ? '' : '还没有 API Key，需先配置。'}</div>
        <div class="modal-foot"><button type="button" class="btn" id="due-skip">本期不再提醒</button>${cfg.configured ? '<button type="button" class="btn primary" id="due-generate">生成所选</button>' : '<button type="button" class="btn primary" id="due-config">去配置 API Key</button>'}</div>
      </div></div></div>`;
    const close = () => closeModal(false);
    $('#due-later').addEventListener('click', close);
    $('#due-config')?.addEventListener('click', () => { state.coach.tab = 'single'; close(); if (location.hash === '#coach') renderView(); else location.hash = 'coach'; });
    $('#due-skip').addEventListener('click', async () => {
      try { for (const d of due) await api('/api/ai/period-reviews/skip', { method: 'POST', body: { project_id: d.project_id, period_type: d.period_type, period_start: d.period_start } }); toast('这些周期本期不再提醒'); close(); }
      catch (e) { toast(e.message, 'error'); }
    });
    $('#due-generate')?.addEventListener('click', async e => {
      const picked = $$('[data-due-pick]:checked', root).map(x => due[Number(x.dataset.duePick)]);
      if (!picked.length) { toast('请至少选择一个周期', 'error'); return; }
      const btn = e.currentTarget; btn.disabled = true; btn.textContent = '正在提交…';
      try {
        if (!(await confirmGroupBilling(cfg, picked.length))) { btn.disabled = false; btn.textContent = '生成所选'; return; }
        let first = null;
        for (const d of picked) {
          const res = await api('/api/ai/group-reviews', { method: 'POST', body: { kind: 'period', project_id: d.project_id, period_type: d.period_type, period_start: d.period_start, model: cfg.selected.model, effort: cfg.selected.effort } });
          first ||= res.review;
        }
        close();
        if (first) afterGroupStarted(first);
      } catch (err) { toast(err.message, 'error'); btn.disabled = false; btn.textContent = '生成所选'; }
    });
  } catch (e) { /* 本地未启动/重启时不影响页面 */ }
}

/* ---------------------------------------------------------- 自动复盘 */

function autoModeName(mode) { return mode === 'all' ? 'all' : 'project'; }

function autoNumber(value, fallback) {
  const n = Number(value);
  return Number.isFinite(n) ? Math.trunc(n) : fallback;
}

function autoSignature(data) {
  const st = data?.status || {};
  return JSON.stringify({
    s: data?.settings || {},
    st: [st.state, st.configured, st.model, st.effort, st.is_peak, st.busy, (st.blockers || []).map(b => b.code)],
    r: (data?.rules || []).map(r => [r.id, r.scope, r.project_id, r.every_n, r.enabled, r.pending, r.remaining, r.source, r.last_review_id]),
    g: [data?.guide?.id, data?.guide?.version, (data?.guide_suggestions || []).map(s => [s.project_id, s.every_n])],
    rep: (data?.reports || []).map(r => [r.id, r.status, r.stale, r.finished_at]),
  });
}

function autoStatusHtml(data) {
  const st = data.status || {}, settings = data.settings || {};
  if (!settings.enabled) {
    return `<div class="auto-status auto-status-off"><b>自动复盘未开启</b><span>打开上方的开关后，达到设定局数会按规则自动生成复盘；在此之前不会自动请求模型。</span></div>`;
  }
  const blockers = st.blockers || [];
  if (blockers.length) {
    const title = st.state === 'peak' ? '高峰时段暂停，等空闲再自动复盘'
      : st.state === 'busy' ? '正在让路给录制或游戏'
      : st.state === 'blocked' ? '暂时不能自动复盘' : '等待中';
    return `<div class="auto-status ${st.state === 'peak' || st.state === 'busy' ? 'auto-status-wait' : 'auto-status-warn'}"><b>${esc(title)}</b><ul>${blockers.map(b => `<li>${esc(b.message)}</li>`).join('')}</ul></div>`;
  }
  if (st.state === 'ready') {
    return `<div class="auto-status auto-status-run"><b>已有规则达到触发条件，正在自动提交…</b><span>提交后到下方「自动复盘记录」查看；报告完成前会显示进行中。</span></div>`;
  }
  return `<div class="auto-status auto-status-on"><b>自动复盘运行中</b><span>后台会监听新完成的对局；达到设定局数后自动提交。录制中或游戏在前台时会等离开游戏再执行；关闭 AimLog 时不会触发。</span></div>`;
}

function autoRuleRowHtml(rule, data) {
  const mode = autoModeName(data.settings?.mode);
  const active = rule.scope === mode;
  const enabled = Boolean(rule.enabled);
  const pct = Math.max(0, Math.min(100, rule.every_n ? rule.pending / rule.every_n * 100 : 0));
  const name = rule.scope === 'all'
    ? '<span class="auto-rule-title">所有项目一起连续训练</span>'
    : `${gameTag(rule.game)}<span class="auto-rule-title">${esc(rule.project_name || '项目')}</span>`;
  const badges = [
    rule.source === 'guide' ? '<span class="tag-muted">来自训练法</span>' : '',
    active ? '' : '<span class="tag-muted">当前触发方式未启用</span>',
    enabled ? '' : '<span class="tag-muted">已暂停</span>',
  ].filter(Boolean).join(' ');
  const progress = !active
    ? `已累计 ${rule.pending} 局；切回「${rule.scope === 'all' ? '所有项目一起触发' : '按项目分别触发'}」后继续计数`
    : rule.pending >= rule.every_n
      ? `已累计 ${rule.pending} / ${rule.every_n} 局，已达到触发条件`
      : `已累计 ${rule.pending} / ${rule.every_n} 局，再完成 ${rule.remaining} 局触发`;
  return `<div class="auto-rule${active ? '' : ' paused'}${enabled ? '' : ' disabled-rule'}" data-auto-rule="${rule.id}">
    <div class="auto-rule-main">
      <div class="auto-rule-name">${name} ${badges}</div>
      <div class="auto-rule-progress" data-auto-rule-progress="${rule.id}">${esc(progress)}</div>
      <div class="meter auto-meter"><i style="width:${pct.toFixed(1)}%"></i></div>
    </div>
    <div class="auto-rule-controls">
      <label class="auto-n">每 <input type="number" class="input auto-n-input" data-auto-n="${rule.id}" min="2" max="50" step="1" value="${rule.every_n}" inputmode="numeric" aria-label="触发局数"> 局</label>
      <button type="button" class="btn small" data-auto-rule-save="${rule.id}">保存</button>
      <label class="switch" title="${enabled ? '暂停这条规则' : '启用这条规则'}"><input type="checkbox" data-auto-rule-toggle="${rule.id}" aria-label="启用这条规则" ${enabled ? 'checked' : ''}><span></span></label>
      <button type="button" class="btn small ghost" data-auto-rule-delete="${rule.id}">删除</button>
    </div>
  </div>`;
}

function autoProjectSectionHtml(data) {
  const rules = (data.rules || []).filter(r => r.scope === 'project');
  const cands = (data.candidates || []).filter(c => !c.rule_id);
  const rows = rules.length
    ? rules.map(r => autoRuleRowHtml(r, data)).join('')
    : '<div class="coach-empty">还没有按项目的自动复盘规则。可以从训练法导入每项局数，或在下面添加一个项目。</div>';
  const options = cands.map(c => `<option value="${c.project_id}" data-suggest="${c.suggested_every_n || ''}">${esc(c.project_name)} · ${esc(GAME_LABEL[c.game] || c.game)}${c.suggested_every_n ? ` · 训练法每 ${c.suggested_every_n} 局` : ''}</option>`).join('');
  const firstSuggest = Math.min(50, Math.max(2, Number(cands[0]?.suggested_every_n) || 20));
  const addForm = cands.length
    ? `<div class="auto-add-row"><select id="auto-add-project" class="input" aria-label="添加规则的项目">${options}</select><label class="auto-n">每 <input type="number" class="input auto-n-input" id="auto-add-n" min="2" max="50" step="1" value="${firstSuggest}" inputmode="numeric" aria-label="触发局数"> 局</label><button type="button" class="btn small primary" id="auto-add-rule">添加规则</button></div>`
    : '<div class="auto-add-row muted small">所有项目都已有规则。需要调整局数时直接改上面的数字并保存。</div>';
  return `<div class="auto-rules">${rows}</div>${addForm}`;
}

function autoAllSectionHtml(data) {
  const allRule = (data.rules || []).find(r => r.scope === 'all');
  if (allRule) return `<div class="auto-rules">${autoRuleRowHtml(allRule, data)}</div>`;
  return `<div class="auto-rules"><div class="coach-empty">还没有「所有项目一起」的规则。所有项目（含不同项目）合计连续完成 N 局后自动复盘一次；不同项目的分数不会互相比较。</div></div>
    <div class="auto-add-row"><label class="auto-n">每 <input type="number" class="input auto-n-input" id="auto-all-n" min="2" max="50" step="1" value="30" inputmode="numeric" aria-label="触发局数"> 局</label><button type="button" class="btn small primary" id="auto-all-add">添加规则</button></div>`;
}

function autoGuideCardHtml(data) {
  const guide = data.guide;
  if (!guide) return '';
  const cfg = data.settings || {};
  const opts = data.guide_options || [];
  const suggestions = data.guide_suggestions || [];
  const picker = opts.length > 1
    ? `<select class="input guide-select" id="auto-guide-select" aria-label="自动复盘使用的训练法">${opts.map(g => `<option value="${esc(g.id)}" ${g.id === guide.id ? 'selected' : ''}>${esc(g.title || g.id)} · v${esc(g.version || '')}</option>`).join('')}</select>`
    : `<span class="guide-toggle-name">${esc(guide.title || guide.id)}<span class="guide-toggle-ver">v${esc(guide.version || '')}</span></span>`;
  const sug = suggestions.length
    ? `<div class="auto-guide-suggest"><span class="muted small">训练法日常处方建议：</span>${suggestions.map(s => `<span class="tag-muted">${esc(s.task_label || s.project_name)} · 每 ${s.every_n} 局</span>`).join(' ')}</div>`
    : '<div class="auto-guide-suggest muted small">训练法的日常处方里没有匹配到本机项目的按局数练习。</div>';
  return `<section class="card card-pad coach-card auto-card">
    <div class="coach-card-head"><div><h2>结合训练法</h2><div class="card-sub">可以把训练法日常处方里每个项目的局数导入为自动复盘规则；也可以让自动复盘带上训练法包（含教练原话全文）一起分析。教练资料只在本机，发送前请确认下方开关。</div></div></div>
    <div class="auto-guide-row">
      ${picker}
      <label class="guide-toggle"><input type="checkbox" id="auto-use-guide" ${cfg.use_guide ? 'checked' : ''}><span>自动复盘时结合训练法</span></label>
      <span class="spacer"></span>
      <button type="button" class="btn small primary" id="auto-import-guide" ${suggestions.length ? '' : 'disabled'}>从训练法导入每项局数</button>
    </div>
    ${sug}
    <div class="guide-toggle-hint">${cfg.use_guide ? '开启时，自动复盘的证据会额外带上本机训练法包（含教练原话全文）；不勾选则只发对局统计。' : '当前不发送训练法包；仅使用对局统计。'}</div>
  </section>`;
}

function autoReportsHtml(data) {
  const reports = data.reports || [];
  const rows = reports.length ? reports.map(r => `<div class="auto-report-row">
      <div class="auto-report-main"><b>${esc(groupReviewTitle(r))}</b><div class="card-sub">${esc(fmtDateTime(r.created_at))} · ${esc(groupReviewStatus(r))}${r.stale ? ' · ' + esc(reviewStaleLabel(r)) : ''}${r.status === 'failed' && r.error_message ? ' · ' + esc(String(r.error_message).slice(0, 90)) : ''}</div></div>
      <button type="button" class="btn small" data-auto-report="${r.id}">查看报告</button>
    </div>`).join('') : '<div class="coach-empty">还没有自动复盘记录。达到设定局数后，报告会自动出现在这里。</div>';
  return `<section class="card card-pad coach-card auto-card" id="auto-reports">
    <div class="coach-card-head"><div><h2>自动复盘记录</h2><div class="card-sub">${reports.length ? '点击「查看报告」打开完整结论；失败的报告可在报告里重新生成（会再次计费）。' : '报告保存生成当时的证据；来源后来变化只提示，不自动重调。'}</div></div><button type="button" class="text-link" id="auto-open-group">在对比 / 周期中查看 →</button></div>
    <div class="auto-reports">${rows}</div>
  </section>`;
}

async function renderCoachAuto(prefetched = null) {
  const wrap = $('#view');
  try {
    const data = prefetched || await api('/api/ai/auto-reviews');
    state.coach.auto.data = data;
    state.coach.auto.sig = autoSignature(data);
    state.coach.hasGuide = Boolean(data.guide) || (data.guide_options || []).length > 0;
    const st = data.status || {}, settings = data.settings || {};
    const mode = autoModeName(settings.mode);
    const otherCount = (data.rules || []).filter(r => r.scope !== mode).length;
    wrap.innerHTML = coachTabsHtml() + `<div class="coach-wrap auto-wrap">
      <section class="card card-pad coach-card auto-card">
        <div class="coach-card-head">
          <div><h2>自动复盘</h2><div class="card-sub">每完成设定局数，自动把最近这一批<b>分数已确认</b>的对局打包交给 DeepSeek 复盘并生成一份报告。开启后会自动请求模型、按你的 DeepSeek 账户计费，不再逐次确认。只统计状态为「已完成」的对局；录制中或游戏在前台时会等离开游戏再执行，关闭 AimLog 时不会触发。</div></div>
          <label class="auto-master"><span>${settings.enabled ? '已开启' : '已关闭'}</span><span class="switch"><input type="checkbox" id="auto-master" aria-label="自动复盘开关" ${settings.enabled ? 'checked' : ''}><span></span></span></label>
        </div>
        <div class="auto-model-line">当前模型：<b>${esc(st.model || '未配置')}</b>${st.effort ? ` · 推理强度：<b>${esc(COACH_EFFORT_LABEL[st.effort] || st.effort)}</b>` : ''}<span class="muted small">沿用「单局复盘」页当前选择的模型和强度；费用按 DeepSeek 官方峰谷价。</span></div>
        ${autoStatusHtml(data)}
        ${!st.configured ? '<div class="note-box" style="margin-top:10px">还没有配置 DeepSeek API Key，自动复盘不会请求模型。<button type="button" class="btn small" id="auto-go-key" style="margin-left:8px">去单局复盘配置</button></div>' : ''}
        <div class="auto-option-row">
          <label class="guide-toggle"><input type="checkbox" id="auto-offpeak" ${settings.offpeak_only ? 'checked' : ''}><span>仅在 DeepSeek 空闲时段自动运行（约 5 折）</span></label>
          <span class="guide-toggle-hint">${st.is_peak ? `现在是${esc(st.period_label || '高峰时段')}；下次切换：${esc(st.next_change_text || '')}。` : `现在是${esc(st.period_label || '空闲时段')}；${esc(st.next_change_text || '')} 起切换。`}关闭后高峰时段也会自动请求（价格约为空闲的 2 倍）。</span>
        </div>
      </section>
      <section class="card card-pad coach-card auto-card">
        <div class="coach-card-head"><div><h2>触发方式与局数</h2><div class="card-sub">二选一：<b>按项目分别触发</b>（每个项目各自累计），或<b>所有项目一起触发</b>（全部项目合计连续累计）。只统计状态为已完成的每局；切换方式或重新开启后，从当前时刻重新计数，避免历史对局突然补触发。</div></div></div>
        <div class="auto-mode-row">
          <div class="seg auto-mode-seg" role="group" aria-label="触发方式">
            <button type="button" data-auto-mode="project" class="${mode === 'project' ? 'active' : ''}">按项目分别触发</button>
            <button type="button" data-auto-mode="all" class="${mode === 'all' ? 'active' : ''}">所有项目一起触发</button>
          </div>
          <span class="muted small">${mode === 'project' ? '每个项目各自按 N 局计数，可添加多条规则。' : '所有项目合计连续 N 局算一次，只保留一条规则。'}${otherCount ? ` 另一种触发方式保留 ${otherCount} 条规则（暂停中）。` : ''}</span>
        </div>
        ${mode === 'project' ? autoProjectSectionHtml(data) : autoAllSectionHtml(data)}
      </section>
      ${autoGuideCardHtml(data)}
      ${autoReportsHtml(data)}
    </div>`;
    bindCoachTabs();
    bindAutoControls(data);
    scheduleAutoPoll();
  } catch (e) {
    wrap.innerHTML = coachTabsHtml() + `<div class="empty-state"><strong>自动复盘页暂时没能打开</strong><span>${esc(e.message)}</span></div>`;
    bindCoachTabs();
    toast(e.message, 'error');
  }
}

function autoRuleById(data, id) {
  return (data.rules || []).find(r => Number(r.id) === Number(id));
}

async function autoPost(path, body, okMsg) {
  try {
    const res = await api(path, { method: 'POST', body });
    if (okMsg) toast(okMsg);
    return res;
  } catch (e) {
    toast(e.message, 'error');
    return null;
  }
}

function bindAutoControls(data) {
  const settings = data.settings || {};
  const st = data.status || {};
  const view = $('#view');
  $('#auto-go-key')?.addEventListener('click', () => { state.coach.tab = 'single'; renderView(); });
  $('#auto-master')?.addEventListener('change', async e => {
    if (e.target.checked) {
      if (!st.configured) { toast('请先在「单局复盘」页配置 DeepSeek API Key', 'error'); e.target.checked = false; return; }
      if (!st.model) { toast('模型列表尚未就绪，请先到「单局复盘」页刷新模型列表', 'error'); e.target.checked = false; return; }
      const mode = autoModeName(settings.mode);
      if (!(data.rules || []).some(r => r.enabled && r.scope === mode)) { toast('请先添加并启用当前触发方式的规则', 'error'); e.target.checked = false; return; }
      const eff = COACH_EFFORT_LABEL[st.effort] || st.effort || '默认';
      const ok = await uiConfirm(`开启后，每达到设定局数，AimLog 会自动把最近这一批对局打包发给 DeepSeek 并生成报告，按你的 DeepSeek 账户计费，不再逐次确认。\n当前模型：${st.model} · 推理强度：${eff}。\n达到局数时若正在录制或游戏在前台，会等离开游戏再执行；高峰时段是否运行由「仅在空闲时段」开关决定。\n\n确定开启自动复盘吗？`, { title: '开启自动复盘？', confirmText: '开启并允许自动计费', cancelText: '再想想' });
      if (!ok) { e.target.checked = false; return; }
      const res = await autoPost('/api/ai/auto-reviews/settings', { enabled: true }, '已开启自动复盘，从当前时刻开始计数');
      if (!res) { e.target.checked = false; return; }
      await renderCoachAuto(res);
    } else {
      const res = await autoPost('/api/ai/auto-reviews/settings', { enabled: false }, '已关闭自动复盘；已有规则和报告保留');
      if (res) await renderCoachAuto(res);
    }
  });
  $('#auto-offpeak')?.addEventListener('change', async e => {
    const res = await autoPost('/api/ai/auto-reviews/settings', { offpeak_only: !!e.target.checked }, e.target.checked ? '已设为仅在空闲时段自动运行' : '高峰时段也会自动运行（约为空闲 2 倍价）');
    if (res) await renderCoachAuto(res);
  });
  $('#auto-use-guide')?.addEventListener('change', async e => {
    const res = await autoPost('/api/ai/auto-reviews/settings', { use_guide: !!e.target.checked }, e.target.checked ? '自动复盘会结合训练法' : '自动复盘不发送训练法包');
    if (res) await renderCoachAuto(res);
  });
  $('#auto-guide-select')?.addEventListener('change', async e => {
    const res = await autoPost('/api/ai/auto-reviews/settings', { guide_id: e.target.value || '' }, '已切换用于自动复盘的训练法');
    if (res) await renderCoachAuto(res);
  });
  $('#auto-import-guide')?.addEventListener('click', async e => {
    const btn = e.currentTarget; btn.disabled = true; btn.textContent = '正在导入…';
    try {
      const res = await api('/api/ai/auto-reviews/import-guide', { method: 'POST', body: { guide_id: data.guide?.id || '' } });
      const imported = res.imported || [];
      const label = imported.map(x => `${x.project_name || x.task_label || '项目'} 每 ${x.every_n} 局`).join('、');
      toast(imported.length ? `已导入 ${imported.length} 条按项目规则：${label}；已切换为「按项目分别触发」，开启自动复盘后生效` : '没有可导入的规则');
      await renderCoachAuto(res);
    } catch (err) { toast(err.message, 'error'); btn.disabled = false; btn.textContent = '从训练法导入每项局数'; }
  });
  $$('[data-auto-mode]', view).forEach(btn => btn.addEventListener('click', async () => {
    const nextMode = autoModeName(btn.dataset.autoMode);
    if (nextMode === autoModeName(settings.mode)) return;
    if (settings.enabled) {
      const ok = await uiConfirm('切换触发方式后，会暂停另一种方式的所有规则，并按当前时刻重新计数；已生成的报告保留。确定切换吗？', { title: '切换触发方式？', confirmText: '切换并重新计数' });
      if (!ok) return;
    }
    const res = await autoPost('/api/ai/auto-reviews/settings', { mode: nextMode }, `已切换为「${nextMode === 'all' ? '所有项目一起触发' : '按项目分别触发'}」，从当前时刻重新计数`);
    if (res) await renderCoachAuto(res);
  }));
  $$('[data-auto-rule-save]', view).forEach(btn => btn.addEventListener('click', async () => {
    const id = btn.dataset.autoRuleSave;
    const rule = autoRuleById(data, id); if (!rule) return;
    const n = autoNumber($(`[data-auto-n="${id}"]`, view)?.value, NaN);
    if (!Number.isInteger(n) || n < 2 || n > 50) { toast('触发局数需为 2–50 的整数', 'error'); return; }
    const source = rule.source === 'guide' && n === rule.every_n ? 'guide' : 'manual';
    const res = await autoPost('/api/ai/auto-reviews/rules', { scope: rule.scope, project_id: rule.project_id, every_n: n, enabled: !!rule.enabled, source }, `已保存：每 ${n} 局触发`);
    if (res) await renderCoachAuto(res);
  }));
  $$('[data-auto-rule-toggle]', view).forEach(cb => cb.addEventListener('change', async () => {
    const rule = autoRuleById(data, cb.dataset.autoRuleToggle); if (!rule) return;
    const on = !!cb.checked;
    const res = await autoPost('/api/ai/auto-reviews/rules', { scope: rule.scope, project_id: rule.project_id, every_n: rule.every_n, enabled: on, source: rule.source === 'guide' ? 'guide' : 'manual' }, on ? '已启用规则，从当前时刻重新计数' : '已暂停这条规则；历史报告保留');
    if (res) await renderCoachAuto(res);
  }));
  $$('[data-auto-rule-delete]', view).forEach(btn => btn.addEventListener('click', async () => {
    const rule = autoRuleById(data, btn.dataset.autoRuleDelete); if (!rule) return;
    const name = rule.scope === 'all' ? '所有项目一起' : (rule.project_name || '这个项目');
    if (!(await uiConfirm(`删除「${name}」的自动复盘规则？删除后不再自动触发；已生成的报告会保留。`, { title: '删除自动复盘规则', confirmText: '删除规则', cancelText: '保留' }))) return;
    const res = await autoPost('/api/ai/auto-reviews/rules/delete', { id: rule.id }, '已删除规则');
    if (res) await renderCoachAuto(res);
  }));
  const addProjectSel = $('#auto-add-project');
  const syncSuggest = () => {
    const opt = addProjectSel?.selectedOptions?.[0];
    const suggest = Number(opt?.dataset?.suggest || 0);
    const nInput = $('#auto-add-n');
    if (suggest && nInput) nInput.value = String(Math.min(50, Math.max(2, suggest)));
  };
  addProjectSel?.addEventListener('change', syncSuggest);
  if (addProjectSel) syncSuggest();
  $('#auto-add-rule')?.addEventListener('click', async () => {
    if (!addProjectSel) return;
    const projectId = Number(addProjectSel.value);
    const n = autoNumber($('#auto-add-n')?.value, NaN);
    if (!projectId) { toast('请选择项目', 'error'); return; }
    if (!Number.isInteger(n) || n < 2 || n > 50) { toast('触发局数需为 2–50 的整数', 'error'); return; }
    const res = await autoPost('/api/ai/auto-reviews/rules', { scope: 'project', project_id: projectId, every_n: n, enabled: true, source: 'manual' }, `已添加规则：每 ${n} 局自动复盘`);
    if (res) await renderCoachAuto(res);
  });
  $('#auto-all-add')?.addEventListener('click', async () => {
    const n = autoNumber($('#auto-all-n')?.value, NaN);
    if (!Number.isInteger(n) || n < 2 || n > 50) { toast('触发局数需为 2–50 的整数', 'error'); return; }
    const res = await autoPost('/api/ai/auto-reviews/rules', { scope: 'all', project_id: null, every_n: n, enabled: true, source: 'manual' }, `已添加规则：所有项目合计每 ${n} 局自动复盘`);
    if (res) await renderCoachAuto(res);
  });
  $$('[data-auto-report]', view).forEach(btn => btn.addEventListener('click', () => {
    state.coach.groupActiveId = Number(btn.dataset.autoReport);
    state.coach.tab = 'group';
    renderView();
  }));
  $('#auto-open-group')?.addEventListener('click', () => { state.coach.tab = 'group'; renderView(); });
}

function scheduleAutoPoll() {
  if (state.coach.auto.pollTimer) { clearInterval(state.coach.auto.pollTimer); state.coach.auto.pollTimer = null; }
  state.coach.auto.pollTimer = setInterval(async () => {
    if (state.view !== 'coach' || state.coach.tab !== 'auto') {
      clearInterval(state.coach.auto.pollTimer); state.coach.auto.pollTimer = null; return;
    }
    if ($('#modal-root')?.innerHTML.trim()) return;
    const ae = document.activeElement;
    if (ae && $('#view')?.contains(ae) && /^(INPUT|SELECT|TEXTAREA)$/.test(ae.tagName)) return;
    try {
      const prev = state.coach.auto.data || {};
      const data = await api('/api/ai/auto-reviews');
      if (autoSignature(data) !== state.coach.auto.sig) {
        const before = new Map((prev.reports || []).map(r => [Number(r.id), r.status]));
        const fresh = (data.reports || []).filter(r => !before.has(Number(r.id)));
        const doneNow = fresh.filter(r => r.status === 'done');
        const failedNow = fresh.filter(r => r.status === 'failed');
        await renderCoachAuto(data);
        if (doneNow.length) toast('自动复盘已完成，可在下方记录里查看');
        else if (failedNow.length) toast('有一份自动复盘没有完成，可在报告里重新生成', 'error');
      }
    } catch (e) { /* 本地服务短暂重启时不打扰 */ }
  }, 4000);
}

/* ---------------------------------------------------------- retention UI */

async function openRetentionModal(firstRun = false) {
  const root = $('#modal-root');
  let mode = state.boot?.retention_mode || 'extremes';
  let audioSource = state.boot?.settings?.capture_audio_source === 'desktop' ? 'desktop' : 'game';
  let keepPeriods = ['day', 'week', 'month'].filter(pt => state.boot?.settings?.['retention_keep_' + pt] === '1');
  let keepBreakthroughs = state.boot?.settings?.retention_keep_breakthroughs === '1';
  let keepDailyBest = state.boot?.settings?.retention_keep_daily_best === '1';
  const modes = [
    ['extremes', '每个项目只保留最高分和最低分', '最省空间。每个项目当前最高分和最低分各保留一局，其余录像在分数确认并度过缓冲期后清理。'],
    ['extremes_recent', '极值 + 最近训练', '除每个项目的最高／最低分外，最近 N 天内的录像都先留着，方便回看普通练习。'],
    ['all', '全部保留', '不自动清理录像，只在空间到警戒线时提醒。磁盘占用会持续增长。'],
  ];
  root.innerHTML = `<div class="modal-backdrop"><div class="modal narrow" role="dialog" aria-modal="true" aria-labelledby="ret-title">
    <div class="modal-head"><div><h2 id="ret-title">${firstRun ? '开始前，先定保留方式和录音来源' : '训练录像怎么保留？'}</h2><div class="modal-sub">${firstRun ? '首次设置 · 选好后以后不用重复确认' : '更改后会先显示预览，不会马上批量删除'}</div></div><button type="button" class="btn small ghost" id="ret-close">稍后</button></div>
    <div class="modal-body">
      <div class="retention-options" id="ret-options">${modes.map(([k, title, desc]) => `<label class="retention-option${k === mode ? ' selected' : ''}" data-mode="${k}"><input type="radio" name="ret-mode" value="${k}" ${k === mode ? 'checked' : ''}><div class="ro-line"><span class="ro-radio"></span><div style="flex:1"><div class="ro-title">${esc(title)}${k === 'extremes' ? '<span class="recommend-tag">默认</span>' : ''}</div><div class="ro-desc">${esc(desc)}</div><div class="ro-preview" data-preview="${k}">正在计算当前录像…</div></div></div></label>`).join('')}</div>
      <div class="retention-note">无论选哪一种，AimLabs 和 KovaaK's 的每一局仍会被记录和统计。只有普通录像文件会按规则清理，对局历史、结算截图和备注始终保留。分数未确认或识别不确定的录像会暂缓清理；最高／最低、历史突破或每日最佳变更、结果修正后会自动重新判断。你随时可以在设置里更改。</div>
      ${firstRun ? `<div class="retention-divider"></div>
      <div class="retention-section-title">额外长期保留（可选，默认关闭）</div>
      <div class="retention-section-desc">命中的录像只在上面主要方式之外额外保护；若某局已由其他规则保护，仍只占一份空间，不复制录像（命中不等于净新增）。之后可在 设置 → 录像保留 随时调整。</div>
      <div class="extra-keep-opts" id="ret-extra-keep">${extraKeepCardsHtml(['breakthroughs', 'daily_best'].filter(k => k === 'breakthroughs' ? keepBreakthroughs : keepDailyBest))}</div>
      <div class="retention-divider"></div>
      <div class="retention-section-title">要不要长期留下每天的极值？</div>
      <div class="retention-section-desc">默认关闭。开启后每个自然周期按有录像的已确认分数保留本项目的最高/最低录像，同一局只占一份空间。这里的“每日极值”同时保留最高和最低两局；只要每天最高一局，用上面的“每日项目最佳”（与分数走势图全部范围的每日最佳同口径）。要让周复盘带上每天保留的两段录像，需要选“每日”。</div>
      <div class="period-keep-opts" id="ret-period-keep">
        ${[['day', '每日极值'], ['week', '每周极值'], ['month', '每月极值']].map(([k, l]) => `<label class="period-keep-opt"><input type="checkbox" value="${k}" ${keepPeriods.includes(k) ? 'checked' : ''}><span>${l}</span></label>`).join('')}
      </div>` : ''}
      ${firstRun ? `<div class="retention-divider"></div>
      <div class="retention-section-title">录游戏时，声音从哪里录？</div>
      <div class="retention-section-desc">之后可以在设置 → 录制与开机自启里随时更改；下次开始录制生效。不会采集麦克风。</div>
      <div class="retention-options" id="audio-source-options">
        <label class="retention-option${audioSource === 'game' ? ' selected' : ''}" data-audio-source="game"><input type="radio" name="audio-source" value="game" ${audioSource === 'game' ? 'checked' : ''}><div class="ro-line"><span class="ro-radio"></span><div style="flex:1"><div class="ro-title">只录这个游戏的声音<span class="recommend-tag">默认</span></div><div class="ro-desc">仅采集当前游戏（含它的子进程）的音频。音乐、浏览器、语音通话等其它应用的声音不会录进来。</div></div></div></label>
        <label class="retention-option${audioSource === 'desktop' ? ' selected' : ''}" data-audio-source="desktop"><input type="radio" name="audio-source" value="desktop" ${audioSource === 'desktop' ? 'checked' : ''}><div class="ro-line"><span class="ro-radio"></span><div style="flex:1"><div class="ro-title">整个桌面的声音</div><div class="ro-desc">把默认播放设备上所有应用正在播放的声音（游戏、音乐、浏览器、通话等）混合后录进录像。</div></div></div></label>
      </div>` : ''}
      <div class="modal-foot"><button type="button" class="btn" id="ret-later">先保留全部，稍后决定</button><button type="button" class="btn primary" id="ret-confirm">${firstRun ? '保存并开始使用' : '按这个方式保留'}</button></div>
    </div>
  </div></div>`;
  const close = () => closeModal(false);
  $('#ret-close').addEventListener('click', close);
  $('#ret-later').addEventListener('click', close);
  $('#ret-options').addEventListener('change', e => {
    if (e.target.name !== 'ret-mode') return;
    mode = e.target.value;
    $$('.retention-option', root).forEach(el => el.classList.toggle('selected', el.dataset.mode === mode));
  });
  $('#audio-source-options')?.addEventListener('change', e => {
    if (e.target.name !== 'audio-source') return;
    audioSource = e.target.value === 'desktop' ? 'desktop' : 'game';
    $$('#audio-source-options .retention-option', root).forEach(el => el.classList.toggle('selected', el.dataset.audioSource === audioSource));
  });
  $('#ret-period-keep')?.addEventListener('change', () => {
    keepPeriods = $$('#ret-period-keep input:checked', root).map(x => x.value);
    refreshPreviews();
  });
  $('#ret-extra-keep')?.addEventListener('change', e => {
    if (!e.target.matches('[data-extra-keep]')) return;
    keepBreakthroughs = $('#ret-extra-keep [data-extra-keep][value="breakthroughs"]', root)?.checked || false;
    keepDailyBest = $('#ret-extra-keep [data-extra-keep][value="daily_best"]', root)?.checked || false;
    e.target.closest('.extra-keep-opt')?.classList.toggle('checked', e.target.checked);
    refreshPreviews();
  });
  const previewText = (p) => {
    const c = p.counts || {};
    const all = c.all || 0;
    if (!all) return '目前还没有带录像的对局。选择会一直生效，之后录制的局按它处理。';
    if (p.mode === 'all') return `当前 ${all} 个有录像的局：全部保留，不自动清理。`;
    const kept = c.kept || 0, clean = c.to_clean || 0, held = c.held || 0;
    const pb = c.pb_breakthrough || 0, daily = c.daily_best_lock || 0;
    let text = `当前 ${all} 个有录像的局：保留 ${kept} 个，${clean} 个可在缓冲期后清理，${held} 个等待可靠分数暂不清理。`;
    if (pb || daily) text += ` 额外命中：历史突破 ${pb} 局、每日项目最佳 ${daily} 局（同一局可能同时命中）。`;
    return text;
  };
  let previewToken = 0;
  const refreshPreviews = async () => {
    const token = ++previewToken;
    const q = new URLSearchParams();
    if (firstRun) {
      q.set('periods', keepPeriods.join(','));
      q.set('breakthroughs', keepBreakthroughs ? '1' : '0');
      q.set('daily_best', keepDailyBest ? '1' : '0');
    }
    const suffix = q.toString() ? '&' + q.toString() : '';
    await Promise.all(modes.map(async ([k]) => {
      try {
        const p = await api('/api/retention/preview?mode=' + encodeURIComponent(k) + suffix);
        if (token !== previewToken) return;
        const el = $(`[data-preview="${k}"]`, root);
        if (el) el.textContent = previewText(p);
      } catch (e) {
        if (token !== previewToken) return;
        const el = $(`[data-preview="${k}"]`, root);
        if (el) el.textContent = '暂时无法估计当前录像数量';
      }
    }));
  };
  await refreshPreviews();
  $('#ret-confirm').addEventListener('click', async () => {
    const btn = $('#ret-confirm'); btn.disabled = true; btn.textContent = '正在保存…';
    try {
      const body = firstRun
        ? { mode, audio_source: audioSource, periods: keepPeriods, breakthroughs: keepBreakthroughs, daily_best: keepDailyBest }
        : { mode };
      const res = await api('/api/retention/choose', { method: 'POST', body });
      closeModal(false);
      await loadBoot();
      const extras = [];
      if (firstRun) {
        if (keepBreakthroughs) extras.push('历史最高分突破');
        if (keepDailyBest) extras.push('每日项目最佳');
        if (keepPeriods.length) extras.push(keepPeriods.map(pt => PERIOD_LABEL[pt] + '极值').join('、'));
      }
      toast(`已选择：${SETTING_LABEL[mode]}${extras.length ? '；额外保留：' + extras.join('、') : ''}。当前有 ${res.counts?.to_clean || 0} 个视频进入待清理，等待确认的不会被清理。${firstRun ? ` 录音来源：${audioSource === 'desktop' ? '整个桌面的声音' : '只录这个游戏的声音'}。` : ''}`);
      await renderView();
    } catch (e) { toast(e.message, 'error'); btn.disabled = false; btn.textContent = firstRun ? '保存并开始使用' : '按这个方式保留'; }
  });
}

function closeModal(refresh = true) {
  const root = $('#modal-root');
  const had = root.innerHTML.trim().length > 0;
  state.training.goalDialogSeq = (state.training.goalDialogSeq || 0) + 1;
  const goalPeriod = state.training.goalModalPeriod;
  state.training.goalModalPeriod = null;
  root.innerHTML = '';
  if (had && refresh && state.boot) {
    renderView().then(() => {
      if (goalPeriod) $(`#view [data-open-goal="${goalPeriod}"]`)?.focus();
    });
  }
}

/* ------------------------------------------------------------------ routing */

async function renderView() {
  const view = VIEW_TITLES[state.view] ? state.view : 'overview';
  state.view = view;
  if (view !== 'training') { state.training.guideId = null; state.training.editingReflection = null; state.training.guideData = null; }
  clearCoachTimers();
  setActiveNav(view);
  const wrap = $('#view');
  wrap.innerHTML = '<div class="loading">正在读取训练记录…</div>';
  try {
    if (view === 'overview') await renderOverview();
    else if (view === 'records') await renderRecords();
    else if (view === 'trends') await renderTrends();
    else if (view === 'summary') await renderSummary();
    else if (view === 'training') await renderTraining();
    else if (view === 'coach') await renderCoach();
    else if (view === 'settings') await renderSettings();
  } catch (e) {
    console.error(e);
    wrap.innerHTML = `<div class="empty-state"><strong>这个页面暂时没能打开</strong><span>${esc(e.message)}</span></div>`;
    toast(e.message, 'error');
  }
}

async function init() {
  bindStatic();
  try {
    const boot = await loadBoot();
    const h = location.hash.replace('#', '') || 'overview';
    state.view = VIEW_TITLES[h] ? h : 'overview';
    await renderView();
    pollCapture();
    setInterval(pollCapture, 5000);
    if (boot.needs_retention_choice) {
      // The embedded app window is only opened by an explicit user action.
      // Silent Windows autostart never opens this page, so this modal never
      // appears at login/boot.
      setTimeout(() => openRetentionModal(true), 300);
    } else setTimeout(maybeShowPeriodDue, 700);
  } catch (e) {
    console.error(e);
    $('#view').innerHTML = `<div class="empty-state"><strong>没有连上 AimLog 本地服务</strong><span>${esc(e.message)}</span></div>`;
  }
}

init();
