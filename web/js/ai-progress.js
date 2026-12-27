// AI 任务的后台状态：「后台」按钮 + 悬停面板。
// 按钮常驻（跟随视图挂在「导入 JSON」/「底图」左侧），跑任务时显示转圈和数量角标；
// 鼠标悬停展开面板，每个任务一行：标签 + 阶段/百分比/秒数，行内按进度填色。
// 流式任务推真实百分比，普通任务按时间估算（90% 封顶）；350ms 内完成的快速任务不留痕。

const STEPS = [
  [0, 'AI 处理中…'],
  [5000, '仍在生成，推理模型可能要 30 秒以上'],
  [45000, '还在跑，大请求有时要一分钟'],
];

let slots = new Map(); // 任务号 → 状态 + 行元素
let seq = 0;
let tickTimer = null;

const container = () => document.getElementById('ai-tasks');

const esc = (value) => String(value == null ? '' : value)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

/** 确保按钮和面板结构存在（常驻）。 */
function ensureChrome() {
  const root = container();
  if (!root || root.querySelector('.ai-bg-btn')) return root;
  root.innerHTML = '<button type="button" class="btn ai-bg-btn" title="AI 后台任务">'
    + '<span class="ai-bg-spin"></span><span>后台</span><em class="ai-bg-count"></em></button>'
    + '<button type="button" class="btn ai-log-btn" title="查看运行日志，排查问题用">运行日志</button>'
    + '<div class="ai-bg-pop"><div class="ai-bg-empty">暂无后台任务</div></div>';
  return root;
}

function renderChrome() {
  const root = ensureChrome();
  if (!root) return;
  const btn = root.querySelector('.ai-bg-btn');
  const revealed = [...slots.values()].filter((s) => !s.el.hidden && !s.done);
  btn.classList.toggle('busy', revealed.length > 0);
  root.querySelector('.ai-bg-count').textContent = revealed.length > 1 ? String(revealed.length) : '';
  const pop = root.querySelector('.ai-bg-pop');
  pop.querySelector('.ai-bg-empty').hidden = slots.size > 0;
}

/** 没有真实百分比时按时间估算（12 秒常数放缓，90% 封顶，留 10% 给收尾）。 */
function estimatedPct(elapsed) {
  return Math.min(90, Math.round(90 * (1 - Math.exp(-elapsed / 12000))));
}

function renderSlot(slot) {
  const elapsed = Date.now() - slot.startedAt;
  const secs = Math.round(elapsed / 1000);
  const target = slot.pct == null ? estimatedPct(elapsed) : slot.pct;
  slot.shown = Math.max(slot.shown, target); // 单调不回退
  const head = slot.stage || [...STEPS].reverse().find(([ms]) => elapsed >= ms)[1];
  slot.el.querySelector('.ai-task-text').textContent = `${head} ${slot.shown}% · ${secs}s`;
  slot.el.querySelector('.ai-task-fill').style.width = `${Math.max(2, slot.shown)}%`;
}

function tickAll() {
  for (const slot of slots.values()) {
    if (!slot.done) renderSlot(slot);
  }
}

function ensureTicker() {
  if (!tickTimer) tickTimer = setInterval(tickAll, 1000);
}

function maybeStopTicker() {
  if (!slots.size && tickTimer) {
    clearInterval(tickTimer);
    tickTimer = null;
  }
}

function removeSlot(slot) {
  clearTimeout(slot.revealTimer);
  slot.el.remove();
  slots.delete(slot.id);
  maybeStopTicker();
  renderChrome();
}

/** 领一个任务槽，返回任务号；label 显示在面板行上。 */
export function aiBusyStart(label) {
  const root = ensureChrome();
  if (!root) return null;
  const id = `t${seq += 1}`;
  const el = document.createElement('div');
  el.className = 'ai-task running';
  el.hidden = true; // 350ms 防闪现：快速任务不留痕
  el.innerHTML = `<span class="ai-task-label">${esc(label || 'AI 任务')}</span>`
    + '<span class="ai-task-text"></span><i class="ai-task-fill"></i>';
  root.querySelector('.ai-bg-pop').appendChild(el);
  const slot = { id, label: label || 'AI 任务', stage: '', pct: null, shown: 0, startedAt: Date.now(), el, revealTimer: null, done: false };
  slots.set(id, slot);
  slot.revealTimer = setTimeout(() => {
    el.hidden = false;
    renderSlot(slot);
    renderChrome();
  }, 350);
  ensureTicker();
  renderChrome();
  return id;
}

/** 流式任务推进：event = {t:'stage'|'chars', name?, pct?}，pct 单调不回退。 */
export function aiBusyProgress(id, event) {
  const slot = slots.get(id);
  if (!slot) return;
  if (event.t === 'stage' && event.name) slot.stage = event.name;
  if (typeof event.pct === 'number') {
    slot.pct = slot.pct == null ? event.pct : Math.max(slot.pct, event.pct);
  }
  if (!slot.el.hidden) renderSlot(slot);
}

/** 还在跑的任务数（含 350ms 防闪现期内的）。 */
export function aiBusyCount() {
  return [...slots.values()].filter((s) => !s.done).length;
}

/** 任务结束：行填满变绿/红停留 1.6 秒后消失；从没显示过的直接清掉。 */
export function aiBusyEnd(id, ok) {
  const slot = slots.get(id);
  if (!slot) return;
  clearTimeout(slot.revealTimer);
  if (slot.el.hidden) {
    removeSlot(slot);
    return;
  }
  const secs = Math.round((Date.now() - slot.startedAt) / 1000);
  slot.done = true;
  slot.el.className = `ai-task ${ok ? 'ok' : 'err'}`;
  slot.el.querySelector('.ai-task-fill').style.width = '100%';
  slot.el.querySelector('.ai-task-text').textContent = `${ok ? '✓' : '✗'} ${slot.label}${ok ? '完成' : '失败'} · ${secs}s`;
  renderChrome();
  setTimeout(() => removeSlot(slot), 1600);
}

// 「后台」按钮常驻：模块加载即建（视图切换时由 main.js 挪锚点）
ensureChrome();
