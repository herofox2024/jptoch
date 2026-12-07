"""用户说明文件（readme.txt）与打包配置的回归测试。

背景：
  软件有安装版和便携版两种发布形态。便携版解压后只有一个 exe，
  用户不知道 API Key 从哪来、翻译流程是什么。
  因此面向使用者的 readme.txt 必须：
    1. 内容与代码实际行为一致（版本号、快捷键、页面名、配置目录）
    2. 被真正打进安装包和便携版 ZIP

  这些断言防止「改了界面/版本号但忘记同步说明」以及
  「说明文件漏打包」这两类问题。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

README_TXT = ROOT / "readme.txt"
ISS = ROOT / "installer" / "EPUB日译中V4.0_slim.iss"
WORKFLOW = ROOT / ".github" / "workflows" / "release-qml-v4.yml"


def _readme() -> str:
    assert README_TXT.is_file(), "readme.txt 不存在"
    return README_TXT.read_text(encoding="utf-8")


def _app_version() -> str:
    src = (ROOT / "experimental" / "qml_v4" / "backend" / "app_info.py").read_text(encoding="utf-8")
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', src)
    assert m, "无法从 app_info.py 读取 APP_VERSION"
    return m.group(1)


# --- 内容正确性 -----------------------------------------------------------


def test_readme_exists_and_not_empty():
    text = _readme()
    assert len(text) > 3000, f"内容过短（{len(text)} 字符），可能不是完整说明"
    assert text.strip(), "readme.txt 为空"


def test_readme_is_utf8_decodable():
    """必须能被 UTF-8 解码，否则记事本打开会乱码。"""
    README_TXT.read_bytes().decode("utf-8")


def test_version_anchors_are_present():
    """说明里的版本号必须放在可被 CI 自动替换的锚点上。

    CI 的 `Resolve release version` 步骤会重写两处：
      「版本：V…」和「AI日译中(EPUB)V…」
    如果说明里把版本号写成别的形式（例如"当前版本 4.2.3"），
    发布时就不会被更新，用户看到的是旧版本。

    这里刻意**不**断言版本号等于 app_info.py 的当前值——
    CI 会在构建时替换它，本地跑测试时两者本来就可能不同。
    """
    text = _readme()
    version_pattern = r"\d+\.\d+(?:\.\d+)?"

    assert re.search(rf"版本：V{version_pattern}", text), (
        "缺少「版本：V…」锚点，CI 无法自动替换版本号"
    )
    assert re.search(rf"AI日译中\(EPUB\)V{version_pattern}", text), (
        "缺少「AI日译中(EPUB)V…」锚点，CI 无法自动替换版本号"
    )


def test_version_anchors_are_consistent():
    """说明内部所有可替换的版本号必须彼此一致，不能一处处旧版。"""
    text = _readme()
    versions = set(re.findall(r"版本：V(\d+\.\d+(?:\.\d+)?)", text))
    versions |= set(re.findall(r"AI日译中\(EPUB\)V(\d+\.\d+(?:\.\d+)?)", text))
    assert len(versions) == 1, f"说明里存在多个版本号：{sorted(versions)}"


def test_historical_version_note_is_not_anchored():
    """「V4.2.3 起会…」这类历史陈述不能被写成可替换锚点。

    那是一句事实（某功能从哪个版本开始），若随版本号一起涨，
    升级后就会变成假话。此处用「版本：」和「(EPUB)V」两种锚点限定，
    历史陈述不匹配这两种前缀，因此保持安全。
    """
    text = _readme()
    line = next((l for l in text.splitlines() if "起会同时修正" in l), "")
    if not line:
        return  # 该说明日后若删除此句，测试无需失败
    assert "版本：" not in line, f"历史陈述不该用可替换锚点：{line}"
    assert "(EPUB)V" not in line, f"历史陈述不该用可替换锚点：{line}"


def test_app_info_version_is_parseable():
    """app_info.py 的版本号必须可被 CI 正则识别。

    CI 用 `APP_VERSION = "..."` 这个模式改写源码；
    如果日后改成 f-string 或多行写法，替换会静默失效。
    """
    version = _app_version()
    assert re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version), (
        f"APP_VERSION 格式异常，CI 无法替换：{version!r}"
    )


def test_version_replacement_keeps_file_extensions():
    """模拟 CI 的版本号替换，确认不会吃掉 .exe 扩展名。

    真实 bug：正则用了 ``[\\d.]+``，会贪心匹配到后面的「.exe」里的点，
    把「AI日译中(EPUB)V4.2.4.exe」改坏成「AI日译中(EPUB)V4.2.4exe」。
    正确写法是 ``\\d+(\\.\\d+)+``，只在版本号的点处匹配。
    """
    text = _readme()

    def apply_version(src: str, version: str) -> str:
        src = re.sub(r"版本：V\d+(\.\d+)+", f"版本：V{version}", src)
        src = re.sub(r"AI日译中\(EPUB\)V\d+(\.\d+)+", f"AI日译中(EPUB)V{version}", src)
        return src

    out = apply_version(text, "9.9.9")
    assert "AI日译中(EPUB)V9.9.9.exe" in out, "版本替换把 .exe 扩展名吃掉了"
    assert "_slim_portable.zip" in out, "版本替换破坏了 zip 文件名"
    assert "版本：V9.9.9" in out, "版本锚点未更新"


def test_version_replacement_is_idempotent():
    """同一版本重复替换，结果应稳定。"""
    text = _readme()

    def apply_version(src: str, version: str) -> str:
        src = re.sub(r"版本：V\d+(\.\d+)+", f"版本：V{version}", src)
        src = re.sub(r"AI日译中\(EPUB\)V\d+(\.\d+)+", f"AI日译中(EPUB)V{version}", src)
        return src

    once = apply_version(text, "9.9.9")
    twice = apply_version(once, "9.9.9")
    assert once == twice


def test_workflow_uses_safe_version_regex():
    """workflow 里的版本替换正则必须是安全写法。

    防止有人把它改回 ``[\\d.]+``，从而再次破坏文件扩展名。
    """
    src = WORKFLOW.read_text(encoding="utf-8")
    # 必须使用 \d+(\.\d+)+ 形式
    assert r"\d+(\.\d+)+" in src, "workflow 未使用安全的版本号正则"
    # 不允许出现会吞掉扩展名的写法
    assert r"版本：V[\d.]+" not in src, "workflow 使用了会吞掉扩展名的正则"
    assert r"AI日译中\(EPUB\)V[\d.]+" not in src, "workflow 使用了会吞掉扩展名的正则"


def test_covers_required_topics():
    """新手最需要的几个主题不能缺。"""
    text = _readme()
    required = {
        "安装": "安装说明",
        "API Key": "如何配置密钥",
        "开始翻译": "核心操作",
        "术语表": "名词统一",
        "常见问题": "排错",
        "卸载": "卸载说明",
    }
    for keyword, desc in required.items():
        assert keyword in text, f"缺少「{keyword}」（{desc}）"


def test_documents_data_directory():
    """要告诉用户配置存在哪，便于备份和彻底重置。"""
    text = _readme()
    assert ".epub_translator" in text


def test_keyboard_shortcuts_match_code():
    """快捷键说明必须与 main.qml 实际绑定一致（忽略空格差异）。"""
    text = _readme().replace(" ", "")
    main_qml = (ROOT / "experimental" / "qml_v4" / "qml" / "main.qml").read_text(encoding="utf-8")
    sequences = re.findall(r'sequences?:\s*\[?"([^"\]]+)"', main_qml)
    assert sequences, "未在 main.qml 找到快捷键定义"

    # Ctrl+Return / Ctrl+Enter 是同一个键的两种写法，说明里用后者即可
    for seq in sequences:
        normalized = seq.replace("Return", "Enter")
        assert normalized in text, f"readme.txt 缺少快捷键 {seq}"


def test_page_names_match_ui_strings():
    """导航页名称必须与 Strings.qml 一致。"""
    text = _readme()
    strings = (ROOT / "experimental" / "qml_v4" / "qml" / "Strings.qml").read_text(encoding="utf-8")
    for key in ("navWorkspace", "navStatus", "navLog", "navApi", "navGlossary", "navSettings"):
        m = re.search(rf'{key}:\s*"([^"]+)"', strings)
        assert m, f"Strings.qml 缺少 {key}"
        name = m.group(1)
        assert name in text, f"readme.txt 未提及导航页「{name}」"


def test_mentions_reading_direction():
    """阅读方向是高频用户诉求（竖排/横排），必须在说明里能查到。"""
    text = _readme()
    assert "横排" in text or "竖排" in text


# --- 打包配置 -------------------------------------------------------------


def test_installer_includes_readme_txt():
    """Inno Setup 脚本必须把 readme.txt 拷进安装目录。"""
    src = ISS.read_text(encoding="utf-8")
    assert "readme.txt" in src, "安装脚本未包含 readme.txt"
    # 必须有实际的 [Files] 条目
    assert re.search(r'Source:\s*"\.\.\\readme\.txt"', src), "readme.txt 缺少 [Files] 条目"


def test_installer_adds_start_menu_shortcut():
    """开始菜单里要有「使用说明」，让用户不用翻目录就能打开。"""
    src = ISS.read_text(encoding="utf-8")
    assert "使用说明" in src, "开始菜单缺少使用说明快捷方式"


def test_workflow_copies_readme_into_portable_zip():
    """便携版 ZIP 是用户直接解压用的，必须把说明放进去。"""
    src = WORKFLOW.read_text(encoding="utf-8")
    assert "readme.txt" in src, "发布流程未处理 readme.txt"
    # 应当先复制到便携目录，再压缩
    copy_pos = src.find('Copy-Item "readme.txt"')
    zip_pos = src.find("Compress-Archive")
    assert copy_pos >= 0, "未复制 readme.txt 到便携目录"
    assert zip_pos >= 0, "未找到压缩步骤"
    assert copy_pos < zip_pos, "必须先复制说明再压缩，否则 ZIP 里不会有"


def test_workflow_verifies_readme_in_zip():
    """发布流程要有校验步骤，防止说明漏打包却静默通过。"""
    src = WORKFLOW.read_text(encoding="utf-8")
    assert "Verify user guide is packaged" in src, "缺少说明书打包校验步骤"
    assert "readme.txt is missing" in src, "校验步骤未断言缺失情况"
