/* ---------- Environments ---------- */
async function loadEnvs() {
  try {
    ST.envs = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/environments`);
  } catch (e) { ST.envs = []; }
}

function renderEnvSelect() {
  const sel = document.getElementById('ctxEnv');
  if (!sel) return;
  const opts = ['<option value="">未使用环境（仅用流程内变量）</option>'];
  ST.envs.forEach(e => {
    const isDefault = e.name === (ST.project?.default_env || '');
    opts.push(`<option value="${esc(e.name)}">${esc(e.name)}${isDefault ? ' · 默认' : ''}</option>`);
  });
  sel.innerHTML = opts.join('');
  sel.value = ST.curEnv || '';
}

function onEnvChange() {
  ST.curEnv = document.getElementById('ctxEnv')?.value || '';
  updateEnvWarn();
  if (ST.curFlow) validateCurrentFlow(true);
}

function envByName(name) { return ST.envs.find(e => e.name === name) || null; }

function updateEnvWarn() {
  const badge = document.getElementById('envWarnBadge');
  if (!badge) return;
  const missing = ST.validation?.missing_vars || [];
  const disabled = ST.validation?.disabled_packs || [];
  if (!missing.length && !disabled.length) {
    badge.style.display = 'none';
    badge.textContent = '';
    return;
  }
  const parts = [];
  if (missing.length) parts.push(`缺变量: ${missing.join(', ')}`);
  if (disabled.length) parts.push(`未启用插件: ${disabled.join(', ')}`);
  badge.textContent = parts.join(' · ');
  badge.title = parts.join('\n');
  badge.style.display = 'inline-flex';
}

function openEnvModal() {
  if (!ST.projectId) { toast('请先选择项目'); return; }
  const bd = document.getElementById('envModalBackdrop');
  if (!bd) return;
  const sub = document.getElementById('envModalSub');
  if (sub) sub.textContent = `${ST.project?.name || ST.projectId} · ${ST.projectId}`;
  bd.classList.add('open');
  renderEnvModalList();
  const target = ST.curEnv || ST.envs[0]?.name || '';
  if (target) selectEnvForEdit(target);
  else startNewEnv();
}

function closeEnvModal() {
  document.getElementById('envModalBackdrop')?.classList.remove('open');
  ST.envDraft = null;
}

function renderEnvModalList() {
  const el = document.getElementById('envModalList');
  if (!el) return;
  const cur = ST.envDraft?.originalName || (ST.envDraft?.isNew ? '__new__' : '');
  el.innerHTML = ST.envs.map(e => {
    const active = cur === e.name;
    const def = e.name === (ST.project?.default_env || '');
    return `<div class="flow-item ${active ? 'active' : ''}" style="padding:7px 9px" onclick="selectEnvForEdit(${q(e.name)})">
      <div class="between"><span class="flow-item-title" style="font-size:11.5px">${esc(e.name)}</span>${def ? '<span class="badge dark" style="font-size:9px;padding:0 5px">默认</span>' : ''}</div>
      <div class="flow-item-sub">${e.var_keys?.length || 0} 变量 · ${Object.keys(e.resources || {}).length} 资源</div>
    </div>`;
  }).join('') || '<div class="muted" style="font-size:11.5px;padding:8px">暂无环境</div>';
  if (ST.envDraft?.isNew) {
    el.insertAdjacentHTML('afterbegin', `<div class="flow-item active" style="padding:7px 9px"><div class="flow-item-title" style="font-size:11.5px">+ 新环境（未保存）</div></div>`);
  }
}

async function selectEnvForEdit(name) {
  try {
    const detail = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/environments/${encodeURIComponent(name)}?reveal=false`);
    ST.envDraft = {
      isNew: false,
      originalName: detail.name,
      name: detail.name,
      description: detail.description || '',
      resources: detail.resources || {},
      vars: Object.entries(detail.vars || {}).map(([k, v]) => ({
        key: k,
        value: v,
        isSecret: SECRET_RE.test(k),
        revealed: !SECRET_RE.test(k),
      })),
      secretKeys: detail.secret_keys || [],
    };
    ST.envRevealed = false;
    renderEnvModalList();
    renderEnvEditor();
  } catch (e) { toast('加载环境失败: ' + e.message); }
}

function startNewEnv() {
  ST.envDraft = {
    isNew: true,
    originalName: '',
    name: '',
    description: '',
    resources: { default: { type: 'http', base_url: 'http://127.0.0.1:8080', timeout: 10.0 } },
    vars: [],
    secretKeys: [],
  };
  ST.envRevealed = false;
  renderEnvModalList();
  renderEnvEditor();
  setTimeout(() => document.getElementById('envNameInput')?.focus(), 30);
}

function renderEnvEditor() {
  const pane = document.getElementById('envEditorPane');
  const delBtn = document.getElementById('btnEnvDelete');
  const d = ST.envDraft;
  if (!pane || !d) return;
  if (delBtn) delBtn.style.display = d.isNew ? 'none' : 'inline-flex';
  const isDef = !d.isNew && d.originalName === (ST.project?.default_env || '');
  const rows = d.vars.map((row, idx) => {
    const secret = SECRET_RE.test(row.key || '');
    const val = row.value;
    const showText = row.revealed || !secret;
    return `<div class="var-row" data-row="${idx}">
      <input type="text" class="mono" placeholder="变量名" value="${esc(row.key)}" oninput="envVarChange(${idx},'key',this.value)" />
      <input type="${showText ? 'text' : 'password'}" class="mono" placeholder="${secret && val === '__KEEP_SECRET__' ? '已保存密钥（保持此占位值不修改）' : '变量值'}" value="${esc(val)}" oninput="envVarChange(${idx},'value',this.value)" />
      <button class="icon-mini-btn" title="${secret ? (row.revealed ? '隐藏' : '显示/修改') : '密钥字段'}" onclick="toggleEnvReveal(${idx})">${secret ? (row.revealed ? '隐' : '显') : '·'}</button>
      <button class="icon-mini-btn" title="删除变量" onclick="envVarDelete(${idx})">×</button>
    </div>`;
  }).join('');
  const resTxt = JSON.stringify(d.resources || {}, null, 2);
  pane.innerHTML = `
    <div class="between">
      <div style="flex:1">
        <div class="insp-field"><label>环境名称 ${d.isNew ? '（英文/数字/点/下划线）' : ''}</label>
          <input id="envNameInput" class="mono" value="${esc(d.name)}" ${d.isNew ? '' : 'disabled'} oninput="envDraftChange('name',this.value)" placeholder="如 staging.local" />
        </div>
      </div>
      <div class="row" style="align-self:flex-end">
        ${d.isNew ? '' : `<button class="btn btn-sm" onclick="setCurrentEnvAsDefault()" ${isDef ? 'disabled' : ''}>${isDef ? '当前默认环境' : '设为默认'}</button>`}
      </div>
    </div>
    <div class="insp-field"><label>说明（可选）</label><input value="${esc(d.description)}" oninput="envDraftChange('description',this.value)" placeholder="环境用途说明" /></div>
    <div>
      <div class="between" style="margin-bottom:5px">
        <label style="font-size:11px;font-weight:600;color:var(--ink-2)">环境变量 vars</label>
        <button class="btn btn-sm" onclick="envVarAdd()">+ 添加变量</button>
      </div>
      <div style="display:flex;flex-direction:column;gap:6px;max-height:168px;overflow-y:auto">
        ${rows || '<div class="muted" style="font-size:11.5px">暂无变量。流程中引用的 {{var}} 会从当前环境读取。</div>'}
      </div>
      <div class="help-hint" style="margin-top:5px">含 password / secret / token / api_key 等字样的变量会自动按密钥隐藏；显示后可直接修改。</div>
    </div>
    <div class="insp-field">
      <label>资源声明 resources（JSON：目标地址、超时、默认请求头等）</label>
      <textarea id="envResourcesInput" class="mono" rows="6" style="width:100%;font-size:11px;padding:6px;border:1px solid var(--line);border-radius:6px;resize:vertical" oninput="envDraftChange('resourcesRaw',this.value)">${esc(d.resourcesRaw ?? resTxt)}</textarea>
      <div class="help-hint">资源名要与流程节点 required_resource/默认 default 对应；常见字段 type=http / base_url / timeout / headers。</div>
    </div>
    <div id="envErr" style="font-size:11.5px;color:#b91c1c"></div>`;
}

function envDraftChange(field, value) {
  if (!ST.envDraft) return;
  if (field === 'resourcesRaw') {
    ST.envDraft.resourcesRaw = value;
    return;
  }
  ST.envDraft[field] = value;
  if (field === 'name' || field === 'description') {
    const el = document.getElementById('envNameInput');
    if (field === 'name' && el) return;
  }
}

function envVarChange(idx, field, value) {
  const d = ST.envDraft;
  if (!d || !d.vars[idx]) return;
  d.vars[idx][field] = value;
  if (field === 'key') d.vars[idx].isSecret = SECRET_RE.test(value);
}

function envVarAdd() {
  if (!ST.envDraft) return;
  ST.envDraft.vars.push({ key: '', value: '', isSecret: false, revealed: true });
  renderEnvEditor();
}

function envVarDelete(idx) {
  if (!ST.envDraft) return;
  ST.envDraft.vars.splice(idx, 1);
  renderEnvEditor();
}

async function toggleEnvReveal(idx) {
  const d = ST.envDraft;
  if (!d || !d.vars[idx]) return;
  const row = d.vars[idx];
  if (!SECRET_RE.test(row.key || '')) { toast('该字段不是密钥字段'); return; }
  if (row.revealed) { row.revealed = false; renderEnvEditor(); return; }
  if (row.value === '__KEEP_SECRET__' && d.originalName) {
    try {
      const full = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/environments/${encodeURIComponent(d.originalName)}?reveal=true`);
      const trueVal = (full.vars || {})[row.key];
      if (trueVal !== undefined) {
        row.value = trueVal;
        d.vars = Object.entries(full.vars || {}).map(([k, v]) => ({
          key: k,
          value: v,
          isSecret: SECRET_RE.test(k),
          revealed: SECRET_RE.test(k),
        }));
        toast('已显示密钥（仅本次页面内存可见）');
      }
    } catch (e) { toast('读取密钥失败: ' + e.message); }
  } else {
    row.revealed = true;
  }
  renderEnvEditor();
}

async function saveEnvFromModal() {
  const d = ST.envDraft;
  const errEl = document.getElementById('envErr');
  if (!d) return;
  if (errEl) errEl.textContent = '';
  const name = (d.name || '').trim();
  if (!name) { if (errEl) errEl.textContent = '请填写环境名称'; return; }
  if (/[\/\\\x00]/.test(name)) { if (errEl) errEl.textContent = '环境名称不能包含斜杠'; return; }
  let resources = {};
  const rawRes = (d.resourcesRaw !== undefined ? d.resourcesRaw : JSON.stringify(d.resources || {}, null, 2)).trim();
  if (rawRes) {
    try {
      resources = JSON.parse(rawRes);
      if (!resources || typeof resources !== 'object' || Array.isArray(resources)) throw new Error('resources 必须是 JSON 对象');
    } catch (e) {
      if (errEl) errEl.textContent = 'resources JSON 格式错误: ' + e.message;
      return;
    }
  }
  const vars = {};
  for (const row of d.vars) {
    const k = (row.key || '').trim();
    if (!k) continue;
    vars[k] = row.value;
  }
  try {
    await api(`/api/projects/${encodeURIComponent(ST.projectId)}/environments/${encodeURIComponent(name)}`, {
      method: 'PUT', headers: jsonHeaders(),
      body: JSON.stringify({ description: d.description || '', resources, vars }),
    });
    await loadEnvs();
    renderEnvSelect();
    if (!d.isNew && d.originalName && d.originalName !== name) {
      try { await api(`/api/projects/${encodeURIComponent(ST.projectId)}/environments/${encodeURIComponent(d.originalName)}`, { method: 'DELETE' }); } catch (e) {}
    }
    if (ST.curEnv === name || !ST.curEnv) { ST.curEnv = ST.curEnv || name; renderEnvSelect(); }
    ST.envDraft = { ...d, isNew: false, originalName: name, resources };
    toast(`环境已保存：${name}`);
    await selectEnvForEdit(name);
    if (ST.curFlow) validateCurrentFlow(true);
  } catch (e) {
    if (errEl) errEl.textContent = e.message;
  }
}

async function setCurrentEnvAsDefault() {
  const d = ST.envDraft;
  if (!d || d.isNew || !d.originalName) return;
  try {
    const payload = { ...ST.project, default_env: d.originalName, enabled_plugins: (ST.plugins.packs || []).filter(p => p.enabled).map(p => p.id) };
    ST.project = await api('/api/projects', { method: 'PUT', headers: jsonHeaders(), body: JSON.stringify(payload) });
    await loadEnvs();
    renderEnvSelect();
    renderEnvEditor();
    toast(`已将 ${d.originalName} 设为项目默认环境`);
  } catch (e) { toast('设置失败: ' + e.message); }
}

async function deleteCurrentEnv() {
  const d = ST.envDraft;
  if (!d || d.isNew) return;
  const name = d.originalName;
  if (!window.confirm(`确认删除环境「${name}」？`)) return;
  try {
    await api(`/api/projects/${encodeURIComponent(ST.projectId)}/environments/${encodeURIComponent(name)}`, { method: 'DELETE' });
    if (ST.project?.default_env === name) {
      try {
        ST.project = await api('/api/projects', {
          method: 'PUT', headers: jsonHeaders(),
          body: JSON.stringify({
            id: ST.projectId, name: ST.project.name, description: ST.project.description || '',
            default_env: '', enabled_plugins: (ST.plugins.packs || []).filter(p => p.enabled).map(p => p.id),
          }),
        });
      } catch (e) {}
    }
    await loadEnvs();
    if (ST.curEnv === name) ST.curEnv = '';
    renderEnvSelect();
    if (ST.curEnv) selectEnvForEdit(ST.curEnv);
    else if (ST.envs.length) selectEnvForEdit(ST.envs[0].name);
    else startNewEnv();
    toast(`已删除环境：${name}`);
  } catch (e) { toast('删除失败: ' + e.message); }
}

