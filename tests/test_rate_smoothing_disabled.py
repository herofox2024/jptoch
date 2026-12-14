"""预限流平滑发送的守护测试。

背景（真实故障，2026-12《ハワイ幽霊城の謎》）：
  翻译 10 万字耗时 25 分钟，其中预限流触发 294 次、累计等待约 61 分钟
  （多次任务累计），而同期实测请求只有 27~37 次/分钟，远低于 rpm=96；
  单请求中位延迟 49 秒，并发本身已足够稀疏。

  平滑发送把并发请求强行摊成「每 60/rpm 秒一个」，
  在这个场景下纯属主动降速。故默认关闭，只保留滑动窗口硬保护
  （真逼近配额时仍会等待，避免 429）。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "experimental" / "qml_v4"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from translator import JaZhTranslator


def _translator():
    t = JaZhTranslator(api_key="test", provider="longcat", model="LongCat-2.5")
    t._provider_rpm_limit = 96
    t._provider_tpm_limit = 90000
    return t


def test_rate_limit_disabled_by_default():
    """主动预限流（rpm/tpm）默认必须关闭。

    实测（2026-12）：10 万字任务里预限流累计等待约 61 分钟，
    而真实请求 27~37 次/分钟、真实 token 约 26k/分钟，都远未触及上限。
    """
    t = _translator()
    assert t._enable_provider_rate_limit is False
    assert t._enable_rate_smoothing is False


def test_no_wait_at_all_by_default():
    """默认配置下，任何请求都不得因预限流等待。"""
    t = _translator()
    start = time.time()
    for _ in range(20):
        t._wait_provider_rate_budget(estimated_tokens=1611, estimated_requests=1, context="test")
    elapsed = time.time() - start
    assert elapsed < 0.5, f"默认仍被限流拖慢: {elapsed:.2f}s"


def test_sliding_window_protects_when_enabled():
    """显式开启限流后，滑动窗口硬保护仍然生效（防真配额撞墙）。"""
    t = _translator()
    t._enable_provider_rate_limit = True
    t._provider_rpm_limit = 2          # 故意设很小
    t._provider_tpm_limit = 0
    t.RATE_WINDOW_SECONDS = 2           # 缩短窗口，避免测试等满 60 秒

    t._wait_provider_rate_budget(estimated_tokens=10, estimated_requests=1, context="test")
    t._wait_provider_rate_budget(estimated_tokens=10, estimated_requests=1, context="test")
    start = time.time()
    t._wait_provider_rate_budget(estimated_tokens=10, estimated_requests=1, context="test")
    elapsed = time.time() - start

    assert elapsed > 0.5, "开启限流后保护失效，可能直接撞 429"


def test_smoothing_can_be_reenabled():
    """保留开启能力：服务端对突发敏感时可恢复。"""
    t = _translator()
    t._enable_provider_rate_limit = True
    t._enable_rate_smoothing = True
    start = time.time()
    for _ in range(6):
        t._wait_provider_rate_budget(estimated_tokens=100, estimated_requests=1, context="test")
    elapsed = time.time() - start
    # rpm=96 → 间隔 0.625s，6 个请求约 3.1s
    assert elapsed > 1.0, "平滑开关无效"
