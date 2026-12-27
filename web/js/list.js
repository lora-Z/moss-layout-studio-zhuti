import { api } from './api.js';
import { openAiGenerate, openAiConfig } from './ai.js';
import { openTemplatePicker, saveDraftAsTemplate } from './templates.js';
import { sizeFor } from './layout.js';
import { thumbSVG } from './thumb.js';
import {
  $, esc, toast, timeAgo, formDialog, confirmDialog, showMenu, downloadText, copyText, slug,
} from './ui.js';

let entries = [];
let query = '';
let bound = false;
let batchMode = false;      // 批量编辑模式：点卡片改选中，不再直接进编辑器
let batchSel = new Set();   // 批量模式里选中的草稿 id

let aiHooked = false; // 后台任务完成事件的监听只挂一次

export async function mountList() {
  if (!bound) bind();
  await refresh();
  // 后台 AI 任务完成时刷新列表，新草稿直接出现（事件来自 ai.js，解耦避免循环引用）
  if (!aiHooked) {
    aiHooked = true;
    window.addEventListener('ai-draft-created', () => {
      if (!$('#view-list').hidden) refresh();
    });
  }
}

function bind() {
  bound = true;
  $('#btn-new').addEventListener('click', createLayout);
  $('#btn-empty-new').addEventListener('click', createLayout);
  $('#btn-example').addEventListener('click', loadExample);
  $('#btn-ai').addEventListener('click', openAiGenerate);
  $('#btn-ai-config').addEventListener('click', openAiConfig);
  $('#btn-templates').addEventListener('click', () => openTemplatePicker());
  $('#btn-import').addEventListener('click', () => $('#file-json').click());
  $('#file-json').addEventListener('change', importFile);
  $('#search').addEventListener('input', (event) => {
    query = event.target.value.trim();
    render();
  });
  $('#grid').addEventListener('click', onGridClick);
  $('#btn-batch').addEventListener('click', () => setBatchMode(!batchMode));
  $('#batch-exit').addEventListener('click', () => setBatchMode(false));
  $('#batch-all').addEventListener('click', () => {
    filteredEntries().forEach((entry) => batchSel.add(entry.id));
    updateBatchBar();
    render();
  });
  $('#batch-none').addEventListener('click', () => {
    batchSel.clear();
    updateBatchBar();
    render();
  });
  $('#batch-dup').addEventListener('click', batchDuplicate);
  $('#batch-del').addEventListener('click', batchRemove);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && batchMode) setBatchMode(false);
  });
  $('#grid').addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    if (event.target.closest('.dots')) return;
    const card = event.target.closest('.card');
    if (!card) return;
    event.preventDefault();
    const id = Number(card.dataset.id);
    if (batchMode) {
      if (batchSel.has(id)) batchSel.delete(id);
      else batchSel.add(id);
      updateBatchBar();
      render();
      return;
    }
    openLayout(id);
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== '/' || $('#view-list').hidden) return;
    const tag = (event.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    event.preventDefault();
    $('#search').focus();
  });
  // 桌面窗口里没有浏览器标签页：REST API 链接会让窗口变成一堆 JSON，藏掉
  if (!setupDesktop()) {
    window.addEventListener('pywebviewready', () => setupDesktop(), { once: true });
  }
  api.health().then((info) => {
    $('#store-path').textContent = `${info.data || '本地数据'} · SQLite`;
    $('#store-path').title = info.data || '';
  }).catch(() => {
    $('#store-path').textContent = '本地数据 · SQLite';
  });
}

function setupDesktop() {
  return Boolean(window.pywebview);
}

async function refresh() {
  try {
    const res = await api.list();
    entries = res.layouts || [];
    render();
  } catch (error) {
    toast(error.message, 'error');
  }
}

function filteredEntries() {
  const needle = query.toLowerCase();
  return needle
    ? entries.filter((entry) => `${entry.name} ${entry.caption}`.toLowerCase().includes(needle))
    : entries;
}

function render() {
  const filtered = filteredEntries();

  const totalItems = entries.reduce((sum, entry) => sum + entry.item_count, 0);
  $('#stats').textContent = entries.length ? `${entries.length} 份 · ${totalItems} 个元素` : '';

  $('#grid').innerHTML = filtered.map(cardHTML).join('');
  $('#grid').hidden = !filtered.length;
  $('#empty').hidden = Boolean(filtered.length);

  if (!filtered.length) {
    const title = $('#empty h2');
    const text = $('#empty p');
    const actions = $('.empty-actions');
    if (!entries.length) {
      title.textContent = '还没有草稿';
      text.textContent = '新建一张空白画布，或把已有的 layout JSON 导进来。';
      actions.hidden = false;
    } else {
      title.textContent = '没有匹配的草稿';
      text.textContent = '换个关键词，或者清空搜索。';
      actions.hidden = true;
    }
  }
}

function cardHTML(entry) {
  const caption = entry.caption ? esc(entry.caption) : '还没有整图描述';
  const selected = batchSel.has(entry.id);
  const cls = `card${batchMode ? ' batch' : ''}${selected ? ' picked' : ''}`;
  const pick = batchMode ? `<span class="pick${selected ? ' on' : ''}"></span>` : '';
  const dots = batchMode ? '' : '<button class="dots" data-menu="' + entry.id + '" title="更多操作" aria-label="更多操作">⋯</button>';
  return `<article class="${cls}" data-id="${entry.id}" tabindex="0" role="button" aria-label="${esc(entry.name)}">
    ${pick}
    <div class="thumb">${thumbSVG({ id: entry.id, width: entry.width, height: entry.height, items: entry.items })}</div>
    <div class="card-body">
      <div class="ctop">
        <h3>${esc(entry.name)}</h3>
        ${dots}
      </div>
      <p class="ccap${entry.caption ? '' : ' is-empty'}">${caption}</p>
      <div class="cmeta">
        <span>${entry.width}×${entry.height}</span>
        <i class="dotsep"></i>
        <span>${entry.item_count} 个元素</span>
        <i class="dotsep"></i>
        <span>${timeAgo(entry.updated_at)}</span>
        ${entry.has_image ? '<span class="badge">有底图</span>' : ''}
      </div>
    </div>
  </article>`;
}

/** 进入 / 退出批量编辑模式。 */
function setBatchMode(on) {
  batchMode = on;
  if (!on) batchSel.clear();
  const btn = $('#btn-batch');
  btn.textContent = on ? '退出批量' : '批量编辑';
  btn.classList.toggle('active', on);
  $('#batch-bar').hidden = !on;
  updateBatchBar();
  render();
}

function updateBatchBar() {
  $('#batch-count').textContent = `已选 ${batchSel.size} 份`;
  $('#batch-dup').disabled = !batchSel.size;
  $('#batch-del').disabled = !batchSel.size;
}

/** 批量复制：逐个调现有接口，个别失败不中断，最后汇总。 */
async function batchDuplicate() {
  const ids = [...batchSel];
  let ok = 0;
  let fail = 0;
  for (const id of ids) {
    try {
      await api.duplicate(id);
      ok += 1;
    } catch {
      fail += 1;
    }
  }
  toast(`复制完成：成功 ${ok} 份${fail ? `，失败 ${fail} 份` : ''}`, fail ? 'error' : 'ok');
  setBatchMode(false);
  await refresh();
}

/** 批量删除：确认后逐个删除，汇总结果。 */
async function batchRemove() {
  const ids = [...batchSel];
  const go = await confirmDialog('批量删除草稿',
    `将删除选中的 ${ids.length} 份草稿，该操作不可恢复。确定要删除吗？`,
    { danger: true, okText: '全部删除' });
  if (!go) return;
  let ok = 0;
  let fail = 0;
  for (const id of ids) {
    try {
      await api.remove(id);
      ok += 1;
    } catch {
      fail += 1;
    }
  }
  toast(`删除完成：成功 ${ok} 份${fail ? `，失败 ${fail} 份` : ''}`, fail ? 'error' : 'ok');
  setBatchMode(false);
  await refresh();
}

function findEntry(id) {
  return entries.find((entry) => entry.id === id);
}

function openLayout(id) {
  location.hash = `#/e/${id}`;
}

function onGridClick(event) {
  const card = event.target.closest('.card');
  if (!card) return;
  const id = Number(card.dataset.id);
  if (batchMode) {
    if (batchSel.has(id)) batchSel.delete(id);
    else batchSel.add(id);
    updateBatchBar();
    render();
    return;
  }
  const dots = event.target.closest('.dots');
  if (dots) {
    event.preventDefault();
    event.stopPropagation();
    openCardMenu(dots, id);
    return;
  }
  openLayout(id);
}

function openCardMenu(anchor, id) {
  const entry = findEntry(id);
  if (!entry) return;
  showMenu(anchor, [
    { label: '打开', onClick: () => openLayout(id) },
    { sep: true },
    { label: '重命名', onClick: () => renameLayout(entry) },
    { label: '复制一份', onClick: () => duplicateLayout(entry) },
    { label: '存为模板', onClick: () => saveDraftAsTemplate(entry) },
    { label: '复制 MOSS 提示词', onClick: () => copyPrompt(entry) },
    { label: '下载草稿 JSON', onClick: () => downloadDraft(entry) },
    { sep: true },
    { label: '删除', danger: true, onClick: () => removeLayout(entry) },
  ]);
}

async function createLayout() {
  const values = await formDialog({
    title: '新建画布',
    fields: [
      { name: 'name', label: '名称', value: '未命名画布', placeholder: '比如：春季新品海报' },
      {
        name: 'ratio',
        label: '比例',
        type: 'select',
        value: '3:4',
        options: [
          ['1:1', '1:1 方图'], ['4:3', '4:3 横图'], ['3:4', '3:4 竖图'],
          ['16:9', '16:9 宽屏'], ['9:16', '9:16 手机'], ['21:9', '21:9 长横幅'],
          ['1:8', '1:8 条漫'], ['3:2', '3:2 横构图'], ['2:3', '2:3 竖构图'],
        ].map(([value, label]) => ({ value, label })),
      },
      {
        name: 'mp',
        label: '目标像素',
        type: 'select',
        value: '1.5',
        options: [
          { value: '1', label: '1 MP' },
          { value: '1.5', label: '1.5 MP' },
          { value: '2', label: '2 MP' },
          { value: '4', label: '4 MP' },
        ],
      },
    ],
    okText: '创建',
  });
  if (!values) return;
  const size = sizeFor(values.ratio, Number(values.mp));
  try {
    const res = await api.create({
      name: values.name || '未命名画布',
      width: size[0],
      height: size[1],
    });
    openLayout(res.layout.id);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function loadExample() {
  try {
    const example = await api.example();
    const res = await api.create({ name: example.name, doc: example.doc });
    toast('示例已载入', 'ok');
    openLayout(res.layout.id);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function importFile(event) {
  const files = Array.from(event.target.files || []);
  event.target.value = '';
  if (!files.length) return;

  const parsedFiles = [];
  for (const file of files) {
    const text = await file.text();
    try {
      parsedFiles.push({ file, text, data: JSON.parse(text) });
    } catch (error) {
      toast(`${file.name} 解析失败：${error.message}`, 'error');
      return;
    }
  }

  const isNotes = (data) => Boolean(
    data && typeof data === 'object' && data.summary_zh !== undefined && !data.summary
    && (!Array.isArray(data.items)
      || data.items.every((item) => item && item.bbox === undefined && item.caption_zh !== undefined)),
  );
  const draft = parsedFiles.find((entry) => !isNotes(entry.data) && entry.data && typeof entry.data === 'object');
  const notes = parsedFiles.find((entry) => isNotes(entry.data));
  if (!draft) {
    toast('只找到旧的 .notes.json，请把草稿 JSON 一起选中', 'error');
    return;
  }

  const name = draft.file.name
    .replace(/\.json$/i, '')
    .replace(/\.(draft|layout|prompt)$/i, '');

  let size = {};
  if (draft.data?.bbox_coord_space === 'abs_centralized' && !draft.data.width) {
    const values = await formDialog({
      title: '这份是编译稿',
      message: '编译稿的坐标以画布中心为原点，本身不带尺寸。填一下原画布大小，才能换回左上原点。',
      fields: [
        { name: 'width', label: '画布宽', type: 'number', value: '1152' },
        { name: 'height', label: '画布高', type: 'number', value: '1536' },
      ],
      okText: '继续导入',
    });
    if (!values) return;
    size = {
      width: Math.max(16, Math.round((Number(values.width) || 1152) / 16) * 16),
      height: Math.max(16, Math.round((Number(values.height) || 1536) / 16) * 16),
    };
  }

  try {
    const res = await api.importJson({
      name,
      json: draft.text,
      notes: notes ? notes.data : undefined,
      ...size,
    });
    await refresh();
    if (res.warnings?.length) toast(res.warnings[0], 'ok');
    else if (notes) toast('草稿和中文参考一起导入了（中文已并进图层描述）', 'ok');
    openLayout(res.layout.id);
  } catch (error) {
    toast(`导入失败：${error.message}`, 'error');
  }
}

async function renameLayout(entry) {
  const values = await formDialog({
    title: '重命名',
    fields: [{ name: 'name', label: '名称', value: entry.name }],
    okText: '保存',
  });
  if (!values || !values.name) return;
  try {
    await api.update(entry.id, { name: values.name });
    await refresh();
    toast('已重命名', 'ok');
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function duplicateLayout(entry) {
  try {
    await api.duplicate(entry.id);
    await refresh();
    toast('已复制一份', 'ok');
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function copyPrompt(entry) {
  try {
    const record = await api.get(entry.id);
    const res = await api.compile({ doc: record.layout.doc });
    if (res.validation.errors.length) {
      toast(res.validation.errors[0], 'error');
      return;
    }
    if (await copyText(res.formats.moss)) toast('MOSS 提示词已复制', 'ok');
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function downloadDraft(entry) {
  try {
    const record = await api.get(entry.id);
    const res = await api.compile({ doc: record.layout.doc });
    downloadText(`${slug(entry.name)}-draft.json`, res.formats.draft);
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function removeLayout(entry) {
  const ok = await confirmDialog(
    '删除这份草稿？',
    `「${esc(entry.name)}」将被永久删除，不能恢复。`,
    { okText: '删除', danger: true },
  );
  if (!ok) return;
  try {
    await api.remove(entry.id);
    await refresh();
    toast('已删除', 'ok');
  } catch (error) {
    toast(error.message, 'error');
  }
}
