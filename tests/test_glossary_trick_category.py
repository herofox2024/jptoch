"""Trick（诡计）分类的回归测试。

背景：
  推理小说的核心术语——密室手法、叙述性诡计、不在场证明、死前留言、
  暗号密码——原本只能归到 Item，和普通道具混在一起。这带来两个问题：

  1. **检索困难**：术语表里看不到「这本书用了哪些诡计」；
  2. **无法施加专门约束**：防剧透规则需要针对线索类术语单独处理。

  因此新增 Trick 分类。本文件的测试锁定：
  * 分类定义在单一来源（glossary_store），其他模块都从它导入；
  * 模型返回的各种中文写法都能归一到 Trick；
  * 存储、CSV 往返、提示词说明都覆盖到。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if _path not in sys.path:
        sys.path.insert(0, str(_path))

import glossary_store as gs


# --- 分类定义 -------------------------------------------------------------


def test_trick_is_a_default_category():
    assert "Trick" in gs.DEFAULT_GLOSSARY_CATEGORIES


def test_category_order_is_stable():
    """Trick 追加在末尾，不打乱既有分类顺序（避免影响既有 CSV 排序）。"""
    assert gs.DEFAULT_GLOSSARY_CATEGORIES[-1] == "Trick"
    assert gs.DEFAULT_GLOSSARY_CATEGORIES[:6] == [
        "Person", "Location", "Org", "Item", "Skill", "Creature",
    ]


def test_translator_imports_single_source():
    """translator 必须从 glossary_store 导入，不能各自硬编码。

    此前两个模块各写一份列表，新增分类要改两处，容易遗漏。
    """
    src = (ROOT / "translator.py").read_text(encoding="utf-8")
    assert "DEFAULT_GLOSSARY_CATEGORIES as gs_default_categories" in src
    # 不应再出现硬编码的六类列表
    assert '["Person", "Location", "Org", "Item", "Skill", "Creature"]' not in src


def test_qml_bridge_imports_single_source():
    """QML 后端的分类列表同样要单一来源。"""
    src = (QML_ROOT / "backend" / "glossary_bridge.py").read_text(encoding="utf-8")
    assert "DEFAULT_GLOSSARY_CATEGORIES as GLOSSARY_CATEGORIES" in src
    assert 'GLOSSARY_CATEGORIES = ["Person"' not in src


# --- 分类归一化 -----------------------------------------------------------


def test_chinese_trick_labels_normalize():
    """模型可能用多种中文写法，都要收敛到 Trick。"""
    for label in ("trick", "Trick", "诡计", "手法", "圈套", "密室"):
        cleaned = gs.clean_new_terms(
            [{"src": "密室殺人", "dst": "密室杀人", "category": label}]
        )
        assert len(cleaned) == 1, label
        assert cleaned[0]["category"] == "Trick", f"{label} 未归一: {cleaned[0]}"


def test_clue_related_labels_normalize():
    """暗号/伏线/线索等线索类词也归到 Trick。"""
    for label in ("暗号", "密码", "伏线", "伏笔", "线索", "谜题"):
        cleaned = gs.clean_new_terms(
            [{"src": "ダイイングメッセージ", "dst": "死前留言", "category": label}]
        )
        assert cleaned[0]["category"] == "Trick", label


def test_unknown_category_falls_back_to_item():
    """未知分类仍回退到 Item，不受新增影响。"""
    cleaned = gs.clean_new_terms(
        [{"src": "なぞの小箱", "dst": "神秘小箱", "category": "完全不存在的分类"}]
    )
    assert cleaned[0]["category"] == "Item"


def test_existing_categories_unaffected():
    """原有分类的归一化行为不能变。"""
    cases = {
        "人物": "Person",
        "地点": "Location",
        "组织": "Org",
        "道具": "Item",
        "技能": "Skill",
        "生物": "Creature",
    }
    for label, expected in cases.items():
        cleaned = gs.clean_new_terms(
            [{"src": "テスト用語", "dst": "测试用语", "category": label}]
        )
        assert cleaned[0]["category"] == expected, label


# --- 存储与往返 -----------------------------------------------------------


def test_trick_bucket_in_payload():
    """normalize_glossary_payload 要包含 Trick 桶。"""
    payload, _ = gs.normalize_glossary_payload({})
    assert "Trick" in payload
    assert payload["Trick"] == []


def test_trick_survives_csv_roundtrip():
    """写入 CSV 再读回来，Trick 条目不能丢。"""
    bucket = {c: [] for c in gs.DEFAULT_GLOSSARY_CATEGORIES}
    bucket["Trick"] = [
        {"original": "叙述性诡计", "translation": "叙述性诡计"},
        {"original": "アリバイ", "translation": "不在场证明"},
        {"original": "密室", "translation": "密室"},
    ]

    csv_text = gs.glossary_to_csv_text(bucket)
    assert "Trick,叙述性诡计" in csv_text

    parsed, stats = gs.glossary_from_csv_text(csv_text)
    assert stats["accepted"] == 3, stats
    originals = [e.get("original") for e in parsed.get("Trick", [])]
    assert originals == ["叙述性诡计", "アリバイ", "密室"]


def test_trick_survives_prompt_payload():
    """构建提示词负载时 Trick 不能丢。"""
    bucket = {c: [] for c in gs.DEFAULT_GLOSSARY_CATEGORIES}
    bucket["Trick"] = [{"original": "密室", "translation": "密室"}]

    payload = gs.glossary_prompt_payload(bucket)
    assert "Trick" in payload
    assert payload["Trick"]


def test_merge_keeps_trick():
    """合并两份术语表时 Trick 条目要保留。

    `merge_glossaries` 返回 (合并结果, 统计) 元组。
    """
    a = {c: [] for c in gs.DEFAULT_GLOSSARY_CATEGORIES}
    a["Trick"] = [{"original": "密室", "translation": "密室"}]
    b = {c: [] for c in gs.DEFAULT_GLOSSARY_CATEGORIES}
    b["Trick"] = [{"original": "アリバイ", "translation": "不在场证明"}]

    merged, stats = gs.merge_glossaries(a, b)
    originals = {e.get("original") for e in merged.get("Trick", [])}
    assert "密室" in originals
    assert "アリバイ" in originals
    assert stats is not None


# --- 提示词说明 -----------------------------------------------------------


def test_extraction_prompt_documents_trick():
    """提取提示词要说明 Trick 是什么、为什么不能归到 Item。"""
    import yaml

    path = ROOT / "dict" / "glossary_extraction_prompt.yaml"
    prompt = yaml.safe_load(path.read_text(encoding="utf-8"))["glossary_extraction_prompt"]
    assert "Trick" in prompt
    assert "密室" in prompt or "诡计" in prompt


def test_hq_format_prompt_lists_trick():
    """高质量格式提示词的分类列表要包含 Trick。"""
    text = (ROOT / "dict" / "system_prompt_hq_format.yaml").read_text(encoding="utf-8")
    assert "Skill, Creature, Trick" in text


def test_fallback_prompt_lists_trick():
    """内嵌兜底提示词也要列出 Trick（模板不可用时生效）。"""
    src = (ROOT / "translator.py").read_text(encoding="utf-8")
    assert "Person, Location, Org, Item, Skill, Creature, Trick" in src
