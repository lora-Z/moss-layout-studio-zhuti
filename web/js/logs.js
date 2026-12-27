// 运行日志：诊断日志的查看 / 筛选 / 导出 / 清空，外加前端 JS 错误的全局捕获与上报。
// 日志由服务端统一埋点（server.py dispatch），这里只负责展示和错误上报。

import { api } from './api.js';
import { $, esc, toast, confirmDialog, downloadText } from './ui.js';

let logs = [];
let errorsOnly = false;

function rowTime(ts) {
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? String(ts) : d.toLocaleTimeString('zh-CN', { hour12: false });
}

function render() {
  const list = $('#logs-list');
  if (!list) return;
  const shown = errorsOnly ? logs.filter((l) => l.level === 'error') : logs;
  list.innerHTML = shown.length
    ? shown.map((l) => {
        const dur = l.duration_ms == null ? '' : (l.duration_ms >= 1000 ? `${(l.duration_ms / 1000).toFixed(1)}s` : `${l.duration_ms}ms`);
        const ctxText = Object.keys(l.ctx || {}).length ? `\nctx ${JSON.stringify(l.ctx)}` : '';
        const detail = [l.detail, ctxText].filter(Boolean).join('');
        return `<div class="log-row ${l.level}">`
          + `<div class="log-line"><b>${l.level === 'error' ? '✗' : '✓'}</b>`
          + `<span class="log-time">${esc(rowTime(l.ts))}</span>`
          + `<span class="log-kind">${esc(l.kind)}</span>`
          + `<span class="log-src">${esc(l.source)}</span>`
          + `<span class="log-summary">${esc(l.summary)}</span>`
          + `<span class="log-dur">${esc(dur)}</span></div>`
          + (detail ? `<pre class="log-detail" hidden>${esc(detail)}</pre>` : '')
          + `</div>`;
      }).join('')
    : '<div class="logs-empty">暂无日志</div>';
}

async function refreshLogs() {
  try {
    const res = await api.listLogs();
    logs = res.logs || [];
    render();
  } catch (error) {
    toast(error.message, 'error');
  }
}

function openLogs() {
  $('#logs-dialog').showModal();
  refreshLogs();
}

export function initLogs() {
  const dlg = $('#logs-dialog');
  if (!dlg) return;
  document.querySelector('.ai-log-btn')?.addEventListener('click', openLogs);
  $('#logs-close').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (event) => {
    if (event.target === dlg) dlg.close();
  });
  $('#logs-err-only').addEventListener('change', (event) => {
    errorsOnly = event.target.checked;
    render();
  });
  $('#logs-refresh').addEventListener('click', refreshLogs);
  $('#logs-export').addEventListener('click', () => {
    if (!logs.length) {
      toast('还没有日志可导出', 'error');
      return;
    }
    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
    downloadText(`moss-运行日志-${stamp}.json`, JSON.stringify(logs, null, 2));
    toast(`已导出 ${logs.length} 条日志`, 'ok');
  });
  $('#logs-clear').addEventListener('click', async () => {
    if (!(await confirmDialog('清空运行日志', '把全部运行日志清掉？该操作不可恢复。', { danger: true, okText: '清空' }))) return;
    try {
      await api.clearLogs();
      logs = [];
      render();
      toast('已清空', 'ok');
    } catch (error) {
      toast(error.message, 'error');
    }
  });
  $('#logs-list').addEventListener('click', (event) => {
    const row = event.target.closest('.log-row');
    if (!row) return;
    const detail = row.querySelector('.log-detail');
    if (detail) detail.hidden = !detail.hidden;
  });

  // 前端 JS 错误全局捕获：未捕获异常和未处理的 Promise 拒绝都上报落库
  const report = (summary, detail) => {
    api.logFront({
      level: 'error',
      kind: 'js',
      summary: String(summary || '未知错误').slice(0, 300),
      detail: String(detail || '').slice(0, 2000),
      ctx: {
        view: document.body.dataset.view || '',
        hash: location.hash,
        ua: navigator.userAgent.slice(0, 120),
      },
    }).catch(() => {}); // 上报失败静默，避免错误处理本身再抛错
  };
  window.addEventListener('error', (e) => report(e.message, e.error?.stack || `${e.filename || ''}:${e.lineno || ''}:${e.colno || ''}`));
  window.addEventListener('unhandledrejection', (e) => {
    const reason = e.reason;
    report(reason?.message || String(reason), reason?.stack || String(reason));
  });
}
