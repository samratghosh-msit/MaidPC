"""Unit tests for new features: age-based temp safety, app caches, treemap, file types, SSD & schedule."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from cleaner import clean_items
from models import ScanItem, TreemapNode
from safety import build_schedule_command, detect_drive_media_type, is_protected_path
from scanners.cache_scanner import scan_caches
from scanners.filetype_scanner import parse_patterns, scan_by_file_type
from scanners.system_scanner import scan_system
from scanners.treemap_scanner import (
    compute_squarified_layout,
    explain_known_path,
    scan_treemap,
)


class TestAppCacheProtections(unittest.TestCase):
    def test_vscode_user_settings_protected_but_cache_allowed(self) -> None:
        appdata = os.environ.get("APPDATA", r"C:\Users\Test\AppData\Roaming")
        self.assertTrue(is_protected_path(os.path.join(appdata, "Code", "User", "settings.json"))[0])
        self.assertFalse(is_protected_path(os.path.join(appdata, "Code", "Cache"))[0])
        self.assertFalse(is_protected_path(os.path.join(appdata, "Code", "CachedData"))[0])

    def test_discord_session_protected_but_cache_allowed(self) -> None:
        appdata = os.environ.get("APPDATA", r"C:\Users\Test\AppData\Roaming")
        self.assertTrue(is_protected_path(os.path.join(appdata, "discord", "Local Storage", "leveldb"))[0])
        self.assertTrue(is_protected_path(os.path.join(appdata, "discord", "settings.json"))[0])
        self.assertFalse(is_protected_path(os.path.join(appdata, "discord", "Cache"))[0])

    def test_slack_session_protected_but_cache_allowed(self) -> None:
        appdata = os.environ.get("APPDATA", r"C:\Users\Test\AppData\Roaming")
        self.assertTrue(is_protected_path(os.path.join(appdata, "Slack", "Local Storage", "leveldb"))[0])
        self.assertTrue(is_protected_path(os.path.join(appdata, "Slack", "storage", "root-state.json"))[0])
        self.assertFalse(is_protected_path(os.path.join(appdata, "Slack", "Cache"))[0])

    def test_steam_userdata_and_config_protected_any_drive(self) -> None:
        self.assertTrue(is_protected_path(r"D:\Games\Steam\userdata\12345\config.vdf")[0])
        self.assertTrue(is_protected_path(r"D:\Games\Steam\config\loginusers.vdf")[0])
        self.assertFalse(is_protected_path(r"D:\Games\Steam\htmlcache")[0])


class TestAgeBasedTempSafety(unittest.TestCase):
    def test_temp_scanner_skips_files_newer_than_48h(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            local = os.path.join(td, "Local")
            temp_dir = os.path.join(local, "Temp")
            os.makedirs(temp_dir)

            fresh = os.path.join(temp_dir, "active_installer.tmp")
            old = os.path.join(temp_dir, "stale_leftover.tmp")
            Path(fresh).write_bytes(b"a" * 1024)
            Path(old).write_bytes(b"b" * 2048)

            now = time.time()
            os.utime(fresh, (now - 2 * 3600, now - 2 * 3600))      # 2 hours old -> KEEP
            os.utime(old, (now - 72 * 3600, now - 72 * 3600))     # 72 hours old -> FLAG

            env = {
                "USERPROFILE": td,
                "LOCALAPPDATA": local,
                "APPDATA": os.path.join(td, "Roaming"),
                "ProgramData": os.path.join(td, "ProgramData"),
                "WINDIR": os.path.join(td, "Win"),
            }
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch("scanners.system_scanner.append_history"), \
                 mock.patch("scanners.system_scanner.query_recycle_bin", return_value=(0, 0)):
                res = scan_system(
                    settings={
                        "temp_min_age_hours": 48,
                        "stale_file_days": 7,
                        "oversized_log_mb": 50,
                    },
                    keep_list=[],
                )

            flagged_paths = {i.path for i in res.all_items}
            self.assertIn(old, flagged_paths)
            self.assertNotIn(fresh, flagged_paths)


class TestFileTypeScanner(unittest.TestCase):
    def test_parse_patterns(self) -> None:
        self.assertEqual(parse_patterns(".tmp, Thumbs.db; *.bak\n.TMP"), ["*.tmp", "Thumbs.db", "*.bak"])

    def test_scan_matches_only_selected_patterns_and_respects_age(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            thumb = os.path.join(td, "Thumbs.db")
            tmp_old = os.path.join(td, "old.tmp")
            tmp_new = os.path.join(td, "new.tmp")
            save_file = os.path.join(td, "progress.sav")
            keep_txt = os.path.join(td, "notes.txt")

            for p in (thumb, tmp_old, tmp_new, save_file, keep_txt):
                Path(p).write_bytes(b"data")

            now = time.time()
            os.utime(tmp_old, (now - 100 * 3600, now - 100 * 3600))
            os.utime(thumb, (now - 100 * 3600, now - 100 * 3600))
            os.utime(tmp_new, (now - 1 * 3600, now - 1 * 3600))

            with mock.patch("scanners.filetype_scanner.append_history"):
                res = scan_by_file_type(
                    td,
                    ["Thumbs.db", "*.tmp", "*.sav"],
                    min_age_hours=48,
                )

            names = {os.path.basename(i.path) for i in res.items}
            self.assertEqual(names, {"Thumbs.db", "old.tmp"})
            self.assertTrue(all(not i.selected for i in res.items))


class TestTreemap(unittest.TestCase):
    def test_scan_treemap_and_squarified_layout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sub_a = os.path.join(td, "BigFolder")
            sub_b = os.path.join(td, "SmallFolder")
            os.makedirs(sub_a)
            os.makedirs(sub_b)
            Path(os.path.join(sub_a, "big.bin")).write_bytes(b"x" * 8000)
            Path(os.path.join(sub_b, "small.bin")).write_bytes(b"y" * 2000)

            res = scan_treemap(td, max_depth=3)
            self.assertIsNotNone(res.root)
            assert res.root is not None
            self.assertEqual(res.root.size_bytes, 10000)
            self.assertEqual(res.root.file_count, 2)

            rects = compute_squarified_layout(res.root.children, 0, 0, 800, 600)
            self.assertEqual(len(rects), 2)
            total_area = sum(r.w * r.h for r in rects)
            self.assertAlmostEqual(total_area, 800 * 600, places=2)
            for r in rects:
                self.assertGreater(r.w, 0)
                self.assertGreater(r.h, 0)
                self.assertLessEqual(r.x + r.w, 800.01)
                self.assertLessEqual(r.y + r.h, 600.01)

    def test_empty_layout_returns_empty(self) -> None:
        node = TreemapNode(name="Empty", path=r"C:\Empty", size_bytes=0)
        self.assertEqual(compute_squarified_layout([node], 0, 0, 400, 300), [])


    def test_read_only_preview_item_is_never_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "hiberfil.sys")
            Path(fp).write_bytes(b"simulated")
            item = ScanItem(
                item_id="ro-1",
                tab="system",
                category="Advisory",
                path=fp,
                size_bytes=9,
                reason="Advisory only",
                selected=True,
                read_only_preview=True,
            )
            with mock.patch("cleaner.append_history") as mock_hist:
                res = clean_items([item], permanent=True, source_tab="system")
            self.assertTrue(os.path.exists(fp))
            self.assertEqual(res.items_cleaned, 0)
            self.assertEqual(res.items_skipped, 1)
            self.assertEqual(res.bytes_freed, 0)
            logged = mock_hist.call_args[0][0]
            self.assertEqual(logged["deleted_paths"], [])
            self.assertEqual(len(logged["skipped_paths"]), 1)

    def test_partial_clean_logs_exact_freed_bytes_and_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache_dir = os.path.join(td, "FakeCache")
            os.makedirs(cache_dir)
            ok_file = os.path.join(cache_dir, "ok.bin")
            locked_file = os.path.join(cache_dir, "locked.bin")
            Path(ok_file).write_bytes(b"x" * 1000)
            Path(locked_file).write_bytes(b"y" * 5000)

            item = ScanItem(
                item_id="pc-1",
                tab="caches",
                category="Cache",
                path=cache_dir,
                size_bytes=6000,
                reason="Test cache",
                selected=True,
                is_dir=True,
            )

            real_rm = os.remove

            def _selective_rm(path: str) -> None:
                if os.path.basename(path) == "locked.bin":
                    raise PermissionError("file in use")
                real_rm(path)

            with mock.patch("cleaner.shutil.rmtree", side_effect=PermissionError("locked")), \
                 mock.patch("cleaner.os.remove", side_effect=_selective_rm), \
                 mock.patch("cleaner.append_history") as mock_hist:
                res = clean_items([item], permanent=True, source_tab="caches")

            # ONLY the 1000 bytes from ok.bin should be counted as freed (NOT 6000!)
            self.assertEqual(res.bytes_freed, 1000)
            self.assertEqual(res.items_cleaned, 1)
            self.assertEqual(res.items_skipped, 1)
            logged = mock_hist.call_args[0][0]
            self.assertEqual(len(logged["partial_paths"]), 1)
            self.assertEqual(logged["partial_paths"][0]["bytes_freed"], 1000)
            self.assertEqual(len(logged["skipped_paths"]), 1)
            self.assertEqual(logged["deleted_paths"], [])


class TestOldInstallersAndNodeModules(unittest.TestCase):
    def test_old_downloads_installer_flagged_unchecked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dl = os.path.join(td, "Downloads")
            os.makedirs(dl)
            old_msi = os.path.join(dl, "old_setup.msi")
            new_exe = os.path.join(dl, "fresh_setup.exe")
            Path(old_msi).write_bytes(b"m" * 4096)
            Path(new_exe).write_bytes(b"e" * 4096)
            now = time.time()
            os.utime(old_msi, (now - 45 * 86400, now - 45 * 86400))
            os.utime(new_exe, (now - 5 * 86400, now - 5 * 86400))

            env = {
                "USERPROFILE": td,
                "LOCALAPPDATA": os.path.join(td, "Local"),
                "APPDATA": os.path.join(td, "Roaming"),
                "ProgramData": os.path.join(td, "ProgramData"),
                "WINDIR": os.path.join(td, "Win"),
            }
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch("scanners.system_scanner.append_history"), \
                 mock.patch("scanners.system_scanner.query_recycle_bin", return_value=(0, 0)):
                res = scan_system(
                    settings={
                        "temp_min_age_hours": 48,
                        "stale_file_days": 7,
                        "oversized_log_mb": 50,
                        "old_installer_days": 30,
                    },
                    keep_list=[],
                )

            by_path = {i.path: i for i in res.all_items}
            self.assertIn(old_msi, by_path)
            self.assertFalse(by_path[old_msi].selected)
            self.assertNotIn(new_exe, by_path)

    def test_inactive_node_modules_flagged_unchecked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = os.path.join(td, "Projects", "OldWebApp", "node_modules")
            os.makedirs(proj)
            pkg = os.path.join(proj, "dep.js")
            Path(pkg).write_bytes(b"j" * 2048)
            old_ts = time.time() - 60 * 86400
            os.utime(pkg, (old_ts, old_ts))
            os.utime(proj, (old_ts, old_ts))

            env = {
                "USERPROFILE": td,
                "LOCALAPPDATA": os.path.join(td, "Local"),
                "APPDATA": os.path.join(td, "Roaming"),
                "ProgramData": os.path.join(td, "ProgramData"),
            }
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch("scanners.cache_scanner.append_history"), \
                 mock.patch("scanners.cache_scanner.get_running_process_names", return_value=set()):
                res = scan_caches(
                    settings={"gpu_cache_max_age_days": 30, "old_node_modules_days": 30},
                    keep_list=[],
                )

            by_path = {i.path: i for i in res.all_items}
            self.assertIn(proj, by_path)
            self.assertFalse(by_path[proj].selected)


class TestTreemapExtras(unittest.TestCase):
    def test_ext_bytes_and_explain_known_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            Path(os.path.join(td, "video.mp4")).write_bytes(b"v" * 3000)
            Path(os.path.join(td, "archive.zip")).write_bytes(b"z" * 1000)
            res = scan_treemap(td, max_depth=2)
            self.assertEqual(res.ext_bytes.get(".mp4"), 3000)
            self.assertEqual(res.ext_bytes.get(".zip"), 1000)

        self.assertIn("NVIDIA", explain_known_path(r"C:\Users\Me\AppData\Local\NVIDIA\DXCache"))
        self.assertIn("PROTECTED", explain_known_path(r"C:\Users\Me\AppData\Roaming\itch\apps\game"))
        self.assertEqual(explain_known_path(r"C:\RandomCustomFolder\Sub"), "")


class TestSSDAndSchedule(unittest.TestCase):
    def test_detect_drive_media_type_returns_valid_label(self) -> None:
        media = detect_drive_media_type("C:\\")
        self.assertIn(media, ("SSD", "HDD", "Unknown"))

    def test_build_schedule_command_uses_auto_clean_flag(self) -> None:
        cmd = build_schedule_command("WEEKLY", "04:30")
        self.assertIn("schtasks.exe", cmd[0])
        self.assertIn("/SC", cmd)
        self.assertIn("WEEKLY", cmd)
        self.assertTrue(any("--auto-clean" in part for part in cmd))


if __name__ == "__main__":
    unittest.main()
