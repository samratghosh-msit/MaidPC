"""Shared read-only traversal helpers for all MaidPC scanners."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from models import ScanResult
from safety import is_protected_path, is_reparse_or_cloud

ProgressCallback = Callable[[float, str], None]


@dataclass
class ScanStats:
    size_bytes: int = 0
    file_count: int = 0
    latest_mtime: float = 0.0
    skipped_protected: int = 0
    skipped_reparse: int = 0
    skipped_permission: int = 0
    has_locked_files: bool = False


def make_item_id(tab: str, path: str, suffix: str = "") -> str:
    return f"{tab}::{os.path.normcase(os.path.normpath(path))}{'::' + suffix if suffix else ''}"


def measure_directory(
    root_path: str,
    *,
    cancel_event: Optional[threading.Event] = None,
    min_age_days: float = 0.0,
    max_entries: int = 250_000,
) -> ScanStats:
    """Recursively measure a directory without modifying anything or following reparse/cloud entries."""
    stats = ScanStats()
    if not os.path.isdir(root_path):
        return stats

    skip, _ = is_reparse_or_cloud(root_path)
    if skip:
        stats.skipped_reparse += 1
        return stats

    cutoff = (time.time() - min_age_days * 86400.0) if min_age_days > 0 else None
    stack: list[str] = [root_path]
    seen_entries = 0

    while stack:
        if cancel_event is not None and cancel_event.is_set():
            break
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    seen_entries += 1
                    if seen_entries > max_entries:
                        return stats
                    if cancel_event is not None and cancel_event.is_set():
                        return stats

                    reparse, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                    if reparse:
                        stats.skipped_reparse += 1
                        continue

                    protected, _ = is_protected_path(entry.path)
                    if protected:
                        stats.skipped_protected += 1
                        continue

                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            if cutoff is not None and st.st_mtime > cutoff:
                                continue
                            stats.size_bytes += int(st.st_size)
                            stats.file_count += 1
                            if st.st_mtime > stats.latest_mtime:
                                stats.latest_mtime = float(st.st_mtime)
                    except PermissionError:
                        stats.skipped_permission += 1
                        stats.has_locked_files = True
                    except OSError:
                        stats.skipped_permission += 1
                        stats.has_locked_files = True
        except PermissionError:
            stats.skipped_permission += 1
        except OSError:
            stats.skipped_permission += 1

    return stats


def iter_old_files(
    root_path: str,
    *,
    min_age_days: float = 0.0,
    cancel_event: Optional[threading.Event] = None,
    result: Optional[ScanResult] = None,
) -> list[tuple[str, int, float]]:
    """Collect individual files inside ``root_path`` older than ``min_age_days``."""
    found: list[tuple[str, int, float]] = []
    if not os.path.isdir(root_path):
        return found

    reparse, _ = is_reparse_or_cloud(root_path)
    if reparse:
        if result:
            result.skipped_reparse_or_cloud += 1
        return found

    cutoff = (time.time() - min_age_days * 86400.0) if min_age_days > 0 else None
    stack = [root_path]

    while stack:
        if cancel_event is not None and cancel_event.is_set():
            break
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if cancel_event is not None and cancel_event.is_set():
                        return found
                    reparse, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                    if reparse:
                        if result:
                            result.skipped_reparse_or_cloud += 1
                        continue
                    protected, _ = is_protected_path(entry.path)
                    if protected:
                        if result:
                            result.skipped_protected += 1
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            if cutoff is not None and st.st_mtime > cutoff:
                                continue
                            if st.st_size > 0:
                                found.append((entry.path, int(st.st_size), float(st.st_mtime)))
                    except OSError:
                        if result:
                            result.skipped_permission += 1
        except OSError:
            if result:
                result.skipped_permission += 1
    return found


def accumulate_stats(result: ScanResult, stats: ScanStats) -> None:
    result.skipped_protected += stats.skipped_protected
    result.skipped_reparse_or_cloud += stats.skipped_reparse
    result.skipped_permission += stats.skipped_permission
