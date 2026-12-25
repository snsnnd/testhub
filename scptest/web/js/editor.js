/* ---------- Palette & Node Editing ---------- */
function renderPalette() {
  const el = document.getElementById('pluginPalette');
  if (!el) return;
  const qv = (document.getElementById('pluginSearch')?.value || '').trim().toLowerCase();
  const steps = allPaletteSteps().filter(s => s.enabled !== false);
  const groups = {};
  steps.forEach(s => {
    if (qv && !`${s.action} ${s.label || ''} ${s.group || ''}`.toLowerCase().includes(qv)) return;
    (groups[s.group || '通用'] = groups[s.group || '通用'] || []).push(s);
  });
  el.innerHTML = Object.entries(groups).map(([g, items]) => `
    <div>
      <div class="pal-cat-title">${esc(g)}</div>
      <div class="pal-cat-chips">
        ${items.map(s => `<button class="atom-chip" onclick="addPluginNode(${q(s.action)});closePopovers()" title="${esc(s.action)} — ${esc(s.description || '')}"><span class="dot" style="background:${s.color || '#18181b'}"></span>${esc(s.label || s.action)}</button>`).join('')}
      </div>
    </div>`).join('') || '<div class="muted" style="text-align:center;padding:16px">当前项目没有已启用且匹配的步骤插件，可到「插件中心」开启插件包</div>';
}

function nextNodePos() {
  const nodes = ST.curFlow?.nodes || [];
  const idx = nodes.length;
  return { x: 48 + (idx % 3) * 280, y: 64 + Math.floor(idx / 3) * 150 };
}

function addPluginNode(action) {
  if (!ST.curFlow) createNewFlow();
  const s = pluginByAction(action) || { action, label: action };
  const nodes = ST.curFlow.nodes || (ST.curFlow.nodes = []);
  let id;
  do { id = `n${Date.now().toString().slice(-4)}${Math.floor(Math.random() * 90 + 10)}`; } while (nodes.some(n => n.id === id));
  const pos = nextNodePos();
  nodes.push({
    id, action, label: s.label || action, x: pos.x, y: pos.y,
    params: schemaExample(s.params_schema),
  });
  ST.selNodeId = id;
  renderCanvas();
  renderInspector();
  syncFlowHeader();
  setTimeout(() => {
    const card = document.querySelector(`.node-card[data-nid="${CSS.escape(id)}"]`);
    if (card) card.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'smooth' });
  }, 40);
  toast(`已添加节点：${s.label || action}`);
}

function hasOverlappingNodes(nodes) {
  if (!Array.isArray(nodes) || nodes.length < 2) return false;
  const seen = new Set();
  for (const n of nodes) {
    const key = `${Math.round((n.x ?? 48) / 20)},${Math.round((n.y ?? 64) / 20)}`;
    if (seen.has(key)) return true;
    seen.add(key);
  }
  return false;
}

function autoLayout(silent = false) {
  if (!ST.curFlow) return;
  const nodes = ST.curFlow.nodes || [];
  if (!nodes.length) { if (!silent) toast('当前流程还没有节点'); return; }
  const edges = ST.curFlow.edges || [];
  const inDeg = Object.fromEntries(nodes.map(n => [n.id, 0]));
  const adj = Object.fromEntries(nodes.map(n => [n.id, []]));
  edges.forEach(e => { if (adj[e.from] && e.to in inDeg) { adj[e.from].push(e.to); inDeg[e.to]++; } });
  const level = {};
  const queue = nodes.filter(n => inDeg[n.id] === 0).map(n => n.id);
  queue.forEach(id => level[id] = 0);
  while (queue.length) {
    const u = queue.shift();
    (adj[u] || []).forEach(v => {
      level[v] = Math.max(level[v] || 0, (level[u] || 0) + 1);
      if (--inDeg[v] <= 0) queue.push(v);
    });
  }
  const cols = {};
  nodes.forEach(n => { (cols[level[n.id] ?? 0] = cols[level[n.id] ?? 0] || []).push(n); });
  Object.entries(cols).forEach(([lv, list]) => {
    list.forEach((n, row) => { n.x = 48 + Number(lv) * 320; n.y = 56 + row * 154; });
  });
  renderCanvas();
  renderInspector();
  if (!silent) toast('已自动排版');
}

function nodeSummaryText(n) {
  const p = n.params || {};
  const parts = Object.entries(p).filter(([, v]) => v !== '' && v !== null && v !== undefined && typeof v !== 'object').slice(0, 2).map(([k, v]) => `${k}=${v}`);
  return parts.join(' · ') || n.action;
}

function portSemanticColor(port) {
  const p = String(port || 'out').toLowerCase();
  if (p === 'pass' || p === 'true') return '#059669';
  if (p === 'fail' || p === 'false' || p === 'error') return '#dc2626';
  if (p === 'body' || p === 'loop') return '#7c3aed';
  if (p === 'done') return '#0284c7';
  return '#475569';
}

function renderCanvas() {
  const fl = ST.curFlow;
  const nodesEl = document.getElementById('canvasNodes');
  const badge = document.getElementById('flowStatsBadge');
  if (!nodesEl) return;
  if (!fl) {
    nodesEl.innerHTML = '<div class="empty-state" style="position:absolute;left:50%;top:42%;transform:translate(-50%,-50%);width:320px">请选择或新建一个流程</div>';
    document.getElementById('canvasSvg').innerHTML = '';
    if (badge) badge.textContent = '0 节点';
    return;
  }
  const nodes = fl.nodes || [];
  if (badge) badge.textContent = `${nodes.length} 节点 · ${(fl.edges || []).length} 连线`;
  if (!nodes.length) {
    nodesEl.innerHTML = '<div class="empty-state" style="position:absolute;left:50%;top:40%;transform:translate(-50%,-50%);width:360px;pointer-events:none">空白画布<br/><span style="font-size:11.5px">点击右上角「+ 添加节点」选择步骤，或使用「OpenAPI 导入」一键生成草稿</span></div>';
    document.getElementById('canvasSvg').innerHTML = '';
    return;
  }
  nodesEl.innerHTML = nodes.map((n, i) => {
    const info = pluginByAction(n.action);
    const color = info?.color || '#52525b';
    const x = n.x ?? (48 + (i % 3) * 320);
    const y = n.y ?? (56 + Math.floor(i / 3) * 154);
    n.x = x; n.y = y;
    const ports = info?.ports || ['out'];
    let live = ST.liveNodeStatus?.[n.id];
    if (live && live.phase === undefined) live = { phase: live.passed ? 'passed' : 'failed', passed: live.passed, count: 1 };
    const liveCls = live ? `live-${live.phase}` : '';
    let liveBadge = '';
    if (live) {
      if (live.phase === 'running') liveBadge = '<span class="node-status-pill running"><span class="hud-spinner" style="width:7px;height:7px;border-width:1.5px"></span>运行中</span>';
      else if (live.phase === 'skipped') liveBadge = '<span class="node-status-pill skip">跳过</span>';
      else if (live.phase === 'passed') liveBadge = `<span class="node-status-pill pass">✓${live.count > 1 ? ` ×${live.count}` : ''}</span>`;
      else liveBadge = `<span class="node-status-pill fail">×${live.count > 1 ? ` ×${live.count}` : ''}</span>`;
    }
    const parTag = n.parallel ? '<span class="badge info" style="font-size:9.5px;padding:0 4px">并行</span>' : '';
    const portsHtml = ports.map(pt => {
      const pcol = portSemanticColor(pt);
      const plabel = ST.portLabels[pt] || pt || '下一步';
      return `<div class="port-out-row" data-port-out="${esc(pt)}" data-nid="${esc(n.id)}" title="从「${esc(plabel)}」向右拉线到目标节点左侧圆点">
        <span class="port-out-label" style="color:${pcol}">${esc(plabel)}</span>
        <span class="port-dot" style="border-color:${pcol}"></span>
      </div>`;
    }).join('');
    return `
      <div class="node-card ${ST.selNodeId === n.id ? 'selected' : ''} ${liveCls}" data-nid="${esc(n.id)}" data-phase="${esc(live?.phase || '')}" style="left:${x}px;top:${y}px">
        <div class="port-in" data-port-in="${esc(n.id)}" title="拖线到此连接"></div>
        <div class="node-head">
          <div class="node-title"><span class="dot" style="background:${color}"></span><span class="node-title-text">${esc(n.label || info?.label || n.action)}</span></div>
          <span class="row" style="gap:4px;flex-shrink:0">${parTag}${liveBadge}<span class="node-id mono">${esc(n.id)}</span></span>
        </div>
        <div class="node-content">
          <div class="node-body">
            <div class="mono node-summary" title="${esc(nodeSummaryText(n))}">${esc(nodeSummaryText(n))}</div>
            <div class="node-meta mono">${esc(n.action)}${n.save_as ? ` → ${esc(n.save_as)}` : ''}</div>
          </div>
          <div class="node-ports-col">${portsHtml}</div>
        </div>
      </div>`;
  }).join('');
  renderEdges();
}

function liveEdgeKey(e) {
  return `${e.from}->${e.to}:${e.port || 'out'}`;
}

function _relPortCenter(el, stage) {
  const sr = stage.getBoundingClientRect();
  const er = el.getBoundingClientRect();
  return {
    x: er.left - sr.left + stage.scrollLeft + er.width / 2,
    y: er.top - sr.top + stage.scrollTop + er.height / 2,
  };
}

function renderEdges() {
  const svg = document.getElementById('canvasSvg');
  const stage = document.getElementById('canvasStage');
  if (!svg || !stage || !ST.curFlow) return;
  const nodes = ST.curFlow.nodes || [];
  const map = Object.fromEntries(nodes.map(n => [n.id, n]));

  // 动态撑开 SVG 画布覆盖所有节点，彻底避免右侧/底部连线被截断
  let maxX = stage.clientWidth || 1000;
  let maxY = stage.clientHeight || 560;
  nodes.forEach(n => {
    const el = stage.querySelector(`.node-card[data-nid="${CSS.escape(n.id)}"]`);
    maxX = Math.max(maxX, (n.x ?? 48) + (el?.offsetWidth || 256) + 120);
    maxY = Math.max(maxY, (n.y ?? 56) + (el?.offsetHeight || 110) + 120);
  });
  svg.setAttribute('width', String(maxX));
  svg.setAttribute('height', String(maxY));
  svg.style.width = `${maxX}px`;
  svg.style.height = `${maxY}px`;

  const defs = `<defs>
    ${[['#475569','s'], ['#059669','g'], ['#dc2626','r'], ['#7c3aed','p'], ['#0284c7','b']].map(([c, k]) =>
      `<marker id="arr-${k}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,1 L10,5 L0,9 z" fill="${c}"/></marker>`
    ).join('')}
  </defs>`;
  const arrKey = (c) => ({ '#059669': 'g', '#dc2626': 'r', '#7c3aed': 'p', '#0284c7': 'b' }[c] || 's');

  let html = (ST.curFlow.edges || []).map((e, idx) => {
    const a = map[e.from], b = map[e.to];
    if (!a || !b) return '';
    const elA = stage.querySelector(`.node-card[data-nid="${CSS.escape(a.id)}"]`);
    const elB = stage.querySelector(`.node-card[data-nid="${CSS.escape(b.id)}"]`);
    const pName = e.port || 'out';
    const outDot = elA?.querySelector(`[data-port-out="${CSS.escape(pName)}"] .port-dot`)
      || elA?.querySelector('.port-out-row .port-dot');
    const inDot = elB?.querySelector('.port-in');
    const p1 = outDot ? _relPortCenter(outDot, stage) : { x: (a.x ?? 48) + (elA?.offsetWidth || 256), y: (a.y ?? 56) + (elA?.offsetHeight || 96) / 2 };
    const p2 = inDot ? _relPortCenter(inDot, stage) : { x: (b.x ?? 48), y: (b.y ?? 56) + (elB?.offsetHeight || 96) / 2 };
    const x1 = p1.x, y1 = p1.y, x2 = p2.x - 4, y2 = p2.y;
    const dx = Math.max(46, Math.abs(x2 - x1) * 0.45);
    const col = portSemanticColor(pName);
    const label = pName && !['out', 'always'].includes(pName) ? (ST.portLabels[pName] || pName) : '';
    const lstate = (ST.liveEdgeStatus || {})[liveEdgeKey(e)] || '';
    const edgeCls = lstate ? ` edge-${lstate}` : '';
    const mx = (x1 + x2) / 2;
    const my = (y1 + y2) / 2;
    const lw = Math.max(26, label.length * 11 + 10);
    return `<path class="edge-path${edgeCls}" stroke="${col}" marker-end="url(#arr-${arrKey(col)})" d="M${x1.toFixed(1)},${y1.toFixed(1)} C${(x1 + dx).toFixed(1)},${y1.toFixed(1)} ${(x2 - dx).toFixed(1)},${y2.toFixed(1)} ${x2.toFixed(1)},${y2.toFixed(1)}" onclick="deleteEdge(${idx})" title="点击删除连线 (${esc(a.id)}.${esc(pName)} → ${esc(b.id)})" />` +
      (label ? `<g pointer-events="none"><rect x="${(mx - lw / 2).toFixed(1)}" y="${(my - 9).toFixed(1)}" width="${lw}" height="17" rx="8" fill="#ffffff" stroke="${col}" stroke-opacity="0.45" stroke-width="1"/><text x="${mx.toFixed(1)}" y="${(my + 3).toFixed(1)}" font-size="10" font-weight="600" fill="${col}" text-anchor="middle">${esc(label)}</text></g>` : '');
  }).join('');

  if (ST.drag && ST.drag.type === 'wire') {
    const { startX, startY, curX, curY } = ST.drag;
    const dx = Math.max(46, Math.abs(curX - startX) * 0.45);
    html += `<path class="edge-preview" d="M${startX},${startY} C${startX + dx},${startY} ${curX - dx},${curY} ${curX},${curY}" />`;
  }
  svg.innerHTML = defs + html;
}

function deleteEdge(idx) {
  if (!ST.curFlow?.edges) return;
  ST.curFlow.edges.splice(idx, 1);
  renderCanvas();
  syncFlowHeader();
  toast('已删除连线');
}

function focusRunNode(nodeId, smooth = true) {
  if (!nodeId || !ST.curFlow) return;
  const stage = document.getElementById('canvasStage');
  if (!stage) return;
  const node = (ST.curFlow.nodes || []).find(n => n.id === nodeId);
  const card = stage.querySelector(`.node-card[data-nid="${CSS.escape(nodeId)}"]`);
  if (!node || !card) return;
  const w = card.offsetWidth || 224;
  const h = card.offsetHeight || 96;
  const left = Math.max(0, (node.x ?? 48) + w / 2 - stage.clientWidth / 2);
  const top = Math.max(0, (node.y ?? 64) + h / 2 - stage.clientHeight / 2);
  try {
    stage.scrollTo({ left, top, behavior: smooth ? 'smooth' : 'auto' });
  } catch (e) {
    stage.scrollLeft = left;
    stage.scrollTop = top;
  }
}

function bindCanvasEvents() {
  const stage = document.getElementById('canvasStage');
  if (!stage || stage.__bound) return;
  stage.__bound = true;

  stage.addEventListener('pointerdown', (e) => {
    closePopovers();
    const outBtn = e.target.closest('[data-port-out]');
    if (outBtn) {
      e.stopPropagation();
      const rect = stage.getBoundingClientRect();
      ST.drag = {
        type: 'wire', fromId: outBtn.dataset.nid, port: outBtn.dataset.portOut || 'out',
        startX: e.clientX - rect.left + stage.scrollLeft, startY: e.clientY - rect.top + stage.scrollTop,
        curX: e.clientX - rect.left + stage.scrollLeft, curY: e.clientY - rect.top + stage.scrollTop,
      };
      renderEdges();
      return;
    }

    const card = e.target.closest('.node-card');
    if (card) {
      const nid = card.dataset.nid;
      ST.selNodeId = nid;
      const node = (ST.curFlow?.nodes || []).find(n => n.id === nid);
      if (node) ST.drag = { type: 'node', nodeId: nid, startX: e.clientX, startY: e.clientY, origX: node.x ?? 48, origY: node.y ?? 64, moved: false };
      renderCanvas();
      renderInspector();
      return;
    }

    if (ST.selNodeId && !e.target.closest('.edge-path')) {
      ST.selNodeId = null;
      renderCanvas();
      renderInspector();
    }
  });

  window.addEventListener('pointermove', (e) => {
    if (!ST.drag) return;
    if (ST.drag.type === 'node') {
      const node = (ST.curFlow?.nodes || []).find(n => n.id === ST.drag.nodeId);
      if (!node) return;
      const dx = e.clientX - ST.drag.startX, dy = e.clientY - ST.drag.startY;
      if (Math.abs(dx) + Math.abs(dy) > 2) ST.drag.moved = true;
      node.x = Math.max(8, Math.round(ST.drag.origX + dx));
      node.y = Math.max(8, Math.round(ST.drag.origY + dy));
      const el = stage.querySelector(`.node-card[data-nid="${CSS.escape(node.id)}"]`);
      if (el) { el.style.left = `${node.x}px`; el.style.top = `${node.y}px`; }
      renderEdges();
    } else if (ST.drag.type === 'wire') {
      const rect = stage.getBoundingClientRect();
      ST.drag.curX = e.clientX - rect.left + stage.scrollLeft;
      ST.drag.curY = e.clientY - rect.top + stage.scrollTop;
      renderEdges();
    }
  });

  window.addEventListener('pointerup', (e) => {
    if (!ST.drag) return;
    if (ST.drag.type === 'wire') {
      const targetEl = document.elementFromPoint(e.clientX, e.clientY);
      const inPort = targetEl?.closest?.('[data-port-in]') || targetEl?.closest?.('.node-card');
      const toId = inPort?.dataset?.portIn || inPort?.dataset?.nid;
      if (toId && toId !== ST.drag.fromId && ST.curFlow) {
        ST.curFlow.edges = ST.curFlow.edges || [];
        const exists = ST.curFlow.edges.some(ed => ed.from === ST.drag.fromId && ed.to === toId && (ed.port || 'out') === ST.drag.port);
        if (!exists) { ST.curFlow.edges.push({ from: ST.drag.fromId, to: toId, port: ST.drag.port }); toast('已建立连线'); }
      }
      ST.drag = null;
      renderCanvas();
      syncFlowHeader();
      return;
    }
    ST.drag = null;
  });
}

/* ---------- Inspector ---------- */
function _friendlyLabel(k, spec) {
  if (spec?.title) return spec.title;
  const dict = {
    host: '设备地址', port: '端口', data_port: '数据端口', source_ip: '本机网卡 IP',
    target: '参数名', value: '设定值', expected: '期望值', expect_op: '比较方式',
    wait_s: '等待秒数', timeout_s: '超时秒数', count: '次数', name: '名称',
    url: '请求地址', path: '接口路径', method: '请求方式', headers: '请求头',
    body: '请求内容', json: 'JSON 内容', command: '执行命令', filter: '筛选条件',
  };
  return dict[k] || k;
}

function _upstreamNodesByDepth(curNode) {
  if (!curNode || !ST.curFlow) return { ordered: [], directParents: [] };
  const nodes = ST.curFlow.nodes || [];
  const edges = ST.curFlow.edges || [];
  const nodeMap = new Map(nodes.map(nd => [nd.id, nd]));
  const revAdj = new Map();
  edges.forEach(e => {
    if (!e || !e.from || !e.to) return;
    if (!revAdj.has(e.to)) revAdj.set(e.to, []);
    revAdj.get(e.to).push(e.from);
  });
  const directIds = revAdj.get(curNode.id) || [];
  const directParents = directIds.map(id => nodeMap.get(id)).filter(Boolean);
  const visited = new Set([curNode.id]);
  const queue = directIds.map(id => ({ id, depth: 1 }));
  const ordered = [];
  while (queue.length) {
    const { id, depth } = queue.shift();
    if (visited.has(id)) continue;
    visited.add(id);
    const nd = nodeMap.get(id);
    if (nd) ordered.push({ node: nd, depth });
    (revAdj.get(id) || []).forEach(pid => {
      if (!visited.has(pid)) queue.push({ id: pid, depth: depth + 1 });
    });
  }
  return { ordered, directParents };
}

function _collectAvailableVars(curNode) {
  const primary = [];
  const seenPrimary = new Set();
  const pushPrimary = (name, source, desc) => {
    const k = String(name || '').trim();
    if (!k || seenPrimary.has(k)) return;
    seenPrimary.add(k);
    primary.push({ name: k, source: source || '', desc: desc || '' });
  };

  // 1. 仅沿着当前节点的上游连线收集前序变量（最近的排最前）
  const { ordered, directParents } = _upstreamNodesByDepth(curNode);
  ordered.forEach(({ node: nd, depth }) => {
    const lbl = nd.label || nd.action || nd.id;
    const tag = depth === 1 ? lbl : `${lbl}（第${depth}级上游）`;
    if (nd.save_as) pushPrimary(nd.save_as, lbl, `来自「${tag}」输出变量`);
    const np = nd.params || {};
    if (nd.action === 'control.set_var' && np.name) pushPrimary(np.name, lbl, `由「${tag}」设定`);
    if ((nd.action === 'control.loop' || nd.action === 'control.while') && np.var) pushPrimary(np.var, lbl, `循环变量（${tag}）`);
    if (nd.action === 'control.for_each') {
      pushPrimary(np.var || 'item', lbl, `遍历当前项（${tag}）`);
      pushPrimary(np.index_var || 'index', lbl, `遍历序号（${tag}）`);
    }
  });
  if (directParents.length === 1) {
    const pLbl = directParents[0].label || directParents[0].action || directParents[0].id;
    pushPrimary('last', pLbl, `上一个节点「${pLbl}」的返回值`);
  } else if (directParents.length > 1) {
    pushPrimary('last', '上游分支', '上一个执行完的分支节点返回值');
  }
  return primary;
}

function _nodeAcceptsVars(curNode, props) {
  const propEntries = Object.entries(props || {});
  if (propEntries.length) {
    return propEntries.some(([, spec]) => {
      if (!spec || typeof spec !== 'object') return true;
      if (Array.isArray(spec.enum) && spec.enum.length) return false;
      const t = String(spec.type || 'string');
      return t === 'string' || t === 'object' || t === 'array' || !spec.type;
    });
  }
  const p = curNode?.params || {};
  return Object.values(p).some(v => typeof v === 'string' || (v !== null && typeof v === 'object'));
}

function _renderVarPickerHtml(curNode, props) {
  if (!_nodeAcceptsVars(curNode, props)) return '';
  const primary = _collectAvailableVars(curNode);
  if (!primary.length) return '';
  return `<details class="adv-details" style="margin-top:8px" open>
    <summary style="font-size:11px">本节点上游可用变量（${primary.length}）</summary>
    <div style="padding:6px 8px;display:flex;flex-direction:column;gap:4px">
      ${primary.map(it => `<div class="between" style="gap:6px">
        <button type="button" class="preset-chip mono" style="font-size:10.5px;padding:2px 6px" title="${esc(it.desc || it.name)}" onmousedown="event.preventDefault()" onclick="insertVarToken(${q(it.name)})">{{${esc(it.name)}}}</button>
        <span class="muted" style="font-size:10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:130px" title="${esc(it.desc || it.source)}">← ${esc(it.source)}</span>
      </div>`).join('')}
    </div>
  </details>`;
}

function insertVarToken(name) {
  const token = `{{${name}}}`;
  const inp = ST._lastInspInput;
  if (inp && inp.isConnected && !inp.disabled && !inp.readOnly && (inp.tagName === 'TEXTAREA' || (inp.tagName === 'INPUT' && inp.type === 'text'))) {
    const start = typeof inp.selectionStart === 'number' ? inp.selectionStart : inp.value.length;
    const end = typeof inp.selectionEnd === 'number' ? inp.selectionEnd : inp.value.length;
    inp.value = inp.value.slice(0, start) + token + inp.value.slice(end);
    inp.focus();
    const pos = start + token.length;
    try { inp.setSelectionRange(pos, pos); } catch (e) {}
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    toast(`已插入 ${token}`);
    return;
  }
  if (navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(token).then(() => toast(`已复制 ${token}（先点击输入框再点标签可直接插入）`)).catch(() => toast(token));
  } else {
    toast(token);
  }
}

function renderInspector() {
  const grid = document.getElementById('flowCanvasGrid');
  const el = document.getElementById('nodeInspector');
  if (!grid || !el) return;
  if (!el.dataset.varTrackBound) {
    el.dataset.varTrackBound = '1';
    el.addEventListener('focusin', (ev) => {
      const t = ev.target;
      if (t && (t.tagName === 'TEXTAREA' || (t.tagName === 'INPUT' && t.type === 'text'))) ST._lastInspInput = t;
    });
  }
  const n = (ST.curFlow?.nodes || []).find(x => x.id === ST.selNodeId);
  grid.classList.toggle('with-inspector', Boolean(n));
  if (!n) { el.innerHTML = ''; setTimeout(renderEdges, 30); return; }

  const info = pluginByAction(n.action);
  const p = n.params || (n.params = {});
  const props = info?.params_schema?.properties || {};
  const req = new Set(info?.params_schema?.required || []);

  const schemaHtml = Object.entries(props).map(([k, spec]) => {
    const lblText = _friendlyLabel(k, spec);
    const lbl = `${esc(lblText)}${req.has(k) ? ' <span style="color:#be123c">*</span>' : ''}`;
    const val = p[k] !== undefined ? p[k] : (spec.default !== undefined ? spec.default : '');
    if (Array.isArray(spec.enum) && spec.enum.length) {
      if (spec.enum.length <= 4) {
        return `<div class="insp-field"><label>${lbl}</label><div class="preset-row">${spec.enum.map(v => `<button type="button" class="preset-chip ${String(val) === String(v) ? 'on' : ''}" onclick="updParamAndRender(${q(k)},${q(v)},'string')">${esc(v === '' ? '空' : v)}</button>`).join('')}</div></div>`;
      }
      return `<div class="insp-field"><label>${lbl}</label><select onchange="updParam(${q(k)},this.value,'string')">${spec.enum.map(v => `<option value="${esc(v)}" ${String(val) === String(v) ? 'selected' : ''}>${esc(v === '' ? '(空)' : v)}</option>`).join('')}</select></div>`;
    }
    if (spec.type === 'boolean') {
      const checked = Boolean(val);
      return `<div class="insp-field"><div class="insp-toggle-row"><span style="font-size:12px;font-weight:500">${lbl}</span><label class="switch-toggle"><input type="checkbox" ${checked ? 'checked' : ''} onchange="updParam(${q(k)},this.checked,'boolean')" /><span class="switch-slider"></span></label></div></div>`;
    }
    const isComplex = spec.type === 'object' || spec.type === 'array' || (val !== null && typeof val === 'object') || (!spec.type && ['body', 'json', 'items', 'expect_status', 'extract', 'extract_headers', 'headers', 'multipart'].includes(k));
    if (isComplex) {
      const txt = (val !== null && typeof val === 'object') ? JSON.stringify(val, null, 2) : String(val ?? '');
      return `<div class="insp-field"><label>${lbl} <span class="muted" style="font-weight:400">(高级格式)</span></label><textarea rows="3" class="mono" style="width:100%;font-size:11px;padding:6px;border:1px solid var(--line);border-radius:6px;resize:vertical" placeholder="留空或填写 JSON" oninput="updParamJson(${q(k)},this)">${esc(txt)}</textarea><div class="muted" data-jerr="${esc(k)}" style="font-size:10.5px;color:#b91c1c"></div></div>`;
    }
    const tp = (spec.type === 'integer' || spec.type === 'number') ? 'number' : 'text';
    const st = spec.type === 'integer' || spec.type === 'number' ? spec.type : 'string';
    return `<div class="insp-field"><label>${lbl}</label><input type="${tp}" class="${tp === 'number' ? 'mono' : ''}" value="${esc(val)}" placeholder="请输入${esc(lblText)}" oninput="updParam(${q(k)},this.value,${q(st)})" /></div>`;
  }).join('') || (Object.keys(p).length
    ? Object.entries(p).map(([k, v]) => {
      if (v !== null && typeof v === 'object') {
        return `<div class="insp-field"><label>${esc(_friendlyLabel(k))} <span class="muted">(高级格式)</span></label><textarea rows="3" class="mono" style="width:100%;font-size:11px;padding:6px;border:1px solid var(--line);border-radius:6px" oninput="updParamJson(${q(k)},this)">${esc(JSON.stringify(v, null, 2))}</textarea><div class="muted" data-jerr="${esc(k)}" style="font-size:10.5px;color:#b91c1c"></div></div>`;
      }
      return `<div class="insp-field"><label>${esc(_friendlyLabel(k))}</label><input type="text" value="${esc(v ?? '')}" oninput="updParam(${q(k)},this.value,'string')" /></div>`;
    }).join('')
    : `<div class="muted" style="font-size:12px;padding:4px 0">无额外参数。</div>`);

  const onErrContinue = n.on_error !== 'stop';
  const skipOn = Boolean(n.skip_if_undefined);
  const isJoin = Boolean(n.join);
  const isPar = Boolean(n.parallel);

  el.innerHTML = `
    <div class="insp-head">
      <div class="row" style="min-width:0;gap:7px">
        <span class="dot" style="background:${info?.color || '#18181b'}"></span>
        <div style="min-width:0">
          <div style="font-size:12.5px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(n.label || info?.label || n.action)}</div>
          <div class="muted mono" style="font-size:10px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(n.action)}</div>
        </div>
      </div>
      <button class="btn btn-sm" style="padding:2px 7px" onclick="ST.selNodeId=null;renderInspector();renderCanvas()">×</button>
    </div>
    <div class="insp-body">
      <div class="insp-field"><label>节点名称</label><input type="text" value="${esc(n.label || '')}" placeholder="输入节点名称" oninput="updNode('label',this.value)" /></div>

      <div class="insp-section-title">参数配置</div>
      ${schemaHtml}
      ${_renderVarPickerHtml(n, props)}

      <details class="adv-details" ${n.when || n.retry || n.timeout_s || n.save_as ? 'open' : ''}>
        <summary>高级配置</summary>
        <div class="adv-body">
          <div class="insp-field">
            <label>失败策略</label>
            <div class="preset-row">
              <button type="button" class="preset-chip ${onErrContinue ? 'on' : ''}" onclick="updNodeAndRender('on_error', undefined)">继续执行</button>
              <button type="button" class="preset-chip ${!onErrContinue ? 'on' : ''}" onclick="updNodeAndRender('on_error', 'stop')">中止流程</button>
            </div>
          </div>
          <div class="insp-field">
            <label>重试次数</label>
            <div class="preset-row" style="margin-bottom:4px">
              ${[0, 1, 3].map(c => `<button type="button" class="preset-chip ${(n.retry || 0) === c ? 'on' : ''}" onclick="updNodeAndRender('retry', ${c === 0 ? 'undefined' : c})">${c === 0 ? '不重试' : `${c} 次`}</button>`).join('')}
            </div>
            <div class="row">
              <input type="number" class="mono" value="${esc(n.retry ?? '')}" placeholder="自定义次数" oninput="updNode('retry',this.value===''?undefined:parseInt(this.value,10))" />
              <input type="number" class="mono" value="${esc(n.retry_delay_ms ?? '')}" placeholder="重试间隔 (ms)" oninput="updNode('retry_delay_ms',this.value===''?undefined:parseInt(this.value,10))" />
            </div>
          </div>
          <div class="insp-field">
            <label>超时时间 (s)</label>
            <div class="preset-row" style="margin-bottom:4px">
              ${[3, 10, 30].map(sec => `<button type="button" class="preset-chip ${Number(n.timeout_s) === sec ? 'on' : ''}" onclick="updNodeAndRender('timeout_s', ${sec})">${sec}s</button>`).join('')}
              <button type="button" class="preset-chip ${!n.timeout_s ? 'on' : ''}" onclick="updNodeAndRender('timeout_s', undefined)">默认</button>
            </div>
            <input type="number" class="mono" value="${esc(n.timeout_s ?? '')}" placeholder="默认" oninput="updNode('timeout_s',this.value===''?undefined:parseFloat(this.value))" />
          </div>
          <div class="insp-field">
            <label>输出变量</label>
            <input type="text" class="mono" value="${esc(n.save_as || '')}" placeholder="如 code" oninput="updNode('save_as',this.value)" />
            <div class="help-hint">后续步骤可通过 <code>{{code}}</code> 引用该返回值。</div>
          </div>
          <div class="insp-field">
            <label>执行选项</label>
            <div class="preset-row">
              <button type="button" class="preset-chip ${skipOn ? 'on' : ''}" onclick="updNodeAndRender('skip_if_undefined', ${skipOn ? 'undefined' : 'true'})">缺失变量跳过</button>
              <button type="button" class="preset-chip ${isPar ? 'on' : ''}" onclick="updNodeAndRender('parallel', ${isPar ? 'undefined' : 'true'})">并行执行</button>
              <button type="button" class="preset-chip ${isJoin ? 'on' : ''}" onclick="updNodeAndRender('join', ${isJoin ? 'undefined' : 'true'})">汇合节点</button>
            </div>
          </div>
          <div class="insp-field">
            <label>执行条件</label>
            <input type="text" class="mono" value="${esc(n.when || '')}" placeholder="如 token 或 count < 3" oninput="updNode('when',this.value.trim()||undefined)" />
            <div class="help-hint">条件不成立时跳过，不计入失败。</div>
          </div>
          ${isJoin ? `<div class="insp-field"><label>汇合模式</label>
            <select onchange="updNodeAndRender('join_mode',this.value)">
              <option value="any" ${n.join_mode !== 'all' ? 'selected' : ''}>任一分支到达</option>
              <option value="all" ${n.join_mode === 'all' ? 'selected' : ''}>等待全部分支</option>
            </select></div>` : ''}
        </div>
      </details>
    </div>
    <div class="insp-foot">
      <span class="muted" style="font-size:11px">修改后请保存流程</span>
      <button class="btn btn-sm btn-danger" onclick="deleteSelectedNode()">删除节点</button>
    </div>`;
  setTimeout(renderEdges, 30);
}

function updParamAndRender(k, v, type = 'string') {
  updParam(k, v, type);
  renderInspector();
}

function updParamJson(k, el) {
  const n = (ST.curFlow?.nodes || []).find(x => x.id === ST.selNodeId);
  if (!n) return;
  const raw = el.value.trim();
  const errEl = document.querySelector(`[data-jerr="${CSS.escape(k)}"]`);
  if (raw === '') {
    delete n.params[k];
    if (errEl) errEl.textContent = '';
    renderCanvas();
    return;
  }
  try {
    n.params[k] = JSON.parse(raw);
    if (errEl) errEl.textContent = '';
    renderCanvas();
  } catch (e) {
    if ((k === 'body' || k === 'path') && !raw.startsWith('{') && !raw.startsWith('[')) {
      n.params[k] = el.value;
      if (errEl) errEl.textContent = '';
    } else if (errEl) {
      errEl.textContent = 'JSON 格式有误';
    }
  }
}

function updParam(k, v, type = 'string') {
  const n = (ST.curFlow?.nodes || []).find(x => x.id === ST.selNodeId);
  if (!n) return;
  if (type === 'boolean') n.params[k] = !!v;
  else if (type === 'integer') n.params[k] = v === '' ? '' : parseInt(v, 10);
  else if (type === 'number') n.params[k] = v === '' ? '' : parseFloat(v);
  else n.params[k] = v;
  renderCanvas();
}

function updNode(k, v) {
  const n = (ST.curFlow?.nodes || []).find(x => x.id === ST.selNodeId);
  if (!n) return;
  if (v === undefined || v === '') delete n[k]; else n[k] = v;
  renderCanvas();
}

function updNodeAndRender(k, v) {
  const n = (ST.curFlow?.nodes || []).find(x => x.id === ST.selNodeId);
  if (!n) return;
  if (v === undefined || v === '') delete n[k]; else n[k] = v;
  renderCanvas();
  renderInspector();
}

function updNodeListInt(k, raw) {
  const n = (ST.curFlow?.nodes || []).find(x => x.id === ST.selNodeId);
  if (!n) return;
  const arr = String(raw || '').split(/[,\s]+/).map(s => parseInt(s, 10)).filter(x => Number.isFinite(x));
  if (arr.length) n[k] = arr; else delete n[k];
  renderCanvas();
}

function deleteSelectedNode() {
  if (!ST.curFlow || !ST.selNodeId) return;
  ST.curFlow.nodes = ST.curFlow.nodes.filter(n => n.id !== ST.selNodeId);
  ST.curFlow.edges = (ST.curFlow.edges || []).filter(e => e.from !== ST.selNodeId && e.to !== ST.selNodeId);
  ST.selNodeId = null;
  renderCanvas();
  renderInspector();
  syncFlowHeader();
}

