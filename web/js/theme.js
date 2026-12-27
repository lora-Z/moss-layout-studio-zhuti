// 主题三态：system（跟随系统）/ light / dark，持久化在 localStorage。
// html[data-theme] 只有 dark/light 两个实际值，system 在这里解析后再落到 data-theme。
// index.html 头部有一段同约定的内联脚本，负责首屏防闪烁，两边改动要同步。

const KEY = 'moss-theme';
const mq = window.matchMedia('(prefers-color-scheme: dark)');
const ORDER = ['system', 'light', 'dark'];

export function getMode() {
  try {
    const v = localStorage.getItem(KEY);
    return v === 'light' || v === 'dark' ? v : 'system';
  } catch {
    return 'system';
  }
}

function resolved() {
  const mode = getMode();
  return mode === 'system' ? (mq.matches ? 'dark' : 'light') : mode;
}

function persist(mode) {
  try { localStorage.setItem(KEY, mode); } catch { /* 隐私模式等存不了就算了 */ }
  // 桌面壳：把偏好交给 Python 存盘，下次启动窗口底色不闪错色
  try { window.pywebview?.api?.save_theme?.(mode); } catch { /* 网页版没有这个桥 */ }
}

function paint() {
  const theme = resolved();
  const mode = getMode();
  document.documentElement.dataset.theme = theme;
  const label = mode === 'system'
    ? `跟随系统（当前${theme === 'dark' ? '黑夜' : '白天'}）`
    : theme === 'dark' ? '黑夜' : '白天';
  document.querySelectorAll('.theme-toggle').forEach((btn) => {
    btn.dataset.mode = mode;
    btn.title = `主题：${label}，点击切换`;
  });
}

export function cycleTheme() {
  const next = ORDER[(ORDER.indexOf(getMode()) + 1) % ORDER.length];
  persist(next);
  paint();
}

export function initTheme() {
  paint();
  mq.addEventListener('change', () => { if (getMode() === 'system') paint(); });
  document.querySelectorAll('.theme-toggle').forEach((btn) => {
    btn.addEventListener('click', cycleTheme);
  });
}
