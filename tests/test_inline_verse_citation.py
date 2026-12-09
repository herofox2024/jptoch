"""中文正文内嵌和歌引文的识别测试。

真实故障（《歌人侦探定家·贰》第九章，整本书无法保存）：

    第四句的‘わが立つ杣に’是取自天台宗开祖传教大师（最澄）大人建立
    比叡山延历寺根本中堂时所咏的‘阿耨多羅 三藐三菩提の 仏たち
    わが立つ杣に 冥加あらせたまへ’作为本歌，第五句的‘すみ染の袖’则取自
    《古今集》中的‘あしひきの 山辺に今は すみぞめの 衣の袖は ひる時もなし’

这是**中文叙述里引用和歌原文**，属有意保留，却因假名多被判 high 风险拦截。

既有机制都覆盖不到：

  * `strip_builtin_allowed_quoted_literals` 用惰性匹配 `[^\\r\\n]{1,80}?`，
    遇嵌套引号在**第一个内层引号**处截断——外层双引号把「中文 + 内层日文」
    一起吞掉，其后的引文落在区间外，全都剥不掉；
  * `is_short_quoted_japanese_literal` 要求整段就是一个短引号，同样不适用。

修法：用**最内层引号**解析（正则排除全部引号字符），对含假名的引文剥离；
但必须先确认「引号外有足够多的中文」，否则会放过真漏译。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import translation_quality as tq


# 触发该 bug 的真实段落
REAL_INLINE_WAKA = (
    "“我也有同感，保盛大人。这首和歌中，第四句的‘わが立つ杣に’是取自天台宗开祖"
    "传教大师（最澄）大人建立比叡山延历寺根本中堂时所咏的‘阿耨多羅 三藐三菩提の "
    "仏たち わが立つ杣に 冥加あらせたまへ’作为本歌，而第五句的‘すみ染の袖’则是"
    "取自《古今集》中的‘あしひきの 山辺に今は すみぞめの 衣の袖は ひる時もなし’"
    "作为本歌。这是何等深厚的教养啊。”"
)


# --- 核心：真实故障已修复 -------------------------------------------------


def test_inline_waka_citation_not_blocked():
    """中文叙述内嵌和歌引文不应阻止保存。"""
    assert not tq.has_blocking_japanese_residue(REAL_INLINE_WAKA)


def test_inline_waka_citation_stripped():
    """剥离后不应残留日文假名。"""
    stripped = tq.strip_quoted_japanese_citations(REAL_INLINE_WAKA)
    assert not tq.JAPANESE_KANA_RE.search(stripped), f"仍有假名: {stripped[:120]}"


def test_inline_waka_keeps_chinese_text():
    """剥离只去掉引文，中文叙述必须完整保留。"""
    stripped = tq.strip_quoted_japanese_citations(REAL_INLINE_WAKA)
    for phrase in ("我也有同感", "作为本歌", "何等深厚的教养"):
        assert phrase in stripped, f"中文被误删: {phrase}"


# --- 反向：真漏译必须继续拦 -----------------------------------------------


def test_short_dialogue_leak_still_blocked():
    """中文叙述里的日文对白漏译仍要拦。

    「我只说了一句『学校へ行きます』然后离开了」——引号外只有 11 个汉字，
    主体是未翻译的日文对白，读者需要看到中文。
    """
    assert tq.has_blocking_japanese_residue("我只说了一句『学校へ行きます』然后离开了")


def test_pure_japanese_dialogue_blocked():
    for text in ["「どういうことよ？」", "そうしましょう。", "ありがとう"]:
        assert tq.has_blocking_japanese_residue(text), f"漏译被放过: {text}"


def test_very_short_quoted_kana_uses_existing_leniency():
    """「ありがとう」（带引号）沿用既有的短引号宽免，不是本次改动引入。

    `is_short_quoted_japanese_literal` 对「整段仅一个 ≤6 字的引号内假名」
    一律放行，理由是这类极短字面也可能是刻意保留的术语或拟声。
    这是长期存在的设计，与引文剥离无关，故此处只记录现状、不作断言拦截。
    """
    assert not tq.has_blocking_japanese_residue("「ありがとう」")


# --- 边界 ---------------------------------------------------------------


def test_nested_quotes_resolved_to_innermost():
    """嵌套引号要解析到最内层，否则外层会吞掉内层内容。

    这是既有 `strip_builtin_allowed_quoted_literals` 的缺陷所在。
    """
    text = "《打造「科學家樂園」的人》（「科学者の楽園」をつくった男）宮田親平"
    stripped = tq.strip_quoted_japanese_citations(text)
    # 中文书名应保留，日文书名可剥
    assert "打造" in stripped or "科學家樂園" in stripped


def test_no_quotes_untouched():
    """不含引号的文本原样返回。"""
    text = "这是普通的中文句子。"
    assert tq.strip_quoted_japanese_citations(text) == text


def test_pure_chinese_quotes_untouched():
    """纯中文引号内容不应被剥离。"""
    text = "他说的‘完全正确’确实如此，我也这么认为，没有任何异议。"
    stripped = tq.strip_quoted_japanese_citations(text)
    assert "完全正确" in stripped


def test_empty_input_safe():
    assert tq.strip_quoted_japanese_citations("") == ""
    assert tq.strip_quoted_japanese_citations(None) == ""


# --- 与既有双语块机制的衔接 -----------------------------------------------


def test_bilingual_block_still_works():
    """单行/双行双语块仍按原逻辑识别。"""
    assert tq.is_bilingual_verse_block("和歌の浦に 千々の玉藻は 译文：和歌浦畔，万千玉藻")
    assert tq.is_bilingual_verse_block("原文：こひしくば\n译文：若你心念我")
