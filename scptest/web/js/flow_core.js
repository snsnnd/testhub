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
  const grouped = {};
  list.forEach(fl => {
    const g = fl.category || '其他';
    (grouped[g] = grouped[g] || []).push(fl);
  });
  listEl.innerHTML = Object.entries(grouped).map(([g, items]) => `
    <div class="flow-group-head"><span>${esc(g)}</span><span>${items.length}</span></div>
    ${items.map(fl => `
      <div class="flow-item ${ST.curFlow?.id === fl.id ? 'active' : ''}" onclick="openFlow(${q(fl.id)});closePopovers()">
        <div class="between">
          <span class="flow-item-title">${esc(fl.name || fl.id)}</span>
          <span class="row" style="gap:4px;flex-shrink:0">
            ${fl.destructive ? '<span class="badge fail" style="font-size:9.5px;padding:0 5px">破坏性</span>' : ''}
            <span class="badge ${ST.curFlow?.id === fl.id ? 'dark' : ''}" style="font-size:10px;padding:1px 6px">${fl.node_count ?? 0}</span>
          </span>
        </div>
        <div class="flow-item-sub">${esc(fl.description || fl.id)}</div>
      </div>`).join('')}`).join('');
}

async function openFlow(fid) {
  try {
    const fl = await api(`/api/flow/items/${encodeURIComponent(fid)}?project_id=${encodeURIComponent(ST.projectId)}`);
    fl.setup = Array.isArray(fl.setup) ? fl.setup : [];
    fl.teardown = Array.isArray(fl.teardown) ? fl.teardown : [];
    ST.curFlow = fl;
  } catch (e) { toast('加载流程失败: ' + e.message); return; }
  ST.selNodeId = null;
  if (typeof resetLiveVisuals === 'function' && (!ST.jobMonitor || ST.liveFinished)) resetLiveVisuals();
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

function createNewFlow() {
  ST.curFlow = {
    id: newFlowId(),
    project_id: ST.projectId,
    name: '新建测试流程',
    description: '由 TestHub Studio 创建',
    mode: 'once',
    resources: {},
    vars: {},
    setup: [],
    teardown: [],
    nodes: [],
    edges: [],
  };
  ST.selNodeId = null;
  if (typeof resetLiveVisuals === 'function' && (!ST.jobMonitor || ST.liveFinished)) resetLiveVisuals();
  ST.validation = null;
  updateEnvWarn();
  syncFlowHeader();
  renderFlowList();
  renderCanvas();
  renderInspector();
  toast('已创建空白草稿：请添加节点，完成后点「保存」');
}

function syncFlowHeader() {
  const t = document.getElementById('flowCurrentTitle');
  const d = document.getElementById('flowCurrentDesc');
  const stats = document.getElementById('flowStatsBadge');
  const hb = document.getElementById('btnHooks');
  if (t) t.textContent = ST.curFlow?.name || ST.curFlow?.id || '选择流程';
  if (d) d.textContent = ST.curFlow?.description || '';
  if (stats && ST.curFlow) stats.textContent = `${(ST.curFlow.nodes || []).length} 节点 · ${(ST.curFlow.edges || []).length} 连线`;
  if (hb) hb.textContent = `钩子 (${(ST.curFlow?.setup || []).length}/${(ST.curFlow?.teardown || []).length})`;
}

