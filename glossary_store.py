import csv
import io
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)


DEFAULT_GLOSSARY_CATEGORIES = [
    "Person",
    "Location",
    "Org",
    "Item",
    "Skill",
    "Creature",
    # 诡计类：密室、叙述性诡计、不在场证明、死前留言、暗号等。
    #
    # 为什么单独一类而不并入 Item：推理小说的核心术语需要与普通道具
    # 分开管理。混在 Item 里既不好检索，也不方便针对"不得提前解释"
    # 这类约束施加专门规则（见 _spoiler_protection_rule）。
    "Trick",
]
GLOSSARY_ALIAS_KEYS = ("aliases", "alias", "zh_aliases", "chinese_aliases", "中文别名", "别名", "variants")
GLOSSARY_CSV_COLUMNS = ["category", "src", "dst", "info", "source", "policy", "aliases"]


def normalize_aliases(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        for prefix in ("中文别名:", "中文别名：", "别名:", "别名：", "aliases:", "alias:"):
            if text.lower().startswith(prefix.lower()):
                text = text[len(prefix):].strip()
                break
        raw_items = re_split_aliases(text)
    elif isinstance(value, (list, tuple, set)):
        raw_items = []
        for item in value:
            raw_items.extend(normalize_aliases(item))
    else:
        raw_items = [str(value).strip()]

    result: List[str] = []
    for item in raw_items:
        alias = str(item or "").strip()
        if len(alias) < 2:
            continue
        if alias and alias not in result:
            result.append(alias)
    return result


def glossary_to_csv_text(glossary: Dict[str, Any]) -> str:
    normalized, _ = normalize_glossary_payload(glossary or {})
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=GLOSSARY_CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for category in DEFAULT_GLOSSARY_CATEGORIES:
        for entry in normalized.get(category, []):
            if not isinstance(entry, dict):
                continue
            src = str(entry.get("original", entry.get("src", ""))).strip()
            dst = str(entry.get("translation", entry.get("dst", ""))).strip()
            if not src or not dst:
                continue
            writer.writerow(
                {
                    "category": category,
                    "src": src,
                    "dst": dst,
                    "info": str(entry.get("info", "")).strip(),
                    "source": str(entry.get("source", "")).strip(),
                    "policy": normalize_policy(entry.get("policy", entry.get("enforcement", ""))),
                    "aliases": "、".join(_entry_aliases(entry)),
                }
            )
    return "\ufeff" + output.getvalue()


def glossary_from_csv_text(text: str) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, int]]:
    """Parse DocuTranslate-style src,dst CSV into QML/V4 categorized glossary."""

    raw = str(text or "")
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    reader = csv.DictReader(io.StringIO(raw))
    payload: Dict[str, List[Dict[str, Any]]] = {category: [] for category in DEFAULT_GLOSSARY_CATEGORIES}
    stats = {"accepted": 0, "skipped": 0, "conflicts": 0}
    if not reader.fieldnames:
        return payload, stats

    def pick(row: Dict[str, Any], *keys: str) -> str:
        lowered = {str(k or "").strip().lower(): v for k, v in (row or {}).items()}
        for key in keys:
            if key in row and row.get(key) is not None:
                return str(row.get(key) or "").strip()
            low = key.lower()
            if low in lowered and lowered[low] is not None:
                return str(lowered[low] or "").strip()
        return ""

    seen = set()
    for row in reader:
        src = pick(row, "src", "original", "原文", "术语", "source")
        dst = pick(row, "dst", "translation", "译文", "译名", "target")
        if not src or not dst:
            stats["skipped"] += 1
            continue
        if src in seen:
            stats["skipped"] += 1
            continue
        seen.add(src)
        category = pick(row, "category", "cat", "分类") or "Item"
        if category not in DEFAULT_GLOSSARY_CATEGORIES:
            category = "Item"
        entry: Dict[str, Any] = {"original": src, "translation": dst}
        info = pick(row, "info", "note", "备注")
        source = pick(row, "source", "来源")
        policy = normalize_policy(pick(row, "policy", "enforcement", "策略"))
        aliases = normalize_aliases(pick(row, "aliases", "alias", "别名", "中文别名"))
        if info:
            entry["info"] = info
        if source:
            entry["source"] = source
        if policy:
            entry["policy"] = policy
        aliases = [alias for alias in aliases if alias not in {src, dst}]
        if aliases:
            entry["aliases"] = aliases
        payload[category].append(entry)
        stats["accepted"] += 1
    return payload, stats


def re_split_aliases(text: str) -> List[str]:
    return [part.strip() for part in re.split(r"[\n,，;；、|]+", str(text or "")) if part.strip()]


def _entry_aliases(entry: Dict[str, Any]) -> List[str]:
    if not isinstance(entry, dict):
        return []
    aliases: List[str] = []
    for key in GLOSSARY_ALIAS_KEYS:
        if key in entry:
            for alias in normalize_aliases(entry.get(key)):
                if alias not in aliases:
                    aliases.append(alias)
    return aliases


def _merge_aliases(base: Dict[str, Any], aliases: Any, *, original: str = "", translation: str = "") -> None:
    current = normalize_aliases(base.get("aliases"))
    for alias in normalize_aliases(aliases):
        if alias in {str(original or "").strip(), str(translation or "").strip()}:
            continue
        if alias not in current:
            current.append(alias)
    if current:
        base["aliases"] = current


def glossary_prompt_payload(glossary: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Return glossary data used by translation prompts/cache keys.

    Chinese aliases are post-translation normalization metadata and must not
    change normal translation prompts or invalidate translation cache entries.
    """

    normalized, _ = normalize_glossary_payload(glossary or {})
    prompt_payload: Dict[str, List[Dict[str, Any]]] = {c: [] for c in DEFAULT_GLOSSARY_CATEGORIES}
    for category in DEFAULT_GLOSSARY_CATEGORIES:
        for entry in normalized.get(category, []):
            if not isinstance(entry, dict):
                continue
            prompt_payload[category].append(
                {key: value for key, value in entry.items() if key != "aliases"}
            )
    return prompt_payload


def normalize_policy(value: Any) -> str:
    """Normalize glossary enforcement policy.

    Supported values:
    - force: must be enforced by proofreading
    - reference: prompt-only hint, not enforced by proofreading
    - contextual: use only when the note/context matches
    - preserve: keep the source term unchanged in Chinese output
    - ignore: never send/enforce this entry
    """
    raw = str(value or "").strip().lower()
    if raw in {"force", "forced", "confirm", "confirmed", "strict", "强制", "强制使用", "固定", "已确认"}:
        return "force"
    if raw in {"reference", "ref", "weak", "suggestion", "参考", "仅供参考", "弱", "不强制"}:
        return "reference"
    if raw in {"context", "contextual", "context-only", "上下文", "上下文命中", "按上下文", "语境命中"}:
        return "contextual"
    if raw in {"preserve", "keep", "keep-source", "keep_original", "保留", "保留原文", "不翻译"}:
        return "preserve"
    if raw in {"ignore", "ignored", "off", "skip", "忽略", "忽略校对", "禁用"}:
        return "ignore"
    return ""


def normalize_glossary_payload(payload: Dict[str, Any]) -> Tuple[Dict[str, List[Dict[str, str]]], Dict[str, int]]:
    normalized: Dict[str, List[Dict[str, str]]] = {c: [] for c in DEFAULT_GLOSSARY_CATEGORIES}
    stats = {"accepted": 0, "skipped": 0, "conflicts": 0}
    seen_by_original: Dict[str, str] = {}

    def _add_entry(
        src_raw: Any,
        dst_raw: Any,
        category: str = "Item",
        info_raw: Any = "",
        source_raw: Any = "",
        policy_raw: Any = "",
        aliases_raw: Any = None,
    ):
        src = str(src_raw).strip()
        dst = str(dst_raw).strip()
        info = str(info_raw).strip()
        source = str(source_raw).strip()
        policy = normalize_policy(policy_raw)
        if not src or not dst:
            stats["skipped"] += 1
            return
        if category not in DEFAULT_GLOSSARY_CATEGORIES:
            category = "Item"
        prev = seen_by_original.get(src)
        if prev is not None:
            if prev != dst:
                stats["conflicts"] += 1
            stats["skipped"] += 1
            return
        seen_by_original[src] = dst
        entry = {"original": src, "translation": dst}
        if info:
            entry["info"] = info
        if source:
            entry["source"] = source
        if policy:
            entry["policy"] = policy
        aliases = [alias for alias in normalize_aliases(aliases_raw) if alias not in {src, dst}]
        if aliases:
            entry["aliases"] = aliases
        normalized[category].append(entry)
        stats["accepted"] += 1

    if not isinstance(payload, dict):
        return normalized, stats

    has_category_key = any(k in payload and isinstance(payload.get(k), list) for k in DEFAULT_GLOSSARY_CATEGORIES)
    if has_category_key:
        for category in DEFAULT_GLOSSARY_CATEGORIES:
            entries = payload.get(category, [])
            if not isinstance(entries, list):
                continue
            for item in entries:
                if not isinstance(item, dict):
                    stats["skipped"] += 1
                    continue
                src = item.get("original", item.get("src", ""))
                dst = item.get("translation", item.get("dst", ""))
                info = item.get("info", "")
                source = item.get("source", "")
                policy = item.get("policy", item.get("enforcement", ""))
                _add_entry(
                    src,
                    dst,
                    category=category,
                    info_raw=info,
                    source_raw=source,
                    policy_raw=policy,
                    aliases_raw=_entry_aliases(item),
                )
        return normalized, stats

    for src, value in payload.items():
        if isinstance(value, dict):
            dst = value.get("dst", value.get("translation", ""))
            info = value.get("info", "")
            source = value.get("source", "")
            policy = value.get("policy", value.get("enforcement", ""))
            aliases = _entry_aliases(value)
        else:
            dst = value
            info = ""
            source = ""
            policy = ""
            aliases = []
        _add_entry(src, dst, category="Item", info_raw=info, source_raw=source, policy_raw=policy, aliases_raw=aliases)

    return normalized, stats


def merge_glossaries(
    existing: Dict[str, List[Dict[str, str]]],
    incoming: Dict[str, List[Dict[str, str]]],
) -> Tuple[Dict[str, List[Dict[str, str]]], Dict[str, int]]:
    merged = {c: list(existing.get(c, [])) for c in DEFAULT_GLOSSARY_CATEGORIES}
    stats = {"added": 0, "skipped": 0, "conflicts": 0}
    seen: Dict[str, Dict[str, Any]] = {}
    for cat in DEFAULT_GLOSSARY_CATEGORIES:
        for entry in merged[cat]:
            original = str(entry.get("original", "")).strip()
            if original and original not in seen:
                seen[original] = entry

    for cat in DEFAULT_GLOSSARY_CATEGORIES:
        for entry in incoming.get(cat, []):
            src = str(entry.get("original", entry.get("src", ""))).strip()
            dst = str(entry.get("translation", entry.get("dst", ""))).strip()
            if not src or not dst:
                stats["skipped"] += 1
                continue
            prev_entry = seen.get(src)
            if prev_entry is not None:
                if str(prev_entry.get("translation", "")).strip() != dst:
                    stats["conflicts"] += 1
                else:
                    _merge_aliases(prev_entry, _entry_aliases(entry), original=src, translation=dst)
                stats["skipped"] += 1
                continue
            new_entry = {"original": src, "translation": dst}
            for k in ("info", "source", "policy", "aliases"):
                if k in entry and entry[k]:
                    new_entry[k] = entry[k]
            merged[cat].append(new_entry)
            seen[src] = new_entry
            stats["added"] += 1
    return merged, stats


def clean_new_terms(raw_terms: List[dict]) -> List[Dict[str, Any]]:
    if not raw_terms:
        return []
    stop_words = {
        "我们", "你们", "他们", "这个", "那个", "这里", "那里", "然后", "但是", "因为", "所以",
        "可以", "不会", "已经", "正在", "没有", "非常", "真的", "老师", "学校", "城市", "国家",
        "魔法", "剑", "勇者", "魔王", "世界", "时间", "地方", "事情", "东西", "样子",
        "之后", "之前", "起来", "下去", "出来", "进去", "回来", "过来",
    }
    category_map = {
        "person": "Person", "角色": "Person", "人物": "Person",
        "location": "Location", "地点": "Location", "场所": "Location",
        "org": "Org", "organization": "Org", "组织": "Org", "团体": "Org",
        "item": "Item", "物品": "Item", "装备": "Item", "道具": "Item",
        "skill": "Skill", "技能": "Skill", "招式": "Skill", "魔法": "Skill",
        "creature": "Creature", "生物": "Creature", "怪物": "Creature", "宠物": "Creature",
        # 诡计类：模型可能用多种中文写法，统一收敛到 Trick
        "trick": "Trick", "诡计": "Trick", "手法": "Trick", "圈套": "Trick",
        "暗号": "Trick", "密码": "Trick", "伏线": "Trick", "伏笔": "Trick",
        "线索": "Trick", "谜题": "Trick", "密室": "Trick",
    }
    cleaned: List[Dict[str, Any]] = []
    by_source: Dict[str, Dict[str, Any]] = {}

    def normalize_source_boundary(value: str) -> str:
        """Remove a detached Japanese particle accidentally captured with a name."""
        value = re.sub(r"^[\s\u3000]+|[\s\u3000]+$", "", value)
        # Do not strip hiragana names such as はるか; require kanji/katakana next.
        return re.sub(
            r"^(?:は|が|を|に|へ|と|も|の|や|で)\s*[、,、:：]?\s*(?=[\u3400-\u4dbf\u4e00-\u9fff\u30a0-\u30ff])",
            "",
            value,
        ).strip()
    for item in raw_terms:
        if not isinstance(item, dict):
            continue
        src = normalize_source_boundary(str(item.get("src", item.get("original", ""))).strip())
        dst = str(item.get("dst", item.get("translation", ""))).strip()
        raw_category = item.get("category") or item.get("cat") or item.get("type") or ""
        info = str(item.get("info", "")).strip()
        source = str(item.get("source", "auto")).strip() or "auto"
        policy = normalize_policy(item.get("policy", ""))
        aliases = _entry_aliases(item)
        if not src or not dst or len(src) < 2 or len(dst) < 2:
            continue
        if src in stop_words or dst in stop_words:
            continue
        category = "Item"
        if raw_category:
            normalized = str(raw_category).lower().strip()
            category = category_map.get(normalized, raw_category if raw_category in DEFAULT_GLOSSARY_CATEGORIES else "Item")
        cleaned_item = {"src": src, "dst": dst, "category": category, "info": info, "source": source}
        if policy:
            cleaned_item["policy"] = policy
        aliases = [alias for alias in aliases if alias not in {src, dst}]
        if aliases:
            cleaned_item["aliases"] = aliases
        existing = by_source.get(src)
        if existing is not None:
            merged_aliases = normalize_aliases(existing.get("aliases"))
            for alias in [dst, *aliases]:
                if alias not in {src, existing.get("dst", "")} and alias not in merged_aliases:
                    merged_aliases.append(alias)
            if merged_aliases:
                existing["aliases"] = merged_aliases
            if category == "Creature" and existing.get("category") != "Creature":
                existing["category"] = "Creature"
            elif existing.get("category") == "Item" and category != "Item":
                existing["category"] = category
            continue
        by_source[src] = cleaned_item
        cleaned.append(cleaned_item)
    return cleaned


def _is_katakana_boundary_char(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return (
        0x30A0 <= code <= 0x30FF
        or 0x31F0 <= code <= 0x31FF
        or 0xFF66 <= code <= 0xFF9F
        or ch == "\u30fc"
    )


def _has_katakana_boundary_char(text: str) -> bool:
    return any(_is_katakana_boundary_char(ch) for ch in text or "")


def _valid_katakana_term_boundary(context_text: str, original: str, start: int, end: int) -> bool:
    if not _has_katakana_boundary_char(original):
        return True
    if original and _is_katakana_boundary_char(original[0]):
        if start > 0 and _is_katakana_boundary_char(context_text[start - 1]):
            return False
    if original and _is_katakana_boundary_char(original[-1]):
        if end < len(context_text) and _is_katakana_boundary_char(context_text[end]):
            return False
    return True


def find_glossary_match_spans(context_text: str, original: str) -> List[Tuple[int, int]]:
    context_text = str(context_text or "")
    original = str(original or "").strip()
    if not context_text or not original:
        return []

    spans: List[Tuple[int, int]] = []
    pos = 0
    while True:
        start = context_text.find(original, pos)
        if start < 0:
            break
        end = start + len(original)
        if _valid_katakana_term_boundary(context_text, original, start, end):
            spans.append((start, end))
        pos = start + 1
    return spans


def has_valid_glossary_match(context_text: str, original: str) -> bool:
    return bool(find_glossary_match_spans(context_text, original))


def _iter_glossary_candidates(
    glossary_snapshot: Dict[str, Any],
    categories: List[str],
) -> Iterable[Tuple[str, str, str, str, str]]:
    is_categorized = any(key in glossary_snapshot and isinstance(glossary_snapshot.get(key), list) for key in categories)
    if is_categorized:
        for category in categories:
            entries = glossary_snapshot.get(category, [])
            if not isinstance(entries, list):
                continue
            # 每个类别内先算出无歧义的别名映射
            dict_entries = [e for e in entries if isinstance(e, dict)]
            safe_map = resolve_safe_aliases(dict_entries)
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                original = str(entry.get("original", entry.get("src", ""))).strip()
                translation = str(entry.get("translation", entry.get("dst", ""))).strip()
                source = str(entry.get("source", "")).strip()
                policy = normalize_policy(entry.get("policy", entry.get("enforcement", "")))
                info = str(entry.get("info", "")).strip()
                if not original or not translation:
                    continue
                yield original, translation, source, policy, info
                # 别名同样参与匹配，但只放行无歧义的（理由见 resolve_safe_aliases）。
                # 别名用自己的译文，不能复用主条目全名，否则简称会被展开成全名。
                for alias, alias_dst in safe_map.get(original, []):
                    yield alias, alias_dst, source, policy, info
        return

    for k, v in glossary_snapshot.items():
        original = str(k).strip()
        if not original:
            continue
        if isinstance(v, dict):
            translation = str(v.get("dst", v.get("translation", ""))).strip()
            source = str(v.get("source", "")).strip()
            policy = normalize_policy(v.get("policy", v.get("enforcement", "")))
            info = str(v.get("info", "")).strip()
        else:
            translation = str(v).strip()
            source = ""
            policy = ""
            info = ""
        if translation:
            yield original, translation, source, policy, info


def _spans_overlap(a: Tuple[int, int], b: Tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _select_matched_candidates(
    context_text: str,
    candidates: Iterable[Tuple[str, ...]],
    max_terms: int,
) -> List[Dict[str, str]]:
    matched = []
    seen_original = set()
    for candidate in candidates:
        original = candidate[0] if len(candidate) > 0 else ""
        translation = candidate[1] if len(candidate) > 1 else ""
        source = candidate[2] if len(candidate) > 2 else ""
        policy = candidate[3] if len(candidate) > 3 else ""
        info = candidate[4] if len(candidate) > 4 else ""
        original = str(original).strip()
        translation = str(translation).strip()
        source = str(source or "").strip()
        policy = normalize_policy(policy)
        info = str(info or "").strip()
        if not original or not translation or original in seen_original:
            continue
        spans = find_glossary_match_spans(context_text, original)
        if not spans:
            continue
        seen_original.add(original)
        matched.append((original, translation, source, policy, info, spans))

    matched.sort(key=lambda item: (-len(item[0]), item[5][0][0], item[0]))

    selected: List[Dict[str, str]] = []
    selected_spans: List[Tuple[int, int]] = []
    for original, translation, source, policy, info, spans in matched:
        span = next(
            (s for s in spans if not any(_spans_overlap(s, selected_span) for selected_span in selected_spans)),
            None,
        )
        if span is None:
            continue
        item = {"original": original, "translation": translation}
        if source:
            item["source"] = source
        if policy:
            item["policy"] = policy
        if info:
            item["info"] = info
        selected.append(item)
        selected_spans.append(span)
        if len(selected) >= max_terms:
            break
    return selected


def derive_alias_translation(full_src: str, full_dst: str, alias: str) -> str:
    """推导别名自身的译文，而不是复用主条目的完整译名。

    背景（真实回归）：

      别名刚接入索引时，注入提示词的是「别名 -> 主条目的完整译名」：

          亜衣  -> 岩崎亚衣
          夢水  -> 梦水清志郎
          教授  -> 梦水清志郎

      这等于告诉模型「遇到『亜衣』就写成『岩崎亚衣』」，
      于是正文所有「亜衣は元気だ」都被扩写成「岩崎亚衣很有精神」——
      简称被强行展开成全名，读起来非常别扭，而且改变了原文的称呼习惯。

      称谓是人物关系的一部分：家人叫「亜衣」、外人叫「岩崎さん」，
      译文必须保留这种区别。

    推导规则：

      * 别名是原文的子串，且原文与译名字数相同 → 取译名对应位置的片段
        （`岩崎亜衣` → `岩崎亚衣`，别名 `亜衣` 在位置 2 → `亚衣`）
      * 否则（阈值如绰号「教授」）→ 别名译文就是别名自身
        （中文里「教授」这个词照用即可）

    返回别名的译文。
    """
    full_src = str(full_src or "").strip()
    full_dst = str(full_dst or "").strip()
    alias = str(alias or "").strip()
    if not full_src or not full_dst or not alias:
        return alias

    index = full_src.find(alias)
    # 只有「原文与译名字数一致」时位置才能一一对应。
    # 日译中字数常变（教授→きようじゆ 是原文注音，译文两字），
    # 条件不满足就退差别名自身，避免切出半个词。
    if index >= 0 and len(full_src) == len(full_dst):
        derived = full_dst[index:index + len(alias)]
        if derived.strip():
            return derived
    return alias


def resolve_safe_aliases(
    entries: List[Dict[str, Any]],
) -> Dict[str, List[str]]:
    """过滤出「不会串人物」的别名，返回 {主条目的 original: 安全别名列表}。

    背景（真实风险）：

      一家人往往同姓（岩崎羽衣 / 岩崎一太郎 / 岩崎亜衣 / 岩崎真衣 / 岩崎美衣）。
      如果给每条都挂上姓氏别名「岩崎」，那么正文出现「岩崎さん」时，
      只会命中最先登记的那一条，把它当成该人物的性别注入提示词——

      实测：`岩崎さんが来た` 会匹配到「岩崎亜衣（女性，长女）」，
      但这句话完全可能指父亲「岩崎一太郎（男性）」，
      性别约束因此从「不生效」变成「用错」，反而更糟。

    判据：

      * 别名被 **≥2 个主条目**声明 → 有歧义（典型就是同姓），丢弃；
      * 别名只被 1 个主条目声明 → 保留。

    与早期版本的差别：**不再要求别名是某个主条目的子串**。

      最初加过「别名必须是某条目原文的一部分」这个限制，用来识别错写的别名。
      但它会把绰号一并干掉——「教授」和「夢水清志郎」在字面上毫无关系，
      而书中人物确实都管梦水叫「教授」。绰号恰恰是最需要靠别名兜住的称呼，
      因为它在正文里出现频率极高、又完全匹配不到本名。

      歧义风险已经由「≥2 个条目声明即丢弃」这条覆盖：
      同一个词若被多人声明（如共用的姓氏），仍然会被拦下。
    """
    if not entries:
        return {}

    # 统计每个别名被多少个主条目声明
    declared_by: Dict[str, List[str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        original = str(entry.get("original", entry.get("src", ""))).strip()
        if not original:
            continue
        for alias in _entry_aliases(entry):
            alias = str(alias or "").strip()
            if not alias or alias == original:
                continue
            declared_by.setdefault(alias, []).append(original)

    result: Dict[str, List[Tuple[str, str]]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        original = str(entry.get("original", entry.get("src", ""))).strip()
        translation = str(entry.get("translation", entry.get("dst", ""))).strip()
        if not original:
            continue

        safe: List[Tuple[str, str]] = []
        for alias in _entry_aliases(entry):
            alias = str(alias or "").strip()
            if not alias or alias == original:
                continue
            owners = declared_by.get(alias) or []
            if len(owners) != 1:
                logger.debug(
                    "丢弃有歧义的别名: %r（被 %d 个条目声明: %s）",
                    alias,
                    len(owners),
                    owners[:4],
                )
                continue
            # 别名带自己的译文，不能复用主条目的完整译名——
            # 否则「亜衣」会变成「岩崎亚衣」，正文里的简称全被展开成全名。
            alias_dst = derive_alias_translation(original, translation, alias)
            entry_pair = (alias, alias_dst)
            if entry_pair not in safe:
                safe.append(entry_pair)
        if safe:
            result[original] = safe

    return result


def resolve_ambiguous_surnames(
    entries: List[Dict[str, Any]],
) -> Dict[str, str]:
    """为「同姓多人」生成中性的姓氏说明，返回 {姓氏: 说明文本}。

    背景（真实问题）：
      《消失的总生岛》里池村春美（女演员）被译成「池村先生」64 次，
      同一人还出现「池村女士」「池村小姐」；《然后五个人消失了》里
      梦水清志郎（男）被叫「梦水小姐」29 次。根因是「さん」不带性别。

      第一步（Person 加 info）让模型知道性别，但**同姓**时不能把
      某一个人的性别注入——「岩崎さん」可能是五口人中的任何一个，
      注入亚衣的性别会在指一太郎时「用错」，比不注入更糟。

    做法：
      同姓时**不注入任何单一性别**，改为告诉模型「该姓有多位成员」，
      让它按上下文判断。policy 用 reference（仅供参考，不强制改写）。

    判据：
      取条目前两个汉字作为姓氏；同姓条目 ≥2 即视为歧义。
      取前两个汉字而不是一个，是为了避免「岩」这种单字前缀把
      岩崎、岩井、岩田混成一族。
    """
    by_surname: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        original = str(entry.get("original", entry.get("src", ""))).strip()
        if not original:
            continue
        surname = _extract_surname_prefix(original)
        if not surname:
            continue
        by_surname.setdefault(surname, []).append(entry)

    notes: Dict[str, str] = {}
    for surname, group in by_surname.items():
        if len(group) < 2:
            continue
        # 同一人的不同写法不算「多位成员」：
        #   * 早峰薰 / 早峰　薰（空格差异）→ 同一人
        #   * 夢水 / 夢水清志郎（别名与本名）→ 同一人
        # 判据：原文互为子串，或译文相同/互为子串。
        clusters: List[List[Dict[str, Any]]] = []
        for entry in sorted(group, key=lambda e: -len(str(e.get("original", "")))):
            for cluster in clusters:
                if any(_same_person(entry, other) for other in cluster):
                    cluster.append(entry)
                    break
            else:
                clusters.append([entry])
        if len(clusters) < 2:
            continue
        members: List[str] = []
        for cluster in clusters:
            # 同一 cluster 用最长的那条（信息最全）
            entry = max(cluster, key=lambda e: len(str(e.get("original", ""))))
            original = str(entry.get("original", entry.get("src", ""))).strip()
            translation = str(entry.get("translation", entry.get("dst", ""))).strip()
            idx = original.find(surname)
            given = original[idx + len(surname):] if idx >= 0 else original
            given_dst = translation[idx + len(surname):] if idx >= 0 and len(translation) >= idx + len(surname) else translation
            label = given_dst or given or original
            members.append(f"{label}（{_gender_from_info(entry.get('info', ''))}）")
        if not members:
            continue
        notes[surname] = (
            f"{surname}家有多位成员：{'、'.join(members)}。"
            f"此处指谁请依上下文判断，再决定敬称（先生/女士/小姐）。"
        )
    return notes


def _same_person(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """判断两条术语是否指向同一个人。

    同一人常有多种写法：
      * 空格差异（早峰薰 / 早峰　薰）
      * 本名与别名（夢水清志郎 / 夢水）
      * 译文相同（模型对同一人给出同一译名）

    判据：原文互为子串，或译文相同/互为子串。
    取「宽松」是为了把同一人的变体归并；代价是可能把
    「大山美咲」和「大山」当成一人——但那种情况本来也难以区分。
    """
    ao = str(a.get("original", a.get("src", ""))).strip()
    bo = str(b.get("original", b.get("src", ""))).strip()
    ad = str(a.get("translation", a.get("dst", ""))).strip()
    bd = str(b.get("translation", b.get("dst", ""))).strip()
    if ao and bo and (ao in bo or bo in ao):
        return True
    if ad and bd and (ad == bd or ad in bd or bd in ad):
        return True
    return False


def _extract_surname_prefix(original: str) -> str:
    """取姓名前两个汉字作为姓氏；不足两字时取一个。

    只取汉字，避免把「亜衣（あい）」这类假名开头误当姓氏。
    """
    kanji = [c for c in str(original or "") if "\u3400" <= c <= "\u9fff"]
    if len(kanji) >= 2:
        return kanji[0] + kanji[1]
    return kanji[0] if kanji else ""


def _gender_from_info(info: Any) -> str:
    """从 info 里提取性别标记，取不到就写「性别不明」。"""
    text = str(info or "").strip()
    if not text:
        return "性别不明"
    head = text[:4]
    if "男" in head:
        return "男"
    if "女" in head:
        return "女"
    return "性别不明"


def rebuild_glossary_index(glossary: Dict[str, Any], categories: Optional[List[str]] = None) -> Dict[str, List[Tuple[str, str, str, str, str]]]:
    categories = categories or DEFAULT_GLOSSARY_CATEGORIES
    index: Dict[str, List[Tuple[str, str, str, str, str]]] = {}
    seen_original = set()
    is_categorized = any(key in glossary and isinstance(glossary.get(key), list) for key in categories)

    def _add(original: str, translation: str, source: str = "", policy: str = "", info: str = "") -> None:
        original = str(original).strip()
        translation = str(translation).strip()
        source = str(source or "").strip()
        policy = normalize_policy(policy)
        info = str(info or "").strip()
        if not original or not translation or original in seen_original:
            return
        seen_original.add(original)
        index.setdefault(original[0], []).append((original, translation, source, policy, info))

    def _add_with_aliases(entry: Dict[str, Any], safe_aliases: List[Tuple[str, str]]) -> None:
        """登记主条目及其**已确认为安全**的别名。

        为什么别名也要进索引：

        术语表存的是完整姓名（伊藤真里），而正文里绝大多数是姓氏称呼
        （伊藤さん）、名字称呼（亜衣ちゃん）或绰号（教授）。
        只索引主条目时，这些写法**永远匹配不到**，于是该人物的 `info`
        （含性别）传不进提示词，模型只能现场猜「さん」该译先生还是女士。

        实测《魔女的隐居之乡》：「伊藤」（原文明确「とてもタフな女性」）
        在正文出现 217 次，几乎全是「伊藤さん」，术语表里却是「伊藤真里」，
        匹配率 0%，最终译出 118 次「伊藤先生」。

        别名必须经过 `resolve_safe_aliases` 过滤：
        同姓多人的姓氏别名（岩崎、山本）被丢弃，否则「岩崎さん」
        会随机命中某一家人，把错误的性别注入提示词——
        那比不匹配更糟。
        """
        original = str(entry.get("original", entry.get("src", ""))).strip()
        translation = str(entry.get("translation", entry.get("dst", ""))).strip()
        source = str(entry.get("source", ""))
        policy = entry.get("policy", entry.get("enforcement", ""))
        info = str(entry.get("info", ""))

        # 主条目先登记，保证它自己优先于别名
        _add(original, translation, source, policy, info)

        for alias, alias_dst in safe_aliases:
            _add(alias, alias_dst, source, policy, info)

    if is_categorized:
        for category in categories:
            entries = glossary.get(category, [])
            if not isinstance(entries, list):
                continue
            all_entries = [e for e in entries if isinstance(e, dict)]
            safe_map = resolve_safe_aliases(all_entries)
            for entry in all_entries:
                original = str(entry.get("original", entry.get("src", ""))).strip()
                _add_with_aliases(entry, safe_map.get(original, []))
            # 同姓多人时，姓氏别名被 resolve_safe_aliases 丢弃，
            # 提示词里就没有任何依据，模型只能现场猜「先生/女士」。
            # 这里补一条**中性说明**：不指定性别，只说明该姓有多位成员。
            if category == "Person":
                for surname, note in resolve_ambiguous_surnames(all_entries).items():
                    _add(surname, surname, "", "reference", note)
    else:
        for k, v in glossary.items():
            if isinstance(v, dict):
                translation = v.get("dst", v.get("translation", ""))
                source = v.get("source", "")
                policy = v.get("policy", v.get("enforcement", ""))
                info = v.get("info", "")
            else:
                translation = v
                source = ""
                policy = ""
                info = ""
            _add(k, translation, source, policy, info)

    for entries in index.values():
        entries.sort(key=lambda item: len(item[0]), reverse=True)
    return index


def select_glossary_entries(
    context_text: str,
    glossary_snapshot: Dict[str, Any],
    categories: List[str],
    max_terms: int,
    glossary_index: Optional[Dict[str, List[Tuple[str, ...]]]] = None,
) -> List[Dict[str, str]]:
    context_text = str(context_text or "")
    if not context_text or max_terms <= 0:
        return []

    if glossary_index:
        candidates: List[Tuple[str, ...]] = []
        seen_candidate = set()
        for first_char in dict.fromkeys(context_text):
            indexed = glossary_index.get(first_char)
            if not indexed:
                continue
            for candidate in indexed:
                original = candidate[0] if candidate else ""
                if original in seen_candidate:
                    continue
                seen_candidate.add(original)
                candidates.append(candidate)
        return _select_matched_candidates(context_text, candidates, max_terms)

    return _select_matched_candidates(
        context_text,
        _iter_glossary_candidates(glossary_snapshot, categories),
        max_terms,
    )


def build_glossary_text(
    glossary_snapshot: Dict[str, Any],
    categories: List[str],
    selected_entries: Optional[List[Dict[str, str]]] = None,
) -> str:
    def _format_entry(original: str, translation: str, policy: str = "", info: str = "") -> str:
        policy = normalize_policy(policy)
        notes = []
        if policy == "force":
            notes.append("强制使用")
        elif policy == "reference":
            notes.append("仅供参考")
        elif policy == "contextual":
            notes.append("仅在上下文符合时使用")
        elif policy == "preserve":
            notes.append("保留原文不翻译")
            translation = original
        if info:
            notes.append(str(info).strip())
        suffix = f" #{'；'.join(notes)}" if notes else ""
        return f"{original}->{translation}{suffix}"

    if selected_entries is not None:
        if not selected_entries:
            return "无术语表。"
        lines = []
        for item in selected_entries:
            original = str(item.get("original", "")).strip()
            translation = str(item.get("translation", "")).strip()
            if original and translation:
                lines.append(_format_entry(
                    original,
                    translation,
                    str(item.get("policy", "")).strip(),
                    str(item.get("info", "")).strip(),
                ))
        return "\n".join(lines) if lines else "无术语表。"

    if not glossary_snapshot:
        return "无术语表。"
    lines = []
    is_categorized = any(key in glossary_snapshot and isinstance(glossary_snapshot.get(key), list) for key in categories)
    if is_categorized:
        for category in categories:
            entries = glossary_snapshot.get(category, [])
            if not isinstance(entries, list) or not entries:
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                original = entry.get("original", entry.get("src", ""))
                translation = entry.get("translation", entry.get("dst", ""))
                if original and translation:
                    lines.append(_format_entry(
                        str(original).strip(),
                        str(translation).strip(),
                        str(entry.get("policy", entry.get("enforcement", ""))).strip(),
                        str(entry.get("info", "")).strip(),
                    ))
    else:
        for k, v in glossary_snapshot.items():
            if isinstance(v, dict):
                dst = str(v.get("dst", "")).strip()
                info = str(v.get("info", "")).strip()
                policy = str(v.get("policy", v.get("enforcement", ""))).strip()
                if dst:
                    lines.append(_format_entry(str(k).strip(), dst, policy, info))
                else:
                    lines.append(f"{k} => {json.dumps(v, ensure_ascii=False)}")
            else:
                lines.append(f"{k} => {v}")
    return "\n".join(lines) if lines else "无术语表。"
