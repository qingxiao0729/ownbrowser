'use strict';

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

let state = {
  profiles: [],
  currentId: null,
  current: null,   // profile object from API
  dirty: false,
};

// ---------------------------------------------------------------- api
async function api(path, opts = {}) {
  const res = await fetch('/api' + path, {
    method: opts.method || 'GET',
    headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* ignore */ }
  if (!res.ok) {
    if (res.status === 401 && data && data.authRequired && !path.startsWith('/auth/')) {
      showAuthModal();
    }
    const msg = (data && (data.error || data.detail)) || ('HTTP ' + res.status);
    throw new Error(msg);
  }
  return data;
}

function toast(msg, bad = false) {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast show' + (bad ? ' bad' : '');
  clearTimeout(t._timer);
  t._timer = setTimeout(() => { t.className = 'toast'; }, 2600);
}

// ---------------------------------------------------------------- 表单 <-> 指纹
const FIELDS = [
  ['f-user_agent', ['user_agent'], 'str'],
  ['f-ua_platform', ['ua_platform'], 'str'],
  ['f-ua_platform_version', ['ua_platform_version'], 'str'],
  ['f-platform', ['platform'], 'str'],
  ['f-language', ['language'], 'str'],
  ['f-languages', ['languages'], 'csv'],
  ['f-timezone', ['timezone'], 'str'],
  ['f-locale', ['locale'], 'str'],
  ['f-start_url', ['start_url'], 'str'],
  ['f-screen_width', ['screen', 'width'], 'int'],
  ['f-screen_height', ['screen', 'height'], 'int'],
  ['f-avail_offset', ['screen', 'avail_height_offset'], 'int'],
  ['f-color_depth', ['screen', 'color_depth'], 'int'],
  ['f-window_width', ['window', 'width'], 'int'],
  ['f-window_height', ['window', 'height'], 'int'],
  ['f-dpr', ['device_pixel_ratio'], 'float'],
  ['f-hc', ['hardware_concurrency'], 'int'],
  ['f-dm', ['device_memory'], 'float'],
  ['f-spoof_screen', ['spoof_screen'], 'bool'],
  ['f-spoof_hardware', ['spoof_hardware'], 'bool'],
  ['f-spoof_webdriver', ['spoof_webdriver'], 'bool'],
  ['f-webgl_vendor', ['webgl', 'vendor'], 'str'],
  ['f-webgl_renderer', ['webgl', 'renderer'], 'str'],
  ['f-webgl_seed', ['webgl_seed'], 'int'],
  ['f-canvas_mode', ['canvas_mode'], 'str'],
  ['f-canvas_seed', ['canvas_seed'], 'int'],
  ['f-canvas_strength', ['canvas_strength'], 'int'],
  ['f-audio_mode', ['audio_mode'], 'str'],
  ['f-audio_seed', ['audio_seed'], 'int'],
  ['f-proxy_server', ['proxy', 'server'], 'str'],
  ['f-proxy_username', ['proxy', 'username'], 'str'],
  ['f-proxy_password', ['proxy', 'password'], 'str'],
  ['f-webrtc_policy', ['webrtc_policy'], 'str'],
  ['f-kernel', ['kernel'], 'str'],
  ['f-fingerprint_seed', ['fingerprint_seed'], 'int'],
  ['f-fingerprint_platform', ['fingerprint_platform'], 'str'],
  ['f-fingerprint_platform_version', ['fingerprint_platform_version'], 'str'],
  ['f-fingerprint_brand', ['fingerprint_brand'], 'str'],
  ['f-fingerprint_brand_version', ['fingerprint_brand_version'], 'str'],
  ['f-disable_spoofing', ['disable_spoofing'], 'csv'],
  ['f-network_identity_mode', ['network_identity_mode'], 'str'],
  ['f-location_enabled', ['location', 'enabled'], 'bool'],
  ['f-location_latitude', ['location', 'latitude'], 'float'],
  ['f-location_longitude', ['location', 'longitude'], 'float'],
  ['f-location_accuracy_meters', ['location', 'accuracy_meters'], 'float'],
  ['f-font_audit_enabled', ['font_audit_enabled'], 'bool'],
  ['f-headless', ['headless'], 'str'],
];

function getPath(obj, path) {
  return path.reduce((o, k) => (o == null ? undefined : o[k]), obj);
}
function setPath(obj, path, val) {
  let o = obj;
  for (let i = 0; i < path.length - 1; i++) {
    if (typeof o[path[i]] !== 'object' || o[path[i]] === null) o[path[i]] = {};
    o = o[path[i]];
  }
  o[path[path.length - 1]] = val;
}

function loadForm() {
  const fp = state.current.fingerprint;
  for (const [id, path, kind] of FIELDS) {
    const el = document.getElementById(id);
    if (!el) continue;
    let v = getPath(fp, path);
    if (kind === 'csv') v = Array.isArray(v) ? v.join(',') : (v || '');
    if (kind === 'bool') { el.checked = !!v; continue; }
    el.value = v === undefined || v === null ? '' : v;
  }
  const extra = document.getElementById('f-extra_args');
  if (extra) extra.value = (fp.extra_args || []).join('\n');
  document.getElementById('raw-json').value = JSON.stringify(state.current, null, 2);
}

function readForm() {
  const prof = JSON.parse(JSON.stringify(state.current));
  const fp = prof.fingerprint;
  for (const [id, path, kind] of FIELDS) {
    const el = document.getElementById(id);
    if (!el) continue;
    if (kind === 'bool') { setPath(prof, ['fingerprint', ...path], el.checked); continue; }
    let v = el.value;
    if (kind === 'int') v = parseInt(v, 10) || 0;
    else if (kind === 'float') v = parseFloat(v) || 0;
    else if (kind === 'csv') v = v.split(',').map(s => s.trim()).filter(Boolean);
    setPath(prof, ['fingerprint', ...path], v);
  }
  const extra = document.getElementById('f-extra_args');
  if (extra) fp.extra_args = extra.value.split('\n').map(s => s.trim()).filter(Boolean);
  prof.name = document.getElementById('p-name').value.trim() || '未命名';
  return prof;
}

function applyRawJson() {
  try {
    const prof = JSON.parse(document.getElementById('raw-json').value);
    if (!prof.fingerprint) throw new Error('缺少 fingerprint 字段');
    state.current = prof;
    loadForm();
    renderExtPicker();
    syncProxyPicker();
    toast('已应用到表单，别忘了保存');
  } catch (e) { toast('JSON 解析失败: ' + e.message, true); }
}

// ---------------------------------------------------------------- 列表
function renderProfileList() {
  const q = ((document.getElementById('profile-search') || {}).value || '').trim().toLowerCase();
  const all = state.profiles || [];
  const filtered = q ? all.filter(p => {
    const hay = [
      p.name, p.id, p.notes,
      (p.tags || []).join(' '),
      (p.fingerprint && p.fingerprint.timezone) || '',
    ].join(' ').toLowerCase();
    return hay.includes(q);
  }) : all;
  const countEl = document.getElementById('profile-count');
  if (countEl) {
    const runningN = all.filter(p => p.running).length;
    countEl.textContent = q
      ? `匹配 ${filtered.length} / ${all.length} 个`
      : `共 ${all.length} 个 · 运行 ${runningN}`;
  }
  const box = document.getElementById('profile-list');
  box.innerHTML = '';
  if (!filtered.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.style.padding = '24px 10px';
    empty.style.fontSize = '12px';
    empty.textContent = q ? '没有匹配的环境' : '暂无配置，点「＋ 新建」';
    box.appendChild(empty);
    return;
  }
  for (const p of filtered) {
    const el = document.createElement('div');
    el.className = 'pitem' + (p.id === state.currentId ? ' active' : '');
    const fp = p.fingerprint || {};
    const scr = fp.screen ? `${fp.screen.width}x${fp.screen.height}` : '';
    const hasProxy = !!(fp.proxy && fp.proxy.server);
    const badge = p.running
      ? '<span class="pitem-tag run">运行</span>'
      : (hasProxy ? '<span class="pitem-tag">代理</span>' : '');
    el.innerHTML = `<div class="pn"><span class="dot ${p.running ? 'run' : ''}"></span><span class="pn-text">${escapeHtml(p.name)}</span>${badge}</div>
      <div class="pd">${escapeHtml(fp.timezone || '')}${scr ? ' · ' + scr : ''}</div>`;
    el.onclick = () => selectProfile(p.id);
    box.appendChild(el);
  }
}

async function refreshList() {
  const data = await api('/profiles');
  state.profiles = data.profiles;
  renderProfileList();
}

function escapeHtml(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

async function selectProfile(id) {
  state.currentId = id;
  const data = await api('/profiles/' + id);
  state.current = data.profile;
  state.dirty = false;
  document.getElementById('empty').classList.add('hidden');
  document.getElementById('editor').classList.remove('hidden');
  document.getElementById('p-name').value = state.current.name;
  document.getElementById('p-meta').textContent = `id: ${id} · 创建于 ${new Date(state.current.created_at).toLocaleString()}`;
  loadForm();
  renderStatus(data.profile.status);
  renderExtPicker();
  syncProxyPicker();
  await refreshList();
}

function renderStatus(status) {
  const bar = document.getElementById('status-bar');
  const running = !!(status && status.running);
  bar.classList.toggle('running', running);
  if (!running) {
    bar.textContent = '未运行';
    return;
  }
  const emu = status.emulation || {};
  const emuText = Object.entries(emu).map(([k, v]) => `${k}=${v}`).join('  ');
  bar.textContent = `运行中 · PID ${status.pid} · CDP 端口 ${status.debug_port}\n${emuText}`;
}

// ---------------------------------------------------------------- 操作
async function saveProfile() {
  if (!state.current) return;
  const prof = readForm();
  const data = await api('/profiles/' + state.currentId, { method: 'PUT', body: prof });
  state.current = data.profile;
  state.dirty = false;
  loadForm();
  renderStatus(state.current.status || (await api('/profiles/' + state.currentId)).profile.status);
  await refreshList();
  toast('已保存');
}

async function newProfile() {
  const data = await api('/profiles', { method: 'POST', body: { name: '新配置' } });
  await refreshList();
  await selectProfile(data.profile.id);
  toast('已新建（随机指纹）');
}

async function duplicateProfile() {
  if (!state.currentId) return;
  const data = await api('/profiles/' + state.currentId + '/duplicate', { method: 'POST', body: {} });
  await refreshList();
  await selectProfile(data.profile.id);
  toast('已复制');
}

async function deleteProfile() {
  if (!state.currentId) return;
  if (!confirm('彻底删除该配置及其浏览器数据？此操作不可恢复（想保留可用「移入回收站」）。')) return;
  await api('/profiles/' + state.currentId, { method: 'DELETE' });
  resetEditor();
  await refreshList();
  toast('已删除');
}

async function trashProfile() {
  if (!state.currentId) return;
  if (!confirm('把该配置移入回收站？运行中的实例会先关闭，可在「回收站」里还原。')) return;
  await api('/profiles/' + state.currentId + '/trash', { method: 'POST', body: {} });
  resetEditor();
  await refreshList();
  toast('已移入回收站');
}

function resetEditor() {
  state.currentId = null; state.current = null; state.dirty = false;
  document.getElementById('editor').classList.add('hidden');
  document.getElementById('empty').classList.remove('hidden');
}

async function launchProfile() {
  if (!state.currentId) return;
  // 先保存，保证启动的是最新指纹
  await saveProfile();
  const data = await api('/profiles/' + state.currentId + '/launch', { method: 'POST', body: {} });
  renderStatus(data.status);
  await refreshList();
  toast('已启动');
}

async function closeProfile() {
  if (!state.currentId) return;
  const data = await api('/profiles/' + state.currentId + '/close', { method: 'POST', body: {} });
  renderStatus({ running: false });
  await refreshList();
  toast(data.closed ? '已关闭' : '本来就没运行');
}

async function probeProfile() {
  if (!state.currentId) return;
  try {
    const data = await api('/profiles/' + state.currentId + '/probe');
    document.getElementById('probe-out').textContent = JSON.stringify(data.probe, null, 2);
    document.querySelector('.tab[data-tab="probe"]').click();
    toast('指纹探测完成');
  } catch (e) { toast(e.message, true); }
}

async function generateRandom() {
  const data = await api('/fingerprint/generate', { method: 'POST', body: {} });
  state.current.fingerprint = data.fingerprint;
  loadForm();
  toast('已随机生成指纹（点保存生效）');
}

async function applyRunning() {
  if (!state.currentId) return;
  await saveProfile();
  try {
    const data = await api('/profiles/' + state.currentId + '/apply', { method: 'POST', body: {} });
    if (data.applied) toast('指纹已重新应用到运行中的实例');
    else toast('实例未运行');
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- 事件
function bind() {
  document.getElementById('btn-new').onclick = () => newProfile().catch(e => toast(e.message, true));
  document.getElementById('btn-refresh').onclick = () => refreshList().catch(e => toast(e.message, true));
  document.getElementById('btn-save').onclick = () => saveProfile().catch(e => toast(e.message, true));
  document.getElementById('btn-launch').onclick = () => launchProfile().catch(e => toast(e.message, true));
  document.getElementById('btn-close').onclick = () => closeProfile().catch(e => toast(e.message, true));
  document.getElementById('btn-probe').onclick = () => probeProfile();
  document.getElementById('btn-dup').onclick = () => duplicateProfile().catch(e => toast(e.message, true));
  document.getElementById('btn-del').onclick = () => deleteProfile().catch(e => toast(e.message, true));
  document.getElementById('btn-trash').onclick = () => trashProfile().catch(e => toast(e.message, true));
  document.getElementById('btn-apply-raw').onclick = applyRawJson;
  document.getElementById('btn-random').onclick = () => generateRandom().catch(e => toast(e.message, true));

  const searchInput = document.getElementById('profile-search');
  if (searchInput) searchInput.addEventListener('input', renderProfileList);

  $$('.tab').forEach(t => {
    t.onclick = () => {
      $$('.tab').forEach(x => {
        const active = x === t;
        x.classList.toggle('active', active);
        x.setAttribute('aria-selected', active ? 'true' : 'false');
      });
      t.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      const name = t.dataset.tab;
      $$('.pane').forEach(p => p.classList.toggle('hidden', p.dataset.pane !== name));
      if (name === 'raw' && state.current) {
        document.getElementById('raw-json').value = JSON.stringify(readForm(), null, 2);
      }
      if (name === 'extras') renderExtPicker();
      if (name === 'network') syncProxyPicker();
    };
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      $$('.modal:not(.hidden)').forEach(m => {
        if (m.id !== 'auth-modal') m.classList.add('hidden');
      });
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      const profilesView = document.getElementById('view-profiles');
      if (profilesView && !profilesView.classList.contains('hidden') && state.currentId) {
        e.preventDefault();
        saveProfile().catch(err => toast(err.message, true));
      }
    }
  });

  document.getElementById('editor').addEventListener('input', (e) => {
    // 扩展/Cookie 标签与代理选择器各自即时生效或只是辅助控件，不算未保存修改
    if (e.target.closest('[data-pane="extras"]') || e.target.id === 'proxy-picker') return;
    state.dirty = true;
  });
  window.addEventListener('beforeunload', e => { if (state.dirty) { e.preventDefault(); e.returnValue = ''; } });
}

async function health() {
  try {
    const h = await api('/health');
    const el = document.getElementById('health');
    if (h.authEnabled && !h.authenticated) {
      el.textContent = `v${h.version} · 待验证`;
      el.classList.remove('ok');
      return;
    }
    el.textContent = `v${h.version} · 运行中: ${(h.running || []).length}`;
    el.classList.add('ok');
    const novnc = document.getElementById('btn-top-novnc');
    if (novnc) {
      const url = h.cloud && h.cloud.novncUrl;
      if (url) {
        novnc.href = url;
        novnc.classList.remove('hidden');
      } else {
        novnc.classList.add('hidden');
      }
    }
    // 内核信息
    const info = document.getElementById('kernel-info');
    if (info) {
      const k = h.kernel || {};
      info.textContent = k.native
        ? `当前内核：${k.engine} ${k.version}（内核级指纹，原生参数生效）`
        : `当前内核：${k.engine || '未知'}（无原生指纹开关，将回退 CDP 注入模式）`;
    }
    state.kernel = h.kernel || null;
  } catch (e) {
    document.getElementById('health').textContent = '未连接';
  }
}

// ---------------------------------------------------------------- 视图切换
const VIEWS = [
  'profiles', 'scheduler', 'automation', 'mcp',
  'proxies', 'extensions', 'backups', 'storage', 'trash',
  'window-sync', 'kernels', 'diagnostics',
];

function showView(name) {
  for (const v of VIEWS) {
    const el = document.getElementById('view-' + v);
    if (el) el.classList.toggle('hidden', v !== name);
  }
  $$('.topnav-btn').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  if (name === 'scheduler') refreshTasks();
  if (name === 'automation') refreshAutomation();
  if (name === 'mcp') refreshMcp();
  const loaders = {
    proxies: refreshProxies, extensions: refreshExtensions, backups: refreshBackups,
    storage: refreshStorage, trash: refreshTrash,
    'window-sync': refreshWindowSync, kernels: () => refreshKernels(false), diagnostics: refreshDiagnostics,
  };
  if (loaders[name]) loaders[name]().catch(e => toast(e.message, true));
}

// ---------------------------------------------------------------- 计划任务视图
async function refreshTasks() {
  try {
    const [st, data] = await Promise.all([api('/scheduler/status'), api('/scheduler/tasks')]);
    const bar = document.getElementById('scheduler-status');
    bar.textContent = `轮询 ${st.pollIntervalSeconds}s · 最大并发 ${st.maxConcurrent} · 执行中 ${(st.executing || []).length} · 共 ${data.tasks.length} 个任务`;
    const tbody = document.querySelector('#task-table tbody');
    tbody.innerHTML = '';
    const profs = state.profiles || [];
    const nameOf = (id) => (profs.find(p => p.id === id) || {}).name || id;
    for (const t of data.tasks) {
      const tr = document.createElement('tr');
      const sched = t.schedule.kind === 'once' ? `一次性 ${t.schedule.runAt || ''}`
        : t.schedule.kind === 'daily' ? `每天 ${t.schedule.time}`
        : `每周 ${(t.schedule.weekdays || []).join(',')} ${t.schedule.time}`;
      const outcome = t.lastOutcome ? `<span class="sp-badge ${t.lastOutcome === 'success' ? 'sp-ok' : 'sp-bad'}">${t.lastOutcome}</span>` : '—';
      tr.innerHTML = `
        <td>${escapeHtml(t.name)}</td>
        <td>${escapeHtml(nameOf(t.profileId))}</td>
        <td>${t.action === 'launch' ? '启动' : '关闭'}</td>
        <td>${escapeHtml(sched)}</td>
        <td>${t.nextRunAt ? new Date(t.nextRunAt).toLocaleString() : '—'}</td>
        <td>${outcome}</td>
        <td><input type="checkbox" ${t.enabled ? 'checked' : ''} data-act="toggle" data-id="${t.id}"></td>
        <td><button class="btn ghost sm" data-act="run" data-id="${t.id}">立即执行</button>
            <button class="btn danger ghost sm" data-act="remove" data-id="${t.id}">删除</button></td>`;
      tbody.appendChild(tr);
    }
  } catch (e) { toast(e.message, true); }
}

function openTaskModal() {
  const sel = document.getElementById('t-profile');
  sel.innerHTML = '';
  for (const p of state.profiles || []) {
    const o = document.createElement('option');
    o.value = p.id; o.textContent = p.name;
    sel.appendChild(o);
  }
  document.getElementById('task-modal').classList.remove('hidden');
}

async function submitTask() {
  const draft = {
    name: document.getElementById('t-name').value.trim(),
    profileId: document.getElementById('t-profile').value,
    action: document.getElementById('t-action').value,
    schedule: {
      kind: document.getElementById('t-kind').value,
      time: document.getElementById('t-time').value,
      runAt: document.getElementById('t-runat').value || null,
      weekdays: (document.getElementById('t-weekdays').value || '').split(',').map(s => parseInt(s, 10)).filter(n => Number.isInteger(n)),
    },
    enabled: true,
    missedPolicy: document.getElementById('t-missed').value,
    maxRetries: parseInt(document.getElementById('t-retries').value, 10) || 0,
    retryDelayMinutes: parseInt(document.getElementById('t-delay').value, 10) || 5,
  };
  const kind = draft.schedule.kind;
  if (kind === 'daily') { delete draft.schedule.runAt; delete draft.schedule.weekdays; }
  else if (kind === 'weekly') { delete draft.schedule.runAt; }
  else { delete draft.schedule.time; delete draft.schedule.weekdays; }
  if (!draft.schedule.runAt) delete draft.schedule.runAt;
  try {
    await api('/scheduler/tasks', { method: 'POST', body: draft });
    document.getElementById('task-modal').classList.add('hidden');
    toast('任务已创建');
    await refreshTasks();
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- 自动化 API 视图
let automationTokenVisible = false;

async function refreshAutomation() {
  try {
    const data = await api('/automation/status');
    const s = data.status;
    const running = s.state === 'running';
    document.getElementById('automation-status').textContent =
      `状态：${running ? '运行中' : '已停止'}${s.endpoint ? ' · ' + s.endpoint : ''}`;
    document.getElementById('btn-automation-start').disabled = running;
    document.getElementById('btn-automation-stop').disabled = !running;
    const tok = document.getElementById('automation-token');
    tok.textContent = automationTokenVisible && state.automationToken
      ? `accessToken：${state.automationToken}`
      : (running ? 'accessToken：已生成（启动后显示一次，停止后失效）' : 'accessToken：—');
    document.getElementById('automation-howto').textContent =
      running
        ? `curl -s -X POST ${s.endpoint}/v1/call \\\n  -H "Authorization: Bearer <accessToken>" \\\n  -H "Content-Type: application/json" \\\n  -d '{"jsonrpc":"2.0","id":1,"method":"profiles.list"}'\n\n允许的方法：profiles.list / status / create / createBatch / launch / close`
        : '启动后在这里显示调用方式。API 只监听 127.0.0.1，所有请求需要 Bearer token。';
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- MCP 视图
async function refreshMcpSessions() {
  const tbody = document.querySelector('#mcp-sessions-table tbody');
  if (!tbody) return;
  try {
    const data = await api('/mcp/sessions');
    const list = data.sessions || [];
    if (!list.length) return setEmptyRow(tbody, 6, '还没有 MCP 会话。');
    tbody.innerHTML = '';
    for (const s of list) {
      const tr = document.createElement('tr');
      const active = s.status === 'active';
      tr.innerHTML = `
        <td>${escapeHtml(s.name)}</td>
        <td class="mono">${escapeHtml((s.id || '').slice(0, 12))}</td>
        <td>${active ? '<span class="sp-badge sp-ok">进行中</span>' : '<span class="sp-badge">已结束</span>'}</td>
        <td class="tabular">${(s.tasks || []).length}</td>
        <td class="mono">${escapeHtml(fmtTime(s.startedAt))}</td>
        <td class="ops">${active ? `<button type="button" class="btn danger ghost sm" data-act="mcp-session-stop" data-id="${s.id}">结束</button>` : ''}</td>`;
      tbody.appendChild(tr);
    }
  } catch (e) { /* ignore */ }
}

async function refreshMcp() {
  try {
    const data = await api('/mcp/permissions');
    const p = data.policy;
    document.getElementById('mcp-enabled').checked = !!p.enabled;
    document.getElementById('mcp-create').checked = !!p.allowProfileCreation;
    const box = document.getElementById('mcp-profiles');
    box.innerHTML = '';
    for (const prof of state.profiles || []) {
      const row = document.createElement('label');
      row.className = 'field check';
      row.innerHTML = `<input type="checkbox" ${p.profiles[prof.id] ? 'checked' : ''} data-act="mcp-profile" data-id="${prof.id}">
        <span>${escapeHtml(prof.name)}（${prof.id}）</span>`;
      box.appendChild(row);
    }
    await refreshMcpSessions();
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- 付费能力事件绑定
function bindPaidFeatures() {
  $$('.topnav-btn').forEach(b => { b.onclick = () => showView(b.dataset.view); });

  const modal = document.getElementById('task-modal');
  document.getElementById('btn-task-new').onclick = openTaskModal;
  document.getElementById('t-cancel').onclick = () => modal.classList.add('hidden');
  document.getElementById('t-submit').onclick = () => submitTask().catch(e => toast(e.message, true));
  document.getElementById('btn-task-refresh').onclick = () => refreshTasks();
  modal.onclick = (e) => { if (e.target === modal) modal.classList.add('hidden'); };

  document.querySelector('#task-table').addEventListener('change', async (e) => {
    const cb = e.target.closest('input[data-act="toggle"]');
    if (!cb) return;
    try {
      await api(`/scheduler/tasks/${cb.dataset.id}/${cb.checked ? 'enable' : 'disable'}`, { method: 'POST', body: {} });
      await refreshTasks();
      toast(cb.checked ? '已启用' : '已禁用');
    } catch (err) { toast(err.message, true); }
  });
  document.querySelector('#task-table').addEventListener('click', async (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    const id = btn.dataset.id;
    try {
      if (btn.dataset.act === 'run') {
        await api(`/scheduler/tasks/${id}/run`, { method: 'POST', body: {} });
        toast('已触发执行');
      } else if (btn.dataset.act === 'remove') {
        if (!confirm('删除该计划任务？')) return;
        await api(`/scheduler/tasks/${id}`, { method: 'DELETE' });
        toast('已删除');
      }
      await refreshTasks();
    } catch (err) { toast(err.message, true); }
  });

  document.getElementById('btn-automation-start').onclick = async () => {
    try {
      const data = await api('/automation/start', { method: 'POST', body: {} });
      automationTokenVisible = true;
      state.automationToken = data.accessToken;
      toast('自动化 API 已启动');
      await refreshAutomation();
    } catch (e) { toast(e.message, true); }
  };
  document.getElementById('btn-automation-stop').onclick = async () => {
    try {
      await api('/automation/stop', { method: 'POST', body: {} });
      automationTokenVisible = false;
      state.automationToken = '';
      toast('自动化 API 已停止');
      await refreshAutomation();
    } catch (e) { toast(e.message, true); }
  };

  document.getElementById('btn-mcp-refresh').onclick = () => refreshMcp();
  document.getElementById('mcp-enabled').onchange = async (e) => {
    try {
      await api('/mcp/permissions', { method: 'POST', body: { enabled: e.target.checked } });
      toast(e.target.checked ? 'MCP 已启用' : 'MCP 已关闭');
    } catch (err) { toast(err.message, true); }
  };
  document.getElementById('mcp-create').onchange = async (e) => {
    try {
      await api('/mcp/permissions', { method: 'POST', body: { allowProfileCreation: e.target.checked } });
      toast(e.target.checked ? '允许 AI 创建环境' : '已禁止 AI 创建环境');
    } catch (err) { toast(err.message, true); }
  };
  document.getElementById('mcp-profiles').addEventListener('change', async (e) => {
    const cb = e.target.closest('input[data-act="mcp-profile"]');
    if (!cb) return;
    try {
      await api(`/mcp/profiles/${cb.dataset.id}`, { method: 'POST', body: { enabled: cb.checked } });
      toast(cb.checked ? '已授权该环境' : '已取消授权');
    } catch (err) { toast(err.message, true); }
  });
}

// ================================================================ 产品功能视图
// 代理库 / 扩展 / 备份 / 存储 / 回收站 + 编辑器里的代理选择器、扩展绑定、Cookie 导入导出

// ---------------------------------------------------------------- 通用小工具
function fmtBytes(n) {
  n = Number(n) || 0;
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n : n.toFixed(n >= 100 ? 0 : 1)) + ' ' + units[i];
}

function fmtTime(ms) {
  return ms ? new Date(ms).toLocaleString() : '—';
}

function setEmptyRow(tbody, cols, text) {
  tbody.innerHTML = `<tr><td class="empty-row" colspan="${cols}">${escapeHtml(text)}</td></tr>`;
}

function profileName(id) {
  return ((state.profiles || []).find(p => p.id === id) || {}).name || id;
}

// 按钮执行期间禁用，防止重复点击
async function withBusy(btn, label, fn) {
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; if (label) btn.textContent = label; }
  try { return await fn(); }
  finally { if (btn) { btn.disabled = false; btn.textContent = old; } }
}

function downloadJson(filename, data) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

// ---------------------------------------------------------------- 代理库
state.proxies = [];

function proxyServerOf(p) {
  const host = p.host.includes(':') && !p.host.startsWith('[') ? `[${p.host}]` : p.host;
  return `${p.protocol}://${host}:${p.port}`;
}

function proxyTestBadge(t) {
  if (!t) return '<span class="sp-badge">未测试</span>';
  const when = escapeHtml(fmtTime(t.checkedAt));
  if (t.ok) {
    const geo = [t.country, t.ip].filter(Boolean).map(escapeHtml).join(' · ');
    return `<span class="sp-badge sp-ok" title="${when}">${t.latencyMs}ms${geo ? ' · ' + geo : ''}</span>`;
  }
  return `<span class="sp-badge sp-bad" title="${when}">失败：${escapeHtml(t.error || '未知')}</span>`;
}

async function loadProxies() {
  const data = await api('/proxies');
  state.proxies = data.proxies || [];
  renderProxyPicker();
  return state.proxies;
}

async function refreshProxies() {
  await loadProxies();
  const list = state.proxies;
  const ok = list.filter(p => p.lastTest && p.lastTest.ok).length;
  const bad = list.filter(p => p.lastTest && !p.lastTest.ok).length;
  const target = state.current ? `「使用」会写入当前环境：${state.current.name}` : '「使用」前请先在「环境管理」里选中一个环境';
  document.getElementById('proxy-status').textContent =
    `共 ${list.length} 条 · 测试通过 ${ok} · 失败 ${bad} · 未测试 ${list.length - ok - bad}\n${target}`;
  const tbody = document.querySelector('#proxy-table tbody');
  if (!list.length) return setEmptyRow(tbody, 7, '代理库为空。点「＋ 新增代理」或「批量导入」。');
  tbody.innerHTML = '';
  for (const p of list) {
    const tr = document.createElement('tr');
    tr.dataset.id = p.id;
    tr.innerHTML = `
      <td>${escapeHtml(p.name)}</td>
      <td>${escapeHtml(p.protocol)}</td>
      <td class="mono">${escapeHtml(p.host)}:${p.port}</td>
      <td>${p.username || p.password ? escapeHtml(p.username || '(仅密码)') : '—'}</td>
      <td>${(p.tags || []).map(t => `<span class="sp-badge">${escapeHtml(t)}</span>`).join(' ') || '—'}</td>
      <td>${proxyTestBadge(p.lastTest)}</td>
      <td class="ops">
        <button class="btn ghost sm" data-act="test" data-id="${p.id}">测试</button>
        <button class="btn sm" data-act="use" data-id="${p.id}">使用</button>
        <button class="btn ghost sm" data-act="edit" data-id="${p.id}">编辑</button>
        <button class="btn danger ghost sm" data-act="remove" data-id="${p.id}">删除</button>
      </td>`;
    tbody.appendChild(tr);
  }
}

function openProxyModal(p) {
  document.getElementById('px-title').textContent = p ? '编辑代理' : '新增代理';
  document.getElementById('px-id').value = p ? p.id : '';
  document.getElementById('px-name').value = p ? p.name : '';
  document.getElementById('px-protocol').value = p ? p.protocol : 'http';
  document.getElementById('px-host').value = p ? p.host : '';
  document.getElementById('px-port').value = p ? p.port : '';
  document.getElementById('px-username').value = p ? p.username : '';
  document.getElementById('px-password').value = p ? p.password : '';
  document.getElementById('px-tags').value = p ? (p.tags || []).join(',') : '';
  document.getElementById('proxy-modal').classList.remove('hidden');
}

async function submitProxy() {
  const id = document.getElementById('px-id').value;
  const draft = {
    protocol: document.getElementById('px-protocol').value,
    host: document.getElementById('px-host').value.trim(),
    port: parseInt(document.getElementById('px-port').value, 10) || 0,
    username: document.getElementById('px-username').value.trim(),
    password: document.getElementById('px-password').value,
    tags: document.getElementById('px-tags').value.split(',').map(s => s.trim()).filter(Boolean),
  };
  const name = document.getElementById('px-name').value.trim();
  if (name || id) draft.name = name || `${draft.protocol}://${draft.host}:${draft.port}`;
  if (!draft.host || draft.port < 1 || draft.port > 65535) throw new Error('请填写有效的主机与端口（1-65535）');
  if (id) await api('/proxies/' + id, { method: 'PUT', body: draft });
  else await api('/proxies', { method: 'POST', body: draft });
  document.getElementById('proxy-modal').classList.add('hidden');
  toast(id ? '代理已更新' : '代理已添加');
  await refreshProxies();
}

async function importProxies() {
  const text = document.getElementById('pxi-text').value;
  if (!text.trim()) throw new Error('请粘贴至少一行代理');
  const data = await api('/proxies/import', { method: 'POST', body: { text } });
  document.getElementById('proxy-import-modal').classList.add('hidden');
  document.getElementById('pxi-text').value = '';
  toast(data.count ? `已导入 ${data.count} 条代理` : '没有识别出有效代理', !data.count);
  await refreshProxies();
}

async function testProxy(id, btn) {
  const data = await withBusy(btn, '测试中…', () => api(`/proxies/${id}/test`, { method: 'POST', body: {} }));
  const r = data.result || {};
  toast(r.ok ? `可用 · ${r.latencyMs}ms · ${r.country || ''} ${r.ip || ''}` : `不可用：${r.error || '未知错误'}`, !r.ok);
  await refreshProxies();
}

function fillProxyFields(p) {
  document.getElementById('f-proxy_server').value = p ? proxyServerOf(p) : '';
  document.getElementById('f-proxy_username').value = p ? (p.username || '') : '';
  document.getElementById('f-proxy_password').value = p ? (p.password || '') : '';
}

// 代理库「使用」：写入当前环境并立即保存
async function useProxy(id) {
  const p = state.proxies.find(x => x.id === id);
  if (!p) throw new Error('代理不存在');
  if (!state.current) throw new Error('请先在「环境管理」里选中一个环境');
  fillProxyFields(p);
  await saveProfile();
  syncProxyPicker();
  toast(`已把代理「${p.name}」应用到「${state.current.name}」`);
  await refreshProxies();
}

function renderProxyPicker() {
  const sel = document.getElementById('proxy-picker');
  if (!sel) return;
  const keep = sel.value;
  sel.innerHTML = '<option value="">（不使用代理库）</option>';
  for (const p of state.proxies) {
    const o = document.createElement('option');
    o.value = p.id;
    o.textContent = `${p.name} — ${proxyServerOf(p)}${p.lastTest ? (p.lastTest.ok ? ' ✓' : ' ✗') : ''}`;
    sel.appendChild(o);
  }
  sel.value = keep && state.proxies.some(p => p.id === keep) ? keep : '';
  syncProxyPicker();
}

// 根据当前表单里的代理地址，自动选中代理库里对应的条目
function syncProxyPicker() {
  const sel = document.getElementById('proxy-picker');
  const server = (document.getElementById('f-proxy_server') || {}).value || '';
  if (!sel) return;
  const hit = state.proxies.find(p => proxyServerOf(p) === server.trim());
  sel.value = hit ? hit.id : '';
}

// ---------------------------------------------------------------- 扩展
state.extensions = [];

async function loadExtensions() {
  const data = await api('/extensions');
  state.extensions = data.extensions || [];
  return state.extensions;
}

async function refreshExtensions() {
  await loadExtensions();
  const tbody = document.querySelector('#ext-table tbody');
  renderExtPicker();
  if (!state.extensions.length) return setEmptyRow(tbody, 6, '还没有导入扩展。');
  tbody.innerHTML = '';
  for (const ext of state.extensions) {
    const bound = (state.profiles || []).filter(p => (p.extension_ids || []).includes(ext.id));
    const tr = document.createElement('tr');
    tr.dataset.id = ext.id;
    tr.innerHTML = `
      <td>${escapeHtml(ext.name)}</td>
      <td>${escapeHtml(ext.version || '—')}</td>
      <td class="mono">${escapeHtml(ext.id)}</td>
      <td title="${escapeHtml(bound.map(p => p.name).join('、'))}">${bound.length}</td>
      <td class="path" title="${escapeHtml(ext.path)}">${escapeHtml(ext.path)}</td>
      <td class="ops"><button class="btn danger ghost sm" data-act="remove" data-id="${ext.id}">删除</button></td>`;
    tbody.appendChild(tr);
  }
}

async function importExtension() {
  const input = document.getElementById('ext-path');
  const path = input.value.trim();
  if (!path) throw new Error('请填写扩展目录的绝对路径');
  const data = await api('/extensions/import', { method: 'POST', body: { path } });
  input.value = '';
  toast(`已导入扩展「${data.extension.name}」`);
  await refreshExtensions();
}

async function removeExtension(id) {
  const ext = state.extensions.find(x => x.id === id);
  if (!confirm(`删除扩展「${ext ? ext.name : id}」？已绑定的环境会自动解绑。`)) return;
  const data = await api('/extensions/' + id, { method: 'DELETE' });
  toast(data.unbound ? `已删除，并从 ${data.unbound} 个环境解绑` : '已删除');
  await refreshList();
  if (state.currentId) {
    const fresh = (state.profiles || []).find(p => p.id === state.currentId);
    if (fresh && state.current) state.current.extension_ids = fresh.extension_ids || [];
  }
  await refreshExtensions();
}

// 编辑器「扩展与 Cookie」标签里的扩展勾选
function renderExtPicker() {
  const box = document.getElementById('ext-picker');
  if (!box) return;
  if (!state.extensions.length) {
    box.innerHTML = '<span class="hint">还没有导入扩展，去「扩展」视图导入。</span>';
    return;
  }
  const bound = new Set((state.current && state.current.extension_ids) || []);
  box.innerHTML = '';
  for (const ext of state.extensions) {
    const row = document.createElement('label');
    row.className = 'field check';
    row.innerHTML = `<input type="checkbox" data-ext="${ext.id}" ${bound.has(ext.id) ? 'checked' : ''}>
      <span>${escapeHtml(ext.name)} <span class="hint">${escapeHtml(ext.version || '')}</span></span>`;
    box.appendChild(row);
  }
}

async function bindExtensions() {
  if (!state.currentId) return;
  const ids = $$('#ext-picker input[data-ext]').filter(cb => cb.checked).map(cb => cb.dataset.ext);
  const data = await api(`/profiles/${state.currentId}/extensions`, { method: 'POST', body: { extensionIds: ids } });
  state.current.extension_ids = data.profile.extension_ids;
  await refreshList();
  toast(ids.length ? `已绑定 ${ids.length} 个扩展（下次启动生效）` : '已清空扩展绑定');
}

// ---------------------------------------------------------------- Cookie
async function exportCookies() {
  if (!state.currentId) return;
  const data = await api(`/profiles/${state.currentId}/cookies`);
  const cookies = data.cookies || [];
  const payload = {
    schemaVersion: 1, exportedAt: Date.now(),
    profileId: state.currentId, profileName: state.current.name, cookies,
  };
  state.lastCookieExport = payload;
  downloadJson(`cookies-${state.current.name}-${state.currentId}.json`, payload);
  document.getElementById('cookie-status').textContent = `已导出 ${cookies.length} 条 Cookie`;
  toast(`已导出 ${cookies.length} 条 Cookie`);
}

async function importCookiesText(text) {
  if (!state.currentId) return;
  let data;
  try { data = JSON.parse(text); } catch (e) { throw new Error('不是有效的 JSON 文件'); }
  const cookies = Array.isArray(data) ? data : (data && data.cookies);
  if (!Array.isArray(cookies)) throw new Error('JSON 里没有 cookies 数组');
  const res = await api(`/profiles/${state.currentId}/cookies`, { method: 'POST', body: { cookies } });
  document.getElementById('cookie-status').textContent = `已导入 ${res.imported} 条 Cookie（共 ${cookies.length} 条，无效条目已跳过）`;
  toast(`已导入 ${res.imported} 条 Cookie`);
  return res.imported;
}

// ---------------------------------------------------------------- 备份
async function refreshBackups() {
  const data = await api('/backups');
  // 导出用的环境勾选
  const box = document.getElementById('backup-profiles');
  const all = document.getElementById('backup-all').checked;
  const keep = new Set($$('#backup-profiles input[data-pid]').filter(cb => cb.checked).map(cb => cb.dataset.pid));
  box.innerHTML = '';
  for (const p of state.profiles || []) {
    const row = document.createElement('label');
    row.className = 'field check';
    row.innerHTML = `<input type="checkbox" data-pid="${p.id}" ${all || keep.has(p.id) ? 'checked' : ''} ${all ? 'disabled' : ''}>
      <span>${escapeHtml(p.name)}</span>`;
    box.appendChild(row);
  }
  document.getElementById('backup-dir').textContent = data.dir ? `（${data.dir}）` : '';
  const tbody = document.querySelector('#backup-table tbody');
  const list = data.backups || [];
  if (!list.length) return setEmptyRow(tbody, 5, '还没有备份。');
  tbody.innerHTML = '';
  for (const b of list) {
    const names = (b.profiles || []).map(p => p.name).join('、');
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td class="mono" title="${escapeHtml(b.path)}">${escapeHtml(b.name)}${b.valid ? '' : ' <span class="sp-badge sp-bad">无效</span>'}</td>
      <td>${escapeHtml(fmtTime(b.createdAt))}</td>
      <td>${fmtBytes(b.sizeBytes)}</td>
      <td title="${escapeHtml(names)}">${(b.profiles || []).length}</td>
      <td class="ops">
        <button class="btn ghost sm" data-act="import" data-path="${escapeHtml(b.path)}" ${b.valid ? '' : 'disabled'}>导入</button>
        <button class="btn danger ghost sm" data-act="remove" data-name="${escapeHtml(b.name)}">删除</button>
      </td>`;
    tbody.appendChild(tr);
  }
}

async function exportBackup(btn) {
  const all = document.getElementById('backup-all').checked;
  const body = {};
  if (!all) {
    body.profileIds = $$('#backup-profiles input[data-pid]').filter(cb => cb.checked).map(cb => cb.dataset.pid);
    if (!body.profileIds.length) throw new Error('请至少勾选一个环境，或勾选「全部环境」');
  }
  const data = await withBusy(btn, '导出中…', () => api('/backups', { method: 'POST', body }));
  document.getElementById('backup-status').textContent = `已导出到 ${data.path}`;
  toast('备份已导出');
  await refreshBackups();
}

async function importBackup(path, btn) {
  path = (path || '').trim();
  if (!path) throw new Error('请填写备份文件路径');
  const data = await withBusy(btn, '导入中…', () => api('/backups/import', { method: 'POST', body: { path } }));
  const n = (data.created || []).length;
  document.getElementById('backup-status').textContent = `已从 ${path} 导入 ${n} 个环境`;
  toast(`已导入 ${n} 个环境`);
  await refreshList();
  await refreshBackups();
}

async function removeBackup(name) {
  if (!confirm(`删除备份文件 ${name}？`)) return;
  await api('/backups/' + encodeURIComponent(name), { method: 'DELETE' });
  toast('备份已删除');
  await refreshBackups();
}

// ---------------------------------------------------------------- 存储
async function refreshStorage() {
  const data = await api('/storage');
  document.getElementById('storage-summary').textContent =
    `数据目录 ${data.vault} · 总占用 ${fmtBytes(data.totalBytes)} · ${data.profiles.length} 个环境 · 回收站 ${data.trashCount} 项 · 备份 ${data.backupsCount} 个`;
  const tbody = document.querySelector('#storage-table tbody');
  if (!data.profiles.length) return setEmptyRow(tbody, 6, '没有环境。');
  const running = new Set((state.profiles || []).filter(p => p.running).map(p => p.id));
  tbody.innerHTML = '';
  for (const p of data.profiles) {
    const tr = document.createElement('tr');
    tr.dataset.id = p.id;
    tr.innerHTML = `
      <td>${escapeHtml(p.name)}</td>
      <td class="mono">${escapeHtml(p.id)}</td>
      <td>${fmtBytes(p.sizeBytes)}</td>
      <td>${fmtBytes(p.chromeProfileBytes)}</td>
      <td>${running.has(p.id) ? '<span class="sp-badge sp-ok">运行中</span>' : '<span class="sp-badge">未运行</span>'}</td>
      <td class="ops"><button class="btn ghost sm" data-act="clear" data-id="${p.id}">清缓存</button></td>`;
    tbody.appendChild(tr);
  }
}

async function clearCache(pid, btn) {
  const anyRunning = (state.profiles || []).some(p => p.running && (!pid || p.id === pid));
  if (anyRunning && !confirm('有环境正在运行，正在使用的缓存文件可能清不掉。继续？')) return;
  if (!pid && !anyRunning && !confirm('清理全部环境的浏览器缓存（Cache / Code Cache / GPUCache 等，不含 Cookie 与登录状态）？')) return;
  const data = await withBusy(btn, '清理中…', () =>
    api('/storage/clear-cache', { method: 'POST', body: pid ? { profileId: pid } : {} }));
  toast(`已清理 ${fmtBytes(data.removedBytes)}（${data.removedDirs} 个目录）`);
  await refreshStorage();
}

// ---------------------------------------------------------------- 回收站
async function refreshTrash() {
  const data = await api('/trash');
  const items = (data.items || []).slice().sort((a, b) => (b.trashedAt || 0) - (a.trashedAt || 0));
  document.getElementById('trash-status').textContent = `共 ${items.length} 项 · 还原后环境回到「环境管理」列表，浏览器数据保留`;
  const tbody = document.querySelector('#trash-table tbody');
  if (!items.length) return setEmptyRow(tbody, 4, '回收站是空的。');
  tbody.innerHTML = '';
  for (const it of items) {
    const tr = document.createElement('tr');
    tr.dataset.id = it.id;
    tr.innerHTML = `
      <td>${escapeHtml(it.name)}</td>
      <td class="mono">${escapeHtml(it.id)}</td>
      <td>${escapeHtml(fmtTime(it.trashedAt))}</td>
      <td class="ops">
        <button class="btn sm" data-act="restore" data-id="${it.id}">还原</button>
        <button class="btn danger ghost sm" data-act="purge" data-id="${it.id}">彻底删除</button>
      </td>`;
    tbody.appendChild(tr);
  }
}

async function restoreTrash(id) {
  const data = await api(`/trash/${id}/restore`, { method: 'POST', body: {} });
  toast(`已还原「${data.profile.name}」`);
  await refreshList();
  await refreshTrash();
}

async function purgeTrashItem(id) {
  if (!confirm('彻底删除该环境及其浏览器数据？不可恢复。')) return;
  await api('/trash/' + id, { method: 'DELETE' });
  toast('已彻底删除');
  await refreshTrash();
}

async function purgeTrashOlder() {
  const days = parseInt(document.getElementById('trash-days').value, 10);
  if (!Number.isInteger(days) || days < 1) throw new Error('保留天数必须是正整数');
  if (!confirm(`彻底删除回收站里超过 ${days} 天的环境？`)) return;
  const data = await api('/trash/purge', { method: 'POST', body: { retentionDays: days } });
  toast(`已清理 ${data.purged} 项`);
  await refreshTrash();
}

// ---------------------------------------------------------------- 事件绑定
function bindProductFeatures() {
  const fail = (e) => toast(e.message, true);
  // fn 收到按钮元素本身（异步回调里 event.currentTarget 已经是 null）
  const on = (id, fn) => {
    const el = document.getElementById(id);
    el.onclick = () => Promise.resolve().then(() => fn(el)).catch(fail);
  };
  const closeOnBackdrop = (modal) => { modal.onclick = (e) => { if (e.target === modal) modal.classList.add('hidden'); }; };

  // 代理库
  const pm = document.getElementById('proxy-modal');
  const pim = document.getElementById('proxy-import-modal');
  closeOnBackdrop(pm); closeOnBackdrop(pim);
  on('btn-proxy-new', () => openProxyModal(null));
  on('btn-proxy-import', () => pim.classList.remove('hidden'));
  on('btn-proxy-refresh', refreshProxies);
  on('px-submit', submitProxy);
  on('px-cancel', () => pm.classList.add('hidden'));
  on('pxi-submit', importProxies);
  on('pxi-cancel', () => pim.classList.add('hidden'));
  document.getElementById('proxy-table').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    const id = btn.dataset.id;
    const act = btn.dataset.act;
    Promise.resolve().then(async () => {
      if (act === 'test') return testProxy(id, btn);
      if (act === 'use') return useProxy(id);
      if (act === 'edit') return openProxyModal(state.proxies.find(p => p.id === id));
      if (act === 'remove') {
        if (!confirm('删除该代理？已填入环境的代理地址不受影响。')) return;
        await api('/proxies/' + id, { method: 'DELETE' });
        toast('代理已删除');
        return refreshProxies();
      }
    }).catch(fail);
  });

  // 编辑器：代理选择器
  on('btn-proxy-pick', () => {
    const id = document.getElementById('proxy-picker').value;
    const p = state.proxies.find(x => x.id === id);
    if (!p) throw new Error('请先在下拉框里选择一条代理');
    fillProxyFields(p);
    state.dirty = true;
    toast(`已填入「${p.name}」，点「保存」生效`);
  });
  on('btn-proxy-clear', () => {
    fillProxyFields(null);
    syncProxyPicker();
    state.dirty = true;
    toast('已清空代理，点「保存」生效');
  });
  document.getElementById('f-proxy_server').addEventListener('input', syncProxyPicker);

  // 编辑器：扩展与 Cookie
  on('btn-ext-bind', bindExtensions);
  on('btn-cookie-export', exportCookies);
  const fileInput = document.getElementById('cookie-file');
  on('btn-cookie-import', () => { fileInput.value = ''; fileInput.click(); });
  fileInput.onchange = () => {
    const f = fileInput.files && fileInput.files[0];
    if (!f) return;
    f.text().then(importCookiesText).catch(fail);
  };

  // 扩展视图
  on('btn-ext-refresh', refreshExtensions);
  on('btn-ext-import', importExtension);
  document.getElementById('ext-table').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-act="remove"]');
    if (btn) removeExtension(btn.dataset.id).catch(fail);
  });

  // 备份视图
  on('btn-backup-refresh', refreshBackups);
  on('btn-backup-export', (btn) => exportBackup(btn));
  on('btn-backup-import', (btn) => importBackup(document.getElementById('backup-path').value, btn));
  document.getElementById('backup-all').onchange = () => refreshBackups().catch(fail);
  document.getElementById('backup-table').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    if (btn.dataset.act === 'import') importBackup(btn.dataset.path, btn).catch(fail);
    if (btn.dataset.act === 'remove') removeBackup(btn.dataset.name).catch(fail);
  });

  // 存储视图
  on('btn-storage-refresh', () => refreshStorage());
  on('btn-storage-clear-all', (btn) => clearCache(null, btn));
  document.getElementById('storage-table').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-act="clear"]');
    if (btn) clearCache(btn.dataset.id, btn).catch(fail);
  });

  // 回收站视图
  on('btn-trash-refresh', refreshTrash);
  on('btn-trash-purge', purgeTrashOlder);
  document.getElementById('trash-table').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    if (btn.dataset.act === 'restore') restoreTrash(btn.dataset.id).catch(fail);
    if (btn.dataset.act === 'purge') purgeTrashItem(btn.dataset.id).catch(fail);
  });
}

// ================================================================ P1 视图：窗口同步 / 内核管理 / 诊断

// ---------------------------------------------------------------- 窗口同步
function wsSelectedIds() {
  const checked = $$('#ws-table tbody input[data-ws-id]:checked').map(cb => cb.dataset.wsId);
  return checked.length ? checked : undefined;
}

async function refreshWindowSync() {
  const data = await api('/window-sync/status');
  const running = data.running || [];
  const bar = document.getElementById('ws-status');
  const area = data.screen || {};
  bar.classList.toggle('running', !!data.active);
  const parts = [
    data.active ? `同步中（主控：${profileName(data.masterId)} · 从窗口 ${(data.slaveIds || []).length} 个${data.syncUrl ? ' · URL' : ''}${data.syncInput ? ' · 键鼠群控' : ''}）` : '主从实时同步：未启动',
    `运行中环境 ${running.length} 个`,
    data.active && data.syncInput ? `已转发键鼠事件 ${data.inputEvents || 0} 条` : '',
    area.width ? `可用工作区 ${area.width}x${area.height}` : '',
    data.lastSyncedUrl ? `最近同步：${data.lastSyncedUrl}` : '',
  ].filter(Boolean);
  bar.textContent = parts.join(' · ');

  const startBtn = document.getElementById('btn-ws-start');
  const stopBtn = document.getElementById('btn-ws-stop');
  if (startBtn) startBtn.disabled = !running.length || !!data.active;
  if (stopBtn) stopBtn.disabled = !data.active;

  const sel = document.getElementById('ws-master');
  const keepMaster = sel.value || data.masterId || '';
  sel.innerHTML = '';
  if (!running.length) {
    sel.innerHTML = '<option value="">（暂无运行中的环境）</option>';
  } else {
    for (const r of running) {
      const o = document.createElement('option');
      o.value = r.id;
      o.textContent = `${r.name}（PID ${r.pid || '—'}）`;
      sel.appendChild(o);
    }
    sel.value = running.some(r => r.id === keepMaster) ? keepMaster : running[0].id;
  }

  const tbody = document.querySelector('#ws-table tbody');
  if (!running.length) return setEmptyRow(tbody, 6, '当前没有运行中的环境，先在「环境管理」启动 1 个或多个环境。');
  const prevChecked = new Set($$('#ws-table tbody input[data-ws-id]:checked').map(cb => cb.dataset.wsId));
  tbody.innerHTML = '';
  for (const r of running) {
    const b = r.bounds;
    const bText = b ? `${b.width}x${b.height} @ (${b.left}, ${b.top})${b.windowState && b.windowState !== 'normal' ? ' · ' + b.windowState : ''}` : '—';
    const isMaster = data.active && data.masterId === r.id;
    const tr = document.createElement('tr');
    tr.dataset.id = r.id;
    tr.innerHTML = `
      <td><input type="checkbox" data-ws-id="${r.id}" ${prevChecked.has(r.id) ? 'checked' : ''}></td>
      <td>${escapeHtml(r.name)}${isMaster ? ' <span class="sp-badge sp-ok">主控</span>' : ''}</td>
      <td class="mono">${r.pid || '—'}</td>
      <td class="mono">${r.debugPort || '—'}</td>
      <td class="mono">${escapeHtml(bText)}</td>
      <td class="path" title="${escapeHtml(r.url || '')}">${escapeHtml(r.url || '—')}</td>`;
    tbody.appendChild(tr);
  }
}

async function wsAction(endpoint, body, okMsg) {
  const data = await api('/window-sync/' + endpoint, { method: 'POST', body: body || {} });
  toast(typeof okMsg === 'function' ? okMsg(data) : okMsg);
  await refreshWindowSync();
  return data;
}

// ---------------------------------------------------------------- 内核管理
async function refreshKernels(refresh = false) {
  const data = await api('/kernels' + (refresh ? '?refresh=1' : ''));
  const list = data.kernels || [];
  const bar = document.getElementById('kernel-status');
  const active = list.find(k => k.active);
  bar.textContent = [
    `当前内核：${active ? `${active.label} (${active.version || '未知版本'})` : (data.activePath || '未知')}`,
    `内核目录：${data.kernelsDir || ''}`,
    `共发现 ${list.length} 个`,
    data.previousPath ? '支持回滚到上一内核' : '',
  ].filter(Boolean).join(' · ');
  document.getElementById('btn-kernel-rollback').disabled = !data.previousPath;

  const tbody = document.querySelector('#kernel-table tbody');
  if (!list.length) return setEmptyRow(tbody, 7, '未发现可用内核。');
  tbody.innerHTML = '';
  for (const k of list) {
    const tr = document.createElement('tr');
    tr.dataset.id = k.id;
    const typeBadge = k.native
      ? '<span class="sp-badge sp-ok">原生指纹</span>'
      : '<span class="sp-badge sp-warn">系统/CDP回退</span>';
    const sw = (k.switches || []).length
      ? `${k.switches.length} 项`
      : '0';
    tr.innerHTML = `
      <td>${escapeHtml(k.label)}${k.active ? ' <span class="sp-badge sp-ok">当前</span>' : ''}</td>
      <td class="mono">${escapeHtml(k.version || '—')}</td>
      <td>${typeBadge}</td>
      <td title="${escapeHtml((k.switches || []).join(', '))}">${sw}</td>
      <td class="mono">${fmtBytes(k.sizeBytes)}</td>
      <td class="path" title="${escapeHtml(k.path)}">${escapeHtml(k.path)}</td>
      <td class="ops">
        <button type="button" class="btn sm" data-act="select" data-id="${k.id}" ${k.active ? 'disabled' : ''}>切换</button>
        <button type="button" class="btn ghost sm" data-act="verify" data-id="${k.id}">校验</button>
        <button type="button" class="btn danger ghost sm" data-act="remove" data-id="${k.id}" ${k.active || k.source !== 'local' ? 'disabled' : ''}>删除</button>
      </td>`;
    tbody.appendChild(tr);
  }
}

async function kernelVerify(id, btn) {
  const data = await withBusy(btn, '校验中…', () => api('/kernels/verify', { method: 'POST', body: { id } }));
  const r = data.result || {};
  const out = document.getElementById('kernel-verify-out');
  out.classList.remove('hidden');
  out.textContent = JSON.stringify(r, null, 2);
  toast(`SHA-256 已计算：${(r.sha256 || '').slice(0, 12)}…`);
}

async function kernelInstall(btn) {
  const path = document.getElementById('kernel-install-path').value.trim();
  const name = document.getElementById('kernel-install-name').value.trim();
  const expectedSha256 = document.getElementById('kernel-install-sha').value.trim();
  if (!path) throw new Error('请填写内核 .zip 或目录路径');
  const body = { path };
  if (name) body.name = name;
  if (expectedSha256) body.expectedSha256 = expectedSha256;
  const data = await withBusy(btn, '安装中…', () => api('/kernels/install', { method: 'POST', body }));
  document.getElementById('kernel-install-path').value = '';
  document.getElementById('kernel-install-name').value = '';
  document.getElementById('kernel-install-sha').value = '';
  toast(`已安装内核「${data.kernel.label}」`);
  await refreshKernels(true);
}

// ---------------------------------------------------------------- 诊断
function diagBadge(st) {
  const map = { ok: ['sp-ok', '正常'], warn: ['sp-warn', '警告'], error: ['sp-bad', '异常'] };
  const [cls, text] = map[st] || ['', st || '未知'];
  return `<span class="sp-badge ${cls}">${text}</span>`;
}

async function refreshDiagnostics() {
  const data = await api('/diagnostics');
  const sh = data.storage || {};
  const seh = data.sessions || {};
  const ch = data.crashes || {};
  const bar = document.getElementById('diag-status');
  const labelMap = { ok: '健康', warn: '存在警告', error: '存在异常' };
  bar.classList.toggle('running', data.overallStatus === 'ok');
  bar.textContent = [
    `总体状态：${labelMap[data.overallStatus] || data.overallStatus}`,
    `内核：${(seh.kernel && seh.kernel.engine) || '未知'} ${(seh.kernel && seh.kernel.version) || ''}`,
    `运行会话 ${seh.runningCount || 0} · 失效 ${seh.deadCount || 0}`,
    `崩溃转储 ${ch.totalCrashes || 0} · 近期错误 ${ch.totalErrors || 0}`,
    `检测时间：${fmtTime(data.checkedAt)}`,
  ].join(' · ');

  const grid = document.getElementById('diag-checks');
  grid.innerHTML = '';
  for (const c of sh.checks || []) {
    const div = document.createElement('div');
    div.className = `diag-item ${c.status || ''}`;
    div.innerHTML = `<div class="diag-head"><span>${escapeHtml(c.label)}</span>${diagBadge(c.status)}</div>
      <div class="diag-detail">${escapeHtml(c.detail || '')}</div>`;
    grid.appendChild(div);
  }

  const stbody = document.querySelector('#diag-sessions-table tbody');
  const sessions = seh.sessions || [];
  if (!sessions.length) setEmptyRow(stbody, 6, '当前没有活跃或待清理的会话记录。');
  else {
    stbody.innerHTML = '';
    for (const s of sessions) {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td>${escapeHtml(s.name)}</td>
        <td class="mono">${s.pid || '—'}</td>
        <td class="mono">${s.debugPort || '—'}</td>
        <td>${s.alive ? '<span class="sp-badge sp-ok">存活</span>' : '<span class="sp-badge sp-bad">已退出</span>'}</td>
        <td>${s.devtoolsOk ? '<span class="sp-badge sp-ok">可达</span>' : '<span class="sp-badge sp-warn">不可达</span>'}</td>
        <td>${diagBadge(s.healthy ? 'ok' : (s.alive ? 'warn' : 'error'))}</td>`;
      stbody.appendChild(tr);
    }
  }

  const ctbody = document.querySelector('#diag-crashes-table tbody');
  const rows = [
    ...(ch.crashes || []).map(c => ({
      kind: '<span class="sp-badge sp-bad">崩溃转储</span>',
      source: `${c.profileName} (${c.bucket})`,
      time: fmtTime(c.mtime),
      detail: `${c.file} · ${fmtBytes(c.sizeBytes)}`,
    })),
    ...(ch.recentErrors || []).map(e => ({
      kind: '<span class="sp-badge sp-warn">日志错误</span>',
      source: e.source || '',
      time: e.timestamp ? String(e.timestamp) : '—',
      detail: `${e.action ? '[' + e.action + '] ' : ''}${e.message || ''}`,
    })),
  ];
  if (!rows.length) setEmptyRow(ctbody, 4, '没有发现崩溃转储或近期错误日志。');
  else {
    ctbody.innerHTML = '';
    for (const r of rows) {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td>${r.kind}</td>
        <td>${escapeHtml(r.source)}</td>
        <td class="mono">${escapeHtml(r.time)}</td>
        <td class="path" title="${escapeHtml(r.detail)}">${escapeHtml(r.detail)}</td>`;
      ctbody.appendChild(tr);
    }
  }
}

// ---------------------------------------------------------------- 桌面原生文件/目录选择对接
function enableDesktopPickers() {
  if (!(window.pywebview && window.pywebview.api)) return;
  $$('.desktop-only').forEach(el => el.classList.remove('hidden'));
}

function bindP1Features() {
  const fail = (e) => toast(e.message, true);
  const on = (id, fn) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.onclick = () => Promise.resolve().then(() => fn(el)).catch(fail);
  };

  // 窗口同步
  on('btn-ws-refresh', refreshWindowSync);
  document.getElementById('ws-check-all').onchange = (e) => {
    $$('#ws-table tbody input[data-ws-id]').forEach(cb => { cb.checked = e.target.checked; });
  };
  on('btn-ws-tile', () => {
    const cols = parseInt(document.getElementById('ws-cols').value, 10) || 0;
    return wsAction('tile', { profileIds: wsSelectedIds(), cols: cols || null }, r => `已平铺 ${r.count} 个窗口`);
  });
  on('btn-ws-uniform', () => wsAction('uniform-size', {
    profileIds: wsSelectedIds(),
    width: parseInt(document.getElementById('ws-width').value, 10) || 1280,
    height: parseInt(document.getElementById('ws-height').value, 10) || 800,
    cascade: document.getElementById('ws-cascade').checked,
  }, r => `已统一 ${r.count} 个窗口尺寸`));
  on('btn-ws-front', () => wsAction('bring-to-front', { profileIds: wsSelectedIds() }, r => `已置前 ${r.count} 个窗口`));
  on('btn-ws-close-tabs', () => wsAction('close-tabs', { profileIds: wsSelectedIds(), keepFirst: true }, r => `已关闭 ${r.closed} 个多余标签页`));
  on('btn-ws-visit', () => {
    const url = document.getElementById('ws-url').value.trim();
    if (!url) throw new Error('请输入要打开的 URL');
    return wsAction('visit', { url, profileIds: wsSelectedIds() }, r => `已在 ${r.count} 个环境打开 ${r.url}`);
  });
  on('btn-ws-same-tabs', () => {
    const masterId = document.getElementById('ws-master').value;
    if (!masterId) throw new Error('请先选择主控环境');
    return wsAction('same-tabs', { masterId, slaveIds: wsSelectedIds() }, r => `已同步标签页到 ${r.count} 个环境`);
  });
  on('btn-ws-start', () => {
    const masterId = document.getElementById('ws-master').value;
    if (!masterId) throw new Error('请先选择主控环境');
    const syncUrl = document.getElementById('ws-sync-url').checked;
    const syncInput = document.getElementById('ws-sync-input').checked;
    return wsAction('start', { masterId, slaveIds: wsSelectedIds(), syncUrl, syncInput }, '已启动主从实时同步');
  });
  on('btn-ws-stop', () => wsAction('stop', {}, '已停止同步'));

  // 内核管理
  on('btn-kernel-refresh', () => refreshKernels(true));
  on('btn-kernel-rollback', async () => {
    await api('/kernels/rollback', { method: 'POST', body: {} });
    toast('已回滚到上一内核（新启动的环境生效）');
    await health();
    await refreshKernels(false);
  });
  on('btn-kernel-install', (btn) => kernelInstall(btn));
  document.getElementById('kernel-table').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    const id = btn.dataset.id;
    const act = btn.dataset.act;
    Promise.resolve().then(async () => {
      if (act === 'select') {
        await api('/kernels/select', { method: 'POST', body: { id } });
        toast('已切换默认内核（新启动的环境生效）');
        await health();
        return refreshKernels(false);
      }
      if (act === 'verify') return kernelVerify(id, btn);
      if (act === 'remove') {
        if (!confirm('删除该本地内核目录？此操作不可恢复。')) return;
        await api('/kernels/' + id, { method: 'DELETE' });
        toast('内核已删除');
        return refreshKernels(true);
      }
    }).catch(fail);
  });

  // 诊断
  on('btn-diag-refresh', refreshDiagnostics);
  on('btn-diag-cleanup', async () => {
    const res = await api('/diagnostics/cleanup-sessions', { method: 'POST', body: {} });
    toast(`已清理 ${res.cleaned} 个失效会话`);
    await health();
    await refreshDiagnostics();
  });

  // 桌面原生文件/目录选择按钮（仅 pywebview 环境中显示）
  on('btn-ext-browse', async () => {
    const p = await window.pywebview.api.pick_folder('选择已解压的扩展目录');
    if (p) document.getElementById('ext-path').value = p;
  });
  on('btn-backup-browse', async () => {
    const p = await window.pywebview.api.pick_file('选择备份 zip 文件', 'zip');
    if (p) document.getElementById('backup-path').value = p;
  });
  on('btn-kernel-browse-zip', async () => {
    const p = await window.pywebview.api.pick_file('选择内核 zip 压缩包', 'zip');
    if (p) document.getElementById('kernel-install-path').value = p;
  });
  on('btn-kernel-browse-dir', async () => {
    const p = await window.pywebview.api.pick_folder('选择已解压的内核目录');
    if (p) document.getElementById('kernel-install-path').value = p;
  });

  window.addEventListener('pywebviewready', enableDesktopPickers);
  enableDesktopPickers();
}

// ================================================================ 硬件画像 / 字体审计 / MCP 会话 / i18n
let _i18nDict = {};
function t(key, fallback) {
  return (_i18nDict && _i18nDict[key]) || fallback || key;
}

function applyI18n(lang) {
  document.documentElement.lang = lang;
  $$('[data-i18n]').forEach(el => {
    const k = el.dataset.i18n;
    if (_i18nDict && _i18nDict[k]) el.textContent = _i18nDict[k];
  });
  const search = document.getElementById('profile-search');
  if (search && _i18nDict['side.search']) search.placeholder = _i18nDict['side.search'];
}

async function loadLocale(lang) {
  const target = (lang === 'en-US') ? 'en-US' : 'zh-CN';
  const res = await fetch(`/locales/${target}.json`);
  if (res.ok) _i18nDict = await res.json();
  const sel = document.getElementById('lang-switch');
  if (sel) sel.value = target;
  applyI18n(target);
}

async function loadHardwareProfiles() {
  const sel = document.getElementById('hw-profile-picker');
  if (!sel) return;
  try {
    const data = await api('/hardware-profiles');
    sel.innerHTML = '<option value="">（请选择硬件画像模板）</option>';
    for (const p of data.profiles || []) {
      const o = document.createElement('option');
      o.value = p.id;
      o.textContent = `${p.label} [${p.gpu_bucket}]`;
      sel.appendChild(o);
    }
  } catch (e) { /* ignore */ }
}

function bindParityFeatures() {
  const fail = (e) => toast(e.message, true);
  const on = (id, fn) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.onclick = () => Promise.resolve().then(() => fn(el)).catch(fail);
  };

  // 语言切换
  const langSel = document.getElementById('lang-switch');
  if (langSel) {
    langSel.onchange = async () => {
      try {
        const lang = langSel.value;
        await api('/ui-language', { method: 'POST', body: { language: lang } });
        await loadLocale(lang);
        toast(lang === 'en-US' ? 'Switched to English' : '已切换为中文');
      } catch (e) { fail(e); }
    };
  }

  // 硬件画像模板应用
  on('btn-hw-apply', async () => {
    if (!state.currentId) throw new Error('请先选择一个环境');
    const hwId = document.getElementById('hw-profile-picker').value;
    if (!hwId) throw new Error('请先选择一个硬件画像模板');
    const data = await api(`/profiles/${state.currentId}/apply-hardware-profile`, {
      method: 'POST',
      body: { hardwareProfileId: hwId },
    });
    state.current = data.profile;
    loadForm();
    renderExtPicker();
    syncProxyPicker();
    await refreshList();
    toast(`已应用硬件画像模板：${data.template.label}`);
  });

  // 字体一致性校验
  on('btn-font-audit', async () => {
    if (!state.currentId) throw new Error('请先选择一个环境');
    const data = await api(`/profiles/${state.currentId}/font-audit`);
    document.getElementById('probe-out').textContent = JSON.stringify(data.audit, null, 2);
    toast(data.audit.consistent ? `字体一致（评分 ${data.audit.score}）` : `存在跨平台字体提示（评分 ${data.audit.score}）`, !data.audit.consistent);
  });

  // MCP 会话创建与结束
  on('btn-mcp-session-start', async () => {
    const input = document.getElementById('mcp-session-name');
    const name = input.value.trim();
    const pids = state.currentId ? [state.currentId] : [];
    await api('/mcp/sessions/start', { method: 'POST', body: { name, profileIds: pids } });
    input.value = '';
    toast('已创建 MCP 会话');
    await refreshMcpSessions();
  });
  const mcpTbl = document.getElementById('mcp-sessions-table');
  if (mcpTbl) {
    mcpTbl.addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-act="mcp-session-stop"]');
      if (!btn) return;
      api(`/mcp/sessions/${btn.dataset.id}/stop`, { method: 'POST', body: {} })
        .then(() => { toast('会话已结束'); return refreshMcpSessions(); })
        .catch(fail);
    });
  }

  // 桌面打开数据目录
  const openData = () => {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.open_data_dir) {
      window.pywebview.api.open_data_dir();
    }
  };
  on('btn-top-open-data', openData);
  on('btn-storage-open-dir', openData);
}

let _appBooted = false;
let _authInfo = null;

function showAuthModal(info) {
  if (info) _authInfo = info;
  const modal = document.getElementById('auth-modal');
  if (!modal) return;
  const tokWrap = document.getElementById('auth-token-wrap');
  const passWrap = document.getElementById('auth-pass-wrap');
  const errEl = document.getElementById('auth-error');
  if (errEl) { errEl.textContent = ''; errEl.classList.add('hidden'); }
  if (_authInfo) {
    if (tokWrap) tokWrap.classList.toggle('hidden', !_authInfo.hasToken);
    if (passWrap) passWrap.classList.toggle('hidden', !_authInfo.hasPassword);
    const userIn = document.getElementById('auth-user-input');
    if (userIn && _authInfo.usernameHint) userIn.value = _authInfo.usernameHint;
  } else {
    if (tokWrap) tokWrap.classList.remove('hidden');
    if (passWrap) passWrap.classList.remove('hidden');
  }
  modal.classList.remove('hidden');
}

function hideAuthModal() {
  const modal = document.getElementById('auth-modal');
  if (modal) modal.classList.add('hidden');
  const errEl = document.getElementById('auth-error');
  if (errEl) { errEl.textContent = ''; errEl.classList.add('hidden'); }
}

function bindAuth() {
  const form = document.getElementById('auth-form');
  if (form) {
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const errEl = document.getElementById('auth-error');
      const token = (document.getElementById('auth-token-input')?.value || '').trim();
      const username = (document.getElementById('auth-user-input')?.value || '').trim();
      const password = document.getElementById('auth-pass-input')?.value || '';
      try {
        const res = await api('/auth/login', { method: 'POST', body: { token, username, password } });
        _authInfo = res;
        hideAuthModal();
        const logoutBtn = document.getElementById('btn-top-logout');
        if (logoutBtn) logoutBtn.classList.toggle('hidden', !res.enabled);
        const tokIn = document.getElementById('auth-token-input');
        const passIn = document.getElementById('auth-pass-input');
        if (tokIn) tokIn.value = '';
        if (passIn) passIn.value = '';
        if (!_appBooted) await bootAppData();
        else await health();
        toast('验证成功');
      } catch (err) {
        if (errEl) {
          errEl.textContent = err.message || '验证失败';
          errEl.classList.remove('hidden');
        }
      }
    });
  }
  const logoutBtn = document.getElementById('btn-top-logout');
  if (logoutBtn) {
    logoutBtn.addEventListener('click', async () => {
      try { await api('/auth/logout', { method: 'POST', body: {} }); } catch (e) { /* ignore */ }
      logoutBtn.classList.add('hidden');
      showAuthModal();
      await health();
    });
  }
}

async function bootAppData() {
  _appBooted = true;
  await health();
  try {
    const ls = await api('/ui-language');
    await loadLocale(ls.language || 'zh-CN');
  } catch (e) { /* keep default zh-CN */ }
  await Promise.all([loadProxies(), loadExtensions(), loadHardwareProfiles()]).catch(() => {});
  try {
    const data = await api('/profiles');
    state.profiles = data.profiles;
    await refreshList();
    if (state.profiles.length) await selectProfile(state.profiles[0].id);
  } catch (e) { toast(e.message, true); }
}

(async function init() {
  bind();
  bindPaidFeatures();
  bindProductFeatures();
  bindP1Features();
  bindParityFeatures();
  bindAuth();
  try {
    const authSt = await api('/auth/status');
    _authInfo = authSt;
    const logoutBtn = document.getElementById('btn-top-logout');
    if (logoutBtn) logoutBtn.classList.toggle('hidden', !(authSt.enabled && authSt.authenticated));
    if (authSt.enabled && !authSt.authenticated) {
      await health();
      showAuthModal(authSt);
      setInterval(health, 15000);
      return;
    }
  } catch (e) { /* 旧服务无此接口时忽略 */ }
  await bootAppData();
  setInterval(health, 15000);
})();
