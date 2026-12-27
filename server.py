#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MOSS Layout Studio 服务端。

    python3 server.py                # http://127.0.0.1:8480
    python3 server.py --port 9000 --host 0.0.0.0

零第三方依赖：标准库 http.server + sqlite3。

打包成单文件 exe 后（见 packaging/），双击即启动并自动打开浏览器：
静态资源从 PyInstaller 的解包目录读，数据写在 exe 同级的 data/，
exe 所在目录不可写时退回 %LOCALAPPDATA%\\MossLayoutStudio\\data。
"""

from __future__ import annotations

import argparse
import base64
import errno
import json
import mimetypes
import os
import re
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from moss import __version__, spec
from moss import ai as ai_mod
from moss.store import Store

FROZEN = bool(getattr(sys, "frozen", False))
# 源码运行时资源与 exe 同级；打包后 web/ assets/ 在 PyInstaller 的临时解包目录里。
BASE_DIR = Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else BASE_DIR
WEB_DIR = RESOURCE_DIR / "web"
ASSETS_DIR = RESOURCE_DIR / "assets"


def is_network_path(path):
    """UNC（\\\\server\\share、\\\\wsl.localhost\\...）——SQLite 在上面加锁不可靠。"""
    return str(path).startswith(("\\\\", "//"))


def local_app_data():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "MossLayoutStudio" / "data"


def default_data_dir():
    """exe 旁边能写就写 exe 旁边（绿色版），否则退回用户目录。

    从共享目录启动（比如直接在资源管理器里双击 \\\\wsl.localhost 下的 exe）时，
    SQLite 放在 9p/SMB 上会报 database is locked，所以直接换到本地目录。
    """
    if not FROZEN:
        return BASE_DIR / "data"
    if is_network_path(APP_DIR):
        return local_app_data()
    portable = APP_DIR / "data"
    try:
        portable.mkdir(parents=True, exist_ok=True)
        probe = portable / ".writable"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return portable
    except OSError:
        return local_app_data()


DEFAULT_DATA = None  # main() 里才决定，避免 --help 也去建目录
MAX_BODY = 24 * 1024 * 1024
MAX_IMAGE = 12 * 1024 * 1024
IMAGE_TYPES = {
    "image/png": (".png", b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": (".jpg", b"\xff\xd8\xff"),
    "image/webp": (".webp", b"RIFF"),
}

STORE: Store | None = None
AI_LOCAL = False  # create_app 按监听地址更新；AI 接口只在本机回环监听时开放，局域网模式一律 403


# ── 错误 ──────────────────────────────────────────────────────────────────

class ApiError(Exception):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.message = message
        self.status = status
        self.extra = extra


# ── 工具 ──────────────────────────────────────────────────────────────────

def public_layout(record):
    """editor 用合并后的文档：旧数据的中文参考会并进 caption。"""
    if not record:
        return None
    doc = spec.merge_notes(record["doc"], record.get("notes") or {})
    return {
        "id": record["id"],
        "name": record["name"],
        "doc": doc,
        "image": bool(record.get("image")),
        "image_name": record.get("image_name") or "",
        "rev": record["rev"],
        "created_at": record["created_at"],
        "updated_at": record["updated_at"],
    }


def clean_name(value, fallback="未命名画布"):
    name = re.sub(r"\s+", " ", str(value or "")).strip()
    return name[:80] or fallback


def normalize_new_doc(body):
    if body.get("doc") is not None:
        doc, warnings = spec.normalize_doc(body["doc"], body.get("width"), body.get("height"))
        doc = spec.merge_notes(doc, body.get("notes") or {})
        return doc, warnings
    width = spec._as_int(body.get("width"), 1152) or 1152
    height = spec._as_int(body.get("height"), 1536) or 1536
    width = max(16, min(spec.MAX_CANVAS, spec._round_half_up(width / 16) * 16))
    height = max(16, min(spec.MAX_CANVAS, spec._round_half_up(height / 16) * 16))
    return spec.blank_doc(width, height), []


def parse_data_url(data_url):
    match = re.fullmatch(r"data:(image/[a-z+.-]+);base64,(.+)", str(data_url or ""), re.S)
    if not match:
        raise ApiError("底图必须是 data:image/...;base64 形式")
    mime, payload = match.group(1), match.group(2)
    if mime not in IMAGE_TYPES:
        raise ApiError("只支持 PNG / JPEG / WebP 底图")
    if len(payload) > MAX_IMAGE * 1.4:
        raise ApiError("图片太大了（上限 12MB）", 413)
    try:
        raw = base64.b64decode(payload, validate=True)
    except (ValueError, TypeError):
        raise ApiError("图片数据不是合法的 base64")
    if len(raw) > MAX_IMAGE:
        raise ApiError("图片太大了（上限 12MB）", 413)
    ext, magic = IMAGE_TYPES[mime]
    if not raw.startswith(magic):
        raise ApiError("图片内容和扩展名对不上")
    return raw, ext


def ai_config_payload(store):
    """配置回显：key 一律打码，档案带 configured 标记方便前端筛选。"""
    return {
        "configured": any(ai_mod.is_configured(ai_mod.profile_cfg(p)) for p in store["profiles"]),
        "profiles": [{
            "id": p["id"], "name": p["name"], "preset": p["preset"],
            "baseUrl": p["baseUrl"], "model": p["model"], "models": p["models"],
            "fetched": p.get("fetched", []),
            "configured": ai_mod.is_configured(ai_mod.profile_cfg(p)),
            "keyMasked": ai_mod.mask_key(p["key"]),
        } for p in store["profiles"]],
        "assign": dict(store["assign"]),
        "lastUsed": dict(store["lastUsed"]),
    }


def ai_draft_route(cfg, body):
    """AI 生成 → 归一化 → 校验（不合格把错误清单喂回 AI 重试一次）→ 入库。"""
    idea = str(body.get("idea") or "").strip()
    if not idea:
        raise ApiError("先写一句画面想法，比如“夏日冷饮海报，木桌上一杯柠檬茶”")
    width = spec._as_int(body.get("width"), None)
    height = spec._as_int(body.get("height"), None)
    example_json = (ASSETS_DIR / "example.draft.json").read_text(encoding="utf-8")

    data = ai_mod.generate_draft(cfg, idea, width, height, example_json)
    doc, warnings = spec.normalize_doc(data, width, height)
    errors, extra = spec.validate(doc)
    if errors:
        # 常见的小毛病（bbox 越界、text 缺失）给模型一次自我修正的机会
        data = ai_mod.generate_draft(cfg, idea, width, height, example_json,
                                     error_feedback=errors)
        doc, warnings = spec.normalize_doc(data, width, height)
        errors, extra = spec.validate(doc)
        if errors:
            raise ApiError("AI 生成的草稿没过校验：" + "；".join(errors[:6]), 422)

    name = clean_name(data.get("name"), "AI 生成画布")
    record = STORE.create(name, doc["width"], doc["height"], *spec.split_notes(doc))
    return {"layout": public_layout(record), "warnings": warnings + extra}


# ── 模板 ──────────────────────────────────────────────────────────────────

TPL_CATEGORIES = ("海报电商", "社交内容", "漫画分格", "卡片", "成品范例", "参考图")


def _builtin_templates_dir():
    return ASSETS_DIR / "templates"


def _user_templates_dir():
    return Path(STORE.root) / "templates"


def _tpl_name_to_file(name):
    """模板名转安全文件名（只做文件名，不含路径成分）。"""
    stem = re.sub(r'[\\/:*?"<>|\s]+', "-", str(name or "")).strip("-.")[:40]
    return stem or "template"


def _load_template_file(path, built_in):
    """读单个模板文件并补齐元数据；结构不对返回 None。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("doc"), dict):
        return None
    name = clean_name(data.get("name"), path.stem)
    doc, _ = spec.normalize_doc(data["doc"])
    return {
        "id": Path(path).stem,
        "name": name,
        "category": clean_name(data.get("category"), "未分类")[:20],
        "kind": data.get("kind") if data.get("kind") in ("skeleton", "example") else "skeleton",
        "desc": clean_name(data.get("desc"), "")[:120],
        "builtIn": built_in,
        "doc": doc,
    }


def list_templates():
    """内置 + 用户的全部模板；内置在前，各按名字排序。"""
    out = []
    builtin_dir = _builtin_templates_dir()
    if builtin_dir.is_dir():
        for path in sorted(builtin_dir.glob("*.json")):
            tpl = _load_template_file(path, built_in=True)
            if tpl:
                out.append(tpl)
    user_dir = _user_templates_dir()
    user_dir.mkdir(parents=True, exist_ok=True)
    for path in sorted(user_dir.glob("*.json")):
        tpl = _load_template_file(path, built_in=False)
        if tpl:
            out.append(tpl)
    return out


def save_user_template(payload):
    """校验并写入一个用户模板；返回模板元数据。"""
    doc_raw = payload.get("doc")
    if not isinstance(doc_raw, dict):
        raise ApiError("模板缺少 doc（标准草稿结构）")
    doc, _ = spec.normalize_doc(doc_raw)
    errors, _ = spec.validate(doc)
    if errors:
        raise ApiError("模板草稿没过校验：" + "；".join(errors[:6]), 422)
    name = clean_name(payload.get("name"), "我的模板")
    stem = _tpl_name_to_file(name)
    user_dir = _user_templates_dir()
    user_dir.mkdir(parents=True, exist_ok=True)
    path = user_dir / f"{stem}-{int(time.time())}.json"
    record = {
        "name": name,
        "category": clean_name(payload.get("category"), "我的模板")[:20],
        "kind": payload.get("kind") if payload.get("kind") in ("skeleton", "example") else "skeleton",
        "desc": clean_name(payload.get("desc"), "")[:120],
        "doc": doc,
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return _load_template_file(path, built_in=False)


def ai_polish_stream_route(cfg, body):
    """流式润色：NDJSON 推进度（阶段 + 收到字符数），最后一行 {"t":"done","caption":...}。"""
    text = str(body.get("text") or "").strip()
    if not text:
        raise ApiError("先写点内容再润色")
    kind = body.get("kind") if body.get("kind") in ("summary", "item") else "item"
    context = str(body.get("context") or "")[:600]
    target = 260.0 if kind == "summary" else 130.0  # 预期产出字符量，用来折算百分比

    def gen():
        try:
            yield {"t": "stage", "name": "润色中"}
            stream = ai_mod.polish_caption_stream(cfg, kind, text, context)
            while True:
                event = next(stream)
                if event.get("t") == "chars":
                    event["pct"] = min(94, round(event["n"] / target * 94))
                yield event
        except StopIteration as stop:
            yield {"t": "done", "caption": stop.value}
        except ai_mod.AiError as error:
            yield {"t": "error", "message": str(error)}

    return {"__stream__": gen()}


def ai_draft_stream_route(cfg, body):
    """流式生成草稿：NDJSON 推进度（生成/校验/自我修正阶段），最后一行给完整结果。"""
    idea = str(body.get("idea") or "").strip()
    if not idea:
        raise ApiError("先写一句画面想法，比如“夏日冷饮海报，木桌上一杯柠檬茶”")
    width = spec._as_int(body.get("width"), None)
    height = spec._as_int(body.get("height"), None)
    example_json = (ASSETS_DIR / "example.draft.json").read_text(encoding="utf-8")
    target = max(400.0, float(len(example_json)))  # 产出 JSON 的预期字符量

    def gen():
        try:
            errors = None
            while True:
                yield {"t": "stage", "name": "自我修正中" if errors else "生成中"}
                stream = ai_mod.generate_draft_stream(cfg, idea, width, height, example_json,
                                                      error_feedback=errors)
                while True:
                    try:
                        event = next(stream)
                    except StopIteration as stop:
                        data = stop.value
                        break
                    if event.get("t") == "chars":
                        event["pct"] = min(88, round(event["n"] / target * 88))
                    yield event
                doc, warnings = spec.normalize_doc(data, width, height)
                yield {"t": "stage", "name": "校验中", "pct": 92}
                errors, extra = spec.validate(doc)
                if not errors:
                    break
            yield {"t": "stage", "name": "保存草稿", "pct": 97}
            name = clean_name(data.get("name"), "AI 生成画布")
            record = STORE.create(name, doc["width"], doc["height"], *spec.split_notes(doc))
            yield {"t": "done", "layout": public_layout(record), "warnings": warnings + extra}
        except ai_mod.AiError as error:
            yield {"t": "error", "message": str(error)}

    return {"__stream__": gen()}


def ai_image_draft_stream_route(cfg, body):
    """流式参考图生草稿：NDJSON 推阶段和字符进度，最后一行给完整结果。"""
    data_url = str(body.get("data_url") or "")
    if not data_url:
        raise ApiError("先选一张参考图")
    if len(data_url) > 6_000_000:
        raise ApiError("参考图太大了，请用 3MB 以内的图片", 413)
    raw, _ext = parse_data_url(data_url)
    if len(raw) > 4 * 1024 * 1024:
        raise ApiError("参考图太大了，请用 3MB 以内的图片", 413)
    requirement = str(body.get("requirement") or "").strip()[:600]
    example_json = (ASSETS_DIR / "example.draft.json").read_text(encoding="utf-8")
    target = max(400.0, float(len(example_json)))

    def gen():
        try:
            errors = None
            while True:
                yield {"t": "stage", "name": "自我修正中" if errors else "分析参考图中"}
                stream = ai_mod.draft_from_image_stream(cfg, data_url, requirement, example_json,
                                                        error_feedback=errors)
                while True:
                    try:
                        event = next(stream)
                    except StopIteration as stop:
                        data = stop.value
                        break
                    if event.get("t") == "chars":
                        event["pct"] = min(88, round(event["n"] / target * 88))
                    yield event
                doc, warnings = spec.normalize_doc(data)
                yield {"t": "stage", "name": "校验中", "pct": 92}
                errors, extra = spec.validate(doc)
                if not errors:
                    break
            yield {"t": "stage", "name": "保存草稿", "pct": 97}
            name = clean_name(data.get("name"), "参考图画布")
            record = STORE.create(name, doc["width"], doc["height"], *spec.split_notes(doc))
            yield {"t": "done", "layout": public_layout(record), "warnings": warnings + extra}
        except ai_mod.AiError as error:
            yield {"t": "error", "message": str(error)}

    return {"__stream__": gen()}


def ai_image_template_stream_route(cfg, body):
    """流式参考图生模板：NDJSON 推阶段和字符进度，最后一行 {"t":"done","template":...}。"""
    data_url = str(body.get("data_url") or "")
    if len(data_url) > 6_000_000:
        raise ApiError("参考图太大了，请用 3MB 以内的图片", 413)
    raw, _ext = parse_data_url(data_url)
    if len(raw) > 4 * 1024 * 1024:
        raise ApiError("参考图太大了，请用 3MB 以内的图片", 413)
    example_json = (ASSETS_DIR / "example.draft.json").read_text(encoding="utf-8")
    target = max(400.0, float(len(example_json)))

    def gen():
        try:
            errors = None
            while True:
                yield {"t": "stage", "name": "自我修正中" if errors else "分析参考图中"}
                stream = ai_mod.template_from_image_stream(cfg, data_url, example_json,
                                                           error_feedback=errors)
                while True:
                    try:
                        event = next(stream)
                    except StopIteration as stop:
                        data = stop.value
                        break
                    if event.get("t") == "chars":
                        event["pct"] = min(88, round(event["n"] / target * 88))
                    yield event
                doc, _ = spec.normalize_doc(data)
                yield {"t": "stage", "name": "校验中", "pct": 92}
                errors, _ = spec.validate(doc)
                if not errors:
                    break
            yield {"t": "stage", "name": "保存模板", "pct": 97}
            tpl = save_user_template({
                "name": data.get("name") or "参考图模板",
                "category": "参考图",
                "kind": "skeleton",
                "desc": f"来自参考图分析 · {doc['width']}×{doc['height']}",
                "doc": doc,
            })
            yield {"t": "done", "template": tpl}
        except ai_mod.AiError as error:
            yield {"t": "error", "message": str(error)}

    return {"__stream__": gen()}


def ai_image_draft_route(cfg, body):
    """参考图 → 视觉模型复刻版面 → 建成草稿直接进编辑器。"""
    data_url = str(body.get("data_url") or "")
    if not data_url:
        raise ApiError("先选一张参考图")
    if len(data_url) > 6_000_000:
        raise ApiError("参考图太大了，请用 3MB 以内的图片", 413)
    raw, _ext = parse_data_url(data_url)
    if len(raw) > 4 * 1024 * 1024:
        raise ApiError("参考图太大了，请用 3MB 以内的图片", 413)
    requirement = str(body.get("requirement") or "").strip()[:600]
    example_json = (ASSETS_DIR / "example.draft.json").read_text(encoding="utf-8")

    data = ai_mod.draft_from_image(cfg, data_url, requirement, example_json)
    doc, warnings = spec.normalize_doc(data)
    errors, extra = spec.validate(doc)
    if errors:
        # 常见小毛病给模型一次自我修正的机会
        data = ai_mod.draft_from_image(cfg, data_url, requirement, example_json,
                                       error_feedback=errors)
        doc, warnings = spec.normalize_doc(data)
        errors, extra = spec.validate(doc)
        if errors:
            raise ApiError("AI 生成的草稿没过校验：" + "；".join(errors[:6]), 422)

    name = clean_name(data.get("name"), "参考图画布")
    record = STORE.create(name, doc["width"], doc["height"], *spec.split_notes(doc))
    return {"layout": public_layout(record), "warnings": warnings + extra}


def ai_image_template_route(cfg, body):
    """参考图 → 视觉模型析构 → 存为「我的模板」。"""
    data_url = str(body.get("data_url") or "")
    if len(data_url) > 6_000_000:
        raise ApiError("参考图太大了，请用 3MB 以内的图片", 413)
    raw, _ext = parse_data_url(data_url)
    if len(raw) > 4 * 1024 * 1024:
        raise ApiError("参考图太大了，请用 3MB 以内的图片", 413)
    example_json = (ASSETS_DIR / "example.draft.json").read_text(encoding="utf-8")

    data = ai_mod.template_from_image(cfg, data_url, example_json)
    doc, _ = spec.normalize_doc(data)
    errors, _ = spec.validate(doc)
    if errors:
        data = ai_mod.template_from_image(cfg, data_url, example_json, error_feedback=errors)
        doc, _ = spec.normalize_doc(data)
        errors, _ = spec.validate(doc)
        if errors:
            raise ApiError("AI 分析的结构没过校验：" + "；".join(errors[:6]), 422)

    tpl = save_user_template({
        "name": data.get("name") or "参考图模板",
        "category": "参考图",
        "kind": "skeleton",
        "desc": f"来自参考图分析 · {doc['width']}×{doc['height']}",
        "doc": doc,
    })
    return {"template": tpl}


def update_user_template(stem, payload):
    """更新「我的模板」：元数据可改；带 doc 时覆盖内容（过校验）。内置不可改。"""
    if "/" in stem or "\\" in stem or stem.startswith("."):
        raise ApiError("模板 ID 不合法", 400)
    builtin = _builtin_templates_dir() / f"{stem}.json"
    if builtin.exists():
        raise ApiError("内置模板不能修改，可以复制一份成我的再改", 400)
    path = (_user_templates_dir() / f"{stem}.json").resolve()
    if path.parent != _user_templates_dir().resolve() or not path.exists():
        raise ApiError("没有这个模板", 404)

    record = _load_template_file(path, built_in=False)
    if not record:
        raise ApiError("模板文件坏了，删掉重建吧", 500)

    if payload.get("name") is not None:
        record["name"] = clean_name(payload.get("name"), record["name"])
    if payload.get("category") is not None:
        record["category"] = clean_name(payload.get("category"), record["category"])[:20]
    if payload.get("kind") in ("skeleton", "example"):
        record["kind"] = payload["kind"]
    if payload.get("desc") is not None:
        record["desc"] = clean_name(payload.get("desc"), "")[:120]
    if payload.get("doc") is not None:
        doc, _ = spec.normalize_doc(payload["doc"])
        errors, _ = spec.validate(doc)
        if errors:
            raise ApiError("新内容没过校验：" + "；".join(errors[:6]), 422)
        record["doc"] = doc

    path.write_text(json.dumps(
        {k: record[k] for k in ("name", "category", "kind", "desc", "doc")},
        ensure_ascii=False, indent=1,
    ), encoding="utf-8")
    return _load_template_file(path, built_in=False)


# ── 路由 ──────────────────────────────────────────────────────────────────

def api_index():
    return {
        "name": "MOSS Layout Studio",
        "version": __version__,
        "docs": "https://github.com/swan7-py/json-prompt-visualizer",
        "endpoints": [
            {"method": "GET", "path": "/api/layouts", "desc": "列出所有布局草稿"},
            {"method": "POST", "path": "/api/layouts", "desc": "新建：{name, width, height} 或 {name, doc}"},
            {"method": "GET", "path": "/api/layouts/{id}", "desc": "读取一份草稿"},
            {"method": "PUT", "path": "/api/layouts/{id}", "desc": "保存：{doc, rev, force?}；rev 不一致返回 409"},
            {"method": "DELETE", "path": "/api/layouts/{id}", "desc": "删除"},
            {"method": "POST", "path": "/api/layouts/{id}/duplicate", "desc": "复制一份"},
            {"method": "POST", "path": "/api/layouts/{id}/image", "desc": "上传底图：{data_url}"},
            {"method": "DELETE", "path": "/api/layouts/{id}/image", "desc": "移除底图"},
            {"method": "GET", "path": "/api/layouts/{id}/image", "desc": "读取底图"},
            {"method": "POST", "path": "/api/import", "desc": "导入：{name, json, width?, height?}"},
            {"method": "POST", "path": "/api/compile", "desc": "编译：{doc, klein?} → MOSS / 草稿 / Klein + 校验"},
            {"method": "GET", "path": "/api/example", "desc": "示例草稿"},
            {"method": "GET", "path": "/api/templates", "desc": "全部模板（内置 + 我的）"},
            {"method": "POST", "path": "/api/templates", "desc": "存为我的模板：{name, doc, category?, kind?, desc?}"},
            {"method": "POST", "path": "/api/templates/import", "desc": "导入模板：{template: 对象或 JSON 字符串}"},
            {"method": "PUT", "path": "/api/templates/{id}", "desc": "更新我的模板：{name?, category?, kind?, desc?, doc?}（内置不可改）"},
            {"method": "DELETE", "path": "/api/templates/{id}", "desc": "删除我的模板（内置不可删）"},
            {"method": "GET", "path": "/api/health", "desc": "健康检查"},
            {"method": "GET", "path": "/api/logs", "desc": "运行日志（倒序，?limit=200）：{logs: [...]}"},
            {"method": "POST", "path": "/api/logs", "desc": "前端 JS 错误上报：{level, kind, summary, detail, ctx}"},
            {"method": "DELETE", "path": "/api/logs", "desc": "清空运行日志"},
            {"method": "GET", "path": "/api/ai/config", "desc": "AI 配置状态：多档案 profiles + 功能绑定 assign + lastUsed（key 只回打码值）"},
            {"method": "PUT", "path": "/api/ai/config", "desc": "保存 AI 配置：{profiles: [{id?, name?, preset?, baseUrl, model（默认）, models?（可用模型集合）, key?（空=按 id 保留原 key）, caps?}], assign?（值=档案id 或 档案id:模型名）, lastUsed?}"},
            {"method": "POST", "path": "/api/ai/models", "desc": "拉取服务商模型列表：{profile?} 或 {baseUrl, key?} → {models: []}"},
            {"method": "POST", "path": "/api/ai/test", "desc": "AI 连通测试：{profile?} 或 {baseUrl, model, key?（空=按 profile 补已存 key）}，不落盘"},
            {"method": "POST", "path": "/api/ai/draft", "desc": "AI 生成草稿：{idea, width?, height?, profile?} → 建好的草稿"},
            {"method": "POST", "path": "/api/ai/draft-stream", "desc": "AI 生成草稿（NDJSON 流式进度）：{idea, width?, height?, profile?}"},
            {"method": "POST", "path": "/api/ai/polish-stream", "desc": "AI 润色（NDJSON 流式进度）：{kind, text, context?, profile?} → caption"},
            {"method": "POST", "path": "/api/ai/polish", "desc": "AI 润色描述：{kind: summary|item, text, context?, profile?}"},
            {"method": "POST", "path": "/api/ai/image-template", "desc": "参考图 → 视觉模型析构 → 存为模板：{data_url, profile?}（建议视觉模型）"},
            {"method": "POST", "path": "/api/ai/image-draft", "desc": "参考图 → 视觉模型复刻版面 → 建草稿进编辑器：{data_url, requirement?, profile?}（建议视觉模型）"},
            {"method": "POST", "path": "/api/ai/image-draft-stream", "desc": "参考图生草稿（NDJSON 流式进度）：{data_url, requirement?, profile?}"},
            {"method": "POST", "path": "/api/ai/image-template-stream", "desc": "参考图生模板（NDJSON 流式进度）：{data_url, profile?} → template"},
        ],
    }


def route(method, path, body, query):
    if path == "/api" or path == "/api/":
        return api_index()
    if path == "/api/health":
        return {"ok": True, "version": __version__, "data": str(STORE.root)}

    if path == "/api/logs":
        if method == "GET":
            limit = parse_qs(query).get("limit", ["200"])[0]
            return {"logs": STORE.list_logs(spec._as_int(limit, 200))}
        if method == "DELETE":
            STORE.clear_logs()
            return {"ok": True}
    if path == "/api/logs" and method == "POST":
        # 前端 JS 错误上报（window.onerror / unhandledrejection）
        ctx = body.get("ctx") if isinstance(body.get("ctx"), dict) else {}
        STORE.log(level="error", source="front", kind=str(body.get("kind") or "js")[:30],
                  summary=str(body.get("summary") or "未知错误")[:300],
                  detail=str(body.get("detail") or "")[:2000], ctx=ctx)
        return {"ok": True}

    if path == "/api/layouts":
        if method == "GET":
            return {"layouts": STORE.list_layouts()}
        if method == "POST":
            doc, warnings = normalize_new_doc(body)
            name = clean_name(body.get("name"))
            record = STORE.create(name, doc["width"], doc["height"], *spec.split_notes(doc))
            return {"layout": public_layout(record), "warnings": warnings}

    if path == "/api/import" and method == "POST":
        raw = body.get("json")
        if raw is None:
            raise ApiError("缺少 json 字段")
        doc, warnings = spec.normalize_doc(raw, body.get("width"), body.get("height"))
        doc = spec.merge_notes(doc, body.get("notes") or {})
        name = clean_name(body.get("name"), "导入的草稿")
        record = STORE.create(name, doc["width"], doc["height"], *spec.split_notes(doc))
        return {"layout": public_layout(record), "warnings": warnings}

    if path == "/api/compile" and method == "POST":
        if body.get("doc") is None:
            raise ApiError("缺少 doc")
        doc, _ = spec.normalize_doc(body["doc"], body.get("width"), body.get("height"))
        doc = spec.merge_notes(doc, body.get("notes") or {})
        # lang 只为兼容旧调用保留，编译只认唯一的 caption
        result = spec.compile_all(doc, "en", body.get("klein") or {})
        result["overlaps"] = spec.overlaps_payload(doc)
        return result

    if path == "/api/example" and method == "GET":
        draft = json.loads((ASSETS_DIR / "example.draft.json").read_text(encoding="utf-8"))
        doc, _ = spec.normalize_doc(draft)
        return {"name": "晨间手冲 · 示例", "doc": doc}

    # ── 模板：内置（assets/templates）+ 我的（data/templates） ────────────
    if path == "/api/templates" and method == "GET":
        return {"templates": list_templates()}
    if path == "/api/templates" and method == "POST":
        return {"template": save_user_template(body)}
    if path == "/api/templates/import" and method == "POST":
        raw = body.get("template")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raise ApiError("模板文件不是合法 JSON")
        if not isinstance(raw, dict):
            raise ApiError("模板文件结构不对：缺少对象")
        return {"template": save_user_template(raw)}

    match = re.fullmatch(r"/api/templates/(.+)", path)
    if match and method == "PUT":
        return {"template": update_user_template(match.group(1), body)}
    if match and method == "DELETE":
        stem = match.group(1)
        # 只允许删用户模板：拒绝路径成分，并把解析结果锁在用户模板目录内
        if "/" in stem or "\\" in stem or stem.startswith("."):
            raise ApiError("模板 ID 不合法", 400)
        builtin = _builtin_templates_dir() / f"{stem}.json"
        if builtin.exists():
            raise ApiError("内置模板不能删除", 400)
        target = (_user_templates_dir() / f"{stem}.json").resolve()
        if target.parent != _user_templates_dir().resolve() or not target.exists():
            raise ApiError("没有这个模板", 404)
        target.unlink()
        return {"ok": True}
    # ── AI 辅助：档案配置 / 模型列表 / 连通测试 / 生成草稿 / 润色 / 图生模板 ──
    if path.startswith("/api/ai"):
        if not AI_LOCAL:
            raise ApiError("AI 接口只在默认监听 127.0.0.1 时开放（局域网模式下已关闭）", 403)
        store = ai_mod.load_store(STORE.root)

        if path == "/api/ai/config" and method == "GET":
            return ai_config_payload(store)
        if path == "/api/ai/config" and method == "PUT":
            return ai_config_payload(ai_mod.save_store(STORE.root, body))
        if path == "/api/ai/models" and method == "POST":
            # 两种用法：按已有档案拉（profile=id），或配置弹窗里用未保存的地址/key 现场拉
            pid = str(body.get("profile") or "").strip()
            base_url = str(body.get("baseUrl") or "").strip()
            if base_url:
                key = str(body.get("key") or "").strip()
                if not key and pid:
                    prof = next((p for p in store["profiles"] if p["id"] == pid), None)
                    key = prof["key"] if prof else ""
                if not key:
                    raise ApiError("这个地址还没存过 key，先填上再拉取模型列表", 400)
                cfg = {"baseUrl": base_url, "model": "", "key": key, "caps": []}
            else:
                cfg, _prof = ai_mod.resolve_profile(store, pid)
            return {"models": ai_mod.list_models(cfg)}
        if path == "/api/ai/test" and method == "POST":
            # 两种用法：按档案测（profile=id），或配置弹窗里用未保存的表单值现场测
            base_url = str(body.get("baseUrl") or "").strip()
            if base_url:
                pid = str(body.get("profile") or "").strip()
                key = str(body.get("key") or "").strip()
                if not key and pid:
                    prof = next((p for p in store["profiles"] if p["id"] == pid), None)
                    key = prof["key"] if prof else ""
                model = str(body.get("model") or "").strip()
                if not key:
                    raise ApiError("这个地址还没存过 key，先填上再测试", 400)
                if not model:
                    raise ApiError("先填模型名再测试", 400)
                cfg = {"baseUrl": base_url, "model": model, "key": key, "caps": []}
            else:
                cfg, _prof = ai_mod.resolve_profile(store, body.get("profile"))
            reply = ai_mod.chat(cfg, [{"role": "user", "content": "收到请只回复两个字：正常"}],
                                timeout=ai_mod.TEST_TIMEOUT)
            return {"ok": True, "reply": reply[:60]}
        if path == "/api/ai/draft" and method == "POST":
            cfg, prof = ai_mod.resolve_profile(store, body.get("profile"), "draft")
            ai_mod.note_last_used(STORE.root, "draft", prof["id"])
            return ai_draft_route(cfg, body)
        if path == "/api/ai/polish" and method == "POST":
            cfg, prof = ai_mod.resolve_profile(store, body.get("profile"), "polish")
            ai_mod.note_last_used(STORE.root, "polish", prof["id"])
            text = str(body.get("text") or "").strip()
            if not text:
                raise ApiError("先写点内容再润色")
            kind = body.get("kind") if body.get("kind") in ("summary", "item") else "item"
            caption = ai_mod.polish_caption(cfg, kind, text, str(body.get("context") or "")[:600])
            return {"caption": caption}
        if path == "/api/ai/polish-stream" and method == "POST":
            cfg, prof = ai_mod.resolve_profile(store, body.get("profile"), "polish")
            ai_mod.note_last_used(STORE.root, "polish", prof["id"])
            return ai_polish_stream_route(cfg, body)
        if path == "/api/ai/draft-stream" and method == "POST":
            cfg, prof = ai_mod.resolve_profile(store, body.get("profile"), "draft")
            ai_mod.note_last_used(STORE.root, "draft", prof["id"])
            return ai_draft_stream_route(cfg, body)
        if path == "/api/ai/image-template" and method == "POST":
            cfg, prof = ai_mod.resolve_profile(store, body.get("profile"), "imageTemplate")
            ai_mod.note_last_used(STORE.root, "imageTemplate", prof["id"])
            return ai_image_template_route(cfg, body)
        if path == "/api/ai/image-draft" and method == "POST":
            cfg, prof = ai_mod.resolve_profile(store, body.get("profile"), "imageTemplate")
            ai_mod.note_last_used(STORE.root, "imageTemplate", prof["id"])
            return ai_image_draft_route(cfg, body)
        if path == "/api/ai/image-draft-stream" and method == "POST":
            cfg, prof = ai_mod.resolve_profile(store, body.get("profile"), "imageTemplate")
            ai_mod.note_last_used(STORE.root, "imageTemplate", prof["id"])
            return ai_image_draft_stream_route(cfg, body)
        if path == "/api/ai/image-template-stream" and method == "POST":
            cfg, prof = ai_mod.resolve_profile(store, body.get("profile"), "imageTemplate")
            ai_mod.note_last_used(STORE.root, "imageTemplate", prof["id"])
            return ai_image_template_stream_route(cfg, body)

    match = re.fullmatch(r"/api/layouts/(\d+)", path)
    if match:
        layout_id = int(match.group(1))
        if method == "GET":
            record = STORE.get(layout_id)
            if not record:
                raise ApiError("这份草稿不存在", 404)
            return {"layout": public_layout(record)}
        if method == "PUT":
            record = STORE.get(layout_id)
            if not record:
                raise ApiError("这份草稿不存在", 404)
            doc = None
            warnings = []
            if body.get("doc") is not None:
                normalized, warnings = spec.normalize_doc(body["doc"], body.get("width"),
                                                          body.get("height"))
                normalized = spec.merge_notes(normalized, body.get("notes") or {})
                doc, notes = spec.split_notes(normalized)
            else:
                notes = None
            name = clean_name(body["name"]) if body.get("name") is not None else None
            updated, error = STORE.update(
                layout_id, doc=doc, notes=notes, name=name,
                rev=body.get("rev"), force=bool(body.get("force")),
            )
            if error == "conflict":
                raise ApiError("这份草稿在别处被改过", 409, current_rev=record["rev"])
            if error == "not_found":
                raise ApiError("这份草稿不存在", 404)
            return {"layout": public_layout(updated), "warnings": warnings}
        if method == "DELETE":
            if not STORE.delete(layout_id):
                raise ApiError("这份草稿不存在", 404)
            return {"ok": True}

    match = re.fullmatch(r"/api/layouts/(\d+)/duplicate", path)
    if match and method == "POST":
        record = STORE.duplicate(int(match.group(1)))
        if not record:
            raise ApiError("这份草稿不存在", 404)
        return {"layout": public_layout(record)}

    match = re.fullmatch(r"/api/layouts/(\d+)/image", path)
    if match:
        layout_id = int(match.group(1))
        record = STORE.get(layout_id)
        if not record:
            raise ApiError("这份草稿不存在", 404)
        if method == "POST":
            raw, ext = parse_data_url(body.get("data_url"))
            filename = f"{layout_id}-{int(time.time() * 1000)}{ext}"
            target = Path(STORE.upload_dir) / filename
            target.write_bytes(raw)
            STORE.set_image(layout_id, filename, clean_name(body.get("name"), "底图"))
            return {"ok": True, "image": True, "image_name": body.get("name") or ""}
        if method == "DELETE":
            STORE.clear_image(layout_id)
            return {"ok": True, "image": False}
        if method == "GET":
            image_path = STORE.image_path(layout_id)
            if not image_path:
                raise ApiError("没有底图", 404)
            return {"__file__": image_path}

    raise ApiError(f"没有这个接口：{method} {path}", 404)


# ── HTTP ──────────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = f"MossLayoutStudio/{__version__}"
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        started = time.monotonic()
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        status = 200
        error_text = ""
        tb = ""
        body = {}
        try:
            if path.startswith("/api"):
                body = self.read_body() if method in ("POST", "PUT", "PATCH") else {}
                result = route(method, path, body, parsed.query)
                if isinstance(result, dict) and "__file__" in result:
                    self.send_file(result["__file__"], cache="private, max-age=60")
                elif isinstance(result, dict) and "__stream__" in result:
                    stream_error = self.send_stream(result["__stream__"])
                    if stream_error:
                        status = 500
                        error_text = stream_error
                else:
                    self.send_json(result)
            elif method == "GET":
                self.serve_static(path)
                return  # 静态资源不记日志
            else:
                raise ApiError("不支持的请求", 405)
        except ApiError as error:
            status = error.status
            error_text = error.message
            self.send_json({"error": error.message, **error.extra}, error.status)
        except ai_mod.AiError as error:
            status = error.status
            error_text = error.message
            self.send_json({"error": error.message}, error.status)
        except BrokenPipeError:
            return  # 客户端提前断开，没有可记的响应
        except Exception as error:  # noqa: BLE001
            status = 500
            error_text = str(error)
            tb = traceback.format_exc()
            traceback.print_exc()
            self.send_json({"error": f"服务器内部错误：{error}"}, 500)
        self._log_api(method, path, status, started, body, error_text, tb)

    def _log_api(self, method, path, status, started, body, error_text, tb=""):
        """把一次 API 请求写进诊断日志；日志接口自身和健康检查不记。"""
        if path == "/api/logs" or path == "/api/health":
            return
        duration = int((time.monotonic() - started) * 1000)
        level = "error" if status >= 400 or error_text else "info"
        detail = error_text + (f"\n{tb}" if tb else "")
        ctx = {"ver": __version__}
        if path.startswith("/api/ai/") and isinstance(body, dict):
            # 业务上下文：输入摘要 + 用的哪个模型（不含全文和图片）
            for key in ("idea", "requirement", "text", "kind", "profile", "thinking"):
                if body.get(key) not in (None, ""):
                    ctx[key] = str(body[key])[:50]
            if body.get("data_url"):
                ctx["image_bytes"] = len(str(body["data_url"]))
        try:
            STORE.log(level=level, source="server", kind="api",
                      summary=f"{method} {path} → {status}", detail=detail,
                      duration_ms=duration, ctx=ctx)
        except Exception:  # noqa: BLE001
            pass  # 日志写失败不影响主请求

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError("请求体太大", 413)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError("请求体不是合法 JSON")
        if not isinstance(body, dict):
            raise ApiError("请求体必须是 JSON 对象")
        return body

    def send_json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def send_stream(self, items):
        """NDJSON 流式响应：逐行写 JSON 事件并立即冲刷，写完关闭连接。
        返回流里的错误消息（t==='error' 事件），供日志记录；正常结束返回空串。"""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        error_text = ""
        try:
            for item in items:
                if isinstance(item, dict) and item.get("t") == "error":
                    error_text = str(item.get("message") or "流式任务失败")
                self.wfile.write((json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        return error_text

    def send_file(self, file_path, cache="no-cache"):
        path = Path(file_path)
        if not path.exists():
            raise ApiError("文件不存在", 404)
        raw = path.read_bytes()
        mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def serve_static(self, path):
        relative = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (WEB_DIR / relative).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            raise ApiError("路径不合法", 403)
        if target.is_dir():
            target = target / "index.html"
        if not target.exists() or not target.is_file():
            if "." not in relative:
                target = WEB_DIR / "index.html"
            else:
                raise ApiError("找不到文件", 404)
        self.send_file(target, cache="no-cache")

    def log_message(self, fmt, *args):
        _note("  %s %s\n" % (self.command, self.path))


# ── 启动 ──────────────────────────────────────────────────────────────────

class StudioServer(ThreadingHTTPServer):
    """Windows 的 SO_REUSEADDR 允许两个进程绑同一个端口（互相抢连接），
    所以 Windows 上改成独占绑定：端口被占就让 bind 报错，主流程顺延到下一个。"""

    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()


def bind_server(host, port, attempts=20):
    """绑定端口；port=0 时由系统分配（桌面版就用这个）。"""
    for offset in range(max(1, attempts)):
        candidate = port + offset
        try:
            server = StudioServer((host, candidate), Handler)
            return server, server.server_address[1]
        except OSError as error:
            busy = getattr(error, "winerror", None) == 10048 or error.errno in (
                errno.EADDRINUSE, 10048,
            )
            if not busy:
                raise
            _note("  端口 %d 被占用，换一个\n" % candidate)
    raise SystemExit("端口 %d–%d 都被占用了，用 --port 指定别的端口" % (port, port + attempts - 1))


def create_app(data_dir, host="127.0.0.1", port=0, attempts=20):
    """建好 store 并绑定端口，返回 (server, 实际端口)。CLI 和桌面版共用。"""
    global STORE, AI_LOCAL
    AI_LOCAL = host in ("127.0.0.1", "localhost", "::1")
    try:
        STORE = Store(data_dir)
    except Exception as error:  # noqa: BLE001 - 数据目录问题要给人话
        message = "数据目录用不了：%s\n  %s" % (Path(data_dir), error)
        if is_network_path(data_dir):
            message += ("\n  这个路径在网络共享上，SQLite 加锁不可靠；"
                        "\n  换成本地目录再试，例如 --data C:\\MossData")
        raise RuntimeError(message) from error
    return bind_server(host, port, attempts)


def _note(text):
    """控制台被关掉（GUI 版）时写日志可能没人接手，能写就写。"""
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(text)
        stream.flush()
    except (OSError, ValueError):
        pass


def running_instance(host, port):
    """这个端口上是不是已经有一个本程序在跑？双击第二次时直接开它的页面。"""
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    url = "http://%s:%d/api/health" % (probe_host, port)
    try:
        with urllib.request.urlopen(url, timeout=0.8) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return bool(payload.get("ok")) and "MossLayoutStudio" in response.headers.get("Server", "")
    except Exception:  # noqa: BLE001 - 连不上就是没有实例
        return False


def open_browser_later(url, delay=0.7):
    timer = threading.Timer(delay, lambda: webbrowser.open(url))
    timer.daemon = True
    timer.start()


def main(argv=None):
    global STORE
    parser = argparse.ArgumentParser(
        prog="MOSS Layout Studio",
        description="MOSS Layout Studio 服务（零第三方依赖，双击 exe 也能直接跑）",
    )
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"),
                        help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8480")),
                        help="监听端口，默认 8480；被占用会自动往后顺延")
    parser.add_argument("--data", default=None,
                        help="数据目录，默认 exe 同级 data/（不可写时用 %%LOCALAPPDATA%%）")
    parser.add_argument("--open", dest="open_browser", action="store_true", default=None,
                        help="启动后自动打开浏览器（打包版默认开启）")
    parser.add_argument("--no-open", dest="open_browser", action="store_false",
                        help="启动后不打开浏览器")
    parser.add_argument("--force", action="store_true",
                        help="端口上已有实例时也照样再起一个")
    parser.add_argument("--version", action="version", version="MOSS Layout Studio %s" % __version__)
    args = parser.parse_args(argv)

    data_dir = args.data or os.environ.get("MOSS_DATA_DIR") or str(default_data_dir())
    should_open = FROZEN if args.open_browser is None else args.open_browser

    if not args.force and running_instance(args.host, args.port):
        probe_host = "127.0.0.1" if args.host in ("0.0.0.0", "::", "") else args.host
        url = "http://%s:%d/" % (probe_host, args.port)
        print()
        print("  已经有一个实例在跑了  %s" % url)
        print("  直接用它；要再起一个加 --force")
        print()
        if should_open:
            webbrowser.open(url)
        return

    server, port = create_app(data_dir, args.host, args.port)
    shown = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = "http://%s:%d/" % (shown, port)

    print()
    print("  MOSS Layout Studio  v%s" % __version__)
    print("  →  %s" % url)
    print("  数据  %s" % Path(data_dir).resolve())
    print("  退出  Ctrl+C%s" % ("，或直接关掉这个窗口" if FROZEN else ""))
    print()
    sys.stdout.flush()

    if should_open:
        open_browser_later(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  已停止")
    finally:
        server.server_close()


def use_utf8_when_piped():
    """输出被重定向时（日志、管道）统一成 UTF-8，别让中文变成 cp936 乱码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is None or stream.isatty():
                continue
            if (stream.encoding or "").lower().replace("-", "") != "utf8":
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def run():
    """打包入口：出错时别让控制台一闪而过。"""
    use_utf8_when_piped()
    try:
        main()
    except SystemExit:
        raise
    except Exception as error:  # noqa: BLE001
        traceback.print_exc()
        sys.stderr.write("\n  启动失败：%s\n" % error)
        if FROZEN and sys.stdin and sys.stdin.isatty():
            try:
                input("  按回车退出…")
            except (EOFError, KeyboardInterrupt):
                pass
        raise SystemExit(1)


if __name__ == "__main__":
    run()

