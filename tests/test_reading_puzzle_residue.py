"""假名拆解类字谜的残留判定测试。

背景（真实卡点，《人偶不会笑》）：
  软件报「译文疑似仍有日文残留」，翻译中断：

    1. 原文：「そう。つまり、『い』『す』の上には、『あ』『し』があるのさ。」
       译文："没错。也就是说，'い'和'す'的上面，分别是'あ'和'し'。"
       → 字形叠加类字谜，假名必须保留

    2. 原文：「『てたんたさたいたゆためたみたずたきたよたしたろたう』から、
              『た』をぬくと……『てんさいゆめみずきよしろう』」
       译文：从"…"中去掉"た"……就变成了"…"……
       → 去掉特定假名后重组成人名，假名必须保留

  旧的字谜上下文词表只有「读/发音/字符/假名」这类词，
  遇到「去掉」「上面」就判成残留，导致整本书无法保存。

判据：引号内的假名 + 上下文出现拆解/重组操作词 → 放行。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import translation_quality as tq


def _blocking(text: str) -> bool:
    return bool(tq.classify_japanese_residue(text).get("blocking"))


def test_kanji_overlay_puzzle_passes():
    """「『い』『す』の上には…」字形叠加 → 放行。"""
    assert not _blocking("没错。也就是说，'い'和'す'的上面，分别是'あ'和'し'。")


def test_remove_kana_puzzle_passes():
    """去掉特定假名后重组成人名 → 放行。"""
    text = (
        '从"てたんたさたいたゆためたみたずたきたよたしたろたう"中去掉"た"'
        '……就变成了"てんさいゆめみずきよしろう"……。无聊！'
    )
    assert not _blocking(text)


def test_generic_remove_puzzle_passes():
    """同类但不同假名的拆解 → 也应放行（不是只对特定文本开洞）。"""
    assert not _blocking("从\"あいうえおかきくけこ\"中去掉\"か\"……就变成了\"あいうえおきくけこ\"……。")


def test_plain_kana_in_narration_still_blocked():
    """普通叙述里夹假名（无字谜操作词）→ 仍应拦截。"""
    assert _blocking("他走进房间，看到了「ことし」的牌子。")


def test_explanation_context_still_passes():
    """既有规则：解释性引文仍放行。"""
    assert not _blocking("这个「りんご」的意思是苹果。")


def test_new_context_words_cover_operations():
    """操作词要覆盖常见拆解/重组说法。"""
    pat = tq.JAPANESE_READING_PUZZLE_CONTEXT_RE
    for word in ["去掉", "除去", "变成", "成了", "组合", "合起来", "上面", "ぬく", "外す"]:
        assert pat.search(word), f"字谜上下文词表缺少 {word}"
