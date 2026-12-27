import { aiBusyStart, aiBusyEnd, aiBusyProgress } from './ai-progress.js';

const BASE = '';

export class ApiError extends Error {
  constructor(message, status = 0, data = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.data = data;
  }
}

// AI 请求走全局进度反馈：按路径给状态胶囊一句人话
const AI_LABELS = [
  ['/api/ai/image-draft', 'AI 复刻参考图'],
  ['/api/ai/image-template', 'AI 分析参考图'],
  ['/api/ai/draft', 'AI 生成草稿'],
  ['/api/ai/polish', 'AI 润色'],
  ['/api/ai/test', 'AI 连通测试'],
  ['/api/ai/models', '拉取模型列表'],
  ['/api/ai/config', '同步 AI 配置'],
];
const aiLabel = (path) => (AI_LABELS.find(([prefix]) => path.startsWith(prefix)) || [])[1];

async function request(path, { method = 'GET', body } = {}) {
  const label = aiLabel(path);
  const task = label ? aiBusyStart(label) : null;
  let ok = true;
  try {
    let res;
    try {
      res = await fetch(BASE + path, {
        method,
        headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (error) {
      throw new ApiError('连不上服务，确认 server.py 还在跑', 0);
    }
    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (error) {
        throw new ApiError(`服务返回了非 JSON 内容（${res.status}）`, res.status);
      }
    }
    if (!res.ok) {
      throw new ApiError(data?.error || `请求失败（${res.status}）`, res.status, data || {});
    }
    return data;
  } catch (error) {
    ok = false;
    throw error;
  } finally {
    if (task) aiBusyEnd(task, ok);
  }
}

/** NDJSON 流式请求：逐行解析事件，onEvent 收进度（stage/chars），返回最后一行（t==='done'）。 */
async function streamRequest(path, payload, onEvent) {
  const label = aiLabel(path);
  const task = label ? aiBusyStart(label) : null;
  let ok = true;
  try {
    let res;
    try {
      res = await fetch(BASE + path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
    } catch (error) {
      throw new ApiError('连不上服务，确认 server.py 还在跑', 0);
    }
    if (!res.ok || !res.body || typeof res.body.getReader !== 'function') {
      let data = null;
      try { data = await res.json(); } catch { /* 非 JSON 就用默认文案 */ }
      throw new ApiError(data?.error || `请求失败（${res.status}）`, res.status, data || {});
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let final = null;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let newline = buffer.indexOf('\n');
      while (newline >= 0) {
        const line = buffer.slice(0, newline).trim();
        buffer = buffer.slice(newline + 1);
        newline = buffer.indexOf('\n');
        if (!line) continue;
        let event;
        try { event = JSON.parse(line); } catch { continue; }
        if (event.t === 'error') throw new ApiError(event.message || 'AI 处理失败', 500);
        if (event.t === 'done') final = event;
        else if (onEvent) onEvent(event, task);
      }
    }
    if (!final) throw new ApiError('流式响应中断了', 0);
    return final;
  } catch (error) {
    ok = false;
    throw error;
  } finally {
    if (task) aiBusyEnd(task, ok);
  }
}

export const api = {
  list: () => request('/api/layouts'),
  get: (id) => request(`/api/layouts/${id}`),
  create: (payload) => request('/api/layouts', { method: 'POST', body: payload }),
  update: (id, payload) => request(`/api/layouts/${id}`, { method: 'PUT', body: payload }),
  remove: (id) => request(`/api/layouts/${id}`, { method: 'DELETE' }),
  duplicate: (id) => request(`/api/layouts/${id}/duplicate`, { method: 'POST' }),
  importJson: (payload) => request('/api/import', { method: 'POST', body: payload }),
  compile: (payload) => request('/api/compile', { method: 'POST', body: payload }),
  example: () => request('/api/example'),
  health: () => request('/api/health'),
  uploadImage: (id, payload) => request(`/api/layouts/${id}/image`, { method: 'POST', body: payload }),
  removeImage: (id) => request(`/api/layouts/${id}/image`, { method: 'DELETE' }),
  imageUrl: (id) => `/api/layouts/${id}/image`,
  aiConfig: () => request('/api/ai/config'),
  aiSaveConfig: (payload) => request('/api/ai/config', { method: 'PUT', body: payload }),
  aiModels: (payload) => request('/api/ai/models', { method: 'POST', body: payload }),
  aiImageDraft: (payload) => request('/api/ai/image-draft', { method: 'POST', body: payload }),
  aiImageDraftStream: (payload, onEvent) => streamRequest('/api/ai/image-draft-stream', payload, onEvent),
  aiImageTemplate: (payload) => request('/api/ai/image-template', { method: 'POST', body: payload }),
  aiImageTemplateStream: (payload, onEvent) => streamRequest('/api/ai/image-template-stream', payload, onEvent),
  aiTest: (payload) => request('/api/ai/test', { method: 'POST', body: payload || {} }),
  aiDraft: (payload) => request('/api/ai/draft', { method: 'POST', body: payload }),
  aiDraftStream: (payload, onEvent) => streamRequest('/api/ai/draft-stream', payload, onEvent),
  aiPolish: (payload) => request('/api/ai/polish', { method: 'POST', body: payload }),
  aiPolishStream: (payload, onEvent) => streamRequest('/api/ai/polish-stream', payload, onEvent),
  templates: () => request('/api/templates'),
  listLogs: (limit = 200) => request(`/api/logs?limit=${limit}`),
  clearLogs: () => request('/api/logs', { method: 'DELETE' }),
  logFront: (payload) => request('/api/logs', { method: 'POST', body: payload }),
  templateSave: (payload) => request('/api/templates', { method: 'POST', body: payload }),
  templateUpdate: (id, payload) => request(`/api/templates/${id}`, { method: 'PUT', body: payload }),
  templateImport: (payload) => request('/api/templates/import', { method: 'POST', body: payload }),
  templateRemove: (id) => request(`/api/templates/${id}`, { method: 'DELETE' }),
};
