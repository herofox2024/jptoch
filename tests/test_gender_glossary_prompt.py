"""人物性别标注与称谓约束的回归测试。

背景（真实故障）：
  《フラッガーの方程式》AI 译本把男性角色「村田」（原文「村田という男」）
  全书译成「村田女士」，男性主角也被写成「东条女士」。

  根因：术语表只存「名字 + 分类(Person)」，没有性别字段；
  提取提示词也从未要求判断性别；翻译时每次遇到「村田さん」都只能临时猜，
  日文「さん」不区分性别，于是猜错一次就全书一致地错。

修复分两层：
  1. 提取阶段：Person 条目必须在 info 里标注「男性／女性／性别未定」
  2. 翻译阶段：称谓不得与已标注性别矛盾，且「さん」不得默认译成「先生」
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "experimental" / "qml_v4")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from translator import JaZhTranslator

YAML_PATH = ROOT / "dict" / "glossary_extraction_prompt.yaml"


# --- 第一层：提取阶段要求标注性别 -----------------------------------------


def _extraction_prompt() -> str:
    data = yaml.safe_load(YAML_PATH.read_text(encoding="utf-8"))
    return data.get("glossary_extraction_prompt", "")


def test_yaml_loads_and_is_non_empty():
    """YAML 必须可解析，且提示词非空（否则会静默回退到内嵌兜底）。"""
    prompt = _extraction_prompt()
    assert prompt, "glossary_extraction_prompt 为空"
    assert len(prompt) > 500


def test_yaml_requires_gender_annotation():
    """提取提示词必须要求 Person 标注性别。"""
    prompt = _extraction_prompt()
    assert "人物性别标注" in prompt
    assert "男性" in prompt and "女性" in prompt


def test_yaml_allows_uncertain_gender():
    """必须允许「性别未定」，否则模型会瞎猜。

    实测该书「村田」附近「男」出现 3 次、「女」2 次，共现噪声很大；
    强制判断会引入新的(反向)错误，所以「不确定就留空」是关键设计。
    """
    prompt = _extraction_prompt()
    assert "性别未定" in prompt
    assert "不要仅凭名字推测" in prompt or "绝不能猜测" in prompt


def test_yaml_warns_gender_error_is_worse_than_missing():
    """提示词要明确「标错比不标更糟」，这是防止模型强行猜测的关键约束。"""
    prompt = _extraction_prompt()
    assert "标错" in prompt or "性别标错" in prompt


def test_fallback_prompt_also_mentions_gender():
    """内嵌兜底提示词也要有性别规则。

    回归点：YAML 优先、内嵌只是兜底；若只改 YAML，
    打包环境或 YAML 损坏时新规则会静默失效。
    """
    src = (ROOT / "translator.py").read_text(encoding="utf-8")
    assert "人物性别标注" in src
    assert "性别未定" in src


# --- 第二层：翻译阶段约束称谓 ---------------------------------------------


def test_honorific_rule_forbids_gender_mismatch():
    """规则必须明确禁止男性角色被称为女士，反之亦然。"""
    rule = JaZhTranslator._honorific_gender_rule()
    assert "男性" in rule and "女性" in rule
    assert "绝不可称为「女士」「小姐」" in rule
    assert "绝不可称为「先生」" in rule


def test_honorific_rule_does_not_hard_map_san():
    """「さん」不得被机械映射成「先生」。

    这是关键的语义正确性：日文「さん」不分性别，
    直接映射成「先生」正是本次故障的来源之一。
    """
    rule = JaZhTranslator._honorific_gender_rule()
    assert "さん" in rule
    assert "不要默认译成「先生」" in rule


def test_honorific_rule_allows_gender_neutral_fallback():
    """性别未知时要能退到中性说法，而不是强行二选一。"""
    rule = JaZhTranslator._honorific_gender_rule()
    assert "性别未定" in rule
    assert "不带性别指向" in rule


def test_honorific_rule_requires_consistency():
    """同一人物全书必须用同一称谓。"""
    rule = JaZhTranslator._honorific_gender_rule()
    assert "不得前后混用" in rule


# --- 接入位置 -------------------------------------------------------------


class _Mini:
    """最小替身：只提供 `_build_style_guidance` 需要的属性。

    `_get_style_profile` 直接绑定真实实现，避免替身与真实逻辑脱节
    （否则改坏真实实现也测不出来）。
    """

    proofread_genre = "mystery"
    proofread_tone = "neutral"
    prompt_extra_instruction = ""
    enable_prompt_examples = False
    proofread_style = ""
    proofread_tone_setting = ""
    _style_examples_cache = None

    _get_style_profile = JaZhTranslator._get_style_profile
    _build_style_examples = JaZhTranslator._build_style_examples
    _build_custom_prompt_guidance = JaZhTranslator._build_custom_prompt_guidance
    _simplified_chinese_output_rule = staticmethod(
        JaZhTranslator._simplified_chinese_output_rule
    )
    _chapter_heading_translation_rule = staticmethod(
        JaZhTranslator._chapter_heading_translation_rule
    )
    _honorific_gender_rule = staticmethod(JaZhTranslator._honorific_gender_rule)
    _classical_poetry_preservation_rule = staticmethod(
        JaZhTranslator._classical_poetry_preservation_rule
    )
    _narrative_voice_rule = staticmethod(JaZhTranslator._narrative_voice_rule)
    _spoiler_protection_rule = staticmethod(JaZhTranslator._spoiler_protection_rule)


def test_gender_rule_present_in_translation_stage():
    """初译提示词必须包含性别称谓规则。"""
    out = JaZhTranslator._build_style_guidance(_Mini(), "translation")
    assert "人物称谓与性别" in out


def test_gender_rule_absent_in_proofread_stage():
    """校对阶段不注入：校对是改写既有译文，规则会干扰且重复。

    回归点：若误加到校对，会让校对模型因为「称谓不合规」大改译文，
    反而破坏已有的正确翻译。
    """
    out = JaZhTranslator._build_style_guidance(_Mini(), "proofread")
    assert "人物称谓与性别" not in out
