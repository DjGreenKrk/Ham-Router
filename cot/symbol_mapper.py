from __future__ import annotations

"""APRS <-> CoT symbol/category mapping backed by aprs_cot_fallback.json."""

import json
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


SOURCE_FALLBACK_PATH = Path(__file__).resolve().parent.parent / "aprs_cot_fallback.json"


@dataclass(frozen=True, slots=True)
class APRSCotSymbol:
    symbol_table: str | None
    symbol_code: str | None
    category: str
    cot_type: str | None = None
    aprs_name: str | None = None


@lru_cache(maxsize=1)
def _mapping_data() -> dict[str, Any]:
    with _load_mapping_path().open("r", encoding="utf-8") as handle:
        return json.load(handle)


@lru_cache(maxsize=1)
def _reverse_symbol_defaults() -> dict[str, APRSCotSymbol]:
    data = _mapping_data()
    preferred: dict[str, str] = {
        "person": "/[",
        "vehicle": "/>",
        "aircraft": "/^",
        "helicopter": "/X",
        "marine": "/s",
        "fixed": "/-",
    }
    result: dict[str, APRSCotSymbol] = {}
    for key, entry in data.get("symbols", {}).items():
        category = str(entry.get("category") or "unknown")
        if category in preferred and preferred[category] != key:
            continue
        result[category] = APRSCotSymbol(
            symbol_table=key[0] if len(key) >= 1 else None,
            symbol_code=key[1] if len(key) >= 2 else None,
            category=category,
            cot_type=entry.get("cotType"),
            aprs_name=entry.get("aprs"),
        )
    return result


def load_symbol_mapping_document() -> dict[str, Any]:
    """Return a copy of the editable APRS<->CoT mapping document."""

    data = _mapping_data()
    return {
        "default": dict(data.get("default", {})),
        "symbols": {
            str(key): dict(value) if isinstance(value, dict) else value
            for key, value in data.get("symbols", {}).items()
        },
    }


def save_symbol_mapping_document(document: dict[str, Any]) -> dict[str, Any]:
    """Persist the mapping file and clear runtime caches."""

    normalized = {
        "default": dict(document.get("default", {})),
        "symbols": dict(sorted(document.get("symbols", {}).items())),
    }
    path = _persist_mapping_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(normalized, handle, indent=2, ensure_ascii=True)
        handle.write("\n")
    _mapping_data.cache_clear()
    _reverse_symbol_defaults.cache_clear()
    return load_symbol_mapping_document()


def update_default_mapping(category: str, cot_type: str) -> dict[str, Any]:
    """Update one default category fallback mapping."""

    document = load_symbol_mapping_document()
    document.setdefault("default", {})[str(category)] = str(cot_type)
    return save_symbol_mapping_document(document)


def upsert_symbol_mapping(
    key: str,
    *,
    aprs: str,
    cot_type: str,
    category: str,
) -> dict[str, Any]:
    """Create or update one exact APRS symbol mapping."""

    document = load_symbol_mapping_document()
    document.setdefault("symbols", {})[str(key)] = {
        "aprs": str(aprs),
        "cotType": str(cot_type),
        "category": str(category),
    }
    return save_symbol_mapping_document(document)


def delete_symbol_mapping(key: str) -> dict[str, Any]:
    """Delete one exact APRS symbol mapping if present."""

    document = load_symbol_mapping_document()
    document.setdefault("symbols", {}).pop(str(key), None)
    return save_symbol_mapping_document(document)


def map_aprs_symbol_to_cot(
    symbol_table: str | None,
    symbol_code: str | None,
    *,
    entity_kind: str | None = None,
    default_category: str | None = None,
    prefer_marker_for_objects: bool = False,
) -> APRSCotSymbol:
    data = _mapping_data()
    key = f"{symbol_table or ''}{symbol_code or ''}"
    symbol_entry = data.get("symbols", {}).get(key)
    if isinstance(symbol_entry, dict):
        return APRSCotSymbol(
            symbol_table=symbol_table,
            symbol_code=symbol_code,
            category=str(symbol_entry.get("category") or "unknown"),
            cot_type=str(symbol_entry.get("cotType")) if symbol_entry.get("cotType") else None,
            aprs_name=str(symbol_entry.get("aprs")) if symbol_entry.get("aprs") else None,
        )

    category = _infer_aprs_category(
        symbol_table=symbol_table,
        symbol_code=symbol_code,
        entity_kind=entity_kind,
        default_category=default_category,
    )
    if prefer_marker_for_objects and entity_kind == "object":
        return APRSCotSymbol(symbol_table, symbol_code, category=category, cot_type="b-m-p-w")

    cot_type = data.get("default", {}).get(category) or data.get("default", {}).get("unknown")
    return APRSCotSymbol(
        symbol_table=symbol_table,
        symbol_code=symbol_code,
        category=category,
        cot_type=str(cot_type) if cot_type else None,
    )


def map_cot_type_to_aprs_symbol(cot_type: str | None) -> APRSCotSymbol:
    category = categorize_cot_type(cot_type)
    defaults = _reverse_symbol_defaults()
    symbol = defaults.get(category)
    if symbol is not None:
        return symbol
    return APRSCotSymbol(symbol_table=None, symbol_code=None, category=category, cot_type=cot_type)


def categorize_cot_type(cot_type: str | None) -> str:
    value = (cot_type or "").strip()
    if not value:
        return "unknown"
    if value == "b-m-p-w":
        return "fixed"
    if value.startswith("a-f-A-C-H"):
        return "helicopter"
    if value.startswith("a-f-A"):
        return "aircraft"
    if value.startswith("a-f-S"):
        return "marine"
    if value.startswith("a-f-G-E-V") or "-V-" in value:
        return "vehicle"
    if value.startswith("a-.-G-I"):
        return "fixed"
    if value.startswith("a-u-"):
        return "unknown"
    if value.startswith("a-f-G-U-C"):
        return "person"
    return "unknown"


def _infer_aprs_category(
    *,
    symbol_table: str | None,
    symbol_code: str | None,
    entity_kind: str | None = None,
    default_category: str | None = None,
) -> str:
    code = (symbol_code or "").strip()
    table = (symbol_table or "").strip()

    if code == "X" and table == "/":
        return "helicopter"
    if code == "^" and table in {"/", "\\"}:
        return "aircraft"
    if code in {"Y", "s"}:
        return "marine"
    if code in {">", "<", "j", "v", "k", "a"}:
        return "vehicle"
    if code in {"[", "h", "b"}:
        return "person"
    if code in {"-", "#", "&", "_", "r"}:
        return "fixed"
    if default_category:
        return default_category
    if entity_kind == "object":
        return "fixed"
    if entity_kind == "station":
        return "person"
    return "unknown"


def _load_mapping_path() -> Path:
    override_path = _persist_mapping_path()
    if override_path.exists():
        return override_path
    bundled_path = _bundled_mapping_path()
    if bundled_path.exists():
        return bundled_path
    return SOURCE_FALLBACK_PATH


def _persist_mapping_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().with_name("aprs_cot_fallback.json")
    return SOURCE_FALLBACK_PATH


def _bundled_mapping_path() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass) / "aprs_cot_fallback.json"
        return Path(sys.executable).resolve().parent / "_internal" / "aprs_cot_fallback.json"
    return SOURCE_FALLBACK_PATH


__all__ = [
    "APRSCotSymbol",
    "categorize_cot_type",
    "delete_symbol_mapping",
    "load_symbol_mapping_document",
    "map_aprs_symbol_to_cot",
    "map_cot_type_to_aprs_symbol",
    "save_symbol_mapping_document",
    "update_default_mapping",
    "upsert_symbol_mapping",
]
