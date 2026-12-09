# -*- coding: utf-8 -*-
"""EPUB book-level translation helpers for the QML/V4 workflow."""

import hashlib
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from bs4 import NavigableString

from epub_io import extract_visible_text
from text_utils import is_translatable
import translation_quality as tq


CleanTitle = Callable[[str], str]
RefusalCheck = Callable[[str], bool]


def make_segment_id(doc_index: int, text: str, occurrence: int) -> str:
    """为一段待译文本生成稳定片段 ID。

    设计要点（为什么不用「纯文本哈希」也不用「纯位置序号」）：

    * 纯文本哈希：同一句话在书里出现多次时（感叹词、重复对白、
      章节分隔符）会撞成同一个 key，回写时同一句译文被写到所有位置，
      或者缓存命中把 A 段的译文填进 B 段。
    * 纯位置序号：只要上游少取/多取一段（图把句子切开、某个 tag
      被判成不可译），后面全部错位——错一位就是整本书的译文错配。

    因此用 `doc_index + 文本内容 + 同文档内的出现序号` 三者组合：

    * `doc_index` 隔离不同 XHTML 文件，天然不会跨章错配；
    * `text` 保证内容变了 ID 就变（改原文不会误用旧缓存）；
    * `occurrence` 区分同一文件里重复出现的相同文本。

    这样得到的 ID 既能在同一本书内唯一确定一段，又对「文件内顺序小范围
    变动」保持稳定（只要该文本在文件内的第 N 次出现没变）。
    """
    digest = hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()[:16]
    return f"d{int(doc_index)}-{digest}-{int(occurrence)}"


@dataclass
class BookTextPlan:
    docs: List[Any]
    toc_titles: List[str]
    all_texts: List[str]
    text_tag_map: List[Any]
    toc_indices_start: int
    toc_indices_end: int
    # 与 all_texts 一一对应的片段 ID；索引 i 的 ID 即 segment_ids[i]。
    # 保留平行列表而不是替换 all_texts，是为了兼容既有的按位置取用逻辑。
    segment_ids: List[str] = field(default_factory=list)

    @property
    def total_texts(self) -> int:
        return len(self.all_texts)

    @property
    def total_chars(self) -> int:
        return sum(len(text) for text in self.all_texts) or 1

    def id_to_text(self) -> Dict[str, str]:
        """片段 ID → 原文，便于按 ID 构造翻译任务。"""
        if not self.segment_ids:
            return {}
        return dict(zip(self.segment_ids, self.all_texts, strict=False))

    def text_to_ids(self) -> Dict[str, List[str]]:
        """原文 → 该文本对应的全部片段 ID（用于诊断重复段落）。"""
        mapping: Dict[str, List[str]] = {}
        for seg_id, text in zip(self.segment_ids, self.all_texts, strict=False):
            mapping.setdefault(text, []).append(seg_id)
        return mapping


@dataclass
class JapaneseResidueScan:
    blocking_total: int
    blocking_samples: List[str]
    weak_total: int
    weak_samples: List[str]
    hard_blocking_total: int = 0
    hard_blocking_samples: List[str] = field(default_factory=list)
    low_risk_total: int = 0
    low_risk_samples: List[str] = field(default_factory=list)
    high_risk_total: int = 0
    high_risk_samples: List[str] = field(default_factory=list)
    medium_risk_total: int = 0
    medium_risk_samples: List[str] = field(default_factory=list)
    structured_samples: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class JapaneseResidueRepairReport:
    repaired_total: int
    samples: List[str]


class BookTranslationService:
    """Pure EPUB text-plan service used by UI workers."""

    def build_text_plan(self, docs: List[Any], toc_titles: List[str]) -> BookTextPlan:
        return build_book_text_plan(docs, toc_titles)

    def apply_translations(
        self,
        plan: BookTextPlan,
        results: Dict[str, str],
        ordered_results: Optional[List[Optional[str]]],
        clean_title: CleanTitle,
        looks_like_refusal: RefusalCheck,
        translations_by_id: Optional[Dict[str, str]] = None,
    ) -> None:
        apply_translations_to_book(
            plan,
            results,
            ordered_results,
            clean_title,
            looks_like_refusal,
            translations_by_id=translations_by_id,
        )

    def build_toc_translation_map(
        self,
        plan: BookTextPlan,
        results: Dict[str, str],
        ordered_results: Optional[List[Optional[str]]],
        clean_title: CleanTitle,
        looks_like_refusal: RefusalCheck,
        translations_by_id: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        return build_toc_translation_map(
            plan,
            results,
            ordered_results,
            clean_title,
            looks_like_refusal,
            translations_by_id=translations_by_id,
        )

    def coverage_report(
        self,
        plan: BookTextPlan,
        translations_by_id: Dict[str, str],
    ) -> Dict[str, Any]:
        return coverage_report(plan, translations_by_id)

    def scan_japanese_residue(self, docs: List[Any]) -> JapaneseResidueScan:
        return scan_japanese_residue_in_docs(docs)

    def repair_known_katakana_terms(self, docs: List[Any]) -> JapaneseResidueRepairReport:
        return repair_known_katakana_terms_in_docs(docs)


def build_book_text_plan(docs: List[Any], toc_titles: List[str]) -> BookTextPlan:
    all_texts: List[str] = []
    text_tag_map: List[Any] = []
    segment_ids: List[str] = []

    def _emit(doc_index: int, counter: Dict[str, int], raw: str) -> None:
        """登记一段待译文本并分配片段 ID。

        `doc_index` 与 `counter` 作为显式参数传入，而不是闭包捕获外层
        循环变量——闭包捕获循环变量在 Python 里是延迟绑定的经典陷阱
        （ruff B023），虽然这里是在循环体内定义、当前不会出错，
        但显式传参能保证语义不受函数定义位置影响。
        """
        seen = counter.get(raw, 0)
        counter[raw] = seen + 1
        all_texts.append(raw)
        segment_ids.append(make_segment_id(doc_index, raw, seen))

    for doc_idx, (_, _, tags) in enumerate(docs):
        # 同一文件内的出现计数：相同文本第 N 次出现得到不同 ID。
        occurrence_counter: Dict[str, int] = {}

        for tag in tags:
            anchors = tag.find_all("a")
            if len(anchors) > 1:
                node_records = []
                for node in tag.find_all(string=True):
                    raw = str(node).strip()
                    if is_translatable(raw):
                        _emit(doc_idx, occurrence_counter, raw)
                        node_records.append((node, raw))
                if node_records:
                    text_tag_map.append(("multi_anchor", doc_idx, tag, node_records))
                continue

            text = extract_visible_text(tag)
            if is_translatable(text):
                _emit(doc_idx, occurrence_counter, text)
                mode = "single_anchor" if len(anchors) == 1 else "plain"
                text_tag_map.append((mode, doc_idx, tag, text))

    toc_indices_start = len(all_texts)
    # 目录标题也分配 ID，且用独立的 doc_idx 标记（-1），避免与正文撞号。
    toc_counter: Dict[str, int] = {}
    for toc_title in toc_titles or []:
        _emit(-1, toc_counter, toc_title)
    toc_indices_end = len(all_texts)

    return BookTextPlan(
        docs=docs,
        toc_titles=list(toc_titles or []),
        all_texts=all_texts,
        text_tag_map=text_tag_map,
        toc_indices_start=toc_indices_start,
        toc_indices_end=toc_indices_end,
        segment_ids=segment_ids,
    )


def coverage_report(
    plan: BookTextPlan,
    translations_by_id: Dict[str, str],
) -> Dict[str, Any]:
    """按片段 ID 统计翻译覆盖率，并列出缺译/空译的片段。

    这是片段 ID 最主要的用途：**只有按 ID 核对，才能确定哪一段没译**。

    按位置或按总字数核对都会漏报：
    - 总字数只能说明「大概译了这么多」，发现不了某一段空着；
    - 按原文文本核对遇到重复段落会互相顶替，看起来全都译了。

    返回结构：
        {
          "total": 总片段数,
          "translated": 非空译文数,
          "missing": 缺译片段 ID 列表,
          "empty": 译文为空的片段 ID 列表,
          "duplicated_source": {原文: [片段 ID...]},   # 重复段落诊断
          "coverage": 覆盖率(0~1),
        }
    """
    ids = list(plan.segment_ids or [])
    total = len(ids)
    missing: List[str] = []
    empty: List[str] = []
    translated = 0

    for seg_id in ids:
        value = translations_by_id.get(seg_id)
        if value is None:
            missing.append(seg_id)
        elif not str(value).strip():
            empty.append(seg_id)
        else:
            translated += 1

    # 同一原文对应多个 ID 的情况：这类段落最容易在按文本回填时出错。
    duplicated = {
        text: seg_ids
        for text, seg_ids in (plan.text_to_ids() or {}).items()
        if len(seg_ids) > 1
    }

    return {
        "total": total,
        "translated": translated,
        "missing": missing,
        "empty": empty,
        "duplicated_source": duplicated,
        "coverage": (translated / total) if total else 1.0,
    }


def _resolve_translation(
    plan: "BookTextPlan",
    original: str,
    index: int,
    results: Dict[str, str],
    ordered_results: Optional[List[Optional[str]]],
    translations_by_id: Optional[Dict[str, str]] = None,
) -> Optional[str]:
    """按「片段 ID → 位置 → 原文文本」的优先级取译文。

    优先级设计的理由：

    1. **片段 ID（首选）**：`plan.segment_ids[index]` 唯一确定这一段，
       同一句话出现多次也不会串位。这是唯一可靠的配对依据。
    2. **位置索引（回退）**：兼容不提供 ID 的旧调用方（如单元测试、
       外部脚本），只能保证「调用方与生产方顺序完全一致」时才正确。
    3. **原文文本（最后手段）**：兼容只有 `{原文: 译文}` 的旧缓存。
       对重复段落会退化——所有相同原文都渲染成同一句译文，
       属于已知限制，仅用于兜底。
    """
    ids = plan.segment_ids or []
    if translations_by_id and index < len(ids):
        seg_id = ids[index]
        value = translations_by_id.get(seg_id)
        if value is not None and str(value).strip():
            return value

    return _ordered_translation(original, index, results, ordered_results)


def _ordered_translation(
    original: str,
    index: int,
    results: Dict[str, str],
    ordered_results: Optional[List[Optional[str]]],
) -> Optional[str]:
    if ordered_results and index < len(ordered_results):
        translated = ordered_results[index]
        if translated:
            return translated
    return results.get(original)


def _clean_node_translation(
    original: str,
    translated: Optional[str],
    mode: str,
    tag: Any,
    toc_title_set: set,
    clean_title: CleanTitle,
    looks_like_refusal: RefusalCheck,
) -> Optional[str]:
    if not translated:
        return translated
    tag_name = str(getattr(tag, "name", "") or "").lower()
    is_heading = tag_name in {"h1", "h2", "h3", "h4", "h5", "h6"}
    if mode in ("single_anchor", "multi_anchor") or original in toc_title_set or is_heading:
        cleaned = clean_title(translated)
        if cleaned:
            translated = cleaned
        elif looks_like_refusal(translated):
            return original
    # 和歌/俳句/字谜的双语块在译文里带 [[ja:…]] 授权标记（供残留检测放行），
    # 写进成品前必须还原成纯文本，否则标记会泄漏到书里。
    return tq.reveal_authorized_japanese_spans(translated)


def _title_match_key(text: str) -> str:
    return " ".join(str(text or "").split())


def _build_body_heading_translation_map(
    plan: BookTextPlan,
    results: Dict[str, str],
    ordered_results: Optional[List[Optional[str]]],
    clean_title: CleanTitle,
    looks_like_refusal: RefusalCheck,
    translations_by_id: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Use translated body headings as the canonical title for matching TOC entries."""
    toc_keys = {_title_match_key(title) for title in plan.toc_titles or [] if _title_match_key(title)}
    heading_translations: Dict[str, str] = {}
    ordered_cursor = 0

    for record in plan.text_tag_map:
        mode, tag = record[0], record[2]
        if mode == "multi_anchor":
            originals = [original for _, original in record[3]]
        else:
            originals = [record[3]]

        tag_name = str(getattr(tag, "name", "") or "").lower()
        for original in originals:
            translated = _resolve_translation(
                plan, original, ordered_cursor, results, ordered_results, translations_by_id
            )
            ordered_cursor += 1
            key = _title_match_key(original)
            if tag_name not in {"h1", "h2", "h3", "h4", "h5", "h6"} or key not in toc_keys:
                continue
            cleaned = _clean_node_translation(
                original,
                translated,
                mode,
                tag,
                set(plan.toc_titles or []),
                clean_title,
                looks_like_refusal,
            )
            if cleaned:
                heading_translations.setdefault(key, cleaned)

    return heading_translations


def _collect_term_footnotes(translations: Dict[str, str]) -> Dict[str, Dict[str, str]]:
    """按片段 ID 收集术语注解，供写回阶段转成脚注。

    返回 ``{seg_id: {term: "术语（假名）：解释"}}``。

    只收集、不改文本——正文里注解何时压缩、脚注编号从几开始，
    要等逐节点写回时才知道（编号必须全书连续）。
    """
    out: Dict[str, Dict[str, str]] = {}
    for seg_id, text in (translations or {}).items():
        try:
            annotations = tq.extract_term_annotations(str(text or ""))
        except Exception:
            continue
        if not annotations:
            continue
        bucket: Dict[str, str] = {}
        for item in annotations:
            term = item.get("term") or ""
            if term and term not in bucket:
                bucket[term] = f"{term}（{item.get('kana')}）：{item.get('note')}"
        if bucket:
            out[str(seg_id)] = bucket
    return out


def _append_footnotes_to_document(
    soup: Any,
    footnote_counter: List[int],
    pending: Dict[str, str],
) -> None:
    """把本轮插入的脚注追加到当前文档末尾。

    采用与常见 EPUB 脚注一致的结构（正文上标 + 文末列表 + 返回链接）：

        正文：<sup class="fnref"><a href="#fn3" id="fnref3">[3]</a></sup>
        文末：<p><sup id="fn3">[3]</sup> 直衣（のうし）：… <a href="#fnref3" class="fnback">↩</a></p>
    """
    if not pending:
        return
    body = soup.find("body") if hasattr(soup, "find") else None
    if body is None:
        return

    container = soup.new_tag("div")
    container["class"] = "footnotes"
    for number, note_text in pending.items():
        para = soup.new_tag("p")
        mark = soup.new_tag("sup")
        mark["id"] = f"fn{number}"
        mark.string = f"[{number}]"
        para.append(mark)
        para.append(NavigableString(f" {note_text} "))
        back = soup.new_tag("a", href=f"#fnref{number}")
        back["class"] = "fnback"
        back["title"] = "返回原文"
        back.string = "↩"
        para.append(back)
        container.append(para)
    body.append(container)


def _apply_term_footnotes(
    node: Any,
    text: str,
    counter: List[int],
    pending: Dict[str, str],
    seen: Dict[str, int],
) -> bool:
    """把译文里的「术语（假名）：解释」拆成正文 + 上标 + 脚注条目。

    返回 True 表示已按脚注结构渲染；False 表示译文没有注解，调用方照常处理。

    `counter` 是全书共享的编号计数器（EPUB 脚注号必须连续）；
    `pending` 收集当前文档新增的脚注（编号 → 条目文本）；
    `seen` 记住已经编过号的术语，同一术语后文复用同一编号，
    避免「直衣」在第一章出现 5 次就占 5 个脚注号。
    """
    annotations = tq.extract_term_annotations(text)
    if not annotations:
        return False

    soup = node.find_parent("body")
    parent = getattr(node, "parent", None)
    if soup is None or parent is None:
        return False

    pieces: List[Any] = []
    cursor = 0
    for item in annotations:
        raw = item["raw"]
        pos = text.find(raw, cursor)
        if pos < 0:
            continue

        before = text[cursor:pos]
        if before:
            pieces.append(NavigableString(before))

        term = item["term"]
        number = seen.get(term)
        if number is None:
            counter[0] += 1
            number = counter[0]
            seen[term] = number
            pending[str(number)] = f"{term}（{item['kana']}）：{item['note']}"

        # 正文只留术语本体，解释移到文末脚注
        pieces.append(NavigableString(term))
        sup = soup.new_tag("sup")
        sup["class"] = "fnref"
        link = soup.new_tag("a", href=f"#fn{number}")
        link["id"] = f"fnref{number}"
        link.string = f"[{number}]"
        sup.append(link)
        pieces.append(sup)
        cursor = pos + len(raw)

    tail = text[cursor:]
    if tail:
        pieces.append(NavigableString(tail))

    if not pieces:
        return False

    node.replace_with(*pieces)
    return True


def apply_translations_to_book(
    plan: BookTextPlan,
    results: Dict[str, str],
    ordered_results: Optional[List[Optional[str]]],
    clean_title: CleanTitle,
    looks_like_refusal: RefusalCheck,
    translations_by_id: Optional[Dict[str, str]] = None,
) -> None:
    toc_title_set = set(plan.toc_titles or [])
    heading_translations = _build_body_heading_translation_map(
        plan,
        results,
        ordered_results,
        clean_title,
        looks_like_refusal,
        translations_by_id=translations_by_id,
    )
    ordered_cursor = 0

    # 术语脚注：编号全书连续，因此用共享计数器与共享的「术语→编号」表。
    # 每个文档单独收集新增脚注，写回结束时追加到该文档末尾。
    footnote_counter: List[int] = [0]
    footnote_seen: Dict[str, int] = {}
    per_document_pending: Dict[int, Dict[str, str]] = {}

    def _pending_for(node: Any) -> Dict[str, str]:
        """按所属文档分桶收集脚注。

        键必须能唯一标识「这个节点属于哪份文档」。用 body 元素本身作键：
        `find_parent("body")` 返回的是同一个 BeautifulSoup 树里的同一个对象，
        后续遍历 `plan.docs` 时也能拿到它，两边才对得上。
        """
        body = node.find_parent("body") if hasattr(node, "find_parent") else None
        return per_document_pending.setdefault(id(body), {})

    for record in plan.text_tag_map:
        mode, _, tag = record[0], record[1], record[2]
        if mode == "multi_anchor":
            node_records = record[3]
            for node, original in node_records:
                translated = _resolve_translation(
                    plan, original, ordered_cursor, results, ordered_results, translations_by_id
                )
                ordered_cursor += 1
                translated = heading_translations.get(_title_match_key(original), translated)
                translated = _clean_node_translation(
                    original,
                    translated,
                    mode,
                    tag,
                    toc_title_set,
                    clean_title,
                    looks_like_refusal,
                )
                if not translated:
                    continue
                if not _apply_term_footnotes(
                    node, translated, footnote_counter, _pending_for(node), footnote_seen
                ):
                    node.replace_with(NavigableString(translated))
            continue

        original = record[3]
        translated = _resolve_translation(
            plan, original, ordered_cursor, results, ordered_results, translations_by_id
        )
        ordered_cursor += 1
        translated = heading_translations.get(_title_match_key(original), translated)
        translated = _clean_node_translation(
            original,
            translated,
            mode,
            tag,
            toc_title_set,
            clean_title,
            looks_like_refusal,
        )
        if not translated:
            continue
        if mode == "single_anchor":
            anchor = tag.find("a")
            if anchor:
                for child in list(tag.contents):
                    if child is not anchor:
                        child.extract()
                anchor.clear()
                anchor.append(NavigableString(tq.strip_term_annotations(translated)))
                continue
        tag.clear()
        if not _apply_term_footnotes(
            tag, translated, footnote_counter, _pending_for(tag), footnote_seen
        ):
            tag.append(NavigableString(translated))

    # 各文档写回完毕后，把脚注列表追加到文末。
    # 键是 body 元素，与 _pending_for 保持同一套标识方式。
    for entry in (getattr(plan, "docs", None) or []):
        try:
            soup = entry[1]
        except (TypeError, IndexError):
            continue
        body = soup.find("body") if hasattr(soup, "find") else None
        pending = per_document_pending.get(id(body))
        if pending:
            _append_footnotes_to_document(soup, footnote_counter, pending)


def build_toc_translation_map(
    plan: BookTextPlan,
    results: Dict[str, str],
    ordered_results: Optional[List[Optional[str]]],
    clean_title: CleanTitle,
    looks_like_refusal: RefusalCheck,
    translations_by_id: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    toc_translations: Dict[str, str] = {}
    heading_translations = _build_body_heading_translation_map(
        plan,
        results,
        ordered_results,
        clean_title,
        looks_like_refusal,
        translations_by_id=translations_by_id,
    )
    for index in range(plan.toc_indices_start, plan.toc_indices_end):
        original = plan.all_texts[index]
        translated = heading_translations.get(_title_match_key(original))
        if not translated:
            translated = _resolve_translation(
                plan, original, index, results, ordered_results, translations_by_id
            )
        if not translated:
            continue
        cleaned_title = clean_title(translated)
        if cleaned_title:
            toc_translations[original] = cleaned_title
        elif not looks_like_refusal(translated):
            toc_translations[original] = translated
    return toc_translations


def collect_chapter_documents(docs: List[Any]) -> Dict[str, str]:
    """把 `(item, soup, tags)` 结构转成「文件名 → HTML 文本」。

    供章节标题重复检测使用。文件名优先取 EPUB 内部的 `file_name`，
    其次取 `get_name()`，都没有时用序号兜底（保证顺序稳定）。
    """
    documents: Dict[str, str] = {}
    for index, (item, soup, _tags) in enumerate(docs or []):
        name = ""
        for attr in ("file_name", "get_name"):
            value = getattr(item, attr, None)
            try:
                name = str(value() if callable(value) else value or "")
            except Exception:
                name = ""
            if name:
                break
        if not name:
            name = f"doc-{index:04d}.xhtml"
        try:
            documents[name] = str(soup) if soup is not None else ""
        except Exception:
            documents[name] = ""
    return documents


def scan_japanese_residue_in_docs(docs: List[Any]) -> JapaneseResidueScan:
    hidden_tags = {"rt", "rp", "script", "style", "noscript"}
    blocking_samples: List[str] = []
    hard_blocking_samples: List[str] = []
    low_risk_samples: List[str] = []
    weak_samples: List[str] = []
    high_risk_samples: List[str] = []
    medium_risk_samples: List[str] = []
    structured_samples: List[Dict[str, Any]] = []
    blocking_total = 0
    hard_blocking_total = 0
    low_risk_total = 0
    weak_total = 0
    high_risk_total = 0
    medium_risk_total = 0

    def add_structured_sample(risk: str, raw: str, fragments: List[str], reason: str) -> None:
        if len(structured_samples) >= 24:
            return
        structured_samples.append(
            {
                "risk": risk,
                "fragments": list(fragments[:8]),
                "reason": reason,
                "text": raw[:240],
            }
        )

    for _, soup, _ in docs:
        root = soup.find("body") or soup
        for node in root.find_all(string=True):
            parent_name = getattr(getattr(node, "parent", None), "name", "")
            if parent_name in hidden_tags:
                continue
            raw = str(node).strip()
            if not raw:
                continue
            # 和歌/俳句/字谜的双语块：「<日文原文>\n译文：<中文>」。
            #
            # 为什么在这里再判一次：翻译阶段虽然已经把原文标记成 [[ja:…]]，
            # 但写回文档时为避免标记泄漏到成品，又把它还原成了纯文本；
            # 而本函数扫描的正是写回之后的文档树，标记已经不存在了。
            # 结果就是——期望的双语输出反而被判成 high 风险残留并阻止保存。
            #
            # 因此这里按「末行以『译文：』开头」这个结构特征识别：
            # 有译文行就说明原文是被有意保留的引用，不是漏译。
            if tq.is_bilingual_verse_block(raw):
                continue
            classification = tq.classify_japanese_residue(raw)
            risk = str(classification.get("risk") or "none")
            fragments = list(classification.get("fragments") or [])
            reason = str(classification.get("reason") or "")
            if risk in {"high", "medium", "low"} and classification.get("blocking"):
                blocking_total += 1
                fragment_text = " / ".join(fragments[:5]) if fragments else "unknown"
                sample = f"fragment: {fragment_text} | text: {raw[:120]}"
                add_structured_sample(risk, raw, fragments, reason)
                if len(blocking_samples) < 8:
                    blocking_samples.append(sample)
                if risk == "low":
                    low_risk_total += 1
                    if len(low_risk_samples) < 8:
                        low_risk_samples.append(sample)
                else:
                    hard_blocking_total += 1
                    if len(hard_blocking_samples) < 8:
                        hard_blocking_samples.append(sample)
                    if risk == "high":
                        high_risk_total += 1
                        if len(high_risk_samples) < 8:
                            high_risk_samples.append(sample)
                    else:
                        medium_risk_total += 1
                        if len(medium_risk_samples) < 8:
                            medium_risk_samples.append(sample)
            elif risk == "weak":
                weak_total += 1
                add_structured_sample(risk, raw, fragments, reason)
                if len(weak_samples) < 5:
                    fragment_text = " / ".join(fragments[:5]) if fragments else "unknown"
                    weak_samples.append(f"fragment: {fragment_text} | text: {raw[:120]}")

    return JapaneseResidueScan(
        blocking_total=blocking_total,
        blocking_samples=blocking_samples,
        weak_total=weak_total,
        weak_samples=weak_samples,
        hard_blocking_total=hard_blocking_total,
        hard_blocking_samples=hard_blocking_samples,
        low_risk_total=low_risk_total,
        low_risk_samples=low_risk_samples,
        high_risk_total=high_risk_total,
        high_risk_samples=high_risk_samples,
        medium_risk_total=medium_risk_total,
        medium_risk_samples=medium_risk_samples,
        structured_samples=structured_samples,
    )


def repair_known_katakana_terms_in_docs(docs: List[Any]) -> JapaneseResidueRepairReport:
    hidden_tags = {"rt", "rp", "script", "style", "noscript"}
    repaired_total = 0
    samples: List[str] = []

    for _, soup, _ in docs:
        root = soup.find("body") or soup
        for node in root.find_all(string=True):
            parent_name = getattr(getattr(node, "parent", None), "name", "")
            if parent_name in hidden_tags:
                continue
            raw = str(node)
            if not raw.strip():
                continue
            repaired = tq.repair_save_time_japanese_residue("", raw)
            if repaired == raw:
                continue
            node.replace_with(NavigableString(repaired))
            repaired_total += 1
            if len(samples) < 8:
                samples.append(f"{raw[:80]} -> {repaired[:80]}")

    return JapaneseResidueRepairReport(repaired_total=repaired_total, samples=samples)
