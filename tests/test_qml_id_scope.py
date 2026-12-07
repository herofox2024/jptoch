"""QML 跨文件 id 引用的静态检查。

背景（真实 bug）：
  `OptionsPage.qml` 的 applyPreset / markCustom 里写了

      presetHint.text = "参数已手动修改…"

  但 `presetHint` 是 `OptionsPerformancePane.qml` 内部 Label 的 id。
  QML 的 id 作用域**仅在所属文件内**有效，跨文件引用会在运行时抛：

      ReferenceError: presetHint is not defined

  更糟的是 `OptionsPerformancePane.writeValue()` 每改一次参数
  就会 emit markCustomRequested → markCustom()，
  所以用户调整任何性能参数都会在控制台刷这个错误。

  现有的 qml_smoke_test.py 只做 QQmlComponent 编译检查，
  无法发现函数体内的运行时作用域错误，因此需要本文件补充。

检查思路：
  对每个 .qml 文件，收集它**自己声明的 id**；
  再扫描函数体内的 `xxx.text = …` 这类对 id 的直接使用；
  如果 xxx 既不是本文件声明的 id、也不是属性/局部变量，就报错。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

QML_ROOT = ROOT / "experimental" / "qml_v4" / "qml"


def _qml_files() -> list[Path]:
    return sorted(p for p in QML_ROOT.rglob("*.qml") if p.is_file())


def _declared_ids(text: str) -> set[str]:
    """收集文件内 `id: xxx` 声明的所有 id。"""
    return set(re.findall(r"^\s*id:\s*([A-Za-z_]\w*)", text, re.MULTILINE))


def _declared_properties(text: str) -> set[str]:
    """收集 property 声明（property <type> name / readonly property ...）。"""
    return set(
        re.findall(
            r"(?:readonly\s+)?property\s+\w+\s+([A-Za-z_]\w*)",
            text,
        )
    )


def _functions(text: str) -> list[tuple[str, str]]:
    """提取 `function name(...) { ... }` 的函数体，返回 [(name, body)]。"""
    out: list[tuple[str, str]] = []
    for m in re.finditer(r"function\s+([A-Za-z_]\w*)\s*\([^)]*\)\s*\{", text):
        name = m.group(1)
        start = m.end()
        depth = 1
        idx = start
        while idx < len(text) and depth > 0:
            ch = text[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            idx += 1
        out.append((name, text[start: idx - 1]))
    return out


# 形如 `foo.text = ...` / `foo.visible = ...` 的 id 直用
_ASSIGN_RE = re.compile(r"(?<![\w.])([a-z_]\w*)\.(text|visible|enabled|color|width|height)\s*=")

# 函数体内的局部变量声明： var x = ... / let x = ... / const x = ...
_LOCAL_VAR_RE = re.compile(r"\b(?:var|let|const)\s+([A-Za-z_]\w*)")


def test_no_cross_file_id_references():
    """函数体内不得引用其他文件声明的 id。"""
    problems: list[str] = []
    for path in _qml_files():
        text = path.read_text(encoding="utf-8")
        ids = _declared_ids(text)
        props = _declared_properties(text)
        for func_name, body in _functions(text):
            # 去掉注释行，避免把说明文字里的示例当成代码
            code = "\n".join(
                line for line in body.splitlines() if not line.strip().startswith("//")
            )
            # 函数内声明的局部变量是合法来源，不能当跨文件 id
            locals_ = set(_LOCAL_VAR_RE.findall(code))
            for m in _ASSIGN_RE.finditer(code):
                ident = m.group(1)
                if ident in ids or ident in props or ident in locals_:
                    continue
                # 允许常见 QML 内建
                if ident in {"parent", "model", "modelData", "this"}:
                    continue
                problems.append(
                    f"{path.relative_to(QML_ROOT).as_posix()}::{func_name} "
                    f"引用了未在本文件声明的 `{ident}`"
                )
    assert not problems, (
        "发现跨文件 id 引用（运行时会抛 ReferenceError）：\n  "
        + "\n  ".join(problems)
    )


def test_preset_hint_is_property_driven():
    """回归：presetHint 必须通过属性传值，不能在页面里直接改子组件 id。"""
    page = (QML_ROOT / "pages" / "OptionsPage.qml").read_text(encoding="utf-8")
    pane = (QML_ROOT / "components" / "OptionsPerformancePane.qml").read_text(encoding="utf-8")

    # 只看代码行，跳过注释（注释里可能出现该标识符作为说明）
    code_lines = [
        line for line in page.splitlines()
        if not line.strip().startswith("//")
    ]
    code = "\n".join(code_lines)

    # 页面侧：不得出现裸的 `presetHint.text =`
    assert "presetHint.text" not in code, (
        "OptionsPage.qml 仍直接给 presetHint.text 赋值（跨文件 id 引用）"
    )
    # 页面侧应有属性承载文案
    assert "presetHintText" in code, "OptionsPage.qml 缺少 presetHintText 属性"
    # 组件侧：应暴露 hintText 属性，并让 Label 绑定它
    assert "property string hintText" in pane, "OptionsPerformancePane 缺少 hintText 属性"
    assert "text: root.hintText" in pane, "Label 未绑定 hintText"
