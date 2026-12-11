"""人物术语的 info（性别/身份）字段守护测试。

背景（真实需求）：
  《消失的总生岛》里，池村春美（主演女演员）被译成「池村先生」64 次，
  同一人物还出现「池藤女士」「池村小姐」「池村同学」；
  鸟山亮二（男演员）被叫「鸟山女士」。
  根因：日文「さん」不带性别，而术语提取的输出格式里**没有 info 字段**，
  提示词也没要求填，模型只能现场猜「先生」还是「女士/小姐」。

改动：
  1. `dict/system_prompt_hq_format.yaml` 的输出格式与提取规则都要求
     Person 类填写 info（性别 + 身份）；
  2. `translator._BUILTIN_TEMPLATES` 同步（打包模式用它释放模板）。

解析与合并链路（`_merge_new_terms_into_glossary`）本就支持 info，
因此这里只需保证「提示词要求了」且「模型填的 info 能落库」。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import glossary_store as gs  # noqa: E402


# --- 提示词要求 -----------------------------------------------------------


def _load_repo_template() -> dict:
    from translator import load_prompt_template

    return load_prompt_template(ROOT / "dict", "system_prompt_hq_format")


def test_output_format_requires_info_for_person():
    """输出格式必须声明 info 字段，否则模型不知道要填。"""
    data = _load_repo_template()
    fmt = data.get("system_prompt_output_format", "")
    assert '"info"' in fmt, "输出格式未声明 info 字段"
    assert "Person" in fmt and "性别" in fmt, "未说明 Person 需要性别信息"


def test_extraction_rules_require_info_for_person():
    """提取规则必须要求人物填写 info。"""
    data = _load_repo_template()
    rules = data.get("optional_extraction_rules", "")
    assert "info" in rules
    assert "性别" in rules, "提取规则未要求填写性别"


def test_builtin_template_matches_requirement():
    """打包模式用内嵌模板，必须同步同一要求。"""
    import translator

    builtin = translator._BUILTIN_TEMPLATES.get("system_prompt_hq_format.yaml", "")
    assert builtin, "内嵌模板缺失"
    assert "Person 类必须填 info" in builtin
    assert "人物（Person）必须填写 info" in builtin


def test_user_dict_copy_requirement(tmp_path):
    """用户数据副本可能比仓库旧（历史遗留：缺 verse 规则）。

    这里只检查「若存在则必须含 info 要求」，避免旧副本静默生效。
    """
    from translator import get_data_dir

    p = get_data_dir() / "dict" / "system_prompt_hq_format.yaml"
    if not p.exists():
        pytest.skip("用户数据副本不存在")
    text = p.read_text(encoding="utf-8")
    assert "info" in text, f"用户副本缺少 info 要求: {p}"


# --- 解析与落库 -----------------------------------------------------------


def _make_translator(tmp_path: Path):
    from translator import JaZhTranslator

    t = JaZhTranslator(api_key="test", provider="deepseek", model="deepseek-chat")
    t.glossary_path = tmp_path / "glossary.json"
    t.glossary = {}
    return t


def test_merge_new_terms_keeps_info(tmp_path):
    """模型填的 info 必须落库，否则约束无从传递。"""
    t = _make_translator(tmp_path)

    added = t._merge_new_terms_into_glossary([
        {"src": "池村春美", "dst": "池村春美", "category": "Person",
         "info": "女性，主演女演员"},
        {"src": "鳥山亮二", "dst": "鸟山亮二", "category": "Person",
         "info": "男性，主演男演员"},
    ])

    assert added == 2
    persons = {e["original"]: e for e in t.glossary.get("Person", [])}
    assert persons["池村春美"].get("info") == "女性，主演女演员"
    assert persons["鳥山亮二"].get("info") == "男性，主演男演员"


def test_merge_without_info_still_works(tmp_path):
    """旧术语没有 info 时不能因此丢失（向后兼容）。"""
    t = _make_translator(tmp_path)

    added = t._merge_new_terms_into_glossary([
        {"src": "夢水清志郎", "dst": "梦水清志郎", "category": "Person"},
    ])

    assert added == 1
    entry = t.glossary["Person"][0]
    assert entry["original"] == "夢水清志郎"
    assert "info" not in entry


def test_clean_new_terms_keeps_info():
    """清洗（预提取与批量提取共用）必须保留 info。"""
    import glossary_store as gs

    cleaned = gs.clean_new_terms([
        {"src": "池村春美", "dst": "池村春美", "category": "Person",
         "info": "女性，主演女演员"},
        {"src": "鳥山亮二", "dst": "鸟山亮二", "category": "Person",
         "info": "男性，主演男演员"},
    ])

    assert len(cleaned) == 2
    by_src = {c["src"]: c for c in cleaned}
    assert by_src["池村春美"].get("info") == "女性，主演女演员"
    assert by_src["鳥山亮二"].get("info") == "男性，主演男演员"


def test_clean_new_terms_without_info_ok():
    import glossary_store as gs

    cleaned = gs.clean_new_terms([
        {"src": "夢水清志郎", "dst": "梦水清志郎", "category": "Person"},
    ])
    assert len(cleaned) == 1
    assert cleaned[0].get("info", "") == ""


def test_info_reaches_prompt_text(tmp_path):
    """info 必须出现在注入提示词的术语文本里，否则模型看不到。"""
    import glossary_store as gs

    data = {"Person": [{"original": "池村春美", "translation": "池村春美",
                        "category": "Person", "policy": "force",
                        "info": "女性，主演女演员"}]}
    index = gs.rebuild_glossary_index(data, gs.DEFAULT_GLOSSARY_CATEGORIES)
    hits = gs.select_glossary_entries("池村春美", data, gs.DEFAULT_GLOSSARY_CATEGORIES, 10, index)
    text = gs.build_glossary_text(data, gs.DEFAULT_GLOSSARY_CATEGORIES, hits)
    assert "女性" in text, "info 未进入提示词文本"


# --- 同姓歧义 -------------------------------------------------------------


def _iwazaki_family():
    """岩崎家五口，都声明姓氏别名「岩崎」。"""
    return [
        {"original": "岩崎亜衣", "translation": "岩崎亚衣", "category": "Person",
         "aliases": ["岩崎"], "info": "女性，长女"},
        {"original": "岩崎真衣", "translation": "岩崎真衣", "category": "Person",
         "aliases": ["岩崎"], "info": "女性，次女"},
        {"original": "岩崎美衣", "translation": "岩崎美衣", "category": "Person",
         "aliases": ["岩崎"], "info": "女性，三女"},
        {"original": "岩崎羽衣", "translation": "岩崎羽衣", "category": "Person",
         "aliases": ["岩崎"], "info": "女性，母亲"},
        {"original": "岩崎一太郎", "translation": "岩崎一太郎", "category": "Person",
         "aliases": ["岩崎"], "info": "男性，父亲"},
    ]


def test_ambiguous_surname_gets_neutral_note():
    """同姓多人时，姓氏应得到中性说明，而不是某个人的性别。"""
    notes = gs.resolve_ambiguous_surnames(_iwazaki_family())
    assert "岩崎" in notes
    note = notes["岩崎"]
    assert "多位成员" in note
    assert "亚衣" in note and "一太郎" in note
    assert "男" in note and "女" in note


def test_unique_surname_has_no_note():
    """单人不产生歧义说明。"""
    entries = [{"original": "池村春美", "translation": "池村春美",
                "category": "Person", "info": "女性，主演女演员"}]
    assert gs.resolve_ambiguous_surnames(entries) == {}


def test_surname_call_injects_neutral_note():
    """「岩崎さん」命中的应是中性说明，且不带强制策略。"""
    data = {"Person": _iwazaki_family()}
    index = gs.rebuild_glossary_index(data, gs.DEFAULT_GLOSSARY_CATEGORIES)
    hits = gs.select_glossary_entries("岩崎さんが来た", data, gs.DEFAULT_GLOSSARY_CATEGORIES, 30, index)

    assert hits, "同姓称呼未获得任何依据"
    assert hits[0]["original"] == "岩崎"
    assert hits[0].get("policy") == "reference", "中性说明不能强制改写"
    assert "多位成员" in hits[0].get("info", "")


def test_full_name_still_gets_specific_gender():
    """全名仍应命中具体人物，拿到确切性别。"""
    data = {"Person": _iwazaki_family()}
    index = gs.rebuild_glossary_index(data, gs.DEFAULT_GLOSSARY_CATEGORIES)
    hits = gs.select_glossary_entries("岩崎一太郎", data, gs.DEFAULT_GLOSSARY_CATEGORIES, 10, index)

    assert hits
    assert hits[0]["original"] == "岩崎一太郎"
    assert hits[0].get("info") == "男性，父亲"


def test_note_text_lists_members_in_order():
    """说明要列出全部同姓成员，漏掉任何一个都会让模型判断出错。"""
    notes = gs.resolve_ambiguous_surnames(_iwazaki_family())
    note = notes["岩崎"]
    for name in ["亚衣", "真衣", "美衣", "羽衣", "一太郎"]:
        assert name in note, f"说明漏掉了 {name}"


def test_unknown_gender_marked_explicitly():
    """info 缺失时不能瞎猜，要写明「性别不明」。"""
    entries = [
        {"original": "岩崎亜衣", "translation": "岩崎亚衣", "category": "Person"},
        {"original": "岩崎一太郎", "translation": "岩崎一太郎", "category": "Person"},
    ]
    note = gs.resolve_ambiguous_surnames(entries)["岩崎"]
    assert "性别不明" in note


def test_same_person_variants_not_treated_as_family():
    """同一人的不同写法不能算成「多位成员」。

    真实场景：元数据固定译名表里为了覆盖各种错译，
    同一位作者（はやみねかおる）会有多条：
      早峰薰 / 早峰　薰（全角空格）/ 早峰 薰（半角空格）
    它们译文都是「勇岭薰」，是同一人。若按「同姓 ≥2」判断，
    会生成「早峰家有多位成员」的中性说明，反而把模型搞糊涂。
    """
    entries = [
        {"original": "早峰薰", "translation": "勇岭薰", "category": "Person",
         "info": "女性，推理小说作家"},
        {"original": "早峰\u3000薰", "translation": "勇岭薰", "category": "Person"},
        {"original": "早峰 薰", "translation": "勇岭薰", "category": "Person"},
    ]
    assert gs.resolve_ambiguous_surnames(entries) == {}, "同一人不应生成歧义说明"


def test_alias_and_full_name_are_same_person():
    """别名与本名（夢水 / 夢水清志郎）是同一人。"""
    entries = [
        {"original": "夢水清志郎", "translation": "梦水清志郎", "category": "Person",
         "info": "男性，侦探"},
        {"original": "夢水", "translation": "梦水", "category": "Person"},
    ]
    assert gs.resolve_ambiguous_surnames(entries) == {}


def test_real_family_still_detected():
    """真正的同姓不同人仍要检测出来。"""
    entries = [
        {"original": "岩崎亜衣", "translation": "岩崎亚衣", "category": "Person",
         "info": "女性，长女"},
        {"original": "岩崎一太郎", "translation": "岩崎一太郎", "category": "Person",
         "info": "男性，父亲"},
    ]
    notes = gs.resolve_ambiguous_surnames(entries)
    assert "岩崎" in notes
    note = notes["岩崎"]
    assert "亚衣" in note and "一太郎" in note
