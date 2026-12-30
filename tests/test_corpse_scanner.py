"""Unit tests for Corpse Finder matching logic using temporary directories only."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from scanners.corpse_scanner import (
    InstalledInventory,
    collect_steam_manifests,
    evaluate_orphan_confidence,
    normalize_name,
    parse_appmanifest,
    scan_corpses,
)


class TestCorpseMatcherHelpers(unittest.TestCase):
    def test_normalize_name_strips_noise_and_versions(self) -> None:
        self.assertEqual(normalize_name("Acme Studio Software 2.4.1 Inc."), "acme")
        self.assertEqual(normalize_name("My-Cool_App (x64)"), "my cool")

    def test_parse_appmanifest(self) -> None:
        acf = '''
        "AppState"
        {
            "appid"      "123456"
            "name"       "Example Space Game"
            "installdir" "ExampleSpaceGame"
            "StateFlags" "4"
        }
        '''
        parsed = parse_appmanifest(acf)
        self.assertEqual(parsed["appid"], "123456")
        self.assertEqual(parsed["name"], "Example Space Game")
        self.assertEqual(parsed["installdir"], "ExampleSpaceGame")

    def test_evaluate_exact_and_fuzzy_match_not_flagged(self) -> None:
        inv = InstalledInventory(
            display_names={"Blender 4.2", "Visual Studio Code"},
            publishers={"Blender Foundation"},
            program_folders={"7-Zip"},
            appx_names={"Microsoft.WindowsCalculator"},
            steam_installdirs={"Portal 2"},
            steam_names={"Portal 2"},
        )
        old_ts = time.time() - 60 * 86400

        self.assertFalse(
            evaluate_orphan_confidence("Blender Foundation", r"C:\Fake\Blender Foundation", last_modified=old_ts, inventory=inv)[0]
        )
        self.assertFalse(
            evaluate_orphan_confidence("7-Zip", r"C:\Fake\7-Zip", last_modified=old_ts, inventory=inv)[0]
        )
        self.assertFalse(
            evaluate_orphan_confidence("WindowsCalculator", r"C:\Fake\WindowsCalculator", last_modified=old_ts, inventory=inv)[0]
        )
        # Fuzzy match (minor typo/suffix)
        self.assertFalse(
            evaluate_orphan_confidence("Visual Studio Cde", r"C:\Fake\Visual Studio Cde", last_modified=old_ts, inventory=inv)[0]
        )

    def test_orphan_confidence_levels_and_keep_list(self) -> None:
        inv = InstalledInventory(display_names={"SuperApp Alpha"})
        old_ts = time.time() - 45 * 86400
        recent_ts = time.time() - 2 * 86400

        # Old completely unmatched folder -> High
        is_orp, conf, _ = evaluate_orphan_confidence(
            "GhostRemovedTool",
            r"C:\Fake\GhostRemovedTool",
            last_modified=old_ts,
            inventory=inv,
        )
        self.assertTrue(is_orp)
        self.assertEqual(conf, "High")

        # Recently modified unmatched folder -> Medium (unchecked by default)
        is_orp, conf, _ = evaluate_orphan_confidence(
            "BrandNewUnregistered",
            r"C:\Fake\BrandNewUnregistered",
            last_modified=recent_ts,
            inventory=inv,
        )
        self.assertTrue(is_orp)
        self.assertEqual(conf, "Medium")

        # Short generic folder name -> Low
        is_orp, conf, _ = evaluate_orphan_confidence(
            "abc",
            r"C:\Fake\abc",
            last_modified=old_ts,
            inventory=inv,
        )
        self.assertTrue(is_orp)
        self.assertEqual(conf, "Low")

        # Keep list suppresses flagging
        is_orp, _, reason = evaluate_orphan_confidence(
            "GhostRemovedTool",
            r"C:\Fake\GhostRemovedTool",
            last_modified=old_ts,
            inventory=inv,
            keep_list=["GhostRemovedTool"],
        )
        self.assertFalse(is_orp)
        self.assertIn("Keep List", reason)

    def test_scan_corpses_in_temp_dirs_with_steam_stubs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            appdata_dir = os.path.join(td, "Local")
            steam_lib = os.path.join(td, "SteamLib")
            steamapps = os.path.join(steam_lib, "steamapps")
            common = os.path.join(steamapps, "common")
            os.makedirs(appdata_dir)
            os.makedirs(common)

            # Installed app folder (should NOT be flagged)
            installed_dir = os.path.join(appdata_dir, "InstalledEditor")
            os.makedirs(installed_dir)
            Path(os.path.join(installed_dir, "cfg.ini")).write_text("ok", encoding="utf-8")

            # Old orphaned app folder (should be flagged High & selected)
            orphan_dir = os.path.join(appdata_dir, "RemovedPhotoSuite")
            os.makedirs(orphan_dir)
            orphan_file = os.path.join(orphan_dir, "old.cache")
            Path(orphan_file).write_bytes(b"x" * 2048)
            old_ts = time.time() - 60 * 86400
            os.utime(orphan_file, (old_ts, old_ts))

            # Steam manifest for ActiveGame
            acf_path = os.path.join(steamapps, "appmanifest_999.acf")
            Path(acf_path).write_text(
                '"AppState" { "appid" "999" "name" "Active Game" "installdir" "ActiveGame" }',
                encoding="utf-8",
            )
            os.makedirs(os.path.join(common, "ActiveGame"))

            # Orphaned <5 MB stub folder in Steam\steamapps\common (should be flagged High)
            stub_dir = os.path.join(common, "UninstalledIndie")
            os.makedirs(stub_dir)
            Path(os.path.join(stub_dir, "leftover.log")).write_bytes(b"log")

            # Verify manifest collector
            dirs, names = collect_steam_manifests([steam_lib])
            self.assertIn("ActiveGame", dirs)
            self.assertIn("Active Game", names)

            inv = InstalledInventory(
                display_names={"InstalledEditor"},
                steam_installdirs=dirs,
                steam_names=names,
            )

            with mock.patch("scanners.corpse_scanner.append_history"):
                res = scan_corpses(
                    settings={"steam_stub_max_mb": 5},
                    keep_list=[],
                    inventory=inv,
                    steam_libraries=[steam_lib],
                    scan_roots=[(appdata_dir, "TempLocal")],
                )

            found_names = {os.path.basename(i.path): i for i in res.all_items}
            self.assertNotIn("InstalledEditor", found_names)
            self.assertNotIn("ActiveGame", found_names)
            self.assertIn("RemovedPhotoSuite", found_names)
            self.assertIn("UninstalledIndie", found_names)
            self.assertEqual(found_names["RemovedPhotoSuite"].confidence, "High")
            self.assertTrue(found_names["RemovedPhotoSuite"].selected)
            self.assertEqual(found_names["UninstalledIndie"].confidence, "High")
            self.assertTrue(found_names["UninstalledIndie"].selected)


if __name__ == "__main__":
    unittest.main()
