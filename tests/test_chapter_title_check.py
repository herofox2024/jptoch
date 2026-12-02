"""章节标题重复检测（C）与标题译法表（A）的回归测试。

背景（真实故障）：
  《フラッガーの方程式》原书 p-001 是「終わりに」（开篇结语），
  p-008 是「エピローグ」（真正的尾声）。AI 译本把两者都译成「尾声」，
  全书出现两个「尾声」，读者无法区分哪是开头哪是结尾。

  实测：该译本检出「尾声」×2；另两个正常版本（另一译本、日文原书）零误报。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "experimental" / "qml_v4")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import translation_quality as tq
from translator import JaZhTranslator


# --- C：标题重复检测 ------------------------------------------------------


def _doc(body: str) -> str:
    return f"<html><body>{body}</body></html>"


def test_duplicate_chapter_titles_detected():
    """两个章节用了同一标题 → 必须检出。"""
    docs = {
        "p-001.xhtml": _doc("<div>尾声</div><p>正文内容。</p>"),
        "p-008.xhtml": _doc("<div>尾声</div><p>另一段。</p>"),
    }
    warning = tq.chapter_title_conflict_warning(docs)
    assert warning is not None
    assert warning["count"] == 1
    assert warning["duplicates"][0]["title"] == "尾声"
    assert warning["duplicates"][0]["count"] == 2


def test_distinct_titles_pass():
    """不同标题不该告警（正常书的情形）。"""
    docs = {
        "p-001.xhtml": _doc("<div>结语</div><p>正文。</p>"),
        "p-008.xhtml": _doc("<div>尾声</div><p>正文。</p>"),
        "p-011.xhtml": _doc("<div>后记</div><p>正文。</p>"),
    }
    assert tq.chapter_title_conflict_warning(docs) is None


def test_non_chapter_files_are_ignored():
    """目录/版权页/封面等文件名不参与判定。"""
    docs = {
        "p-001.xhtml": _doc("<div>尾声</div><p>正文。</p>"),
        "navigation-documents.xhtml": _doc("<div>尾声</div>"),
        "translation_notice.xhtml": _doc("<h1>尾声</h1>"),
        "p-colophon.xhtml": _doc("<div>尾声</div>"),
    }
    assert tq.chapter_title_conflict_warning(docs) is None


def test_dialogue_is_not_treated_as_title():
    """短对白以句末标点收尾，不应被误判成标题。"""
    docs = {
        "p-001.xhtml": _doc("<div>“你好。”</div><p>正文。</p>"),
        "p-002.xhtml": _doc("<div>“你好。”</div><p>正文。</p>"),
    }
    assert tq.chapter_title_conflict_warning(docs) is None


def test_long_first_block_is_not_title():
    """首块过长（正文段落）不算标题。"""
    long_text = "这是一段很长的正文内容，" * 5
    docs = {
        "p-001.xhtml": _doc(f"<p>{long_text}</p>"),
        "p-002.xhtml": _doc(f"<p>{long_text}</p>"),
    }
    assert tq.chapter_title_conflict_warning(docs) is None


def test_only_first_block_per_file_counts():
    """每份文件只取首个块；同一文件内标题重复出现不算撞车。

    真实场景：某些 EPUB 在锚点 div 与正文段落里各写一次标题。
    """
    docs = {
        "p-001.xhtml": _doc("<h1>结语</h1><p>结语</p><p>正文。</p>"),
        "p-008.xhtml": _doc("<h1>尾声</h1><p>尾声</p><p>正文。</p>"),
    }
    assert tq.chapter_title_conflict_warning(docs) is None


def test_empty_input_is_safe():
    assert tq.chapter_title_conflict_warning({}) is None
    assert tq.chapter_title_conflict_warning({"p-001.xhtml": ""}) is None
    assert tq.extract_chapter_headings({}) == []


def test_three_duplicates_reported():
    """三章同名也要报，且 count 正确。"""
    docs = {
        "p-001.xhtml": _doc("<div>尾声</div>"),
        "p-002.xhtml": _doc("<div>尾声</div>"),
        "p-003.xhtml": _doc("<div>尾声</div>"),
    }
    warning = tq.chapter_title_conflict_warning(docs)
    assert warning is not None
    assert warning["duplicates"][0]["count"] == 3


def test_message_is_actionable():
    """告警要明确指出是哪个标题、涉及哪些文件。"""
    docs = {
        "p-001.xhtml": _doc("<div>尾声</div>"),
        "p-008.xhtml": _doc("<div>尾声</div>"),
    }
    warning = tq.chapter_title_conflict_warning(docs)
    assert warning is not None
    assert "尾声" in warning["message"]
    assert set(warning["duplicates"][0]["files"]) == {"p-001.xhtml", "p-008.xhtml"}


# --- A：标题译法表 --------------------------------------------------------


def test_heading_rule_maps_end_and_epilogue_differently():
    """核心回归：終わりに 与 エピローグ 必须给出不同译名。"""
    rule = JaZhTranslator._chapter_heading_translation_rule()
    assert "終わりに → 结语" in rule
    assert "エピローグ → 尾声" in rule


def test_heading_rule_explicitly_warns_about_the_confusion():
    """必须显式提醒这两个词容易撞车。

    回归点：不加这句时，模型仍可能把两者都译成「尾声」——
    这正是本次真实故障的成因，所以提示本身是关键内容，不是装饰。
    """
    rule = JaZhTranslator._chapter_heading_translation_rule()
    # 两个词必须同时出现在同一条警示里
    assert "「終わりに」" in rule and "「エピローグ」" in rule
    assert "尾声" in rule.split("注意：", 1)[-1], "警示段必须点明「尾声」撞车风险"


def test_heading_rule_covers_standard_terms():
    rule = JaZhTranslator._chapter_heading_translation_rule()
    for term in ("あとがき", "後記", "解説", "プロローグ", "まえがき"):
        if term == "後記":
            continue
        assert term in rule, term


def test_heading_rule_forbids_duplicate_names():
    """规则里必须要求同书内标题不得重名。"""
    rule = JaZhTranslator._chapter_heading_translation_rule()
    assert "不得使用相同的中文名称" in rule or "不得使用相同" in rule


def test_heading_rule_preserves_the_end_literal():
    """Ｔｈｅ Ｅｎｄ． 应保留原文。"""
    rule = JaZhTranslator._chapter_heading_translation_rule()
    assert "The End." in rule or "Ｔｈｅ Ｅｎｄ．" in rule
