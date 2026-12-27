// 模板选择器：内置（assets/templates）+ 我的（data/templates）。
// 选用 = 用模板 doc 建一份新草稿，绝不覆盖已有草稿。
// 还提供：存为模板（卡片菜单进入）、导入/导出 JSON、参考图生成模板（需视觉模型）。

import { api } from './api.js';
import { aiConfigured } from './ai.js';
import { thumbSVG } from './thumb.js';
import { $, $$, esc, toast, formDialog, confirmDialog, downloadText, slug } from './ui.js';

const KIND_LABEL = { skeleton: '骨架', example: '范例' };

let templates = [];
let filterKind = 'all';
let filterCategory = 'all';
let bound = false;

export async function openTemplatePicker() {
  if (!bound) bind();
  await refresh();
  const dlg = $('#template-dialog');
  dlg.showModal();
}

function bind() {
  bound = true;
  $('#tpl-close').addEventListener('click', () => $('#template-dialog').close());
  $('#template-dialog').addEventListener('click', (event) => {
    if (event.target === $('#template-dialog')) $('#template-dialog').close();
  });
  $('#tpl-kind').addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-kind]');
    if (!btn) return;
    filterKind = btn.dataset.kind;
    render();
  });
  $('#tpl-cats').addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-cat]');
    if (!btn) return;
    filterCategory = btn.dataset.cat;
    render();
  });
  $('#tpl-grid').addEventListener('click', onGridClick);
  $('#tpl-grid').addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    if (event.target.closest('.tpl-act')) return;
    const card = event.target.closest('.tpl-card');
    if (!card) return;
    event.preventDefault();
    onGridClick(event);
  });
  $('#tpl-import').addEventListener('click', () => $('#file-template').click());
  $('#file-template').addEventListener('change', importTemplate);
  $('#tpl-export').addEventListener('click', exportAllTemplates);
  $('#tpl-image').addEventListener('click', templateFromImage);
  $('#file-tpl-image').addEventListener('change', onImagePicked);
}

async function refresh() {
  try {
    const res = await api.templates();
    templates = res.templates || [];
    render();
  } catch (error) {
    toast(error.message, 'error');
  }
}

function render() {
  $$('#tpl-kind button').forEach((btn) => btn.classList.toggle('on', btn.dataset.kind === filterKind));

  // 类别选项跟随「全部/内置/我的」范围；范围切换后残留的类别自动回到全部
  const kindFiltered = templates.filter((tpl) => {
    if (filterKind === 'builtin' && !tpl.builtIn) return false;
    if (filterKind === 'mine' && tpl.builtIn) return false;
    return true;
  });
  const cats = [...new Set(kindFiltered.map((tpl) => tpl.category))];
  if (filterCategory !== 'all' && !cats.includes(filterCategory)) filterCategory = 'all';

  $('#tpl-cats').innerHTML = ['all', ...cats].map((cat) =>
    `<button class="chip${cat === filterCategory ? ' on' : ''}" data-cat="${esc(cat)}">${cat === 'all' ? '全部类别' : esc(cat)}</button>`).join('');

  const filtered = filterCategory === 'all'
    ? kindFiltered
    : kindFiltered.filter((tpl) => tpl.category === filterCategory);

  $('#tpl-grid').innerHTML = filtered.map(cardHTML).join('');
  $('#tpl-empty').hidden = filtered.length > 0;
}

function cardHTML(tpl) {
  const kindBadge = `<span class="badge">${KIND_LABEL[tpl.kind] || tpl.kind}</span>`;
  const actions = [];
  if (tpl.builtIn) {
    actions.push(`<button class="tpl-act" data-act="copy" data-id="${esc(tpl.id)}" title="复制成我的模板，之后可改可删">复制</button>`);
    actions.push(`<button class="tpl-act" data-act="export" data-id="${esc(tpl.id)}" title="导出这个模板为 JSON">导出</button>`);
  } else {
    actions.push(`<button class="tpl-act" data-act="edit" data-id="${esc(tpl.id)}" title="编辑名称、类别、类型、说明">编辑</button>`);
    actions.push(`<button class="tpl-act" data-act="replace" data-id="${esc(tpl.id)}" title="选一份草稿，用它的内容覆盖这个模板">换内容</button>`);
    actions.push(`<button class="tpl-act" data-act="export" data-id="${esc(tpl.id)}" title="导出这个模板为 JSON">导出</button>`);
    actions.push(`<button class="tpl-act danger" data-act="delete" data-id="${esc(tpl.id)}" title="删除我的模板">删除</button>`);
  }
  return `<article class="tpl-card" data-use="${esc(tpl.id)}" tabindex="0" role="button" title="点击选用，新建一份草稿">
    <div class="thumb">${thumbSVG({ id: `tpl-${tpl.id}`, width: tpl.doc.width, height: tpl.doc.height, items: tpl.doc.items })}</div>
    <div class="tpl-body">
      <div class="tpl-top">
        <h3>${esc(tpl.name)}</h3>
        ${tpl.builtIn ? '' : '<span class="mine">我的</span>'}
      </div>
      <p class="tpl-desc">${esc(tpl.desc) || '—'}</p>
      <div class="tpl-meta">
        <span>${tpl.doc.width}×${tpl.doc.height}</span>
        <span>${esc(tpl.category)}</span>
        ${kindBadge}
        <span class="tpl-actions">${actions.join('')}</span>
      </div>
    </div>
  </article>`;
}

function onGridClick(event) {
  const act = event.target.closest('.tpl-act');
  const card = event.target.closest('.tpl-card');
  if (!card) return;
  const id = act ? act.dataset.id : card.dataset.use;
  const tpl = templates.find((t) => t.id === id);
  if (!tpl) return;
  if (act) {
    event.stopPropagation();
    if (act.dataset.act === 'export') exportTemplate(tpl);
    if (act.dataset.act === 'delete') removeTemplate(tpl);
    if (act.dataset.act === 'edit') editTemplateMeta(tpl);
    if (act.dataset.act === 'replace') replaceTemplateContent(tpl);
    if (act.dataset.act === 'copy') copyBuiltinTemplate(tpl);
    return;
  }
  useTemplate(tpl);
}

async function useTemplate(tpl) {
  try {
    const res = await api.create({ name: tpl.name, doc: tpl.doc });
    $('#template-dialog').close();
    toast(`已从「${tpl.name}」新建草稿`, 'ok');
    location.hash = `#/e/${res.layout.id}`;
  } catch (error) {
    toast(error.message, 'error');
  }
}

function exportTemplate(tpl) {
  const payload = {
    name: tpl.name,
    category: tpl.category,
    kind: tpl.kind,
    desc: tpl.desc,
    doc: tpl.doc,
  };
  downloadText(`${slug(tpl.name)}-template.json`, JSON.stringify(payload, null, 1));
}

async function removeTemplate(tpl) {
  const ok = await confirmDialog(
    '删除这个模板？',
    `「${esc(tpl.name)}」将从我的模板里移除，已用它建的草稿不受影响。`,
    { okText: '删除', danger: true },
  );
  if (!ok) return;
  try {
    await api.templateRemove(tpl.id);
    toast('模板已删除', 'ok');
    await refresh();
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function importTemplate(event) {
  const files = Array.from(event.target.files || []);
  event.target.value = '';
  if (!files.length) return;
  let imported = 0;
  let failed = 0;
  for (const file of files) {
    let data;
    try {
      data = JSON.parse(await file.text());
    } catch (error) {
      toast(`${file.name} 不是合法 JSON`, 'error');
      failed += 1;
      continue;
    }
    // 兼容三种形态：单个模板对象、模板数组、打包文件 {templates: [...]}
    const list = Array.isArray(data) ? data
      : Array.isArray(data?.templates) ? data.templates
      : [data];
    for (const item of list) {
      try {
        await api.templateImport({ template: item });
        imported += 1;
      } catch (error) {
        toast(`${file.name}：${error.message}`, 'error');
        failed += 1;
      }
    }
  }
  if (imported && failed) toast(`已导入 ${imported} 个模板，${failed} 个失败`, 'error');
  else if (imported) toast(`已导入 ${imported} 个模板到「我的」`, 'ok');
  else if (!failed) toast('文件里没有可导入的模板', 'error');
  await refresh();
}

/** 把「我的模板」打包成一个 JSON 文件（导入按钮兼容这个格式，互为备份）。 */
function exportAllTemplates() {
  const mine = templates.filter((tpl) => !tpl.builtIn);
  if (!mine.length) {
    toast('还没有我的模板；先用「存为模板」或「复制」创建一个', 'error');
    return;
  }
  const pack = {
    kind: 'moss-template-pack',
    version: 1,
    exported_at: new Date().toISOString().slice(0, 10),
    templates: mine.map((tpl) => ({
      name: tpl.name,
      category: tpl.category,
      kind: tpl.kind,
      desc: tpl.desc,
      doc: tpl.doc,
    })),
  };
  downloadText(`moss-templates-${pack.exported_at}.json`, JSON.stringify(pack, null, 1));
  toast(`已导出 ${mine.length} 个模板`, 'ok');
}

/** 存为模板：卡片菜单进来，entry 是草稿列表项。同名「我的模板」会询问是否直接更新内容。 */
export async function saveDraftAsTemplate(entry) {
  const record = await api.get(entry.id).catch((error) => {
    toast(error.message, 'error');
    return null;
  });
  if (!record) return;
  await saveDocAsTemplate({ name: entry.name, doc: record.layout.doc });
}

/** 共享保存流程：编辑器（当前画布）和列表页（草稿）都走这里。 */
export async function saveDocAsTemplate({ name, doc }) {
  const values = await promptTemplateMeta({ name });
  if (!values) return;
  try {
    const mine = await myTemplateByName(values.name);
    if (mine) {
      const update = await confirmDialog(
        '已存在同名模板',
        `「${esc(values.name)}」已经是我的模板了。选「更新」会用这份草稿的内容覆盖它（类别等设置保留），选「另存」会新建一个。`,
        { okText: '更新内容', cancelText: '另存新模板' },
      );
      if (update) {
        await api.templateUpdate(mine.id, { doc });
        toast(`已把草稿内容更新到模板「${values.name}」`, 'ok');
        return;
      }
    }
    await api.templateSave({
      name: values.name,
      category: values.category,
      kind: values.kind,
      desc: values.desc,
      doc,
    });
    toast(`已存为我的模板「${values.name}」`, 'ok');
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function myTemplateByName(name) {
  const res = await api.templates();
  return (res.templates || []).find((tpl) => !tpl.builtIn && tpl.name === name) || null;
}

function existingCategories() {
  return [...new Set(templates.map((tpl) => tpl.category))];
}

/** 编辑我的模板的元数据：名称 / 类别 / 类型 / 说明。 */
async function editTemplateMeta(tpl) {
  const values = await formDialog({
    title: '编辑模板',
    message: '改类别分组、名称、类型或说明；内容请用「换内容」从草稿更新。',
    fields: [
      { name: 'name', label: '模板名', value: tpl.name },
      {
        name: 'kind',
        label: '类型',
        type: 'select',
        value: tpl.kind,
        options: [
          { value: 'skeleton', label: '骨架（拿来自由改）' },
          { value: 'example', label: '范例（保留完整内容参考）' },
        ],
      },
      {
        name: 'category',
        label: '类别分组（可选现有，也可输入新的）',
        type: 'text',
        value: tpl.category,
        suggestions: existingCategories(),
        placeholder: '比如：海报电商',
      },
      { name: 'desc', label: '一句话说明', value: tpl.desc || '', placeholder: '这个模板适合什么场景' },
    ],
    okText: '保存修改',
  });
  if (!values) return;
  try {
    await api.templateUpdate(tpl.id, values);
    toast(`模板「${values.name}」已更新`, 'ok');
    await refresh();
  } catch (error) {
    toast(error.message, 'error');
  }
}

/** 用一份现有草稿的内容覆盖模板 doc。 */
async function replaceTemplateContent(tpl) {
  let layouts = [];
  try {
    layouts = (await api.list()).layouts || [];
  } catch (error) {
    toast(error.message, 'error');
    return;
  }
  if (!layouts.length) {
    toast('还没有草稿；先「从模板新建」一份改好，再来更新模板', 'error');
    return;
  }
  const values = await formDialog({
    title: `替换「${tpl.name}」的内容`,
    message: '选一份草稿，它的画布、框和描述会整个覆盖这个模板（元数据保留）。建议先选用模板改出一份草稿，再回到这里更新。',
    fields: [
      {
        name: 'draft',
        label: '来源草稿',
        type: 'select',
        value: String(layouts[0].id),
        options: layouts.map((layout) => ({
          value: String(layout.id),
          label: `${layout.name}（${layout.width}×${layout.height} · ${layout.item_count} 个元素）`,
        })),
      },
    ],
    okText: '覆盖模板内容',
  });
  if (!values) return;
  const ok = await confirmDialog(
    '确认覆盖？',
    `模板「${esc(tpl.name)}」的内容将被「${esc(layouts.find((l) => String(l.id) === values.draft)?.name || values.draft)}」整个替换，原模板内容不可恢复。`,
    { okText: '覆盖', danger: true },
  );
  if (!ok) return;
  try {
    const record = await api.get(Number(values.draft));
    await api.templateUpdate(tpl.id, { doc: record.layout.doc });
    toast(`模板「${tpl.name}」内容已更新`, 'ok');
    await refresh();
  } catch (error) {
    toast(error.message, 'error');
  }
}

/** 内置模板复制成我的，复制后可编辑元数据与内容。 */
async function copyBuiltinTemplate(tpl) {
  const values = await promptTemplateMeta({
    name: `${tpl.name} · 我的`,
    category: tpl.category,
    kind: tpl.kind,
    desc: tpl.desc,
  }, '复制为我的模板');
  if (!values) return;
  try {
    await api.templateSave({
      name: values.name,
      category: values.category,
      kind: values.kind,
      desc: values.desc,
      doc: tpl.doc,
    });
    toast(`已复制为我的模板「${values.name}」`, 'ok');
    filterKind = 'mine';
    await refresh();
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function promptTemplateMeta(defaults = {}, title = '存为我的模板') {
  return formDialog({
    title,
    message: '模板存在本地 data/templates/，可在「从模板新建」里选用、编辑、导出、分享。',
    fields: [
      { name: 'name', label: '模板名', value: defaults.name || '我的模板', placeholder: '比如：我的产品海报' },
      {
        name: 'kind',
        label: '类型',
        type: 'select',
        value: defaults.kind || 'skeleton',
        options: [
          { value: 'skeleton', label: '骨架（拿来自由改）' },
          { value: 'example', label: '范例（保留完整内容参考）' },
        ],
      },
      {
        name: 'category',
        label: '类别分组（可选现有，也可输入新的）',
        type: 'text',
        value: defaults.category || '我的模板',
        suggestions: existingCategories(),
        placeholder: '比如：海报电商',
      },
      { name: 'desc', label: '一句话说明（可选）', value: defaults.desc || '', placeholder: '这个模板适合什么场景' },
    ],
    okText: '保存模板',
  });
}

/** 参考图生成模板：上传图 → 视觉模型析构 → 存为我的模板（需配置视觉模型）。 */
async function templateFromImage() {
  if (!(await aiConfigured())) return;
  $('#file-tpl-image').click();
}

async function onImagePicked(event) {
  const file = (event.target.files || [])[0];
  event.target.value = '';
  if (!file) return;
  let dataUrl;
  try {
    dataUrl = await fileToScaledDataUrl(file);
  } catch (error) {
    toast('这张图读不出来，换一张试试', 'error');
    return;
  }
  toast('AI 正在分析参考图结构，约十几秒…');
  try {
    const res = await api.aiImageTemplate({ data_url: dataUrl });
    toast(`已生成模板「${res.template.name}」，在「我的」里`, 'ok');
    filterKind = 'mine';
    filterCategory = 'all';
    await refresh();
  } catch (error) {
    toast(error.message, 'error');
  }
}

// 前端 canvas 缩放：把大图压到最长边 1280 的 JPEG，省 token 也稳过模型限制
async function fileToScaledDataUrl(file, maxSide = 1280) {
  const bitmap = await createImageBitmap(file);
  try {
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.85);
  } finally {
    bitmap.close?.();
  }
}
