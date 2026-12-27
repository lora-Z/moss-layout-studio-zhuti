// AI 多模型支持：档案管理弹窗（服务商预设 / 地址 / 模型 / key / 能力标注）、
// 功能绑定默认档案、各功能对话框里临时切换模型。
// key 只在首次填写时发给后端，之后配置回显的是打码值。

import { $, esc, confirmDialog, formDialog, toast, fileToScaledDataUrl } from './ui.js';
import { aiBusyProgress, aiBusyCount } from './ai-progress.js';
import { api } from './api.js';
import { sizeFor } from './layout.js';

export const AI_PRESETS = [
  { value: 'zhipu', label: '智谱 GLM', baseUrl: 'https://open.bigmodel.cn/api/paas/v4', model: 'glm-4.5-air' },
  { value: 'deepseek', label: 'DeepSeek', baseUrl: 'https://api.deepseek.com', model: 'deepseek-chat' },
  { value: 'moonshot', label: 'Kimi 月之暗面', baseUrl: 'https://api.moonshot.cn/v1', model: 'kimi-latest' },
  { value: 'qwen', label: '通义千问', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus' },
  { value: 'custom', label: '自定义（OpenAI 兼容）', baseUrl: '', model: '' },
];

const FEATURES = ['draft', 'polish', 'imageTemplate'];
const FEATURE_LABELS = { draft: '生成画布', polish: '描述润色', imageTemplate: '图生模板' };
const CAP_NAMES = { vision: '视觉', reasoning: '推理', thinking: '思考' };

let aiState = null; // 最近一次 GET /api/ai/config 的缓存

const presetDef = (value) => AI_PRESETS.find((p) => p.value === value) || AI_PRESETS[4];
const capsLabel = (caps) => (caps || []).map((c) => CAP_NAMES[c] || c).join('·');

async function refreshAiState() {
  aiState = await api.aiConfig();
  return aiState;
}

export async function aiConfigured() {
  try {
    await refreshAiState();
  } catch (error) {
    toast(error.message, 'error');
    return false;
  }
  if (!aiState.configured) {
    toast('先配置 AI 服务（接口地址、模型、API key）', 'error');
    await openAiConfig();
    return false;
  }
  return true;
}

/** 生成「模型」下拉字段：所有配置完整档案 × 各自可用模型，默认上次用 / 功能绑定的那个。 */
async function profileField(feature, { label = '模型', message } = {}) {
  const state = await refreshAiState();
  const usable = state.profiles.filter((p) => p.configured);
  if (!usable.length) {
    toast('还没有配置完整的 AI 档案', 'error');
    await openAiConfig();
    return null;
  }
  const options = usable.flatMap((p) => {
    const pname = p.name || p.model || '未命名档案';
    const models = p.models || [];
    return models.map((m) => {
      const badge = capsLabel(m.caps);
      return { value: `${p.id}:${m.name}`, label: `${pname} / ${m.name}${badge ? `（${badge}）` : ''}` };
    });
  });
  if (!options.length) {
    toast('档案里还没有可用模型：到 AI 配置里「拉取」或手动添加', 'error');
    await openAiConfig();
    return null;
  }
  const fallback = state.lastUsed[feature] || state.assign[feature];
  const def = options.some((o) => o.value === fallback) ? fallback : options[0].value;
  return {
    dialog: {
      title: '选择模型',
      ...(message ? { message } : {}),
      fields: [{
        name: 'profile', label, type: 'select', value: def,
        options,
      }],
      okText: '确定',
    },
    def,
    usable,
  };
}

async function pickProfile(feature, { title, message, okText, requireVision = false } = {}) {
  const field = await profileField(feature, { message });
  if (!field) return null;
  const { usable } = field;
  // 视觉能力按「模型自身」的标注判断，不再看档案级
  const modelHasVision = (ref) => {
    const [pid, modelName] = ref.split(':');
    const prof = usable.find((p) => p.id === pid);
    const entry = (prof?.models || []).find((m) => m.name === modelName);
    return Boolean(entry && (entry.caps || []).includes('vision'));
  };
  const visionOpts = field.dialog.fields[0].options.filter((o) => modelHasVision(o.value));
  const preferred = requireVision && visionOpts.length ? visionOpts : field.dialog.fields[0].options;
  field.dialog.fields[0].value = preferred.some((o) => o.value === field.def) ? field.def : preferred[0].value;
  field.dialog.title = title || field.dialog.title;
  if (okText) field.dialog.okText = okText;
  const values = await formDialog(field.dialog);
  if (!values) return null;
  if (requireVision && !modelHasVision(values.profile)) {
    const [pid, modelName = ''] = values.profile.split(':');
    const chosen = usable.find((p) => p.id === pid);
    const go = await confirmDialog(
      '这个模型没标视觉能力',
      `「${chosen?.name || '未命名档案'} / ${modelName}」没标注视觉能力，可能读不了参考图。还要用它吗？`,
      { okText: '继续', cancelText: '换一个' },
    );
    if (!go) return null;
  }
  return values.profile;
}

/* ── 档案管理弹窗 ─────────────────────────────────────────────────────── */

let dialogProfiles = []; // 弹窗内的工作副本（含未保存的修改）
let dialogAssign = {};
let editingId = null;
let prevPreset = presetDef('custom');

const genId = () => `p${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;

function currentProfile() {
  return dialogProfiles.find((p) => p.id === editingId) || null;
}

function renderSideList() {
  const list = $('#ai-side-list');
  if (!list) return;
  let unnamed = 0;
  list.innerHTML = dialogProfiles.length
    ? dialogProfiles.map((p) => {
        // 空白档案按顺序带序号，多个未命名时能分清在改哪一个
        let label = p.name || p.model || '';
        if (!label) {
          unnamed += 1;
          label = unnamed > 1 ? `未命名档案 ${unnamed}` : '未命名档案';
        }
        const modelCount = (p.models || []).length;
        const sub = [`${modelCount} 个模型`, (p.keyMasked || p.savedKey) ? 'key ✓' : '未配 key']
          .filter(Boolean).join(' · ');
        return `<div class="ai-side-item${p.id === editingId ? ' active' : ''}" data-id="${esc(p.id)}">`
          + `<b>${esc(label)}</b><small>${esc(sub)}</small></div>`;
      }).join('')
    : '<div class="ai-side-empty">还没有档案<br>点上方「＋ 新建档案」</div>';
  const del = $('#ai-del');
  if (del) del.disabled = !dialogProfiles.length;
}

/** 渲染可用模型勾选列表：每行带勾选框和该模型自己的能力徽标（点击切换 视觉/推理/思考）。
 * 内容只来自本档案：勾选的 models + 本档案自己拉取的 fetched 待选池，档案之间互不可见。 */
function renderModelsBox() {
  const p = currentProfile();
  const models = p?.models || []; // [{name, caps}]
  const enabledNames = models.map((m) => m.name);
  const fetched = p?.fetched || [];
  const others = fetched.filter((m) => !enabledNames.includes(m));
  const all = [...enabledNames, ...others];
  const countEl = $('#ai-models-count');
  if (countEl) countEl.textContent = all.length ? `${enabledNames.length} / ${all.length} 个已启用` : '';
  const list = $('#ai-models-list');
  if (!list) return;
  const CAP_TAGS = [
    ['vision', '视', '能看图'],
    ['reasoning', '推', '推理模型'],
    ['thinking', '思', '保留深度思考（图生任务更准更慢，默认关）'],
  ];
  list.innerHTML = all.length
    ? all.map((name) => {
        const entry = models.find((x) => x.name === name);
        const caps = entry?.caps || [];
        const capsTag = entry
          ? `<span class="ai-cap-tags">`
            + CAP_TAGS.map(([cap, text, tip]) =>
              `<button type="button" class="ai-cap-tag${caps.includes(cap) ? ' on' : ''}" data-name="${esc(name)}" data-cap="${cap}" title="标注 ${esc(name)}：${tip}">${text}</button>`
            ).join('')
            + `</span>`
          : '';
        return `<label class="ai-model-opt">`
          + `<input type="checkbox" data-name="${esc(name)}"${entry ? ' checked' : ''}>`
          + `<span>${esc(name)}</span>${capsTag}</label>`;
      }).join('')
    : '<div class="ai-models-empty">还没有可选模型：填好接口地址和 key 后点上方「检查并获取模型」，或在下面手动添加</div>';
}

/** 按模型名猜能力：vl/4v/vision/omni → 视觉，r1/reason/think/qwq/o1/o3 → 推理。 */
export function guessCaps(model = '') {
  const m = String(model).toLowerCase();
  const caps = [];
  if (/(^|[^a-z])(vl|4v|vision|omni|qvq)/.test(m) || /gemini|gpt-4o|gpt-5/.test(m)) caps.push('vision');
  if (/(^|[^a-z])(r1|reason|think|qwq)/.test(m) || /^o[134](-|$)/.test(m)) caps.push('reasoning');
  return caps;
}

/** 同步勾选变化后的派生状态：默认模型兜底为集合第一个，侧栏/绑定/摘要跟着刷。 */
function syncModelsDerived() {
  const p = currentProfile();
  if (!p) return;
  const names = (p.models || []).map((m) => m.name);
  if (p.model && !names.includes(p.model)) p.model = names[0] || '';
  renderSideList();
  renderAssign();
  updateSummary();
}

function renderForm() {
  const p = currentProfile();
  $('#ai-name').value = p?.name || '';
  $('#ai-preset').value = p?.preset || 'custom';
  $('#ai-baseurl').value = p?.baseUrl || '';
  $('#ai-key').value = '';
  prevPreset = presetDef(p?.preset || 'custom');
  $('#ai-key-label').textContent = 'API key';
  if ($('#ai-model-add')) $('#ai-model-add').value = '';
  renderModelsBox();
  updateSummary();
}

/** 当前档案的配置摘要：模型 · 能力 · key 状态，随表单实时更新。 */
function updateSummary() {
  const el = $('#ai-summary');
  // 配置变了，上一次的测试结果就作废了
  const testResult = $('#ai-test-result');
  if (testResult && !$('#ai-check').disabled) {
    testResult.className = 'ai-test-result';
    testResult.textContent = '';
    testResult.title = '';
  }
  if (!el) return;
  const p = currentProfile();
  if (!p) {
    el.textContent = '点「新建」开始配置一个模型档案';
    return;
  }
  const modelCount = (p.models || []).length;
  const parts = [modelCount ? `${modelCount} 个可用模型` : '未配模型'];
  // 按模型统计已标注的能力（视觉/推理跟模型走）
  const withCaps = (cap) => (p.models || []).filter((m) => (m.caps || []).includes(cap)).length;
  const capStats = [['vision', '视觉'], ['reasoning', '推理']]
    .filter(([cap]) => withCaps(cap) > 0)
    .map(([cap, name]) => `${name}×${withCaps(cap)}`);
  if (capStats.length) parts.push(capStats.join(' '));
  const keyInput = $('#ai-key').value.trim();
  if (keyInput) parts.push(keyInput === p.savedKey ? 'key 已保存' : 'key 已填写（保存后生效）');
  else if (p.keyMasked) parts.push('key ✓');
  if (!$('#ai-baseurl').value.trim()) parts.push('缺接口地址');
  el.textContent = parts.join(' · ');
}

function renderAssign() {
  for (const feature of FEATURES) {
    const select = $(`#ai-bind-${feature}`);
    if (!select) continue;
    select.innerHTML = '<option value="">自动（用第一个可用的）</option>' + dialogProfiles.flatMap((p) => {
      const pname = p.name || p.model || '未命名档案';
      const models = p.models || [];
      if (!models.length) {
        return [{ value: p.id, label: `${pname}${p.configured ? '' : '（未配置完）'}` }];
      }
      return models.map((m) => {
        const badge = capsLabel(m.caps);
        return { value: `${p.id}:${m.name}`, label: `${pname} / ${m.name}${badge ? `（${badge}）` : ''}` };
      });
    }).map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join('');
    // 兼容旧值：纯档案 id 自动对应到它的默认模型
    const raw = dialogAssign[feature] || '';
    const values = new Set([...select.options].map((o) => o.value));
    const pid = raw.split(':')[0];
    const defaultOf = dialogProfiles.find((p) => p.id === pid)?.model || '';
    select.value = [raw, defaultOf ? `${pid}:${defaultOf}` : ''].find((v) => v && values.has(v)) || '';
  }
}

function switchProfile(id) {
  if (id === editingId) return;
  stashCurrentForm();
  editingId = id;
  renderSideList();
  renderForm();
  const fresh = currentProfile();
  if (fresh && !fresh.name && !fresh.model && !fresh.baseUrl) $('#ai-name').focus();
}

function collectEditing() {
  const p = currentProfile();
  return {
    id: editingId,
    name: $('#ai-name').value.trim(),
    preset: $('#ai-preset').value,
    baseUrl: $('#ai-baseurl').value.trim().replace(/\/+$/, ''),
    model: p?.model || '',
    key: $('#ai-key').value.trim(),
  };
}

/** 把当前表单写回工作副本：切换档案 / 保存前调用，改动不丢。 */
function stashCurrentForm() {
  const p = currentProfile();
  if (!p) return;
  Object.assign(p, collectEditing());
}

/** 往当前档案的可用模型集合里加模型（去重），按名字自动预标能力，加进来即启用。 */
function addModelToSet(name) {
  const modelName = String(name || '').trim();
  const p = currentProfile();
  if (!p) {
    toast('先新建一个档案', 'error');
    return false;
  }
  if (!modelName) return false;
  p.models = p.models || [];
  if (p.models.some((m) => m.name === modelName)) {
    toast('这个模型已经在可用列表里', 'error');
    return false;
  }
  if (p.models.length >= 50) {
    toast('可用模型到上限了（50 个）', 'error');
    return false;
  }
  p.models.push({ name: modelName, caps: guessCaps(modelName) });
  if (!p.model) p.model = modelName;
  renderModelsBox();
  syncModelsDerived();
  return true;
}

/** 表单里的名称 / 模型变了，侧栏列表和绑定下拉的显示跟着刷新。 */
function syncPickLabels() {
  stashCurrentForm();
  renderSideList();
  renderAssign();
  updateSummary();
}

/** 「检查并获取模型」：拉服务商全部模型 + 验证 key，列表存进本档案的待选池。 */
async function fetchModelList() {
  stashCurrentForm();
  const p = currentProfile();
  if (!p) {
    toast('先新建一个档案', 'error');
    return;
  }
  const baseUrl = $('#ai-baseurl').value.trim();
  if (!baseUrl) {
    toast('先填接口地址再检查', 'error');
    return;
  }
  const key = $('#ai-key').value.trim();
  const btn = $('#ai-check');
  const result = $('#ai-test-result');
  // key 只认输入框里填的：留空就明确报错，不再隐式使用已存的 key
  if (!key) {
    result.className = 'ai-test-result err';
    result.textContent = '✗ 先填 API key 再检查';
    result.title = '';
    return;
  }
  const modelsBody = { baseUrl, key };
  btn.disabled = true;
  btn.classList.add('loading');
  btn.textContent = '检查中…';
  result.className = 'ai-test-result';
  result.textContent = '';
  try {
    const res = await api.aiModels(modelsBody);
    p.fetched = res.models.map((m) => String(m)); // 拉到的全量名字进本档案待选池
    // 连通测试：优先已启用的模型，否则用列表第一个（部分服务商 /models 不验 key，chat 才验）
    const testModel = (p.models || []).map((m) => m.name).find((n) => res.models.includes(n)) || res.models[0] || '';
    if (testModel) {
      try {
        const t = await api.aiTest({ baseUrl, model: testModel, key });
        result.className = 'ai-test-result ok';
        result.textContent = `✓ 拉到 ${res.models.length} 个模型，连通正常，勾选要用的`;
        result.title = t.reply || '';
      } catch (error) {
        result.className = 'ai-test-result err';
        result.textContent = `拉到 ${res.models.length} 个模型，但连通失败：${error.message}`;
        result.title = error.message;
      }
    } else {
      result.className = 'ai-test-result ok';
      result.textContent = `✓ 拉到 ${res.models.length} 个模型`;
    }
    renderModelsBox();
  } catch (error) {
    result.classList.add('err');
    result.textContent = `✗ ${error.message}`;
    result.title = error.message;
  } finally {
    btn.disabled = false;
    btn.classList.remove('loading');
    btn.textContent = '检查并获取模型';
  }
}

/** 把弹窗里的全部配置落盘（所有档案 + 功能绑定，文件只有一份）。成功返回档案列表，失败返回 null。 */
async function persistConfig() {
  stashCurrentForm();
  const profiles = dialogProfiles.map((p) => ({
    id: p.id, name: p.name, preset: p.preset,
    baseUrl: p.baseUrl, model: p.model,
    models: (p.models || []).map((m) => ({ name: m.name, caps: [...(m.caps || [])] })),
    fetched: [...(p.fetched || [])],
    key: p.key || '',
  })).filter((p) => p.baseUrl || p.model || p.key);
  const assign = {};
  for (const feature of FEATURES) assign[feature] = $(`#ai-bind-${feature}`)?.value || '';
  try {
    await api.aiSaveConfig({ profiles, assign });
  } catch (error) {
    toast(error.message, 'error');
    return null;
  }
  // key 存档标记立刻转正，让侧栏/摘要的「key ✓」在后续渲染里生效
  const editing = currentProfile();
  if (editing?.key) editing.savedKey = editing.key;
  return profiles;
}

/** 保存成功后的共同收尾：连通测试反馈。 */
function afterSave(profiles) {
  const editing = currentProfile();
  const saved = profiles.some((p) => p.id === editing?.id);
  if (!editing || !saved) {
    toast('AI 配置已保存', 'ok');
    return;
  }
  if (editing.baseUrl && editing.model && (editing.key || editing.keyMasked)) {
    toast(`已保存，正在测试「${editing.name || editing.model}」…`);
    api.aiTest({ profile: editing.id })
      .then(() => toast('AI 服务已就绪', 'ok'))
      .catch((error) => toast(`连通失败：${error.message}`, 'error'));
  } else if (!editing.key && !editing.keyMasked) {
    toast(`已保存。档案「${editing.name || editing.model || '未命名'}」还没填 API key，填好才能用 AI 功能`, 'ok');
  }
}

/** 底部「保存」：落盘并关闭弹窗。 */
async function saveDialog(dlg) {
  const profiles = await persistConfig();
  if (!profiles) return;
  dlg.close();
  afterSave(profiles);
}

/** 表单里的「保存」：落盘但不关窗，随时存档继续编辑。 */
async function saveKeepDialog() {
  const profiles = await persistConfig();
  if (!profiles) return;
  renderSideList();
  updateSummary();
  afterSave(profiles);
}

export function initAiDialog() {
  const dlg = $('#ai-dialog');
  if (!dlg) return;
  $('#ai-preset').innerHTML = AI_PRESETS.map((p) => `<option value="${esc(p.value)}">${esc(p.label)}</option>`).join('');
  $('#ai-cancel').addEventListener('click', () => dlg.close());
  $('#ai-close').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (event) => {
    if (event.target === dlg) dlg.close();
  });
  $('#ai-form').addEventListener('submit', (event) => {
    event.preventDefault();
    saveDialog(dlg);
  });
  $('#ai-save-keep').addEventListener('click', saveKeepDialog);
  $('#ai-side-list').addEventListener('click', (event) => {
    const item = event.target.closest('.ai-side-item');
    if (item) switchProfile(item.dataset.id);
  });
  // 绑定下拉的手动改动写回工作副本，否则后面任何 renderAssign 都会按旧值覆盖回去
  for (const feature of FEATURES) {
    $(`#ai-bind-${feature}`)?.addEventListener('change', (event) => {
      dialogAssign[feature] = event.target.value;
    });
  }
  $('#ai-add').addEventListener('click', () => {
    // 新档案只继承预设和接口地址（方便同服务商换个 key 再开一个），
    // 可用模型和拉取列表是各档案自己的，一律从空开始
    stashCurrentForm();
    const src = currentProfile();
    const hasContent = Boolean(src && (src.baseUrl || (src.models || []).length || src.key));
    const fresh = {
      id: genId(),
      name: '',
      preset: hasContent ? (src.preset || 'custom') : 'custom',
      baseUrl: hasContent ? (src.baseUrl || '') : '',
      model: '',
      models: [],
      fetched: [],
      key: '',
      keyMasked: '',
    };
    dialogProfiles.push(fresh);
    switchProfile(fresh.id);
    toast(hasContent ? '已基于当前地址创建新档案，可用模型要重新拉取' : '已新建空白档案');
  });
  $('#ai-del').addEventListener('click', async () => {
    const p = currentProfile();
    if (!p) return;
    // 看绑定下拉的实时选中值（含还没保存的临时改动），别只看上次保存的 assign
    const usedBy = FEATURES.filter((f) => ($(`#ai-bind-${f}`)?.value || '').split(':')[0] === p.id)
      .map((f) => FEATURE_LABELS[f]);
    const note = usedBy.length
      ? `\n\n「${usedBy.join('、')}」正绑定这个档案，删除后回退为自动选择。`
      : '';
    const go = await confirmDialog('删除档案', `把「${p.name || p.model || '未命名档案'}」从 AI 配置里删掉？${note}`, { danger: true, okText: '删除' });
    if (!go) return;
    dialogProfiles = dialogProfiles.filter((x) => x.id !== p.id);
    for (const feature of FEATURES) if ((dialogAssign[feature] || '').split(':')[0] === p.id) delete dialogAssign[feature];
    switchProfile(dialogProfiles[0]?.id || null);
    renderAssign();
  });
  $('#ai-preset').addEventListener('change', async () => {
    const def = presetDef($('#ai-preset').value);
    const baseUrlEl = $('#ai-baseurl');
    const before = baseUrlEl.value.trim();
    if (!before || before === prevPreset.baseUrl) {
      // 空地址或还是上一档官方默认 → 静默跟随新预设
      baseUrlEl.value = def.baseUrl;
    } else if (before !== def.baseUrl) {
      // 自定义地址（官方默认的变体或中转站）：明确问一下，不再静默不动
      const go = await confirmDialog('切换服务商地址',
        `当前地址是自定义的：\n${before}\n\n要改成 ${def.label} 的官方默认地址吗？`,
        { okText: `改成 ${def.label} 官方地址`, cancelText: '保留我的地址' });
      if (go) baseUrlEl.value = def.baseUrl;
    }
    prevPreset = def;
    // 地址真的换了一家服务商：勾选集合、拉取待选池都是旧地址的，连同检查反馈一起清掉
    const after = baseUrlEl.value.trim();
    if (before && after && before !== after) {
      const p = currentProfile();
      if (p) {
        p.models = [];
        p.fetched = [];
        p.model = '';
      }
      const result = $('#ai-test-result');
      result.className = 'ai-test-result';
      result.textContent = '';
      result.title = '';
      renderModelsBox();
      syncModelsDerived();
    } else {
      updateSummary();
    }
  });
  $('#ai-name').addEventListener('input', syncPickLabels);
  $('#ai-baseurl').addEventListener('input', () => {
    updateSummary();
    renderModelsBox(); // 地址变了，别的档案拉来的判断依据不适用，重画本档案自己的列表
  });
  $('#ai-key').addEventListener('input', updateSummary);
  $('#ai-models-list').addEventListener('click', (event) => {
    const tag = event.target.closest('.ai-cap-tag');
    if (!tag) return;
    event.preventDefault();
    const p = currentProfile();
    if (!p) return;
    const entry = (p.models || []).find((m) => m.name === tag.dataset.name);
    if (!entry) return;
    const cap = tag.dataset.cap;
    entry.caps = entry.caps.includes(cap) ? entry.caps.filter((c) => c !== cap) : [...entry.caps, cap];
    renderModelsBox();
    renderAssign();
    updateSummary();
  });
  $('#ai-models-list').addEventListener('change', (event) => {
    const box = event.target.closest('input[type=checkbox]');
    if (!box) return;
    const p = currentProfile();
    if (!p) return;
    const name = box.dataset.name;
    if (box.checked) {
      // 勾选即启用：按名字自动预标能力
      p.models = p.models || [];
      if (!p.models.some((m) => m.name === name)) p.models.push({ name, caps: guessCaps(name) });
      if (!p.model) p.model = name;
    } else {
      p.models = (p.models || []).filter((m) => m.name !== name);
      // 名字留在待选池里，取消勾选后行还挂着，不会凭空消失
      p.fetched = p.fetched || [];
      if (!p.fetched.includes(name)) p.fetched.push(name);
      // 取消勾选的模型如果正被功能绑定，绑定立即回退到该档案的第一个可用模型
      const fallbackRef = (p.models || [])[0] ? `${p.id}:${p.models[0].name}` : p.id;
      const affected = [];
      for (const feature of FEATURES) {
        const select = $(`#ai-bind-${feature}`);
        if (select && select.value === `${p.id}:${name}`) {
          // 工作副本要一起改，否则 renderAssign 会按 dialogAssign 的旧值覆盖回来
          dialogAssign[feature] = fallbackRef;
          affected.push(FEATURE_LABELS[feature]);
        }
      }
      if (affected.length) toast(`${affected.join('、')} 的绑定已回退到 ${p.models[0]?.name || '自动'}`);
    }
    renderModelsBox(); // 计数和能力徽标要跟着勾选状态刷新
    syncModelsDerived();
  });
  $('#ai-model-add-btn').addEventListener('click', () => {
    if (addModelToSet($('#ai-model-add').value)) $('#ai-model-add').value = '';
  });
  $('#ai-model-add').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      if (addModelToSet($('#ai-model-add').value)) $('#ai-model-add').value = '';
    }
  });
  $('#ai-check').addEventListener('click', () => {
    fetchModelList();
  });
}

export async function openAiConfig() {
  let state;
  try {
    state = await refreshAiState();
  } catch (error) {
    toast(error.message, 'error');
    return;
  }
  const dlg = $('#ai-dialog');
  dialogProfiles = state.profiles.map((p) => ({
    ...p,
    models: (p.models || []).map((m) => ({ name: m.name, caps: [...(m.caps || [])] })),
    fetched: [...(p.fetched || [])],
  }));
  dialogAssign = { ...state.assign };
  editingId = dialogProfiles[0]?.id || null;
  renderSideList();
  renderForm();
  renderAssign();
  dlg.showModal();
}

/* ── 功能入口 ─────────────────────────────────────────────────────────── */

const RATIOS = [
  ['1:1', '1:1 方图'], ['4:3', '4:3 横图'], ['3:4', '3:4 竖图'],
  ['16:9', '16:9 宽屏'], ['9:16', '9:16 手机'], ['21:9', '21:9 长横幅'],
  ['1:8', '1:8 条漫'], ['3:2', '3:2 横构图'], ['2:3', '2:3 竖构图'],
];

/* ── AI 生成画布（文字 / 参考图 双页签） ─────────────────────────────── */

let genVisionMap = new Map(); // 模型引用「档案id:模型名」→ 是否标了视觉能力
let genImage = '';            // 参考图页签当前选中的图片 dataURL

/** 填生成弹窗的模型下拉（按功能绑定取默认值；参考图页签优先选视觉模型）。失败返回 false。 */
async function fillGenModels(feature, select) {
  const state = await refreshAiState();
  const usable = state.profiles.filter((p) => p.configured);
  if (!usable.length) {
    toast('还没有配置完整的 AI 档案', 'error');
    await openAiConfig();
    return false;
  }
  const options = [];
  const visionMap = new Map();
  for (const p of usable) {
    const pname = p.name || p.model || '未命名档案';
    for (const m of p.models || []) {
      const ref = `${p.id}:${m.name}`;
      const badge = capsLabel(m.caps);
      options.push({ value: ref, label: `${pname} / ${m.name}${badge ? `（${badge}）` : ''}` });
      visionMap.set(ref, (m.caps || []).includes('vision'));
    }
  }
  if (!options.length) {
    toast('档案里还没有可用模型：到 AI 配置里「拉取」或手动添加', 'error');
    await openAiConfig();
    return false;
  }
  select.innerHTML = options.map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join('');
  const fallback = state.lastUsed[feature] || state.assign[feature];
  let def = options.some((o) => o.value === fallback) ? fallback : options[0].value;
  if (feature === 'imageTemplate' && !visionMap.get(def)) {
    def = (options.find((o) => visionMap.get(o.value)) || { value: def }).value;
  }
  select.value = def;
  genVisionMap = visionMap;
  return true;
}

function switchGenTab(tab) {
  for (const t of document.querySelectorAll('.gen-tab')) {
    t.classList.toggle('active', t.dataset.tab === tab);
  }
  $('#gen-pane-text').hidden = tab !== 'text';
  $('#gen-pane-image').hidden = tab !== 'image';
}

export async function openAiGenerate() {
  if (!(await aiConfigured())) return;
  const dlg = $('#gen-dialog');
  if (!dlg) return;
  const ratioEl = $('#gen-ratio');
  ratioEl.innerHTML = '<option value="">AI 自定</option>'
    + RATIOS.map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join('');
  ratioEl.value = '3:4';
  if (!(await fillGenModels('draft', $('#gen-model-text')))) return;
  if (!(await fillGenModels('imageTemplate', $('#gen-model-image')))) return;
  genImage = '';
  $('#gen-image-preview').hidden = true;
  $('#gen-image-preview').removeAttribute('src');
  $('#gen-image-hint').hidden = false;
  $('#gen-idea').value = '';
  $('#gen-requirement').value = '';
  switchGenTab('text');
  dlg.showModal();
}

/** 点「生成」：校验通过立刻关弹窗进后台，可以马上开第二个；完成后的善后见 runGenerate。 */
async function submitGenerate(dlg) {
  const tab = document.querySelector('.gen-tab.active')?.dataset.tab || 'text';
  let call;
  if (tab === 'text') {
    const idea = $('#gen-idea').value.trim();
    if (!idea) {
      toast('先写一句画面想法', 'error');
      return;
    }
    const ratio = $('#gen-ratio').value;
    const [width, height] = ratio ? sizeFor(ratio, Number($('#gen-mp').value)) : [null, null];
    const profile = $('#gen-model-text').value;
    call = () => api.aiDraftStream({
      idea, profile,
      ...(width ? { width, height } : {}),
    }, (event, task) => aiBusyProgress(task, event));
  } else {
    if (!genImage) {
      toast('先选一张参考图', 'error');
      return;
    }
    const profile = $('#gen-model-image').value;
    if (!genVisionMap.get(profile)) {
      const go = await confirmDialog('这个模型没标视觉能力',
        '它可能读不了参考图，生成的结果会不对劲。还要用它吗？',
        { okText: '继续', cancelText: '换一个' });
      if (!go) return;
    }
    const requirement = $('#gen-requirement').value.trim();
    call = () => api.aiImageDraftStream(
      { data_url: genImage, requirement, profile },
      (event, task) => aiBusyProgress(task, event),
    );
  }
  dlg.close();
  toast('已提交后台生成，进度见「后台」按钮');
  runGenerate(call);
}

/** 后台跑完的善后：唯一任务 + 停在列表页 + 弹窗关着 → 直接进编辑器；否则刷新列表 + toast。 */
async function runGenerate(call) {
  let res;
  try {
    res = await call();
  } catch (error) {
    toast(error.message, 'error');
    return;
  }
  const name = res.layout?.name || 'AI 画布';
  const canJump = !document.querySelector('#view-list').hidden
    && !document.querySelector('#gen-dialog').open
    && aiBusyCount() === 0;
  if (canJump) {
    if (res.warnings?.length) toast(res.warnings[0], 'ok');
    location.hash = `#/e/${res.layout.id}`;
  } else {
    toast(`草稿「${name}」已生成，列表里点开继续调整`, 'ok');
    window.dispatchEvent(new CustomEvent('ai-draft-created'));
  }
}

export function initGenDialog() {
  const dlg = $('#gen-dialog');
  if (!dlg) return;
  for (const tab of document.querySelectorAll('.gen-tab')) {
    tab.addEventListener('click', () => switchGenTab(tab.dataset.tab));
  }
  $('#gen-close').addEventListener('click', () => dlg.close());
  $('#gen-cancel').addEventListener('click', () => dlg.close());
  dlg.addEventListener('click', (event) => {
    if (event.target === dlg) dlg.close();
  });
  $('#gen-image-picker').addEventListener('click', () => $('#gen-image-file').click());
  $('#gen-image-file').addEventListener('change', async (event) => {
    const file = (event.target.files || [])[0];
    event.target.value = '';
    if (!file) return;
    try {
      genImage = await fileToScaledDataUrl(file);
      $('#gen-image-preview').src = genImage;
      $('#gen-image-preview').hidden = false;
      $('#gen-image-hint').hidden = true;
    } catch {
      toast('这张图读不出来，换一张试试', 'error');
    }
  });
  $('#gen-form').addEventListener('submit', (event) => {
    event.preventDefault();
    submitGenerate(dlg);
  });
}

/** 润色一个描述字段；返回 null 表示取消或失败。 */
export async function aiPolishField({ kind, text, context }) {
  if (!(await aiConfigured())) return null;
  if (!String(text || '').trim()) {
    toast('先写几个字，AI 好接着润色', 'error');
    return null;
  }
  const profile = await pickProfile('polish', { title: 'AI 润色描述', message: '选一个模型来润色这段描述。', okText: '开始润色' });
  if (!profile) return null;
  toast('AI 润色中…');
  try {
    const res = await api.aiPolishStream(
      { kind, text: String(text).trim(), context: context || '', profile },
      (event, task) => aiBusyProgress(task, event),
    );
    return res.caption;
  } catch (error) {
    toast(error.message, 'error');
    return null;
  }
}

/** 图生模板前挑档案：默认视觉档案，没标视觉的经确认也能用。返回档案 id 或 null。 */
export async function pickImageTemplateProfile() {
  if (!(await aiConfigured())) return null;
  return pickProfile('imageTemplate', {
    title: '参考图生成模板',
    message: '选一个模型来分析参考图的版面结构（建议视觉模型）。',
    okText: '选好了，选图片',
    requireVision: true,
  });
}
