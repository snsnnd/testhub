/* scptest · 测试工作台 前端逻辑 */
const S = {
  configs: [],
  curCfg: null,
  dirty: false,
  selectedCat: '',
  reports: [],
  curReport: null,
  repFilter: 'ALL',
  expandedRows: {},
  openCats: {},
};

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const STRAT_LBL = { read: '只读', read_write: '读写回读', skip: '跳过' };

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg; el.classList.add('show');
  clearTimeout(window.__tt); window.__tt = setTimeout(() => el.classList.remove('show'), 2400);
}
async function api(url, opts = {}) {
  const r = await fetch(url, { headers: opts.body instanceof FormData ? undefined : { 'Content-Type': 'application/json' }, ...opts });
  if (!r.ok) throw new Error(await r.text() || r.statusText);
  return r.json();
}
function setDirty(flag) {
  S.dirty = flag;
  document.getElementById('dirtyIndicator').style.display = flag ? 'inline-flex' : 'none';
}
function switchPage(p) {
  document.querySelectorAll('nav.tabs button').forEach(b => b.classList.toggle('active', b.dataset.p === p));
  document.querySelectorAll('.page').forEach(s => s.classList.toggle('active', s.id === 'page-' + p));
  if (p === 'report') { syncRunCfgSelect(); loadReportsList(); }
  if (p === 'flow') { initFlowPage(); }
}

/* ---- Configs ---- */
async function loadConfigsList(pickName = '') {
  S.configs = await api('/api/if/configs');
  const sel = document.getElementById('cfgSelect');
  sel.innerHTML = S.configs.map(c => `<option value="${esc(c.name)}">${esc(c.name)} (${c.total}项)</option>`).join('');
  const target = pickName || S.curCfg?.name || S.configs[0]?.name || '';
  if (target) {
    sel.value = target;
    await loadConfig(target);
  }
  syncRunCfgSelect();
}

async function loadConfig(name) {
  if (!name) return;
  S.curCfg = await api('/api/if/configs/' + encodeURIComponent(name));
  S.selectedCat = '';
  setDirty(false);
  document.getElementById('btnExportCfg').href = `/api/if/configs/${encodeURIComponent(name)}/export.xlsx`;
  renderCategories();
  renderItemsTable();
  updateHeaderStats();
}

function updateHeaderStats() {
  if (!S.curCfg) return;
  const items = S.curCfg.items || [];
  const en = items.filter(x => x.enabled !== false).length;
  const rw = items.filter(x => x.strategy === 'read_write').length;
  const sk = items.filter(x => x.strategy === 'skip').length;
  document.getElementById('headerStats').textContent = `共 ${items.length} 项 · 启用 ${en} · 读写 ${rw} · 跳过 ${sk}`;
}

function renderCategories() {
  const items = S.curCfg?.items || [];
  const cats = S.curCfg?.categories || [];
  const counts = {};
  items.forEach(x => { const c = x.category || '未分类'; counts[c] = (counts[c] || 0) + 1; });

  document.getElementById('catList').innerHTML =
    `<div class="cat-item ${S.selectedCat === '' ? 'active' : ''}" onclick="S.selectedCat='';renderCategories();renderItemsTable()">
      <span>全部接口</span><span class="cat-cnt">${items.length}</span>
    </div>` +
    cats.map(c => `<div class="cat-item ${S.selectedCat === c ? 'active' : ''}" onclick="S.selectedCat='${esc(c)}';renderCategories();renderItemsTable()">
      <span style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(c)}</span>
      <span class="cat-cnt">${counts[c] || 0}</span>
    </div>`).join('');

  document.getElementById('batchCat').innerHTML =
    `<option value="">批量移入分类…</option>` + cats.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('');
}

function getFilteredIndices() {
  const q = document.getElementById('qInput').value.trim().toLowerCase();
  const st = document.getElementById('stFilter').value;
  const en = document.getElementById('enFilter').value;
  const out = [];
  (S.curCfg?.items || []).forEach((it, idx) => {
    if (S.selectedCat && (it.category || '未分类') !== S.selectedCat) return;
    if (st && it.strategy !== st) return;
    if (en === '1' && it.enabled === false) return;
    if (en === '0' && it.enabled !== false) return;
    if (q && !(it.alias + ' ' + it.attr + ' ' + it.component + ' ' + (it.note || '')).toLowerCase().includes(q)) return;
    out.push(idx);
  });
  return out;
}

function renderItemsTable() {
  const idxs = getFilteredIndices();
  const cats = S.curCfg?.categories || [];
  document.getElementById('filteredCount').textContent = `当前筛选 ${idxs.length} 项`;
  const catOpts = cur => cats.map(c => `<option value="${esc(c)}" ${c === cur ? 'selected' : ''}>${esc(c)}</option>`).join('');

  document.getElementById('itemsTbody').innerHTML = idxs.map(idx => {
    const it = S.curCfg.items[idx];
    const isRW = it.strategy === 'read_write';
    return `<tr>
      <td><input type="checkbox" ${it.enabled !== false ? 'checked' : ''} onchange="S.curCfg.items[${idx}].enabled=this.checked;setDirty(true);updateHeaderStats()" /></td>
      <td>
        <div class="primary-name">${esc(it.attr)}</div>
        <div class="sub-meta">${esc(it.alias)} · ${esc(it.component)}</div>
      </td>
      <td><select class="ghost-select" onchange="S.curCfg.items[${idx}].category=this.value;setDirty(true);renderCategories()">${catOpts(it.category)}</select></td>
      <td><select class="ghost-select" onchange="S.curCfg.items[${idx}].strategy=this.value;setDirty(true);renderItemsTable();updateHeaderStats()">
        <option value="read" ${it.strategy==='read'?'selected':''}>只读</option>
        <option value="read_write" ${it.strategy==='read_write'?'selected':''}>读写回读</option>
        <option value="skip" ${it.strategy==='skip'?'selected':''}>跳过</option>
      </select></td>
      <td><input class="ghost-input" type="text" value="${esc(it.test_value || '')}" ${isRW ? 'placeholder="输入测试值"' : 'disabled placeholder="—"'} oninput="S.curCfg.items[${idx}].test_value=this.value;setDirty(true)" /></td>
      <td><select class="ghost-select" onchange="S.curCfg.items[${idx}].expect=this.value;setDirty(true)">
        <option value="ok" ${it.expect==='ok'?'selected':''}>读通即可</option>
        <option value="not_empty" ${it.expect==='not_empty'?'selected':''}>非空</option>
        <option value="eq_test" ${it.expect==='eq_test'?'selected':''}>等于测试值</option>
      </select></td>
      <td><input class="ghost-input" type="text" value="${esc(it.note || '')}" placeholder="添加备注" oninput="S.curCfg.items[${idx}].note=this.value;setDirty(true)" /></td>
    </tr>`;
  }).join('') || '<tr><td colspan="7" class="empty">无匹配接口</td></tr>';
}

function addCategory() {
  const name = prompt('新建分类名称：', '重点回归');
  if (!name || !name.trim()) return;
  const trimmed = name.trim();
  if (!S.curCfg.categories.includes(trimmed)) {
    S.curCfg.categories.push(trimmed);
    setDirty(true);
    renderCategories();
    renderItemsTable();
    toast('已新建分类：' + trimmed);
  }
}

function batchEnable(flag) {
  getFilteredIndices().forEach(i => { S.curCfg.items[i].enabled = flag; });
  setDirty(true); renderItemsTable(); updateHeaderStats();
}
function batchStrategy(val) {
  getFilteredIndices().forEach(i => { S.curCfg.items[i].strategy = val; });
  setDirty(true); renderItemsTable(); updateHeaderStats();
}
function batchCategory(cat) {
  getFilteredIndices().forEach(i => { S.curCfg.items[i].category = cat; });
  setDirty(true); renderCategories(); renderItemsTable();
}

async function saveConfig() {
  const saved = await api('/api/if/configs', { method: 'PUT', body: JSON.stringify(S.curCfg) });
  S.curCfg = saved;
  setDirty(false);
  await loadConfigsList(saved.name);
  toast(`已保存配置集：${saved.name}`);
}

async function saveAsConfig() {
  const name = prompt('另存为配置集名称：', (S.curCfg?.name || 'config') + '_copy');
  if (!name) return;
  S.curCfg.name = name.trim();
  await saveConfig();
}

async function importFile(input) {
  const file = input.files[0]; if (!file) return;
  const name = prompt('保存为配置集名称（默认使用文件名）：', file.name.replace(/\.[^.]+$/, ''));
  if (name === null) { input.value = ''; return; }
  const fd = new FormData();
  fd.append('file', file);
  try {
    const res = await api('/api/if/import?name=' + encodeURIComponent(name.trim()), { method: 'POST', body: fd });
    toast(`导入成功：${res.name}（${res.items.length} 项，默认只读）`);
    await loadConfigsList(res.name);
  } catch (e) { toast('导入失败：' + e.message); }
  input.value = '';
}

/* ---- Test & Category Report ---- */
function syncRunCfgSelect() {
  const sel = document.getElementById('runCfgSelect');
  const prev = sel.value || S.curCfg?.name || '';
  sel.innerHTML = S.configs.map(c => `<option value="${esc(c.name)}">${esc(c.name)} (${c.enabled_count}启用)</option>`).join('');
  if (prev && S.configs.some(c => c.name === prev)) sel.value = prev;
  if (sel.value) loadRunCategories(sel.value);
}

async function loadRunCategories(cfgName) {
  const cfg = await api('/api/if/configs/' + encodeURIComponent(cfgName));
  document.getElementById('runCatWrap').innerHTML = (cfg.categories || []).map(c =>
    `<label class="row" style="gap:4px;cursor:pointer;font-size:12px"><input type="checkbox" class="run-cat-chk" value="${esc(c)}" checked> ${esc(c)}</label>`
  ).join('');
}

async function startTest() {
  const cfgName = document.getElementById('runCfgSelect').value;
  if (!cfgName) return toast('请先选择配置集');
  const mode = document.getElementById('runMode').value;
  const ip = document.getElementById('runIp').value.trim();
  let categories = null;
  if (document.getElementById('runScope').value === 'part') {
    categories = [...document.querySelectorAll('.run-cat-chk:checked')].map(el => el.value);
    if (!categories.length) return toast('请至少勾选一个分类');
  }
  const btn = document.getElementById('btnRun');
  btn.disabled = true; btn.textContent = '测试中...';
  try {
    const rec = await api('/api/if/run', {
      method: 'POST',
      body: JSON.stringify({ config_name: cfgName, categories, mode, ip }),
    });
    S.curReport = rec;
    S.repFilter = 'ALL';
    S.expandedRows = {};
    S.openCats = {};
    (rec.categories || []).forEach(cs => { if (cs.failed > 0) S.openCats[cs.category] = true; });
    await loadReportsList();
    renderReport();
    toast(rec.summary.overall_passed ? '全部通过！' : `完成：发现 ${rec.summary.failed} 项失败`);
  } catch (e) { toast('执行失败：' + e.message); }
  finally { btn.disabled = false; btn.textContent = '▶ 开始测试'; }
}

async function loadReportsList() {
  S.reports = await api('/api/if/reports');
  document.getElementById('repList').innerHTML = S.reports.map(r => {
    const ok = r.summary.overall_passed;
    return `<div class="rep-item ${S.curReport?.run_id === r.run_id ? 'active' : ''}" onclick="openReport('${esc(r.run_id)}')">
      <div class="row" style="justify-content:space-between">
        <span class="badge ${ok ? 'b-pass' : 'b-fail'}">${ok ? 'PASS' : 'FAIL'}</span>
        <span class="mono muted">${r.summary.pass_rate}%</span>
      </div>
      <div style="font-weight:600;font-size:12.5px;margin-top:4px">${esc(r.config_name || r.run_id)}</div>
      <div class="muted mono">${esc(r.finished_at)} · ${esc(r.fw_version || '-')}</div>
    </div>`;
  }).join('') || '<div class="empty">暂无历史报告</div>';
}

async function openReport(runId) {
  S.curReport = await api('/api/if/reports/' + encodeURIComponent(runId));
  S.repFilter = 'ALL';
  S.expandedRows = {};
  S.openCats = {};
  (S.curReport.categories || []).forEach(cs => {
    if (cs.failed > 0) S.openCats[cs.category] = true;
  });
  document.querySelectorAll('.rep-item').forEach(el => el.classList.toggle('active', el.getAttribute('onclick').includes(runId)));
  renderReport();
}

function toggleCatOpen(cat, isOpen) {
  S.openCats[cat] = isOpen;
}

function toggleHexRow(key) {
  S.expandedRows[key] = !S.expandedRows[key];
  renderReport();
}

async function deleteReport(runId) {
  if (!confirm(`确定删除报告 ${runId}？`)) return;
  await api('/api/if/reports/' + encodeURIComponent(runId), { method: 'DELETE' });
  S.curReport = null;
  document.getElementById('repDetail').innerHTML = '<div class="empty">已删除</div>';
  loadReportsList();
}

function renderPktChips(decoded) {
  if (!decoded || !decoded.fields || !decoded.fields.length) {
    return `<span class="muted">${esc(decoded?.summary || '(无报文)')}</span>`;
  }
  return decoded.fields.map(f => `<span class="pkt-chip">${esc(f.k)} = <b>${esc(f.v)}</b></span>`).join('');
}

function renderPacketInspector(it) {
  const pkts = it.packets || [];
  if (!pkts.length && !it.tx_hex && !it.rx_hex) {
    return `<div class="muted">该接口为「跳过」策略，未发送网络报文。</div>`;
  }
  const list = pkts.length ? pkts : [{ label: '请求/应答', tx_hex: it.tx_hex, rx_hex: it.rx_hex, tx: { summary: it.tx_hex }, rx: { summary: it.rx_hex } }];
  return list.map(pk => `
    <div class="pkt-card">
      <div class="pkt-label">${esc(pk.label)}</div>
      <div class="pkt-line">
        <span class="pkt-dir dir-tx">TX</span>
        <div style="flex:1;min-width:0">
          <div class="pkt-chips">${renderPktChips(pk.tx)}</div>
          <div class="pkt-raw">RAW: ${esc(pk.tx_hex || '(无)')}</div>
        </div>
      </div>
      <div class="pkt-line" style="margin-bottom:0">
        <span class="pkt-dir dir-rx">RX</span>
        <div style="flex:1;min-width:0">
          <div class="pkt-chips">${renderPktChips(pk.rx)}</div>
          <div class="pkt-raw">RAW: ${esc(pk.rx_hex || '(无)')}</div>
        </div>
      </div>
    </div>`).join('') + (it.logs?.length ? `<div class="pkt-card"><div class="pkt-label">设备主动日志 (0x001F)</div><div class="pkt-raw">${esc(it.logs.join('\n'))}</div></div>` : '');
}

function renderValueCell(it) {
  if (it.status === 'SKIP') {
    return `<span class="val-empty">${esc(it.error || '跳过')}</span>`;
  }
  if (it.strategy === 'read_write') {
    const o = esc(String(it.orig_val || '空').slice(0, 28));
    const t = esc(String(it.test_val || '空').slice(0, 28));
    const rb = esc(String(it.readback_val || '空').slice(0, 28));
    const resBadge = it.restore_status === '已还原'
      ? `<span class="badge b-pass" style="font-size:10.5px;padding:1px 6px">已还原</span>`
      : (it.restore_status === '还原失败' ? `<span class="badge b-fail" style="font-size:10.5px;padding:1px 6px">还原失败</span>` : '');
    return `<div class="val-flow">${o} <span class="val-arrow">→</span> <b>${t}</b> <span class="val-arrow">→</span> ${rb} ${resBadge}</div>` +
      (it.error ? `<div class="val-err">${esc(it.error)}</div>` : '');
  }
  const v = String(it.orig_val ?? '');
  return (v ? `<span class="mono" style="color:var(--ink)">${esc(v.slice(0, 48))}</span>` : `<span class="val-empty">空</span>`) +
    (it.error ? `<div class="val-err">${esc(it.error)}</div>` : '');
}

function renderReport() {
  const rec = S.curReport; if (!rec) return;
  const m = rec.manifest, s = rec.summary;
  const filter = S.repFilter;

  // 排序：失败分类置顶，其次有跳过的分类，最后全通过
  const sortedCats = [...rec.categories].sort((a, b) => {
    if (b.failed !== a.failed) return b.failed - a.failed;
    if (b.skipped !== a.skipped) return b.skipped - a.skipped;
    return 0;
  });

  const catHtml = sortedCats.map((cs, ci) => {
    const shown = cs.items.filter(it => filter === 'ALL' || (filter === 'FAIL' && it.status === 'FAIL') || (filter === 'SKIP' && it.status === 'SKIP'));
    if (!shown.length && filter !== 'ALL') return '';
    const isOpen = !!S.openCats[cs.category] || filter !== 'ALL';
    const open = isOpen ? 'open' : '';

    const pPct = cs.total ? (cs.passed / cs.total * 100) : 0;
    const fPct = cs.total ? (cs.failed / cs.total * 100) : 0;
    const skPct = cs.total ? (cs.skipped / cs.total * 100) : 0;

    // 隐藏为 0 的噪音文案
    const metaTags = [];
    if (cs.failed > 0) metaTags.push(`<span class="badge b-fail">${cs.failed} 失败</span>`);
    else if (cs.skipped > 0) metaTags.push(`<span class="badge b-skip">${cs.skipped} 跳过</span>`);

    const rows = shown.map((it, ri) => {
      const rkey = `${ci}_${ri}`;
      const dotCls = it.status === 'PASS' ? 'rd-pass' : (it.status === 'FAIL' ? 'rd-fail' : 'rd-skip');
      const stratCls = it.strategy === 'read_write' ? 'strat-rw' : (it.strategy === 'skip' ? 'strat-skip' : '');
      const mainTr = `<tr style="cursor:pointer" onclick="toggleHexRow('${rkey}')">
        <td style="min-width:220px">
          <div class="name-cell">
            <span class="res-dot ${dotCls}" title="${it.status}"></span>
            <div>
              <div class="primary-name">${esc(it.attr)}</div>
              <div class="sub-meta">${esc(it.alias)}</div>
            </div>
          </div>
        </td>
        <td>${renderValueCell(it)}</td>
        <td style="width:92px"><span class="strat-tag ${stratCls}">${esc(it.strategy === 'read_write' ? '读写' : (STRAT_LBL[it.strategy] || it.strategy))}</span></td>
        <td class="mono num muted" style="width:76px">${it.status === 'SKIP' ? '—' : it.duration_ms + 'ms'}</td>
      </tr>`;
      const hexTr = S.expandedRows[rkey]
        ? `<tr class="pkt-row"><td colspan="4">${renderPacketInspector(it)}</td></tr>`
        : '';
      return mainTr + hexTr;
    }).join('');

    return `<details class="cat-box ${cs.failed > 0 ? 'has-fail' : ''}" ${open} ontoggle="toggleCatOpen('${esc(cs.category)}', this.open)">
      <summary>
        <div class="cat-name-col">
          <span class="res-dot ${cs.failed > 0 ? 'rd-fail' : 'rd-pass'}"></span>
          <span>${esc(cs.category)}</span>
        </div>
        <div class="cat-extra-col">${metaTags.join(' ')}</div>
        <div class="cat-bar-col">
          <div class="cat-mini-bar">
            <div class="seg-pass" style="width:${pPct}%"></div>
            <div class="seg-fail" style="width:${fPct}%"></div>
            <div class="seg-skip" style="width:${skPct}%"></div>
          </div>
        </div>
        <div class="cat-ratio">${cs.passed}/${cs.total}</div>
        <div class="cat-chev">›</div>
      </summary>
      <table>
        <thead><tr><th>参数</th><th>返回值 / 校验</th><th>策略</th><th style="text-align:right">耗时</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </details>`;
  }).join('') || '<div class="empty">当前筛选条件下无记录</div>';

  const tot = s.total || 1;
  const gPass = (s.passed / tot * 100).toFixed(1);
  const gFail = (s.failed / tot * 100).toFixed(1);
  const gSkip = (s.skipped / tot * 100).toFixed(1);

  document.getElementById('repDetail').innerHTML = `
    <div class="rep-hero">
      <div>
        <div class="row" style="gap:10px">
          <h2 class="rep-title">${esc(m.config_name || rec.run_id)}</h2>
          <span class="badge ${s.overall_passed ? 'b-pass' : 'b-fail'}">${s.overall_passed ? '全部通过' : `${s.failed} 项失败`}</span>
        </div>
        <div class="rep-meta">
          <span>${m.is_mock ? '内置模拟机' : esc(m.host)}</span>
          <span>·</span>
          <span>${esc(m.model)} / <span class="mono">${esc(m.fw_version)}</span></span>
          <span>·</span>
          <span>${esc(m.finished_at)}</span>
        </div>
      </div>
      <div class="row">
        <a class="btn btn-sm" href="/api/if/reports/${encodeURIComponent(rec.run_id)}/export.xlsx">导出 Excel</a>
        <a class="btn btn-sm" href="/api/if/reports/${encodeURIComponent(rec.run_id)}/report.html" target="_blank">离线报告</a>
        <button class="btn btn-sm btn-d" onclick="deleteReport('${esc(rec.run_id)}')">删除</button>
      </div>
    </div>

    <div class="rep-rate-row">
      <div class="rep-rate-big ${s.overall_passed ? 'ok' : 'bad'}">${s.pass_rate}%</div>
      <div class="rep-seg-wrap">
        <div class="seg-bar">
          <div class="seg-pass" style="width:${gPass}%"></div>
          <div class="seg-fail" style="width:${gFail}%"></div>
          <div class="seg-skip" style="width:${gSkip}%"></div>
        </div>
        <div class="rep-stat-line">
          <span><i class="sdot" style="background:#10b981"></i><b>${s.passed}</b> 通过</span>
          ${s.failed ? `<span><i class="sdot" style="background:#ef4444"></i><b>${s.failed}</b> 失败</span>` : ''}
          ${s.skipped ? `<span><i class="sdot" style="background:#94a3b8"></i><b>${s.skipped}</b> 跳过</span>` : ''}
          <span class="muted">共 ${s.total} 项 · 耗时 ${s.duration_ms}ms</span>
        </div>
      </div>
    </div>

    <div class="row" style="margin-bottom:12px">
      <button class="chip ${filter==='ALL'?'active':''}" onclick="S.repFilter='ALL';renderReport()">全部 (${rec.categories.length} 类)</button>
      ${s.failed ? `<button class="chip ${filter==='FAIL'?'active':''}" onclick="S.repFilter='FAIL';renderReport()">只看失败 (${s.failed})</button>` : ''}
      ${s.skipped ? `<button class="chip ${filter==='SKIP'?'active':''}" onclick="S.repFilter='SKIP';renderReport()">只看跳过 (${s.skipped})</button>` : ''}
      <span class="spacer"></span>
      <span class="muted">点击行查看拆分报文</span>
    </div>
    <div class="cat-list-wrap">${catHtml}</div>`;
}

/* ---- Boot ---- */
loadConfigsList();
