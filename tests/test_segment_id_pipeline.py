"""片段 ID 在流水线中的集成测试。

验证 `ApplyBookTranslationsStage` 能把 `ordered_results` 派生为
「片段 ID → 译文」映射，并用它回填正文。

这是片段 ID 真正产生价值的地方：回填不再依赖「原文文本」或「位置索引」。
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

from backend.book_translation_service import build_book_text_plan
from backend.pipeline import ApplyBookTranslationsStage, PipelineContext


def _make_docs(*doc_texts: list[str]):
    docs = []
    for texts in doc_texts:
        html = "<html><body>" + "".join(f"<p>{t}</p>" for t in texts) + "</body></html>"
        soup = BeautifulSoup(html, "lxml")
        docs.append((None, soup, soup.find_all(["p"])))
    return docs


def _ctx(docs, ordered):
    plan = build_book_text_plan(docs, [])
    return PipelineContext(
        config={},
        docs=docs,
        text_plan=plan,
        ordered_results=list(ordered),
    )


# --- 派生映射 -------------------------------------------------------------


def test_derive_maps_ordered_results_to_ids():
    """ordered_results 应能按位置派生成 ID 映射。"""
    docs = _make_docs(["一", "二", "三"])
    ctx = _ctx(docs, ["译一", "译二", "译三"])

    derived = ApplyBookTranslationsStage._derive_translations_by_id(ctx)
    ids = ctx.text_plan.segment_ids

    assert len(derived) == 3
    assert derived[ids[0]] == "译一"
    assert derived[ids[1]] == "译二"
    assert derived[ids[2]] == "译三"


def test_derive_skips_empty_and_none():
    """空译与 None 不应进入映射（否则覆盖率会误判为已译）。"""
    docs = _make_docs(["一", "二", "三"])
    ctx = _ctx(docs, ["译一", None, "   "])

    derived = ApplyBookTranslationsStage._derive_translations_by_id(ctx)
    ids = ctx.text_plan.segment_ids

    assert ids[0] in derived
    assert ids[1] not in derived
    assert ids[2] not in derived


def test_derive_keeps_existing_mapping():
    """调用方已提供映射时不覆盖（支持断点恢复/并行汇总）。"""
    docs = _make_docs(["一", "二"])
    ctx = _ctx(docs, ["译一", "译二"])
    preset = {"custom-id": "自定义译文"}
    ctx.translations_by_id = dict(preset)

    derived = ApplyBookTranslationsStage._derive_translations_by_id(ctx)
    assert derived == preset


def test_derive_handles_short_ordered_list():
    """ordered_results 比片段少时不能越界。"""
    docs = _make_docs(["一", "二", "三"])
    ctx = _ctx(docs, ["译一"])

    derived = ApplyBookTranslationsStage._derive_translations_by_id(ctx)
    assert len(derived) == 1


def test_derive_handles_long_ordered_list():
    """ordered_results 比片段多时不应多出无效 ID。"""
    docs = _make_docs(["一"])
    ctx = _ctx(docs, ["译一", "多余1", "多余2"])

    derived = ApplyBookTranslationsStage._derive_translations_by_id(ctx)
    assert len(derived) == 1


def test_derive_empty_without_plan_ids():
    """没有片段 ID 时返回空映射（旧计划兼容）。"""
    docs = _make_docs(["一"])
    plan = build_book_text_plan(docs, [])
    plan.segment_ids = []
    ctx = PipelineContext(config={}, docs=docs, text_plan=plan, ordered_results=["译一"])

    assert ApplyBookTranslationsStage._derive_translations_by_id(ctx) == {}


# --- 重复段落的正确回填（核心场景）--------------------------------------


def test_duplicate_paragraphs_get_distinct_translations():
    """同一句原文出现两次时，必须能拿到各自的译文。

    这是按原文文本回填的失败场景：
    `results[original]` 只能存一份，两个位置会被渲染成同一句。
    """
    docs = _make_docs(["そうか", "そうか"])
    ctx = _ctx(docs, ["原来如此", "是这样啊"])
    ctx.translations_by_id = ApplyBookTranslationsStage._derive_translations_by_id(ctx)

    ids = ctx.text_plan.segment_ids
    assert ids[0] != ids[1]
    assert ctx.translations_by_id[ids[0]] == "原来如此"
    assert ctx.translations_by_id[ids[1]] == "是这样啊"

    # 用 ID 回填后，两个 <p> 应拿到不同译文
    from backend.book_translation_service import apply_translations_to_book

    clean = lambda s: s  # noqa: E731
    apply_translations_to_book(
        ctx.text_plan,
        {},  # 故意不提供按原文的映射
        ctx.ordered_results,
        clean,
        lambda s: False,
        translations_by_id=ctx.translations_by_id,
    )
    texts = [p.get_text() for p in docs[0][2]]
    assert texts == ["原来如此", "是这样啊"], f"重复段落回填错误: {texts}"


def test_id_mapping_beats_positional_fallback():
    """ID 映射存在时，即使 ordered_results 顺序错乱也按 ID 回填。

    模拟「上游多取了一段导致整体错位」：位置索引会全部错，
    ID 映射能救回来。
    """
    docs = _make_docs(["第一句", "第二句"])
    plan = build_book_text_plan(docs, [])
    ids = plan.segment_ids

    # 正确的译文映射
    by_id = {ids[0]: "译文甲", ids[1]: "译文乙"}
    # 故意给一个错位的 ordered_results
    misaligned = ["错位1", "错位2", "错位3"]

    from backend.book_translation_service import apply_translations_to_book

    apply_translations_to_book(
        plan, {}, misaligned, lambda s: s, lambda s: False, translations_by_id=by_id
    )
    texts = [p.get_text() for p in docs[0][2]]
    assert texts == ["译文甲", "译文乙"], f"应优先使用 ID 映射: {texts}"


# --- 覆盖率 ---------------------------------------------------------------


def test_coverage_reports_missing_in_pipeline_output():
    """流水线产出的覆盖率报告应能指出缺译。"""
    docs = _make_docs(["一", "二", "三"])
    ctx = _ctx(docs, ["译一", None, "译三"])
    ctx.translations_by_id = ApplyBookTranslationsStage._derive_translations_by_id(ctx)

    from backend.book_translation_service import coverage_report

    report = coverage_report(ctx.text_plan, ctx.translations_by_id)
    assert report["total"] == 3
    assert report["translated"] == 2
    assert len(report["missing"]) == 1
