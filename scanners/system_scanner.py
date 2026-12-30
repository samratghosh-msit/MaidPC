"""System Cleaner scanner (strictly read-only).

Targets:
- %LOCALAPPDATA%\\Temp
- C:\\Windows\\Temp
- %LOCALAPPDATA%\\CrashDumps
- C:\\Windows\\SoftwareDistribution\\Download
- Recycle Bin size preview (unchecked by default)
- Stale .tmp, .dmp, and oversized .log files inside app/game folders (excluding active apps)
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

from config import append_history, load_keep_list, load_settings
from models import ScanCategory, ScanItem, ScanResult
from safety import (
    get_running_process_keywords,
    is_admin,
    is_protected_app_name,
    is_protected_path,
    is_reparse_or_cloud,
    query_recycle_bin,
)
from scanners.base import (
    ProgressCallback,
    accumulate_stats,
    make_item_id,
    measure_directory,
)


def _is_in_keep_list(path: str, keep_lower: set[str]) -> bool:
    norm = os.path.normcase(os.path.normpath(path))
    if norm in keep_lower:
        return True
    parts = {p.casefold() for p in Path(path).parts}
    return bool(parts & keep_lower)


def _folder_matches_running_app(path: str, running_keywords: set[str]) -> bool:
    parts = Path(path).parts
    # Look at the top-level app folder name inside Local/Roaming/ProgramData
    for part in parts:
        cleaned = part.lower().replace(" ", "").replace("-", "").replace("_", "")
        if len(cleaned) < 4:
            continue
        if cleaned in running_keywords:
            return True
    return False


def scan_system(
    *,
    settings: Optional[dict[str, Any]] = None,
    keep_list: Optional[list[str]] = None,
    progress_callback: Optional[ProgressCallback] = None,
    cancel_event: Optional[threading.Event] = None,
) -> ScanResult:
    start = time.monotonic()
    cfg = settings if settings is not None else load_settings()
    keep_entries = keep_list if keep_list is not None else load_keep_list()
    keep_lower = {k.strip().casefold() for k in keep_entries if k.strip()}

    result = ScanResult(tab="system")
    admin = is_admin()
    running_keywords = get_running_process_keywords()

    userprofile = os.environ.get("USERPROFILE") or str(Path.home())
    localappdata = os.environ.get("LOCALAPPDATA") or os.path.join(userprofile, "AppData", "Local")
    appdata = os.environ.get("APPDATA") or os.path.join(userprofile, "AppData", "Roaming")
    windir = os.environ.get("WINDIR") or r"C:\Windows"
    programdata = os.environ.get("ProgramData") or r"C:\ProgramData"

    temp_min_age_hours = max(1, int(cfg.get("temp_min_age_hours", 48)))
    temp_min_age_days = temp_min_age_hours / 24.0

    cat_temp = ScanCategory(
        name=f"Expired Temp Files & Dumps (>{temp_min_age_hours}h old)",
        description=(
            f"Only files NOT modified in the last {temp_min_age_hours} hours are flagged so running apps "
            "and installers never break. SoftwareDistribution\\Download holds already-installed Windows Update packages."
        ),
    )
    cat_recycle = ScanCategory(
        name="Recycle Bin",
        description="Files you previously deleted. Unchecked by default — emptying permanently deletes them.",
    )
    cat_stale = ScanCategory(
        name="Stale .tmp, .dmp & Oversized .log Files",
        description=(
            f"Files older than {cfg['stale_file_days']} days (.tmp/.dmp) or diagnostic .log files over "
            f"{cfg['oversized_log_mb']} MB in inactive app/game folders. Safe to remove if apps are closed."
        ),
    )

    targets: list[tuple[str, str, bool, bool, bool]] = [
        # (folder, plain-English reason, default_safe, needs_admin, apply_age_filter)
        (
            os.path.join(localappdata, "Temp"),
            f"Old user temp files (>{temp_min_age_hours}h untouched) — safe to rebuild/remove",
            True,
            False,
            True,
        ),
        (
            os.path.join(windir, "Temp"),
            f"Old Windows temp files (>{temp_min_age_hours}h untouched) — needs Admin for full access",
            admin,
            True,
            True,
        ),
        (
            os.path.join(localappdata, "CrashDumps"),
            f"Old app crash dump files (>{temp_min_age_hours}h old) — only needed if debugging crashes",
            True,
            False,
            True,
        ),
        (
            os.path.join(windir, "Minidump"),
            f"Old Windows kernel crash minidumps (>{temp_min_age_hours}h old) — needs Admin",
            admin,
            True,
            True,
        ),
        (
            os.path.join(windir, "SoftwareDistribution", "Download"),
            "Windows Update installer cache — Windows re-downloads anything still needed",
            admin,
            True,
            False,
        ),
    ]

    total_steps = len(targets) + 2
    step = 0

    for folder, reason, default_safe, needs_admin, use_age_filter in targets:
        if cancel_event and cancel_event.is_set():
            result.cancelled = True
            break
        step += 1
        if progress_callback:
            progress_callback(step / total_steps, f"Scanning {folder}")

        if not os.path.isdir(folder):
            continue
        if _is_in_keep_list(folder, keep_lower):
            continue

        protected, _ = is_protected_path(folder)
        if protected:
            result.skipped_protected += 1
            continue
        reparse, _ = is_reparse_or_cloud(folder)
        if reparse:
            result.skipped_reparse_or_cloud += 1
            continue

        if use_age_filter:
            # Age-based temp safety: measure ONLY files older than temp_min_age_hours
            # and report how many recent active files were intentionally left alone.
            expired_bytes = 0
            expired_count = 0
            recent_skipped = 0
            latest_mtime = 0.0
            cutoff = time.time() - temp_min_age_hours * 3600.0
            stack = [folder]
            has_locked = False
            while stack:
                if cancel_event and cancel_event.is_set():
                    result.cancelled = True
                    break
                cur = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for entry in it:
                            rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                            if rp:
                                result.skipped_reparse_or_cloud += 1
                                continue
                            pr, _ = is_protected_path(entry.path)
                            if pr:
                                result.skipped_protected += 1
                                continue
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    stack.append(entry.path)
                                elif entry.is_file(follow_symlinks=False):
                                    st = entry.stat(follow_symlinks=False)
                                    if st.st_mtime > cutoff:
                                        recent_skipped += 1
                                        continue
                                    expired_bytes += int(st.st_size)
                                    expired_count += 1
                                    if st.st_mtime > latest_mtime:
                                        latest_mtime = float(st.st_mtime)
                                    # Keep individual file items for large/clean preview (capped below)
                                    if expired_count <= 200:
                                        age_h = int((time.time() - st.st_mtime) / 3600.0)
                                        cat_temp.items.append(
                                            ScanItem(
                                                item_id=make_item_id("system", entry.path),
                                                tab="system",
                                                category=cat_temp.name,
                                                path=entry.path,
                                                size_bytes=int(st.st_size),
                                                file_count=1,
                                                last_modified=float(st.st_mtime),
                                                reason=f"{reason} ({age_h}h old)",
                                                selected=default_safe and not (needs_admin and not admin),
                                                default_safe=default_safe and not (needs_admin and not admin),
                                                is_dir=False,
                                                keep_key=folder,
                                            )
                                        )
                            except OSError:
                                has_locked = True
                                result.skipped_permission += 1
                except OSError:
                    result.skipped_permission += 1

            if recent_skipped > 0:
                cat_temp.warnings.append(
                    f"Left {recent_skipped} recent file(s) (<{temp_min_age_hours}h old) untouched in {folder} for app safety."
                )
            if expired_count > 200:
                cat_temp.warnings.append(
                    f"Showing first 200 of {expired_count} expired files ({expired_bytes // (1024 * 1024)} MB total) in {folder}."
                )
            if expired_count == 0 and needs_admin and not admin:
                cat_temp.warnings.append(f"Access restricted for {folder} — use 'Restart as Administrator' to scan it.")
            continue

        stats = measure_directory(folder, cancel_event=cancel_event)
        accumulate_stats(result, stats)

        note = ""
        if needs_admin and not admin:
            note = "Run as Administrator for full access"
        elif stats.has_locked_files:
            note = "Some in-use files may be skipped during cleaning"

        if stats.size_bytes > 0 or stats.file_count > 0:
            cat_temp.items.append(
                ScanItem(
                    item_id=make_item_id("system", folder),
                    tab="system",
                    category=cat_temp.name,
                    path=folder,
                    size_bytes=stats.size_bytes,
                    file_count=stats.file_count,
                    last_modified=stats.latest_mtime or None,
                    reason=reason,
                    selected=default_safe and not (needs_admin and not admin),
                    default_safe=default_safe and not (needs_admin and not admin),
                    is_dir=True,
                    note=note,
                    keep_key=folder,
                )
            )
        elif needs_admin and not admin and stats.skipped_permission > 0:
            cat_temp.warnings.append(f"Access restricted for {folder} — use 'Restart as Administrator' to scan it.")

    # Recycle Bin preview (always unchecked by default!)
    step += 1
    if progress_callback:
        progress_callback(step / total_steps, "Checking Recycle Bin size")
    rb_size, rb_count = query_recycle_bin()
    if rb_size > 0 or rb_count > 0:
        cat_recycle.items.append(
            ScanItem(
                item_id=make_item_id("system", "shell:RecycleBinFolder"),
                tab="system",
                category=cat_recycle.name,
                path="shell:RecycleBinFolder",
                size_bytes=rb_size,
                file_count=rb_count,
                reason="Items currently in Windows Recycle Bin (emptying is permanent)",
                selected=False,
                default_safe=False,
                is_recycle_bin=True,
                note="Unchecked by default",
            )
        )

    # Stale .tmp, .dmp, and oversized .log files inside app/game folders
    step += 1
    if progress_callback:
        progress_callback(step / total_steps, "Scanning app/game folders for stale .tmp, .dmp & oversized .log files")

    stale_cutoff = time.time() - float(cfg["stale_file_days"]) * 86400.0
    oversized_bytes = int(cfg["oversized_log_mb"]) * 1024 * 1024
    already_scanned = {os.path.normcase(os.path.normpath(t[0])) for t in targets}

    search_roots = [localappdata, appdata, programdata]
    max_depth = 4
    stale_found: list[ScanItem] = []

    for root in search_roots:
        if cancel_event and cancel_event.is_set():
            result.cancelled = True
            break
        if not os.path.isdir(root):
            continue
        try:
            top_entries = list(os.scandir(root))
        except OSError:
            result.skipped_permission += 1
            continue

        for top in top_entries:
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                break
            try:
                if not top.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue

            top_norm = os.path.normcase(os.path.normpath(top.path))
            if top_norm in already_scanned:
                continue
            if is_protected_app_name(top.name):
                continue
            if _is_in_keep_list(top.path, keep_lower):
                continue

            reparse, _ = is_reparse_or_cloud(top.path, dir_entry=top)
            if reparse:
                result.skipped_reparse_or_cloud += 1
                continue
            protected, _ = is_protected_path(top.path)
            if protected:
                result.skipped_protected += 1
                continue

            # Exclude active/running apps
            app_running = _folder_matches_running_app(top.name, running_keywords)
            if app_running:
                continue

            # Bounded depth DFS inside this top-level app folder
            stack: list[tuple[str, int]] = [(top.path, 0)]
            while stack:
                if cancel_event and cancel_event.is_set():
                    result.cancelled = True
                    break
                cur_dir, depth = stack.pop()
                if depth > max_depth:
                    continue
                try:
                    with os.scandir(cur_dir) as it:
                        for entry in it:
                            if cancel_event and cancel_event.is_set():
                                result.cancelled = True
                                break
                            rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                            if rp:
                                result.skipped_reparse_or_cloud += 1
                                continue
                            pr, _ = is_protected_path(entry.path)
                            if pr:
                                result.skipped_protected += 1
                                continue
                            if _is_in_keep_list(entry.path, keep_lower):
                                continue
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    if depth < max_depth:
                                        stack.append((entry.path, depth + 1))
                                elif entry.is_file(follow_symlinks=False):
                                    _, ext = os.path.splitext(entry.name.lower())
                                    if ext not in (".tmp", ".dmp", ".log"):
                                        continue
                                    st = entry.stat(follow_symlinks=False)
                                    size = int(st.st_size)
                                    if size <= 0:
                                        continue
                                    mtime = float(st.st_mtime)
                                    reason = ""
                                    if ext in (".tmp", ".dmp") and mtime <= stale_cutoff:
                                        age_days = int((time.time() - mtime) / 86400.0)
                                        reason = f"Stale {ext} file ({age_days} days old) in inactive app folder"
                                    elif ext == ".log" and size >= oversized_bytes:
                                        reason = f"Oversized log file (>= {cfg['oversized_log_mb']} MB)"
                                    else:
                                        continue

                                    stale_found.append(
                                        ScanItem(
                                            item_id=make_item_id("system", entry.path),
                                            tab="system",
                                            category=cat_stale.name,
                                            path=entry.path,
                                            size_bytes=size,
                                            file_count=1,
                                            last_modified=mtime,
                                            reason=reason,
                                            selected=ext in (".tmp", ".dmp"),
                                            default_safe=ext in (".tmp", ".dmp"),
                                            is_dir=False,
                                            keep_key=top.name,
                                        )
                                    )
                            except OSError:
                                result.skipped_permission += 1
                except OSError:
                    result.skipped_permission += 1

    stale_found.sort(key=lambda i: i.size_bytes, reverse=True)
    cat_stale.items = stale_found[:300]

    cat_thumb = ScanCategory(
        name="Thumbnail & Icon Cache",
        description=(
            "Windows Explorer cached thumbnails & icons (thumbcache_*.db / iconcache_*.db). "
            "Safe to rebuild; unchecked by default because Explorer locks active cache files."
        ),
    )
    cat_installers = ScanCategory(
        name=f"Old Installers in Downloads (>{int(cfg.get('old_installer_days', 30))} days)",
        description=(
            "Downloaded .msi and .exe setup packages you may no longer need after installing. "
            "Always unchecked by default — review before moving to Recycle Bin."
        ),
    )
    cat_advisory = ScanCategory(
        name="Windows System Leftovers (Read-Only Info)",
        description=(
            "Large OS-managed items (Windows.old, $WinREAgent, hiberfil.sys). MaidPC NEVER deletes "
            "these directly — follow the plain-English note to remove them safely using official Windows tools."
        ),
    )

    # Thumbnail & Icon cache (%LOCALAPPDATA%\Microsoft\Windows\Explorer)
    explorer_cache_dir = os.path.join(localappdata, "Microsoft", "Windows", "Explorer")
    if os.path.isdir(explorer_cache_dir) and not _is_in_keep_list(explorer_cache_dir, keep_lower):
        try:
            for entry in os.scandir(explorer_cache_dir):
                low = entry.name.lower()
                if not (low.startswith(("thumbcache_", "iconcache_")) and low.endswith(".db")):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                if rp:
                    result.skipped_reparse_or_cloud += 1
                    continue
                pr, _ = is_protected_path(entry.path)
                if pr:
                    result.skipped_protected += 1
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    if st.st_size <= 0:
                        continue
                    cat_thumb.items.append(
                        ScanItem(
                            item_id=make_item_id("system", entry.path),
                            tab="system",
                            category=cat_thumb.name,
                            path=entry.path,
                            size_bytes=int(st.st_size),
                            file_count=1,
                            last_modified=float(st.st_mtime),
                            reason="Explorer thumbnail/icon cache — rebuilt automatically as needed",
                            selected=False,
                            default_safe=False,
                            is_dir=False,
                            note="Active caches may be locked by explorer.exe and skipped safely",
                            keep_key=entry.name,
                        )
                    )
                except OSError:
                    result.skipped_permission += 1
        except OSError:
            result.skipped_permission += 1

    # Old installer packages (.msi / .exe) in Downloads (top-level + 1 subfolder deep)
    downloads_dir = os.path.join(userprofile, "Downloads")
    installer_age_days = max(1, int(cfg.get("old_installer_days", 30)))
    installer_cutoff = time.time() - installer_age_days * 86400.0
    if os.path.isdir(downloads_dir) and not _is_in_keep_list(downloads_dir, keep_lower):
        dl_stack: list[tuple[str, int]] = [(downloads_dir, 0)]
        while dl_stack:
            cur_dl, dl_depth = dl_stack.pop()
            try:
                with os.scandir(cur_dl) as it:
                    for entry in it:
                        rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                        if rp:
                            result.skipped_reparse_or_cloud += 1
                            continue
                        pr, _ = is_protected_path(entry.path)
                        if pr:
                            result.skipped_protected += 1
                            continue
                        if _is_in_keep_list(entry.path, keep_lower):
                            continue
                        try:
                            if entry.is_dir(follow_symlinks=False) and dl_depth < 1:
                                dl_stack.append((entry.path, dl_depth + 1))
                            elif entry.is_file(follow_symlinks=False):
                                _, ext = os.path.splitext(entry.name.lower())
                                if ext not in (".msi", ".exe"):
                                    continue
                                st = entry.stat(follow_symlinks=False)
                                if st.st_mtime > installer_cutoff or st.st_size <= 0:
                                    continue
                                age_d = int((time.time() - st.st_mtime) / 86400.0)
                                cat_installers.items.append(
                                    ScanItem(
                                        item_id=make_item_id("system", entry.path),
                                        tab="system",
                                        category=cat_installers.name,
                                        path=entry.path,
                                        size_bytes=int(st.st_size),
                                        file_count=1,
                                        last_modified=float(st.st_mtime),
                                        reason=f"Old {ext} installer in Downloads ({age_d} days old) — remove if already installed",
                                        selected=False,
                                        default_safe=False,
                                        is_dir=False,
                                        note="Unchecked by default",
                                        keep_key=entry.name,
                                    )
                                )
                        except OSError:
                            result.skipped_permission += 1
            except OSError:
                result.skipped_permission += 1
    cat_installers.items.sort(key=lambda i: i.size_bytes, reverse=True)

    # Read-only Windows OS leftovers preview (Windows.old, $WinREAgent, hiberfil.sys)
    sys_drive = os.path.splitdrive(windir)[0] or "C:"
    sys_root = sys_drive + "\\"
    advisory_dirs = [
        (
            os.path.join(sys_root, "Windows.old"),
            "Previous Windows installation backup — remove safely via Settings → System → Storage → Temporary files (or Disk Cleanup).",
        ),
        (
            os.path.join(sys_root, "$WinREAgent"),
            "Leftover Windows upgrade/recovery agent folder — remove safely via Disk Cleanup (Clean up system files).",
        ),
    ]
    for apath, areason in advisory_dirs:
        if os.path.isdir(apath):
            stats = measure_directory(apath, cancel_event=cancel_event, max_entries=100_000)
            if stats.size_bytes > 0 or stats.file_count > 0:
                cat_advisory.items.append(
                    ScanItem(
                        item_id=make_item_id("system", apath),
                        tab="system",
                        category=cat_advisory.name,
                        path=apath,
                        size_bytes=stats.size_bytes,
                        file_count=stats.file_count,
                        last_modified=stats.latest_mtime or None,
                        reason=areason,
                        selected=False,
                        default_safe=False,
                        is_dir=True,
                        read_only_preview=True,
                        note="Info only — MaidPC will not delete this directly",
                    )
                )

    hiber_path = os.path.join(sys_root, "hiberfil.sys")
    try:
        if os.path.exists(hiber_path):
            hst = os.lstat(hiber_path)
            if hst.st_size > 0:
                cat_advisory.items.append(
                    ScanItem(
                        item_id=make_item_id("system", hiber_path),
                        tab="system",
                        category=cat_advisory.name,
                        path=hiber_path,
                        size_bytes=int(hst.st_size),
                        file_count=1,
                        last_modified=float(hst.st_mtime),
                        reason="Windows hibernation & Fast Startup file (usually ≈ RAM size). To disable safely: run 'powercfg /h off' in an Admin terminal.",
                        selected=False,
                        default_safe=False,
                        is_dir=False,
                        read_only_preview=True,
                        note="Info only — MaidPC will not delete this directly",
                    )
                )
    except OSError:
        pass

    for cat in (cat_temp, cat_thumb, cat_installers, cat_recycle, cat_stale, cat_advisory):
        if cat.items or cat.warnings:
            result.categories.append(cat)

    result.duration_seconds = round(time.monotonic() - start, 2)
    append_history({
        "action": "scan",
        "tab": "system",
        "items_found": result.total_items,
        "bytes_found": result.total_bytes,
        "skipped_protected": result.skipped_protected,
        "skipped_reparse_or_cloud": result.skipped_reparse_or_cloud,
        "duration_seconds": result.duration_seconds,
    })
    return result
