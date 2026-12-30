"""Main application window for MaidPC (SD Maid-inspired Windows 11 cleaner)."""

from __future__ import annotations

import os
import threading
from typing import Any, Optional

import customtkinter as ctk

from cleaner import clean_items
from config import APP_NAME, APP_VERSION, add_to_keep_list, load_settings
from models import CleanResult, ScanItem, ScanResult, format_bytes
from safety import get_drive_info, is_admin, open_in_explorer, restart_as_admin
from scanners.cache_scanner import scan_caches
from scanners.corpse_scanner import scan_corpses
from scanners.filetype_scanner import FileTypeScanResult, scan_by_file_type
from scanners.large_files_scanner import LargeFilesResult, scan_large_files_and_duplicates
from scanners.system_scanner import scan_system
from scanners.treemap_scanner import TreemapScanResult, scan_treemap
from ui.filetype_view import FileTypeView
from ui.history_settings_view import HistorySettingsView
from ui.large_files_view import LargeFilesView
from ui.scan_view import GroupedScanView
from ui.theme import COLORS, FONTS
from ui.treemap_view import TreemapView
from ui.widgets import ConfirmActionDialog, DriveSpaceBar


TAB_META: dict[str, tuple[str, str]] = {
    "system": ("System Cleaner", "Age-safe temp files (>48h default), crash dumps, Windows Update cache, Recycle Bin preview & stale logs."),
    "caches": ("App & Cache Cleaner", "Browser, Discord, VS Code, Steam, itch, pip/npm/updater & GPU shader caches (no user data or logins)."),
    "remnants": ("Corpse Finder", "Uninstalled app remnants across AppData, ProgramData & Steam common stub folders."),
    "treemap": ("Visual Space Map", "Interactive squarified treemap to spot what is consuming disk space (skips cloud placeholders)."),
    "large_files": ("Large Files & Duplicates", "Read-only helper to sort largest files by size/type/date and find exact SHA-256 duplicates."),
    "filetypes": ("File-Type Cleaner", "Custom read-only search for specific patterns (e.g. Thumbs.db, *.tmp, *.bak) with optional age filter."),
    "settings": ("History & Settings", "Local offline history log, Keep List allowlist, SSD awareness, thresholds & optional schedule."),
}


class MaidPCWindow(ctk.CTk):
    """Main dark-mode desktop shell with non-blocking worker threads."""

    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title(f"{APP_NAME} v{APP_VERSION} — Offline Windows Cleaner")
        self.geometry("1180x760")
        self.minsize(960, 620)
        self.configure(fg_color=COLORS["bg_root"])

        self._settings: dict[str, Any] = load_settings()
        self._active_tab = "system"
        self._scan_results: dict[str, Optional[ScanResult]] = {
            "system": None,
            "caches": None,
            "remnants": None,
        }
        self._large_result: Optional[LargeFilesResult] = None
        self._treemap_result: Optional[TreemapScanResult] = None
        self._filetype_result: Optional[FileTypeScanResult] = None
        self._worker_busy = False
        self._cancel_event = threading.Event()
        self._before_clean_free: Optional[int] = None

        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        # Crisp 1px vertical hairline divider between sidebar rail and workspace
        divider = ctk.CTkFrame(self, width=1, corner_radius=0, fg_color=COLORS["border"])
        divider.grid(row=0, column=1, sticky="ns")

        self._build_main_area()
        self._switch_tab("system")
        self._refresh_drive_bar()

    # ------------------------------------------------------------------
    # Layout builders
    # ------------------------------------------------------------------
    def _build_sidebar(self) -> None:
        sb = ctk.CTkFrame(
            self,
            width=236,
            corner_radius=0,
            fg_color=COLORS["bg_sidebar"],
            border_width=0,
        )
        sb.grid(row=0, column=0, sticky="nsew")
        sb.grid_propagate(False)
        sb.grid_rowconfigure(8, weight=1)
        sb.grid_columnconfigure(0, weight=1)

        # Brand header
        brand = ctk.CTkFrame(sb, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=18, pady=(22, 18))
        ctk.CTkLabel(
            brand,
            text=APP_NAME,
            font=("Segoe UI", 22, "bold"),
            text_color=COLORS["text_primary"],
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            brand,
            text=" Offline  •  Local Only ",
            font=("Segoe UI", 10, "bold"),
            fg_color=COLORS["badge_high"],
            text_color=COLORS["badge_high_text"],
            corner_radius=5,
            height=20,
        ).pack(anchor="w", pady=(5, 0))

        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        self._nav_indicators: dict[str, ctk.CTkFrame] = {}
        nav_items = [
            ("system", "System"),
            ("caches", "Caches"),
            ("remnants", "Remnants"),
            ("treemap", "Space Map"),
            ("large_files", "Large Files"),
            ("filetypes", "File Types"),
            ("settings", "History / Settings"),
        ]
        for row_idx, (key, label) in enumerate(nav_items, start=1):
            row_wrap = ctk.CTkFrame(sb, fg_color="transparent")
            row_wrap.grid(row=row_idx, column=0, sticky="ew", padx=10, pady=2)
            row_wrap.grid_columnconfigure(1, weight=1)

            ind = ctk.CTkFrame(row_wrap, width=3, height=22, corner_radius=2, fg_color="transparent")
            ind.grid(row=0, column=0, padx=(2, 4))
            ind.grid_propagate(False)
            self._nav_indicators[key] = ind

            btn = ctk.CTkButton(
                row_wrap,
                text=label,
                anchor="w",
                height=36,
                corner_radius=8,
                font=FONTS["body_bold"],
                fg_color="transparent",
                hover_color=COLORS["bg_card"],
                text_color=COLORS["text_secondary"],
                command=lambda k=key: self._switch_tab(k),
            )
            btn.grid(row=0, column=1, sticky="ew")
            self._nav_buttons[key] = btn

        # Bottom sidebar: Drive bar + Admin status / button
        self.drive_bar = DriveSpaceBar(sb)
        self.drive_bar.grid(row=9, column=0, sticky="ew", padx=12, pady=(8, 10))

        elevated = is_admin()
        if elevated:
            admin_badge = ctk.CTkLabel(
                sb,
                text="Running as Administrator",
                font=FONTS["small"],
                text_color=COLORS["badge_high_text"],
                fg_color=COLORS["badge_high"],
                corner_radius=6,
                height=30,
            )
            admin_badge.grid(row=10, column=0, sticky="ew", padx=12, pady=(0, 14))
        else:
            ctk.CTkButton(
                sb,
                text="Restart as Administrator",
                height=34,
                corner_radius=8,
                font=FONTS["small"],
                fg_color=COLORS["bg_card"],
                hover_color=COLORS["bg_card_hover"],
                border_width=1,
                border_color=COLORS["border"],
                text_color=COLORS["warning"],
                command=self._handle_restart_admin,
            ).grid(row=10, column=0, sticky="ew", padx=12, pady=(0, 14))

    def _build_main_area(self) -> None:
        main = ctk.CTkFrame(self, fg_color=COLORS["bg_root"], corner_radius=0)
        main.grid(row=0, column=2, sticky="nsew", padx=22, pady=18)
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(2, weight=1)

        # Header + action buttons
        top = ctk.CTkFrame(main, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(top, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        self.page_title = ctk.CTkLabel(title_col, text="", font=FONTS["title"], text_color=COLORS["text_primary"])
        self.page_title.pack(anchor="w")
        self.page_subtitle = ctk.CTkLabel(title_col, text="", font=FONTS["small"], text_color=COLORS["text_secondary"])
        self.page_subtitle.pack(anchor="w", pady=(2, 0))

        self.mode_pill = ctk.CTkLabel(
            top,
            text="",
            font=("Segoe UI", 11, "bold"),
            corner_radius=6,
            height=26,
            padx=10,
        )
        self.mode_pill.grid(row=0, column=1, sticky="e", padx=(0, 10))
        self._update_mode_pill()

        self.scan_btn = ctk.CTkButton(
            top,
            text="Scan",
            width=122,
            height=38,
            corner_radius=9,
            font=("Segoe UI", 13, "bold"),
            fg_color=COLORS["accent_btn_bg"],
            hover_color=COLORS["accent_btn_hover"],
            text_color=COLORS["accent_btn_text"],
            command=self._handle_scan_click,
        )
        self.scan_btn.grid(row=0, column=2, sticky="e")

        # Minimalist integrated status & hairline progress strip
        prog_card = ctk.CTkFrame(main, fg_color="transparent")
        prog_card.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        prog_card.grid_columnconfigure(0, weight=1)

        self.status_lbl = ctk.CTkLabel(
            prog_card,
            text="Ready. Scans are strictly read-only — preview before cleaning.",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        self.status_lbl.grid(row=0, column=0, sticky="ew", padx=2, pady=(0, 4))

        self.cancel_btn = ctk.CTkButton(
            prog_card,
            text="Cancel",
            width=66,
            height=22,
            corner_radius=6,
            font=FONTS["small"],
            fg_color=COLORS["bg_card"],
            hover_color=COLORS["danger"],
            text_color=COLORS["text_primary"],
            command=self._handle_cancel,
        )
        self.cancel_btn.grid(row=0, column=1, padx=(8, 0), pady=(0, 4))
        self.cancel_btn.grid_remove()

        self.progress_bar = ctk.CTkProgressBar(
            prog_card,
            height=3,
            corner_radius=2,
            fg_color=COLORS["border_subtle"],
            progress_color=COLORS["accent"],
        )
        self.progress_bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.progress_bar.set(0.0)

        # Stacked content views
        self.view_host = ctk.CTkFrame(main, fg_color="transparent")
        self.view_host.grid(row=2, column=0, sticky="nsew")
        self.view_host.grid_columnconfigure(0, weight=1)
        self.view_host.grid_rowconfigure(0, weight=1)

        self._views: dict[str, ctk.CTkFrame] = {}

        self._views["system"] = GroupedScanView(
            self.view_host,
            empty_title="System Cleaner Ready",
            empty_subtitle="Click Scan to inspect %LOCALAPPDATA%\\Temp, Windows\\Temp, CrashDumps, SoftwareDistribution\\Download, Recycle Bin size, and stale .tmp/.dmp/.log files.",
            on_selection_changed=self._update_clean_button,
            on_open_explorer=self._handle_open_explorer,
            on_add_keep_list=self._handle_add_keep_list,
        )
        self._views["caches"] = GroupedScanView(
            self.view_host,
            empty_title="App & Cache Cleaner Ready",
            empty_subtitle="Click Scan to find browser caches (Brave, Opera GX, Chrome), pip/npm/updater caches, old GPU shader caches, itch caches, and game crash reports.",
            on_selection_changed=self._update_clean_button,
            on_open_explorer=self._handle_open_explorer,
            on_add_keep_list=self._handle_add_keep_list,
        )
        self._views["remnants"] = GroupedScanView(
            self.view_host,
            empty_title="Corpse Finder Ready",
            empty_subtitle="Click Scan to cross-reference AppData, ProgramData, and Steam common stubs against installed Win32 apps, Store packages, Program Files, and Steam manifests.",
            on_selection_changed=self._update_clean_button,
            on_open_explorer=self._handle_open_explorer,
            on_add_keep_list=self._handle_add_keep_list,
        )
        self._views["large_files"] = LargeFilesView(
            self.view_host,
            on_scan_folder=self._start_large_files_scan,
            on_selection_changed=self._update_clean_button,
            on_open_explorer=self._handle_open_explorer,
        )
        self._views["treemap"] = TreemapView(
            self.view_host,
            on_scan_folder=self._start_treemap_scan,
        )
        self._views["filetypes"] = FileTypeView(
            self.view_host,
            on_scan=self._start_filetype_scan,
            on_selection_changed=self._update_clean_button,
            on_open_explorer=self._handle_open_explorer,
        )
        self._views["settings"] = HistorySettingsView(
            self.view_host,
            on_settings_changed=self._handle_settings_changed,
        )

        # Footer action bar
        self.footer = ctk.CTkFrame(
            main,
            fg_color=COLORS["bg_panel"],
            corner_radius=10,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.footer.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        self.footer.grid_columnconfigure(2, weight=1)

        self.safe_defaults_btn = ctk.CTkButton(
            self.footer,
            text="Select Safe Defaults",
            height=36,
            width=155,
            fg_color=COLORS["bg_card"],
            hover_color=COLORS["bg_card_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            font=FONTS["button"],
            command=self._handle_select_safe_defaults,
        )
        self.safe_defaults_btn.grid(row=0, column=0, padx=(12, 8), pady=10)

        self.deselect_btn = ctk.CTkButton(
            self.footer,
            text="Deselect All",
            height=36,
            width=110,
            fg_color=COLORS["bg_card"],
            hover_color=COLORS["bg_card_hover"],
            text_color=COLORS["text_secondary"],
            command=self._handle_deselect_all,
        )
        self.deselect_btn.grid(row=0, column=1, padx=(0, 8), pady=10)

        self.selection_lbl = ctk.CTkLabel(
            self.footer,
            text="0 items selected",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="e",
        )
        self.selection_lbl.grid(row=0, column=2, sticky="e", padx=12)

        self.clean_btn = ctk.CTkButton(
            self.footer,
            text="Clean Selected (0.00 MB)",
            height=38,
            width=235,
            corner_radius=8,
            font=FONTS["button"],
            fg_color=COLORS["success"],
            hover_color=COLORS["success_hover"],
            command=self._handle_clean_click,
        )
        self.clean_btn.grid(row=0, column=3, padx=(0, 12), pady=10)

    # ------------------------------------------------------------------
    # Navigation & UI state helpers
    # ------------------------------------------------------------------
    def _switch_tab(self, key: str) -> None:
        self._active_tab = key
        for k, btn in self._nav_buttons.items():
            ind = self._nav_indicators.get(k)
            if k == key:
                btn.configure(fg_color=COLORS["accent_soft"], text_color=COLORS["text_primary"])
                if ind is not None:
                    ind.configure(fg_color=COLORS["accent"])
            else:
                btn.configure(fg_color="transparent", text_color=COLORS["text_secondary"])
                if ind is not None:
                    ind.configure(fg_color="transparent")

        title, subtitle = TAB_META[key]
        self.page_title.configure(text=title)
        self.page_subtitle.configure(text=subtitle)

        for k, frame in self._views.items():
            if k == key:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_forget()

        if key == "settings":
            self.scan_btn.grid_remove()
            self.footer.grid_remove()
            settings_view = self._views["settings"]
            assert isinstance(settings_view, HistorySettingsView)
            settings_view.refresh()
        elif key == "treemap":
            self.scan_btn.grid()
            self.footer.grid_remove()
            self.scan_btn.configure(text="Map Space")
        else:
            self.scan_btn.grid()
            self.footer.grid()
            if key == "large_files":
                self.safe_defaults_btn.configure(state="disabled")
                self.scan_btn.configure(text="Scan Folder")
            elif key == "filetypes":
                self.safe_defaults_btn.configure(state="disabled")
                self.scan_btn.configure(text="Find Files")
            else:
                self.safe_defaults_btn.configure(state="normal")
                self.scan_btn.configure(text="Scan")

        self._update_clean_button()

    def _update_mode_pill(self) -> None:
        if self._settings.get("permanent_delete", False):
            self.mode_pill.configure(
                text=" Mode: Permanent Delete ",
                fg_color=COLORS["danger_bg"],
                text_color=COLORS["danger"],
            )
        else:
            self.mode_pill.configure(
                text=" Mode: Recycle Bin (Safe) ",
                fg_color=COLORS["badge_high"],
                text_color=COLORS["badge_high_text"],
            )

    def _refresh_drive_bar(self, before_free: Optional[int] = None) -> None:
        drive_info = get_drive_info("C:\\")
        self.drive_bar.update_drive(drive_info, before_free=before_free)

    def _get_active_items(self) -> list[ScanItem]:
        if self._active_tab in ("system", "caches", "remnants"):
            res = self._scan_results.get(self._active_tab)
            return res.all_items if res else []
        if self._active_tab == "large_files":
            lv = self._views["large_files"]
            assert isinstance(lv, LargeFilesView)
            return lv.get_all_items()
        if self._active_tab == "filetypes":
            fv = self._views["filetypes"]
            assert isinstance(fv, FileTypeView)
            return fv.get_all_items()
        return []

    def _update_clean_button(self) -> None:
        items = self._get_active_items()
        selected = [i for i in items if i.selected]
        total_b = sum(i.size_bytes for i in selected)
        perm = bool(self._settings.get("permanent_delete", False))
        verb = "Delete Permanently" if perm else "Clean Selected"
        self.clean_btn.configure(
            text=f"{verb} ({format_bytes(total_b)})",
            fg_color=COLORS["danger"] if perm else COLORS["success"],
            hover_color=COLORS["danger_hover"] if perm else COLORS["success_hover"],
            state="normal" if (selected and not self._worker_busy) else "disabled",
        )
        self.selection_lbl.configure(text=f"{len(selected)} item{'s' if len(selected) != 1 else ''} selected")

    def _set_busy(self, busy: bool, status_text: str = "") -> None:
        self._worker_busy = busy
        state = "disabled" if busy else "normal"
        self.scan_btn.configure(state=state)
        self.safe_defaults_btn.configure(
            state="disabled" if (busy or self._active_tab in ("large_files", "filetypes")) else "normal"
        )
        self.deselect_btn.configure(state=state)
        if busy:
            self.cancel_btn.grid()
            self.progress_bar.set(0.05)
        else:
            self.cancel_btn.grid_remove()
        if status_text:
            self.status_lbl.configure(text=status_text)
        self._update_clean_button()

    def _post_progress(self, value: float, text: str) -> None:
        self.after(0, lambda v=value, t=text: self._apply_progress(v, t))

    def _apply_progress(self, value: float, text: str) -> None:
        self.progress_bar.set(max(0.0, min(1.0, value)))
        self.status_lbl.configure(text=text)

    # ------------------------------------------------------------------
    # Actions & worker threads
    # ------------------------------------------------------------------
    def _handle_cancel(self) -> None:
        self._cancel_event.set()
        self.status_lbl.configure(text="Cancelling...")

    def _handle_scan_click(self) -> None:
        if self._worker_busy:
            return
        if self._active_tab == "large_files":
            lv = self._views["large_files"]
            assert isinstance(lv, LargeFilesView)
            folder = lv.get_current_folder()
            self._start_large_files_scan(folder, int(self._settings.get("large_file_min_mb", 50)))
            return
        if self._active_tab == "treemap":
            tv = self._views["treemap"]
            assert isinstance(tv, TreemapView)
            self._start_treemap_scan(tv.get_current_folder())
            return
        if self._active_tab == "filetypes":
            fv = self._views["filetypes"]
            assert isinstance(fv, FileTypeView)
            folder, patterns, age_h = fv.get_scan_params()
            self._start_filetype_scan(folder, patterns, age_h)
            return
        if self._active_tab not in ("system", "caches", "remnants"):
            return

        tab = self._active_tab
        self._cancel_event.clear()
        self._set_busy(True, f"Starting {TAB_META[tab][0]} scan...")

        def _worker() -> None:
            try:
                if tab == "system":
                    res = scan_system(
                        settings=self._settings,
                        progress_callback=self._post_progress,
                        cancel_event=self._cancel_event,
                    )
                elif tab == "caches":
                    res = scan_caches(
                        settings=self._settings,
                        progress_callback=self._post_progress,
                        cancel_event=self._cancel_event,
                    )
                else:
                    res = scan_corpses(
                        settings=self._settings,
                        progress_callback=self._post_progress,
                        cancel_event=self._cancel_event,
                    )
                self.after(0, lambda r=res, t=tab: self._on_scan_finished(t, r))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_worker_error(f"Scan failed: {e}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _start_large_files_scan(self, folder: str, min_mb: int) -> None:
        if self._worker_busy:
            return
        self._cancel_event.clear()
        self._set_busy(True, f"Scanning {folder} for large files & exact SHA-256 duplicates...")

        def _worker() -> None:
            try:
                res = scan_large_files_and_duplicates(
                    folder,
                    settings=self._settings,
                    min_large_mb=min_mb,
                    progress_callback=self._post_progress,
                    cancel_event=self._cancel_event,
                )
                self.after(0, lambda r=res: self._on_large_scan_finished(r))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_worker_error(f"Folder scan failed: {e}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_scan_finished(self, tab: str, result: ScanResult) -> None:
        self._scan_results[tab] = result
        view = self._views[tab]
        assert isinstance(view, GroupedScanView)
        view.render_result(result)
        self.progress_bar.set(1.0)
        status = (
            f"{TAB_META[tab][0]} scan {'cancelled' if result.cancelled else 'complete'}: "
            f"{result.total_items} items ({format_bytes(result.total_bytes)}) in {result.duration_seconds:.2f}s."
        )
        self._set_busy(False, status)
        self._refresh_drive_bar()

    def _on_large_scan_finished(self, result: LargeFilesResult) -> None:
        self._large_result = result
        view = self._views["large_files"]
        assert isinstance(view, LargeFilesView)
        view.render_result(result)
        self.progress_bar.set(1.0)
        if result.blocked_reason:
            status = result.blocked_reason
        else:
            status = (
                f"Folder scan complete: {len(result.largest_files)} large files, "
                f"{len(result.duplicate_groups)} duplicate groups ({result.duration_seconds:.2f}s)."
            )
        self._set_busy(False, status)

    def _start_treemap_scan(self, folder: str) -> None:
        if self._worker_busy:
            return
        self._cancel_event.clear()
        self._set_busy(True, f"Mapping disk space in {folder}...")

        def _worker() -> None:
            try:
                res = scan_treemap(
                    folder,
                    progress_callback=self._post_progress,
                    cancel_event=self._cancel_event,
                )
                self.after(0, lambda r=res: self._on_treemap_finished(r))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_worker_error(f"Space map failed: {e}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_treemap_finished(self, result: TreemapScanResult) -> None:
        self._treemap_result = result
        tv = self._views["treemap"]
        assert isinstance(tv, TreemapView)
        tv.render_result(result)
        self.progress_bar.set(1.0)
        if result.error:
            self._set_busy(False, result.error)
        elif result.root:
            self._set_busy(
                False,
                f"Space map ready: {format_bytes(result.root.size_bytes)} across {result.root.file_count} files ({result.duration_seconds:.2f}s).",
            )
        else:
            self._set_busy(False, "Space map complete.")

    def _start_filetype_scan(self, folder: str, patterns: list[str], min_age_hours: float) -> None:
        if self._worker_busy:
            return
        self._cancel_event.clear()
        self._set_busy(True, f"Searching {folder} for selected file patterns...")

        def _worker() -> None:
            try:
                res = scan_by_file_type(
                    folder,
                    patterns,
                    min_age_hours=min_age_hours,
                    progress_callback=self._post_progress,
                    cancel_event=self._cancel_event,
                )
                self.after(0, lambda r=res: self._on_filetype_finished(r))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_worker_error(f"File-type scan failed: {e}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_filetype_finished(self, result: FileTypeScanResult) -> None:
        self._filetype_result = result
        fv = self._views["filetypes"]
        assert isinstance(fv, FileTypeView)
        fv.render_result(result)
        self.progress_bar.set(1.0)
        if result.blocked_reason:
            self._set_busy(False, result.blocked_reason)
        else:
            total_b = sum(i.size_bytes for i in result.items)
            self._set_busy(
                False,
                f"Found {len(result.items)} matching file(s) ({format_bytes(total_b)}) in {result.duration_seconds:.2f}s.",
            )

    def _on_worker_error(self, message: str) -> None:
        self.progress_bar.set(0.0)
        self._set_busy(False, message)

    def _handle_select_safe_defaults(self) -> None:
        if self._active_tab not in ("system", "caches", "remnants"):
            return
        res = self._scan_results.get(self._active_tab)
        if not res:
            return
        for item in res.all_items:
            item.selected = bool(item.default_safe)
        view = self._views[self._active_tab]
        assert isinstance(view, GroupedScanView)
        view.sync_checkboxes()
        self._update_clean_button()

    def _handle_deselect_all(self) -> None:
        for item in self._get_active_items():
            item.selected = False
        if self._active_tab in ("system", "caches", "remnants"):
            view = self._views[self._active_tab]
            assert isinstance(view, GroupedScanView)
            view.sync_checkboxes()
        elif self._active_tab == "large_files":
            lv = self._views["large_files"]
            assert isinstance(lv, LargeFilesView)
            lv.render_result(self._large_result)
        elif self._active_tab == "filetypes":
            fv = self._views["filetypes"]
            assert isinstance(fv, FileTypeView)
            fv.render_result(self._filetype_result)
        self._update_clean_button()

    def _handle_clean_click(self) -> None:
        if self._worker_busy:
            return
        selected = [i for i in self._get_active_items() if i.selected]
        if not selected:
            return

        total_bytes = sum(i.size_bytes for i in selected)
        perm = bool(self._settings.get("permanent_delete", False))
        has_recycle_bin = any(i.is_recycle_bin for i in selected)

        if perm:
            title = "Confirm Permanent Deletion"
            message = (
                f"Permanently delete {len(selected)} selected item(s) ({format_bytes(total_bytes)})?\n"
                "This BYPASSES the Recycle Bin and CANNOT be undone."
            )
            detail = "Locked, protected, and cloud/reparse files are still skipped safely."
            confirm_text = "Delete Permanently"
            danger = True
        elif has_recycle_bin:
            title = "Confirm Clean (Includes Recycle Bin)"
            message = (
                f"Clean {len(selected)} selected item(s) ({format_bytes(total_bytes)})?\n"
                "Regular items move to the Recycle Bin, and emptying the Recycle Bin is permanent."
            )
            detail = "Uncheck Recycle Bin if you only want reversible cleaning."
            confirm_text = "Clean Selected"
            danger = True
        else:
            title = "Confirm Safe Clean"
            message = (
                f"Move {len(selected)} selected item(s) ({format_bytes(total_bytes)}) to the Recycle Bin?"
            )
            detail = "Files can be restored from the Windows Recycle Bin. Locked or protected items are skipped."
            confirm_text = "Move to Recycle Bin"
            danger = False

        ConfirmActionDialog(
            self,
            title=title,
            message=message,
            detail=detail,
            confirm_text=confirm_text,
            danger=danger,
            on_confirm=lambda items=selected, p=perm: self._execute_clean(items, p),
        )

    def _execute_clean(self, items: list[ScanItem], permanent: bool) -> None:
        self._cancel_event.clear()
        self._before_clean_free = get_drive_info("C:\\").free_bytes
        tab = self._active_tab
        self._set_busy(True, "Cleaning selected items...")

        def _worker() -> None:
            try:
                res = clean_items(
                    items,
                    permanent=permanent,
                    source_tab=tab,
                    progress_callback=self._post_progress,
                    cancel_event=self._cancel_event,
                )
                self.after(0, lambda r=res, t=tab: self._on_clean_finished(t, r))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_worker_error(f"Clean failed: {e}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_clean_finished(self, tab: str, result: CleanResult) -> None:
        cleaned_paths = {
            os.path.normcase(os.path.normpath(o.path))
            for o in result.outcomes
            if o.status in ("deleted", "recycled")
        }

        # Prune cleaned items from the current view
        if tab in ("system", "caches", "remnants") and self._scan_results.get(tab):
            sres = self._scan_results[tab]
            assert sres is not None
            for cat in sres.categories:
                cat.items = [
                    i for i in cat.items
                    if os.path.normcase(os.path.normpath(i.path)) not in cleaned_paths
                ]
            sres.categories = [c for c in sres.categories if c.items or c.warnings]
            view = self._views[tab]
            assert isinstance(view, GroupedScanView)
            view.render_result(sres)
        elif tab == "large_files" and self._large_result:
            self._large_result.largest_files = [
                i for i in self._large_result.largest_files
                if os.path.normcase(os.path.normpath(i.path)) not in cleaned_paths
            ]
            new_groups = []
            for grp in self._large_result.duplicate_groups:
                grp.items = [
                    i for i in grp.items
                    if os.path.normcase(os.path.normpath(i.path)) not in cleaned_paths
                ]
                if len(grp.items) >= 2:
                    new_groups.append(grp)
            self._large_result.duplicate_groups = new_groups
            lv = self._views["large_files"]
            assert isinstance(lv, LargeFilesView)
            lv.render_result(self._large_result)
        elif tab == "filetypes" and self._filetype_result:
            self._filetype_result.items = [
                i for i in self._filetype_result.items
                if os.path.normcase(os.path.normpath(i.path)) not in cleaned_paths
            ]
            fv = self._views["filetypes"]
            assert isinstance(fv, FileTypeView)
            fv.render_result(self._filetype_result)

        self.progress_bar.set(1.0)
        self._refresh_drive_bar(before_free=self._before_clean_free)
        action_word = "deleted" if result.mode == "permanent" else "moved to Recycle Bin"
        self._set_busy(
            False,
            f"Done: {result.items_cleaned} item(s) {action_word} ({format_bytes(result.bytes_freed)}), "
            f"{result.items_skipped} skipped, {result.items_failed} failed.",
        )

    def _handle_open_explorer(self, item: ScanItem) -> None:
        open_in_explorer(item.path)

    def _handle_add_keep_list(self, item: ScanItem) -> None:
        key = (item.keep_key or os.path.basename(item.path) or item.path).strip()
        add_to_keep_list(key)
        # Remove matching item from currently displayed scan result immediately
        if self._active_tab in ("system", "caches", "remnants"):
            sres = self._scan_results.get(self._active_tab)
            if sres:
                for cat in sres.categories:
                    cat.items = [
                        i for i in cat.items
                        if i.item_id != item.item_id
                    ]
                sres.categories = [c for c in sres.categories if c.items or c.warnings]
                view = self._views[self._active_tab]
                assert isinstance(view, GroupedScanView)
                view.render_result(sres)
        self.status_lbl.configure(text=f"Added '{key}' to Keep List (will be ignored in future scans).")
        self._update_clean_button()

    def _handle_settings_changed(self, updated: dict[str, Any]) -> None:
        self._settings = updated
        self._update_mode_pill()
        self._update_clean_button()

    def _handle_restart_admin(self) -> None:
        ok = restart_as_admin()
        if ok:
            self.destroy()
        else:
            self.status_lbl.configure(text="Elevation cancelled or failed — continuing as standard user.")
