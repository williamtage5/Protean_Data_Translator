"""Infer explicit field schemas from sample records and compare structural similarity."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping

from .storage import json_text


def _value_type(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        elem_types = sorted({_value_type(item) for item in value[:10]})
        return f"list[{','.join(elem_types)}]" if elem_types else "list"
    if isinstance(value, Mapping):
        return "object"
    return type(value).__name__


def _walk_fields(record: Mapping, prefix: str = "") -> dict[str, str]:
    fields: dict[str, str] = {}
    for key, value in record.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping) and value:
            fields.update(_walk_fields(value, path))
        else:
            fields[path] = _value_type(value)
    return fields


def infer_schema(records) -> dict:
    """Infer a compact, deterministic schema summary from a list of record dicts."""
    items = [r for r in records if isinstance(r, Mapping)]
    if not items:
        return {
            "record_count": 0,
            "top_level_fields": [],
            "fields": {},
            "structure_digest": hashlib.sha256(b"{}").hexdigest(),
        }

    field_types: dict[str, set[str]] = {}
    field_counts: dict[str, int] = {}
    top_level: set[str] = set()

    for record in items:
        top_level.update(str(k) for k in record.keys())
        walked = _walk_fields(record)
        for path, kind in walked.items():
            field_types.setdefault(path, set()).add(kind)
            field_counts[path] = field_counts.get(path, 0) + 1

    total = len(items)
    fields_summary = {}
    digest_basis = {}
    for path in sorted(field_types):
        kinds = sorted(field_types[path])
        non_null = [k for k in kinds if k != "null"]
        fields_summary[path] = {
            "types": non_null or ["null"],
            "nullable": "null" in kinds,
            "required": field_counts[path] == total,
        }
        digest_basis[path] = non_null or ["null"]

    return {
        "record_count": total,
        "top_level_fields": sorted(top_level),
        "fields": fields_summary,
        "structure_digest": hashlib.sha256(json_text(digest_basis).encode("utf-8")).hexdigest(),
    }


def compare_schemas(candidate: dict, existing: dict) -> dict:
    """Compare two inferred schemas and report exact match, Jaccard similarity, and field diffs."""
    cand_fields = candidate.get("fields") or {}
    exist_fields = existing.get("fields") or {}
    cand_keys = set(cand_fields)
    exist_keys = set(exist_fields)
    if not cand_keys or not exist_keys:
        return {
            "exact_structure": False,
            "similarity": 0.0,
            "added_fields": sorted(cand_keys - exist_keys),
            "missing_fields": sorted(exist_keys - cand_keys),
            "type_diffs": {},
        }

    intersection = cand_keys & exist_keys
    union = cand_keys | exist_keys
    similarity = round(len(intersection) / len(union), 4)

    type_diffs = {}
    for key in sorted(intersection):
        c_types = cand_fields[key].get("types", [])
        e_types = exist_fields[key].get("types", [])
        if c_types != e_types:
            type_diffs[key] = {"candidate": c_types, "existing": e_types}

    added = sorted(cand_keys - exist_keys)
    missing = sorted(exist_keys - cand_keys)
    exact_structure = (not added and not missing and not type_diffs)

    return {
        "exact_structure": exact_structure,
        "similarity": similarity,
        "added_fields": added,
        "missing_fields": missing,
        "type_diffs": type_diffs,
    }
