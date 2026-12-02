"""全仓编码完整性检查。

背景（真实缺陷）：
  translator.py 曾有三处中文被破坏成 `???`：
    - `raise RuntimeError("?????")`  ← 用户可见的取消提示，会显示成乱码
    - 两处 docstring
  这类损坏很隐蔽：Python 语法合法、测试全部通过，
  只有真实触发那条错误路径时用户才会看到 `?????`。

  根因是某次编辑用非 UTF-8 工具处理了文件。本测试把「全仓文本文件必须
  是合法 UTF-8 且不含已知乱码形态」固化为约束。

检测的四种形态：
1. `???` 占位符（编码转换失败的典型残留）
2. U+FFFD 替换字符
3. 中文被 UTF-8→GBK 误读后的 mojibake（如「测试」→「娴嬭瘯」）
4. 中文被 UTF-8→Latin-1/CP1252 误读后的 mojibake（如「测试」→「æµ‹è¯•」）
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {
    ".venv", "dist", "build", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".git", "node_modules",
}
SKIP_SUFFIXES = {
    ".pyc", ".pyo", ".exe", ".dll", ".so", ".pyd",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico",
    ".zip", ".epub", ".woff", ".ttf",
}

# UTF-8→GBK 误读后高频出现的字符。
#
# 注意：**单靠词表不可靠**。实测「日文残留」被误读成「鏃ユ枃娈嬬暀」，
# 其中没有一个字在上面的词表里。因此除了词表，还叠加一个结构特征检测。
_GBK_MOJIBAKE_HINTS = ("娴", "嬭", "瘯", "鏂囦欢", "娴嬭瘯", "鏃ヨ瘧", "锛", "銆", "鈥")

# GBK 误读的结构特征：UTF-8 的多字节序列被两两解释成 GBK 汉字后，
# 会大量产生「日语/繁体生僻字」与「日语片假名」混杂的串。
# 这里用「汉字中混入片假名」+「极低频 GBK 区汉字」两个信号。
_KANA_IN_HAN = re.compile(r"[\u4e00-\u9fff][\u30a0-\u30ff][\u4e00-\u9fff]")
# 「鏃」「娈」「嬬」「暀」这类字在正常中文里几乎不出现，
# 它们正是 UTF-8 字节被 GBK 两两解码的产物。
_GBK_RARE_CHARS = re.compile(r"[鏃鏂嬭瘯娈嬬暀閿鍒璇绔姝闁锛銆鈥]")

# UTF-8→Latin-1/CP1252 误读的典型字符
_LATIN1_HINTS = re.compile(r"[ÃÂâäåæçèéêëìíîïðñòóôõöøùúûüýþÿ]")
_HIGH_CTRL = re.compile(r"[\x80-\x9f]")


def _iter_text_files():
    """遍历需要检查的文本文件。

    刻意排除本文件自身：它必须包含 `???`、mojibake 样本与检测用字符集
    才能做自检，否则扫描器会把自身当成违规文件（这确实发生过）。
    """
    self_path = Path(__file__).resolve()
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if path.resolve() == self_path:
            continue
        yield path


def _looks_like_latin1_mojibake(line: str) -> bool:
    if len(line) < 6:
        return False
    hints = len(_LATIN1_HINTS.findall(line))
    ctrl = len(_HIGH_CTRL.findall(line))
    if ctrl >= 1 and hints >= 3:
        return True
    return len(line) >= 12 and hints / len(line) > 0.25


def test_all_text_files_are_valid_utf8():
    """全仓文本文件都必须是合法 UTF-8。

    非 UTF-8 文件在 Windows 上会被按 cp936 解码，中文直接变乱码。
    """
    broken = []
    for path in _iter_text_files():
        try:
            path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            broken.append(f"{path.relative_to(ROOT)}: {exc}")
    assert not broken, "以下文件不是合法 UTF-8：\n" + "\n".join(broken)


def test_no_question_mark_placeholders():
    """不得出现 `???` 占位符。

    回归点：translator.py 曾有 `raise RuntimeError("?????")`，
    用户取消翻译时会看到这个乱码提示，而测试完全不知情。
    """
    offenders = []
    for path in _iter_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            if "???" in line:
                offenders.append(f"{path.relative_to(ROOT)}:{line_no}: {line.strip()[:80]}")
    assert not offenders, "发现 ??? 乱码占位：\n" + "\n".join(offenders)


def test_no_replacement_characters():
    """不得出现 U+FFFD 替换字符（解码失败的产物）。"""
    offenders = []
    for path in _iter_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            if "\ufffd" in line:
                offenders.append(f"{path.relative_to(ROOT)}:{line_no}")
    assert not offenders, "发现 U+FFFD 替换字符：\n" + "\n".join(offenders)


def _looks_like_gbk_mojibake(line: str) -> bool:
    """判断一行是否像中文被 GBK 误读后的乱码。

    两条判据，命中任一即可：
    1. 命中已知的高频乱码字；
    2. 出现「汉字夹片假名」这种中文里不该有的结构，且伴随低频 GBK 区汉字。
    """
    if any(hint in line for hint in _GBK_MOJIBAKE_HINTS):
        return True
    rare = len(_GBK_RARE_CHARS.findall(line))
    if rare >= 2:
        return True
    return bool(_KANA_IN_HAN.search(line)) and rare >= 1


def test_no_gbk_mojibake():
    """不得出现中文被 GBK 误读后的乱码。"""
    offenders = []
    for path in _iter_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            if _looks_like_gbk_mojibake(line):
                offenders.append(
                    f"{path.relative_to(ROOT)}:{line_no}: {line.strip()[:60]}"
                )
    assert not offenders, "发现 GBK 型 mojibake：\n" + "\n".join(offenders)


def test_no_latin1_mojibake():
    """不得出现中文被 Latin-1/CP1252 误读后的乱码。"""
    offenders = []
    for path in _iter_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            if _looks_like_latin1_mojibake(line):
                offenders.append(
                    f"{path.relative_to(ROOT)}:{line_no}: {line.strip()[:60]}"
                )
    assert not offenders, "发现 Latin-1 型 mojibake：\n" + "\n".join(offenders)


@pytest.mark.parametrize(
    "sample",
    [
        "测试中文内容".encode("utf-8").decode("latin-1"),
        "测试中文内容".encode("utf-8").decode("cp1252", errors="replace"),
    ],
)
def test_detector_catches_latin1_mojibake(sample: str):
    """检测器自检：真实 mojibake 样本必须被识别。

    没有这个自检，检测器可能因为阈值过松而永远返回「没问题」。
    """
    assert _looks_like_latin1_mojibake(sample)


def test_detector_does_not_flag_normal_chinese():
    """检测器不能对正常中文误报。"""
    for normal in ("这是一段正常的中文文本，用于验证不误报。", "翻译已取消", "日文残留"):
        assert not _looks_like_latin1_mojibake(normal), normal


def test_detector_catches_gbk_mojibake():
    """GBK 型 mojibake 检测必须有效。

    回归点：词表最初只收了「娴嬭瘯」等，但「日文残留」误读成
    「鏃ユ枃娈嬬暀」时一个都没命中——说明词表不可靠，必须叠加结构检测。
    """
    samples = [
        "娴嬭瘯鏂囦欢",                                              # 测试文件
        "日文残留".encode("utf-8").decode("gbk", errors="replace"),   # 真实误读
        "鏃ユ枃娈嬬暀",                                              # 上面那条的具体形态
    ]
    for sample in samples:
        assert _looks_like_gbk_mojibake(sample), repr(sample)


def test_gbk_detector_does_not_flag_normal_text():
    """GBK 检测器不得对正常中文/日文误报。"""
    for normal in (
        "这是一段正常的中文文本，用于验证不误报。",
        "翻译已取消",
        "日文残留与术语表",
        "カタカナのテキスト",           # 纯日文片假名
        "中文里带カタカナ的混排",        # 中英日混排（正常引用）
    ):
        assert not _looks_like_gbk_mojibake(normal), normal
