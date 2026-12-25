/* ---------- OpenAPI Import ---------- */
function prefillOpenApiBase() {
  const el = document.getElementById('oasBaseUrl');
  if (!el || el.value.trim()) return;
  const env = envByName(ST.curEnv);
  const envBase = env?.resources?.default?.base_url || '';
  const flowBase = ST.curFlow?.resources?.default?.base_url || '';
  el.value = envBase || flowBase || '';
}

async function importOpenApiDraft() {
  const fileEl = document.getElementById('oasFile');
  const errEl = document.getElementById('oasErr');
  const btn = document.getElementById('btnOasGen');
  if (errEl) errEl.textContent = '';
  const file = fileEl?.files?.[0];
  if (!file) { if (errEl) errEl.textContent = '请先选择 OpenAPI 文件（.json / .yaml / .yml）'; return; }
  if (!ST.projectId) { if (errEl) errEl.textContent = '请先选择项目'; return; }

  const baseUrl = (document.getElementById('oasBaseUrl')?.value || '').trim();
  const tag = (document.getElementById('oasTag')?.value || '').trim();
  const prefix = (document.getElementById('oasPrefix')?.value || '').trim();

  const qs = new URLSearchParams();
  qs.set('project_id', ST.projectId);
  if (baseUrl) qs.set('base_url', baseUrl.startsWith('http://') || baseUrl.startsWith('https://') ? baseUrl : `http://${baseUrl}`);
  if (tag) qs.set('tag', tag);
  if (prefix) qs.set('path_prefix', prefix);

  const fd = new FormData();
  fd.append('file', file);
  if (btn) { btn.disabled = true; btn.textContent = '生成中...'; }
  try {
    const draft = await api(`/api/openapi/draft?${qs.toString()}`, { method: 'POST', body: fd });
    if (!draft.nodes || !draft.nodes.length) throw new Error('未匹配到任何接口（可检查 Tag / 路径前缀过滤条件）');
    draft.id = `openapi_${Date.now().toString().slice(-6)}`;
    draft.project_id = ST.projectId;
    if (baseUrl && draft.resources?.default) {
      draft.resources.default.base_url = baseUrl.startsWith('http://') || baseUrl.startsWith('https://') ? baseUrl : `http://${baseUrl}`;
    } else if (ST.curEnv) {
      const envBase = envByName(ST.curEnv)?.resources?.default?.base_url;
      if (envBase && draft.resources?.default) draft.resources.default.base_url = envBase;
    }
    const saved = await api(`/api/flow/items?project_id=${encodeURIComponent(ST.projectId)}`, {
      method: 'PUT', headers: jsonHeaders(), body: JSON.stringify(draft),
    });
    // 同时把规范文件同步到项目接口库，便于接口库查看
    try {
      const ifFd = new FormData();
      ifFd.append('file', file);
      await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces/import?name=${encodeURIComponent(file.name.replace(/\.[^.]+$/, ''))}`, { method: 'POST', body: ifFd });
    } catch (e) { /* 接口库同步失败不阻塞草稿生成 */ }
    ST.curFlow = saved;
    ST.curFlow.setup = Array.isArray(saved.setup) ? saved.setup : [];
    ST.curFlow.teardown = Array.isArray(saved.teardown) ? saved.teardown : [];
    ST.selNodeId = null;
    if (typeof resetLiveVisuals === 'function' && (!ST.jobMonitor || ST.liveFinished)) resetLiveVisuals();
    await loadFlows();
    await loadInterfaces();
    syncFlowHeader();
    renderCanvas();
    renderInspector();
    closePopovers();
    switchView('flow');
    validateCurrentFlow(true);
    toast(`已生成并保存流程草稿：${saved.name || saved.id}（${(saved.nodes || []).length} 个接口节点）`, 3600);
    if (fileEl) fileEl.value = '';
  } catch (e) {
    if (errEl) errEl.textContent = e.message;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '生成草稿'; }
  }
}

async function saveCurrentFlow() {
  if (!ST.curFlow) return;
  if (!ST.projectId) { toast('请先选择项目'); return; }
  try {
    ST.curFlow.project_id = ST.projectId;
    ST.curFlow.setup = Array.isArray(ST.curFlow.setup) ? ST.curFlow.setup : [];
    ST.curFlow.teardown = Array.isArray(ST.curFlow.teardown) ? ST.curFlow.teardown : [];
    const saved = await api(`/api/flow/items?project_id=${encodeURIComponent(ST.projectId)}`, {
      method: 'PUT', headers: jsonHeaders(), body: JSON.stringify(ST.curFlow),
    });
    ST.curFlow = saved;
    ST.curFlow.setup = Array.isArray(saved.setup) ? saved.setup : [];
    ST.curFlow.teardown = Array.isArray(saved.teardown) ? saved.teardown : [];
    await loadFlows();
    syncFlowHeader();
    toast('流程已保存');
  } catch (e) { toast('保存失败: ' + e.message); }
}

async function validateCurrentFlow(silent = false) {
  if (typeof silent !== 'boolean') silent = false;
  if (!ST.curFlow) { if (!silent) toast('请先选择一个流程'); return; }
  if (!ST.projectId) return;
  try {
    const chk = await api('/api/plans/validate', {
      method: 'POST', headers: jsonHeaders(),
      body: JSON.stringify({ plan: ST.curFlow, project_id: ST.projectId, env: ST.curEnv || '' }),
    });
    ST.validation = chk;
    updateEnvWarn();
    if (silent) return;
    if (chk.ok && !(chk.warnings || []).length) {
      toast('预检通过，无错误或告警');
    } else if (chk.ok) {
      toast(`预检通过（${chk.warnings.length} 条告警）: ${chk.warnings[0]}`, 4000);
    } else {
      toast(`预检失败: ${(chk.errors || []).join('；')}`, 5000);
    }
  } catch (e) {
    if (!silent) toast('预检请求失败: ' + e.message);
  }
}

