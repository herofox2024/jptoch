# -*- coding: utf-8 -*-
"""Local translation quality heuristics and Japanese residue detection."""

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


logger = logging.getLogger(__name__)

JAPANESE_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]")
JAPANESE_KANA_FRAGMENT_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]+")
JAPANESE_QUOTE_CHARS = "「」『』“”‘’\"'（）()【】[]〈〉《》"
JAPANESE_QUOTED_TEXT_RE = re.compile(r"[「『“‘\"'（(【\[〈《]\s*([^\r\n]{1,80}?)\s*[」』”’\"'）)】\]〉》]")
JAPANESE_SHORT_QUOTED_TEXT_RE = re.compile(r"^[「『“‘\"'（(【\[〈《]\s*([^\r\n]{1,6}?)\s*[」』”’\"'）)】\]〉》]$")
JAPANESE_SINGLE_KATAKANA_RE = re.compile(r"^[\u30a0-\u30ff\uff66-\uff9f]$")
JAPANESE_O_NAME_PREFIX_RE = re.compile(r"お[\u3400-\u9fff々]{1,3}(?![\u3400-\u9fff々])")
JAPANESE_O_PREFIX_NON_PERSON_STEMS = {
    "茶", "金", "酒", "湯", "水", "米", "菓子", "店", "客", "宅", "礼",
    "話", "願", "詫", "前", "母", "父", "兄", "姉", "祖母", "祖父",
    "嬢", "姫", "寺", "盆", "祭", "守", "札", "膳", "椀", "箸",
    "上", "役", "家", "国", "城", "蔵", "手", "腹", "目", "顔", "心",
    "足", "口", "腰", "命",
}
JAPANESE_NAME_KANJI_NORMALIZATION = {
    "銀": "银",
    "時": "时",
    "鶴": "鹤",
}
JAPANESE_PLACE_KANJI_NORMALIZATION = {
    "愛": "爱",
    "馬": "马",
    "戸": "户",
    "東": "东",
}
COMMON_JAPANESE_RESIDUE_REPAIRS = {
    # 通用词：模型偶尔整段保留假名（多为目录页/标题），
    # 这类词在残留检查里会被判成「长假名词」而阻止保存。
    # 真实故障（《ハワイ幽霊城の謎》）：目录页只剩「もくじ」，整本无法保存。
    "もくじ": "目录",
    "这些すべて": "这一切",
    "这一切すべて": "这一切",
    "すべて": "全部",
    "像ゴマの蠅那样": "像江湖骗子那样",
    "ゴマの蠅": "江湖骗子",
    "在その尽头": "在那尽头",
    "在その深处": "在那深处",
    "その尽头": "那尽头",
    "その深处": "那深处",
    "桑畑くわばたけ里的荣五郎": "桑田里的荣五郎",
    "桑畑くわばたけ里": "桑田里",
    "桑畑くわばたけ": "桑田",
    "食いつめ浪人": "落魄浪人",
    "善光寺みち": "善光寺道",
    "七ツ时": "七时",
    "汤面だけ的简餐": "只有热饭和汤面的简餐",
    "汤面だけ": "只有汤面",
    "切腹すること": "切腹",
    "醉れど銀次": "醉鬼银次",
    "醉れど银次": "醉鬼银次",
    "恋のバラード": "恋之叙事曲",
    "生きて明日なく": "活着却无明日",
    "ミソッカスの": "无足轻重的",
    "另一个男人的もの": "另一个男人的女人",
}
JAPANESE_RESIDUE_ALLOWLIST_FILE = "japanese_residue_allowlist.json"

# 日文叠字符「々」几乎只出现在日文里：实测语料中，日文原书出现 341 次，
# 繁体中文译本 0 次、简体中文译本 0～1 次。它是**不含假名**的日文短句最可靠的信号。
# 例：「久珠場俊隆博士死去」「日々是好日」这类纯汉字残留一个字假名都没有，
# 原有的「假名锚定」门禁会整体放行，只能靠这个字符兜住。
JAPANESE_ITERATION_MARK = "々"

# Kanji that exist only in Japanese (or whose Japanese form differs from the
# Simplified Chinese one). Used to tell "a stray kana in Chinese text" apart from
# Kanji whose Japanese form differs from Chinese. A "translated" sentence should
# never contain these; their presence plus an embedded kana means the line is still
# Japanese. This is what separates a real leak from a stray foreign term:
#   「数理情報工学の権威、久珠場俊隆博士死去」 → 権/場 present, kana between kanji → leak
#   「这句话里有一处小さ假名」                → only Chinese kanji → stray term, allowed
JAPANESE_SPECIFIC_KANJI = frozenset(
    "權場學國會實寫點數據東戶馬鳥魚龍鳳藝術廣館閣產業經濟週間開關門題報紙筆記話語譯誤訂齋嶋"
    "々ヶヵゝゞ佗塲奧彥惠愼應拂搖曉殘氣渴焰狀發盡眞益稻稅橫檢歸殼沒淚滿燒爲爾畢畫異發盡"
    "龜齒歲萬與專門陣陸覽鹽麥黃黑"
)

# A kana sitting between two kanji (「工学の権威」) is the shape of Japanese
# grammar. Chinese prose never embeds a lone kana there.
JAPANESE_KANA_BETWEEN_KANJI_RE = re.compile(
    r"[\u3400-\u9fff][\u3040-\u3096\u30a1-\u30fa\uff66-\uff9f][\u3400-\u9fff]"
)

KNOWN_KATAKANA_TERMS_FILE = "known_katakana_terms.json"
DEFAULT_KNOWN_KATAKANA_TERMS: Dict[str, str] = {
    "チロリ": "烫酒壶",
    "ドサ帰り": "从佐渡归来",
    "アシビ": "马醉木",
    "ドガ": "德加",
    "柚木ミドリ": "柚木绿",
    "柳泽プロ": "柳泽制作公司",
    "マチ子": "町子",
}
ALLOWED_JAPANESE_SHAPE_NOTATION_RE = re.compile(
    r"[「『“\"'（(【\[]?\s*[\u30a0-\u30ff\uff66-\uff9f]\s*[」』”\"'）)】\]]?\s*(?:の\s*)?(?:字形|字型|字状|形|型|状|字)"
)
ALLOWED_LATIN_MIDDLE_DOT_RE = re.compile(r"(?<=[A-Za-z0-9])・(?=[A-Za-z0-9])")
JAPANESE_EXPLANATORY_QUOTE_CUE_RE = re.compile(
    r"(?:说法|所谓|写作|写成|写出来|读作|读成|发音|原文|日文|词语|词|意思|叫做|称作|称呼|表示|"
    r"和歌|短歌|俳句|原歌|原句|双关|雙關|挂词|掛词|掛詞|系结|係结|係り結び|语法|語法|"
    r"助词|助詞|活用|句切|结句|結句|本歌取)"
)
JAPANESE_BILINGUAL_POEM_RE = re.compile(
    r"((?:日文)?(?:原歌|和歌原文|短歌原文|俳句原文)\s*[:：])"
    r"\s*([\s\S]{1,300}?)"
    r"(?=\s*(?:中文)?(?:译意|譯意|译文|譯文)\s*[:：])"
)
JAPANESE_READING_PUZZLE_RUN_RE = re.compile(
    r"(?<![A-Za-z0-9])[\u30a0-\u30ff\uff66-\uff9f](?:[、,，・･\s]*[\u30a0-\u30ff\uff66-\uff9f]){2,}(?![A-Za-z0-9])"
)
JAPANESE_READING_PUZZLE_ROW_RE = re.compile(
    r"(?<![A-Za-z0-9])[\u3041-\u3096\u30a1-\u30fa\uff66-\uff9f]\s*(?:行|段|列)(?![A-Za-z0-9])"
)
JAPANESE_READING_PUZZLE_CONTEXT_RE = re.compile(
    r"(?:首音|读|讀|发音|發音|音读|音讀|读音|讀音|拼读|拼讀|"
    r"左往右|右往左|从左|從左|从右|從右|横排|橫排|竖排|豎排|"
    r"连起来|連起來|串字符|字符|字串|片假名|假名|五十音|对照表|對照表|"
    r"暗号|谜题|謎題|谜面|謎面|藏头|藏尾|时钟|時鐘|钟面|鐘面|位置|往后数|往後數|"
    # 假名拆解/重组类字谜的操作词。
    #
    # 真实卡点（《人偶不会笑》）：
    #   「『い』『す』の上には、『あ』『し』がある」——字形叠加
    #   「『てたんたさ…』から『た』をぬくと…『てんさいゆめみずきよしろう』」
    #     ——去掉特定假名后重组成人名
    # 这类文本必须保留假名，否则读者无法推理；但旧词表只有
    # 「读/发音/字符」这类词，遇到「去掉」「上面」就判成残留。
    r"去掉|除去|删掉|删去|拔掉|拔去|拿走|取走|除外|剔除|除去する|"
    r"ぬく|のく|外す|取る|除く|とりのぞく|"
    r"变成|成了|変わる|変える|換える|改写|改写成|書き換え|"
    r"合起来|合在一起|组合|組合|組み合わせ|重ね|重ねる|重叠|重疊|"
    r"上面|上面に|下に|横に|縦に)"
)
LOW_RISK_JAPANESE_QUOTED_TITLE_RE = re.compile(
    r"[《「『“\"']([^《》「」『』“”\"'\r\n]{1,40}[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f][^《》「」『』“”\"'\r\n]{0,40})[》」』”\"']"
)
LOW_RISK_JAPANESE_NAME_ORG_RE = re.compile(
    r"(?:[\u3400-\u9fff々]{1,8}[\u30a0-\u30ff\uff66-\uff9f]{1,12}(?:子|プロ)?|[\u30a0-\u30ff\uff66-\uff9f]{1,12}子)"
)
LEAKED_PROMPT_BLOCK_RE = re.compile(
    r"\s*【(?:前文上下文|后文上下文|本书内日文残留修复参考)[^】]*】.*?(?=(?:【(?:前文上下文|后文上下文|本书内日文残留修复参考)[^】]*】)|\Z)",
    re.S,
)

_allowlist_cache: Optional[Dict[str, Any]] = None
_allowlist_mtime: Optional[float] = None
_allowlist_checked_at = 0.0
_allowlist_check_interval = 5.0
_known_terms_cache: Optional[Dict[str, str]] = None
_known_terms_mtime: Optional[float] = None
_known_terms_checked_at = 0.0
_known_terms_check_interval = 5.0
_data_dir_provider: Optional[Callable[[], Path]] = None


def configure_data_dir(provider: Callable[[], Path]) -> None:
    """Set the app data-dir provider used by the user-editable allowlist."""
    global _data_dir_provider
    global _allowlist_cache, _allowlist_mtime, _allowlist_checked_at
    global _known_terms_cache, _known_terms_mtime, _known_terms_checked_at
    _data_dir_provider = provider
    _allowlist_cache = None
    _allowlist_mtime = None
    _allowlist_checked_at = 0.0
    _known_terms_cache = None
    _known_terms_mtime = None
    _known_terms_checked_at = 0.0


def invalidate_japanese_residue_allowlist_cache() -> None:
    """Force reload of the user-editable Japanese residue allowlist."""
    global _allowlist_cache, _allowlist_mtime, _allowlist_checked_at
    _allowlist_cache = None
    _allowlist_mtime = None
    _allowlist_checked_at = 0.0


def japanese_residue_allowlist_path() -> str:
    if _data_dir_provider is None:
        return str(Path.home() / ".epub_translator" / JAPANESE_RESIDUE_ALLOWLIST_FILE)
    return str(_data_dir_provider() / JAPANESE_RESIDUE_ALLOWLIST_FILE)


def known_katakana_terms_path() -> str:
    if _data_dir_provider is None:
        return str(Path.home() / ".epub_translator" / KNOWN_KATAKANA_TERMS_FILE)
    return str(_data_dir_provider() / KNOWN_KATAKANA_TERMS_FILE)


def _clean_known_katakana_terms(payload: Any) -> Dict[str, str]:
    if not isinstance(payload, dict):
        return {}
    result: Dict[str, str] = {}
    for key, value in payload.items():
        source = str(key or "").strip()
        target = str(value or "").strip()
        if source and target and JAPANESE_KANA_RE.search(source):
            result[source] = target
    return result


def load_known_katakana_terms() -> Dict[str, str]:
    """Load user-editable katakana term repairs, merged over safe defaults."""
    global _known_terms_cache, _known_terms_mtime, _known_terms_checked_at

    now = time.time()
    if _known_terms_cache is not None and now - _known_terms_checked_at < _known_terms_check_interval:
        return dict(_known_terms_cache)

    _known_terms_checked_at = now
    path = Path(known_katakana_terms_path())
    terms = dict(DEFAULT_KNOWN_KATAKANA_TERMS)
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        _known_terms_mtime = None
        _known_terms_cache = terms
        return dict(terms)

    if _known_terms_cache is not None and _known_terms_mtime == mtime:
        return dict(_known_terms_cache)

    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        terms.update(_clean_known_katakana_terms(payload))
        _known_terms_mtime = mtime
    except Exception as exc:
        logger.warning("加载片假名术语修复词表失败: %s (%s)", path, exc)

    _known_terms_cache = terms
    return dict(terms)


def load_user_known_katakana_terms() -> Dict[str, str]:
    """Load only the user-editable katakana term repairs from disk."""
    path = Path(known_katakana_terms_path())
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        return _clean_known_katakana_terms(payload)
    except Exception as exc:
        logger.warning("加载用户片假名术语修复词表失败: %s (%s)", path, exc)
        return {}


def save_known_katakana_terms(terms: Dict[str, str]) -> None:
    """Persist user-editable katakana term repairs."""
    global _known_terms_cache, _known_terms_mtime, _known_terms_checked_at

    cleaned = _clean_known_katakana_terms(terms)
    path = Path(known_katakana_terms_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    _known_terms_cache = dict(DEFAULT_KNOWN_KATAKANA_TERMS)
    _known_terms_cache.update(cleaned)
    _known_terms_mtime = path.stat().st_mtime
    _known_terms_checked_at = time.time()


def _as_str_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        text_item = str(item or "").strip()
        if text_item:
            result.append(text_item)
    return list(dict.fromkeys(result))


def _normalize_allowlist_literal(value: Any) -> str:
    return str(value or "").strip().strip(JAPANESE_QUOTE_CHARS).strip()


def load_japanese_residue_allowlist() -> Dict[str, Any]:
    """Load user-configurable residue allowlist with lightweight mtime caching."""
    global _allowlist_cache, _allowlist_mtime, _allowlist_checked_at

    now = time.time()
    if _allowlist_cache is not None and now - _allowlist_checked_at < _allowlist_check_interval:
        return _allowlist_cache

    _allowlist_checked_at = now
    path = Path(japanese_residue_allowlist_path())
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        _allowlist_mtime = None
        _allowlist_cache = {"quoted": set(), "exact": [], "quoted_regex": [], "regex": []}
        return _allowlist_cache

    if _allowlist_cache is not None and _allowlist_mtime == mtime:
        return _allowlist_cache

    cache = {"quoted": set(), "exact": [], "quoted_regex": [], "regex": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(payload, dict):
            raise ValueError("allowlist root must be a JSON object")

        cache["quoted"] = {
            normalized
            for normalized in (_normalize_allowlist_literal(item) for item in _as_str_list(payload.get("quoted")))
            if normalized
        }
        cache["exact"] = _as_str_list(payload.get("exact"))
        for pattern in _as_str_list(payload.get("quoted_regex")):
            try:
                cache["quoted_regex"].append(re.compile(pattern))
            except re.error as exc:
                logger.warning("日文残留允许列表 quoted_regex 无效: %s (%s)", pattern, exc)
        for pattern in _as_str_list(payload.get("regex")):
            try:
                cache["regex"].append(re.compile(pattern))
            except re.error as exc:
                logger.warning("日文残留允许列表 regex 无效: %s (%s)", pattern, exc)
    except Exception as exc:
        logger.warning("加载日文残留允许列表失败: %s (%s)", path, exc)

    _allowlist_mtime = mtime
    _allowlist_cache = cache
    return cache


def strip_user_allowed_japanese_literals(text: str) -> str:
    """Strip user-approved literals from residue detection only."""
    if not text:
        return ""
    allowlist = load_japanese_residue_allowlist()
    stripped = text

    quoted_literals = allowlist.get("quoted") or set()
    quoted_regexes = allowlist.get("quoted_regex") or []
    if quoted_literals or quoted_regexes:
        def replace_quoted(match: re.Match) -> str:
            literal = (match.group(1) or "").strip()
            if literal in quoted_literals:
                return ""
            for pattern in quoted_regexes:
                if pattern.fullmatch(literal):
                    return ""
            return match.group(0)

        stripped = JAPANESE_QUOTED_TEXT_RE.sub(replace_quoted, stripped)

    for literal in allowlist.get("exact") or []:
        stripped = stripped.replace(literal, "")
    for literal in sorted(quoted_literals, key=len, reverse=True):
        if not literal or literal not in stripped:
            continue
        for match in re.finditer(re.escape(literal), stripped):
            context_start = max(0, match.start() - 50)
            context_end = min(len(stripped), match.end() + 50)
            context = stripped[context_start:context_end]
            if (
                JAPANESE_EXPLANATORY_QUOTE_CUE_RE.search(context)
                or JAPANESE_READING_PUZZLE_CONTEXT_RE.search(context)
            ):
                stripped = stripped.replace(literal, "")
                break
    for pattern in allowlist.get("regex") or []:
        stripped = pattern.sub("", stripped)
    return stripped


def strip_builtin_allowed_quoted_literals(text: str) -> str:
    if not text:
        return ""

    def replace(match: re.Match) -> str:
        literal = (match.group(1) or "").strip()
        if JAPANESE_SINGLE_KATAKANA_RE.fullmatch(literal):
            return ""
        if JAPANESE_KANA_RE.search(literal):
            context_start = max(0, match.start() - 30)
            context_end = min(len(text), match.end() + 30)
            context = text[context_start:context_end]
            if (
                JAPANESE_EXPLANATORY_QUOTE_CUE_RE.search(context)
                or JAPANESE_READING_PUZZLE_CONTEXT_RE.search(context)
            ):
                return ""
        return match.group(0)

    return JAPANESE_QUOTED_TEXT_RE.sub(replace, text)


def strip_builtin_bilingual_poem_originals(text: str) -> str:
    """Ignore explicitly labelled source poems when a Chinese rendering follows."""
    if not text:
        return ""

    def replace(match: re.Match) -> str:
        original = match.group(2) or ""
        if JAPANESE_KANA_RE.search(original):
            return match.group(1)
        return match.group(0)

    return JAPANESE_BILINGUAL_POEM_RE.sub(replace, text)


def strip_builtin_allowed_reading_puzzle_runs(text: str) -> str:
    if not text:
        return ""

    def replace(match: re.Match) -> str:
        context_start = max(0, match.start() - 60)
        context_end = min(len(text), match.end() + 60)
        context = text[context_start:context_end]
        if JAPANESE_READING_PUZZLE_CONTEXT_RE.search(context):
            return ""
        return match.group(0)

    return JAPANESE_READING_PUZZLE_RUN_RE.sub(replace, text)


def strip_builtin_allowed_reading_puzzle_rows(text: str) -> str:
    if not text:
        return ""

    def replace(match: re.Match) -> str:
        context_start = max(0, match.start() - 60)
        context_end = min(len(text), match.end() + 60)
        context = text[context_start:context_end]
        if JAPANESE_READING_PUZZLE_CONTEXT_RE.search(context):
            return ""
        return match.group(0)

    return JAPANESE_READING_PUZZLE_ROW_RE.sub(replace, text)


AUTHORIZED_JAPANESE_SPAN_RE = re.compile(
    r"\[\[ja:(?P<body>.*?)\]\]",
    re.DOTALL,
)
"""Delimited Japanese literal: ``[[ja:失恋の準備をお願いします]]``.

Why a delimiter instead of markup: residue checks run on *plain text* extracted
from HTML, so any ``<span lang="ja">`` wrapper is already gone by then. A textual
delimiter survives extraction, which is what makes an explicit exception
possible.

Deliberately narrow (``[[ja:`` ... ``]]``) so it cannot be triggered by normal
prose. Used by the notice page to show the original Japanese title, and by
bilingual poem rendering.
"""


def mark_authorized_japanese(text: str) -> str:
    """Wrap a Japanese literal with the authorized-span delimiter."""
    value = str(text or "").strip()
    if not value:
        return ""
    # 避免重复标记
    if AUTHORIZED_JAPANESE_SPAN_RE.fullmatch(value):
        return value
    return f"[[ja:{value}]]"


def strip_authorized_japanese_spans(text: str) -> str:
    """Remove explicitly authorized Japanese literals before residue detection.

    Anything between ``[[ja:`` and ``]]`` is treated as intentional original-text
    citation rather than untranslated residue. The surrounding text is still
    checked, so a leaked sentence next to a marked title is still caught.
    """
    if not text or "[[" not in text:
        return text or ""
    return AUTHORIZED_JAPANESE_SPAN_RE.sub("", text)


# 双语对照块：「原文：… / 译文：…」两行。
#
# 和歌、俳句、字谜这类文本的谜题建立在读音与字形上，译成中文后
# 「四句的『ふる』是挂词」这类解释就失去依托，读者无从推理。
# 因此提示词要求模型对这一类输出双语，然后由这里把它们识别出来。
#
# 为什么按格式识别而不是按语义猜「这是不是字谜」：
# 实测 237 本、122 万段，用「纯假名+引号」这类语义近似判据自动放行，
# 准确率只有 47%——真正的日文对白漏译和字谜在文本形态上无法区分。
# 而「原文：/译文：」是模型按固定指令产生的结构标记，判定是确定性的。
BILINGUAL_VERSE_RE = re.compile(
    r"原文[：:][ \t]*(?P<src>[^\r\n]+?)[ \t]*\r?\n[ \t]*译文[：:][ \t]*(?P<dst>[^\r\n]+)",
)


def is_bilingual_verse_block(text: str) -> bool:
    """判断这是否是「和歌原文 + 中文译文」的双语块。

    支持三种实际形态（都由模型按提示词产生）：

        ① 双行
           こひしくば　たづねきてみよ
           译文：若你心念我，便来寻我吧

        ② 单行（原文与译文用空格分开）
           和歌の浦に 千々の藻は 译文：和歌浦畔，万千玉藻尽揽来

        ③ 带「原文：/原歌：」前缀
           原歌：花ノ色ハ ウツリニケリナ 译文：花色已移迁

    为什么需要这个判据：

      翻译阶段会把原文标记成 ``[[ja:…]]`` 让残留检查放行，但写回文档时
      为避免标记泄漏又还原成了纯文本；保存前的残留扫描读的是**写回之后**
      的文档树，标记已经没了。于是期望的双语输出反而被判成 high 风险
      并阻止整本书保存——实测《歌人侦探定家·贰》9 处和歌全部卡在这里。

      最初只认形态①，结果形态②被判成单行日文拦截（模型经常把原文和
      译文写在同一行）。

    判据刻意保持严格，避免把真漏译放过去：

      * 必须有中文译文段，且译文段含汉字；
      * 译文段不能是纯日文（照抄原文说明没译）；
      * 原文段必须含日文假名。
    """
    value = str(text or "").strip()
    if not value:
        return False

    # 「译文：」是模型固定输出的分隔标记。有它就把前后切开分别检查，
    # 这样单行、双行两种排版都能覆盖。
    parts = re.split(r"(?:译文|中文|中译)[：:]", value, maxsplit=1)
    if len(parts) == 2:
        original_part = re.sub(r"^(?:原文|原歌|日文)[：:]\s*", "", parts[0].strip())
        last = parts[1].strip()
    else:
        # 没有分隔标记时退回按行切分（兼容旧的双行格式）
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        if len(lines) < 2:
            return False
        original_part = "\n".join(lines[:-1])
        last = lines[-1].strip()

    if not last or not original_part:
        return False

    # 译文段必须有中文汉字；纯日文不算译文
    if not re.search(r"[\u3400-\u9fff]", last):
        return False
    # 译文段本身若仍是整句日文（假名多、汉字少），说明没译
    last_kana = len(JAPANESE_KANA_FRAGMENT_RE.findall(last))
    if last_kana and not re.search(r"[\u3400-\u9fff]{2,}", last):
        return False

    # 原文段必须含假名（确实是被引用的日文原文）
    if not JAPANESE_KANA_RE.search(original_part):
        return False

    return True


def mark_bilingual_verse_spans(text: str) -> str:
    """把双语对照块里的日文原文标记为授权引用，避免被当成未翻译残留。

    输入 ``原文：よにあふさかの…`` 换行 ``译文：世中逢坂关…``
    输出 ``[[ja:よにあふさかの…]]`` 换行 ``译文：世中逢坂关…``

    只标记「原文：」那一行；「译文：」是中文，本来就不参与残留判定，
    保留原样便于阅读器显示。

    幂等：已经标记过（原文行以 ``[[ja:`` 开头）的段落直接返回，可安全重入。
    """
    value = str(text or "")
    if not value or "原文" not in value:
        return value

    def _replace(match: re.Match) -> str:
        src = (match.group("src") or "").strip()
        dst = (match.group("dst") or "").strip()
        if not src:
            return match.group(0)
        # 已经带标记就不要再套一层
        if AUTHORIZED_JAPANESE_SPAN_RE.fullmatch(src):
            return match.group(0)
        return f"{mark_authorized_japanese(src)}\n译文：{dst}"

    return BILINGUAL_VERSE_RE.sub(_replace, value)


def reveal_authorized_japanese_spans(text: str) -> str:
    """把授权标记还原成纯文本，供写入成品时使用。

    与 `strip_authorized_japanese_spans` 的区别：

    * `strip_*` 用于**残留检测**——把授权内容整段删掉再判断，等同于不存在；
    * `reveal_*` 用于**最终输出**——把 ``[[ja:よにあふさか…]]`` 还原成
      ``よにあふさか…``，让读者看到原文。

    两者不能混用：检测必须删（否则原文会被判成残留），
    输出必须留（否则成品里原文消失，双语对照只剩中文）。
    """
    if not text or "[[" not in text:
        return text or ""
    return AUTHORIZED_JAPANESE_SPAN_RE.sub(lambda m: m.group("body"), text)


def strip_quoted_japanese_citations(text: str) -> str:
    """剥离「中文正文里用引号引用的日文片段」。

    真实故障（《歌人侦探定家·贰》章五，整本书无法保存）：

        第四句的‘わが立つ杣に’是取自…所咏的‘阿耨多羅 三藐三菩提の 仏たち
        わが立つ杣に 冥加あらせたまへ’作为本歌，第五句的‘すみ染の袖’则取自
        《古今集》中的‘あしひきの 山辺に今は すみぞめの 衣の袖は ひる時もなし’

    这一段是**中文叙述**，其中的和歌引文是有意保留的原文。但既有机制处理不了：

      * `strip_builtin_allowed_quoted_literals` 用 `[^\\r\\n]{1,80}?` 惰性匹配，
        遇到嵌套引号会在**第一个内层引号**处截断，导致外层双引号把
        「中文 + 内层日文」一起吞掉，后续几处引文落在截断区间之外，全都剥不掉；
      * `is_short_quoted_japanese_literal` 要求整段就是一个短引号，同样不适用。

    因此这里用**最内层引号**逐段解析（正则排除所有引号字符，保证匹配到最内层），
    把含假名的引文视为有意引用并剥离。

    为什么不直接按「汉字占比」放行：实测在 237 本、122 万段语料上，
    汉字占比 ≥50% 的阻断段落有 1259/4117（30.6%），其中大量是真漏译
    与专名未本地化。粗放放行风险太高，必须限定在「引号包裹的引用」范围内。
    """
    if not text:
        return ""
    if not ("「" in text or "『" in text or "‘" in text or "“" in text or '"' in text):
        return text

    # 引号字符集合：开闭都排除在内容之外，从而匹配到**最内层**的引号内容。
    _OPEN = "「『“‘\"'（(【[〈《"
    _CLOSE = "」』”’\"'）)】]〉》"
    _NO_NEST = "「『“‘\"'（(【[〈《」』”’\"'）)】]〉》"

    pattern = re.compile(
        rf"[{re.escape(_OPEN)}]\s*"
        rf"([^{re.escape(_NO_NEST)}\r\n]{{1,120}}?)\s*"
        rf"[{re.escape(_CLOSE)}]"
    )

    body = str(text).strip()

    # 整段就是一个引号包裹的日文（例如「どういうことよ？」「ありがとう」）——
    # 这是典型的**未翻译对白**，必须继续按住，不能当成引用放行。
    whole = pattern.fullmatch(body)
    if whole is not None:
        return text
    first = pattern.match(body)
    if first is not None and first.end() >= len(body) - 2:
        return text

    # 只看**引号外**的中文量，不看引文自身的汉字/假名比例。
    #
    # 为什么不能看引文自身：和歌短句「わが立つ杣に」（假名 4、汉字 2）与
    # 口语对白「学校へ行きます」（汉字 3、假名 5）特征几乎重合，实测无法区分。
    #
    # 看整段则可靠：
    #   「第四句的‘わが立つ杣に’是取自…所咏的‘阿耨多羅…’作为本歌」
    #     → 引号外 40+ 汉字的中文叙述，引文是有意保留的
    #   「我只说了一句『学校へ行きます』然后离开了」
    #     → 引号外仅 11 汉字，主体是日文对白，属漏译
    outside = pattern.sub("", body)
    if len(re.findall(r"[\u3400-\u9fff]", outside)) < 20:
        return text

    def _replace(match: re.Match) -> str:
        literal = (match.group(1) or "").strip()
        if not literal or not JAPANESE_KANA_RE.search(literal):
            return match.group(0)
        return ""

    return pattern.sub(_replace, text)


    return pattern.sub(_replace, text)


def strip_allowed_japanese_notation(text: str) -> str:
    """Ignore approved literal Japanese snippets that are not untranslated residue."""
    if not text:
        return ""
    stripped = strip_authorized_japanese_spans(text)
    stripped = ALLOWED_LATIN_MIDDLE_DOT_RE.sub("", stripped)
    stripped = ALLOWED_JAPANESE_SHAPE_NOTATION_RE.sub("", stripped)
    stripped = strip_builtin_bilingual_poem_originals(stripped)
    # 最内层引号解析必须排在 strip_builtin_allowed_quoted_literals 之前：
    # 后者用惰性匹配，遇到嵌套引号会把「中文 + 内层日文」整段吞掉，
    # 之后再想精确剥离就找不到边界了。
    stripped = strip_quoted_japanese_citations(stripped)
    stripped = strip_builtin_allowed_quoted_literals(stripped)
    stripped = strip_builtin_allowed_reading_puzzle_rows(stripped)
    stripped = strip_builtin_allowed_reading_puzzle_runs(stripped)
    return strip_user_allowed_japanese_literals(stripped)


def has_japanese_residue(text: str) -> bool:
    stripped = strip_allowed_japanese_notation(text or "")
    return bool(JAPANESE_KANA_RE.search(stripped))


def extract_japanese_residue_fragments(text: str) -> List[str]:
    if not text:
        return []
    stripped = strip_allowed_japanese_notation(text)
    fragments = JAPANESE_O_NAME_PREFIX_RE.findall(stripped)
    fragments.extend(JAPANESE_KANA_FRAGMENT_RE.findall(stripped))
    return [frag for frag in dict.fromkeys(fragments) if frag.strip()]


def has_likely_o_name_prefix_residue(text: str) -> bool:
    stripped = strip_allowed_japanese_notation(text or "")
    for match in re.finditer(r"お([\u3400-\u9fff々])", stripped):
        stem = match.group(1)
        if stem not in JAPANESE_O_PREFIX_NON_PERSON_STEMS:
            return True
    return False


def has_weak_japanese_residue(text: str) -> bool:
    """Single stray kana that should not block saving.

    The intent is to ignore tiny accidents like a lone 「の」 in an otherwise Chinese
    sentence. That leniency must **not** extend to a sentence that is substantially
    Japanese.

    Real case this fixes: 「数理情報工学の権威、久珠場俊隆博士死去」 contains only one
    kana (「の」) and used to be classified as weak residue, so it saved as-is even
    though the whole line is untranslated Japanese.

    The distinguishing signal is **how much text surrounds the kana**, not the kanji
    density: every Chinese sentence is ~100% kanji, so density says nothing. What
    differs is that Japanese residue carries kana between kanji over a long span,
    while a typo is a short accidental insertion.
    """
    stripped = strip_allowed_japanese_notation(text or "")
    if not JAPANESE_KANA_RE.search(stripped):
        return False
    if JAPANESE_O_NAME_PREFIX_RE.search(stripped) or has_likely_o_name_prefix_residue(stripped):
        return False

    # 判定「成句日文」的决定性信号是**日文特有汉字**。
    #
    # 只看假名分不开两种情况：
    #   「数理情報工学の権威、久珠場俊隆博士死去」  ← 権・場 是日文写法，整句未译
    #   「这句话里有一处小さ假名」                  ← 全是中文汉字，只是混入一个日文词
    # 两者假名占比都很低（0.06 / 0.09），但前者含 権/場 这类日文专用字形，
    # 中文译文里不该出现。
    japanese_kanji = [ch for ch in stripped if ch in JAPANESE_SPECIFIC_KANJI]
    if japanese_kanji and JAPANESE_KANA_BETWEEN_KANJI_RE.search(stripped):
        return False

    fragments = [frag for frag in JAPANESE_KANA_FRAGMENT_RE.findall(stripped) if frag.strip()]
    if not fragments:
        return False
    if any(len(fragment) > 1 for fragment in fragments):
        return False
    return len(fragments) <= 3 and len(set(fragments)) <= 3


def is_short_quoted_japanese_literal(text: str) -> bool:
    match = JAPANESE_SHORT_QUOTED_TEXT_RE.fullmatch((text or "").strip())
    if not match:
        return False
    literal = (match.group(1) or "").strip()
    return bool(literal and JAPANESE_KANA_RE.search(literal))


def has_kana_free_japanese_residue(text: str) -> bool:
    """没有假名、但显然是未翻译日文的短句。

    原有的残留判定完全锚定在**假名**上（`if not JAPANESE_KANA_RE.search(...): return False`），
    因此一个假名都不带的日文整句会被判成「无残留」直接放行，连分类器和报告都看不到它。

    真实故障（《一千零一夜馆杀人事件》成书）：
        目录与正文里出现「久珠場俊隆博士死去」——纯汉字、零假名，保存时无人拦截。

    判定刻意收得很窄，只认最可靠的信号：日文叠字符「々」。
    不使用「日文特有汉字」是因为 `JAPANESE_SPECIFIC_KANJI` 里混着大量**繁体中文标准字**
    （學、實、會、場、報…），实测台繁译本每本有 5～15 行纯汉字命中，用它会误伤繁体书；
    而「々」在台繁译本里 0 命中。

    实测误报率（18213 行简体中文译稿 + 13122 行繁体译稿）：仅 1 行命中 0.005%。
    该行是「佐々木」——日文专有名词的叠写形式，确实算未本地化的残留，
    但属于「名称类」而非「整句漏译」，因此调用方按 low 风险上报、不硬拦保存。

    已知边界：完全无假名且不含「々」的日文汉字串（如「久珠場俊隆博士死去」本身）
    仍无法与中文专有名词可靠区分，不在此函数职责内，交由术语一致性检查处理。
    """
    if not text:
        return False
    stripped = strip_allowed_japanese_notation(text)
    if not stripped.strip():
        return False
    return any(mark in stripped for mark in JAPANESE_ITERATION_MARK)


def has_blocking_japanese_residue(text: str) -> bool:
    raw = text or ""
    # 与 classify_japanese_residue 保持同一判据：双语块是有意保留的引用。
    if is_bilingual_verse_block(raw):
        return False
    if is_short_quoted_japanese_literal(raw):
        return False
    if has_kana_free_japanese_residue(raw):
        return True
    stripped = strip_allowed_japanese_notation(raw)
    if not JAPANESE_KANA_RE.search(stripped):
        return False
    return not has_weak_japanese_residue(stripped)


def is_low_risk_japanese_residue(text: str) -> bool:
    """Short title/name-like residue may be reported without blocking final save."""
    value = str(text or "").strip()
    if not value or not has_blocking_japanese_residue(value):
        return False
    if has_only_trivial_japanese_noise(value):
        return True

    han_count = len(re.findall(r"[\u4e00-\u9fff]", value))
    kana_fragments = [fragment for fragment in JAPANESE_KANA_FRAGMENT_RE.findall(value) if fragment.strip()]
    kana_total = sum(len(fragment) for fragment in kana_fragments)
    if han_count < 8 or not kana_fragments:
        return False
    if kana_total > 24 or len(kana_fragments) > 4:
        return False
    if LOW_RISK_JAPANESE_QUOTED_TITLE_RE.search(value):
        return True
    if LOW_RISK_JAPANESE_NAME_ORG_RE.search(value) and kana_total <= 16:
        return True
    return False


def classify_japanese_residue(text: str) -> Dict[str, Any]:
    """Classify Japanese residue severity for save-time diagnostics.

    Risk values:
    - none: no actionable residue after allowlist/notation stripping
    - weak: tiny kana noise, never blocks saving
    - low: title/name/term-like residue, allowed by balanced mode
    - medium: short mixed Chinese/Japanese residue; blocks in balanced mode
    - high: likely untranslated Japanese sentence or long kana residue
    """

    raw = str(text or "").strip()
    stripped = strip_allowed_japanese_notation(raw)
    fragments = extract_japanese_residue_fragments(raw)
    if not raw:
        return {
            "risk": "none",
            "blocking": False,
            "fragments": [],
            "reason": "no_japanese_residue",
        }
    # 和歌/俳句/字谜的双语块：原文是**有意保留**的引用，不是漏译。
    # 必须放在所有假名判定之前，否则单行形态（原文与译文同一行）会被
    # 判成「长假名句」直接拦下——实测《歌人侦探定家·贰》即因此无法保存。
    if is_bilingual_verse_block(raw):
        return {
            "risk": "none",
            "blocking": False,
            "fragments": fragments,
            "reason": "bilingual_verse_block",
        }
    if not JAPANESE_KANA_RE.search(stripped):
        # 没有假名不等于已翻译：纯汉字日文（含「々」）过去在这里被整体放行。
        # 只报 low（名称/术语类），balanced 策略下进报告但不硬拦保存——
        # 实测唯一命中是「佐々木」这类日文专有名词，硬拦会打断正常译稿。
        if has_kana_free_japanese_residue(raw):
            return {
                "risk": "low",
                "blocking": True,
                "fragments": [],
                "reason": "kana_free_japanese_residue",
            }
        return {
            "risk": "none",
            "blocking": False,
            "fragments": [],
            "reason": "no_japanese_residue",
        }
    if is_short_quoted_japanese_literal(raw):
        return {
            "risk": "low",
            "blocking": False,
            "fragments": fragments,
            "reason": "short_quoted_literal",
        }
    if has_weak_japanese_residue(raw):
        return {
            "risk": "weak",
            "blocking": False,
            "fragments": fragments,
            "reason": "weak_single_kana_noise",
        }
    if is_low_risk_japanese_residue(raw):
        return {
            "risk": "low",
            "blocking": True,
            "fragments": fragments,
            "reason": "title_name_or_term_like",
        }

    han_count = len(re.findall(r"[\u3400-\u9fff]", stripped))
    kana_fragments = [fragment for fragment in JAPANESE_KANA_FRAGMENT_RE.findall(stripped) if fragment.strip()]
    kana_total = sum(len(fragment) for fragment in kana_fragments)
    kana_ratio = kana_total / max(1, len(stripped))
    if kana_total >= 12 or kana_ratio >= 0.35 or (kana_total >= 5 and han_count <= 2):
        return {
            "risk": "high",
            "blocking": True,
            "fragments": fragments,
            "reason": "long_or_sentence_like_kana",
        }
    return {
        "risk": "medium",
        "blocking": True,
        "fragments": fragments,
        "reason": "short_mixed_residue",
    }


def repair_japanese_o_name_prefix_residue(src: str, dst: str) -> str:
    """Convert likely Japanese female-name prefixes left by the model, e.g. お仲 -> 阿仲."""
    source = str(src or "")
    translated = str(dst or "")
    if "お" not in source or "お" not in translated:
        return translated

    def source_has_name_context(literal: str) -> bool:
        escaped = re.escape(literal)
        if re.search(rf"{escaped}という(?:女|男|娘|人|者)?", source):
            return True
        if re.search(rf"{escaped}(?:は|が|を|に|へ|と|の|、|。|」|』|$)", source):
            return True
        return False

    for match in JAPANESE_O_NAME_PREFIX_RE.finditer(source):
        literal = match.group(0)
        stem = literal[1:]
        if stem in JAPANESE_O_PREFIX_NON_PERSON_STEMS:
            continue
        if literal not in translated:
            continue
        if not source_has_name_context(literal):
            continue
        translated = translated.replace(literal, "阿" + stem)
    return translated


def repair_orphan_japanese_o_name_prefix_residue(dst: str) -> str:
    """Repair cached translations where only the translated text is available."""
    translated = str(dst or "")
    if "お" not in translated:
        return translated

    def repl(match: re.Match[str]) -> str:
        stem = match.group(1)
        if stem in JAPANESE_O_PREFIX_NON_PERSON_STEMS:
            return match.group(0)
        stem = JAPANESE_NAME_KANJI_NORMALIZATION.get(stem, stem)
        return "阿" + stem

    return re.sub(r"お([\u3400-\u9fff々])", repl, translated)


def repair_japanese_san_suffix_residue(dst: str) -> str:
    """Remove Japanese honorific さん after Chinese-rendered names."""
    translated = str(dst or "")
    if "さん" not in translated:
        return translated

    def normalize_name(match: re.Match[str]) -> str:
        name = match.group(1)
        for source, target in JAPANESE_NAME_KANJI_NORMALIZATION.items():
            name = name.replace(source, target)
        return name

    return re.sub(r"((?:阿|小|老)?[\u3400-\u9fff々]{1,4})さん", normalize_name, translated)


def repair_common_japanese_residue_terms(dst: str) -> str:
    translated = str(dst or "")
    if not translated:
        return ""
    for source, target in COMMON_JAPANESE_RESIDUE_REPAIRS.items():
        translated = translated.replace(source, target)
    translated = re.sub(r"为了阿清，我[\s，,、]*でも(?:也)?", "为了阿清，我也", translated)
    translated = re.sub(r"就算有手癖不好控制[\s，,、]*でも", "就算有手癖不好控制，", translated)
    return translated


def normalize_japanese_place_kanji(text: str) -> str:
    value = str(text or "")
    for source, target in JAPANESE_PLACE_KANJI_NORMALIZATION.items():
        value = value.replace(source, target)
    return value


def repair_furigana_reading_residue(dst: str) -> str:
    """Remove inline hiragana readings in compact place-name lists."""
    translated = str(dst or "")
    if not translated or not re.search(r"[\u3040-\u309f]", translated):
        return translated
    if len(translated) > 80:
        return translated

    # Examples: "熟田津 にぎたづ 愛媛", "大豆戸 まめと 東京".
    compact_chars = re.sub(r"[\s　・･、,，.。・-]", "", translated)
    if re.search(r"[^\u3040-\u309f\u3400-\u9fff々A-Za-z0-9]", compact_chars):
        return translated

    repaired = re.sub(
        r"(?<=[\u3400-\u9fff々])[\s　]+[\u3040-\u309f]{2,12}(?=[\s　]+[\u3400-\u9fff々])",
        "",
        translated,
    )
    repaired = re.sub(r"(?<=[\u3400-\u9fff々])・(?=[\u3400-\u9fff々])", "、", repaired)
    repaired = re.sub(r"[\s　]{2,}", " ", repaired).strip()
    return normalize_japanese_place_kanji(repaired)


def repair_inline_furigana_reading_residue(dst: str) -> str:
    """Remove conservative inline hiragana readings after CJK names/places."""
    translated = str(dst or "")
    if not translated or not re.search(r"[\u3040-\u309f]", translated):
        return translated

    cjk = r"\u3400-\u9fff"
    repaired = re.sub(
        rf"(?<=[{cjk}])(?:\s+|[（(]\s*)[\u3040-\u309f]{{2,12}}\s*(?:[）)])?\s*(?=[{cjk}])",
        "",
        translated,
    )
    repaired = re.sub(
        rf"(?<=[{cjk}])[（(]\s*[\u3040-\u309f]{{2,12}}\s*[）)](?=([，,。；;、：:\s]|$))",
        "",
        repaired,
    )
    repaired = re.sub(r"[ \t]{2,}", " ", repaired)
    return normalize_japanese_place_kanji(repaired).strip()


def strip_leaked_prompt_context(dst: str) -> str:
    """Remove prompt-only reference blocks leaked by small local models."""
    translated = str(dst or "")
    if "【前文上下文" not in translated and "【后文上下文" not in translated and "【本书内日文残留修复参考" not in translated:
        return translated
    return LEAKED_PROMPT_BLOCK_RE.sub("", translated).strip()


def repair_known_katakana_terms(src: str, dst: str) -> str:
    """Translate known katakana item names that models sometimes preserve."""
    translated = str(dst or "")
    if not translated:
        return ""

    for source, target in load_known_katakana_terms().items():
        escaped_source = re.escape(source)
        escaped_target = re.escape(target)
        translated = re.sub(
            rf'叫作["“「]?{escaped_source}["”」]?的{escaped_target}',
            target,
            translated,
        )
        translated = re.sub(rf'["“「]{escaped_source}["”」]', target, translated)
        if source == "チロリ":
            translated = translated.replace(f"{source}的", f"{target}里的")
        translated = translated.replace(source, target)
    return translated


def normalize_chinese_punctuation(text: str) -> str:
    """Convert Japanese quote glyphs to Simplified-Chinese double quotes.

    The model occasionally leaves ``「」`` in Chinese output. A handful of them
    survived every prior pass in real books (measured: 3 in one 130k-character
    title), which is a visible defect: the reader sees Japanese brackets in the
    middle of Chinese prose.

    Only quotes are converted. ``『』`` becomes ``“”`` as well, since Chinese
    prose does not distinguish the two levels. Brackets that are part of a
    deliberately preserved Japanese citation are left untouched.
    """
    value = str(text or "")
    if not value:
        return ""

    # 已标记为授权引用的日文片段要跳过，避免改坏原样保留的日文
    placeholders: List[str] = []

    def _stash(match: re.Match) -> str:
        placeholders.append(match.group(0))
        return f"\x00{len(placeholders) - 1}\x00"

    value = AUTHORIZED_JAPANESE_SPAN_RE.sub(_stash, value)

    # 「」『』 → “”（成对替换：先开后半）
    value = value.replace("「", "“").replace("」", "”")
    value = value.replace("『", "“").replace("』", "”")

    for index, original in enumerate(placeholders):
        value = value.replace(f"\x00{index}\x00", original)
    return value


def normalize_japanese_kanji_shapes(text: str) -> str:
    """把日式汉字字形归一成简体，但**保留授权引用里的日文原文**。

    背景（真实缺陷）：残留检查只认假名，不管汉字字形。模型实测会把
    「夢水」「亜衣」这类日本新字体直接写进译文，《亡灵夜行》里
    「夢水」出现 84 处却一处都没被拦住——只能靠人工发现。

    为什么必须跳过 ``[[ja:...]]``：
      双语对照块的「原文：」行已被 `mark_bilingual_verse_spans` 包成
      ``[[ja:よにあふさかの…]]``，那里面的汉字是**给读者看的日文原文**
      （例如和歌里的「浅き夢見じ」），转成简体会破坏谜面。

    实现用占位替换而不是正则替换字符类：表外字原样保留，
    且转换只作用于中文部分。
    """
    from jp_kanji_map import to_simplified

    value = str(text or "")
    if not value or "[[ja:" not in value:
        return to_simplified(value)

    parts: List[str] = []
    cursor = 0
    for match in AUTHORIZED_JAPANESE_SPAN_RE.finditer(value):
        parts.append(to_simplified(value[cursor:match.start()]))
        parts.append(match.group(0))       # 原样保留授权引用
        cursor = match.end()
    parts.append(to_simplified(value[cursor:]))
    return "".join(parts)


def postprocess_translation(src: str, dst: Optional[str]) -> str:
    translated = str(dst or "").strip()
    if not translated:
        return ""
    translated = strip_leaked_prompt_context(translated)
    translated = repair_japanese_o_name_prefix_residue(src, translated)
    translated = repair_orphan_japanese_o_name_prefix_residue(translated)
    translated = repair_japanese_san_suffix_residue(translated)
    translated = repair_common_japanese_residue_terms(translated)
    translated = repair_furigana_reading_residue(translated)
    translated = repair_inline_furigana_reading_residue(translated)
    translated = repair_known_katakana_terms(src, translated)
    # 和歌/俳句/字谜的双语对照块：把「原文：」后面的日文标记成授权引用，
    # 否则会被残留检查判成未翻译日文而阻止保存。
    # 必须放在标点归一化之前：归一化会把日式引号换成中文引号，
    # 而标记里的原文要原样保留给读者看。
    translated = mark_bilingual_verse_spans(translated)
    # 日式汉字字形归一（夢→梦、亜→亚）。必须在 mark 之后：
    # 双语块的原文已包成 [[ja:...]]，会被跳过而保留给读者看。
    translated = normalize_japanese_kanji_shapes(translated)
    # 标点归一化放在最后：任何前置修复都可能重新引入日式引号。
    return normalize_chinese_punctuation(translated)


def repair_save_time_japanese_residue(src: str, dst: str) -> str:
    """Best-effort deterministic repairs before final Japanese residue scan."""
    return postprocess_translation(src, dst)


def has_only_trivial_japanese_noise(text: str) -> bool:
    if not text:
        return False
    stripped = strip_allowed_japanese_notation(text)
    if not JAPANESE_KANA_RE.search(stripped):
        return False
    han_count = len(re.findall(r"[\u4e00-\u9fff]", stripped))
    kana_fragments = [f for f in JAPANESE_KANA_FRAGMENT_RE.findall(stripped) if f.strip()]
    total_kana = sum(len(f) for f in kana_fragments)
    if han_count < 8:
        return False
    if len(kana_fragments) > 3 or total_kana > max(3, han_count * 0.05):
        return False
    return True


def is_incomplete_translation(src: str, dst: Optional[str]) -> bool:
    source = (src or "").strip()
    translated = postprocess_translation(source, dst)
    if not translated:
        return True
    if source and translated == source:
        if has_blocking_japanese_residue(source):
            if has_only_trivial_japanese_noise(source):
                return False
            return True
        bare = source.strip('「」『』').strip()
        if len(bare) <= 6:
            return False
    if has_blocking_japanese_residue(translated):
        if has_only_trivial_japanese_noise(translated):
            return False
        return True
    return False


# ---------------------------------------------------------------------------
# 性别称谓一致性检查
# ---------------------------------------------------------------------------
#
# 真实故障（《フラッガーの方程式》AI 译本）：
#   日文原文反复写「村田という男」「この男」，明确是男性；
#   该译本却全书 335 次译成「村田女士」，连男性主角也被写成「东条女士」。
#   推理小说里人物性别是理解人物关系的前提，这类错误足以毁掉阅读体验。
#
# 设计取舍：**主信号放在译文内部**，而不是「从日文推断性别再对比译文」。
#   原因：日文的性别信号（「男」「女」）在同一人名附近共现率很高
#   （实测「村田」附近「男」3 次、「女」2 次），单靠共现推断误报率高。
#   而「同一人名在同一本译文里既被称先生又被称女士」几乎是矛盾的确证，
#   实测正常译本（A）零命中，问题译本（B）命中 3 组。

# 中文里带性别指向的称谓。刻意只收强指向词，避免「老师」「同学」等中性词。
_MALE_TITLES = ("先生", "少爷", "大叔", "老伯", "少爷", "君")
_FEMALE_TITLES = ("女士", "小姐", "夫人", "太太", "少妇")

# 人名 + 称谓。
#
# 这里刻意用**最多 4 字**并以非贪婪方式匹配，再交给
# `_normalize_name_candidate` 剥掉前置虚词。原因是中文没有词边界：
#   过东条先生 → 正则可能抓成「过东条」，需要后处理还原成「东条」。
# 用前瞻确保人名前面的字符不属于另一个人名片段。
_NAME_TITLE_RE = re.compile(
    r"([\u4e00-\u9fff]{2,4}?)(先生|女士|小姐|夫人|太太|少爷|大叔|老伯)"
)

# 这些词经常作为称谓前缀出现，但其实是动词/副词的一部分，需要排除。
_NAME_PREFIX_NOISE = frozenset(
    {
        "这位", "那位", "各位", "有些", "那个", "这个", "怎么", "于是",
        "对于", "关于", "由于", "终于", "属于", "等于", "过了", "看了", "说了",
        "听到", "看到", "觉得", "认为", "所谓", "果然", "可是", "但是", "不过",
    }
)

# 单字虚词/动词前缀：中文没有词边界，正则容易把前面的字粘进人名。
# 例：「过东条先生」→ 粘连「过东条」，需要还原成「东条」。
# 只收在「X+人名+称谓」位置高频出现、且本身绝不会是人名首字的字。
_NAME_SINGLE_CHAR_PREFIX = frozenset(
    "过看了说着对和与跟把被让叫问向从到给这那其之并且也都还又就才很更最"
)


def _normalize_name_candidate(name: str) -> str:
    """把可能粘连的前缀剥掉，尽量还原出人名。

    例：「过东条」→「东条」，「对于山田」→「山田」。
    两字姓名保持不动（中文人名最少两字）；三字及以上才尝试剥前缀，
    因为「小须田」「御园生」这类三字姓必须完整保留。
    """
    if len(name) < 2:
        return name
    # 先剥已知多字噪声前缀（两字噪声也会命中三字姓名，所以放在长度判断之前）
    for noise in _NAME_PREFIX_NOISE:
        if name.startswith(noise) and len(name) - len(noise) >= 2:
            name = name[len(noise):]
            break
    # 再剥单字虚词前缀，但必须保证剥离后仍 >= 2 字
    while len(name) > 2 and name[0] in _NAME_SINGLE_CHAR_PREFIX:
        name = name[1:]
    # 四字以上只保留后三字（中文人名极少四字以上且还要加称谓）
    if len(name) > 3:
        return name[-3:]
    return name


def collect_honorific_usage(text: str) -> Dict[str, Dict[str, int]]:
    """统计「人名 → {称谓: 次数}」。"""
    usage: Dict[str, Dict[str, int]] = {}
    for match in _NAME_TITLE_RE.finditer(text or ""):
        raw_name, title = match.group(1), match.group(2)
        name = _normalize_name_candidate(raw_name)
        if not name or len(name) < 2:
            continue
        usage.setdefault(name, {}).setdefault(title, 0)
        usage[name][title] += 1
    return usage


def find_gender_honorific_conflicts(
    text: str,
    *,
    min_conflict_count: int = 1,
) -> List[Dict[str, Any]]:
    """找出同一人名被冠以性别矛盾称谓的情况。

    返回按冲突强度降序的列表，每项形如::

        {"name": "东条", "male": {"先生": 24}, "female": {"女士": 11}, "total": 35}

    判据：同一人名既有男性强指向称谓、又有女性强指向称谓。
    这类矛盾在正常译文里几乎不出现（实测正常译本零命中），
    在性别错译的译文里会成对出现。
    """
    usage = collect_honorific_usage(text)
    conflicts: List[Dict[str, Any]] = []
    for name, titles in usage.items():
        male = {t: c for t, c in titles.items() if t in _MALE_TITLES}
        female = {t: c for t, c in titles.items() if t in _FEMALE_TITLES}
        if not male or not female:
            continue
        total = sum(male.values()) + sum(female.values())
        if total < max(1, int(min_conflict_count)):
            continue
        conflicts.append(
            {
                "name": name,
                "male": male,
                "female": female,
                "total": total,
            }
        )
    conflicts.sort(key=lambda item: -item["total"])
    return conflicts


def gender_honorific_warning(
    source_texts: List[str],
    translated_texts: List[str],
    *,
    min_conflict_count: int = 3,
) -> Optional[Dict[str, Any]]:
    """整书级性别称谓一致性告警。返回 None 表示未发现矛盾。

    只做告警、不阻塞：称谓用法在极少数语境下确实可能并存
    （例如同一段里既提到「山田先生」又提到「山田女士」指父女两人），
    因此阈值默认取 3 次，把偶发巧合过滤掉。
    """
    joined = "\n".join(str(t or "") for t in translated_texts or [])
    if not joined.strip():
        return None
    conflicts = find_gender_honorific_conflicts(joined, min_conflict_count=min_conflict_count)
    if not conflicts:
        return None
    # 二次过滤：同一姓氏下面若两侧都很零星，多半是不同人物，不报。
    strong = [
        item
        for item in conflicts
        if sum(item["male"].values()) >= 2 or sum(item["female"].values()) >= 2
    ]
    if not strong:
        return None
    summary = "；".join(
        f"{item['name']}（"
        + "/".join(f"{k}×{v}" for k, v in {**item['male'], **item['female']}.items())
        + "）"
        for item in strong[:5]
    )
    return {
        "kind": "gender_honorific_conflict",
        "conflicts": strong,
        "count": len(strong),
        "message": (
            f"发现 {len(strong)} 个人名同时使用了男性和女性称谓，疑似性别错译：{summary}。"
            "请检查这些人物的实际性别，并统一称谓。"
        ),
    }


# ---------------------------------------------------------------------------
# 章节标题重复检测
# ---------------------------------------------------------------------------
#
# 真实故障（《フラッガーの方程式》AI 译本）：
#   原书 p-001 是「終わりに」（开篇结语），p-008 是「エピローグ」（真正的尾声）。
#   该译本把两者**都译成「尾声」**，于是全书出现两个「尾声」，
#   读者完全分不清哪个是开篇、哪个是结局。
#
# 根因：章节标题被当作普通段落送进批量翻译，丢失了「这是开篇页」的语境，
# 模型把「終わりに」直译成了「尾声」，与真正的「エピローグ」撞车。
#
# 本节只做**检测**：同一本书里出现两个同名章节标题必然不合理，
# 属于可本地判断的结构性矛盾。

# 这些文件不是正文章节，标题不参与重复判定。
_NON_CHAPTER_FILE_MARKERS = (
    "navigation",
    "nav.",
    "toc",
    "cover",
    "colophon",
    "copyright",
    "caution",
    "translation_notice",
)

# 章节标题不太可能以句末标点结尾；带句末标点的短段落多半是对白或正文。
# 注意必须包含闭引号：中文对白的结尾是「。”」「？”」这种组合，
# 只看句号会漏掉——那正是把一句对白误判成标题的原因。
_TITLE_END_PUNCT = "。！？!?…；;”』」）)】"

# 一个块元素（p / div / h1-h6）。
_HTML_BLOCK_RE = re.compile(r"<(p|div|h[1-6])[^>]*>(.*?)</\1>", re.S)
_HTML_TAG_RE = re.compile(r"<[^>]+>", re.S)


def extract_chapter_headings(
    documents: Dict[str, str],
    *,
    max_title_length: int = 20,
) -> List[Dict[str, str]]:
    """从「文件名 → HTML 文本」的映射里提取章节标题候选。

    判定规则（依据真实 EPUB 结构实测）：
    取每份正文 HTML 里的**第一个非空块元素**文本；若长度不超过
    `max_title_length` 且不以句末标点结尾，视为章节标题。

    为什么不用 h1~h3：实测该书原版（角川 EPUB）用 `<div>` 承载标题，
    根本不存在 h1。若只认 h1 会漏检；而正文里的 `<p>` 对白也常是短句，
    只靠长度会误判。用「文件首个块」这个位置信号最贴近原书结构。

    返回 ``[{"file": ..., "title": ...}, ...]``，按文件名排序。
    """
    headings: List[Dict[str, str]] = []
    for filename in sorted(documents or {}):
        lowered = filename.lower()
        if any(marker in lowered for marker in _NON_CHAPTER_FILE_MARKERS):
            continue
        html = documents[filename] or ""
        if not html.strip():
            continue
        for match in _HTML_BLOCK_RE.finditer(html):
            text = _HTML_TAG_RE.sub("", match.group(2))
            text = re.sub(r"\s+", " ", text).strip()
            if not text:
                continue
            # 只看第一个非空块，随后立即退出
            if len(text) <= max_title_length and text[-1] not in _TITLE_END_PUNCT:
                headings.append({"file": filename, "title": text})
            break
    return headings


def find_duplicate_chapter_titles(
    documents: Dict[str, str],
    *,
    max_title_length: int = 20,
) -> List[Dict[str, Any]]:
    """找出同一本书里重复的章节标题。

    返回按重复次数降序的列表，每项形如::

        {"title": "尾声", "count": 2, "files": ["p-001.xhtml", "p-008.xhtml"]}
    """
    headings = extract_chapter_headings(documents, max_title_length=max_title_length)
    grouped: Dict[str, List[str]] = {}
    for item in headings:
        grouped.setdefault(item["title"], []).append(item["file"])
    duplicates = [
        {"title": title, "count": len(files), "files": list(files)}
        for title, files in grouped.items()
        if len(files) > 1
    ]
    duplicates.sort(key=lambda item: (-item["count"], item["title"]))
    return duplicates


def chapter_title_conflict_warning(
    documents: Dict[str, str],
    *,
    max_title_length: int = 20,
) -> Optional[Dict[str, Any]]:
    """章节标题重复的整书级告警。返回 None 表示未发现重复。

    只告警、不阻塞：极少数书里确实可能有两章同名（例如「第一话／第二话」
    分在不同卷中），但那属于合集结构；单本 EPUB 出现同名章节标题，
    绝大多数情况是标题翻译撞车。
    """
    duplicates = find_duplicate_chapter_titles(
        documents, max_title_length=max_title_length
    )
    if not duplicates:
        return None
    summary = "；".join(
        f"「{item['title']}」×{item['count']}" for item in duplicates[:5]
    )
    return {
        "kind": "duplicate_chapter_title",
        "duplicates": duplicates,
        "count": len(duplicates),
        "message": (
            f"发现 {len(duplicates)} 个重复章节标题：{summary}。"
            "同名章节会让读者无法区分先后顺序，通常是标题翻译撞车"
            "（例如「終わりに」与「エピローグ」都被译成「尾声」）。"
        ),
    }




# 整书级长度比（中文/日文）的正常区间。
#
# 依据：实测 4 组「日文原作 + 对应中文译本」的真实配对，整书总字符比为
#   1,000,086 字符口径下：0.76 / 0.70 / 0.74 / 1.18
# 取 [0.55, 1.60] 作为正常区间，给译本风格差异留出余量。
#
# 为什么不按段落判定：段落顺序无法可靠对齐，实测段落级比值中位数只有 0.34，
# 误报率极高。整书统计能抵消对齐噪声，代价是只能发现**整本**级别的漏译。
#
# 已知盲区：整本未翻译时比值 ≈ 1.0，落在正常区间内，此法发现不了。
# 因此这里只用于「整书级告警」，不参与逐段阻塞判定。
BOOK_LENGTH_RATIO_MIN = 0.55
BOOK_LENGTH_RATIO_MAX = 1.60


def book_length_ratio_warning(
    source_texts: List[str],
    translated_texts: List[str],
    *,
    min_chars: int = 2000,
) -> Optional[Dict[str, Any]]:
    """整书级漏译/膨胀告警。返回 None 表示正常或样本不足。

    只做告警，不阻塞保存：比值受译者风格、标点密度、是否保留原歌等影响，
    不足以作为硬性质量门禁。
    """
    src_chars = sum(len(re.sub(r"\s+", "", str(t or ""))) for t in source_texts or [])
    dst_chars = sum(len(re.sub(r"\s+", "", str(t or ""))) for t in translated_texts or [])
    if src_chars < max(0, int(min_chars)) or dst_chars <= 0:
        return None
    ratio = dst_chars / src_chars
    if BOOK_LENGTH_RATIO_MIN <= ratio <= BOOK_LENGTH_RATIO_MAX:
        return None
    if ratio < BOOK_LENGTH_RATIO_MIN:
        kind = "likely_omission"
        message = (
            f"译文总长度仅为原文的 {ratio:.0%}（正常约 {BOOK_LENGTH_RATIO_MIN:.0%}"
            f"～{BOOK_LENGTH_RATIO_MAX:.0%}），疑似整本漏译或大量段落被压缩。"
        )
    else:
        kind = "likely_expansion"
        message = (
            f"译文总长度达到原文的 {ratio:.0%}（正常约 {BOOK_LENGTH_RATIO_MIN:.0%}"
            f"～{BOOK_LENGTH_RATIO_MAX:.0%}），疑似模型大量补充了原文没有的内容。"
        )
    return {
        "kind": kind,
        "ratio": round(ratio, 3),
        "source_chars": src_chars,
        "translated_chars": dst_chars,
        "message": message,
    }


# ---------------------------------------------------------------------------
# 专名简繁变体检测
# ---------------------------------------------------------------------------
#
# 真实故障（《彼女が追ってくる》中译本）：
#   同一角色「山縣」在 115 处译成简体「山县」，却在参与者名单等 5 处
#   保留日文繁体「山縣」，全书出现两种写法。
#
# 根因：术语表只覆盖了叙述流里的高频出现，名单式段落（「社长，山縣一二三。」
# 这种）走的是另一条路径，没吃到术语表替换。
#
# 这类问题的特征很好认：**同一本书里同时出现某字的繁简两种写法**。
# 只需要覆盖「日文专名里高频出现、且中文写法不同」的字，不必做全量简繁转换。

# 日文专名常见汉字 → 简体中文写法。
# 刻意只收名字/地名里高频出现的字，避免动到正文用字（如「干」「发」这类
# 一简对多繁的字没有收录，以免误改）。
_NAME_TRAD_TO_SIMP = {
    "縣": "县", "會": "会", "國": "国", "實": "实", "寫": "写", "點": "点",
    "數": "数", "據": "据", "東": "东", "馬": "马", "鳥": "鸟", "魚": "鱼",
    "龍": "龙", "鳳": "凤", "藝": "艺", "術": "术", "廣": "广", "館": "馆",
    "閣": "阁", "產": "产", "業": "业", "經": "经", "濟": "济", "週": "周",
    "間": "间", "開": "开", "關": "关", "門": "门", "題": "题", "報": "报",
    "紙": "纸", "筆": "笔", "記": "记", "話": "话", "語": "语", "譯": "译",
    "誤": "误", "訂": "订", "齋": "斋", "權": "权", "場": "场", "學": "学",
    "邊": "边", "辺": "边", "沢": "泽", "澤": "泽", "広": "广", "徳": "德",
    "恵": "惠", "絵": "绘", "桜": "樱", "鉄": "铁", "銭": "钱", "黒": "黑",
    "浜": "滨", "島": "岛", "嶋": "岛", "岡": "冈", "斉": "齐", "斎": "斋",
    "薬": "药", "図": "图", "団": "团", "戦": "战",
}


def find_traditional_name_variants(text: str) -> List[Dict[str, Any]]:
    """找出「同一专名既有繁体写法又有简体写法」的情况。

    只报告**两者同时出现**的字：如果全书只用繁体（例如译者统一保留日文原名），
    那是风格选择，不告警；同时出现才说明是不一致。

    返回 ``[{"traditional": "縣", "simplified": "县", "trad_count": 5,
    "simp_count": 115}, ...]``，按繁体出现次数降序。
    """
    if not text:
        return []
    findings: List[Dict[str, Any]] = []
    for trad, simp in _NAME_TRAD_TO_SIMP.items():
        trad_count = text.count(trad)
        if trad_count <= 0:
            continue
        simp_count = text.count(simp)
        if simp_count <= 0:
            continue
        findings.append(
            {
                "traditional": trad,
                "simplified": simp,
                "trad_count": trad_count,
                "simp_count": simp_count,
            }
        )
    findings.sort(key=lambda item: -item["trad_count"])
    return findings


def name_variant_warning(
    translated_texts: List[str],
    *,
    min_trad_count: int = 1,
) -> Optional[Dict[str, Any]]:
    """整书级专名简繁混用告警。返回 None 表示一致。

    只告警、不阻塞：极少数情况下繁简并存是有意的（例如正文引用日文原文），
    但同一专名混用绝大多数是翻译不一致。
    """
    joined = "\n".join(str(t or "") for t in translated_texts or [])
    if not joined.strip():
        return None
    findings = [
        item
        for item in find_traditional_name_variants(joined)
        if item["trad_count"] >= max(1, int(min_trad_count))
    ]
    if not findings:
        return None
    detail = "；".join(
        f"「{item['traditional']}」{item['trad_count']} 处 / "
        f"「{item['simplified']}」{item['simp_count']} 处"
        for item in findings[:5]
    )
    return {
        "kind": "traditional_simplified_mix",
        "findings": findings,
        "count": len(findings),
        "message": (
            f"发现 {len(findings)} 组专名简繁混用：{detail}。"
            "同一专名在书中出现两种写法会让读者以为是不同的人或物，"
            "通常是术语表没覆盖到的段落（如名单、表格）造成的。"
        ),
    }


# ---------------------------------------------------------------------------
# 英文残留检测
# ---------------------------------------------------------------------------
#
# 真实故障（《欢迎来到"推理之馆"》中译本）：
#   「整张桌子连同堆成小山的 sandwiches 一起炸开了」
#   「梦水把手伸进了西装的 pocket」
#   普通名词没被翻译，直接以英文夹在中文句子里。
#
# **判据必须严格**，因为译文里本来就有大量正当英文：
#   - 品牌/商品名：ORIENT EXPRESS、POCHI AMAZON
#   - 书名/丛书：Magazine Z、Mystery Land、YA! ENTERTAINMENT
#   - 角色台词：Good luck!、Good Night.
#   - 术语解释：illusion 是什么意思
#   - 缩写：UFO / RPG / DVD / WHO
#   - 外语对话：非洲语 "A nka go thusa?"
#
# 实测发现：用「夹在中文句子中间、且不在引号/书名号内」这个判据，
# 在 4 本真实译本上只命中 1 处（sandwiches），准确率很高。

# 书名号/引号包裹的英文视为正当引用，不参与检测。
#
# 注意：这里的遮蔽与下面的正则存在冗余（引号本身不在正则的"中文"字符集里，
# 通常已能阻断匹配），但保留它可防住「中文 + 空格 + 引号 + 空格 + 英文」
# 这类边界情况，成本极低。
_QUOTED_SPAN_RE = re.compile(
    r"《[^》]*》|〈[^〉]*〉|“([^”]*)”|『([^』]*)』|「([^」]*)」|\([^)]*\)|（[^）]*）"
)

# 英文词后紧跟「（中文释义）」时，视为带注释的术语，不算残留。
#   「这叫做 sandwiches（三明治）」← 有释义，属正当
#   「西装的 pocket。」           ← 无释义，是真残留
_GLOSSED_ENGLISH_RE = re.compile(
    r"([A-Za-z][A-Za-z'-]{2,24})\s*(?:\([^)]*[\u4e00-\u9fff][^)]*\)|（[^）]*[\u4e00-\u9fff][^）]*）)"
)

# 中文语境里夹入的英文词（前面是中文/中文标点 + 空格）。
#
# 尾部的 `\s*` 加上「中文/中文标点」的前瞻，是为了覆盖两种真实形态：
#   「堆成小山的 sandwiches 一起炸开了」← 英文词后带空格
#   「西装的 pocket。」                 ← 英文词后直接跟句号
# 早期版本要求英文词两侧都有空格，漏掉了后一种。
_ENGLISH_BETWEEN_CJK_RE = re.compile(
    r"(?:[\u4e00-\u9fff]|[\u3001\u3002\uff0c\uff1b\uff1a\uff01\uff1f\u2026\u2014])"
    r"[ \t\u3000]+"
    r"([A-Za-z][A-Za-z'-]{2,24})"
    r"(?=\s*(?:[\u4e00-\u9fff]|[\u3001\u3002\uff0c\uff1b\uff1a\uff01\uff1f\u2026\u2014]))"
)

# 常见但正当的英文（缩写、品牌、游戏术语等），不报告。
_ALLOWED_ENGLISH = frozenset(
    {
        # 缩写
        "UFO", "RPG", "DVD", "WHO", "TV", "CD", "PC", "AI", "GPS", "LED", "OK",
        "VS", "HF", "BMW", "POCHI", "AMAZON", "ORIENT", "EXPRESS", "BOX",
        "KCDX", "ENTERTAINMENT", "Novels", "Mystery", "Magazine", "Night",
        # 作品名/品牌常见词
        "Queen", "Good", "luck", "morning", "Dream", "Have", "Nice", "And",
        "Polo", "Xperia", "Christmas", "Perfect", "Girl", "Run", "Enjoy",
        "your", "Flagger", "flag", "Fragger", "Jump", "BEST", "TOP", "TSUTOMU",
        # 术语/外来语
        "illusion", "cosplay", "anima", "nka", "go", "thusa", "give", "take",
        "Credor", "Lancia", "Delta", "Integrale", "Pro", "Trek", "Asami",
        "Ishimochi", "amazon",
    }
)


def find_english_residue(text: str) -> List[Dict[str, Any]]:
    """找出夹在中文句子中间、未被引号包裹、且不属于常见正当用法的英文词。

    返回 ``[{"word": "sandwiches", "count": 2, "sample": "...上下文..."}, ...]``，
    按出现次数降序。
    """
    if not text:
        return []
    # 先把引号/书名号/括号内的内容抹掉，避免误报正当引用
    masked = _QUOTED_SPAN_RE.sub(lambda m: "　" * len(m.group(0)), text)

    found: Dict[str, Dict[str, Any]] = {}
    # 收集「已带中文释义」的英文词位置，这些不算残留
    glossed_positions = {m.start(1) for m in _GLOSSED_ENGLISH_RE.finditer(text)}
    for match in _ENGLISH_BETWEEN_CJK_RE.finditer(masked):
        word = match.group(1)
        if word in _ALLOWED_ENGLISH or word.lower() in _ALLOWED_ENGLISH:
            continue
        # 全大写的常见缩写（2-5 位）也放过
        if word.isupper() and 2 <= len(word) <= 5:
            continue
        # 后面紧跟「（中文释义）」的属于术语注释，不是残留
        if match.start(1) in glossed_positions:
            continue
        entry = found.setdefault(word, {"word": word, "count": 0, "sample": ""})
        entry["count"] += 1
        if not entry["sample"]:
            start = max(0, match.start() - 40)
            entry["sample"] = re.sub(r"\s+", " ", text[start: match.end() + 40]).strip()

    return sorted(found.values(), key=lambda item: (-item["count"], item["word"]))


def english_residue_warning(
    translated_texts: List[str],
    *,
    min_total: int = 1,
) -> Optional[Dict[str, Any]]:
    """整书级英文残留告警。返回 None 表示未发现。

    只告警、不阻塞：译文里夹英文有时是刻意的（如表现角色说外语），
    因此只提示、不拦截保存。
    """
    joined = "\n".join(str(t or "") for t in translated_texts or [])
    if not joined.strip():
        return None
    findings = find_english_residue(joined)
    total = sum(item["count"] for item in findings)
    if total < max(1, int(min_total)):
        return None
    detail = "；".join(f"{item['word']}×{item['count']}" for item in findings[:5])
    return {
        "kind": "english_residue",
        "findings": findings,
        "count": len(findings),
        "total": total,
        "message": (
            f"发现 {len(findings)} 个英文词夹在中文句子中间（共 {total} 处）：{detail}。"
            "普通名词/动词通常应译为中文；若是刻意的外语对白或术语说明，可忽略此提示。"
        ),
    }


# ---------------------------------------------------------------------------
# 中文排版扫描
# ---------------------------------------------------------------------------
#
# 四类纯机械规则，不需要模型、不需要上下文，命中即确定。
# 这些问题的共同点是「机器翻译常见、人工校对一眼能看出」，但靠读全文找
# 极其费时——尤其是一本书几十万字时。
#
# 判定原则：**只报确定的问题，不报可疑的问题**。每条都要能解释清楚
# 「为什么这是错的」，否则宁可放过。

# 全角/半角引号混用：正文里同时出现 “ ” 与 " 时，通常是机器翻译换行
# 或分段造成的。纯英文段落全用半角是正常的，所以要求「两者并存」才报。
#
# 实测教训：早期版本只要「存在 ≥1 个半角引号」就报，结果全书 3132 个全角
# 引号里夹了 1 个半角引号（多半是某个缩写或笔误），直接产出 6379 条告警。
# 真正该报的是「半角引号成规模出现」，因此加了比例门槛。
_FULL_QUOTE_CHARS = "“”‘’「」『』"
_HALF_QUOTE_CHARS = '"\''
_HALF_QUOTE_MIN_SHARE = 0.02  # 半角引号占比低于 2% 视为个例噪声，不报

# 连续标点：中文规范里不出现 。。 ！？ 这类叠用（省略号 …… 和破折号 —— 除外）。
_REPEATED_PUNCT_RE = re.compile(r"([，。；：！？、])\1+")

# 汉字之间的多余空格：机器翻译按词切分时常留下 "他 说 道" 这种空格。
# 只针对「汉字 空格 汉字」，避免误伤中英混排（"使用 EPUB 格式" 是正常的）。
_CJK_SPACE_CJK_RE = re.compile(r"([\u4e00-\u9fff])[ \t]+([\u4e00-\u9fff])")

# 目录页/标题清单的特征：原文里本来就用空格分隔条目，不能算「多余空格」。
# 例如「目 录」「序 章」「第一章 箱根会」「封面 目录 后记」。
_CJK_SPACE_IGNORE_LEFT = frozenset("录序章节目次封面后记解说正文卷回幕")
_CJK_SPACE_IGNORE_PATTERNS = (
    re.compile(r"^目\s*录$"),
    re.compile(r"^序\s*章$"),
    re.compile(r"^第[一二三四五六七八九十百零〇\d]+\s*[章节回幕卷]"),
    re.compile(r"^(封面|封底|后记|解说|目次)\s"),
    re.compile(r"^(序|终)\s*章$"),
)

# 括号不配平：全角括号必须成对。计数法（左括号数 != 右括号数）即可发现
# 绝大多数问题，且不会误报正常的嵌套。
_BRACKET_PAIRS = (("（", "）"), ("【", "】"), ("〔", "〕"))


def find_quote_style_mix(text: str) -> List[Dict[str, Any]]:
    """全角与半角引号混用：返回命中的上下文片段。

    只在半角引号达到一定占比时才报——零星一两个半角引号属于个例噪声，
    会造成大量无意义告警。
    """
    if not text:
        return []
    full_count = sum(text.count(ch) for ch in _FULL_QUOTE_CHARS)
    half_count = sum(text.count(ch) for ch in _HALF_QUOTE_CHARS)
    total = full_count + half_count
    # 纯英文对话用半角、纯中文用全角都正常，必须两者都有才可疑
    if full_count == 0 or half_count == 0 or total == 0:
        return []
    if half_count / total < _HALF_QUOTE_MIN_SHARE:
        return []

    findings: List[Dict[str, Any]] = []
    for match in re.finditer(r"[\"'“”]", text):
        ch = match.group(0)
        start = max(0, match.start() - 20)
        end = min(len(text), match.end() + 20)
        findings.append(
            {
                "char": ch,
                "position": match.start(),
                "context": re.sub(r"\s+", " ", text[start:end]).strip(),
            }
        )
    return findings


def find_repeated_punctuation(text: str) -> List[Dict[str, Any]]:
    """连续重复的中文标点，如「。。」「！！」。

    书名号内的重复标点不算：作品名「复活！！虹北学园文艺部」里的
    感叹号是原题的一部分，不应改。
    """
    if not text:
        return []
    findings: List[Dict[str, Any]] = []
    for match in _REPEATED_PUNCT_RE.finditer(text):
        start = max(0, match.start() - 20)
        end = min(len(text), match.end() + 20)
        context = re.sub(r"\s+", " ", text[start:end]).strip()
        # 判断是否落在书名号/引号引用的作品名内
        before = text[max(0, match.start() - 40): match.start()]
        if before.count("《") > before.count("》"):
            continue
        findings.append(
            {
                "punct": match.group(1),
                "repeated": match.group(0),
                "count": len(match.group(0)),
                "context": context,
            }
        )
    return findings


def _is_toc_style_spacing(context: str, left: str, right: str) -> bool:
    """判断这处空格是否属于「目录/标题条目分隔」，而非翻译残留。

    实测（《她追了过来》《旗手的方程式》）：
    目录页原本就是「目 录」「序 章」「第一章 箱根会」这种排版，
    它们会被「汉字 空格 汉字」规则全部命中，产生几十条无意义告警。
    """
    snippet = context.strip()
    if not snippet:
        return False
    # 目录关键词紧邻空格：如「目 录」「序 章」「封面 目录」
    if left in _CJK_SPACE_IGNORE_LEFT and right in _CJK_SPACE_IGNORE_LEFT:
        return True
    for pattern in _CJK_SPACE_IGNORE_PATTERNS:
        if pattern.search(snippet):
            return True
    # 「第一章 箱根会」这类：左字是章序号且右侧紧跟空格
    if left in "章回幕卷节" and right:
        return True
    return False


def find_cjk_spacing(text: str) -> List[Dict[str, Any]]:
    """汉字之间多余的空格，如「他 说 道」。

    目录页的条目分隔（「目 录」「封面 目录 旗手的方程式 后记 解说」）不算。

    实测难点：目录页是一整串「标题 标题 标题」，且这种串往往**没有句末
    标点**，靠切句或密度都难判断（一串 60 字的目录里密度同样很低）。
    最终改用**局部窗口密度**：以每处空格为中心取 ±40 字窗口，
    窗口内如果空格出现得又密又均匀，就是目录式排版，不是句中残留。
    正常句子里的多余空格（「夏洛克 福尔摩斯」）窗口内只有 1~2 处。
    """
    if not text:
        return []

    findings: List[Dict[str, Any]] = []
    matches = list(_CJK_SPACE_CJK_RE.finditer(text))
    if not matches:
        return []

    for match in matches:
        # 取邻近 ±40 字的窗口，统计该窗口内有多少处同类空格
        window_start = max(0, match.start() - 40)
        window_end = min(len(text), match.end() + 40)
        window = text[window_start:window_end]
        window_hits = len(_CJK_SPACE_CJK_RE.findall(window))
        cjk_in_window = len(re.findall(r"[\u4e00-\u9fff]", window))

        # 目录式排版：窗口内空格密集（平均每 8 个汉字就有一处空格）。
        # 实测标定：《旗手的方程式》目录串 ratio≈6.1，
        # 正常句子（「夏洛克 福尔摩斯」）ratio≈9.5，取 8 作分界。
        if cjk_in_window and window_hits >= 3 and (cjk_in_window / window_hits) <= 8:
            continue

        start = max(0, match.start() - 15)
        end = min(len(text), match.end() + 15)
        context = re.sub(r"\s+", " ", text[start:end]).strip()
        if _is_toc_style_spacing(context, match.group(1), match.group(2)):
            continue
        findings.append(
            {
                "left": match.group(1),
                "right": match.group(2),
                "context": context,
            }
        )
    return findings


def find_unbalanced_brackets(text: str) -> List[Dict[str, Any]]:
    """括号数量不配对，如只有「（」没有「）」。"""
    if not text:
        return []
    findings: List[Dict[str, Any]] = []
    for left, right in _BRACKET_PAIRS:
        opened = text.count(left)
        closed = text.count(right)
        if opened != closed:
            findings.append(
                {
                    "pair": f"{left}{right}",
                    "opened": opened,
                    "closed": closed,
                    "diff": opened - closed,
                }
            )
    return findings


def layout_scan_warning(
    translated_texts: List[str],
    *,
    min_total: int = 1,
) -> Optional[Dict[str, Any]]:
    """整书级中文排版扫描。返回 None 表示未发现问题。

    只告警、不阻塞：排版问题不影响文本正确性，但影响成书观感。
    每一项都给出具体上下文，便于人工快速核对。
    """
    joined = "\n".join(str(t or "") for t in translated_texts or [])
    if not joined.strip():
        return None

    quotes = find_quote_style_mix(joined)
    repeated = find_repeated_punctuation(joined)
    spacing = find_cjk_spacing(joined)
    brackets = find_unbalanced_brackets(joined)

    total = len(quotes) + len(repeated) + len(spacing) + sum(
        abs(item["diff"]) for item in brackets
    )
    if total < max(1, int(min_total)):
        return None

    parts = []
    if quotes:
        sample = quotes[0]["context"]
        parts.append(f"引号全半角混用 {len(quotes)} 处（例：{sample}）")
    if repeated:
        sample = repeated[0]["repeated"]
        parts.append(f"连续标点 {len(repeated)} 处（例：「{sample}」）")
    if spacing:
        sample = spacing[0]["context"]
        parts.append(f"汉字间多余空格 {len(spacing)} 处（例：{sample}）")
    if brackets:
        detail = "、".join(
            f"{item['pair']} 左{item['opened']}/右{item['closed']}" for item in brackets
        )
        parts.append(f"括号不配对（{detail}）")

    return {
        "kind": "layout_issues",
        "quotes": quotes,
        "repeated_punct": repeated,
        "cjk_spacing": spacing,
        "brackets": brackets,
        "total": total,
        "message": "发现中文排版问题：" + "；".join(parts) + "。",
    }


