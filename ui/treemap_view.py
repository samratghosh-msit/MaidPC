"""Interactive visual disk space map (squarified treemap) using native Tkinter Canvas."""

from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from models import TreemapNode, format_bytes
from safety import open_in_explorer
from scanners.treemap_scanner import (
    TreemapRect,
    TreemapScanResult,
    compute_squarified_layout,
    explain_known_path,
)
from ui.theme import COLORS, FONTS


_DIR_PALETTE = [
    "#3B5998", "#2B6E75", "#514B82", "#7C6038", "#355C7D",
    "#2F6B55", "#484D7A", "#6D5B47", "#36687A", "#5E4B78",
]
_FILE_PALETTE = [
    "#32323D", "#2A2A34", "#3B3B47", "#262630",
]


def _pick_color(node: TreemapNode, index: int) -> str:
    if node.name.startswith("(") and node.name.endswith("smaller items)"):
        return "#1E1E26"
    if node.is_dir:
        return _DIR_PALETTE[index % len(_DIR_PALETTE)]
    return _FILE_PALETTE[index % len(_FILE_PALETTE)]


class TreemapView(ctk.CTkFrame):
    """WizTree-inspired interactive folder treemap (read-only visualization)."""

    def __init__(
        self,
        master,
        *,
        on_scan_folder: Callable[[str], None],
        **kwargs,
    ):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        self._on_scan_folder = on_scan_folder
        self._result: Optional[TreemapScanResult] = None
        self._history_stack: list[TreemapNode] = []
        self._current_node: Optional[TreemapNode] = None
        self._rects: list[TreemapRect] = []
        self._hovered_idx: Optional[int] = None

        default_root = str(Path.home())

        # Toolbar
        toolbar = ctk.CTkFrame(
            self,
            fg_color=COLORS["bg_card"],
            corner_radius=10,
            border_width=1,
            border_color=COLORS["border"],
        )
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        toolbar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(toolbar, text="Folder:", font=FONTS["body_bold"], text_color=COLORS["text_primary"]).grid(
            row=0, column=0, padx=(12, 6), pady=10
        )

        self.folder_entry = ctk.CTkEntry(
            toolbar,
            fg_color=COLORS["bg_input"],
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            font=FONTS["mono"],
        )
        self.folder_entry.insert(0, default_root)
        self.folder_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=10)

        ctk.CTkButton(
            toolbar,
            text="Browse...",
            width=86,
            fg_color=COLORS["bg_panel"],
            hover_color=COLORS["bg_card_hover"],
            command=self._browse,
        ).grid(row=0, column=2, padx=4, pady=10)

        ctk.CTkButton(
            toolbar,
            text="C:\\",
            width=46,
            fg_color=COLORS["bg_panel"],
            hover_color=COLORS["bg_card_hover"],
            command=lambda: self._set_folder("C:\\"),
        ).grid(row=0, column=3, padx=4, pady=10)

        ctk.CTkButton(
            toolbar,
            text="Map Space",
            width=106,
            fg_color=COLORS["accent_btn_bg"],
            hover_color=COLORS["accent_btn_hover"],
            text_color=COLORS["accent_btn_text"],
            font=FONTS["button"],
            command=self._trigger_scan,
        ).grid(row=0, column=4, padx=(6, 12), pady=10)

        # Breadcrumb + Up button bar
        nav = ctk.CTkFrame(self, fg_color="transparent")
        nav.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        nav.grid_columnconfigure(1, weight=1)

        self.up_btn = ctk.CTkButton(
            nav,
            text="Up",
            width=60,
            height=26,
            fg_color=COLORS["bg_card"],
            hover_color=COLORS["bg_card_hover"],
            state="disabled",
            command=self._go_up,
        )
        self.up_btn.grid(row=0, column=0, padx=(0, 8))

        self.breadcrumb_lbl = ctk.CTkLabel(
            nav,
            text="Read-only visual space map — click any folder block to drill down; right-click to open in Explorer.",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
        )
        self.breadcrumb_lbl.grid(row=0, column=1, sticky="ew")

        # Canvas + right-side File-Type Breakdown panel
        content = ctk.CTkFrame(self, fg_color="transparent")
        content.grid(row=2, column=0, sticky="nsew")
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(0, weight=1)

        canvas_card = ctk.CTkFrame(
            content,
            fg_color=COLORS["bg_panel"],
            corner_radius=12,
            border_width=1,
            border_color=COLORS["border"],
        )
        canvas_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        canvas_card.grid_columnconfigure(0, weight=1)
        canvas_card.grid_rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(
            canvas_card,
            bg=COLORS["bg_input"],
            highlightthickness=0,
            cursor="hand2",
        )
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        self.hover_lbl = ctk.CTkLabel(
            canvas_card,
            text="Hover over any block to inspect size, share, file count, and plain-English safety note.",
            font=FONTS["mono"],
            text_color=COLORS["text_secondary"],
            anchor="w",
            wraplength=680,
            justify="left",
        )
        self.hover_lbl.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))

        self.explain_lbl = ctk.CTkLabel(
            canvas_card,
            text="",
            font=FONTS["small"],
            text_color=COLORS["badge_high_text"],
            anchor="w",
            wraplength=680,
            justify="left",
        )
        self.explain_lbl.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))

        self.breakdown_card = ctk.CTkFrame(
            content,
            width=215,
            fg_color=COLORS["bg_panel"],
            corner_radius=12,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.breakdown_card.grid(row=0, column=1, sticky="nsew")
        self.breakdown_card.grid_propagate(False)
        self.breakdown_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self.breakdown_card,
            text="File-Type Breakdown",
            font=FONTS["subheading"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))

        self.breakdown_body = ctk.CTkFrame(self.breakdown_card, fg_color="transparent")
        self.breakdown_body.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.breakdown_body.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self.breakdown_body,
            text="Run 'Map Space' to see top extensions.",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            wraplength=180,
            justify="left",
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=4)

        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Button-3>", self._on_right_click)

    def _set_folder(self, folder: str) -> None:
        self.folder_entry.delete(0, "end")
        self.folder_entry.insert(0, folder)

    def _browse(self) -> None:
        chosen = filedialog.askdirectory(title="Select Folder or Drive to Map")
        if chosen:
            self._set_folder(os.path.normpath(chosen))

    def get_current_folder(self) -> str:
        return self.folder_entry.get().strip()

    def _trigger_scan(self) -> None:
        self._on_scan_folder(self.get_current_folder())

    def render_result(self, result: Optional[TreemapScanResult]) -> None:
        self._result = result
        self._history_stack.clear()
        self._current_node = result.root if result else None
        self._update_breadcrumb()
        self._render_breakdown()
        self._redraw()

    def _render_breakdown(self) -> None:
        for child in self.breakdown_body.winfo_children():
            child.destroy()
        if not self._result or not self._result.ext_bytes:
            ctk.CTkLabel(
                self.breakdown_body,
                text="No extension data yet.",
                font=FONTS["small"],
                text_color=COLORS["text_muted"],
            ).grid(row=0, column=0, sticky="w", padx=4)
            return

        total = float(max(1, sum(self._result.ext_bytes.values())))
        top_items = list(self._result.ext_bytes.items())[:10]
        for idx, (ext, sz) in enumerate(top_items):
            ratio = max(0.0, min(1.0, sz / total))
            row = ctk.CTkFrame(self.breakdown_body, fg_color="transparent")
            row.grid(row=idx, column=0, sticky="ew", pady=4)
            row.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(row, text=ext, font=FONTS["mono"], text_color=COLORS["text_primary"], anchor="w").grid(
                row=0, column=0, sticky="w"
            )
            ctk.CTkLabel(row, text=f"{format_bytes(sz)}", font=FONTS["small"], text_color=COLORS["text_secondary"], anchor="e").grid(
                row=0, column=1, sticky="e"
            )
            bar = ctk.CTkProgressBar(row, height=5, corner_radius=3, fg_color=COLORS["bg_input"], progress_color=_DIR_PALETTE[idx % len(_DIR_PALETTE)])
            bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
            bar.set(ratio)

    def _go_up(self) -> None:
        if not self._history_stack:
            return
        self._current_node = self._history_stack.pop()
        self._update_breadcrumb()
        self._redraw()

    def _drill_into(self, node: TreemapNode) -> None:
        if not node.is_dir or not node.children or self._current_node is None:
            return
        self._history_stack.append(self._current_node)
        self._current_node = node
        self._update_breadcrumb()
        self._redraw()

    def _update_breadcrumb(self) -> None:
        self.up_btn.configure(state="normal" if self._history_stack else "disabled")
        if not self._result:
            return
        if self._result.error:
            self.breadcrumb_lbl.configure(text=self._result.error)
            return
        if not self._current_node:
            return
        cloud_note = (
            f"  •  Cloud/reparse skipped: {self._result.skipped_reparse_or_cloud}"
            if self._result.skipped_reparse_or_cloud
            else ""
        )
        self.breadcrumb_lbl.configure(
            text=(
                f"{self._current_node.path}  •  {format_bytes(self._current_node.size_bytes)}  •  "
                f"{self._current_node.file_count} files  •  {self._result.duration_seconds:.2f}s{cloud_note}"
            )
        )

    def _redraw(self) -> None:
        self.canvas.delete("all")
        self._rects.clear()
        self._hovered_idx = None

        w = float(self.canvas.winfo_width())
        h = float(self.canvas.winfo_height())
        if w < 10 or h < 10:
            return

        if not self._current_node or not self._current_node.children:
            msg = (
                self._result.error
                if (self._result and self._result.error)
                else "Click 'Map Space' to visualize disk usage."
            )
            self.canvas.create_text(
                w / 2, h / 2, text=msg, fill=COLORS["text_secondary"], font=FONTS["heading"], width=w - 60
            )
            return

        self._rects = compute_squarified_layout(self._current_node.children, 2, 2, w - 4, h - 4)
        total = max(1, self._current_node.size_bytes)

        for idx, r in enumerate(self._rects):
            color = _pick_color(r.node, idx)
            self.canvas.create_rectangle(
                r.x, r.y, r.x + r.w, r.y + r.h,
                fill=color,
                outline=COLORS["bg_input"],
                width=2,
                tags=(f"rect_{idx}",),
            )
            if r.w >= 68 and r.h >= 34:
                pct = (r.node.size_bytes / total) * 100.0
                label = f"{r.node.name}\n{format_bytes(r.node.size_bytes)} ({pct:.1f}%)"
                # Truncate long names to fit comfortably
                max_chars = max(8, int(r.w / 7.5))
                short_name = r.node.name if len(r.node.name) <= max_chars else r.node.name[: max_chars - 2] + ".."
                label = f"{short_name}\n{format_bytes(r.node.size_bytes)}"
                if r.h >= 50:
                    label += f" ({pct:.1f}%)"
                self.canvas.create_text(
                    r.x + 8, r.y + 8,
                    text=label,
                    fill="#FFFFFF",
                    font=("Segoe UI", 9, "bold"),
                    anchor="nw",
                )
            elif r.w >= 46 and r.h >= 18:
                short = format_bytes(r.node.size_bytes)
                self.canvas.create_text(
                    r.x + r.w / 2, r.y + r.h / 2,
                    text=short,
                    fill="#FFFFFF",
                    font=("Segoe UI", 8),
                )

    def _hit_test(self, x: float, y: float) -> Optional[int]:
        for idx, r in enumerate(self._rects):
            if r.x <= x <= r.x + r.w and r.y <= y <= r.y + r.h:
                return idx
        return None

    def _on_motion(self, event: tk.Event) -> None:
        idx = self._hit_test(event.x, event.y)
        if idx == self._hovered_idx:
            return
        if self._hovered_idx is not None:
            self.canvas.itemconfigure(f"rect_{self._hovered_idx}", outline=COLORS["bg_input"], width=2)
        self._hovered_idx = idx
        if idx is None or not self._current_node:
            self.hover_lbl.configure(text="Hover over any block to inspect size, share, file count, and plain-English safety note.")
            self.explain_lbl.configure(text="")
            return
        self.canvas.itemconfigure(f"rect_{idx}", outline="#FFFFFF", width=2)
        node = self._rects[idx].node
        total = max(1, self._current_node.size_bytes)
        pct = (node.size_bytes / total) * 100.0
        kind = "Folder" if node.is_dir else "File"
        hint = " (click to drill down)" if (node.is_dir and node.children) else ""
        self.hover_lbl.configure(
            text=f"{kind}: {node.path}  •  {format_bytes(node.size_bytes)} ({pct:.1f}%)  •  {node.file_count} files{hint}"
        )
        explanation = explain_known_path(node.path)
        if explanation:
            color = COLORS["danger"] if explanation.startswith("PROTECTED:") else COLORS["badge_high_text"]
            self.explain_lbl.configure(text=f"Note: {explanation}", text_color=color)
        else:
            self.explain_lbl.configure(text="")

    def _on_leave(self, _event: tk.Event) -> None:
        if self._hovered_idx is not None:
            self.canvas.itemconfigure(f"rect_{self._hovered_idx}", outline=COLORS["bg_input"], width=2)
            self._hovered_idx = None

    def _on_click(self, event: tk.Event) -> None:
        idx = self._hit_test(event.x, event.y)
        if idx is None:
            return
        node = self._rects[idx].node
        if node.is_dir and node.children:
            self._drill_into(node)

    def _on_right_click(self, event: tk.Event) -> None:
        idx = self._hit_test(event.x, event.y)
        if idx is None:
            return
        node = self._rects[idx].node
        menu = tk.Menu(
            self.canvas,
            tearoff=0,
            bg=COLORS["bg_card"],
            fg=COLORS["text_primary"],
            activebackground=COLORS["accent_soft"],
            activeforeground=COLORS["accent"],
            relief="flat",
        )
        if node.is_dir and node.children:
            menu.add_command(label="Drill Down", command=lambda n=node: self._drill_into(n))
        menu.add_command(label="Open in Explorer", command=lambda p=node.path: open_in_explorer(p))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
