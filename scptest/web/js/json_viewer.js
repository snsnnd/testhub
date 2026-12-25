/* ---------- Generic JSON Table Viewer ---------- */
const JV = {
  url: '',
  filename: '',
  rawData: null,
  rawText: '',
  mode: 'table', // 'table' | 'raw'
  datasets: [],
  activeIdx: 0,
  search: '',
  catFilter: 'all',
  statusFilter: 'all',
  page: 1,
  pageSize: 100,
  groupMode: 'auto', // 'grouped' | 'flat' | 'auto'
  openGroups: new Set(),
  showAllGroups: new Set(),
  sortCol: '',
  sortDir: 1,
};

const JV_ZH = {
  tested_params: '测试参数数',
  skipped_readonly: '跳过只读项',
  skipped_dangerous: '跳过高危项',
  total_cases: '总用例数',
  rejected_ok: '正常拦截数',
  accepted_count: '直接接受数',
  coerced_count: '静默改写数',
  crashed: '是否崩溃',
  alive_model: '存活型号',
  restored_count: '已恢复数',
  final_drift: '最终漂移',
  accepted_by_kind: '接受分类统计',
  coerced_by_kind: '改写分类统计',
  accepted_samples: '直接接受样本',
  coerced_samples: '静默改写样本',
  conn_errors: '连接异常',
  total: '总次数',
  ok_count: '成功次数',
  nr_count: '未识别次数',
  timeout_count: '超时次数',
  error_count: '错误次数',
  ok_rate_pct: '成功率 (%)',
  throughput_fps: '吞吐率 (fps)',
  missed_ticks: '漏拍次数',
  elapsed_s: '总耗时 (s)',
  p50_ms: 'P50 耗时 (ms)',
  p95_ms: 'P95 耗时 (ms)',
  p99_ms: 'P99 耗时 (ms)',
  avg_ms: '平均耗时 (ms)',
  max_ms: '最大耗时 (ms)',
  std_ms: '标准差 (ms)',
  alias: '参数别名',
  kind: '数据类型',
  before: '修改前',
  bad: '测试输入值',
  after: '修改后',
  logs: '设备日志',
  status: '状态',
  err: '错误信息',
  error: '错误信息',
  passed: '是否通过',
  ok: '是否正常',
  name: '名称',
  label: '标题',
  expected: '期望结果',
  actual: '实际结果',
  duration_ms: '耗时 (ms)',
  elapsed_ms: '耗时 (ms)',
  result: '结果',
  code: '返回码',
  msg: '消息',
  value: '值',
  key: '字段名',
  index: '序号',
  int: '整数',
  float: '小数',
  str: '文本',
  regex: '正则',
  hex: '十六进制',
  ip: 'IP 地址',
  model: '型号',
  data_proto: '协议',
  dev_data_port: '设备端口',
  host_ip: '主机 IP',
  host_port: '主机端口',
  raw: '原始报文',
  bool: '布尔',
};

function _jvLabel(k) {
  return JV_ZH[String(k)] || String(k);
}

function _jvFormatCell(val) {
  if (val === null || val === undefined || val === '') return { text: '—', kind: 'empty', raw: '' };
  if (typeof val === 'boolean') return { text: val ? '是' : '否', kind: val ? 'bool-true' : 'bool-false', raw: String(val) };
  if (typeof val === 'number') return { text: String(val), kind: 'num', raw: String(val) };
  if (typeof val === 'string') return { text: JV_ZH[val] || val, kind: 'str', raw: val };
  if (Array.isArray(val)) {
    if (!val.length) return { text: '[]', kind: 'empty', raw: '[]' };
    if (val.every(x => x === null || typeof x !== 'object')) {
      const joined = val.join(', ');
      return { text: joined, kind: 'str', raw: joined };
    }
    return { text: `[${val.length} 项]`, kind: 'obj', raw: JSON.stringify(val, null, 2) };
  }
  const keys = Object.keys(val);
  if (!keys.length) return { text: '{}', kind: 'empty', raw: '{}' };
  const preview = keys.slice(0, 3).map(k => {
    const v = val[k];
    const sv = (v !== null && typeof v === 'object') ? '{...}' : String(v);
    return `${k}: ${sv}`;
  }).join(' · ');
  return { text: keys.length > 3 ? `${preview} …` : preview, kind: 'obj', raw: JSON.stringify(val, null, 2) };
}

function _jvIsObjArray(v) {
  return Array.isArray(v) && v.length > 0 && v.every(x => x && typeof x === 'object' && !Array.isArray(x));
}

function _jvExtractDatasets(data) {
  const summary = [];
  const datasets = [];

  if (Array.isArray(data)) {
    if (_jvIsObjArray(data)) {
      datasets.push({ name: '数据列表', rows: data });
    } else {
      datasets.push({
        name: '数据列表',
        rows: data.map((v, i) => ({ index: i + 1, value: v })),
      });
    }
    return { summary, datasets };
  }

  if (!data || typeof data !== 'object') {
    datasets.push({ name: '值', rows: [{ value: data }] });
    return { summary, datasets };
  }

  const objEntries = [];
  const scalarRows = [];
  for (const [k, v] of Object.entries(data)) {
    if (_jvIsObjArray(v)) {
      datasets.push({ name: k, rows: v });
    } else if (v && typeof v === 'object' && !Array.isArray(v)) {
      objEntries.push({ name: k, obj: v });
    } else if (Array.isArray(v)) {
      if (v.length) {
        scalarRows.push({ key: k, value: v.length > 20 ? `[${v.length} 项]` : v.join(', '), _raw: v });
      } else {
        summary.push({ k, v: '[]' });
      }
    } else {
      summary.push({ k, v });
      scalarRows.push({ key: k, value: v });
    }
  }

  // Sub-objects with uniform case structure (e.g. suite_i / suite_g)
  if (objEntries.length) {
    const asCaseRows = [];
    let nestedArrays = 0;
    for (const { name, obj } of objEntries) {
      const innerArrs = Object.entries(obj).filter(([, vv]) => _jvIsObjArray(vv));
      if (innerArrs.length) {
        nestedArrays++;
        for (const [ak, av] of innerArrs) {
          datasets.push({ name: `${name}.${ak}`, rows: av });
        }
      }
      const row = { 项: name };
      for (const [fk, fv] of Object.entries(obj)) {
        if (!_jvIsObjArray(fv)) row[fk] = fv;
      }
      asCaseRows.push(row);
    }
    if (asCaseRows.length) {
      datasets.unshift({ name: nestedArrays ? '汇总项' : '明细项', rows: asCaseRows });
    }
  }

  if (scalarRows.length && !datasets.length) {
    datasets.push({ name: '字段汇总', rows: scalarRows.map(r => ({ 字段: r.key, 值: r.value })) });
  } else if (scalarRows.length && scalarRows.some(r => r._raw)) {
    datasets.push({ name: '标量汇总', rows: scalarRows.map(r => ({ 字段: r.key, 值: r._raw ?? r.value })) });
  }

  return { summary, datasets };
}

function _jvCollectColumns(rows) {
  const seen = new Set();
  const cols = [];
  for (const r of rows) {
    if (r && typeof r === 'object') {
      for (const k of Object.keys(r)) {
        if (!seen.has(k)) { seen.add(k); cols.push(k); }
      }
    }
  }
  return cols;
}

function _jvStatusBadge(col, val) {
  const c = col.toLowerCase();
  if (typeof val === 'boolean' && /(pass|ok|crash|fail|error|match|regress|enabled)/.test(c)) {
    const isBad = /(crash|fail|error|regress)/.test(c) ? val : !val;
    return `<span class="badge ${isBad ? 'fail' : 'pass'}">${val ? '是' : '否'}</span>`;
  }
  if (typeof val === 'string' && /^(pass|passed|ok|fail|failed|error|warn|skip|skipped|nr)$/i.test(val.trim())) {
    const lv = val.trim().toLowerCase();
    const mapTxt = { pass: '通过', passed: '通过', ok: '正常', fail: '失败', failed: '失败', error: '错误', warn: '警告', skip: '跳过', skipped: '跳过', nr: '未识别' };
    const cls = (lv === 'pass' || lv === 'passed' || lv === 'ok') ? 'pass' : ((lv === 'warn' || lv === 'nr') ? 'warn' : (lv.startsWith('skip') ? '' : 'fail'));
    return `<span class="badge ${cls}">${esc(mapTxt[lv] || val)}</span>`;
  }
  return null;
}

function _jvSmartDetailHtml(rawVal) {
  let parsed = null;
  if (rawVal && typeof rawVal === 'object') {
    parsed = rawVal;
  } else if (typeof rawVal === 'string') {
    const t = rawVal.trim();
    if ((t.startsWith('[') && t.endsWith(']')) || (t.startsWith('{') && t.endsWith('}'))) {
      try { parsed = JSON.parse(t); } catch (e) {}
    }
  }
  if (Array.isArray(parsed) && parsed.length && parsed.every(x => x && typeof x === 'object' && !Array.isArray(x))) {
    const cols = _jvCollectColumns(parsed);
    return `<div style="overflow-x:auto"><table class="data-table jv-table" style="font-size:11.5px"><thead><tr><th>#</th>${cols.map(k => `<th title="${esc(k)}">${esc(_jvLabel(k))}</th>`).join('')}</tr></thead><tbody>${parsed.map((o, i) => `<tr><td class="mono muted">${i + 1}</td>${cols.map(k => `<td class="mono">${esc(typeof o[k] === 'object' && o[k] !== null ? JSON.stringify(o[k]) : (o[k] ?? '—'))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  }
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    return `<table class="data-table" style="font-size:11.5px"><thead><tr><th style="width:160px">字段</th><th>值</th></tr></thead><tbody>${Object.entries(parsed).map(([k, v]) => `<tr><td title="${esc(k)}">${esc(_jvLabel(k))}</td><td class="mono">${esc(typeof v === 'object' && v !== null ? JSON.stringify(v) : (v ?? '—'))}</td></tr>`).join('')}</tbody></table>`;
  }
  return `<pre class="mono detail-pre">${esc(typeof rawVal === 'string' ? rawVal : JSON.stringify(rawVal, null, 2))}</pre>`;
}

function _jvToggleInlineRow(rowId, btnId, otherBtnId, ev) {
  if (ev) ev.stopPropagation();
  const tr = document.getElementById(rowId);
  if (!tr) return;
  const isOpen = tr.style.display !== 'none';
  tr.style.display = isOpen ? 'none' : 'table-row';
  const b1 = btnId ? document.getElementById(btnId) : null;
  const b2 = otherBtnId ? document.getElementById(otherBtnId) : null;
  if (b1) b1.textContent = isOpen ? '详情' : '收起';
  if (b2) b2.textContent = isOpen ? '详情' : '收起';
}

function _jvOpenNestedCell(rowId, col, rIdx, ev) {
  if (ev) ev.stopPropagation();
  const tr = document.getElementById(rowId);
  if (!tr) return;
  const isOpen = tr.style.display !== 'none' && tr.dataset.activeCol === col;
  if (isOpen) {
    tr.style.display = 'none';
    tr.dataset.activeCol = '';
    return;
  }
  const ds = JV.datasets[JV.activeIdx];
  if (!ds) return;
  const rows = _jvFilteredRows(ds.rows);
  const val = rows[rIdx]?.[col];
  const box = tr.querySelector('.detail-expand-box');
  if (box) {
    box.innerHTML = `<div class="between" style="margin-bottom:6px"><b style="font-size:11.5px">${esc(_jvLabel(col))}</b><button type="button" class="btn btn-sm" style="padding:1px 7px;font-size:10.5px" onclick="document.getElementById('${rowId}').style.display='none'">收起</button></div>${_jvSmartDetailHtml(val)}`;
  }
  tr.dataset.activeCol = col;
  tr.style.display = 'table-row';
}

function _jvFilteredRows(rows) {
  let out = rows.slice();
  if (JV.catFilter && JV.catFilter !== 'all') {
    out = out.filter(r => String(r?.['分类'] ?? r?.cat ?? r?.category ?? '') === JV.catFilter);
  }
  if (JV.statusFilter && JV.statusFilter !== 'all') {
    out = out.filter(r => String(r?.['状态'] ?? r?.status ?? '') === JV.statusFilter);
  }
  const qv = JV.search.trim().toLowerCase();
  if (qv) {
    out = out.filter(r => JSON.stringify(r).toLowerCase().includes(qv));
  }
  if (JV.sortCol) {
    const col = JV.sortCol;
    const dir = JV.sortDir;
    out.sort((a, b) => {
      const av = a?.[col], bv = b?.[col];
      if (av === bv) return 0;
      if (av === undefined || av === null) return 1;
      if (bv === undefined || bv === null) return -1;
      if (typeof av === 'number' && typeof bv === 'number') return (av - bv) * dir;
      return String(av).localeCompare(String(bv), 'zh-CN', { numeric: true }) * dir;
    });
  }
  return out;
}

function setJvTab(idx) {
  JV.activeIdx = idx;
  JV.catFilter = 'all';
  JV.statusFilter = 'all';
  JV.page = 1;
  JV.groupMode = 'auto';
  JV.openGroups = new Set();
  JV.showAllGroups = new Set();
  JV.sortCol = '';
  JV.sortDir = 1;
  renderJsonViewerBody();
}

function setJvMode(mode) {
  JV.mode = mode;
  renderJsonViewerBody();
}

function setJvSearch(val) {
  JV.search = val;
  JV.page = 1;
  _jvRenderTableOnly();
}

function setJvCat(val) {
  JV.catFilter = val || 'all';
  JV.page = 1;
  _jvRenderTableOnly();
}

function setJvStatus(val) {
  JV.statusFilter = val || 'all';
  JV.page = 1;
  _jvRenderTableOnly();
}

function goJvPage(delta) {
  JV.page += delta;
  _jvRenderTableOnly();
}

function sortJvCol(col) {
  if (JV.sortCol === col) JV.sortDir = -JV.sortDir;
  else { JV.sortCol = col; JV.sortDir = 1; }
  renderJsonViewerBody();
}

function exportJvCsv() {
  const ds = JV.datasets[JV.activeIdx];
  if (!ds || !ds.rows.length) { toast('没有可导出的数据'); return; }
  const qcsv = (v) => '"' + String(v === null || v === undefined ? '' : (typeof v === 'object' ? JSON.stringify(v) : v)).replace(/"/g, '""') + '"';
  const baseName = String(JV.filename || 'data').replace(/\.(json|csv)$/i, '');
  const rows = _jvFilteredRows(ds.rows);
  const cols = _jvCollectColumns(ds.rows).filter(c => !['详细报告', 'report_url', 'run_id', '运行ID'].includes(c));
  const lines = [['序号', ...cols.map(c => _jvLabel(c))].map(qcsv).join(',')];
  rows.forEach((r, idx) => lines.push([idx + 1, ...cols.map(c => r?.[c])].map(qcsv).join(',')));
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${baseName}_完整明细_${rows.length}条.csv`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  toast(`已导出 ${rows.length} 条完整测试用例明细 CSV`);
}

function copyJvRaw() {
  if (navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(JV.rawText || '').then(() => toast('已复制原始 JSON')).catch(() => toast('复制失败'));
  }
}

function _jvCanGroup(ds) {
  if (!ds || !Array.isArray(ds.rows) || !ds.rows.length) return false;
  const r0 = ds.rows[0];
  return r0 && typeof r0 === 'object' && ('所属流程' in r0) && ('步骤号' in r0);
}

function _jvIsGrouped(ds) {
  if (!_jvCanGroup(ds)) return false;
  return JV.groupMode === 'auto' ? true : JV.groupMode === 'grouped';
}

function setJvGroupMode(m) {
  JV.groupMode = m;
  renderJsonViewerBody();
}

function toggleJvGroup(name) {
  if (JV.openGroups.has(name)) JV.openGroups.delete(name);
  else JV.openGroups.add(name);
  _jvRenderTableOnly();
}

function toggleJvGroupAllSteps(name, ev) {
  if (ev) ev.stopPropagation();
  if (JV.showAllGroups.has(name)) JV.showAllGroups.delete(name);
  else JV.showAllGroups.add(name);
  _jvRenderTableOnly();
}

function expandAllJvGroups(open) {
  const ds = JV.datasets[JV.activeIdx];
  if (!ds) return;
  if (open) ds.rows.forEach(r => { if (r?.['所属流程']) JV.openGroups.add(String(r['所属流程'])); });
  else JV.openGroups.clear();
  _jvRenderTableOnly();
}

function _jvRenderGrouped(area, cntEl, ds) {
  const pgBar = document.getElementById('jvPagerBar');
  if (pgBar) pgBar.style.display = 'none';
  const map = new Map();
  for (const r of ds.rows) {
    const fn = String(r?.['所属流程'] || '未分组');
    if (!map.has(fn)) {
      map.set(fn, {
        name: fn,
        cat: String(r?.['分类'] || '其他'),
        reportUrl: String(r?.['详细报告'] || ''),
        steps: [],
      });
    }
    map.get(fn).steps.push(r);
  }
  const qv = JV.search.trim().toLowerCase();
  const groups = [];
  for (const g of map.values()) {
    const p = g.steps.filter(s => s['状态'] === '通过').length;
    const f = g.steps.filter(s => s['状态'] === '失败').length;
    const sk = g.steps.filter(s => s['状态'] === '跳过').length;
    g.passed = p; g.failed = f; g.skipped = sk;
    g.status = f > 0 ? '失败' : '通过';
    if (JV.catFilter !== 'all' && g.cat !== JV.catFilter) continue;
    if (JV.statusFilter !== 'all' && g.status !== JV.statusFilter) continue;
    if (qv) {
      const headMatch = `${g.cat} ${g.name}`.toLowerCase().includes(qv);
      const matchedSteps = g.steps.filter(s => JSON.stringify(s).toLowerCase().includes(qv));
      if (!headMatch && !matchedSteps.length) continue;
      g.visibleSteps = headMatch ? g.steps : matchedSteps;
      g.autoOpen = true;
    } else {
      g.visibleSteps = g.steps;
      g.autoOpen = false;
    }
    groups.push(g);
  }
  if (cntEl) cntEl.textContent = `共 ${groups.length} 个流程`;

  area.innerHTML = groups.map((g, gi) => {
    const isOpen = JV.openGroups.has(g.name) || g.autoOpen;
    const showAll = JV.showAllGroups.has(g.name) || !!qv;
    const stCls = g.failed > 0 ? 'fail' : 'pass';
    let bodyHtml = '';
    if (isOpen) {
      const failedSteps = g.visibleSteps.filter(s => s['状态'] === '失败');
      const MAX_INLINE = 25;
      let vis = g.visibleSteps;
      let notice = '';
      if (!showAll && g.visibleSteps.length > MAX_INLINE) {
        const head = g.visibleSteps.filter(s => s['状态'] !== '失败').slice(0, 10);
        vis = [...failedSteps, ...head];
        notice = `<span>默认显示失败步 (${failedSteps.length}) 与前 10 步，其余 ${g.visibleSteps.length - vis.length} 步已折叠</span><button type="button" class="act-toggle-btn" onclick="toggleJvGroupAllSteps(${q(g.name)}, event)">展开全部 ${g.visibleSteps.length} 步</button>`;
      } else if (g.visibleSteps.length > MAX_INLINE) {
        notice = `<span>已展开全部 ${g.visibleSteps.length} 步</span><button type="button" class="act-toggle-btn" onclick="toggleJvGroupAllSteps(${q(g.name)}, event)">收起至摘要</button>`;
      }
      const rowsHtml = vis.map((r, si) => {
        const rowCls = r['状态'] === '失败' ? 'row-fail' : (r['状态'] === '跳过' ? 'row-skip' : '');
        const detId = `jvgd_${gi}_${si}`;
        const actBtnId = `jvga_${gi}_${si}`;
        const errBtnId = `jvge_${gi}_${si}`;
        const actRaw = r['实际输出'];
        const errRaw = r['错误信息'];
        const actFmt = _jvFormatCell(actRaw);
        const errFmt = _jvFormatCell(errRaw);
        const actLong = actFmt.kind === 'obj' || actFmt.text.length > 42;
        const errLong = errFmt.text.length > 34;
        const hasDet = actLong || errLong;
        const actCell = actLong
          ? `<div class="act-compact"><span class="act-summary" title="${esc(actFmt.text.slice(0, 200))}">${esc(actFmt.text.slice(0, 38))}…</span><button type="button" id="${actBtnId}" class="act-toggle-btn" onclick="_jvToggleInlineRow('${detId}','${actBtnId}','${errBtnId}', event)">详情</button></div>`
          : `<span class="mono" style="font-size:11.5px">${esc(actFmt.text)}</span>`;
        const errCell = errRaw
          ? (errLong
              ? `<div class="act-compact"><span class="err-summary" title="${esc(errFmt.text)}">${esc(errFmt.text.slice(0, 30))}…</span><button type="button" id="${errBtnId}" class="act-toggle-btn" onclick="_jvToggleInlineRow('${detId}','${actBtnId}','${errBtnId}', event)">详情</button></div>`
              : `<span style="color:#b91c1c;font-size:11.5px">${esc(errFmt.text)}</span>`)
          : '<span class="muted">—</span>';
        const stBadge = _jvStatusBadge('状态', r['状态']) || esc(r['状态']);
        const detParts = [];
        if (actLong) detParts.push(`<div><div style="font-size:11px;font-weight:700;color:var(--ink-2);margin-bottom:4px">实际输出</div>${_jvSmartDetailHtml(actRaw)}</div>`);
        if (errLong) detParts.push(`<div style="margin-top:${actLong ? 8 : 0}px"><div style="font-size:11px;font-weight:700;color:#b91c1c;margin-bottom:4px">错误信息</div><pre class="mono detail-pre" style="color:#991b1b;background:#fff8f8;border:1px solid #fecaca;padding:6px 8px;border-radius:6px">${esc(errFmt.text)}</pre></div>`);
        const detRow = hasDet
          ? `<tr id="${detId}" class="detail-expand-row" style="display:none"><td colspan="7"><div class="detail-expand-box">${detParts.join('')}</div></td></tr>`
          : '';
        return `<tr class="${rowCls}"><td class="mono muted">${esc(r['步骤号'])}</td><td><b>${esc(r['测试用例'])}</b></td><td class="mono" style="font-size:11px;min-width:96px">${esc(r['期望'] || '—')}</td><td style="max-width:220px">${actCell}</td><td style="white-space:nowrap">${stBadge}</td><td class="mono" style="white-space:nowrap">${esc(r['耗时(ms)'])}ms</td><td style="max-width:220px">${errCell}</td></tr>${detRow}`;
      }).join('');
      const sumBar = `<div class="fg-sum-bar"><span>共 <b>${g.steps.length}</b> 步 · 通过 <b style="color:var(--pass-ink)">${g.passed}</b> · 失败 <b style="color:var(--fail-ink)">${g.failed}</b> · 跳过 ${g.skipped}</span><span class="row" style="gap:6px">${notice}</span></div>`;
      bodyHtml = `<div class="fg-body">${sumBar}<div style="overflow-x:auto;border:1px solid var(--line);border-radius:8px"><table class="data-table jv-table" style="font-size:11.5px;min-width:860px"><thead><tr><th style="width:42px">#</th><th style="min-width:170px">步骤 / 子用例</th><th style="min-width:96px">期望</th><th style="min-width:160px">实际输出</th><th style="width:62px">状态</th><th style="width:72px">耗时</th><th style="min-width:160px">错误信息</th></tr></thead><tbody>${rowsHtml}</tbody></table></div></div>`;
    }
    const rptLink = g.reportUrl ? `<a href="${esc(g.reportUrl)}" target="_blank" onclick="event.stopPropagation()" style="color:#2563eb;text-decoration:none;font-size:11.5px;white-space:nowrap">详细报告 ↗</a>` : '';
    return `<div class="fg-card ${g.failed > 0 ? 'fg-fail' : ''}">
      <div class="fg-head" onclick="toggleJvGroup(${q(g.name)})">
        <div class="fg-title">
          <span class="fg-caret">${isOpen ? '▾' : '▸'}</span>
          <span class="badge ${stCls}">${g.status}</span>
          <b style="font-size:12.5px">${esc(g.name)}</b>
          <span class="badge" style="font-size:10px">${esc(g.cat)}</span>
        </div>
        <div class="fg-meta">
          <span class="mono">${g.passed}/${g.steps.length} 通过</span>
          ${rptLink}
        </div>
      </div>
      ${bodyHtml}
    </div>`;
  }).join('') || '<div class="empty-state">无匹配的流程</div>';
  area.style.border = 'none';
}

function _jvOpenGroupedCell(groupName, visIdx, col, ev) {
  if (ev) ev.stopPropagation();
  const ds = JV.datasets[JV.activeIdx];
  if (!ds) return;
  const qv = JV.search.trim().toLowerCase();
  const steps = ds.rows.filter(r => String(r?.['所属流程'] || '') === groupName);
  const filtered = qv && !groupName.toLowerCase().includes(qv)
    ? steps.filter(s => JSON.stringify(s).toLowerCase().includes(qv))
    : steps;
  const showAll = JV.showAllGroups.has(groupName) || !!qv;
  const vis = (!showAll && filtered.length > 25)
    ? [...filtered.filter(s => s['状态'] === '失败'), ...filtered.filter(s => s['状态'] !== '失败').slice(0, 10)]
    : filtered;
  const val = vis[visIdx]?.[col];
  const box = document.getElementById('jvNestedPreview');
  if (!box) return;
  box.style.display = 'block';
  box.innerHTML = `<div class="between" style="margin-bottom:6px"><b style="font-size:11.5px">${esc(groupName)} · ${esc(_jvLabel(col))}</b><button type="button" class="btn btn-sm" style="padding:1px 7px;font-size:10.5px" onclick="document.getElementById('jvNestedPreview').style.display='none'">关闭</button></div>${_jvSmartDetailHtml(val)}`;
}

function _jvRenderTableOnly() {
  const area = document.getElementById('jvTableArea');
  const cntEl = document.getElementById('jvRowCount');
  const ds = JV.datasets[JV.activeIdx];
  if (!area || !ds) return;
  if (_jvIsGrouped(ds)) {
    _jvRenderGrouped(area, cntEl, ds);
    return;
  }
  area.style.border = '1px solid var(--line)';
  const pgBar = document.getElementById('jvPagerBar');
  if (pgBar) pgBar.style.display = 'flex';
  const filtered = _jvFilteredRows(ds.rows);
  const cols = _jvCollectColumns(ds.rows);
  const totalPages = Math.max(1, Math.ceil(filtered.length / JV.pageSize));
  if (JV.page < 1) JV.page = 1;
  if (JV.page > totalPages) JV.page = totalPages;
  const start = (JV.page - 1) * JV.pageSize;
  const shown = filtered.slice(start, start + JV.pageSize);
  if (cntEl) cntEl.textContent = `共 ${filtered.length} 行`;
  const pgInfo = document.getElementById('jvPagerInfo');
  if (pgInfo) pgInfo.textContent = `第 ${JV.page} / ${totalPages} 页（显示 ${filtered.length ? start + 1 : 0}-${Math.min(start + JV.pageSize, filtered.length)}）`;
  const bPrev = document.getElementById('jvPrevBtn');
  const bNext = document.getElementById('jvNextBtn');
  if (bPrev) bPrev.disabled = JV.page <= 1;
  if (bNext) bNext.disabled = JV.page >= totalPages;

  const thead = `<tr><th style="width:48px">#</th>${cols.map(c => {
    const arrow = JV.sortCol === c ? (JV.sortDir > 0 ? ' ↑' : ' ↓') : '';
    return `<th style="cursor:pointer" onclick="sortJvCol(${q(c)})" title="点击排序（原始字段：${esc(c)}）">${esc(_jvLabel(c))}${arrow}</th>`;
  }).join('')}</tr>`;

  const tbody = shown.map((r, i) => {
    const rIdx = start + i;
    const flatDetId = `jvfd_${i}`;
    const rowFail = r && (r.passed === false || r.ok === false || r.crashed === true || r['状态'] === '失败');
    let hasExpand = false;
    const cells = cols.map(c => {
      const val = r?.[c];
      if (typeof val === 'string' && val.startsWith('/api/runs/') && val.includes('report.html')) {
        return `<td style="white-space:nowrap"><a href="${esc(val)}" target="_blank" style="color:#2563eb;text-decoration:none;font-size:11.5px">详细报告 ↗</a></td>`;
      }
      const badge = _jvStatusBadge(c, val);
      if (badge) return `<td style="white-space:nowrap">${badge}</td>`;
      const fmt = _jvFormatCell(val);
      if (fmt.kind === 'obj' || fmt.text.length > 80) {
        hasExpand = true;
        return `<td class="mono" style="max-width:260px"><div class="act-compact"><span class="act-summary" title="${esc(fmt.text)}">${esc(fmt.text)}</span><button type="button" class="act-toggle-btn" onclick="_jvOpenNestedCell('${flatDetId}',${q(c)},${rIdx}, event)">详情</button></div></td>`;
      }
      return `<td class="mono" style="max-width:260px;word-break:break-word;font-size:11.5px">${esc(fmt.text)}</td>`;
    }).join('');
    const detRow = hasExpand
      ? `<tr id="${flatDetId}" class="detail-expand-row" style="display:none"><td colspan="${cols.length + 1}"><div class="detail-expand-box"></div></td></tr>`
      : '';
    return `<tr class="${rowFail ? 'row-fail' : ''}"><td class="mono muted">${rIdx + 1}</td>${cells}</tr>${detRow}`;
  }).join('');

  area.innerHTML = `<table class="data-table jv-table"><thead>${thead}</thead><tbody>${tbody}</tbody></table>`;
}

function renderJsonViewerBody() {
  const body = document.getElementById('jvBody');
  const titleEl = document.getElementById('jvTitle');
  const rawBtn = document.getElementById('jvModeBtn');
  const dlLink = document.getElementById('jvDownloadLink');
  if (!body) return;
  if (titleEl) titleEl.textContent = JV.filename || 'JSON 数据表格';
  if (dlLink) dlLink.href = JV.url || '#';
  if (rawBtn) rawBtn.textContent = JV.mode === 'table' ? '原始 JSON' : '表格视图';
  const isSummaryCases = String(JV.url || '').includes('summary_cases.json');
  const offBtn = document.getElementById('jvOfflineBtn');
  const csvBtn = document.getElementById('jvCsvBtn');
  if (offBtn) offBtn.style.display = isSummaryCases ? 'inline-flex' : 'none';
  if (csvBtn) csvBtn.style.display = isSummaryCases ? 'none' : 'inline-flex';

  if (JV.mode === 'raw') {
    body.innerHTML = `<div class="between" style="margin-bottom:8px"><span class="muted" style="font-size:11.5px">原始文件内容</span><button type="button" class="btn btn-sm" onclick="copyJvRaw()">复制全文</button></div><pre class="mono detail-pre" style="max-height:66vh">${esc(JV.rawText)}</pre>`;
    return;
  }

  const parsed = _jvExtractDatasets(JV.rawData);
  JV.datasets = parsed.datasets;
  if (JV.activeIdx >= JV.datasets.length) JV.activeIdx = 0;

  const summaryHtml = parsed.summary.length
    ? `<div class="jv-summary-bar">${parsed.summary.slice(0, 12).map(({ k, v }) => {
        const badge = _jvStatusBadge(k, v);
        return `<div class="jv-stat" title="原始字段：${esc(k)}"><span class="jv-stat-k">${esc(_jvLabel(k))}</span><span class="jv-stat-v mono">${badge || esc(v)}</span></div>`;
      }).join('')}</div>`
    : '';

  const tabsHtml = JV.datasets.length > 1
    ? `<div class="pill-bar" style="flex-wrap:wrap">${JV.datasets.map((ds, i) => `<button type="button" class="pill-tab ${i === JV.activeIdx ? 'active' : ''}" onclick="setJvTab(${i})" title="原始字段：${esc(ds.name)}">${esc(_jvLabel(ds.name))} (${ds.rows.length})</button>`).join('')}</div>`
    : '';

  const ds = JV.datasets[JV.activeIdx];
  if (!ds || !ds.rows.length) {
    body.innerHTML = `${summaryHtml}<div class="empty-state">无可表格化的数据项，可切换「原始 JSON」查看。</div>`;
    return;
  }

  const catVals = Array.from(new Set(ds.rows.map(r => r?.['分类'] ?? r?.cat ?? r?.category).filter(Boolean).map(String))).sort();
  const stVals = Array.from(new Set(ds.rows.map(r => r?.['状态'] ?? r?.status).filter(Boolean).map(String)));
  const catSelHtml = catVals.length > 1
    ? `<select onchange="setJvCat(this.value)" style="padding:4px 8px;font-size:11.5px;border-radius:8px;border:1px solid var(--line-strong);background:var(--surface)"><option value="all">全部分类</option>${catVals.map(c => `<option value="${esc(c)}" ${JV.catFilter === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>`
    : '';
  const stSelHtml = stVals.length > 1
    ? `<select onchange="setJvStatus(this.value)" style="padding:4px 8px;font-size:11.5px;border-radius:8px;border:1px solid var(--line-strong);background:var(--surface)"><option value="all">全部状态</option>${stVals.map(s => `<option value="${esc(s)}" ${JV.statusFilter === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>`
    : '';

  const canGrp = _jvCanGroup(ds);
  const grouped = _jvIsGrouped(ds);
  const flowCnt = canGrp ? new Set(ds.rows.map(r => r?.['所属流程'])).size : 0;
  const grpSwitchHtml = canGrp
    ? `<div class="pill-bar"><button type="button" class="pill-tab ${grouped ? 'active' : ''}" onclick="setJvGroupMode('grouped')">按流程分组 (${flowCnt})</button><button type="button" class="pill-tab ${!grouped ? 'active' : ''}" onclick="setJvGroupMode('flat')">全部步骤流水 (${ds.rows.length})</button></div>`
    : '';
  const grpBtnsHtml = grouped
    ? `<button type="button" class="btn btn-sm" style="padding:3px 8px;font-size:11px" onclick="expandAllJvGroups(true)">全部展开</button><button type="button" class="btn btn-sm" style="padding:3px 8px;font-size:11px" onclick="expandAllJvGroups(false)">全部收起</button>`
    : '';

  body.innerHTML = `
    ${summaryHtml}
    <div class="between" style="gap:10px;flex-wrap:wrap;margin-bottom:8px">
      <div class="row" style="flex-wrap:wrap;gap:8px">
        ${grpSwitchHtml || tabsHtml || `<span class="muted" style="font-size:11.5px">${esc(ds.name)} · 共 ${ds.rows.length} 行</span>`}
        ${catSelHtml}${stSelHtml}
      </div>
      <div class="row" style="flex-wrap:wrap">
        <input type="text" id="jvSearchInput" value="${esc(JV.search)}" placeholder="筛选关键词..." oninput="setJvSearch(this.value)" style="width:180px;padding:4px 8px;font-size:11.5px" />
        ${grpBtnsHtml}
        <span class="muted mono" id="jvRowCount" style="font-size:11px"></span>
      </div>
    </div>
    <div id="jvNestedPreview" class="jv-nested-preview" style="display:none"></div>
    <div id="jvTableArea" class="table-wrap" style="border:1px solid var(--line);border-radius:8px;max-height:56vh"></div>
    <div id="jvPagerBar" class="between" style="margin-top:8px;font-size:11.5px;color:var(--muted)">
      <span id="jvPagerInfo"></span>
      <div class="row">
        <button type="button" class="btn btn-sm" id="jvPrevBtn" onclick="goJvPage(-1)">上一页</button>
        <button type="button" class="btn btn-sm" id="jvNextBtn" onclick="goJvPage(1)">下一页</button>
      </div>
    </div>
  `;
  _jvRenderTableOnly();
}

async function openJsonTableModal(url, filename) {
  const bd = document.getElementById('jsonViewerBackdrop');
  const body = document.getElementById('jvBody');
  const titleEl = document.getElementById('jvTitle');
  if (!bd || !body) { window.open(url, '_blank'); return; }
  JV.url = url;
  JV.filename = filename || url;
  JV.mode = 'table';
  JV.activeIdx = 0;
  JV.search = '';
  JV.catFilter = 'all';
  JV.statusFilter = 'all';
  JV.page = 1;
  JV.groupMode = 'auto';
  JV.openGroups = new Set();
  JV.showAllGroups = new Set();
  JV.sortCol = '';
  JV.sortDir = 1;
  if (titleEl) titleEl.textContent = JV.filename;
  body.innerHTML = '<div class="empty-state">正在加载数据...</div>';
  bd.classList.add('open');
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const txt = await res.text();
    JV.rawText = txt;
    JV.rawData = JSON.parse(txt);
    renderJsonViewerBody();
  } catch (e) {
    body.innerHTML = `<div class="empty-state">解析失败：${esc(e.message)}<div style="margin-top:8px"><a class="btn btn-sm" href="${esc(url)}" target="_blank" style="text-decoration:none">在新窗口打开原文件</a></div></div>`;
  }
}

function closeJsonViewer() {
  document.getElementById('jsonViewerBackdrop')?.classList.remove('open');
}
