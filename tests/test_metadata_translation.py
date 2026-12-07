"""书目元数据翻译的回归测试。

背景（连续三本书都出现的问题）：

  《欢迎来到"推理之馆"》《魔女的隐居之乡》——正文里的作者名已经译对
  （「勇岭薰」），但 OPF 元数据始终是日文原文：

      <dc:creator id="creator01">はやみねかおる</dc:creator>
      <meta refines="#creator01" property="file-as">ハヤミネカオル</meta>
      <dc:publisher id="publisher">講談社</dc:publisher>

  后果：
    * 阅读器书架显示外文作者名；
    * file-as 用于排序，日文读音排序位置与中文完全不同，书架错乱；
    * 版权提示页的「作者：」一行也是日文。

  根因：翻译流程只处理**正文文本节点**，元数据从不经过模型。
  `_to_simplified` 只做简繁字形替换（講談社→讲谈社），
  对 `はやみねかおる` 这种纯假名无能为力。

  修法：把作者/出版方追加到待译列表末尾（走同一条翻译链路，
  含术语表约束），翻译后写回 OPF。
"""

from __future__ import annotations

import sys
import tempfile
import zipfile
from pathlib import Path

from ebooklib import epub

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if _path not in sys.path:
        sys.path.insert(0, str(_path))

import epub_io


def _make_book(author="はやみねかおる", illustrator="村田四郎", publisher="講談社"):
    """构造一本带日文元数据的测试书。"""
    book = epub.EpubBook()
    book.set_identifier("test-book")
    book.set_title("魔女的隐居之乡")
    book.set_language("ja")
    if author:
        book.add_metadata("DC", "creator", author, {"id": "creator01"})
    if illustrator:
        book.add_metadata("DC", "creator", illustrator, {"id": "creator02"})
    if publisher:
        book.add_metadata("DC", "publisher", publisher, {"id": "publisher"})
    return book


# --- set_book_creator_metadata -------------------------------------------


def test_creator_is_translated():
    book = _make_book()
    changed = epub_io.set_book_creator_metadata(book, {"はやみねかおる": "勇岭薰"})
    assert changed >= 1

    creators = book.metadata["http://purl.org/dc/elements/1.1/"]["creator"]
    values = [str(e[0]) for e in creators]
    assert "勇岭薰" in values
    assert "はやみねかおる" not in values


def test_illustrator_is_preserved():
    """插画师不在翻译表里，必须原样保留。

    这是关键：作者和插画师都在 dc:creator 里，
    按位置替换会误伤插画师。
    """
    book = _make_book()
    epub_io.set_book_creator_metadata(book, {"はやみねかおる": "勇岭薰"})

    creators = book.metadata["http://purl.org/dc/elements/1.1/"]["creator"]
    values = [str(e[0]) for e in creators]
    assert "村田四郎" in values, f"插画师被误改: {values}"


def test_publisher_is_translated():
    book = _make_book()
    epub_io.set_book_creator_metadata(book, {"講談社": "讲谈社"})

    publishers = book.metadata["http://purl.org/dc/elements/1.1/"]["publisher"]
    assert str(publishers[0][0]) == "讲谈社"


def test_file_as_follows_creator_via_id():
    """file-as 通过 refines 指向的 id 关联到作者译名。

    真实数据的坑：同一个作者两处写法不同——
      dc:creator 是平假名「はやみねかおる」，
      file-as 是片假名「ハヤミネカオル」。
    只做字面匹配会漏掉 file-as，必须靠 id 关联。
    """
    book = _make_book()
    book.add_metadata(
        None,
        "meta",
        "",
        {"refines": "#creator01", "property": "file-as", "content": "ハヤミネカオル"},
    )

    epub_io.set_book_creator_metadata(book, {"はやみねかおる": "勇岭薰"})

    metas = book.metadata.get(None, {}).get("meta") or []
    file_as = [
        m for m in metas
        if isinstance(m, (tuple, list)) and isinstance(m[1], dict)
        and m[1].get("property") == "file-as"
    ]
    assert file_as, "file-as 条目丢失"
    assert str(file_as[0][1].get("content")) == "勇岭薰"


def test_file_as_stored_as_element_text():
    """file-as 也可能存成元素文本而非 content 属性（真实 EPUB 两种都有）。"""
    book = _make_book()
    book.add_metadata(
        None,
        "meta",
        "ハヤミネカオル",
        {"refines": "#creator01", "property": "file-as"},
    )

    epub_io.set_book_creator_metadata(book, {"はやみねかおる": "勇岭薰"})

    metas = book.metadata.get(None, {}).get("meta") or []
    for m in metas:
        if isinstance(m, (tuple, list)) and isinstance(m[1], dict):
            if m[1].get("property") == "file-as":
                assert str(m[0]) == "勇岭薰", f"元素文本未改写: {m}"


def test_untouched_when_no_match():
    """翻译表里没有的条目不应被改动。"""
    book = _make_book(author="別の作者", illustrator="", publisher="")
    changed = epub_io.set_book_creator_metadata(book, {"はやみねかおる": "勇岭薰"})
    assert changed == 0

    creators = book.metadata["http://purl.org/dc/elements/1.1/"]["creator"]
    assert str(creators[0][0]) == "別の作者"


def test_empty_translations_is_noop():
    book = _make_book()
    assert epub_io.set_book_creator_metadata(book, {}) == 0


def test_none_book_is_safe():
    assert epub_io.set_book_creator_metadata(None, {"a": "b"}) == 0


def test_same_value_is_not_counted():
    """译名与原文相同时不计入改动。"""
    book = _make_book(author="勇岭薰", illustrator="", publisher="")
    changed = epub_io.set_book_creator_metadata(book, {"勇岭薰": "勇岭薰"})
    assert changed == 0


# --- 写盘验证 -------------------------------------------------------------


def test_saved_opf_has_chinese_metadata():
    """完整走 save_book，落盘的 OPF 里不能残留日文作者名。"""
    book = _make_book()
    book.add_metadata(
        None,
        "meta",
        "",
        {"refines": "#creator01", "property": "file-as", "content": "ハヤミネカオル"},
    )
    epub_io.set_book_creator_metadata(book, {"はやみねかおる": "勇岭薰", "講談社": "讲谈社"})

    ch = epub.EpubHtml(title="c", file_name="c.xhtml")
    ch.content = "<html><body><p>正文</p></body></html>"
    book.add_item(ch)
    book.toc = (ch,)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", ch]

    tmp = Path(tempfile.mkdtemp())
    try:
        out = tmp / "o.epub"
        epub_io.save_book(str(out), book, chinese_mode=True)
        with zipfile.ZipFile(out) as z:
            opf = z.read([n for n in z.namelist() if n.endswith(".opf")][0]).decode("utf-8")

        assert "勇岭薰" in opf
        assert "はやみねかおる" not in opf
        assert "ハヤミネカオル" not in opf, "file-as 仍残留日文"
        assert "讲谈社" in opf
        assert "村田四郎" in opf, "插画师被误改"
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


# --- 是否需要翻译的判断 --------------------------------------------------


def test_needs_translation_detects_kana():
    from backend.pipeline import _needs_translation

    assert _needs_translation("はやみねかおる")
    assert _needs_translation("ハヤミネカオル")


def test_needs_translation_detects_traditional():
    """纯汉字但用日文繁体字形的出版社名也要翻译。"""
    from backend.pipeline import _needs_translation

    assert _needs_translation("講談社")
    assert _needs_translation("小学館")


def test_needs_translation_skips_chinese():
    """已经是中文的不应再翻一遍，否则模型会自由发挥改坏。"""
    from backend.pipeline import _needs_translation

    assert not _needs_translation("讲谈社")
    assert not _needs_translation("勇岭薰")
    assert not _needs_translation("")


def test_needs_translation_skips_plain_kanji_name():
    """纯汉字人名（村田四郎）无法与中文区分，保守跳过。"""
    from backend.pipeline import _needs_translation

    assert not _needs_translation("村田四郎")


# --- pipeline 集成 --------------------------------------------------------


def _make_ctx(config=None, author="はやみねかおる", publisher="講談社"):
    """构造一个只含元数据相关状态的 PipelineContext。"""
    from backend.pipeline import PipelineContext

    book = _make_book(author=author, publisher=publisher)
    return PipelineContext(
        config=config or {},
        book=book,
        extra={
            "bibliography": {"title": "魔女的隐居之乡", "author": author, "publisher": publisher},
        },
    )


def test_build_text_plan_appends_metadata_texts():
    """作者/出版方必须被追加到待译列表末尾。

    这是修复的核心：元数据只有进入翻译链路才会被模型翻译，
    否则永远保持日文原文。
    """
    from backend.pipeline import BuildTextPlanStage
    from backend.book_translation_service import build_book_text_plan
    from bs4 import BeautifulSoup

    html = "<html><body><p>正文第一段</p></body></html>"
    soup = BeautifulSoup(html, "lxml")
    docs = [(None, soup, soup.find_all("p"))]

    ctx = _make_ctx()
    ctx.docs = docs
    ctx.toc_titles = []
    # 预置 text_plan，让 stage 只做追加逻辑
    ctx.book_service = type("S", (), {"build_text_plan": staticmethod(lambda d, t: build_book_text_plan(d, t))})()

    BuildTextPlanStage().process(ctx)

    span = ctx.extra.get("metadata_text_range")
    assert span, "未记录元数据待译范围"
    start, end = span
    assert end > start, "元数据未追加到待译列表"
    appended = ctx.texts[start:end]
    assert "はやみねかおる" in appended, f"作者未加入待译: {appended}"
    assert "講談社" in appended, f"出版方未加入待译: {appended}"


def test_build_text_plan_skips_chinese_metadata():
    """已是中文的元数据不应加入待译（避免重复翻译改坏）。"""
    from backend.pipeline import BuildTextPlanStage
    from backend.book_translation_service import build_book_text_plan
    from bs4 import BeautifulSoup

    soup = BeautifulSoup("<html><body><p>正文</p></body></html>", "lxml")
    ctx = _make_ctx(author="勇岭薰", publisher="讲谈社")
    ctx.docs = [(None, soup, soup.find_all("p"))]
    ctx.toc_bles = []
    ctx.toc_titles = []
    ctx.book_service = type("S", (), {"build_text_plan": staticmethod(lambda d, t: build_book_text_plan(d, t))})()

    BuildTextPlanStage().process(ctx)
    assert not ctx.extra.get("metadata_text_range"), "中文元数据被重复加入待译"


def test_apply_metadata_translations_writes_back():
    """FinalizeBookContentStage 必须把译文写回 OPF 与 bibliography。"""
    from backend.pipeline import FinalizeBookContentStage

    ctx = _make_ctx()
    # 模拟：正文 1 条 + 元数据 2 条（作者、出版方）
    ctx.texts = ["正文", "はやみねかおる", "講談社"]
    ctx.ordered_results = ["正文译文", "勇岭薰", "讲谈社"]
    ctx.extra["metadata_text_range"] = (1, 3)
    ctx.extra["metadata_text_fields"] = ["author", "publisher"]

    FinalizeBookContentStage._apply_metadata_translations(ctx)

    creators = ctx.book.metadata["http://purl.org/dc/elements/1.1/"]["creator"]
    assert "勇岭薰" in [str(e[0]) for e in creators]
    assert ctx.extra["bibliography"]["author"] == "勇岭薰"
    assert ctx.extra["bibliography"]["publisher"] == "讲谈社"


def test_apply_metadata_translations_rejects_non_chinese():
    """译文不含中文（模型返回解释或拒译）时应拒绝写入。"""
    from backend.pipeline import FinalizeBookContentStage

    ctx = _make_ctx()
    ctx.texts = ["正文", "はやみねかおる"]
    ctx.ordered_results = ["正文译文", "hayamine kaoru"]  # 无中文
    ctx.extra["metadata_text_range"] = (1, 2)
    ctx.extra["metadata_text_fields"] = ["author"]

    FinalizeBookContentStage._apply_metadata_translations(ctx)
    creators = ctx.book.metadata["http://purl.org/dc/elements/1.1/"]["creator"]
    assert "はやみねかおる" in [str(e[0]) for e in creators], "无中文译文被错误写入"


def test_apply_metadata_translations_rejects_too_long():
    """过长的译文多半是解释说明，不应写入。"""
    from backend.pipeline import FinalizeBookContentStage

    ctx = _make_ctx()
    ctx.texts = ["正文", "はやみねかおる"]
    ctx.ordered_results = ["正文译文", "这段文字的作者名字是勇岭薰老师，他是一位日本作家"]
    ctx.extra["metadata_text_range"] = (1, 2)
    ctx.extra["metadata_text_fields"] = ["author"]

    FinalizeBookContentStage._apply_metadata_translations(ctx)
    creators = ctx.book.metadata["http://purl.org/dc/elements/1.1/"]["creator"]
    assert "はやみねかおる" in [str(e[0]) for e in creators], "过长译文被错误写入"


def test_apply_metadata_translations_missing_results_is_safe():
    """译文数量不足时不崩、不改。"""
    from backend.pipeline import FinalizeBookContentStage

    ctx = _make_ctx()
    ctx.ordered_results = ["只有一条"]
    ctx.extra["metadata_text_range"] = (1, 3)
    ctx.extra["metadata_text_fields"] = ["author", "publisher"]

    FinalizeBookContentStage._apply_metadata_translations(ctx)  # 不应抛异常
    creators = ctx.book.metadata["http://purl.org/dc/elements/1.1/"]["creator"]
    assert "はやみねかおる" in [str(e[0]) for e in creators]


def test_finalize_stage_calls_metadata_apply():
    """`FinalizeBookContentStage.process` 必须真的调用写回逻辑。

    这条防的是「方法写好了但没接进流程」——前几轮改 QML 开关时
    就踩过这个坑（`run_writeback_pipeline` 写死默认值）。
    """
    import inspect

    from backend.pipeline import FinalizeBookContentStage

    src = inspect.getsource(FinalizeBookContentStage.process)
    assert "_apply_metadata_translations(ctx)" in src, (
        "process 未调用元数据写回，作者的翻译结果不会进入成品"
    )
