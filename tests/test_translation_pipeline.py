import json
import os
import shutil
import sys
import threading
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import requests
import translation_quality as tq
from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub

from epub_io import (
    _fix_toc_uids,
    add_translation_notice_page,
    apply_toc_translations,
    extract_toc_titles,
    extract_visible_text,
    iter_text_nodes,
    load_book,
    save_book,
    set_book_title_metadata,
)
from style_detector import detect_novel_style, resolve_style_selection
from text_utils import is_translatable
from translator import FastFailError, JaZhTranslator, BatchJsonResult, TranslationIncompleteError, get_data_dir
from glossary_store import glossary_from_csv_text, glossary_prompt_payload, glossary_to_csv_text, rebuild_glossary_index
from provider_registry import normalize_api_url, provider_default_model, provider_default_url
from provider_client import apply_payload_options, is_content_moderation_http_error
from quality_rules import is_suspicious_translation_pair
from translation_cache import atomic_write_json, load_json_file
from glossary_profiles import (
    find_profile,
    glossary_fingerprint,
    merge_selected_profiles,
    resolve_profile_ids,
    upsert_profile,
)
from experimental.qml_v4.backend.diagnostics import build_redacted_config_snapshot
from experimental.qml_v4.backend.book_translation_service import (
    apply_translations_to_book,
    build_book_text_plan,
    build_toc_translation_map,
    repair_known_katakana_terms_in_docs,
    scan_japanese_residue_in_docs,
)
from experimental.qml_v4.backend.glossary_post_apply import (
    apply_glossary_to_epub,
    apply_terms_to_text,
    flatten_replacement_terms,
    resolve_effective_glossary,
)
from experimental.qml_v4.backend.task_history import sanitize_config
from experimental.qml_v4.backend.pipeline import (
    ApplyBookTranslationsStage,
    BatchTranslateStage,
    BuildTextPlanStage,
    CreateTranslatorStage,
    FinalizeBookContentStage,
    LoadEpubStage,
    PipelineContext,
    StyleDetectStage,
    TranslationPipeline,
    _build_glossary_override,
)
from style_detector import StyleDetectionResult


@contextmanager
def temp_test_dir():
    root = Path(__file__).resolve().parent / "_tmp"
    root.mkdir(exist_ok=True)
    path = root / uuid.uuid4().hex
    path.mkdir()
    try:
        yield str(path)
    finally:
        from translation_cache_db import TranslationCacheDB

        TranslationCacheDB.close_open_under(path)
        shutil.rmtree(path, ignore_errors=True)


class FakeEpubItem:
    def __init__(self, html: str, item_type=ITEM_DOCUMENT, media_type="application/xhtml+xml", file_name="content.xhtml"):
        self._html = html.encode("utf-8")
        self._item_type = item_type
        self.media_type = media_type
        self.file_name = file_name

    def get_type(self):
        return self._item_type

    def get_content(self):
        return self._html

    def set_content(self, content):
        self._html = content


class FakeEpubBook:
    def __init__(self, html: str, **item_kwargs):
        self.item = FakeEpubItem(html, **item_kwargs)

    def get_items(self):
        return [self.item]


class DummyTranslator(JaZhTranslator):
    # 单元测试不需要真的等待失败降速：那会让失败回退用例多花十几秒。
    # 降速逻辑本身由 test_translation_quality_tuning.py 单独覆盖。
    FAILURE_RETRY_ENABLED = False

    def __init__(self):
        self.provider = "deepseek"
        self.model = "deepseek-v4-flash"
        self.api_key = "x"
        self.enable_glossary = True
        self.extract_glossary = False
        self.glossary_fingerprint = ""
        self.enable_thinking = False
        self.enable_proofread = False
        self.proofread_genre = "general"
        self.proofread_tone = "neutral"
        self.proofread_model = None
        self.proofread_provider = None
        self.proofread_api_key = None
        self._proofread_api_url = None
        self.prompt_extra_instruction = ""
        self.enable_prompt_examples = True
        self.glossary_categories = ["Person", "Location", "Org", "Item", "Skill", "Creature"]
        self._glossary_index = {}
        self.glossary = {}
        self.cache = {}
        self._cache_dirty = False
        self._save_counter = 0
        self._cache_lock = threading.RLock()
        self._stats_lock = threading.Lock()
        self._glossary_prompt_max_terms = 120
        self._output_format_data = None
        self._extraction_prompt_data = None
        self.stats = {
            "api_requests_total": 0,
            "batch_total": 0,
            "batch_json_success": 0,
            "batch_json_partial_success": 0,
            "batch_partial_retry": 0,
            "batch_fallback": 0,
            "batch_split_mismatch": 0,
            "batch_json_parse_fail": 0,
            "truncation_continuation": 0,
            "proofread_suspicious": 0,
            "proofread_fixed": 0,
            "proofread_rejected": 0,
        }
        self.max_workers = 2
        self.batch_size = 4
        self.max_batch_length = 800
        self.max_text_size_for_batch = 200
        self.chunk_size = 1200
        self.top_p = None
        self.top_k = None
        self.repetition_penalty = None
        self.max_tokens = None
        self.hymt2_generation_mode = "stable"
        self.hymt2_prompt_mode = "official"
        self.hymt2_runtime_mode = "cpu"
        self.frequency_penalty = None
        self.temperature = 0.3
        self.api_url = "http://example.com/v1/chat/completions"
        self.cancel_event = threading.Event()

    def _save_cache(self, force: bool = False):
        return


class ExtractedModuleTests(unittest.TestCase):
    def test_translation_quality_module_matches_translator_entrypoints(self):
        text = "\u9003\u3052\u308b"
        self.assertEqual(tq.has_blocking_japanese_residue(text), JaZhTranslator.has_blocking_japanese_residue(text))
        self.assertEqual(tq.is_incomplete_translation(text, text), JaZhTranslator._is_incomplete_translation(text, text))
        self.assertEqual(tq.extract_japanese_residue_fragments(text), JaZhTranslator.japanese_residue_fragments(text))

    def test_postprocess_repairs_known_katakana_item_name(self):
        samples = [
            (
                "回来的妻子，手里拿着一个叫作\"チロリ\"的烫酒壶。",
                "回来的妻子，手里拿着一个烫酒壶。",
            ),
            (
                "チロリ的酒也喝光了。",
                "烫酒壶里的酒也喝光了。",
            ),
        ]
        for raw, expected in samples:
            with self.subTest(raw=raw):
                repaired = tq.postprocess_translation("source", raw)
                self.assertEqual(repaired, expected)
                self.assertFalse(tq.has_blocking_japanese_residue(repaired))

    def test_known_katakana_terms_json_roundtrip(self):
        with temp_test_dir() as d:
            tq.configure_data_dir(lambda: Path(d))
            tq.save_known_katakana_terms({"テスト": "测试", "plain": "忽略"})
            terms = tq.load_known_katakana_terms()
            user_terms = tq.load_user_known_katakana_terms()
            self.assertEqual(terms["チロリ"], "烫酒壶")
            self.assertEqual(terms["テスト"], "测试")
            self.assertEqual(user_terms, {"テスト": "测试"})
            self.assertNotIn("plain", terms)
            self.assertEqual(tq.postprocess_translation("source", "テスト"), "测试")
        tq.configure_data_dir(get_data_dir)

    def test_repair_known_katakana_terms_in_docs_before_residue_scan(self):
        with temp_test_dir() as d:
            tq.configure_data_dir(lambda: Path(d))
            tq.save_known_katakana_terms({"ガス燈": "煤气灯"})
            soup = BeautifulSoup(
                "<html><body>"
                "<p>チロリ的酒也喝光了。</p>"
                "<p>ガス燈也亮着。</p>"
                "<p>至于お仲，她把目光落在手上的钱包上。</p>"
                "<p>找到お銀之后，就直接把她拉进杉林里。</p>"
                "<p>这些すべて，或许都是为了此生的离别吧。</p>"
                "</body></html>",
                "html.parser",
            )
            report = repair_known_katakana_terms_in_docs([(None, soup, [])])
            self.assertEqual(report.repaired_total, 5)
            self.assertIn("烫酒壶里的酒也喝光了。", soup.get_text())
            self.assertIn("煤气灯也亮着。", soup.get_text())
            self.assertIn("至于阿仲，她把目光落在手上的钱包上。", soup.get_text())
            self.assertIn("找到阿银之后，就直接把她拉进杉林里。", soup.get_text())
            self.assertIn("这一切，或许都是为了此生的离别吧。", soup.get_text())
            scan = scan_japanese_residue_in_docs([(None, soup, [])])
            self.assertEqual(scan.blocking_total, 0)
        tq.configure_data_dir(get_data_dir)

    def test_provider_client_detects_moderation_and_applies_payload_options(self):
        payload = {}
        apply_payload_options(payload, "longcat", enable_thinking=False)
        self.assertEqual(payload.get("thinking"), {"type": "disabled"})
        hymt_payload = {}
        apply_payload_options(hymt_payload, "hymt2", enable_thinking=False)
        self.assertNotIn("thinking", hymt_payload)

        response = requests.Response()
        response.status_code = 400
        response._content = b'{"error":{"code":"security_audit_fail"}}'
        error = requests.exceptions.HTTPError(response=response)
        self.assertTrue(is_content_moderation_http_error(error))

    def test_translation_cache_json_helpers_roundtrip(self):
        with temp_test_dir() as tmp:
            path = Path(tmp) / "cache.json"
            atomic_write_json(path, {"hello": "world"})
            self.assertEqual(load_json_file(path, {}), {"hello": "world"})
            self.assertEqual(load_json_file(Path(tmp) / "missing.json", {"fallback": True}), {"fallback": True})

    def test_glossary_csv_roundtrip_preserves_core_fields(self):
        payload = {
            "Person": [
                {
                    "original": "阿清",
                    "translation": "阿清",
                    "info": "角色",
                    "source": "manual",
                    "policy": "force",
                    "aliases": ["清子", "阿清"],
                }
            ],
            "Location": [
                {
                    "original": "江戸",
                    "translation": "江户",
                    "source": "auto",
                }
            ],
        }

        csv_text = glossary_to_csv_text(payload)
        normalized, stats = glossary_from_csv_text(csv_text)

        self.assertEqual(stats["accepted"], 2)
        self.assertEqual(normalized["Person"][0]["original"], "阿清")
        self.assertEqual(normalized["Person"][0]["translation"], "阿清")
        self.assertEqual(normalized["Person"][0]["info"], "角色")
        self.assertEqual(normalized["Person"][0]["source"], "manual")
        self.assertEqual(normalized["Person"][0]["policy"], "force")
        self.assertEqual(normalized["Person"][0]["aliases"], ["清子"])
        self.assertEqual(normalized["Location"][0]["original"], "江戸")
        self.assertEqual(normalized["Location"][0]["translation"], "江户")

    def test_task_history_sanitize_config_preserves_glossary_profile_ids(self):
        sanitized = sanitize_config(
            {
                "api_key": "secret",
                "glossary_profile_ids": ["book-a", 12, "", None, "book-a"],
                "max_workers": 4,
                "nested": [{"unsafe": True}],
            }
        )

        self.assertEqual(sanitized["api_key"], "")
        self.assertEqual(sanitized["glossary_profile_ids"], ["book-a", "12", "book-a"])
        self.assertEqual(sanitized["max_workers"], 4)
        self.assertNotIn("nested", sanitized)

    def test_glossary_profile_upsert_and_merge(self):
        with temp_test_dir() as tmp:
            data_dir = Path(tmp)
            profile = upsert_profile(
                data_dir,
                name="历史推理",
                scope="genre",
                terms={"Item": [{"original": "时钟", "translation": "时钟"}]},
                description="fixture",
                source_book="fixture-book",
            )
            self.assertTrue(profile["id"])
            found = find_profile(data_dir, scope="genre", name="历史推理")
            self.assertEqual(found["id"], profile["id"])
            ids, profiles = resolve_profile_ids(data_dir, use_genre=True, genre_name="历史推理")
            self.assertEqual(ids, [profile["id"]])
            self.assertEqual(len(profiles), 1)
            merged, selected, stats = merge_selected_profiles(
                data_dir,
                ids,
                base_glossary={"Item": [{"original": "基准", "translation": "基准"}]},
            )
            self.assertGreaterEqual(stats["added"], 1)
            self.assertTrue(any(entry["original"] == "时钟" for entry in merged["Item"]))
            self.assertEqual(len(selected), 1)
            self.assertTrue(glossary_fingerprint(merged))

    def test_glossary_aliases_are_saved_but_ignored_by_translation_prompt_payload(self):
        payload = {
            "Location": [
                {
                    "original": "星門",
                    "translation": "星门",
                    "aliases": ["星之门", "星门之门", "星门"],
                }
            ]
        }

        normalized, stats = JaZhTranslator.normalize_glossary_payload(payload)
        prompt_payload = glossary_prompt_payload(normalized)

        self.assertEqual(stats["accepted"], 1)
        self.assertEqual(normalized["Location"][0]["aliases"], ["星之门", "星门之门"])
        self.assertNotIn("aliases", prompt_payload["Location"][0])
        self.assertEqual(
            glossary_fingerprint(payload),
            glossary_fingerprint({"Location": [{"original": "星門", "translation": "星门"}]}),
        )

    def test_glossary_profile_priority_prefers_book_scope(self):
        with temp_test_dir() as tmp:
            data_dir = Path(tmp)
            genre = upsert_profile(
                data_dir,
                name="历史推理",
                scope="genre",
                terms={"Item": [{"original": "X", "translation": "题材译名"}]},
            )
            series = upsert_profile(
                data_dir,
                name="系列A",
                scope="series",
                terms={"Item": [{"original": "X", "translation": "系列译名"}]},
            )
            book = upsert_profile(
                data_dir,
                name="单本A",
                scope="book",
                terms={"Item": [{"original": "X", "translation": "本书译名"}]},
            )

            merged, selected, stats = merge_selected_profiles(
                data_dir,
                [genre["id"], series["id"], book["id"]],
                base_glossary={"Item": [{"original": "X", "translation": "全局译名"}]},
            )

            self.assertEqual(merged["Item"][0]["translation"], "本书译名")
            self.assertEqual([item["scope"] for item in selected], ["book", "series", "genre"])
            self.assertGreaterEqual(stats["conflicts"], 1)

    def test_translator_accepts_glossary_override_snapshot(self):
        with temp_test_dir() as d:
            t = JaZhTranslator(
                api_key="test-key",
                provider="deepseek",
                glossary_override={"Item": [{"original": "星门", "translation": "星门"}]},
                glossary_path=os.path.join(d, "glossary.json"),
                cache_path=os.path.join(d, "cache.json"),
            )
            self.assertIn("Item", t.glossary)
            self.assertTrue(t.glossary_fingerprint)


class RealEpubFixtureTests(unittest.TestCase):
    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "real_japanese_fixture.epub"

    def test_real_epub_fixture_translates_saves_and_reloads(self):
        book = load_book(str(self.FIXTURE), try_repair=False)
        docs = list(iter_text_nodes(book))
        toc_titles = extract_toc_titles(book)
        plan = build_book_text_plan(docs, toc_titles)

        self.assertIn("\u543e\u8f29\u306f\u732b\u3067\u3042\u308b\u3002", plan.all_texts)
        self.assertIn("\u540d\u524d\u306f\u307e\u3060\u7121\u3044\u3002", plan.all_texts)
        self.assertIn("\u7b2c\u4e00\u7ae0 \u732b\u306e\u63a8\u7406", plan.all_texts)

        translations = {
            "\u5b9f\u4f8bEPUB\u30c6\u30b9\u30c8": "\u5b9e\u4f8b EPUB \u6d4b\u8bd5",
            "\u7b2c\u4e00\u7ae0 \u732b\u306e\u63a8\u7406": "\u7b2c\u4e00\u7ae0 \u732b\u7684\u63a8\u7406",
            "\u543e\u8f29\u306f\u732b\u3067\u3042\u308b\u3002": "\u6211\u662f\u4e00\u53ea\u732b\u3002",
            "\u540d\u524d\u306f\u307e\u3060\u7121\u3044\u3002": "\u8fd8\u6ca1\u6709\u540d\u5b57\u3002",
        }
        ordered_results = [translations.get(text) for text in plan.all_texts]

        apply_translations_to_book(
            plan,
            translations,
            ordered_results,
            lambda value: value,
            lambda _value: False,
        )
        for item, soup, _ in docs:
            item.set_content(str(soup).encode("utf-8"))

        toc_translations = build_toc_translation_map(
            plan,
            translations,
            ordered_results,
            lambda value: value,
            lambda _value: False,
        )
        apply_toc_translations(book, toc_translations)
        book.set_title(translations["\u5b9f\u4f8bEPUB\u30c6\u30b9\u30c8"])
        add_translation_notice_page(book, "\u672c\u4e66\u7531 AI \u65e5\u8bd1\u4e2d\u6d4b\u8bd5\u6d41\u7a0b\u751f\u6210\u3002")

        with temp_test_dir() as tmp:
            out_path = Path(tmp) / "translated-fixture.epub"
            save_book(str(out_path), book, chinese_mode=True)
            self.assertGreater(out_path.stat().st_size, 0)
            reloaded = load_book(str(out_path), try_repair=False)

        reloaded_docs = list(iter_text_nodes(reloaded))
        visible_text = "\n".join(
            extract_visible_text(tag)
            for _, _, tags in reloaded_docs
            for tag in tags
        )
        self.assertIn("\u6211\u662f\u4e00\u53ea\u732b\u3002", visible_text)
        self.assertIn("\u8fd8\u6ca1\u6709\u540d\u5b57\u3002", visible_text)
        self.assertIn("\u672c\u4e66\u7531 AI \u65e5\u8bd1\u4e2d\u6d4b\u8bd5\u6d41\u7a0b\u751f\u6210\u3002", visible_text)
        self.assertIn("\u7b2c\u4e00\u7ae0 \u732b\u7684\u63a8\u7406", extract_toc_titles(reloaded))
        self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(visible_text))

    def test_apply_glossary_to_epub_writes_fixed_copy_and_report(self):
        book = epub.EpubBook()
        book.set_identifier("glossary-post-apply-test")
        book.set_title("星門の本")
        book.set_language("zh")
        chapter = epub.EpubHtml(uid="chap1", file_name="Text/chapter.xhtml", title="星門")
        chapter.set_content("<html><body><p>久堂は星門へ向かった。</p></body></html>".encode("utf-8"))
        book.add_item(chapter)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = [chapter]
        book.toc = [epub.Link("Text/chapter.xhtml", "星門", "chap1")]

        glossary = {
            "Person": [{"original": "久堂", "translation": "久堂警部"}],
            "Location": [{"original": "星門", "translation": "星门"}],
            "Item": [{"original": "猫", "translation": "猫咪"}],
        }
        progress = []

        with temp_test_dir() as tmp:
            data_dir = Path(tmp) / "data"
            source_path = Path(tmp) / "translated.epub"
            save_book(str(source_path), book, chinese_mode=True)
            with mock.patch("translator.get_data_dir", return_value=data_dir):
                result = apply_glossary_to_epub(
                    str(source_path),
                    glossary,
                    progress_callback=lambda done, total: progress.append((done, total)),
                )
            fixed_path = Path(result["output_path"])
            fixed_exists = fixed_path.exists()
            report_exists = Path(result["report_path"]).exists()
            reloaded = load_book(str(fixed_path), try_repair=False)

        fixed_text = "\n".join(
            extract_visible_text(tag)
            for _, _, tags in list(iter_text_nodes(reloaded))
            for tag in tags
        )

        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["replacement_total"], 4)
        self.assertTrue(fixed_path.name.endswith("_glossary_fixed.epub"))
        self.assertTrue(fixed_exists)
        self.assertTrue(report_exists)
        self.assertTrue(progress)
        self.assertEqual(progress[-1][0], progress[-1][1])
        self.assertIn("久堂警部は星门へ向かった。", fixed_text)
        self.assertIn("星门", extract_toc_titles(reloaded))
        self.assertEqual(reloaded.get_metadata("DC", "title")[0][0], "星门の本")


class PipelineTests(unittest.TestCase):
    def _minimal_config(self):
        return {
            "inp": "fixture.epub",
            "out": "out.epub",
            "api_key": "test-key",
            "provider": "deepseek",
            "api_url": "https://example.test/chat/completions",
            "model": "deepseek-v4-flash",
            "max_workers": 1,
            "batch_size": 1,
            "max_batch_length": 800,
            "max_text_size_for_batch": 200,
            "api_timeout": 120,
            "extract_glossary": False,
            "enable_glossary": False,
            "enable_layered_glossary": False,
            "enable_thinking": False,
            "enable_proofread": False,
            "proofread_genre": "general",
            "proofread_tone": "neutral",
        }

    def test_style_detect_stage_uses_extra_title_and_resolves_manual_style(self):
        detected = StyleDetectionResult(genre="general", tone="neutral", confidence=42, reason="fixture")
        ctx = PipelineContext(
            config={"proofread_genre": "mystery", "proofread_tone": "light"},
            texts=["sample"],
            extra={"title": "fixture-title.epub", "toc_titles": ["Chapter 1"]},
        )

        with mock.patch("style_detector.detect_novel_style", return_value=detected) as detect_mock:
            out = TranslationPipeline().add_stage(StyleDetectStage()).run(ctx)

        detect_mock.assert_called_once()
        self.assertEqual(detect_mock.call_args.kwargs["title"], "fixture-title.epub")
        self.assertEqual(out.detected_style, detected)
        self.assertEqual(out.proofread_style.genre, "mystery")
        self.assertEqual(out.proofread_style.tone, "light")
        self.assertEqual(out.proofread_style.confidence, 100)

    def test_pipeline_skips_disabled_stages(self):
        ctx = PipelineContext(config={}, texts=["sample"], extra={"title": "unused"})
        out = TranslationPipeline().add_stage(StyleDetectStage(enabled=False)).run(ctx)
        self.assertIs(out, ctx)
        self.assertIsNone(out.proofread_style)

    def test_load_and_text_extract_stages_build_text_plan(self):
        book = FakeEpubBook(
            """<?xml version='1.0' encoding='utf-8'?>
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
            <h1>第一章</h1><p>吾輩は猫である。</p><p>abc</p>
            </body></html>"""
        )
        ctx = PipelineContext(config=self._minimal_config())

        with mock.patch("epub_io.load_book", return_value=book):
            out = (
                TranslationPipeline()
                .add_stage(LoadEpubStage())
                .add_stage(BuildTextPlanStage())
                .run(ctx)
            )

        self.assertIs(out.book, book)
        self.assertGreaterEqual(len(out.docs), 1)
        self.assertIn("吾輩は猫である。", out.texts)
        self.assertEqual(out.text_plan.total_texts, len(out.texts))
        self.assertGreater(out.text_plan.total_chars, 0)

    def test_create_translator_stage_uses_resolved_style_and_config(self):
        captured = {}

        class FakeTranslator:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        ctx = PipelineContext(
            config=self._minimal_config(),
            proofread_style=StyleDetectionResult(
                genre="mystery",
                tone="light",
                confidence=100,
                reason="manual",
            ),
            extra={"translator_factory": FakeTranslator},
        )

        out = TranslationPipeline().add_stage(CreateTranslatorStage()).run(ctx)

        self.assertIsInstance(out.translator, FakeTranslator)
        self.assertEqual(captured["provider"], "deepseek")
        self.assertEqual(captured["proofread_genre"], "mystery")
        self.assertEqual(captured["proofread_tone"], "light")
        self.assertEqual(captured["enable_prompt_examples"], True)
        self.assertEqual(captured["glossary_extraction_mode"], "novel")

    def test_create_translator_stage_passes_glossary_extraction_mode(self):
        captured = {}

        class FakeTranslator:
            def __init__(self, **kwargs):
                captured.update(kwargs)

        cfg = self._minimal_config()
        cfg["glossary_extraction_mode"] = "lite"
        ctx = PipelineContext(
            config=cfg,
            proofread_style=StyleDetectionResult(
                genre="mystery",
                tone="light",
                confidence=100,
                reason="manual",
            ),
            extra={"translator_factory": FakeTranslator},
        )

        out = TranslationPipeline().add_stage(CreateTranslatorStage()).run(ctx)

        self.assertIsInstance(out.translator, FakeTranslator)
        self.assertEqual(captured["glossary_extraction_mode"], "lite")

    def test_layered_glossary_disabled_keeps_default_global_glossary_loading(self):
        cfg = self._minimal_config()
        cfg.update(
            {
                "enable_glossary": True,
                "enable_layered_glossary": False,
                "use_global_glossary": False,
                "use_book_glossary": True,
            }
        )
        ctx = PipelineContext(config=cfg, extra={"title": "Book.epub"})

        override, fingerprint = _build_glossary_override(ctx)

        self.assertIsNone(override)
        self.assertEqual(fingerprint, "")
        self.assertEqual(ctx.extra["glossary_profile_ids"], [])

    def test_layered_glossary_enabled_builds_profile_override(self):
        with temp_test_dir() as tmp:
            data_dir = Path(tmp)
            upsert_profile(
                data_dir,
                name="Book",
                scope="book",
                terms={"Item": [{"original": "星门", "translation": "星门"}]},
                source_book="Book",
            )
            cfg = self._minimal_config()
            cfg.update(
                {
                    "enable_glossary": True,
                    "enable_layered_glossary": True,
                    "use_global_glossary": False,
                    "use_book_glossary": True,
                }
            )
            ctx = PipelineContext(config=cfg, extra={"title": "Book.epub"})

            with mock.patch("translator.get_data_dir", return_value=data_dir):
                override, fingerprint = _build_glossary_override(ctx)

        self.assertEqual(override["Item"][0]["translation"], "星门")
        self.assertTrue(fingerprint)
        self.assertEqual(len(ctx.extra["glossary_profile_ids"]), 1)

    def test_explicit_glossary_profile_ids_work_without_layered_switch(self):
        with temp_test_dir() as tmp:
            data_dir = Path(tmp)
            profile = upsert_profile(
                data_dir,
                name="已提取本书",
                scope="book",
                terms={"Person": [{"original": "久堂", "translation": "久堂警部"}]},
                source_book="Book",
            )
            cfg = self._minimal_config()
            cfg.update(
                {
                    "enable_glossary": True,
                    "enable_layered_glossary": False,
                    "use_global_glossary": False,
                    "glossary_profile_ids": [profile["id"]],
                }
            )
            ctx = PipelineContext(config=cfg, extra={"title": "DifferentName.epub"})

            with mock.patch("translator.get_data_dir", return_value=data_dir):
                override, fingerprint = _build_glossary_override(ctx)

        self.assertEqual(override["Person"][0]["translation"], "久堂警部")
        self.assertTrue(fingerprint)
        self.assertEqual(ctx.extra["glossary_profile_ids"], [profile["id"]])

    def test_layered_glossary_uses_explicit_book_profile_name(self):
        with temp_test_dir() as tmp:
            data_dir = Path(tmp)
            upsert_profile(
                data_dir,
                name="系列第一卷",
                scope="book",
                terms={"Person": [{"original": "久堂", "translation": "久堂警部"}]},
                source_book="fixture",
            )
            cfg = self._minimal_config()
            cfg.update(
                {
                    "enable_glossary": True,
                    "enable_layered_glossary": True,
                    "use_global_glossary": False,
                    "use_book_glossary": True,
                    "book_glossary_name": "系列第一卷",
                }
            )
            ctx = PipelineContext(config=cfg, extra={"title": "DifferentName.epub"})

            with mock.patch("translator.get_data_dir", return_value=data_dir):
                override, fingerprint = _build_glossary_override(ctx)

        self.assertEqual(override["Person"][0]["translation"], "久堂警部")
        self.assertTrue(fingerprint)
        self.assertEqual(len(ctx.extra["glossary_profile_ids"]), 1)

    def test_glossary_post_apply_uses_explicit_profiles_without_layered_switch(self):
        with temp_test_dir() as tmp:
            data_dir = Path(tmp)
            profile = upsert_profile(
                data_dir,
                name="后处理 profile",
                scope="book",
                terms={"Location": [{"original": "星門", "translation": "星门"}]},
                source_book="Book",
            )
            cfg = self._minimal_config()
            cfg.update(
                {
                    "enable_glossary": True,
                    "enable_layered_glossary": False,
                    "use_global_glossary": False,
                    "glossary_profile_ids": [profile["id"]],
                }
            )

            with mock.patch("translator.get_data_dir", return_value=data_dir):
                glossary, meta = resolve_effective_glossary(cfg)

        self.assertEqual(glossary["Location"][0]["translation"], "星门")
        self.assertEqual(meta["profile_ids"], [profile["id"]])

    def test_glossary_post_apply_terms_are_conservative(self):
        glossary = {
            "Person": [{"original": "久堂", "translation": "久堂警部"}],
            "Location": [{"original": "星門", "translation": "星门"}],
            "Item": [
                {"original": "猫", "translation": "猫咪"},
                {"original": "能面島", "translation": "能面岛", "policy": "preserve"},
            ],
        }

        terms = flatten_replacement_terms(glossary)
        updated, changes = apply_terms_to_text("久堂は星門へ向かった。猫は能面島に残った。", terms)

        self.assertEqual(updated, "久堂警部は星门へ向かった。猫は能面島に残った。")
        self.assertEqual({item["original"] for item in terms}, {"久堂", "星門"})
        self.assertEqual(sum(int(item["count"]) for item in changes), 2)

    def test_glossary_post_apply_replaces_chinese_aliases_only_in_post_apply_terms(self):
        glossary = {
            "Location": [
                {
                    "original": "星門",
                    "translation": "星门",
                    "aliases": ["星之门", "星门之门"],
                }
            ]
        }

        terms = flatten_replacement_terms(glossary)
        updated, changes = apply_terms_to_text("星之门在山顶，星门之门在旧译本里。星门不变。", terms)

        self.assertEqual(updated, "星门在山顶，星门在旧译本里。星门不变。")
        self.assertIn("星之门", {item["match"] for item in changes})
        self.assertIn("星门之门", {item["match"] for item in changes})

    def test_translate_bridge_make_config_disables_legacy_auto_extract(self):
        qml_root = Path(__file__).resolve().parents[1] / "experimental" / "qml_v4"
        if str(qml_root) not in sys.path:
            sys.path.insert(0, str(qml_root))
        from backend.translate_bridge import TranslateBridge

        class FakeCfg:
            inp = "in.epub"
            out = "out.epub"
            apiKey = "test-key"
            provider = "deepseek"
            apiUrl = "https://example.test/chat/completions"
            model = "deepseek-v4-flash"
            extractGlossary = True
            enableGlossary = True
            enableLayeredGlossary = True
            useGlobalGlossary = True
            useGenreGlossary = True
            useSeriesGlossary = False
            useBookGlossary = True
            preExtractGlossary = True
            seriesGlossaryName = ""
            bookGlossaryName = "系列第一卷"
            maxWorkers = 1
            batchSize = 1
            maxBatchLength = 800
            maxTextSizeForBatch = 200
            apiTimeout = 120
            direction = "zh"
            enableThinking = False
            enableProofread = False
            proofreadGenre = "general"
            proofreadTone = "neutral"

        config = TranslateBridge()._make_config(FakeCfg())

        self.assertFalse(config["extract_glossary"])
        self.assertFalse(config["pre_extract_glossary"])
        self.assertTrue(config["enable_layered_glossary"])
        self.assertEqual(config["book_glossary_name"], "系列第一卷")

    def test_batch_translate_stage_stores_results_and_ordered_results(self):
        class FakeTranslator:
            def __init__(self):
                self.last_ordered_results = []

            def translate_batch(self, texts, **kwargs):
                self.last_ordered_results = [f"译文:{text}" for text in texts]
                kwargs["progress_callback"](len(texts), len(texts))
                kwargs["item_callback"](texts[0], self.last_ordered_results[0])
                return dict(zip(texts, self.last_ordered_results, strict=True))

        progress = []
        items = []
        ctx = PipelineContext(
            config=self._minimal_config(),
            translator=FakeTranslator(),
            texts=["吾輩は猫である。"],
            progress_callback=lambda completed, total: progress.append((completed, total)),
            item_callback=lambda src, dst: items.append((src, dst)),
        )

        out = TranslationPipeline().add_stage(BatchTranslateStage()).run(ctx)

        self.assertEqual(out.results["吾輩は猫である。"], "译文:吾輩は猫である。")
        self.assertEqual(out.ordered_results, ["译文:吾輩は猫である。"])
        self.assertEqual(progress, [(1, 1)])
        self.assertEqual(items, [("吾輩は猫である。", "译文:吾輩は猫である。")])

    def test_apply_and_finalize_book_stages_update_epub_content(self):
        book = FakeEpubBook(
            """<?xml version='1.0' encoding='utf-8'?>
            <html xmlns="http://www.w3.org/1999/xhtml"><body>
            <h1>第一章</h1><p>吾輩は猫である。</p>
            </body></html>"""
        )
        with mock.patch("epub_io.load_book", return_value=book):
            ctx = (
                TranslationPipeline()
                .add_stage(LoadEpubStage())
                .add_stage(BuildTextPlanStage())
                .run(PipelineContext(config=self._minimal_config()))
            )
        ctx.results = {"吾輩は猫である。": "我是猫。"}
        ctx.ordered_results = ["我是猫。"]
        ctx.extra["clean_title"] = lambda value: value
        ctx.extra["looks_like_refusal"] = lambda _value: False

        out = (
            TranslationPipeline()
            .add_stage(ApplyBookTranslationsStage())
            .add_stage(FinalizeBookContentStage())
            .run(ctx)
        )

        html = book.item.get_content().decode("utf-8")
        self.assertIn("我是猫。", html)
        self.assertEqual(out.residue_scan.blocking_total, 0)
        self.assertIsInstance(out.toc_translations, dict)


class TranslatorTests(unittest.TestCase):
    def test_translated_filename_removes_model_explanation_notes(self):
        qml_root = Path(__file__).resolve().parents[1] / "experimental" / "qml_v4"
        if str(qml_root) not in sys.path:
            sys.path.insert(0, str(qml_root))
        from backend.translate_bridge import _clean_translated_filename_candidate

        candidate = (
            "恐怖 角川恐怖文库精选集(恒川光太郎、坂东真砂子、"
            "宇佐美诚（颇 _ 或依意译处理为其它合适名，但没更多信息，这里保留“诚”的翻译 ）、"
            "小林泰三、竹本健治、小松左京等)"
        )

        cleaned = _clean_translated_filename_candidate(candidate)

        self.assertEqual(
            cleaned,
            "恐怖 角川恐怖文库精选集(恒川光太郎、坂东真砂子、宇佐美诚、小林泰三、竹本健治、小松左京等)",
        )
        self.assertNotIn("或依意译", cleaned)
        self.assertNotIn("没更多信息", cleaned)

    def test_translated_filename_rejects_untranslated_japanese_candidate(self):
        qml_root = Path(__file__).resolve().parents[1] / "experimental" / "qml_v4"
        if str(qml_root) not in sys.path:
            sys.path.insert(0, str(qml_root))
        from backend.translate_bridge import _clean_translated_filename_candidate

        self.assertEqual(_clean_translated_filename_candidate("究極の純爱小説を、君に"), "")
        self.assertEqual(_clean_translated_filename_candidate("献给你的终极纯爱小说"), "献给你的终极纯爱小说")

    def test_set_book_title_metadata_replaces_existing_title(self):
        book = epub.EpubBook()
        book.set_title("究極の純愛小説を、君に (徳間文庫)")
        book.set_title("旧标题")

        self.assertTrue(set_book_title_metadata(book, "献给你的终极纯爱小说"))

        titles = book.get_metadata("DC", "title")
        self.assertEqual(titles, [("献给你的终极纯爱小说", None)])
        self.assertEqual(book.title, "献给你的终极纯爱小说")

    def test_translated_toc_title_removes_mythology_explanation_notes(self):
        qml_root = Path(__file__).resolve().parents[1] / "experimental" / "qml_v4"
        if str(qml_root) not in sys.path:
            sys.path.insert(0, str(qml_root))
        from backend.translate_bridge import _clean_translated_toc_title

        candidate = (
            "尼俄泊（尼俄柏之穴的简写（译者注），尼俄柏是希腊神话中坦塔罗斯之女，"
            "因炫耀自己的子女，悲叹七子七女被阿波罗和阿尔忒弥斯射杀，"
            "悲痛永无止息，身体化作泉水，永远流动。） 恒川光太郎\n\n"
            "【前文（无需翻译）】\n《正月女》 坂东真砂子\n\n"
            "【后文（无需翻译）】\n《某个堕落者的死亡》 平山梦明"
        )

        cleaned = _clean_translated_toc_title(candidate)

        self.assertEqual(cleaned, "尼俄泊")
        self.assertNotIn("希腊神话", cleaned)
        self.assertNotIn("永远流动", cleaned)
        self.assertNotIn("前文", cleaned)
        self.assertNotIn("后文", cleaned)

    def test_fix_toc_uids_preserves_section_children_without_uid(self):
        section = epub.Section("Magazine Excerpt", "text/part0003.html")
        children = [
            epub.Link("text/part0004.html", "Chapter 1", "num_2"),
            epub.Link("text/part0005.html", "Chapter 2", None),
        ]
        book = type("Book", (), {"toc": [(section, children)]})()
        original_titles = extract_toc_titles(book)

        fixed = _fix_toc_uids(book.toc)
        fixed_book = type("Book", (), {"toc": fixed})()

        self.assertEqual(len(fixed), 1)
        fixed_section, fixed_children = fixed[0]
        self.assertIs(fixed_section, section)
        self.assertEqual(len(fixed_children), 2)
        self.assertEqual(fixed_children[0].uid, "num_2")
        self.assertIsNotNone(fixed_children[1].uid)
        self.assertEqual(extract_toc_titles(fixed_book), original_titles)

    def test_fix_toc_uids_preserves_empty_section(self):
        section = epub.Section("Empty Section", "text/empty.html")

        fixed = _fix_toc_uids([(section, [])])

        self.assertEqual(len(fixed), 1)
        self.assertIs(fixed[0][0], section)
        self.assertEqual(fixed[0][1], [])

    def test_add_translation_notice_page_inserts_standalone_spine_item(self):
        book = epub.EpubBook()
        chapter = epub.EpubHtml(uid="chap1", file_name="chap1.xhtml", title="Chapter 1")
        chapter.content = "<html><body><p>正文</p></body></html>"
        book.add_item(chapter)
        book.spine = [chapter]

        add_translation_notice_page(book, "提示 A\n提示 B")

        notice_items = [
            item for item in book.get_items()
            if item.get_id() == "ai-jp-zh-translation-notice"
        ]
        self.assertEqual(len(notice_items), 1)
        self.assertIs(book.spine[0], notice_items[0])
        self.assertIn("提示 A".encode("utf-8"), notice_items[0].content)
        self.assertIn("提示 B".encode("utf-8"), notice_items[0].content)
        self.assertIs(book.spine[1], chapter)

    def test_add_translation_notice_page_inserts_after_cover(self):
        book = epub.EpubBook()
        cover = epub.EpubHtml(uid="cover", file_name="cover.xhtml", title="Cover")
        cover.content = "<html><body><p>Cover</p></body></html>"
        chapter = epub.EpubHtml(uid="chap1", file_name="chap1.xhtml", title="Chapter 1")
        chapter.content = "<html><body><p>正文</p></body></html>"
        book.add_item(cover)
        book.add_item(chapter)
        book.spine = [cover, chapter]

        add_translation_notice_page(book, "提示")

        self.assertIs(book.spine[0], cover)
        self.assertEqual(book.spine[1].get_id(), "ai-jp-zh-translation-notice")
        self.assertIs(book.spine[2], chapter)

    def test_add_translation_notice_page_inserts_after_image_only_cover(self):
        book = epub.EpubBook()
        cover = epub.EpubHtml(uid="page001", file_name="Text/part0001.xhtml", title="")
        cover.content = '<html><body><img src="../Images/cover.jpg" alt=""/></body></html>'
        chapter = epub.EpubHtml(uid="chap1", file_name="chap1.xhtml", title="Chapter 1")
        chapter.content = "<html><body><p>正文</p></body></html>"
        book.add_item(cover)
        book.add_item(chapter)
        book.spine = [cover, chapter]

        add_translation_notice_page(book, "提示")

        self.assertIs(book.spine[0], cover)
        self.assertEqual(book.spine[1].get_id(), "ai-jp-zh-translation-notice")
        self.assertIs(book.spine[2], chapter)

    def test_add_translation_notice_page_resolves_string_spine_cover(self):
        book = epub.EpubBook()
        cover = epub.EpubHtml(uid="page001", file_name="Text/part0001.xhtml", title="")
        cover.content = "<html><body><svg><image href='../Images/cover.jpg'/></svg></body></html>"
        chapter = epub.EpubHtml(uid="chap1", file_name="chap1.xhtml", title="Chapter 1")
        chapter.content = "<html><body><p>正文</p></body></html>"
        book.add_item(cover)
        book.add_item(chapter)
        book.spine = ["page001", "chap1"]

        add_translation_notice_page(book, "提示")

        self.assertEqual(book.spine[0], "page001")
        self.assertEqual(book.spine[1].get_id(), "ai-jp-zh-translation-notice")
        self.assertEqual(book.spine[2], "chap1")

    def test_real_epub_notice_page_roundtrip_stays_after_image_cover(self):
        def spine_ids(book):
            result = []
            for entry in list(getattr(book, "spine", []) or []):
                candidate = entry[0] if isinstance(entry, tuple) and entry else entry
                if isinstance(candidate, str):
                    result.append(candidate)
                elif hasattr(candidate, "get_id"):
                    result.append(candidate.get_id())
            return result

        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
            b"\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00"
            b"\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )

        book = epub.EpubBook()
        book.set_identifier("real-notice-test")
        book.set_title("Real Notice Test")
        book.set_language("ja")
        cover_img = epub.EpubItem(
            uid="cover-image",
            file_name="Images/cover.png",
            media_type="image/png",
            content=png_1x1,
        )
        cover = epub.EpubHtml(uid="page001", file_name="Text/page001.xhtml", title="")
        cover.set_content(b'<html xmlns="http://www.w3.org/1999/xhtml"><body><img src="../Images/cover.png" alt=""/></body></html>')
        chapter = epub.EpubHtml(uid="chap1", file_name="Text/chapter.xhtml", title="Chapter")
        chapter.set_content("<html><body><p>本文です。</p></body></html>".encode("utf-8"))
        book.add_item(cover_img)
        book.add_item(cover)
        book.add_item(chapter)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = [cover, chapter]
        book.toc = [epub.Link("Text/chapter.xhtml", "Chapter", "chap1")]

        add_translation_notice_page(book, "notice")

        with temp_test_dir() as d:
            path = os.path.join(d, "notice.epub")
            save_book(path, book, chinese_mode=True)
            loaded = load_book(path, try_repair=False)

        ids = spine_ids(loaded)
        self.assertGreaterEqual(len(ids), 3)
        self.assertEqual(ids[0], "page001")
        self.assertEqual(ids[1], "ai-jp-zh-translation-notice")

    def test_real_epub_save_handles_body_direct_text_node(self):
        book = epub.EpubBook()
        book.set_identifier("direct-text-test")
        book.set_title("Direct Text Test")
        book.set_language("ja")
        chapter = epub.EpubHtml(uid="chap1", file_name="Text/chapter.xhtml", title="Chapter")
        chapter.set_content("<html><body>直接テキストです。</body></html>".encode("utf-8"))
        book.add_item(chapter)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = [chapter]
        book.toc = [epub.Link("Text/chapter.xhtml", "Chapter", "chap1")]

        with temp_test_dir() as d:
            path = os.path.join(d, "direct-text.epub")
            save_book(path, book, chinese_mode=True)
            self.assertTrue(os.path.getsize(path) > 0)
            loaded = load_book(path, try_repair=False)

        self.assertTrue(getattr(loaded, "spine", None))

    def test_qml_diagnostic_config_snapshot_redacts_api_keys(self):
        snapshot = build_redacted_config_snapshot(
            {
                "provider": "deepseek",
                "api_key": "sk-1234567890",
                "proofread_api_key": "short",
                "model": "deepseek-v4-flash",
            }
        )
        payload = json.dumps(snapshot, ensure_ascii=False)

        self.assertNotIn("api_key", snapshot)
        self.assertNotIn("proofread_api_key", snapshot)
        self.assertEqual(snapshot["api_key_masked"], "sk-1***7890")
        self.assertEqual(snapshot["proofread_api_key_masked"], "*****")
        self.assertEqual(snapshot["provider"], "deepseek")
        self.assertNotIn("sk-1234567890", payload)
        self.assertNotIn("short", payload)

    def test_iter_text_nodes_keeps_normal_paragraph_mode_and_skips_ruby_rt(self):
        html = """
        <html><body>
          <p><ruby>能<rt>のう</rt>面<rt>めん</rt></ruby>島へ行く。</p>
          <span>これは段落外なので通常モードでは拾わない。</span>
        </body></html>
        """
        docs = list(iter_text_nodes(FakeEpubBook(html)))
        tags = docs[0][2]

        self.assertEqual(len(tags), 1)
        self.assertEqual(extract_visible_text(tags[0]), "能面島へ行く。")

    def test_iter_text_nodes_falls_back_to_body_br_layout_and_preserves_anchor(self):
        long_line = "これは本文です。" * 30
        html = f"""
        <html><body>
          <span id="toc-001"></span>{long_line}<br/>
          <ruby>久<rt>く</rt>堂<rt>どう</rt></ruby>は尾根を歩いた。<br/>
        </body></html>
        """
        docs = list(iter_text_nodes(FakeEpubBook(html)))
        tags = docs[0][2]
        texts = [extract_visible_text(tag) for tag in tags]

        self.assertGreaterEqual(len(tags), 2)
        self.assertEqual(tags[0].get("id"), "toc-001")
        self.assertEqual(texts[0], long_line)
        self.assertEqual(texts[1], "久堂は尾根を歩いた。")

    def test_iter_text_nodes_falls_back_for_short_direct_body_notice(self):
        html = """
        <html><body>
          <span id="#pagestart"></span>
          本作品は電子書籍として刊行されたものです。<br/>
          ご利用の端末によって表示が異なることがあります。<br/>
        </body></html>
        """

        docs = list(iter_text_nodes(FakeEpubBook(html)))
        texts = [extract_visible_text(tag) for tag in docs[0][2]]

        self.assertEqual(
            texts,
            [
                "本作品は電子書籍として刊行されたものです。",
                "ご利用の端末によって表示が異なることがあります。",
            ],
        )

    def test_iter_text_nodes_accepts_text_html_items(self):
        html = "<html><body><p>これはHTML本文です。</p></body></html>"
        docs = list(iter_text_nodes(FakeEpubBook(
            html,
            item_type=0,
            media_type="text/html",
            file_name="content.html",
        )))

        self.assertEqual(len(docs), 1)
        self.assertEqual(extract_visible_text(docs[0][2][0]), "これはHTML本文です。")

    def test_iter_text_nodes_extracts_short_inbook_toc_links(self):
        html = """
        <html><body>
          <span>\u76ee\u6b21</span><br/>
          <a href="content_1.html#toc-001">\u7b2c\u4e00\u7ae0\u3000\u63a2\u5075\u529b</a><br/>
          <a href="content_2.html#toc-002">\u7b2c\u4e8c\u7ae0\u3000\u306a\u3093\u3060\u304b\u3059\u3054\u3044\u3053\u3068\u306b\u306a\u3063\u3066\u304d\u307e\u3057\u305f</a><br/>
          <a href="content_3.html#toc-003"><ruby>\u524d<rt>\u307e\u3048</rt>\u53e3\u4e0a<rt>\u3053\u3046\u3058\u3087\u3046</rt></ruby></a><br/>
        </body></html>
        """
        docs = list(iter_text_nodes(FakeEpubBook(
            html,
            item_type=0,
            media_type="text/html",
            file_name="content.html",
        )))
        tags = docs[0][2]

        self.assertEqual([tag.name for tag in tags], ["a", "a", "a"])
        self.assertEqual(tags[0].get("href"), "content_1.html#toc-001")
        self.assertEqual(extract_visible_text(tags[2]), "\u524d\u53e3\u4e0a")

    def test_iter_text_nodes_extracts_lower_level_headings(self):
        html = """
        <html><body>
          <h4><a href="toc.xhtml#afterword">解説──扉をひらく、物語</a></h4>
          <h5>著者プロフィール</h5>
          <h6>参考文献</h6>
        </body></html>
        """
        docs = list(iter_text_nodes(FakeEpubBook(html)))
        tags = docs[0][2]

        self.assertEqual([tag.name for tag in tags], ["h4", "h5", "h6"])
        self.assertEqual(
            [extract_visible_text(tag) for tag in tags],
            ["解説──扉をひらく、物語", "著者プロフィール", "参考文献"],
        )

    def test_apply_translations_cleans_h4_heading(self):
        html = """
        <html><body>
          <h4><a href="toc.xhtml#profile">著者プロフィール</a></h4>
        </body></html>
        """
        docs = list(iter_text_nodes(FakeEpubBook(html)))
        plan = build_book_text_plan(docs, [])

        apply_translations_to_book(
            plan,
            {"著者プロフィール": "作者简介（Author Profile）"},
            ["作者简介（Author Profile）"],
            lambda value: value.split("（", 1)[0],
            lambda _value: False,
        )

        self.assertEqual(extract_visible_text(docs[0][1].find("h4")), "作者简介")

    def test_detect_novel_style_handles_light_mystery(self):
        result = detect_novel_style(
            title="女学生探偵シリーズ",
            toc_titles=["第一章 探偵力", "第二章 密室の謎", "第三章 アリバイ"],
            samples=["「えっ、なんでですか先輩！」事件の犯人はまだ分からない。"],
        )

        self.assertEqual(result.genre, "mystery")
        self.assertEqual(result.tone, "light")
        self.assertGreaterEqual(result.confidence, 60)

    def test_detect_novel_style_handles_historical_mystery(self):
        result = detect_novel_style(
            title="玄白歌麿捕物帳",
            toc_titles=["第一章 江戸の町火消し", "第二章 奉行所の同心"],
            samples=[
                "旗本の屋敷を訪ねた辰造は、町奉行所の与力から事件の仔細を聞いた。",
                "『か組』の纏持ちと岡っ引きが番屋で証言を交わしていた。",
            ],
        )

        self.assertEqual(result.genre, "historical_mystery")
        self.assertGreaterEqual(result.confidence, 60)

    def test_resolve_style_selection_manual_override(self):
        detected = detect_novel_style(
            title="宇宙船とAI",
            toc_titles=["第一章 量子実験"],
            samples=["研究所のロボットが静かに起動した。"],
        )
        resolved = resolve_style_selection("mystery", "light", detected)

        self.assertEqual(resolved.genre, "mystery")
        self.assertEqual(resolved.tone, "light")
        self.assertEqual(resolved.confidence, 100)

    def test_translation_and_proofread_prompts_combine_genre_and_tone(self):
        t = DummyTranslator()
        t.proofread_genre = "mystery"
        t.proofread_tone = "light"

        proofread_prompt = t._build_proofread_system_prompt()
        batch_prompt = t._build_batch_system_prompt()
        single_prompt = t._build_style_guidance("translation")

        for prompt in (proofread_prompt, batch_prompt, single_prompt):
            self.assertIn("推理小说", prompt)
            self.assertIn("轻小说口吻", prompt)
            self.assertIn("不要替读者解释谜题", prompt)
            self.assertIn("对白要自然", prompt)
            self.assertIn("示例引导", prompt)

    def test_custom_prompt_instruction_is_included_in_translation_and_proofread(self):
        t = DummyTranslator()
        t.proofread_genre = "historical_mystery"
        t.prompt_extra_instruction = "保留江户时代称谓，不要现代网络口吻。"

        proofread_prompt = t._build_proofread_system_prompt()
        translation_prompt = t._build_style_guidance("translation")
        preview = t.build_prompt_preview()

        for prompt in (proofread_prompt, translation_prompt, preview):
            self.assertIn("用户补充要求", prompt)
            self.assertIn("保留江户时代称谓", prompt)

    def test_translation_and_proofread_prompts_preserve_classical_poetry(self):
        t = DummyTranslator()

        for prompt in (t._build_style_guidance("translation"), t._build_proofread_system_prompt()):
            self.assertIn("和歌及古典诗歌保留规则", prompt)
            self.assertIn("原歌：日文原句", prompt)
            self.assertIn("双关、挂词、句切、系结、本歌取", prompt)

    def test_batch_prompt_includes_chinese_naturalness_rules(self):
        """批量路径是默认高频路径，必须带中文自然度约束，不能只靠格式说明。"""
        t = DummyTranslator()
        prompt = t._build_batch_system_prompt()

        # 三条核心约束：避免日式直译、保留语气、动作描写准确
        self.assertIn("译文质量要求", prompt)
        self.assertIn("避免日式直译", prompt)
        self.assertIn("明明", prompt)
        self.assertIn("噘嘴", prompt)

    def test_batch_prompt_has_no_unresolved_placeholder(self):
        t = DummyTranslator()
        self.assertNotIn("{{{", t._build_batch_system_prompt())

    def test_batch_prompt_keeps_quality_rules_for_legacy_custom_template(self):
        """旧版自定义 YAML 没有 quality 占位符，质量约束仍必须追加，不能静默丢失。"""
        t = DummyTranslator()
        t._output_format_data = {
            "system_prompt_base": "你是翻译助手。",
            "system_prompt_output_format": "返回 JSON。",
            "system_prompt_no_extract": "返回空 new_terms。",
            "optional_extraction_rules": "提取规则。",
            "system_prompt_template": (
                "{{{system_prompt_base}}}\n"
                "{{{system_prompt_output_format}}}\n"
                "{{{optional_extraction_rules}}}"
            ),
        }

        prompt = t._build_batch_system_prompt()

        self.assertIn("返回 JSON", prompt)
        self.assertIn("译文质量要求", prompt)
        self.assertNotIn("{{{", prompt)

    def test_smart_split_text(self):
        text = "第一段。第二段！\n第三段？第四段。"
        parts = JaZhTranslator._smart_split_text(text, chunk_size=8)
        self.assertTrue(len(parts) >= 2)
        self.assertEqual("".join(p.replace("\n", "") for p in parts), text.replace("\n", ""))

    def test_translate_batch_dedup(self):
        t = DummyTranslator()
        t.max_workers = 1
        calls = {"n": 0}
        progress = []

        def fake_call(text, max_retries=3, text_separator=None, prev_text=None, next_text=None):
            calls["n"] += 1
            return f"ZH:{text}"

        t._call_deepseek = fake_call  # type: ignore
        res = t.translate_batch(["A", "A", "B"], batch_size=1, progress_callback=lambda done, total: progress.append((done, total)))
        self.assertEqual(res["A"], "ZH:A")
        self.assertEqual(res["B"], "ZH:B")
        self.assertEqual(calls["n"], 2)
        self.assertIn((2, 3), progress)
        self.assertEqual(progress[-1], (3, 3))

    def test_context_sensitive_short_text_keeps_ordered_results(self):
        t = DummyTranslator()
        t.max_workers = 1
        t.max_batch_length = 1

        def fake_call(text, max_retries=3, text_separator=None, prev_text=None, next_text=None):
            if text == "え？":
                if prev_text and "太郎" in prev_text:
                    return "咦，是太郎？"
                if prev_text and "花子" in prev_text:
                    return "咦，是花子？"
            return "中文旁白"

        t._call_deepseek = fake_call  # type: ignore
        texts = ["太郎が来た。", "え？", "花子が来た。", "え？"]
        res = t.translate_batch(texts, batch_size=1, context_texts=texts)

        self.assertEqual(res["え？"], "咦，是太郎？")
        self.assertEqual(t.last_ordered_results[1], "咦，是太郎？")
        self.assertEqual(t.last_ordered_results[3], "咦，是花子？")

    def test_glossary_policy_controls_proofread_enforcement(self):
        t = DummyTranslator()
        t.glossary = {
            "Item": [
                {"original": "グラス", "translation": "杯子", "policy": "reference"},
                {"original": "サングラス", "translation": "墨镜", "policy": "force"},
                {"original": "ルビ", "translation": "注音", "policy": "contextual"},
                {"original": "API", "translation": "应用接口", "policy": "preserve"},
                {"original": "バグ", "translation": "故障", "policy": "ignore"},
            ]
        }
        t._glossary_index = rebuild_glossary_index(t.glossary, t.glossary_categories)

        reference_entries = t._select_proofread_glossary_entries("グラスを置いた。")
        force_entries = t._select_proofread_glossary_entries("サングラスをかけた。")
        contextual_entries = t._select_proofread_glossary_entries("ルビを見る。")
        preserve_entries = t._select_proofread_glossary_entries("APIを呼び出す。")
        prompt_entries = t._select_glossary_entries("バグが出た。")

        self.assertEqual(reference_entries, [])
        self.assertEqual(force_entries[0]["translation"], "墨镜")
        self.assertEqual(contextual_entries, [])
        self.assertEqual(preserve_entries[0]["original"], "API")
        self.assertIn("术语应保留原文", t._find_proofread_issues("APIを呼び出す。", "调用应用接口。")[0])
        self.assertEqual(prompt_entries, [])

    def test_cancel_event(self):
        t = DummyTranslator()
        t.cancel_event.set()
        with self.assertRaises(RuntimeError):
            t._translate_chunk("test")

    def test_batch_json_path(self):
        t = DummyTranslator()
        t._call_deepseek_batch_json = lambda batch, max_retries=2, prev_text=None, next_text=None: BatchJsonResult(
            translations=[f"ZH:{x}" for x in batch],
            new_terms=[],
            missing_indices=[],
            finish_reason="stop",
        )
        t._call_deepseek = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("should not be called"))  # type: ignore
        res = t.translate_batch(["A", "B"], batch_size=4)
        self.assertEqual(res["A"], "ZH:A")
        self.assertEqual(res["B"], "ZH:B")
        self.assertEqual(t.cache[t._cache_key("A")], "ZH:A")
        self.assertEqual(t.cache[t._cache_key("B")], "ZH:B")

    def test_batch_json_total_failure_falls_back_to_single_translation(self):
        t = DummyTranslator()
        t.max_workers = 1
        t.batch_size = 4
        t._call_deepseek_batch_json = lambda batch, max_retries=2, prev_text=None, next_text=None, item_contexts=None: BatchJsonResult(
            translations=None,
            new_terms=[],
            missing_indices=list(range(len(batch))),
            finish_reason="stop",
        )
        t._call_deepseek = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("delimiter fallback should not be called"))  # type: ignore
        single_calls = []

        def fake_translate_chunk(text, *args, **kwargs):
            single_calls.append(text)
            return f"SINGLE:{text}"

        t._translate_chunk = fake_translate_chunk  # type: ignore

        res = t.translate_batch(["A", "B", "C"], batch_size=4)

        self.assertEqual(res["A"], "SINGLE:A")
        self.assertEqual(res["B"], "SINGLE:B")
        self.assertEqual(res["C"], "SINGLE:C")
        self.assertEqual(single_calls, ["A", "B", "C"])
        self.assertEqual(t.stats.get("batch_fallback"), 1)

    def test_batch_json_parse_failure_retries_before_fallback(self):
        class FakeCancel:
            def is_set(self):
                return False

            def wait(self, _seconds):
                return False

        class FakeResponse:
            def __init__(self, content):
                self.status_code = 200
                self.url = "http://example.com/v1/chat/completions"
                self._content = content

            def raise_for_status(self):
                return None

            def json(self):
                return {"choices": [{"message": {"content": self._content}, "finish_reason": "stop"}]}

        class FakeSession:
            def __init__(self):
                self.calls = 0

            def post(self, *args, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return FakeResponse("not json")
                return FakeResponse('{"translations":[{"idx":0,"zh":"ZH:A"}],"new_terms":[]}')

        t = DummyTranslator()
        t.cancel_event = FakeCancel()
        t.session = FakeSession()

        result = t._call_deepseek_batch_json(["A"], max_retries=2)

        self.assertEqual(t.session.calls, 2)
        self.assertEqual(result.translations, ["ZH:A"])
        self.assertEqual(result.missing_indices, [])

    def test_translate_batch_does_not_write_original_when_retries_fail(self):
        t = DummyTranslator()
        src = "\u5f7c\u5973\u306f\u7b11\u3063\u305f\u3002"
        t.max_workers = 1
        t.batch_size = 1

        def fail_translate(*args, **kwargs):
            raise RuntimeError("rate limited")

        t._translate_chunk = fail_translate  # type: ignore

        with self.assertRaises(TranslationIncompleteError) as ctx:
            t.translate_batch([src], batch_size=1)

        self.assertIn(src, ctx.exception.failed_texts)
        self.assertNotIn(src, ctx.exception.partial_results)
        self.assertNotIn(t._cache_key(src), t.cache)
        self.assertEqual(t.stats.get("translation_incomplete"), 1)

    def test_translate_batch_ignores_bad_japanese_residue_cache_and_retries(self):
        t = DummyTranslator()
        src = "\u5f7c\u5973\u306f\u7b11\u3063\u305f\u3002"
        t.cache[t._cache_key(src)] = src
        t.max_workers = 1
        t.batch_size = 1
        t._translate_chunk = lambda text, prev_text=None, next_text=None: "\u5979\u7b11\u4e86\u3002"  # type: ignore

        res = t.translate_batch([src], batch_size=1)

        self.assertEqual(res[src], "\u5979\u7b11\u4e86\u3002")
        self.assertEqual(t.cache[t._cache_key(src)], "\u5979\u7b11\u4e86\u3002")

    def test_manual_cache_has_highest_priority_without_text_cache_reuse(self):
        t = DummyTranslator()
        src = "\u5f7c\u5973\u306f\u7b11\u3063\u305f\u3002"
        t.allow_text_cache_reuse = False
        t._manual_cache_loaded = True
        t._manual_cache = {
            t._manual_cache_key(src): {
                "source": src,
                "translation": "\u5979\u5fae\u5fae\u4e00\u7b11\u3002",
                "updated_at": 1,
            }
        }
        t._translate_chunk = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("should not call api"))  # type: ignore

        res = t.translate_batch([src], batch_size=1)

        self.assertEqual(res[src], "\u5979\u5fae\u5fae\u4e00\u7b11\u3002")
        self.assertEqual(t.cache[t._cache_key(src)], "\u5979\u5fae\u5fae\u4e00\u7b11\u3002")

    def test_trusted_manual_cache_can_keep_user_confirmed_kana(self):
        t = DummyTranslator()
        src = "暗号のかなをこの表に照らし合わせる。"
        dst = "将暗号中的假名对照这张表，五十音为あいうえお、かきくけこ。"
        self.assertTrue(JaZhTranslator._is_incomplete_translation(src, dst))
        t.allow_text_cache_reuse = False
        t._manual_cache_loaded = True
        t._manual_cache = {
            t._manual_cache_key(src): {
                "source": src,
                "translation": dst,
                "trusted": True,
                "updated_at": 1,
            }
        }
        t._translate_chunk = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("should not call api"))  # type: ignore

        res = t.translate_batch([src], batch_size=1)

        self.assertEqual(res[src], dst)
        self.assertEqual(t.cache[t._cache_key(src)], dst)

    def test_untrusted_manual_cache_with_residue_is_retranslated(self):
        t = DummyTranslator()
        src = "暗号のかなをこの表に照らし合わせる。"
        stale = "将暗号中的假名对照这张表，五十音为あいうえお、かきくけこ。"
        fixed = "将暗号中的假名对照这张表，例如保留字母 A 和 K。"
        self.assertTrue(JaZhTranslator._is_incomplete_translation(src, stale))
        t.allow_text_cache_reuse = False
        t.max_workers = 1
        t.batch_size = 1
        t._manual_cache_loaded = True
        t._manual_cache = {
            t._manual_cache_key(src): {
                "source": src,
                "translation": stale,
                "trusted": False,
                "updated_at": 1,
            }
        }
        t._translate_chunk = lambda *args, **kwargs: fixed  # type: ignore

        res = t.translate_batch([src], batch_size=1)

        self.assertEqual(res[src], fixed)
        self.assertEqual(t.cache[t._cache_key(src)], fixed)

    def test_cache_key_is_model_scoped(self):
        t = DummyTranslator()
        calls = {"n": 0}

        def fake_call(text, max_retries=3, text_separator=None, prev_text=None, next_text=None):
            calls["n"] += 1
            return f"{t.model}:{text}"

        t._call_deepseek = fake_call  # type: ignore
        self.assertEqual(t.translate("A"), "deepseek-v4-flash:A")
        self.assertEqual(t.translate("A"), "deepseek-v4-flash:A")
        self.assertEqual(calls["n"], 1)

        t.model = "other-model"
        self.assertEqual(t.translate("A"), "other-model:A")
        self.assertEqual(calls["n"], 2)

    def test_wenxin_provider_defaults(self):
        with temp_test_dir() as d:
            t = JaZhTranslator(
                api_key="test-key",
                provider="wenxin",
                glossary_path=os.path.join(d, "glossary.json"),
                cache_path=os.path.join(d, "cache.json"),
            )

            self.assertEqual(t.provider, "wenxin")
            self.assertEqual(t.api_url, "https://qianfan.baidubce.com/v2/chat/completions")
            self.assertEqual(t.model, "ernie-4.5-turbo-128k")

    def test_hymt2_provider_is_local_and_conservative(self):
        with temp_test_dir() as d:
            t = JaZhTranslator(
                api_key="",
                provider="hymt2",
                max_workers=8,
                batch_size=6,
                glossary_path=os.path.join(d, "glossary.json"),
                cache_path=os.path.join(d, "cache.json"),
            )

            self.assertEqual(t.provider, "hymt2")
            self.assertEqual(t.api_key, "sk-local")
            self.assertEqual(t.api_url, "http://127.0.0.1:8080/v1/chat/completions")
            self.assertEqual(t.model, "Hy-MT2-1.8B-Q4_K_M")
            self.assertEqual(t.temperature, 0.1)
            self.assertEqual(t.top_p, 0.3)
            self.assertEqual(t.max_workers, 1)
            self.assertEqual(t.batch_size, 1)
            self.assertGreaterEqual(t.API_TIMEOUT, 300)

    def test_hymt2_gpu_runtime_allows_higher_workers_and_batch(self):
        with temp_test_dir() as d:
            t = JaZhTranslator(
                api_key="",
                provider="hymt2",
                hymt2_runtime_mode="gpu",
                max_workers=8,
                batch_size=8,
                max_batch_length=2000,
                max_text_size_for_batch=500,
                glossary_path=os.path.join(d, "glossary.json"),
                cache_path=os.path.join(d, "cache.json"),
            )

            self.assertEqual(t.hymt2_runtime_mode, "gpu")
            self.assertEqual(t.max_workers, 6)
            self.assertEqual(t.batch_size, 8)
            self.assertEqual(t.max_batch_length, 1000)
            self.assertEqual(t.max_text_size_for_batch, 250)
            self.assertGreaterEqual(t.API_TIMEOUT, 300)

    def test_hymt2_official_generation_mode_applies_sampling_params(self):
        with temp_test_dir() as d:
            t = JaZhTranslator(
                api_key="",
                provider="hymt2",
                hymt2_generation_mode="official",
                glossary_path=os.path.join(d, "glossary.json"),
                cache_path=os.path.join(d, "cache.json"),
            )

            self.assertEqual(t.temperature, 0.7)
            self.assertEqual(t.top_p, 0.6)
            self.assertEqual(t.top_k, 20)
            self.assertEqual(t.repetition_penalty, 1.05)
            self.assertEqual(t.max_tokens, 4096)
            payload = {}
            t._apply_provider_payload_options(payload)
            self.assertEqual(payload.get("top_k"), 20)
            self.assertEqual(payload.get("repetition_penalty"), 1.05)
            self.assertEqual(payload.get("repeat_penalty"), 1.05)
            self.assertEqual(payload.get("max_tokens"), 4096)

    def test_hymt2_official_prompt_uses_short_user_template(self):
        with temp_test_dir() as d:
            t = JaZhTranslator(
                api_key="",
                provider="hymt2",
                hymt2_prompt_mode="official",
                glossary_path=os.path.join(d, "glossary.json"),
                cache_path=os.path.join(d, "cache.json"),
            )
            prompt = t._build_hymt2_official_user_prompt(
                "今天天気がいい。",
                selected_entries=[{"original": "飛衛", "translation": "飞卫"}],
            )
            self.assertIn("飛衛 翻译成 飞卫", prompt)
            self.assertIn("将以下日语文本翻译为简体中文", prompt)
            self.assertIn("只需要输出翻译后的结果，不要额外解释", prompt)
            self.assertIn("和歌及古典诗歌保留规则", prompt)
            self.assertNotIn("信、雅、达", prompt)
            preview = t.build_prompt_preview()
            self.assertIn("System Prompt：不使用", preview)

    def test_prompt_preview_requires_simplified_chinese(self):
        t = DummyTranslator()
        preview = t.build_prompt_preview()
        self.assertIn("必须输出简体中文", preview)
        self.assertIn("不要输出繁体字", preview)

    def test_provider_registry_drives_translator_defaults(self):
        self.assertEqual(provider_default_url("longcat"), "https://api.longcat.chat/openai/v1/chat/completions")
        self.assertEqual(provider_default_model("longcat"), "LongCat-2.0")
        self.assertEqual(
            normalize_api_url("https://example.com/v1"),
            "https://example.com/v1/chat/completions",
        )
        self.assertEqual(
            JaZhTranslator._get_provider_default_url("longcat"),
            provider_default_url("longcat"),
        )
        self.assertEqual(provider_default_url("hymt2"), "http://127.0.0.1:8080/v1/chat/completions")
        self.assertEqual(provider_default_model("hymt2"), "Hy-MT2-1.8B-Q4_K_M")

    def test_quality_rule_detects_suspicious_translation_pairs(self):
        self.assertTrue(is_suspicious_translation_pair("長い原文です。" * 3, "x"))
        self.assertTrue(is_suspicious_translation_pair("原文", "哈哈哈哈哈哈哈哈"))
        self.assertFalse(is_suspicious_translation_pair("彼女は笑った。", "她笑了。"))

    def test_discard_cache_writes_and_clear_texts(self):
        t = DummyTranslator()
        t._call_deepseek = lambda text, max_retries=3, text_separator=None, prev_text=None, next_text=None: f"ZH:{text}"  # type: ignore

        self.assertEqual(t.translate("A"), "ZH:A")
        self.assertIn(t._cache_key("A"), t.cache)

        removed = t.clear_cache_for_texts(["A", "A"])
        self.assertEqual(removed, 1)
        self.assertNotIn(t._cache_key("A"), t.cache)

        t.discard_cache_writes()
        self.assertEqual(t.translate("B"), "ZH:B")
        self.assertNotIn(t._cache_key("B"), t.cache)

    def test_proofread_detects_japanese_residue(self):
        t = DummyTranslator()
        issues = t._find_proofread_issues("彼女は笑った。", "她は笑った。")
        self.assertTrue(any("日文" in issue for issue in issues))

    def test_reading_puzzle_kana_runs_do_not_block_completion(self):
        samples = [
            (
                "小、日、死、轩、园、之、信、煮，这几个字之间本无任何关联。"
                "可若是只取每个字的首音连起来，便是コ、ニ、シ、ノ、ソ、ノ、シ、ニ。"
                "换成横排书写后，我试着从左往右读，就成了ニ、シ、ノ、ソ、ノ、シ、ニ、コ，"
                "一个名字赫然浮现了出来。"
            ),
            (
                "这串字符从左往右读的话，就是ク、ハ、ク、タ、ノ、ミ、マ、ス。"
                "把前后所有内容连起来，就是ニシノソノシニコクハクタノミマス。"
                "如此一来，便组成了一句表意完整的话。"
            ),
            (
                "这是一张秘密的五十音对照表哦。只要把暗号中的假名对照这张表，"
                "再读出时钟所指示的时间位置往后的那个假名就行了。比如说，"
                "'あ'对应的时钟指向七点的位置，所以实际上要读的是五十音图中往后数第七个假名'く'。"
                "'タ'的话，对应四点的位置，所以就是'や'，最后再接上'い'。"
            ),
            (
                "这是一张秘密的五十音对照表哦。只要把密码中的假名对照这张表，"
                "读出时钟所指时间往后推移的那个假名就行了。比如说，"
                "'あ'对应的是七时的位置，所以实际上要读的是五十音图中往后数第七个的'く'。"
                "'た'的话，对应的是四时的位置，所以就是'と'。零时位置上的'き'，就保持'き'不变。"
                "没有设置时钟的，是や行的'い'和'え'，再加上わ行的'う'。"
            ),
            (
                "这是一张秘密的五十音对照表。只要将暗号中的假名对照这张表，"
                "读出时钟所指时间往后推移的那个假名就行了。比如说，"
                "'あ'对应的是七时的位置，所以实际上就是五十音图中往后数第七个的'く'。"
                "'た'对应的是四时的位置，所以就是'と'。零时位置上的'き'，就保持'き'不变。"
                "没有设置时钟的，是や行的'い'和'え'，以及わ行的'う'。"
                "因为这些与あ行重复，所以就省略了。"
            ),
        ]
        for text in samples:
            with self.subTest(text=text):
                self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(text))
                self.assertFalse(JaZhTranslator._is_incomplete_translation("source", text))
                self.assertEqual(JaZhTranslator.japanese_residue_fragments(text), [])

    def test_reading_puzzle_rule_does_not_allow_ordinary_kana_residue(self):
        text = "她は笑った。"
        self.assertTrue(JaZhTranslator.has_blocking_japanese_residue(text))
        self.assertTrue(JaZhTranslator._is_incomplete_translation("source", text))

    def test_reading_puzzle_rule_does_not_hide_japanese_grammar_residue(self):
        with temp_test_dir() as d:
            tq.configure_data_dir(lambda: Path(d))
            try:
                text = (
                    "没有设置时钟的，是や行的'い'和'え'，"
                    "それからわ行の'う'。"
                )
                self.assertTrue(JaZhTranslator.has_blocking_japanese_residue(text))
                fragments = JaZhTranslator.japanese_residue_fragments(text)
                self.assertTrue(any("それから" in fragment for fragment in fragments))
            finally:
                tq.configure_data_dir(get_data_dir)

    def test_save_time_repairs_known_residue_from_hymt2_cache(self):
        text = "从佐渡平安回来的人被称为“ドサ帰り”，在流浪者中被视为最高荣誉的勋章。"
        repaired = tq.repair_save_time_japanese_residue("", text)
        self.assertIn("从佐渡归来", repaired)
        self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(repaired))

    def test_save_time_repairs_hymt2_common_residue_terms(self):
        samples = [
            ("道路沿线常有像ゴマの蠅那样的不良分子。", "江湖骗子"),
            ("在その尽头，有一个狭长的坐席。", "在那尽头"),
            ("在その深处，有一间狭长的座敷。", "在那深处"),
            ("桑畑くわばたけ里的荣五郎", "桑田里的荣五郎"),
            ("可以说是食いつめ浪人与正在修炼的剑客之间的区别。", "落魄浪人"),
            ("写着“右、北国街道・善光寺みち”。", "善光寺道"),
            ("七ツ时，凌晨四点，两人醒来。", "七时"),
            ("吃了热饭和汤面だけ的简餐后离开。", "只有热饭和汤面的简餐"),
            ("那个被称为醉れど銀次的家伙吧。", "醉鬼银次"),
            ("梅、椿、アシビ开始开花。", "马醉木"),
            ("热门歌曲《恋のバラード》的出色表现以及销售成绩等综合因素。", "热门歌曲《恋之叙事曲》的出色表现"),
            ("今年的《生きて明日なく》非常出色。", "今年的《活着却无明日》非常出色。"),
            ("他们都是毫无用处的ミソッカスの宾客罢了。", "他们都是毫无用处的无足轻重的宾客罢了。"),
            ("三人在咖啡馆“ドガ”二楼相遇了。", "三人在咖啡馆德加二楼相遇了。"),
            ("一旦成为另一个男人的もの，完全成熟的美铃的肉体便有新鲜感。", "一旦成为另一个男人的女人"),
            ("关于柚木ミドリ的事情则保持沉默。", "关于柚木绿的事情则保持沉默。"),
            ("如果由柳泽プロ的社长邀请他，应该也没问题。", "如果由柳泽制作公司的社长邀请他"),
            ("鬼头把装着一万日元纸币的信封塞到マチ子的手里。", "塞到町子的手里"),
            ("点野 しめの 大阪", "点野 大阪"),
            ("熟田津 にぎたづ 愛媛", "熟田津 爱媛"),
            ("九十九 つくも 群馬・和歌山", "九十九 群马、和歌山"),
            ("大豆戸 まめと 東京", "大豆户 东京"),
            ("为了阿清，我でも想回到江户。", "为了阿清，我也想回到江户。"),
            ("为了阿清，我 でも 想回到江户。", "为了阿清，我也 想回到江户。"),
            ("就算有手癖不好控制，でも我还是喜欢阿清啊。", "就算有手癖不好控制，我还是喜欢阿清啊。"),
        ]
        for text, expected in samples:
            with self.subTest(text=text):
                repaired = tq.repair_save_time_japanese_residue("", text)
                self.assertIn(expected, repaired)
                self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(repaired))

    def test_pre_translate_repairs_hymt2_today_failed_samples(self):
        t = DummyTranslator()
        samples = {
            "「性が合わぬとは……？」": "“性情不合是指……？”",
            "伊織は、『昔、飛衛といふ者あり』という兵法書の書き出しを、思い出していた。": "伊织想起了那本兵法书开头写着的《昔日有飞卫其人》。",
            "「腹を切るほうが、よほど楽であり容易でもあろう。しかし、武士の切腹というものは、何ゆえに自害いたさねばならなかったのかと、世の中のさまざまな思惑を招くことになる。勇之介は事を荒立てまいと、手合わせに敗れたふうを装ったのだ」": "“切腹或许要轻松容易得多。可是，武士一旦切腹，世人就会揣测他为何非得自害不可，引来种种议论。勇之介是不想把事情闹大，才装作是在交手中败下阵来的样子。”",
        }
        for src, expected in samples.items():
            with self.subTest(src=src):
                self.assertEqual(t._pre_translate(src), expected)
                self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(expected))

    def test_pre_translate_removes_place_name_furigana_readings(self):
        t = DummyTranslator()
        samples = {
            "点野 しめの 大阪": "点野 大阪",
            "熟田津 にぎたづ 愛媛": "熟田津 爱媛",
            "九十九 つくも 群馬・和歌山": "九十九 群马、和歌山",
            "大豆戸 まめと 東京": "大豆户 东京",
        }
        for src, expected in samples.items():
            with self.subTest(src=src):
                result = t._pre_translate(src)
                self.assertEqual(result, expected)
                self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(result))

    def test_postprocess_strips_leaked_context_blocks(self):
        text = "“去哪里呢？”【前文上下文（仅供参考，帮助理解当前文本的语境，无需翻译）】女子对旅人说了话。"
        repaired = tq.repair_save_time_japanese_residue("", text)
        self.assertEqual(repaired, "“去哪里呢？”")

    def test_residue_classifier_splits_risk_levels(self):
        with temp_test_dir() as d:
            tq.configure_data_dir(lambda: Path(d))
            try:
                cases = [
                    ("彼女は笑った。そして走った。", "high", True),
                    ("她还是说でも要去。", "medium", True),
                    ("今年的《生きて明日なく》非常出色，她拥有很多粉丝。", "low", True),
                    ("这句话里有一处小さ假名。", "weak", False),
                    ("她笑了。", "none", False),
                ]
                for text, risk, blocking in cases:
                    with self.subTest(text=text):
                        result = tq.classify_japanese_residue(text)
                        self.assertEqual(result["risk"], risk)
                        self.assertEqual(result["blocking"], blocking)
            finally:
                tq.configure_data_dir(get_data_dir)

    def test_waka_explanation_keeps_quoted_japanese_terms(self):
        samples = [
            "这首和歌采用二句切，第四句的‘ふる’是‘世に経る’与‘长雨が降る’的双关，"
            "结句的‘ながめ’不仅是‘眺め’与‘长雨’，还兼有‘詠め’之意。",
            "第二句的‘こそ’和‘なけれ’，以及结句的‘ぞ’和‘なる’这两处运用了系结。",
        ]

        for text in samples:
            with self.subTest(text=text):
                result = tq.classify_japanese_residue(text)
                self.assertEqual(result["risk"], "none")
                self.assertFalse(result["blocking"])

    def test_bilingual_waka_original_does_not_count_as_residue(self):
        text = (
            "原歌：奥山に 紅葉踏みわけ 鳴く鹿の 声きく時ぞ 秋は悲しき\n"
            "译意：深山踏红叶，鹿鸣声凄切，闻之秋悲凉。"
        )

        result = tq.classify_japanese_residue(text)

        self.assertEqual(result["risk"], "none")
        self.assertFalse(result["blocking"])

    def test_unexplained_curly_quoted_japanese_still_blocks(self):
        result = tq.classify_japanese_residue("她说‘明日は学校へ行きます’，然后离开。")

        self.assertNotEqual(result["risk"], "none")
        self.assertTrue(result["blocking"])

    def test_save_time_repairs_inline_furigana_in_long_sentence(self):
        text = "后来我们经过熟田津 にぎたづ 爱媛一带，又在旅途中听老人说起那座港口的旧名。"
        repaired = tq.repair_save_time_japanese_residue("", text)
        self.assertIn("熟田津 爱媛", repaired)
        self.assertNotIn("にぎたづ", repaired)
        self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(repaired))

    def test_save_time_repairs_japanese_san_suffix(self):
        text = "为什么把凶手的名字告诉了阿景さん，说是弁藏呢？阿鶴さん也离开了。"
        repaired = tq.repair_save_time_japanese_residue("", text)
        self.assertEqual(repaired, "为什么把凶手的名字告诉了阿景，说是弁藏呢？阿鹤也离开了。")
        self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(repaired))

    def test_allowlisted_reading_fragment_inside_explanation_does_not_block(self):
        with temp_test_dir() as d:
            path = Path(d) / "japanese_residue_allowlist.json"
            path.write_text(
                json.dumps(
                    {
                        "quoted": ["べん", "べんぞう", "ざう", "おじご"],
                        "exact": [],
                        "quoted_regex": [],
                        "regex": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            tq.configure_data_dir(lambda: Path(d))
            samples = [
                "弥一郎写的“べん”和阿里说的“弁蔵”是同一个字。べんぞう是个人的名字，应该写作弁藏。",
                "国定忠治称呼年长十七岁的荣五郎为“おじご”，一眼就能看出关系不一般。",
            ]
            for text in samples:
                with self.subTest(text=text):
                    self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(text))
        tq.configure_data_dir(get_data_dir)

    def test_allowlisted_angle_quoted_fragment_matches_other_quote_styles(self):
        with temp_test_dir() as d:
            path = Path(d) / "japanese_residue_allowlist.json"
            path.write_text(
                json.dumps(
                    {
                        "quoted": ["〈ちゆりつぷ〉", "〈すりせん〉"],
                        "exact": [],
                        "quoted_regex": [],
                        "regex": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            tq.configure_data_dir(lambda: Path(d))
            samples = [
                "纸上歪歪扭扭地排列着“ちゆりつぷ”、“すりせん”之类的文字。",
                "纸上歪歪扭扭地排列着〈ちゆりつぷ〉、〈すりせん〉之类的文字。",
            ]
            for text in samples:
                with self.subTest(text=text):
                    self.assertFalse(JaZhTranslator.has_blocking_japanese_residue(text))
        tq.configure_data_dir(get_data_dir)

    def test_pre_translate_strips_japanese_quotes(self):
        t = DummyTranslator()
        result = t._pre_translate("「はい」")
        self.assertEqual(result, "是的")

    def test_pre_translate_short_poetic_title(self):
        t = DummyTranslator()
        result = t._pre_translate("旅ゆけば")
        self.assertEqual(result, "旅行之中")
        self.assertFalse(JaZhTranslator._is_incomplete_translation("旅ゆけば", result))

    def test_short_quoted_text_same_as_source_is_not_incomplete(self):
        self.assertFalse(JaZhTranslator._is_incomplete_translation("「猿とな」", "「猿とな」"))
        self.assertFalse(JaZhTranslator.has_blocking_japanese_residue("「猿とな」"))

    def test_short_unquoted_japanese_same_as_source_is_incomplete(self):
        src = "\u9003\u3052\u308b"
        self.assertTrue(JaZhTranslator._is_incomplete_translation(src, src))

    def test_long_text_same_as_source_with_kana_is_still_incomplete(self):
        long_text = "彼女は笑った。そして走った。そして泣いた。"
        self.assertTrue(JaZhTranslator._is_incomplete_translation(long_text, long_text))
        self.assertTrue(JaZhTranslator.has_blocking_japanese_residue(long_text))

    def test_proofread_detects_glossary_mismatch(self):
        t = DummyTranslator()
        t.glossary = {
            "Person": [{"original": "アリス", "translation": "爱丽丝"}],
            "Location": [],
            "Org": [],
            "Item": [],
            "Skill": [],
            "Creature": [],
        }
        issues = t._find_proofread_issues("アリスは王都へ行った。", "阿丽丝去了王都。")
        self.assertTrue(any("アリス -> 爱丽丝" in issue for issue in issues))

    def test_proofread_ignores_punctuation_only_glossary_terms(self):
        t = DummyTranslator()
        t.glossary = {
            "Person": [],
            "Location": [],
            "Org": [],
            "Item": [
                {"original": "「", "translation": "「"},
                {"original": "」", "translation": "」"},
            ],
            "Skill": [],
            "Creature": [],
        }
        issues = t._find_proofread_issues("「待ってくれ。」", "等等。")
        self.assertEqual(issues, [])

    def test_proofread_repairs_only_suspicious_translation(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.max_workers = 1
        t.batch_size = 2
        t.max_batch_length = 100
        t.max_text_size_for_batch = 100
        t._call_deepseek_batch_json = lambda batch, max_retries=2, prev_text=None, next_text=None: BatchJsonResult(
            translations=["她は笑った。", "她笑了。"],
            new_terms=[],
            missing_indices=[],
            finish_reason="stop",
        )
        calls = {"n": 0}

        def fake_proofread(src, draft, issues):
            calls["n"] += 1
            return "她笑了。"

        t._proofread_translation = fake_proofread  # type: ignore
        details = []
        res = t.translate_batch(["彼女は笑った。", "彼女は笑った。二"], batch_size=2, proofread_callback=details.append)
        self.assertEqual(res["彼女は笑った。"], "她笑了。")
        self.assertEqual(res["彼女は笑った。二"], "她笑了。")
        self.assertEqual(calls["n"], 1)
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["original"], "彼女は笑った。")
        self.assertEqual(details[0]["draft"], "她は笑った。")
        self.assertEqual(details[0]["revised"], "她笑了。")
        self.assertTrue(details[0]["japanese_residue"])


    def test_batch_proofread_repairs_multiple_suspicious_translations(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.max_workers = 1
        t.batch_size = 2
        t.max_batch_length = 100
        t.max_text_size_for_batch = 100
        srcs = [
            "\u5f7c\u5973\u306f\u7b11\u3063\u305f\u3002",
            "\u5f7c\u5973\u304c\u9814\u3044\u305f\u3002",
        ]
        drafts = [
            "\u5979\u306f\u7b11\u4e86\u3002",
            "\u5979\u304c\u70b9\u5934\u4e86\u3002",
        ]
        t._call_deepseek_batch_json = lambda batch, max_retries=2, prev_text=None, next_text=None, item_contexts=None: BatchJsonResult(
            translations=list(drafts),
            new_terms=[],
            missing_indices=[],
            finish_reason="stop",
        )
        batch_calls = []

        def fake_batch_proofread(items):
            batch_calls.append(items)
            return {
                items[0]["idx"]: "\u5979\u7b11\u4e86\u3002",
                items[1]["idx"]: "\u5979\u70b9\u4e86\u70b9\u5934\u3002",
            }

        t._proofread_translations_batch = fake_batch_proofread  # type: ignore
        t._proofread_translation = mock.Mock(side_effect=AssertionError("single proofread should not run"))

        details = []
        res = t.translate_batch(srcs, batch_size=2, proofread_callback=details.append)

        self.assertEqual(len(batch_calls), 1)
        self.assertEqual(len(batch_calls[0]), 2)
        self.assertEqual(res[srcs[0]], "\u5979\u7b11\u4e86\u3002")
        self.assertEqual(res[srcs[1]], "\u5979\u70b9\u4e86\u70b9\u5934\u3002")
        self.assertEqual(len(details), 2)
        self.assertEqual(t._proofread_translation.call_count, 0)

    def test_dynamic_limiter_reduces_workers_and_batch_size(self):
        t = DummyTranslator()
        t.max_workers = 10
        t.batch_size = 8

        t._record_dynamic_limit_event("HTTP 429", kind="rate")

        self.assertLess(t._current_dynamic_workers(), 10)
        self.assertLess(t._current_dynamic_batch_size(), 8)
        self.assertEqual(t.stats["rate_limit_events"], 1)
        self.assertEqual(t.stats["dynamic_limit_workers"], t._current_dynamic_workers())
        self.assertEqual(t.stats["dynamic_limit_batch_size"], t._current_dynamic_batch_size())

    def test_repeated_japanese_residue_across_different_sentences_skips_repeated_proofread(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.max_workers = 1
        t.batch_size = 3
        t.max_batch_length = 200
        t.max_text_size_for_batch = 100
        srcs = [
            "\u5f7c\u5973\u306f\u7b11\u3063\u305f\u3002",
            "\u5f7c\u5973\u306f\u9814\u3044\u305f\u3002",
            "\u5f7c\u5973\u306f\u8d70\u3063\u305f\u3002",
        ]
        drafts = [
            "\u5979\u4e0e\u304a\u304d\u306c\u8bf4\u8bdd\u3002",
            "\u5979\u89c1\u5230\u304a\u304d\u306c\u3002",
            "\u5979\u8ffd\u4e0a\u304a\u304d\u306c\u3002",
        ]
        t._call_deepseek_batch_json = lambda batch, max_retries=2, prev_text=None, next_text=None, item_contexts=None: BatchJsonResult(
            translations=list(drafts),
            new_terms=[],
            missing_indices=[],
            finish_reason="stop",
        )
        proofread_calls = []
        retranslate_calls = []
        residue_guidance_calls = []

        def fake_proofread(src, draft, issues, **kwargs):
            proofread_calls.append((src, draft, list(issues)))
            return "\u5979\u7b11\u4e86\u3002"

        def fake_retranslate(src, prev_text=None, next_text=None, residue_guidance=""):
            retranslate_calls.append(src)
            residue_guidance_calls.append(residue_guidance)
            return "\u91cd\u8bd1\u5b8c\u6210\u3002"

        t._proofread_translation = fake_proofread  # type: ignore
        t._translate_chunk = fake_retranslate  # type: ignore

        res = t.translate_batch(srcs, batch_size=3)

        self.assertEqual(len(proofread_calls), 1)
        self.assertEqual(len(retranslate_calls), 2)
        self.assertEqual(len(residue_guidance_calls), 2)
        self.assertTrue(all("\u6b8b\u7559\u7247\u6bb5" in guidance for guidance in residue_guidance_calls))
        self.assertTrue(all("\u5979\u7b11\u4e86\u3002" in guidance for guidance in residue_guidance_calls))
        self.assertEqual(res[srcs[0]], "\u5979\u7b11\u4e86\u3002")
        self.assertEqual(res[srcs[1]], "\u91cd\u8bd1\u5b8c\u6210\u3002")
        self.assertEqual(res[srcs[2]], "\u91cd\u8bd1\u5b8c\u6210\u3002")

    def test_proofread_falls_back_to_single_retranslate_when_japanese_remains(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.max_workers = 1
        t.batch_size = 2
        t.max_batch_length = 100
        t.max_text_size_for_batch = 100
        t._call_deepseek_batch_json = lambda batch, max_retries=2, prev_text=None, next_text=None: BatchJsonResult(
            translations=["彼女は笑った。", "她点头。"],
            new_terms=[],
            missing_indices=[],
            finish_reason="stop",
        )
        t._proofread_translation = lambda src, draft, issues: draft  # type: ignore
        t._translate_chunk = lambda src: "她笑了。"  # type: ignore
        details = []

        res = t.translate_batch(["彼女は笑った。", "彼女は頷いた。"], batch_size=2, proofread_callback=details.append)

        self.assertEqual(res["彼女は笑った。"], "她笑了。")
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["draft"], "彼女は笑った。")
        self.assertEqual(details[0]["revised"], "她笑了。")
        # 校对后仍残留日文时必须触发定向重译，并在 issues 里留痕。
        # 具体文案随收敛重译实现调整（"单条重译" -> "定向重译 N 轮"），
        # 这里断言的是行为而非措辞。
        self.assertTrue(
            any("重译" in issue for issue in details[0]["issues"]),
            details[0]["issues"],
        )

    def test_proofread_strips_model_explanation_note(self):
        raw = "治疗出了bug。\n（说明：根据术语表修正了专有名词，但原文未出现该词；调整了标点。）"
        cleaned = DummyTranslator._strip_proofread_explanations(raw, fallback="处理出了bug。")
        self.assertEqual(cleaned, "治疗出了bug。")

    def test_proofread_explanation_only_falls_back_to_draft(self):
        raw = "（说明：根据术语表修正了专有名词，但原文未出现该词。）"
        cleaned = DummyTranslator._strip_proofread_explanations(raw, fallback="处理出了bug。")
        self.assertEqual(cleaned, "处理出了bug。")

    def test_proofread_prompt_includes_context_window(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.session = mock.Mock()
        resp = mock.Mock()
        resp.status_code = 200
        resp.raise_for_status = mock.Mock()
        resp.json.return_value = {
            "choices": [{"message": {"content": "她笑了。"}}],
            "usage": {"total_tokens": 10},
        }
        t.session.post.return_value = resp

        revised = t._proofread_translation(
            "彼女は笑った。",
            "她笑了。",
            ["译文中疑似残留日文假名"],
            prev_text="前文：彼女は安心した。",
            next_text="后文：彼は頷いた。",
        )

        self.assertEqual(revised, "她笑了。")
        payload = t.session.post.call_args.kwargs["json"]
        user_prompt = payload["messages"][1]["content"]
        self.assertIn("前文上下文", user_prompt)
        self.assertIn("前文：彼女は安心した。", user_prompt)
        self.assertIn("后文上下文", user_prompt)
        self.assertIn("后文：彼は頷いた。", user_prompt)

    def test_single_proofread_uses_independent_longcat_route(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.provider = "deepseek"
        t.api_key = "main-deepseek-key"
        t.api_url = "https://api.deepseek.com/chat/completions"
        t.model = "deepseek-chat"
        t.proofread_provider = "longcat"
        t.proofread_api_key = "proofread-longcat-key"
        t._proofread_api_url = "https://api.longcat.chat/openai/v1/chat/completions"
        t.proofread_model = "LongCat-2.0"
        t.session = mock.Mock()
        response = mock.Mock(status_code=200, headers={})
        response.raise_for_status = mock.Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": "她笑了。"}}],
            "usage": {"total_tokens": 8},
        }
        t.session.post.return_value = response

        revised = t._proofread_translation(
            "彼女は笑った。",
            "她笑了。",
            ["需要检查语气"],
        )

        self.assertEqual(revised, "她笑了。")
        call = t.session.post.call_args
        self.assertEqual(call.args[0], t._proofread_api_url)
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer proofread-longcat-key")
        self.assertEqual(call.kwargs["json"]["model"], "LongCat-2.0")
        self.assertEqual(call.kwargs["json"].get("thinking"), {"type": "disabled"})

    def test_batch_proofread_uses_independent_deepseek_route(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.provider = "longcat"
        t.api_key = "main-longcat-key"
        t.api_url = "https://api.longcat.chat/openai/v1/chat/completions"
        t.model = "LongCat-2.0"
        t.proofread_provider = "deepseek"
        t.proofread_api_key = "proofread-deepseek-key"
        t._proofread_api_url = "https://api.deepseek.com/chat/completions"
        t.proofread_model = "deepseek-chat"
        t.session = mock.Mock()
        response = mock.Mock(status_code=200, headers={})
        response.raise_for_status = mock.Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": '{"items":[{"idx":0,"revised":"她笑了。"}]}'}}],
            "usage": {"total_tokens": 12},
        }
        t.session.post.return_value = response

        revised = t._proofread_translations_batch([
            {"idx": 0, "src": "彼女は笑った。", "draft": "她笑了。", "issues": ["需要检查语气"]}
        ])

        self.assertEqual(revised, {0: "她笑了。"})
        call = t.session.post.call_args
        self.assertEqual(call.args[0], t._proofread_api_url)
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer proofread-deepseek-key")
        self.assertEqual(call.kwargs["json"]["model"], "deepseek-chat")
        self.assertEqual(call.kwargs["json"].get("response_format"), {"type": "json_object"})

    def test_hymt2_translation_can_use_online_proofread_route(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.provider = "hymt2"
        t.api_key = "sk-local"
        t.api_url = "http://127.0.0.1:8080/v1/chat/completions"
        t.model = "Hy-MT2-1.8B-Q4_K_M"
        t.proofread_provider = "deepseek"
        t.proofread_api_key = "online-proofread-key"
        t._proofread_api_url = "https://api.deepseek.com/chat/completions"
        t.proofread_model = "deepseek-chat"
        t.session = mock.Mock()
        response = mock.Mock(status_code=200, headers={})
        response.raise_for_status = mock.Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": "她点了点头。"}}],
        }
        t.session.post.return_value = response

        revised = t._proofread_translation(
            "彼女は頷いた。",
            "她点了点头。",
            ["检查表达"],
        )

        self.assertEqual(revised, "她点了点头。")
        call = t.session.post.call_args
        self.assertEqual(call.args[0], t._proofread_api_url)
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer online-proofread-key")
        self.assertEqual(call.kwargs["json"]["model"], "deepseek-chat")

    def test_proofread_429_retries_with_response_headers(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.proofread_provider = "deepseek"
        t.proofread_api_key = "proofread-key"
        t._proofread_api_url = "https://api.deepseek.com/chat/completions"
        t.proofread_model = "deepseek-chat"
        t.session = mock.Mock()
        limited = mock.Mock(status_code=429, headers={"Retry-After": "9"}, text="rate limited")
        success = mock.Mock(status_code=200, headers={}, text="ok")
        success.raise_for_status = mock.Mock()
        success.json.return_value = {"choices": [{"message": {"content": "她笑了。"}}]}
        t.session.post.side_effect = [limited, success]
        t._record_dynamic_limit_event = mock.Mock()
        t._wait_http_retry = mock.Mock(return_value=9.0)

        revised = t._proofread_translation("彼女は笑った。", "她笑了。", ["检查语气"])

        self.assertEqual(revised, "她笑了。")
        self.assertEqual(t.session.post.call_count, 2)
        t._wait_http_retry.assert_called_once_with(
            0,
            context="译后校对",
            response=limited,
        )

    def test_proofread_timeout_retries_then_succeeds(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.session = mock.Mock()
        success = mock.Mock(status_code=200, headers={}, text="ok")
        success.raise_for_status = mock.Mock()
        success.json.return_value = {"choices": [{"message": {"content": "她笑了。"}}]}
        t.session.post.side_effect = [requests.exceptions.Timeout("slow"), success]
        t._record_dynamic_limit_event = mock.Mock()
        t._wait_http_retry = mock.Mock(return_value=2.0)

        revised = t._proofread_translation("彼女は笑った。", "她笑了。", ["检查语气"])

        self.assertEqual(revised, "她笑了。")
        self.assertEqual(t.session.post.call_count, 2)
        t._wait_http_retry.assert_called_once_with(0, context="译后校对")

    def test_proofread_auth_failure_stops_without_retry(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.proofread_provider = "deepseek"
        t.proofread_api_key = "invalid-key"
        t._proofread_api_url = "https://api.deepseek.com/chat/completions"
        t.proofread_model = "deepseek-chat"
        t.session = mock.Mock()
        denied = mock.Mock(status_code=401, headers={}, text="unauthorized")
        denied.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "401 Unauthorized",
            response=denied,
        )
        t.session.post.return_value = denied

        revised = t._proofread_translation("彼女は笑った。", "她笑了。", ["检查语气"])

        self.assertIsNone(revised)
        self.assertTrue(t._proofread_auth_failed)
        self.assertEqual(t.session.post.call_count, 1)

    def test_proofread_security_rejection_keeps_draft_without_retry(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.session = mock.Mock()
        rejected = mock.Mock(
            status_code=400,
            headers={},
            text='{"error":{"code":"security_audit_fail"}}',
        )
        rejected.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "400 Bad Request",
            response=rejected,
        )
        t.session.post.return_value = rejected

        revised = t._proofread_translation("彼女は笑った。", "她笑了。", ["检查语气"])

        self.assertEqual(revised, "她笑了。")
        self.assertEqual(t.session.post.call_count, 1)

    def test_fast_fail_502_not_swallowed(self):
        t = DummyTranslator()
        t.cancel_event = threading.Event()
        t.api_key = "x"
        t.api_url = "http://example.com/v1/chat/completions"
        t.model = "m"
        t.temperature = 0.1
        t.top_p = None
        t.frequency_penalty = None
        t.extract_glossary = False
        t.session = mock.Mock()
        resp = mock.Mock()
        resp.status_code = 502
        resp.raise_for_status = mock.Mock()
        t.session.post.return_value = resp
        t._record_dynamic_limit_event = mock.Mock()
        t._wait_http_retry = mock.Mock(return_value=0.0)

        with self.assertRaises(FastFailError):
            t._call_deepseek("abc")
        self.assertEqual(t.session.post.call_count, 4)

    def test_gemini_payload_does_not_include_thinking(self):
        t = DummyTranslator()
        t.provider = "gemini"
        t.enable_thinking = False
        payload = {}
        t._apply_provider_payload_options(payload)
        self.assertNotIn("thinking", payload)

    def test_deepseek_payload_can_disable_thinking(self):
        t = DummyTranslator()
        t.provider = "deepseek"
        t.enable_thinking = False
        payload = {}
        t._apply_provider_payload_options(payload)
        self.assertEqual(payload.get("thinking"), {"type": "disabled"})

    def test_replace_glossary_thread_safe(self):
        t = DummyTranslator()
        with temp_test_dir() as d:
            t.glossary_path = os.path.join(d, "glossary.json")
            t.replace_glossary({"A": "甲"})
            self.assertIn("Item", t.glossary)
            self.assertEqual(t.glossary["Item"][0]["original"], "A")
            self.assertEqual(t.glossary["Item"][0]["translation"], "甲")

    def test_normalize_glossary_payload_flat_and_object(self):
        payload = {
            "勇者": "Hero",
            "王都": {"dst": "Royal Capital", "info": "地名", "source": "manual"},
        }
        normalized, stats = JaZhTranslator.normalize_glossary_payload(payload)
        self.assertEqual(stats["accepted"], 2)
        self.assertEqual(stats["conflicts"], 0)
        self.assertEqual(len(normalized["Item"]), 2)
        self.assertEqual(normalized["Item"][1]["source"], "manual")

    def test_normalize_glossary_payload_categorized_and_conflict_keep_old(self):
        payload = {
            "Person": [
                {"original": "アリス", "translation": "爱丽丝", "source": "auto"},
                {"original": "アリス", "translation": "艾莉丝"},
            ],
            "Location": [{"src": "王都", "dst": "王都"}],
        }
        normalized, stats = JaZhTranslator.normalize_glossary_payload(payload)
        self.assertEqual(stats["accepted"], 2)
        self.assertEqual(stats["conflicts"], 1)
        self.assertEqual(stats["skipped"], 1)
        self.assertEqual(normalized["Person"][0]["translation"], "爱丽丝")
        self.assertEqual(normalized["Person"][0]["source"], "auto")

    def test_atomic_write_json(self):
        with temp_test_dir() as d:
            path = os.path.join(d, "glossary.json")
            JaZhTranslator._atomic_write_json(path, {"Item": [{"original": "A", "translation": "甲"}]})
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertIn("Item", data)
            self.assertEqual(data["Item"][0]["original"], "A")

    def test_select_glossary_entries_filters_by_context(self):
        t = DummyTranslator()
        t.enable_glossary = True
        t.glossary_categories = ["Person", "Location", "Org", "Item", "Skill", "Creature"]
        t.glossary = {
            "Person": [{"original": "アリス", "translation": "爱丽丝"}],
            "Location": [{"original": "王都", "translation": "王都"}],
            "Org": [],
            "Item": [],
            "Skill": [],
            "Creature": [],
        }
        selected = t._select_glossary_entries("アリスは王都へ行く")
        self.assertEqual(len(selected), 2)
        self.assertEqual(selected[0]["original"], "アリス")
        self.assertEqual(selected[1]["original"], "王都")

    def test_select_glossary_entries_respects_max_terms(self):
        t = DummyTranslator()
        t.enable_glossary = True
        t.glossary_categories = ["Person", "Location", "Org", "Item", "Skill", "Creature"]
        t.glossary = {
            "Person": [
                {"original": "A", "translation": "甲"},
                {"original": "B", "translation": "乙"},
                {"original": "C", "translation": "丙"},
            ],
            "Location": [],
            "Org": [],
            "Item": [],
            "Skill": [],
            "Creature": [],
        }
        selected = t._select_glossary_entries("A B C", max_terms=2)
        self.assertEqual(len(selected), 2)

    def test_select_glossary_entries_does_not_match_katakana_substring(self):
        t = DummyTranslator()
        t.glossary = {
            "Person": [],
            "Location": [],
            "Org": [],
            "Item": [
                {"original": "\u30b0\u30e9\u30b9", "translation": "\u676f\u5b50"},
                {"original": "\u30b5\u30f3\u30b0\u30e9\u30b9", "translation": "\u58a8\u955c"},
            ],
            "Skill": [],
            "Creature": [],
        }
        t._glossary_index = rebuild_glossary_index(t.glossary, t.glossary_categories)

        selected = t._select_glossary_entries("\u5f7c\u306f\u30b5\u30f3\u30b0\u30e9\u30b9\u3092\u304b\u3051\u305f\u3002")

        self.assertEqual([item["original"] for item in selected], ["\u30b5\u30f3\u30b0\u30e9\u30b9"])

    def test_select_glossary_entries_prefers_longer_overlapping_term(self):
        t = DummyTranslator()
        t.glossary = {
            "Person": [],
            "Location": [
                {"original": "\u6771\u4eac", "translation": "\u4e1c\u4eac"},
                {"original": "\u6771\u4eac\u90fd", "translation": "\u4e1c\u4eac\u90fd"},
            ],
            "Org": [],
            "Item": [],
            "Skill": [],
            "Creature": [],
        }
        t._glossary_index = rebuild_glossary_index(t.glossary, t.glossary_categories)

        selected = t._select_glossary_entries("\u6771\u4eac\u90fd\u3078\u884c\u304f", max_terms=1)

        self.assertEqual(selected[0]["original"], "\u6771\u4eac\u90fd")

    def test_proofread_rejects_new_glossary_translation_without_valid_source_match(self):
        t = DummyTranslator()
        t.enable_proofread = True
        t.glossary = {
            "Person": [],
            "Location": [],
            "Org": [],
            "Item": [{"original": "\u30b0\u30e9\u30b9", "translation": "\u676f\u5b50"}],
            "Skill": [],
            "Creature": [],
        }
        t._glossary_index = rebuild_glossary_index(t.glossary, t.glossary_categories)
        resp = mock.Mock()
        resp.status_code = 200
        resp.raise_for_status = mock.Mock()
        resp.json.return_value = {
            "choices": [{"message": {"content": "\u4ed6\u6234\u4e0a\u4e86\u676f\u5b50\u3002"}}],
            "usage": {"total_tokens": 10},
        }
        t.session = mock.Mock()
        t.session.post.return_value = resp

        revised = t._proofread_translation(
            "\u5f7c\u306f\u30b5\u30f3\u30b0\u30e9\u30b9\u3092\u304b\u3051\u305f\u3002",
            "\u4ed6\u6234\u4e0a\u4e86\u58a8\u955c\u3002",
            ["\u672f\u8bed\u672a\u6309\u672f\u8bed\u8868\u7ffb\u8bd1: dummy"],
        )

        self.assertEqual(revised, "\u4ed6\u6234\u4e0a\u4e86\u58a8\u955c\u3002")
        self.assertEqual(t.stats["proofread_rejected"], 1)

    def test_proofread_treats_short_katakana_item_as_reference_only(self):
        t = DummyTranslator()
        t.glossary = {
            "Person": [],
            "Location": [],
            "Org": [],
            "Item": [{"original": "\u30b0\u30e9\u30b9", "translation": "\u676f\u5b50"}],
            "Skill": [],
            "Creature": [],
        }
        t._glossary_index = rebuild_glossary_index(t.glossary, t.glossary_categories)

        issues = t._find_proofread_issues("\u5f7c\u306f\u30b0\u30e9\u30b9\u3092\u7f6e\u3044\u305f\u3002", "\u4ed6\u653e\u4e0b\u4e86\u73bb\u7483\u676f\u3002")

        self.assertEqual(issues, [])

    def test_proofread_can_force_short_item_with_explicit_marker(self):
        t = DummyTranslator()
        t.glossary = {
            "Person": [],
            "Location": [],
            "Org": [],
            "Item": [{"original": "\u30b0\u30e9\u30b9", "translation": "\u676f\u5b50", "info": "\u5f3a\u5236"}],
            "Skill": [],
            "Creature": [],
        }
        t._glossary_index = rebuild_glossary_index(t.glossary, t.glossary_categories)

        issues = t._find_proofread_issues("\u5f7c\u306f\u30b0\u30e9\u30b9\u3092\u7f6e\u3044\u305f\u3002", "\u4ed6\u653e\u4e0b\u4e86\u73bb\u7483\u676f\u3002")

        self.assertTrue(any("\u30b0\u30e9\u30b9 -> \u676f\u5b50" in issue for issue in issues))

    def test_invalid_glossary_injection_allows_same_translation_when_source_term_absent(self):
        t = DummyTranslator()
        t.glossary = {
            "Person": [],
            "Location": [],
            "Org": [],
            "Item": [{"original": "\u30b0\u30e9\u30b9", "translation": "\u676f\u5b50"}],
            "Skill": [],
            "Creature": [],
        }
        t._glossary_index = rebuild_glossary_index(t.glossary, t.glossary_categories)

        invalid = t._find_invalid_glossary_injections(
            "\u5f7c\u306f\u30b3\u30c3\u30d7\u3092\u6301\u3063\u305f\u3002",
            "\u4ed6\u62ff\u8d77\u4e86\u6c34\u676f\u3002",
            "\u4ed6\u62ff\u8d77\u4e86\u676f\u5b50\u3002",
        )

        self.assertEqual(invalid, [])

    def test_merge_new_terms_into_glossary_keep_old_and_preserve_source(self):
        t = DummyTranslator()
        t.glossary_categories = ["Person", "Location", "Org", "Item", "Skill", "Creature"]
        t.glossary = {
            "Person": [{"original": "アリス", "translation": "爱丽丝"}],
            "Location": [],
            "Org": [],
            "Item": [],
            "Skill": [],
            "Creature": [],
        }
        with temp_test_dir() as d:
            t.glossary_path = os.path.join(d, "glossary.json")
            added = t._merge_new_terms_into_glossary(
                [
                    {"src": "アリス", "dst": "艾莉丝", "category": "Person", "source": "auto"},
                    {"src": "剣聖", "dst": "剑圣", "category": "Person", "info": "称号", "source": "auto"},
                ]
            )
            self.assertEqual(added, 1)
            self.assertEqual(t.glossary["Person"][0]["translation"], "爱丽丝")
            self.assertEqual(t.glossary["Person"][1]["original"], "剣聖")
            self.assertEqual(t.glossary["Person"][1]["source"], "auto")
            self.assertEqual(t.glossary["Person"][1]["info"], "称号")

    def test_merge_new_terms_into_glossary_upgrades_flat_schema(self):
        t = DummyTranslator()
        t.glossary_categories = ["Person", "Location", "Org", "Item", "Skill", "Creature"]
        t.glossary = {"王都": "王都"}
        with temp_test_dir() as d:
            t.glossary_path = os.path.join(d, "glossary.json")
            added = t._merge_new_terms_into_glossary(
                [{"src": "ギルド", "dst": "公会", "category": "Org", "source": "auto"}]
            )
            self.assertEqual(added, 1)
            self.assertIn("Item", t.glossary)
            self.assertIn("Org", t.glossary)
            self.assertEqual(t.glossary["Item"][0]["original"], "王都")
            self.assertEqual(t.glossary["Org"][0]["original"], "ギルド")


class AppLogicTests(unittest.TestCase):
    def test_is_translatable_prefers_japanese(self):
        self.assertTrue(is_translatable("こんにちは"))
        self.assertTrue(is_translatable("漢字だけ"))
        self.assertFalse(is_translatable("Hello world"))

    def test_book_translation_service_replaces_multi_anchor_text_without_removing_links(self):
        html = '<html><body><p>前文 <a href="a">リンクA</a> 中間 <a href="b">リンクB</a> 後文</p></body></html>'
        docs = list(iter_text_nodes(FakeEpubBook(html)))
        plan = build_book_text_plan(docs, [])

        apply_translations_to_book(
            plan,
            {},
            ["前文ZH", "链接AZH", "中间ZH", "链接BZH", "后文ZH"],
            lambda text: text,
            lambda text: False,
        )

        rendered = str(docs[0][1])
        self.assertIn('href="a"', rendered)
        self.assertIn('href="b"', rendered)
        self.assertIn("链接AZH", rendered)
        self.assertIn("链接BZH", rendered)

    def test_book_translation_service_reuses_body_heading_for_toc_and_inbook_link(self):
        toc_original = "一 よにあふさかの せきはゆるさじ"
        body_original = "一　よにあふさかの　せきはゆるさじ"
        html = f"""
        <html><body>
          <h2>{body_original}</h2>
          <p><a href="chapter.xhtml">{toc_original}</a></p>
        </body></html>
        """
        docs = list(iter_text_nodes(FakeEpubBook(html)))
        plan = build_book_text_plan(docs, [toc_original])
        ordered = [
            "一 世中逢坂关，岂容君通过",
            "一 世上泛滥的坂道绝不容许",
            "一 世上泛滥的坂道绝不容许",
        ]

        apply_translations_to_book(plan, {}, ordered, lambda text: text, lambda text: False)
        toc_map = build_toc_translation_map(plan, {}, ordered, lambda text: text, lambda text: False)

        soup = docs[0][1]
        self.assertEqual(soup.find("h2").get_text(strip=True), "一 世中逢坂关，岂容君通过")
        self.assertEqual(soup.find("a").get_text(strip=True), "一 世中逢坂关，岂容君通过")
        self.assertEqual(toc_map[toc_original], "一 世中逢坂关，岂容君通过")

    def test_book_translation_service_scans_blocking_japanese_residue(self):
        html = "<html><body><p>逃げる</p><rt>よみ</rt><p>她笑了。</p></body></html>"
        docs = list(iter_text_nodes(FakeEpubBook(html)))

        scan = scan_japanese_residue_in_docs(docs)

        self.assertEqual(scan.blocking_total, 1)
        self.assertEqual(scan.hard_blocking_total, 1)
        self.assertEqual(scan.high_risk_total, 1)
        self.assertEqual(scan.medium_risk_total, 0)
        self.assertEqual(scan.low_risk_total, 0)
        self.assertEqual(scan.weak_total, 0)
        self.assertEqual(scan.structured_samples[0]["risk"], "high")
        self.assertIn("逃げる", scan.blocking_samples[0])

    def test_book_translation_service_classifies_low_risk_title_residue(self):
        html = "<html><body><p>今年的《生きて明日なく》非常出色，她拥有很多粉丝。</p></body></html>"
        docs = list(iter_text_nodes(FakeEpubBook(html)))

        scan = scan_japanese_residue_in_docs(docs)

        self.assertEqual(scan.blocking_total, 1)
        self.assertEqual(scan.hard_blocking_total, 0)
        self.assertEqual(scan.low_risk_total, 1)
        self.assertIn("生きて", scan.low_risk_samples[0])

    def test_book_translation_service_classifies_medium_residue(self):
        html = "<html><body><p>她还是说でも要去。</p></body></html>"
        docs = list(iter_text_nodes(FakeEpubBook(html)))

        scan = scan_japanese_residue_in_docs(docs)

        self.assertEqual(scan.blocking_total, 1)
        self.assertEqual(scan.hard_blocking_total, 1)
        self.assertEqual(scan.high_risk_total, 0)
        self.assertEqual(scan.medium_risk_total, 1)
        self.assertEqual(scan.structured_samples[0]["risk"], "medium")

    def test_multi_anchor_node_replacement(self):
        html = '<p>前文 <a href="a">链接A</a> 中间 <a href="b">链接B</a> 后文</p>'
        soup = BeautifulSoup(html, "html.parser")
        p = soup.find("p")
        nodes = []
        for node in p.find_all(string=True):
            raw = str(node).strip()
            if raw in {"前文", "中间", "后文", "链接A", "链接B"}:
                nodes.append((node, raw))

        mapping = {
            "前文": "前文ZH",
            "中间": "中间ZH",
            "后文": "后文ZH",
            "链接A": "链接AZH",
            "链接B": "链接BZH",
        }
        for node, original in nodes:
            node.replace_with(mapping[original])

        self.assertIn('href="a"', str(soup))
        self.assertIn('href="b"', str(soup))
        self.assertIn("链接AZH", str(soup))
        self.assertIn("链接BZH", str(soup))


if __name__ == "__main__":
    unittest.main()
