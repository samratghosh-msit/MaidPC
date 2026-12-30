"""Visual disk space map (treemap) scanner & squarified layout engine.

Strictly read-only. Skips symlinks, junctions, and Windows Cloud Files
placeholders so virtual cloud files never inflate reported local usage.
"""

from __future__ import annotations

import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Optional

from models import TreemapNode
from safety import is_reparse_or_cloud

ProgressCallback = Callable[[float, str], None]


@dataclass
class TreemapScanResult:
    root: Optional[TreemapNode]
    folder: str
    ext_bytes: dict[str, int] = field(default_factory=dict)
    skipped_reparse_or_cloud: int = 0
    skipped_permission: int = 0
    duration_seconds: float = 0.0
    cancelled: bool = False
    error: str = ""


_KNOWN_PATH_EXPLANATIONS: tuple[tuple[str, str], ...] = (
    ("\\nvidia\\dxcache", "NVIDIA DirectX shader cache. Safe to clear old entries; rebuilt automatically on game launch."),
    ("\\nvidia corporation\\nvidia app\\updateframework\\ota-artifacts", "NVIDIA App downloaded installer/OTA artifacts. Safe to remove after driver updates."),
    ("\\amd\\dxccache", "AMD shader cache. Safe to clear old entries; rebuilt on next launch."),
    ("\\amd\\dx9cache", "AMD DirectX 9 shader cache. Safe to clear old entries; rebuilt on next launch."),
    ("\\d3dscache", "Windows Direct3D shader cache. Rebuilt automatically (active shaders may be locked)."),
    ("\\softwaredistribution\\download", "Windows Update downloaded installers. Windows re-downloads anything still needed."),
    ("\\windows.old", "Previous Windows installation backup. Remove safely via Disk Cleanup / Settings → Storage."),
    ("\\$winreagent", "Windows upgrade/recovery agent leftovers. Remove safely via Disk Cleanup."),
    ("hiberfil.sys", "Hibernation & Fast Startup file (≈ RAM size). Disable safely with 'powercfg /h off' (Admin)."),
    ("\\crashdumps", "Application crash dump files. Only useful if actively debugging crashes."),
    ("\\windows\\minidump", "Windows kernel crash minidumps. Safe to remove if not troubleshooting BSODs."),
    ("\\appdata\\local\\temp", "User temporary files. Files older than 48h are generally safe to remove."),
    ("\\windows\\temp", "System temporary files. Files older than 48h are generally safe to remove."),
    ("\\pip\\cache", "Python pip downloaded package cache. Safe to clear; pip re-downloads when needed."),
    ("\\npm-cache", "npm downloaded package cache. Safe to clear; npm re-downloads when needed."),
    ("\\node_modules", "JavaScript dependencies. Safe to delete for inactive projects; restore with 'npm install'."),
    ("\\discord\\cache", "Discord media cache. Safe to clear; does not touch logins or messages."),
    ("\\discord\\code cache", "Discord compiled JS cache. Safe to clear; rebuilt automatically."),
    ("\\code\\cacheddata", "VS Code compiled cache data. Does not touch settings.json or extensions."),
    ("\\code\\cache", "VS Code cache. Does not touch settings.json or extensions."),
    ("\\slack\\cache", "Slack media cache. Safe to clear; does not touch workspaces or logins."),
    ("\\steam\\htmlcache", "Steam built-in browser cache. Does not touch games or userdata."),
    ("\\steam\\appcache\\httpcache", "Steam store/HTTP cache. Does not touch games or userdata."),
    ("\\itch\\apps", "PROTECTED: Installed itch.io games! Never delete this folder."),
    ("\\savegames", "PROTECTED: Game save files! Never delete this folder."),
    ("\\windows\\system32", "PROTECTED: Core Windows OS directory. Never modify or delete."),
    ("\\windows\\winsxs", "PROTECTED: Windows component store. Never delete directly."),
)


def explain_known_path(path: str) -> str:
    """Return a plain-English explanation for well-known Windows/app cache or protected paths."""
    lower = path.replace("/", "\\").lower()
    for marker, text in _KNOWN_PATH_EXPLANATIONS:
        if marker in lower:
            return text
    return ""


@dataclass
class TreemapRect:
    node: TreemapNode
    x: float
    y: float
    w: float
    h: float


def scan_treemap(
    root_folder: str,
    *,
    max_depth: int = 4,
    max_children_per_node: int = 40,
    max_entries: int = 250_000,
    progress_callback: Optional[ProgressCallback] = None,
    cancel_event: Optional[threading.Event] = None,
) -> TreemapScanResult:
    """Build a directory size tree rooted at ``root_folder`` for interactive drill-down.

    Note: unlike deletion scanners, the read-only treemap *can* visualize personal
    folders when the user explicitly selects them (e.g. ``C:\\`` or ``Downloads``),
    while still strictly skipping reparse points and Cloud Files placeholders.
    """
    start = time.monotonic()
    res = TreemapScanResult(root=None, folder=root_folder)

    if not root_folder or not os.path.isdir(root_folder):
        res.error = "Selected folder does not exist."
        return res

    skip, r_reason = is_reparse_or_cloud(root_folder)
    if skip:
        res.error = f"Skipped reparse/cloud root: {r_reason}"
        res.skipped_reparse_or_cloud += 1
        return res

    entries_seen = 0
    last_report = 0.0
    ext_totals: dict[str, int] = defaultdict(int)

    def _record_ext(filename: str, size: int) -> None:
        if size <= 0:
            return
        _, ext = os.path.splitext(filename)
        key = ext.lower() if ext else "(no ext)"
        ext_totals[key] += size

    def _scan_dir(path: str, depth: int) -> TreemapNode:
        nonlocal entries_seen, last_report
        name = os.path.basename(os.path.normpath(path)) or path
        node = TreemapNode(name=name, path=path, is_dir=True)

        if cancel_event and cancel_event.is_set():
            res.cancelled = True
            return node
        if entries_seen >= max_entries:
            return node

        now = time.monotonic()
        if progress_callback and now - last_report > 0.15:
            last_report = now
            progress_callback(min(0.95, entries_seen / max(1, max_entries)), f"Mapping {path}")

        direct_files: list[TreemapNode] = []
        sub_nodes: list[TreemapNode] = []

        try:
            with os.scandir(path) as it:
                for entry in it:
                    entries_seen += 1
                    if entries_seen > max_entries:
                        break
                    if cancel_event and cancel_event.is_set():
                        res.cancelled = True
                        break
                    rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                    if rp:
                        res.skipped_reparse_or_cloud += 1
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth < max_depth:
                                child = _scan_dir(entry.path, depth + 1)
                                if child.size_bytes > 0 or child.file_count > 0:
                                    node.size_bytes += child.size_bytes
                                    node.file_count += child.file_count
                                    sub_nodes.append(child)
                            else:
                                # Sum leaf directory size flatly without storing deeper children
                                f_size, f_cnt = _measure_flat(entry.path)
                                if f_size > 0:
                                    node.size_bytes += f_size
                                    node.file_count += f_cnt
                                    sub_nodes.append(
                                        TreemapNode(
                                            name=entry.name,
                                            path=entry.path,
                                            size_bytes=f_size,
                                            file_count=f_cnt,
                                            is_dir=True,
                                        )
                                    )
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            fsize = int(st.st_size)
                            node.size_bytes += fsize
                            node.file_count += 1
                            _record_ext(entry.name, fsize)
                            if fsize > 0 and depth < max_depth:
                                direct_files.append(
                                    TreemapNode(
                                        name=entry.name,
                                        path=entry.path,
                                        size_bytes=fsize,
                                        file_count=1,
                                        is_dir=False,
                                    )
                                )
                    except OSError:
                        res.skipped_permission += 1
        except OSError:
            res.skipped_permission += 1

        # Combine children, keep largest entries + group remainder into "(other items)"
        combined = sorted(sub_nodes + direct_files, key=lambda n: n.size_bytes, reverse=True)
        if len(combined) > max_children_per_node:
            kept = combined[: max_children_per_node - 1]
            rest = combined[max_children_per_node - 1 :]
            other_size = sum(n.size_bytes for n in rest)
            other_count = sum(n.file_count for n in rest)
            if other_size > 0:
                kept.append(
                    TreemapNode(
                        name=f"({len(rest)} smaller items)",
                        path=path,
                        size_bytes=other_size,
                        file_count=other_count,
                        is_dir=True,
                    )
                )
            node.children = kept
        else:
            node.children = combined

        return node

    def _measure_flat(dir_path: str) -> tuple[int, int]:
        nonlocal entries_seen
        total_b = 0
        total_c = 0
        stack = [dir_path]
        while stack and entries_seen < max_entries:
            if cancel_event and cancel_event.is_set():
                res.cancelled = True
                break
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        entries_seen += 1
                        if entries_seen > max_entries:
                            break
                        rp, _ = is_reparse_or_cloud(entry.path, dir_entry=entry)
                        if rp:
                            res.skipped_reparse_or_cloud += 1
                            continue
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                st = entry.stat(follow_symlinks=False)
                                fsize = int(st.st_size)
                                total_b += fsize
                                total_c += 1
                                _record_ext(entry.name, fsize)
                        except OSError:
                            res.skipped_permission += 1
            except OSError:
                res.skipped_permission += 1
        return total_b, total_c

    res.root = _scan_dir(root_folder, 0)
    res.ext_bytes = dict(sorted(ext_totals.items(), key=lambda kv: kv[1], reverse=True))
    res.duration_seconds = round(time.monotonic() - start, 2)
    return res


def compute_squarified_layout(
    nodes: list[TreemapNode],
    x: float,
    y: float,
    w: float,
    h: float,
) -> list[TreemapRect]:
    """Compute a clean slice-and-dice / squarified treemap layout fitting within ``(x, y, w, h)``."""
    positive = [n for n in nodes if n.size_bytes > 0]
    if not positive or w <= 1 or h <= 1:
        return []

    positive.sort(key=lambda n: n.size_bytes, reverse=True)
    total = float(sum(n.size_bytes for n in positive))
    rects: list[TreemapRect] = []

    def _layout_strip(items: list[TreemapNode], bx: float, by: float, bw: float, bh: float, subtotal: float) -> None:
        if not items or bw <= 0 or bh <= 0 or subtotal <= 0:
            return
        if len(items) == 1:
            rects.append(TreemapRect(node=items[0], x=bx, y=by, w=bw, h=bh))
            return

        # Balanced binary partition for clean aspect ratios without tiny slivers
        half = subtotal / 2.0
        acc = 0.0
        split_idx = 1
        for i, item in enumerate(items):
            acc += item.size_bytes
            if acc >= half:
                split_idx = max(1, min(len(items) - 1, i + 1))
                break

        first = items[:split_idx]
        second = items[split_idx:]
        first_sum = float(sum(n.size_bytes for n in first))
        second_sum = float(sum(n.size_bytes for n in second))
        ratio = first_sum / subtotal

        if bw >= bh:
            fw = bw * ratio
            _layout_strip(first, bx, by, fw, bh, first_sum)
            _layout_strip(second, bx + fw, by, bw - fw, bh, second_sum)
        else:
            fh = bh * ratio
            _layout_strip(first, bx, by, bw, fh, first_sum)
            _layout_strip(second, bx, by + fh, bw, bh - fh, second_sum)

    _layout_strip(positive, x, y, w, h, total)
    return rects
