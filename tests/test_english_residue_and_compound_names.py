"""英文残留检测（B）+ 术语提取复合专名规则（A）的回归测试。

背景（真实故障）：
  B. 《欢迎来到"推理之馆"》中译本有「堆成小山的 sandwiches」、
     「西装的 pocket」——普通名词没翻译，直接以英文夹在中文句子里。
     但译文里本来就有大量正当英文（品牌名、书名、角色台词、缩写），
     所以判据必须严格。

  A. 《欢迎来到"推理之馆"》的「グレート天野」被译成 12 种不同写法
     （大天野/天野先生/伟大天野/…）。根因是术语提取只收了「天野」，
     漏掉片假名部分，导致模型每次遇到都自由处理。
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import translation_quality as tq

YAML_PATH = ROOT / "dict" / "glossary_extraction_prompt.yaml"


# ===== B：英文残留检测 =====


def test_plain_noun_residue_detected():
    """普通名词夹在中文中间 → 必须检出（真实故障原文）。"""
    text = "整张桌子连同堆成小山的 sandwiches 一起炸开了。"
    findings = tq.find_english_residue(text)
    assert any(f["word"] == "sandwiches" for f in findings), findings


def test_second_real_case_detected():
    """「西装的 pocket」也是真实故障。"""
    findings = tq.find_english_residue("梦水把手伸进了西装的 pocket。")
    assert any(f["word"] == "pocket" for f in findings), findings


def test_quoted_english_is_allowed():
    """引号内的英文是刻意引用，不该报。

    覆盖两种遮蔽来源：
    - 引号本身阻断了「中文 + 空格 + 英文」的匹配
    - 即使紧贴中文，_QUOTED_SPAN_RE 也会先把引号内容抹掉
    """
    for text in (
        "教授说了一句“Good luck!”。",
        "他问了“illusion”是什么意思。",
        "这辆车叫“POCHI AMAZON”。",
        # 紧贴中文的引号内英文：这一条才真正依赖遮蔽逻辑
        "他说“sandwiches”是英文。",
    ):
        findings = tq.find_english_residue(text)
        assert not findings, (text, findings)


def test_masking_protects_bracketed_english():
    """括号内的英文同样视为注释，不报。"""
    findings = tq.find_english_residue("他做了一个手势（cross），然后走开。")
    assert not findings, findings


def test_book_title_english_is_allowed():
    """书名号内的英文是作品名，不该报。"""
    findings = tq.find_english_residue("讲谈社杂志《Magazine Z》正在连载。")
    assert not findings, findings


def test_abbreviations_are_allowed():
    """常见缩写不该报。"""
    for text in (
        "这本书和 UFO 有关。",
        "你玩过 RPG 吗？",
        "那张 DVD 很贵。",
    ):
        assert not tq.find_english_residue(text), text


def test_no_english_passes():
    assert tq.find_english_residue("这是完全正常的中文句子，没有任何英文。") == []


def test_empty_input_is_safe():
    assert tq.find_english_residue("") == []
    assert tq.english_residue_warning([]) is None
    assert tq.english_residue_warning([""]) is None


def test_warning_message_is_actionable():
    w = tq.english_residue_warning(["堆成小山的 sandwiches 一起炸开了。"])
    assert w is not None
    assert w["kind"] == "english_residue"
    assert "sandwiches" in w["message"]
    assert w["total"] >= 1


def test_findings_sorted_by_count():
    """多个残留时按次数降序，让最严重的排前面。"""
    text = "很多 cookies 和 cookies 还有 cookies，以及一个 brownie。"
    findings = tq.find_english_residue(text)
    if len(findings) >= 2:
        counts = [f["count"] for f in findings]
        assert counts == sorted(counts, reverse=True), counts


# ===== A：术语提取的复合专名规则 =====


def _extraction_prompt() -> str:
    return yaml.safe_load(YAML_PATH.read_text(encoding="utf-8"))["glossary_extraction_prompt"]


def test_yaml_requires_compound_proper_noun():
    """提取规则必须要求片假名+汉字整体提取。"""
    p = _extraction_prompt()
    assert "复合专名" in p
    assert "整体提取" in p


def test_yaml_gives_real_example():
    """必须给出真实例子，否则模型不知道具体该怎么做。

    例子要在「提取整个」这句里出现，而不是文末讨论处顺带提到——
    后者不足以说明操作方法。
    """
    p = _extraction_prompt()
    assert "グレート天野" in p
    # 必须与「整体提取」出现在同一条规则里
    rule_start = p.find("片假名 + 汉字的复合专名")
    assert rule_start >= 0, "缺少复合专名规则段"
    rule_block = p[rule_start: p.find("\n\n", rule_start + 10) or len(p)]
    assert "グレート天野" in rule_block, f"例子不在规则段内：{rule_block[:200]}"


def test_yaml_warns_against_treating_as_adjective():
    """要明确「グレート」这类词不是形容词。

    回归点：正是把它当形容词，才产生了「伟大天野」「大天野」等译法。
    """
    p = _extraction_prompt()
    assert "不是形容词" in p or "不能当作" in p


def test_yaml_explains_consequence():
    """要说明只提取汉字部分会导致什么后果。"""
    p = _extraction_prompt()
    assert "多种称呼" in p or "自由翻译" in p or "自由处理" in p


def test_fallback_prompt_also_has_rule():
    """内嵌兜底提示词也要有同样规则（YAML 不可用时生效）。"""
    src = (ROOT / "translator.py").read_text(encoding="utf-8")
    assert "グレート天野" in src
    assert "整体提取" in src
