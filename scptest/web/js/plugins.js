/* ---------- Plugins & Project Packs ---------- */
async function reloadPlugins() {
  try {
    ST.plugins = await api(`/api/plugins?project_id=${encodeURIComponent(ST.projectId)}`);
  } catch (e) {
    ST.plugins = { packs: [], steps: [], resources: [], importers: [], listeners: [], load_errors: [] };
  }
  try {
    const meta = await api(`/api/flow/meta?project_id=${encodeURIComponent(ST.projectId)}`);
    if (meta.port_labels) ST.portLabels = { ...ST.portLabels, ...meta.port_labels };
    ST.atoms = meta.atoms || [];
  } catch (e) { ST.atoms = [...(ST.plugins.steps || [])]; }
  updateRailStatus();
  renderPalette();
  renderPluginsView();
}

function allPaletteSteps() {
  const list = (ST.atoms && ST.atoms.length) ? ST.atoms : (ST.plugins.steps || []);
  return list;
}

function pluginByAction(action) {
  return allPaletteSteps().find(s => s.action === action) || (ST.plugins.steps || []).find(s => s.action === action) || null;
}

function updateRailStatus() {
  const el = document.getElementById('railStatusMeta');
  const badge = document.getElementById('railStatusBadge');
  const errN = (ST.plugins.load_errors || []).length;
  if (el) {
    el.textContent = `${(ST.plugins.steps || []).length} 步骤 · ${(ST.plugins.resources || []).length} 资源 · ${(ST.plugins.importers || []).length} 导入器 · ${(ST.plugins.listeners || []).length} 监听器${errN ? ` · ${errN} 异常` : ''}`;
  }
  if (badge) {
    const ok = errN === 0;
    badge.className = `badge ${ok ? 'pass' : 'fail'}`;
    badge.textContent = ok ? '就绪' : '异常';
  }
}

function packComponentCount(pack) {
  const steps = (ST.plugins.steps || []).filter(s => pack.step_prefixes?.some(pref => s.action.startsWith(pref))).length;
  const res = (ST.plugins.resources || []).filter(r => pack.resource_types?.includes(r.resource_type)).length;
  const imp = (ST.plugins.importers || []).filter(im => pack.importer_ids?.includes(im.importer_id)).length;
  const lis = (ST.plugins.listeners || []).filter(lid => pack.listener_ids?.includes(lid)).length;
  return { steps, res, imp, lis, total: steps + res + imp + lis };
}

async function togglePack(packId, checked) {
  const packs = (ST.plugins.packs || []).map(p => ({ ...p, enabled: p.id === packId ? checked : p.enabled }));
  const enabled = packs.filter(p => p.enabled).map(p => p.id);
  try {
    ST.project = await api('/api/projects', {
      method: 'PUT', headers: jsonHeaders(),
      body: JSON.stringify({
        id: ST.projectId, name: ST.project.name, description: ST.project.description || '',
        default_env: ST.project.default_env || '', enabled_plugins: enabled,
      }),
    });
    try { ST.projects = await api('/api/projects'); } catch (e) {}
    renderProjectSelect();
    await reloadPlugins();
    renderPluginsView();
    toast(`插件包 ${packId} 已${checked ? '启用' : '停用'}`);
    if (ST.curFlow) validateCurrentFlow(true);
  } catch (e) { toast('保存插件开关失败: ' + e.message); }
}

function setPluginFilter(packId) {
  ST.pluginFilter = packId || 'all';
  renderPluginsView();
}

function renderPluginsView() {
  const steps = ST.plugins.steps || [];
  const resources = ST.plugins.resources || [];
  const importers = ST.plugins.importers || [];
  const listeners = ST.plugins.listeners || [];
  const packs = ST.plugins.packs || [];
  const projLabel = document.getElementById('pluginProjLabel');
  if (projLabel) projLabel.textContent = ST.project ? `${ST.project.name} (${ST.projectId})` : '—';

  const validFilters = new Set(['all', ...packs.map(p => p.id)]);
  if (!validFilters.has(ST.pluginFilter)) ST.pluginFilter = 'all';

  const fBar = document.getElementById('pluginFilterBar');
  if (fBar) {
    const shortName = (p) => {
      if (p.id === 'control') return '基础控制';
      if (p.id === 'reporters') return '报告';
      return p.name.split(' / ')[0];
    };
    fBar.innerHTML = `<button class="pill-tab ${ST.pluginFilter === 'all' ? 'active' : ''}" data-cat="all" onclick="setPluginFilter('all')">全部</button>`
      + packs.map(p => `<button class="pill-tab ${ST.pluginFilter === p.id ? 'active' : ''}" data-cat="${esc(p.id)}" onclick="setPluginFilter(${q(p.id)})">${esc(shortName(p))}</button>`).join('');
  }

  const packEl = document.getElementById('pluginPackGrid');
  if (packEl) {
    packEl.innerHTML = packs.map(p => {
      const cnt = packComponentCount(p);
      const meta = [cnt.steps && `${cnt.steps} 步骤`, cnt.res && `${cnt.res} 资源`, cnt.imp && `${cnt.imp} 导入器`, cnt.lis && `${cnt.lis} 监听器`].filter(Boolean).join(' · ') || '基础能力';
      const isSel = ST.pluginFilter === p.id;
      return `<div class="pack-card ${p.enabled ? '' : 'off'}" style="cursor:pointer;${isSel ? 'border-color:var(--ink);box-shadow:0 0 0 1px var(--ink)' : ''}" onclick="setPluginFilter(${q(isSel ? 'all' : p.id)})">
        <div class="between" style="align-items:flex-start">
          <div style="min-width:0">
            <div class="plugin-name">${esc(p.name)} ${p.locked ? '<span class="badge" style="font-size:9.5px;padding:0 5px">锁定</span>' : ''}</div>
            <div class="mono muted" style="font-size:10.5px;margin-top:2px">${esc(p.id)}</div>
          </div>
          <label class="switch-toggle" title="${p.locked ? '基础插件包不可关闭' : '启用/停用该插件包'}" onclick="event.stopPropagation()">
            <input type="checkbox" ${p.enabled ? 'checked' : ''} ${p.locked ? 'disabled' : ''} onchange="togglePack(${q(p.id)}, this.checked)" />
            <span class="switch-slider"></span>
          </label>
        </div>
        <div style="font-size:11.5px;color:var(--ink-2);line-height:1.45">${esc(p.description || '')}</div>
        <div class="muted" style="font-size:10.5px">${esc(meta)}</div>
      </div>`;
    }).join('') || '<div class="empty-state">暂无插件包信息</div>';
  }

  const cards = [];
  const f = ST.pluginFilter;
  const activePack = f === 'all' ? null : packs.find(p => p.id === f);
  const matchStep = (s) => !activePack || (activePack.step_prefixes || []).some(pref => String(s.action || '').startsWith(pref));
  const matchRes = (r) => !activePack || (activePack.resource_types || []).includes(r.resource_type);
  const matchImp = (im) => !activePack || (activePack.importer_ids || []).includes(im.importer_id);
  const matchLis = (lid) => !activePack || (activePack.listener_ids || []).includes(lid);

  steps.filter(matchStep).forEach(s => {
    const props = Object.entries(s.params_schema?.properties || {});
    cards.push(`<div class="plugin-card ${s.enabled === false ? 'disabled' : ''}" onclick="openPluginDrawer('step', ${q(s.action)})">
      <div class="plugin-card-head">
        <div class="plugin-name"><span class="dot" style="background:${s.color || '#18181b'}"></span>${esc(s.label || s.action)}</div>
        <span class="badge">${esc(s.group || '步骤')}</span>
      </div>
      <div class="mono muted" style="font-size:11px">${esc(s.action)}</div>
      <div style="font-size:11.5px;color:var(--ink-2);line-height:1.45">${esc(s.description || '')}</div>
      <div class="plugin-schema-list">${props.slice(0, 6).map(([k]) => `<span class="param-pill">${esc(k)}</span>`).join('') || '<span class="muted" style="font-size:11px">无参数</span>'}${props.length > 6 ? `<span class="param-pill">+${props.length - 6}</span>` : ''}</div>
      ${s.enabled === false ? '<span class="badge warn" style="align-self:flex-start">当前项目未启用</span>' : ''}
    </div>`);
  });
  resources.filter(matchRes).forEach(r => {
    cards.push(`<div class="plugin-card ${r.enabled === false ? 'disabled' : ''}" onclick="openPluginDrawer('resource', ${q(r.resource_type)})">
      <div class="plugin-card-head"><div class="plugin-name">${esc(r.display_name || r.resource_type)}</div><span class="badge info">资源驱动</span></div>
      <div class="mono muted" style="font-size:11px">${esc(r.resource_type)}${r.exclusive ? ' · exclusive' : ''}</div>
      <div style="font-size:11.5px;color:var(--ink-2);line-height:1.45">${esc(r.description || '')}</div>
      ${r.enabled === false ? '<span class="badge warn" style="align-self:flex-start">当前项目未启用</span>' : ''}
    </div>`);
  });
  importers.filter(matchImp).forEach(im => cards.push(`<div class="plugin-card ${im.enabled === false ? 'disabled' : ''}" onclick="openPluginDrawer('importer', ${q(im.importer_id)})">
    <div class="plugin-card-head"><div class="plugin-name">${esc(im.display_name || im.importer_id)}</div><span class="badge warn">导入器</span></div>
    <div class="mono muted" style="font-size:11px">${esc(im.importer_id)} · ${esc((im.extensions || []).join(' '))}</div>
    ${im.enabled === false ? '<span class="badge warn" style="align-self:flex-start">当前项目未启用</span>' : ''}
  </div>`));
  listeners.filter(matchLis).forEach(lid => {
    const pack = packs.find(p => (p.listener_ids || []).includes(lid));
    const disabled = pack ? !pack.enabled : false;
    cards.push(`<div class="plugin-card ${disabled ? 'disabled' : ''}" onclick="openPluginDrawer('listener', ${q(lid)})">
      <div class="plugin-card-head"><div class="plugin-name">${esc(lid)}</div><span class="badge pass">监听器</span></div>
      <div style="font-size:11.5px;color:var(--ink-2)">订阅内核生命周期事件并输出产物</div>
      ${disabled ? '<span class="badge warn" style="align-self:flex-start">当前项目未启用</span>' : ''}
    </div>`);
  });
  const grid = document.getElementById('pluginGrid');
  if (grid) grid.innerHTML = cards.join('') || '<div class="empty-state">当前筛选条件下暂无组件</div>';
  const cnt = document.getElementById('pluginComponentCount');
  if (cnt) {
    const allCount = steps.length + resources.length + importers.length + listeners.length;
    cnt.textContent = f === 'all' ? `共 ${allCount} 个组件` : `当前显示 ${cards.length} / 共 ${allCount} 个组件`;
  }
}

function schemaExample(schema) {
  const props = schema?.properties || {};
  const out = {};
  Object.entries(props).forEach(([k, spec], idx) => {
    const t = spec.type || '';
    if (spec.default !== undefined) out[k] = spec.default;
    else if (Array.isArray(spec.enum) && spec.enum.length) out[k] = spec.enum[0];
    else if (t === 'integer' || t === 'number') out[k] = 1;
    else if (t === 'boolean') out[k] = false;
    else if (t === 'object') out[k] = {};
    else if (t === 'array') out[k] = [];
    else out[k] = idx === 0 ? 'example' : '';
  });
  return out;
}

function openPluginDrawer(kind, id) {
  let item = null;
  let title = '';
  let html = '';
  if (kind === 'step') {
    item = (ST.plugins.steps || []).find(s => s.action === id);
    if (!item) return;
    title = `${item.label || item.action} <span class="mono muted" style="font-size:11px;font-weight:400">${esc(item.action)}</span>`;
    const props = item.params_schema?.properties || {};
    const req = new Set(item.params_schema?.required || []);
    const rows = Object.entries(props).map(([k, spec]) => {
      const enumTxt = Array.isArray(spec.enum) ? spec.enum.join(' / ') : '';
      return `<tr>
        <td class="mono"><b>${esc(k)}</b>${req.has(k) ? ' <span style="color:#be123c">*</span>' : ''}</td>
        <td class="mono muted">${esc(spec.type || 'any')}</td>
        <td>${esc(spec.title || '')}${enumTxt ? `<div class="muted mono" style="font-size:10px">${esc(enumTxt)}</div>` : ''}${spec.default !== undefined ? `<div class="muted" style="font-size:10px">默认: ${esc(spec.default)}</div>` : ''}</td>
      </tr>`;
    }).join('') || '<tr><td colspan="3" class="muted">该步骤无需参数</td></tr>';
    html = `
      <div class="row" style="flex-wrap:wrap;gap:6px">
        <span class="badge">${esc(item.group || '步骤')}</span>
        <span class="badge info">StepPlugin</span>
        ${item.enabled === false ? '<span class="badge warn">当前项目未启用（仍可添加，运行前请开启插件包）</span>' : ''}
        ${item.required_resource ? `<span class="badge">需要资源: ${esc(item.required_resource)}</span>` : ''}
        <span class="badge">出口端口: ${esc((item.ports || ['out']).join(' / '))}</span>
      </div>
      <div style="font-size:12.5px;line-height:1.6">${esc(item.description || '暂无说明')}</div>
      <div>
        <div style="font-weight:600;font-size:12px;margin-bottom:6px">参数说明</div>
        <table class="data-table"><thead><tr><th>参数</th><th>类型</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table>
      </div>
      <div>
        <div style="font-weight:600;font-size:12px;margin-bottom:6px">用途与典型场景</div>
        <div class="ex-card" style="font-size:12px;line-height:1.6;color:var(--ink-2)">${esc(_builtinPluginGuide(item))}</div>
      </div>
      <div class="help-hint">字段支持 <code>{{变量}}</code> 插值，可通过右侧「高级配置」设置执行条件、重试、超时与并行。</div>`;
  } else if (kind === 'resource') {
    item = (ST.plugins.resources || []).find(r => r.resource_type === id);
    if (!item) return;
    title = `${item.display_name || item.resource_type} <span class="mono muted" style="font-size:11px;font-weight:400">${esc(item.resource_type)}</span>`;
    const props = item.config_schema?.properties || {};
    const req = new Set(item.config_schema?.required || []);
    const rows = Object.entries(props).map(([k, spec]) => `<tr><td class="mono"><b>${esc(k)}</b>${req.has(k) ? ' <span style="color:#be123c">*</span>' : ''}</td><td class="mono muted">${esc(spec.type || 'any')}</td><td>${esc(spec.title || '')}${spec.default !== undefined ? `<div class="muted" style="font-size:10px">默认: ${esc(spec.default)}</div>` : ''}</td></tr>`).join('') || '<tr><td colspan="3" class="muted">无配置项</td></tr>';
    html = `
      <div class="row" style="flex-wrap:wrap;gap:6px"><span class="badge info">ResourcePlugin</span>${item.exclusive ? '<span class="badge warn">exclusive 互斥资源</span>' : ''}${item.enabled === false ? '<span class="badge warn">当前项目未启用</span>' : ''}</div>
      <div style="font-size:12.5px;line-height:1.6">${esc(item.description || '')}</div>
      <div>
        <div style="font-weight:600;font-size:12px;margin-bottom:6px">配置项</div>
        <table class="data-table"><thead><tr><th>字段</th><th>类型</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table>
      </div>
      <div>
        <div style="font-weight:600;font-size:12px;margin-bottom:5px">在环境或流程中声明</div>
        <pre class="mono" style="margin:0;padding:10px;background:var(--surface-subtle);border:1px solid var(--line);border-radius:8px;font-size:11px;overflow:auto">${esc(JSON.stringify({ default: { type: item.resource_type, ...schemaExample(item.config_schema) } }, null, 2))}</pre>
      </div>
      <div class="help-hint">用法：在「环境管理」的 resources 或流程 YAML 的 resources 中声明目标地址/连接参数；步骤节点通过 required_resource 引用（默认 default），运行时由内核自动 connect / disconnect 并做前后状态 Diff。</div>`;
  } else if (kind === 'importer') {
    item = (ST.plugins.importers || []).find(im => im.importer_id === id);
    if (!item) return;
    title = `${item.display_name || item.importer_id} <span class="mono muted" style="font-size:11px;font-weight:400">${esc(item.importer_id)}</span>`;
    html = `
      <div class="row" style="flex-wrap:wrap;gap:6px"><span class="badge warn">ImporterPlugin</span>${item.enabled === false ? '<span class="badge warn">当前项目未启用</span>' : ''}</div>
      <div style="font-size:12.5px">支持扩展名：<span class="mono">${esc((item.extensions || []).join(' '))}</span></div>
      <div class="help-hint">用法：在「接口库 → 上传定义」导入规范文件；OpenAPI 还可在「流程编排 → OpenAPI 导入」中一键生成可运行流程草稿。</div>`;
  } else if (kind === 'listener') {
    item = id;
    const descMap = {
      repro_bundle: '保存每次运行的 manifest / summary / steps.jsonl / config_diff / extra_data，形成可 1:1 复现的复现包目录。',
      html_report: '根据运行结果生成离线单文件 HTML 报告，可在运行报告中直接打开。',
    };
    title = `${esc(id)} <span class="muted" style="font-size:11px;font-weight:400">ResultListener</span>`;
    html = `
      <div class="row" style="flex-wrap:wrap;gap:6px"><span class="badge pass">ResultListener</span></div>
      <div style="font-size:12.5px;line-height:1.6">${esc(descMap[id] || '订阅内核生命周期事件并输出产物。')}</div>
      <div class="help-hint">用法：监听器由引擎在运行时自动挂载，无需在流程中手动调用；每完成一步都会收到 on_step_end，并在结束时落盘报告与复现包。</div>`;
  }
  ST.drawer = { kind, id };
  document.getElementById('pluginDrawerTitle').innerHTML = title;
  document.getElementById('pluginDrawerBody').innerHTML = html;
  const foot = document.getElementById('pluginDrawerFoot');
  if (foot) {
    foot.innerHTML = kind === 'step'
      ? `<button class="btn btn-sm" onclick="closePluginDrawer()">关闭</button><button class="btn btn-sm btn-primary" onclick="addPluginNodeFromDrawer(${q(id)})">+ 添加到当前流程</button>`
      : `<button class="btn btn-sm" onclick="closePluginDrawer()">关闭</button>`;
  }
  document.getElementById('pluginDrawerBackdrop')?.classList.add('open');
  document.getElementById('pluginDrawer')?.classList.add('open');
}

function closePluginDrawer() {
  document.getElementById('pluginDrawerBackdrop')?.classList.remove('open');
  document.getElementById('pluginDrawer')?.classList.remove('open');
  ST.drawer = null;
}

function _builtinPluginGuide(item) {
  const act = String(item?.action || '');
  const guides = {
    'control.snapshot': '在流程开始修改参数前保存一份基准快照；后续修改完成后可接「快照对比」校验是否有残留变更，或在异常恢复阶段接「快照恢复」将设备还原到初始状态。',
    'control.restore_snapshot': '将目标资源恢复到指定快照保存的参数状态。通常放在流程末尾或 teardown 钩子中，避免测试修改污染设备环境。',
    'control.diff_check': '对比当前资源状态与指定基准快照之间的差异，若存在未预期的参数偏移则判定失败并输出差异表。',
    'control.assert': '对上一步返回值或变量进行条件断言（等于、包含、正则匹配、数值范围等），通过走 pass 出口，不通过走 fail 出口。',
    'control.set_var': '在流程上下文中设置或更新变量，供后续节点通过 {{变量名}} 引用或用于循环计数。',
    'control.wait': '按指定秒数暂停流程执行，适用于等待设备重启、参数落盘、异步任务或缓冲刷新的场景。',
    'scp.connect_check': '校验目标设备控制端口连通性并读取型号、固件版本与设备号，常作为硬件测试流程的起点与收尾存活检查。',
    'scp.get_param': '通过 SCP 0x0004 接口读取指定参数当前显示值，可用于核对修改是否生效或保存为后续对比变量。',
    'scp.set_param': '通过 SCP 0x0007 接口写入指定参数并校验回读值；支持负向用例模式，用于验证非法值是否被设备拒绝。',
    'perf.decode_benchmark': '按设定次数与频率连续触发读码，自动统计成功率、吞吐量与 P50/P95/P99 耗时，并生成性能折线图与直方图数据。',
    'perf.host_monitor_start': '启动本机 CPU 与内存后台采样，配合结束节点生成宿主机资源曲线，用于评估上位机或压力脚本负载。',
    'perf.ssh_monitor_start': '通过 SSH 定期采集被测设备端 CPU、内存与进程状态，配合结束节点生成设备端资源趋势图。',
    'perf.record_series': '将单次或循环测得的数值指标追加到时间序列中，运行结束后在报告「图表」页自动渲染趋势曲线。',
  };
  if (guides[act]) return guides[act];
  if (item?.description) return item.description;
  const grp = item?.group || '步骤';
  return `属于「${grp}」组件，用于在测试流程中执行「${item?.label || act}」操作。`;
}

function addPluginNodeFromDrawer(action) {
  closePluginDrawer();
  switchView('flow');
  addPluginNode(action);
}

