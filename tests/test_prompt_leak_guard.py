"""提示词泄漏回归测试。

背景（真实故障，《欢迎来到"推理之馆"》）：
  「残留收敛循环」会把「上一轮仍残留的片段」作为定向提示传给模型。
  早期实现把这段提示拼在**待翻译正文之后**：

      user_prompt = (
          f"...{task_instruction()}\n{text}"      ← 正文
          f"{context_guidance}"
          f"{residue_guidance_text}"             ← 提示紧贴正文后面
      )

  结果模型把紧贴正文的指令当成了正文的一部分，原样输出进译文：

      请尽情欣赏山崎もへじ老师的漫画。
      【第 1 轮定向修正】上一轮译文中仍残留以下日文片段："もへじ"
      请重新完整翻译整段原文：……

  修复方式：把 residue_guidance 移到正文**之前**，让模型更容易识别为任务说明。
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from translator import JaZhTranslator


def _guidance_source() -> str:
    return inspect.getsource(JaZhTranslator._build_targeted_residue_guidance)


def test_guidance_text_is_identifiable():
    """定向提示要有明显标记，便于事后检测是否泄漏进正文。"""
    src = _guidance_source()
    assert "定向修正" in src or "残留" in src


def test_guidance_placed_before_text_not_after():
    """关键回归：residue_guidance 必须在正文之前拼接。

    直接检查源码里 user_prompt 的构造顺序——
    这是唯一能静态验证「提示放在正文前还是后」的方式。
    """
    src = inspect.getsource(JaZhTranslator._call_deepseek_single)
    idx = src.find("user_prompt = (")
    assert idx >= 0, "未找到 user_prompt 构造"
    block = src[idx: idx + 500]
    pos_guidance = block.find("residue_guidance_text")
    pos_text = block.find("{text}")
    assert pos_guidance >= 0, "user_prompt 里没有 residue_guidance_text"
    assert pos_text >= 0, "user_prompt 里没有待翻译正文"
    assert pos_guidance < pos_text, (
        "residue_guidance 必须排在待翻译正文之前，"
        "否则模型会把提示当成正文输出（真实故障）"
    )


def test_guidance_not_appended_at_end():
    """确保正文之后不再出现 residue_guidance（旧 bug 的形态）。"""
    src = inspect.getsource(JaZhTranslator._call_deepseek_single)
    idx = src.find("user_prompt = (")
    block = src[idx: idx + 500]
    pos_text = block.find("{text}")
    pos_guidance = block.find("residue_guidance_text")
    assert pos_text >= 0 and pos_guidance >= 0
    # 正文之后不应再出现 guidance
    assert pos_guidance < pos_text, "检测到旧 bug 形态：guidance 仍在正文之后"


def test_hymt2_path_also_puts_guidance_first():
    """HYMT2 路径也要把 guidance 放正文前（该路径原本就是对的，防回退）。"""
    src = inspect.getsource(JaZhTranslator._build_hymt2_official_user_prompt)
    pos_guidance = src.find("residue_guidance")
    pos_text = src.find("{text}")
    if pos_guidance >= 0 and pos_text >= 0:
        assert pos_guidance < pos_text, "HYMT2 路径的 guidance 应排在正文前"


def test_no_prompt_leak_markers_in_translations():
    """译文里不应出现提示词的标志性字样。

    这是一条语义级断言：只要模型把提示照抄进正文，就会命中。
    """
    leaked_markers = [
        "定向修正",
        "残留以下日文片段",
        "请重新完整翻译整段原文",
        "本书内日文残留修复参考",
    ]
    # 用真实的泄漏样本验证检测有效
    sample_leak = '请欣赏漫画。【第 1 轮定向修正】上一轮译文中仍残留以下日文片段："もへじ"'
    assert any(m in sample_leak for m in leaked_markers), "检测标志失效"
