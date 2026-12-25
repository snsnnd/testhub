/* ---------- Shell / Navigation ---------- */
function applyRailState(collapsed) {
  const rail = document.getElementById('studioRail');
  const btn = document.getElementById('railToggleBtn');
  if (rail) rail.classList.toggle('collapsed', collapsed);
  if (btn) btn.classList.toggle('active', collapsed);
  if (ST.view === 'flow') setTimeout(renderEdges, 220);
}

function toggleRail() {
  const rail = document.getElementById('studioRail');
  if (!rail) return;
  const next = !rail.classList.contains('collapsed');
  applyRailState(next);
  try { localStorage.setItem('testhub.railCollapsed', next ? '1' : '0'); } catch (e) {}
}

function closePopovers() {
  document.querySelectorAll('.popover-panel').forEach(p => p.classList.remove('open'));
}

function toggleStudioPopover(id) {
  const target = document.getElementById(id);
  const wasOpen = target?.classList.contains('open');
  closePopovers();
  if (target && !wasOpen) {
    if (id === 'openapiPopover') prefillOpenApiBase();
    target.classList.add('open');
  }
}

function switchView(view) {
  closePopovers();
  ST.view = view;
  document.querySelectorAll('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  document.querySelectorAll('.studio-view').forEach(v => v.classList.toggle('active', v.id === `view-${view}`));
  if (view === 'overview' && typeof renderOverview === 'function') renderOverview();
  if (view === 'plugins') renderPluginsView();
  if (view === 'interfaces') { loadInterfaces(); }
  if (view === 'reports') loadReports();
  if (view === 'flow') setTimeout(renderEdges, 30);
}

function openMcpHint() {
  toast('终端执行: python -m scptest.cli mcp', 3600);
}

/* ---------- Bootstrap & Projects ---------- */
async function refreshAll() {
  await loadProjects(true);
}

async function loadProjects(keepCurrent = false) {
  const prevPid = ST.projectId;
  const prevFlowId = ST.curFlow?.id || '';
  let urlPid = '';
  try { urlPid = new URLSearchParams(window.location.search).get('project') || ''; } catch (e) {}
  try {
    ST.projects = await api('/api/projects');
  } catch (e) {
    ST.projects = [];
    toast('加载项目失败: ' + e.message);
  }
  if (!ST.projects.length) {
    ST.projectId = '';
    ST.project = null;
    renderProjectSelect();
    toast('暂无项目，请点击「+」新建项目');
    return;
  }
  let pid = keepCurrent ? (ST.projectId || '') : (urlPid || localStorage.getItem('testhub.project') || ST.projectId || '');
  if (!ST.projects.some(p => p.id === pid)) {
    pid = urlPid || localStorage.getItem('testhub.project') || '';
  }
  if (!ST.projects.some(p => p.id === pid)) {
    pid = ST.projects.find(p => p.id === 'hub')?.id || ST.projects[0].id;
  }
  await switchProject(pid, { flowId: pid === prevPid ? prevFlowId : '' });
}

function renderProjectSelect() {
  const sel = document.getElementById('ctxProject');
  if (!sel) return;
  sel.innerHTML = ST.projects.map(p => `<option value="${esc(p.id)}" ${p.id === ST.projectId ? 'selected' : ''}>${esc(p.name)} · ${esc(p.id)}</option>`).join('') || '<option value="">无项目</option>';
  if (ST.projectId) sel.value = ST.projectId;
}

async function switchProject(pid, opts = {}) {
  if (!pid) return;
  closeActiveJob();
  const keepFlowId = opts.flowId || '';
  ST.projectId = pid;
  try { localStorage.setItem('testhub.project', pid); } catch (e) {}
  try {
    ST.project = await api(`/api/projects/${encodeURIComponent(pid)}`);
  } catch (e) {
    toast('加载项目失败: ' + e.message);
    return;
  }
  ST.flows = [];
  ST.flowCategory = 'all';
  ST.curFlow = null;
  ST.selNodeId = null;
  if (typeof resetLiveVisuals === 'function') resetLiveVisuals(); else ST.liveNodeStatus = {};
  ST.curReport = null;
  ST.curInterface = null;
  ST.interfaces = [];
  ST.reports = [];
  ST.reportCategory = 'all';
  ST.validation = null;
  ST.envDraft = null;
  renderProjectSelect();
  if (typeof renderReportList === 'function') renderReportList();
  const repDet = document.getElementById('reportDetail');
  if (repDet) repDet.innerHTML = '<div class="empty-state">正在加载项目运行记录...</div>';

  await Promise.all([loadEnvs(), reloadPlugins(), loadFlows(), loadInterfaces()]);
  // 项目默认环境：优先 default_env
  const validNames = ST.envs.map(e => e.name);
  ST.curEnv = (ST.project?.default_env && validNames.includes(ST.project.default_env))
    ? ST.project.default_env
    : '';
  renderEnvSelect();

  if (keepFlowId && ST.flows.some(f => f.id === keepFlowId)) await openFlow(keepFlowId);
  else if (ST.flows.length) await openFlow(ST.flows[0].id);
  else { ST.curFlow = null; syncFlowHeader(); renderCanvas(); renderInspector(); }
  renderPluginsView();
  renderInterfaceSelect();
  if (typeof renderOverview === 'function') renderOverview();
  loadReports().then(() => { if (typeof renderOverview === 'function') renderOverview(); });
  updateEnvWarn();
}

function openProjectModal() {
  const bd = document.getElementById('projModalBackdrop');
  if (!bd) return;
  ['newProjId', 'newProjName', 'newProjDesc'].forEach(id => { const el = document.getElementById(id); if (el) el.value = ''; });
  const err = document.getElementById('newProjErr');
  if (err) err.textContent = '';
  const packsEl = document.getElementById('newProjPacks');
  if (packsEl) {
    const packs = ST.plugins.packs || [];
    packsEl.innerHTML = packs.map(p => `
      <label class="preset-chip" style="display:inline-flex;align-items:center;gap:5px;cursor:${p.locked ? 'not-allowed' : 'pointer'}" title="${esc(p.description || '')}">
        <input type="checkbox" data-pack="${esc(p.id)}" ${p.locked || p.id === 'http' ? 'checked' : ''} ${p.locked ? 'disabled' : ''} />
        ${esc(p.name)}
      </label>`).join('');
  }
  bd.classList.add('open');
  setTimeout(() => document.getElementById('newProjId')?.focus(), 50);
}

function closeProjectModal() {
  document.getElementById('projModalBackdrop')?.classList.remove('open');
}

async function submitNewProject() {
  const id = (document.getElementById('newProjId')?.value || '').trim();
  const name = (document.getElementById('newProjName')?.value || '').trim() || id;
  const description = (document.getElementById('newProjDesc')?.value || '').trim();
  const errEl = document.getElementById('newProjErr');
  if (!id) { if (errEl) errEl.textContent = '请填写项目 ID'; return; }
  if (!/^[0-9A-Za-z._-]+$/.test(id)) { if (errEl) errEl.textContent = '项目 ID 仅支持字母、数字、点、横线与下划线'; return; }
  if (ST.projects.some(p => p.id === id)) { if (errEl) errEl.textContent = '该项目 ID 已存在'; return; }
  const enabled = [];
  document.querySelectorAll('#newProjPacks input[data-pack]').forEach(cb => { if (cb.checked) enabled.push(cb.dataset.pack); });
  try {
    await api('/api/projects', { method: 'POST', headers: jsonHeaders(), body: JSON.stringify({ id, name, description, enabled_plugins: enabled }) });
    closeProjectModal();
    await loadProjects(false);
    await switchProject(id);
    toast(`项目已创建：${name}`);
  } catch (e) {
    if (errEl) errEl.textContent = e.message;
  }
}

