/* scptest · Flow 节点连线画布 (A) + 泳道时序图报告 (C) */
const F = {
  meta: { atoms: [], port_labels: {} },
  flows: [],
  cur: null,
  sub: 'edit',
  repView: 'seq', // 'seq' | 'list'
  reports: [],
  curReport: null,
  openSteps: {},
  nodeStatus: {},
  selNodeId: null,
  selEdgeIdx: -1,
  zoom: 1,
  panX: 0,
  panY: 0,
  drag: null, // { type:'node'|'pan'|'wire', ... }
  bound: false,
};

const FL_OPS = [
  ['ok', '执行成功'],
  ['fail', '应拒绝'],
  ['eq', '等于'],
  ['neq', '不等于'],
  ['contains', '包含'],
  ['not_empty', '非空'],
  ['regex', '正则'],
  ['range', '区间'],
];

const NODE_W = 214;

function atomInfo(act) {
  return F.meta.atoms.find(a => a.action === act) || {
    action: act, label: act, group: '其他', color: '#64748b',
    target_mode: 'text', target_hint: '', value_hint: '', default_op: 'ok',
    ports: ['out'], has_var: false, lane: 'device',
  };
}

async function initFlowPage() {
  if (!F.meta.atoms.length) F.meta = await api('/api/flow/meta');
  if (!S.configs.length) S.configs = await api('/api/if/configs');
  bindCanvasEvents();
  renderPalette();
  F.flows = await api('/api/flow/list');
  renderFlowList();
  if (!F.cur && F.flows.length) await openFlow(F.flows[0].id);
  loadFlowReports();
}

function switchFlowSub(sub) {
  F.sub = sub;
  document.querySelectorAll('.flow-subnav button').forEach(b => b.classList.toggle('active', b.dataset.fs === sub));
  document.getElementById('flSubEdit').style.display = sub === 'edit' ? 'block' : 'none';
  document.getElementById('flSubReport').style.display = sub === 'report' ? 'block' : 'none';
  if (sub === 'report') loadFlowReports();
  if (sub === 'edit') { renderCanvas(); }
}

function renderFlowList() {
  const q = (document.getElementById('flSearch')?.value || '').trim().toLowerCase();
  const list = q ? F.flows.filter(x => `${x.id} ${x.name} ${x.description || ''}`.toLowerCase().includes(q)) : F.flows;
  document.getElementById('flList').innerHTML = list.map(fl => `
    <div class="rep-item ${F.cur?.id === fl.id ? 'active' : ''}" onclick="openFlow('${esc(fl.id)}')">
      <div class="row" style="justify-content:space-between;gap:6px">
        <span style="font-weight:600;font-size:12.5px;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(fl.name)}</span>
        ${fl.has_branch ? '<span class="fl-tag-branch">分支</span>' : `<span class="muted mono" style="flex-shrink:0">${fl.node_count ?? fl.step_count}</span>`}
      </div>
      ${fl.description ? `<div class="sub-meta" style="margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(fl.description)}</div>` : ''}
    </div>`).join('') || '<div class="empty">暂无流程</div>';
}

function renderPalette() {
  const groups = {};
  F.meta.atoms.forEach(a => { (groups[a.group] = groups[a.group] || []).push(a); });
  document.getElementById('flPalette').innerHTML = Object.entries(groups).map(([g, items]) => `
    <div class="fl-pal-grp">
      <span class="fl-pal-lbl">${esc(g)}</span>
      ${items.map(a => `<button class="atom-btn" onclick="addNode('${a.action}')" title="${esc(a.label)}"><i class="atom-dot" style="background:${a.color}"></i>${esc(a.label)}</button>`).join('')}
    </div>`).join('');
}

async function syncFlowParamDatalist(cfgName) {
  if (!cfgName) return;
  try {
    const cfg = await api('/api/if/configs/' + encodeURIComponent(cfgName));
    document.getElementById('flParamList').innerHTML = (cfg.items || []).map(p =>
      `<option value="${esc(p.alias)}">${esc(p.attr)} · ${esc(p.category)}</option>`
    ).join('');
  } catch (e) {}
}

function renderMetaBar() {
  const fl = F.cur;
  if (!fl) { document.getElementById('flMetaBar').innerHTML = ''; return; }
  const cfgOpts = S.configs.map(c => `<option value="${esc(c.name)}" ${fl.interface_config === c.name ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  document.getElementById('flMetaBar').innerHTML = `
    <div><label>流程名称</label><input type="text" value="${esc(fl.name)}" oninput="F.cur.name=this.value" /></div>
    <div><label>绑定接口配置集</label><select onchange="F.cur.interface_config=this.value;syncFlowParamDatalist(this.value)">${cfgOpts}</select></div>
    <div><label>说明（可选）</label><input type="text" class="ghost-input" value="${esc(fl.description || '')}" placeholder="简单描述这条流程验证什么..." oninput="F.cur.description=this.value" /></div>`;
}

async function openFlow(fid) {
  F.cur = await api('/api/flow/items/' + encodeURIComponent(fid));
  F.selNodeId = null;
  F.selEdgeIdx = -1;
  F.nodeStatus = (F.curReport && F.curReport.manifest?.flow_id === fid) ? (F.curReport.node_status || {}) : {};
  await syncFlowParamDatalist(F.cur.interface_config);
  renderFlowList();
  renderMetaBar();
  renderInspector();
  renderCanvas();
  fitGraphView();
}

function newFlow() {
  const id = `flow_${String(Date.now()).slice(-6)}`;
  F.cur = {
    id, name: '新建流程',
    interface_config: S.configs[0]?.name || '',
    description: '',
    nodes: [
      { id: 'n1', action: 'connect_check', x: 60, y: 120, params: { target: '', value: '', expect_op: 'ok', expect_val: '', var: '', on_fail: 'stop', note: '' } },
    ],
    edges: [],
  };
  F.selNodeId = 'n1';
  F.selEdgeIdx = -1;
  F.nodeStatus = {};
  switchFlowSub('edit');
  syncFlowParamDatalist(F.cur.interface_config);
  renderMetaBar();
  renderInspector();
  renderCanvas();
  fitGraphView();
}

function nextNodeId() {
  const used = new Set((F.cur?.nodes || []).map(n => n.id));
  let i = (F.cur?.nodes?.length || 0) + 1;
  while (used.has(`n${i}`)) i++;
  return `n${i}`;
}

function addNode(action) {
  if (!F.cur) return;
  const ai = atomInfo(action);
  const nid = nextNodeId();
  const sel = F.cur.nodes.find(n => n.id === F.selNodeId);
  const x = sel ? sel.x + 264 : 60 + (F.cur.nodes.length % 4) * 264;
  const y = sel ? sel.y : 100 + Math.floor(F.cur.nodes.length / 4) * 140;
  const node = {
    id: nid, action, x, y,
    params: {
      target: '', value: action === 'loop' ? '5' : (action === 'sleep_ms' ? '200' : ''),
      expect_op: ai.default_op || 'ok', expect_val: '',
      var: action === 'loop' ? 'i' : '', on_fail: 'continue', note: '',
    },
  };
  F.cur.nodes.push(node);
  if (sel) {
    const sai = atomInfo(sel.action);
    const outPort = (sai.ports || ['out'])[0];
    F.cur.edges.push({ from: sel.id, port: outPort, to: nid });
  }
  F.selNodeId = nid;
  F.selEdgeIdx = -1;
  renderInspector();
  renderCanvas();
}

function dupNode(nid) {
  const src = F.cur?.nodes.find(n => n.id === nid);
  if (!src) return;
  const nid2 = nextNodeId();
  const copy = JSON.parse(JSON.stringify(src));
  copy.id = nid2; copy.x += 40; copy.y += 96;
  F.cur.nodes.push(copy);
  F.selNodeId = nid2;
  renderInspector();
  renderCanvas();
}

function delNode(nid) {
  if (!F.cur) return;
  F.cur.nodes = F.cur.nodes.filter(n => n.id !== nid);
  F.cur.edges = F.cur.edges.filter(e => e.from !== nid && e.to !== nid);
  if (F.selNodeId === nid) F.selNodeId = null;
  renderInspector();
  renderCanvas();
}

function nodeSummary(n) {
  const p = n.params || {};
  if (n.action === 'loop') return `重复 ${p.value || 1} 次 → {{${p.var || 'i'}}}`;
  if (n.action === 'condition') return `${p.target || '{{last}}'} ${p.expect_op || 'eq'} ${p.expect_val || '""'}`;
  if (n.action === 'assert_expr') return `${p.target || '{{last}}'} ${p.expect_op || 'eq'} ${p.expect_val || '""'}`;
  if (n.action === 'set_param') return `${p.target || '未选参数'} = ${p.value !== '' ? p.value : '""'}`;
  if (n.action === 'get_param') return `${p.target || '未选参数'}${p.var ? ' → ' + p.var : ''}`;
  if (n.action === 'save_var') return `${p.var || 'v'} = ${p.value || '""'}`;
  if (n.action === 'snapshot') return `保存快照 "${p.target || 'base'}"`;
  if (n.action === 'diff_check') return `对比 "${p.target || 'base'}" (期望${p.value || 0})`;
  if (n.action === 'trigger_decode') return `${p.target || 'EMPTY'}${p.expect_val ? ' → ' + p.expect_val : ''}`;
  if (n.action === 'capture_image') return `${p.target || '图像检测器-4'} → PNG`;
  if (n.action === 'sleep_ms') return `等待 ${p.value || 200} ms`;
  if (n.action === 'power_cycle') return `上电等待 ${p.value || 200} ms`;
  if (n.action === 'restore_all') return '还原所有改动过的参数';
  if (n.action === 'telemetry') return `采集 CPU / 内存 / 句柄${p.var ? ' → ' + p.var : ''}`;
  if (n.action === 'connect_check') return '检查设备号与固件版本';
  return p.target || p.note || n.action;
}

function getPortOffsetY(node, port) {
  const el = document.querySelector(`.gn-card[data-nid="${CSS.escape(node.id)}"]`);
  const h = el ? el.offsetHeight : 76;
  const ports = atomInfo(node.action).ports || ['out'];
  if (ports.length === 1) return h / 2;
  const idx = Math.max(0, ports.indexOf(port));
  return (h / (ports.length + 1)) * (idx + 1);
}

function applyTransform() {
  const world = document.getElementById('flCanvasWorld');
  if (!world) return;
  world.style.transform = `translate(${F.panX}px, ${F.panY}px) scale(${F.zoom})`;
  const vp = document.getElementById('flCanvasVp');
  if (vp) {
    const s = 20 * F.zoom;
    vp.parentElement.style.backgroundSize = `${s}px ${s}px`;
    vp.parentElement.style.backgroundPosition = `${F.panX}px ${F.panY}px`;
  }
  const zl = document.getElementById('flZoomLbl');
  if (zl) zl.textContent = Math.round(F.zoom * 100) + '%';
}

function zoomGraph(delta) {
  F.zoom = Math.max(0.45, Math.min(1.6, +(F.zoom + delta).toFixed(2)));
  applyTransform();
}

function fitGraphView() {
  const nodes = F.cur?.nodes || [];
  const vp = document.getElementById('flCanvasVp');
  if (!vp || !nodes.length) { F.panX = 0; F.panY = 0; F.zoom = 1; applyTransform(); return; }
  const minX = Math.min(...nodes.map(n => n.x));
  const minY = Math.min(...nodes.map(n => n.y));
  const maxX = Math.max(...nodes.map(n => n.x + NODE_W));
  const maxY = Math.max(...nodes.map(n => n.y + 92));
  const bw = Math.max(200, maxX - minX + 90);
  const bh = Math.max(160, maxY - minY + 90);
  const vw = vp.clientWidth || 900;
  const vh = vp.clientHeight || 480;
  F.zoom = Math.max(0.55, Math.min(1.05, +(Math.min(vw / bw, vh / bh)).toFixed(2)));
  F.panX = Math.round((vw - (maxX + minX) * F.zoom) / 2);
  F.panY = Math.round((vh - (maxY + minY) * F.zoom) / 2);
  applyTransform();
}

function autoLayoutGraph() {
  const fl = F.cur;
  if (!fl || !fl.nodes.length) return;
  const inDeg = {};
  const adj = {};
  fl.nodes.forEach(n => { inDeg[n.id] = 0; adj[n.id] = []; });
  fl.edges.forEach(e => {
    if (adj[e.from] && e.to in inDeg) {
      adj[e.from].push(e.to);
      inDeg[e.to]++;
    }
  });
  const layer = {};
  const q = fl.nodes.filter(n => inDeg[n.id] === 0).map(n => n.id);
  if (!q.length) q.push(fl.nodes[0].id);
  q.forEach(id => { layer[id] = 0; });
  for (let i = 0; i < q.length; i++) {
    const u = q[i];
    (adj[u] || []).forEach(v => {
      if (!(v in layer) || layer[v] < layer[u] + 1) {
        layer[v] = layer[u] + 1;
        if (layer[v] < 20) q.push(v);
      }
    });
  }
  const cols = {};
  fl.nodes.forEach(n => {
    const l = layer[n.id] || 0;
    (cols[l] = cols[l] || []).push(n);
  });
  Object.entries(cols).forEach(([l, arr]) => {
    const colIdx = Number(l);
    const totalH = arr.length * 134;
    const startY = Math.max(48, 220 - totalH / 2);
    arr.forEach((n, i) => {
      n.x = 48 + colIdx * 268;
      n.y = Math.round(startY + i * 134);
    });
  });
  renderCanvas();
  fitGraphView();
}

function bezierPath(x1, y1, x2, y2) {
  const dx = Math.max(46, Math.abs(x2 - x1) * 0.5);
  return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
}

function renderEdges() {
  const svg = document.getElementById('flEdgeSvg');
  if (!svg || !F.cur) return;
  const nmap = {};
  F.cur.nodes.forEach(n => { nmap[n.id] = n; });
  const parts = [`<defs><marker id="arrG" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#94a3b8"/></marker>
    <marker id="arrT" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#0d9488"/></marker>
    <marker id="arrA" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#f59e0b"/></marker></defs>`];

  F.cur.edges.forEach((e, idx) => {
    const fn = nmap[e.from], tn = nmap[e.to];
    if (!fn || !tn) return;
    const x1 = fn.x + NODE_W;
    const y1 = fn.y + getPortOffsetY(fn, e.port || 'out');
    const x2 = tn.x;
    const y2 = tn.y + getPortOffsetY(tn, 'in');
    const p = e.port || 'out';
    const mk = (p === 'true' || p === 'body') ? 'arrT' : (p === 'false' ? 'arrA' : 'arrG');
    const cls = `fl-edge-path port-${p} ${F.selEdgeIdx === idx ? 'selected' : ''}`;
    parts.push(`<path class="${cls}" d="${bezierPath(x1, y1, x2, y2)}" marker-end="url(#${mk})" data-eidx="${idx}"></path>`);
    const plbl = F.meta.port_labels?.[p];
    if (plbl) {
      const mx = (x1 + x2) / 2, my = (y1 + y2) / 2 - 4;
      parts.push(`<text class="fl-edge-label" x="${mx}" y="${my}" text-anchor="middle">${esc(plbl)}</text>`);
    }
  });
  if (F.drag?.type === 'wire') {
    const { x1, y1, x2, y2 } = F.drag;
    parts.push(`<path class="fl-edge-preview" d="${bezierPath(x1, y1, x2, y2)}"></path>`);
  }
  svg.innerHTML = parts.join('');
}

function renderCanvas() {
  const layer = document.getElementById('flNodeLayer');
  if (!layer || !F.cur) return;
  layer.innerHTML = (F.cur.nodes || []).map(n => {
    const ai = atomInfo(n.action);
    const ports = ai.ports || ['out'];
    const st = F.nodeStatus?.[n.id];
    const stCls = st ? (st.passed ? 'st-pass' : 'st-fail') : '';
    const statBadge = st
      ? `<span class="gn-stat ${st.passed ? 'ok' : 'bad'}">${st.passed ? (st.count > 1 ? `×${st.count}` : `${st.total_ms}ms`) : `失败${st.failed_count > 1 ? '×' + st.failed_count : ''}`}</span>`
      : '';

    const outPorts = ports.map((p, idx) => {
      const topPct = ports.length === 1 ? 50 : Math.round(((idx + 1) / (ports.length + 1)) * 100);
      const lbl = F.meta.port_labels?.[p] || '';
      return `<span class="gn-port gn-port-out p-${p}" style="top:${topPct}%;margin-top:-6px" data-port-out="${p}" data-nid="${esc(n.id)}" title="拖动连线 (${esc(lbl || '输出')})"></span>` +
        (lbl ? `<span class="gn-port-tag" style="top:${topPct}%;margin-top:-7px">${esc(lbl)}</span>` : '');
    }).join('');

    return `<div class="gn-card ${F.selNodeId === n.id ? 'selected' : ''} ${stCls}" data-nid="${esc(n.id)}" style="left:${n.x}px;top:${n.y}px">
      <div class="gn-accent" style="background:${ai.color}"></div>
      <div class="gn-head">
        <span class="gn-title"><i class="atom-dot" style="background:${ai.color}"></i>${esc(ai.label)}</span>
        ${statBadge}
      </div>
      <div class="gn-body" title="${esc(nodeSummary(n))}">${esc(nodeSummary(n))}</div>
      ${n.params?.note ? `<div class="gn-note">${esc(n.params.note)}</div>` : ''}
      <span class="gn-port gn-port-in" data-port-in="1" data-nid="${esc(n.id)}" title="输入端"></span>
      ${outPorts}
    </div>`;
  }).join('');
  applyTransform();
  renderEdges();
}

function renderInspector() {
  const el = document.getElementById('flInspector');
  if (!el) return;
  const n = F.cur?.nodes.find(x => x.id === F.selNodeId);
  if (!n) { el.style.display = 'none'; return; }
  const ai = atomInfo(n.action);
  const p = n.params || (n.params = {});
  const showTarget = ai.target_mode !== 'none';
  const showVal = ['set_param', 'save_var', 'diff_check', 'loop', 'sleep_ms', 'power_cycle', 'trigger_decode'].includes(n.action);
  const showExpect = !['loop', 'save_var', 'restore_all', 'snapshot'].includes(n.action);

  el.style.display = 'flex';
  el.innerHTML = `
    <div class="insp-head">
      <span class="gn-title"><i class="atom-dot" style="background:${ai.color}"></i>${esc(ai.label)} <span class="muted mono" style="font-weight:400">${esc(n.id)}</span></span>
      <button class="btn btn-sm" style="padding:2px 7px;border-color:transparent" onclick="F.selNodeId=null;renderInspector();renderCanvas()">×</button>
    </div>
    <div class="insp-body">
      ${showTarget ? `<div class="insp-field"><label>${n.action === 'loop' ? '—' : '目标 / 参数'}</label>
        <input class="mono" ${ai.target_mode === 'param' ? 'list="flParamList"' : ''} value="${esc(p.target || '')}" placeholder="${esc(ai.target_hint || '')}" oninput="updNodeP('target',this.value)" />
      </div>` : ''}
      ${showVal ? `<div class="insp-field"><label>${n.action === 'loop' ? '循环次数' : (n.action === 'sleep_ms' || n.action === 'power_cycle' ? '等待毫秒 (ms)' : '输入值')}</label>
        <input class="mono" value="${esc(p.value || '')}" placeholder="${esc(ai.value_hint || '')}" oninput="updNodeP('value',this.value)" />
      </div>` : ''}
      ${ai.has_var ? `<div class="insp-field"><label>${n.action === 'loop' ? '循环变量名' : '结果存入变量（可选）'}</label>
        <input class="mono" value="${esc(p.var || '')}" placeholder="${n.action === 'loop' ? 'i' : '如 orig_val，后续用 {{orig_val}}'}" oninput="updNodeP('var',this.value)" />
      </div>` : ''}
      ${showExpect ? `<div class="insp-field"><label>${n.action === 'condition' ? '判断条件' : '断言条件'}</label>
        <select onchange="updNodeP('expect_op',this.value)">${FL_OPS.map(([o, l]) => `<option value="${o}" ${p.expect_op === o ? 'selected' : ''}>${l}</option>`).join('')}</select>
      </div>
      <div class="insp-field"><label>期望值（支持 {{var}}）</label>
        <input class="mono" value="${esc(p.expect_val || '')}" placeholder="如 NR / 5 / SN:ABC" oninput="updNodeP('expect_val',this.value)" />
      </div>
      <div class="insp-field"><label>失败策略</label>
        <select onchange="updNodeP('on_fail',this.value)">
          <option value="continue" ${p.on_fail !== 'stop' ? 'selected' : ''}>记录失败并继续</option>
          <option value="stop" ${p.on_fail === 'stop' ? 'selected' : ''}>立即停止流程</option>
        </select>
      </div>` : ''}
      <div class="insp-field"><label>备注</label>
        <input value="${esc(p.note || '')}" placeholder="说明这步的作用..." oninput="updNodeP('note',this.value)" />
      </div>
      ${F.nodeStatus?.[n.id] ? `<div class="insp-field" style="padding:8px 10px;background:var(--surface-subtle);border-radius:7px;border:1px solid var(--line)">
        <div class="muted" style="font-size:11px;margin-bottom:3px">上次运行</div>
        <div class="mono" style="font-size:11.5px;color:var(--ink)">${esc(F.nodeStatus[n.id].last_actual || '—')}</div>
        <div class="muted" style="font-size:11px;margin-top:2px">执行 ${F.nodeStatus[n.id].count} 次 · ${F.nodeStatus[n.id].total_ms}ms</div>
      </div>` : ''}
    </div>
    <div class="insp-foot">
      <button class="btn btn-sm" onclick="dupNode('${esc(n.id)}')">复制节点</button>
      <button class="btn btn-sm btn-d" onclick="delNode('${esc(n.id)}')">删除节点</button>
    </div>`;
}

function updNodeP(k, v) {
  const n = F.cur?.nodes.find(x => x.id === F.selNodeId);
  if (!n) return;
  n.params[k] = v;
  const el = document.querySelector(`.gn-card[data-nid="${CSS.escape(n.id)}"] .gn-body`);
  if (el) el.textContent = nodeSummary(n);
}

function clientToWorld(cx, cy) {
  const rect = document.getElementById('flCanvasVp').getBoundingClientRect();
  return { x: (cx - rect.left - F.panX) / F.zoom, y: (cy - rect.top - F.panY) / F.zoom };
}

function bindCanvasEvents() {
  if (F.bound) return;
  F.bound = true;
  const vp = document.getElementById('flCanvasVp');
  if (!vp) return;

  vp.addEventListener('pointerdown', e => {
    // 1. 输出端口 -> 开始拖连线
    const pout = e.target.closest('[data-port-out]');
    if (pout) {
      e.stopPropagation();
      const fromId = pout.dataset.nid, port = pout.dataset.portOut;
      const fn = F.cur.nodes.find(n => n.id === fromId);
      const x1 = fn.x + NODE_W, y1 = fn.y + getPortOffsetY(fn, port);
      const pt = clientToWorld(e.clientX, e.clientY);
      F.drag = { type: 'wire', from: fromId, port, x1, y1, x2: pt.x, y2: pt.y };
      vp.setPointerCapture(e.pointerId);
      return;
    }
    // 2. 点击连线 -> 选中
    const edgeEl = e.target.closest('[data-eidx]');
    if (edgeEl) {
      e.stopPropagation();
      F.selEdgeIdx = Number(edgeEl.dataset.eidx);
      F.selNodeId = null;
      renderInspector();
      renderEdges();
      return;
    }
    // 3. 点击/拖动节点
    const card = e.target.closest('.gn-card');
    if (card) {
      e.stopPropagation();
      const nid = card.dataset.nid;
      const n = F.cur.nodes.find(x => x.id === nid);
      F.selNodeId = nid;
      F.selEdgeIdx = -1;
      const pt = clientToWorld(e.clientX, e.clientY);
      F.drag = { type: 'node', nid, ox: pt.x - n.x, oy: pt.y - n.y };
      renderInspector();
      renderCanvas();
      vp.setPointerCapture(e.pointerId);
      return;
    }
    // 4. 空白处 -> 平移画布
    F.selNodeId = null;
    F.selEdgeIdx = -1;
    renderInspector();
    renderCanvas();
    F.drag = { type: 'pan', sx: e.clientX, sy: e.clientY, px: F.panX, py: F.panY };
    vp.classList.add('panning');
    vp.setPointerCapture(e.pointerId);
  });

  vp.addEventListener('pointermove', e => {
    if (!F.drag) return;
    if (F.drag.type === 'pan') {
      F.panX = F.drag.px + (e.clientX - F.drag.sx);
      F.panY = F.drag.py + (e.clientY - F.drag.sy);
      applyTransform();
    } else if (F.drag.type === 'node') {
      const n = F.cur.nodes.find(x => x.id === F.drag.nid);
      if (!n) return;
      const pt = clientToWorld(e.clientX, e.clientY);
      n.x = Math.round((pt.x - F.drag.ox) / 4) * 4;
      n.y = Math.round((pt.y - F.drag.oy) / 4) * 4;
      const card = document.querySelector(`.gn-card[data-nid="${CSS.escape(n.id)}"]`);
      if (card) { card.style.left = n.x + 'px'; card.style.top = n.y + 'px'; }
      renderEdges();
    } else if (F.drag.type === 'wire') {
      const pt = clientToWorld(e.clientX, e.clientY);
      F.drag.x2 = pt.x; F.drag.y2 = pt.y;
      renderEdges();
    }
  });

  vp.addEventListener('pointerup', e => {
    if (!F.drag) return;
    if (F.drag.type === 'wire') {
      // 检查释放点是否在某个节点或输入端口上
      const el = document.elementFromPoint(e.clientX, e.clientY);
      const pin = el?.closest('[data-port-in]') || el?.closest('.gn-card');
      if (pin) {
        const toId = pin.dataset.nid;
        if (toId && toId !== F.drag.from) {
          const dup = F.cur.edges.some(ed => ed.from === F.drag.from && ed.port === F.drag.port && ed.to === toId);
          if (!dup) F.cur.edges.push({ from: F.drag.from, port: F.drag.port, to: toId });
        }
      }
    }
    vp.classList.remove('panning');
    F.drag = null;
    renderEdges();
  });

  vp.addEventListener('wheel', e => {
    e.preventDefault();
    zoomGraph(e.deltaY < 0 ? 0.08 : -0.08);
  }, { passive: false });

  document.addEventListener('keydown', e => {
    if (F.sub !== 'edit' || document.activeElement.tagName === 'INPUT' || document.activeElement.tagName === 'SELECT') return;
    if (e.key === 'Delete' || e.key === 'Backspace') {
      if (F.selEdgeIdx >= 0 && F.cur) {
        F.cur.edges.splice(F.selEdgeIdx, 1);
        F.selEdgeIdx = -1;
        renderEdges();
        toast('已删除连线');
      } else if (F.selNodeId) {
        delNode(F.selNodeId);
        toast('已删除节点');
      }
    }
  });
}

async function saveFlow() {
  if (!F.cur) return;
  const saved = await api('/api/flow/items', { method: 'PUT', body: JSON.stringify(F.cur) });
  F.cur = saved;
  F.flows = await api('/api/flow/list');
  renderFlowList();
  toast('已保存流程：' + saved.name);
}

async function deleteFlow() {
  if (!F.cur || !confirm(`确定删除流程 ${F.cur.name}？`)) return;
  await api('/api/flow/items/' + encodeURIComponent(F.cur.id), { method: 'DELETE' });
  F.cur = null;
  F.selNodeId = null;
  F.flows = await api('/api/flow/list');
  renderFlowList();
  renderMetaBar();
  renderInspector();
  document.getElementById('flNodeLayer').innerHTML = '';
  document.getElementById('flEdgeSvg').innerHTML = '';
}

async function runCurrentFlow() {
  if (!F.cur) return;
  await saveFlow();
  const mode = document.getElementById('flRunMode').value;
  const ip = document.getElementById('flRunIp').value.trim();
  const btn = document.getElementById('btnRunFlow');
  btn.disabled = true; btn.textContent = '运行中...';
  try {
    const rec = await api('/api/flow/run', { method: 'POST', body: JSON.stringify({ flow_id: F.cur.id, mode, ip }) });
    F.curReport = rec;
    F.nodeStatus = rec.node_status || {};
    F.openSteps = {};
    renderCanvas();
    switchFlowSub('report');
    renderFlowReport();
    await loadFlowReports();
    toast(rec.summary.overall_passed ? '流程全部通过！' : `流程存在 ${rec.summary.failed} 步失败`);
  } catch (e) { toast('执行失败：' + e.message); }
  finally { btn.disabled = false; btn.textContent = '▶ 运行流程'; }
}

function jumpToCanvasHighlight() {
  if (F.curReport?.node_status) F.nodeStatus = F.curReport.node_status;
  switchFlowSub('edit');
  fitGraphView();
}

async function loadFlowReports() {
  F.reports = await api('/api/flow/reports');
  document.getElementById('flRepList').innerHTML = F.reports.map(r => {
    const ok = r.summary.overall_passed;
    return `<div class="rep-item ${F.curReport?.run_id === r.run_id ? 'active' : ''}" onclick="openFlowReport('${esc(r.run_id)}')" style="display:flex;justify-content:space-between;align-items:center">
      <div class="row"><span class="badge ${ok ? 'b-pass' : 'b-fail'}">${ok ? 'PASS' : 'FAIL'}</span><strong>${esc(r.flow_name)}</strong></div>
      <span class="muted mono">${esc(r.finished_at)} · ${r.summary.passed}/${r.summary.total}</span>
    </div>`;
  }).join('') || '<div class="empty">暂无流程执行记录</div>';
}

async function openFlowReport(runId) {
  F.curReport = await api('/api/flow/reports/' + encodeURIComponent(runId));
  F.openSteps = {};
  if (F.cur && F.curReport.manifest?.flow_id === F.cur.id) {
    F.nodeStatus = F.curReport.node_status || {};
  }
  switchFlowSub('report');
  renderFlowReport();
  loadFlowReports();
}

async function deleteFlowReport(runId) {
  if (!confirm(`确定删除流程报告 ${runId}？`)) return;
  await api('/api/flow/reports/' + encodeURIComponent(runId), { method: 'DELETE' });
  F.curReport = null;
  document.getElementById('flReportCard').innerHTML = '<div class="empty">已删除</div>';
  loadFlowReports();
}

function renderSequenceView(steps) {
  const rows = steps.map(st => {
    const open = !!F.openSteps[st.step_no];
    const lane = st.lane || 'device';
    const brBadge = st.branch ? `<span class="seq-branch-tag">${esc(st.branch)}</span>` : '';
    const rowCls = `seq-row ${st.passed ? '' : 'fail'} ${st.branch ? 'in-branch' : ''}`;
    const reqText = `${st.target || ''}${st.value !== '' && st.value !== undefined && st.value !== null ? (st.target ? ' = ' : '') + st.value : ''}`;
    const retText = st.error ? st.error : String(st.actual || 'OK');
    const retShort = retText.length > 78 ? retText.slice(0, 78) + '…' : retText;

    // 3 泳道中心精确位置：0=16.666%（测试端）, 1=50%（设备）, 2=83.333%（数据/通道）
    let stageInner = '';
    if (lane === 'control') {
      const icon = st.action === 'loop' ? '↻' : (st.action === 'condition' ? '◆' : (st.passed ? '✓' : '×'));
      stageInner = `<div class="seq-ctrl-card ${st.passed ? '' : 'fail'}">
        <b>${icon} ${esc(st.label)}</b>
        ${reqText ? `<span class="mono">${esc(reqText)}</span>` : ''}
        <span class="mono" style="opacity:.82">→ ${esc(retShort)}</span>
      </div>`;
    } else if (lane === 'channel') {
      // 测试端 -> 设备 (16.666% -> 50%)，然后 设备 -> 通道/结果 (50% -> 83.333%)
      stageInner = `<div class="seq-ex">
        <div class="seq-msg" style="margin-left:16.666%;width:33.334%">
          <div class="seq-lbl"><b>${esc(st.label)}</b>${reqText ? `<code>${esc(reqText)}</code>` : ''}</div>
          <div class="seq-shaft ${st.passed ? 'req-ok' : 'req-fail'}"></div>
        </div>
        <div class="seq-msg ch-out" style="margin-left:50%;width:33.333%">
          <div class="seq-lbl ret ${st.passed ? '' : 'err'}">${esc(retShort)}</div>
          <div class="seq-shaft ${st.passed ? 'req-ch' : 'req-fail'}"></div>
        </div>
      </div>`;
    } else {
      // 双向请求/应答：测试端 <-> 设备 (16.666% <-> 50%)
      stageInner = `<div class="seq-ex">
        <div class="seq-msg" style="margin-left:16.666%;width:33.334%">
          <div class="seq-lbl"><b>${esc(st.label)}</b>${reqText ? `<code>${esc(reqText)}</code>` : ''}</div>
          <div class="seq-shaft ${st.passed ? 'req-ok' : 'req-fail'}"></div>
        </div>
        <div class="seq-msg" style="margin-left:16.666%;width:33.334%">
          <div class="seq-lbl ret ${st.passed ? '' : 'err'}">${esc(retShort)}</div>
          <div class="seq-shaft ${st.passed ? 'res-ok' : 'res-fail'}"></div>
        </div>
      </div>`;
    }

    return `<div class="${rowCls}" onclick="F.openSteps[${st.step_no}]=!F.openSteps[${st.step_no}];renderFlowReport()">
      <div class="seq-no">
        <span>#${st.step_no}</span>
        ${brBadge}
      </div>
      <div class="seq-stage">
        <div class="seq-lifelines"><i></i><i></i><i></i></div>
        ${stageInner}
      </div>
      <div class="seq-dur">${st.duration_ms}ms</div>
    </div>` + (open ? `<div class="seq-detail">
      ${st.error ? `<div style="color:var(--fail-fg);font-weight:500;margin-bottom:8px">${esc(st.error)}</div>` : ''}
      <div class="muted" style="margin-bottom:8px">节点：<code>${esc(st.node_id || '—')}</code> · 断言：<code>${esc(st.expect_op)} ${esc(st.expect_val || '')}</code> · 实际：<code>${esc(st.actual || '—')}</code></div>
      ${st.image_url ? `<div style="margin-bottom:10px"><a href="${esc(st.image_url)}" target="_blank"><img src="${esc(st.image_url)}" alt="现场图像" style="max-width:100%;max-height:360px;border-radius:8px;border:1px solid var(--line);display:block;background:#000" /></a></div>` : ''}
      ${renderPacketInspector({ packets: st.packets, logs: st.logs })}
    </div>` : '');
  }).join('');

  return `<div class="seq-wrap">
    <div class="seq-lanes-head">
      <span>步骤</span>
      <span class="lane-hdr"><span class="lane-pill">测试端 (Flow)</span></span>
      <span class="lane-hdr"><span class="lane-pill">设备 (TCP 18066)</span></span>
      <span class="lane-hdr"><span class="lane-pill">数据 / 通道 / 状态</span></span>
      <span style="text-align:right">耗时</span>
    </div>
    ${rows || '<div class="empty">无执行步骤</div>'}
  </div>`;
}

function renderListReportView(steps) {
  return `<div class="cat-list-wrap">` + steps.map(st => {
    const open = !!F.openSteps[st.step_no];
    return `<details class="cat-box ${st.passed ? '' : 'has-fail'}" ${open ? 'open' : ''} ontoggle="F.openSteps[${st.step_no}]=this.open">
      <summary>
        <div class="cat-name-col"><span class="res-dot ${st.passed ? 'rd-pass' : 'rd-fail'}"></span><span>#${st.step_no} ${st.branch ? `<span class="seq-branch-tag">${esc(st.branch)}</span>` : ''}${esc(st.label)}${st.target ? ` · <span class="mono" style="font-weight:400;color:var(--ink-2)">${esc(st.target)}</span>` : ''}</span></div>
        <div class="cat-extra-col">${st.passed ? '' : '<span class="badge b-fail">失败</span>'}</div>
        <div class="cat-bar-col"><span class="mono muted">${esc(String(st.actual || '').slice(0, 26))}</span></div>
        <div class="cat-ratio muted">${st.duration_ms}ms</div>
        <div class="cat-chev">›</div>
      </summary>
      <div style="padding:14px 18px;background:#fcfcfd">
        ${st.error ? `<div style="color:var(--fail-fg);font-weight:500;margin-bottom:8px">${esc(st.error)}</div>` : ''}
        <div class="muted" style="margin-bottom:8px">输入：<code>${esc(st.value || '—')}</code> · 断言：<code>${esc(st.expect_op)} ${esc(st.expect_val || '')}</code> · 实际：<code>${esc(st.actual || '—')}</code></div>
        ${st.image_url ? `<div style="margin-bottom:10px"><a href="${esc(st.image_url)}" target="_blank"><img src="${esc(st.image_url)}" alt="现场图像" style="max-width:100%;max-height:360px;border-radius:8px;border:1px solid var(--line);display:block;background:#000" /></a></div>` : ''}
        ${renderPacketInspector({ packets: st.packets, logs: st.logs })}
      </div>
    </details>`;
  }).join('') + `</div>`;
}

function renderFlowReport() {
  const rec = F.curReport; if (!rec) return;
  const m = rec.manifest, s = rec.summary;
  const tot = s.total || 1;
  const pPct = (s.passed / tot * 100).toFixed(1);
  const fPct = (s.failed / tot * 100).toFixed(1);

  const varsEntries = Object.entries(rec.vars || {}).filter(([k, v]) => k !== 'last' && v !== '');
  const varsHtml = varsEntries.length
    ? `<div style="margin-top:14px"><div class="muted" style="font-weight:600;margin-bottom:6px">运行变量</div><div class="row" style="gap:6px">${varsEntries.map(([k, v]) => `<span class="pkt-chip mono">${esc(k)} = <b>${esc(String(v).slice(0, 40))}</b></span>`).join('')}</div></div>`
    : '';
  const diffHtml = (rec.config_diff || []).length
    ? `<div style="margin-top:14px"><div class="muted" style="font-weight:600;margin-bottom:6px">参数变更 Diff</div>${rec.config_diff.map(d => `<div class="mono" style="padding:3px 0;color:var(--ink-2)">${esc(d.alias)}: ${esc(d.before)} → <b>${esc(d.after)}</b></div>`).join('')}</div>`
    : '';

  document.getElementById('flReportCard').innerHTML = `
    <div class="rep-hero">
      <div>
        <div class="row" style="gap:10px">
          <h2 class="rep-title">${esc(m.flow_name)}</h2>
          <span class="badge ${s.overall_passed ? 'b-pass' : 'b-fail'}">${s.overall_passed ? '全部通过' : `${s.failed} 步失败`}</span>
        </div>
        <div class="rep-meta"><span>接口配置：${esc(m.interface_config || '—')}</span><span>·</span><span>${esc(m.model)} / <span class="mono">${esc(m.fw_version)}</span></span><span>·</span><span>${esc(m.finished_at)}</span></div>
      </div>
      <div class="row">
        <button class="btn btn-sm" onclick="jumpToCanvasHighlight()">在画布查看高亮</button>
        <a class="btn btn-sm" href="/api/flow/reports/${encodeURIComponent(rec.run_id)}/report.html" target="_blank">离线报告</a>
        <button class="btn btn-sm btn-d" onclick="deleteFlowReport('${esc(rec.run_id)}')">删除</button>
      </div>
    </div>
    <div class="rep-rate-row">
      <div class="rep-rate-big ${s.overall_passed ? 'ok' : 'bad'}">${s.pass_rate}%</div>
      <div class="rep-seg-wrap">
        <div class="seg-bar"><div class="seg-pass" style="width:${pPct}%"></div><div class="seg-fail" style="width:${fPct}%"></div></div>
        <div class="rep-stat-line">
          <span><i class="sdot" style="background:#10b981"></i><b>${s.passed}</b> 通过</span>
          ${s.failed ? `<span><i class="sdot" style="background:#ef4444"></i><b>${s.failed}</b> 失败</span>` : ''}
          <span class="muted">共 ${s.total} 步 · ${s.duration_ms}ms</span>
        </div>
      </div>
    </div>
    <div class="row" style="margin-bottom:10px">
      <button class="chip ${F.repView === 'seq' ? 'active' : ''}" onclick="F.repView='seq';renderFlowReport()">时序图</button>
      <button class="chip ${F.repView === 'list' ? 'active' : ''}" onclick="F.repView='list';renderFlowReport()">步骤明细</button>
      <span class="spacer"></span>
      <span class="muted">点击任意步骤展开中文解析后的报文</span>
    </div>
    ${F.repView === 'seq' ? renderSequenceView(rec.steps || []) : renderListReportView(rec.steps || [])}
    ${varsHtml}
    ${diffHtml}`;
}
