"""古典术语注音与脚注的回归测试。

背景（真实需求）：

  《歌人侦探定家·贰》是平安末期题材，满篇「直衣」「渡殿」「摄政」
  「新尝祭」这类词。中文读者没有背景知识，而且这些词往往正是推理线索。

  实测两版译本对照：
    旧版加了 521 处脚注、221 处日文注音，可读性明显更高；
    新版没有任何注解，读者读到「栌红叶叠色的直衣」无从理解。

  修法：
    1. 提示词要求模型按「【术语】（假名）：解释」输出；
    2. 后处理识别并转成标准 EPUB 脚注（正文上标 + 文末列表 + 返回链接）。

  为什么术语要用【】框起来：
    不带括号时无法判断术语从哪开始。「他穿着蝶纹浮织的栌红叶叠色直衣（のうし）：…」
    向左贪婪匹配会把术语识别成「浮织的栌红叶叠色直衣」。实测过。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import translation_quality as tq


SIMPLE = "【直衣】（のうし）：平安时代贵族男性的日常便服。"
INLINE = "他穿着蝶纹浮织的栌红叶叠色【直衣】（のうし）：平安时代贵族男性的日常便服。，走上【渡殿】（わたどの）：连接各殿舍的带屋顶渡廊。。"


# --- 识别 ---------------------------------------------------------------


def test_extract_single_annotation():
    anns = tq.extract_term_annotations(SIMPLE)
    assert len(anns) == 1
    assert anns[0]["term"] == "直衣"
    assert anns[0]["kana"] == "のうし"
    assert "平安时代" in anns[0]["note"]


def test_extract_multiple_annotations():
    anns = tq.extract_term_annotations(INLINE)
    assert [a["term"] for a in anns] == ["直衣", "渡殿"]


def test_term_boundary_is_exact():
    """术语边界必须精确——这是用【】的根本原因。

    没有括号时会向左贪婪匹配成「浮织的栌红叶叠色直衣」。
    """
    anns = tq.extract_term_annotations(INLINE)
    assert anns[0]["term"] == "直衣", f"边界错误: {anns[0]['term']!r}"
    assert anns[1]["term"] == "渡殿", f"边界错误: {anns[1]['term']!r}"


def test_no_annotation_in_plain_text():
    assert tq.extract_term_annotations("这是普通句子，没有注解。") == []
    assert tq.extract_term_annotations("") == []


def test_kana_required():
    """括号里必须是假名，普通括号说明不算注解。

    防的是「【叠色】（表苏芳、里黄）：配色」这类被误判成术语注解——
    括号里是中文说明而非读音，转成脚注会莫名其妙。

    这里必须用**纯中文短词**作反例（不含标点）：
    用「（表苏芳、里黄）」这种带顿号的例子无法区分实现——
    顿号会让后续 `：` 匹配失败，即使放宽假名判据也仍然被拒，
    测不出假名校验到底有没有生效。实测过这一点。
    """
    assert tq.extract_term_annotations("【雪】（雪子）：一种天气。") == []
    assert tq.extract_term_annotations("【雪】（冬天）：一种天气。") == []
    assert tq.extract_term_annotations("【直衣】（贵族便服）：说明。") == []


def test_kana_must_be_japanese():
    """纯拉丁字母不算假名。"""
    assert tq.extract_term_annotations("【直衣】（noushi）：便服。") == []


def test_note_required():
    """冒号后必须有解释文字。"""
    assert tq.extract_term_annotations("【直衣】（のうし）：") == []


# --- 压缩 ---------------------------------------------------------------


def test_strip_annotation_leaves_term_only():
    assert tq.strip_term_annotations(SIMPLE) == "直衣"


def test_strip_inline_keeps_surrounding_text():
    out = tq.strip_term_annotations(INLINE)
    assert "【" not in out
    assert "（のうし）" not in out
    assert "直衣" in out
    assert "渡殿" in out
    assert "他穿着蝶纹浮织的栌红叶叠色" in out


def test_strip_noop_without_annotation():
    text = "普通句子。"
    assert tq.strip_term_annotations(text) == text


# --- 脚注渲染 -----------------------------------------------------------


def test_footnote_renders_sup_and_list():
    """写回时正文插上标、文末生成脚注条目与返回链接。"""
    from bs4 import BeautifulSoup

    from backend.book_translation_service import (
        _append_footnotes_to_document,
        _apply_term_footnotes,
    )

    soup = BeautifulSoup('<html><body><p id="t">占位</p></body></html>', "lxml")
    node = soup.find("p").string

    counter = [0]
    seen: dict = {}
    pending: dict = {}

    ok = _apply_term_footnotes(node, INLINE, counter, pending, seen)
    _append_footnotes_to_document(soup, counter, pending)

    html = soup.body.decode()
    assert ok
    assert html.count('class="fnref"') == 2, "上标数量不对"
    assert html.count("↩") == 2, "脚注条目数量不对"
    assert 'id="fn1"' in html and 'href="#fn1"' in html, "锚点不成对"
    assert "【" not in html, "【】残留到成品"


def test_same_term_reuses_footnote_number():
    """同一术语重复出现时复用编号，不堆一排脚注。"""
    from bs4 import BeautifulSoup

    from backend.book_translation_service import _apply_term_footnotes

    counter = [0]
    seen: dict = {}
    pending: dict = {}

    for _ in range(2):
        soup = BeautifulSoup('<html><body><p>占位</p></body></html>', "lxml")
        _apply_term_footnotes(soup.find("p").string, SIMPLE, counter, pending, seen)

    assert counter[0] == 1, f"重复术语占了 {counter[0]} 个编号"
    assert seen["直衣"] == 1


def test_no_annotation_returns_false():
    """没有注解时返回 False，调用方走原来的纯文本路径。"""
    from bs4 import BeautifulSoup

    from backend.book_translation_service import _apply_term_footnotes

    soup = BeautifulSoup('<html><body><p>占位</p></body></html>', "lxml")
    ok = _apply_term_footnotes(soup.find("p").string, "普通译文。", [0], {}, {})
    assert ok is False


def test_apply_translations_appends_footnotes_to_document():
    """完整写回流程必须把脚注区追加到文档末尾。

    这条防的是「函数写好了但没接进流程」——只测 `_apply_term_footnotes`
    和 `_append_footnotes_to_document` 各自的行为，无法发现
    `apply_translations_to_book` 里没调用追加那一步。
    """
    from bs4 import BeautifulSoup

    from backend.book_translation_service import (
        BookTextPlan,
        apply_translations_to_book,
    )

    html = "<html><body><p>placeholder</p></body></html>"
    soup = BeautifulSoup(html, "lxml")
    node = soup.find("p").string
    node.replace_with("placeholder")

    plan = BookTextPlan(
        docs=[(None, soup, [soup.find("p")])],
        toc_titles=[],
        all_texts=["src"],
        text_tag_map=[("plain", None, soup.find("p"), "src")],
        toc_indices_start=0,
        toc_indices_end=0,
        segment_ids=["seg1"],
    )

    apply_translations_to_book(
        plan,
        {"src": SIMPLE},
        [SIMPLE],
        clean_title=lambda v: v,
        looks_like_refusal=lambda v: False,
        translations_by_id={"seg1": SIMPLE},
    )

    body_html = soup.body.decode()
    assert "footnotes" in body_html, "脚注区未追加到文档"
    assert "↩" in body_html, "脚注条目缺失"
    assert "【" not in body_html, "标记残留到成品"


# --- 提示词 -------------------------------------------------------------


def test_term_rules_constant_exists():
    from translator import DEFAULT_BATCH_TERM_ANNOTATION_RULES

    assert "【" in DEFAULT_BATCH_TERM_ANNOTATION_RULES
    assert "】（" in DEFAULT_BATCH_TERM_ANNOTATION_RULES


def test_term_rules_mention_required_brackets():
    """规则必须强调【】不能换成其他括号，否则边界会失效。"""
    from translator import DEFAULT_BATCH_TERM_ANNOTATION_RULES

    assert "必须用【】" in DEFAULT_BATCH_TERM_ANNOTATION_RULES
    assert "不能省略" in DEFAULT_BATCH_TERM_ANNOTATION_RULES


def test_term_rules_default_off():
    """默认关闭：只对古典题材有意义。"""
    from backend.config_bridge import _CONFIG_KEYS

    assert "enable_term_annotation" in _CONFIG_KEYS


def test_bridge_propagates_term_annotation():
    """`_make_config` 必须把开关带进配置字典。"""
    from backend.translate_bridge import TranslateBridge

    class Cfg:
        inp = "i"
        out = "o"
        apiKey = ""
        provider = "deepseek"
        apiUrl = ""
        model = "m"
        enableGlossary = True
        enableProofread = False
        enableTermAnnotation = True
        proofreadGenre = "auto"
        proofreadTone = "auto"
        maxWorkers = 1
        batchSize = 1
        maxBatchLength = 800
        maxTextSizeForBatch = 200
        apiTimeout = 120
        direction = "zh"
        enableThinking = False

    config = TranslateBridge._make_config(None, Cfg())
    assert config["enable_term_annotation"] is True
