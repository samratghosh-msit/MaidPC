"""MaidPC — 100% offline, standalone Windows 11 desktop cleaner.

Supports an opt-in headless ``--auto-clean`` mode (triggered only if the user
explicitly creates a Task Scheduler job from History / Settings). It NEVER
uses permanent deletion, NEVER runs Corpse Finder, and only moves safe-default
expired temp files (>48h) and inactive app caches to the Recycle Bin.
"""

from __future__ import annotations

import ctypes
import sys


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _run_auto_clean() -> int:
    from cleaner import clean_items
    from config import load_settings
    from scanners.cache_scanner import scan_caches
    from scanners.system_scanner import scan_system

    cfg = load_settings()
    sys_res = scan_system(settings=cfg)
    cache_res = scan_caches(settings=cfg)

    safe_items = [
        item for item in (sys_res.all_items + cache_res.all_items)
        if item.default_safe and not item.is_recycle_bin and not item.app_running
    ]
    for item in safe_items:
        item.selected = True

    if safe_items:
        # ALWAYS Recycle Bin mode in scheduled runs — never permanent delete
        clean_items(safe_items, permanent=False, source_tab="auto_clean")
    return 0


def main() -> None:
    if "--auto-clean" in sys.argv[1:]:
        raise SystemExit(_run_auto_clean())

    from ui.main_window import MaidPCWindow

    _enable_dpi_awareness()
    app = MaidPCWindow()
    app.mainloop()


if __name__ == "__main__":
    main()
