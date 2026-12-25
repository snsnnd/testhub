/* ---------- Init ---------- */
async function init() {
  try {
    if (localStorage.getItem('testhub.railCollapsed') === '1') applyRailState(true);
  } catch (e) {}
  bindCanvasEvents();
  document.addEventListener('click', (e) => {
    if (e.target.closest('.popover-panel')) return;
    if (e.target.closest('[onclick*="toggleStudioPopover"]')) return;
    closePopovers();
  });
  ST.followRun = false;
  await loadProjects(false);
  startJobMonitor();
}

document.addEventListener('DOMContentLoaded', init);
