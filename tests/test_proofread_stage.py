"""独立校对 Agent（ProofreadStage）的回归测试。

背景：
  原先校对内联在翻译流程里，只能看到当前批次和前后各一段，
  看不到全书，也无法单独重跑或单独评估效果。

  拆成独立 Stage 后有四个设计约束，本文件逐一钉住：

  1. 默认关闭——不改变现有用户行为；
  2. 只送「确定有问题」的片段，不整本重校（省 token）；
  3. 按片段 ID 写回——重复段落不会互相覆盖；
  4. 任何异常都不阻断翻译。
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
from backend.pipeline import (
    PipelineContext,
    ProofreadStage,
    build_writeback_pipeline,
)


class FakeTranslator:
    """可控的假翻译器，记录校对调用而不真的发请求。"""

    def __init__(self, enable_proofread=True, revisions=None, raise_on_call=False):
        self.enable_proofread = enable_proofread
        self.revisions = revisions or {}
        self.raise_on_call = raise_on_call
        self.calls: list[list[dict]] = []

    def _proofread_translations_batch(self, items):
        if self.raise_on_call:
            raise RuntimeError("模拟校对 API 失败")
        self.calls.append(list(items))
        out = {}
        for item in items:
            idx = item["idx"]
            if idx in self.revisions:
                out[idx] = self.revisions[idx]
        return out


def _make_docs(*doc_texts: list[str]):
    docs = []
    for texts in doc_texts:
        html = "<html><body>" + "".join(f"<p>{t}</p>" for t in texts) + "</body></html>"
        soup = BeautifulSoup(html, "lxml")
        docs.append((None, soup, soup.find_all(["p"])))
    return docs


def _ctx(originals, drafts, translator):
    docs = _make_docs(list(originals))
    plan = build_book_text_plan(docs, [])
    ids = plan.segment_ids
    by_id = {seg: text for seg, text in zip(ids, drafts, strict=False)}
    return PipelineContext(
        config={},
        docs=docs,
        text_plan=plan,
        translator=translator,
        translations_by_id=by_id,
    )


# --- 开关行为 -------------------------------------------------------------


def test_stage_is_disabled_by_default():
    """默认流水线不应包含校对阶段（不改变现有行为）。"""
    pipeline = build_writeback_pipeline()
    names = [stage.name for stage in pipeline.stages]
    assert "proofread" not in names
    assert names == ["book_apply", "book_finalize"]


def test_stage_can_be_enabled_explicitly():
    pipeline = build_writeback_pipeline(enable_proofread_stage=True)
    names = [stage.name for stage in pipeline.stages]
    assert "proofread" in names
    assert pipeline.get_stage("proofread").enabled


def test_disabled_stage_passes_through():
    ctx = _ctx(["テスト"], ["测试"], FakeTranslator())
    before = dict(ctx.translations_by_id)
    ProofreadStage(enabled=False).process(ctx)
    assert ctx.translations_by_id == before


def test_skips_when_translator_proofread_off():
    translator = FakeTranslator(enable_proofread=False)
    ctx = _ctx(["テスト"], ["测试"], translator)
    ProofreadStage().process(ctx)
    assert translator.calls == [], "关闭校对时不应发起调用"


def test_skips_without_translator():
    ctx = _ctx(["テスト"], ["测试"], None)
    ctx.translator = None
    ProofreadStage().process(ctx)  # 不应抛异常


# --- 只送有问题的片段 -----------------------------------------------------


def test_only_flagged_segments_are_sent():
    """干净的译文不送校对（省 token）。"""
    translator = FakeTranslator()
    ctx = _ctx(
        ["これは普通の文です", "彼は本を読んでいる"],
        ["这是普通的句子", "他正在读书"],  # 两段都干净
        translator,
    )
    ProofreadStage().process(ctx)
    assert translator.calls == []


def test_kana_residue_triggers_proofread():
    """残留假名是最明确的问题，必须送校对。"""
    translator = FakeTranslator()
    ctx = _ctx(["これはテストです"], ["这是テスト"], translator)
    ProofreadStage().process(ctx)
    assert len(translator.calls) == 1
    assert "假名" in " ".join(translator.calls[0][0]["issues"])


def test_english_residue_triggers_proofread():
    translator = FakeTranslator()
    ctx = _ctx(["彼はサンドイッチを食べた"], ["他吃了 sandwiches。"], translator)
    ProofreadStage().process(ctx)
    assert len(translator.calls) == 1
    issues = " ".join(translator.calls[0][0]["issues"])
    assert "英文" in issues


def test_unbalanced_bracket_triggers_proofread():
    translator = FakeTranslator()
    ctx = _ctx(["彼は（少し迷った"], ["他（稍微犹豫了一下"], translator)
    ProofreadStage().process(ctx)
    assert len(translator.calls) == 1
    assert "括号" in " ".join(translator.calls[0][0]["issues"])


def test_too_short_translation_triggers_proofread():
    """译文比原文短太多 → 疑似漏译。"""
    translator = FakeTranslator()
    long_src = "彼は長い時間をかけて慎重にその問題について考え続けていたのです"
    ctx = _ctx([long_src], ["他想了很久"], translator)
    ProofreadStage().process(ctx)
    assert len(translator.calls) == 1
    assert "漏译" in " ".join(translator.calls[0][0]["issues"])


def test_short_source_does_not_trigger_length_check():
    """原文很短时长度比例没有意义，不应误报漏译。"""
    translator = FakeTranslator()
    ctx = _ctx(["はい"], ["是"], translator)
    ProofreadStage().process(ctx)
    assert translator.calls == []


# --- 按片段 ID 写回 -------------------------------------------------------


def test_revision_written_back_by_id():
    translator = FakeTranslator(revisions={0: "这是测试"})
    ctx = _ctx(["これはテストです"], ["这是テスト"], translator)
    seg_id = ctx.text_plan.segment_ids[0]

    ProofreadStage().process(ctx)
    assert ctx.translations_by_id[seg_id] == "这是测试"


def test_duplicate_segments_get_independent_revisions():
    """重复段落必须能各自修订，不能互相覆盖。

    这是按原文文本写回的失败场景：两个位置共用一份译文。

    两段的初译都带残留假名（因此都会被送校对），但模型给出不同修订，
    必须分别写回各自的片段 ID。
    """
    translator = FakeTranslator(revisions={0: "原来如此啊", 1: "是这样吗"})
    ctx = _ctx(
        ["そうか", "そうか"],
        ["原来如此か", "原来如此か"],  # 都含残留假名 → 都会送校对
        translator,
    )
    ids = ctx.text_plan.segment_ids
    assert ids[0] != ids[1], "重复段落应有两个不同 ID"

    ProofreadStage().process(ctx)
    assert ctx.translations_by_id[ids[0]] == "原来如此啊"
    assert ctx.translations_by_id[ids[1]] == "是这样吗"


def test_unchanged_revision_is_not_counted():
    """模型返回与原文相同的译文时不计入「已修复」。"""
    translator = FakeTranslator(revisions={0: "这是テスト"})
    ctx = _ctx(["これはテストです"], ["这是テスト"], translator)
    ProofreadStage().process(ctx)
    report = ctx.extra["proofread_report"]
    assert report["checked"] == 1
    assert report["fixed"] == 0


def test_empty_revision_is_ignored():
    """模型返回空串不能把译文清空。"""
    translator = FakeTranslator(revisions={0: "   "})
    ctx = _ctx(["これはテストです"], ["这是テスト"], translator)
    seg_id = ctx.text_plan.segment_ids[0]
    original_draft = ctx.translations_by_id[seg_id]

    ProofreadStage().process(ctx)
    assert ctx.translations_by_id[seg_id] == original_draft


# --- 容错 -----------------------------------------------------------------


def test_api_failure_does_not_raise():
    """校对失败不能阻断整本书翻译。"""
    translator = FakeTranslator(raise_on_call=True)
    ctx = _ctx(["これはテストです"], ["这是テスト"], translator)
    seg_id = ctx.text_plan.segment_ids[0]
    before = ctx.translations_by_id[seg_id]

    ProofreadStage().process(ctx)  # 不应抛异常
    assert ctx.translations_by_id[seg_id] == before
    assert "error" in ctx.extra["proofread_report"]


def test_empty_translations_are_skipped():
    translator = FakeTranslator()
    ctx = _ctx(["これはテストです"], ["   "], translator)
    ProofreadStage().process(ctx)
    assert translator.calls == []


def test_no_plan_is_safe():
    ctx = PipelineContext(config={}, translator=FakeTranslator())
    ProofreadStage().process(ctx)  # 不应抛异常


def test_derive_happens_inside_stage():
    """上游未派生映射时，校对阶段应自己派生（不依赖阶段顺序）。"""
    translator = FakeTranslator()
    docs = _make_docs(["これはテストです"])
    plan = build_book_text_plan(docs, [])
    ctx = PipelineContext(
        config={},
        docs=docs,
        text_plan=plan,
        translator=translator,
        translations_by_id={},  # 故意留空
        ordered_results=["这是テスト"],  # 有问题的译文
    )
    ProofreadStage().process(ctx)
    assert ctx.translations_by_id, "应自行派生映射"
