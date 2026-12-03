"""专名简繁混用检测 + EPUB 元数据本地化的回归测试。

背景（真实故障，《彼女が追ってくる》中译本）：
  同一角色「山縣」在 115 处译成简体「山县」，却在参与者名单等 5 处
  保留日文繁体「山縣」。根因是术语表没覆盖名单式段落。

  另外，该译本保存后 dc:language 仍残留 ja，dc:title 仍是日文书名，
  阅读器书架上会把译本当外文书显示。
"""

from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "experimental" / "qml_v4")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import translation_quality as tq


# --- 简繁混用检测 ---------------------------------------------------------


def test_mixed_traditional_simplified_detected():
    """同一专名同时出现繁简两种写法 → 必须检出。

    真实形态：「山县」115 处 + 「山縣」5 处。
    """
    text = "山县一二三走了过来。" * 20 + "横滨稀有金属社长，山縣一二三。"
    warning = tq.name_variant_warning([text])
    assert warning is not None
    assert warning["kind"] == "traditional_simplified_mix"
    item = warning["findings"][0]
    assert item["traditional"] == "縣"
    assert item["simplified"] == "县"
    assert item["trad_count"] == 1
    assert item["simp_count"] == 20


def test_consistent_simplified_passes():
    """只用简体 → 不应告警。"""
    assert tq.name_variant_warning(["山县一二三走了过来。" * 30]) is None


def test_consistent_traditional_passes():
    """全书统一用繁体的风格选择不应告警。

    回归点：若只按「出现繁体就报」，会把刻意保留日文原名的译本误判。
    判据必须是「两种写法同时存在」。
    """
    assert tq.name_variant_warning(["山縣一二三走了过来。" * 30]) is None


def test_empty_input_is_safe():
    assert tq.name_variant_warning([]) is None
    assert tq.name_variant_warning([""]) is None
    assert tq.find_traditional_name_variants("") == []


def test_message_names_the_characters():
    """告警要指出具体是哪个字形，方便直接定位修改。"""
    text = "山县" * 10 + "山縣"
    w = tq.name_variant_warning([text])
    assert w is not None
    assert "縣" in w["message"]
    assert "县" in w["message"]


def test_multiple_variant_pairs_detected():
    """多组混用要全部报出。"""
    text = "山县" * 5 + "山縣" + "东条" * 5 + "東条"
    w = tq.name_variant_warning([text])
    assert w is not None
    chars = {item["traditional"] for item in w["findings"]}
    assert "縣" in chars
    assert "東" in chars


def test_does_not_flag_normal_body_text():
    """正文里的正常用字不应误报。

    只有「繁简两形同时出现」才报，单独出现的繁体字不动。
    """
    normal = "他走了过去，看见一座山县。"  # 只有一个 县
    assert tq.name_variant_warning([normal]) is None


# --- 元数据本地化 ---------------------------------------------------------


def _write_and_reload(tmp_path: Path, title: str, languages):
    """构造带指定元数据的 EPUB，走真实保存路径后重新读取。"""
    from ebooklib import epub

    import epub_io

    book = epub.EpubBook()
    book.set_identifier("test-001")
    book.set_title(title)
    book.set_language("ja")
    book.metadata.setdefault("http://purl.org/dc/elements/1.1/", {})["language"] = [
        (lang, None) for lang in languages
    ]

    ch = epub.EpubHtml(title="第一章", file_name="c1.xhtml", lang="ja")
    ch.content = "<html><body><p>テスト</p></body></html>"
    book.add_item(ch)
    book.toc = (ch,)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", ch]

    src = tmp_path / "in.epub"
    epub.write_epub(str(src), book, {})

    book2 = epub_io.load_book(str(src))
    epub_io._apply_reading_direction_to_book(book2, chinese_mode=True)
    epub_io.set_book_title_metadata(book2, title)

    out = tmp_path / "out.epub"
    epub_io.save_book(str(out), book2, chinese_mode=True)
    return out


def test_language_collapses_to_single_zh_cn(tmp_path: Path):
    """保存后 dc:language 必须折叠成一条 zh-CN。

    回归点：原书常同时带 <dc:language>ja</dc:language> 和
    <dc:language>zh</dc:language>，ebooklib 的 set_language 只改第一条，
    会残留 ja，导致阅读器仍把译本当外文书。
    """
    out = _write_and_reload(tmp_path, "她追了过来", ["ja", "zh"])
    with zipfile.ZipFile(out) as z:
        opf = z.read([n for n in z.namelist() if n.endswith(".opf")][0]).decode("utf-8")
    langs = re.findall(r"<dc:language[^>]*>(.*?)</dc:language>", opf)
    assert langs == ["zh-CN"], f"期望单条 zh-CN，实际 {langs}"


def test_title_metadata_is_localized(tmp_path: Path):
    """保存后 dc:title 必须是传入的中文书名。"""
    out = _write_and_reload(tmp_path, "她追了过来（祥传社文库）", ["ja", "zh"])
    with zipfile.ZipFile(out) as z:
        opf = z.read([n for n in z.namelist() if n.endswith(".opf")][0]).decode("utf-8")
    title = re.search(r"<dc:title[^>]*>(.*?)</dc:title>", opf, re.S)
    assert title and title.group(1) == "她追了过来（祥传社文库）"


def test_no_japanese_language_left_behind(tmp_path: Path):
    """不得残留任何 ja 语言标记。"""
    out = _write_and_reload(tmp_path, "测试书名", ["ja"])
    with zipfile.ZipFile(out) as z:
        opf = z.read([n for n in z.namelist() if n.endswith(".opf")][0]).decode("utf-8")
    assert ">ja<" not in opf, opf[:500]


def test_saved_epub_is_readable(tmp_path: Path):
    """保存后的文件必须仍是合法 EPUB，且 mimetype 未压缩放在首位。"""
    out = _write_and_reload(tmp_path, "她追了过来", ["ja", "zh"])
    with zipfile.ZipFile(out) as z:
        assert z.testzip() is None
        first = z.infolist()[0]
        assert first.filename == "mimetype"
        assert first.compress_type == zipfile.ZIP_STORED
