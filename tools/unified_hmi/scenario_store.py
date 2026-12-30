"""Folder-based v2 JSON scenario store (scenarios/*.json) with strict path traversal protection."""

import json
from pathlib import Path
import re

from tools.unified_hmi.link_bridge import (
    DEFAULT_TIMING,
    MAX_SCENARIO_BYTES,
    ProtocolError,
    catalog_lock,
    encode_waypoints,
    replace_json,
    waypoint_settings,
)

SAFE_STEM_RE = re.compile(r"^[A-Za-z0-9 _-]{1,80}$")
STORAGE_LIMITS = ((0, 180),) * 6


def normalize_filename(raw_name):
    """Validate scenario name/filename and return '<stem>.json' strictly without path separators."""
    if not isinstance(raw_name, str):
        raise ProtocolError("Enter a scenario filename of 1-80 characters.")
    trimmed = raw_name.strip()
    if trimmed.lower().endswith(".json"):
        trimmed = trimmed[:-5].strip()
    if not SAFE_STEM_RE.fullmatch(trimmed) or trimmed in (".", ".."):
        raise ProtocolError("Filename may only contain letters, digits, spaces, '-' and '_' (1-80 chars).")
    return f"{trimmed}.json", trimmed


def validate_scenario_doc(document):
    """Validate v2 JSON scenario schema, optional step_labels, and 8 KiB size cap."""
    if not isinstance(document, dict) or document.get("version") != "2.0":
        raise ProtocolError("Scenario must use version '2.0'.")
    name = document.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or name != name.strip():
        raise ProtocolError("Enter a scenario name of 1-80 characters.")
    steps = document.get("steps")
    if not isinstance(steps, list) or any(not isinstance(step, list) for step in steps):
        raise ProtocolError("Each waypoint must contain six joint angles.")
    encode_waypoints(steps, STORAGE_LIMITS)
    waypoint_settings(document, steps)

    labels = document.get("step_labels")
    if labels is not None:
        if not isinstance(labels, list) or len(labels) != len(steps) or any(not isinstance(x, str) or len(x) > 80 for x in labels):
            raise ProtocolError("step_labels must be a list of strings (<=80 chars) matching steps length.")

    cleaned = {
        **document,
        "target_color": None,
        "commissioning_status": document.get("commissioning_status") or "virtual_only_unverified",
    }
    if len(json.dumps(cleaned, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_SCENARIO_BYTES:
        raise ProtocolError("Scenario exceeds 8 KiB.")
    return cleaned


class ScenarioFolderStore:
    """Manages individual readable JSON files inside a dedicated scenarios/ directory."""

    def __init__(self, root_dir):
        self.root_dir = Path(root_dir)

    def _resolve_path(self, raw_name):
        filename, stem = normalize_filename(raw_name)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        base = self.root_dir.resolve()
        candidate = (base / filename).resolve()
        if candidate.parent != base or candidate.name != filename:
            raise ProtocolError("Invalid scenario path.")
        if candidate.is_symlink():
            raise ProtocolError("Symlink scenario files are not permitted.")
        return candidate, filename, stem

    def list_files(self):
        if not self.root_dir.exists():
            return []
        entries = []
        base = self.root_dir.resolve()
        for path in sorted(self.root_dir.glob("*.json"), key=lambda p: p.name.casefold()):
            if path.is_symlink() or path.resolve().parent != base:
                continue
            try:
                doc = validate_scenario_doc(json.loads(path.read_text(encoding="utf-8")))
                entries.append({
                    "filename": path.name,
                    "name": doc["name"],
                    "steps_count": len(doc["steps"]),
                    "has_custom_timing": "commissioning_waypoints" in doc or "commissioning_preview" in doc,
                })
            except Exception:
                continue
        return entries

    def read(self, raw_name):
        path, filename, _ = self._resolve_path(raw_name)
        if not path.exists():
            raise ProtocolError(f"Scenario file '{filename}' does not exist.")
        if path.stat().st_size > MAX_SCENARIO_BYTES:
            raise ProtocolError("Scenario exceeds 8 KiB.")
        doc = validate_scenario_doc(json.loads(path.read_text(encoding="utf-8")))
        return {"filename": filename, "scenario": doc}

    def save(self, raw_name, document, overwrite=True):
        target_name = document.get("name", "") if raw_name is None else raw_name
        path, filename, stem = self._resolve_path(target_name)
        doc = validate_scenario_doc({**document, "name": document.get("name") or stem})
        with catalog_lock(path):
            if not overwrite and path.exists():
                raise ProtocolError(f"Scenario file '{filename}' already exists.")
            replace_json(path, doc)
        return {"filename": filename, "scenario": doc, "entries": self.list_files()}

    def delete(self, raw_name):
        path, filename, _ = self._resolve_path(raw_name)
        with catalog_lock(path):
            if not path.exists():
                raise ProtocolError(f"Scenario file '{filename}' does not exist.")
            path.unlink()
        return {"deleted": filename, "entries": self.list_files()}
