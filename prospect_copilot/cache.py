"""Tiny file cache keyed by sha256, so reruns cost no network or LLM calls."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .paths import CACHE_DIR


def _key(parts: Any) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class FileCache:
    def __init__(self, namespace: str, root: Path = CACHE_DIR, suffix: str = ".json"):
        self.dir = root / namespace
        self.dir.mkdir(parents=True, exist_ok=True)
        self.suffix = suffix

    def path(self, key_parts: Any) -> Path:
        return self.dir / f"{_key(key_parts)}{self.suffix}"

    def get_json(self, key_parts: Any) -> Any | None:
        p = self.path(key_parts)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def set_json(self, key_parts: Any, value: Any) -> None:
        self.path(key_parts).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def get_text(self, key_parts: Any) -> str | None:
        p = self.path(key_parts)
        return p.read_text(encoding="utf-8", errors="replace") if p.exists() else None

    def set_text(self, key_parts: Any, value: str) -> None:
        self.path(key_parts).write_text(value, encoding="utf-8")
