# -*- coding: utf-8 -*-
"""元数据专用译名表（跨书共享，独立于全局术语表）。

为什么单独一张表
----------------
作者名、出版方这类元数据是**跨书共享**的信息：同一作者会出现在很多书里，
而全局术语表可能有几千条，把它整表注入每次翻译，只为固定几条作者名，
代价（token 成本、干扰正文）远大于收益。

实测（LongCat / DeepSeek 语料）：全局术语表 5400+ 条时，
注入后每次请求的输入 token 会增加约 7~8 万。

因此这里用一张**小而精**的表，只在翻译元数据时合并进术语表：

    ~/.epub_translator/metadata_glossary.json

格式与 glossary_store 保持一致（按分类分组的列表），
以便直接复用 `build_glossary_text` / `select_glossary_entries`：

    {
      "Person": [
        {"original": "はやみねかおる", "translation": "勇岭薰",
         "category": "Person", "policy": "force", "info": "推理小说作家"}
      ],
      "Org": [
        {"original": "講談社", "translation": "讲谈社", "policy": "force"}
      ]
    }

设计要点
--------
* 与全局术语表**合并**使用，不是替换：正文该有的术语仍然生效；
* `policy` 默认 `force`——固定译名的意义就在于「必须用这个译法」；
* 所有写操作先备份，避免一次误操作毁掉用户数据。
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

METADATA_GLOSSARY_FILE = "metadata_glossary.json"
BACKUP_SUFFIX = ".before-metadata-edit"


def metadata_glossary_path() -> Path:
    """返回元数据术语表路径。

    与 translator.get_data_dir() 保持一致，打包模式下也能正确解析。
    """
    try:
        from translator import get_data_dir

        return get_data_dir() / METADATA_GLOSSARY_FILE
    except Exception:  # pragma: no cover - 兜底
        return Path.home() / ".epub_translator" / METADATA_GLOSSARY_FILE


def _empty() -> Dict[str, List[Dict[str, str]]]:
    return {}


def load_metadata_glossary(path: Optional[Path] = None) -> Dict[str, List[Dict[str, str]]]:
    """读取元数据术语表；文件不存在或损坏时返回空表。"""
    p = Path(path) if path else metadata_glossary_path()
    if not p.exists():
        return _empty()
    try:
        payload = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        logger.warning("读取元数据术语表失败: %s (%s)", p, exc)
        return _empty()
    return normalize_metadata_glossary(payload)


def normalize_metadata_glossary(payload: Any) -> Dict[str, List[Dict[str, str]]]:
    """把任意输入整理成 {分类: [条目...]}，丢弃无法识别的内容。"""
    out: Dict[str, List[Dict[str, str]]] = {}
    if not isinstance(payload, dict):
        return out

    for category, entries in payload.items():
        if not isinstance(entries, list):
            continue
        bucket: List[Dict[str, str]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            original = str(entry.get("original", entry.get("src", ""))).strip()
            translation = str(entry.get("translation", entry.get("dst", ""))).strip()
            if not original or not translation or original == translation:
                continue
            item = {"original": original, "translation": translation, "category": str(category)}
            policy = str(entry.get("policy", "force")).strip()
            if policy:
                item["policy"] = policy
            info = str(entry.get("info", "")).strip()
            if info:
                item["info"] = info
            source = str(entry.get("source", "manual")).strip()
            if source:
                item["source"] = source
            bucket.append(item)
        if bucket:
            out[str(category)] = bucket
    return out


def save_metadata_glossary(
    payload: Any,
    path: Optional[Path] = None,
    backup: bool = True,
) -> Path:
    """写回元数据术语表，默认先备份原文件。"""
    p = Path(path) if path else metadata_glossary_path()
    normalized = normalize_metadata_glossary(payload)

    if backup and p.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(p, p.with_suffix(f".{stamp}{BACKUP_SUFFIX}"))

    p.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return p


def metadata_glossary_fingerprint(glossary: Dict[str, Any]) -> str:
    """计算指纹，用于缓存键。

    与 translator 里 glossary_fingerprint 的算法保持一致：
    把条目排序后序列化，取 sha256 前 16 位。
    """
    if not glossary:
        return ""
    parts = []
    for category in sorted(glossary):
        entries = glossary.get(category)
        if not isinstance(entries, list):
            continue
        for entry in sorted(entries, key=lambda e: str(e.get("original", ""))):
            parts.append(
                f"{category}\t{entry.get('original', '')}\t{entry.get('translation', '')}"
                f"\t{entry.get('policy', '')}"
            )
    if not parts:
        return ""
    compact = "\n".join(parts)
    return hashlib.sha256(compact.encode("utf-8")).hexdigest()[:16]


def merge_glossary_with_extra(
    base: Dict[str, Any],
    extra: Dict[str, Any],
) -> Dict[str, Any]:
    """把额外术语表合并进基础表：**同 original 时 extra 覆盖 base**。

    为什么必须覆盖（真实故障，2026-12-15《吹笛人与成功补习班的秘密》）：
      书级 profile 里有 `レーチ -> 小丽`（policy 空），
      固定表里有 `レーチ -> 蕾琪`（policy=force）。
      旧实现「只追加不去重同原文」，于是提示词里同时出现两条矛盾术语，
      模型无所适从，最终混用「丽奇 133 / 蕾琪 29 / 雷奇 19 / レーチ 8」
      四种写法， fixed 表完全失效。

      固定译名表的意义就是「必须用这个译法」，所以它必须赢。

    去重键从 `(original, translation)` 改为 **只按 original**：
      同一原文只保留一条，extra 优先。
    """
    merged: Dict[str, Any] = {}
    for category, entries in (base or {}).items():
        merged[category] = list(entries) if isinstance(entries, list) else entries
    for category, entries in (extra or {}).items():
        if not isinstance(entries, list):
            continue
        bucket = merged.setdefault(category, [])
        if not isinstance(bucket, list):
            bucket = []
            merged[category] = bucket
        extra_originals = {
            str(e.get("original", ""))
            for e in entries
            if isinstance(e, dict)
        }
        # 先移除 base 里同原文的条目，让 extra 的译法成为唯一
        bucket[:] = [
            e for e in bucket
            if not (isinstance(e, dict) and str(e.get("original", "")) in extra_originals)
        ]
        existing = {
            str(e.get("original", ""))
            for e in bucket
            if isinstance(e, dict)
        }
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("original", ""))
            if key in existing:
                continue
            bucket.append(entry)
            existing.add(key)
    return merged
