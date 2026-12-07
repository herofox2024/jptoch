"""校对 Agent 在 bridge 中的接入测试。

背景（真实缺陷）：
  `ProofreadStage` 实现好了、配置项加了、QML 开关也有了，
  但 `translate_bridge.py` 实际调用的是：

      ctx = run_apply_pipeline(ctx)      # 只有 book_apply
      ctx = run_finalize_pipeline(ctx)   # 只有 book_finalize

  而带校对阶段的 `run_writeback_pipeline` **没有任何调用点**。
  结果：界面上勾了「全书统一校对」，日志里却只有 book_apply / book_finalize，
  校对一次都没执行过。

  上一轮的测试只验证了「run_writeback_pipeline 里有读配置」，
  没验证「这个函数有没有被调用」——测试全绿，功能是死的。

  本文件补上调用链的验证。
"""

from __future__ import annotations

import ast
import inspect
import sys
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from backend.book_translation_service import build_book_text_plan
from backend.pipeline import PipelineContext
from backend.translate_bridge import _run_proofread_stage_if_enabled


class FakeTranslator:
    def __init__(self, revisions=None, broken=False):
        self.enable_proofread = True
        self.revisions = revisions or {}
        self.broken = broken
        self.calls: list = []

    def _proofread_translations_batch(self, items):
        if self.broken:
            raise RuntimeError("模拟 API 失败")
        self.calls.append(list(items))
        out = {}
        for item in items:
            idx = item["idx"]
            if idx in self.revisions:
                out[idx] = self.revisions[idx]
        return out


def _ctx(originals, drafts, *, enabled=True, revisions=None, broken=False):
    html = "<html><body>" + "".join(f"<p>{t}</p>" for t in originals) + "</body></html>"
    soup = BeautifulSoup(html, "lxml")
    docs = [(None, soup, soup.find_all("p"))]
    plan = build_book_text_plan(docs, [])
    by_id = {seg: text for seg, text in zip(plan.segment_ids, drafts, strict=False)}
    return PipelineContext(
        config={"enable_proofread_stage": enabled},
        docs=docs,
        text_plan=plan,
        translator=FakeTranslator(revisions=revisions, broken=broken),
        ordered_results=list(drafts),
        translations_by_id=by_id,
    )


# --- 调用链存在性（最关键）----------------------------------------------


def _bridge_calls(func_name: str) -> list[tuple[int, str]]:
    """用 AST 找出 bridge 里对某个函数的**实际调用**，返回 [(行号, 所在函数名)]。

    为什么不用 `src.find()`：函数**定义行**也包含同名文本，
    字面量搜索会把「只有定义、没有调用」误判成已接入。
    本轮变异测试就踩过这个坑——把调用换成 `pass` 后字符串仍在，检测照样通过。
    """
    src = (QML_ROOT / "backend" / "translate_bridge.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    found: list[tuple[int, str]] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.stack: list[str] = []

        def visit_FunctionDef(self, node):  # noqa: N802
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_AsyncFunctionDef(self, node):  # noqa: N802
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_Call(self, node):  # noqa: N802
            func = node.func
            name = ""
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            if name == func_name:
                found.append((node.lineno, self.stack[-1] if self.stack else ""))
            self.generic_visit(node)

    Visitor().visit(tree)
    return found


def test_bridge_calls_proofread_wrapper():
    """bridge 必须真的调用校对接入点。

    这条防的正是本轮踩过的坑：函数写好了但没人调用。
    只测函数内部逻辑是不够的。
    """
    calls = _bridge_calls("_run_proofread_stage_if_enabled")
    assert calls, "translate_bridge 未调用校对接入点，开关不会生效"
    # 必须是在处理流程里调用，而不是只出现在定义中
    assert any(func for _line, func in calls), f"调用位置异常: {calls}"


def test_proofread_runs_before_book_apply():
    """校对必须在回填正文之前执行。

    回填之后文档树已被改写，再校对只能改成品，无法按片段 ID 写回。
    """
    proofread = _bridge_calls("_run_proofread_stage_if_enabled")
    apply = _bridge_calls("run_apply_pipeline")
    assert proofread and apply, f"缺少调用: proofread={proofread}, apply={apply}"
    assert min(l for l, _ in proofread) < min(l for l, _ in apply), (
        "校对被排在回填之后，改不到正文"
    )


# --- 行为 ---------------------------------------------------------------


def test_disabled_does_nothing():
    ctx = _ctx(["これはテストです"], ["这是テスト"], enabled=False)
    ctx = _run_proofread_stage_if_enabled(ctx)
    assert ctx.translator.calls == [], "关闭时不应调用校对"


def test_clean_translations_are_not_sent():
    """没有问题的译文不送校对（省 token）。"""
    ctx = _ctx(["これはテストです"], ["这是测试"])
    ctx = _run_proofread_stage_if_enabled(ctx)
    assert ctx.translator.calls == []


def test_revision_is_applied():
    ctx = _ctx(["これはテストです"], ["这是テスト"], revisions={0: "这是测试"})
    before = dict(ctx.translations_by_id)
    ctx = _run_proofread_stage_if_enabled(ctx)

    changed = {
        key: (before[key], value)
        for key, value in ctx.translations_by_id.items()
        if before.get(key) != value
    }
    assert changed, "修订未写回"
    assert all(new == "这是测试" for _old, new in changed.values())


def test_ordered_results_synced_after_proofread():
    """校对后必须同步 ordered_results。

    否则后续 `ApplyBookTranslationsStage` 用的还是旧译文，
    等于校对白做了。
    """
    ctx = _ctx(["これはテストです", "普通の文章"], ["这是テスト", "普通文章"], revisions={0: "这是测试"})
    ctx = _run_proofread_stage_if_enabled(ctx)
    assert ctx.ordered_results[0] == "这是测试", f"ordered_results 未同步: {ctx.ordered_results}"


def test_derives_mapping_when_missing():
    """上游未派生映射时，包装函数应自己派生。"""
    ctx = _ctx(["これはテストです"], ["这是テスト"], revisions={0: "这是测试"})
    ctx.translations_by_id = {}  # 清空，模拟未派生
    ctx = _run_proofread_stage_if_enabled(ctx)
    assert ctx.translations_by_id, "未自行派生映射"


def test_api_failure_does_not_break_translation():
    """校对 API 失败不能阻断整本书翻译。

    关键点：`_run_proofread_stage_if_enabled` 内部必须捕获**所有**异常，
    而不是只捕获某一种。早先版本只捕获 RuntimeError，
    遇到 KeyError / AttributeError 就会向上抛，让整本书翻译失败。
    """

    # 让 stage 内部抛出非 RuntimeError 的异常
    class WeirdTranslator(FakeTranslator):
        def _proofread_translations_batch(self, items):
            raise KeyError("模拟非预期异常")

    ctx = _ctx(["これはテストです"], ["这是テスト"])
    ctx.translator = WeirdTranslator()
    before = dict(ctx.translations_by_id)

    ctx = _run_proofread_stage_if_enabled(ctx)  # 不应抛异常
    assert ctx.translations_by_id == before


def test_unexpected_error_caught_inside_stage():
    """`ProofreadStage.process` 内部也要兜住非 RuntimeError 异常。"""
    from backend.pipeline import ProofreadStage

    class WeirdTranslator(FakeTranslator):
        def _proofread_translations_batch(self, items):
            raise AttributeError("模拟属性错误")

    ctx = _ctx(["これはテストです"], ["这是テスト"])
    ctx.translator = WeirdTranslator()
    ProofreadStage().process(ctx)  # 不应抛异常


def test_returns_ctx_even_when_skipped():
    """无论是否执行，都要返回 ctx（调用方依赖返回值）。"""
    ctx = _ctx(["テスト"], ["测试"], enabled=False)
    result = _run_proofread_stage_if_enabled(ctx)
    assert result is ctx


def test_report_written_to_extra():
    ctx = _ctx(["これはテストです"], ["这是テスト"], revisions={0: "这是测试"})
    ctx = _run_proofread_stage_if_enabled(ctx)
    report = ctx.extra.get("proofread_report") or {}
    assert report.get("checked", 0) >= 1
    assert report.get("fixed", 0) >= 1


def test_wrapper_source_reads_config():
    """包装函数本身要从配置读开关，不能写死。"""
    src = inspect.getsource(_run_proofread_stage_if_enabled)
    assert "enable_proofread_stage" in src


# --- 配置传递链路（本轮真正踩的坑）--------------------------------------
#
# `_make_config` 是白名单式构造：只挑它认识的键。
# 开关在 QML 上有、config.json 里也存了，
# 但只要 `_make_config` 没列这一项，`ctx.config` 里就没有这个键，
# 包装函数永远读到 False —— 界面上勾了也不会执行。
#
# 这是「配置存在但传不到」的典型形态，比「函数没被调用」更隐蔽：
# 日志里连一行相关输出都没有，看起来像功能没实现。


class _FakeCfg:
    """模拟 QML 传进来的 cfg 对象（ConfigBridge 实例）。"""

    inp = "in.epub"
    out = "out.epub"
    apiKey = "k"
    provider = "deepseek"
    apiUrl = "https://api.deepseek.com"
    model = "m"
    enableGlossary = True
    enableProofread = True
    enableProofreadStage = True
    proofreadGenre = "auto"
    proofreadTone = "auto"
    maxWorkers = 5
    batchSize = 4
    maxBatchLength = 800
    maxTextSizeForBatch = 200
    apiTimeout = 120
    direction = "zh"
    enableThinking = False


def test_make_config_propagates_proofread_stage():
    """`_make_config` 必须把 enableProofreadStage 带进配置字典。

    这是本轮的真实缺陷：开关、配置项、阶段实现、调用点全都齐了，
    唯独 `_make_config` 漏了这一项，导致 ctx.config 里根本没有这个键。

    注：`_make_config` 不读 self，因此传 None 即可，无需构造 QObject。
    """
    from backend.translate_bridge import TranslateBridge

    config = TranslateBridge._make_config(None, _FakeCfg())

    assert "enable_proofread_stage" in config, (
        "_make_config 未包含 enable_proofread_stage，"
        "开关传不到 ctx.config，校对永远不会执行"
    )
    assert config["enable_proofread_stage"] is True


def test_make_config_proofread_stage_defaults_false():
    """cfg 对象缺少该属性时应安全回退到 False。"""
    from backend.translate_bridge import TranslateBridge

    # 不含 enableProofreadStage 的普通对象，模拟旧版 ConfigBridge
    class PlainCfg:
        inp = "i"
        out = "o"
        apiKey = ""
        provider = "deepseek"
        apiUrl = ""
        model = ""
        enableGlossary = True
        enableProofread = True
        proofreadGenre = "auto"
        proofreadTone = "auto"
        maxWorkers = 1
        batchSize = 1
        maxBatchLength = 800
        maxTextSizeForBatch = 200
        apiTimeout = 120
        direction = "zh"
        enableThinking = False

    config = TranslateBridge._make_config(None, PlainCfg())
    assert config["enable_proofread_stage"] is False


def test_make_config_keeps_basic_proofread():
    """基础校对开关不能被新逻辑影响。"""
    from backend.translate_bridge import TranslateBridge

    config = TranslateBridge._make_config(None, _FakeCfg())
    assert config["enable_proofread"] is True
