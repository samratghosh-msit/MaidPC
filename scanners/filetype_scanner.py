"""File-type-specific scanner (custom pattern cleaner, strictly read-only preview).

Lets users search a chosen non-protected folder for specific extensions or filenames
such as ``Thumbs.db``, ``desktop.ini``, ``*.tmp``, ``*.bak``, ``*.old``, ``*.part``,
``*.crdownload``, or custom patterns, with optional minimum age filtering.
Never auto-selects anything and enforces all hard-coded safety guardrails.
"""

from __future__ import annotations

import fnmatch
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from config import append_history
from models import ScanItem
from safety import is_protected_path, is_reparse_or_cloud
from scanners.base import ProgressCallback, make_item_id

DEFAULT_FILETYPE_PRESETS: list[str] = [
    "Thumbs.db",
    "desktop.ini",
    "*.tmp",
    "*.bak",
    "*.old",
    "*.dmp",
    "*.log",
    "*.part",
    "*.crdownload",
]


@dataclass
class FileTypeScanResult:
    folder: str
    patterns: list[str]
    items: list[ScanItem] = field(default_factory=list)
    skipped_protected: int = 0
    skipped_reparse_or_cloud: int = 0
    skipped_permission: int = 0
    blocked_reason: str = ""
    duration_seconds: float = 0.0
    cancelled: bool = False


def parse_patterns(raw: str) -> list[str]:
    """Parse comma- or whitespace-separated glob patterns (normalizes ``.tmp`` -> ``*.tmp``)."""
    tokens: list[str] = []
    seen: set[str] = set()
    for part in raw.replace(";", ",").replace("\n", ",").split(","):
        text = part.strip()
        if not text:
            continue
        if text.startswith(".") and "*" not in text and "?" not in text:
            text = "*" + text
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            tokens.append(text)
    return tokens


def scan_by_file_type(
    folder: str,
    patterns: list[str],
    *,
    min_age_hours: float = 0.0,
    max_results: int = 500,
    progress_callback: Optional[ProgressCallback] = None,
    cancel_event: Optional[threading.Event] = None,
) -> FileTypeScanResult:
    start = time.monotonic()
    clean_patterns = [p.strip() for p in patterns if p.strip()]
    res = FileTypeScanResult(folder=folder, patterns=clean_patterns)

    if not clean_patterns:
        res.blocked_reason = "Select or enter at least one file pattern (e.g. *.tmp, Thumbs.db)."
        return res

    if not folder or not os.path.isdir(folder):
        res.blocked_reason = "Selected folder does not exist."
        return res

    protected, p_reason = is_protected_path(folder)
    if protected:
        res.blocked_reason = f"Scanning this folder is blocked by safety rules: {p_reason}"
        res.skipped_protected += 1
        return res

    reparse, r_reason = is_reparse_or_cloud(folder)
    if reparse:
        res.blocked_reason = f"Skipped reparse/cloud folder: {r_reason}"
        res.skipped_reparse_or_cloud += 1
        return res

    lower_patterns = [p.casefold() for p in clean_patterns]
    cutoff = (time.time() - min_age_hours * 3600.0) if min_age_hours > 0 else None

    if progress_callback:
        progress_callback(0.15, f"Searching {folder} for {', '.join(clean_patterns[:5])}")

    found: list[ScanItem] = []
    stack = [folder]
    scanned_dirs = 0

    while stack:
        if cancel_event and cancel_event.is_set():
            res.cancelled = True
            break
        cur = stack.pop()
        scanned_dirs += 1
        if progress_callback and scanned_dirs % 50 == 0:
            progress_callback(min(0.92, 0.15 + scanned_dirs / 2000.0), f"Scanning {cur}")
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if cancel_event and cancel_event.is_set():
                        res.cancelled = True
                        break
                    rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                    if rp:
                        res.skipped_reparse_or_cloud += 1
                        continue
                    pr, _ = is_protected_path(entry.path)
                    if pr:
                        res.skipped_protected += 1
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            fname_cf = entry.name.casefold()
                            matched = next(
                                (raw_p for raw_p, pat_cf in zip(clean_patterns, lower_patterns)
                                 if fnmatch.fnmatchcase(fname_cf, pat_cf)),
                                None,
                            )
                            if not matched:
                                continue
                            st = entry.stat(follow_symlinks=False)
                            if cutoff is not None and st.st_mtime > cutoff:
                                continue
                            age_note = f", >{int(min_age_hours)}h old" if min_age_hours > 0 else ""
                            found.append(
                                ScanItem(
                                    item_id=make_item_id("filetypes", entry.path),
                                    tab="filetypes",
                                    category=f"Pattern: {matched}",
                                    path=entry.path,
                                    size_bytes=int(st.st_size),
                                    file_count=1,
                                    last_modified=float(st.st_mtime),
                                    reason=f"Matched custom rule '{matched}'{age_note} — review before removing",
                                    selected=False,         # NEVER auto-select custom file-type matches!
                                    default_safe=False,
                                    is_dir=False,
                                )
                            )
                    except OSError:
                        res.skipped_permission += 1
        except OSError:
            res.skipped_permission += 1

    found.sort(key=lambda i: i.size_bytes, reverse=True)
    res.items = found[:max_results]
    res.duration_seconds = round(time.monotonic() - start, 2)

    append_history({
        "action": "scan",
        "tab": "filetypes",
        "folder": folder,
        "patterns": clean_patterns,
        "items_found": len(res.items),
        "bytes_found": sum(i.size_bytes for i in res.items),
        "duration_seconds": res.duration_seconds,
    })
    return res
