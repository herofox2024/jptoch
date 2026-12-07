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


def test_version_matches_code():
    """说明里的版本号必须与代码一致，否则发布时会对不上。"""
    text = _readme()
    assert _app_version() in text, f"readme.txt 未包含当前版本 {_app_version()}"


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
