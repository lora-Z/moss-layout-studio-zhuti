# -*- coding: utf-8 -*-
"""moss.ai 多档案配置与请求构造的单元测试（只用标准库 unittest）。"""

from __future__ import annotations

import json
import tempfile
import unittest

from moss import ai


def make_profile(pid, **extra):
    base = {"id": pid, "name": pid, "preset": "custom",
            "baseUrl": "https://api.example.com/v1", "model": "m-" + pid,
            "models": [{"name": "m-" + pid, "caps": []}],
            "key": "sk-" + pid}
    base.update(extra)
    return base


class ConfigMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        with open(ai.config_path(self.dir), "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)

    def test_v1_config_migrates_to_one_profile(self):
        self.write({"preset": "deepseek", "baseUrl": "https://api.deepseek.com",
                    "model": "deepseek-chat", "key": "sk-old"})
        store = ai.load_store(self.dir)
        self.assertEqual(len(store["profiles"]), 1)
        prof = store["profiles"][0]
        self.assertEqual(prof["key"], "sk-old")
        self.assertEqual(prof["model"], "deepseek-chat")
        self.assertEqual(prof["models"], [{"name": "deepseek-chat", "caps": []}])
        for feature in ai.FEATURES:
            self.assertEqual(store["assign"].get(feature), prof["id"])

    def test_empty_file_gives_empty_store(self):
        store = ai.load_store(self.dir)
        self.assertEqual(store["profiles"], [])
        self.assertEqual(store["assign"], {})

    def test_single_model_migrates_to_models_set(self):
        # 旧档案只有 model → 迁移成 models=[model]
        self.write({"version": 2, "profiles": [make_profile("a")], "assign": {}, "lastUsed": {}})
        store = ai.load_store(self.dir)
        self.assertEqual(store["profiles"][0]["models"], [{"name": "m-a", "caps": []}])

    def test_models_set_dedup_and_default_kept(self):
        # 去重；默认模型不在集合里时补进集合首位
        prof = make_profile("a", models=[{"name": "m-a"}, {"name": "m-a"}, {"name": "b2"}], model="zzz")
        self.write({"version": 2, "profiles": [prof], "assign": {}, "lastUsed": {}})
        store = ai.load_store(self.dir)
        self.assertEqual(store["profiles"][0]["models"],
                         [{"name": "zzz", "caps": []}, {"name": "m-a", "caps": []}, {"name": "b2", "caps": []}])

    def test_string_models_inherit_legacy_profile_caps(self):
        # 旧格式纯模型名迁移时继承档案级能力标注（平滑过渡，之后逐个修正）
        prof = make_profile("a", models=["deepseek-reasoner"], model="deepseek-reasoner", caps=["reasoning"])
        self.write({"version": 2, "profiles": [prof], "assign": {}, "lastUsed": {}})
        store = ai.load_store(self.dir)
        self.assertEqual(store["profiles"][0]["models"],
                         [{"name": "deepseek-reasoner", "caps": ["reasoning"]}])

    def test_per_model_caps_stored(self):
        # 新格式：每个模型自带能力标注，读写不丢
        prof = make_profile("a", model="deepseek-chat", models=[
            {"name": "deepseek-chat", "caps": []},
            {"name": "deepseek-reasoner", "caps": ["reasoning"]},
            {"name": "glm-4v", "caps": ["vision"]},
        ])
        self.write({"version": 2, "profiles": [prof], "assign": {}, "lastUsed": {}})
        store = ai.load_store(self.dir)
        saved = ai.save_store(self.dir, {"profiles": [
            make_profile("a", model="deepseek-chat", models=store["profiles"][0]["models"]),
        ]})
        self.assertEqual(saved["profiles"][0]["models"][2]["caps"], ["vision"])

    def test_fetched_pool_sanitized(self):
        # 拉取待选池：只留字符串、去空去重；非字符串一律丢弃；缺字段默认空
        prof = make_profile("a", fetched=["  glm-4  ", "", "glm-4", 123, None, ["x"], "b"])
        self.write({"version": 2, "profiles": [prof], "assign": {}, "lastUsed": {}})
        store = ai.load_store(self.dir)
        self.assertEqual(store["profiles"][0]["fetched"], ["glm-4", "b"])
        self.write({"version": 2, "profiles": [make_profile("a")], "assign": {}, "lastUsed": {}})
        store = ai.load_store(self.dir)
        self.assertEqual(store["profiles"][0]["fetched"], [])

    def test_fetched_survives_save_roundtrip(self):
        # 保存后待选池原样读回（重开弹窗不用重新拉取）
        saved = ai.save_store(self.dir, {"profiles": [make_profile("a", fetched=["m-a", "extra"])], "assign": {}, "lastUsed": {}})
        self.assertEqual(saved["profiles"][0]["fetched"], ["m-a", "extra"])
        self.assertEqual(ai.load_store(self.dir)["profiles"][0]["fetched"], ["m-a", "extra"])

    def test_assign_dangling_refs_dropped(self):
        self.write({"version": 2, "profiles": [make_profile("a")],
                    "assign": {"draft": "gone", "polish": "a"}, "lastUsed": {"draft": "gone"}})
        store = ai.load_store(self.dir)
        self.assertNotIn("draft", store["assign"])
        self.assertEqual(store["assign"]["polish"], "a")
        self.assertNotIn("draft", store["lastUsed"])

    def test_note_last_used(self):
        self.write({"version": 2, "profiles": [make_profile("a"), make_profile("b")],
                    "assign": {}, "lastUsed": {}})
        ai.note_last_used(self.dir, "draft", "b")
        self.assertEqual(ai.load_store(self.dir)["lastUsed"]["draft"], "b")
        ai.note_last_used(self.dir, "draft", "nope")
        self.assertEqual(ai.load_store(self.dir)["lastUsed"]["draft"], "b")
        ai.note_last_used(self.dir, "bad_feature", "a")
        self.assertEqual(ai.load_store(self.dir)["lastUsed"]["draft"], "b")


class ResolveProfileTests(unittest.TestCase):
    def setUp(self):
        self.store = {
            "version": 2,
            "profiles": [
                make_profile("plain", models=[{"name": "m-plain", "caps": []}]),
                make_profile("vision", models=[{"name": "vision-model", "caps": ["vision"]}],
                             baseUrl="", key=""),
                make_profile("r1", models=[
                    {"name": "deepseek-reasoner", "caps": ["reasoning"]},
                    {"name": "deepseek-chat", "caps": []},
                ], model="deepseek-reasoner"),
            ],
            "assign": {"draft": "r1:deepseek-reasoner", "polish": "plain", "imageTemplate": "vision"},
            "lastUsed": {},
        }

    def test_explicit_profile_wins(self):
        cfg, prof = ai.resolve_profile(self.store, "plain", "draft")
        self.assertEqual(prof["id"], "plain")
        self.assertEqual(cfg["caps"], [])

    def test_profile_with_model_override(self):
        # 「档案id:模型名」显式指定 → 模型名覆盖档案默认
        cfg, prof = ai.resolve_profile(self.store, "plain:another-model", "draft")
        self.assertEqual(prof["id"], "plain")
        self.assertEqual(cfg["model"], "another-model")

    def test_assign_with_model_resolved(self):
        # 功能绑定带模型名（draft=r1:deepseek-reasoner）→ 用绑定的模型
        cfg, prof = ai.resolve_profile(self.store, None, "draft")
        self.assertEqual(prof["id"], "r1")
        self.assertEqual(cfg["model"], "deepseek-reasoner")

    def test_caps_follow_the_model_not_the_profile(self):
        # 能力标注跟模型走：同一档案里推理模型带 reasoning，普通模型没有
        cfg, _prof = ai.resolve_profile(self.store, None, "draft")  # r1:deepseek-reasoner
        self.assertEqual(cfg["caps"], ["reasoning"])
        cfg, _prof = ai.resolve_profile(self.store, "r1:deepseek-chat", "draft")
        self.assertEqual(cfg["caps"], [])
        # 未登记的模型 → caps 为空（宽松放行，不发温度等特判不生效）
        cfg, _prof = ai.resolve_profile(self.store, "r1:brand-new-model", "draft")
        self.assertEqual(cfg["caps"], [])
        self.assertEqual(cfg["model"], "brand-new-model")

    def test_feature_assign_used_when_no_explicit(self):
        _cfg, prof = ai.resolve_profile(self.store, None, "draft")
        self.assertEqual(prof["id"], "r1")
        _cfg, prof = ai.resolve_profile(self.store, "", "polish")
        self.assertEqual(prof["id"], "plain")

    def test_incomplete_bound_profile_names_it(self):
        # 绑定的档案存在但没配全：点名报错让用户去补全，而不是静默换一个不对口的模型
        with self.assertRaises(ai.AiError) as ctx:
            ai.resolve_profile(self.store, None, "imageTemplate")
        self.assertIn("vision", ctx.exception.message)
        self.assertEqual(ctx.exception.status, 400)

    def test_unknown_explicit_id_falls_back_to_assign(self):
        _cfg, prof = ai.resolve_profile(self.store, "ghost", "draft")
        self.assertEqual(prof["id"], "r1")

    def test_no_usable_profile_raises_400(self):
        store = dict(self.store, profiles=[self.store["profiles"][1]])
        with self.assertRaises(ai.AiError) as ctx:
            ai.resolve_profile(store, None, "draft")
        self.assertEqual(ctx.exception.status, 400)

    def test_explicit_incomplete_profile_names_it(self):
        with self.assertRaises(ai.AiError) as ctx:
            ai.resolve_profile(self.store, "vision")
        self.assertIn("vision", ctx.exception.message)
        self.assertEqual(ctx.exception.status, 400)


class PayloadAndJsonTests(unittest.TestCase):
    def test_reasoning_profile_omits_temperature(self):
        cfg = {"baseUrl": "x", "model": "m", "key": "k", "caps": ["reasoning"]}
        payload = ai._build_payload(cfg, [{"role": "user", "content": "hi"}], 0.8)
        self.assertNotIn("temperature", payload)
        self.assertTrue(payload["stream"] is False)

    def test_plain_profile_sends_temperature(self):
        cfg = {"baseUrl": "x", "model": "m", "key": "k", "caps": []}
        payload = ai._build_payload(cfg, [], 0.8)
        self.assertEqual(payload["temperature"], 0.8)

    def test_fast_payload_disables_thinking(self):
        cfg = {"baseUrl": "x", "model": "m", "key": "k", "caps": []}
        payload = ai._build_payload(cfg, [], 0.5, fast=True)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        plain = ai._build_payload(cfg, [], 0.5)
        self.assertNotIn("thinking", plain)

    def test_thinking_cap_overrides_fast(self):
        # 配置里给模型标了「思考」，即便走快车道也尊重标注保留思考
        cfg = {"baseUrl": "x", "model": "m", "key": "k", "caps": ["thinking"]}
        payload = ai._build_payload(cfg, [], 0.5, fast=True)
        self.assertNotIn("thinking", payload)


    def test_extract_json_strips_think_block(self):
        text = '<think>让我想想…先列 bbox…</think>\n```json\n{"a": 1}\n```'
        self.assertEqual(ai.extract_json(text), {"a": 1})

    def test_extract_json_plain(self):
        self.assertEqual(ai.extract_json('{"b": [1,2]}'), {"b": [1, 2]})

    def test_extract_json_invalid_raises(self):
        with self.assertRaises(ai.AiError):
            ai.extract_json("完全不是 JSON")


class DraftFromImageTests(unittest.TestCase):
    """图生画布：消息里要带上图片和要求文本。"""

    def setUp(self):
        self.captured = {}
        self.orig_chat = ai.chat

        def fake_chat(cfg, messages, timeout=30, temperature=0.7, fast=False):
            self.captured["messages"] = messages
            self.captured["temperature"] = temperature
            self.captured["fast"] = fast
            return '{"name": "t"}'

        ai.chat = fake_chat

    def tearDown(self):
        ai.chat = self.orig_chat

    def test_draft_from_image_sends_vision_message(self):
        data = ai.draft_from_image({"baseUrl": "x", "model": "m", "key": "k", "caps": ["vision"]},
                                   "data:image/jpeg;base64,xxxx", "左边放大", "{}")
        self.assertEqual(data, {"name": "t"})
        self.assertTrue(self.captured["fast"])  # 结构化视觉任务要关思考提速
        user_msg = self.captured["messages"][1]
        content = user_msg["content"]
        self.assertIsInstance(content, list)
        self.assertIn("左边放大", content[0]["text"])
        self.assertIn("data:image/jpeg;base64,xxxx", content[1]["image_url"]["url"])

    def test_draft_from_image_without_requirement(self):
        ai.draft_from_image({"baseUrl": "x", "model": "m", "key": "k", "caps": []},
                            "data:image/jpeg;base64,xxxx", "", "{}")
        self.assertNotIn("调整要求", self.captured["messages"][1]["content"][0]["text"])


class VisionStreamTests(unittest.TestCase):
    """图生画布 / 图生模板的流式变体：进度事件透传，最终 return JSON dict。"""

    def setUp(self):
        self.orig = ai.chat_stream
        self.captured = {}

        def fake_stream(cfg, messages, timeout=30, temperature=0.7, fast=False):
            self.captured = {"messages": messages, "fast": fast}
            yield {"t": "chars", "n": 3}
            yield {"t": "chars", "n": 7}
            return '{"name": "s"}'

        ai.chat_stream = fake_stream

    def tearDown(self):
        ai.chat_stream = self.orig

    @staticmethod
    def _drain(gen):
        events = []
        while True:
            try:
                events.append(next(gen))
            except StopIteration as stop:
                return events, stop.value

    def test_draft_from_image_stream(self):
        cfg = {"baseUrl": "x", "model": "m", "key": "k", "caps": ["vision"]}
        events, result = self._drain(ai.draft_from_image_stream(cfg, "data:image/jpeg;base64,aa", "放大", "{}"))
        self.assertEqual(events, [{"t": "chars", "n": 3}, {"t": "chars", "n": 7}])
        self.assertEqual(result, {"name": "s"})

    def test_template_from_image_stream_fast(self):
        cfg = {"baseUrl": "x", "model": "m", "key": "k", "caps": []}
        events, result = self._drain(ai.template_from_image_stream(cfg, "data:image/jpeg;base64,aa", "{}"))
        self.assertEqual(result, {"name": "s"})
        self.assertTrue(self.captured["fast"])  # 默认关思考提速


    def test_template_from_image_stream(self):
        cfg = {"baseUrl": "x", "model": "m", "key": "k", "caps": []}
        events, result = self._drain(ai.template_from_image_stream(cfg, "data:image/jpeg;base64,aa", "{}"))
        self.assertEqual(len(events), 2)
        self.assertEqual(result, {"name": "s"})


class EndpointTests(unittest.TestCase):
    def test_chat_endpoint(self):
        self.assertEqual(ai._endpoint("https://api.x.com/v1"), "https://api.x.com/v1/chat/completions")
        self.assertEqual(ai._endpoint("https://api.x.com/v1/"), "https://api.x.com/v1/chat/completions")
        self.assertEqual(ai._endpoint("https://api.x.com/chat/completions"),
                         "https://api.x.com/chat/completions")

    def test_models_endpoint(self):
        self.assertEqual(ai._models_endpoint("https://api.x.com/v1"), "https://api.x.com/v1/models")
        self.assertEqual(ai._models_endpoint("https://api.x.com/v1/chat/completions"),
                         "https://api.x.com/v1/models")
        self.assertEqual(ai._models_endpoint("https://api.x.com/"), "https://api.x.com/models")

    def test_mask_key(self):
        self.assertEqual(ai.mask_key(""), "")
        self.assertEqual(ai.mask_key("short"), "sh****")
        self.assertEqual(ai.mask_key("sk-1234567890abcd"), "sk-1****abcd")


class SaveNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def test_thinking_cap_persists_roundtrip(self):
        # 思考标注跟模型走，存取不丢
        prof = {"id": "a", "name": "a", "preset": "custom", "baseUrl": "https://x/v1",
                "model": "glm-4.6v", "models": [{"name": "glm-4.6v", "caps": ["vision", "thinking"]}], "key": "sk-a"}
        saved = ai.save_store(self.dir, {"profiles": [prof], "assign": {}, "lastUsed": {}})
        self.assertEqual(saved["profiles"][0]["models"][0]["caps"], ["vision", "thinking"])
        self.assertEqual(ai.load_store(self.dir)["profiles"][0]["models"][0]["caps"], ["vision", "thinking"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_duplicate_and_blank_ids_get_generated(self):
        saved = ai.save_store(self.dir, {"profiles": [
            {"id": "dup", **make_profile("dup")},
            {"id": "dup", **make_profile("dup2")},
            {"id": "", "name": "x", "baseUrl": "https://x.com/v1", "model": "m", "key": "k"},
        ]})
        ids = [p["id"] for p in saved["profiles"]]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 3)
        self.assertTrue(ids[2].startswith("p"))

    def test_empty_profiles_list_clears(self):
        ai.save_store(self.dir, {"profiles": [make_profile("a")]})
        saved = ai.save_store(self.dir, {"profiles": []})
        self.assertEqual(saved["profiles"], [])
        self.assertEqual(saved["assign"], {})


if __name__ == "__main__":
    unittest.main()
