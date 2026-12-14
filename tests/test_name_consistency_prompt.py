"""人物译名一致性的提示词守护测试。

背景（真实故障，《妖异修学旅行 鵺啼之夜》）：
  同一本书里 レーチ 出现 4 种写法——「蕾琪」318 / 「雷奇」9 / 「小雷奇」7 /
  「蕾琪奇」6；神内仁被写成「小仁」95 与「小仁ん」64。
  其中「小仁ん」是把名字末尾的音读（じん の ん）误当成了名字的一部分。

  术语表里明明有 `レーチ -> 蕾琪`、`仁くん -> 小仁`，模型仍不稳定输出，
  说明光靠术语表不够，需要在提示词里明确要求「同一人物只用一种译法」。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QML_ROOT = ROOT / "experimental" / "qml_v4"
for _path in (ROOT, QML_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


def _batch_prompt() -> str:
    from translator import JaZhTranslator

    t = JaZhTranslator(api_key="test", provider="deepseek", model="deepseek-chat")
    return t._build_batch_system_prompt()


def test_prompt_requires_single_translation_per_person():
    """必须要求同一人物只用一种译法。"""
    prompt = _batch_prompt()
    assert "同一人物在全书只能用一种译法" in prompt


def test_prompt_warns_about_okurigana():
    """必须提示「名字末尾的音读不是名字成分」。

    错例「小仁ん」来自把「神内仁（じん）」的读音残片当成名字/称呼后缀。
    """
    prompt = _batch_prompt()
    assert "名字末尾的音读不是名字成分" in prompt


def test_builtin_template_has_same_rules():
    """打包模式用内嵌模板，必须同步同样的规则。"""
    import translator

    builtin = translator._BUILTIN_TEMPLATES.get("system_prompt_hq_format.yaml", "")
    assert builtin, "内嵌模板缺失"
    assert "同一人物只能用一种译法" in builtin
    assert "名字末尾的音读当成名字成分" in builtin


def test_user_dict_copy_has_same_rules():
    """用户数据副本可能比仓库旧，需保证关键规则已在其中。"""
    from translator import get_data_dir

    p = get_data_dir() / "dict" / "system_prompt_hq_format.yaml"
    if not p.exists():
        return
    text = p.read_text(encoding="utf-8")
    assert "同一人物在全书只能用一种译法" in text
