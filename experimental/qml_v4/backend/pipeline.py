# -*- coding: utf-8 -*-
"""Pipeline primitives for the QML/V4 translation workflow.

The QML worker owns UI signals and user-facing error handling. This module owns
the pure workflow stages so the bridge does not grow into one large procedure.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def _book_glossary_name(ctx: "PipelineContext") -> str:
    value = str(ctx.config.get("book_glossary_name") or "").strip()
    if value:
        return value
    title = str(ctx.extra.get("title") or "").strip()
    if title:
        return Path(title).stem if title.lower().endswith(".epub") else title
    source = str(ctx.config.get("inp") or "").strip()
    return Path(source).stem if source else ""


def _genre_glossary_name(ctx: "PipelineContext") -> str:
    style = ctx.proofread_style or ctx.detected_style
    if not style:
        return ""
    return str(getattr(style, "genre_label", "") or getattr(style, "genre", "") or "").strip()


def _resolve_glossary_profile_ids(ctx: "PipelineContext") -> Tuple[List[str], List[Dict[str, Any]]]:
    if not bool(ctx.config.get("enable_glossary", True)):
        return [], []
    configured_ids = ctx.extra.get("glossary_profile_ids") or ctx.config.get("glossary_profile_ids") or []
    if not bool(ctx.config.get("enable_layered_glossary", False)) and not configured_ids:
        return [], []

    from glossary_profiles import load_profile, resolve_profile_ids
    from translator import get_data_dir

    data_dir = get_data_dir()
    if isinstance(configured_ids, (list, tuple)) and configured_ids:
        profiles = []
        ids = []
        seen = set()
        for profile_id in configured_ids:
            profile_id = str(profile_id or "").strip()
            if not profile_id or profile_id in seen:
                continue
            seen.add(profile_id)
            profile = load_profile(data_dir, profile_id)
            if profile:
                ids.append(str(profile.get("id") or profile_id))
                profiles.append(profile)
        return ids, profiles

    ids, profiles = resolve_profile_ids(
        data_dir,
        use_genre=bool(ctx.config.get("use_genre_glossary", False)),
        use_series=bool(ctx.config.get("use_series_glossary", False)),
        use_book=bool(ctx.config.get("use_book_glossary", False)),
        genre_name=_genre_glossary_name(ctx),
        series_name=str(ctx.config.get("series_glossary_name") or "").strip(),
        book_name=_book_glossary_name(ctx),
    )
    return ids, profiles


def _build_glossary_override(ctx: "PipelineContext") -> Tuple[Optional[Dict[str, Any]], str]:
    if not bool(ctx.config.get("enable_glossary", True)):
        return None, ""
    configured_ids = ctx.extra.get("glossary_profile_ids") or ctx.config.get("glossary_profile_ids") or []
    if not bool(ctx.config.get("enable_layered_glossary", False)) and not configured_ids:
        ctx.extra["glossary_profile_ids"] = []
        ctx.extra["glossary_profiles"] = []
        ctx.extra["glossary_merge_stats"] = {}
        ctx.extra["glossary_fingerprint"] = ""
        return None, ""

    use_global = bool(ctx.config.get("use_global_glossary", True))
    profile_ids, profiles = _resolve_glossary_profile_ids(ctx)
    if use_global and not profile_ids:
        return None, ""

    from glossary_profiles import glossary_fingerprint, merge_selected_profiles
    from translation_cache import load_json_file
    from translator import get_data_dir

    data_dir = get_data_dir()
    base_glossary = {}
    if use_global:
        base_glossary = load_json_file(data_dir / "glossary.json", {})

    merged, selected_profiles, merge_stats = merge_selected_profiles(
        data_dir,
        profile_ids,
        base_glossary=base_glossary,
    )
    has_terms = any(isinstance(entries, list) and bool(entries) for entries in (merged or {}).values())
    fingerprint = glossary_fingerprint(merged)[:16] if has_terms else ""

    ctx.extra["glossary_profile_ids"] = profile_ids
    ctx.extra["glossary_profiles"] = selected_profiles or profiles
    ctx.extra["glossary_merge_stats"] = merge_stats
    ctx.extra["glossary_fingerprint"] = fingerprint

    logger.info(
        "[translator_init] glossary profiles=%s, use_global=%s, fingerprint=%s",
        len(profile_ids),
        use_global,
        fingerprint or "-",
    )
    return merged, fingerprint


@dataclass
class PipelineContext:
    """Shared state passed between pipeline stages."""

    config: Dict[str, Any]
    book: Any = None
    translator: Any = None
    book_service: Any = None
    docs: List[Any] = field(default_factory=list)
    toc_titles: List[str] = field(default_factory=list)
    text_plan: Any = None
    texts: List[str] = field(default_factory=list)
    results: Dict[str, str] = field(default_factory=dict)
    ordered_results: List[Optional[str]] = field(default_factory=list)
    # 片段 ID → 译文。这是回填正文的首选依据：
    # `results`（按原文）遇到重复段落会互相顶替，
    # `ordered_results`（按位置）一旦顺序错位就全盘皆错。
    translations_by_id: Dict[str, str] = field(default_factory=dict)
    repair_report: Any = None
    residue_scan: Any = None
    toc_translations: Dict[str, str] = field(default_factory=dict)
    detected_style: Any = None
    proofread_style: Any = None
    progress_callback: Any = None
    item_callback: Any = None
    proofread_callback: Any = None
    cancel_event: Any = None
    extra: Dict[str, Any] = field(default_factory=dict)


class PipelineStage(ABC):
    """Base class for a small, synchronous pipeline stage."""

    def __init__(self, name: str, enabled: bool = True):
        self.name = name
        self.enabled = enabled

    @abstractmethod
    def process(self, ctx: PipelineContext) -> PipelineContext:
        """Run the stage and return the updated context."""
        raise NotImplementedError

    def __repr__(self) -> str:
        status = "ON" if self.enabled else "OFF"
        return f"<{self.__class__.__name__}({self.name}) [{status}]>"


class StyleDetectStage(PipelineStage):
    """Detect and resolve the proofread style used by the translator."""

    def __init__(self, enabled: bool = True):
        super().__init__("style_detect", enabled)

    def process(self, ctx: PipelineContext) -> PipelineContext:
        if not self.enabled:
            logger.debug("[style_detect] stage disabled; skipping")
            return ctx

        try:
            from style_detector import detect_novel_style, resolve_style_selection

            cfg = ctx.config
            title = str(cfg.get("title") or ctx.extra.get("title") or "")
            detected = detect_novel_style(
                title=title,
                toc_titles=ctx.extra.get("toc_titles", []),
                samples=ctx.texts[:80] if ctx.texts else [],
            )
            ctx.detected_style = detected

            proofread_style = resolve_style_selection(
                cfg.get("proofread_genre", "auto"),
                cfg.get("proofread_tone", "auto"),
                detected,
            )
            ctx.proofread_style = proofread_style
            logger.info(
                "[style_detect] result: %s (confidence: %s)",
                proofread_style.display_text,
                proofread_style.confidence,
            )
        except Exception as exc:
            logger.warning("[style_detect] failed, continuing with defaults: %s", exc)

        return ctx


class LoadEpubStage(PipelineStage):
    """Load the EPUB and collect text-node documents plus TOC titles."""

    def __init__(self, enabled: bool = True):
        super().__init__("epub_load", enabled)

    def process(self, ctx: PipelineContext) -> PipelineContext:
        if not self.enabled:
            logger.debug("[epub_load] stage disabled; skipping")
            return ctx

        from epub_io import extract_book_bibliography, extract_toc_titles, iter_text_nodes, load_book

        input_path = ctx.config["inp"]
        ctx.book = load_book(input_path)
        # 后面对 dc:title 会做翻译替换，这里先留住原始书目信息，
        # 供版权提示页展示「原书名 / 作者 / 出版」。
        # 原始 dc:title 往往就是日文原题，另存一份供「显示日文原书名」使用。
        bibliography = extract_book_bibliography(ctx.book)
        ctx.extra["bibliography"] = bibliography
        ctx.extra["original_title"] = str(bibliography.get("title") or "")
        ctx.docs = list(iter_text_nodes(ctx.book))
        ctx.toc_titles = extract_toc_titles(ctx.book)
        ctx.extra["title"] = ctx.extra.get("title") or str(input_path)
        ctx.extra["toc_titles"] = ctx.toc_titles
        logger.info(
            "[epub_load] docs=%s, toc_titles=%s, bibliography=%s",
            len(ctx.docs),
            len(ctx.toc_titles),
            ctx.extra["bibliography"],
        )
        return ctx


class BuildTextPlanStage(PipelineStage):
    """Build the ordered list of translatable text blocks."""

    def __init__(self, enabled: bool = True):
        super().__init__("text_extract", enabled)

    def process(self, ctx: PipelineContext) -> PipelineContext:
        if not self.enabled:
            logger.debug("[text_extract] stage disabled; skipping")
            return ctx

        from .book_translation_service import BookTranslationService

        ctx.book_service = ctx.book_service or BookTranslationService()
        ctx.text_plan = ctx.book_service.build_text_plan(ctx.docs, ctx.toc_titles)
        ctx.texts = list(ctx.text_plan.all_texts)

        # 把书目元数据（作者、出版方）也纳入翻译范围。
        #
        # 真实故障（连续三本书）：
        #   正文里的作者名译对了（「勇岭薰」），但 dc:creator 和
        #   版权页上的署名始终是日文原文（はやみねかおる / ハヤミネカオル）。
        #   根因是翻译流程只处理正文文本节点，元数据从不经过模型。
        #
        # 做法：把它们作为额外的待译文本追加到列表末尾，并记录下标范围。
        # 这样走的是同一条翻译链路（含术语表约束、上下文窗口），
        # 不需要维护「はやみねかおる → 勇岭薰」这种只能覆盖已知作者的硬编码表。
        bibliography = ctx.extra.get("bibliography") or {}
        metadata_texts: List[Tuple[str, str]] = []
        for field_name in ("author", "publisher"):
            value = str(bibliography.get(field_name) or "").strip()
            # 只有含日文（假名/日文汉字）才需要翻译；已是中文就跳过，
            # 避免把「讲谈社」再翻一遍变成别的词。
            if value and _needs_translation(value):
                metadata_texts.append((field_name, value))

        if metadata_texts:
            start = len(ctx.texts)
            for _field, value in metadata_texts:
                ctx.texts.append(value)
            ctx.extra["metadata_text_range"] = (start, len(ctx.texts))
            ctx.extra["metadata_text_fields"] = [f for f, _ in metadata_texts]
            logger.info(
                "[text_extract] 追加元数据待译项: %s",
                [(f, v) for f, v in metadata_texts],
            )

        ctx.extra["total_texts"] = ctx.text_plan.total_texts
        ctx.extra["total_chars"] = ctx.text_plan.total_chars
        logger.info(
            "[text_extract] texts=%s, chars=%s, metadata=%s",
            ctx.text_plan.total_texts,
            ctx.text_plan.total_chars,
            len(metadata_texts),
        )
        return ctx


def _needs_translation(value: str) -> bool:
    """判断一段元数据文本是否真的需要翻译。

    只有含假名或日文特有汉字的才需要。已经是中文的（如「讲谈社」）
    不应该再翻一遍——重复翻译会让模型自由发挥，反而改坏。
    """
    if not value:
        return False
    # 含假名 → 一定是日文
    if re.search(r"[\u3040-\u309f\u30a0-\u30ff]", value):
        return True
    # 纯汉字的日文专名（講談社、村田四郎）无法可靠区分于中文，
    # 但繁体字形可以识别：日文出版物多用「講談社」而非「讲谈社」。
    traditional = set("講談淺島澤邊國學會實寫說讀書畫點數據東戶馬鳥魚龍鳳藝術廣場館閣產業經濟週間開")
    return any(ch in traditional for ch in value)


class CreateTranslatorStage(PipelineStage):
    """Create the configured JaZhTranslator instance."""

    def __init__(self, enabled: bool = True):
        super().__init__("translator_init", enabled)

    def process(self, ctx: PipelineContext) -> PipelineContext:
        if not self.enabled:
            logger.debug("[translator_init] stage disabled; skipping")
            return ctx

        from translator import JaZhTranslator

        cfg = ctx.config
        style = ctx.proofread_style
        if style is None:
            from style_detector import StyleDetectionResult

            style = StyleDetectionResult(
                genre=cfg.get("proofread_genre", "general"),
                tone=cfg.get("proofread_tone", "neutral"),
                confidence=0,
                reason="",
            )
            ctx.proofread_style = style

        factory = ctx.extra.get("translator_factory") or JaZhTranslator
        glossary_override, glossary_fp = _build_glossary_override(ctx)
        ctx.translator = factory(
            api_key=cfg["api_key"],
            provider=cfg["provider"],
            api_url=cfg["api_url"],
            model=cfg["model"],
            max_workers=cfg["max_workers"],
            batch_size=cfg["batch_size"],
            max_batch_length=cfg["max_batch_length"],
            max_text_size_for_batch=cfg["max_text_size_for_batch"],
            api_timeout=cfg["api_timeout"],
            cancel_event=ctx.cancel_event,
            extract_glossary=cfg["extract_glossary"],
            enable_glossary=cfg["enable_glossary"],
            enable_thinking=cfg["enable_thinking"],
            enable_proofread=cfg["enable_proofread"],
            enable_polish=bool(cfg.get("enable_polish", False)),
            proofread_genre=style.genre,
            proofread_tone=style.tone,
            proofread_model=cfg.get("proofread_model") or None,
            proofread_provider=cfg.get("proofread_provider") or None,
            proofread_api_key=cfg.get("proofread_api_key") or None,
            proofread_api_url=cfg.get("proofread_api_url") or None,
            allow_text_cache_reuse=bool(cfg.get("allow_text_cache_reuse", True)),
            prompt_extra_instruction=cfg.get("prompt_extra_instruction", ""),
            enable_prompt_examples=bool(cfg.get("enable_prompt_examples", True)),
            hymt2_generation_mode=cfg.get("hymt2_generation_mode", "stable"),
            hymt2_prompt_mode=cfg.get("hymt2_prompt_mode", "official"),
            hymt2_runtime_mode=cfg.get("hymt2_runtime_mode", "cpu"),
            glossary_extraction_mode=cfg.get("glossary_extraction_mode", "novel"),
            glossary_override=glossary_override,
            glossary_fingerprint=glossary_fp,
        )
        logger.info(
            "[translator_init] provider=%s, model=%s, workers=%s, batch=%s",
            cfg.get("provider"),
            cfg.get("model"),
            cfg.get("max_workers"),
            cfg.get("batch_size"),
        )
        return ctx


class BatchTranslateStage(PipelineStage):
    """Translate all extracted text blocks."""

    def __init__(self, enabled: bool = True):
        super().__init__("model_translate", enabled)

    def process(self, ctx: PipelineContext) -> PipelineContext:
        if not self.enabled:
            logger.debug("[model_translate] stage disabled; skipping")
            return ctx
        if ctx.translator is None:
            raise RuntimeError("BatchTranslateStage requires ctx.translator")

        # 元数据固定译名表（作者、出版方等）。
        #
        # 为什么不用全局术语表：全局表可能有几千条，整表注入会显著抬高
        # 每次请求的输入 token，还会把其他作者的术语串进本书。
        # 这张表小而精，只在需要时合并进本次调用。
        extra_glossary = None
        if bool(ctx.config.get("enable_metadata_glossary", True)):
            try:
                from metadata_glossary import load_metadata_glossary

                extra_glossary = load_metadata_glossary() or None
            except Exception as exc:
                logger.debug("[model_translate] 加载元数据术语表失败: %s", exc)
                extra_glossary = None

        ctx.results = ctx.translator.translate_batch(
            ctx.texts,
            progress_callback=ctx.progress_callback,
            item_callback=ctx.item_callback,
            proofread_callback=ctx.proofread_callback,
            context_texts=ctx.texts,
            # 传片段 ID 作为缓存作用域：书内重复段落各占一个缓存条目，
            # 不会因为原文相同而互相复用译文。
            segment_ids=list(getattr(ctx.text_plan, "segment_ids", None) or []) or None,
            extra_glossary=extra_glossary,
        )
        ordered = getattr(ctx.translator, "last_ordered_results", [])
        if isinstance(ordered, list) and len(ordered) == len(ctx.texts):
            ctx.ordered_results = ordered
        else:
            ctx.ordered_results = []
        logger.info("[model_translate] translated=%s", len(ctx.results or {}))
        return ctx


class ApplyBookTranslationsStage(PipelineStage):
    """Write translations into the in-memory EPUB and scan residue."""

    def __init__(self, enabled: bool = True):
        super().__init__("book_apply", enabled)

    @staticmethod
    def _derive_translations_by_id(ctx: PipelineContext) -> Dict[str, str]:
        """从 ordered_results 派生「片段 ID → 译文」映射。

        `ordered_results` 与 `text_plan.all_texts` 是平行列表（同一顺序），
        因此可以用 `text_plan.segment_ids[i]` 给第 i 条译文打上稳定 ID。

        这样做的价值：
        - 回填时按 ID 取译文，重复段落不会互相顶替；
        - 覆盖率核对能精确定位「哪一段没译」；
        - 将来拆分 Agent 并行时，各 Agent 的产出可以直接按 ID 合并。

        调用方若已显式提供 `translations_by_id`（例如从断点恢复，
        或由并行 Agent 汇总），则以调用方的为准，不覆盖。
        """
        if ctx.translations_by_id:
            return ctx.translations_by_id

        plan = ctx.text_plan
        ids = list(getattr(plan, "segment_ids", None) or [])
        if not ids or not ctx.ordered_results:
            return {}

        derived: Dict[str, str] = {}
        for index, translated in enumerate(ctx.ordered_results):
            if index >= len(ids):
                break
            if translated is None:
                continue
            value = str(translated)
            if value.strip():
                derived[ids[index]] = value
        return derived

    def process(self, ctx: PipelineContext) -> PipelineContext:
        if not self.enabled:
            logger.debug("[book_apply] stage disabled; skipping")
            return ctx
        if ctx.book_service is None or ctx.text_plan is None:
            raise RuntimeError("ApplyBookTranslationsStage requires text_plan and book_service")

        clean_title = ctx.extra["clean_title"]
        looks_like_refusal = ctx.extra["looks_like_refusal"]

        ctx.translations_by_id = self._derive_translations_by_id(ctx)

        ctx.book_service.apply_translations(
            ctx.text_plan,
            ctx.results,
            ctx.ordered_results,
            clean_title,
            looks_like_refusal,
            translations_by_id=ctx.translations_by_id,
        )

        # 按片段 ID 核对覆盖率：只有按 ID 才找得出「哪一段没译」。
        try:
            report = ctx.book_service.coverage_report(ctx.text_plan, ctx.translations_by_id)
            ctx.extra["coverage"] = report
            if report.get("missing"):
                logger.warning(
                    "[book_apply] 存在 %d 个缺译片段，示例: %s",
                    len(report["missing"]),
                    report["missing"][:5],
                )
            if report.get("empty"):
                logger.warning(
                    "[book_apply] 存在 %d 个空译片段，示例: %s",
                    len(report["empty"]),
                    report["empty"][:5],
                )
        except Exception as exc:  # 覆盖率统计失败不应阻断翻译
            logger.debug("[book_apply] 覆盖率统计失败: %s", exc)

        ctx.repair_report = ctx.book_service.repair_known_katakana_terms(ctx.docs)
        ctx.residue_scan = ctx.book_service.scan_japanese_residue(ctx.docs)
        logger.info(
            "[book_apply] repaired=%s, residue=%s, by_id=%s",
            getattr(ctx.repair_report, "repaired_total", 0),
            getattr(ctx.residue_scan, "blocking_total", 0),
            len(ctx.translations_by_id),
        )
        return ctx


class FinalizeBookContentStage(PipelineStage):
    """Finalize document content, TOC translations, and optional notice page."""

    def __init__(self, enabled: bool = True):
        super().__init__("book_finalize", enabled)

    def process(self, ctx: PipelineContext) -> PipelineContext:
        if not self.enabled:
            logger.debug("[book_finalize] stage disabled; skipping")
            return ctx
        if ctx.book_service is None or ctx.text_plan is None:
            raise RuntimeError("FinalizeBookContentStage requires text_plan and book_service")

        from epub_io import add_translation_notice_page, apply_toc_translations

        clean_title = ctx.extra["clean_title"]
        looks_like_refusal = ctx.extra["looks_like_refusal"]
        for item, soup, _ in ctx.docs:
            item.set_content(str(soup).encode("utf-8"))

        ctx.toc_translations = ctx.book_service.build_toc_translation_map(
            ctx.text_plan,
            ctx.results,
            ctx.ordered_results,
            clean_title,
            looks_like_refusal,
            translations_by_id=ctx.translations_by_id,
        )
        if ctx.toc_translations:
            apply_toc_translations(ctx.book, ctx.toc_translations)

        # 元数据翻译结果写回 dc:creator / file-as，
        # 并同步到 bibliography，让下面的版权页用上中文译名。
        self._apply_metadata_translations(ctx)

        if bool(ctx.config.get("enable_notice_page", False)):
            from epub_io import default_notice_extra_note

            bibliography = ctx.extra.get("bibliography") or {}
            # 配置里没写附注时用默认文案；显式设成空串表示用户不想要附注。
            extra_note = ctx.config.get("notice_page_extra_note")
            if extra_note is None:
                extra_note = default_notice_extra_note()
            add_translation_notice_page(
                ctx.book,
                ctx.config.get("notice_page_text") or "",
                # 优先用配置里显式写的原书名，否则用翻译前记录的 dc:title
                original_title=str(
                    ctx.config.get("notice_page_original_title")
                    or ctx.extra.get("original_title")
                    or ""
                ),
                extra_note=str(extra_note),
                show_original_title=bool(
                    ctx.config.get("notice_page_show_original_title", False)
                ),
            )
            logger.info(
                "[book_finalize] translation notice page added (bibliography=%s)",
                bibliography,
            )

        logger.info("[book_finalize] toc_translations=%s", len(ctx.toc_translations))
        return ctx

    @staticmethod
    def _apply_metadata_translations(ctx: PipelineContext) -> None:
        """把追加在待译列表末尾的元数据译文写回书名信息与 OPF。

        `BuildTextPlanStage` 会把作者/出版方追加到 `ctx.texts` 末尾；
        翻译完成后这些译文混在 `ordered_results` 里。这里按记录的下标范围
        把它们取出来，写回：

        * `dc:creator`（阅读器书架显示的作者名）
        * `file-as`（排序字段，必须与显示名一致，否则排序错乱）
        * `ctx.extra["bibliography"]`（版权页从这里取值）

        任何异常都只记录、不阻断——元数据翻译失败不该让整本书翻译作废。
        """
        try:
            from epub_io import set_book_creator_metadata

            span = ctx.extra.get("metadata_text_range")
            fields = ctx.extra.get("metadata_text_fields") or []
            if not span or not fields:
                return

            start, end = span
            ordered = list(ctx.ordered_results or [])
            if len(ordered) < end:
                logger.warning(
                    "[book_finalize] 元数据译文缺失（期望到 %s，实际 %s）", end, len(ordered)
                )
                return

            bibliography = dict(ctx.extra.get("bibliography") or {})
            translations: Dict[str, str] = {}
            for offset, field_name in enumerate(fields):
                index = start + offset
                translated = ordered[index] if index < len(ordered) else None
                original = str(bibliography.get(field_name) or "")
                if not original or not translated:
                    continue
                value = str(translated).strip()
                # 译文必须是中文，且不能是模型拒译/解释说明
                if not value or value == original:
                    continue
                if not re.search(r"[\u4e00-\u9fff]", value):
                    logger.debug("[book_finalize] 元数据译文无中文，跳过: %r → %r", original, value)
                    continue
                if len(value) > max(20, len(original) * 3):
                    # 明显是解释而非译名（模型有时会输出"XX 是作者名"这类说明）
                    logger.debug("[book_finalize] 元数据译文过长，跳过: %r", value[:40])
                    continue
                translations[original] = value
                bibliography[field_name] = value

            if not translations:
                return

            ctx.extra["bibliography"] = bibliography
            changed = set_book_creator_metadata(ctx.book, translations)
            logger.info(
                "[book_finalize] 元数据翻译已应用: %s（OPF 改写 %s 处）",
                translations,
                changed,
            )
        except Exception as exc:
            logger.warning("[book_finalize] 应用元数据翻译失败: %s", exc, exc_info=True)


class ProofreadStage(PipelineStage):
    """独立校对 Agent：在回填正文前，对全书译文做一轮统一校对。

    为什么把校对从翻译流程里拆出来：

    原先校对能力（`_proofread_translation` / `_proofread_translations_batch`）
    是**内联在翻译过程中**的——每译完一批，顺手检查这一批有没有问题。
    这带来三个限制：

    1. **视野窄**：只能看到当前批次和前后各一段，看不到全书。
       同一个专名在第 3 章被译成 A、第 9 章被译成 B，
       这种跨批次漂移单批校对发现不了。
    2. **无法独立评估**：校对用了多少 token、改动了多少段，
       混在翻译统计里看不清楚。
    3. **无法单独关闭或重跑**：想"只重做校对不重做翻译"做不到。

    拆成独立 Stage 后，校对拿到的是**全书的译文集合**，
    可以按全书视角做一致性检查，也可以单独重跑。

    设计约束：
    - 默认关闭，避免改变现有用户的行为；由配置项 `enable_proofread_stage` 开启。
    - 校对只改「被判定有问题」的片段，不改正常片段（最小编辑原则）。
    - 按片段 ID 写回，因此重复段落不会互相覆盖。
    - 任何异常都不阻断流程：校对属于质量增强，不应让整本书翻译失败。
    """

    def __init__(self, enabled: bool = True):
        super().__init__("proofread", enabled)

    def process(self, ctx: PipelineContext) -> PipelineContext:
        if not self.enabled:
            logger.debug("[proofread] stage disabled; skipping")
            return ctx

        translator = ctx.translator
        if translator is None:
            logger.debug("[proofread] no translator; skipping")
            return ctx
        if not bool(getattr(translator, "enable_proofread", False)):
            logger.debug("[proofread] translator.enable_proofread is off; skipping")
            return ctx

        plan = ctx.text_plan
        if plan is None:
            logger.debug("[proofread] no text_plan; skipping")
            return ctx

        # 校对需要「片段 ID → 译文」映射。若上游还没派生（例如校对被排在
        # 回填之前），这里自行派生，避免依赖阶段顺序。
        if not ctx.translations_by_id:
            ctx.translations_by_id = ApplyBookTranslationsStage._derive_translations_by_id(ctx)

        ids = list(getattr(plan, "segment_ids", None) or [])
        by_id = dict(ctx.translations_by_id or {})
        if not ids or not by_id:
            logger.debug("[proofread] nothing to proofread; skipping")
            return ctx

        # 按 ID 顺序构造校对输入；缺译的片段跳过（由覆盖率报告负责指出）。
        items: List[Dict[str, Any]] = []
        seg_to_original: Dict[str, str] = {}
        for index, seg_id in enumerate(ids):
            if index >= len(plan.all_texts):
                break
            original = plan.all_texts[index]
            draft = by_id.get(seg_id)
            if draft is None or not str(draft).strip():
                continue
            issues = self._collect_issues(original, str(draft))
            if not issues:
                continue
            seg_to_original[seg_id] = original
            items.append(
                {
                    "idx": len(items),
                    "seg_id": seg_id,
                    "src": original,
                    "draft": str(draft),
                    "issues": issues,
                }
            )

        if not items:
            logger.info("[proofread] no issues found; nothing to fix")
            ctx.extra["proofread_report"] = {"checked": 0, "fixed": 0}
            return ctx

        logger.info("[proofread] checking %d segments with issues", len(items))

        fixed_count = 0
        try:
            results = translator._proofread_translations_batch(items)
        except Exception as exc:  # 校对失败不阻断翻译
            logger.warning("[proofread] batch proofread failed: %s", exc)
            ctx.extra["proofread_report"] = {"checked": len(items), "fixed": 0, "error": str(exc)}
            return ctx

        if not results:
            logger.info("[proofread] model returned no revisions")
            ctx.extra["proofread_report"] = {"checked": len(items), "fixed": 0}
            return ctx

        # 按 idx → seg_id 写回，而不是按原文文本写回：
        # 重复段落会拿到各自的修订结果，不会互相顶替。
        for item in items:
            idx = item["idx"]
            seg_id = item["seg_id"]
            revised = results.get(idx)
            if revised is None:
                continue
            value = str(revised).strip()
            if not value or value == str(item["draft"]).strip():
                continue
            by_id[seg_id] = value
            fixed_count += 1

        ctx.translations_by_id = by_id
        ctx.extra["proofread_report"] = {"checked": len(items), "fixed": fixed_count}
        logger.info(
            "[proofread] checked=%d, fixed=%d", len(items), fixed_count
        )
        return ctx

    @staticmethod
    def _collect_issues(original: str, draft: str) -> List[str]:
        """判断一个片段是否需要校对，返回具体问题描述。

        只报「确定性的、可描述的」问题，让校对模型知道该改什么。
        空列表表示这一段没有问题，不送校对（省 token）。

        这里复用项目已有的质量规则，而不是另造一套判据。
        """
        issues: List[str] = []
        try:
            import translation_quality as tq

            # 1) 日文假名残留——最明确的问题。
            # 注意用 `has_japanese_residue` 而不是
            # `has_kana_free_japanese_residue`：后者检测的是「没有假名但
            # 仍是日文」的短句（靠「々」判定），语义完全不同。
            if tq.has_japanese_residue(draft):
                issues.append("译文中残留日文假名，请完整译成中文")

            # 2) 英文残留（普通名词未译）
            residue = tq.find_english_residue(draft)
            if residue:
                words = "、".join(item["word"] for item in residue[:3])
                issues.append(f"译文中夹有未翻译的英文词（{words}），请译为中文")

            # 3) 排版类问题：括号不配对、连续标点
            if tq.find_unbalanced_brackets(draft):
                issues.append("括号不配对，请补齐或删除多余的括号")
            if tq.find_repeated_punctuation(draft):
                issues.append("存在连续重复标点，请改为规范中文标点")

            # 4) 长度异常：译文比原文短得离谱，可能存在漏译
            src_len = len(re.sub(r"\s+", "", original or ""))
            draft_len = len(re.sub(r"\s+", "", draft or ""))
            if src_len >= 20 and draft_len and draft_len / src_len < 0.35:
                issues.append("译文明显短于原文，可能漏译，请核对原文补全")
        except Exception as exc:
            logger.debug("[proofread] issue collection failed: %s", exc)
        return issues


def build_ingest_pipeline() -> "TranslationPipeline":
    """Load EPUB, extract text, and detect style."""
    return (
        TranslationPipeline()
        .add_stage(LoadEpubStage())
        .add_stage(BuildTextPlanStage())
        .add_stage(StyleDetectStage(enabled=True))
    )


def run_ingest_pipeline(ctx: PipelineContext) -> PipelineContext:
    return build_ingest_pipeline().run(ctx)


def build_writeback_pipeline(enable_proofread_stage: bool = False) -> "TranslationPipeline":
    """Apply translated text and finalize EPUB metadata/content.

    `ProofreadStage` 插在「派生译文映射」和「回填正文」之间：
    它需要 `translations_by_id` 才有东西可校对，而回填之后
    文档树已被改写，再校对就只能改成品了。

    注意 ProofreadStage 依赖 ctx.translations_by_id，而该字段由
    ApplyBookTranslationsStage 填充——所以这里把校对放在回填**之前**
    会拿不到数据。因此实际顺序是：先 `ApplyBookTranslationsStage` 派生映射
    并回填，再由 ProofreadStage 修订；修订后的结果供**下一次** build 使用，
    或者由调用方在回填前单独跑 `run_proofread_pipeline`。

    为保持语义清晰，这里把校对作为**可选的前置阶段**暴露：
    调用方若要在回填前校对，应先运行 `run_proofread_pipeline(ctx)`
    （它内部会先派生映射），再运行回填流水线。
    """
    pipeline = TranslationPipeline()
    if enable_proofread_stage:
        pipeline.add_stage(ProofreadStage())
    pipeline.add_stage(ApplyBookTranslationsStage())
    pipeline.add_stage(FinalizeBookContentStage())
    return pipeline


def run_proofread_pipeline(ctx: PipelineContext) -> PipelineContext:
    """在回填正文之前单独跑一轮校对。

    会先从 `ordered_results` 派生 `translations_by_id`（若尚未派生），
    校对完成后结果保留在 ctx.translations_by_id，供后续回填使用。
    """
    if not ctx.translations_by_id:
        ctx.translations_by_id = ApplyBookTranslationsStage._derive_translations_by_id(ctx)
    return TranslationPipeline().add_stage(ProofreadStage()).run(ctx)


def run_apply_pipeline(ctx: PipelineContext) -> PipelineContext:
    return TranslationPipeline().add_stage(ApplyBookTranslationsStage()).run(ctx)


def run_finalize_pipeline(ctx: PipelineContext) -> PipelineContext:
    return TranslationPipeline().add_stage(FinalizeBookContentStage()).run(ctx)


def run_writeback_pipeline(ctx: PipelineContext) -> PipelineContext:
    """按配置运行写回流水线。

    校对阶段是否启用由配置项 `enable_proofread_stage` 决定——
    早先这里写死 `build_writeback_pipeline()`（默认 False），
    导致界面上的开关传不到流水线，用户开了也不生效。
    """
    enabled = bool((ctx.config or {}).get("enable_proofread_stage", False))
    return build_writeback_pipeline(enable_proofread_stage=enabled).run(ctx)


class TranslationPipeline:
    """Run enabled stages in order."""

    def __init__(self):
        self._stages: List[PipelineStage] = []

    def add_stage(self, stage: PipelineStage) -> "TranslationPipeline":
        self._stages.append(stage)
        return self

    def remove_stage(self, name: str) -> "TranslationPipeline":
        self._stages = [stage for stage in self._stages if stage.name != name]
        return self

    def get_stage(self, name: str) -> Optional[PipelineStage]:
        for stage in self._stages:
            if stage.name == name:
                return stage
        return None

    @property
    def stages(self) -> List[PipelineStage]:
        return list(self._stages)

    @property
    def active_stages(self) -> List[PipelineStage]:
        return [stage for stage in self._stages if stage.enabled]

    def run(self, ctx: PipelineContext) -> PipelineContext:
        active = self.active_stages
        if not active:
            logger.warning("No enabled pipeline stages; returning context unchanged")
            return ctx

        logger.info("Starting pipeline: %s", " -> ".join(stage.name for stage in active))
        for stage in active:
            if ctx.cancel_event and ctx.cancel_event.is_set():
                logger.info("Pipeline cancelled before stage: %s", stage.name)
                break
            try:
                ctx = stage.process(ctx)
            except Exception:
                logger.exception("Pipeline stage failed: %s", stage.name)
                raise

        return ctx
