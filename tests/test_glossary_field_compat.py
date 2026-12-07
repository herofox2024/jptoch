"""术语字段名兼容的回归测试。

背景（实测缺陷，2026-12）：

  提取提示词要求模型返回：

      {"new_terms": [{"src", "dst", "category", "info"}]}

  但 DeepSeek 实际返回的是：

      {"type": "glossary", "terms": [{"src", "dst", "type", "info"}]}

  两处不一致：

  | 模型实际 | 代码期望 | 后果 |
  |---------|---------|------|
  | `terms` | `new_terms` | 整批术语被丢弃 |
  | `type` | `category` | 分类全部回退成 Item |

  后者尤其致命：性别规则只对 Person 类生效，
  分类一旦退化成 Item，人物性别就完全不被约束——

  这解释了《魔女的隐居之乡》里「伊藤」明明是女性却被译成
  118 次「伊藤先生」：术语提取阶段可能根本没把人物识别成 Person。

  另外 `isinstance(obj.get("new_terms", []), list)` 恒为 True
  （键不存在时默认空 list），导致任何响应都走进「术语=0」分支提前返回。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from glossary_store import clean_new_terms
from translation_json_parser import (
    GLOSSARY_TERM_LIST_KEYS,
    extract_glossary_terms,
    extract_json_object,
)


# --- 顶层键兼容 -----------------------------------------------------------


def test_terms_key_is_accepted():
    """模型返回 `terms` 时必须能取到。"""
    obj = {"type": "glossary", "terms": [{"src": "伊藤", "dst": "伊藤"}]}
    assert len(extract_glossary_terms(obj)) == 1


def test_new_terms_key_is_accepted():
    """旧的 `new_terms` 仍要支持（向后兼容）。"""
    obj = {"new_terms": [{"src": "伊藤", "dst": "伊藤"}]}
    assert len(extract_glossary_terms(obj)) == 1


def test_glossary_terms_key_is_accepted():
    obj = {"glossary_terms": [{"src": "A", "dst": "B"}]}
    assert len(extract_glossary_terms(obj)) == 1


def test_bare_list_is_accepted():
    """模型有时省略外层对象，直接返回数组。"""
    assert len(extract_glossary_terms([{"src": "A", "dst": "B"}])) == 1


def test_translations_key_fallback():
    """极少数情况术语被塞进 translations。"""
    assert len(extract_glossary_terms({"translations": [{"src": "A", "dst": "B"}]})) == 1


def test_empty_and_invalid_are_safe():
    assert extract_glossary_terms({}) == []
    assert extract_glossary_terms(None) == []
    assert extract_glossary_terms("not a dict") == []
    assert extract_glossary_terms([]) == []


def test_all_keys_are_declared():
    """兼容键列表必须覆盖三种写法。"""
    for key in ("new_terms", "terms", "glossary_terms"):
        assert key in GLOSSARY_TERM_LIST_KEYS


# --- is_batch_container 必须认这些键 ------------------------------------


def test_extract_json_object_accepts_terms_container():
    """`extract_json_object` 不能把含 `terms` 的对象判成非批次对象。

    这是整批丢失的直接原因：`is_batch_container` 不认 `terms` 时，
    解析会走到 fallback 分支并返回 None。
    """
    raw = '{"type":"glossary","terms":[{"src":"伊藤","dst":"伊藤"}]}'
    obj = extract_json_object(raw, prefer_new_terms=True)
    assert obj is not None, "含 terms 的响应被判成非批次对象"
    assert isinstance(obj.get("terms"), list)


def test_extract_json_object_accepts_new_terms_container():
    raw = '{"new_terms":[{"src":"伊藤","dst":"伊藤"}]}'
    obj = extract_json_object(raw, prefer_new_terms=True)
    assert obj is not None


# --- 分类字段兼容 ---------------------------------------------------------


def test_type_field_is_read_as_category():
    """模型用 `type` 表示分类，必须能正确识别。

    这是性别标注失效的根因：`type: Person` 读不到时全部回退 Item，
    而性别规则只对 Person 生效。
    """
    terms = [
        {"src": "伊藤真里", "dst": "伊藤真里", "type": "Person", "info": "女性，杂志编辑"},
        {"src": "セ・シーマ", "dst": "塞希玛", "type": "Item", "info": "杂志名"},
    ]
    cleaned = clean_new_terms(terms)

    assert cleaned[0]["category"] == "Person", f"type 未识别为 category: {cleaned[0]}"
    assert cleaned[1]["category"] == "Item"


def test_category_field_still_works():
    """旧的 `category` 字段仍要支持。"""
    cleaned = clean_new_terms(
        [{"src": "伊藤真里", "dst": "伊藤真里", "category": "Person", "info": "女性"}]
    )
    assert cleaned[0]["category"] == "Person"


def test_cat_field_still_works():
    cleaned = clean_new_terms(
        [{"src": "伊藤真里", "dst": "伊藤真里", "cat": "Person", "info": "女性"}]
    )
    assert cleaned[0]["category"] == "Person"


# --- 端到端：真实响应格式 -----------------------------------------------


def test_real_model_response_parses_completely():
    """用实测到的真实响应结构走完整链路，分类与性别都不能丢。"""
    raw = (
        '{"type":"glossary","terms":['
        '{"src":"夢水清志郎","dst":"梦水清志郎","type":"Person","info":"男性，自称名侦探"},'
        '{"src":"伊藤真里","dst":"伊藤真里","type":"Person","info":"女性，杂志编辑"},'
        '{"src":"岩崎羽衣","dst":"岩崎羽衣","type":"Person","info":"女性，三胞胎的母亲"}]}'
    )
    obj = extract_json_object(raw, prefer_new_terms=True)
    terms = extract_glossary_terms(obj)
    cleaned = clean_new_terms(terms)

    assert len(cleaned) == 3

    persons = [c for c in cleaned if c["category"] == "Person"]
    assert len(persons) == 3, f"分类丢失，全部变成非 Person: {[c['category'] for c in cleaned]}"

    for c in persons:
        info = c.get("info") or ""
        assert any(g in info for g in ("男性", "女性", "性别未定")), f"{c['src']} 缺少性别"


def test_glossary_terms_with_gender_survive_pipeline():
    """性别信息经过完整解析链路后仍然保留。"""
    raw = '{"terms":[{"src":"伊藤真里","dst":"伊藤真里","type":"Person","info":"女性，编辑"}]}'
    obj = extract_json_object(raw, prefer_new_terms=True)
    cleaned = clean_new_terms(extract_glossary_terms(obj))

    assert cleaned[0]["info"] == "女性，编辑"
