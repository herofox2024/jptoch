"""常见漏译词的确定性修复守护测试。

背景（真实故障，《ハワイ幽霊城の謎》2026-12-14）：
  目录页被模型原样保留成「もくじ」，而残留检查把它判成
  「长假名词」（long_or_sentence_like_kana）→ 高风险 →
  **整本译完却无法保存**。报告里 blocking_total=1，其余 6 条都是弱残留。

  这类词（通用词、不是角色名）不该靠术语表逐书添加，
  放进 `COMMON_JAPANESE_RESIDUE_REPAIRS` 才能对所有书生效。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "experimental" / "qml_v4"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import translation_quality as tq


def test_mokuji_repaired():
    """「もくじ」必须被修成「目录」，否则整本会被阻止保存。"""
    assert tq.postprocess_translation("もくじ", "もくじ") == "目录"


def test_mokuji_repair_clears_blocking():
    """修复后不再被判为阻断级残留。"""
    out = tq.postprocess_translation("もくじ", "もくじ")
    result = tq.classify_japanese_residue(out)
    assert not result["blocking"], f"仍被拦截: {result}"


def test_table_not_empty():
    """修复表必须存在且非空（防止被误删）。"""
    assert tq.COMMON_JAPANESE_RESIDUE_REPAIRS, "常见词修复表为空"


def test_repair_is_applied_in_postprocess_pipeline():
    """修复必须挂在统一出口上，而不是只有直接调用才生效。"""
    # 直接调用与走完整后处理的输出一致
    direct = tq.repair_common_japanese_residue_terms("もくじ")
    through = tq.postprocess_translation("x", "もくじ")
    assert direct == through == "目录"
