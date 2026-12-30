"""File-Type-Specific Cleaner view (custom glob/extension preview, never auto-selected)."""

from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from models import ScanItem, format_bytes
from scanners.filetype_scanner import DEFAULT_FILETYPE_PRESETS, FileTypeScanResult, parse_patterns
from ui.theme import COLORS, FONTS
from ui.widgets import bind_item_context_menu


class FileTypeView(ctk.CTkFrame):
    """Find and preview specific file types/names (e.g. Thumbs.db, *.tmp, *.bak) in a chosen folder."""

    def __init__(
        self,
        master,
        *,
        on_scan: Callable[[str, list[str], float], None],
        on_selection_changed: Callable[[], None],
        on_open_explorer: Callable[[ScanItem], None],
        **kwargs,
    ):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        self._on_scan = on_scan
        self._on_selection_changed = on_selection_changed
        self._on_open_explorer = on_open_explorer
        self._result: Optional[FileTypeScanResult] = None
        self._item_vars: dict[str, tk.BooleanVar] = {}
        self._preset_vars: dict[str, tk.BooleanVar] = {}

        default_folder = str(Path.home() / "Downloads")
        if not os.path.isdir(default_folder):
            default_folder = str(Path.home())

        # Folder & age bar
        top_card = ctk.CTkFrame(
            self,
            fg_color=COLORS["bg_card"],
            corner_radius=10,
            border_width=1,
            border_color=COLORS["border"],
        )
        top_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(top_card, text="Folder:", font=FONTS["body_bold"], text_color=COLORS["text_primary"]).grid(
            row=0, column=0, padx=(12, 6), pady=10
        )
        self.folder_entry = ctk.CTkEntry(
            top_card,
            fg_color=COLORS["bg_input"],
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            font=FONTS["mono"],
        )
        self.folder_entry.insert(0, default_folder)
        self.folder_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=10)

        ctk.CTkButton(
            top_card,
            text="Browse...",
            width=86,
            fg_color=COLORS["bg_panel"],
            hover_color=COLORS["bg_card_hover"],
            command=self._browse,
        ).grid(row=0, column=2, padx=4, pady=10)

        ctk.CTkLabel(top_card, text="Older than (h):", font=FONTS["small"], text_color=COLORS["text_secondary"]).grid(
            row=0, column=3, padx=(8, 4)
        )
        self.age_var = tk.StringVar(value="0")
        ctk.CTkOptionMenu(
            top_card,
            values=["0", "24", "48", "168", "720"],
            variable=self.age_var,
            width=74,
            fg_color=COLORS["bg_input"],
            button_color=COLORS["bg_card_hover"],
            button_hover_color=COLORS["border"],
            text_color=COLORS["text_primary"],
        ).grid(row=0, column=4, padx=(0, 8))

        ctk.CTkButton(
            top_card,
            text="Find Files",
            width=104,
            fg_color=COLORS["accent_btn_bg"],
            hover_color=COLORS["accent_btn_hover"],
            text_color=COLORS["accent_btn_text"],
            font=FONTS["button"],
            command=self._trigger_scan,
        ).grid(row=0, column=5, padx=(4, 12), pady=10)

        # Pattern presets & custom input
        pat_card = ctk.CTkFrame(
            self,
            fg_color=COLORS["bg_card"],
            corner_radius=10,
            border_width=1,
            border_color=COLORS["border"],
        )
        pat_card.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        pat_card.grid_columnconfigure(1, weight=1)

        chips = ctk.CTkFrame(pat_card, fg_color="transparent")
        chips.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(8, 4))
        ctk.CTkLabel(chips, text="Presets:", font=FONTS["small"], text_color=COLORS["text_secondary"]).pack(side="left", padx=(0, 8))
        default_checked = {"Thumbs.db", "*.tmp", "*.bak", "*.old"}
        for preset in DEFAULT_FILETYPE_PRESETS:
            var = tk.BooleanVar(value=(preset in default_checked))
            self._preset_vars[preset] = var
            ctk.CTkCheckBox(
                chips,
                text=preset,
                variable=var,
                font=FONTS["small"],
                checkbox_width=15,
                checkbox_height=15,
                width=0,
                fg_color=COLORS["accent"],
                checkmark_color=COLORS["accent_btn_text"],
            ).pack(side="left", padx=(0, 10))

        ctk.CTkLabel(pat_card, text="Custom:", font=FONTS["small"], text_color=COLORS["text_secondary"]).grid(
            row=1, column=0, padx=(12, 6), pady=(2, 10), sticky="w"
        )
        self.custom_entry = ctk.CTkEntry(
            pat_card,
            placeholder_text="Optional extra patterns, comma-separated (e.g. .iso, *.cache, desktop.ini)",
            fg_color=COLORS["bg_input"],
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            font=FONTS["mono"],
        )
        self.custom_entry.grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=(2, 10))

        self.summary_lbl = ctk.CTkLabel(
            self,
            text="Never auto-selects anything. Protected folders, game saves, and cloud placeholders are always skipped.",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
        )
        self.summary_lbl.grid(row=2, column=0, sticky="ew", padx=6, pady=(0, 4))

        self.scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=COLORS["bg_panel"],
            corner_radius=12,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.scroll.grid(row=3, column=0, sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

        self._show_empty(
            "File-Type-Specific Cleaner",
            "Choose a folder, toggle presets like Thumbs.db or *.tmp (or type custom patterns), and click Find Files.",
        )

    def _browse(self) -> None:
        chosen = filedialog.askdirectory(title="Select Folder to Search")
        if chosen:
            self.folder_entry.delete(0, "end")
            self.folder_entry.insert(0, os.path.normpath(chosen))

    def get_scan_params(self) -> tuple[str, list[str], float]:
        folder = self.folder_entry.get().strip()
        patterns = [p for p, v in self._preset_vars.items() if v.get()]
        patterns.extend(parse_patterns(self.custom_entry.get()))
        try:
            age_h = float(self.age_var.get())
        except ValueError:
            age_h = 0.0
        return folder, patterns, age_h

    def _trigger_scan(self) -> None:
        folder, patterns, age_h = self.get_scan_params()
        self._on_scan(folder, patterns, age_h)

    def get_all_items(self) -> list[ScanItem]:
        return list(self._result.items) if self._result else []

    def _clear(self) -> None:
        for child in self.scroll.winfo_children():
            child.destroy()

    def _show_empty(self, title: str, subtitle: str) -> None:
        self._clear()
        box = ctk.CTkFrame(self.scroll, fg_color="transparent")
        box.grid(row=0, column=0, sticky="ew", pady=60)
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(box, text=title, font=FONTS["heading"], text_color=COLORS["text_primary"]).grid(row=0, column=0, pady=(0, 6))
        ctk.CTkLabel(box, text=subtitle, font=FONTS["body"], text_color=COLORS["text_secondary"], wraplength=540, justify="center").grid(row=1, column=0)

    def render_result(self, result: Optional[FileTypeScanResult]) -> None:
        self._result = result
        self._item_vars.clear()
        self._clear()
        if not result:
            return
        if result.blocked_reason:
            self.summary_lbl.configure(text=result.blocked_reason)
            self._show_empty("Scan Blocked or Invalid", result.blocked_reason)
            return

        total_b = sum(i.size_bytes for i in result.items)
        self.summary_lbl.configure(
            text=(
                f"Found {len(result.items)} matching file(s) ({format_bytes(total_b)}) in {result.duration_seconds:.2f}s  •  "
                f"Protected skipped: {result.skipped_protected}  •  Cloud/reparse skipped: {result.skipped_reparse_or_cloud}"
            )
        )
        if not result.items:
            self._show_empty("No matching files found", "Try broadening your patterns or lowering the minimum age filter.")
            return

        for idx, item in enumerate(result.items[:250]):
            rframe = ctk.CTkFrame(self.scroll, fg_color="transparent")
            rframe.grid(row=idx * 2, column=0, sticky="ew", padx=8, pady=2)
            rframe.grid_columnconfigure(1, weight=1)

            ivar = tk.BooleanVar(value=item.selected)
            self._item_vars[item.item_id] = ivar

            def _toggle(it=item, v=ivar) -> None:
                it.selected = bool(v.get())
                self._on_selection_changed()

            ctk.CTkCheckBox(
                rframe,
                text="",
                variable=ivar,
                width=22,
                command=_toggle,
                checkbox_width=16,
                checkbox_height=16,
                fg_color=COLORS["accent"],
                checkmark_color=COLORS["accent_btn_text"],
            ).grid(row=0, column=0, padx=(4, 4), sticky="n", pady=4)

            meta = ctk.CTkFrame(rframe, fg_color="transparent")
            meta.grid(row=0, column=1, sticky="ew")
            meta.grid_columnconfigure(0, weight=1)

            name_lbl = ctk.CTkLabel(meta, text=os.path.basename(item.path) or item.path, font=FONTS["body_bold"], text_color=COLORS["text_primary"], anchor="w")
            name_lbl.grid(row=0, column=0, sticky="w")
            path_lbl = ctk.CTkLabel(meta, text=item.path, font=FONTS["mono"], text_color=COLORS["text_muted"], anchor="w")
            path_lbl.grid(row=1, column=0, sticky="w")
            info_lbl = ctk.CTkLabel(meta, text=f"{item.reason}  •  Modified {item.modified_label}", font=FONTS["small"], text_color=COLORS["text_secondary"], anchor="w")
            info_lbl.grid(row=2, column=0, sticky="w")

            ctk.CTkLabel(rframe, text=item.size_label, font=FONTS["body_bold"], text_color=COLORS["text_primary"], width=86, anchor="e").grid(
                row=0, column=2, padx=(6, 4), sticky="ne", pady=4
            )
            ctk.CTkButton(
                rframe,
                text="Open",
                width=58,
                height=26,
                fg_color=COLORS["bg_card"],
                hover_color=COLORS["bg_card_hover"],
                font=FONTS["small"],
                command=lambda it=item: self._on_open_explorer(it),
            ).grid(row=0, column=3, padx=(4, 6), sticky="ne", pady=4)

            for target in (rframe, meta, name_lbl, path_lbl, info_lbl):
                bind_item_context_menu(target, on_open_explorer=lambda it=item: self._on_open_explorer(it))

            if idx < min(len(result.items), 250) - 1:
                sep = ctk.CTkFrame(self.scroll, height=1, fg_color=COLORS["border_subtle"])
                sep.grid(row=idx * 2 + 1, column=0, sticky="ew", padx=12)
