/* TestHub Studio v3 — Project-Centric, Plugin-Aware, Hooks + OpenAPI + Env Editor */
const ST = {
  view: 'overview',
  projects: [],
  projectId: '',
  project: null,
  envs: [],
  curEnv: '',
  envDraft: null,
  envModalSel: '',
  envRevealed: false,
  plugins: { packs: [], steps: [], resources: [], importers: [], listeners: [], load_errors: [] },
  atoms: [],
  pluginFilter: 'all',
  flows: [],
  flowCategory: 'all',
  curFlow: null,
  selNodeId: null,
  interfaces: [],
  curInterface: null,
  curInterfaceMeta: null,
  reports: [],
  curReport: null,
  reportFilter: 'all',
  reportCategory: 'all',
  reportSearch: '',
  reportReqSeq: 0,
  reportTab: 'steps',
  overviewEnv: 'all',
  drag: null,
  portLabels: { out: '下一步', always: '顺序', pass: '通过', fail: '失败', true: '是', false: '否', body: '循环体', done: '完成' },
  activeJobId: null,
  activeEs: null,
  liveNodeStatus: {},
  liveEdgeStatus: {},
  liveStepLog: [],
  liveVisitedNodes: {},
  liveRunningNodes: {},
  liveActiveNode: null,
  liveStepCount: 0,
  liveStartedAt: 0,
  liveFinished: false,
  followRun: false,
  runMode: 'full',
  runHudCollapsed: false,
  jobMonitor: null,
  jobDoneInfo: null,
  validation: null,
  drawer: null,
};

const SECRET_RE = /(password|passwd|secret|token|api[_-]?key|authorization|cookie|private[_-]?key)/i;
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const q = (s) => esc(JSON.stringify(String(s ?? '')));

function toast(msg, ms = 2600) {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(window.__tTimer);
  window.__tTimer = setTimeout(() => { el.style.display = 'none'; }, ms);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let txt = '';
    try { txt = await res.text(); } catch (e) {}
    throw new Error(txt || `HTTP ${res.status}`);
  }
  return res.json();
}

function jsonHeaders() { return { 'Content-Type': 'application/json' }; }

