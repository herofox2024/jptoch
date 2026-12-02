"""P2 两项改动的回归测试。

P2-A 批量失败后的逐条重试降速（避免请求数放大撞限流）
P2-B 整书级长度比漏译检测（只告警，不阻塞）
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import translation_quality as tq
from translator import JaZhTranslator


# --- P2-A: 失败降速 -------------------------------------------------------


class _RetryStub:
    FAILURE_RETRY_ENABLED = True
    FAILURE_RETRY_BASE_DELAY = 1.5
    FAILURE_RETRY_MAX_DELAY = 8.0
    _failure_retry_delay = JaZhTranslator._failure_retry_delay

    def __init__(self):
        self.waits = []

        class _Cancel:
            def is_set(self_inner):
                return False

            def wait(self_inner, seconds):
                self.waits.append(seconds)
                return False

        self.cancel_event = _Cancel()


def test_first_retry_has_no_delay():
    """第一条不等待：批量失败本身已经是信号，不必再惩罚首条。

    直接测真实类的实现，而不是替身——否则替身自带的常量和真实类脱钩，
    改坏真实类也测不出来。
    """
    t = object.__new__(JaZhTranslator)
    t.FAILURE_RETRY_ENABLED = True
    assert JaZhTranslator._failure_retry_delay(t, 0) == 0.0


def test_retry_delay_grows_then_caps():
    """间隔线性递增但必须封顶，否则大批次会等到超时。"""
    t = object.__new__(JaZhTranslator)
    t.FAILURE_RETRY_ENABLED = True
    d1 = JaZhTranslator._failure_retry_delay(t, 1)
    d2 = JaZhTranslator._failure_retry_delay(t, 2)
    assert d2 > d1
    assert JaZhTranslator._failure_retry_delay(t, 100) == JaZhTranslator.FAILURE_RETRY_MAX_DELAY


def test_retry_delay_can_be_disabled():
    """测试/调试时可关闭，避免单元测试真的等十几秒。

    这是关键的开关契约：若 FAILURE_RETRY_ENABLED 失效，
    整套测试会突然变慢十几秒（曾真实发生过）。
    """
    t = object.__new__(JaZhTranslator)
    t.FAILURE_RETRY_ENABLED = False
    assert JaZhTranslator._failure_retry_delay(t, 5) == 0.0
    # 默认值必须为 True（生产开启）
    assert JaZhTranslator.FAILURE_RETRY_ENABLED is True


def test_wait_uses_cancel_event():
    """等待必须可被取消事件打断，不能死等。"""
    t = _RetryStub()
    t._wait_failure_retry_delay = JaZhTranslator._wait_failure_retry_delay.__get__(t)
    t._wait_failure_retry_delay(1, context="test")
    assert t.waits == [1.5]


def test_wait_raises_on_cancel():
    """取消时应立刻抛出，而不是继续逐条重试。"""
    class _Cancelled(_RetryStub):
        def __init__(self):
            super().__init__()

            class _C:
                def is_set(self_inner):
                    return True

                def wait(self_inner, seconds):
                    return True

            self.cancel_event = _C()

    t = _Cancelled()
    t._wait_failure_retry_delay = JaZhTranslator._wait_failure_retry_delay.__get__(t)
    try:
        t._wait_failure_retry_delay(1, context="test")
    except RuntimeError as exc:
        assert "取消" in str(exc)
    else:
        raise AssertionError("取消时应当抛出 RuntimeError")


# --- P2-B: 整书长度比 -----------------------------------------------------


def test_normal_ratio_returns_none():
    """实测正常译本比值在 0.70~1.18，不应告警。"""
    src = ["日文原文" * 500]  # 2000 字
    dst = ["中文译文" * 500]  # 2000 字 → 比值 1.0
    assert tq.book_length_ratio_warning(src, dst) is None


def test_severe_omission_is_flagged():
    """译文只有原文三成 → 疑似整本漏译。"""
    src = ["日文原文段落" * 800]        # 4800 字
    dst = ["短译" * 300]                # 600 字 → 比值 0.125
    warning = tq.book_length_ratio_warning(src, dst)
    assert warning is not None
    assert warning["kind"] == "likely_omission"
    assert warning["ratio"] < tq.BOOK_LENGTH_RATIO_MIN


def test_severe_expansion_is_flagged():
    """译文远超原文 → 疑似模型大量补充。"""
    src = ["日文" * 2000]               # 4000 字
    dst = ["非常长的中文补充内容" * 1000]  # 22000 字 → 比值 5.5
    warning = tq.book_length_ratio_warning(src, dst)
    assert warning is not None
    assert warning["kind"] == "likely_expansion"
    assert warning["ratio"] > tq.BOOK_LENGTH_RATIO_MAX


def test_short_sample_is_skipped():
    """样本太短时比值噪声大，直接跳过不告警。"""
    assert tq.book_length_ratio_warning(["短"], ["也很短"]) is None


def test_empty_translation_does_not_crash():
    assert tq.book_length_ratio_warning([], []) is None
    src = ["日文" * 3000]
    assert tq.book_length_ratio_warning(src, []) is None


def test_whitespace_is_ignored_in_ratio():
    """换行与缩进不能影响比值计算。

    样本刻意让「含空白」与「不含空白」两种口径给出相反结论：
    - 忽略空白：比值 ≈ 1.0 → 不告警
    - 不忽略空白：译文因大量换行而虚高 → 误报膨胀
    这样一旦去掉 re.sub 的空白处理，本测试必然失败。
    """
    # 原文 4000 个有效字；译文 4000 个有效字 + 大量换行
    src = ["日文" * 2000]
    dst = ["中文" * 2000 + "\n" * 6000]
    warning = tq.book_length_ratio_warning(src, dst)
    assert warning is None, (
        f"换行不该影响比值，实际 ratio={warning and warning['ratio']}"
    )


def test_ratio_thresholds_are_sane():
    """阈值本身要有回归保护：区间过窄会误报，过宽则失效。"""
    assert 0.4 <= tq.BOOK_LENGTH_RATIO_MIN <= 0.7
    assert 1.3 <= tq.BOOK_LENGTH_RATIO_MAX <= 2.0
    assert tq.BOOK_LENGTH_RATIO_MIN < tq.BOOK_LENGTH_RATIO_MAX
