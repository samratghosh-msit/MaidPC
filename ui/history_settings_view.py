"""History, Keep List editor, and Settings view."""

from __future__ import annotations

import tkinter as tk
from typing import Any, Callable

import customtkinter as ctk

from config import (
    DATA_DIR,
    add_to_keep_list,
    clear_history,
    load_history,
    load_keep_list,
    load_settings,
    remove_from_keep_list,
    save_settings,
)
from models import format_bytes
from safety import (
    build_schedule_command,
    create_scheduled_task,
    delete_scheduled_task,
    detect_drive_media_type,
    get_schedule_status,
)
from ui.theme import COLORS, FONTS


class HistorySettingsView(ctk.CTkFrame):
    """Combined tab for local JSON history logs, editable Keep List, and Settings."""

    def __init__(
        self,
        master,
        *,
        on_settings_changed: Callable[[dict[str, Any]], None],
        **kwargs,
    ):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._on_settings_changed = on_settings_changed
        self._mode = tk.StringVar(value="Settings")

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        header.grid_columnconfigure(1, weight=1)

        self.switcher = ctk.CTkSegmentedButton(
            header,
            values=["Settings", "Keep List", "History Log"],
            variable=self._mode,
            command=lambda _v: self.refresh(),
            selected_color=COLORS["accent_soft"],
            selected_hover_color=COLORS["bg_card_hover"],
            text_color=COLORS["text_primary"],
            fg_color=COLORS["bg_card"],
            unselected_color=COLORS["bg_card"],
        )
        self.switcher.grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text=f"Offline data folder: {DATA_DIR}",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="e",
        ).grid(row=0, column=1, sticky="e")

        self.container = ctk.CTkScrollableFrame(
            self,
            fg_color=COLORS["bg_panel"],
            corner_radius=12,
            border_width=1,
            border_color=COLORS["border"],
        )
        self.container.grid(row=1, column=0, sticky="nsew")
        self.container.grid_columnconfigure(0, weight=1)

        self.refresh()

    def _clear(self) -> None:
        for child in self.container.winfo_children():
            child.destroy()

    def refresh(self) -> None:
        self._clear()
        mode = self._mode.get()
        if mode == "Settings":
            self._build_settings()
        elif mode == "Keep List":
            self._build_keep_list()
        else:
            self._build_history()

    def _build_settings(self) -> None:
        cfg = load_settings()

        # General scan thresholds
        card = ctk.CTkFrame(self.container, fg_color=COLORS["bg_card"], corner_radius=10, border_width=1, border_color=COLORS["border"])
        card.grid(row=0, column=0, sticky="ew", padx=12, pady=10)
        card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(card, text="Scan Thresholds", font=FONTS["heading"], text_color=COLORS["text_primary"]).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(14, 10)
        )

        # Age-based temp file safety
        ctk.CTkLabel(card, text="Temp file minimum age (hours):", font=FONTS["body"], text_color=COLORS["text_primary"]).grid(
            row=1, column=0, sticky="w", padx=16, pady=8
        )
        temp_age_var = tk.StringVar(value=str(cfg.get("temp_min_age_hours", 48)))
        ctk.CTkOptionMenu(
            card,
            values=["24", "48", "72", "168"],
            variable=temp_age_var,
            fg_color=COLORS["bg_input"],
            button_color=COLORS["bg_card_hover"],
            button_hover_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            width=120,
        ).grid(row=1, column=1, sticky="w", padx=16, pady=8)

        # GPU cache max age
        ctk.CTkLabel(card, text="NVIDIA DXCache minimum age (days):", font=FONTS["body"], text_color=COLORS["text_primary"]).grid(
            row=2, column=0, sticky="w", padx=16, pady=8
        )
        gpu_var = tk.StringVar(value=str(cfg["gpu_cache_max_age_days"]))
        gpu_menu = ctk.CTkOptionMenu(
            card,
            values=["14", "30", "60"],
            variable=gpu_var,
            fg_color=COLORS["bg_input"],
            button_color=COLORS["bg_card_hover"],
            button_hover_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            width=120,
        )
        gpu_menu.grid(row=2, column=1, sticky="w", padx=16, pady=8)

        # Stale .tmp / .dmp age
        ctk.CTkLabel(card, text="Stale .tmp / .dmp minimum age (days):", font=FONTS["body"], text_color=COLORS["text_primary"]).grid(
            row=3, column=0, sticky="w", padx=16, pady=8
        )
        stale_var = tk.StringVar(value=str(cfg["stale_file_days"]))
        ctk.CTkEntry(card, width=120, textvariable=stale_var, fg_color=COLORS["bg_input"], border_color=COLORS["border"]).grid(
            row=3, column=1, sticky="w", padx=16, pady=8
        )

        # Oversized log MB
        ctk.CTkLabel(card, text="Oversized .log threshold (MB):", font=FONTS["body"], text_color=COLORS["text_primary"]).grid(
            row=4, column=0, sticky="w", padx=16, pady=8
        )
        log_var = tk.StringVar(value=str(cfg["oversized_log_mb"]))
        ctk.CTkEntry(card, width=120, textvariable=log_var, fg_color=COLORS["bg_input"], border_color=COLORS["border"]).grid(
            row=4, column=1, sticky="w", padx=16, pady=8
        )

        # Deletion safety card
        del_card = ctk.CTkFrame(
            self.container,
            fg_color=COLORS["danger_bg"] if cfg["permanent_delete"] else COLORS["bg_card"],
            corner_radius=10,
            border_width=1,
            border_color=COLORS["danger"] if cfg["permanent_delete"] else COLORS["border"],
        )
        del_card.grid(row=1, column=0, sticky="ew", padx=12, pady=10)
        del_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(del_card, text="Deletion Safety", font=FONTS["heading"], text_color=COLORS["text_primary"]).grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 6)
        )

        perm_var = tk.BooleanVar(value=bool(cfg["permanent_delete"]))
        ctk.CTkSwitch(
            del_card,
            text="Permanent Delete (bypass Recycle Bin — cannot be undone)",
            variable=perm_var,
            progress_color=COLORS["danger"],
            font=FONTS["body_bold"],
            text_color=COLORS["danger"] if cfg["permanent_delete"] else COLORS["text_primary"],
        ).grid(row=1, column=0, sticky="w", padx=16, pady=8)

        ctk.CTkLabel(
            del_card,
            text=(
                "Recommended: Keep this OFF so cleaned files move safely to the Windows Recycle Bin "
                "using send2trash. Even when ON, a confirmation modal is shown before deleting anything."
            ),
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            wraplength=700,
            justify="left",
            anchor="w",
        ).grid(row=2, column=0, sticky="w", padx=16, pady=(0, 14))

        status_lbl = ctk.CTkLabel(self.container, text="", font=FONTS["small"], text_color=COLORS["badge_high_text"])
        status_lbl.grid(row=3, column=0, sticky="w", padx=14, pady=(0, 8))

        def _save() -> None:
            updated = dict(cfg)
            updated["temp_min_age_hours"] = int(temp_age_var.get())
            updated["gpu_cache_max_age_days"] = int(gpu_var.get())
            try:
                updated["stale_file_days"] = max(1, int(stale_var.get().strip()))
            except ValueError:
                updated["stale_file_days"] = 7
            try:
                updated["oversized_log_mb"] = max(5, int(log_var.get().strip()))
            except ValueError:
                updated["oversized_log_mb"] = 50
            updated["permanent_delete"] = bool(perm_var.get())
            updated["schedule_frequency"] = freq_var.get()
            updated["schedule_time"] = time_var.get().strip() or "03:00"
            save_settings(updated)
            self._on_settings_changed(updated)
            status_lbl.configure(text="Settings saved locally.")
            self.after(200, self.refresh)

        ctk.CTkButton(
            self.container,
            text="Save Settings",
            width=140,
            fg_color=COLORS["accent_btn_bg"],
            hover_color=COLORS["accent_btn_hover"],
            text_color=COLORS["accent_btn_text"],
            font=FONTS["button"],
            command=_save,
        ).grid(row=2, column=0, sticky="w", padx=12, pady=(4, 12))

        # SSD Awareness info card
        media = detect_drive_media_type("C:\\")
        ssd_card = ctk.CTkFrame(self.container, fg_color=COLORS["bg_card"], corner_radius=10, border_width=1, border_color=COLORS["border"])
        ssd_card.grid(row=4, column=0, sticky="ew", padx=12, pady=8)
        ssd_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(ssd_card, text=f"SSD Awareness  •  C: detected as {media}", font=FONTS["subheading"], text_color=COLORS["text_primary"]).grid(
            row=0, column=0, sticky="w", padx=16, pady=(12, 4)
        )
        ctk.CTkLabel(
            ssd_card,
            text=(
                "MaidPC never performs free-space wiping, shredding passes, or unnecessary writes on SSDs. "
                "It also omits risky registry cleaning, driver updaters, startup managers, and fake health scores."
            ),
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            wraplength=700,
            justify="left",
            anchor="w",
        ).grid(row=1, column=0, sticky="w", padx=16, pady=(0, 12))

        # Opt-in Windows Task Scheduler card (strictly OFF by default)
        sched_card = ctk.CTkFrame(self.container, fg_color=COLORS["bg_card"], corner_radius=10, border_width=1, border_color=COLORS["border"])
        sched_card.grid(row=5, column=0, sticky="ew", padx=12, pady=(8, 16))
        sched_card.grid_columnconfigure(1, weight=1)

        is_sched, sched_status = get_schedule_status()
        ctk.CTkLabel(sched_card, text="Optional Scheduled Auto-Clean (Opt-In)", font=FONTS["subheading"], text_color=COLORS["text_primary"]).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(12, 4)
        )
        ctk.CTkLabel(
            sched_card,
            text=(
                f"Status: {sched_status}. Strictly off by default — MaidPC creates zero background daemons or startup entries. "
                "When enabled, Windows Task Scheduler runs 'MaidPC --auto-clean' to move expired temp files & inactive app caches to the Recycle Bin only."
            ),
            font=FONTS["small"],
            text_color=COLORS["badge_high_text"] if is_sched else COLORS["text_secondary"],
            wraplength=700,
            justify="left",
            anchor="w",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 8))

        freq_var = tk.StringVar(value=str(cfg.get("schedule_frequency", "WEEKLY")))
        time_var = tk.StringVar(value=str(cfg.get("schedule_time", "03:00")))

        row_ctrl = ctk.CTkFrame(sched_card, fg_color="transparent")
        row_ctrl.grid(row=2, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 6))
        ctk.CTkOptionMenu(row_ctrl, values=["WEEKLY", "DAILY"], variable=freq_var, width=110, fg_color=COLORS["bg_input"]).pack(side="left", padx=(0, 8))
        ctk.CTkEntry(row_ctrl, width=74, textvariable=time_var, fg_color=COLORS["bg_input"], border_color=COLORS["border"]).pack(side="left", padx=(0, 12))

        sched_msg = ctk.CTkLabel(sched_card, text="", font=FONTS["small"], text_color=COLORS["text_secondary"], anchor="w")
        sched_msg.grid(row=4, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 10))

        def _enable_sched() -> None:
            ok, msg = create_scheduled_task(freq_var.get(), time_var.get().strip() or "03:00")
            sched_msg.configure(text=msg, text_color=COLORS["badge_high_text"] if ok else COLORS["warning"])
            if ok:
                self.after(300, self.refresh)

        def _remove_sched() -> None:
            ok, msg = delete_scheduled_task()
            sched_msg.configure(text=msg, text_color=COLORS["badge_high_text"] if ok else COLORS["warning"])
            if ok:
                self.after(300, self.refresh)

        ctk.CTkButton(row_ctrl, text="Enable Schedule", width=128, fg_color=COLORS["accent_btn_bg"], hover_color=COLORS["accent_btn_hover"], text_color=COLORS["accent_btn_text"], font=FONTS["button"], command=_enable_sched).pack(side="left", padx=(0, 8))
        ctk.CTkButton(row_ctrl, text="Remove Schedule", width=128, fg_color=COLORS["danger_bg"], hover_color=COLORS["danger"], command=_remove_sched).pack(side="left")

        cmd_preview = " ".join(build_schedule_command(freq_var.get(), time_var.get().strip() or "03:00"))
        ctk.CTkLabel(
            sched_card,
            text=f"Command: {cmd_preview}",
            font=FONTS["mono"],
            text_color=COLORS["text_muted"],
            wraplength=700,
            justify="left",
            anchor="w",
        ).grid(row=3, column=0, columnspan=3, sticky="w", padx=16, pady=(2, 4))

    def _build_keep_list(self) -> None:
        add_card = ctk.CTkFrame(self.container, fg_color=COLORS["bg_card"], corner_radius=10, border_width=1, border_color=COLORS["border"])
        add_card.grid(row=0, column=0, sticky="ew", padx=12, pady=10)
        add_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            add_card,
            text="Keep List (Allowlist — never flagged or cleaned)",
            font=FONTS["heading"],
            text_color=COLORS["text_primary"],
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(12, 4))

        ctk.CTkLabel(
            add_card,
            text="Add an app/folder name (e.g. 'MyGame') or an exact folder path. Saved locally in keep_list.json.",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 8))

        entry = ctk.CTkEntry(
            add_card,
            placeholder_text="Enter app name or full path...",
            fg_color=COLORS["bg_input"],
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
        )
        entry.grid(row=2, column=0, sticky="ew", padx=(14, 8), pady=(0, 14))

        def _add() -> None:
            text = entry.get().strip()
            if text:
                add_to_keep_list(text)
                self.refresh()

        ctk.CTkButton(
            add_card,
            text="Add Entry",
            width=110,
            fg_color=COLORS["accent_btn_bg"],
            hover_color=COLORS["accent_btn_hover"],
            text_color=COLORS["accent_btn_text"],
            font=FONTS["button"],
            command=_add,
        ).grid(row=2, column=1, padx=(0, 14), pady=(0, 14))

        entries = load_keep_list()
        if not entries:
            ctk.CTkLabel(
                self.container,
                text="Your Keep List is currently empty. Right-click any scan result to add it here.",
                font=FONTS["body"],
                text_color=COLORS["text_muted"],
            ).grid(row=1, column=0, pady=30)
            return

        for idx, item in enumerate(entries, start=1):
            row = ctk.CTkFrame(self.container, fg_color=COLORS["bg_card"], corner_radius=8)
            row.grid(row=idx, column=0, sticky="ew", padx=12, pady=3)
            row.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(row, text=item, font=FONTS["mono"], text_color=COLORS["text_primary"], anchor="w").grid(
                row=0, column=0, sticky="w", padx=12, pady=8
            )
            ctk.CTkButton(
                row,
                text="Remove",
                width=80,
                height=26,
                fg_color=COLORS["danger_bg"],
                hover_color=COLORS["danger"],
                text_color=COLORS["text_primary"],
                command=lambda val=item: (remove_from_keep_list(val), self.refresh()),
            ).grid(row=0, column=1, padx=10, pady=6)

    def _build_history(self) -> None:
        top = ctk.CTkFrame(self.container, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))
        top.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(top, text="Local Scan & Clean History (history.json)", font=FONTS["heading"], text_color=COLORS["text_primary"]).grid(
            row=0, column=0, sticky="w"
        )
        ctk.CTkButton(
            top,
            text="Clear History",
            width=110,
            height=28,
            fg_color=COLORS["bg_card"],
            hover_color=COLORS["danger"],
            command=lambda: (clear_history(), self.refresh()),
        ).grid(row=0, column=1, sticky="e")

        history = load_history()
        if not history:
            ctk.CTkLabel(
                self.container,
                text="No scan or clean actions recorded yet.",
                font=FONTS["body"],
                text_color=COLORS["text_muted"],
            ).grid(row=1, column=0, pady=30)
            return

        for idx, rec in enumerate(history[:80], start=1):
            action = str(rec.get("action", "event")).upper()
            ts = rec.get("timestamp", "")
            tab = rec.get("tab", "")
            card = ctk.CTkFrame(self.container, fg_color=COLORS["bg_card"], corner_radius=8, border_width=1, border_color=COLORS["border"])
            card.grid(row=idx, column=0, sticky="ew", padx=12, pady=3)
            card.grid_columnconfigure(0, weight=1)

            if action == "CLEAN":
                mode = "Permanent Delete" if rec.get("mode") == "permanent" else "Recycle Bin"
                freed = format_bytes(int(rec.get("bytes_freed", 0)))
                cleaned = int(rec.get("items_cleaned", 0))
                skipped = int(rec.get("items_skipped", 0))
                partials = rec.get("partial_paths") or []
                p_tag = f"  •  {len(partials)} partial" if partials else ""
                summary = f"CLEAN ({mode})  •  {cleaned} cleaned ({freed}){p_tag}  •  {skipped} skipped"
                accent = COLORS["warning"] if (partials or skipped > 0) else COLORS["badge_high_text"]
            else:
                found = int(rec.get("items_found", rec.get("large_files_found", 0)))
                b_found = format_bytes(int(rec.get("bytes_found", 0)))
                summary = f"SCAN [{tab}]  •  {found} items ({b_found}) in {rec.get('duration_seconds', 0)}s"
                accent = COLORS["accent"]

            ctk.CTkLabel(card, text=summary, font=FONTS["body_bold"], text_color=accent, anchor="w").grid(
                row=0, column=0, sticky="w", padx=12, pady=(8, 2)
            )
            ctk.CTkLabel(card, text=ts, font=FONTS["small"], text_color=COLORS["text_muted"], anchor="e").grid(
                row=0, column=1, sticky="e", padx=12, pady=(8, 2)
            )

            deleted_paths = rec.get("deleted_paths") or []
            if deleted_paths:
                preview = "\n".join(deleted_paths[:6])
                if len(deleted_paths) > 6:
                    preview += f"\n... +{len(deleted_paths) - 6} more paths"
                ctk.CTkLabel(
                    card,
                    text=preview,
                    font=FONTS["mono"],
                    text_color=COLORS["text_secondary"],
                    anchor="w",
                    justify="left",
                ).grid(row=1, column=0, columnspan=2, sticky="w", padx=12, pady=(0, 8))
