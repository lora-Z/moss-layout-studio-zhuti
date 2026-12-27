# -*- coding: utf-8 -*-
"""AI 辅助：调用 OpenAI 兼容的 chat/completions 接口做草稿生成和描述润色。

- 零第三方依赖：标准库 urllib 直连 HTTP 接口。
- 配置存数据目录 ai.json（baseUrl / model / key），key 不回传给前端。
- 内容会发送给用户自己选择的服务商，功能只在配置了 key 后可用。
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

DEFAULT_TIMEOUT = 120
TEST_TIMEOUT = 30

CONFIG_FILE = "ai.json"


# ── 配置 ──────────────────────────────────────────────────────────────────

def config_path(data_dir):
    return os.path.join(str(data_dir), CONFIG_FILE)


def load_config(data_dir):
    try:
        with open(config_path(data_dir), encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        "preset": str(data.get("preset") or "custom"),
        "baseUrl": str(data.get("baseUrl") or "").strip().rstrip("/"),
        "model": str(data.get("model") or "").strip(),
        "key": str(data.get("key") or "").strip(),
    }


def save_config(data_dir, patch, keep_key=False):
    """合并保存配置；keep_key=True 时保留已存的 key（前端不回传明文）。"""
    current = load_config(data_dir)
    base_url = str(patch.get("baseUrl") or "").strip().rstrip("/")
    if base_url:
        current["baseUrl"] = base_url
    for field in ("model", "preset"):
        value = str(patch.get(field) or "").strip()
        if value:
            current[field] = value
    key = str(patch.get("key") or "").strip()
    if key:
        current["key"] = key
    elif keep_key:
        pass
    else:
        current["key"] = ""
    with open(config_path(data_dir), "w", encoding="utf-8") as stream:
        json.dump(current, stream, ensure_ascii=False, indent=1)
    return current


def mask_key(key):
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "****"
    return f"{key[:4]}****{key[-4:]}"


def is_configured(config):
    return bool(config.get("baseUrl") and config.get("model") and config.get("key"))


# ── HTTP 调用 ─────────────────────────────────────────────────────────────

def _endpoint(base_url):
    base = base_url.strip().rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def chat(config, messages, timeout=DEFAULT_TIMEOUT, temperature=0.7):
    """调 chat/completions，返回回复文本；出错抛 AiError（中文人话）。"""
    url = _endpoint(config["baseUrl"])
    payload = {
        "model": config["model"],
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config['key']}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8", errors="replace")[:300]
        except OSError:
            pass
        friendly = {
            401: "API key 无效或已过期",
            403: "没有权限访问这个模型",
            404: "接口地址不对，检查一下 baseUrl",
            429: "触发服务商限流，稍后再试",
        }
        message = friendly.get(error.code, f"AI 服务返回 HTTP {error.code}")
        hint = _vendor_message(detail)
        raise AiError(f"{message}{'：' + hint if hint else ''}", status=error.code) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise AiError(f"连不上 AI 服务（检查网络和 baseUrl）：{error.reason if hasattr(error, 'reason') else error}") from error
    except ValueError as error:
        raise AiError("AI 服务返回了非 JSON 内容") from error

    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise AiError("AI 服务返回的结构不对（没有 choices）") from error
    if not str(text or "").strip():
        raise AiError("AI 返回了空内容")
    return str(text).strip()


def _vendor_message(detail):
    """从服务商错误体里抠人话，抠不到就空着。"""
    if not detail:
        return ""
    try:
        data = json.loads(detail)
        for key in ("message", "error"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value[:160]
            if isinstance(value, dict) and value.get("message"):
                return str(value["message"])[:160]
    except ValueError:
        pass
    return ""


class AiError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.message = message
        self.status = status


# ── 提示词 ────────────────────────────────────────────────────────────────

DRAFT_SYSTEM = """你是 MOSS layout 草稿生成器。用户给一句画面想法，你输出一份完整、可编辑的布局草稿 JSON。

只输出 JSON 本身，不要 markdown 代码块、不要解释。JSON 结构：
{
  "name": "简短草稿名（10字内）",
  "width": 画布宽,
  "height": 画布高,
  "summary": {
    "caption": "整图描述：English description / 中文描述",
    "meta": ["体裁", "风格", ...],
    "canvas": "single 或 multi_panel 或 collage",
    "palette": ["#RRGGBB", ...]
  },
  "items": [
    {"label": "object|character|text", "caption": "图层描述：English / 中文",
     "bbox": [x1, y1, x2, y2], "text": "仅 text 块需要", "palette": ["#RRGGBB"] 可选}
  ]
}

硬性规则：
1. width/height 必须是 16 的倍数；用户指定了尺寸就严格用指定值。
2. bbox 用整数像素，x1<x2、y1<y2，必须完全在画布内（0 ≤ x1, y1；x2 ≤ width, y2 ≤ height）。
3. 第一个元素必须是铺满整个画布的背景块（bbox = [0, 0, width, height]，label=object）。
4. 每个 caption 都写成「英文描述 / 中文描述」一行，双语都要具体：材质、颜色、光影、质感；
   有遮挡重叠时，必须用文字写明谁在前谁在后（写在 caption 里）。
5. label 只有 object / character / text 三种；text 块必须有 text 字段，2~12 个字，别堆字。
6. 元素总数 3~8 个，构图要有主次和留白，别把画布摆满。
7. palette 用和画面协调的 2~4 个颜色。"""

POLISH_SUMMARY = """你是提示词描述润色器。把用户给的整图描述改写成规范格式，只输出改好的那一行文本，不要任何解释或代码块。

要求：
1. 输出格式必须是「English description / 中文描述」一行。
2. 保留用户写下的所有事实（主体、物体、构图意图），不要凭空添加用户没提的主体。
3. 补充摄影/画面层面的专业细节：镜头视角、光线方向、材质质感、氛围、留白。
4. 英文 40~110 词，中文与英文对应，用逗号分隔的自然中文，不要逐词直译。"""

POLISH_ITEM = """你是提示词描述润色器。把用户给的单个图层描述改写成规范格式，只输出改好的那一行文本，不要任何解释或代码块。

要求：
1. 输出格式必须是「English description / 中文描述」一行。
2. 保留用户写下的所有事实（物体、文字内容、位置意图），不要凭空添加新主体。
3. 补充这个图层该有的专业细节：材质、颜色、形态、表面质感、与相邻元素的前后遮挡关系。
4. 这是个图层块（局部描述），不要写整张图的构图和镜头。
5. 英文 25~80 词，中文与英文对应，用逗号分隔的自然中文。"""


def generate_draft(cfg, idea, width, height, example_json, error_feedback=None):
    """让模型产出草稿 JSON dict；解析失败抛 AiError。"""
    size_rule = (f"画布固定为 {width} × {height}。" if width and height
                 else "画布尺寸由你定：按画面选合适的比例，必须是 16 的倍数（例如 1152×1536、1024×1024）。")
    user = f"画面想法：{idea}\n{size_rule}"
    if error_feedback:
        user += ("\n\n你上一次的输出没通过校验，逐条修正后重新输出完整 JSON：\n- "
                 + "\n- ".join(error_feedback))
    messages = [
        {"role": "system", "content": DRAFT_SYSTEM},
        {"role": "user", "content": "画面想法：晨间手冲咖啡海报，木桌上的玻璃咖啡壶和骨白陶瓷杯，左上角中文标题\n画布固定为 1152 × 1536。参考这份现有草稿的结构和描述水准：\n" + example_json},
        {"role": "assistant", "content": example_json},
        {"role": "user", "content": user},
    ]
    text = chat(cfg, messages, temperature=0.8)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise AiError("AI 没有返回 JSON 对象")
    return data


def polish_caption(cfg, kind, text, context):
    system = POLISH_SUMMARY if kind == "summary" else POLISH_ITEM
    user = f"当前描述：{text}"
    if context:
        user += f"\n\n画面上下文（供参考，不要照抄）：{context}"
    return chat(cfg, [{"role": "system", "content": system},
                      {"role": "user", "content": user}], timeout=90, temperature=0.6).strip()


# ── 图生模板 ──────────────────────────────────────────────────────────────

TEMPLATE_FROM_IMAGE_SYSTEM = """你是布局结构分析器。用户给一张参考图，你分析它的版面结构，输出一份 MOSS 布局草稿 JSON（作为骨架模板），只输出 JSON 本身，不要代码块和解释。

JSON 结构与硬性规则：
{"name": "模板名（10字内，点出构图类型）", "width": 画布宽, "height": 画布高,
 "summary": {"caption": "English layout description / 中文版式描述", "meta": [...], "canvas": "single", "palette": ["#RRGGBB", ...]},
 "items": [{"label": "object|character|text", "caption": "English / 中文", "bbox": [x1,y1,x2,y2], "text": "仅 text 块"}]}

1. width/height 按 16 的倍数取，宽高比尽量接近参考图。
2. 分析参考图的构图：各区块（主体、标题、文案、装饰）在画面里的位置和占比，换算成 bbox；不要复述图片的具体内容，caption 写「这个区块放什么、什么质感风格」的指引。
3. 第一个元素铺满全画布作背景；bbox 完全在画布内；元素 3~8 个。
4. 每条 caption 写成「English / 中文」，描述该区块的用途与质感指引；text 块给占位文字（如「主标题」）。
5. 参考图里的文字原样保留为占位可以，但不要把品牌、人名等私密内容写进描述。"""


def template_from_image(cfg, data_url, example_json, error_feedback=None):
    """让视觉模型根据参考图输出草稿 JSON dict。"""
    user_text = "分析这张参考图的版面结构，按规则输出骨架模板 JSON。参考一份现有草稿的结构水准：\n" + example_json
    content = [
        {"type": "text", "text": user_text},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]
    if error_feedback:
        content[0]["text"] += ("\n\n你上一次的输出没通过校验，逐条修正后重新输出完整 JSON：\n- "
                               + "\n- ".join(error_feedback))
    messages = [
        {"role": "system", "content": TEMPLATE_FROM_IMAGE_SYSTEM},
        {"role": "user", "content": content},
    ]
    text = chat(cfg, messages, temperature=0.5)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise AiError("AI 没有返回 JSON 对象")
    return data


# ── JSON 提取 ─────────────────────────────────────────────────────────────

def extract_json(text):
    """从回复里抠出 JSON：剥掉 markdown 围栏、截取首尾大括号。"""
    text = str(text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    try:
        return json.loads(text)
    except ValueError as error:
        raise AiError("AI 返回的内容不是合法 JSON") from error
