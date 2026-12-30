"""Corpse Finder (uninstalled app remnants) scanner.

Cross-references AppData\\Local, LocalLow, Roaming, ProgramData, and empty/stub
folders (<5 MB) in Steam\\steamapps\\common against:
  - Win32 Uninstall registry keys (HKLM, HKLM\\WOW6432Node, HKCU)
  - Installed Microsoft Store / Appx packages (Get-AppxPackage)
  - Existing folders in Program Files / Program Files (x86)
  - Steam appmanifest_*.acf files

Pure matching functions are exposed so unit tests can run safely on temp dirs.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from config import append_history, load_keep_list, load_settings
from models import ScanCategory, ScanItem, ScanResult
from safety import (
    is_protected_app_name,
    is_protected_path,
    is_reparse_or_cloud,
)
from scanners.base import (
    ProgressCallback,
    accumulate_stats,
    make_item_id,
    measure_directory,
)

try:
    import winreg  # type: ignore
except ImportError:  # pragma: no cover
    winreg = None  # type: ignore


_NOISE_WORDS = frozenset({
    "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation",
    "co", "company", "software", "studios", "studio", "games", "game",
    "interactive", "entertainment", "technologies", "technology", "tech",
    "systems", "system", "app", "application", "desktop", "client",
    "launcher", "updater", "update", "setup", "installer", "win64", "win32",
    "x64", "x86", "64bit", "32bit", "windows", "edition", "beta", "alpha",
    "stable", "release", "official", "free", "pro", "plus", "the",
})

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_VERSION_RE = re.compile(r"\b\d+(?:\.\d+)+\b")
_ACF_KV_RE = re.compile(r'"([^"]+)"\s*"([^"]*)"')
_VDF_PATH_RE = re.compile(r'"path"\s*"([^"]+)"', re.IGNORECASE)


def normalize_name(raw: str) -> str:
    """Normalize an app/folder/publisher name for fuzzy cross-referencing."""
    text = raw.strip().lower()
    text = _VERSION_RE.sub(" ", text)
    text = _NON_ALNUM_RE.sub(" ", text)
    tokens = [t for t in text.split() if t and t not in _NOISE_WORDS and not t.isdigit()]
    if not tokens:
        return "".join(ch for ch in raw.lower() if ch.isalnum())
    return " ".join(tokens)


def _compact(norm_text: str) -> str:
    return norm_text.replace(" ", "")


@dataclass
class InstalledInventory:
    """Snapshot of installed apps, folders, packages, and Steam manifests."""

    display_names: set[str] = field(default_factory=set)
    publishers: set[str] = field(default_factory=set)
    program_folders: set[str] = field(default_factory=set)
    appx_names: set[str] = field(default_factory=set)
    steam_installdirs: set[str] = field(default_factory=set)
    steam_names: set[str] = field(default_factory=set)

    @property
    def all_raw_terms(self) -> list[str]:
        combined = (
            self.display_names
            | self.publishers
            | self.program_folders
            | self.appx_names
            | self.steam_installdirs
            | self.steam_names
        )
        return [t for t in combined if t and t.strip()]

    def normalized_pool(self) -> tuple[set[str], set[str], list[str]]:
        exact: set[str] = set()
        compacts: set[str] = set()
        norm_list: list[str] = []
        for raw in self.all_raw_terms:
            n = normalize_name(raw)
            if len(n) >= 2:
                exact.add(n)
                c = _compact(n)
                if len(c) >= 3:
                    compacts.add(c)
                norm_list.append(n)
        return exact, compacts, norm_list


def parse_appmanifest(acf_text: str) -> dict[str, str]:
    """Parse key-value pairs from a Steam ``appmanifest_*.acf`` file."""
    data: dict[str, str] = {}
    for match in _ACF_KV_RE.finditer(acf_text):
        key, value = match.group(1).lower(), match.group(2)
        if key in ("appid", "name", "installdir", "stateflags"):
            data[key] = value
    return data


def _read_steam_library_paths(steam_root: str) -> list[str]:
    libs: list[str] = []
    if steam_root and os.path.isdir(steam_root):
        libs.append(os.path.normpath(steam_root))
    vdf_path = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    if os.path.isfile(vdf_path):
        try:
            text = Path(vdf_path).read_text(encoding="utf-8", errors="ignore")
            for m in _VDF_PATH_RE.finditer(text):
                p = m.group(1).replace("\\\\", "\\")
                if os.path.isdir(p):
                    libs.append(os.path.normpath(p))
        except OSError:
            pass
    # Deduplicate case-insensitively
    seen: set[str] = set()
    unique: list[str] = []
    for lib in libs:
        key = os.path.normcase(lib)
        if key not in seen:
            seen.add(key)
            unique.append(lib)
    return unique


def discover_steam_libraries() -> list[str]:
    """Locate Steam installation and all configured library folders."""
    candidates: list[str] = []
    if winreg is not None and sys.platform == "win32":
        for hive, subkey in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    for value_name in ("SteamPath", "InstallPath"):
                        try:
                            val, _ = winreg.QueryValueEx(key, value_name)
                            if val:
                                candidates.append(str(val).replace("/", "\\"))
                        except OSError:
                            continue
            except OSError:
                continue

    for fallback in (
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
        r"D:\SteamLibrary",
        r"E:\SteamLibrary",
    ):
        if os.path.isdir(fallback):
            candidates.append(fallback)

    libs: list[str] = []
    seen: set[str] = set()
    for root in candidates:
        for lib in _read_steam_library_paths(root):
            key = os.path.normcase(lib)
            if key not in seen:
                seen.add(key)
                libs.append(lib)
    return libs


def collect_steam_manifests(steam_libraries: Iterable[str]) -> tuple[set[str], set[str]]:
    """Return ``(installdirs, game_names)`` from all ``appmanifest_*.acf`` files."""
    installdirs: set[str] = set()
    names: set[str] = set()
    for lib in steam_libraries:
        steamapps = os.path.join(lib, "steamapps")
        if not os.path.isdir(steamapps):
            continue
        try:
            for entry in os.scandir(steamapps):
                if not entry.is_file(follow_symlinks=False):
                    continue
                low = entry.name.lower()
                if not (low.startswith("appmanifest_") and low.endswith(".acf")):
                    continue
                try:
                    content = Path(entry.path).read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                parsed = parse_appmanifest(content)
                if parsed.get("installdir"):
                    installdirs.add(parsed["installdir"])
                if parsed.get("name"):
                    names.add(parsed["name"])
        except OSError:
            continue
    return installdirs, names


def _collect_uninstall_registry(inv: InstalledInventory) -> None:
    if winreg is None or sys.platform != "win32":
        return
    registry_targets = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, subkey in registry_targets:
        try:
            with winreg.OpenKey(hive, subkey) as root_key:
                idx = 0
                while True:
                    try:
                        child_name = winreg.EnumKey(root_key, idx)
                        idx += 1
                    except OSError:
                        break
                    if child_name and not child_name.startswith("{"):
                        inv.display_names.add(child_name)
                    try:
                        with winreg.OpenKey(root_key, child_name) as app_key:
                            for field_name, bucket in (
                                ("DisplayName", inv.display_names),
                                ("Publisher", inv.publishers),
                            ):
                                try:
                                    val, _ = winreg.QueryValueEx(app_key, field_name)
                                    if isinstance(val, str) and val.strip():
                                        bucket.add(val.strip())
                                except OSError:
                                    pass
                            try:
                                install_loc, _ = winreg.QueryValueEx(app_key, "InstallLocation")
                                if isinstance(install_loc, str) and install_loc.strip():
                                    leaf = os.path.basename(os.path.normpath(install_loc.strip().strip('"')))
                                    if leaf:
                                        inv.program_folders.add(leaf)
                            except OSError:
                                pass
                    except OSError:
                        continue
        except OSError:
            continue


def _collect_program_files_folders(inv: InstalledInventory) -> None:
    for env_key, fallback in (
        ("ProgramFiles", r"C:\Program Files"),
        ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
    ):
        root = os.environ.get(env_key) or fallback
        if not os.path.isdir(root):
            continue
        try:
            for entry in os.scandir(root):
                if entry.is_dir(follow_symlinks=False):
                    inv.program_folders.add(entry.name)
        except OSError:
            continue


def _collect_appx_packages(inv: InstalledInventory) -> None:
    """Query local Microsoft Store / Appx packages via PowerShell (strictly offline)."""
    if sys.platform != "win32":
        return
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-AppxPackage | Select-Object Name, PackageFamilyName, Publisher | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=creationflags,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return
        parsed = json.loads(proc.stdout)
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list):
            return
        for pkg in parsed:
            if not isinstance(pkg, dict):
                continue
            name = pkg.get("Name")
            if isinstance(name, str) and name.strip():
                inv.appx_names.add(name.strip())
                # Also add short suffix after last dot (e.g. Microsoft.WindowsCalculator -> WindowsCalculator)
                if "." in name:
                    inv.appx_names.add(name.rsplit(".", 1)[-1])
            pfn = pkg.get("PackageFamilyName")
            if isinstance(pfn, str) and pfn.strip():
                inv.appx_names.add(pfn.strip())
    except Exception:
        return


def build_system_inventory(steam_libraries: Optional[list[str]] = None) -> InstalledInventory:
    inv = InstalledInventory()
    _collect_uninstall_registry(inv)
    _collect_program_files_folders(inv)
    _collect_appx_packages(inv)
    libs = steam_libraries if steam_libraries is not None else discover_steam_libraries()
    dirs, names = collect_steam_manifests(libs)
    inv.steam_installdirs.update(dirs)
    inv.steam_names.update(names)
    return inv


def evaluate_orphan_confidence(
    folder_name: str,
    folder_path: str,
    *,
    last_modified: float,
    inventory: InstalledInventory,
    keep_list: Iterable[str] = (),
    is_steam_common: bool = False,
    _cached_pool: Optional[tuple[set[str], set[str], list[str]]] = None,
) -> tuple[bool, str, str]:
    """Evaluate whether a folder looks like an uninstalled app remnant.

    Returns ``(is_orphan, confidence, reason)`` where ``confidence`` is
    ``"High"``, ``"Medium"``, or ``"Low"``.
    """
    keep_lower = {k.strip().casefold() for k in keep_list if k.strip()}
    norm_path = os.path.normcase(os.path.normpath(folder_path))
    if folder_name.strip().casefold() in keep_lower or norm_path in keep_lower:
        return False, "", "In Keep List"

    if not is_steam_common and is_protected_app_name(folder_name):
        return False, "", "Protected system/runtime folder"

    folder_norm = normalize_name(folder_name)
    folder_compact = _compact(folder_norm)
    if not folder_compact:
        return False, "", "Unrecognized empty name"

    # Special strict matching for Steam\steamapps\common
    if is_steam_common:
        steam_exact = {normalize_name(x) for x in (inventory.steam_installdirs | inventory.steam_names)}
        steam_compact = {_compact(x) for x in steam_exact if x}
        if folder_name.lower() in {d.lower() for d in inventory.steam_installdirs}:
            return False, "", "Installed Steam game manifest found"
        if folder_norm in steam_exact or folder_compact in steam_compact:
            return False, "", "Matches installed Steam game"
        return True, "High", "Empty/stub folder (<5 MB) in Steam common with no matching appmanifest_*.acf"

    exact, compacts, norm_list = _cached_pool if _cached_pool else inventory.normalized_pool()

    # Exact normalized match
    if folder_norm in exact or folder_compact in compacts:
        return False, "", "Matches installed app/publisher"

    # Substring match for meaningful names (>=4 chars)
    if len(folder_compact) >= 4:
        for term in compacts:
            if len(term) >= 4 and (folder_compact in term or term in folder_compact):
                return False, "", "Substring matches installed app/publisher"

    # Fuzzy similarity ratio check
    best_ratio = 0.0
    best_match = ""
    for candidate in norm_list:
        if abs(len(candidate) - len(folder_norm)) > max(6, len(folder_norm)):
            continue
        ratio = difflib.SequenceMatcher(None, folder_norm, candidate).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_match = candidate
        if best_ratio >= 0.85:
            return False, "", f"Fuzzy matches installed app ({best_match})"

    age_days = (time.time() - last_modified) / 86400.0 if last_modified > 0 else 999.0

    # Short / generic names stay Low confidence
    if len(folder_compact) <= 3:
        return True, "Low", "Short/generic folder name with no exact match (review carefully)"

    if best_ratio >= 0.65:
        return (
            True,
            "Medium",
            f"No exact match found (closest installed: '{best_match}', {int(best_ratio * 100)}% similar)",
        )

    if age_days < 14:
        return (
            True,
            "Medium",
            f"No matching installed app, but modified recently ({int(max(0, age_days))} days ago)",
        )

    if folder_name.startswith(".") or folder_name.lower().startswith("tmp"):
        return True, "Low", "Hidden or temporary-style folder with no matching installed app"

    return (
        True,
        "High",
        f"No matching installed Win32/Store/Program Files/Steam entry (last modified {int(age_days)} days ago)",
    )


def scan_corpses(
    *,
    settings: Optional[dict[str, Any]] = None,
    keep_list: Optional[list[str]] = None,
    inventory: Optional[InstalledInventory] = None,
    steam_libraries: Optional[list[str]] = None,
    scan_roots: Optional[list[tuple[str, str]]] = None,
    progress_callback: Optional[ProgressCallback] = None,
    cancel_event: Optional[threading.Event] = None,
) -> ScanResult:
    start = time.monotonic()
    cfg = settings if settings is not None else load_settings()
    keep_entries = keep_list if keep_list is not None else load_keep_list()
    steam_max_bytes = int(cfg.get("steam_stub_max_mb", 5)) * 1024 * 1024

    result = ScanResult(tab="remnants")

    if progress_callback:
        progress_callback(0.1, "Indexing installed Win32 apps, Store packages, Program Files & Steam manifests")

    libs = steam_libraries if steam_libraries is not None else discover_steam_libraries()
    inv = inventory if inventory is not None else build_system_inventory(libs)
    pool = inv.normalized_pool()

    userprofile = os.environ.get("USERPROFILE") or str(Path.home())
    localappdata = os.environ.get("LOCALAPPDATA") or os.path.join(userprofile, "AppData", "Local")
    locallow = os.path.join(userprofile, "AppData", "LocalLow")
    appdata = os.environ.get("APPDATA") or os.path.join(userprofile, "AppData", "Roaming")
    programdata = os.environ.get("ProgramData") or r"C:\ProgramData"

    roots: list[tuple[str, str]] = scan_roots if scan_roots is not None else [
        (localappdata, "AppData\\Local"),
        (locallow, "AppData\\LocalLow"),
        (appdata, "AppData\\Roaming"),
        (programdata, "ProgramData"),
    ]

    cat_high = ScanCategory(
        name="High-Confidence Remnants",
        description="Strong orphan candidates (uninstalled apps & Steam <5 MB stub folders). Auto-selected by default.",
    )
    cat_med = ScanCategory(
        name="Medium-Confidence Remnants",
        description="Weak/partial match or recently modified folders. Unchecked by default — review before cleaning.",
    )
    cat_low = ScanCategory(
        name="Low-Confidence Remnants",
        description="Short/generic names or hidden folders. Unchecked by default — add false positives to Keep List.",
    )

    total_roots = len(roots) + len(libs)
    step = 0

    for root_dir, label in roots:
        if cancel_event and cancel_event.is_set():
            result.cancelled = True
            return result
        step += 1
        if progress_callback:
            progress_callback(0.15 + 0.7 * (step / max(1, total_roots)), f"Checking {label} for remnants")
        if not os.path.isdir(root_dir):
            continue
        try:
            entries = list(os.scandir(root_dir))
        except OSError:
            result.skipped_permission += 1
            continue

        for entry in entries:
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                return result
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue

            reparse, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
            if reparse:
                result.skipped_reparse_or_cloud += 1
                continue

            protected, _ = is_protected_path(entry.path)
            if protected:
                result.skipped_protected += 1
                continue

            if is_protected_app_name(entry.name):
                continue

            stats = measure_directory(entry.path, cancel_event=cancel_event, max_entries=50_000)
            accumulate_stats(result, stats)

            is_orphan, confidence, reason = evaluate_orphan_confidence(
                entry.name,
                entry.path,
                last_modified=stats.latest_mtime,
                inventory=inv,
                keep_list=keep_entries,
                is_steam_common=False,
                _cached_pool=pool,
            )
            if not is_orphan:
                continue

            target_cat = cat_high if confidence == "High" else (cat_med if confidence == "Medium" else cat_low)
            target_cat.items.append(
                ScanItem(
                    item_id=make_item_id("remnants", entry.path),
                    tab="remnants",
                    category=target_cat.name,
                    path=entry.path,
                    size_bytes=stats.size_bytes,
                    file_count=stats.file_count,
                    last_modified=stats.latest_mtime or None,
                    reason=f"[{label}] {reason}",
                    confidence=confidence,
                    selected=(confidence == "High"),
                    default_safe=(confidence == "High"),
                    is_dir=True,
                    keep_key=entry.name,
                )
            )

    # Steam\steamapps\common empty/stub folders (< 5 MB)
    for lib in libs:
        if cancel_event and cancel_event.is_set():
            result.cancelled = True
            return result
        step += 1
        common_dir = os.path.join(lib, "steamapps", "common")
        if progress_callback:
            progress_callback(0.15 + 0.7 * (step / max(1, total_roots)), f"Checking Steam stubs in {common_dir}")
        if not os.path.isdir(common_dir):
            continue
        try:
            entries = list(os.scandir(common_dir))
        except OSError:
            continue

        for entry in entries:
            if cancel_event and cancel_event.is_set():
                result.cancelled = True
                return result
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            reparse, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
            if reparse:
                result.skipped_reparse_or_cloud += 1
                continue
            protected, _ = is_protected_path(entry.path)
            if protected:
                result.skipped_protected += 1
                continue
            stats = measure_directory(entry.path, cancel_event=cancel_event, max_entries=20_000)
            accumulate_stats(result, stats)
            if stats.size_bytes >= steam_max_bytes:
                continue
            is_orphan, confidence, reason = evaluate_orphan_confidence(
                entry.name,
                entry.path,
                last_modified=stats.latest_mtime,
                inventory=inv,
                keep_list=keep_entries,
                is_steam_common=True,
                _cached_pool=pool,
            )
            if not is_orphan:
                continue
            cat_high.items.append(
                ScanItem(
                    item_id=make_item_id("remnants", entry.path),
                    tab="remnants",
                    category=cat_high.name,
                    path=entry.path,
                    size_bytes=stats.size_bytes,
                    file_count=stats.file_count,
                    last_modified=stats.latest_mtime or None,
                    reason=f"[Steam\\common] {reason}",
                    confidence="High",
                    selected=True,
                    default_safe=True,
                    is_dir=True,
                    keep_key=entry.name,
                )
            )

    for cat in (cat_high, cat_med, cat_low):
        cat.items.sort(key=lambda i: i.size_bytes, reverse=True)
        if cat.items:
            result.categories.append(cat)

    result.duration_seconds = round(time.monotonic() - start, 2)
    append_history({
        "action": "scan",
        "tab": "remnants",
        "items_found": result.total_items,
        "bytes_found": result.total_bytes,
        "skipped_protected": result.skipped_protected,
        "skipped_reparse_or_cloud": result.skipped_reparse_or_cloud,
        "duration_seconds": result.duration_seconds,
    })
    return result
