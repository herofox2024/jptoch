"""防剧透与叙述人称锁定规则的回归测试。

背景（推理小说的两类翻译事故）：

1. **人称改写**：把第一人称「わたし」译成具体人名或第三人称「她」。
   推理小说的叙述者身份常常本身就是诡计——提前具名等于泄底；
   改成第三人称还会破坏"叙述者只知道他自己看到的"这一信息局限。

2. **提前解释**：在死前留言、暗号、谜面处补「（注：倒读即为……）」，
   或者把原文刻意模糊的性别/身份说清楚，等于把谜底直接给了读者。

   mystery-fanyi（同类工具）把这两条写成了硬规则，本项目此前没有。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from translator import JaZhTranslator


# --- 规则内容 -------------------------------------------------------------


def test_narrative_voice_rule_locks_first_person():
    """必须明确要求保持第一人称。"""
    rule = JaZhTranslator._narrative_voice_rule()
    assert "第一人称" in rule
    assert "「我」" in rule
    # 要明确禁止改成第三人称
    assert "第三人称" in rule


def test_narrative_voice_rule_forbids_replacing_with_name():
    """必须明确禁止把人称替换成具体人名。

    这一条容易被漏看：规则第 3 条也出现了「姓名」二字，
    只断言 `"姓名" in rule` 会误判。因此这里检查完整表述。
    """
    rule = JaZhTranslator._narrative_voice_rule()
    assert "替换成具体人物姓名" in rule, (
        "未明确禁止把第一人称替换成具体人名（诡计泄底的主要形式）"
    )


def test_narrative_voice_rule_covers_japanese_pronouns():
    """要举出日文第一人称的具体词，否则模型不知道指什么。"""
    rule = JaZhTranslator._narrative_voice_rule()
    for pronoun in ("僕", "私", "俺", "わたし"):
        assert pronoun in rule, f"缺少日文第一人称示例 {pronoun}"


def test_narrative_voice_rule_protects_identity():
    """叙述者身份未明说时不得补出。"""
    rule = JaZhTranslator._narrative_voice_rule()
    assert "身份" in rule
    assert "不能补出来" in rule or "不得补" in rule


def test_narrative_voice_rule_exempts_dialogue():
    """对话里正常的人称代词不应受限制（否则译文会别扭）。"""
    rule = JaZhTranslator._narrative_voice_rule()
    assert "对话" in rule
    assert "不受本条限制" in rule or "按正常中文习惯" in rule


def test_spoiler_rule_forbids_explanatory_notes():
    """禁止在暗号/死前留言处加解释性注释。"""
    rule = JaZhTranslator._spoiler_protection_rule()
    assert "严禁" in rule or "禁止" in rule
    assert "（注" in rule or "注释" in rule
    assert "解密" in rule or "揭晓" in rule


def test_spoiler_rule_covers_dying_message():
    """要明确提到死前留言/暗号这类推理小说特有场景。"""
    rule = JaZhTranslator._spoiler_protection_rule()
    for keyword in ("死前留言", "暗号"):
        assert keyword in rule, f"缺少 {keyword}"


def test_spoiler_rule_protects_gender_ambiguity():
    """性别/年龄/身份的刻意模糊必须保留。"""
    rule = JaZhTranslator._spoiler_protection_rule()
    assert "性别" in rule
    assert "模糊" in rule
    assert "不得明说" in rule or "不能明说" in rule


def test_spoiler_rule_covers_wordplay():
    """双关/谐音不能加括号解释含义。"""
    rule = JaZhTranslator._spoiler_protection_rule()
    assert "双关" in rule or "谐音" in rule


def test_spoiler_rule_forbids_premature_conclusion():
    """不能替书中人物提前下结论。"""
    rule = JaZhTranslator._spoiler_protection_rule()
    assert "不要替" in rule or "不能提前" in rule
    assert "侦探" in rule or "推理" in rule


# --- 接入位置 -------------------------------------------------------------


class _MinimalTranslator(JaZhTranslator):
    """最小实例，只测提示词拼装。"""

    def __init__(self):
        self.proofread_genre = "auto"
        self.proofread_tone = "auto"
        self.prompt_extra_instruction = ""
        self.enable_prompt_examples = False
        self._style_examples = ""


def test_rules_present_in_translation_prompt():
    """初译提示词必须包含这两条规则。"""
    guidance = _MinimalTranslator()._build_style_guidance("translation")
    assert "叙述人称锁定" in guidance
    assert "伏线与剧透保护" in guidance


def test_rules_absent_from_proofread_prompt():
    """校对提示词不应包含这两条。

    校对阶段是改写已有译文，若强调"不要改人称"反而会束缚模型，
    让它不敢修正真正错误的人称。
    """
    guidance = _MinimalTranslator()._build_style_guidance("proofread")
    assert "叙述人称锁定" not in guidance
    assert "伏线与剧透保护" not in guidance


def test_rules_do_not_break_existing_ones():
    """新规则不能挤掉已有的标题/称谓/简体中文规则。"""
    guidance = _MinimalTranslator()._build_style_guidance("translation")
    assert "章节标题翻译规则" in guidance
    assert "人物称谓与性别" in guidance
    assert "简体中文" in guidance or "简体" in guidance


def test_rules_are_nonempty_and_reasonably_sized():
    """规则要有实质内容，但不能膨胀到挤占上下文。"""
    voice = JaZhTranslator._narrative_voice_rule()
    spoil = JaZhTranslator._spoiler_protection_rule()
    assert 100 < len(voice) < 1500, f"人称规则长度异常: {len(voice)}"
    assert 100 < len(spoil) < 1500, f"伏线规则长度异常: {len(spoil)}"
    assert voice != spoil, "两条规则内容不能相同"
