"""慢请求告警阈值的守护测试。

背景（真实噪音）：
  LongCat-2.5 批量翻译本身就慢——实测《あやかし修学旅行》3591 段：
  bs=6 平均 33.1s、最长 69.5s。而旧代码用固定 15s 阈值，
  一天报出 **404 条**「慢请求」告警，全部是成功请求，
  把真正的错误（HTTP 400）淹没。

改动：阈值随批量大小给余量 max(30s, min(batch,64) × 12s)。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _translator():
    from translator import JaZhTranslator

    return JaZhTranslator(api_key="test", provider="longcat", model="LongCat-2.5")


def test_threshold_floor_is_30s():
    """bs=1 也要有下限，避免短请求被误报。"""
    assert _translator()._slow_request_threshold_ms(1) == 30_000


def test_threshold_scales_with_batch_size():
    t = _translator()
    assert t._slow_request_threshold_ms(6) == 90_000
    assert t._slow_request_threshold_ms(5) == 75_000
    assert t._slow_request_threshold_ms(3) == 45_000
    assert t._slow_request_threshold_ms(2) == 30_000      # 低于下限取 30s
    assert t._slow_request_threshold_ms(None) == 30_000


def test_threshold_is_capped():
    """批量极大时不能无限放宽，否则真慢请求也不报。"""
    t = _translator()
    assert t._slow_request_threshold_ms(1000) == t._slow_request_threshold_ms(64)


def test_threshold_covers_measured_latency():
    """必须覆盖实测的最大耗时，否则等于没改。

    实测（《あやかし修学旅行》3591 段）：
      bs=6 平均 33.1s、最长 69.5s；bs=3 最长 38.4s；bs=1 平均 21.5s。
    """
    t = _translator()
    assert t._slow_request_threshold_ms(6) > 69_500
    assert t._slow_request_threshold_ms(3) > 38_400
    assert t._slow_request_threshold_ms(1) > 21_500


def _call_and_collect_warnings(monkeypatch, *, elapsed_s, batch_size, outcome="ok", status=200):
    import time

    import translator as translator_mod

    t = _translator()
    warnings = []

    class _Spy:
        def warning(self, fmt, *args):
            # logger.warning 传的是格式串 + 参数，这里还原成最终文本
            try:
                warnings.append(fmt % args if args else str(fmt))
            except Exception:
                warnings.append(str(fmt))

        def debug(self, *a, **k):
            pass

    monkeypatch.setattr(translator_mod.logger, "warning", _Spy().warning)
    monkeypatch.setattr(translator_mod.logger, "debug", _Spy().debug)

    started = time.time() - elapsed_s
    t._log_api_request_event(
        context="批量JSON翻译",
        started_at=started,
        outcome=outcome,
        status_code=status,
        provider="longcat",
        model="LongCat-2.5",
        url="https://example.invalid",
        batch_size=batch_size,
    )
    return warnings


def test_normal_slow_batch_does_not_warn(monkeypatch):
    """实测中位的 bs=6 / 33s 请求不该再刷告警。"""
    w = _call_and_collect_warnings(monkeypatch, elapsed_s=33, batch_size=6)
    assert not any("慢请求" in str(x) for x in w), f"仍告警: {w}"


def test_truly_slow_request_still_warns(monkeypatch):
    """超过阈值仍要告警，否则阈值失去意义。"""
    w = _call_and_collect_warnings(monkeypatch, elapsed_s=95, batch_size=6)
    assert any("慢请求" in str(x) for x in w), f"未告警: {w}"


def test_failed_request_always_warns(monkeypatch):
    """失败的请求不受阈值保护。"""
    w = _call_and_collect_warnings(
        monkeypatch, elapsed_s=1, batch_size=6, outcome="http_error", status=400
    )
    assert any("API请求" in str(x) for x in w), f"失败请求未告警: {w}"
