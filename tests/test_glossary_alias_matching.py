"""人物别名与歧义过滤的回归测试。

背景（真实缺陷，已用真实数据验证）：

  术语表存的是完整姓名「伊藤真里」，正文里绝大多数是「伊藤さん」。
  术语匹配只认 `original` 字段时：

      伊藤真里 → 匹配 ✅
      伊藤さん → 匹配 ❌

  匹配率只有 30%（10 种称呼里只有 3 个全名能中）。

  后果：该人物的 `info`（含性别）传不进提示词，模型只能现场猜
  「さん」译先生还是女士。《魔女的隐居之乡》里「伊藤」在原文被明确
  描述为「とてもタフな女性」，却译出 118 次「伊藤先生」。

  修法：别名参与索引。但直接用姓氏别名会引入新问题——
  一家人同姓时（岩崎羽衣 / 岩崎一太郎 / 岩崎亜衣…），
  「岩崎さん」会随机命中某一个人，把错误性别注入提示词，
  比不匹配更糟。因此需要 `resolve_safe_aliases` 过滤歧义别名。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from glossary_store import (
    rebuild_glossary_index,
    resolve_safe_aliases,
    select_glossary_entries,
)


def _family_snapshot():
    """一家人同姓岩崎 + 一个独姓的伊藤。"""
    return {
        "Person": [
            {"original": "岩崎羽衣", "translation": "岩崎羽衣", "info": "女性，母亲", "aliases": ["岩崎", "羽衣"]},
            {"original": "岩崎一太郎", "translation": "岩崎一太郎", "info": "男性，父亲", "aliases": ["岩崎", "一太郎"]},
            {"original": "岩崎亜衣", "translation": "岩崎亚衣", "info": "女性，长女", "aliases": ["岩崎", "亜衣"]},
            {"original": "伊藤真里", "translation": "伊藤真里", "info": "女性，编辑", "aliases": ["伊藤", "真里"]},
        ]
    }


# --- 歧义过滤 -------------------------------------------------------------


def test_shared_surname_is_dropped():
    """同姓多人的姓氏别名必须被丢弃。"""
    safe = resolve_safe_aliases(_family_snapshot()["Person"])
    for name in ("岩崎羽衣", "岩崎一太郎", "岩崎亜衣"):
        assert "岩崎" not in safe.get(name, []), f"{name} 仍保留有歧义的姓氏「岩崎」"


def test_unique_surname_is_kept():
    """书中唯一的姓氏不会串人物，应保留。"""
    safe = resolve_safe_aliases(_family_snapshot()["Person"])
    assert "伊藤" in safe.get("伊藤真里", [])


def test_given_name_aliases_are_kept():
    """名字部分只归属一个人，必须保留。"""
    safe = resolve_safe_aliases(_family_snapshot()["Person"])
    assert "羽衣" in safe.get("岩崎羽衣", [])
    assert "亜衣" in safe.get("岩崎亜衣", [])
    assert "一太郎" in safe.get("岩崎一太郎", [])


def test_nickname_unrelated_to_name_is_kept():
    """绰号与本名无关时也必须保留。

    初期版本要求「别名必须是某条目原文的子串」，结果把「教授」这类
    绰号全干掉了——而绰号恰恰是正文里出现频率最高、又完全匹配不到
    本名的称呼。
    """
    entries = [
        {"original": "夢水清志郎", "translation": "梦水清志郎", "info": "男性", "aliases": ["教授"]}
    ]
    safe = resolve_safe_aliases(entries)
    assert "教授" in safe.get("夢水清志郎", [])


def test_same_alias_declared_by_two_entries_is_dropped():
    """同一别名被两个人声明 → 有歧义，两边都丢弃。"""
    entries = [
        {"original": "岩崎羽衣", "translation": "岩崎羽衣", "aliases": ["岩崎"]},
        {"original": "岩崎一太郎", "translation": "岩崎一太郎", "aliases": ["岩崎"]},
    ]
    safe = resolve_safe_aliases(entries)
    assert "岩崎" not in safe.get("岩崎羽衣", [])
    assert "岩崎" not in safe.get("岩崎一太郎", [])


def test_empty_input_is_safe():
    assert resolve_safe_aliases([]) == {}
    assert resolve_safe_aliases([{"original": "", "aliases": ["x"]}]) == {}


def test_no_aliases_returns_empty_map():
    entries = [{"original": "伊藤真里", "translation": "伊藤真里"}]
    assert resolve_safe_aliases(entries) == {}


# --- 索引与匹配 -----------------------------------------------------------


def test_surname_call_matches_unique_owner():
    """「伊藤さん」必须匹配到「伊藤真里」并带上性别。"""
    snapshot = _family_snapshot()
    index = rebuild_glossary_index(snapshot, ["Person"])
    selected = select_glossary_entries("伊藤さんは編集者です。", snapshot, ["Person"], 30, index)

    assert selected, "伊藤さん 未匹配到任何术语"
    assert selected[0]["info"] == "女性，编辑"


def test_shared_surname_does_not_match():
    """「岩崎さん」不能匹配到任何一个人（避免性别用错）。"""
    snapshot = _family_snapshot()
    index = rebuild_glossary_index(snapshot, ["Person"])
    selected = select_glossary_entries("岩崎さんが来た。", snapshot, ["Person"], 30, index)
    assert not selected, f"岩崎さん 错误匹配到 {[s['original'] for s in selected]}"


def test_full_name_still_matches():
    snapshot = _family_snapshot()
    index = rebuild_glossary_index(snapshot, ["Person"])
    selected = select_glossary_entries("岩崎一太郎です。", snapshot, ["Person"], 30, index)
    assert selected
    assert selected[0]["info"] == "男性，父亲"


def test_given_name_call_matches():
    """「亜衣ちゃん」必须匹配到「岩崎亜衣」。"""
    snapshot = _family_snapshot()
    index = rebuild_glossary_index(snapshot, ["Person"])
    selected = select_glossary_entries("亜衣ちゃん、元気？", snapshot, ["Person"], 30, index)
    assert selected
    assert selected[0]["info"] == "女性，长女"


def test_nickname_matches():
    """绰号也要能匹配。"""
    snapshot = {
        "Person": [
            {"original": "夢水清志郎", "translation": "梦水清志郎", "info": "男性，名侦探", "aliases": ["夢水", "教授"]},
        ]
    }
    index = rebuild_glossary_index(snapshot, ["Person"])
    selected = select_glossary_entries("教授はどこ？", snapshot, ["Person"], 30, index)
    assert selected
    assert selected[0]["info"] == "男性，名侦探"


def test_alias_works_via_index_path():
    """明确验证「带 index」这条路径支持别名。

    匹配有两条实现路径（带 index / 不带 index），各自独立支持别名。
    只覆盖其中一条时，另一条被改坏也测不出来，因此这里分别断言。
    """
    snapshot = {"Person": [{"original": "伊藤真里", "translation": "伊藤真里", "info": "女性", "aliases": ["伊藤"]}]}
    index = rebuild_glossary_index(snapshot, ["Person"])

    via_index = select_glossary_entries("伊藤さん", snapshot, ["Person"], 30, index)
    assert via_index, "带 index 的路径未匹配到别名"
    assert via_index[0]["original"] == "伊藤"


def test_alias_works_without_index():
    """明确验证「不带 index」这条路径也支持别名。"""
    snapshot = {"Person": [{"original": "伊藤真里", "translation": "伊藤真里", "info": "女性", "aliases": ["伊藤"]}]}

    no_index = select_glossary_entries("伊藤さん", snapshot, ["Person"], 30, None)
    assert no_index, "不带 index 的路径未匹配到别名"
    assert no_index[0]["original"] == "伊藤"


def test_longer_name_preferred_over_alias():
    """同时出现全名和别名时，应优先选中全名。"""
    snapshot = {"Person": [{"original": "伊藤真里", "translation": "伊藤真里", "info": "女性", "aliases": ["伊藤"]}]}
    index = rebuild_glossary_index(snapshot, ["Person"])
    selected = select_glossary_entries("伊藤真里さん", snapshot, ["Person"], 30, index)
    assert selected
    assert selected[0]["original"] == "伊藤真里"


# --- 提取提示词 -----------------------------------------------------------


def test_extraction_prompt_requires_aliases():
    """提取提示词必须要求写入 aliases。"""
    import yaml

    prompt = yaml.safe_load(
        (ROOT / "dict" / "glossary_extraction_prompt.yaml").read_text(encoding="utf-8")
    )["glossary_extraction_prompt"]
    assert "aliases" in prompt
    assert "别名" in prompt


def test_extraction_prompt_warns_about_shared_surname():
    """提示词要警告「同姓时不能写姓氏别名」。"""
    import yaml

    prompt = yaml.safe_load(
        (ROOT / "dict" / "glossary_extraction_prompt.yaml").read_text(encoding="utf-8")
    )["glossary_extraction_prompt"]
    assert "同姓" in prompt or "一家" in prompt
    assert "姓氏" in prompt


def test_fallback_prompt_has_alias_rule():
    """内嵌兜底提示词同样要有别名规则。"""
    src = (ROOT / "translator.py").read_text(encoding="utf-8")
    assert "aliases 字段" in src
    assert "同姓" in src
