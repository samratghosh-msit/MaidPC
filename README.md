# MaidPC

A 100% offline, open-source, standalone Windows 11 desktop cleaner inspired by **SD Maid** (Android) with a calm obsidian-charcoal dark UI. Zero network requests, zero telemetry, zero ads, zero accounts, zero background services, and zero startup entries.

## Features

- **System Cleaner** — age-safe temp files (`>48h` default so active installers/apps never break), `CrashDumps`, `Windows\Minidump`, `SoftwareDistribution\Download`, Explorer thumbnail/icon caches, old installers in `Downloads` (`>30d`, unchecked by default), Recycle Bin size preview (unchecked by default), stale `.tmp`/`.dmp`/oversized `.log` files, and **read-only advisory previews** for `Windows.old`, `$WinREAgent`, and `hiberfil.sys`.
- **App & Cache Cleaner** — caches only (never logins, cookies, history, bookmarks, or user data) for Brave, Opera GX, Chrome, Discord, VS Code, Slack, Steam, itch (`itch\apps` is hard-blocked), `pip`, `npm`, `*-updater` folders, GPU shader caches (`NVIDIA DXCache`, `ota-artifacts`, `AMD DxcCache`/`DX9Cache`, `D3DSCache`), game `Saved\Crashes`, and inactive `node_modules` (`>30d`, unchecked by default). Detects running apps and skips/warns automatically.
- **Corpse Finder** — cross-references `AppData`, `ProgramData`, and `<5 MB` stub folders in `Steam\steamapps\common` against Uninstall registry keys (read-only), Appx packages, `Program Files`, and Steam `appmanifest_*.acf` manifests with `High` / `Medium` / `Low` confidence ratings and an editable `keep_list.json`.
- **Visual Space Map** — interactive squarified treemap with click-to-drill-down, breadcrumbs, file-type extension breakdown, and plain-English tooltips for recognized cache/protected folders.
- **Large Files & Duplicates** — read-only helper sorting largest files by size, type, or date with extension filtering, plus exact SHA-256 duplicate detection. Nothing is ever auto-selected.
- **File-Type Cleaner** — custom glob/filename search (`Thumbs.db`, `desktop.ini`, `*.tmp`, `*.bak`, etc.) with optional age filter; never auto-selected.
- **Strict Safety Rails** — hard-coded denylist (`System32`, `WinSxS`, `SysWOW64`, `WindowsApps`, `Documents`/`Desktop`/`Pictures`/`Videos`, `OneDrive`/`CrossDevice`, `SaveGames`/`*.sav`/`*.sol`, browser credentials, VS Code `User`, Discord/Slack sessions, Steam `userdata`/`config`), Win32 reparse-point & Cloud Files placeholder skipping, `send2trash` Recycle Bin default, SSD detection (zero free-space wiping), and accurate partial/skipped logging in `history.json`.
- **Optional Opt-In Schedule** — strictly off by default; History / Settings lets you explicitly create/remove a Windows Task Scheduler entry running `MaidPC --auto-clean` (Recycle Bin safe defaults only).

## Download

Grab the standalone portable **`MaidPC.exe`** from the [Releases](../../releases) page, or build it from source using `build.bat`.

## Project Structure

```text
MaidPC/
├── app.py                     # Entry point (DPI-aware Windows launcher)
├── config.py                  # Offline data storage, settings, keep list, history JSON
├── models.py                  # Shared dataclasses & formatting helpers
├── safety.py                  # Hard-coded denylist, reparse/cloud-file checks, process & UAC helpers
├── cleaner.py                 # Safe deletion engine (Recycle Bin by default via send2trash)
├── scanners/
│   ├── base.py                # Shared read-only traversal helpers
│   ├── system_scanner.py      # Age-safe temp (>48h), CrashDumps, SoftwareDistribution, Recycle Bin, stale files
│   ├── cache_scanner.py       # Browser, Discord, VS Code, Steam, itch, pip/npm/updater & GPU shader caches
│   ├── corpse_scanner.py      # Uninstalled app remnants + Steam <5 MB stub detector
│   ├── treemap_scanner.py     # Read-only interactive treemap directory scanner & layout
│   ├── filetype_scanner.py    # Custom file-type / glob pattern preview scanner
│   └── large_files_scanner.py # Read-only Large Files (sort by size/type/date) & Exact SHA-256 Duplicates
├── ui/
│   ├── theme.py               # Dark theme palette & fonts
│   ├── widgets.py             # Drive bar (with SSD badge), confirmation modal, right-click menu
│   ├── scan_view.py           # Grouped expandable checkbox results view
│   ├── treemap_view.py        # Interactive click-to-drill-down disk space map
│   ├── filetype_view.py       # File-type presets + custom pattern cleaner
│   ├── large_files_view.py    # Folder picker + sorting/type filter + duplicates view
│   ├── history_settings_view.py # Local history viewer, Keep List, SSD info, opt-in schedule & Settings
│   └── main_window.py         # App shell, sidebar, worker threads, progress bar
├── tests/
│   ├── test_safety.py         # Denylist & reparse/cloud-file unit tests
│   ├── test_corpse_scanner.py # Corpse Finder matching unit tests (temp dirs only)
│   └── test_new_features.py   # Age-safe temp, app caches, treemap, file types, SSD & schedule tests
├── requirements.txt
└── build.bat                  # Builds single offline dist\MaidPC.exe
```

## 1. Install Dependencies

Open PowerShell in `MaidPC\`:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 2. Run Locally

```powershell
.\.venv\Scripts\python.exe app.py
```

## 3. Run Unit Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 4. Build Standalone Double-Click `.exe`

Double-click `build.bat` (or run `.\build.bat` in PowerShell). It produces:

```text
dist\MaidPC.exe
```

## Local Data Files

All state stays strictly local in `data\` next to `MaidPC.exe` (falling back to `%APPDATA%\MaidPC` if the folder is read-only):

- `settings.json` — GPU cache age (14/30/60 days), stale file age, oversized log threshold, deletion mode (`permanent_delete: false` by default).
- `keep_list.json` — Apps/paths permanently excluded from scanning and cleaning.
- `history.json` — Timestamped log of scans, cleaned paths, skipped items, and freed space.

## Intentional Non-Goals

Based on power-user feedback, MaidPC deliberately does **not** include:
- Registry cleaning (risky, no real performance benefit)
- Driver updaters (Windows Update handles this)
- Startup managers (Task Manager handles this)
- Marketing "health score" dashboards, ads, accounts, telemetry, or forced background services

## License

Released under the [MIT License](LICENSE).

## Recommended First Run

1. Keep **Mode: Recycle Bin (Safe)** enabled.
2. Run scans on **System**, **Caches**, and **Remnants** — review flagged paths and sizes.
3. Right-click any false positive → **Add to Keep List**.
4. Only use **Restart as Administrator** if you want to clean admin-protected paths such as `C:\Windows\Temp` or `ProgramData`.
