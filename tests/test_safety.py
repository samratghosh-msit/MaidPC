"""Unit tests for safety guardrails, denylist, and reparse/cloud-file detection."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from safety import (
    FILE_ATTRIBUTE_OFFLINE,
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    FILE_ATTRIBUTE_RECALL_ON_OPEN,
    FILE_ATTRIBUTE_REPARSE_POINT,
    IO_REPARSE_TAG_CLOUD_HIGH,
    IO_REPARSE_TAG_MOUNT_POINT,
    IO_REPARSE_TAG_ONEDRIVE,
    IO_REPARSE_TAG_SYMLINK,
    check_reparse_or_cloud_attrs,
    is_protected_app_name,
    is_protected_path,
    is_reparse_or_cloud,
)


class TestSafetyDenylist(unittest.TestCase):
    def test_os_critical_paths_are_protected(self) -> None:
        windir = os.environ.get("WINDIR", r"C:\Windows")
        progfiles = os.environ.get("ProgramFiles", r"C:\Program Files")
        for path in (
            os.path.join(windir, "System32"),
            os.path.join(windir, "System32", "drivers", "etc", "hosts"),
            os.path.join(windir, "WinSxS", "amd64_something"),
            os.path.join(windir, "SysWOW64", "kernel32.dll"),
            os.path.join(progfiles, "WindowsApps", "SomePackage"),
        ):
            protected, reason = is_protected_path(path)
            self.assertTrue(protected, f"Expected protected: {path}")
            self.assertTrue(reason)

    def test_personal_folders_are_protected(self) -> None:
        home = os.environ.get("USERPROFILE") or str(Path.home())
        for sub in ("Documents", "Pictures", "Videos", "Desktop", "OneDrive", "CrossDevice"):
            protected, _ = is_protected_path(os.path.join(home, sub, "test.txt"))
            self.assertTrue(protected, f"Expected personal folder protected: {sub}")

    def test_game_saves_and_extensions_are_protected(self) -> None:
        for path in (
            r"C:\Games\MyRPG\Saved\SaveGames\slot1.sav",
            r"C:\Users\Test\AppData\Local\SomeGame\SaveGames\profile.dat",
            r"C:\Temp\backup\progress.sav",
            r"C:\Temp\flash\game.sol",
        ):
            protected, _ = is_protected_path(path)
            self.assertTrue(protected, f"Expected game save protected: {path}")

    def test_browser_sensitive_data_protected_but_cache_allowed(self) -> None:
        local = os.environ.get("LOCALAPPDATA", r"C:\Users\Test\AppData\Local")
        sensitive = [
            os.path.join(local, "Google", "Chrome", "User Data", "Default", "Login Data"),
            os.path.join(local, "Google", "Chrome", "User Data", "Default", "Network", "Cookies"),
            os.path.join(local, "BraveSoftware", "Brave-Browser", "User Data", "Default", "Bookmarks"),
            os.path.join(local, "BraveSoftware", "Brave-Browser", "User Data", "Default", "History"),
            os.path.join(local, "BraveSoftware", "Brave-Browser", "User Data", "Default", "Extensions", "abc"),
        ]
        for path in sensitive:
            protected, _ = is_protected_path(path)
            self.assertTrue(protected, f"Expected sensitive browser data protected: {path}")

        allowed_caches = [
            os.path.join(local, "Google", "Chrome", "User Data", "Default", "Cache"),
            os.path.join(local, "Google", "Chrome", "User Data", "Default", "Code Cache"),
            os.path.join(local, "BraveSoftware", "Brave-Browser", "User Data", "Default", "GrShaderCache"),
        ]
        for path in allowed_caches:
            protected, reason = is_protected_path(path)
            self.assertFalse(protected, f"Expected cache allowed: {path} (got {reason})")

    def test_itch_apps_protected_but_cache_allowed(self) -> None:
        appdata = os.environ.get("APPDATA", r"C:\Users\Test\AppData\Roaming")
        self.assertTrue(is_protected_path(os.path.join(appdata, "itch", "apps", "cool-game"))[0])
        self.assertFalse(is_protected_path(os.path.join(appdata, "itch", "Cache"))[0])

    def test_protected_app_tokens(self) -> None:
        for name in (
            "Microsoft Edge",
            "EdgeWebView2",
            "Microsoft.VCLibs.140.00",
            "Microsoft.WindowsAppRuntime.1.5",
            "GamingServices",
            "Microsoft.XboxGamingOverlay",
            "Microsoft.WindowsStore",
        ):
            self.assertTrue(is_protected_app_name(name), f"Expected protected app name: {name}")
        self.assertFalse(is_protected_app_name("TotallyUninstalledAppXYZ"))

    def test_drive_root_is_protected(self) -> None:
        self.assertTrue(is_protected_path("C:\\")[0])

    def test_temp_safe_path_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sample = os.path.join(td, "junk_file.tmp")
            Path(sample).write_bytes(b"hello")
            protected, reason = is_protected_path(sample)
            self.assertFalse(protected, reason)


class TestReparseAndCloudDetection(unittest.TestCase):
    def test_attribute_checks(self) -> None:
        self.assertFalse(check_reparse_or_cloud_attrs(0, 0)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(FILE_ATTRIBUTE_REPARSE_POINT, 0)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(FILE_ATTRIBUTE_OFFLINE, 0)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(FILE_ATTRIBUTE_RECALL_ON_OPEN, 0)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, 0)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(0, IO_REPARSE_TAG_MOUNT_POINT)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(0, IO_REPARSE_TAG_SYMLINK)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(0, IO_REPARSE_TAG_CLOUD_HIGH | 0x001A)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(0, IO_REPARSE_TAG_CLOUD_HIGH | 0x601A)[0])
        self.assertTrue(check_reparse_or_cloud_attrs(0, IO_REPARSE_TAG_ONEDRIVE)[0])

    def test_regular_temp_file_is_not_reparse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "plain.txt")
            Path(fp).write_text("plain", encoding="utf-8")
            skip, reason = is_reparse_or_cloud(fp)
            self.assertFalse(skip, reason)

    def test_real_symlink_detected_if_supported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "target_dir")
            link = os.path.join(td, "link_dir")
            os.makedirs(target, exist_ok=True)
            try:
                os.symlink(target, link, target_is_directory=True)
            except OSError:
                self.skipTest("OS/permissions do not allow symlink creation without elevation")
            skip, reason = is_reparse_or_cloud(link)
            self.assertTrue(skip, f"Symlink should be detected (reason={reason})")


if __name__ == "__main__":
    unittest.main()
