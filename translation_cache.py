# -*- coding: utf-8 -*-
"""Cache helpers for model-scoped and cross-model translation caches."""

import hashlib
import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union

logger = logging.getLogger(__name__)

SHA256_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def cache_digest(text: str) -> str:
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()


def text_cache_key(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def model_cache_key(
    provider: str,
    model: str,
    text: str,
    glossary_fingerprint: str = "",
    segment_scope: str = "",
) -> str:
    """构造模型作用域的缓存键。

    `segment_scope` 用于区分「同一段原文在书中不同位置」的情况。

    为什么需要它（真实缺陷）：
      原来的键只由 `provider + model + 术语表指纹 + 原文哈希` 组成。
      当书里出现重复段落（「そうか」「……」、重复的对白、分节符）时，
      它们会**共用同一个缓存条目**：
        - 第一次翻译的结果被第二次直接复用；
        - 若两处语境不同、正确译法也不同，后一处就永远拿到前一处的结果。

    传什么、不传什么：
      * 传 `segment_scope` 时（通常就是片段 ID），重复段落各占一个条目；
      * 不传时行为与旧版完全一致，保证已有缓存和跨书复用不受影响。

    注意 scope **不含原文内容**：同一段原文 + 同一 scope 依然确定，
    所以断点续跑、重复运行仍能命中缓存。
    """
    provider_model = f"{provider}:{model}".lower()
    digest = text_cache_key(text)
    suffix = f":g{glossary_fingerprint}" if glossary_fingerprint else ""
    scope_suffix = f":s{segment_scope}" if segment_scope else ""
    return f"v2:{provider_model}{suffix}{scope_suffix}:{digest}"


def context_cache_key(
    provider: str,
    model: str,
    text: str,
    prev_text: Optional[str],
    next_text: Optional[str],
    preview_len: int,
    glossary_fingerprint: str = "",
    segment_scope: str = "",
) -> str:
    """构造上下文感知的缓存键（短对话用）。

    `segment_scope` 的作用同 `model_cache_key`：让同文不同位置的片段
    各自独立缓存。上下文键本身已经包含了前后文，通常足够区分；
    但在整章重复（如分节符号连续出现）时仍会撞号，因此同样支持 scope。
    """
    text_value = (text or "").strip()
    provider_model = f"{provider}:{model}".lower()
    text_digest = text_cache_key(text_value)
    prev_preview = (prev_text or "")[:preview_len]
    next_preview = (next_text or "")[:preview_len]
    context_digest = hashlib.sha256(
        f"{prev_preview}\n<<<TEXT>>>\n{text_value}\n<<<NEXT>>>\n{next_preview}".encode("utf-8")
    ).hexdigest()
    suffix = f":g{glossary_fingerprint}" if glossary_fingerprint else ""
    scope_suffix = f":s{segment_scope}" if segment_scope else ""
    return f"v3ctx:{provider_model}{suffix}{scope_suffix}:{context_digest}:{text_digest}"


def parse_model_cache_key(key: str) -> Tuple[str, Optional[str], Optional[str]]:
    """Return (kind, text_digest, context_digest) for v2/v3 cache keys."""
    value = str(key or "")
    parts = value.split(":")
    if value.startswith("v3ctx:") and len(parts) >= 4:
        context_digest = parts[-2]
        text_digest = parts[-1]
        if SHA256_DIGEST_RE.fullmatch(context_digest) and SHA256_DIGEST_RE.fullmatch(text_digest):
            return "context", text_digest, context_digest
    if value.startswith("v2:") and parts:
        text_digest = parts[-1]
        if SHA256_DIGEST_RE.fullmatch(text_digest):
            return "text", text_digest, None
    return "", None, None


def load_json_file(path: Union[str, Path], default: Any) -> Any:
    """Load a JSON file, returning *default* when it is missing or invalid."""
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError:
        return default


def atomic_write_json(path: Union[str, Path], payload: Dict[str, Any]) -> None:
    """Atomically write JSON so interrupted saves do not corrupt cache files."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = target.with_name(f"{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp_name, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        except OSError:
            # 清理临时文件失败不应掩盖真正的写入异常（下面会 raise 原始错误），
            # 但残留的 .tmp 会堆积在数据目录里，需要留痕便于排查。
            logger.debug("清理缓存临时文件失败: %s", tmp_name, exc_info=True)
        raise
