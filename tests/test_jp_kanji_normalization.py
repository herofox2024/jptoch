"""日文汉字字形归一的守护测试。

背景（真实缺陷）：
  残留检查只认假名（JAPANESE_KANA_RE = [ぁ-んァ-ヶ...]），
  **汉字字形完全在检查范围之外**。实测《亡灵夜行》：模型把
  「夢水」「亜衣」「聡」等日本新字体直接写进译文，
  「夢水」出现 84 处，一处都没被拦住——只能靠人工发现。

改动：
  新增 jp_kanji_map（日→简差异字表，str.translate 实现）
  并在 postprocess_translation 里调用，且**跳过 [[ja:...]] 授权引用**
  （双语块的日文原文要留给读者看，不能转）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "experimental" / "qml_v4"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import jp_kanji_map
import translation_quality as tq


# --- 映射表 ---------------------------------------------------------------


def test_table_covers_common_variants():
    cases = {
        "夢": "梦", "亜": "亚", "聡": "聪", "桜": "樱",
        "気": "气", "沢": "泽", "鉄": "铁", "読": "读",
        "歩": "步", "単": "单", "転": "转", "済": "济",
    }
    for src, expected in cases.items():
        assert jp_kanji_map.to_simplified(src) == expected, f"{src} 未转成 {expected}"


def test_same_form_characters_untouched():
    """中日同形的字不能被误转，否则会把正常简体改坏。"""
    # 这些字在规范简体中文里就写作同一字形
    for ch in "文字日本学校理性春秋雨":
        assert jp_kanji_map.to_simplified(ch) == ch, f"同形字 {ch} 被误转"


def test_out_of_table_chars_untouched():
    """表里没有的字原样保留——不做猜测性替换。"""
    text = "峠を込めて凪ぐ"
    assert jp_kanji_map.to_simplified(text) == text


def test_table_has_no_identity_entries():
    """日=简 的条目是噪音，不该存在。"""
    identity = [k for k, v in jp_kanji_map.JP_TO_SIMP.items() if k == v]
    assert not identity, f"存在无意义条目: {identity}"


def test_table_size_reasonable():
    s = jp_kanji_map.stats()
    assert s["mapping"] >= 100, "表规模异常偏小，可能整理不完整"
    assert s["kokiji"] > 0


# --- 翻译流程集成 ---------------------------------------------------------


def test_postprocess_converts_kanji_shapes():
    out = tq.postprocess_translation("テスト", "夢水清志郎と亜衣。")
    assert "梦水清志郎" in out and "亚衣" in out


def test_postprocess_preserves_bilingual_source():
    """双语块的日文原文必须原样保留（含日式汉字）。"""
    dst = "原文：浅き夢見じ酔ひもせず\n译文：花虽芬芳终凋零，此世何人得长生。"
    out = tq.postprocess_translation("十一月十日。", dst)
    assert "夢" in out, "双语块原文里的「夢」被误转了"
    assert "[[ja:" in out or "原文：" in out

    # 还原授权标记后仍应含原字形
    revealed = tq.reveal_authorized_japanese_spans(out)
    assert "夢" in revealed


def test_postprocess_handles_no_text():
    assert tq.postprocess_translation("x", "") == ""
    assert tq.postprocess_translation("x", None) == ""


def test_normalize_only_touches_non_authorized_parts():
    """同一文本里：中文部分转，[[ja:]] 部分不转。"""
    text = "始夢[[ja:浅き夢見じ]]終夢"
    out = tq.normalize_japanese_kanji_shapes(text)
    assert "始梦" in out and "終梦" in out, "中文部分未转"
    assert "浅き夢見じ" in out, "授权引用被改了"


# --- 性能 -----------------------------------------------------------------


def test_translation_cost_is_negligible():
    """整本规模的转换应在毫秒级完成（成本只与文本长度有关）。"""
    import time

    book = "夢水清志郎と亜衣が聡明に話す。" * 5000      # 约 13 万字符
    t0 = time.perf_counter()
    out = jp_kanji_map.to_simplified(book)
    elapsed = time.perf_counter() - t0

    assert "梦水" in out and "亚衣" in out
    assert elapsed < 1.0, f"转换耗时过长: {elapsed:.3f}s（{len(book)} 字符）"


# --- 叠字符号「々」 ---------------------------------------------------------


def test_iteration_mark_expanded():
    """「々」必须展开成重复的前一个字。

    真实故障（《ハワイ幽霊城の謎》）：「木々高太郎」在残留检查里被判成
    `kana_free_japanese_residue`（无假名的日文残留），两次重译都被拦，
    整本无法保存。中文不用叠字符号。
    """
    assert jp_kanji_map.to_simplified("木々高太郎") == "木木高太郎"
    assert jp_kanji_map.to_simplified("次々") == "次次"
    assert jp_kanji_map.to_simplified("早々") == "早早"


def test_iteration_mark_clears_blocking():
    out = tq.postprocess_translation("x", "木々高太郎和甲贺三郎")
    result = tq.classify_japanese_residue(out)
    assert not result["blocking"], f"仍被拦截: {result}"


def test_plain_text_without_mark_untouched():
    """没有「々」的文本行为不变。"""
    assert jp_kanji_map.to_simplified("人人均平安") == "人人均平安"
