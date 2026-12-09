"""和歌 / 俳句 / 字谜双语保留的回归测试。

背景（真实故障）：

  《歌人侦探定家·贰》是百人一首推理小说，谜题完全建立在和歌的
  「读音与字形」上。原来的翻译流程把和歌整体译成中文：

      原文：よにあふさかの せきはゆるさじ
      译文：世中逢坂关，岂容君通过

  于是正文里「四句的『ふる』是『世に経る』与『長雨が降る』的挂词」
  这类解释完全失去依托——中文译文里根本没有「ふる」这个假名，
  读者无从推理。

  修法分三步：
    1. 提示词要求模型对这类文本输出「原文：/译文：」双语格式；
    2. 后处理把「原文：」行的日文标记成 [[ja:…]]，让残留检查放行；
    3. 写回成品前把标记还原成纯文本。

  为什么不用「语义判断是不是字谜」自动放行：
  实测 237 本、122 万段，「纯假名+引号」这类近似判据准确率只有 47%——
  真正的日文对白漏译与字谜在文本形态上无法区分。
  而「原文：/译文：」是模型按固定指令产生的结构标记，判定是确定性的。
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


WAKA = "よにあふさかの せきはゆるさじ"
WAKA_ZH = "世中逢坂关，岂容君通过"
BLOCK = f"原文：{WAKA}\n译文：{WAKA_ZH}"


# --- 标记 ---------------------------------------------------------------


def test_bilingual_block_is_marked():
    """「原文：」行必须被标记为授权引用。"""
    marked = tq.mark_bilingual_verse_spans(BLOCK)
    assert marked.startswith("[[ja:")
    assert "]]# " not in marked
    assert "[[" in marked and "]]" in marked


def test_translation_line_is_preserved():
    """「译文：」行是中文，保持原样。"""
    marked = tq.mark_bilingual_verse_spans(BLOCK)
    assert f"译文：{WAKA_ZH}" in marked


def test_plain_chinese_untouched():
    """普通中文不受影响。"""
    plain = "十一月十日。"
    assert tq.mark_bilingual_verse_spans(plain) == plain


def test_plain_text_without_marker():
    """不含「原文」的文本原样返回。"""
    text = "这是一段普通译文，没有双语块。"
    assert tq.mark_bilingual_verse_spans(text) == text


def test_marking_is_idempotent():
    """重复标记不应套多层 [[ja:]]。"""
    once = tq.mark_bilingual_verse_spans(BLOCK)
    twice = tq.mark_bilingual_verse_spans(once)
    assert twice.count("[[ja:") == 1


def test_empty_input_safe():
    assert tq.mark_bilingual_verse_spans("") == ""
    assert tq.mark_bilingual_verse_spans(None) == ""


# --- 残留检测放行 -------------------------------------------------------


def test_marked_block_passes_residue_check():
    """标记后不能被判成未翻译日文。"""
    marked = tq.mark_bilingual_verse_spans(BLOCK)
    assert not tq.has_blocking_japanese_residue(marked)


def test_unmarked_block_passes_via_structure():
    """未标记的双语块也要放行——按「原文 + 译文」结构识别。

    早期只靠 ``[[ja:…]]`` 标记放行，但写回文档时标记会被还原成纯文本，
    保存前的扫描读的是还原之后的文档树，标记已经不存在。
    因此 `is_bilingual_verse_block` 必须独立于标记工作。

    实测《歌人侦探定家·贰》第九章即因这条缺失导致整本书无法保存。
    """
    assert not tq.has_blocking_japanese_residue(BLOCK)
    assert tq.is_bilingual_verse_block(BLOCK)


def test_real_leak_still_blocked():
    """真正的日文对白漏译仍要拦截，不能被这条规则顺带放过。"""
    for text in ["「どういうことよ？」", "そうしましょう。", "学校へ行きます", "ありがとう"]:
        assert tq.has_blocking_japanese_residue(text), f"真漏译被放过了: {text}"


# --- 写回还原 -----------------------------------------------------------


def test_reveal_restores_original_text():
    """写回成品时要还原成纯文本，不能让标记泄漏。"""
    marked = tq.mark_bilingual_verse_spans(BLOCK)
    final = tq.reveal_authorized_japanese_spans(marked)

    assert "[[ja:" not in final
    assert "]]" not in final
    assert WAKA in final, "原文丢失"
    assert WAKA_ZH in final, "译文丢失"


def test_reveal_is_noop_without_marker():
    text = "普通的中文句子。"
    assert tq.reveal_authorized_japanese_spans(text) == text


def test_clean_node_translation_reveals_markers():
    """写回文档的最后一环必须还原标记，否则 [[ja:]] 会出现在成品里。

    这条防的是「函数写好了但没接进流程」——只测 reveal_* 本身
    无法发现调用点被删掉。
    """
    from backend.book_translation_service import _clean_node_translation

    class Tag:
        name = "p"

    marked = tq.mark_bilingual_verse_spans(BLOCK)
    result = _clean_node_translation(
        original="x",
        translated=marked,
        mode="single",
        tag=Tag(),
        toc_title_set=set(),
        clean_title=lambda v: v,
        looks_like_refusal=lambda v: False,
    )

    assert result is not None
    assert "[[ja:" not in result, f"标记泄漏到成品: {result!r}"
    assert WAKA in result


def test_reveal_and_strip_are_opposite():
    """strip 用于检测（删内容），reveal 用于输出（留内容）——不能混用。"""
    marked = tq.mark_bilingual_verse_spans(BLOCK)
    stripped = tq.strip_authorized_japanese_spans(marked)
    revealed = tq.reveal_authorized_japanese_spans(marked)

    assert WAKA not in stripped, "检测路径应删掉原文"
    assert WAKA in revealed, "输出路径应保留原文"


# --- 端到端 -------------------------------------------------------------


def test_postprocess_marks_bilingual_verse():
    """翻译流程的 postprocess 会自动完成标记。"""
    out = tq.postprocess_translation(WAKA, BLOCK)
    assert "[[ja:" in out
    assert not tq.has_blocking_japanese_residue(out)


def test_postprocess_keeps_normal_translation_clean():
    out = tq.postprocess_translation("十一月十日。", "十一月十日。")
    assert "[[" not in out


def test_full_lifecycle_no_leak_and_no_block():
    """完整生命周期：生成 → 标记 → 检测放行 → 输出还原。"""
    out = tq.postprocess_translation(WAKA, BLOCK)

    # 检测阶段：放行
    assert not tq.has_blocking_japanese_residue(out)

    # 输出阶段：标记还原、原文与译文都在
    final = tq.reveal_authorized_japanese_spans(out)
    assert "[[ja:" not in final
    assert WAKA in final
    assert WAKA_ZH in final


# --- 扫描阶段识别（真实故障）------------------------------------------
#
# 翻译阶段把原文标记成 [[ja:…]]，但写回文档时为避免标记泄漏又还原成了
# 纯文本；保存前的残留扫描读的是**写回之后**的文档树，标记已经没了。
# 结果：期望的双语输出被判成 high 风险并阻止保存。
# 实测《歌人侦探定家·贰》9 处和歌全部卡在这里，书根本存不下来。


def test_bilingual_block_requires_translation_line():
    """必须有两行以上，且末行是中文译文。"""
    assert tq.is_bilingual_verse_block("こひしくば　たづねきてみよ\n译文：若你心念我")
    assert not tq.is_bilingual_verse_block("こひしくば　たづねきてみよ")


def test_single_line_japanese_is_not_bilingual():
    """单行日文绝不能被当成双语块——这是最常见的漏译形态。"""
    for text in ["たづねきてみよ", "ありがとう", "どういうことよ"]:
        assert not tq.is_bilingual_verse_block(text), f"单行日文被判成双语块: {text}"


def test_translation_line_must_contain_chinese():
    """末行必须有中文汉字，否则不是译文。

    防「日文\\n日文」被判成双语块——两行都纯日文说明完全没翻译。
    """
    assert not tq.is_bilingual_verse_block("たづねきてみよ\nありがとう")
    assert not tq.is_bilingual_verse_block("たづねきてみよ\n译文：")


def test_translation_line_must_not_echo_original():
    """译文行若只是照抄原文，说明没译。"""
    assert not tq.is_bilingual_verse_block("たづねきてみよ\n译文：たづねきてみよ")
    assert not tq.is_bilingual_verse_block("いさよひのころ\n译文：いさよひのころ")


def test_original_line_must_contain_kana():
    """原文行必须含假名，纯中文不算被引用的日文原文。"""
    assert not tq.is_bilingual_verse_block("这是中文\n译文：这是译文")


def test_bilingual_block_rejects_pure_japanese():
    """整段纯日文（没有中文译文行）不是双语块——那是漏译。"""
    assert not tq.is_bilingual_verse_block("「どういうことよ？」")
    assert not tq.is_bilingual_verse_block("ありがとう")
    assert not tq.is_bilingual_verse_block("そうしましょう。")


def test_bilingual_block_rejects_untranslated_echo():
    """译文行如果只是把原文抄一遍，不算已翻译。"""
    assert not tq.is_bilingual_verse_block("たづねきてみよ\n译文：たづねきてみよ")


def test_bilingual_block_requires_japanese_original():
    """原文行必须含假名，纯中文件不算。"""
    assert not tq.is_bilingual_verse_block("这是中文\n译文：这也是中文")


def test_bilingual_block_accepts_prefixed_form():
    """带「原文：」前缀的形式也要认。"""
    assert tq.is_bilingual_verse_block("原文：こひしくば\n译文：若你心念我")


def test_real_waka_from_report_is_recognized():
    """用报告中 8 处真实和歌验证——它们当时全部被拦。"""
    cases = [
        "こひしくば　たづねきてみよ　しめぢがはら　そのしもつきの　いさよひのころ\n"
        "译文：若你心念我，便来寻我吧——在标茅原，在那霜月十六夜前后",
        "夜をこめて　とりのそら音は　はかるとも\n"
        "译文：趁夜而来，纵然那鸡鸣是假声",
        "君がため　春の野に出でて　若菜摘む\n"
        "译文：为君故，春野采嫩菜",
    ]
    for text in cases:
        assert tq.is_bilingual_verse_block(text), f"未识别: {text[:30]}"


def test_residue_scan_skips_bilingual_blocks():
    """残留扫描必须跳过双语块，但仍拦真漏译。

    这条防的是「函数写好了但没接进扫描流程」。
    """
    from bs4 import BeautifulSoup

    from backend.book_translation_service import scan_japanese_residue_in_docs

    html = """<html><body>
    <p>十一月十日。</p>
    <p>こひしくば　たづねきてみよ　しめぢがはら
译文：若你心念我，便来寻我</p>
    <p>「どういうことよ？」</p>
    </body></html>"""

    soup = BeautifulSoup(html, "lxml")
    docs = [(None, soup, soup.find_all("p"))]
    scan = scan_japanese_residue_in_docs(docs)

    assert scan.blocking_total == 1, (
        f"应只拦 1 处真漏译，实际 {scan.blocking_total} 处：{scan.blocking_samples}"
    )
    assert "どういうことよ" in str(scan.blocking_samples)


# --- 提示词 -------------------------------------------------------------


def test_verse_rules_constant_exists():
    """兜底规则必须存在（自定义模板丢失时靠它）。"""
    from translator import DEFAULT_BATCH_VERSE_RULES

    assert "原文：" in DEFAULT_BATCH_VERSE_RULES
    assert "译文：" in DEFAULT_BATCH_VERSE_RULES


def test_yaml_has_verse_rules():
    """YAML 模板要包含和歌规则与占位符。"""
    import yaml

    data = yaml.safe_load(
        (ROOT / "dict" / "system_prompt_hq_format.yaml").read_text(encoding="utf-8")
    )
    assert "optional_verse_rules" in data
    assert "原文：" in data["optional_verse_rules"]
    assert "{{{optional_verse_rules}}}" in data["system_prompt_template"]


def test_verse_rule_mentions_waka_keywords():
    """规则要覆盖和歌、俳句、字谜等场景。"""
    from translator import DEFAULT_BATCH_VERSE_RULES

    for kw in ("和歌", "俳句", "字谜"):
        assert kw in DEFAULT_BATCH_VERSE_RULES


def test_verse_rule_covers_common_puzzle_types():
    """规则要列举常见的日文字谜类型。

    实测教训：早期只写了「字谜」两个字，模型把计数歌、字谜操作指示
    都当普通句子译掉了。补充具体类型后覆盖率明显提升。
    """
    from translator import DEFAULT_BATCH_VERSE_RULES

    for kw in ("なぞなぞ", "回文", "繞口令", "数え唄", "折句", "词语接龙"):
        assert kw in DEFAULT_BATCH_VERSE_RULES, f"缺少谜题类型: {kw}"


def test_verse_rule_has_functional_fallback():
    """必须有功能性兜底描述，否则列举之外的类型全会漏。

    列举永远不可能穷尽；「只要被当作读法/字形/字数/发音的题目就必须双语」
    这条总原则才是真正的判据。
    """
    from translator import DEFAULT_BATCH_VERSE_RULES

    assert "读法" in DEFAULT_BATCH_VERSE_RULES
    assert "字形" in DEFAULT_BATCH_VERSE_RULES
    assert "总原则" in DEFAULT_BATCH_VERSE_RULES


def test_verse_rule_lists_operation_signals():
    """操作类信号词要写进去（并べ替え/読む/数える/組み合わせる）。"""
    from translator import DEFAULT_BATCH_VERSE_RULES

    for kw in ("並べ替えて", "読む", "数える", "組み合わせる"):
        assert kw in DEFAULT_BATCH_VERSE_RULES, f"缺少操作信号: {kw}"


def test_verse_rule_excludes_onomatopoeia():
    """单纯拟声词不该双语——否则「咚咚咚」这类会被加一行原文。"""
    from translator import DEFAULT_BATCH_VERSE_RULES

    assert "拟声" in DEFAULT_BATCH_VERSE_RULES


def test_yaml_prompt_covers_puzzle_types():
    """YAML 版规则同样要覆盖，避免两份不一致。"""
    import yaml

    data = yaml.safe_load(
        (ROOT / "dict" / "system_prompt_hq_format.yaml").read_text(encoding="utf-8")
    )
    rules = data["optional_verse_rules"]
    for kw in ("なぞなぞ", "数え唄", "折句", "总原则"):
        assert kw in rules, f"YAML 规则缺少: {kw}"


# --- 配置开关 -----------------------------------------------------------


def test_config_key_registered():
    """配置键必须注册进 _CONFIG_KEYS，否则存不进 config.json。"""
    from backend.config_bridge import _CONFIG_KEYS

    assert "enable_verse_bilingual" in _CONFIG_KEYS


def test_config_signal_registered():
    """信号表要有对应项，否则界面改动不保存。"""
    import inspect

    from backend import config_bridge

    src = inspect.getsource(config_bridge)
    assert "enable_verse_bilingual" in src


def test_bridge_make_config_propagates():
    """`_make_config` 必须把开关带进配置字典。

    `_make_config` 是白名单式构造，漏一项就等于该配置永远传不到翻译器
    （「全书统一校对」就因此整轮失效过）。
    """
    from backend.translate_bridge import TranslateBridge

    class Cfg:
        inp = "i"
        out = "o"
        apiKey = ""
        provider = "deepseek"
        apiUrl = ""
        model = "m"
        enableGlossary = True
        enableProofread = True
        enableVerseBilingual = True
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
    assert config["enable_verse_bilingual"] is True
