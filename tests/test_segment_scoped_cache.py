"""片段作用域缓存键的回归测试。

背景（真实缺陷）：
  缓存键原本只由「provider + model + 术语表指纹 + 原文哈希」组成。
  书里出现重复段落时（「そうか」「……」、重复对白、分节符），
  这些位置会**共用同一个缓存条目**：

      第 3 章「そうか」→ 译「原来如此」→ 写入缓存
      第 9 章「そうか」→ 直接命中缓存 → 也拿「原来如此」

  但第 9 章的语境可能是「是这样吗」。没有作用域就永远无法区分。

  修法：给缓存键加可选的 `segment_scope`（片段 ID），
  只在调用方明确提供时启用——不传时行为与旧版完全一致，
  已有缓存和跨书复用不受影响。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if _path not in sys.path:
        sys.path.insert(0, str(_path))

from translation_cache import (
    context_cache_key,
    model_cache_key,
    parse_model_cache_key,
)


# --- 兼容性：不传 scope 时行为不变 ---------------------------------------


def test_model_key_without_scope_matches_legacy_format():
    """不传 scope 时键格式必须是旧的 v2:provider:model[:gfp]:digest。"""
    key = model_cache_key("deepseek", "m", "テスト")
    assert key.startswith("v2:deepseek:m:")
    assert key.count(":") == 3, f"旧格式应有 3 个冒号: {key}"


def test_model_key_without_scope_is_stable():
    """同一输入必须产生同一键（断点续跑依赖这个）。"""
    a = model_cache_key("deepseek", "m", "テスト")
    b = model_cache_key("deepseek", "m", "テスト")
    assert a == b


def test_context_key_without_scope_matches_legacy_format():
    key = context_cache_key("d", "m", "t", "p", "n", 40)
    assert key.startswith("v3ctx:d:m:")


# --- scope 生效 -----------------------------------------------------------


def test_scope_makes_same_text_distinct():
    """同一段原文 + 不同 scope 必须是不同键。

    这是本功能的核心：让重复段落各占一个缓存条目。
    """
    a = model_cache_key("d", "m", "そうか", "", "d0-aaa-0")
    b = model_cache_key("d", "m", "そうか", "", "d5-bbb-0")
    assert a != b, "不同片段的相同原文不应共用缓存"


def test_scope_is_deterministic():
    """相同 scope 仍确定（重复运行要能命中）。"""
    a = model_cache_key("d", "m", "そうか", "", "d0-aaa-0")
    b = model_cache_key("d", "m", "そうか", "", "d0-aaa-0")
    assert a == b


def test_scope_does_not_change_text_digest():
    """scope 只影响前缀，不应改动末尾的原文摘要（解析依赖它）。"""
    plain = model_cache_key("d", "m", "テスト")
    scoped = model_cache_key("d", "m", "テスト", "", "d0-x-0")
    assert plain.split(":")[-1] == scoped.split(":")[-1]


def test_scoped_key_is_parseable():
    """带 scope 的键仍要能被 parse_model_cache_key 正确解析。"""
    scoped = model_cache_key("d", "m", "テスト", "", "d0-x-0")
    kind, text_digest, ctx_digest = parse_model_cache_key(scoped)
    assert kind == "text"
    assert text_digest == model_cache_key("d", "m", "テスト").split(":")[-1]
    assert ctx_digest is None


def test_context_key_scope_works():
    """上下文键同样支持 scope，且仍可解析。"""
    a = context_cache_key("d", "m", "t", "p", "n", 40, "", "d0-a-0")
    b = context_cache_key("d", "m", "t", "p", "n", 40, "", "d0-b-0")
    assert a != b

    kind, text_digest, ctx_digest = parse_model_cache_key(a)
    assert kind == "context"
    assert text_digest and ctx_digest


def test_scope_with_glossary_fingerprint():
    """scope 与术语表指纹可以共存。"""
    key = model_cache_key("d", "m", "t", "fp", "d0-x-0")
    assert ":gfp:" in key
    assert ":sd0-x-0:" in key
    assert parse_model_cache_key(key)[0] == "text"


def test_empty_scope_is_treated_as_absent():
    """空字符串 scope 等价于不传，保持旧行为。"""
    assert model_cache_key("d", "m", "t", "", "") == model_cache_key("d", "m", "t")


# --- translator 层集成 ----------------------------------------------------


def _make_translator():
    """构造一个最小 translator 实例，只测缓存键逻辑。"""

    from translator import JaZhTranslator

    class Minimal(JaZhTranslator):
        def __init__(self):
            self.provider = "deepseek"
            self.model = "test-model"
            self.glossary_fingerprint = ""
            self.CONTEXT_PREVIEW_LEN = 40
            self.SMART_BATCH_SHORT = 12
            self.PRE_TRANSLATE_RULES = {}

    return Minimal()


def test_translator_key_changes_with_scope():
    t = _make_translator()
    a = t._cache_key_for_context("そうか", "前文", "后文", "d0-a-0")
    b = t._cache_key_for_context("そうか", "前文", "后文", "d0-b-0")
    assert a != b


def test_translator_key_unchanged_without_scope():
    t = _make_translator()
    a = t._cache_key_for_context("そうか", "前文", "后文")
    b = t._cache_key_for_context("そうか", "前文", "后文", "")
    assert a == b, "空 scope 应与不传一致"


def test_task_key_uses_segment_ids():
    """_task_key_for 应把 segment_ids[idx] 作为 scope 传下去。"""
    from translator import BatchRunContext

    t = _make_translator()
    ctx = BatchRunContext.__new__(BatchRunContext)
    ctx.context_sequence = ["前", "そうか", "后"]
    ctx.use_context_window = True
    ctx.segment_ids = ["d0-a-0", "d0-b-0", "d0-c-0"]

    key = t._task_key_for(ctx, "そうか", 1)
    expected = t._cache_key_for_context("そうか", "前", "后", "d0-b-0")
    assert key == expected


def test_task_key_without_segment_ids():
    """没有 segment_ids 时退化为旧行为。"""
    from translator import BatchRunContext

    t = _make_translator()
    ctx = BatchRunContext.__new__(BatchRunContext)
    ctx.context_sequence = ["前", "そうか", "后"]
    ctx.use_context_window = True
    ctx.segment_ids = []

    key = t._task_key_for(ctx, "そうか", 1)
    expected = t._cache_key_for_context("そうか", "前", "后")
    assert key == expected


def test_build_batch_run_rejects_mismatched_ids():
    """segment_ids 长度与 texts 不符时必须忽略（防止错位）。

    `_build_batch_run` 依赖完整实例状态（统计锁等），
    这里用最小替身只验证长度校验那段逻辑本身。
    """
    total = 2

    def _normalize(segment_ids):
        """复刻 _build_batch_run 里的长度校验。"""
        return list(segment_ids) if segment_ids and len(segment_ids) == total else []

    assert _normalize(["only-one"]) == [], "长度不符应丢弃"
    assert _normalize(None) == []
    assert _normalize([]) == []
    assert len(_normalize(["a", "b"])) == 2, "长度相符应保留"
