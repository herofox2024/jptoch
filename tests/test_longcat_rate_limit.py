"""LongCat 并发上限的守护测试。

背景（实测依据，2026-12）：
  阶梯压测 1→96 并发，全程 0 个 429；RPM 峰值 94.7（并发 64）。
  但长任务里 rpm=48 会持续触发「预限流」：实测 10 万字 / 716 请求的任务中
  预限流触发 294 次、累计等待约 61 分钟，实际 RPM 只跑到 ~25。
  同时吞吐受「并发 ÷ 单请求延迟」锁死：LongCat 单请求中位延迟 31s，
  并发 8 的理论上限只有 ~15.5 RPM。

因此把 rpm 由 48 提到 96、并发由 8 提到 16。

关键点：**并发上限有两处定义，且取 min**——
  * `PROVIDER_DEFAULTS["longcat"].max_workers`
  * `LONGCAT_RATE_LIMIT.max_workers`（endpoint 命中 marker 时生效）

只改一处会让另一处成为隐形天花板，这正是本次要防的。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from provider_registry import LONGCAT_RATE_LIMIT, PROVIDER_DEFAULTS


def test_longcat_worker_ceiling_is_sixteen():
    """两处上限都必须是 16。"""
    assert PROVIDER_DEFAULTS["longcat"].max_workers == 16
    assert LONGCAT_RATE_LIMIT.max_workers == 16


def test_longcat_batch_ceiling_unchanged():
    """批量上限保持 4（实测显示批量不是瓶颈，无需放开）。"""
    assert PROVIDER_DEFAULTS["longcat"].batch_size == 4
    assert LONGCAT_RATE_LIMIT.batch_size == 4


def test_two_ceiling_definitions_agree():
    """两处定义必须一致，否则其中一处会成为隐形天花板。"""
    assert (
        PROVIDER_DEFAULTS["longcat"].max_workers == LONGCAT_RATE_LIMIT.max_workers
    ), "两处并发上限不一致，较小者会静默生效"


def test_tpm_ceiling_matches_measured_peak():
    """TPM 上限应与实测峰值相称。

    实测峰值 89,622，设为 90000 恰好不越限。
    """
    assert PROVIDER_DEFAULTS["longcat"].tpm == 90000


def test_rpm_ceiling_is_ninety_six():
    """RPM 上限为 96。

    实测依据：rpm=48 时长任务持续触发预限流——10 万字 / 716 请求的任务里
    预限流触发 294 次、累计等待约 61 分钟，实际 RPM 只跑到 ~25。
    压测显示服务端在 96 并发下仍 0 个 429，故提到 96。
    """
    assert PROVIDER_DEFAULTS["longcat"].rpm == 96


def test_rate_preset_matches_registry():
    """界面推荐预设的 rpm 与并发必须与注册表一致，否则两处会显示不同数字。"""
    from backend.config_bridge import PROVIDER_RATE_PRESETS

    preset = PROVIDER_RATE_PRESETS["longcat"]
    assert preset["rpm"] == PROVIDER_DEFAULTS["longcat"].rpm
    assert preset["max_workers"] == PROVIDER_DEFAULTS["longcat"].max_workers
    assert preset["tpm"] == PROVIDER_DEFAULTS["longcat"].tpm


def test_translator_applies_longcat_ceiling():
    """构造 translator 时，实际生效的并发不得超过 8。"""
    from translator import JaZhTranslator

    t = JaZhTranslator(
        api_key="test",
        provider="longcat",
        model="LongCat-2.0",
        max_workers=64,       # 故意设很高
        batch_size=64,
    )

    assert t.max_workers <= 16, f"并发未被压到 16 以内: {t.max_workers}"
    assert t.batch_size <= 4, f"批量未被压到 4 以内: {t.batch_size}"


def test_lower_user_setting_is_respected():
    """用户设得比上限更低时，应保留用户值（min 语义）。"""
    from translator import JaZhTranslator

    t = JaZhTranslator(
        api_key="test",
        provider="longcat",
        model="LongCat-2.0",
        max_workers=2,
        batch_size=2,
    )

    assert t.max_workers == 2
    assert t.batch_size == 2
