/* ---------- Project Overview / Test Plan Dashboard ---------- */
function _runScopeLabel(r) {
  const m = r?.manifest || {};
  const env = String(m.env || '').trim();
  const def = (m.resources && typeof m.resources === 'object') ? (m.resources.default || {}) : {};
  const dev = [String(def.model || '').trim(), String(def.fw_version || '').trim()].filter(Boolean).join(' · ');
  if (env && dev) return `${env} (${dev})`;
  return env || dev || '默认环境';
}

function setOverviewEnv(val) {
  ST.overviewEnv = val || 'all';
  renderOverview();
}

function _buildFlowStatusMap(runs) {
  const histByFlow = {};
  const list = Array.isArray(runs) ? runs : [];
  for (const r of list) {
    const pid = String(r.manifest?.plan_id || '').trim();
    const pname = String(r.manifest?.plan_name || '').trim();
    const ts = String(r.manifest?.started_at || r.run_id || '');
    const entry = { ts, run: r, cls: reportStatusClass(r.summary, r) };
    const keys = Array.from(new Set([pid, pname].filter(Boolean)));
    for (const k of keys) {
      (histByFlow[k] = histByFlow[k] || []).push(entry);
    }
  }
  for (const arr of Object.values(histByFlow)) {
    arr.sort((a, b) => String(b.ts).localeCompare(String(a.ts)));
  }
  return histByFlow;
}

function _historyForFlow(fl, map) {
  const raw = map[fl.id] || map[fl.name] || [];
  const seen = new Set();
  const out = [];
  for (const item of raw) {
    const rid = item.run?.run_id || item.ts;
    if (seen.has(rid)) continue;
    seen.add(rid);
    out.push(item);
  }
  return out;
}

function _trendMeta(hist) {
  if (!hist || !hist.length) return { label: '未执行', cls: 'none' };
  const cur = hist[0].cls;
  if (hist.length === 1) return cur === 'pass' ? { label: '首次通过', cls: 'pass' } : { label: '首次失败', cls: 'fail' };
  const prev = hist[1].cls;
  if (prev !== 'pass' && cur === 'pass') return { label: '已修复', cls: 'fixed' };
  if (prev === 'pass' && cur !== 'pass') return { label: '新回归', cls: 'regressed' };
  return cur === 'pass' ? { label: '持续通过', cls: 'pass' } : { label: '持续失败', cls: 'fail' };
}

function openProjectSummaryReport() {
  if (!ST.projectId) { toast('请先选择项目'); return; }
  const qs = ST.overviewEnv && ST.overviewEnv !== 'all' ? `?env=${encodeURIComponent(ST.overviewEnv)}` : '';
  window.open(`/api/projects/${encodeURIComponent(ST.projectId)}/summary_report.html${qs}`, '_blank');
}

function downloadOfflineReportZip() {
  if (!ST.projectId) { toast('请先选择项目'); return; }
  const qs = ST.overviewEnv && ST.overviewEnv !== 'all' ? `?env=${encodeURIComponent(ST.overviewEnv)}` : '';
  const a = document.createElement('a');
  a.href = `/api/projects/${encodeURIComponent(ST.projectId)}/offline_report.zip${qs}`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => a.remove(), 500);
  toast('正在打包完整离线报告（含各流程详细报告与截图），请稍候...');
}

function openCategoryInFlows(cat) {
  ST.flowCategory = cat || 'all';
  switchView('flow');
  renderFlowList();
  toggleStudioPopover('flowPopover');
}

async function openFlowFromOverview(fid) {
  switchView('flow');
  await openFlow(fid);
}

async function openReportFromOverview(runId) {
  switchView('reports');
  await openReport(runId);
}

function renderOverview() {
  const el = document.getElementById('overviewContainer');
  if (!el) return;
  const projEl = document.getElementById('overviewProjLabel');
  if (projEl) projEl.textContent = ST.project ? `${ST.project.name} (${ST.projectId})` : '—';

  const flows = Array.isArray(ST.flows) ? ST.flows : [];
  const allRuns = Array.isArray(ST.reports) ? ST.reports : [];
  const scopes = Array.from(new Set(allRuns.map(r => _runScopeLabel(r)))).sort();
  if (ST.overviewEnv && ST.overviewEnv !== 'all' && !scopes.includes(ST.overviewEnv) && !ST.curEnv) {
    ST.overviewEnv = 'all';
  }
  const envSel = document.getElementById('ovEnvFilter');
  if (envSel) {
    const opts = [`<option value="all">全部环境 (${allRuns.length})</option>`];
    if (ST.overviewEnv && ST.overviewEnv !== 'all' && !scopes.includes(ST.overviewEnv)) {
      opts.push(`<option value="${esc(ST.overviewEnv)}" selected>${esc(ST.overviewEnv)} (0)</option>`);
    }
    scopes.forEach(sc => {
      const cnt = allRuns.filter(r => _runScopeLabel(r) === sc).length;
      opts.push(`<option value="${esc(sc)}" ${ST.overviewEnv === sc ? 'selected' : ''}>${esc(sc)} (${cnt})</option>`);
    });
    envSel.innerHTML = opts.join('');
  }
  const runs = (ST.overviewEnv && ST.overviewEnv !== 'all')
    ? allRuns.filter(r => (typeof _runMatchesEnvFilter === 'function' ? _runMatchesEnvFilter(r, ST.overviewEnv) : _runScopeLabel(r) === ST.overviewEnv))
    : allRuns;
  if (!flows.length) {
    el.innerHTML = `<div class="empty-state">当前项目还没有任何测试流程，点击「流程编排」新建或导入。</div>`;
    return;
  }

  const latestMap = _buildFlowStatusMap(runs);
  const destructiveCount = flows.filter(f => f.destructive).length;
  const normalCount = flows.length - destructiveCount;

  let passCount = 0, failCount = 0, neverCount = 0, fixedCount = 0, regressedCount = 0;
  const failedItems = [];
  const groups = {};

  for (const fl of flows) {
    const hist = _historyForFlow(fl, latestMap);
    const lr = hist[0] || null;
    const st = lr ? lr.cls : 'none';
    const trend = _trendMeta(hist);
    if (st === 'pass') passCount++;
    else if (st === 'none') neverCount++;
    else {
      failCount++;
      failedItems.push({ flow: fl, latest: lr, hist, trend });
    }
    if (trend.cls === 'fixed') fixedCount++;
    if (trend.cls === 'regressed') regressedCount++;
    const cat = fl.category || '其他';
    (groups[cat] = groups[cat] || []).push({ flow: fl, status: st, latest: lr, hist, trend });
  }

  const covered = passCount + failCount;
  const covPct = flows.length ? Math.round((covered / flows.length) * 100) : 0;
  const passPctOfRun = covered ? Math.round((passCount / covered) * 100) : 0;

  failedItems.sort((a, b) => String(b.latest.ts).localeCompare(String(a.latest.ts)));

  const failedHtml = failedItems.length ? `
    <div class="card card-pad" style="margin-bottom:14px;border-left:4px solid #dc2626">
      <div class="between" style="margin-bottom:10px">
        <div class="row"><b style="font-size:13.5px">最近失败项</b><span class="badge fail">${failedItems.length} 项</span></div>
        <span class="muted" style="font-size:11.5px">按最近运行时间倒序</span>
      </div>
      <div class="ov-fail-list">
        ${failedItems.slice(0, 6).map(({ flow, latest, trend }) => {
          const s = latest.run.summary || {};
          const when = String(latest.ts || '').replace('T', ' ').slice(0, 16);
          return `<div class="ov-fail-row">
            <div class="row" style="min-width:0;flex:1">
              <span class="ov-dot fail"></span>
              <b style="font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(flow.name || flow.id)}</b>
              <span class="badge" style="font-size:10px;padding:1px 6px">${esc(flow.category || '其他')}</span>
              ${trend.cls === 'regressed' ? '<span class="ov-trend regressed">新回归</span>' : (trend.cls === 'fail' ? '<span class="ov-trend fail">持续失败</span>' : '')}
              ${flow.destructive ? '<span class="badge fail" style="font-size:9.5px;padding:0 5px">破坏性</span>' : ''}
            </div>
            <div class="row" style="flex-shrink:0;gap:8px">
              <span class="muted mono" style="font-size:11px">${s.passed ?? 0}/${s.total ?? 0} · ${esc(when)}</span>
              <button class="btn btn-sm" onclick="openReportFromOverview(${q(latest.run.run_id)})">报告</button>
              <button class="btn btn-sm" onclick="openFlowFromOverview(${q(flow.id)})">编辑</button>
            </div>
          </div>`;
        }).join('')}
      </div>
    </div>` : '';

  const catOrder = ['接口与协议', '业务功能', '边界与异常', '持久化与恢复', '上位机 UI', '性能与压测', '破坏性隔离', '其他'];
  const sortedCats = Object.keys(groups).sort((a, b) => {
    const ia = catOrder.indexOf(a), ib = catOrder.indexOf(b);
    if (ia !== -1 || ib !== -1) return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    return a.localeCompare(b);
  });

  const catCardsHtml = sortedCats.map(cat => {
    const items = groups[cat];
    const p = items.filter(i => i.status === 'pass').length;
    const f = items.filter(i => i.status === 'fail' || i.status === 'warn').length;
    const u = items.length - p - f;
    const pw = (p / items.length) * 100;
    const fw = (f / items.length) * 100;
    const preview = items.slice(0, 5).map(({ flow, status, latest, hist, trend }) => {
      const dots = hist.slice(0, 5).reverse().map(h => `<span class="ov-hdot ${h.cls}" title="${esc(String(h.ts).replace('T', ' ').slice(0, 16))}"></span>`).join('');
      return `
      <div class="ov-flow-row" onclick="${latest ? `openReportFromOverview(${q(latest.run.run_id)})` : `openFlowFromOverview(${q(flow.id)})`}" title="${latest ? '查看最新报告' : '打开流程画布'}">
        <span class="ov-dot ${status}"></span>
        <span class="ov-flow-name">${esc(flow.name || flow.id)}</span>
        ${trend.cls === 'fixed' ? '<span class="ov-trend fixed">已修复</span>' : (trend.cls === 'regressed' ? '<span class="ov-trend regressed">新回归</span>' : '')}
        ${dots ? `<span class="ov-hdots" title="近 5 次历史">${dots}</span>` : ''}
        <span class="muted mono" style="font-size:10.5px;flex-shrink:0">${status === 'none' ? '未执行' : (status === 'pass' ? '通过' : '失败')}</span>
      </div>`;
    }).join('');
    const isDangerCat = cat === '破坏性隔离';
    return `<div class="ov-cat-card ${isDangerCat ? 'ov-cat-danger' : ''}">
      <div class="between">
        <div class="row" style="gap:6px">
          <b style="font-size:13.5px">${esc(cat)}</b>
          ${isDangerCat ? '<span class="badge fail" style="font-size:9.5px;padding:0 5px">默认跳过</span>' : ''}
        </div>
        <span class="badge">${items.length} 条</span>
      </div>
      <div class="ov-bar">
        <div class="ov-bar-seg pass" style="width:${pw.toFixed(1)}%"></div>
        <div class="ov-bar-seg fail" style="width:${fw.toFixed(1)}%"></div>
      </div>
      <div class="muted" style="font-size:11px;margin-bottom:6px">通过 <b style="color:var(--pass-ink)">${p}</b> · 失败 <b style="color:var(--fail-ink)">${f}</b> · 未执行 ${u}</div>
      <div class="ov-flow-list">${preview}</div>
      <div class="between" style="margin-top:8px;padding-top:8px;border-top:1px solid var(--line)">
        <span class="muted" style="font-size:10.5px">${items.length > 5 ? `其余 ${items.length - 5} 条用例` : `共 ${items.length} 条用例`}</span>
        <button class="btn btn-sm" style="padding:3px 9px;font-size:11px" onclick="openCategoryInFlows(${q(cat)})">全部 →</button>
      </div>
    </div>`;
  }).join('');

  el.innerHTML = `
    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">测试方案用例数</div>
        <div class="kpi-value">${flows.length}</div>
        <div class="kpi-sub">常规 ${normalCount} · 破坏性隔离 ${destructiveCount}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">已执行覆盖率</div>
        <div class="kpi-value">${covPct}%</div>
        <div class="kpi-sub">已跑 ${covered} / 共 ${flows.length} 条</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">最近一轮状态</div>
        <div class="kpi-value" style="color:${failCount ? 'var(--fail-ink)' : 'var(--pass-ink)'}">${passCount} 过 / ${failCount} 挂</div>
        <div class="kpi-sub">已执行通过率 ${passPctOfRun}% · 未执行 ${neverCount}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">较上次变化 / 历史</div>
        <div class="kpi-value" style="font-size:clamp(14px,1.25vw,19px)"><span style="color:var(--pass-ink)">${fixedCount} 修复</span> / <span style="color:var(--fail-ink)">${regressedCount} 回归</span></div>
        <div class="kpi-sub">累计运行 ${runs.length} 次（自动对比最近两次）</div>
      </div>
    </div>
    ${failedHtml}
    <div class="between" style="margin-bottom:10px">
      <b style="font-size:13.5px">分类汇总（${sortedCats.length} 类）</b>
      <span class="muted" style="font-size:11.5px">按分类展示执行覆盖与最新结果</span>
    </div>
    <div class="ov-cat-grid">${catCardsHtml}</div>
  `;
}
