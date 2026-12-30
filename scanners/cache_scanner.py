"""App & Cache Cleaner scanner (strictly read-only, caches ONLY).

Never touches passwords, cookies, history, bookmarks, extensions, user data,
itch\\apps, or game SaveGames folders.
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
    get_running_process_names,
    is_admin,
    is_any_process_running,
    is_protected_path,
    is_reparse_or_cloud,
)
from scanners.base import (
    ProgressCallback,
    accumulate_stats,
    iter_old_files,
    make_item_id,
    measure_directory,
)


def _is_kept(path: str, label: str, keep_lower: set[str]) -> bool:
    norm = os.path.normcase(os.path.normpath(path))
    return norm in keep_lower or label.strip().casefold() in keep_lower


def _discover_chromium_profiles(user_data_dir: str) -> list[str]:
    """Return profile subdirectories (Default, Profile 1, ...) inside a Chromium User Data folder."""
    profiles: list[str] = []
    if not os.path.isdir(user_data_dir):
        return profiles
    try:
        for entry in os.scandir(user_data_dir):
            if not entry.is_dir(follow_symlinks=False):
                continue
            name = entry.name
            if name == "Default" or name.startswith("Profile "):
                profiles.append(entry.path)
    except OSError:
        pass
    return profiles


def scan_caches(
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
    gpu_max_age = int(cfg.get("gpu_cache_max_age_days", 30))

    result = ScanResult(tab="caches")
    running = get_running_process_names()
    admin = is_admin()

    userprofile = os.environ.get("USERPROFILE") or str(Path.home())
    localappdata = os.environ.get("LOCALAPPDATA") or os.path.join(userprofile, "AppData", "Local")
    appdata = os.environ.get("APPDATA") or os.path.join(userprofile, "AppData", "Roaming")
    programdata = os.environ.get("ProgramData") or r"C:\ProgramData"

    cat_browser = ScanCategory(
        name="Browser Caches",
        description="Brave, Opera GX, and Chrome caches ONLY (Cache, Code Cache, GrShaderCache). Passwords, cookies, bookmarks, and history are never touched.",
    )
    cat_dev = ScanCategory(
        name="Developer & Updater Caches",
        description="pip cache, npm cache, and leftover AppData\\Local\\*-updater installer folders.",
    )
    cat_gpu = ScanCategory(
        name="GPU & Driver Shader Caches",
        description=f"Old NVIDIA DXCache (>{gpu_max_age} days), NVIDIA OTA artifacts, AMD shader caches (>30 days), and D3DSCache.",
    )
    cat_apps = ScanCategory(
        name="Desktop App Caches (Discord, VS Code, Slack)",
        description=(
            "Cached images, compiled JS, GPU shaders, and logs for Discord, VS Code, and Slack. "
            "Never touches logins, settings.json, snippets, sessions, or installed extensions."
        ),
    )
    cat_node = ScanCategory(
        name=f"Inactive node_modules (>{int(cfg.get('old_node_modules_days', 30))} days)",
        description=(
            "JavaScript/Node dependency folders inside your dev folders (Projects, source, repos, dev, code). "
            "Restorable anytime via 'npm install'. Always unchecked by default."
        ),
    )
    cat_games = ScanCategory(
        name="Game Launcher Caches (Steam, itch & Crashes)",
        description=(
            "Steam browser/HTTP caches & logs (never steamapps or userdata), itch launcher caches/logs "
            "(never itch\\apps), and Unreal/game Saved\\Crashes folders (never SaveGames)."
        ),
    )

    if progress_callback:
        progress_callback(0.1, "Scanning browser caches (Brave, Opera GX, Chrome)")

    # 1. Browser caches (strictly cache subfolders only)
    cache_leaf_names = ("Cache", "Code Cache", "GrShaderCache")
    chromium_browsers: list[tuple[str, list[str], str]] = [
        (
            "Brave",
            ["brave.exe"],
            os.path.join(localappdata, "BraveSoftware", "Brave-Browser", "User Data"),
        ),
        (
            "Chrome",
            ["chrome.exe"],
            os.path.join(localappdata, "Google", "Chrome", "User Data"),
        ),
    ]

    for browser_name, exes, user_data in chromium_browsers:
        if cancel_event and cancel_event.is_set():
            result.cancelled = True
            return result
        is_running = is_any_process_running(exes, running)
        if is_running:
            cat_browser.warnings.append(f"{browser_name} is currently running — close it before cleaning its cache.")
        for profile in _discover_chromium_profiles(user_data):
            prof_name = os.path.basename(profile)
            for leaf in cache_leaf_names:
                cpath = os.path.join(profile, leaf)
                if not os.path.isdir(cpath) or _is_kept(cpath, browser_name, keep_lower):
                    continue
                protected, _ = is_protected_path(cpath)
                if protected:
                    result.skipped_protected += 1
                    continue
                stats = measure_directory(cpath, cancel_event=cancel_event)
                accumulate_stats(result, stats)
                if stats.size_bytes <= 0:
                    continue
                cat_browser.items.append(
                    ScanItem(
                        item_id=make_item_id("caches", cpath),
                        tab="caches",
                        category=cat_browser.name,
                        path=cpath,
                        size_bytes=stats.size_bytes,
                        file_count=stats.file_count,
                        last_modified=stats.latest_mtime or None,
                        reason=f"{browser_name} ({prof_name}) {leaf} — safe to rebuild",
                        selected=not is_running,
                        default_safe=not is_running,
                        is_dir=True,
                        app_running=is_running,
                        note="Running — skipped by default" if is_running else "",
                        keep_key=browser_name,
                    )
                )

    # Opera GX (uses both Local & Roaming "Opera GX Stable")
    opera_running = is_any_process_running(["opera.exe", "opera_gx.exe"], running)
    if opera_running:
        cat_browser.warnings.append("Opera GX is currently running — close it before cleaning its cache.")
    opera_roots = [
        os.path.join(localappdata, "Opera Software", "Opera GX Stable"),
        os.path.join(appdata, "Opera Software", "Opera GX Stable"),
    ]
    for oroot in opera_roots:
        for leaf in cache_leaf_names:
            cpath = os.path.join(oroot, leaf)
            if not os.path.isdir(cpath) or _is_kept(cpath, "Opera GX", keep_lower):
                continue
            protected, _ = is_protected_path(cpath)
            if protected:
                result.skipped_protected += 1
                continue
            stats = measure_directory(cpath, cancel_event=cancel_event)
            accumulate_stats(result, stats)
            if stats.size_bytes <= 0:
                continue
            cat_browser.items.append(
                ScanItem(
                    item_id=make_item_id("caches", cpath),
                    tab="caches",
                    category=cat_browser.name,
                    path=cpath,
                    size_bytes=stats.size_bytes,
                    file_count=stats.file_count,
                    last_modified=stats.latest_mtime or None,
                    reason=f"Opera GX {leaf} — safe to rebuild",
                    selected=not opera_running,
                    default_safe=not opera_running,
                    is_dir=True,
                    app_running=opera_running,
                    note="Running — skipped by default" if opera_running else "",
                    keep_key="Opera GX",
                )
            )

    # 2. Developer caches & *-updater folders
    if progress_callback:
        progress_callback(0.35, "Scanning developer & updater caches")

    dev_targets: list[tuple[str, str, str]] = [
        (os.path.join(localappdata, "pip", "cache"), "Python pip package download cache", "pip"),
        (os.path.join(localappdata, "npm-cache"), "npm package cache (Local)", "npm-cache"),
        (os.path.join(appdata, "npm-cache"), "npm package cache (Roaming)", "npm-cache"),
    ]
    for dpath, reason, key in dev_targets:
        if cancel_event and cancel_event.is_set():
            result.cancelled = True
            return result
        if not os.path.isdir(dpath) or _is_kept(dpath, key, keep_lower):
            continue
        protected, _ = is_protected_path(dpath)
        if protected:
            result.skipped_protected += 1
            continue
        stats = measure_directory(dpath, cancel_event=cancel_event)
        accumulate_stats(result, stats)
        if stats.size_bytes > 0:
            cat_dev.items.append(
                ScanItem(
                    item_id=make_item_id("caches", dpath),
                    tab="caches",
                    category=cat_dev.name,
                    path=dpath,
                    size_bytes=stats.size_bytes,
                    file_count=stats.file_count,
                    last_modified=stats.latest_mtime or None,
                    reason=reason,
                    selected=True,
                    default_safe=True,
                    is_dir=True,
                    keep_key=key,
                )
            )

    # AppData\Local\*-updater installer folders
    try:
        for entry in os.scandir(localappdata):
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                return result
            if not entry.is_dir(follow_symlinks=False):
                continue
            if not entry.name.lower().endswith("-updater"):
                continue
            if _is_kept(entry.path, entry.name, keep_lower):
                continue
            reparse, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
            if reparse:
                result.skipped_reparse_or_cloud += 1
                continue
            protected, _ = is_protected_path(entry.path)
            if protected:
                result.skipped_protected += 1
                continue
            stats = measure_directory(entry.path, cancel_event=cancel_event)
            accumulate_stats(result, stats)
            if stats.size_bytes > 0:
                cat_dev.items.append(
                    ScanItem(
                        item_id=make_item_id("caches", entry.path),
                        tab="caches",
                        category=cat_dev.name,
                        path=entry.path,
                        size_bytes=stats.size_bytes,
                        file_count=stats.file_count,
                        last_modified=stats.latest_mtime or None,
                        reason="Cached app auto-updater installer folder",
                        selected=True,
                        default_safe=True,
                        is_dir=True,
                        keep_key=entry.name,
                    )
                )
    except OSError:
        result.skipped_permission += 1

    # 3. GPU & driver caches
    if progress_callback:
        progress_callback(0.6, "Scanning GPU & driver shader caches")

    nv_dxcache = os.path.join(localappdata, "NVIDIA", "DXCache")
    if os.path.isdir(nv_dxcache) and not _is_kept(nv_dxcache, "NVIDIA DXCache", keep_lower):
        old_files = iter_old_files(nv_dxcache, min_age_days=gpu_max_age, cancel_event=cancel_event, result=result)
        for fpath, fsize, fmtime in old_files:
            age_d = int((time.time() - fmtime) / 86400.0)
            cat_gpu.items.append(
                ScanItem(
                    item_id=make_item_id("caches", fpath),
                    tab="caches",
                    category=cat_gpu.name,
                    path=fpath,
                    size_bytes=fsize,
                    file_count=1,
                    last_modified=fmtime,
                    reason=f"Old NVIDIA DXCache shader ({age_d} days old, >{gpu_max_age} days)",
                    selected=True,
                    default_safe=True,
                    is_dir=False,
                    keep_key="NVIDIA DXCache",
                )
            )

    nv_ota = os.path.join(programdata, "NVIDIA Corporation", "NVIDIA App", "UpdateFramework", "ota-artifacts")
    if os.path.isdir(nv_ota) and not _is_kept(nv_ota, "NVIDIA ota-artifacts", keep_lower):
        stats = measure_directory(nv_ota, cancel_event=cancel_event)
        accumulate_stats(result, stats)
        if stats.size_bytes > 0:
            cat_gpu.items.append(
                ScanItem(
                    item_id=make_item_id("caches", nv_ota),
                    tab="caches",
                    category=cat_gpu.name,
                    path=nv_ota,
                    size_bytes=stats.size_bytes,
                    file_count=stats.file_count,
                    last_modified=stats.latest_mtime or None,
                    reason="NVIDIA App downloaded update/OTA artifacts",
                    selected=admin,
                    default_safe=admin,
                    is_dir=True,
                    note="" if admin else "May require Administrator to remove",
                    keep_key="NVIDIA ota-artifacts",
                )
            )

    for amd_sub in ("DxcCache", "DX9Cache"):
        amd_dir = os.path.join(localappdata, "AMD", amd_sub)
        if not os.path.isdir(amd_dir) or _is_kept(amd_dir, f"AMD {amd_sub}", keep_lower):
            continue
        old_files = iter_old_files(amd_dir, min_age_days=30, cancel_event=cancel_event, result=result)
        for fpath, fsize, fmtime in old_files:
            age_d = int((time.time() - fmtime) / 86400.0)
            cat_gpu.items.append(
                ScanItem(
                    item_id=make_item_id("caches", fpath),
                    tab="caches",
                    category=cat_gpu.name,
                    path=fpath,
                    size_bytes=fsize,
                    file_count=1,
                    last_modified=fmtime,
                    reason=f"Old AMD {amd_sub} shader ({age_d} days old, >30 days)",
                    selected=True,
                    default_safe=True,
                    is_dir=False,
                    keep_key=f"AMD {amd_sub}",
                )
            )

    d3ds = os.path.join(localappdata, "D3DSCache")
    if os.path.isdir(d3ds) and not _is_kept(d3ds, "D3DSCache", keep_lower):
        stats = measure_directory(d3ds, cancel_event=cancel_event)
        accumulate_stats(result, stats)
        if stats.size_bytes > 0:
            cat_gpu.items.append(
                ScanItem(
                    item_id=make_item_id("caches", d3ds),
                    tab="caches",
                    category=cat_gpu.name,
                    path=d3ds,
                    size_bytes=stats.size_bytes,
                    file_count=stats.file_count,
                    last_modified=stats.latest_mtime or None,
                    reason="Direct3D shader cache (rebuilt automatically)",
                    selected=False,
                    default_safe=False,
                    is_dir=True,
                    note="Active shaders are often locked by Windows/GPU driver",
                    keep_key="D3DSCache",
                )
            )

    # 4. Desktop app caches: Discord & VS Code (strictly caches/logs only)
    if progress_callback:
        progress_callback(0.75, "Scanning Discord & VS Code caches")

    app_cache_specs: list[tuple[str, list[str], str, tuple[str, ...], str]] = [
        (
            "Discord",
            ["discord.exe"],
            os.path.join(appdata, "discord"),
            ("Cache", "Code Cache", "GPUCache", "DawnCache"),
            "Discord cached media & web assets (logins and settings are never touched)",
        ),
        (
            "VS Code",
            ["code.exe"],
            os.path.join(appdata, "Code"),
            ("Cache", "CachedData", "CachedExtensions", "Code Cache", "GPUCache", "logs"),
            "VS Code cached build data & logs (User\\settings.json, snippets & extensions are never touched)",
        ),
        (
            "Slack",
            ["slack.exe"],
            os.path.join(appdata, "Slack"),
            ("Cache", "Code Cache", "GPUCache", os.path.join("Service Worker", "CacheStorage")),
            "Slack cached media & web assets (sessions, workspaces & settings are never touched)",
        ),
    ]
    for app_label, exes, base_dir, leaves, explanation in app_cache_specs:
        if not os.path.isdir(base_dir):
            continue
        is_running = is_any_process_running(exes, running)
        if is_running:
            cat_apps.warnings.append(f"{app_label} is currently running — close it before cleaning its cache.")
        for leaf in leaves:
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                return result
            apath = os.path.join(base_dir, leaf)
            if not os.path.isdir(apath) or _is_kept(apath, app_label, keep_lower):
                continue
            protected, _ = is_protected_path(apath)
            if protected:
                result.skipped_protected += 1
                continue
            stats = measure_directory(apath, cancel_event=cancel_event)
            accumulate_stats(result, stats)
            if stats.size_bytes > 0:
                cat_apps.items.append(
                    ScanItem(
                        item_id=make_item_id("caches", apath),
                        tab="caches",
                        category=cat_apps.name,
                        path=apath,
                        size_bytes=stats.size_bytes,
                        file_count=stats.file_count,
                        last_modified=stats.latest_mtime or None,
                        reason=f"{app_label} {leaf} — {explanation}",
                        selected=not is_running,
                        default_safe=not is_running,
                        is_dir=True,
                        app_running=is_running,
                        note="Running — skipped by default" if is_running else "",
                        keep_key=app_label,
                    )
                )

    # 5. Game launcher caches: Steam, itch + game Saved\Crashes (NEVER steamapps/userdata/itch\apps/SaveGames)
    if progress_callback:
        progress_callback(0.85, "Scanning game launcher caches & crash reports")

    steam_running = is_any_process_running(["steam.exe", "steamwebhelper.exe"], running)
    if steam_running:
        cat_games.warnings.append("Steam is currently running — close it before cleaning its browser/HTTP cache.")
    steam_roots = [
        os.path.join(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)", "Steam"),
        os.path.join(os.environ.get("ProgramFiles") or r"C:\Program Files", "Steam"),
        os.path.join(localappdata, "Steam"),
    ]
    seen_steam_paths: set[str] = set()
    for sroot in steam_roots:
        if not os.path.isdir(sroot):
            continue
        for rel in ("htmlcache", os.path.join("appcache", "httpcache"), "logs", "dumps"):
            spath = os.path.join(sroot, rel)
            norm_s = os.path.normcase(os.path.normpath(spath))
            if norm_s in seen_steam_paths:
                continue
            seen_steam_paths.add(norm_s)
            if not os.path.isdir(spath) or _is_kept(spath, "Steam", keep_lower):
                continue
            protected, _ = is_protected_path(spath)
            if protected:
                result.skipped_protected += 1
                continue
            stats = measure_directory(spath, cancel_event=cancel_event)
            accumulate_stats(result, stats)
            if stats.size_bytes > 0:
                cat_games.items.append(
                    ScanItem(
                        item_id=make_item_id("caches", spath),
                        tab="caches",
                        category=cat_games.name,
                        path=spath,
                        size_bytes=stats.size_bytes,
                        file_count=stats.file_count,
                        last_modified=stats.latest_mtime or None,
                        reason=f"Steam {rel} — safe web/log cache (steamapps & userdata are never touched)",
                        selected=not steam_running,
                        default_safe=not steam_running,
                        is_dir=True,
                        app_running=steam_running,
                        note="Running — skipped by default" if steam_running else "",
                        keep_key="Steam",
                    )
                )

    itch_running = is_any_process_running(["itch.exe"], running)
    if itch_running:
        cat_games.warnings.append("itch launcher is running — close it before cleaning its cache.")
    itch_root = os.path.join(appdata, "itch")
    for leaf in ("Cache", "Code Cache", "GPUCache", "GrShaderCache", "logs"):
        ipath = os.path.join(itch_root, leaf)
        if not os.path.isdir(ipath) or _is_kept(ipath, "itch", keep_lower):
            continue
        protected, _ = is_protected_path(ipath)
        if protected:
            result.skipped_protected += 1
            continue
        stats = measure_directory(ipath, cancel_event=cancel_event)
        accumulate_stats(result, stats)
        if stats.size_bytes > 0:
            cat_games.items.append(
                ScanItem(
                    item_id=make_item_id("caches", ipath),
                    tab="caches",
                    category=cat_games.name,
                    path=ipath,
                    size_bytes=stats.size_bytes,
                    file_count=stats.file_count,
                    last_modified=stats.latest_mtime or None,
                    reason=f"itch launcher {leaf} (itch\\apps is never touched)",
                    selected=not itch_running,
                    default_safe=not itch_running,
                    is_dir=True,
                    app_running=itch_running,
                    note="Running — skipped by default" if itch_running else "",
                    keep_key="itch",
                )
            )

    # Discover game Saved\Crashes folders inside %LOCALAPPDATA% (max depth 3)
    try:
        for top in os.scandir(localappdata):
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                return result
            if not top.is_dir(follow_symlinks=False):
                continue
            reparse, _ = is_reparse_or_cloud(top.path, dir_entry=top)
            if reparse:
                result.skipped_reparse_or_cloud += 1
                continue
            if _is_kept(top.path, top.name, keep_lower):
                continue
            crashes_path = os.path.join(top.path, "Saved", "Crashes")
            if os.path.isdir(crashes_path):
                protected, _ = is_protected_path(crashes_path)
                if protected:
                    result.skipped_protected += 1
                    continue
                stats = measure_directory(crashes_path, cancel_event=cancel_event)
                accumulate_stats(result, stats)
                if stats.size_bytes > 0:
                    cat_games.items.append(
                        ScanItem(
                            item_id=make_item_id("caches", crashes_path),
                            tab="caches",
                            category=cat_games.name,
                            path=crashes_path,
                            size_bytes=stats.size_bytes,
                            file_count=stats.file_count,
                            last_modified=stats.latest_mtime or None,
                            reason="Game crash reports (SaveGames is never touched)",
                            selected=True,
                            default_safe=True,
                            is_dir=True,
                            keep_key=top.name,
                        )
                    )
    except OSError:
        result.skipped_permission += 1

    # 6. Inactive node_modules inside safe user dev roots (unchecked by default)
    if progress_callback:
        progress_callback(0.92, "Scanning dev folders for inactive node_modules")

    nm_age_days = max(7, int(cfg.get("old_node_modules_days", 30)))
    nm_cutoff = time.time() - nm_age_days * 86400.0
    dev_roots = [
        os.path.join(userprofile, name)
        for name in ("Projects", "source", "repos", "dev", "code")
    ]
    seen_nm: set[str] = set()
    for droot in dev_roots:
        if not os.path.isdir(droot) or _is_kept(droot, os.path.basename(droot), keep_lower):
            continue
        protected, _ = is_protected_path(droot)
        if protected:
            continue
        stack_nm: list[tuple[str, int]] = [(droot, 0)]
        while stack_nm:
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                return result
            cur_dir, depth = stack_nm.pop()
            if depth > 4:
                continue
            try:
                with os.scandir(cur_dir) as it:
                    for entry in it:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                        if rp:
                            result.skipped_reparse_or_cloud += 1
                            continue
                        pr, _ = is_protected_path(entry.path)
                        if pr:
                            result.skipped_protected += 1
                            continue
                        if _is_kept(entry.path, entry.name, keep_lower):
                            continue
                        if entry.name.lower() == "node_modules":
                            norm_nm = os.path.normcase(os.path.normpath(entry.path))
                            if norm_nm in seen_nm:
                                continue
                            seen_nm.add(norm_nm)
                            try:
                                dir_mtime = float(entry.stat(follow_symlinks=False).st_mtime)
                            except OSError:
                                dir_mtime = 0.0
                            stats = measure_directory(entry.path, cancel_event=cancel_event, max_entries=100_000)
                            accumulate_stats(result, stats)
                            latest = max(dir_mtime, stats.latest_mtime)
                            if stats.size_bytes > 0 and latest <= nm_cutoff:
                                age_d = int((time.time() - latest) / 86400.0)
                                cat_node.items.append(
                                    ScanItem(
                                        item_id=make_item_id("caches", entry.path),
                                        tab="caches",
                                        category=cat_node.name,
                                        path=entry.path,
                                        size_bytes=stats.size_bytes,
                                        file_count=stats.file_count,
                                        last_modified=latest,
                                        reason=f"Inactive node_modules ({age_d} days old) — restore anytime with 'npm install'",
                                        selected=False,
                                        default_safe=False,
                                        is_dir=True,
                                        note="Unchecked by default",
                                        keep_key=entry.path,
                                    )
                                )
                            # Do not recurse inside node_modules
                            continue
                        if entry.name.startswith(".") or entry.name.lower() in ("venv", ".venv", "__pycache__", "dist", "build"):
                            continue
                        stack_nm.append((entry.path, depth + 1))
            except OSError:
                result.skipped_permission += 1

    cat_node.items.sort(key=lambda i: i.size_bytes, reverse=True)

    # Sort GPU items largest first and cap display to keep UI snappy
    cat_gpu.items.sort(key=lambda i: i.size_bytes, reverse=True)
    if len(cat_gpu.items) > 250:
        cat_gpu.warnings.append(f"Showing top 250 of {len(cat_gpu.items)} shader cache entries.")
        cat_gpu.items = cat_gpu.items[:250]

    for cat in (cat_browser, cat_dev, cat_gpu, cat_apps, cat_games, cat_node):
        if cat.items or cat.warnings:
            result.categories.append(cat)

    result.duration_seconds = round(time.monotonic() - start, 2)
    append_history({
        "action": "scan",
        "tab": "caches",
        "items_found": result.total_items,
        "bytes_found": result.total_bytes,
        "skipped_protected": result.skipped_protected,
        "skipped_reparse_or_cloud": result.skipped_reparse_or_cloud,
        "duration_seconds": result.duration_seconds,
    })
    return result
