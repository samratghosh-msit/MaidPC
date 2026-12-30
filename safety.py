"""Safety guardrails for MaidPC.

Enforces:
- Hard-coded protected OS, personal, browser-credential, and game-save denylist.
- Windows reparse-point, symlink, junction, and Cloud Files placeholder checks.
- Process running detection via psutil (with graceful fallback).
- Optional UAC elevation helper and Windows Explorer reveal helper.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Optional

from models import DriveInfo

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore

# ---------------------------------------------------------------------------
# Windows file attribute & reparse-tag constants (winnt.h)
# ---------------------------------------------------------------------------
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
FILE_ATTRIBUTE_PINNED = 0x00080000
FILE_ATTRIBUTE_UNPINNED = 0x00100000

CLOUD_OR_REPARSE_ATTR_MASK = (
    FILE_ATTRIBUTE_REPARSE_POINT
    | FILE_ATTRIBUTE_OFFLINE
    | FILE_ATTRIBUTE_RECALL_ON_OPEN
    | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)

IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003   # Junction
IO_REPARSE_TAG_SYMLINK = 0xA000000C       # Symbolic link
IO_REPARSE_TAG_CLOUD_HIGH = 0x90000000    # High 16 bits for IO_REPARSE_TAG_CLOUD*
IO_REPARSE_TAG_ONEDRIVE = 0x80000021      # Legacy OneDrive placeholder tag

# ---------------------------------------------------------------------------
# Hard-coded denylists
# ---------------------------------------------------------------------------

# Protected package/app tokens (Microsoft Edge, EdgeWebView2, Store, runtimes, Xbox)
PROTECTED_APP_TOKENS: tuple[str, ...] = (
    "microsoft edge",
    "edgewebview",
    "edgewebview2",
    "edgecore",
    "edgeupdate",
    "microsoft store",
    "windowsstore",
    "desktopappinstaller",
    "vclibs",
    "windowsappruntime",
    "gamingservices",
    "xbox",
    "microsoft.windows",
    "microsoft.ui",
    "microsoft.net",
    "microsoft.directx",
    "microsoft.services.store",
)

# Protected path segments (case-insensitive)
PROTECTED_GAME_SAVE_SEGMENTS: frozenset[str] = frozenset({
    "savegames",
    "saved games",
    "gamesaves",
})

PROTECTED_FILE_EXTENSIONS: frozenset[str] = frozenset({
    ".sav",
    ".sol",
})

# Browser sensitive filenames / directory names (never scan or delete)
PROTECTED_BROWSER_NAMES: frozenset[str] = frozenset({
    "login data",
    "login data for account",
    "cookies",
    "cookies-journal",
    "bookmarks",
    "bookmarks.bak",
    "history",
    "history-journal",
    "web data",
    "web data-journal",
    "local state",
    "extensions",
    "local extension settings",
    "sync extension settings",
    "sync data",
    "preferences",
    "secure preferences",
    "sessions",
    "top sites",
    "favicons",
    "visited links",
    "passwords.sqlite",
    "cookies.sqlite",
    "places.sqlite",
    "key4.db",
    "logins.json",
    "cert9.db",
    "formhistory.sqlite",
    "extension-preferences.json",
    "indexeddb",
    "local storage",
})

# Directory names inside user profile that are strictly protected personal folders
PERSONAL_FOLDER_NAMES: tuple[str, ...] = (
    "Documents",
    "Pictures",
    "Videos",
    "Desktop",
    "OneDrive",
    "CrossDevice",
    "Music",
    "Saved Games",
    "Contacts",
    "Favorites",
)

# Protected Windows & Microsoft Edge / Store / Xbox subtrees under AppData / ProgramData
PROTECTED_APPDATA_SUBPATHS: tuple[str, ...] = (
    r"Microsoft\Edge",
    r"Microsoft\EdgeCore",
    r"Microsoft\EdgeUpdate",
    r"Microsoft\EdgeWebView",
    r"Microsoft\Windows\Shell",
    r"Microsoft\Windows\Start Menu",
    r"Microsoft\Windows\Themes",
    r"Microsoft\Windows\CloudStore",
    r"Microsoft\Windows\PowerShell",
    r"Microsoft\Credentials",
    r"Microsoft\Crypto",
    r"Microsoft\Protect",
    r"Microsoft\Vault",
    r"Microsoft\GamingServices",
    r"Microsoft\XboxLive",
    r"Microsoft\IdentityCache",
    r"Microsoft\TokenBroker",
    r"Microsoft\OneAuth",
    r"ConnectedDevicesPlatform",
)

# Folders that belong to OS / runtimes and must never be flagged as orphaned remnants
SYSTEM_RESERVED_FOLDER_NAMES: frozenset[str] = frozenset({
    "microsoft",
    "windows",
    "windowsapps",
    "windows defender",
    "windows nt",
    "windows security",
    "windows media player",
    "windows photo viewer",
    "windows powershell",
    "common files",
    "reference assemblies",
    "packages",
    "temp",
    "tmp",
    "programs",
    "crashdumps",
    "d3dscache",
    "connecteddevicesplatform",
    "comms",
    "diagnostics",
    "elevateddiagnostics",
    "history",
    "inetcache",
    "inetcookies",
    "publishers",
    "virtualstore",
    "fontcache",
    "squirreltemp",
    "package cache",
    "usoshared",
    "usoprivate",
    "software distribution",
    "softwaredistribution",
    "regid.1991-06.com.microsoft",
    "ssh",
    "steam",
    "valve",
    "nvidia",
    "nvidia corporation",
    "amd",
    "intel",
    "realtek",
    "google",
    "mozilla",
    "brave",
    "bravesoftware",
    "opera software",
    "discord",
    "microsoft edge",
    "edgewebview2",
    "vclibs",
    "windowsappruntime",
    "gamingservices",
    "xbox",
    "onedrive",
    "crossdevice",
    "application data",
    "local settings",
    "cookies",
    "recent",
    "sendto",
    "templates",
    "nethood",
    "printhood",
    "start menu",
    "my documents",
    "desktop",
    "downloads",
    "documents",
    "pictures",
    "videos",
    "music",
})


def normalize_path(path: str | os.PathLike[str]) -> str:
    """Normalize a Windows path without resolving symlinks/junctions."""
    text = os.fspath(path)
    if text.startswith("shell:"):
        return text
    # Strip extended-length prefix for consistent comparison
    if text.startswith("\\\\?\\"):
        text = text[4:]
    return os.path.normcase(os.path.normpath(os.path.abspath(text)))


def _is_under(candidate_norm: str, root_norm: str) -> bool:
    """Return True if candidate_norm is equal to or strictly inside root_norm."""
    if not root_norm:
        return False
    if candidate_norm == root_norm:
        return True
    sep = os.sep
    prefix = root_norm if root_norm.endswith(sep) else root_norm + sep
    return candidate_norm.startswith(prefix)


def get_protected_roots() -> list[str]:
    """Build normalized list of hard-coded protected OS and personal root directories."""
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
    progfiles = os.environ.get("ProgramFiles") or r"C:\Program Files"
    progfiles_x86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    userprofile = os.environ.get("USERPROFILE") or str(Path.home())
    localappdata = os.environ.get("LOCALAPPDATA") or os.path.join(userprofile, "AppData", "Local")
    locallow = os.path.join(userprofile, "AppData", "LocalLow")
    appdata = os.environ.get("APPDATA") or os.path.join(userprofile, "AppData", "Roaming")
    programdata = os.environ.get("ProgramData") or r"C:\ProgramData"

    roots: list[str] = [
        os.path.join(windir, "System32"),
        os.path.join(windir, "WinSxS"),
        os.path.join(windir, "SysWOW64"),
        os.path.join(windir, "Installer"),
        os.path.join(windir, "servicing"),
        os.path.join(windir, "SystemApps"),
        os.path.join(progfiles, "WindowsApps"),
        os.path.join(progfiles, "Microsoft", "Edge"),
        os.path.join(progfiles, "Microsoft", "EdgeCore"),
        os.path.join(progfiles, "Microsoft", "EdgeUpdate"),
        os.path.join(progfiles, "Microsoft", "EdgeWebView"),
        os.path.join(progfiles_x86, "Microsoft", "Edge"),
        os.path.join(progfiles_x86, "Microsoft", "EdgeCore"),
        os.path.join(progfiles_x86, "Microsoft", "EdgeUpdate"),
        os.path.join(progfiles_x86, "Microsoft", "EdgeWebView"),
    ]

    # Personal folders inside user profile
    for name in PERSONAL_FOLDER_NAMES:
        roots.append(os.path.join(userprofile, name))

    # Any OneDrive / CrossDevice env roots if relocated
    for env_key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        val = os.environ.get(env_key)
        if val:
            roots.append(val)

    # Protected Microsoft / Edge / credential subtrees inside AppData / ProgramData
    for base in (localappdata, locallow, appdata, programdata):
        for sub in PROTECTED_APPDATA_SUBPATHS:
            roots.append(os.path.join(base, sub))

    # itch installed games directory must NEVER be touched
    roots.append(os.path.join(appdata, "itch", "apps"))

    # VS Code user settings, snippets, keybindings, and state must NEVER be touched
    roots.append(os.path.join(appdata, "Code", "User"))
    roots.append(os.path.join(userprofile, ".vscode", "extensions"))

    # Discord user config / session data must NEVER be touched
    for sub in ("Local Storage", "Session Storage", "IndexedDB", "Network", "Cookies", "settings.json"):
        roots.append(os.path.join(appdata, "discord", sub))

    # Slack user config / session data must NEVER be touched
    for sub in ("Local Storage", "Session Storage", "IndexedDB", "Network", "Cookies", "storage", "local-settings.json"):
        roots.append(os.path.join(appdata, "Slack", sub))

    # Steam user data (screenshots, saves, local config) must NEVER be touched by cache cleaners
    for prog_root in (progfiles_x86, progfiles):
        roots.append(os.path.join(prog_root, "Steam", "userdata"))
        roots.append(os.path.join(prog_root, "Steam", "config"))

    deduped: list[str] = []
    seen: set[str] = set()
    for r in roots:
        norm = normalize_path(r)
        if norm not in seen:
            seen.add(norm)
            deduped.append(norm)
    return deduped


def _has_protected_browser_segment(path_str: str) -> bool:
    """Return True if path points to sensitive browser user data (never caches)."""
    lower = path_str.replace("/", "\\").lower()
    browser_markers = (
        "\\brave-browser\\",
        "\\opera software\\",
        "\\google\\chrome\\",
        "\\microsoft\\edge\\",
        "\\mozilla\\firefox\\",
    )
    if not any(marker in lower for marker in browser_markers):
        return False

    # Allow explicit cache folder names ONLY if no sensitive segment appears inside
    parts = [p for p in lower.split("\\") if p]
    for part in parts:
        if part in PROTECTED_BROWSER_NAMES:
            return True
    return False


def _has_game_save_segment(path_str: str) -> bool:
    """Return True if path refers to game save folders or protected save extensions."""
    lower = path_str.replace("/", "\\").lower()
    parts = [p for p in lower.split("\\") if p]
    if not parts:
        return False
    # Explicitly catch Saved\SaveGames and any SaveGames / GameSaves folder
    for part in parts:
        if part in PROTECTED_GAME_SAVE_SEGMENTS:
            return True
    for i in range(len(parts) - 1):
        if parts[i] == "saved" and parts[i + 1] in ("savegames", "saves"):
            return True
    _, ext = os.path.splitext(parts[-1])
    if ext in PROTECTED_FILE_EXTENSIONS:
        return True
    return False


def _has_protected_package_segment(path_str: str) -> bool:
    """Protect Microsoft Store, EdgeWebView2, VCLibs, WindowsAppRuntime, GamingServices, Xbox."""
    lower = path_str.replace("/", "\\").lower()
    parts = [p for p in lower.split("\\") if p]
    for part in parts:
        if part.startswith(("microsoft.vclibs", "microsoft.windowsappruntime",
                            "microsoft.gamingservices", "microsoft.windowsstore",
                            "microsoft.xbox", "microsoft.desktopappinstaller",
                            "microsoft.microsoftedge", "microsoft.edgewebview")):
            return True
        if part in ("gamingservices", "windowsappruntime", "vclibs", "edgewebview2"):
            return True
    return False


def is_protected_path(
    path: str | os.PathLike[str],
    extra_roots: Optional[Iterable[str]] = None,
) -> tuple[bool, str]:
    """Check whether ``path`` is forbidden by MaidPC's safety denylist.

    Returns ``(is_protected, reason)``.
    """
    text = os.fspath(path)
    if not text:
        return True, "Empty path"
    if text == "shell:RecycleBinFolder":
        return False, ""

    norm = normalize_path(text)

    # Protect drive roots themselves (e.g., C:\)
    drive, tail = os.path.splitdrive(norm)
    if drive and tail in ("", "\\", "/"):
        return True, "Drive root is protected"

    # Protect the user profile root itself
    userprofile_norm = normalize_path(os.environ.get("USERPROFILE") or str(Path.home()))
    if norm == userprofile_norm:
        return True, "User profile root is protected"

    # Hard-coded OS, personal, Edge, credential, and itch\apps roots
    for root in get_protected_roots():
        if _is_under(norm, root):
            return True, f"Protected path ({root})"

    if extra_roots:
        for root in extra_roots:
            if _is_under(norm, normalize_path(root)):
                return True, f"Protected path ({root})"

    # CrossDevice anywhere in path (Phone Link virtual mount)
    parts_lower = [p.lower() for p in norm.split("\\") if p]
    if "crossdevice" in parts_lower:
        return True, "Phone Link CrossDevice folder is protected"

    # Steam userdata/config on ANY drive (screenshots, saves, local config) are never touched
    for i in range(len(parts_lower) - 1):
        if parts_lower[i] == "steam" and parts_lower[i + 1] in ("userdata", "config"):
            return True, "Steam user data/config is protected"

    # Game saves
    if _has_game_save_segment(norm):
        return True, "Game save file or directory is protected"

    # Browser credentials / cookies / bookmarks / history / extensions
    if _has_protected_browser_segment(norm):
        return True, "Sensitive browser user data is protected"

    # Critical UWP/Store/Xbox/Runtime packages
    if _has_protected_package_segment(norm):
        return True, "Protected Windows/Store/Xbox runtime package"

    return False, ""


def is_protected_app_name(name: str) -> bool:
    """Return True if an app or folder name matches a protected Windows component."""
    lower = name.strip().lower()
    if not lower:
        return True
    if lower in SYSTEM_RESERVED_FOLDER_NAMES:
        return True
    return any(tok in lower for tok in PROTECTED_APP_TOKENS)


# ---------------------------------------------------------------------------
# Reparse point & Windows Cloud Files protection
# ---------------------------------------------------------------------------

def _get_win32_attributes(path: str) -> Optional[int]:
    """Query Win32 file attributes without following symlinks/junctions."""
    if sys.platform != "win32":
        return None
    try:
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs == INVALID_FILE_ATTRIBUTES:
            return None
        return int(attrs)
    except Exception:
        return None


def check_reparse_or_cloud_attrs(
    st_file_attributes: int,
    st_reparse_tag: int = 0,
) -> tuple[bool, str]:
    """Pure attribute check (easy to unit-test without creating OS placeholders).

    Returns ``(should_skip, reason)``.
    """
    if st_reparse_tag:
        if st_reparse_tag == IO_REPARSE_TAG_MOUNT_POINT:
            return True, "Directory junction (reparse point)"
        if st_reparse_tag == IO_REPARSE_TAG_SYMLINK:
            return True, "Symbolic link"
        if (st_reparse_tag & 0xFFFF0000) == IO_REPARSE_TAG_CLOUD_HIGH or st_reparse_tag == IO_REPARSE_TAG_ONEDRIVE:
            return True, "Windows Cloud Files placeholder"

    if st_file_attributes & FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS:
        return True, "Cloud placeholder (recall on data access)"
    if st_file_attributes & FILE_ATTRIBUTE_RECALL_ON_OPEN:
        return True, "Cloud placeholder (recall on open)"
    if st_file_attributes & FILE_ATTRIBUTE_OFFLINE:
        return True, "Offline/cloud file"
    if st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT:
        return True, "Reparse point (symlink/junction/cloud)"
    return False, ""


def is_reparse_or_cloud(path: str | os.PathLike[str], dir_entry: Optional[os.DirEntry[str]] = None) -> tuple[bool, str]:
    """Return ``(True, reason)`` if ``path`` is a symlink, junction, or cloud placeholder."""
    text = os.fspath(path)
    try:
        if dir_entry is not None:
            if dir_entry.is_symlink():
                return True, "Symbolic link"
            st = dir_entry.stat(follow_symlinks=False)
        else:
            st = os.lstat(text)
    except OSError:
        # If stat fails on a weird link, skip defensively when Win32 says reparse/cloud
        attrs = _get_win32_attributes(text)
        if attrs is not None:
            return check_reparse_or_cloud_attrs(attrs, 0)
        return False, ""

    if stat.S_ISLNK(st.st_mode):
        return True, "Symbolic link"

    attrs = getattr(st, "st_file_attributes", 0) or 0
    reparse_tag = getattr(st, "st_reparse_tag", 0) or 0

    skip, reason = check_reparse_or_cloud_attrs(attrs, reparse_tag)
    if skip:
        return True, reason

    # Double-check via Win32 API when os.lstat didn't surface reparse attributes
    if sys.platform == "win32" and not attrs:
        win_attrs = _get_win32_attributes(text)
        if win_attrs is not None:
            return check_reparse_or_cloud_attrs(win_attrs, reparse_tag)

    return False, ""


def is_inside_reparse_ancestor(path: str | os.PathLike[str], stop_at: Optional[str] = None) -> tuple[bool, str]:
    """Check whether any ancestor of ``path`` up to ``stop_at`` (or drive root) is a reparse/cloud folder."""
    current = Path(os.path.abspath(os.fspath(path)))
    stop_norm = normalize_path(stop_at) if stop_at else None

    for candidate in (current, *current.parents):
        skip, reason = is_reparse_or_cloud(candidate)
        if skip:
            return True, reason
        if stop_norm and normalize_path(candidate) == stop_norm:
            break
    return False, ""


# ---------------------------------------------------------------------------
# Process detection (for skipping active apps/browsers)
# ---------------------------------------------------------------------------

def get_running_process_names() -> set[str]:
    """Return lowercase executable names of currently running processes."""
    names: set[str] = set()
    if psutil is not None:
        try:
            for proc in psutil.process_iter(["name"]):
                name = proc.info.get("name")
                if name:
                    names.add(name.lower())
        except Exception:
            pass
    return names


def is_any_process_running(exe_names: Iterable[str], running_set: Optional[set[str]] = None) -> bool:
    current = running_set if running_set is not None else get_running_process_names()
    return any(n.lower() in current for n in exe_names)


def get_running_process_keywords() -> set[str]:
    """Return simplified lowercase process name stems for heuristic active-app exclusion."""
    stems: set[str] = set()
    for name in get_running_process_names():
        stem = name[:-4] if name.endswith(".exe") else name
        if len(stem) >= 3:
            stems.add(stem)
    return stems


# ---------------------------------------------------------------------------
# Admin / elevation, drive space, and Explorer helpers
# ---------------------------------------------------------------------------

def is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def restart_as_admin() -> bool:
    """Relaunch MaidPC elevated via UAC ShellExecuteW ``runas``.

    Returns True if elevation launch succeeded (caller should exit current window).
    """
    if sys.platform != "win32":
        return False
    try:
        if getattr(sys, "frozen", False):
            executable = sys.executable
            params = ""
        else:
            executable = sys.executable
            script = os.path.abspath(sys.argv[0])
            params = f'"{script}"'
        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, params, None, 1)
        return int(ret) > 32
    except Exception:
        return False


def detect_drive_media_type(drive: str = "C:\\") -> str:
    """Detect whether a Windows volume resides on an SSD or HDD via Win32 IOCTL.

    Uses ``IOCTL_STORAGE_QUERY_PROPERTY`` (``StorageDeviceSeekPenaltyProperty``).
    Strictly read-only and offline; returns ``"SSD"``, ``"HDD"``, or ``"Unknown"``.
    """
    if sys.platform != "win32":
        return "Unknown"
    letter = (drive.strip()[:1] or "C").upper()
    volume_path = f"\\\\.\\{letter}:"

    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_WRITE = 0x00000002
    OPEN_EXISTING = 3
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400

    class _STORAGE_PROPERTY_QUERY(ctypes.Structure):
        _fields_ = [
            ("PropertyId", ctypes.c_uint32),
            ("QueryType", ctypes.c_uint32),
            ("AdditionalParameters", ctypes.c_byte * 1),
        ]

    class _DEVICE_SEEK_PENALTY_DESCRIPTOR(ctypes.Structure):
        _fields_ = [
            ("Version", ctypes.c_uint32),
            ("Size", ctypes.c_uint32),
            ("IncursSeekPenalty", ctypes.c_ubyte),
        ]

    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateFileW.restype = ctypes.c_void_p
        handle = kernel32.CreateFileW(
            volume_path,
            0,  # Metadata query only — no raw data access needed (works without admin!)
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if not handle or handle == INVALID_HANDLE_VALUE:
            # Retry with GENERIC_READ if available
            handle = kernel32.CreateFileW(
                volume_path,
                GENERIC_READ,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                None,
                OPEN_EXISTING,
                0,
                None,
            )
            if not handle or handle == INVALID_HANDLE_VALUE:
                return "Unknown"

        try:
            query = _STORAGE_PROPERTY_QUERY()
            query.PropertyId = 7  # StorageDeviceSeekPenaltyProperty
            query.QueryType = 0   # PropertyStandardQuery

            desc = _DEVICE_SEEK_PENALTY_DESCRIPTOR()
            bytes_returned = ctypes.c_uint32(0)

            ok = kernel32.DeviceIoControl(
                ctypes.c_void_p(handle),
                IOCTL_STORAGE_QUERY_PROPERTY,
                ctypes.byref(query),
                ctypes.sizeof(query),
                ctypes.byref(desc),
                ctypes.sizeof(desc),
                ctypes.byref(bytes_returned),
                None,
            )
            if ok and bytes_returned.value >= ctypes.sizeof(desc):
                return "HDD" if desc.IncursSeekPenalty else "SSD"
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass
    return "Unknown"


def get_drive_info(drive: str = "C:\\") -> DriveInfo:
    try:
        usage = shutil.disk_usage(drive)
        return DriveInfo(
            drive=drive.rstrip("\\") or "C:",
            total_bytes=int(usage.total),
            used_bytes=int(usage.used),
            free_bytes=int(usage.free),
            media_type=detect_drive_media_type(drive),
        )
    except OSError:
        return DriveInfo(
            drive=drive.rstrip("\\") or "C:",
            total_bytes=0,
            used_bytes=0,
            free_bytes=0,
            media_type="Unknown",
        )


# ---------------------------------------------------------------------------
# Opt-in Windows Task Scheduler helper (NEVER auto-enabled)
# ---------------------------------------------------------------------------

SCHEDULE_TASK_NAME = "MaidPC_AutoClean"


def build_schedule_command(frequency: str = "WEEKLY", start_time: str = "03:00") -> list[str]:
    """Return the exact ``schtasks`` command used when the user explicitly opts into scheduling."""
    freq = "DAILY" if frequency.upper() == "DAILY" else "WEEKLY"
    hhmm = start_time.strip() if len(start_time.strip()) == 5 and ":" in start_time else "03:00"
    if getattr(sys, "frozen", False):
        task_run = f'"{sys.executable}" --auto-clean'
    else:
        script = os.path.abspath(os.path.join(os.path.dirname(__file__), "app.py"))
        task_run = f'"{sys.executable}" "{script}" --auto-clean'
    cmd = [
        "schtasks.exe",
        "/Create",
        "/F",
        "/SC", freq,
        "/TN", SCHEDULE_TASK_NAME,
        "/TR", task_run,
        "/ST", hhmm,
    ]
    if freq == "WEEKLY":
        cmd.extend(["/D", "SUN"])
    return cmd


def get_schedule_status() -> tuple[bool, str]:
    """Check whether the optional MaidPC Task Scheduler entry exists."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["schtasks.exe", "/Query", "/TN", SCHEDULE_TASK_NAME, "/FO", "LIST"],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=creationflags,
        )
        if proc.returncode == 0:
            next_run = ""
            for line in proc.stdout.splitlines():
                if "Next Run Time" in line:
                    next_run = line.split(":", 1)[-1].strip()
                    break
            return True, f"Scheduled ({next_run})" if next_run else "Scheduled"
    except Exception:
        pass
    return False, "Not scheduled (no background tasks)"


def create_scheduled_task(frequency: str = "WEEKLY", start_time: str = "03:00") -> tuple[bool, str]:
    """Explicitly create the opt-in Task Scheduler entry for safe Recycle Bin auto-clean."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    cmd = build_schedule_command(frequency, start_time)
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, creationflags=creationflags)
        if proc.returncode == 0:
            return True, f"Created {frequency.lower()} safe-clean task at {start_time}."
        return False, (proc.stderr or proc.stdout).strip() or "Failed to create task."
    except Exception as exc:
        return False, str(exc)


def delete_scheduled_task() -> tuple[bool, str]:
    """Remove the opt-in Task Scheduler entry."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["schtasks.exe", "/Delete", "/TN", SCHEDULE_TASK_NAME, "/F"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=creationflags,
        )
        if proc.returncode == 0:
            return True, "Scheduled task removed."
        return False, (proc.stderr or proc.stdout).strip() or "Task not found."
    except Exception as exc:
        return False, str(exc)


def open_in_explorer(path: str) -> None:
    """Reveal a file or open a folder in Windows File Explorer."""
    if path == "shell:RecycleBinFolder":
        try:
            os.startfile("shell:RecycleBinFolder")  # type: ignore[attr-defined]
        except Exception:
            pass
        return

    target = os.path.abspath(path)
    if not os.path.exists(target):
        parent = os.path.dirname(target)
        if os.path.isdir(parent):
            subprocess.Popen(["explorer.exe", parent])
        return

    if os.path.isfile(target):
        subprocess.Popen(["explorer.exe", f"/select,{target}"])
    else:
        subprocess.Popen(["explorer.exe", target])


# ---------------------------------------------------------------------------
# Recycle Bin read-only preview (Win32 Shell API)
# ---------------------------------------------------------------------------

class _SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("i64Size", ctypes.c_int64),
        ("i64NumItems", ctypes.c_int64),
    ]


def query_recycle_bin(root_path: Optional[str] = None) -> tuple[int, int]:
    """Return ``(size_bytes, item_count)`` in the Windows Recycle Bin (read-only)."""
    if sys.platform != "win32":
        return 0, 0
    try:
        info = _SHQUERYRBINFO()
        info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
        hr = ctypes.windll.shell32.SHQueryRecycleBinW(root_path, ctypes.byref(info))
        if hr == 0:
            return max(0, int(info.i64Size)), max(0, int(info.i64NumItems))
    except Exception:
        pass
    return 0, 0


def empty_recycle_bin() -> tuple[bool, str]:
    """Empty the Windows Recycle Bin with no confirmation dialog, progress UI, or sound."""
    if sys.platform != "win32":
        return False, "Unsupported OS"
    SHERB_NOCONFIRMATION = 0x00000001
    SHERB_NOPROGRESSUI = 0x00000002
    SHERB_NOSOUND = 0x00000004
    flags = SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
    try:
        hr = ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, flags)
        # S_OK = 0; E_UNEXPECTED (already empty) = -2147418113 (0x8000FFFF)
        if hr == 0 or (hr & 0xFFFFFFFF) == 0x8000FFFF:
            return True, "Recycle Bin emptied"
        return False, f"Windows returned HRESULT 0x{hr & 0xFFFFFFFF:08X}"
    except Exception as exc:
        return False, str(exc)
