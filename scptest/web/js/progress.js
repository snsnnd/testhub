/* ---------- Live Job Monitor / Flow Progress Visualization ---------- */
function resetLiveVisuals() {
  ST.liveNodeStatus = {};
  ST.liveEdgeStatus = {};
  ST.liveStepLog = [];
  ST.liveVisitedNodes = {};
  ST.liveRunningNodes = {};
  ST.liveActiveNode = null;
  ST.liveStepCount = 0;
  ST.liveStartedAt = 0;
  ST.liveFinished = false;
  ST.jobDoneInfo = null;
}

function updateRunTimer() {
  const el = document.getElementById('runHudElapsed');
  if (!el) return;
  if (!ST.jobMonitor) { el.textContent = ''; return; }
  const end = ST.liveFinished ? (ST.jobMonitor.finishedAt || Date.now()) : Date.now();
  const sec = Math.max(0, (end - (ST.liveStartedAt || end)) / 1000);
  el.textContent = `${sec.toFixed(1)}s`;
}

function setJobUi(running, labelText = '') {
  const runBtn = document.getElementById('btnRunFlow');
  const stepBtn = document.getElementById('btnStepFlow');
  const stopBtn = document.getElementById('btnStopFlow');
  const badge = document.getElementById('jobStatusBadge');
  if (runBtn) runBtn.disabled = running;
  if (stepBtn) stepBtn.disabled = running;
  if (stopBtn) stopBtn.style.display = running ? 'inline-flex' : 'none';
  if (badge) {
    badge.style.display = labelText ? 'inline-flex' : 'none';
    badge.textContent = labelText;
    badge.className = `badge ${running ? 'info' : 'pass'}`;
  }
  const gtsStop = document.getElementById('gtsStopBtn');
  if (gtsStop) gtsStop.style.display = running ? 'inline-flex' : 'none';
  const hudStop = document.getElementById('hudStopBtn');
  if (hudStop) hudStop.style.display = running ? 'inline-flex' : 'none';
}

function syncJobBadge() {
  const mon = ST.jobMonitor;
  if (!mon) { setJobUi(false, ''); return; }
  const done = ST.jobDoneInfo;
  if (!ST.liveFinished) {
    const running = Object.keys(ST.liveRunningNodes || {});
    const cur = running.length ? ST.liveNodeStatus[running[running.length - 1]] : null;
    const label = `运行中 ${ST.liveStepCount} 步${cur ? ' · ' + (cur.label || cur.action || '') : ''}`;
    setJobUi(true, label);
    return;
  }
  const raw = String(done?.status || (done?.summary?.overall_passed ? 'passed' : 'finished')).toLowerCase();
  const passed = raw === 'passed' || raw === 'pass';
  const badge = document.getElementById('jobStatusBadge');
  if (badge) {
    badge.style.display = 'inline-flex';
    badge.className = `badge ${passed ? 'pass' : 'fail'}`;
    badge.textContent = `${passed ? 'PASS' : raw.toUpperCase()} · ${done?.summary?.passed ?? 0}/${done?.summary?.total ?? ST.liveStepCount}`;
  }
  setJobUi(false, '');
  if (badge) badge.style.display = 'inline-flex';
}

function renderRunProgressUi() {
  const mon = ST.jobMonitor;
  const strip = document.getElementById('globalTaskStrip');
  const hud = document.getElementById('runHud');
  if (!mon) {
    if (strip) strip.style.display = 'none';
    if (hud) hud.style.display = 'none';
    syncJobBadge();
    return;
  }
  const running = !ST.liveFinished;
  const done = ST.jobDoneInfo;
  const flow = ST.curFlow && ST.curFlow.id === mon.planId ? ST.curFlow : null;
  const nodes = flow?.nodes || [];
  const visited = Object.keys(ST.liveVisitedNodes || {}).filter(id => nodes.some(n => n.id === id));
  const totalNodes = nodes.length;
  const doneNodes = visited.length;
  const pct = totalNodes > 0 ? (ST.liveFinished ? 100 : Math.min(99, Math.round(doneNodes / totalNodes * 100))) : null;
  const doneStatus = String(done?.status || (done?.summary?.overall_passed ? 'passed' : 'finished')).toLowerCase();
  const passed = doneStatus === 'passed' || doneStatus === 'pass';
  const statusClass = running ? 'running' : (passed ? 'pass' : 'fail');
  const statusText = running ? '运行中' : (passed ? '通过' : doneStatus.toUpperCase());
  const planName = mon.planName || mon.planId || mon.jobId;
  const runningIds = Object.keys(ST.liveRunningNodes || {});
  const activeNode = ST.liveActiveNode ? ST.liveNodeStatus[ST.liveActiveNode] : null;
  const metaText = `已执行 ${ST.liveStepCount} 步` + (totalNodes > 0 ? ` · ${doneNodes}/${totalNodes} 节点` : '');

  if (strip) {
    strip.style.display = 'flex';
    strip.className = `global-task-strip ${statusClass}`;
    const dot = document.getElementById('gtsDot');
    if (dot) dot.className = `gts-dot ${statusClass}`;
    const lb = document.getElementById('gtsLabel');
    if (lb) lb.textContent = `${statusText} · ${planName}`;
    const fill = document.getElementById('gtsFill');
    if (fill) {
      fill.className = `gts-fill ${statusClass}`;
      fill.style.width = pct === null ? '35%' : `${pct}%`;
      fill.classList.toggle('indeterminate', pct === null && running);
    }
    const meta = document.getElementById('gtsMeta');
    if (meta) {
      let txt = metaText;
      if (running && activeNode) txt += ` · 当前: ${activeNode.label || activeNode.action || ST.liveActiveNode}`;
      if (!running && done) txt += ` · ${done.summary?.passed ?? 0}/${done.summary?.total ?? ST.liveStepCount} 通过`;
      meta.textContent = txt;
    }
    const closeBtn = document.getElementById('gtsCloseBtn');
    if (closeBtn) closeBtn.style.display = running ? 'none' : 'inline-flex';
  }

  if (hud) {
    hud.style.display = 'flex';
    hud.className = `run-hud ${statusClass}${ST.runHudCollapsed ? ' collapsed' : ''}`;
    const title = document.getElementById('runHudTitle');
    if (title) title.textContent = `${statusText} · ${planName}`;
    const dot = document.getElementById('runHudDot');
    if (dot) dot.className = `run-hud-dot ${statusClass}`;
    const hudFill = document.getElementById('runHudFill');
    if (hudFill) {
      hudFill.className = `gts-fill ${statusClass}`;
      hudFill.style.width = pct === null ? '35%' : `${pct}%`;
      hudFill.classList.toggle('indeterminate', pct === null && running);
    }
    const hudMeta = document.getElementById('runHudMeta');
    if (hudMeta) hudMeta.textContent = metaText;
    const curEl = document.getElementById('runHudCurrent');
    if (curEl) {
      if (running) {
        if (runningIds.length > 1) {
          curEl.innerHTML = `<span class="badge info">并行 ×${runningIds.length}</span> ` + runningIds.slice(-3).map(id => `<span class="mono">${esc(ST.liveNodeStatus[id]?.label || id)}</span>`).join('、');
        } else if (activeNode) {
          const branch = activeNode.branch ? `<span class="muted mono" style="font-size:10px">${esc(activeNode.branch)}</span>` : '';
          curEl.innerHTML = `<span class="hud-spinner"></span><b>${esc(activeNode.label || activeNode.action || ST.liveActiveNode)}</b> <span class="mono muted" style="font-size:10.5px">${esc(activeNode.action || '')}</span> ${branch}`;
        } else {
          curEl.innerHTML = '<span class="muted" style="font-size:11.5px">等待下一步骤调度...</span>';
        }
      } else if (done) {
        const sum = done.summary || {};
        curEl.innerHTML = `<b>${esc(doneStatus.toUpperCase())}</b> · 通过 ${sum.passed ?? 0}/${sum.total ?? ST.liveStepCount}${sum.duration_ms != null ? ` · ${sum.duration_ms}ms` : ''}${done.run_id ? ` · <span class="mono" style="font-size:10.5px">${esc(done.run_id)}</span>` : ''}`;
      } else {
        curEl.textContent = '';
      }
    }
    const logEl = document.getElementById('runHudLog');
    if (logEl) {
      const logs = ST.liveStepLog.slice(-80);
      logEl.innerHTML = logs.map(it => {
        const cls = it.skipped ? 'skip' : (it.passed ? 'pass' : 'fail');
        const icon = it.skipped ? '⏭' : (it.passed ? '✓' : '×');
        const err = it.error ? `<div class="hud-log-err" title="${esc(it.error)}">${esc(it.error)}</div>` : '';
        const rawVal = it.actual === undefined || it.actual === null || it.actual === '' ? '' : (typeof it.actual === 'object' ? JSON.stringify(it.actual) : String(it.actual));
        const valHtml = rawVal ? `<div class="hud-log-val" title="${esc(rawVal)}">${esc(rawVal.slice(0, 120))}</div>` : '';
        const branch = it.branch && !String(it.branch).startsWith('main') ? `<span class="hud-log-branch mono">${esc(it.branch)}</span>` : '';
        return `<div class="hud-log-item ${cls}" onclick="jumpToRunNode(${q(it.node_id)})" title="点击定位到节点">
          <span class="hud-log-ico">${icon}</span>
          <span class="hud-log-no mono">#${it.step_no ?? ''}</span>
          <span class="hud-log-label">${esc(it.label || it.action || it.node_id)}${branch}</span>
          <span class="hud-log-ms mono">${it.duration_ms != null ? Math.round(it.duration_ms) + 'ms' : ''}</span>
          ${valHtml}${err}
        </div>`;
      }).join('') || '<div class="muted" style="font-size:11px;padding:6px 2px">暂无完成步骤</div>';
      logEl.scrollTop = logEl.scrollHeight;
    }
    const followBtn = document.getElementById('btnFollowRun');
    if (followBtn) followBtn.textContent = `跟随: ${ST.followRun ? '开' : '关'}`;
    const collapseBtn = document.getElementById('btnHudCollapse');
    if (collapseBtn) collapseBtn.textContent = ST.runHudCollapsed ? '展开' : '收起';
  }
  syncJobBadge();
  updateRunTimer();
}

function toggleFollowRun() {
  ST.followRun = !ST.followRun;
  try { localStorage.setItem('testhub.followRun', ST.followRun ? '1' : '0'); } catch (e) {}
  if (ST.followRun && ST.liveActiveNode) focusRunNode(ST.liveActiveNode, true);
  renderRunProgressUi();
}

function toggleRunHud() {
  ST.runHudCollapsed = !ST.runHudCollapsed;
  renderRunProgressUi();
}

function jumpToRunNode(nodeId) {
  if (!nodeId) return;
  if (ST.view !== 'flow') switchView('flow');
  focusRunNode(nodeId, true);
}

async function focusActiveRun() {
  const mon = ST.jobMonitor;
  if (!mon) return;
  if (mon.planId && ST.curFlow?.id !== mon.planId) {
    if (!(ST.flows || []).some(f => f.id === mon.planId)) { try { await loadFlows(); } catch (e) {} }
    if ((ST.flows || []).some(f => f.id === mon.planId)) await openFlow(mon.planId);
  }
  if (ST.view !== 'flow') switchView('flow');
  setTimeout(() => {
    if (ST.liveActiveNode) focusRunNode(ST.liveActiveNode, true);
    else if (ST.curFlow) focusRunNode((ST.curFlow.nodes || [])[0]?.id, true);
  }, 80);
}

function dismissRunOverlay() {
  if (ST.jobMonitor && !ST.liveFinished) { toast('任务仍在运行，请先停止'); return; }
  ST.jobMonitor = null;
  resetLiveVisuals();
  renderRunProgressUi();
  if (ST.curFlow) renderCanvas();
}

function closeMonitorStream(mon) {
  if (!mon) return;
  if (mon.retryTimer) { clearTimeout(mon.retryTimer); mon.retryTimer = null; }
  const cur = mon.es;
  mon.es = null;
  if (cur) { try { cur.close(); } catch (e) {} }
  if (ST.activeEs === cur) ST.activeEs = null;
}

function closeActiveJob() {
  if (ST.jobMonitor) closeMonitorStream(ST.jobMonitor);
  ST.jobMonitor = null;
  ST.activeJobId = null;
  ST.activeEs = null;
  resetLiveVisuals();
  renderRunProgressUi();
  setJobUi(false, '');
}

async function cancelActiveJob() {
  if (!ST.activeJobId) return;
  try {
    await api(`/api/jobs/${encodeURIComponent(ST.activeJobId)}/cancel`, { method: 'POST' });
    toast('已发送停止信号...');
  } catch (e) { toast('停止失败: ' + e.message); }
}

function handleProgressStart(d, mon) {
  if (!mon || ST.jobMonitor !== mon) return;
  const nid = d.node_id;
  if (!nid) return;
  const prev = ST.liveNodeStatus[nid] || {};
  ST.liveRunningNodes[nid] = d;
  ST.liveNodeStatus[nid] = {
    ...prev,
    phase: 'running',
    label: d.label || prev.label || d.action || nid,
    action: d.action || prev.action || '',
    branch: d.branch || prev.branch || '',
    startedAt: Date.now(),
  };
  const flow = ST.curFlow && ST.curFlow.id === mon.planId ? ST.curFlow : null;
  if (flow) {
    (flow.edges || []).forEach(e => { if (e.to === nid) ST.liveEdgeStatus[liveEdgeKey(e)] = 'active'; });
  }
  ST.liveActiveNode = nid;
  if (flow) {
    renderCanvas();
    if (mon.mode === 'step' || ST.followRun) focusRunNode(nid, true);
  }
  renderRunProgressUi();
}

function handleProgressEnd(d, mon) {
  if (!mon || ST.jobMonitor !== mon) return;
  const nid = d.node_id;
  const skipped = !!d.skipped;
  const phase = skipped ? 'skipped' : (d.passed ? 'passed' : 'failed');
  ST.liveStepCount += 1;
  const prev = nid ? (ST.liveNodeStatus[nid] || {}) : {};
  if (nid) {
    ST.liveNodeStatus[nid] = {
      ...prev,
      phase,
      passed: !!d.passed,
      skipped,
      count: (prev.count || 0) + 1,
      duration_ms: d.duration_ms,
      label: d.label || prev.label || d.action || nid,
      action: d.action || prev.action || '',
      branch: d.branch || prev.branch || '',
      error: d.error || '',
      actual: d.actual || '',
      step_no: d.step_no,
      finishedAt: Date.now(),
    };
    delete ST.liveRunningNodes[nid];
    ST.liveVisitedNodes[nid] = true;
    const flow = ST.curFlow && ST.curFlow.id === mon.planId ? ST.curFlow : null;
    if (flow) {
      (flow.edges || []).forEach(e => {
        if (e.to === nid) ST.liveEdgeStatus[liveEdgeKey(e)] = phase === 'passed' ? 'pass' : (phase === 'failed' ? 'fail' : 'skip');
      });
    }
  }
  ST.liveStepLog.push({
    step_no: d.step_no,
    node_id: nid || '',
    action: d.action || '',
    label: d.label || d.action || nid || '',
    branch: d.branch || '',
    passed: !!d.passed,
    skipped,
    duration_ms: d.duration_ms,
    error: d.error || '',
    actual: d.actual || '',
  });
  if (ST.liveStepLog.length > 400) ST.liveStepLog.splice(0, ST.liveStepLog.length - 400);
  if (ST.liveActiveNode === nid) {
    const still = Object.keys(ST.liveRunningNodes);
    ST.liveActiveNode = still.length ? still[still.length - 1] : null;
  }
  const flow = ST.curFlow && ST.curFlow.id === mon.planId ? ST.curFlow : null;
  if (flow) renderCanvas();
  renderRunProgressUi();
}

async function handleJobDone(d, mon) {
  if (!mon || mon.finished) return;
  mon.finished = true;
  mon.finishedAt = Date.now();
  closeMonitorStream(mon);
  if (ST.jobMonitor !== mon) return;
  ST.activeJobId = null;
  ST.liveFinished = true;
  ST.jobDoneInfo = {
    status: d.status || 'finished',
    summary: d.summary || {},
    run_id: d.run_id || '',
    error: d.error || '',
  };
  ST.liveRunningNodes = {};
  ST.liveActiveNode = null;
  if (ST.curFlow && ST.curFlow.id === mon.planId) renderCanvas();
  renderRunProgressUi();
  const stText = String(d.status || 'done').toUpperCase();
  toast(`${mon.mode === 'step' ? '单步执行完成' : '运行完成'}: ${stText}`);
  try { loadReports(); } catch (e) {}
  if (mon.mode === 'step' && mon.stepNodeId && ST.curFlow && ST.curFlow.id === mon.planId) {
    const nextEdge = (ST.curFlow.edges || []).find(e => e.from === mon.stepNodeId);
    if (nextEdge?.to) {
      ST.selNodeId = nextEdge.to;
      renderCanvas();
      renderInspector();
      focusRunNode(nextEdge.to, true);
    }
  }
  if (mon.autoReport && d.run_id) {
    try {
      await openReport(d.run_id);
      switchView('reports');
    } catch (e) {
      toast('加载报告失败: ' + e.message);
    }
  } else if (mon.autoReport && ST.projectId) {
    try {
      const full = await api(`/api/jobs/${encodeURIComponent(mon.jobId)}`);
      if (full.result) {
        ST.curReport = full.result;
        ST.reportTab = 'steps';
        switchView('reports');
        renderReportDetail(ST.curReport);
      }
    } catch (e) { toast('读取任务结果失败: ' + e.message); }
  }
}

function watchJob(jobId, opts = {}) {
  if (ST.jobMonitor) closeMonitorStream(ST.jobMonitor);
  resetLiveVisuals();
  const mon = {
    jobId,
    projectId: opts.projectId || ST.projectId,
    planId: opts.planId || '',
    planName: opts.planName || opts.planId || jobId,
    mode: opts.mode || 'full',
    stepNodeId: opts.stepNodeId || '',
    autoReport: !!opts.autoReport,
    external: !!opts.external,
    es: null,
    cursor: 0,
    seenIds: new Set(),
    retries: 0,
    retryTimer: null,
    finished: false,
    startedWatchAt: Date.now(),
  };
  ST.jobMonitor = mon;
  ST.activeJobId = jobId;
  ST.liveStartedAt = Date.now();
  ST.liveFinished = false;
  renderRunProgressUi();

  const MAX_RETRIES = 8;

  const trackEventId = (ev) => {
    const raw = ev && ev.lastEventId;
    if (raw === undefined || raw === null || raw === '') return true;
    const id = Number(raw);
    if (!Number.isFinite(id) || id <= 0) return true;
    if (mon.seenIds.has(id)) return false;
    mon.seenIds.add(id);
    mon.cursor = Math.max(mon.cursor, id);
    return true;
  };

  const scheduleReconnect = () => {
    if (mon.finished || ST.jobMonitor !== mon) return;
    if (mon.retries >= MAX_RETRIES) {
      toast('进度连接中断，正在查询最终结果...');
      api(`/api/jobs/${encodeURIComponent(jobId)}`).then((full) => {
        if (!full || ST.jobMonitor !== mon) return;
        if (full.done) {
          const result = full.result || {};
          handleJobDone({
            status: full.status,
            run_id: result.run_id || '',
            summary: result.summary || {},
            error: full.error || '',
          }, mon);
        } else {
          mon.retries = 0;
          mon.retryTimer = setTimeout(connect, 2000);
        }
      }).catch(() => {});
      return;
    }
    const delay = Math.min(4000, 500 * Math.pow(2, mon.retries));
    mon.retries += 1;
    mon.retryTimer = setTimeout(() => {
      mon.retryTimer = null;
      if (!mon.finished && ST.jobMonitor === mon) connect();
    }, delay);
  };

  const connect = () => {
    if (mon.finished || ST.jobMonitor !== mon) return;
    const url = `/api/jobs/${encodeURIComponent(jobId)}/events${mon.cursor > 0 ? `?from_index=${mon.cursor}` : ''}`;
    const src = new EventSource(url);
    mon.es = src;
    ST.activeEs = src;

    src.addEventListener('step', (ev) => {
      if (mon.es !== src || mon.finished || ST.jobMonitor !== mon) return;
      if (!trackEventId(ev)) return;
      let d = {};
      try { d = JSON.parse(ev.data || '{}'); } catch (e) { return; }
      if (d.phase === 'start') handleProgressStart(d, mon);
      else handleProgressEnd(d, mon);
    });

    src.addEventListener('cancel_requested', (ev) => {
      if (mon.es !== src || ST.jobMonitor !== mon) return;
      trackEventId(ev);
      toast('正在停止任务...');
    });

    src.addEventListener('done', (ev) => {
      if (mon.es !== src || mon.finished || ST.jobMonitor !== mon) return;
      if (!trackEventId(ev)) return;
      let d = {};
      try { d = JSON.parse(ev.data || '{}'); } catch (e) {}
      handleJobDone(d, mon);
    });

    src.onerror = () => {
      if (mon.es !== src) return;
      const cur = mon.es;
      mon.es = null;
      if (cur) { try { cur.close(); } catch (e) {} }
      if (ST.activeEs === cur) ST.activeEs = null;
      scheduleReconnect();
    };

    src.onopen = () => { mon.retries = 0; };
  };

  connect();
}

async function runCurrentFlow() {
  if (!ST.curFlow) { toast('请先选择流程'); return; }
  if (!ST.projectId) { toast('请先选择项目'); return; }
  if (ST.jobMonitor && !ST.jobMonitor.finished) { toast('已有任务正在执行'); return; }
  const env = (document.getElementById('ctxEnv')?.value || '').trim();
  ST.curEnv = env;
  ST.runMode = 'full';
  ST.followRun = false;
  const flowId = ST.curFlow.id;
  const flowName = ST.curFlow.name || flowId;
  try {
    const job = await api('/api/jobs', {
      method: 'POST', headers: jsonHeaders(),
      body: JSON.stringify({ plan: ST.curFlow, project_id: ST.projectId, env }),
    });
    if (ST.view !== 'flow') switchView('flow');
    watchJob(job.job_id, {
      projectId: ST.projectId,
      planId: flowId,
      planName: flowName,
      mode: 'full',
      autoReport: true,
    });
  } catch (e) {
    setJobUi(false, '');
    toast('启动失败: ' + e.message);
  }
}

async function runSingleStep() {
  if (!ST.curFlow) { toast('请先选择流程'); return; }
  if (!ST.projectId) { toast('请先选择项目'); return; }
  if (ST.jobMonitor && !ST.jobMonitor.finished) { toast('已有任务正在执行'); return; }
  const nodes = ST.curFlow.nodes || [];
  if (!nodes.length) { toast('当前流程无节点'); return; }
  const target = nodes.find(n => n.id === ST.selNodeId) || nodes[0];
  ST.selNodeId = target.id;
  ST.runMode = 'step';
  ST.followRun = true;
  renderCanvas();
  renderInspector();
  focusRunNode(target.id, true);
  const rawNodeStr = JSON.stringify(target.params || {});
  if (/\{\{.+?\}\}/.test(rawNodeStr)) {
    toast(`提示：节点「${target.label || target.id}」引用了前置变量，单独执行可能因缺少上下文失败`, 4200);
  }
  const env = (document.getElementById('ctxEnv')?.value || '').trim();
  ST.curEnv = env;
  const singlePlan = {
    ...ST.curFlow,
    id: `${ST.curFlow.id}__step__${target.id}`,
    name: `${ST.curFlow.name || ST.curFlow.id} [单步: ${target.label || target.id}]`,
    nodes: [target],
    edges: [],
    setup: [],
    teardown: [],
  };
  try {
    const job = await api('/api/jobs', {
      method: 'POST', headers: jsonHeaders(),
      body: JSON.stringify({ plan: singlePlan, project_id: ST.projectId, env }),
    });
    if (ST.view !== 'flow') switchView('flow');
    watchJob(job.job_id, {
      projectId: ST.projectId,
      planId: ST.curFlow.id,
      planName: singlePlan.name,
      mode: 'step',
      stepNodeId: target.id,
      autoReport: false,
    });
  } catch (e) {
    setJobUi(false, '');
    toast('单步执行失败: ' + e.message);
  }
}

let _pollingJobs = false;
async function pollProjectJobs() {
  if (_pollingJobs || !ST.projectId) return;
  if (ST.jobMonitor && !ST.jobMonitor.finished) return;
  _pollingJobs = true;
  try {
    const jobs = await api('/api/jobs?limit=8');
    if (ST.jobMonitor && !ST.jobMonitor.finished) return;
    const running = (jobs || []).find(j => !j.done && ['queued', 'running'].includes(String(j.status || '')));
    if (running) await attachExternalJob(running);
  } catch (e) {
    /* 后端不可达时静默等待下次轮询 */
  } finally {
    _pollingJobs = false;
  }
}

async function attachExternalJob(job) {
  if (!job || !job.job_id) return;
  if (ST.jobMonitor && !ST.jobMonitor.finished) return;
  const jobPid = String(job.project_id || ST.projectId);
  if (jobPid && jobPid !== ST.projectId && (ST.projects || []).some(p => p.id === jobPid)) {
    toast(`检测到后台任务：${job.plan_name || job.plan_id} · 自动切换到项目 ${jobPid}`, 3200);
    await switchProject(jobPid);
  }
  if (ST.jobMonitor && !ST.jobMonitor.finished) return;
  let flowId = String(job.plan_id || '');
  if (flowId && !(ST.flows || []).some(f => f.id === flowId)) {
    try { await loadFlows(); } catch (e) {}
  }
  const hasFlow = flowId && (ST.flows || []).some(f => f.id === flowId);
  if (hasFlow && ST.curFlow?.id !== flowId) {
    await openFlow(flowId);
  }
  if (hasFlow && ST.view !== 'flow') switchView('flow');
  let existsOnServer = true;
  try {
    const lst = await api('/api/jobs?limit=8');
    const st = (lst || []).find(j => j.job_id === job.job_id);
    if (!st) existsOnServer = false;
    else if (st.done) {
      toast(`后台任务已完成：${st.plan_name || flowId} · ${String(st.status || '').toUpperCase()}`);
      if (ST.view === 'reports') loadReports();
      return;
    }
  } catch (e) {}
  if (!existsOnServer) return;
  toast(`检测到后台任务：${job.plan_name || flowId} · 实时跟随中`, 3400);
  watchJob(job.job_id, {
    projectId: jobPid,
    planId: flowId,
    planName: job.plan_name || flowId,
    autoReport: false,
    external: true,
  });
}

function bindRunHudDrag() {
  const hud = document.getElementById('runHud');
  const head = hud?.querySelector('.run-hud-head');
  if (!hud || !head || head.__dragBound) return;
  head.__dragBound = true;
  let dragging = false, startX = 0, startY = 0, origLeft = 0, origTop = 0;
  head.addEventListener('pointerdown', (e) => {
    if (e.target.closest('button')) return;
    dragging = true;
    const rect = hud.getBoundingClientRect();
    origLeft = rect.left;
    origTop = rect.top;
    startX = e.clientX;
    startY = e.clientY;
    hud.style.right = 'auto';
    hud.style.bottom = 'auto';
    hud.style.left = `${origLeft}px`;
    hud.style.top = `${origTop}px`;
    try { head.setPointerCapture(e.pointerId); } catch (err) {}
  });
  head.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    const nx = Math.max(8, Math.min(window.innerWidth - hud.offsetWidth - 8, origLeft + (e.clientX - startX)));
    const ny = Math.max(8, Math.min(window.innerHeight - 48, origTop + (e.clientY - startY)));
    hud.style.left = `${nx}px`;
    hud.style.top = `${ny}px`;
  });
  head.addEventListener('pointerup', () => { dragging = false; });
}

function startJobMonitor() {
  bindRunHudDrag();
  if (ST._jobMonitorTimer) clearInterval(ST._jobMonitorTimer);
  ST._jobMonitorTimer = setInterval(() => {
    pollProjectJobs();
    if (ST.jobMonitor) updateRunTimer();
  }, 1500);
  setTimeout(pollProjectJobs, 500);
}
