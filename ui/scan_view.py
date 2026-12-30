"""Grouped expandable scan results view shared by System, Caches, and Remnants tabs."""

from __future__ import annotations

import os
import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from models import ScanCategory, ScanItem, ScanResult, format_bytes
from ui.theme import COLORS, FONTS
from ui.widgets import bind_item_context_menu


class GroupedScanView(ctk.CTkFrame):
    """Renders categorized scan items with checkboxes, badges, warnings, and context menus."""

    def __init__(
        self,
        master,
        *,
        empty_title: str,
        empty_subtitle: str,
        on_selection_changed: Callable[[], None],
        on_open_explorer: Callable[[ScanItem], None],
        on_add_keep_list: Callable[[ScanItem], None],
        **kwargs,
    ):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._empty_title = empty_title
        self._empty_subtitle = empty_subtitle
        self._on_selection_changed = on_selection_changed
        self._on_open_explorer = on_open_explorer
        self._on_add_keep_list = on_add_keep_list

        self._result: Optional[ScanResult] = None
        self._item_vars: dict[str, tk.BooleanVar] = {}
        self._cat_vars: dict[str, tk.BooleanVar] = {}
        self._expanded: dict[str, bool] = {}

        self.summary_bar = ctk.CTkLabel(
            self,
            text="",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
        )
        self.summary_bar.grid(row=0, column=0, sticky="ew", padx=6, pady=(0, 6))

        self.scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=COLORS["bg_panel"],
            corner_radius=12,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.scroll.grid(row=1, column=0, sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

        self._show_empty(self._empty_title, self._empty_subtitle)

    def _clear_scroll(self) -> None:
        for child in self.scroll.winfo_children():
            child.destroy()

    def _show_empty(self, title: str, subtitle: str) -> None:
        self._clear_scroll()
        box = ctk.CTkFrame(self.scroll, fg_color="transparent")
        box.grid(row=0, column=0, sticky="ew", pady=70)
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            box,
            text=title,
            font=FONTS["heading"],
            text_color=COLORS["text_primary"],
        ).grid(row=0, column=0, pady=(0, 6))
        ctk.CTkLabel(
            box,
            text=subtitle,
            font=FONTS["body"],
            text_color=COLORS["text_secondary"],
            wraplength=520,
            justify="center",
        ).grid(row=1, column=0)

    def render_result(self, result: Optional[ScanResult]) -> None:
        self._result = result
        self._item_vars.clear()
        self._cat_vars.clear()

        if result is None:
            self.summary_bar.configure(text="")
            self._show_empty(self._empty_title, self._empty_subtitle)
            return

        if result.cancelled:
            self.summary_bar.configure(text="Scan cancelled.")

        if not result.categories:
            self.summary_bar.configure(
                text=(
                    f"Completed in {result.duration_seconds:.2f}s  •  "
                    f"Protected skipped: {result.skipped_protected}  •  "
                    f"Cloud/reparse skipped: {result.skipped_reparse_or_cloud}"
                )
            )
            self._show_empty(
                "Everything looks clean!",
                "No unimportant files or remnants matched this category.",
            )
            return

        self.summary_bar.configure(
            text=(
                f"Found {result.total_items} items ({format_bytes(result.total_bytes)}) in "
                f"{result.duration_seconds:.2f}s  •  "
                f"Protected skipped: {result.skipped_protected}  •  "
                f"Cloud/reparse skipped: {result.skipped_reparse_or_cloud}  •  "
                f"Right-click any row for Explorer / Keep List"
            )
        )

        self._clear_scroll()
        row_idx = 0

        for cat in result.categories:
            if cat.name not in self._expanded:
                # Expand categories that have items (keep Low/Medium compact if huge)
                self._expanded[cat.name] = len(cat.items) <= 40

            card = ctk.CTkFrame(
                self.scroll,
                fg_color=COLORS["bg_card"],
                corner_radius=10,
                border_width=1,
                border_color=COLORS["border"],
            )
            card.grid(row=row_idx, column=0, sticky="ew", padx=8, pady=6)
            card.grid_columnconfigure(0, weight=1)
            row_idx += 1

            self._render_category_card(card, cat)

    def _render_category_card(self, card: ctk.CTkFrame, cat: ScanCategory) -> None:
        header = ctk.CTkFrame(card, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        header.grid_columnconfigure(1, weight=1)

        all_selected = bool(cat.items) and all(i.selected for i in cat.items)
        cat_var = tk.BooleanVar(value=all_selected)
        self._cat_vars[cat.name] = cat_var

        def _toggle_cat(c=cat, v=cat_var) -> None:
            new_val = bool(v.get())
            for item in c.items:
                if item.read_only_preview:
                    item.selected = False
                    continue
                item.selected = new_val
                iv = self._item_vars.get(item.item_id)
                if iv is not None:
                    iv.set(new_val)
            self._on_selection_changed()

        all_read_only = bool(cat.items) and all(i.read_only_preview for i in cat.items)
        cb = ctk.CTkCheckBox(
            header,
            text="",
            variable=cat_var,
            width=24,
            command=_toggle_cat,
            checkbox_width=18,
            checkbox_height=18,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            checkmark_color=COLORS["accent_btn_text"],
            state="disabled" if all_read_only else "normal",
        )
        cb.grid(row=0, column=0, padx=(0, 6))

        info_box = ctk.CTkFrame(header, fg_color="transparent")
        info_box.grid(row=0, column=1, sticky="ew")
        info_box.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            info_box,
            text=f"{cat.name}  ({cat.item_count})",
            font=FONTS["subheading"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            info_box,
            text=cat.description,
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
            wraplength=650,
            justify="left",
        ).grid(row=1, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text=format_bytes(cat.total_bytes),
            font=FONTS["body_bold"],
            text_color=COLORS["accent"],
        ).grid(row=0, column=2, padx=(10, 12))

        is_exp = self._expanded.get(cat.name, True)

        def _toggle_expand(c_name=cat.name) -> None:
            self._expanded[c_name] = not self._expanded.get(c_name, True)
            self.render_result(self._result)

        ctk.CTkButton(
            header,
            text="Hide" if is_exp else "Show",
            width=58,
            height=26,
            fg_color=COLORS["bg_panel"],
            hover_color=COLORS["bg_card_hover"],
            text_color=COLORS["text_secondary"],
            font=FONTS["small"],
            command=_toggle_expand,
        ).grid(row=0, column=3)

        body_row = 1
        for warn in cat.warnings:
            wframe = ctk.CTkFrame(card, fg_color=COLORS["warning_bg"], corner_radius=6)
            wframe.grid(row=body_row, column=0, sticky="ew", padx=12, pady=(0, 6))
            ctk.CTkLabel(
                wframe,
                text=f"Warning: {warn}",
                font=FONTS["small"],
                text_color=COLORS["warning"],
                anchor="w",
                wraplength=760,
                justify="left",
            ).pack(anchor="w", padx=10, pady=5)
            body_row += 1

        if not is_exp or not cat.items:
            return

        list_frame = ctk.CTkFrame(card, fg_color=COLORS["bg_input"], corner_radius=8)
        list_frame.grid(row=body_row, column=0, sticky="ew", padx=12, pady=(0, 10))
        list_frame.grid_columnconfigure(0, weight=1)

        # Render up to 150 rows per category to keep scrolling responsive
        visible_items = cat.items[:150]
        last_idx = len(visible_items) - 1
        for idx, item in enumerate(visible_items):
            self._render_item_row(list_frame, cat, item, idx * 2, show_separator=(idx < last_idx))

        if len(cat.items) > len(visible_items):
            ctk.CTkLabel(
                list_frame,
                text=f"... and {len(cat.items) - len(visible_items)} more items included in this category.",
                font=FONTS["small"],
                text_color=COLORS["text_muted"],
                anchor="w",
            ).grid(row=len(visible_items) * 2, column=0, sticky="w", padx=12, pady=6)

    def _render_item_row(
        self,
        parent: ctk.CTkFrame,
        cat: ScanCategory,
        item: ScanItem,
        row: int,
        *,
        show_separator: bool = False,
    ) -> None:
        item_row = ctk.CTkFrame(parent, fg_color="transparent")
        item_row.grid(row=row, column=0, sticky="ew", padx=6, pady=2)
        item_row.grid_columnconfigure(1, weight=1)

        ivar = tk.BooleanVar(value=item.selected)
        self._item_vars[item.item_id] = ivar

        def _on_toggle(it=item, v=ivar, c=cat) -> None:
            it.selected = bool(v.get())
            cv = self._cat_vars.get(c.name)
            if cv is not None:
                cv.set(all(x.selected for x in c.items))
            self._on_selection_changed()

        cb = ctk.CTkCheckBox(
            item_row,
            text="",
            variable=ivar,
            width=22,
            command=_on_toggle,
            checkbox_width=16,
            checkbox_height=16,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            checkmark_color=COLORS["accent_btn_text"],
            state="disabled" if item.read_only_preview else "normal",
        )
        cb.grid(row=0, column=0, padx=(4, 4), pady=4, sticky="n")

        meta = ctk.CTkFrame(item_row, fg_color="transparent")
        meta.grid(row=0, column=1, sticky="ew", pady=2)
        meta.grid_columnconfigure(0, weight=1)

        display_name = "Windows Recycle Bin" if item.is_recycle_bin else (os.path.basename(item.path) or item.path)
        top_line = ctk.CTkFrame(meta, fg_color="transparent")
        top_line.grid(row=0, column=0, sticky="ew")

        name_lbl = ctk.CTkLabel(
            top_line,
            text=display_name,
            font=FONTS["body_bold"],
            text_color=COLORS["text_primary"],
            anchor="w",
        )
        name_lbl.pack(side="left")

        if item.confidence:
            bg, fg = {
                "High": (COLORS["badge_high"], COLORS["badge_high_text"]),
                "Medium": (COLORS["badge_med"], COLORS["badge_med_text"]),
            }.get(item.confidence, (COLORS["badge_low"], COLORS["badge_low_text"]))
            badge = ctk.CTkLabel(
                top_line,
                text=f" {item.confidence} ",
                font=("Segoe UI", 10, "bold"),
                fg_color=bg,
                text_color=fg,
                corner_radius=5,
                height=18,
            )
            badge.pack(side="left", padx=(8, 0))

        if item.read_only_preview:
            ro_badge = ctk.CTkLabel(
                top_line,
                text=" Info Only ",
                font=("Segoe UI", 10, "bold"),
                fg_color=COLORS["badge_low"],
                text_color=COLORS["badge_low_text"],
                corner_radius=5,
                height=18,
            )
            ro_badge.pack(side="left", padx=(8, 0))

        if item.app_running:
            rb = ctk.CTkLabel(
                top_line,
                text=" Running ",
                font=("Segoe UI", 10, "bold"),
                fg_color=COLORS["warning_bg"],
                text_color=COLORS["warning"],
                corner_radius=5,
                height=18,
            )
            rb.pack(side="left", padx=(8, 0))

        path_lbl = ctk.CTkLabel(
            meta,
            text=item.path,
            font=FONTS["mono"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        path_lbl.grid(row=1, column=0, sticky="w")

        reason_text = item.reason
        if item.note:
            reason_text += f"  •  {item.note}"
        if item.last_modified:
            reason_text += f"  •  Modified {item.modified_label}"
        reason_lbl = ctk.CTkLabel(
            meta,
            text=reason_text,
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
            wraplength=680,
            justify="left",
        )
        reason_lbl.grid(row=2, column=0, sticky="w")

        size_lbl = ctk.CTkLabel(
            item_row,
            text=f"{item.size_label}\n{item.file_count} item{'s' if item.file_count != 1 else ''}",
            font=FONTS["small"],
            text_color=COLORS["text_primary"],
            justify="right",
            width=92,
        )
        size_lbl.grid(row=0, column=2, padx=(8, 8), sticky="ne", pady=4)

        # Attach right-click menu to every visible label/container on the row
        open_cb = lambda it=item: self._on_open_explorer(it)
        keep_cb = None if item.is_recycle_bin else (lambda it=item: self._on_add_keep_list(it))
        keep_lbl = f"Add '{item.keep_key or os.path.basename(item.path)}' to Keep List"
        for target in (item_row, meta, top_line, name_lbl, path_lbl, reason_lbl, size_lbl):
            bind_item_context_menu(
                target,
                on_open_explorer=open_cb,
                on_add_keep_list=keep_cb,
                keep_label=keep_lbl,
            )

        if show_separator:
            sep = ctk.CTkFrame(parent, height=1, fg_color=COLORS["border_subtle"])
            sep.grid(row=row + 1, column=0, sticky="ew", padx=10)

    def sync_checkboxes(self) -> None:
        if not self._result:
            return
        for cat in self._result.categories:
            for item in cat.items:
                iv = self._item_vars.get(item.item_id)
                if iv is not None:
                    iv.set(item.selected)
            cv = self._cat_vars.get(cat.name)
            if cv is not None:
                cv.set(bool(cat.items) and all(i.selected for i in cat.items))
