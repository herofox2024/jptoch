"""翻译正确性与效率优化的回归测试。

覆盖本轮四项改动：
P0-1  prompt 里的「禁止日文假名」硬约束
P0-2  DeepSeek 的显式 max_tokens（消除截断引发的重译回路）
P1-1  按字符类别估算 token（旧实现 /4 会低估日文 2.5~3 倍）
P1-2  残留重译改为有上限的收敛循环
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from translator import JaZhTranslator, _estimate_cjk_tokens


# --- P0-1: prompt 硬约束 --------------------------------------------------


def test_output_rule_forbids_kana_residue():
    """初译 prompt 必须显式禁止保留假名。

    回归点：旧版只要求「输出简体中文」，没有一句禁止照抄假名，
    模型在处理昵称/专有名词时会直接把原文带进译文。
    """
    rule = JaZhTranslator._simplified_chinese_output_rule()
    assert "平假名" in rule
    assert "片假名" in rule
    assert "不得出现" in rule or "不得保留" in rule


def test_output_rule_keeps_poetry_exception_bounded():
    """例外必须收口到和歌与分析性引用，不能变成保留日文的通用后门。"""
    rule = JaZhTranslator._simplified_chinese_output_rule()
    assert "和歌" in rule
    assert "唯一例外" in rule or "例外" in rule
    # 必须明确普通对白不在例外内
    assert "普通对白" in rule or "叙述" in rule


# --- P0-2: 输出预算 -------------------------------------------------------


def test_deepseek_gets_explicit_max_tokens():
    """DeepSeek 纯文本请求必须带 max_tokens，避免长段落被截断。"""
    t = object.__new__(JaZhTranslator)
    t.provider = "deepseek"
    t.enable_thinking = False
    t.top_k = None
    t.repetition_penalty = None
    t.max_tokens = None

    payload: dict = {}
    JaZhTranslator._apply_provider_payload_options.__get__(t)(payload)
    assert payload.get("max_tokens") == JaZhTranslator.DEFAULT_MAX_OUTPUT_TOKENS


def test_json_requests_do_not_get_forced_max_tokens():
    """JSON 类请求（response_format 已设）不应被强塞输出上限。

    批量 JSON 的输出量由条目数决定，强塞上限会把「真被截断」变成
    「安静地少返回几条」，反而掩盖问题。
    """
    t = object.__new__(JaZhTranslator)
    t.provider = "deepseek"
    t.enable_thinking = False
    t.top_k = None
    t.repetition_penalty = None
    t.max_tokens = None

    payload: dict = {"response_format": {"type": "json_object"}}
    JaZhTranslator._apply_provider_payload_options.__get__(t)(payload)
    assert "max_tokens" not in payload


def test_explicit_max_tokens_wins_over_default():
    """用户/调用方显式设定的 max_tokens 必须优先。"""
    t = object.__new__(JaZhTranslator)
    t.provider = "deepseek"
    t.enable_thinking = False
    t.top_k = None
    t.repetition_penalty = None
    t.max_tokens = 1234

    payload: dict = {}
    JaZhTranslator._apply_provider_payload_options.__get__(t)(payload)
    assert payload["max_tokens"] == 1234


# --- P1-1: token 估算 -----------------------------------------------------


def test_kana_is_not_underestimated():
    """日文假名的 token 密度远高于英文，不能被 /4 低估。"""
    english = ["a" * 400]
    kana = ["あ" * 400]
    assert _estimate_cjk_tokens(kana) > _estimate_cjk_tokens(english) * 2


def test_han_is_heavier_than_ascii():
    han = _estimate_cjk_tokens(["中" * 400])
    ascii_text = _estimate_cjk_tokens(["x" * 400])
    assert han > ascii_text


def test_mixed_japanese_text_estimate_is_realistic():
    """典型日文句子：100 字符应估出 70~110 token 量级。"""
    sample = ["数理情報工学の権威、久珠場俊隆博士死去" * 5]
    chars = len(sample[0])
    estimate = _estimate_cjk_tokens(sample)
    assert chars / 4 < estimate, "不应低于旧的 /4 估算"
    assert estimate <= chars, f"估算不应超过字符数: {estimate} vs {chars}"


def test_empty_input_estimates_zero():
    assert _estimate_cjk_tokens([]) == 0
    assert _estimate_cjk_tokens([""]) == 0


# --- P1-2: 收敛重译 -------------------------------------------------------


class _StubTranslator:
    """最小替身：按预设序列返回重译结果，记录每轮收到的定向提示。"""

    RESIDUE_REPAIR_MAX_ROUNDS = 2
    _has_blocking_japanese_residue = staticmethod(JaZhTranslator._has_blocking_japanese_residue)
    _has_japanese_residue = staticmethod(JaZhTranslator._has_japanese_residue)
    _extract_japanese_residue_fragments = staticmethod(
        JaZhTranslator._extract_japanese_residue_fragments
    )

    def __init__(self, candidates):
        self.candidates = list(candidates)
        self.guidances = []

        class _Cancel:
            def is_set(self_inner):
                return False

        self.cancel_event = _Cancel()

    def _context_for_task(self, ctx, task_key):
        return None, None

    def _postprocess_translation(self, src, dst):
        return dst

    def _translate_chunk(self, text, prev_text=None, next_text=None, residue_guidance=""):
        self.guidances.append(residue_guidance)
        if not self.candidates:
            return ""
        return self.candidates.pop(0)

    # 绑定真实实现
    _build_targeted_residue_guidance = JaZhTranslator._build_targeted_residue_guidance
    _repair_residue_until_clean = JaZhTranslator._repair_residue_until_clean
    _residue_severity = JaZhTranslator._residue_severity


def test_clean_translation_skips_repair():
    """已经干净就不该发起额外请求。"""
    t = _StubTranslator(["不应被调用"])
    out, rounds = t._repair_residue_until_clean(None, "原文", "她笑了。", "k")
    assert out == "她笑了。"
    assert rounds == 0
    assert t.guidances == []


def test_residue_converges_within_one_round():
    """第一轮就修干净时只花一次请求。"""
    t = _StubTranslator(["她笑了。"])
    out, rounds = t._repair_residue_until_clean(None, "彼女は笑った。", "她笑了。の", "k")
    assert out == "她笑了。"
    assert rounds == 1
    assert len(t.guidances) == 1
    assert "の" in t.guidances[0], "定向提示应点名残留片段"


def test_residue_uses_second_round_when_needed():
    """第一轮有改善但仍未清净时，继续第二轮。

    第一轮必须比起点**更干净**才会被采用（避免越修越差），
    因此这里用「整句假名 → 单个假名」的改善序列。
    """
    t = _StubTranslator(["她笑了の", "她笑了。"])
    out, rounds = t._repair_residue_until_clean(None, "彼女は笑った。", "ありがとうの", "k")
    assert out == "她笑了。"
    assert rounds == 2
    assert len(t.guidances) == 2


def test_residue_repair_is_capped():
    """必须有上限：模型一直修不干净时不能无限请求。"""
    t = _StubTranslator(["だめの", "だめの", "だめの", "だめの"])
    out, rounds = t._repair_residue_until_clean(None, "原文", "だめの", "k")
    assert rounds <= JaZhTranslator.RESIDUE_REPAIR_MAX_ROUNDS
    assert len(t.guidances) <= JaZhTranslator.RESIDUE_REPAIR_MAX_ROUNDS


def test_repair_does_not_accept_worse_result():
    """重译结果更差时应保留上一轮，不能越修越糟。"""
    t = _StubTranslator(["ありがとうございます", "她笑了。"])
    out, rounds = t._repair_residue_until_clean(None, "原文", "她笑了。の", "k")
    # 第一轮返回整句假名（更差）→ 应停止并保留原译文
    assert out == "她笑了。の"
    assert rounds == 1


def test_repair_survives_chunk_exception():
    """重译抛异常不能中断整本书翻译。"""
    class _Boom(_StubTranslator):
        def _translate_chunk(self, text, prev_text=None, next_text=None, residue_guidance=""):
            raise RuntimeError("network down")

    t = _Boom([])
    out, rounds = t._repair_residue_until_clean(None, "原文", "她笑了。の", "k")
    assert out == "她笑了。の"
    assert rounds == 0


def test_targeted_guidance_lists_fragments():
    t = _StubTranslator([])
    guidance = t._build_targeted_residue_guidance(["の", "ともか"], 2)
    assert "の" in guidance
    assert "ともか" in guidance
    assert "第 2 轮" in guidance
