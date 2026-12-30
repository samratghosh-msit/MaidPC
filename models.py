"""Data models shared across scanners, cleaner, and UI."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


def format_bytes(size_bytes: int) -> str:
    """Format a byte count as human-readable B / KB / MB / GB."""
    value = float(max(0, size_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{value:.2f} TB"


def format_timestamp(ts: Optional[float]) -> str:
    if not ts:
        return "Unknown"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return "Unknown"


@dataclass
class ScanItem:
    item_id: str
    tab: str                        # "system" | "caches" | "remnants" | "large_files"
    category: str                   # Group label displayed in the UI
    path: str                       # Absolute path (or "shell:RecycleBinFolder")
    size_bytes: int
    reason: str
    file_count: int = 1
    last_modified: Optional[float] = None
    confidence: str = ""            # "High" | "Medium" | "Low" | ""
    selected: bool = False
    default_safe: bool = False
    is_dir: bool = False
    is_recycle_bin: bool = False
    read_only_preview: bool = False # Advisory-only (e.g. hiberfil.sys, Windows.old) — never deleted by MaidPC
    app_running: bool = False
    note: str = ""
    keep_key: str = ""              # Identifier added when user clicks "Add to Keep List"
    sha256: str = ""                # Used by Duplicates view
    duplicate_group: str = ""       # Used by Duplicates view

    @property
    def size_label(self) -> str:
        return format_bytes(self.size_bytes)

    @property
    def modified_label(self) -> str:
        return format_timestamp(self.last_modified)


@dataclass
class ScanCategory:
    name: str
    description: str
    items: list[ScanItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(i.size_bytes for i in self.items)

    @property
    def selected_bytes(self) -> int:
        return sum(i.size_bytes for i in self.items if i.selected)

    @property
    def item_count(self) -> int:
        return len(self.items)


@dataclass
class ScanResult:
    tab: str
    categories: list[ScanCategory] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped_protected: int = 0
    skipped_reparse_or_cloud: int = 0
    skipped_permission: int = 0
    duration_seconds: float = 0.0
    cancelled: bool = False

    @property
    def all_items(self) -> list[ScanItem]:
        out: list[ScanItem] = []
        for cat in self.categories:
            out.extend(cat.items)
        return out

    @property
    def total_bytes(self) -> int:
        return sum(cat.total_bytes for cat in self.categories)

    @property
    def selected_bytes(self) -> int:
        return sum(cat.selected_bytes for cat in self.categories)

    @property
    def total_items(self) -> int:
        return sum(cat.item_count for cat in self.categories)


@dataclass
class CleanItemOutcome:
    path: str
    category: str
    size_bytes: int
    status: str         # "deleted" | "recycled" | "skipped" | "failed"
    detail: str = ""


@dataclass
class CleanResult:
    mode: str           # "recycle_bin" | "permanent"
    outcomes: list[CleanItemOutcome] = field(default_factory=list)
    bytes_freed: int = 0
    items_cleaned: int = 0
    items_skipped: int = 0
    items_failed: int = 0
    duration_seconds: float = 0.0


@dataclass
class DriveInfo:
    drive: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    media_type: str = "Unknown"  # "SSD" | "HDD" | "Unknown"

    @property
    def used_ratio(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return max(0.0, min(1.0, self.used_bytes / self.total_bytes))


@dataclass
class TreemapNode:
    name: str
    path: str
    size_bytes: int = 0
    file_count: int = 0
    is_dir: bool = True
    children: list["TreemapNode"] = field(default_factory=list)


@dataclass
class DuplicateGroup:
    sha256: str
    size_bytes: int
    items: list[ScanItem] = field(default_factory=list)

    @property
    def reclaimable_bytes(self) -> int:
        if len(self.items) <= 1:
            return 0
        return self.size_bytes * (len(self.items) - 1)
