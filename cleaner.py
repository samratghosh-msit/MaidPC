"""Safe deletion engine for MaidPC.

Defaults strictly to moving items to the Windows Recycle Bin via ``send2trash``.
Optional permanent deletion requires explicit opt-in from the caller/UI.
Re-checks all safety guardrails immediately before deleting any item.
"""

from __future__ import annotations

import os
import shutil
import stat
import threading
import time
from typing import Callable, Iterable, Optional

from config import append_history
from models import CleanItemOutcome, CleanResult, ScanItem
from safety import (
    empty_recycle_bin,
    is_protected_path,
    is_reparse_or_cloud,
)

try:
    from send2trash import send2trash  # type: ignore
except ImportError:  # pragma: no cover
    send2trash = None  # type: ignore


ProgressCallback = Callable[[float, str], None]


def _clear_readonly_and_retry(func, path, _exc_info) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        raise


def _permanent_delete(path: str) -> None:
    if os.path.isdir(path):
        shutil.rmtree(path, onerror=_clear_readonly_and_retry)
    else:
        try:
            os.remove(path)
        except PermissionError:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.remove(path)


def _measure_entry_bytes(path: str) -> int:
    """Best-effort byte size of a single file or directory (does not follow symlinks/cloud)."""
    try:
        if os.path.islink(path):
            return 0
        if os.path.isfile(path):
            return int(os.lstat(path).st_size)
        total = 0
        stack = [path]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                        if rp:
                            continue
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                total += int(entry.stat(follow_symlinks=False).st_size)
                        except OSError:
                            continue
            except OSError:
                continue
        return total
    except OSError:
        return 0


def _delete_directory_contents_best_effort(
    dir_path: str,
    permanent: bool,
) -> tuple[int, int, int, list[dict[str, str]], str]:
    """Delete children of a directory one by one so locked files are skipped gracefully.

    Returns ``(deleted_count, skipped_count, deleted_bytes, skipped_details, first_error)``.
    Accurately records ONLY bytes belonging to entries that actually succeeded.
    """
    deleted = 0
    skipped = 0
    deleted_bytes = 0
    skipped_details: list[dict[str, str]] = []
    first_error = ""
    try:
        entries = list(os.scandir(dir_path))
    except OSError as exc:
        return 0, 1, 0, [{"path": dir_path, "reason": str(exc)}], str(exc)

    for entry in entries:
        child = entry.path
        protected, p_reason = is_protected_path(child)
        if protected:
            skipped += 1
            skipped_details.append({"path": child, "reason": f"Protected: {p_reason}"})
            continue
        reparse, r_reason = is_reparse_or_cloud(child, dir_entry=entry)
        if reparse:
            skipped += 1
            skipped_details.append({"path": child, "reason": f"Reparse/cloud: {r_reason}"})
            continue
        child_size = _measure_entry_bytes(child)
        try:
            if permanent:
                _permanent_delete(child)
            else:
                if send2trash is None:
                    raise RuntimeError("send2trash is not installed")
                send2trash(child)
            deleted += 1
            deleted_bytes += child_size
        except Exception as exc:
            skipped += 1
            msg = str(exc)
            skipped_details.append({"path": child, "reason": f"Locked/skipped: {msg}"})
            if not first_error:
                first_error = msg
    return deleted, skipped, deleted_bytes, skipped_details, first_error


def clean_items(
    items: Iterable[ScanItem],
    *,
    permanent: bool = False,
    source_tab: str = "",
    progress_callback: Optional[ProgressCallback] = None,
    cancel_event: Optional[threading.Event] = None,
) -> CleanResult:
    """Safely clean selected ``ScanItem`` objects and log the action to ``history.json``."""
    start = time.monotonic()
    target_items = [item for item in items if item.selected]
    mode = "permanent" if permanent else "recycle_bin"
    result = CleanResult(mode=mode)

    total = max(1, len(target_items))
    for idx, item in enumerate(target_items, start=1):
        if cancel_event is not None and cancel_event.is_set():
            result.outcomes.append(
                CleanItemOutcome(
                    path=item.path,
                    category=item.category,
                    size_bytes=item.size_bytes,
                    status="skipped",
                    detail="Cancelled by user",
                )
            )
            result.items_skipped += 1
            continue

        if progress_callback:
            progress_callback(idx / total, f"Cleaning {os.path.basename(item.path) or item.path}")

        # Advisory-only previews (e.g. hiberfil.sys, Windows.old, $WinREAgent) are NEVER deleted
        if item.read_only_preview:
            result.outcomes.append(
                CleanItemOutcome(
                    path=item.path,
                    category=item.category,
                    size_bytes=item.size_bytes,
                    status="skipped",
                    detail="Read-only advisory item — remove via official Windows tool if desired",
                )
            )
            result.items_skipped += 1
            continue

        # Special case: Recycle Bin preview item
        if item.is_recycle_bin:
            ok, detail = empty_recycle_bin()
            if ok:
                result.outcomes.append(
                    CleanItemOutcome(
                        path=item.path,
                        category=item.category,
                        size_bytes=item.size_bytes,
                        status="deleted",
                        detail=detail,
                    )
                )
                result.items_cleaned += 1
                result.bytes_freed += item.size_bytes
            else:
                result.outcomes.append(
                    CleanItemOutcome(
                        path=item.path,
                        category=item.category,
                        size_bytes=item.size_bytes,
                        status="failed",
                        detail=detail,
                    )
                )
                result.items_failed += 1
            continue

        # Re-verify safety guardrails immediately before deleting
        protected, p_reason = is_protected_path(item.path)
        if protected:
            result.outcomes.append(
                CleanItemOutcome(
                    path=item.path,
                    category=item.category,
                    size_bytes=item.size_bytes,
                    status="skipped",
                    detail=f"Blocked by safety guardrail: {p_reason}",
                )
            )
            result.items_skipped += 1
            continue

        reparse, r_reason = is_reparse_or_cloud(item.path)
        if reparse:
            result.outcomes.append(
                CleanItemOutcome(
                    path=item.path,
                    category=item.category,
                    size_bytes=item.size_bytes,
                    status="skipped",
                    detail=f"Skipped reparse/cloud item: {r_reason}",
                )
            )
            result.items_skipped += 1
            continue

        if not os.path.exists(item.path):
            result.outcomes.append(
                CleanItemOutcome(
                    path=item.path,
                    category=item.category,
                    size_bytes=0,
                    status="skipped",
                    detail="Already removed",
                )
            )
            result.items_skipped += 1
            continue

        # Execute deletion
        try:
            if permanent:
                _permanent_delete(item.path)
                status = "deleted"
                detail = "Permanently deleted"
            else:
                if send2trash is None:
                    raise RuntimeError("send2trash is not installed. Install it via pip.")
                send2trash(item.path)
                status = "recycled"
                detail = "Moved to Recycle Bin"

            result.outcomes.append(
                CleanItemOutcome(
                    path=item.path,
                    category=item.category,
                    size_bytes=item.size_bytes,
                    status=status,
                    detail=detail,
                )
            )
            result.items_cleaned += 1
            result.bytes_freed += item.size_bytes
        except Exception as exc:
            # If a directory failed as a whole (e.g. one locked file inside), try best-effort per child
            # and log the EXACT deleted vs skipped counts and actual bytes removed.
            if os.path.isdir(item.path) and item.tab in ("system", "caches"):
                deleted_c, skipped_c, deleted_b, skipped_details, err = _delete_directory_contents_best_effort(
                    item.path, permanent
                )
                if deleted_c > 0:
                    partial_status = "partial" if skipped_c > 0 else ("deleted" if permanent else "recycled")
                    result.outcomes.append(
                        CleanItemOutcome(
                            path=item.path,
                            category=item.category,
                            size_bytes=deleted_b,
                            status=partial_status,
                            detail=(
                                f"Partial clean ({deleted_c} removed, {skipped_c} locked/skipped)"
                                if skipped_c > 0
                                else f"Removed {deleted_c} entries"
                            ),
                        )
                    )
                    for sd in skipped_details:
                        result.outcomes.append(
                            CleanItemOutcome(
                                path=sd["path"],
                                category=item.category,
                                size_bytes=0,
                                status="skipped",
                                detail=sd["reason"],
                            )
                        )
                    result.items_cleaned += deleted_c
                    result.items_skipped += skipped_c
                    result.bytes_freed += deleted_b
                    continue
                detail = err or str(exc)
            else:
                detail = str(exc)

            result.outcomes.append(
                CleanItemOutcome(
                    path=item.path,
                    category=item.category,
                    size_bytes=item.size_bytes,
                    status="skipped",
                    detail=f"Locked or access denied: {detail}",
                )
            )
            result.items_skipped += 1

    result.duration_seconds = round(time.monotonic() - start, 2)

    # Persist local history record — skipped items are NEVER logged under deleted_paths
    append_history({
        "action": "clean",
        "tab": source_tab,
        "mode": mode,
        "items_cleaned": result.items_cleaned,
        "items_skipped": result.items_skipped,
        "items_failed": result.items_failed,
        "bytes_freed": result.bytes_freed,
        "duration_seconds": result.duration_seconds,
        "deleted_paths": [o.path for o in result.outcomes if o.status in ("deleted", "recycled")],
        "partial_paths": [
            {"path": o.path, "bytes_freed": o.size_bytes, "detail": o.detail}
            for o in result.outcomes
            if o.status == "partial"
        ],
        "skipped_paths": [
            {"path": o.path, "reason": o.detail}
            for o in result.outcomes
            if o.status in ("skipped", "failed")
        ],
    })
    return result
