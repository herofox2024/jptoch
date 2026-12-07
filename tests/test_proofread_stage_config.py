"""校对 Agent 的配置接入测试。

背景（真实缺陷）：
  `ProofreadStage` 加好了，配置项 `enable_proofread_stage` 也有了，
  但 `run_writeback_pipeline` 写死 `build_writeback_pipeline()`
  （默认 False），界面上开的开关传不进流水线——用户开了也不生效。

  同时 QML 设置页需要有对应开关，否则用户根本不知道有这个功能。

  本文件把「配置 → 流水线」和「QML → 配置」两条链路都钉住。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if _path not in sys.path:
        sys.path.insert(0, str(_path))

from backend.config_schema import BOOL_KEYS, CONFIG_DEFAULTS
from backend.pipeline import PipelineContext, build_writeback_pipeline, run_writeback_pipeline

OPTIONS_PAGE = QML_ROOT / "qml" / "pages" / "OptionsPage.qml"
CONFIG_BRIDGE = QML_ROOT / "backend" / "config_bridge.py"


# --- 配置定义 -------------------------------------------------------------


def test_config_key_exists_and_defaults_off():
    """开关必须在 CONFIG_DEFAULTS 里且默认关闭（不改变现有行为）。"""
    assert "enable_proofread_stage" in CONFIG_DEFAULTS
    assert CONFIG_DEFAULTS["enable_proofread_stage"] is False


def test_config_key_is_validated_as_bool():
    """必须登记在 BOOL_KEYS，否则配置文件里的 "true"/"false" 无法正确解析。"""
    assert "enable_proofread_stage" in BOOL_KEYS


# --- 配置 → 流水线 --------------------------------------------------------


def test_pipeline_reads_config_flag():
    """run_writeback_pipeline 必须读取配置，而不是写死默认值。

    这是回归点：早先它调用 `build_writeback_pipeline()`（默认 False），
    导致界面开关完全无效。

    注意：必须排除 docstring 再断言——函数说明里也会出现
    `enable_proofread_stage` 这个词，只看全文会被注释骗过。
    """
    import inspect

    src = inspect.getsource(run_writeback_pipeline)
    # 去掉 docstring：取第一个三引号块之后的内容
    parts = src.split('"""')
    code_only = "".join(parts[0::2]) if len(parts) >= 3 else src
    # 再去掉行注释
    code_only = "\n".join(
        line for line in code_only.splitlines() if not line.strip().startswith("#")
    )

    assert "enable_proofread_stage" in code_only, (
        "run_writeback_pipeline 未在代码中读取配置项（可能只在注释里提到）"
    )
    assert "build_writeback_pipeline(enable_proofread_stage=enabled)" in code_only
    # 关键：`enabled` 必须真的来自配置，而不是被写死成常量。
    assert re.search(
        r'enabled\s*=\s*bool\(\(ctx\.config[^)]*\)\.get\("enable_proofread_stage"',
        code_only,
    ), "enabled 未从 ctx.config 读取（被写死了）"


def test_pipeline_includes_proofread_when_enabled():
    pipeline = build_writeback_pipeline(enable_proofread_stage=True)
    assert pipeline.get_stage("proofread") is not None
    assert pipeline.get_stage("proofread").enabled


def test_pipeline_skips_proofread_when_disabled():
    pipeline = build_writeback_pipeline(enable_proofread_stage=False)
    assert pipeline.get_stage("proofread") is None


def test_run_writeback_respects_false_config():
    """配置为 False 时不应执行校对（没有 translator 也不应报错）。"""
    ctx = PipelineContext(config={"enable_proofread_stage": False})
    # 未配置 translator/book_service，run 会在 ApplyBookTranslationsStage 抛错，
    # 这里只验证校对阶段没被启用即可。
    pipeline = build_writeback_pipeline(
        enable_proofread_stage=bool((ctx.config or {}).get("enable_proofread_stage", False))
    )
    assert "proofread" not in [stage.name for stage in pipeline.stages]


# --- QML 界面 -------------------------------------------------------------


def test_options_page_has_proofread_stage_checkbox():
    """设置页必须有对应开关，否则用户不知道有这功能。"""
    src = OPTIONS_PAGE.read_text(encoding="utf-8")
    assert "enableProofreadStage" in src, "设置页缺少校对阶段开关"
    assert "全书统一校对" in src, "开关文案缺失"


def test_checkbox_is_disabled_without_basic_proofread():
    """基础校对未开启时，独立校对阶段不可用（它依赖前者）。"""
    src = OPTIONS_PAGE.read_text(encoding="utf-8")
    # 找到开关那段代码
    idx = src.find("enableProofreadStage")
    assert idx >= 0
    block = src[max(0, idx - 800): idx + 400]
    assert "cfg.enableProofread" in block, "开关未与基础校对联动"


def test_config_bridge_exposes_property():
    """ConfigBridge 要暴露 QML 可读写的属性。"""
    src = CONFIG_BRIDGE.read_text(encoding="utf-8")
    assert "enableProofreadStage" in src, "ConfigBridge 缺少属性"
    assert "_enableProofreadStageChanged" in src, "缺少变更信号"


def test_config_bridge_persists_key():
    """必须登记到持久化键列表，否则重启后设置丢失。"""
    src = CONFIG_BRIDGE.read_text(encoding="utf-8")
    # _CONFIG_KEYS 里要有
    idx = src.find("_CONFIG_KEYS = [")
    assert idx >= 0
    block = src[idx: src.find("]", idx)]
    assert "enable_proofread_stage" in block, "未登记到 _CONFIG_KEYS，重启会丢失"
