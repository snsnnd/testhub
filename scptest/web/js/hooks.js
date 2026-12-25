/* ---------- Hooks ---------- */
function openHooksModal() {
  if (!ST.curFlow) { toast('请先选择一个流程'); return; }
  const su = document.getElementById('hooksSetupInput');
  const td = document.getElementById('hooksTeardownInput');
  const err = document.getElementById('hooksErr');
  if (su) su.value = JSON.stringify(ST.curFlow.setup || [], null, 2);
  if (td) td.value = JSON.stringify(ST.curFlow.teardown || [], null, 2);
  if (err) err.textContent = '';
  toggleStudioPopover('hooksPopover');
}

function fillHookTemplate(which) {
  const setupExample = [
    {
      id: 'setup_login',
      action: 'http.request',
      label: '登录并提取 token',
      params: {
        method: 'POST',
        path: '/api/v1/auth/login',
        json: { username: '{{hub_username}}', password: '{{hub_password}}' },
        expect_status: 200,
        extract: { token: 'access_token' },
      },
    },
  ];
  const teardownExample = [
    {
      id: 'td_logout',
      action: 'http.request',
      label: '登出清理',
      when: 'token',
      params: {
        method: 'POST',
        path: '/api/v1/auth/logout',
        headers: { Authorization: 'Bearer {{token}}' },
        expect_status: [200, 204, 401],
      },
    },
  ];
  const el = document.getElementById(which === 'setup' ? 'hooksSetupInput' : 'hooksTeardownInput');
  if (!el) return;
  const cur = (el.value || '').trim();
  if (cur && cur !== '[]') {
    if (!window.confirm('目标区域已有内容，用示例覆盖？')) return;
  }
  el.value = JSON.stringify(which === 'setup' ? setupExample : teardownExample, null, 2);
  const err = document.getElementById('hooksErr');
  if (err) err.textContent = '';
}

function applyHooksFromModal(saveAfter = false) {
  if (!ST.curFlow) return;
  const err = document.getElementById('hooksErr');
  try {
    const suRaw = (document.getElementById('hooksSetupInput')?.value || '[]').trim() || '[]';
    const tdRaw = (document.getElementById('hooksTeardownInput')?.value || '[]').trim() || '[]';
    const su = JSON.parse(suRaw);
    const td = JSON.parse(tdRaw);
    if (!Array.isArray(su) || !Array.isArray(td)) throw new Error('setup / teardown 必须为 JSON 数组');
    [...su, ...td].forEach((it, i) => {
      if (!it || typeof it !== 'object' || Array.isArray(it)) throw new Error(`第 ${i + 1} 个钩子步骤必须是对象`);
      if (!it.action) throw new Error(`第 ${i + 1} 个钩子步骤缺少 action 字段`);
    });
    ST.curFlow.setup = su;
    ST.curFlow.teardown = td;
    syncFlowHeader();
    if (err) err.textContent = '';
    if (saveAfter) { saveCurrentFlow(); closePopovers(); }
    else { closePopovers(); toast(`已应用钩子（setup ${su.length} / teardown ${td.length}），记得点「保存」`); }
  } catch (e) {
    if (err) err.textContent = e.message;
  }
}

