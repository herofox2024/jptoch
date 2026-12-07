"""ruby 注音处理的回归测试。

背景与实测结论（《欢迎来到"推理之馆"》8974 个 ruby）：

  这本书是儿童向读物，**全书逐词注音**：

      聞→き  細→ほそ  糸→いと  教授→きようじゆ  天野→あまの  見→み

  我们实测了「展平」（把 `<rt>` 并入正文）的效果，结论是**全面劣化**：

  | 情况 | 丢弃（正确） | 展平（劣化） |
  |---|---|---|
  | 常规单字 | なにも聞こえない。 | なにも聞きこえない。 |
  | 常规多字 | 教授は言った。 | 教授きようじゆは言った。 |
  | 拉丁基字 | Good morning | Good morningグツド モーニング |
  | 单字母 | Ａ４サイズ | Ａエー４サイズ |

  整本书展平后文本膨胀 29%，且「細ほそい糸いとだから」无法阅读。

  因此**默认行为（丢弃注音）是正确的**，本文件的测试主要锁定这一点，
  防止有人"优化"成无条件展平。

  同时保留一小部分展平能力：注音里混入汉字/数字（说明它不是读音而是
  补充说明）时，展平以保留信息。
"""

from __future__ import annotations

import sys
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import epub_io


def _extract(html: str) -> tuple[str, int]:
    """返回 (提取出的文本, 被展平的 ruby 数量)。"""
    soup = BeautifulSoup(html, "html.parser")
    count = epub_io._flatten_ruby_in_soup(soup)
    return epub_io.extract_visible_text(soup), count


# --- 默认丢弃（核心行为，必须锁死）--------------------------------------


def test_single_char_ruby_is_discarded():
    """常规单字注音：只保留基字。"""
    text, count = _extract("<p>なにも<ruby>聞<rt>き</rt></ruby>こえない。</p>")
    assert text == "なにも聞こえない。"
    assert count == 0


def test_multi_char_ruby_is_discarded():
    """常规多字注音：只保留基字。

    这是全书最普遍的情况（教授→きようじゆ 出现 383 次）。
    """
    text, count = _extract("<p><ruby>教授<rt>きようじゆ</rt></ruby>は言った。</p>")
    assert text == "教授は言った。"
    assert count == 0


def test_rp_fallback_is_discarded():
    """`<rp>` 是给不支持 ruby 的阅读器的括号，永远丢弃。

    注意：这里必须用**异常注音**（含汉字）才会走进展平分支——
    用常规注音的话，整个 ruby 走丢弃路径，`<rp>` 由
    `HIDDEN_TEXT_TAGS` 顺带清掉，根本测不到 `_flatten_ruby_in_soup`
    里对 `<rp>` 的处理。
    """
    text, count = _extract(
        "<p><ruby>漢<rp>(</rp><rt>かん</rt><rp>)</rp></ruby>字</p>"
    )
    assert text == "漢字"
    assert "(" not in text and ")" not in text


def test_rp_discarded_in_flatten_branch():
    """展平分支同样要丢弃 `<rp>`，不能带出括号。

    用异常注音触发展平，验证输出里没有 `(` / `)`。
    """
    text, count = _extract(
        "<p><ruby>特典<rp>(</rp><rt>とくてん・限定版</rt><rp>)</rp></ruby>です</p>"
    )
    assert count == 1, "异常注音应触发展平"
    assert "(" not in text, f"展平分支未丢弃 rp: {text!r}"
    assert ")" not in text, f"展平分支未丢弃 rp: {text!r}"
    assert text == "特典とくてん・限定版です"


def test_per_char_ruby_is_discarded():
    """逐字注音（振しん動どう）也按基字提取。"""
    text, count = _extract(
        "<p><ruby>振<rt>しん</rt>動<rt>どう</rt></ruby>を伝える</p>"
    )
    assert text == "振動を伝える"
    assert count == 0


def test_latin_base_ruby_is_discarded():
    """拉丁基字（Good morning→グツド モーニング）：保留基字，丢弃注音。

    展平会变成「Good morningグツド モーニング」，明确劣化。
    """
    text, count = _extract(
        "<p>「<ruby>Good morning<rt>グツド　モーニング</rt></ruby>」って</p>"
    )
    assert text == "「Good morning」って"
    assert count == 0


def test_single_letter_ruby_is_discarded():
    """单字母注音（Ａ→エー）：保留字母。"""
    text, count = _extract("<p><ruby>Ａ<rt>エー</rt></ruby>４サイズ</p>")
    assert text == "Ａ４サイズ"
    assert count == 0


def test_long_vowel_mark_is_not_treated_as_abnormal():
    """注音里的 `―`(U+2015) 是合法长音符，不能判成异常。

    实测踩过：`<ruby>Ｔ<rt>テイ―</rt></ruby>` 曾被误判为需展平，
    因为 U+2015 不在假名区间内。
    """
    text, count = _extract("<p><ruby>Ｔ<rt>テイ―</rt></ruby>シャツ</p>")
    assert text == "Ｔシャツ"
    assert count == 0


def test_prolonged_sound_mark_is_normal():
    """`ー`(U+30FC) 也是合法长音。"""
    text, count = _extract("<p><ruby>珈琲<rt>コーヒー</rt></ruby>を飲む</p>")
    assert text == "珈琲を飲む"
    assert count == 0


# --- 异常注音：展平以保留信息 -------------------------------------------


def test_reading_with_kanji_is_flattened():
    """注音里混入汉字 → 说明它不是读音而是补充说明，展平保留。"""
    text, count = _extract("<p><ruby>特典<rt>とくてん・限定版</rt></ruby>です</p>")
    assert count == 1
    assert "限定版" in text, f"应保留注音里的汉字信息: {text}"


def test_reading_with_digits_is_flattened():
    text, count = _extract("<p><ruby>会場<rt>かいじょう 3F</rt></ruby></p>")
    assert count == 1
    assert "3F" in text


# --- 边界 -----------------------------------------------------------------


def test_no_ruby_is_noop():
    text, count = _extract("<p>普通の文章です。</p>")
    assert text == "普通の文章です。"
    assert count == 0


def test_empty_soup_is_safe():
    assert epub_io._flatten_ruby_in_soup(None) == 0


def test_ruby_without_rt_is_safe():
    """只有基字、没有注音的 ruby 不应出错。"""
    text, count = _extract("<p><ruby>漢</ruby>字</p>")
    assert "漢" in text
    assert count == 0


def test_multiple_ruby_in_one_sentence():
    """一句话里多个 ruby 都能正确处理。"""
    text, count = _extract(
        "<p><ruby>細<rt>ほそ</rt></ruby>い<ruby>糸<rt>いと</rt></ruby>だから</p>"
    )
    assert text == "細い糸だから"
    assert count == 0


def test_ruby_needs_flatten_predicate():
    """判据函数本身的行为。"""
    # 常规读音 → 不展平
    assert not epub_io._ruby_needs_flatten("聞", "き")
    assert not epub_io._ruby_needs_flatten("教授", "きようじゆ")
    # 空值 → 不展平
    assert not epub_io._ruby_needs_flatten("", "き")
    assert not epub_io._ruby_needs_flatten("聞", "")
    # 混入汉字 → 展平
    assert epub_io._ruby_needs_flatten("特典", "とくてん・限定版")
