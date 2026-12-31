
/* ============================================================================
 * Refined Memory · 控制台
 *
 * 同一份 HTML 有两个入口：
 *   1) 面板插件详情页的「页面」Tab  —— 同源 iframe，src = /plugins/<key>/__webui__/favor.html
 *   2) 独立页面                     —— /plugins/<key>/ui
 * 两个入口的路径深度不同，所以下面用 PLUGIN_BASE 显式算出接口前缀，不再靠 pathname 剥尾。
 * ========================================================================== */

const PLUGIN_BASE = (() => {
  const path = location.pathname;
  const marker = '/__webui__';
  const at = path.indexOf(marker);
  if (at >= 0) return path.slice(0, at);
  return path.replace(/\/[^/]*$/, '');
})();

const PARAMS = new URLSearchParams(location.search);
const KEY_STORE = 'nekro_angel_webui_key';
const CHAT_STORE = 'nekro_angel_chat_key';

function readAdminToken() {
  try {
    const raw = localStorage.getItem('auth-storage');
    if (!raw) return '';
    const parsed = JSON.parse(raw);
    const token = parsed && parsed.state && parsed.state.token;
    return token ? String(token) : '';
  } catch (error) {
    return '';
  }
}

const TOKEN = readAdminToken();

function readStore(key) { try { return localStorage.getItem(key) || ''; } catch (error) { return ''; } }
function writeStore(key, value) {
  try { if (value) localStorage.setItem(key, value); else localStorage.removeItem(key); } catch (error) { /* 隐私模式忽略 */ }
}

let KEY = '';

/* ------------------------------------------------------ 跟随面板主题 */

/* 面板主题预设主色，与 frontend/src/theme/palette.ts 的 PRESETS 对应 */
const PANEL_BRAND = {
  kolo:   { light: '#EA5252', dark: '#E05252' },
  sakura: { light: '#FF9BB3', dark: '#F06292' },
  aqua:   { light: '#5D9CEC', dark: '#4A89DC' },
  matcha: { light: '#66BB6A', dark: '#4CAF50' },
  lilac:  { light: '#9575CD', dark: '#7E57C2' },
};

function hexToRgb(hex) {
  const value = String(hex || '').trim().replace('#', '');
  const full = value.length === 3 ? value.split('').map(c => c + c).join('') : value;
  const n = parseInt(full || '000000', 16);
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
}

/* 按 ratio 把 a 混向 b（ratio=1 得到 b），用于从主色推导深浅色 */
function mixHex(a, b, ratio) {
  const x = hexToRgb(a);
  const y = hexToRgb(b);
  const t = Math.max(0, Math.min(1, Number(ratio) || 0));
  const ch = (p, q) => Math.round(p + (q - p) * t);
  return '#' + [ch(x.r, y.r), ch(x.g, y.g), ch(x.b, y.b)]
    .map(v => v.toString(16).padStart(2, '0')).join('');
}

/* 读面板 zustand persist 的主题态：{ state: { mode, presetId, lightBrand, darkBrand } } */
function readPanelTheme() {
  try {
    const raw = localStorage.getItem('color-mode');
    if (!raw) return {};
    return (JSON.parse(raw) || {}).state || {};
  } catch (error) {
    return {};
  }
}

/* 让本页与面板同色同明暗。
   背景/边框/文字等「灰阶」交给样式表里的 html[data-mode] 规则
   （取值与面板 palette.ts 的 generateBackgroundColors 一致）；
   这里只内联覆写「由主色推导」的三个变量，避免两处打架。 */
function syncPanelTheme() {
  const state = readPanelTheme();
  const mode = state.mode === 'dark' ? 'dark' : 'light';
  const preset = PANEL_BRAND[state.presetId] || PANEL_BRAND.kolo;
  const custom = state.presetId === 'custom'
    ? (mode === 'dark' ? state.darkBrand : state.lightBrand)
    : '';
  const brand = String(custom || (mode === 'dark' ? preset.dark : preset.light) || PANEL_BRAND.kolo.light);
  const rgb = hexToRgb(brand);
  const root = document.documentElement;
  root.dataset.mode = mode;
  root.style.setProperty('--brand', brand);
  root.style.setProperty('--brand-deep', mixHex(brand, mode === 'dark' ? '#ffffff' : '#000000', mode === 'dark' ? 0.16 : 0.18));
  root.style.setProperty('--accent-soft', 'rgba(' + rgb.r + ', ' + rgb.g + ', ' + rgb.b + ', ' + (mode === 'dark' ? 0.2 : 0.12) + ')');
}

syncPanelTheme();
/* 面板里切换明暗/预设时，同源 iframe 会收到 storage 事件 */
window.addEventListener('storage', event => {
  if (!event.key || event.key === 'color-mode') syncPanelTheme();
});

const S = {
  page: 'overview',
  chatKey: readStore(CHAT_STORE),
  channels: [],
  meta: null,
  status: null,
  favors: [],
  memories: [],
  notes: [],
  facts: [],
  events: [],
  activeUser: '',
  drawer: null,
  filter: '',
  memoryFilter: '',
  memTab: 'memories',
  autoTimer: null,
};

/* ------------------------------------------------------------------ 工具 */

function esc(text) {
  return String(text == null ? '' : text).replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function $(id) { return document.getElementById(id); }

function toast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => el.classList.remove('show'), 2800);
}

function fmtTime(ts) {
  const value = Number(ts || 0);
  if (!value) return '—';
  const d = new Date(value * 1000);
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtAgo(ts) {
  const value = Number(ts || 0);
  if (!value) return '—';
  const diff = Date.now() / 1000 - value;
  if (diff < 60) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  if (diff < 86400 * 30) return `${Math.floor(diff / 86400)} 天前`;
  return fmtTime(value);
}

function fmtHours(hours) {
  const value = Number(hours || 0);
  if (!value) return '不自动回落';
  if (value < 24) return `${value} 小时`;
  const days = value / 24;
  return Number.isInteger(days) ? `${days} 天` : `${days.toFixed(1)} 天`;
}

/* 与 fmtHours 分开：停留时长 0 小时就是「刚进入」，不该说成「不自动回落」 */
function fmtDuration(hours) {
  const value = Math.max(0, Number(hours) || 0);
  if (value < 1) return `${Math.round(value * 60)} 分钟`;
  if (value < 24) return `${value.toFixed(1)} 小时`;
  return `${(value / 24).toFixed(1)} 天`;
}

function fmtNum(value, digits) {
  const n = Number(value || 0);
  return digits === undefined ? String(Math.round(n)) : n.toFixed(digits);
}

function clamp01(x) { return Math.max(0, Math.min(1, Number(x) || 0)); }

/* 阶段名 → 等级索引；元信息没到之前用本地兜底表 */
let STAGE_NAMES = ['排斥', '保留', '中立', '亲近', '偏爱', '特别亲密'];
function stageIndex(stage) {
  const at = STAGE_NAMES.indexOf(String(stage));
  return at >= 0 ? at : 2;
}
function stageTone(stage) {
  const i = stageIndex(stage);
  if (i <= 1) return 'down';
  if (i >= 3) return 'up';
  return 'mid';
}
function stageBadge(stage) {
  return `<span class="badge ${stageTone(stage)}">${esc(stage)}</span>`;
}

/* -------------------------------------------------------------- 网络层 */

function buildUrl(path, query) {
  const p = new URLSearchParams(query || {});
  /* 只有插件自己的访问密钥走 URL；管理员令牌改走 Authorization 头，
     避免 JWT 留在地址栏、浏览器历史和服务器访问日志里。 */

  const qs = p.toString();
  return PLUGIN_BASE + path + (qs ? '?' + qs : '');
}

function authHeaders(extra) {
  const headers = Object.assign({}, extra || {});
  /* 内嵌在面板里时与面板同源，能读到它的 JWT；带上后
     /status、/memories 这类 @require_role(Role.Admin) 端点也能通过。 */
  if (KEY && !TOKEN) headers['X-Angel-View'] = KEY;
  if (TOKEN) headers.Authorization = 'Bearer ' + TOKEN;
  return headers;
}

async function api(path, options) {
  const opts = options || {};
  const res = await fetch(buildUrl(path, opts.query), {
    method: opts.method || 'GET',
    headers: authHeaders(opts.body ? { 'Content-Type': 'application/json' } : null),
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      if (data && data.detail) detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
    } catch (error) { /* 非 JSON 错误体 */ }
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

/* ---------------------------------------------------------------- 鉴权态 */

function hasCredential() { return Boolean(KEY || TOKEN); }

function renderAuthBanner() {
  const box = $('authBanner');
  if (hasCredential()) { box.innerHTML = ''; return; }
  box.innerHTML = `
    <div class="banner">
      <svg class="ico"><use href="#i-key"/></svg>
      <div class="grow">
        <b>未检测到访问凭据。</b>
        本页内嵌在 NekroAgent 面板里时应当能自动读取登录态；如果你是在独立标签页打开，请把插件配置里的
        <code>WEBUI_ACCESS_KEY</code> 填进下面的输入框。
        <div class="row">
          <input type="password" id="keyInput" placeholder="WEBUI_ACCESS_KEY" style="min-width:220px" />
          <button class="primary" id="keySubmit">使用该密钥</button>
        </div>
      </div>
    </div>`;
  $('keySubmit').addEventListener('click', () => {
    const value = $('keyInput').value.trim();
    if (!value) { toast('请先填入访问密钥'); return; }
    KEY = value;

    toast('本页临时只读凭据');
    renderAuthBanner();
    boot(true);
  });
}

function setStatus(kind, text) {
  const pill = $('statusPill');
  pill.className = 'pill' + (kind ? ' ' + kind : '');
  $('statusText').textContent = text;
}

/* ---------------------------------------------------------------- 载入 */

async function loadMeta() {
  try {
    const meta = await api('/meta');
    S.meta = meta;
    if (Array.isArray(meta.stages) && meta.stages.length) STAGE_NAMES = meta.stages.map(s => s.name);
    const p = meta.plugin || {};
    /* 品牌区已移除（面板自身会显示插件名与版本），这里只同步标签页标题。 */
    document.title = (p.name || 'Refined Memory') + ' · 控制台';
    return true;
  } catch (error) {
    S.meta = null;
    return false;
  }
}

async function loadStatus() {
  try {
    S.status = await api('/status');
  } catch (error) {
    S.status = null;
  }
}

let channelEpoch = 0, channelRequest = 0, favorRequest = 0, eventRequest = 0;

function selectChannel(channel) {
  if (channel === S.chatKey) return;
  S.chatKey = channel;
  ++recordRequest;
  ++channelEpoch;
  ++favorRequest;
  ++eventRequest;
  closeDrawer();
  closeModal();
  S.activeUser = '';
  S.favors = []; S.events = []; S.memories = []; S.notes = []; S.facts = [];
  recordOffset = 0;
  $('memoryTable').textContent = '正在切换频道…';
  renderFavorPage();
  renderEventUserSelect();
  renderEventsPage();
}

async function loadChannels(silent = false) {
  const seq = ++channelRequest;
  try {
    const data = await api('/channels');
    if (seq !== channelRequest) return false;
    if (!Array.isArray(data?.items)) throw Error('频道列表格式异常');
    S.channels = data.items;
  } catch (error) {
    if (seq === channelRequest && !silent) toast('频道刷新失败，已保留原选择：' + error.message);
    return false;
  }
  renderChannelSelect();
  return true;
}

function renderChannelSelect() {
  const sel = $('channelSelect');
  const items = S.channels;
  $('cntChannels').textContent = items.length ? String(items.length) : '0';
  if (!items.length) {
    selectChannel('');
    sel.innerHTML = '<option>没有可用频道</option>';
    sel.disabled = true;
    return;
  }
  sel.disabled = false;
  sel.innerHTML = items.map(item => {
    const label = `${item.chat_key}（好感度 ${item.favor_count} · 记忆 ${item.memory_count}）`;
    return `<option value="${esc(item.chat_key)}">${esc(label)}</option>`;
  }).join('');
  const exists = items.some(item => item.chat_key === S.chatKey);
  if (!exists) selectChannel(items[0].chat_key);
  sel.value = S.chatKey;
}

async function loadFavors(silent) {
  const channel = S.chatKey, seq = ++favorRequest;
  if (!TOKEN || !channel) { S.favors = []; renderFavorPage(); renderOverview(); renderEventUserSelect(); return; }
  try {
    const data={items:[]};
    do {
      const batch=await api('/favor',{query:{chat_key:channel,hide_empty:'false',limit:200,offset:data.items.length}});
      if (seq !== favorRequest) return false;
      data.items.push(...batch.items);
      data.stages=batch.stages;
      if (!batch.items.length || data.items.length>=batch.total) break;
    } while(true);
    if (Array.isArray(data.stages) && data.stages.length) STAGE_NAMES = data.stages;
    S.favors = (data && data.items) || [];
  } catch (error) {
    if (seq !== favorRequest) return false;
    if (!silent) toast('读取好感度档案失败：' + error.message);
    return false;
  }
  if (S.drawer && !findProfile(S.drawer.userId)) closeDrawer();
  renderFavorPage();
  renderOverview();
  renderEventUserSelect();
}

async function fetchEvents(chat, userId) {
  const data = await api('/favor/events', {query: {chat_key: chat, user_id: userId, limit: '50'}});
  return data.items || [];
}

async function loadEvents(userId) {
  const uid = userId || S.activeUser;
  const chat=S.chatKey, seq=++eventRequest;
  if (!S.chatKey || !uid) { S.events = []; renderEventsPage(); return; }
  try {
    const events = await fetchEvents(chat, uid);
    if (seq !== eventRequest || chat !== S.chatKey || uid !== S.activeUser) return;
    S.events = events;
  } catch (error) {
    if (seq !== eventRequest || chat !== S.chatKey || uid !== S.activeUser) return;
    S.events = [];
    toast('读取事件流水失败：' + error.message);
  }
  renderEventsPage();
  return true;
}

async function refreshAll(silent) {
  const page = S.page;
  if (page === 'overview' && silent) {
    if (!await loadChannels(true) || page !== S.page) return;
  }
  if (page === 'memory') return loadMemoryData();
  if (page === 'rules') return renderRulesPage();
  if (page === 'maintain') {
    await loadStatus();
    return renderMaintain();
  }
  if (await loadFavors(silent) === false) return;
  if (page === 'events' && S.page === page) await loadEvents(S.activeUser);
}

/* ---------------------------------------------------------------- 概览页 */

function renderOverview() {
  if (!S.meta) return;
  const favors = S.favors;
  const channelStats = S.channels.find(item => item.chat_key === S.chatKey);
  const total = favors.length;
  const withEvents = favors.filter(f => Number(f.event_count) > 0).length;
  const events = favors.reduce((sum, f) => sum + Number(f.event_count || 0), 0);
  const positive = favors.filter(f => stageIndex(f.stage) >= 3).length;
  const negative = favors.filter(f => stageIndex(f.stage) <= 1).length;
  const avg = total ? favors.reduce((sum, f) => sum + Number(f.score || 0), 0) / total : 0;
  const meta = S.meta;

  $('metrics').innerHTML = [
    metricCard('关系档案', total, `${withEvents} 个有事件记录`, 'plain'),
    metricCard('累计关系事件', events, total ? `人均 ${(events / total).toFixed(1)} 条` : '—', 'amber'),
    metricCard('正面关系', positive, '亲近 / 偏爱 / 特别亲密', 'red'),
    metricCard('负面关系', negative, '排斥 / 保留', 'green'),
    metricCard('平均展示分', fmtNum(avg, 1), `上限 ±${meta.favor.max_abs_score}`, 'plain'),
    metricCard('数据频道', S.channels.length, '本实例下有数据的频道', 'plain'),
  ].join('');

  /* 关系衰减 */
  const rules = meta.rules;
  const limits = meta.limits;
  $('decayState').textContent = `每 ${rules.erode_interval_hours} 小时结算`;
  $('decayBody').innerHTML = [
    kv('结算间隔', `${rules.erode_interval_hours} 小时`),
    kv('证据半衰期', `${rules.evidence_half_life_hours} 小时`),
    kv('同类型边际递减', `1 / (1 + ${limits.repeat_decay} × n)`),
    kv('升级最少种类数', rules.min_kinds <= 1 ? '不强制（1）' : `${rules.min_kinds} 类`, rules.min_kinds <= 1 ? 'on' : 'warn'),
    kv('要求具体证据', limits.require_concrete_evidence ? '开启' : '关闭', limits.require_concrete_evidence ? 'warn' : 'off'),
    kv('闲置回落', '按阶段 30 天 ~ 180 天'),
  ].join('');

  /* 门控与安全 */
  const favor = meta.favor;
  const promote = meta.ai_promote;
  $('gateState').textContent = favor.enabled ? '状态机运行中' : '状态机已停用';
  $('gateBody').innerHTML = [
    kv('关系状态机', favor.enabled ? '开启' : '关闭', favor.enabled ? 'on' : 'off'),
    kv('记忆门槛门控', favor.gating_enabled ? '开启' : '关闭', favor.gating_enabled ? 'on' : 'off'),
    kv('默认阶段', favor.default_stage),
    kv('AI 自主提升', promote.enabled ? `开启（每人每日 ${promote.per_day} 次）` : '关闭', promote.enabled ? 'on' : 'off'),
  ].join('');

  /* 阶段分布 */
  const counts = STAGE_NAMES.map(name => favors.filter(f => f.stage === name).length);
  const peak = Math.max(1, ...counts);
  $('distSub').textContent = total ? `共 ${total} 个档案` : '暂无档案';
  $('distBody').innerHTML = STAGE_NAMES.map((name, index) => {
    const tone = index <= 1 ? 'down' : (index >= 3 ? 'up' : '');
    const pct = total ? (counts[index] / total * 100).toFixed(1) : '0.0';
    return `<div class="dist-row">
      <span>${stageBadge(name)}</span>
      <span class="bar"><i class="${tone}" style="width:${(counts[index] / peak * 100).toFixed(1)}%"></i></span>
      <span class="n">${counts[index]} · ${pct}%</span>
    </div>`;
  }).join('');

  /* 记忆分层 */
  $('layerBody').innerHTML = [
    kv('长期记忆', `${channelStats?.memories_total ?? "—"} 条`),
    kv('结构化事实', `${channelStats?.facts_total ?? "—"} 条`),
    kv('笔记', `${channelStats?.notes_total ?? "—"} 条`),
    kv('字符预算', `${meta.memory.prompt_max_chars} 字符`),
    kv('自动回忆', meta.memory.auto_recall ? `开启（上限 ${meta.memory.auto_recall_limit} 条）` : '关闭', meta.memory.auto_recall ? 'on' : 'off'),
    kv('短期滑动窗口', meta.memory.sliding_window ? '开启' : '关闭', meta.memory.sliding_window ? 'on' : 'off'),
  ].join('');
}

function metricCard(label, value, hint, tone) {
  return `<div class="metric tone-${tone || 'plain'}">
    <span class="metric-dot"></span>
    <div class="metric-label">${esc(label)}</div>
    <div class="metric-value">${esc(String(value))}</div>
    <div class="metric-hint">${esc(hint || '')}</div>
  </div>`;
}

function kv(key, value, tone) {
  const cls = tone ? ' ' + tone : '';
  return `<div class="kv"><span class="k">${esc(key)}</span><span class="v${cls}">${esc(value)}</span></div>`;
}

/* -------------------------------------------------------- 好感度档案页 */

function visibleFavors() {
  let items = S.favors.slice();
  if ($('hideEmpty').checked) items = items.filter(f => Number(f.event_count) > 0);
  const needle = S.filter.trim().toLowerCase();
  if (needle) {
    items = items.filter(f => {
      const hay = [f.display_name, f.user_id, f.stage, f.last_reason, (f.tags || []).join(' ')].join(' ').toLowerCase();
      return hay.includes(needle);
    });
  }
  const sort = $('favorSort').value;
  items.sort((a, b) => {
    if (sort === 'events') return Number(b.event_count || 0) - Number(a.event_count || 0);
    if (sort === 'recent') return Number(b.last_interaction_at || 0) - Number(a.last_interaction_at || 0);
    if (sort === 'stage') return stageIndex(b.stage) - stageIndex(a.stage) || Number(b.score || 0) - Number(a.score || 0);
    if (sort === 'name') return String(a.display_name || a.user_id).localeCompare(String(b.display_name || b.user_id), 'zh');
    return Number(b.score || 0) - Number(a.score || 0);
  });
  return items;
}

function renderFavorPage() {
  const wrap = $('favorTable');
  const items = visibleFavors();
  $('cntFavor').textContent = String(S.favors.length);
  if (!items.length) {
    wrap.innerHTML = `<div class="empty"><svg class="ico"><use href="#i-users"/></svg><div>${
      S.favors.length ? '没有符合筛选条件的档案' : '当前频道还没有任何好感度档案'}</div></div>`;
    return;
  }
  const rows = items.map((item, index) => {
    const tone = stageTone(item.stage);
    const pos = Number(item.pos_weight || 0);
    const neg = Number(item.neg_weight || 0);
    const tags = (item.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('');
    return `<tr class="clickable" data-uid="${esc(item.user_id)}">
      <td class="num muted-2">${index + 1}</td>
      <td>
        <div class="cell-name">${esc(item.display_name || item.user_id)}</div>
        <div class="cell-sub">${esc(item.user_id)}</div>
      </td>
      <td>${stageBadge(item.stage)}</td>
      <td class="score ${tone} num">${Number(item.score) > 0 ? '+' : ''}${Number(item.score || 0)}</td>
      <td class="num"><span class="muted-2">正</span> ${fmtNum(pos, 1)} <span class="muted-2">/ 负</span> ${fmtNum(neg, 1)}
        <div class="cell-sub">${(item.pos_kinds || []).length} 类正向 · ${Number(item.event_count || 0)} 条事件</div>
      </td>
      <td>${tags || '<span class="muted-2">—</span>'}</td>
      <td class="muted clamp" title="${esc(item.last_reason || '')}">${esc(item.last_reason || '—')}</td>
      <td class="muted-2 nowrap">${esc(item.last_interaction_at ? fmtAgo(item.last_interaction_at) : '—')}</td>
      <td class="actions">
        <button class="tiny" data-act="stage" data-uid="${esc(item.user_id)}">阶段</button>
        <button class="tiny" data-act="event" data-uid="${esc(item.user_id)}">事件</button>
        <button class="tiny danger" data-act="del" data-uid="${esc(item.user_id)}">删除</button>
      </td>
    </tr>`;
  }).join('');

  wrap.innerHTML = `<table><thead><tr>
    <th>#</th><th>用户</th><th>阶段</th><th>展示分</th><th>阶段内证据</th><th>标签</th>
    <th>最近理由</th><th>最近互动</th><th style="text-align:right">操作</th>
  </tr></thead><tbody>${rows}</tbody></table>`;

  wrap.querySelectorAll('tr.clickable').forEach(tr => {
    tr.addEventListener('click', event => {
      if (event.target.closest('button')) return;
      openDrawer(tr.dataset.uid);
    });
  });
  wrap.querySelectorAll('button[data-act]').forEach(btn => {
    btn.addEventListener('click', event => {
      event.stopPropagation();
      const uid = btn.dataset.uid;
      if (btn.dataset.act === 'stage') return askStage(uid);
      if (btn.dataset.act === 'event') return askEvent(uid);
      return deleteProfile(uid);
    });
  });
}

function findProfile(userId) {
  return S.favors.find(f => f.user_id === userId) || null;
}

function displayOf(userId) {
  const profile = findProfile(userId);
  return profile ? (profile.display_name || profile.user_id) : userId;
}

/* ---------------------------------------------------------------- 详情抽屉 */

async function openDrawer(userId) {
  const profile = findProfile(userId);
  if (!profile) return closeDrawer();
  const drawer = {chat:S.chatKey, userId};
  S.drawer = drawer;
  $('drawerName').textContent = displayOf(userId);
  $('drawerId').textContent = userId;
  $('drawer').classList.add('show');
  $('drawerMask').classList.add('show');
  renderDrawerBody(profile, null);
  try {
    const events = await fetchEvents(drawer.chat, userId);
    if (S.drawer === drawer) renderDrawerBody(profile, events);
  } catch (error) {
    if (S.drawer !== drawer) return;
    toast('读取事件流水失败：' + error.message);
    renderDrawerBody(profile, []);
  }
}

function closeDrawer() {
  S.drawer = null;
  ++stageRequest;
  $('drawer').classList.remove('show');
  $('drawerMask').classList.remove('show');
}

function renderDrawerBody(profile, events) {
  if (!profile) { $('drawerBody').innerHTML = '<div class="empty">档案不存在</div>'; return; }
  const index = stageIndex(profile.stage);
  const stage = S.meta ? S.meta.stages[index] : null;
  const pos = Number(profile.pos_weight || 0);
  const neg = Number(profile.neg_weight || 0);
  const net = pos - neg;
  const isTop = index >= STAGE_NAMES.length - 1;
  const threshold = stage ? Number(stage.up_threshold || 0) : 0;
  const progress = !isTop && threshold > 0 ? clamp01(net / threshold) : (isTop ? 1 : 0);
  const entered = Number(profile.stage_entered_at || 0);
  const stayedHours = entered ? (Date.now() / 1000 - entered) / 3600 : 0;

  const tags = (profile.tags || []).map(t => `<span class="tag">${esc(t)}</span>`).join('') || '<span class="muted-2">—</span>';
  const posKinds = (profile.pos_kinds || []).map(k => `<span class="badge up">${esc(kindLabel(k))}</span>`).join(' ') || '<span class="muted-2">—</span>';
  const negKinds = (profile.neg_kinds || []).map(k => `<span class="badge down">${esc(kindLabel(k))}</span>`).join(' ') || '<span class="muted-2">—</span>';

  $('drawerBody').innerHTML = `
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
      ${stageBadge(profile.stage)}
      <span class="score ${stageTone(profile.stage)}">${Number(profile.score) > 0 ? '+' : ''}${Number(profile.score || 0)}</span>
      <span class="muted-2" style="font-size:12px">展示分</span>
    </div>

    <div class="section-title">升级进度</div>
    <div class="bar" style="height:8px"><i class="${stageTone(profile.stage)}" style="width:${(progress * 100).toFixed(1)}%"></i></div>
    <div class="muted-2" style="font-size:11.5px;margin-top:6px">
      ${isTop
        ? '已是最高阶段，无法再提升。'
        : `净正向证据 ${fmtNum(net, 1)} / 阈值 ${fmtNum(threshold, 1)}；阶段内已停留 ${fmtDuration(stayedHours)}（最短 ${stage ? stage.min_hours : '?'} 小时）`}
    </div>

    <div class="section-title">阶段内证据</div>
    <div class="kv"><span class="k">正向权重</span><span class="v up" style="color:var(--red)">${fmtNum(pos, 2)}</span></div>
    <div class="kv"><span class="k">负向权重</span><span class="v" style="color:var(--green)">${fmtNum(neg, 2)}</span></div>
    <div class="kv"><span class="k">净证据</span><span class="v">${fmtNum(net, 2)}</span></div>
    <div class="kv"><span class="k">事件总数</span><span class="v">${Number(profile.event_count || 0)} 条</span></div>
    <div class="kv"><span class="k">最近事件</span><span class="v">${esc(fmtAgo(profile.last_event_at || profile.updated_at))}</span></div>
    <div class="kv"><span class="k">档案建立</span><span class="v">${esc(fmtTime(profile.created_at))}</span></div>

    <div class="section-title">正向事件种类</div>
    <div style="display:flex;gap:5px;flex-wrap:wrap">${posKinds}</div>
    <div class="section-title">负向事件种类</div>
    <div style="display:flex;gap:5px;flex-wrap:wrap">${negKinds}</div>

    <div class="section-title">标签与摘要</div>
    <div style="display:flex;gap:5px;flex-wrap:wrap;margin-bottom:8px">${tags}</div>
    <div class="kv"><span class="k">最近理由</span><span class="v wrap-anywhere" style="max-width:60%">${esc(profile.last_reason || '—')}</span></div>
    <div class="kv"><span class="k">关系摘要</span><span class="v wrap-anywhere" style="max-width:60%">${esc(profile.summary || '—')}</span></div>
    <div class="kv"><span class="k">互动提示</span><span class="v wrap-anywhere" style="max-width:60%">${esc(profile.interaction_hint || '—')}</span></div>

    <div class="section-title">关系事件流水</div>
    ${events === null
      ? '<div class="empty">读取中…</div>'
      : (events.length ? `<div class="timeline">${events.map(eventItem).join('')}</div>`
        : '<div class="empty">还没有事件记录</div>')}
  `;
}

function kindLabel(key) {
  const meta = S.meta;
  if (meta) {
    const found = meta.event_kinds.find(k => k.key === key);
    if (found) return found.label;
  }
  return key;
}

function eventItem(event) {
  const tone = Number(event.polarity) > 0 ? 'up' : (Number(event.polarity) < 0 ? 'down' : '');
  const moved = event.stage_before && event.stage_after && event.stage_before !== event.stage_after
    ? `${event.stage_before} → ${event.stage_after}` : '';
  return `<div class="tl-item">
    <span class="tl-dot ${tone}"></span>
    <div class="tl-body">
      <div class="tl-top">
        <span class="badge ${tone}">${esc(event.label || kindLabel(event.kind))}</span>
        <span class="muted-2">${esc(event.kind)}</span>
        <span class="muted-2">权重 ${fmtNum(event.weight, 2)}</span>
        <span class="tl-time">${esc(fmtTime(event.created_at))}</span>
      </div>
      <div class="tl-evidence">${esc(event.evidence || '（无证据）')}</div>
      ${moved ? `<div class="tl-move">阶段跃迁：${esc(moved)}　分数 ${Number(event.score_after || 0)}</div>` : ''}
    </div>
  </div>`;
}

/* ------------------------------------------------------------ 关系事件页 */

function renderEventUserSelect() {
  const sel = $('eventUser');
  const sorted = S.favors.slice().sort((a, b) => Number(b.event_count || 0) - Number(a.event_count || 0));
  if (!findProfile(S.activeUser)) {
    S.activeUser = sorted[0]?.user_id || '';
    S.events = [];
    ++eventRequest;
  }
  if (!sorted.length) { sel.innerHTML = '<option value="">当前频道没有档案</option>'; return; }
  sel.innerHTML = sorted.map(f => {
    const label = `${f.display_name || f.user_id} · ${f.stage} · ${Number(f.event_count || 0)} 条`;
    return `<option value="${esc(f.user_id)}"${f.user_id === S.activeUser ? ' selected' : ''}>${esc(label)}</option>`;
  }).join('');
}

function renderEventsPage() {
  const wrap = $('eventList');
  $('cntEvents').textContent = String(S.favors.reduce((sum, f) => sum + Number(f.event_count || 0), 0));
  if (!S.activeUser) { wrap.innerHTML = '<div class="empty">选择一个用户查看其关系事件流水</div>'; return; }
  if (!S.events.length) {
    wrap.innerHTML = `<div class="empty"><svg class="ico"><use href="#i-activity"/></svg>
      <div>${esc(displayOf(S.activeUser))} 还没有关系事件记录</div></div>`;
    return;
  }
  wrap.innerHTML = `<div style="display:flex;align-items:center;gap:8px;margin-bottom:12px;flex-wrap:wrap">
      <b style="color:var(--text-strong)">${esc(displayOf(S.activeUser))}</b>
      <span class="cell-sub">${esc(S.activeUser)}</span>
      <span class="badge accent">共 ${S.events.length} 条</span>
    </div>
    <div class="timeline">${S.events.map(eventItem).join('')}</div>`;
}

/* --------------------------------------------------------- 记忆与笔记页 */

function renderRulesPage() {
  if (!S.meta) return;
  const meta = S.meta;

  $('stageTable').innerHTML = `<table><thead><tr>
      <th>阶段</th><th>分数区间</th><th>升阶阈值</th><th>最短停留</th><th>降阶阈值</th><th>闲置回落</th><th>互动指导语</th>
    </tr></thead><tbody>${meta.stages.map((stage, index) => `<tr>
      <td>${stageBadge(stage.name)}<div class="cell-sub">阶段 ${index}</div></td>
      <td class="num">${stage.low} ~ ${stage.high}</td>
      <td class="num">${index >= meta.stages.length - 1 ? '<span class="muted-2">—</span>' : fmtNum(stage.up_threshold, 1)}</td>
      <td class="num">${fmtHours(stage.min_hours)}</td>
      <td class="num">${stage.down_threshold > 0 ? fmtNum(stage.down_threshold, 1) : '<span class="muted-2">—</span>'}</td>
      <td class="num">${fmtHours(stage.idle_demote_hours)}</td>
      <td class="muted wrap-anywhere" style="max-width:340px">${esc(stage.guide)}</td>
    </tr>`).join('')}</tbody></table>`;

  const pos = meta.event_kinds.filter(k => k.polarity > 0);
  const neg = meta.event_kinds.filter(k => k.polarity < 0);
  const kindRows = list => list.map(k => `<tr>
      <td><span class="badge ${k.polarity > 0 ? 'up' : 'down'}">${esc(k.label)}</span></td>
      <td class="mono muted-2">${esc(k.key)}</td>
      <td class="num">${k.polarity > 0 ? '+' : '−'}${fmtNum(k.weight, 1)}</td>
      <td class="muted wrap-anywhere" style="max-width:420px">${esc(k.hint)}</td>
    </tr>`).join('');
  $('kindTable').innerHTML = `<table><thead><tr>
      <th>类型</th><th>键名</th><th>基准权重</th><th>判定说明</th>
    </tr></thead><tbody>
      <tr><td colspan="4" class="muted-2" style="background:var(--panel-2)">正向 · 推高关系</td></tr>
      ${kindRows(pos)}
      <tr><td colspan="4" class="muted-2" style="background:var(--panel-2)">负向 · 压低关系</td></tr>
      ${kindRows(neg)}
    </tbody></table>`;

  const limits = meta.limits;
  const rules = meta.rules;
  $('limitBody').innerHTML = [
    kv('两次事件最小间隔', limits.min_interval_minutes > 0 ? `${limits.min_interval_minutes} 分钟` : '不限制'),
    kv('每日事件上限', `${limits.max_events_per_day} 条`),
    kv('每日正向上限', `${limits.max_positive_per_day} 条`),
    kv('每日负向上限', `${limits.max_negative_per_day} 条`),
    kv('同类型边际递减', `1 / (1 + ${limits.repeat_decay} × n)`),
    kv('证据字符上限', `${limits.max_evidence_chars} 字符`),
    kv('单用户事件保留', `${limits.max_event_history} 条`),
    kv('要求具体证据', limits.require_concrete_evidence ? '开启' : '关闭', limits.require_concrete_evidence ? 'warn' : 'off'),
    kv('升级最少种类数', rules.min_kinds <= 1 ? '不强制（1）' : `${rules.min_kinds} 类`, rules.min_kinds <= 1 ? 'on' : 'warn'),
  ].join('');

  const severity = meta.severity;
  $('severityBody').innerHTML = Object.keys(severity.labels).map(level => kv(
    `严重度 ${level} · ${severity.labels[level]}`,
    `× ${fmtNum(severity.factors[level], 2)}`,
    Number(level) >= 3 ? 'warn' : ''
  )).join('') + `<div class="hint muted-2" style="font-size:11.5px;margin-top:10px">
      实际权重 = 事件基准权重 × 严重度系数，再按同类型重复次数递减。
    </div>`;
}

/* ------------------------------------------------------------ 数据维护页 */

function renderMaintain() {
  $('mtChatKey').textContent = S.chatKey || '—';
  const status = S.status;
  $('mtDb').textContent = status ? status.database : '—';
  $('mtFts').textContent = status ? (status.fts_available ? '可用' : '不可用') : '—';
  /* instances 是可选字段：部分部署形态不返回，缺失时退化成「—」而不是显示 0 */
  const instances = status && Array.isArray(status.instances) ? status.instances.length : null;
  $('mtInstances').textContent = instances === null ? '—' : String(instances);
}

/* ------------------------------------------------------------------ 弹窗 */

function openModal(html, onMount) {
  ++stageRequest;
  const mask = $('modalMask');
  $('modal').innerHTML = html;
  mask.classList.add('show');
  if (onMount) onMount($('modal'));
}

function closeModal() {
  $('modalMask').classList.remove('show');
  $('modal').innerHTML = '';
}

async function deleteNote(id) {
  if (!confirm('确认删除这条笔记？')) return;
  try {
    await api(`/notes/${encodeURIComponent(id)}`, { method: 'DELETE', query: { chat_key: S.chatKey } });
    toast('已删除');
    await loadMemoryData();
  } catch (error) { toast('删除失败：' + error.message); }
}

async function deleteFact(id) {
  if (!confirm('确认删除这条结构化事实？')) return;
  try {
    await api('/facts', { method: 'DELETE', query: { chat_key: S.chatKey, fact_id: id } });
    toast('已删除');
    await loadMemoryData();
  } catch (error) { toast('删除失败：' + error.message); }
}

/* -------------------------------------------------------------- 维护动作 */

async function switchPage(page) {
  S.page = page;
  document.querySelectorAll('.nav-item').forEach(el => el.classList.toggle('active', el.dataset.page === page));
  document.querySelectorAll('.page').forEach(el => el.classList.toggle('active', el.dataset.page === page));
  if (page === 'overview') await loadChannels();
  await refreshAll();
}

/* ------------------------------------------------------------------ 启动 */

function bindEvents() {
  document.querySelectorAll('.nav-item').forEach(el => {
    el.addEventListener('click', () => switchPage(el.dataset.page));
  });

  $('channelSelect').addEventListener('change', async event => {
    selectChannel(event.target.value);
    writeStore(CHAT_STORE, S.chatKey);
    await refreshAll();
  });

  $('btnRefresh').addEventListener('click', async () => {
    if (!await loadChannels()) return;
    await refreshAll();
    toast('已刷新');
  });

  $('btnOpen').addEventListener('click', () => {
    const url = PLUGIN_BASE + '/ui';
    window.open(url, '_blank', 'noopener,noreferrer');
  });

  $('favorFilter').addEventListener('input', event => { S.filter = event.target.value; renderFavorPage(); });
  $('favorSort').addEventListener('change', renderFavorPage);
  $('hideEmpty').addEventListener('change', renderFavorPage);
  $('btnNewProfile').addEventListener('click', askNewProfile);

  $('eventUser').addEventListener('change', async event => {
    S.activeUser = event.target.value;
    S.events = [];
    renderEventsPage();
    await loadEvents(S.activeUser);
  });
  $('btnEventReload').addEventListener('click', () => loadEvents(S.activeUser));
  $('btnRecordEvent').addEventListener('click', () => askEvent(S.activeUser));

  $('memTabs').addEventListener('click', event => {
    const btn = event.target.closest('button[data-tab]');
    if (!btn) return;
    S.memTab = btn.dataset.tab;
    document.querySelectorAll('#memTabs button').forEach(el => el.classList.toggle('active', el === btn));
    recordOffset=0;loadMemoryData();
  });
  $('recordState').onchange=()=>{recordOffset=0;loadMemoryData();};
  $('prevRecords').onclick=()=>{recordOffset=Math.max(0,recordOffset-pageSize);loadMemoryData();};
  $('nextRecords').onclick=()=>{recordOffset+=pageSize;loadMemoryData();};
  $('memoryFilter').addEventListener('input',event=>{
    S.memoryFilter=event.target.value;
    recordOffset=0;
    clearTimeout(inputTimer);
    inputTimer=setTimeout(loadMemoryData,250);
  });
  $('btnMemoryReload').addEventListener('click', loadMemoryData);

  $('btnErode').addEventListener('click', runErode);
  $('btnMaintain').addEventListener('click', runMaintain);
  $('btnAlignScopes').addEventListener('click', alignScopes);
  $('btnRestore').onclick=()=>$('restoreFile').click();
  $('restoreFile').onchange=async event=>{
    const file=event.target.files[0];
    event.target.value='';
    if (!file) return;
    try {
      const body=JSON.parse(await file.text());
      const chat_key=body.chat_key;
      if(!chat_key || body.version!==4) throw Error('需要版本 4 的频道备份');
      const preview=await api('/restore',{method:'POST',query:{chat_key},body});
      const brief=Object.entries(preview.counts).map(([k,v])=>k+' '+v).join(' · ');
      if(prompt('将恢复到空频道 '+chat_key+'。若编号冲突，写入将整体取消。\\n'+brief+'\\n请输入完整频道标识确认')!==chat_key)return;
      await api('/restore',{method:'POST',query:{chat_key,confirm:chat_key},body});
      selectChannel(chat_key);
      await loadChannels();
      await refreshAll();
      toast('恢复完成');
    }catch(e){toast('未恢复 · '+e.message);}
  };
  $('btnExport').addEventListener('click', exportData);
  $('btnWipe').addEventListener('click', wipeChannel);

  $('drawerClose').addEventListener('click', closeDrawer);
  $('drawerMask').addEventListener('click', closeDrawer);
  $('drawerStage').addEventListener('click', () => S.drawer && askStage(S.drawer.userId));
  $('drawerEvent').addEventListener('click', () => S.drawer && askEvent(S.drawer.userId));
  $('drawerDelete').addEventListener('click', () => S.drawer && deleteProfile(S.drawer.userId));

  $('modalMask').addEventListener('click', event => { if (event.target === $('modalMask')) closeModal(); });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || $('memoryEditor').open) return;
    if ($('modalMask').classList.contains('show')) closeModal();
    else closeDrawer();
  });
}

/* 自动刷新：只在「本页可见」且「没开弹窗/抽屉」时跑，避免打断正在填的表单 */
function syncAutoRefresh() {
  if (S.autoTimer) { clearInterval(S.autoTimer); S.autoTimer = null; }
  S.autoTimer = setInterval(() => {
    if (document.hidden) return;
    if ($('modalMask').classList.contains('show')) return;
    if ($('drawer').classList.contains('show')) return;
    if (S.page !== 'favor' && S.page !== 'overview') return;
    refreshAll(true);
  }, 15000);
}

async function boot(isRetry) {
  bindEventsOnce();
  setStatus('', '连接中…');
  renderAuthBanner();

  const ok = await loadMeta();
  if (!ok) {
    setStatus('bad', '未授权');
    if (!isRetry) { /* 已经渲染了鉴权提示条 */ }
    return;
  }
  setStatus('ok', '运行中');

  if (!TOKEN) {
    $('authBanner').textContent='只读模式，可查看频道信息。编辑请从管理面板登录。';
    for (const id of ['btnErode','btnMaintain','btnAlignScopes','btnWipe','btnRestore','btnExport','btnNewProfile','btnRecordEvent']) $(id).disabled=true;
  }
  await loadChannels();
  await refreshAll();
  renderRulesPage();
  syncAutoRefresh();
}

let _bound = false;
function bindEventsOnce() {
  if (_bound) return;
  _bound = true;
  bindEvents();
}

writeStore(KEY_STORE, '');
if (PARAMS.has("key") || PARAMS.has("token")) {
  PARAMS.delete("key");
  PARAMS.delete("token");
  history.replaceState(null,"",location.pathname+(PARAMS.size?"?"+PARAMS:""));
}
boot();
