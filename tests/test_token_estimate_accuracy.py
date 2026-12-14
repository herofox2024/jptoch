"""token 估算准确性守护测试。

背景（真实故障，2026-12《ハワイ幽霊城の謎》）：
  预限流日志显示「原因=tpm(窗口内 87269/90000)，预计等待 52.1s」，
  但同一 60 秒窗口的**真实** API 用量只有 25984 token——
  估算高估了 **3.36 倍**，导致 tpm 预限流频繁误触发，单次等待 52 秒。

  根因：`_estimate_request_tokens` 把 `source_text` 又算了一遍，
  而调用处传的 source_text 往往就是 messages 里的同一份内容。

  实测对照（同一条请求）：只按 messages 估算 755，真实 745~857 —— 吻合。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "experimental" / "qml_v4"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from translator import JaZhTranslator


def _translator():
    return JaZhTranslator(api_key="test", provider="longcat", model="LongCat-2.5")


def _sample_messages():
    system = "你是一个翻译助手，请把日文译成中文。" * 40
    user = "【术语表】\n夢水清志郎->梦水清志郎\nレーチ->蕾琪\n" + \
           "「こんにちは」と彼は言った。" * 20
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def test_source_text_not_double_counted():
    """messages 非空时，source_text 不得再算一遍。"""
    t = _translator()
    msgs = _sample_messages()
    with_src = t._estimate_request_tokens(messages=msgs, source_text=msgs, batch_size=4)
    without = t._estimate_request_tokens(messages=msgs, source_text=None, batch_size=4)
    assert with_src == without, f"重复计入: {with_src} vs {without}"


def test_source_text_used_only_as_fallback():
    """messages 为空时才回退到 source_text。"""
    t = _translator()
    est = t._estimate_request_tokens(messages=None, source_text="テスト", batch_size=1)
    assert est > 0, "messages 为空时应回退到 source_text"


def test_estimate_matches_real_usage_magnitude():
    """估算必须与实测 API 用量同量级（不高于 2 倍）。

    实测参考：同构造的请求真实 token 为 745~857。
    """
    t = _translator()
    est = t._estimate_request_tokens(messages=_sample_messages(), source_text=None, batch_size=4)
    assert 300 <= est <= 1800, f"估算偏离实测量级: {est}"


def test_batch_size_adds_output_allowance():
    """批量越大，输出预留应越大。"""
    t = _translator()
    small = t._estimate_request_tokens(messages=_sample_messages(), batch_size=1)
    large = t._estimate_request_tokens(messages=_sample_messages(), batch_size=8)
    assert large > small, "批量大小未体现在估算里"
