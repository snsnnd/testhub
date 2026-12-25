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

function _runMatchesEnvFilter(run, envName) {
  if (!envName || envName === 'all') return true;
  const runEnv = String(run?.manifest?.env || '').trim();
  if (runEnv) {
    return runEnv === envName || _runScopeLabelSafe(run) === envName;
  }
  // 兼容旧记录：如果项目里所有历史运行都没记录 manifest.env，则不在切换默认环境时全部隐藏
  const hasAnyTagged = (ST.reports || []).some(r => String(r?.manifest?.env || '').trim());
  return !hasAnyTagged;
}

function _runScopeLabelSafe(r) {
  return (typeof _runScopeLabel === 'function') ? _runScopeLabel(r) : String(r?.manifest?.env || '默认环境');
}

function syncEnvFiltersFromTopbar() {
  const env = ST.curEnv || '';
  if (!env) {
    ST.overviewEnv = 'all';
  } else {
    const allRuns = Array.isArray(ST.reports) ? ST.reports : [];
    const hasAnyTagged = allRuns.some(r => String(r?.manifest?.env || '').trim());
    if (!hasAnyTagged) {
      ST.overviewEnv = 'all';
    } else {
      const matchedScope = allRuns.map(r => _runScopeLabelSafe(r)).find(sc => sc === env || sc.startsWith(`${env} (`));
      ST.overviewEnv = matchedScope || env;
    }
  }
  if (typeof renderOverview === 'function') renderOverview();
  if (typeof renderReportList === 'function') renderReportList();
  if (typeof renderInterfaceSelect === 'function') renderInterfaceSelect();
  if (typeof renderFlowList === 'function') renderFlowList();
}

function onEnvChange() {
  ST.curEnv = document.getElementById('ctxEnv')?.value || '';
  syncEnvFiltersFromTopbar();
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

function _availableResourcePlugins() {
  const all = Array.isArray(ST.plugins?.resources) ? ST.plugins.resources : [];
  return all.filter(r => r && r.resource_type);
}

function _enabledResourcePlugins() {
  const all = _availableResourcePlugins();
  const en = all.filter(r => r.enabled !== false);
  return en.length ? en : all;
}

function _resourceMetaByType(rtype) {
  return _availableResourcePlugins().find(r => r.resource_type === rtype) || null;
}

function _defaultConfigForResourceType(rtype) {
  const meta = _resourceMetaByType(rtype);
  const props = meta?.config_schema?.properties || {};
  const cfg = { type: rtype };
  for (const [k, spec] of Object.entries(props)) {
    if (spec && spec.default !== undefined && spec.default !== '') {
      cfg[k] = typeof spec.default === 'object' ? JSON.parse(JSON.stringify(spec.default)) : spec.default;
    }
  }
  return cfg;
}

function _resourcesObjToList(obj) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return [];
  return Object.entries(obj).map(([name, cfg]) => {
    const c = (cfg && typeof cfg === 'object' && !Array.isArray(cfg)) ? JSON.parse(JSON.stringify(cfg)) : {};
    return { name, type: String(c.type || ''), config: c };
  });
}

function _resourcesListToObj(list) {
  const out = {};
  const errs = [];
  for (const item of (list || [])) {
    const rname = String(item.name || '').trim();
    if (!rname) { errs.push('资源名不能为空'); continue; }
    if (out[rname]) { errs.push(`资源名重复：${rname}`); continue; }
    const cfg = { ...(item.config || {}) };
    if (item.type) cfg.type = item.type;
    const meta = _resourceMetaByType(cfg.type);
    const props = meta?.config_schema?.properties || {};
    const clean = { type: cfg.type || '' };
    for (const [k, v] of Object.entries(cfg)) {
      if (k === 'type') continue;
      const spec = props[k] || {};
      const stype = String(spec.type || '');
      if (v === '' || v === undefined || v === null) continue;
      if (stype === 'integer') {
        const n = parseInt(v, 10);
        if (Number.isNaN(n)) { errs.push(`${rname}.${k} 必须是整数`); continue; }
        clean[k] = n;
      } else if (stype === 'number') {
        const n = parseFloat(v);
        if (Number.isNaN(n)) { errs.push(`${rname}.${k} 必须是数字`); continue; }
        clean[k] = n;
      } else if (stype === 'boolean') {
        clean[k] = (v === true || v === 'true');
      } else if (stype === 'object' || stype === 'array') {
        if (typeof v === 'string') {
          try { clean[k] = JSON.parse(v); } catch (e) { errs.push(`${rname}.${k} JSON 格式错误`); continue; }
        } else {
          clean[k] = v;
        }
      } else {
        clean[k] = v;
      }
    }
    out[rname] = clean;
  }
  return { resources: out, errors: errs };
}

function _renderResourceCards(d) {
  const list = Array.isArray(d.resList) ? d.resList : [];
  if (!list.length) {
    return '<div class="muted" style="font-size:11.5px;padding:8px 10px;border:1px dashed var(--line);border-radius:6px">暂无资源。点击「+ 添加资源」，选择类型后将自动生成中文参数表单。</div>';
  }
  const enPlugins = _enabledResourcePlugins();
  return list.map((item, idx) => {
    const curType = String(item.type || item.config?.type || '');
    const meta = _resourceMetaByType(curType);
    const props = meta?.config_schema?.properties || {};
    const typeOpts = [];
    const seenTypes = new Set();
    enPlugins.forEach(rp => {
      seenTypes.add(rp.resource_type);
      typeOpts.push(`<option value="${esc(rp.resource_type)}" ${rp.resource_type === curType ? 'selected' : ''}>${esc(rp.display_name || rp.resource_type)} (${esc(rp.resource_type)})</option>`);
    });
    if (curType && !seenTypes.has(curType)) {
      const label = meta ? `${meta.display_name || curType} (${curType} · 未启用)` : `${curType} (未知类型)`;
      typeOpts.unshift(`<option value="${esc(curType)}" selected>${esc(label)}</option>`);
    }
    if (!curType && enPlugins.length) {
      typeOpts.unshift('<option value="" selected>请选择资源类型</option>');
    }
    const cfg = item.config || {};
    const fieldKeys = Array.from(new Set([...Object.keys(props), ...Object.keys(cfg).filter(k => k !== 'type')]));
    const fieldsHtml = fieldKeys.map(k => {
      const spec = props[k] || {};
      const title = spec.title || k;
      const stype = String(spec.type || (typeof cfg[k] === 'boolean' ? 'boolean' : (typeof cfg[k] === 'object' && cfg[k] !== null ? 'object' : 'string')));
      const rawVal = cfg[k];
      const valStr = (rawVal === undefined || rawVal === null) ? '' : (typeof rawVal === 'object' ? JSON.stringify(rawVal) : String(rawVal));
      let inputHtml = '';
      if (Array.isArray(spec.enum) && spec.enum.length) {
        inputHtml = `<select onchange="envResFieldChange(${idx},${q(k)},this.value)">
          <option value="">（默认）</option>
          ${spec.enum.map(ev => `<option value="${esc(String(ev))}" ${valStr === String(ev) ? 'selected' : ''}>${esc(String(ev))}</option>`).join('')}
        </select>`;
      } else if (stype === 'boolean') {
        const bVal = (rawVal === true || rawVal === 'true') ? 'true' : ((rawVal === false || rawVal === 'false') ? 'false' : '');
        inputHtml = `<select onchange="envResFieldChange(${idx},${q(k)},this.value)">
          <option value="" ${bVal === '' ? 'selected' : ''}>（默认${spec.default !== undefined ? ': ' + (spec.default ? '是' : '否') : ''}）</option>
          <option value="true" ${bVal === 'true' ? 'selected' : ''}>是 (true)</option>
          <option value="false" ${bVal === 'false' ? 'selected' : ''}>否 (false)</option>
        </select>`;
      } else if (stype === 'integer' || stype === 'number') {
        inputHtml = `<input type="number" ${stype === 'number' ? 'step="any"' : 'step="1"'} class="mono" value="${esc(valStr)}" placeholder="${spec.default !== undefined ? esc('默认: ' + spec.default) : ''}" oninput="envResFieldChange(${idx},${q(k)},this.value)" />`;
      } else if (stype === 'object' || stype === 'array') {
        inputHtml = `<input type="text" class="mono" value="${esc(valStr)}" placeholder="${stype === 'array' ? 'JSON 数组，如 []' : 'JSON 对象，如 {}'}" oninput="envResFieldChange(${idx},${q(k)},this.value)" />`;
      } else {
        const isSec = SECRET_RE.test(k);
        inputHtml = `<input type="${isSec ? 'password' : 'text'}" class="mono" value="${esc(valStr)}" placeholder="${spec.default !== undefined && spec.default !== '' ? esc('默认: ' + spec.default) : ''}" oninput="envResFieldChange(${idx},${q(k)},this.value)" />`;
      }
      return `<div class="insp-field" style="margin:0"><label style="font-size:10.5px">${esc(title)} <span class="muted mono" style="font-weight:400">${esc(k)}</span></label>${inputHtml}</div>`;
    }).join('');
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:10px;background:#fcfdff;display:flex;flex-direction:column;gap:8px">
      <div class="row" style="gap:8px;align-items:flex-end">
        <div class="insp-field" style="width:130px;margin:0"><label style="font-size:10.5px">资源名</label><input class="mono" value="${esc(item.name)}" placeholder="default" oninput="envResNameChange(${idx},this.value)" /></div>
        <div class="insp-field" style="flex:1;margin:0"><label style="font-size:10.5px">资源类型</label><select onchange="envResTypeChange(${idx},this.value)">${typeOpts.join('')}</select></div>
        <button type="button" class="icon-mini-btn" style="height:30px;width:30px;flex-shrink:0" title="删除此资源" onclick="envResDelete(${idx})">×</button>
      </div>
      ${fieldsHtml ? `<div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px">${fieldsHtml}</div>` : '<div class="muted" style="font-size:11px">该资源类型无需额外连接参数</div>'}
    </div>`;
  }).join('');
}

async function selectEnvForEdit(name) {
  try {
    const detail = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/environments/${encodeURIComponent(name)}?reveal=false`);
    const resources = detail.resources || {};
    ST.envDraft = {
      isNew: false,
      originalName: detail.name,
      name: detail.name,
      description: detail.description || '',
      resources,
      resList: _resourcesObjToList(resources),
      resourcesMode: 'form',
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
  const firstRes = _enabledResourcePlugins()[0];
  const initResources = firstRes ? { default: _defaultConfigForResourceType(firstRes.resource_type) } : {};
  ST.envDraft = {
    isNew: true,
    originalName: '',
    name: '',
    description: '',
    resources: initResources,
    resList: _resourcesObjToList(initResources),
    resourcesMode: 'form',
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
  const mode = d.resourcesMode || 'form';
  const resTxt = d.resourcesRaw !== undefined ? d.resourcesRaw : JSON.stringify(d.resources || {}, null, 2);
  const resSectionHtml = mode === 'json'
    ? `<textarea id="envResourcesInput" class="mono" rows="6" style="width:100%;font-size:11px;padding:6px;border:1px solid var(--line);border-radius:6px;resize:vertical" oninput="envDraftChange('resourcesRaw',this.value)">${esc(resTxt)}</textarea>`
    : `<div style="display:flex;flex-direction:column;gap:8px;max-height:260px;overflow-y:auto">${_renderResourceCards(d)}</div>`;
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
    <div>
      <div class="between" style="margin-bottom:6px">
        <label style="font-size:11px;font-weight:600;color:var(--ink-2)">资源声明 resources（自动按已启用插件生成表单）</label>
        <div class="row" style="gap:6px">
          <button type="button" class="btn btn-sm" onclick="envResAdd()">+ 添加资源</button>
          <button type="button" class="btn btn-sm" onclick="toggleEnvResourcesMode()">${mode === 'json' ? '返回表单视图' : 'JSON 视图'}</button>
        </div>
      </div>
      ${resSectionHtml}
      <div class="help-hint" style="margin-top:5px">资源名需与流程节点 required_resource（默认 default）对应；复杂嵌套字段可切到「JSON 视图」编辑。</div>
    </div>
    <div id="envErr" style="font-size:11.5px;color:#b91c1c"></div>`;
}

function envResAdd() {
  const d = ST.envDraft;
  if (!d) return;
  if (d.resourcesMode === 'json') {
    if (!toggleEnvResourcesMode()) return;
  }
  d.resList = Array.isArray(d.resList) ? d.resList : [];
  const used = new Set(d.resList.map(x => String(x.name || '').trim()));
  let name = used.has('default') ? '' : 'default';
  if (!name) {
    let i = 1;
    while (used.has(`res_${i}`)) i++;
    name = `res_${i}`;
  }
  const firstRes = _enabledResourcePlugins()[0];
  const rtype = firstRes ? firstRes.resource_type : '';
  d.resList.push({ name, type: rtype, config: rtype ? _defaultConfigForResourceType(rtype) : {} });
  renderEnvEditor();
}

function envResDelete(idx) {
  const d = ST.envDraft;
  if (!d || !Array.isArray(d.resList)) return;
  d.resList.splice(idx, 1);
  renderEnvEditor();
}

function envResNameChange(idx, val) {
  const d = ST.envDraft;
  if (!d || !d.resList?.[idx]) return;
  d.resList[idx].name = val;
}

function envResTypeChange(idx, newType) {
  const d = ST.envDraft;
  if (!d || !d.resList?.[idx]) return;
  d.resList[idx].type = newType;
  d.resList[idx].config = newType ? _defaultConfigForResourceType(newType) : {};
  renderEnvEditor();
}

function envResFieldChange(idx, key, val) {
  const d = ST.envDraft;
  if (!d || !d.resList?.[idx]) return;
  d.resList[idx].config = d.resList[idx].config || {};
  d.resList[idx].config[key] = val;
}

function toggleEnvResourcesMode() {
  const d = ST.envDraft;
  const errEl = document.getElementById('envErr');
  if (!d) return false;
  if (errEl) errEl.textContent = '';
  if ((d.resourcesMode || 'form') === 'form') {
    const { resources } = _resourcesListToObj(d.resList || []);
    d.resources = resources;
    d.resourcesRaw = JSON.stringify(resources, null, 2);
    d.resourcesMode = 'json';
    renderEnvEditor();
    return true;
  }
  const raw = (d.resourcesRaw !== undefined ? d.resourcesRaw : '').trim();
  let parsed = {};
  if (raw) {
    try {
      parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('resources 必须是 JSON 对象');
    } catch (e) {
      if (errEl) errEl.textContent = 'JSON 格式错误，无法切回表单视图: ' + e.message;
      return false;
    }
  }
  d.resources = parsed;
  d.resList = _resourcesObjToList(parsed);
  delete d.resourcesRaw;
  d.resourcesMode = 'form';
  renderEnvEditor();
  return true;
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
  if ((d.resourcesMode || 'form') === 'json') {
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
  } else {
    const built = _resourcesListToObj(d.resList || []);
    if (built.errors.length) {
      if (errEl) errEl.textContent = built.errors.join('；');
      return;
    }
    resources = built.resources;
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

