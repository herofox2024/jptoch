"""片段 ID 配对的回归测试。

背景（真实缺陷）：
  原先回填译文靠「原文文本匹配」+「位置索引」双 fallback：

      def _ordered_translation(original, index, results, ordered_results):
          if ordered_results and index < len(ordered_results):
              return ordered_results[index]     # 顺序错一位 → 全盘错配
          return results.get(original)          # 重复段落 → 同一句顶替所有位置

  两个依据都不可靠：

  * 按原文文本：同一句话出现多次时（「他说」「……」「☆」），
    所有位置都会渲染成同一句译文，无法区分；
  * 按位置索引：上游少取/多取一段（图把句子切开、某个 tag 被判成
    不可译），后面全部错位。

  改为「文件序号 + 文本哈希 + 同文件内出现序号」的稳定片段 ID。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from bs4 import BeautifulSoup

from backend.book_translation_service import (
    BookTextPlan,
    build_book_text_plan,
    coverage_report,
    make_segment_id,
)


# --- ID 生成 --------------------------------------------------------------


def test_segment_id_is_deterministic():
    """同一输入必须产生同一 ID（否则断点续跑无法对齐）。"""
    a = make_segment_id(3, "こんにちは", 0)
    b = make_segment_id(3, "こんにちは", 0)
    assert a == b


def test_segment_id_differs_by_document():
    """不同文件里的相同文本必须是不同 ID。"""
    a = make_segment_id(1, "こんにちは", 0)
    b = make_segment_id(2, "こんにちは", 0)
    assert a != b


def test_segment_id_differs_by_occurrence():
    """同一文件里重复出现的相同文本必须能区分。"""
    a = make_segment_id(1, "「……」", 0)
    b = make_segment_id(1, "「……」", 1)
    assert a != b


def test_segment_id_differs_by_content():
    """文本变化必须导致 ID 变化（避免误用旧缓存）。"""
    a = make_segment_id(1, "原文A", 0)
    b = make_segment_id(1, "原文B", 0)
    assert a != b


def test_segment_id_is_short_and_stable_format():
    """ID 要短（会进 JSON/日志），且格式固定。"""
    seg = make_segment_id(12, "テスト", 3)
    assert seg.startswith("d12-")
    assert seg.endswith("-3")
    assert len(seg) < 40


# --- 构建计划 -------------------------------------------------------------


def _make_docs(*doc_texts: list[str]):
    """构造 (item, soup, tags) 结构的测试文档。"""
    docs = []
    for texts in doc_texts:
        html = "<html><body>" + "".join(f"<p>{t}</p>" for t in texts) + "</body></html>"
        soup = BeautifulSoup(html, "lxml")
        tags = soup.find_all(["p"])
        docs.append((None, soup, tags))
    return docs


def test_plan_generates_one_id_per_text():
    """segment_ids 必须与 all_texts 一一对应。"""
    docs = _make_docs(["第一段", "第二段"], ["第三段"])
    plan = build_book_text_plan(docs, [])
    assert len(plan.segment_ids) == len(plan.all_texts)
    assert len(plan.segment_ids) == 3


def test_plan_ids_are_unique_across_book():
    """全书 ID 不得重复，即使文本相同。"""
    docs = _make_docs(["重复的一句", "重复的一句"], ["重复的一句"])
    plan = build_book_text_plan(docs, [])
    assert len(plan.segment_ids) == len(set(plan.segment_ids)), "ID 出现重复"


def test_plan_detects_duplicate_source():
    """重复段落应能被识别出来（text_to_ids 中同一原文对应多个 ID）。

    用带假名的正常句子，避免被 `is_translatable` 当成纯标点过滤掉。
    """
    docs = _make_docs(["そうか", "そうか", "これは別の文です"])
    plan = build_book_text_plan(docs, [])
    mapping = plan.text_to_ids()

    assert len(mapping["そうか"]) == 2, "重复文本应对应两个 ID"
    # 非重复文本只对应一个 ID，因此不算“重复来源”
    assert len(mapping["これは別の文です"]) == 1


def test_plan_assigns_ids_to_toc_titles():
    """目录标题也要有 ID，且不与正文冲突。"""
    docs = _make_docs(["第一章"])
    plan = build_book_text_plan(docs, ["序章", "终章"])
    assert len(plan.segment_ids) == 3
    assert len(set(plan.segment_ids)) == 3
    # 目录项在末尾
    assert plan.toc_indices_start == 1
    assert plan.toc_indices_end == 3


def test_plan_id_to_text_roundtrip():
    """id_to_text 应能还原每个 ID 对应的原文。"""
    docs = _make_docs(["甲", "乙"])
    plan = build_book_text_plan(docs, [])
    mapping = plan.id_to_text()
    assert len(mapping) == 2
    # 键必须与 plan.segment_ids 完全一致，值必须是原文之一
    assert set(mapping) == set(plan.segment_ids)
    assert sorted(mapping.values()) == sorted(plan.all_texts)


# --- 覆盖率核对（ID 的核心价值）------------------------------------------


def test_coverage_detects_missing_segment():
    """缺译必须能被精确定位（按位置/字数核对发现不了）。"""
    docs = _make_docs(["一", "二", "三"])
    plan = build_book_text_plan(docs, [])
    ids = plan.segment_ids

    # 只译前两段
    translations = {ids[0]: "译一", ids[1]: "译二"}
    report = coverage_report(plan, translations)

    assert report["total"] == 3
    assert report["translated"] == 2
    assert report["missing"] == [ids[2]], "应精确指出第三段缺译"


def test_coverage_detects_empty_translation():
    """空译（返回空串）要单独列出，区别于完全缺失。"""
    docs = _make_docs(["一", "二"])
    plan = build_book_text_plan(docs, [])
    ids = plan.segment_ids

    report = coverage_report(plan, {ids[0]: "译一", ids[1]: "   "})
    assert report["translated"] == 1
    assert report["empty"] == [ids[1]]
    assert report["missing"] == []


def test_coverage_full_book_is_one():
    docs = _make_docs(["一", "二"])
    plan = build_book_text_plan(docs, [])
    translations = {seg: f"译{seg}" for seg in plan.segment_ids}
    report = coverage_report(plan, translations)
    assert report["coverage"] == 1.0
    assert report["missing"] == []
    assert report["empty"] == []


def test_coverage_reports_duplicated_source():
    """覆盖率报告要暴露重复段落，便于诊断渲染风险。"""
    docs = _make_docs(["そうか", "そうか"])
    plan = build_book_text_plan(docs, [])
    translations = {seg: f"译{seg}" for seg in plan.segment_ids}
    report = coverage_report(plan, translations)
    assert "そうか" in report["duplicated_source"]


def test_coverage_empty_plan_is_safe():
    plan = BookTextPlan(
        docs=[], toc_titles=[], all_texts=[], text_tag_map=[],
        toc_indices_start=0, toc_indices_end=0, segment_ids=[],
    )
    report = coverage_report(plan, {})
    assert report["total"] == 0
    assert report["coverage"] == 1.0
