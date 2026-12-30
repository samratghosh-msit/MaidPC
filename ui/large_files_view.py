"""Large Files & Exact SHA-256 Duplicates read-only helper tab."""

from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from models import ScanItem, format_bytes
from scanners.large_files_scanner import LargeFilesResult
from ui.theme import COLORS, FONTS
from ui.widgets import bind_item_context_menu


class LargeFilesView(ctk.CTkFrame):
    """Read-only helper tab: choose a folder, inspect largest files & SHA-256 duplicates.

    Never auto-selects anything.
    """

    def __init__(
        self,
        master,
        *,
        on_scan_folder: Callable[[str, int], None],
        on_selection_changed: Callable[[], None],
        on_open_explorer: Callable[[ScanItem], None],
        **kwargs,
    ):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        self._on_scan_folder = on_scan_folder
        self._on_selection_changed = on_selection_changed
        self._on_open_explorer = on_open_explorer
        self._result: Optional[LargeFilesResult] = None
        self._item_vars: dict[str, tk.BooleanVar] = {}
        self._submode = tk.StringVar(value="Largest Files")
        self._sort_var = tk.StringVar(value="Size (Largest)")
        self._ext_filter_var = tk.StringVar(value="All")

        default_folder = str(Path.home() / "Downloads")
        if not os.path.isdir(default_folder):
            default_folder = str(Path.home())

        # Folder picker toolbar
        toolbar = ctk.CTkFrame(
            self,
            fg_color=COLORS["bg_card"],
            corner_radius=10,
            border_width=1,
            border_color=COLORS["border"],
        )
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        toolbar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            toolbar,
            text="Folder:",
            font=FONTS["body_bold"],
            text_color=COLORS["text_primary"],
        ).grid(row=0, column=0, padx=(12, 6), pady=10)

        self.folder_entry = ctk.CTkEntry(
            toolbar,
            fg_color=COLORS["bg_input"],
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            font=FONTS["mono"],
        )
        self.folder_entry.insert(0, default_folder)
        self.folder_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=10)

        ctk.CTkButton(
            toolbar,
            text="Browse...",
            width=90,
            fg_color=COLORS["bg_panel"],
            hover_color=COLORS["bg_card_hover"],
            text_color=COLORS["text_primary"],
            command=self._browse,
        ).grid(row=0, column=2, padx=6, pady=10)

        ctk.CTkLabel(
            toolbar,
            text="Min MB:",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
        ).grid(row=0, column=3, padx=(8, 4))

        self.min_mb_var = tk.StringVar(value="50")
        ctk.CTkEntry(
            toolbar,
            width=60,
            textvariable=self.min_mb_var,
            fg_color=COLORS["bg_input"],
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
        ).grid(row=0, column=4, padx=(0, 8))

        ctk.CTkButton(
            toolbar,
            text="Scan Folder",
            width=110,
            fg_color=COLORS["accent_btn_bg"],
            hover_color=COLORS["accent_btn_hover"],
            text_color=COLORS["accent_btn_text"],
            font=FONTS["button"],
            command=self._trigger_scan,
        ).grid(row=0, column=5, padx=(4, 12), pady=10)

        # Sub-tab switcher + summary
        sub_row = ctk.CTkFrame(self, fg_color="transparent")
        sub_row.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        sub_row.grid_columnconfigure(2, weight=1)

        self.switcher = ctk.CTkSegmentedButton(
            sub_row,
            values=["Largest Files", "Exact Duplicates"],
            variable=self._submode,
            command=lambda _v: self._refresh_list(),
            selected_color=COLORS["accent_soft"],
            selected_hover_color=COLORS["bg_card_hover"],
            text_color=COLORS["text_primary"],
            fg_color=COLORS["bg_card"],
            unselected_color=COLORS["bg_card"],
        )
        self.switcher.grid(row=0, column=0, sticky="w")

        controls = ctk.CTkFrame(sub_row, fg_color="transparent")
        controls.grid(row=0, column=1, sticky="w", padx=(12, 0))

        ctk.CTkLabel(controls, text="Sort:", font=FONTS["small"], text_color=COLORS["text_secondary"]).pack(side="left", padx=(0, 4))
        self.sort_menu = ctk.CTkOptionMenu(
            controls,
            values=["Size (Largest)", "Type (Extension)", "Date (Oldest)", "Date (Newest)"],
            variable=self._sort_var,
            command=lambda _v: self._refresh_list(),
            width=136,
            height=26,
            fg_color=COLORS["bg_card"],
            button_color=COLORS["bg_card_hover"],
            button_hover_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            font=FONTS["small"],
        )
        self.sort_menu.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(controls, text="Type:", font=FONTS["small"], text_color=COLORS["text_secondary"]).pack(side="left", padx=(0, 4))
        self.ext_menu = ctk.CTkOptionMenu(
            controls,
            values=["All"],
            variable=self._ext_filter_var,
            command=lambda _v: self._refresh_list(),
            width=86,
            height=26,
            fg_color=COLORS["bg_card"],
            button_color=COLORS["bg_card_hover"],
            button_hover_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            font=FONTS["small"],
        )
        self.ext_menu.pack(side="left")

        self.summary_lbl = ctk.CTkLabel(
            sub_row,
            text="Read-only helper — nothing is ever auto-selected.",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="e",
        )
        self.summary_lbl.grid(row=0, column=2, sticky="e", padx=8)

        self.scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=COLORS["bg_panel"],
            corner_radius=12,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.scroll.grid(row=2, column=0, sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

        self._show_empty(
            "Find Large Files & Exact Duplicates",
            "Choose a folder such as Downloads and click Scan Folder. Files are never auto-selected.",
        )

    def _browse(self) -> None:
        chosen = filedialog.askdirectory(title="Select Folder to Scan (Read-Only)")
        if chosen:
            self.folder_entry.delete(0, "end")
            self.folder_entry.insert(0, os.path.normpath(chosen))

    def _trigger_scan(self) -> None:
        folder = self.folder_entry.get().strip()
        try:
            min_mb = max(1, int(self.min_mb_var.get().strip() or "50"))
        except ValueError:
            min_mb = 50
            self.min_mb_var.set("50")
        self._on_scan_folder(folder, min_mb)

    def get_current_folder(self) -> str:
        return self.folder_entry.get().strip()

    def get_all_items(self) -> list[ScanItem]:
        if not self._result:
            return []
        items = list(self._result.largest_files)
        for grp in self._result.duplicate_groups:
            items.extend(grp.items)
        return items

    def render_result(self, result: Optional[LargeFilesResult]) -> None:
        self._result = result
        self._item_vars.clear()
        self._refresh_list()

    def _clear_scroll(self) -> None:
        for child in self.scroll.winfo_children():
            child.destroy()

    def _show_empty(self, title: str, subtitle: str) -> None:
        self._clear_scroll()
        box = ctk.CTkFrame(self.scroll, fg_color="transparent")
        box.grid(row=0, column=0, sticky="ew", pady=65)
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(box, text=title, font=FONTS["heading"], text_color=COLORS["text_primary"]).grid(row=0, column=0, pady=(0, 6))
        ctk.CTkLabel(box, text=subtitle, font=FONTS["body"], text_color=COLORS["text_secondary"], wraplength=540, justify="center").grid(row=1, column=0)

    def _refresh_list(self) -> None:
        if self._result is None:
            return

        if self._result.blocked_reason:
            self.summary_lbl.configure(text=self._result.blocked_reason)
            self._show_empty("Folder Blocked by Safety Rules", self._result.blocked_reason)
            return

        reclaimable = sum(g.reclaimable_bytes for g in self._result.duplicate_groups)
        self.summary_lbl.configure(
            text=(
                f"{len(self._result.largest_files)} large files  •  "
                f"{len(self._result.duplicate_groups)} duplicate groups ({format_bytes(reclaimable)} reclaimable)  •  "
                f"{self._result.duration_seconds:.2f}s"
            )
        )

        self._clear_scroll()
        mode = self._submode.get()

        if mode == "Largest Files":
            exts = sorted({os.path.splitext(i.path)[1].lower() or "(no ext)" for i in self._result.largest_files})
            self.ext_menu.configure(values=["All"] + exts)
            if self._ext_filter_var.get() not in (["All"] + exts):
                self._ext_filter_var.set("All")

            filtered = list(self._result.largest_files)
            selected_ext = self._ext_filter_var.get()
            if selected_ext != "All":
                filtered = [
                    i for i in filtered
                    if (os.path.splitext(i.path)[1].lower() or "(no ext)") == selected_ext
                ]

            sort_key = self._sort_var.get()
            if sort_key == "Type (Extension)":
                filtered.sort(key=lambda i: (os.path.splitext(i.path)[1].lower(), -i.size_bytes))
            elif sort_key == "Date (Oldest)":
                filtered.sort(key=lambda i: (i.last_modified or 0.0, -i.size_bytes))
            elif sort_key == "Date (Newest)":
                filtered.sort(key=lambda i: (-(i.last_modified or 0.0), -i.size_bytes))
            else:
                filtered.sort(key=lambda i: -i.size_bytes)

            if not filtered:
                self._show_empty("No large files found", "Try lowering the Min MB threshold, changing Type filter, or choosing another folder.")
                return
            for idx, item in enumerate(filtered):
                self._render_row(self.scroll, item, idx)
        else:
            if not self._result.duplicate_groups:
                self._show_empty("No exact duplicates found", "No identical files (matching SHA-256) were found in this folder.")
                return
            row = 0
            for g_idx, group in enumerate(self._result.duplicate_groups, start=1):
                gcard = ctk.CTkFrame(
                    self.scroll,
                    fg_color=COLORS["bg_card"],
                    corner_radius=10,
                    border_width=1,
                    border_color=COLORS["border"],
                )
                gcard.grid(row=row, column=0, sticky="ew", padx=8, pady=5)
                gcard.grid_columnconfigure(0, weight=1)
                row += 1

                hdr = ctk.CTkLabel(
                    gcard,
                    text=(
                        f"Group #{g_idx}  •  {len(group.items)} identical copies  •  "
                        f"{format_bytes(group.size_bytes)} each  •  "
                        f"SHA-256: {group.sha256[:16]}..."
                    ),
                    font=FONTS["small"],
                    text_color=COLORS["accent"],
                    anchor="w",
                )
                hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))

                inner = ctk.CTkFrame(gcard, fg_color=COLORS["bg_input"], corner_radius=6)
                inner.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 8))
                inner.grid_columnconfigure(0, weight=1)
                for idx, item in enumerate(group.items):
                    self._render_row(inner, item, idx)

    def _render_row(self, parent: ctk.CTkFrame, item: ScanItem, row: int) -> None:
        rframe = ctk.CTkFrame(parent, fg_color="transparent")
        rframe.grid(row=row, column=0, sticky="ew", padx=6, pady=2)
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
        meta.grid(row=0, column=1, sticky="ew", pady=2)
        meta.grid_columnconfigure(0, weight=1)

        name_lbl = ctk.CTkLabel(
            meta,
            text=os.path.basename(item.path) or item.path,
            font=FONTS["body_bold"],
            text_color=COLORS["text_primary"],
            anchor="w",
        )
        name_lbl.grid(row=0, column=0, sticky="w")

        path_lbl = ctk.CTkLabel(
            meta,
            text=item.path,
            font=FONTS["mono"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        path_lbl.grid(row=1, column=0, sticky="w")

        info_lbl = ctk.CTkLabel(
            meta,
            text=f"Modified {item.modified_label}",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
        )
        info_lbl.grid(row=2, column=0, sticky="w")

        ctk.CTkLabel(
            rframe,
            text=item.size_label,
            font=FONTS["body_bold"],
            text_color=COLORS["text_primary"],
            width=86,
            anchor="e",
        ).grid(row=0, column=2, padx=(6, 4), sticky="ne", pady=4)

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
