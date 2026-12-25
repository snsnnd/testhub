/* ---------- Interfaces Library ---------- */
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
  sel.innerHTML = ST.interfaces.map(it => `<option value="${esc(it.name)}|${esc(it.source || 'root')}">[${it.kind === 'openapi' ? 'OpenAPI' : 'SCP'}] ${esc(it.title || it.name)} (${it.count})</option>`).join('') || '<option value="">暂无接口定义</option>';
  const match = ST.interfaces.find(it => it.name === curName);
  const chosen = match || ST.interfaces[0];
  if (chosen) {
    sel.value = `${chosen.name}|${chosen.source || 'root'}`;
    ST.curInterfaceMeta = chosen;
    loadSelectedInterface();
  } else {
    ST.curInterface = null;
    ST.curInterfaceMeta = null;
    if (head) head.innerHTML = '';
    if (body) body.innerHTML = '<tr><td colspan="6" class="muted" style="text-align:center;padding:28px">当前项目暂无接口定义，可点击右上角「上传定义」</td></tr>';
  }
}

async function loadSelectedInterface() {
  const val = document.getElementById('ifConfigSelect')?.value || '';
  if (!val) return;
  const [name, source] = val.split('|');
  const meta = ST.interfaces.find(it => it.name === name && (it.source || 'root') === (source || 'root')) || { name, source };
  ST.curInterfaceMeta = meta;
  try {
    ST.curInterface = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces/${encodeURIComponent(name)}?source=${encodeURIComponent(source || 'root')}`);
    renderInterfaceTable();
  } catch (e) { toast('加载接口定义失败: ' + e.message); }
}

function renderInterfaceTable() {
  const head = document.getElementById('ifTableHead');
  const body = document.getElementById('ifTableBody');
  if (!body || !head) return;
  const obj = ST.curInterface;
  const qv = (document.getElementById('ifSearch')?.value || '').trim().toLowerCase();
  if (!obj) {
    head.innerHTML = '';
    body.innerHTML = '<tr><td colspan="6" class="muted" style="text-align:center;padding:28px">请选择接口定义</td></tr>';
    return;
  }
  if (obj.kind === 'openapi') {
    head.innerHTML = '<tr><th>方法</th><th>路径</th><th>摘要</th><th>标签</th><th>请求头</th><th>Body</th></tr>';
    const eps = (obj.endpoints || []).filter(x => !qv || `${x.method} ${x.path} ${x.summary} ${(x.tags || []).join(' ')}`.toLowerCase().includes(qv));
    body.innerHTML = eps.map(x => `<tr>
      <td><span class="method-pill method-${esc(x.method)}">${esc(x.method)}</span></td>
      <td class="mono" style="font-weight:500">${esc(x.path)}</td>
      <td>${esc(x.summary || '')}</td>
      <td>${(x.tags || []).map(t => `<span class="badge" style="font-size:10px;padding:1px 6px">${esc(t)}</span>`).join(' ')}</td>
      <td class="mono muted" style="font-size:11px">${esc((x.headers || []).join(', '))}</td>
      <td>${x.has_body ? '<span class="badge info">有</span>' : '<span class="muted">—</span>'}</td>
    </tr>`).join('') || '<tr><td colspan="6" class="muted" style="text-align:center;padding:28px">暂无匹配的接口</td></tr>';
  } else {
    head.innerHTML = '<tr><th>别名</th><th>分类</th><th>组件</th><th>属性</th><th>类型</th><th>默认值</th></tr>';
    const items = (obj.items || []).filter(x => !qv || `${x.alias || ''} ${x.category || ''} ${x.component || ''} ${x.attr || ''}`.toLowerCase().includes(qv));
    body.innerHTML = items.slice(0, 300).map(x => `
      <tr><td class="mono" style="font-weight:500">${esc(x.alias || x.name || '')}</td><td><span class="badge">${esc(x.category || '默认')}</span></td><td class="mono muted">${esc(x.component || '')}</td><td class="mono">${esc(x.attr || '')}</td><td>${esc(x.type || '')}</td><td class="mono muted">${esc(x.default ?? '')}</td></tr>`).join('') || '<tr><td colspan="6" class="muted" style="text-align:center;padding:28px">暂无匹配的接口定义</td></tr>';
  }
}

async function uploadProjectInterface(input) {
  const file = input?.files?.[0];
  if (!file) return;
  if (!ST.projectId) { toast('请先选择项目'); input.value = ''; return; }
  const fd = new FormData();
  fd.append('file', file);
  try {
    const res = await api(`/api/projects/${encodeURIComponent(ST.projectId)}/interfaces/import`, { method: 'POST', body: fd });
    toast(`已导入接口定义：${res.filename}`);
    ST.curInterfaceMeta = { name: res.name, source: 'root' };
    await loadInterfaces();
    if (ST.interfaces.some(it => it.name === res.name && (it.source || 'root') === 'root')) {
      ST.curInterfaceMeta = ST.interfaces.find(it => it.name === res.name && (it.source || 'root') === 'root');
      renderInterfaceSelect();
    }
  } catch (e) { toast('上传失败: ' + e.message); }
  input.value = '';
}

