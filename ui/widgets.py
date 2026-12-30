"""Reusable UI widgets and dialogs for MaidPC."""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from models import DriveInfo, format_bytes
from ui.theme import COLORS, FONTS


class DriveSpaceBar(ctk.CTkFrame):
    """Displays C: drive usage and free space, plus optional before/after delta."""

    def __init__(self, master, **kwargs):
        super().__init__(master, fg_color=COLORS["bg_card"], corner_radius=10, border_width=1, border_color=COLORS["border"], **kwargs)
        self.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        header.grid_columnconfigure(0, weight=1)

        self.title_lbl = ctk.CTkLabel(
            header,
            text="Local Disk (C:)",
            font=FONTS["small"],
            text_color=COLORS["text_primary"],
            anchor="w",
        )
        self.title_lbl.grid(row=0, column=0, sticky="w")

        self.delta_lbl = ctk.CTkLabel(
            header,
            text="",
            font=FONTS["small"],
            text_color=COLORS["badge_high_text"],
            anchor="e",
        )
        self.delta_lbl.grid(row=0, column=1, sticky="e")

        self.bar = ctk.CTkProgressBar(
            self,
            height=5,
            corner_radius=3,
            fg_color=COLORS["bg_input"],
            progress_color=COLORS["accent"],
        )
        self.bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(2, 6))
        self.bar.set(0.0)

        self.detail_lbl = ctk.CTkLabel(
            self,
            text="Checking disk space...",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
        )
        self.detail_lbl.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))

    def update_drive(self, info: DriveInfo, before_free: Optional[int] = None) -> None:
        media_tag = f"  [{info.media_type}]" if info.media_type in ("SSD", "HDD") else ""
        self.title_lbl.configure(text=f"Local Disk ({info.drive}){media_tag}")
        ratio = info.used_ratio
        self.bar.set(ratio)
        color = COLORS["danger"] if ratio >= 0.90 else (COLORS["warning"] if ratio >= 0.80 else COLORS["accent"])
        self.bar.configure(progress_color=color)
        ssd_note = " • SSD safe mode" if info.media_type == "SSD" else ""
        self.detail_lbl.configure(
            text=f"{format_bytes(info.free_bytes)} free of {format_bytes(info.total_bytes)} ({int(ratio * 100)}% used){ssd_note}"
        )
        if before_free is not None:
            diff = info.free_bytes - before_free
            if diff > 0:
                self.delta_lbl.configure(text=f"+{format_bytes(diff)} freed")
            else:
                self.delta_lbl.configure(text="")


class ConfirmActionDialog(ctk.CTkToplevel):
    """Modal confirmation dialog with clear permanent-delete warning when applicable."""

    def __init__(
        self,
        master,
        *,
        title: str,
        message: str,
        detail: str = "",
        confirm_text: str = "Confirm Clean",
        danger: bool = False,
        on_confirm: Optional[Callable[[], None]] = None,
    ):
        super().__init__(master)
        self.title(title)
        self.geometry("490x260")
        self.resizable(False, False)
        self.configure(fg_color=COLORS["bg_panel"])
        self.transient(master)
        self.grab_set()
        self._confirmed = False
        self._on_confirm = on_confirm

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        title_color = COLORS["danger"] if danger else COLORS["text_primary"]
        ctk.CTkLabel(
            self,
            text=title,
            font=FONTS["heading"],
            text_color=title_color,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 6))

        body = ctk.CTkFrame(
            self,
            fg_color=COLORS["danger_bg"] if danger else COLORS["bg_card"],
            corner_radius=8,
            border_width=1,
            border_color=COLORS["danger"] if danger else COLORS["border"],
        )
        body.grid(row=1, column=0, sticky="nsew", padx=20, pady=6)
        body.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            body,
            text=message,
            font=FONTS["body"],
            text_color=COLORS["text_primary"],
            justify="left",
            wraplength=420,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 4))

        if detail:
            ctk.CTkLabel(
                body,
                text=detail,
                font=FONTS["small"],
                text_color=COLORS["text_secondary"],
                justify="left",
                wraplength=420,
                anchor="w",
            ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.grid(row=2, column=0, sticky="e", padx=20, pady=(10, 18))

        ctk.CTkButton(
            btns,
            text="Cancel",
            width=100,
            fg_color=COLORS["bg_card"],
            hover_color=COLORS["bg_card_hover"],
            text_color=COLORS["text_primary"],
            command=self._cancel,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btns,
            text=confirm_text,
            width=150,
            fg_color=COLORS["danger"] if danger else COLORS["success"],
            hover_color=COLORS["danger_hover"] if danger else COLORS["success_hover"],
            text_color="#FFFFFF",
            font=FONTS["button"],
            command=self._confirm,
        ).pack(side="left")

        self.bind("<Escape>", lambda _e: self._cancel())
        self.after(20, self._center)

    def _center(self) -> None:
        self.update_idletasks()
        parent = self.master
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - self.winfo_width()) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{x}+{y}")

    def _cancel(self) -> None:
        self.destroy()

    def _confirm(self) -> None:
        self._confirmed = True
        cb = self._on_confirm
        self.destroy()
        if cb:
            cb()


def bind_item_context_menu(
    widget: tk.Misc,
    *,
    on_open_explorer: Callable[[], None],
    on_add_keep_list: Optional[Callable[[], None]] = None,
    keep_label: str = "Add to Keep List",
) -> None:
    """Attach a dark-styled right-click context menu to ``widget``."""

    def _popup(event: tk.Event) -> None:
        menu = tk.Menu(
            widget,
            tearoff=0,
            bg=COLORS["bg_card"],
            fg=COLORS["text_primary"],
            activebackground=COLORS["accent_soft"],
            activeforeground=COLORS["accent"],
            borderwidth=1,
            relief="flat",
        )
        menu.add_command(label="Open in Explorer", command=on_open_explorer)
        if on_add_keep_list is not None:
            menu.add_separator()
            menu.add_command(label=keep_label, command=on_add_keep_list)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    widget.bind("<Button-3>", _popup)
