"""元数据固定译名表的回归测试。

背景（真实需求）：
  同一作者（はやみねかおる）在不同书里被译成
  はやみねかおる / ハヤミネカオル / 早見音薰 / 早見音羽 / 早苗香，
  版权页的 ©KAORU HAYAMINE 表明正确译名是「勇岭薰」。

为什么不用全局术语表：
  全局表 5400+ 条，整表注入每次请求会抬高数万 token，
  还会把其他作者的术语串进本书。固定译名只需几条，
  因此用一张独立的小表，只在需要时合并。

关键风险点：
  `translate_batch(extra_glossary=...)` 会临时替换 `self.glossary`，
  必须在**所有退出路径**（含异常）还原，否则本次的额外术语
  会泄漏到后续所有调用。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import metadata_glossary as mg


# --- 读写与规范化 ---------------------------------------------------------


def test_load_missing_file_returns_empty(tmp_path):
    assert mg.load_metadata_glossary(tmp_path / "nope.json") == {}


def test_load_corrupt_file_returns_empty(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{ not json", encoding="utf-8")
    assert mg.load_metadata_glossary(p) == {}


def test_normalize_drops_invalid_entries():
    payload = {
        "Person": [
            {"original": "はやみねかおる", "translation": "勇岭薰"},
            {"original": "", "translation": "空"},          # 缺原文
            {"original": "同", "translation": "同"},        # 原文=译文
            {"original": "only"},                          # 缺译文
            "not a dict",                                  # 非字典
        ],
        "Org": [{"original": "講談社", "translation": "讲谈社", "policy": "force"}],
    }
    out = mg.normalize_metadata_glossary(payload)
    assert [e["original"] for e in out["Person"]] == ["はやみねかおる"]
    assert out["Org"][0]["translation"] == "讲谈社"


def test_normalize_handles_non_dict():
    assert mg.normalize_metadata_glossary(None) == {}
    assert mg.normalize_metadata_glossary([1, 2]) == {}


def test_save_roundtrip(tmp_path):
    p = tmp_path / "meta.json"
    payload = {"Person": [{"original": "はやみねかおる", "translation": "勇岭薰"}]}
    mg.save_metadata_glossary(payload, path=p, backup=False)

    loaded = mg.load_metadata_glossary(p)
    assert loaded["Person"][0]["translation"] == "勇岭薰"


def test_save_creates_backup(tmp_path):
    p = tmp_path / "meta.json"
    p.write_text(json.dumps({"Person": []}, ensure_ascii=False), encoding="utf-8")
    mg.save_metadata_glossary(
        {"Person": [{"original": "A", "translation": "甲"}]}, path=p, backup=True
    )
    backups = list(tmp_path.glob("*.before-metadata-edit"))
    assert backups, "未创建备份"


def test_save_preserves_existing_entries(tmp_path):
    """已存在的条目不能被一次保存清空。"""
    p = tmp_path / "meta.json"
    mg.save_metadata_glossary(
        {"Person": [{"original": "A", "translation": "甲"}]}, path=p, backup=False
    )
    loaded = mg.load_metadata_glossary(p)
    assert loaded["Person"][0]["original"] == "A"


# --- 指纹 ---------------------------------------------------------------


def test_fingerprint_differs_when_content_differs():
    a = {"Person": [{"original": "A", "translation": "甲"}]}
    b = {"Person": [{"original": "A", "translation": "乙"}]}
    assert mg.metadata_glossary_fingerprint(a) != mg.metadata_glossary_fingerprint(b)


def test_fingerprint_stable_regardless_of_order():
    a = {"Person": [{"original": "A", "translation": "甲"}, {"original": "B", "translation": "乙"}]}
    b = {"Person": [{"original": "B", "translation": "乙"}, {"original": "A", "translation": "甲"}]}
    assert mg.metadata_glossary_fingerprint(a) == mg.metadata_glossary_fingerprint(b)


def test_fingerprint_empty_is_blank():
    assert mg.metadata_glossary_fingerprint({}) == ""
    assert mg.metadata_glossary_fingerprint(None) == ""


# --- 合并 ---------------------------------------------------------------


def test_merge_appends_without_overwriting():
    base = {"Person": [{"original": "既存", "translation": "既有"}]}
    extra = {"Person": [{"original": "新规", "translation": "新译"}]}
    merged = mg.merge_glossary_with_extra(base, extra)
    originals = [e["original"] for e in merged["Person"]]
    assert originals == ["既存", "新规"]


def test_merge_deduplicates_same_pair():
    base = {"Person": [{"original": "A", "translation": "甲"}]}
    extra = {"Person": [{"original": "A", "translation": "甲"}]}
    merged = mg.merge_glossary_with_extra(base, extra)
    assert len(merged["Person"]) == 1


def test_merge_extra_overrides_same_original():
    """同原文时 extra（固定表）必须覆盖 base 的译法。

    真实故障（2026-12-15《吹笛人与成功补习班的秘密》）：
      书级 profile 有 `レーチ -> 小丽`（policy 空），
      固定表有 `レーチ -> 蕾琪`（policy=force）。
      旧实现「只追加」，两条矛盾术语同时进提示词，模型无所适从，
      最终混用「丽奇 133 / 蕾琪 29 / 雷奇 19 / レーチ 8」四种写法。

    固定译名表的意义就是「必须用这个译法」，所以它必须赢。
    """
    base = {"Person": [{"original": "レーチ", "translation": "小丽", "policy": None}]}
    extra = {"Person": [{"original": "レーチ", "translation": "蕾琪", "policy": "force"}]}
    merged = mg.merge_glossary_with_extra(base, extra)
    assert len(merged["Person"]) == 1, "同原文应只保留一条"
    assert merged["Person"][0]["translation"] == "蕾琪", "固定表应覆盖书级 profile"


def test_merge_override_keeps_base_only_originals():
    """覆盖只针对同原文条目，base 独有条目仍保留。"""
    base = {"Person": [{"original": "甲", "translation": "甲译"},
                       {"original": "乙", "translation": "乙译"}]}
    extra = {"Person": [{"original": "甲", "translation": "甲新译"}]}
    merged = mg.merge_glossary_with_extra(base, extra)
    originals = {e["original"] for e in merged["Person"]}
    assert originals == {"甲", "乙"}
    assert next(e for e in merged["Person"] if e["original"] == "甲")["translation"] == "甲新译"


def test_merge_does_not_mutate_inputs():
    base = {"Person": [{"original": "A", "translation": "甲"}]}
    extra = {"Person": [{"original": "B", "translation": "乙"}]}
    mg.merge_glossary_with_extra(base, extra)
    assert len(base["Person"]) == 1, "基础表被就地修改"
    assert len(extra["Person"]) == 1


def test_merge_with_empty_extra_returns_equivalent():
    base = {"Person": [{"original": "A", "translation": "甲"}]}
    merged = mg.merge_glossary_with_extra(base, {})
    assert merged == base


# --- translate_batch 的 extra_glossary -----------------------------------


class _DummyTranslator:
    """最小替身，只验证术语表的临时切换与还原。"""

    def __init__(self):
        self.glossary = {"Person": [{"original": "基础", "translation": "基礎"}]}
        self.glossary_fingerprint = "basefp000000000"
        # translate_batch 重建索引时用到（真实实例总有）
        self.glossary_categories = None
        self._glossary_index = None

    def _build_batch_run(self, texts, **kwargs):
        class Ctx:
            pass
        ctx = Ctx()
        ctx.texts = list(texts)
        return ctx

    def _finalize_cache_only(self, ctx):
        return {}

    def _finalize_batches(self, ctx):
        return {}

    def _collect_cached(self, ctx):
        ctx.uncached_unique = []
        ctx.completed = 0
        ctx.total = len(ctx.texts)

    # 借用真实实现
    from translator import JaZhTranslator as _T

    translate_batch = _T.translate_batch


def test_extra_glossary_is_applied_and_restored():
    """核心：额外术语表生效，且调用后必须还原。"""
    t = _DummyTranslator()
    extra = {"Person": [{"original": "はやみねかおる", "translation": "勇岭薰"}]}

    before = (t.glossary, t.glossary_fingerprint)
    t.translate_batch(["ignored"], extra_glossary=extra)
    after = (t.glossary, t.glossary_fingerprint)

    assert after == before, "术语表未还原，额外术语会泄漏到后续调用"
    assert t.glossary_fingerprint == "basefp000000000"


def test_extra_glossary_fingerprint_changes_during_call():
    """合并期间指纹必须变化，否则缓存键不变、会错误复用旧译文。"""
    t = _DummyTranslator()
    seen = {}

    original_build = t._build_batch_run

    def spy(texts, **kwargs):
        seen["fp"] = t.glossary_fingerprint
        seen["has_extra"] = any(
            e.get("original") == "はやみねかおる"
            for entries in t.glossary.values()
            for e in entries
        )
        return original_build(texts, **kwargs)

    t._build_batch_run = spy
    t.translate_batch(["ignored"], extra_glossary={
        "Person": [{"original": "はやみねかおる", "translation": "勇岭薰"}]
    })

    assert seen.get("has_extra") is True, "额外术语未合并进本次调用"
    assert seen.get("fp") != "basefp000000000", "合并期间指纹未变，缓存键会错误复用"


def test_restores_on_exception():
    """翻译抛错时也必须还原术语表。"""
    t = _DummyTranslator()

    def boom(texts, **kwargs):
        raise RuntimeError("模拟翻译失败")

    t._build_batch_run = boom
    with pytest.raises(RuntimeError):
        t.translate_batch(["x"], extra_glossary={
            "Person": [{"original": "A", "translation": "甲"}]
        })

    assert t.glossary_fingerprint == "basefp000000000"
    assert [e["original"] for e in t.glossary["Person"]] == ["基础"]


def test_no_extra_leaves_glossary_untouched():
    t = _DummyTranslator()
    t.translate_batch(["x"])
    assert t.glossary_fingerprint == "basefp000000000"


# --- 配置开关 -------------------------------------------------------------


def test_config_key_registered():
    from backend.config_bridge import _CONFIG_KEYS

    assert "enable_metadata_glossary" in _CONFIG_KEYS


def test_pipeline_reads_metadata_glossary(monkeypatch, tmp_path):
    """pipeline 应加载元数据术语表并传给 translate_batch。"""
    import backend.pipeline as pipeline

    calls = {}

    class FakeTranslator:
        def translate_batch(self, texts, **kwargs):
            calls["texts"] = list(texts)
            calls["extra"] = kwargs.get("extra_glossary")
            return {}

    class FakePlan:
        segment_ids = ["seg1"]

    class Ctx:
        config = {"enable_metadata_glossary": True}
        translator = FakeTranslator()
        texts = ["本文"]
        text_plan = FakePlan()
        progress_callback = None
        item_callback = None
        proofread_callback = None

    fake_table = {"Person": [{"original": "はやみねかおる", "translation": "勇岭薰"}]}
    monkeypatch.setattr(mg, "load_metadata_glossary", lambda: fake_table)

    stage = pipeline.BatchTranslateStage()
    stage.process(Ctx())

    assert calls["extra"] == fake_table, "元数据术语表未传给 translate_batch"


def test_pipeline_skips_when_disabled(monkeypatch):
    import backend.pipeline as pipeline

    calls = {}

    class FakeTranslator:
        def translate_batch(self, texts, **kwargs):
            calls["extra"] = kwargs.get("extra_glossary")
            return {}

    class FakePlan:
        segment_ids = []

    class Ctx:
        config = {"enable_metadata_glossary": False}
        translator = FakeTranslator()
        texts = ["本文"]
        text_plan = FakePlan()
        progress_callback = None
        item_callback = None
        proofread_callback = None

    monkeypatch.setattr(mg, "load_metadata_glossary", lambda: {"Person": [{"original": "A", "translation": "甲"}]})

    pipeline.BatchTranslateStage().process(Ctx())
    assert calls["extra"] is None, "关闭开关时仍加载了元数据术语表"


# ---------------------------------------------------------------- 索引重建


def _real_translator(tmp_path):
    from translator import JaZhTranslator

    t = JaZhTranslator(api_key="test", provider="deepseek", model="deepseek-chat")
    t.glossary_path = tmp_path / "glossary.json"
    t.glossary = {}
    return t


def test_extra_glossary_rebuilds_index(tmp_path, monkeypatch):
    """核心回归：extra_glossary 必须重建术语索引。

    真实故障（2026-12-11 排查）：
      `translate_batch(extra_glossary=...)` 只更新 `self.glossary`，
      没重建 `self._glossary_index`；而 `_select_glossary_entries`
      走的是索引，于是新术语**永远选不中**——提示词里显示「无术语表」，
      元数据固定译名完全失效，作者名依旧被译成「早峰薰」。

    表面像「模型不遵守术语表」，实际是术语根本没进提示词。
    """
    import translator as translator_mod

    t = _real_translator(tmp_path)
    rebuilt = []
    original_rebuild = translator_mod.gs_rebuild_glossary_index

    def spy_rebuild(glossary, categories=None):
        rebuilt.append(True)
        return original_rebuild(glossary, categories)

    monkeypatch.setattr(translator_mod, "gs_rebuild_glossary_index", spy_rebuild)
    # 阻止真实 API
    monkeypatch.setattr(t, "_run_batch_executor", lambda ctx: None)

    extra = {"Person": [{"original": "テスト人物", "translation": "测试人物",
                         "category": "Person", "policy": "force"}]}
    try:
        t.translate_batch(["テスト人物"], batch_size=1, extra_glossary=extra)
    except Exception:
        pass

    assert rebuilt, "translate_batch 未重建术语索引——新术语会永远选不中"


def test_rebuilt_index_selects_extra_terms(tmp_path):
    """重建后的索引要能选中新术语（否则提示词仍是「无术语表」）。"""
    import glossary_store as gs

    t = _real_translator(tmp_path)
    extra = {"Person": [{"original": "テスト人物", "translation": "测试人物",
                         "category": "Person", "policy": "force"}]}
    merged = mg.merge_glossary_with_extra(t.glossary, extra)
    t.glossary = merged
    t._glossary_index = gs.rebuild_glossary_index(merged, t.glossary_categories)

    hits = t._select_glossary_entries("テスト人物")
    assert hits, "重建后的索引仍选不中新术语"
    assert hits[0]["translation"] == "测试人物"


def test_extra_glossary_restores_index(tmp_path, monkeypatch):
    """调用结束后索引必须还原，否则额外术语会泄漏到后续调用。"""
    t = _real_translator(tmp_path)
    before = t._glossary_index
    monkeypatch.setattr(t, "_run_batch_executor", lambda ctx: None)

    extra = {"Person": [{"original": "テスト人物", "translation": "测试人物",
                         "category": "Person"}]}
    try:
        t.translate_batch(["テスト人物"], batch_size=1, extra_glossary=extra)
    except Exception:
        pass

    assert t._glossary_index is before, "索引未还原，额外术语会泄漏"
    assert "テスト人物" not in {
        key for entries in t._glossary_index.values() for key, *_ in entries
    }, "额外术语留在了索引里"
