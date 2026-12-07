"""中文排版扫描的回归测试。

四类纯机械规则：引号全半角混用、连续标点、汉字间多余空格、括号不配对。

这些规则的价值在于「机器可判、人工难查」——几十万字里找
「他 说 道」这种空格，靠肉眼几乎不可能。

难点全在**误报控制**。本文件的测试重点就是钉住这些已确认的排除项，
它们都是从真实译本（《她追了过来》《旗手的方程式》《梦水清志郎》）里
踩出来的：

* 目录页「目 录」「封面 目录 后记」是排版，不是残留；
* 书名「复活！！虹北学园文艺部」里的感叹号是原题；
* 全书 3132 个全角引号里夹 1 个半角引号，是个例噪声而非「混用」。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import translation_quality as tq


# --- 引号全半角混用 -------------------------------------------------------


def test_quote_mix_detected_when_both_scales_present():
    """全角与半角引号成规模并存时应报。"""
    text = '他说“你好”，然后说了"再见"，又补充"回头见"。' * 20
    findings = tq.find_quote_style_mix(text)
    assert findings, "应检出引号混用"


def test_single_halfwidth_quote_is_noise():
    """全书只有一两个半角引号属个例噪声，不报。

    真实场景：《旗手的方程式》3132 个全角引号里夹了 1 个半角引号，
    早期版本因此产出 6379 条告警。
    """
    text = "他说“你好”，" * 200 + "一个半角引号\" 混进来"
    assert tq.find_quote_style_mix(text) == []


def test_pure_fullwidth_quotes_is_fine():
    text = "“你好”“再见”“晚安”" * 50
    assert tq.find_quote_style_mix(text) == []


def test_pure_halfwidth_quotes_is_fine():
    """纯英文对话用半角是正常的。"""
    text = '"Hello" "World" "Goodbye"' * 20
    assert tq.find_quote_style_mix(text) == []


def test_empty_text_is_safe():
    assert tq.find_quote_style_mix("") == []


# --- 连续标点 -------------------------------------------------------------


def test_repeated_punctuation_detected():
    findings = tq.find_repeated_punctuation("他大声喊道！！然后走了。。")
    assert len(findings) == 2
    assert {item["repeated"] for item in findings} == {"！！", "。。"}


def test_ellipsis_is_not_repeated_punctuation():
    """省略号 …… 与破折号 —— 不属于连续标点。"""
    text = "他犹豫了一下……然后说——算了。"
    assert tq.find_repeated_punctuation(text) == []


def test_book_title_punctuation_is_excluded():
    """书名号内的重复标点是原题的一部分，不应报。

    真实案例：《复活！！虹北学园文艺部》
    """
    text = "《复活！！虹北学园文艺部》2009年7月出版"
    assert tq.find_repeated_punctuation(text) == []


def test_punctuation_outside_book_title_still_reported():
    text = "《复活！！虹北学园》真好看！！"
    findings = tq.find_repeated_punctuation(text)
    assert len(findings) == 1, "书名号外的！！仍应报"


# --- 汉字间空格 -----------------------------------------------------------


def test_cjk_spacing_in_sentence_detected():
    """句中多余空格应报（如人名被拆开）。"""
    findings = tq.find_cjk_spacing("戴鹿皮猎帽的，是夏洛克 福尔摩斯。")
    assert len(findings) == 1
    assert "夏洛克" in findings[0]["context"]


def test_directory_style_spacing_excluded():
    """目录页的条目分隔不算多余空格。

    真实案例：《她追了过来》目录「目 录」「序 章」「第一章 箱根会」，
    《旗手的方程式》「封面 目录 旗手的方程式 后记 解说 杉江 松恋」。
    """
    text = "子特典】（浅仓秋成） 封面 目录 旗手的方程式 后记 解说 杉江 松恋 版权页"
    assert tq.find_cjk_spacing(text) == []


def test_short_toc_labels_excluded():
    for text in ("目 录", "序 章", "封面 目录", "正文 后记 解说"):
        assert tq.find_cjk_spacing(text) == [], f"{text} 误报"


def test_mixed_latin_spacing_is_fine():
    """中英混排里的空格是正常的。"""
    assert tq.find_cjk_spacing("请使用 EPUB 格式导出。") == []


def test_cjk_spacing_empty_text_is_safe():
    assert tq.find_cjk_spacing("") == []


# --- 括号不配对 -----------------------------------------------------------


def test_unbalanced_brackets_detected():
    findings = tq.find_unbalanced_brackets("他（犹豫了一下就离开了。")
    assert len(findings) == 1
    assert findings[0]["pair"] == "（）"
    assert findings[0]["diff"] == 1


def test_balanced_brackets_pass():
    assert tq.find_unbalanced_brackets("他（犹豫了一下）就离开了。") == []


def test_nested_brackets_counted():
    """嵌套括号按数量比较，正常嵌套不应报。"""
    text = "他说（其实【并不】确定）就走了。"
    assert tq.find_unbalanced_brackets(text) == []


def test_empty_text_brackets():
    assert tq.find_unbalanced_brackets("") == []


# --- 汇总告警 -------------------------------------------------------------


def test_layout_warning_returns_none_when_clean():
    assert tq.layout_scan_warning(["完全正常的中文句子。"]) is None


def test_layout_warning_aggregates_multiple_kinds():
    texts = ["他说“你好”，又喊！！然后 停 下。他（走了。"]
    warning = tq.layout_scan_warning(texts)
    assert warning is not None
    assert warning["kind"] == "layout_issues"
    assert warning["total"] >= 2
    assert "排版" in warning["message"]


def test_layout_warning_handles_empty_input():
    assert tq.layout_scan_warning([]) is None
    assert tq.layout_scan_warning([""]) is None
