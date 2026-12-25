/* ---------- Reports ---------- */
function setReportFilter(rf) {
  ST.reportFilter = rf;
  document.querySelectorAll('#reportFilterBar .pill-tab').forEach(b => b.classList.toggle('active', b.dataset.rf === rf));
  renderReportList();
}

function reportStatusClass(summary, runRec) {
  if (runRec && runRec.status_class) return runRec.status_class;
  const s = summary || {};
  if (s.status_class) return s.status_class;
  const st = String(s.status || (s.overall_passed ? 'passed' : 'failed')).toLowerCase();
  if (s.overall_passed === true && !s.teardown_failed) return 'pass';
  if (['cancelled', 'aborted', 'truncated'].includes(st)) return 'warn';
  return 'fail';
}

function setReportCategory(cat) {
  ST.reportCategory = cat || 'all';
  renderReportList();
}

function setReportSearch(val) {
  ST.reportSearch = String(val || '').trim().toLowerCase();
  renderReportList();
}

function _reportCategoryOf(r) {
  if (r?.category) return r.category;
  const pid = String(r?.manifest?.plan_id || r?.manifest?.plan_name || r?.run_id || '');
  const matched = (ST.flows || []).find(f => f.id === pid || f.name === r?.manifest?.plan_name);
  return matched?.category || '其他';
}

async function loadReports() {
  const listEl = document.getElementById('reportList');
  if (!listEl) return;
  const reqId = ++ST.reportReqSeq;
  const targetPid = ST.projectId;
  const repProj = document.getElementById('repProjLabel');
  if (repProj) repProj.textContent = ST.project ? `${ST.project.name} (${ST.projectId})` : '—';
  let rows = [];
  try {
    rows = await api(`/api/runs?project_id=${encodeURIComponent(targetPid)}`);
  } catch (e) { rows = []; }
  if (reqId !== ST.reportReqSeq || targetPid !== ST.projectId) return;
  ST.reports = rows;
  if (typeof syncEnvFiltersFromTopbar === 'function') syncEnvFiltersFromTopbar();
  else {
    renderReportList();
    if (ST.view === 'overview' && typeof renderOverview === 'function') renderOverview();
  }
}

function renderReportList() {
  const listEl = document.getElementById('reportList');
  if (!listEl) return;
  const catSel = document.getElementById('reportCatSelect');
  const cats = Array.from(new Set(ST.reports.map(r => _reportCategoryOf(r)))).sort();
  if (catSel) {
    const cur = ST.reportCategory || 'all';
    catSel.innerHTML = `<option value="all">全部分类</option>` + cats.map(c => `<option value="${esc(c)}" ${c === cur ? 'selected' : ''}>${esc(c)}</option>`).join('');
  }
  const envScope = ST.curEnv || '';
  const filtered = ST.reports.filter(r => {
    if (envScope && typeof _runMatchesEnvFilter === 'function' && !_runMatchesEnvFilter(r, envScope)) return false;
    const st = reportStatusClass(r.summary, r);
    if (ST.reportFilter === 'pass' && st !== 'pass') return false;
    if (ST.reportFilter === 'fail' && st === 'pass') return false;
    if (ST.reportCategory && ST.reportCategory !== 'all' && _reportCategoryOf(r) !== ST.reportCategory) return false;
    if (ST.reportSearch) {
      const hay = `${r.run_id || ''} ${r.manifest?.plan_name || ''} ${r.manifest?.plan_id || ''} ${_reportCategoryOf(r)}`.toLowerCase();
      if (!hay.includes(ST.reportSearch)) return false;
    }
    return true;
  });
  const cnt = document.getElementById('reportCountLabel');
  if (cnt) cnt.textContent = envScope ? `${filtered.length} / ${ST.reports.length} · ${envScope}` : `${filtered.length} / ${ST.reports.length}`;
  listEl.innerHTML = filtered.map(r => {
    const st = reportStatusClass(r.summary, r);
    const label = st === 'pass' ? 'PASS' : (st === 'warn' ? 'WARN' : 'FAIL');
    const title = r.manifest?.plan_name || r.manifest?.profile_name || r.run_id;
    const cat = _reportCategoryOf(r);
    const s = r.summary || {};
    const when = (r.manifest?.started_at || '').toString().replace('T', ' ').slice(0, 19);
    return `<div class="report-item st-${st} ${ST.curReport?.run_id === r.run_id ? 'active' : ''}" onclick="openReport(${q(r.run_id)})">
      <div class="between">
        <span class="flow-item-title" title="${esc(title)}">${esc(title)}</span>
        <span class="badge-solid ${st}">${label}</span>
      </div>
      <div class="between" style="margin-top:3px">
        <span class="flow-item-sub mono" style="margin-top:0">${esc(r.run_id)}</span>
        <span class="badge" style="font-size:9.5px;padding:0 5px">${esc(cat)}</span>
      </div>
      <div class="between" style="margin-top:4px">
        <span class="muted" style="font-size:10.5px">${esc(when)}</span>
        <span class="muted mono" style="font-size:10.5px">${s.passed ?? 0}/${s.total ?? 0} · ${s.pass_rate ?? 0}%</span>
      </div>
    </div>`;
  }).join('') || '<div class="empty-state" style="padding:18px 10px">暂无匹配的运行记录</div>';
}

async function openReport(runId) {
  try {
    ST.curReport = await api(`/api/runs/${encodeURIComponent(runId)}?project_id=${encodeURIComponent(ST.projectId)}`);
    ST.reportTab = 'steps';
    renderReportList();
    renderReportDetail(ST.curReport);
  } catch (e) { toast('加载报告失败: ' + e.message); }
}

function setReportTab(tab) {
  ST.reportTab = tab;
  if (ST.curReport) renderReportDetail(ST.curReport);
}

async function deleteReport(runId) {
  if (!runId) return;
  if (!window.confirm(`确认删除运行记录「${runId}」？删除后不可恢复，总览与汇总统计将自动重新计算。`)) return;
  try {
    await api(`/api/runs/${encodeURIComponent(runId)}?project_id=${encodeURIComponent(ST.projectId)}`, { method: 'DELETE' });
    if (ST.curReport?.run_id === runId) {
      ST.curReport = null;
      const el = document.getElementById('reportDetail');
      if (el) el.innerHTML = '<div class="empty-state">已删除该运行记录，请在左侧选择其他记录</div>';
    }
    await loadReports();
    if (typeof renderOverview === 'function') renderOverview();
    toast('已删除运行记录并刷新统计');
  } catch (e) {
    toast('删除失败: ' + e.message);
  }
}

function extractReportCharts(steps, metrics) {
  const out = [];
  for (const st of steps) {
    const cs = st?.meta?.charts;
    if (Array.isArray(cs)) out.push(...cs.filter(c => c && typeof c === 'object'));
  }
  const titles = new Set(out.map(c => String(c.title || '')));
  const groups = {};
  for (const m of metrics) {
    if (typeof m.value !== 'number' || !Number.isFinite(m.value) || !m.name) continue;
    (groups[m.name] ||= []).push(m);
  }
  for (const [name, items] of Object.entries(groups)) {
    if (items.length < 3 || [...titles].some(t => t.includes(name))) continue;
    const vals = items.map(i => Number(i.value));
    const unit = String(items[0].unit || '');
    out.push({
      type: 'line',
      title: `${name} 趋势曲线`,
      subtitle: `自动采集 · ${vals.length} 点`,
      unit,
      series: [{ name, x: vals.map((_, i) => i + 1), values: vals, color: '#2563eb' }],
      summary: `n=${vals.length} · min=${Math.min(...vals).toFixed(2)}${unit} · max=${Math.max(...vals).toFixed(2)}${unit}`,
    });
    if (vals.length >= 6) {
      out.push({ type: 'histogram', title: `${name} 分布直方图`, subtitle: `${vals.length} 样本`, unit, values: vals });
    }
  }
  return out;
}

function renderReportChartSvg(chart) {
  const palette = ['#2563eb', '#059669', '#d97706', '#dc2626', '#7c3aed', '#0891b2'];
  const W = 720, H = 220, pL = 54, pR = 18, pT = 22, pB = 34;
  const pW = W - pL - pR, pH = H - pT - pB;
  const ctype = String(chart.type || 'line').toLowerCase();
  if (ctype === 'histogram') {
    const vals = (chart.values || []).filter(v => Number.isFinite(Number(v))).map(Number);
    if (vals.length < 2) return '';
    const lo = Math.min(...vals), hi = Math.max(...vals) === lo ? lo + 1 : Math.max(...vals);
    const bins = Math.max(4, Math.min(20, chart.bins || 10));
    const bw = (hi - lo) / bins;
    const cnt = new Array(bins).fill(0);
    vals.forEach(v => { cnt[Math.min(bins - 1, Math.max(0, Math.floor((v - lo) / bw)))]++; });
    const mx = Math.max(...cnt, 1), barW = pW / bins;
    const bars = cnt.map((c, i) => {
      const bh = (c / mx) * pH;
      return `<rect x="${(pL + i * barW + 2).toFixed(1)}" y="${(pT + pH - bh).toFixed(1)}" width="${Math.max(2, barW - 4).toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="#3b82f6" fill-opacity="0.82"><title>${(lo + i * bw).toFixed(1)}~${(lo + (i + 1) * bw).toFixed(1)}: ${c}</title></rect>`;
    }).join('');
    return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">${bars}<line x1="${pL}" y1="${pT + pH}" x2="${W - pR}" y2="${pT + pH}" stroke="#94a3b8"/><text x="${pL}" y="${H - 10}" fill="#64748b" font-size="10.5">${lo.toFixed(1)}${esc(chart.unit || '')}</text><text x="${W - pR}" y="${H - 10}" text-anchor="end" fill="#64748b" font-size="10.5">${hi.toFixed(1)}${esc(chart.unit || '')}</text></svg>`;
  }
  if (ctype === 'bar') {
    const items = chart.items || [];
    if (!items.length) return '';
    const mx = Math.max(1, ...items.flatMap(i => [Number(i.baseline || 0), Number(i.current || 0)]));
    const gw = pW / items.length, bw = Math.min(28, gw * 0.34);
    const body = items.map((it, i) => {
      const cx = pL + (i + 0.5) * gw, bv = Number(it.baseline || 0), cv = Number(it.current || 0);
      const bh = (bv / mx) * pH, ch = (cv / mx) * pH, col = it.regressed ? '#dc2626' : '#059669';
      return `<rect x="${(cx - bw - 2).toFixed(1)}" y="${(pT + pH - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, bh).toFixed(1)}" fill="#94a3b8"><title>${esc(it.label)} 基线: ${bv}</title></rect><rect x="${(cx + 2).toFixed(1)}" y="${(pT + pH - ch).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.max(1, ch).toFixed(1)}" fill="${col}"><title>${esc(it.label)} 当前: ${cv}</title></rect><text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" fill="#334155" font-size="10">${esc(String(it.label || '').slice(0, 12))}</text>`;
    }).join('');
    return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">${body}<line x1="${pL}" y1="${pT + pH}" x2="${W - pR}" y2="${pT + pH}" stroke="#94a3b8"/></svg>`;
  }
  const series = (chart.series || []).filter(s => Array.isArray(s.values) && s.values.length);
  if (!series.length) return '';
  let allY = [], allX = [];
  series.forEach(s => {
    const xs = s.x || s.values.map((_, i) => i + 1);
    allY.push(...s.values.filter(v => Number.isFinite(Number(v))).map(Number));
    allX.push(...xs.map(Number));
  });
  if (chart.limit_max != null) allY.push(Number(chart.limit_max));
  const yLo = Math.min(...allY) > 0 && Math.min(...allY) < (Math.max(...allY) - Math.min(...allY)) * 0.45 ? 0 : Math.min(...allY);
  const yHi = Math.max(...allY) === yLo ? yLo + 1 : Math.max(...allY);
  const xLo = Math.min(...allX), xHi = Math.max(...allX) === xLo ? xLo + 1 : Math.max(...allX);
  const sx = x => pL + ((x - xLo) / (xHi - xLo)) * pW;
  const sy = y => pT + (1 - (y - yLo) / (yHi - yLo)) * pH;
  const grid = [0, 0.5, 1].map(t => {
    const v = yLo + (yHi - yLo) * t, yy = sy(v);
    return `<line x1="${pL}" y1="${yy.toFixed(1)}" x2="${W - pR}" y2="${yy.toFixed(1)}" stroke="#e2e8f0"/><text x="${pL - 6}" y="${(yy + 4).toFixed(1)}" text-anchor="end" fill="#64748b" font-size="10">${v.toFixed(1)}</text>`;
  }).join('');
  const lim = chart.limit_max != null ? `<line x1="${pL}" y1="${sy(Number(chart.limit_max)).toFixed(1)}" x2="${W - pR}" y2="${sy(Number(chart.limit_max)).toFixed(1)}" stroke="#dc2626" stroke-dasharray="5,4"/>` : '';
  const lines = series.map((s, idx) => {
    const col = s.color || palette[idx % palette.length];
    const xs = s.x || s.values.map((_, i) => i + 1);
    const pts = s.values.map((v, i) => `${sx(Number(xs[i])).toFixed(1)},${sy(Number(v)).toFixed(1)}`).join(' ');
    return `<polyline fill="none" stroke="${col}" stroke-width="1.9" points="${pts}"/>`;
  }).join('');
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">${grid}${lim}${lines}<line x1="${pL}" y1="${pT + pH}" x2="${W - pR}" y2="${pT + pH}" stroke="#94a3b8"/></svg>`;
}

function _compactActual(raw) {
  if (raw === null || raw === undefined || raw === '') return { summary: '—', full: '', expandable: false };
  let text = '';
  let parsed = null;
  if (typeof raw === 'object') {
    parsed = raw;
    try { text = JSON.stringify(raw, null, 2); } catch (e) { text = String(raw); }
  } else {
    text = String(raw);
    const trimmed = text.trim();
    if ((trimmed.startsWith('{') && trimmed.endsWith('}')) || (trimmed.startsWith('[') && trimmed.endsWith(']'))) {
      try {
        parsed = JSON.parse(trimmed);
        text = JSON.stringify(parsed, null, 2);
      } catch (e) {}
    }
  }
  if (parsed !== null) {
    if (Array.isArray(parsed)) {
      return { summary: `列表 · ${parsed.length} 项`, full: text, expandable: true };
    }
    const keys = Object.keys(parsed);
    const hints = [];
    for (const k of ['model', 'status', 'ok_rate_pct', 'passed', 'result', 'code', 'msg', 'count', 'total']) {
      if (parsed[k] !== undefined && typeof parsed[k] !== 'object') {
        hints.push(`${k}=${parsed[k]}`);
        if (hints.length >= 2) break;
      }
    }
    const summary = hints.length ? hints.join(' · ') : `详情对象 · ${keys.length} 字段`;
    return { summary, full: text, expandable: true };
  }
  const singleLine = text.replace(/\s+/g, ' ').trim();
  if (singleLine.length > 44 || text.includes('\n')) {
    return { summary: `${singleLine.slice(0, 42)}…`, full: text, expandable: true };
  }
  return { summary: singleLine, full: text, expandable: false };
}

function toggleStepDetail(id) {
  const row = document.getElementById(id);
  const btn = document.getElementById('btn_' + id);
  if (!row) return;
  const open = row.style.display !== 'none';
  row.style.display = open ? 'none' : 'table-row';
  if (btn) btn.textContent = open ? '展开详情 ▾' : '收起 ▴';
}

function copyFullOutput(id) {
  const pre = document.getElementById('pre_' + id);
  if (!pre) return;
  const txt = pre.textContent || '';
  if (navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(txt).then(() => toast('已复制完整输出')).catch(() => toast('复制失败'));
  }
}

function renderReportDetail(rec) {
  const el = document.getElementById('reportDetail');
  if (!el || !rec) return;
  const s = rec.summary || {};
  const steps = rec.steps || [];
  const metrics = rec.metrics || [];
  const diff = rec.diff || [];
  const charts = extractReportCharts(steps, metrics);
  const htmlBtn = rec.report_html_url
    ? `<a class="btn btn-sm" href="${esc(rec.report_html_url)}" target="_blank" style="text-decoration:none">打开离线 HTML ↗</a>`
    : '';
  const runId = rec.run_id || '';
  const delBtn = runId
    ? `<button type="button" class="btn btn-sm btn-danger" onclick="deleteReport(${q(runId)})">删除记录</button>`
    : '';

  let bodyHtml = '';
  if (ST.reportTab === 'charts') {
    bodyHtml = charts.length
      ? `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(460px,1fr));gap:12px">${charts.map(c => `<div style="border:1px solid #e2e8f0;border-radius:8px;padding:12px;background:#fcfdff"><div style="margin-bottom:6px;font-size:12.5px"><b>${esc(c.title || '图表')}</b>${c.subtitle ? ` <span class="muted">· ${esc(c.subtitle)}</span>` : ''}</div>${renderReportChartSvg(c)}${c.summary ? `<div class="mono muted" style="margin-top:6px;font-size:11px;background:#f8fafc;padding:4px 8px;border-radius:4px">${esc(c.summary)}</div>` : ''}</div>`).join('')}</div>`
      : `<div class="empty-state">本次运行无趋势图表（运行 perf.* 步骤或产生 ≥3 条同名测量指标后自动生成）</div>`;
  } else if (ST.reportTab === 'metrics') {
    bodyHtml = metrics.length
      ? `<table class="data-table"><thead><tr><th>步骤#</th><th>指标名</th><th>值</th><th>状态</th></tr></thead><tbody>${metrics.map(m => `<tr><td class="mono">${m.step_no}</td><td class="mono">${esc(m.name)}</td><td class="mono">${esc(m.value)} ${esc(m.unit || '')}</td><td>${m.passed === false ? '<span class="badge fail">越界</span>' : '<span class="badge pass">正常</span>'}</td></tr>`).join('')}</tbody></table>`
      : `<div class="empty-state">本次运行未采集测量指标</div>`;
  } else if (ST.reportTab === 'diff') {
    bodyHtml = diff.length
      ? `<table class="data-table"><thead><tr><th>资源</th><th>键</th><th>运行前</th><th>运行后</th></tr></thead><tbody>${diff.map(d => `<tr><td class="mono">${esc(d.resource || 'default')}</td><td class="mono">${esc(d.key || d.alias || '')}</td><td class="mono">${esc(d.before)}</td><td class="mono">${esc(d.after)}</td></tr>`).join('')}</tbody></table>`
      : `<div class="empty-state">运行前后状态一致，无配置变更</div>`;
  } else {
    bodyHtml = `<table class="data-table"><thead><tr><th>#</th><th>步骤 / 子用例</th><th>对照</th><th>期望</th><th>实际输出</th><th>状态</th><th>耗时</th><th>错误 / 附件</th></tr></thead><tbody>${steps.map((st, idx) => {
      const filesHtml = (st.saved_files || []).map(f => {
        const href = (st.saved_file_urls && st.saved_file_urls[f])
          || (runId ? `/api/runs/${encodeURIComponent(runId)}/files/${encodeURI(f)}?project_id=${encodeURIComponent(ST.projectId)}` : '#');
        const dispName = String(f).replace(/^files[\\/]/, '');
        const isImg = /\.(png|jpe?g|webp)$/i.test(String(f));
        const isJson = /\.json$/i.test(String(f));
        if (isImg) {
          return `<a href="${esc(href)}" target="_blank" style="display:inline-block;margin-top:4px"><img src="${esc(href)}" alt="${esc(dispName)}" style="max-height:54px;border:1px solid #cbd5e1;border-radius:4px;display:block"/></a>`;
        }
        if (isJson) {
          return `<button type="button" class="act-toggle-btn" style="margin-top:3px" onclick="openJsonTableModal(${q(href)},${q(dispName)})" title="以表格视图查看 JSON 附件">${esc(dispName)} (表格)</button>`;
        }
        return `<a href="${esc(href)}" target="_blank" style="font-size:11px;display:inline-block;margin-top:3px">${esc(dispName)}</a>`;
      }).join(' ');
      const skipped = st.passed === true && st.meta?.skipped === true;
      const isChild = !!(st.meta && st.meta.parent_node);
      const roleRaw = String(st.meta?.control_role || st.params?.control_role || (st.params?.expect_reject || st.params?.expected === 'NR' ? 'negative' : '')).toLowerCase();
      const roleHtml = roleRaw === 'positive'
        ? '<span class="badge pass">正对照</span>'
        : (roleRaw === 'negative' ? '<span class="badge warn">反对照</span>' : '<span class="muted">—</span>');
      const expText = st.meta?.expected != null && st.meta.expected !== ''
        ? String(st.meta.expected)
        : (st.params?.expect_reject ? '拒绝(保持原值)'
          : (st.params?.expect_no_reply ? '无返回'
            : (st.params?.expected != null && st.params.expected !== '' ? `${st.params.expect_op || 'eq'}: ${st.params.expected}`
              : (st.params?.max_ratio != null ? `${st.params.color || ''} ≤ ${(Number(st.params.max_ratio)*100).toFixed(2)}%`
                : (st.params?.min_diff_ratio != null && st.params?.expect_changed ? `变化 ≥ ${(Number(st.params.min_diff_ratio)*100).toFixed(2)}%` : '')))));
      const rowCls = st.passed ? (skipped ? 'row-skip' : '') : 'row-fail';
      const statusBadge = skipped ? '<span class="badge-solid skip">SKIP</span>' : (st.passed ? '<span class="badge-solid pass">PASS</span>' : '<span class="badge-solid fail">FAIL</span>');
      const indent = isChild ? '<span class="mono muted" style="margin-left:10px">└─ </span>' : '';
      const branch = st.branch && !String(st.branch).startsWith('main') ? `<div class="mono muted" style="font-size:10px">${esc(st.branch)}</div>` : '';
      const act = _compactActual(st.actual);
      const detId = `stepdet_${idx}`;
      const actualCell = act.expandable
        ? `<div class="act-compact"><span class="act-summary" title="${esc(act.summary)}">${esc(act.summary)}</span><button type="button" class="act-toggle-btn" id="btn_${detId}" onclick="toggleStepDetail('${detId}')">展开详情 ▾</button></div>`
        : `<span class="mono" style="font-size:11.5px">${esc(act.summary)}</span>`;
      const detailRow = act.expandable
        ? `<tr id="${detId}" class="detail-expand-row" style="display:none"><td colspan="8"><div class="detail-expand-box"><div class="between" style="margin-bottom:6px"><span class="muted" style="font-size:11px">第 ${st.step_no} 步完整实际输出</span><button type="button" class="btn btn-sm" style="padding:2px 8px;font-size:10.5px" onclick="copyFullOutput('${detId}')">复制</button></div><pre id="pre_${detId}" class="mono detail-pre">${esc(act.full)}</pre></div></td></tr>`
        : '';
      const rawLbl = String(st.label || st.action || '');
      let dispLbl = rawLbl;
      if (rawLbl.includes('{{')) {
        const tgt = String(st.params?.target || st.params?.attr || '').trim();
        if (tgt) {
          dispLbl = rawLbl.replaceAll('{{alias}}', tgt).replaceAll('{{target}}', tgt);
          if (st.params?.value !== undefined) dispLbl = dispLbl.replaceAll('{{value}}', String(st.params.value));
          if (dispLbl.includes('{{')) dispLbl = st.params?.value !== undefined ? `${tgt} ← ${st.params.value}` : tgt;
        }
      }
      return `<tr class="${rowCls}"${isChild ? ' style="background:#fafbfc"' : ''}><td class="mono" style="white-space:nowrap">${st.step_no}</td><td style="min-width:170px">${indent}<b>${esc(dispLbl)}</b>${branch}<div class="mono muted" style="font-size:10.5px">${esc(st.action)}</div></td><td style="white-space:nowrap">${roleHtml}</td><td class="mono" style="max-width:150px;word-break:break-word;font-size:11px">${esc(expText.slice(0, 80))}</td><td style="max-width:240px">${actualCell}</td><td style="white-space:nowrap">${statusBadge}</td><td class="mono" style="white-space:nowrap">${st.duration_ms}ms</td><td style="font-size:11px;color:#b91c1c;min-width:130px;word-break:break-word">${esc(st.error || '')} ${filesHtml}</td></tr>${detailRow}`;
    }).join('')}</tbody></table>`;
  }

  const tdAlert = s.teardown_failed
    ? `<div style="padding:10px 12px;margin-bottom:12px;background:#fef2f2;border:1px solid #fecaca;border-radius:8px;color:#991b1b;font-size:12.5px"><b>⚠ 清理阶段 (teardown) 存在失败：</b>目标环境可能残留测试脏数据，请检查标记为 <code>teardown</code> 的步骤。</div>`
    : '';
  const st = reportStatusClass(s, rec);
  const stBadge = String(s.status || (s.overall_passed ? 'passed' : 'failed')).toUpperCase();
  el.innerHTML = `
    <div class="between" style="margin-bottom:14px">
      <div style="min-width:0">
        <h3 style="margin:0;font-size:16px">${esc(rec.manifest?.plan_name || rec.manifest?.profile_name || rec.run_id)}</h3>
        <div class="muted mono" style="font-size:11px;margin-top:3px">${esc(rec.run_id)}</div>
      </div>
      <div class="row">
        ${htmlBtn}
        ${delBtn}
        <span class="badge-solid ${st}">${esc(stBadge)}</span>
        <span class="badge ${st === 'pass' ? 'pass' : (st === 'warn' ? 'warn' : 'fail')}">通过率 ${s.pass_rate ?? 0}%</span>
      </div>
    </div>
    ${tdAlert}
    <div class="kpi-grid" style="margin-bottom:14px">
      <div class="kpi-card"><div class="kpi-label">总步骤</div><div class="kpi-value">${s.total ?? steps.length}</div></div>
      <div class="kpi-card"><div class="kpi-label">通过</div><div class="kpi-value" style="color:var(--pass-ink)">${s.passed ?? 0}</div></div>
      <div class="kpi-card"><div class="kpi-label">失败</div><div class="kpi-value" style="color:var(--fail-ink)">${s.failed ?? 0}</div></div>
      <div class="kpi-card"><div class="kpi-label">总耗时</div><div class="kpi-value">${s.duration_ms ?? 0}<span style="font-size:12px;font-weight:500">ms</span></div></div>
    </div>
    <div class="between" style="margin-bottom:12px">
      <div class="pill-bar">
        <button class="pill-tab ${ST.reportTab === 'steps' ? 'active' : ''}" onclick="setReportTab('steps')">步骤明细 (${steps.length})</button>
        <button class="pill-tab ${ST.reportTab === 'charts' ? 'active' : ''}" onclick="setReportTab('charts')">图表 (${charts.length})</button>
        <button class="pill-tab ${ST.reportTab === 'metrics' ? 'active' : ''}" onclick="setReportTab('metrics')">测量指标 (${metrics.length})</button>
        <button class="pill-tab ${ST.reportTab === 'diff' ? 'active' : ''}" onclick="setReportTab('diff')">状态 Diff (${diff.length})</button>
      </div>
    </div>
    <div style="overflow-x:auto">${bodyHtml}</div>`;
}

