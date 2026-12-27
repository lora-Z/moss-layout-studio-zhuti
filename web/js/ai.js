// AI 辅助：配置弹窗（服务商预设 / 地址 / 模型 / key）、一句话生成整稿、描述润色。
// key 只在首次填写时发给后端，之后配置回显的是打码值。

import { api } from './api.js';
import { sizeFor } from './layout.js';
import { toast, formDialog } from './ui.js';

export const AI_PRESETS = [
  { value: 'zhipu', label: '智谱 GLM', baseUrl: 'https://open.bigmodel.cn/api/paas/v4', model: 'glm-4.5-air' },
  { value: 'deepseek', label: 'DeepSeek', baseUrl: 'https://api.deepseek.com', model: 'deepseek-chat' },
  { value: 'moonshot', label: 'Kimi 月之暗面', baseUrl: 'https://api.moonshot.cn/v1', model: 'kimi-latest' },
  { value: 'qwen', label: '通义千问', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus' },
  { value: 'custom', label: '自定义（OpenAI 兼容）', baseUrl: '', model: '' },
];

const RATIOS = [
  ['1:1', '1:1 方图'], ['4:3', '4:3 横图'], ['3:4', '3:4 竖图'],
  ['16:9', '16:9 宽屏'], ['9:16', '9:16 手机'], ['21:9', '21:9 长横幅'],
  ['1:8', '1:8 条漫'], ['3:2', '3:2 横构图'], ['2:3', '2:3 竖构图'],
];

export async function aiConfigured() {
  let current;
  try {
    current = await api.aiConfig();
  } catch (error) {
    toast(error.message, 'error');
    return false;
  }
  if (!current.configured) {
    toast('先配置 AI 服务（服务商、模型、API key）', 'error');
    await openAiConfig();
    return false;
  }
  return true;
}

export async function openAiConfig() {
  let current = null;
  try {
    current = await api.aiConfig();
  } catch (error) {
    toast(error.message, 'error');
    return;
  }
  const preset = AI_PRESETS.some((p) => p.value === current.preset) ? current.preset : 'custom';
  const values = await formDialog({
    title: 'AI 服务配置',
    message: '功能走 OpenAI 兼容接口，key 存在本地 data/ai.json，不会上传到别处。使用时草稿内容会发送给你选择的服务商。',
    fields: [
      {
        name: 'preset',
        label: '服务商预设',
        type: 'select',
        value: preset,
        options: AI_PRESETS.map((p) => ({ value: p.value, label: p.label })),
      },
      { name: 'baseUrl', label: '接口地址 baseUrl', value: current.baseUrl, placeholder: 'https://api.example.com/v1' },
      { name: 'model', label: '模型名', value: current.model, placeholder: '例如 deepseek-chat' },
      {
        name: 'key',
        label: `API key${current.keyMasked ? `（已存 ${current.keyMasked}，留空=继续用）` : ''}`,
        value: '',
        placeholder: current.keyMasked ? '留空继续用已存的 key' : 'sk-…',
      },
    ],
    okText: '保存并测试',
  });
  if (!values) return;

  const presetDef = AI_PRESETS.find((p) => p.value === values.preset) || AI_PRESETS[4];
  // 字段被手动改过就用手填值；否则跟随所选服务商的预设（换预设时地址/模型跟着走）
  const baseUrl = values.baseUrl && values.baseUrl !== (current.baseUrl || '')
    ? values.baseUrl
    : (presetDef.baseUrl || values.baseUrl);
  const model = values.model && values.model !== (current.model || '')
    ? values.model
    : (presetDef.model || values.model);
  if (!baseUrl || !model) {
    toast('接口地址和模型名都要填', 'error');
    return;
  }
  try {
    await api.aiSaveConfig({
      preset: values.preset,
      baseUrl,
      model,
      key: values.key || '',
    });
  } catch (error) {
    toast(error.message, 'error');
    return;
  }
  toast('正在测试连通…');
  try {
    await api.aiTest();
    toast('AI 服务已就绪', 'ok');
  } catch (error) {
    toast(`连通失败：${error.message}`, 'error');
  }
}

export async function aiGenerateDraft() {
  if (!(await aiConfigured())) return;
  const values = await formDialog({
    title: 'AI 生成画布',
    message: '写一句画面想法，AI 出一份带框带描述的完整草稿，进去后可以继续拖拽调整。',
    fields: [
      {
        name: 'idea',
        label: '画面想法',
        type: 'textarea',
        rows: 3,
        placeholder: '比如：夏日冷饮海报，木桌上一杯柠檬茶，薄荷点缀，右上角留白放标题',
      },
      {
        name: 'ratio',
        label: '画布比例',
        type: 'select',
        value: '3:4',
        options: [{ value: '', label: 'AI 自定' }, ...RATIOS.map(([value, label]) => ({ value, label }))],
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
    okText: '生成',
  });
  if (!values || !values.idea) return;

  toast('AI 正在生成草稿，约十几秒…');
  const [width, height] = values.ratio ? sizeFor(values.ratio, Number(values.mp)) : [null, null];
  let res;
  try {
    res = await api.aiDraft({ idea: values.idea.trim(), ...(width ? { width, height } : {}) });
  } catch (error) {
    toast(error.message, 'error');
    return;
  }
  if (res.warnings?.length) toast(res.warnings[0], 'ok');
  else toast('草稿已生成', 'ok');
  location.hash = `#/e/${res.layout.id}`;
}

/** 润色一个描述字段；返回 null 表示取消或失败。 */
export async function aiPolishField({ kind, text, context }) {
  if (!(await aiConfigured())) return null;
  if (!String(text || '').trim()) {
    toast('先写几个字，AI 好接着润色', 'error');
    return null;
  }
  toast('AI 润色中…');
  try {
    const res = await api.aiPolish({ kind, text: String(text).trim(), context: context || '' });
    return res.caption;
  } catch (error) {
    toast(error.message, 'error');
    return null;
  }
}
