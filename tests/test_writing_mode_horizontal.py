"""竖排/横排转换的回归测试。

背景（真实故障，用户实测文石 Boox）：
  从竖排日文原书翻译出的中文 EPUB，在阅读器上仍显示为竖排。

  根因：日文原版每个 HTML 都硬编码

      <style type="text/css">body{writing-mode:vertical-rl}</style>

  而 `_apply_reading_direction_to_book` 只改了 OPF 的
  `primary-writing-mode` / `page-progression-direction`。
  **HTML 内联样式的优先级高于 OPF 元数据**，阅读器仍按竖排渲染。

  修复：`save_book` 写出文件后，直接改写 ZIP 内所有文本文件的
  `writing-mode`（见 `_rewrite_epub_writing_mode`）。

测试为什么以 ZIP 字节为主而非 book 对象：
  ebooklib 把 HTML 读成 `EpubHtml` 时，`get_content()` 会用模板重建文档，
  内联 <style> 被丢弃；只有读成 `EpubItem`（纯字节）时才原样保留。
  真实日文 EPUB 常是后者。因此断言必须落在**落盘后的 ZIP 内容**上，
  这样无论 ebooklib 走哪条路径，检查的都是用户真正拿到的文件。
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import epub_io

CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="EPUB/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


def _doc(index: int = 0, *, mode: str = "vertical-rl", spacing: str = "") -> str:
    """构造正文文档，格式贴合真实日文竖排 EPUB。"""
    return (
        "<!DOCTYPE html>\n\n"
        '<html lang="en" xml:lang="en" xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops">\n'
        "<head>\n"
        '<meta charset="utf-8"/>\n'
        f"<title>第{index + 1}章</title>\n"
        f'<style type="text/css">body{{writing-mode{spacing}:{mode}}}a{{text-decoration:none}}</style>\n'
        "</head>\n"
        f'<body><p id="p{index}">第{index + 1}章的正文内容。</p>\n'
        "</body>\n"
        "</html>"
    )


def _build_epub(tmp_path: Path, docs: dict[str, str], *, name: str = "src.epub") -> Path:
    """直接写 ZIP 构造 EPUB。"""
    manifest = []
    spine = []
    for i, fname in enumerate(docs):
        manifest.append(
            f'<item href="{fname}" id="id{i}" media-type="application/xhtml+xml"/>'
        )
        spine.append(f'<itemref idref="id{i}"/>')

    opf = f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="id" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">test-book</dc:identifier>
    <dc:title>竖排测试</dc:title>
    <dc:language>ja</dc:language>
    <meta name="primary-writing-mode" content="vertical-rl"/>
  </metadata>
  <manifest>
    {chr(10).join(manifest)}
  </manifest>
  <spine page-progression-direction="rtl">
    {chr(10).join(spine)}
  </spine>
</package>
"""

    path = tmp_path / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER_XML)
        z.writestr("EPUB/content.opf", opf)
        for fname, html in docs.items():
            z.writestr(f"EPUB/{fname}", html)
    return path


def _modes(path: Path) -> dict[str, str]:
    """读出 ZIP 内每个文本文件的 writing-mode 值。"""
    out: dict[str, str] = {}
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            if not n.lower().endswith((".xhtml", ".html", ".htm", ".css")):
                continue
            raw = z.read(n).decode("utf-8", "replace")
            if "writing-mode" in raw:
                i = raw.find("writing-mode")
                out[n] = raw[i: i + 28]
    return out


# --- 核心：改写器本身（直接作用于 ZIP 字节）-------------------------------


def test_rewriter_turns_vertical_into_horizontal(tmp_path: Path):
    """直接调用改写器：vertical-rl → horizontal-tb。"""
    src = _build_epub(tmp_path, {f"c{i}.xhtml": _doc(i) for i in range(3)})

    changed = epub_io._rewrite_epub_writing_mode(str(src), chinese_mode=True)
    assert changed == 3, f"应改写 3 个文件，实际 {changed}"

    modes = _modes(src)
    assert modes, "改写后应仍含 writing-mode"
    for name, value in modes.items():
        assert "vertical" not in value, f"{name} 仍竖排：{value}"
        assert "horizontal-tb" in value, f"{name} 未改横排：{value}"


def test_rewriter_keeps_vertical_when_not_chinese(tmp_path: Path):
    """chinese_mode=False（保留日文排版）时不应改动。"""
    src = _build_epub(tmp_path, {"c0.xhtml": _doc(0)})
    changed = epub_io._rewrite_epub_writing_mode(str(src), chinese_mode=False)
    assert changed == 0
    assert any("vertical-rl" in v for v in _modes(src).values())


def test_rewriter_normalizes_all_spellings(tmp_path: Path):
    """不同写法（含空格的、vertical-lr）都要归一。"""
    docs = {
        "s0.xhtml": _doc(0, mode="vertical-rl"),
        "s1.xhtml": _doc(1, mode="vertical-rl", spacing="  "),
        "s2.xhtml": _doc(2, mode="vertical-lr"),
    }
    src = _build_epub(tmp_path, docs)
    changed = epub_io._rewrite_epub_writing_mode(str(src), chinese_mode=True)
    assert changed == 3, changed

    with zipfile.ZipFile(src) as z:
        for n in z.namelist():
            if n.lower().endswith((".xhtml", ".html")):
                assert "vertical" not in z.read(n).decode("utf-8", "replace"), n


def test_rewriter_is_idempotent(tmp_path: Path):
    """已改写过的文件再跑一次应返回 0。"""
    src = _build_epub(tmp_path, {"c0.xhtml": _doc(0)})
    assert epub_io._rewrite_epub_writing_mode(str(src), chinese_mode=True) == 1
    assert epub_io._rewrite_epub_writing_mode(str(src), chinese_mode=True) == 0


def test_rewriter_preserves_epub_structure(tmp_path: Path):
    """改写后 mimetype 必须仍是第一个条目且不压缩。"""
    src = _build_epub(tmp_path, {"c0.xhtml": _doc(0)})
    epub_io._rewrite_epub_writing_mode(str(src), chinese_mode=True)

    with zipfile.ZipFile(src) as z:
        assert z.testzip() is None
        first = z.infolist()[0]
        assert first.filename == "mimetype"
        assert first.compress_type == zipfile.ZIP_STORED
        assert z.read("mimetype").decode() == "application/epub+zip"


def test_rewriter_preserves_text(tmp_path: Path):
    """改写样式不能影响正文内容。"""
    import re

    src = _build_epub(tmp_path, {f"c{i}.xhtml": _doc(i) for i in range(2)})

    def body_text(p: Path) -> str:
        t = ""
        with zipfile.ZipFile(p) as z:
            for n in sorted(z.namelist()):
                if n.lower().endswith((".xhtml", ".html")):
                    raw = z.read(n).decode("utf-8", "replace")
                    m = re.search(r"<body[^>]*>(.*?)</body>", raw, re.S | re.I)
                    t += re.sub(r"<[^>]+>", "", m.group(1) if m else raw)
        return re.sub(r"\s+", "", t)

    before = body_text(src)
    epub_io._rewrite_epub_writing_mode(str(src), chinese_mode=True)
    assert body_text(src) == before


def test_rewriter_skips_book_without_writing_mode(tmp_path: Path):
    """不含 writing-mode 的书不应被凭空添加样式。"""
    docs = {
        "c0.xhtml": (
            '<html xmlns="http://www.w3.org/1999/xhtml">'
            "<head><title>无样式</title></head><body><p>正文</p></body></html>"
        )
    }
    src = _build_epub(tmp_path, docs)
    assert epub_io._rewrite_epub_writing_mode(str(src), chinese_mode=True) == 0
    with zipfile.ZipFile(src) as z:
        for n in z.namelist():
            if n.lower().endswith((".xhtml", ".html")):
                assert "writing-mode" not in z.read(n).decode("utf-8", "replace")


def test_rewriter_handles_broken_file(tmp_path: Path):
    """损坏的 EPUB 不应抛异常，返回 0。"""
    broken = tmp_path / "broken.epub"
    broken.write_bytes(b"not a zip at all")
    assert epub_io._rewrite_epub_writing_mode(str(broken), chinese_mode=True) == 0


# --- save_book 集成：落盘结果必须无竖排 -----------------------------------


def test_save_book_output_has_no_vertical(tmp_path: Path):
    """完整走 save_book，落盘文件里不应再有 vertical-rl。"""
    src = _build_epub(tmp_path, {f"c{i}.xhtml": _doc(i) for i in range(3)})
    book = epub_io.load_book(str(src))
    out = tmp_path / "out.epub"
    epub_io.save_book(str(out), book, chinese_mode=True)

    with zipfile.ZipFile(out) as z:
        vertical = 0
        for n in z.namelist():
            if not n.lower().endswith((".html", ".xhtml")):
                continue
            raw = z.read(n).decode("utf-8", "replace")
            if "vertical-rl" in raw or "vertical-lr" in raw:
                vertical += 1
    assert vertical == 0, f"写出文件仍含竖排：{vertical} 个"


def test_save_book_opf_declares_horizontal(tmp_path: Path):
    """OPF 元数据也要是横排，两层设置必须一致。"""
    src = _build_epub(tmp_path, {"c0.xhtml": _doc(0)})
    book = epub_io.load_book(str(src))
    out = tmp_path / "out.epub"
    epub_io.save_book(str(out), book, chinese_mode=True)

    with zipfile.ZipFile(out) as z:
        opf = z.read([n for n in z.namelist() if n.endswith(".opf")][0]).decode("utf-8")
    assert 'content="horizontal-lr"' in opf
    assert 'page-progression-direction="ltr"' in opf


def test_save_book_original_mode_does_not_force_horizontal(tmp_path: Path):
    """chinese_mode=False 时不得把竖排改成横排。"""
    src = _build_epub(tmp_path, {"c0.xhtml": _doc(0)})
    book = epub_io.load_book(str(src))
    out = tmp_path / "out.epub"
    epub_io.save_book(str(out), book, chinese_mode=False)

    # 无论 ebooklib 是否保留内联 style，都不应出现 horizontal-tb
    for name, value in _modes(out).items():
        assert "horizontal" not in value, f"{name} 被误改为横排：{value}"
