/* ---------- Flow Canvas ---------- */
async function loadFlows() {
  try {
    ST.flows = await api(`/api/flow/list?project_id=${encodeURIComponent(ST.projectId)}`);
  } catch (e) { ST.flows = []; }
  renderFlowList();
}

function setFlowCategory(cat) {
  ST.flowCategory = cat || 'all';
  renderFlowList();
}

function renderFlowList() {
  const listEl = document.getElementById('flowList');
  const catBar = document.getElementById('flowCatBar');
  if (!listEl) return;
  const cats = ['all', ...Array.from(new Set(ST.flows.map(x => x.category || '其他')))];
  if (ST.flowCategory && !cats.includes(ST.flowCategory)) ST.flowCategory = 'all';
  if (catBar) {
    catBar.innerHTML = cats.map(c => {
      const cnt = c === 'all' ? ST.flows.length : ST.flows.filter(x => (x.category || '其他') === c).length;
      const lbl = c === 'all' ? `全部 ${cnt}` : `${c} ${cnt}`;
      return `<button class="cat-chip ${ST.flowCategory === c ? 'active' : ''}" onclick="setFlowCategory(${q(c)})">${esc(lbl)}</button>`;
    }).join('');
  }
  const qv = (document.getElementById('flowSearch')?.value || '').trim().toLowerCase();
  const list = ST.flows.filter(x => {
    if (ST.flowCategory !== 'all' && (x.category || '其他') !== ST.flowCategory) return false;
    if (qv && !`${x.id} ${x.name} ${x.description || ''} ${x.category || ''} ${(x.tags || []).join(' ')}`.toLowerCase().includes(qv)) return false;
    return true;
  });
  if (!list.length) {
    listEl.innerHTML = '<div class="empty-state" style="padding:18px 10px">无匹配流程，请切换分类或清空搜索</div>';
    return;
  }
  const grouped = new Map();
  list.forEach(fl => {
    const g = fl.category || '其他';
    if (!grouped.has(g)) grouped.set(g, []);
    grouped.get(g).push(fl);
  });
  const allRuns = Array.isArray(ST.reports) ? ST.reports : [];
  const envScope = ST.curEnv || '';
  const scopedRuns = envScope && typeof _runMatchesEnvFilter === 'function'
    ? allRuns.filter(r => _runMatchesEnvFilter(r, envScope))
    : allRuns;
  const statusMap = (typeof _buildFlowStatusMap === 'function') ? _buildFlowStatusMap(scopedRuns) : {};
  const _statusOf = (fl) => {
    const hist = (typeof _historyForFlow === 'function') ? _historyForFlow(fl, statusMap) : [];
    if (!hist.length) return { cls: 'none', text: '未测', badgeCls: '' };
    const c = hist[0].cls || 'fail';
    if (c === 'pass') return { cls: 'pass', text: '通过', badgeCls: 'pass' };
    if (c === 'warn') return { cls: 'warn', text: '异常', badgeCls: 'warn' };
    return { cls: 'fail', text: '未通过', badgeCls: 'fail' };
  };

  listEl.innerHTML = Array.from(grouped.entries()).map(([g, items]) => `
    <div class="flow-group-head"><span>${esc(g)}</span><span>${items.length}</span></div>
    ${items.map(fl => {
      const st = _statusOf(fl);
      const isAct = ST.curFlow?.id === fl.id;
      const stBadge = st.cls === 'none'
        ? `<span class="badge" style="font-size:9.5px;padding:0 5px;opacity:${isAct ? 0.9 : 0.72}">未测</span>`
        : `<span class="badge ${st.badgeCls}" style="font-size:9.5px;padding:0 5px">${st.text}</span>`;
      return `
      <div class="flow-item st-${st.cls} ${isAct ? 'active' : ''}" onclick="openFlow(${q(fl.id)});closePopovers()">
        <div class="between">
          <span class="flow-item-title">${esc(fl.name || fl.id)}</span>
          <span class="row" style="gap:4px;flex-shrink:0">
            ${stBadge}
            ${fl.destructive ? '<span class="badge fail" style="font-size:9.5px;padding:0 5px">破坏性</span>' : ''}
            <span class="badge ${isAct ? 'dark' : ''}" style="font-size:10px;padding:1px 6px">${fl.node_count ?? 0}</span>
          </span>
        </div>
        <div class="flow-item-sub">${esc(fl.description || fl.id)}</div>
      </div>`;
    }).join('')}`).join('');
}

async function openFlow(fid) {
  try {
    const fl = await api(`/api/flow/items/${encodeURIComponent(fid)}?project_id=${encodeURIComponent(ST.projectId)}`);
    fl.setup = Array.isArray(fl.setup) ? fl.setup : [];
    fl.teardown = Array.isArray(fl.teardown) ? fl.teardown : [];
    ST.curFlow = fl;
  } catch (e) { toast('加载流程失败: ' + e.message); return; }
  ST.selNodeId = null;
  if (typeof resetLiveVisuals === 'function') {
    if (ST.jobMonitor && ST.jobMonitor.finished && ST.jobMonitor.planId !== fid) {
      ST.jobMonitor = null;
      resetLiveVisuals();
      if (typeof renderRunProgressUi === 'function') renderRunProgressUi();
    } else if (!ST.jobMonitor) {
      resetLiveVisuals();
    }
  }
  syncFlowHeader();
  renderFlowList();
  if (typeof hasOverlappingNodes === 'function' && hasOverlappingNodes(ST.curFlow.nodes)) {
    autoLayout(true);
  } else {
    renderCanvas();
  }
  renderInspector();
  validateCurrentFlow(true);
}

function newFlowId() {
  return `flow_${Date.now().toString().slice(-6)}`;
}

function _nextLocalFlowOrder() {
  const flows = Array.isArray(ST.flows) ? ST.flows : [];
  let maxOrd = 0;
  let hasExplicit = false;
  flows.forEach(f => {
    if (typeof f.order === 'number' && Number.isFinite(f.order)) {
      hasExplicit = true;
      if (f.order > maxOrd) maxOrd = f.order;
    }
  });
  return (hasExplicit ? maxOrd : flows.length) + 1;
}

function createNewFlow() {
  const defaultCat = (ST.flowCategory && ST.flowCategory !== 'all') ? ST.flowCategory : '';
  ST.curFlow = {
    id: newFlowId(),
    project_id: ST.projectId,
    name: '新建测试流程',
    description: '由 TestHub Studio 创建',
    category: defaultCat,
    order: _nextLocalFlowOrder(),
    tags: [],
    mode: 'once',
    resources: {},
    vars: {},
    setup: [],
    teardown: [],
    nodes: [],
    edges: [],
  };
  ST.selNodeId = null;
  if (typeof resetLiveVisuals === 'function') {
    if (ST.jobMonitor && ST.jobMonitor.finished) {
      ST.jobMonitor = null;
      resetLiveVisuals();
      if (typeof renderRunProgressUi === 'function') renderRunProgressUi();
    } else if (!ST.jobMonitor) {
      resetLiveVisuals();
    }
  }
  ST.validation = null;
  updateEnvWarn();
  syncFlowHeader();
  renderFlowList();
  renderCanvas();
  renderInspector();
  toast(`已创建空白草稿（顺序 #${ST.curFlow.order}）：可点「属性」修改名称/分类/标签`);
}

function syncFlowHeader() {
  const t = document.getElementById('flowCurrentTitle');
  const d = document.getElementById('flowCurrentDesc');
  const stats = document.getElementById('flowStatsBadge');
  const hb = document.getElementById('btnHooks');
  if (t) t.textContent = ST.curFlow?.name || ST.curFlow?.id || '选择流程';
  if (d) {
    const parts = [];
    if (ST.curFlow?.category) parts.push(`[${ST.curFlow.category}]`);
    if (typeof ST.curFlow?.order === 'number') parts.push(`#${ST.curFlow.order}`);
    if (ST.curFlow?.description) parts.push(ST.curFlow.description);
    d.textContent = parts.join(' ');
  }
  if (stats && ST.curFlow) stats.textContent = `${(ST.curFlow.nodes || []).length} 节点 · ${(ST.curFlow.edges || []).length} 连线`;
  if (hb) hb.textContent = `钩子 (${(ST.curFlow?.setup || []).length}/${(ST.curFlow?.teardown || []).length})`;
}

function openFlowMetaModal() {
  if (!ST.curFlow) { toast('请先选择或新建一个流程'); return; }
  const bd = document.getElementById('flowMetaModalBackdrop');
  if (!bd) return;
  const fl = ST.curFlow;
  const existsInList = (ST.flows || []).some(x => x.id === fl.id);
  const sub = document.getElementById('fmModalSub');
  if (sub) sub.textContent = existsInList ? fl.id : '未保存草稿';
  const idEl = document.getElementById('fmId');
  if (idEl) { idEl.value = fl.id || ''; idEl.disabled = existsInList; }
  document.getElementById('fmName').value = fl.name || '';
  document.getElementById('fmCategory').value = fl.category || '';
  document.getElementById('fmOrder').value = (fl.order !== undefined && fl.order !== null) ? String(fl.order) : '';
  document.getElementById('fmTags').value = Array.isArray(fl.tags) ? fl.tags.join(', ') : '';
  document.getElementById('fmDesc').value = fl.description || '';
  const dl = document.getElementById('fmCategoryList');
  if (dl) {
    const cats = Array.from(new Set((ST.flows || []).map(x => x.category).filter(Boolean)));
    dl.innerHTML = cats.map(c => `<option value="${esc(c)}"></option>`).join('');
  }
  const delBtn = document.getElementById('btnFlowDelete');
  if (delBtn) delBtn.style.display = existsInList ? 'inline-flex' : 'none';
  const errEl = document.getElementById('fmErr');
  if (errEl) errEl.textContent = '';
  bd.classList.add('open');
}

function closeFlowMetaModal() {
  document.getElementById('flowMetaModalBackdrop')?.classList.remove('open');
}

async function applyFlowMeta(saveAfter = true) {
  const fl = ST.curFlow;
  const errEl = document.getElementById('fmErr');
  if (!fl) return;
  if (errEl) errEl.textContent = '';
  const idVal = (document.getElementById('fmId')?.value || '').trim();
  const nameVal = (document.getElementById('fmName')?.value || '').trim();
  const catVal = (document.getElementById('fmCategory')?.value || '').trim();
  const ordRaw = (document.getElementById('fmOrder')?.value || '').trim();
  const tagsRaw = (document.getElementById('fmTags')?.value || '').trim();
  const descVal = (document.getElementById('fmDesc')?.value || '').trim();
  if (!idVal) { if (errEl) errEl.textContent = '请填写流程 ID'; return; }
  if (!nameVal) { if (errEl) errEl.textContent = '请填写流程名称'; return; }
  fl.id = idVal;
  fl.name = nameVal;
  if (catVal) fl.category = catVal; else delete fl.category;
  if (ordRaw !== '') {
    const n = parseInt(ordRaw, 10);
    if (Number.isNaN(n)) { if (errEl) errEl.textContent = '顺序号必须是整数'; return; }
    fl.order = n;
  } else {
    delete fl.order;
  }
  fl.tags = tagsRaw ? Array.from(new Set(tagsRaw.split(/[,，\s]+/).map(x => x.trim()).filter(Boolean))) : [];
  fl.description = descVal;
  syncFlowHeader();
  if (saveAfter && typeof saveCurrentFlow === 'function') {
    await saveCurrentFlow();
  }
  closeFlowMetaModal();
}

async function deleteCurrentFlow() {
  const fl = ST.curFlow;
  if (!fl || !fl.id) return;
  if (!window.confirm(`确认删除流程「${fl.name || fl.id}」？删除后后续流程顺序号会自动减 1。`)) return;
  try {
    await api(`/api/flow/items/${encodeURIComponent(fl.id)}?project_id=${encodeURIComponent(ST.projectId)}`, { method: 'DELETE' });
    closeFlowMetaModal();
    ST.curFlow = null;
    ST.selNodeId = null;
    await loadFlows();
    if (ST.flows.length) {
      await openFlow(ST.flows[0].id);
    } else {
      syncFlowHeader();
      renderCanvas();
      renderInspector();
    }
    toast('已删除流程并自动重排后续顺序');
  } catch (e) {
    toast('删除失败: ' + e.message);
  }
}

