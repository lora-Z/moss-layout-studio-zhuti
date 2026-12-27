import { $, initDialogs } from './ui.js';
import { initAiDialog, initGenDialog } from './ai.js';
import { initLogs } from './logs.js';
import { mountList } from './list.js';
import { mountEditor, leaveEditor } from './editor.js';
import { initTheme } from './theme.js';

initDialogs();
initAiDialog();
initGenDialog();
initLogs();
initTheme();

let current = '';

function show(view) {
  $('#view-list').hidden = view !== 'list';
  $('#view-edit').hidden = view !== 'edit';
  document.body.dataset.view = view;
  // AI 任务按钮组跟随视图：列表页在「导入 JSON」左侧，编辑页在「底图」按钮左侧；
  // 「运行日志」按钮只在列表页显示
  const box = document.getElementById('ai-tasks');
  const anchor = view === 'edit' ? document.getElementById('b-image') : document.getElementById('btn-import');
  if (box) {
    box.dataset.view = view;
    if (anchor?.parentElement) anchor.parentElement.insertBefore(box, anchor);
  }
}

async function route() {
  const match = location.hash.match(/^#\/e\/(\d+)/);
  if (match) {
    show('edit');
    current = 'edit';
    await mountEditor(Number(match[1]));
    return;
  }
  if (current === 'edit') await leaveEditor();
  show('list');
  current = 'list';
  document.title = 'MOSS Layout Studio · JSON 提示词画布';
  await mountList();
}

window.addEventListener('hashchange', route);

if (!location.hash) history.replaceState(null, '', '#/');
route();
