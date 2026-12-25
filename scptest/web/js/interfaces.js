/* ---------- Interfaces Library ---------- */
function _ifKindLabel(it) {
  const k = String(it?.kind || '').toLowerCase();
  if (k === 'openapi') return 'OpenAPI';
  if (k === 'probe') return it?.protocol ? `探测:${String(it.protocol).toUpperCase()}` : '通用探测';
  if (k === 'scp') return 'SCP';
  if (it?.protocol) return String(it.protocol).toUpperCase();
  return '接口集';
}

function _ifItemCategory(x) {
  return String(x?.category || x?.section || '默认').trim() || '默认';
}

function setInterfaceCategory(cat) {
  ST.ifCategory = cat || 'all';
  renderInterfaceTable();
}

async function loadInterfaces() {
  if (!ST.projectId) return;
  try {
    ST.interfaces = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces`);
  } catch (e) { ST.interfaces = []; }
  renderInterfaceSelect();
}

function renderInterfaceSelect() {
  const sel = document.getElementById('ifConfigSelect');
  const head = document.getElementById('ifTableHead');
  const body = document.getElementById('ifTableBody');
  const label = document.getElementById('ifProjLabel');
  if (label) label.textContent = ST.project ? `${ST.project.name} (${ST.projectId})` : '—';
  if (!sel) return;
  const curName = ST.curInterfaceMeta?.name || ST.curInterface?.name || '';
  const curSrc = ST.curInterfaceMeta?.source || ST.curInterface?.source || 'root';
  const curEnv = ST.curEnv || '';
  // 模式 A：选中具体环境时严格只显示该环境的接口集；未选环境时显示全部（便于总览与补标）
  const visible = curEnv
    ? ST.interfaces.filter(it => (it.env || '') === curEnv)
    : ST.interfaces;
  sel.innerHTML = visible.map(it => {
    const envBadge = it.env ? ` · ${it.env}` : ' · 未绑定';
    return `<option value="${esc(it.name)}|${esc(it.source || 'root')}">[${esc(_ifKindLabel(it))}${esc(envBadge)}] ${esc(it.title || it.name)} (${it.count})</option>`;
  }).join('') || `<option value="">${curEnv ? `环境 ${curEnv} 暂无专属接口定义` : '暂无接口定义'}</option>`;
  const match = visible.find(it => it.name === curName && (it.source || 'root') === curSrc) || visible.find(it => it.name === curName);
  const chosen = match || visible[0];
  if (chosen) {
    sel.value = `${chosen.name}|${chosen.source || 'root'}`;
    ST.curInterfaceMeta = chosen;
    loadSelectedInterface();
  } else {
    ST.curInterface = null;
    ST.curInterfaceMeta = null;
    ST.ifCategory = 'all';
    const addBtn = document.getElementById('btnIfAddItem');
    const delBtn = document.getElementById('btnIfDeleteFile');
    const envSel = document.getElementById('ifEnvSelect');
    if (addBtn) addBtn.style.display = 'none';
    if (delBtn) delBtn.style.display = 'none';
    if (envSel) envSel.style.display = 'none';
    const catSel = document.getElementById('ifCatSelect');
    if (catSel) catSel.innerHTML = '<option value="all">全部分类</option>';
    if (head) head.innerHTML = '';
    const emptyMsg = curEnv
      ? `当前环境「${esc(curEnv)}」暂无绑定接口集；可切到顶栏「未使用环境」查找并绑定，或直接「上传定义」。`
      : '当前项目暂无接口定义，可点击右上角「上传定义」';
    if (body) body.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center;padding:28px">${emptyMsg}</td></tr>`;
  }
}

function _renderInterfaceEnvSelect(obj) {
  const envSel = document.getElementById('ifEnvSelect');
  if (!envSel) return;
  if (!obj) {
    envSel.style.display = 'none';
    return;
  }
  const curEnvTag = String(obj.env || '').trim();
  const envs = (ST.envs || []).map(e => e.name);
  if (curEnvTag && !envs.includes(curEnvTag)) envs.unshift(curEnvTag);
  envSel.innerHTML = `<option value="" ${!curEnvTag ? 'selected' : ''}>所属环境: 未绑定</option>` + envs.map(name => `<option value="${esc(name)}" ${curEnvTag === name ? 'selected' : ''}>所属环境: ${esc(name)}</option>`).join('');
  envSel.style.display = 'inline-block';
}

async function updateInterfaceEnv(newEnv) {
  const obj = ST.curInterface;
  if (!obj) return;
  const src = obj.source || ST.curInterfaceMeta?.source || 'root';
  try {
    const saved = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces/${encodeURIComponent(obj.name)}?source=${encodeURIComponent(src)}`, {
      method: 'PUT',
      headers: jsonHeaders(),
      body: JSON.stringify({ env: newEnv || '' }),
    });
    ST.curInterface = saved;
    await loadInterfaces();
    toast(newEnv ? `已将「${obj.title || obj.name}」归属到环境：${newEnv}` : `已取消「${obj.title || obj.name}」的环境绑定`);
  } catch (e) {
    toast('更新所属环境失败: ' + e.message);
    _renderInterfaceEnvSelect(obj);
  }
}

async function loadSelectedInterface() {
  const val = document.getElementById('ifConfigSelect')?.value || '';
  if (!val) return;
  const [name, source] = val.split('|');
  const meta = ST.interfaces.find(it => it.name === name && (it.source || 'root') === (source || 'root')) || { name, source };
  ST.curInterfaceMeta = meta;
  ST.ifCategory = 'all';
  ST.ifShowAll = false;
  try {
    ST.curInterface = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces/${encodeURIComponent(name)}?source=${encodeURIComponent(source || 'root')}`);
    renderInterfaceTable();
  } catch (e) { toast('加载接口定义失败: ' + e.message); }
}

function showAllInterfaceRows() {
  ST.ifShowAll = true;
  renderInterfaceTable();
}

function renderInterfaceTable() {
  const head = document.getElementById('ifTableHead');
  const body = document.getElementById('ifTableBody');
  const catSel = document.getElementById('ifCatSelect');
  const addBtn = document.getElementById('btnIfAddItem');
  const delBtn = document.getElementById('btnIfDeleteFile');
  if (!body || !head) return;
  const obj = ST.curInterface;
  const qv = (document.getElementById('ifSearch')?.value || '').trim().toLowerCase();
  if (!obj) {
    if (addBtn) addBtn.style.display = 'none';
    if (delBtn) delBtn.style.display = 'none';
    head.innerHTML = '';
    body.innerHTML = '<tr><td colspan="7" class="muted" style="text-align:center;padding:28px">请选择接口定义</td></tr>';
    return;
  }
  if (delBtn) delBtn.style.display = 'inline-flex';
  _renderInterfaceEnvSelect(obj);
  if (obj.kind === 'openapi') {
    if (addBtn) addBtn.style.display = 'none';
    const tags = Array.from(new Set((obj.endpoints || []).flatMap(x => x.tags || []))).sort();
    if (catSel) {
      const cur = ST.ifCategory || 'all';
      catSel.innerHTML = `<option value="all">全部标签</option>` + tags.map(t => `<option value="${esc(t)}" ${t === cur ? 'selected' : ''}>${esc(t)}</option>`).join('');
    }
    head.innerHTML = '<tr><th>方法</th><th>路径</th><th>摘要</th><th>标签</th><th>请求头</th><th>Body</th></tr>';
    const eps = (obj.endpoints || []).filter(x => {
      if (ST.ifCategory && ST.ifCategory !== 'all' && !(x.tags || []).includes(ST.ifCategory)) return false;
      return !qv || `${x.method} ${x.path} ${x.summary} ${(x.tags || []).join(' ')}`.toLowerCase().includes(qv);
    });
    body.innerHTML = eps.map(x => `<tr>
      <td><span class="method-pill method-${esc(x.method)}">${esc(x.method)}</span></td>
      <td class="mono" style="font-weight:500">${esc(x.path)}</td>
      <td>${esc(x.summary || '')}</td>
      <td>${(x.tags || []).map(t => `<span class="badge" style="font-size:10px;padding:1px 6px">${esc(t)}</span>`).join(' ')}</td>
      <td class="mono muted" style="font-size:11px">${esc((x.headers || []).join(', '))}</td>
      <td>${x.has_body ? '<span class="badge info">有</span>' : '<span class="muted">—</span>'}</td>
    </tr>`).join('') || '<tr><td colspan="6" class="muted" style="text-align:center;padding:28px">暂无匹配的接口</td></tr>';
  } else {
    if (addBtn) addBtn.style.display = 'inline-flex';
    const allItems = (obj.items || []).map((x, idx) => ({ raw: x, idx, cat: _ifItemCategory(x) }));
    const cats = Array.from(new Set(allItems.map(r => r.cat))).sort();
    if (catSel) {
      const cur = ST.ifCategory && cats.includes(ST.ifCategory) ? ST.ifCategory : 'all';
      ST.ifCategory = cur;
      catSel.innerHTML = `<option value="all">全部分类 (${allItems.length})</option>` + cats.map(c => {
        const cnt = allItems.filter(r => r.cat === c).length;
        return `<option value="${esc(c)}" ${c === cur ? 'selected' : ''}>${esc(c)} (${cnt})</option>`;
      }).join('');
    }
    head.innerHTML = '<tr><th>别名</th><th>分类</th><th>组件 / 方法</th><th>属性 / 路径</th><th>类型</th><th>默认值</th><th style="width:110px">操作</th></tr>';
    const filtered = allItems.filter(({ raw: x, cat }) => {
      if (ST.ifCategory && ST.ifCategory !== 'all' && cat !== ST.ifCategory) return false;
      return !qv || `${x.alias || ''} ${cat} ${x.component || ''} ${x.attr || ''} ${x.note || ''}`.toLowerCase().includes(qv);
    });
    const limit = ST.ifShowAll ? filtered.length : 300;
    const shown = filtered.slice(0, limit);
    let html = shown.map(({ raw: x, idx, cat }) => `
      <tr>
        <td class="mono" style="font-weight:500">${esc(x.alias || x.name || '')}</td>
        <td><span class="badge">${esc(cat)}</span></td>
        <td class="mono muted">${esc(x.component || '')}</td>
        <td class="mono">${esc(x.attr || '')}${x.note ? `<div class="muted" style="font-size:10.5px">${esc(x.note)}</div>` : ''}</td>
        <td>${esc(x.type || '')}</td>
        <td class="mono muted">${esc(x.default ?? '')}</td>
        <td style="white-space:nowrap">
          <button type="button" class="act-toggle-btn" onclick="openInterfaceItemModal(${idx})">编辑</button>
          <button type="button" class="act-toggle-btn" style="color:#b91c1c;margin-left:4px" onclick="deleteInterfaceItem(${idx})">删除</button>
        </td>
      </tr>`).join('');
    if (filtered.length > shown.length) {
      html += `<tr><td colspan="7" style="text-align:center;padding:12px" class="muted">当前显示 ${shown.length} / ${filtered.length} 条 <button type="button" class="btn btn-sm" style="margin-left:8px" onclick="showAllInterfaceRows()">显示全部</button></td></tr>`;
    }
    body.innerHTML = html || '<tr><td colspan="7" class="muted" style="text-align:center;padding:28px">暂无匹配的接口定义</td></tr>';
  }
}

function openInterfaceItemModal(idx) {
  const obj = ST.curInterface;
  if (!obj || obj.kind === 'openapi') return;
  ST.editIfIdx = idx;
  const item = (idx >= 0 && obj.items?.[idx]) ? obj.items[idx] : {};
  const titleEl = document.getElementById('ifItemModalTitle');
  if (titleEl) titleEl.textContent = idx >= 0 ? '编辑接口条目' : '新增接口条目';
  document.getElementById('ifiAlias').value = item.alias || item.name || '';
  document.getElementById('ifiCategory').value = item.category || item.section || '';
  document.getElementById('ifiComponent').value = item.component || '';
  document.getElementById('ifiAttr').value = item.attr || '';
  document.getElementById('ifiType').value = item.type || '';
  document.getElementById('ifiDefault').value = item.default !== undefined && item.default !== null ? String(item.default) : '';
  document.getElementById('ifiNote').value = item.note || '';
  const dl = document.getElementById('ifiCatList');
  if (dl) {
    const cats = Array.from(new Set((obj.items || []).map(x => _ifItemCategory(x)).filter(c => c !== '默认'))).sort();
    dl.innerHTML = cats.map(c => `<option value="${esc(c)}"></option>`).join('');
  }
  const errEl = document.getElementById('ifiErr');
  if (errEl) errEl.textContent = '';
  document.getElementById('ifItemModalBackdrop')?.classList.add('open');
}

function closeInterfaceItemModal() {
  document.getElementById('ifItemModalBackdrop')?.classList.remove('open');
  ST.editIfIdx = -1;
}

async function _persistCurrentInterfaceItems(newItems) {
  const obj = ST.curInterface;
  if (!obj) return;
  const src = obj.source || ST.curInterfaceMeta?.source || 'root';
  const saved = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces/${encodeURIComponent(obj.name)}?source=${encodeURIComponent(src)}`, {
    method: 'PUT',
    headers: jsonHeaders(),
    body: JSON.stringify({ items: newItems }),
  });
  ST.curInterface = saved;
  await loadInterfaces();
  renderInterfaceTable();
}

async function saveInterfaceItemModal() {
  const obj = ST.curInterface;
  const errEl = document.getElementById('ifiErr');
  if (!obj) return;
  if (errEl) errEl.textContent = '';
  const alias = (document.getElementById('ifiAlias')?.value || '').trim();
  const cat = (document.getElementById('ifiCategory')?.value || '').trim();
  const comp = (document.getElementById('ifiComponent')?.value || '').trim();
  const attr = (document.getElementById('ifiAttr')?.value || '').trim();
  const type = (document.getElementById('ifiType')?.value || '').trim();
  const defVal = document.getElementById('ifiDefault')?.value ?? '';
  const note = (document.getElementById('ifiNote')?.value || '').trim();
  if (!alias && !attr) {
    if (errEl) errEl.textContent = '请至少填写「别名」或「属性/路径」';
    return;
  }
  const nextItems = Array.isArray(obj.items) ? obj.items.map(x => ({ ...x })) : [];
  const idx = ST.editIfIdx ?? -1;
  const base = (idx >= 0 && nextItems[idx]) ? { ...nextItems[idx] } : {};
  base.alias = alias || (comp && attr ? `${comp}.${attr}` : attr);
  if (cat) {
    base.category = cat;
    base.section = cat;
  } else {
    delete base.category;
  }
  base.component = comp;
  base.attr = attr;
  base.type = type;
  base.default = defVal;
  if (note) base.note = note; else delete base.note;
  if (idx >= 0 && idx < nextItems.length) nextItems[idx] = base;
  else nextItems.push(base);
  try {
    await _persistCurrentInterfaceItems(nextItems);
    closeInterfaceItemModal();
    toast(idx >= 0 ? '接口条目已更新' : '已新增接口条目');
  } catch (e) {
    if (errEl) errEl.textContent = '保存失败: ' + e.message;
  }
}

async function deleteInterfaceItem(idx) {
  const obj = ST.curInterface;
  if (!obj || !Array.isArray(obj.items) || !obj.items[idx]) return;
  const it = obj.items[idx];
  const label = it.alias || it.attr || `#${idx + 1}`;
  if (!window.confirm(`确认删除接口条目「${label}」？`)) return;
  const nextItems = obj.items.filter((_, i) => i !== idx);
  try {
    await _persistCurrentInterfaceItems(nextItems);
    toast('已删除接口条目');
  } catch (e) {
    toast('删除失败: ' + e.message);
  }
}

async function deleteSelectedInterfaceFile() {
  const obj = ST.curInterface;
  if (!obj) return;
  if (!window.confirm(`确认删除整个接口定义文件「${obj.title || obj.name}」？删除后不可恢复。`)) return;
  const src = obj.source || ST.curInterfaceMeta?.source || 'root';
  try {
    await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces/${encodeURIComponent(obj.name)}?source=${encodeURIComponent(src)}`, { method: 'DELETE' });
    ST.curInterface = null;
    ST.curInterfaceMeta = null;
    await loadInterfaces();
    toast('已删除接口定义文件');
  } catch (e) {
    toast('删除失败: ' + e.message);
  }
}

async function uploadProjectInterface(input) {
  const file = input?.files?.[0];
  if (!file) return;
  if (!ST.projectId) { toast('请先选择项目'); input.value = ''; return; }
  const fd = new FormData();
  fd.append('file', file);
  try {
    const envQs = ST.curEnv ? `?env=${encodeURIComponent(ST.curEnv)}` : '';
    const res = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces/import${envQs}`, { method: 'POST', body: fd });
    toast(`已导入接口定义：${res.filename}${res.env ? ` (${res.env})` : ''}`);
    ST.curInterfaceMeta = { name: res.name, source: 'root' };
    await loadInterfaces();
    if (ST.interfaces.some(it => it.name === res.name && (it.source || 'root') === 'root')) {
      ST.curInterfaceMeta = ST.interfaces.find(it => it.name === res.name && (it.source || 'root') === 'root');
      renderInterfaceSelect();
    }
  } catch (e) { toast('上传失败: ' + e.message); }
  input.value = '';
}
