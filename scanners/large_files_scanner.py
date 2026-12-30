"""Large Files & Exact SHA-256 Duplicates scanner (strictly read-only helper tab).

Never auto-selects anything. Skips reparse points, cloud placeholders,
protected OS/personal paths, game saves, and browser credentials.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Optional

from config import append_history, load_settings
from models import DuplicateGroup, ScanItem
from safety import is_protected_path, is_reparse_or_cloud
from scanners.base import ProgressCallback, make_item_id

_PARTIAL_CHUNK = 64 * 1024
_FULL_CHUNK = 1024 * 1024


@dataclass
class LargeFilesResult:
    folder: str
    largest_files: list[ScanItem] = field(default_factory=list)
    duplicate_groups: list[DuplicateGroup] = field(default_factory=list)
    skipped_protected: int = 0
    skipped_reparse_or_cloud: int = 0
    skipped_permission: int = 0
    blocked_reason: str = ""
    duration_seconds: float = 0.0
    cancelled: bool = False


def _partial_hash(path: str, size: int) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            head = fh.read(_PARTIAL_CHUNK)
            h.update(head)
            if size > _PARTIAL_CHUNK:
                fh.seek(max(0, size - _PARTIAL_CHUNK))
                h.update(fh.read(_PARTIAL_CHUNK))
        return h.hexdigest()
    except OSError:
        return None


def _full_sha256(path: str, cancel_event: Optional[threading.Event] = None) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                if cancel_event and cancel_event.is_set():
                    return None
                chunk = fh.read(_FULL_CHUNK)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def scan_large_files_and_duplicates(
    folder: str,
    *,
    settings: Optional[dict[str, Any]] = None,
    min_large_mb: Optional[int] = None,
    min_dup_bytes: int = 1024,
    max_largest: int = 100,
    progress_callback: Optional[ProgressCallback] = None,
    cancel_event: Optional[threading.Event] = None,
) -> LargeFilesResult:
    start = time.monotonic()
    cfg = settings if settings is not None else load_settings()
    threshold_mb = min_large_mb if min_large_mb is not None else int(cfg.get("large_file_min_mb", 50))
    threshold_bytes = max(1, threshold_mb) * 1024 * 1024

    res = LargeFilesResult(folder=folder)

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

    if progress_callback:
        progress_callback(0.1, f"Indexing files in {folder}")

    all_files: list[tuple[str, int, float]] = []
    by_size: dict[int, list[tuple[str, float]]] = defaultdict(list)

    stack = [folder]
    while stack:
        if cancel_event and cancel_event.is_set():
            res.cancelled = True
            return res
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if cancel_event and cancel_event.is_set():
                        res.cancelled = True
                        return res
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
                            st = entry.stat(follow_symlinks=False)
                            size = int(st.st_size)
                            mtime = float(st.st_mtime)
                            all_files.append((entry.path, size, mtime))
                            if size >= min_dup_bytes:
                                by_size[size].append((entry.path, mtime))
                    except OSError:
                        res.skipped_permission += 1
        except OSError:
            res.skipped_permission += 1

    # Largest files list (never auto-selected!)
    large_candidates = [(p, s, m) for (p, s, m) in all_files if s >= threshold_bytes]
    large_candidates.sort(key=lambda x: x[1], reverse=True)
    for p, s, m in large_candidates[:max_largest]:
        res.largest_files.append(
            ScanItem(
                item_id=make_item_id("large_files", p, "large"),
                tab="large_files",
                category="Largest Files",
                path=p,
                size_bytes=s,
                file_count=1,
                last_modified=m,
                reason=f"Large file (>= {threshold_mb} MB)",
                selected=False,
                default_safe=False,
                is_dir=False,
            )
        )

    # Exact SHA-256 duplicates: size -> partial hash -> full SHA-256
    dup_size_groups = {s: files for s, files in by_size.items() if len(files) >= 2}
    total_groups = max(1, len(dup_size_groups))
    dup_groups: list[DuplicateGroup] = []

    for g_idx, (size, candidates) in enumerate(sorted(dup_size_groups.items(), key=lambda x: x[0], reverse=True), start=1):
        if cancel_event and cancel_event.is_set():
            res.cancelled = True
            return res
        if progress_callback:
            progress_callback(0.35 + 0.6 * (g_idx / total_groups), f"Hashing duplicate candidates ({g_idx}/{total_groups})")

        by_partial: dict[str, list[tuple[str, float]]] = defaultdict(list)
        for path, mtime in candidates:
            # Re-check cloud placeholder before opening any bytes
            rp, _ = is_reparse_or_cloud(path)
            if rp:
                res.skipped_reparse_or_cloud += 1
                continue
            ph = _partial_hash(path, size)
            if ph is not None:
                by_partial[ph].append((path, mtime))

        for partial_list in by_partial.values():
            if len(partial_list) < 2:
                continue
            by_full: dict[str, list[tuple[str, float]]] = defaultdict(list)
            for path, mtime in partial_list:
                digest = _full_sha256(path, cancel_event=cancel_event)
                if digest is not None:
                    by_full[digest].append((path, mtime))

            for digest, matches in by_full.items():
                if len(matches) < 2:
                    continue
                items = [
                    ScanItem(
                        item_id=make_item_id("large_files", path, f"dup-{digest[:8]}"),
                        tab="large_files",
                        category="Exact Duplicates",
                        path=path,
                        size_bytes=size,
                        file_count=1,
                        last_modified=mtime,
                        reason=f"Exact SHA-256 duplicate ({len(matches)} copies)",
                        selected=False,         # NEVER auto-select!
                        default_safe=False,
                        is_dir=False,
                        sha256=digest,
                        duplicate_group=digest[:12],
                    )
                    for path, mtime in sorted(matches, key=lambda x: x[1])
                ]
                dup_groups.append(DuplicateGroup(sha256=digest, size_bytes=size, items=items))

    dup_groups.sort(key=lambda g: g.reclaimable_bytes, reverse=True)
    res.duplicate_groups = dup_groups[:100]
    res.duration_seconds = round(time.monotonic() - start, 2)

    append_history({
        "action": "scan",
        "tab": "large_files",
        "folder": folder,
        "large_files_found": len(res.largest_files),
        "duplicate_groups_found": len(res.duplicate_groups),
        "duration_seconds": res.duration_seconds,
    })
    return res
