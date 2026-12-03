"""Pure helpers for preserving Genie exports during additive setup."""
from __future__ import annotations

import copy
import json
from typing import Any


def merge_genie_serialized_space(existing: str, managed: str) -> str:
    """Refresh managed fields while retaining additive Genie configuration.

    Records use their stable ID, table identifier, or volume path as identity.
    Matching records retain unknown fields; managed scalar/primitive-list fields
    replace their previous values. Absent records are deliberately retained:
    removal requires an explicit migration because exports have no ownership map.
    Neither input is modified. Invalid/unavailable exports must never be replaced
    with an assumed empty configuration. Managed fragments may omit ``version``.
    """
    current = json.loads(existing)
    desired = json.loads(managed)
    if not isinstance(current, dict) or not isinstance(desired, dict):
        raise ValueError("Genie serialized_space must contain a JSON object.")
    if (
        current.get("version") is not None
        and desired.get("version") is not None
        and current["version"] != desired["version"]
    ):
        raise ValueError("Cannot merge Genie serialized_space with a different format version.")

    def record_key(value: Any, path: tuple[str, ...]) -> tuple[str, str] | None:
        if not isinstance(value, dict):
            return None
        fields = {
            ("data_sources", "tables"): ("identifier",),
            ("data_sources", "volumes"): ("path",),
            ("benchmarks", "questions", "*", "answer"): ("format",),
        }.get(path, ("id", "identifier", "path", "column_name"))
        for field in fields:
            key = value.get(field)
            if isinstance(key, str) and key:
                # The same volume is exported with or without a trailing slash.
                return field, key.rstrip("/") if field == "path" else key
        return None

    def merge(left: Any, right: Any, path: tuple[str, ...] = ()) -> Any:
        if isinstance(right, dict):
            result = copy.deepcopy(left) if isinstance(left, dict) else {}
            for key, value in right.items():
                result[key] = merge(result.get(key), value, (*path, key))
            return result
        if isinstance(right, list):
            previous = left if isinstance(left, list) else []
            records = [*previous, *right]
            if records and all(record_key(item, path) is not None for item in records):
                indexed: dict[tuple[str, str], Any] = {}
                for item in records:
                    key = record_key(item, path)
                    assert key is not None
                    indexed[key] = merge(indexed.get(key), item, (*path, "*"))
                return [indexed[key] for key in sorted(indexed)]
        return copy.deepcopy(right)

    return json.dumps(merge(current, desired), separators=(",", ":"))
