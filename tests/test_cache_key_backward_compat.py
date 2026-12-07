"""缓存键向后兼容的回归测试。

背景（真实事故）：

  给缓存键加上「片段作用域」（`segment_scope`）后，键格式从

      v2:deepseek:model:g{fp}:{原文哈希}
  变成
      v2:deepseek:model:g{fp}:s{片段ID}:{原文哈希}

  目的本是好的：让书内重复段落各占一个缓存条目，不再互相顶替。

  **但没考虑向后兼容**：已有的历史缓存全是没有 `:s` 段的旧键，
  新代码拿新键去查，永远查不到。

  实测后果（《魔女的隐居之乡》重跑）：
    2609 段只命中 1 条缓存，等于把已经付费翻译过的内容全部重译，
    多花约 400 秒、70 万 tokens。

  修法：查找时先试新键，未命中再用旧格式键重试；命中旧键后
  把结果迁移到新键，下次运行直接走新键。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from translation_cache import context_cache_key, model_cache_key


class _MiniTranslator:
    """只测缓存键逻辑的最小替身。"""

    provider = "deepseek"
    model = "deepseek-v4-flash"
    glossary_fingerprint = "fp123"
    CONTEXT_PREVIEW_LEN = 40
    SMART_BATCH_SHORT = 12
    PRE_TRANSLATE_RULES: dict = {}

    def __init__(self):
        self.cache: dict = {}
        self._cache_dirty = False

    def _provider_uses_context_window(self) -> bool:
        # 关闭上下文窗口 → 走 model_cache_key 分支，便于断言
        return False

    from translator import JaZhTranslator as _T

    _is_context_cache_text = _T._is_context_cache_text
    _cache_key_for_context = _T._cache_key_for_context
    _legacy_cache_key_for_context = _T._legacy_cache_key_for_context
    _cache_lookup_with_legacy = _T._cache_lookup_with_legacy


def _translator():
    return _MiniTranslator()


# --- 键格式 ---------------------------------------------------------------


def test_legacy_key_has_no_scope_segment():
    """旧格式键不能包含 `:s` 段。"""
    t = _translator()
    key = t._legacy_cache_key_for_context("テスト")
    assert ":s" not in key
    assert key.startswith("v2:deepseek:deepseek-v4-flash:gfp123:")


def test_new_key_contains_scope_segment():
    """新格式键要带 `:s{scope}`。"""
    t = _translator()
    key = t._cache_key_for_context("テスト", None, None, "d0-abc-0")
    assert ":sd0-abc-0:" in key


def test_legacy_matches_old_cache_format():
    """旧键必须与 `model_cache_key` 不传 scope 的输出完全一致。

    这是「能命中历史缓存」的前提。
    """
    t = _translator()
    legacy = t._legacy_cache_key_for_context("テスト")
    expected = model_cache_key("deepseek", "deepseek-v4-flash", "テスト", "fp123")
    assert legacy == expected


def test_legacy_context_key_format():
    """走上下文分支时，旧键也要与不传 scope 的 context 键一致。"""
    t = _translator()
    # 替身默认关闭上下文窗口，这里临时打开以进入 context 分支
    t._provider_uses_context_window = lambda: True

    legacy = t._legacy_cache_key_for_context("そうか", "前", "後")
    expected = context_cache_key(
        "deepseek", "deepseek-v4-flash", "そうか", "前", "後", 40, "fp123"
    )
    assert legacy == expected


# --- 降级查找 -------------------------------------------------------------


def test_lookup_hits_new_key_first():
    t = _translator()
    key = t._cache_key_for_context("テスト", None, None, "d0-x-0")
    t.cache[key] = "新译文"
    assert t._cache_lookup_with_legacy(key, "テスト") == "新译文"


def test_lookup_falls_back_to_legacy_key():
    """核心场景：新键查不到时，必须能命中旧键。"""
    t = _translator()
    new_key = t._cache_key_for_context("テスト", None, None, "d0-x-0")
    legacy_key = t._legacy_cache_key_for_context("テスト")
    t.cache[legacy_key] = "旧译文"

    assert new_key not in t.cache
    assert t._cache_lookup_with_legacy(new_key, "テスト") == "旧译文"


def test_legacy_hit_is_migrated_to_new_key():
    """命中旧键后要迁移到新键，下次不再走降级路径。"""
    t = _translator()
    new_key = t._cache_key_for_context("テスト", None, None, "d0-x-0")
    legacy_key = t._legacy_cache_key_for_context("テスト")
    t.cache[legacy_key] = "旧译文"

    t._cache_lookup_with_legacy(new_key, "テスト")
    assert t.cache.get(new_key) == "旧译文", "未迁移到新键"


def test_migration_keeps_legacy_entry():
    """迁移不能删除旧键——可能还有别的调用方在用。"""
    t = _translator()
    new_key = t._cache_key_for_context("テスト", None, None, "d0-x-0")
    legacy_key = t._legacy_cache_key_for_context("テスト")
    t.cache[legacy_key] = "旧译文"

    t._cache_lookup_with_legacy(new_key, "テスト")
    assert legacy_key in t.cache, "旧键被删除，会影响其他调用方"


def test_miss_returns_none():
    t = _translator()
    key = t._cache_key_for_context("存在しない", None, None, "d0-x-0")
    assert t._cache_lookup_with_legacy(key, "存在しない") is None


def test_same_key_no_duplicate_lookup():
    """不传 scope 时新旧键相同，不应重复查、也不应误迁移。"""
    t = _translator()
    key = t._legacy_cache_key_for_context("テスト")
    t.cache[key] = "译文"
    assert t._cache_lookup_with_legacy(key, "テスト") == "译文"


def test_dirty_flag_set_on_migration():
    """迁移后要标记 dirty，保证新键能落盘。"""
    t = _translator()
    new_key = t._cache_key_for_context("テスト", None, None, "d0-x-0")
    legacy_key = t._legacy_cache_key_for_context("テスト")
    t.cache[legacy_key] = "旧译文"

    t._cache_dirty = False
    t._cache_lookup_with_legacy(new_key, "テスト")
    assert t._cache_dirty is True


def test_context_branch_also_falls_back():
    """走上下文键分支时同样要能降级命中。"""
    t = _translator()
    # 强制走上下文分支
    t._provider_uses_context_window = lambda: True
    t._is_context_cache_text = lambda text: bool(text)

    new_key = t._cache_key_for_context("そうか", "前", "後", "d0-x-0")
    legacy_key = t._legacy_cache_key_for_context("そうか", "前", "後")
    t.cache[legacy_key] = "旧译文"

    assert new_key != legacy_key
    assert t._cache_lookup_with_legacy(new_key, "そうか", "前", "後") == "旧译文"
