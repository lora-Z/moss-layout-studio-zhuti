# -*- coding: utf-8 -*-
"""AI 辅助：调用 OpenAI 兼容的 chat/completions 接口做草稿生成和描述润色。

- 零第三方依赖：标准库 urllib 直连 HTTP 接口。
- 多档案配置存数据目录 ai.json：profiles 是模型档案列表（每个带能力标注），
  assign 给每个功能绑默认档案，lastUsed 记住使用时的临时选择。
- key 不回传给前端；内容会发送给用户自己选择的服务商，功能只在配置了 key 后可用。
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
import uuid

DEFAULT_TIMEOUT = 120
TEST_TIMEOUT = 30
MODELS_TIMEOUT = 20

CONFIG_FILE = "ai.json"

FEATURES = ("draft", "polish", "imageTemplate")
CAPS = ("vision", "reasoning", "thinking")
MAX_MODELS = 50  # 单档案可用模型上限
MAX_FETCHED = 200  # 单档案「拉取待选」列表上限（服务商全量模型的建议池，跟档案私有）


def _valid_ref(value, ids):
    """绑定 / lastUsed 的合法引用：纯档案 id，或「档案id:模型名」。"""
    v = str(value or "").strip()
    if v in ids:
        return True
    return v.split(":", 1)[0] in ids


# ── 配置（v2 多档案，自动迁移旧的单配置文件）───────────────────────────────

def config_path(data_dir):
    return os.path.join(str(data_dir), CONFIG_FILE)


def _norm_profile(raw, index):
    """把一份档案数据补齐成标准结构；id 为空时现生成一个。

    models 是可用模型集合，每个模型自带能力标注（视觉/推理跟模型走，不再共享档案级）；
    model 是默认模型；旧配置（纯模型名数组）迁移时继承原档案级 caps。
    """
    pid = str(raw.get("id") or "").strip() or f"p{index + 1}-{uuid.uuid4().hex[:6]}"
    legacy_caps = [c for c in (raw.get("caps") if isinstance(raw.get("caps"), list) else []) if c in CAPS]
    model = str(raw.get("model") or "").strip()
    models = []
    raw_models = raw.get("models")
    if isinstance(raw_models, list):
        seen = set()
        for item in raw_models:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                caps = [c for c in (item.get("caps") if isinstance(item.get("caps"), list) else []) if c in CAPS]
            else:
                # 旧格式：纯模型名字符串，能力继承当时的档案级标注
                name = str(item or "").strip()
                caps = list(legacy_caps)
            if name and name not in seen:
                seen.add(name)
                models.append({"name": name[:80], "caps": caps})
            if len(models) >= MAX_MODELS:
                break
    if not models and model:
        models = [{"name": model[:80], "caps": list(legacy_caps)}]
    if model and model not in {m["name"] for m in models}:
        models.insert(0, {"name": model[:80], "caps": list(legacy_caps)})
    # fetched 是本档案自己拉到的全量模型名（勾选待选池），只留干净的字符串
    fetched = []
    raw_fetched = raw.get("fetched")
    if isinstance(raw_fetched, list):
        seen_f = set()
        for item in raw_fetched:
            if not isinstance(item, str):
                continue
            name = item.strip()
            if name and name not in seen_f:
                seen_f.add(name)
                fetched.append(name[:80])
            if len(fetched) >= MAX_FETCHED:
                break
    return {
        "id": pid[:40],
        "name": str(raw.get("name") or "").strip()[:30],
        "preset": str(raw.get("preset") or "custom").strip(),
        "baseUrl": str(raw.get("baseUrl") or "").strip().rstrip("/"),
        "model": model[:80],
        "models": models[:MAX_MODELS],
        "fetched": fetched,
        "key": str(raw.get("key") or "").strip(),
    }


def load_store(data_dir):
    """读配置并归一化；旧的单配置文件（v1）迁成一个默认档案绑到全部功能。"""
    try:
        with open(config_path(data_dir), encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}

    profiles: list = []
    assign_raw: dict = {}
    last_raw: dict = {}
    if data.get("version") == 2:
        raw_profiles = data.get("profiles")
        if isinstance(raw_profiles, list):
            seen = set()
            for i, item in enumerate(raw_profiles):
                if not isinstance(item, dict):
                    continue
                prof = _norm_profile(item, i)
                if prof["id"] in seen:
                    prof["id"] = f"p{i + 1}-{uuid.uuid4().hex[:6]}"
                seen.add(prof["id"])
                profiles.append(prof)
        if isinstance(data.get("assign"), dict):
            assign_raw = data["assign"]
        if isinstance(data.get("lastUsed"), dict):
            last_raw = data["lastUsed"]
    elif any(str(data.get(k) or "").strip() for k in ("baseUrl", "model", "key")):
        # v1 迁移：preset / baseUrl / model / key 一份单配置
        prof = _norm_profile({
            "id": "p1",
            "name": "默认档案",
            "preset": data.get("preset"),
            "baseUrl": data.get("baseUrl"),
            "model": data.get("model"),
            "key": data.get("key"),
        }, 0)
        profiles = [prof]
        assign_raw = {f: prof["id"] for f in FEATURES}

    ids = {p["id"] for p in profiles}
    assign = {f: assign_raw[f] for f in FEATURES if _valid_ref(assign_raw.get(f), ids)}
    last = {f: last_raw[f] for f in FEATURES if _valid_ref(last_raw.get(f), ids)}
    return {"version": 2, "profiles": profiles, "assign": assign, "lastUsed": last}


def _write_store(data_dir, store):
    with open(config_path(data_dir), "w", encoding="utf-8") as stream:
        json.dump(store, stream, ensure_ascii=False, indent=1)
    return store


def save_store(data_dir, patch):
    """合并保存配置：profiles 整体替换（key 留空 = 按 id 保留原 key），assign / lastUsed 逐项合并。"""
    store = load_store(data_dir)
    incoming = patch.get("profiles")
    if isinstance(incoming, list):
        old_keys = {p["id"]: p["key"] for p in store["profiles"]}
        merged = []
        seen = set()
        for i, item in enumerate(incoming):
            if not isinstance(item, dict):
                continue
            prof = _norm_profile(item, i)
            if prof["id"] in seen:
                prof["id"] = f"p{i + 1}-{uuid.uuid4().hex[:6]}"
            seen.add(prof["id"])
            if not prof["key"] and str(item.get("id") or "") in old_keys:
                prof["key"] = old_keys[item["id"]]
            merged.append(prof)
        store["profiles"] = merged
    ids = {p["id"] for p in store["profiles"]}
    for section in ("assign", "lastUsed"):
        part = patch.get(section)
        if isinstance(part, dict):
            for f in FEATURES:
                if f in part:
                    value = str(part.get(f) or "").strip()
                    # 引用可以是纯档案 id，也可以是「档案id:模型名」
                    if not value or _valid_ref(value, ids):
                        store[section][f] = value
    return _write_store(data_dir, store)


def note_last_used(data_dir, feature, profile_id):
    """记住某个功能最近一次实际使用的档案；失败静默（只是体验优化）。"""
    if feature not in FEATURES or not str(profile_id or "").strip():
        return
    try:
        store = load_store(data_dir)
        pid = str(profile_id).strip()
        if any(p["id"] == pid for p in store["profiles"]):
            store["lastUsed"][feature] = pid
            _write_store(data_dir, store)
    except OSError:
        pass


def profile_cfg(profile, model_override=""):
    """从档案提取 chat() 需要的扁平配置；能力标注跟所选模型走。"""
    model_name = str(model_override or profile.get("model") or "").strip()
    caps = []
    for m in profile.get("models") or []:
        if m.get("name") == model_name:
            caps = list(m.get("caps") or [])
            break
    return {
        "baseUrl": profile["baseUrl"],
        "model": model_name,
        "key": profile["key"],
        "caps": caps,
    }


def is_configured(cfg):
    return bool(cfg.get("baseUrl") and cfg.get("model") and cfg.get("key"))


def resolve_profile(store, profile_id=None, feature=None):
    """挑一个档案：显式指定 > 功能绑定 > 第一个配置完整的；挑不到抛 AiError(400)。

    profile_id 和功能绑定值都可以是「档案id:模型名」——模型名会覆盖档案默认模型。
    返回 (扁平配置, 档案)。
    """
    profiles = store["profiles"]
    explicit = str(profile_id or "").strip()
    pid, _, explicit_model = explicit.partition(":")
    pid = pid.strip()
    explicit_model = explicit_model.strip()
    prof = next((p for p in profiles if p["id"] == pid), None) if pid else None
    bound_model = ""
    if prof is None and feature:
        bound = str(store["assign"].get(feature) or "").strip()
        bound_pid, _, bound_model = bound.partition(":")
        prof = next((p for p in profiles if p["id"] == bound_pid.strip()), None)
    if prof is None:
        prof = next((p for p in profiles if is_configured(profile_cfg(p))), None)
    if prof is None:
        raise AiError("还没有配置完整的 AI 档案：到「AI 配置」里填好接口地址、模型和 API key", 400)
    override = explicit_model or bound_model
    cfg = profile_cfg(prof, model_override=override or prof.get("model") or "")
    if not is_configured(cfg):
        label = prof["name"] or prof["model"] or prof["id"]
        raise AiError(f"档案「{label}」还缺接口地址 / 模型 / key，先到 AI 配置里补全", 400)
    return cfg, prof


def mask_key(key):
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "****"
    return f"{key[:4]}****{key[-4:]}"


# ── HTTP 调用 ─────────────────────────────────────────────────────────────

def _endpoint(base_url):
    base = base_url.strip().rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def _models_endpoint(base_url):
    base = base_url.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    return f"{base}/models"


def _build_payload(config, messages, temperature, fast=False):
    """请求体；推理型模型普遍不吃自定义温度，标了 reasoning 就不发。

    fast=True 用于结构化视觉任务（图生模板/图生草稿）：默认关掉思考提速；
    但用户在配置里给模型标了「思考」能力就尊重标注，保留思考。
    其他服务商忽略 thinking 未知字段，无害。
    """
    payload = {
        "model": config["model"],
        "messages": messages,
        "stream": False,
    }
    caps = config.get("caps") or []
    if fast and "thinking" not in caps:
        payload["thinking"] = {"type": "disabled"}
    if "reasoning" not in caps:
        payload["temperature"] = temperature
    return payload


def _http_error(error):
    """把上游 HTTPError 翻译成中文人话的 AiError。"""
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
    return AiError(f"{message}{'：' + hint if hint else ''}", status=error.code)


def _ai_request(url, payload, key, timeout):
    """POST 请求并解析 JSON 响应体；网络 / HTTP 错误统一转成中文 AiError。"""
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise _http_error(error) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise AiError(f"连不上 AI 服务（检查网络和 baseUrl）：{error.reason if hasattr(error, 'reason') else error}") from error
    except ValueError as error:
        raise AiError("AI 服务返回了非 JSON 内容") from error


def chat(config, messages, timeout=DEFAULT_TIMEOUT, temperature=0.7, fast=False):
    """调 chat/completions，返回回复文本；出错抛 AiError（中文人话）。"""
    url = _endpoint(config["baseUrl"])
    body = _ai_request(url, _build_payload(config, messages, temperature, fast), config["key"], timeout)
    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise AiError("AI 服务返回的结构不对（没有 choices）") from error
    if not str(text or "").strip():
        raise AiError("AI 返回了空内容")
    return str(text).strip()


def chat_stream(config, messages, timeout=DEFAULT_TIMEOUT, temperature=0.7, fast=False):
    """流式调 chat/completions：生成器，边收增量边 yield {"t":"chars","n":累计字符数}，最终 return 完整回复文本。"""
    url = _endpoint(config["baseUrl"])
    payload = _build_payload(config, messages, temperature, fast)
    payload["stream"] = True
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config['key']}",
        },
        method="POST",
    )
    parts = []
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue  # SSE 注释行 / 空行
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                try:
                    delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
                except (AttributeError, TypeError):
                    continue
                piece = delta.get("content") or ""
                if piece:
                    parts.append(piece)
                # 思考量（reasoning_content）不进正文，但计入进度，推理模型的思考阶段条也会走
                moved = len(piece) + len(delta.get("reasoning_content") or "")
                if moved:
                    total += moved
                    yield {"t": "chars", "n": total}
    except urllib.error.HTTPError as error:
        raise _http_error(error) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise AiError(f"连不上 AI 服务（检查网络和 baseUrl）：{error.reason if hasattr(error, 'reason') else error}") from error
    text = "".join(parts).strip()
    if not text:
        raise AiError("AI 返回了空内容")
    return text


def list_models(config, timeout=MODELS_TIMEOUT):
    """拉服务商的模型列表（GET /v1/models），返回排序后的模型名列表。"""
    url = _models_endpoint(config["baseUrl"])
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {config['key']}"},
        method="GET",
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
        if error.code == 404:
            raise AiError("这个服务商不支持模型列表接口（/models），手动填模型名吧") from error
        hint = _vendor_message(detail)
        raise AiError(f"拉取模型列表失败（HTTP {error.code}）{'：' + hint if hint else ''}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise AiError(f"连不上 AI 服务（检查网络和 baseUrl）：{error.reason if hasattr(error, 'reason') else error}") from error
    except ValueError as error:
        raise AiError("AI 服务返回了非 JSON 内容") from error
    items = body.get("data") if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise AiError("模型列表接口返回的结构不对")
    models = sorted({str(item.get("id") or "").strip() for item in items if isinstance(item, dict)} - {""})
    if not models:
        raise AiError("服务商返回了空的模型列表")
    return models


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


def _draft_messages(idea, width, height, example_json, error_feedback=None):
    size_rule = (f"画布固定为 {width} × {height}。" if width and height
                 else "画布尺寸由你定：按画面选合适的比例，必须是 16 的倍数（例如 1152×1536、1024×1024）。")
    user = f"画面想法：{idea}\n{size_rule}"
    if error_feedback:
        user += ("\n\n你上一次的输出没通过校验，逐条修正后重新输出完整 JSON：\n- "
                 + "\n- ".join(error_feedback))
    return [
        {"role": "system", "content": DRAFT_SYSTEM},
        {"role": "user", "content": "画面想法：晨间手冲咖啡海报，木桌上的玻璃咖啡壶和骨白陶瓷杯，左上角中文标题\n画布固定为 1152 × 1536。参考这份现有草稿的结构和描述水准：\n" + example_json},
        {"role": "assistant", "content": example_json},
        {"role": "user", "content": user},
    ]


def generate_draft(cfg, idea, width, height, example_json, error_feedback=None):
    """让模型产出草稿 JSON dict；解析失败抛 AiError。"""
    text = chat(cfg, _draft_messages(idea, width, height, example_json, error_feedback), temperature=0.8)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise AiError("AI 没有返回 JSON 对象")
    return data


def generate_draft_stream(cfg, idea, width, height, example_json, error_feedback=None):
    """generate_draft 的流式版：生成器，yield 进度事件，最终 return 草稿 JSON dict。"""
    text = yield from chat_stream(cfg, _draft_messages(idea, width, height, example_json, error_feedback), temperature=0.8)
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


def polish_caption_stream(cfg, kind, text, context):
    """polish_caption 的流式版：生成器，yield 进度事件，最终 return 润色后的文本。"""
    system = POLISH_SUMMARY if kind == "summary" else POLISH_ITEM
    user = f"当前描述：{text}"
    if context:
        user += f"\n\n画面上下文（供参考，不要照抄）：{context}"
    result = yield from chat_stream(cfg, [{"role": "system", "content": system},
                                          {"role": "user", "content": user}], timeout=90, temperature=0.6)
    return result.strip()


# ── 图生模板 ──────────────────────────────────────────────────────────────

TEMPLATE_FROM_IMAGE_SYSTEM = """你是布局结构分析器。用户给一张参考图，你分析它的版面结构，输出一份 MOSS 布局草稿 JSON（作为骨架模板），只输出 JSON 本身，紧凑无换行缩进，不要代码块和解释。

JSON 结构与硬性规则：
{"name": "模板名（10字内，点出构图类型）", "width": 画布宽, "height": 画布高,
 "summary": {"caption": "English layout description / 中文版式描述", "meta": [], "canvas": "single", "palette": ["#RRGGBB", ...]},
 "items": [{"label": "object|character|text", "caption": "English / 中文", "bbox": [x1,y1,x2,y2], "text": "仅 text 块"}]}

1. width/height 按 16 的倍数取，宽高比尽量接近参考图。
2. 分析参考图的构图：各区块（主体、标题、文案、装饰）在画面里的位置和占比，换算成 bbox；不要复述图片的具体内容，caption 写「这个区块放什么、什么质感风格」的指引。
3. 第一个元素铺满全画布作背景；bbox 完全在画布内；元素 3~8 个。
4. 每条 caption 写成「English / 中文」，尽量短（英文不超过 12 词、中文不超过 16 字），描述该区块的用途与质感指引；text 块给占位文字（如「主标题」）。
5. 参考图里的文字原样保留为占位可以，但不要把品牌、人名等私密内容写进描述。"""

# 模板是骨架占位，紧凑示例足够；完整长示例（2.7K 字符）只为描述水准，模板路径用它换速度
TPL_EXAMPLE_COMPACT = ('{"name":"左文右图海报","width":1024,"height":1024,'
                       '"summary":{"caption":"product poster, text left image right / 左文右图产品海报","meta":[],"canvas":"single","palette":["#F4EFE6","#4A3327"]},'
                       '"items":[{"label":"object","caption":"full-bleed paper texture / 铺满纸纹背景","bbox":[0,0,1024,1024]},'
                       '{"label":"text","caption":"big title top-left / 左上大标题","text":"主标题","bbox":[64,80,560,200]},'
                       '{"label":"object","caption":"product photo right half / 右半产品图","bbox":[512,256,960,896]}]}')


def _vision_json_messages(system, user_text, data_url, error_feedback=None):
    content = [
        {"type": "text", "text": user_text},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]
    if error_feedback:
        content[0]["text"] += ("\n\n你上一次的输出没通过校验，逐条修正后重新输出完整 JSON：\n- "
                               + "\n- ".join(error_feedback))
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": content},
    ]


def template_from_image(cfg, data_url, example_json, error_feedback=None):
    """让视觉模型根据参考图输出骨架模板 JSON dict。"""
    user_text = "分析这张参考图的版面结构，按规则输出骨架模板 JSON。参考这份示例的结构和格式：\n" + TPL_EXAMPLE_COMPACT
    messages = _vision_json_messages(TEMPLATE_FROM_IMAGE_SYSTEM, user_text, data_url, error_feedback)
    text = chat(cfg, messages, temperature=0.5, fast=True)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise AiError("AI 没有返回 JSON 对象")
    return data


def template_from_image_stream(cfg, data_url, example_json, error_feedback=None):
    """template_from_image 的流式版：生成器，yield 进度事件，最终 return 模板 JSON dict。"""
    user_text = "分析这张参考图的版面结构，按规则输出骨架模板 JSON。参考这份示例的结构和格式：\n" + TPL_EXAMPLE_COMPACT
    messages = _vision_json_messages(TEMPLATE_FROM_IMAGE_SYSTEM, user_text, data_url, error_feedback)
    text = yield from chat_stream(cfg, messages, temperature=0.5, fast=True)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise AiError("AI 没有返回 JSON 对象")
    return data


# ── 图生画布（参考图复刻成草稿） ──────────────────────────────────────────

DRAFT_FROM_IMAGE_SYSTEM = """你是布局复刻器。用户给一张参考图（可附带调整要求），你分析它的版面结构并提取画面内容，输出一份能直接使用的 MOSS 布局草稿 JSON，只输出 JSON 本身，不要代码块和解释。

JSON 结构与硬性规则：
{"name": "草稿名（10字内）", "width": 画布宽, "height": 画布高,
 "summary": {"caption": "English layout description / 中文画面描述", "meta": [...], "canvas": "single", "palette": ["#RRGGBB", ...]},
 "items": [{"label": "object|character|text", "caption": "English / 中文", "bbox": [x1,y1,x2,y2], "text": "仅 text 块"}]}

1. width/height 按 16 的倍数取，宽高比尽量接近参考图。
2. 复刻版面：各区块（背景、主体、标题、文案、装饰）在画面里的位置和占比换算成 bbox；第一个元素铺满全画布作背景；bbox 完全在画布内；元素 3~8 个。
3. 提取参考图里的实际内容写进描述：caption 写成「English / 中文」，描述这个区块里实际是什么（物体、人物、文字内容与质感风格），不要写成「这里放什么」的占位指引。
4. text 块把参考图里的标题、短句原样提取出来；过长的段落概括成一两句；语言跟参考图保持一致。
5. 参考图里的品牌、人名、二维码等私密信息不要保留，换成同类通用内容。"""


def draft_from_image(cfg, data_url, requirement, example_json, error_feedback=None):
    """视觉模型按参考图复刻版面，输出成品草稿 JSON dict。"""
    user_text = "分析这张参考图的版面与内容，按规则输出草稿 JSON。参考一份现有草稿的结构和描述水准：\n" + example_json
    if requirement:
        user_text += f"\n\n用户的调整要求：{requirement}"
    messages = _vision_json_messages(DRAFT_FROM_IMAGE_SYSTEM, user_text, data_url, error_feedback)
    text = chat(cfg, messages, temperature=0.5, fast=True)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise AiError("AI 没有返回 JSON 对象")
    return data


def draft_from_image_stream(cfg, data_url, requirement, example_json, error_feedback=None):
    """draft_from_image 的流式版：生成器，yield 进度事件，最终 return 草稿 JSON dict。"""
    user_text = "分析这张参考图的版面与内容，按规则输出草稿 JSON。参考一份现有草稿的结构和描述水准：\n" + example_json
    if requirement:
        user_text += f"\n\n用户的调整要求：{requirement}"
    messages = _vision_json_messages(DRAFT_FROM_IMAGE_SYSTEM, user_text, data_url, error_feedback)
    text = yield from chat_stream(cfg, messages, temperature=0.5, fast=True)
    data = extract_json(text)
    if not isinstance(data, dict):
        raise AiError("AI 没有返回 JSON 对象")
    return data


# ── JSON 提取 ─────────────────────────────────────────────────────────────

def extract_json(text):
    """从回复里抠出 JSON：剥掉思考段和 markdown 围栏、截取首尾大括号。"""
    text = str(text or "").strip()
    # 推理模型可能把思考内联在正文里（<think>…</think>），剥掉再抠
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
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
