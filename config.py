"""Configuration, local offline storage paths, settings, keep list, and history."""

from __future__ import annotations

import json
import os
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

APP_NAME = "MaidPC"
APP_VERSION = "1.0.0"

_IO_LOCK = threading.RLock()


def _resolve_base_dir() -> Path:
    """Return the application directory (works both frozen and from source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_data_dir() -> Path:
    """Return a writable local data directory with zero cloud sync.

    Prefers ``<app_dir>/data`` when writable and NOT inside a OneDrive folder,
    falling back to ``%APPDATA%\\MaidPC``.
    """
    base_dir = _resolve_base_dir()
    base_lower = str(base_dir).lower()
    in_cloud_folder = "\\onedrive" in base_lower or "\\crossdevice" in base_lower
    if not in_cloud_folder:
        local_dir = base_dir / "data"
        try:
            local_dir.mkdir(parents=True, exist_ok=True)
            probe = local_dir / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return local_dir
        except OSError:
            pass
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    fallback = Path(appdata) / APP_NAME
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


DATA_DIR = get_data_dir()
SETTINGS_FILE = DATA_DIR / "settings.json"
KEEP_LIST_FILE = DATA_DIR / "keep_list.json"
HISTORY_FILE = DATA_DIR / "history.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "temp_min_age_hours": 48,           # Age-based temp safety (default: skip files modified in last 48h)
    "gpu_cache_max_age_days": 30,       # Configurable: 14 or 30 days
    "oversized_log_mb": 50,             # Flag .log files larger than this in app/game folders
    "stale_file_days": 7,               # Minimum age for stale .tmp / .dmp files
    "old_installer_days": 30,           # Flag .msi/.exe in Downloads older than this (unchecked by default)
    "old_node_modules_days": 30,        # Flag inactive node_modules folders older than this (unchecked by default)
    "large_file_min_mb": 50,            # Threshold for Large Files tab
    "permanent_delete": False,          # Always default to Recycle Bin (send2trash)
    "max_history_entries": 200,         # Keep history.json bounded
    "steam_stub_max_mb": 5,             # Stub folder threshold in Steam\steamapps\common
    "schedule_frequency": "WEEKLY",     # Opt-in Task Scheduler helper: DAILY or WEEKLY
    "schedule_time": "03:00",           # HH:MM (24h) for opt-in scheduled task
}

DEFAULT_KEEP_LIST: list[str] = []


def _read_json(path: Path, default: Any) -> Any:
    with _IO_LOCK:
        if not path.exists():
            return default
        try:
            with path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            return default


def _write_json(path: Path, payload: Any) -> None:
    with _IO_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        tmp.replace(path)


def load_settings() -> dict[str, Any]:
    raw = _read_json(SETTINGS_FILE, {})
    merged = dict(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        merged.update(raw)
    # Clamp safety-critical numeric values
    try:
        merged["temp_min_age_hours"] = max(1, int(merged.get("temp_min_age_hours", 48)))
    except (TypeError, ValueError):
        merged["temp_min_age_hours"] = 48
    if merged["gpu_cache_max_age_days"] not in (7, 14, 30, 60, 90):
        merged["gpu_cache_max_age_days"] = 30
    try:
        merged["oversized_log_mb"] = max(5, int(merged["oversized_log_mb"]))
    except (TypeError, ValueError):
        merged["oversized_log_mb"] = 50
    try:
        merged["stale_file_days"] = max(1, int(merged["stale_file_days"]))
    except (TypeError, ValueError):
        merged["stale_file_days"] = 7
    try:
        merged["old_installer_days"] = max(1, int(merged.get("old_installer_days", 30)))
    except (TypeError, ValueError):
        merged["old_installer_days"] = 30
    try:
        merged["old_node_modules_days"] = max(7, int(merged.get("old_node_modules_days", 30)))
    except (TypeError, ValueError):
        merged["old_node_modules_days"] = 30
    try:
        merged["large_file_min_mb"] = max(1, int(merged["large_file_min_mb"]))
    except (TypeError, ValueError):
        merged["large_file_min_mb"] = 50
    if merged.get("schedule_frequency") not in ("DAILY", "WEEKLY"):
        merged["schedule_frequency"] = "WEEKLY"
    merged["permanent_delete"] = bool(merged.get("permanent_delete", False))
    return merged


def save_settings(settings: dict[str, Any]) -> None:
    _write_json(SETTINGS_FILE, settings)


def load_keep_list() -> list[str]:
    raw = _read_json(KEEP_LIST_FILE, DEFAULT_KEEP_LIST)
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    cleaned: list[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            continue
        text = entry.strip()
        if not text:
            continue
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(text)
    return cleaned


def save_keep_list(entries: list[str]) -> None:
    seen: set[str] = set()
    deduped: list[str] = []
    for entry in entries:
        text = entry.strip()
        if not text:
            continue
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            deduped.append(text)
    _write_json(KEEP_LIST_FILE, deduped)


def add_to_keep_list(entry: str) -> list[str]:
    entries = load_keep_list()
    text = entry.strip()
    if text and text.casefold() not in {e.casefold() for e in entries}:
        entries.append(text)
        save_keep_list(entries)
    return entries


def remove_from_keep_list(entry: str) -> list[str]:
    target = entry.strip().casefold()
    entries = [e for e in load_keep_list() if e.casefold() != target]
    save_keep_list(entries)
    return entries


def load_history() -> list[dict[str, Any]]:
    raw = _read_json(HISTORY_FILE, [])
    return raw if isinstance(raw, list) else []


def append_history(entry: dict[str, Any]) -> None:
    with _IO_LOCK:
        settings = load_settings()
        max_entries = int(settings.get("max_history_entries", 200))
        history = load_history()
        record = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            **entry,
        }
        history.insert(0, record)
        if len(history) > max_entries:
            history = history[:max_entries]
        _write_json(HISTORY_FILE, history)


def clear_history() -> None:
    _write_json(HISTORY_FILE, [])
