# Contributing to PDFApps

Thank you for your interest in contributing to PDFApps! This guide covers the architecture and the main modules, so you can understand the code and start contributing right away.

---

## Table of Contents

- [Getting Started](#getting-started)
- [Architecture Overview](#architecture-overview)
- [Directory Structure](#directory-structure)
- [Entry Point](#entry-point)
- [Environment Variables](#environment-variables)
- [Main Window](#main-window)
- [Base Page (Tool Template)](#base-page-tool-template)
- [Constants & Design Tokens](#constants--design-tokens)
- [Stylesheets](#stylesheets)
- [Widgets](#widgets)
- [Utilities](#utilities)
- [Internationalization (i18n)](#internationalization-i18n)
- [Viewer System](#viewer-system)
- [Editor System](#editor-system)
- [Tool System](#tool-system)
- [Auto-Updater](#auto-updater)
- [Installer & Uninstaller](#installer--uninstaller)
- [Build & Release](#build--release)
- [Key Data Flows](#key-data-flows)
- [Conventions & Guidelines](#conventions--guidelines)
- [License](#license)

---

## Getting Started

### Prerequisites

- Python 3.14
- Windows / macOS / Linux
- (Optional) [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) — for the OCR tool
- (Optional) [Ghostscript](https://www.ghostscript.com/) — for advanced PDF compression

### Setup

```bash
git clone https://github.com/nelsonduarte/PDFApps.git
cd PDFApps
python -m venv venv
venv/Scripts/activate        # Windows
# source venv/bin/activate   # macOS / Linux
pip install -r requirements.txt
python pdfapps.py
```

### Dependencies

The main packages (the full list is in `requirements.txt`):

| Package | Purpose |
|---------|---------|
| `PySide6` | Qt 6 GUI framework |
| `pypdf` | PDF manipulation (split, merge, encrypt, metadata) |
| `pymupdf` | PDF rendering (viewer, editor, compression) |
| `qtawesome` | Font Awesome icons in Qt widgets |
| `pillow` | Image processing (import tool, icon generation) |
| `pytesseract` | OCR engine wrapper (Tesseract integration) |
| `python-docx` | DOCX export in the convert tool |
| `pyinstaller` | Executable building (dev/CI only) |

**Optional runtime dependencies:**
- **Ghostscript** (`gs` / `gswin64c`) — used by the compression pipeline for high-quality image downsampling
- **Tesseract** — used by the OCR tool to add text layers to scanned PDFs

### Running the tests

```bash
pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen python -m pytest -q -rs
```

In PowerShell, set the variable first: `$env:QT_QPA_PLATFORM = "offscreen"`.

`requirements-dev.txt` adds pytest, pytest-qt, ruff and PyYAML, among others. Without pytest nothing runs; without pytest-qt or ruff, some tests fail instead of skipping; without PyYAML, collection fails and a run of the whole suite stops before any test runs. `QT_QPA_PLATFORM=offscreen` lets the tests create real Qt widgets without a display, and is required on a machine that has none.

Some tests run on one platform only (Windows file locks, POSIX file modes), and some need a POSIX `bash` on PATH (Git Bash on Windows) or the `v1.15.2` tag in the clone (`git fetch origin tag v1.15.2`). Without them they skip, and `-rs` lists each skip with its reason.

`tests/conftest.py` runs the suite in a throwaway home. Before any test imports `app`, it points `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME` and, on Windows, `HOMEDRIVE` and `HOMEPATH` into a temporary folder (`XDG_RUNTIME_DIR` stays, since Qt checks its owner and mode), and in the pytest process it sets the language to English, as in CI. A process a test starts with the inherited environment gets the same folder, but not the language: if it imports `app.i18n`, it takes the system language. A test that builds a child's environment itself, from scratch or with a home of its own, decides that child's home. Your own `~/.pdfapps_config.json` (or `~/.config/pdfapps/`), saved signature and `pdfapps.log` are neither read nor written, and on Windows qtawesome finds its fonts already in place, so nothing is installed into your user fonts or the registry. Not covered: on Windows, Qt's `QDir.homePath()` and `QStandardPaths.HomeLocation` still name your real profile, and `TEMP`, `TMP` and `TMPDIR` are left as they are (on Windows, `TEMP` is inside your profile). Your global git config stays visible to the tests that run `git`, through an `[include]` in a file inside that folder; a `~` inside it then means the temporary home. A `GIT_CONFIG_GLOBAL` already set when pytest starts is left as it is, and if it names your real global config, a `git config --global` writes there. This holds only when pytest loads `tests/conftest.py`: `python -m pytest` with a path to the test file, from any folder, or an IDE runner that uses pytest is isolated. `pytest --noconftest`, running a test file as a script (`python tests/test_update_dialog.py`) or importing a test module in a REPL is not: it reads, and may rewrite, your real config.

The temporary folder is removed when the run ends. A run that ends abruptly (End task or `TerminateProcess` on Windows; `SIGKILL`, or `SIGTERM`, which a plain `kill` sends and Python does not handle; a segfault; or `faulthandler_exit_on_timeout` ending the process) skips that cleanup and leaves its `pdfapps-test-home-*` folder in the system temporary folder, and no later run removes it. Delete those folders by hand while no test run is going: `Remove-Item "$env:TEMP\pdfapps-test-home-*" -Recurse -Force` in PowerShell, `rm -rf "${TMPDIR:-/tmp}"/pdfapps-test-home-*` in a POSIX shell.

CI (`.github/workflows/tests.yml`) runs the suite on every pull request to `main` and every push to `main`, in three jobs:

| Check | Runner | Python |
|---|---|---|
| `pytest (Ubuntu, Python 3.14)` | `ubuntu-24.04` | 3.14 |
| `pytest (Windows, Python 3.14)` | `windows-2025` | 3.14 |
| `pytest (Ubuntu 24.04, Python 3.12)` | `ubuntu-24.04` | 3.12.3 from upstream, without the patches in Ubuntu 24.04's `python3.12` (also 3.12.3), the package the snap's next base (`core24`) takes its Python from |

All three are required checks on `main`.

`.github/workflows/snap-build.yml` builds the snap and checks its payload with `scripts/check_snap_payload.py` on pull requests to `main` and pushes to `main` that touch what the snap is built from (the workflow lists the paths), and on manual dispatch. Before the build, `scripts/install_snap_tools.py` installs LXD and Snapcraft on the channels the workflow passes it, retrying the Snap Store errors that are transient up to a deadline (the step "Install LXD and Snapcraft" has the arguments, and the script's `--help` its defaults and exit statuses); when it gives up, the run fails with an `::error` line that names what failed (a snap, or the `chown` of `/` or the `lxd waitready` the script also runs) and its last error. It publishes nothing and uses no secret. It is not a required check: with that paths filter, a required check would stay pending on every pull request that touches none of the paths. The `.snap` and the payload listing are uploaded as an artifact only for runs from this repository, not for pull requests from forks. That is hygiene, not a security boundary: what protects the repository is the approval a first-time contributor's run needs, that no workflow consumes these artifacts (there is no `workflow_run`), and that nobody installs a snap built from a fork.

---

## Architecture Overview

PDFApps is a **modular desktop application** built with PySide6. The app is organized around a single `MainWindow` that manages three main areas: a sidebar for navigation, a tabbed PDF viewer, and a stack of tool panels.

```
┌─────────────────────────────────────────────────────────────┐
│ Workspace Bar                                               │
│ [≡] Workspace title      [📁][🖨][🔍][−][%][+] ... [?][PT][☀]│
├──────────┬──────────────────────────────────────────────────┤
│          │  QSplitter (horizontal)                          │
│ Sidebar  │  ┌───────────────────────┬──────────────────┐    │
│          │  │ Tabbed Viewer         │ Tool Stack       │    │
│ PDFApps  │  │ (QTabBar +            │ (QStackedWidget) │    │
│ logo     │  │  QStackedWidget of    │                  │    │
│          │  │  PdfViewerPanel)      │ Hidden when no   │    │
│ 15 tools │  │                       │ tool is active;  │    │
│ (nav)    │  │ Each tab holds one    │ shown when user  │    │
│          │  │ PdfViewerPanel with   │ selects a tool   │    │
│ footer   │  │ its own _SelectCanvas │ from sidebar     │    │
│          │  └───────────────────────┴──────────────────┘    │
├──────────┴──────────────────────────────────────────────────┤
│ QStatusBar                                                  │
└─────────────────────────────────────────────────────────────┘
```

### Key Principles

- **Offline first** — no network calls except the optional update check on startup
- **Single entry point** — `pdfapps.py` bootstraps the entire application
- **Consistent tool UX** — all tools but the visual editor inherit from `BasePage` for a uniform layout
- **Lazy rendering** — the viewer only renders visible pages plus a small buffer
- **Theme-aware** — every widget, icon, and style adapts to dark/light mode
- **i18n everywhere** — all user-facing strings go through `t()` with 8 languages

---

## Directory Structure

The main files and folders:

```
PDFApps/
├── pdfapps.py              # Entry point — bootstraps QApplication + MainWindow
├── installer.py            # Cross-platform installer (tkinter GUI)
├── uninstaller.py          # Cross-platform uninstaller (tkinter GUI)
├── requirements.txt        # Python dependencies
│
├── pdfapps.spec            # PyInstaller spec — main app executable
├── installer.spec          # PyInstaller spec — installer (bundles app + uninstaller)
├── uninstaller.spec        # PyInstaller spec — uninstaller
│
├── icon.ico                # Multi-size Windows icon (PNG-compressed, up to 512px)
├── icon_512.png            # High-res icon source (2048px)
├── pdfapps.svg             # Vector logo (used in sidebar brand area)
│
├── app/                    # ── Main application package ──
│   ├── __init__.py
│   ├── window.py           # MainWindow — layout, navigation, tabs, theme
│   ├── base.py             # BasePage — standard 3-section tool layout template
│   ├── constants.py        # Color tokens, version string, paths
│   ├── styles.py           # QSS stylesheets (dark + light)
│   ├── widgets.py          # DropFileEdit, MultiDropWidget (drag & drop)
│   ├── utils.py            # Helpers: compression, palettes, UI factories
│   ├── i18n.py             # Translation system + config management
│   ├── translations.json   # 300+ keys × 8 languages
│   ├── updater.py          # Auto-update via GitHub Releases API
│   ├── update_apply.py     # Linux self-update: swap the binary and execve (no Qt)
│   │
│   ├── viewer/             # ── PDF viewer subsystem ──
│   │   ├── __init__.py
│   │   ├── panel.py        # PdfViewerPanel — viewer UI (header, search, print)
│   │   ├── canvas.py       # _SelectCanvas — threaded continuous-scroll renderer
│   │   └── presentation.py # PresentationWidget — fullscreen slideshow (F5)
│   │
│   ├── editor/             # ── PDF editor subsystem ──
│   │   ├── __init__.py
│   │   ├── tab.py          # TabEditar — editor tool with 9 modes
│   │   ├── canvas.py       # PdfEditCanvas — continuous-scroll edit canvas with overlays
│   │   ├── dialogs.py      # Password, note and signature dialogs
│   │   ├── apply_edits.py  # Applies the pending edits to the PDF (no Qt)
│   │   └── text_reinsert.py # Rewrites edited text on the page (no Qt)
│   │
│   ├── pdf_ops/            # ── PDF operations with no Qt, called by the tools ──
│   │
│   └── tools/              # ── 14 tool tabs (the visual editor is in editor/) ──
│       ├── split.py        # TabDividir — split PDF by page ranges
│       ├── merge.py        # TabJuntar — merge multiple PDFs
│       ├── rotate.py       # TabRotar — rotate pages by angle
│       ├── extract.py      # TabExtrair — extract page subsets
│       ├── reorder.py      # TabReordenar — drag-reorder pages
│       ├── compress.py     # TabComprimir — 3-pass compression pipeline
│       ├── encrypt.py      # TabEncriptar — encrypt / decrypt PDFs
│       ├── watermark.py    # TabMarcaDagua — watermark overlay
│       ├── ocr.py          # TabOCR — add OCR text layer (Tesseract)
│       ├── convert.py      # TabConverter — export to PNG/JPG/DOCX/TXT/PPTX/XLSX/HTML/EPUB
│       ├── import_pdf.py   # TabImport — import TXT/images/Markdown/DOCX/PPTX/XLSX/HTML/EPUB → PDF
│       ├── page_numbers.py # TabPageNumbers — add page numbers
│       ├── nup.py          # TabNUp — several pages per sheet
│       └── info.py         # TabInfo — display PDF metadata
│
├── docs/                   # Website (pdf-apps.com, on Cloudflare Pages)
│   ├── index.html          # Landing page (in English)
│   └── viewer.png          # Screenshot of the main window
│
├── data/                   # AppStream metainfo + .desktop file (AUR, Snap)
├── msix/                   # Microsoft Store package (manifest, assets, build.ps1)
├── snap/                   # Snap Store (snapcraft.yaml + gui/banner)
├── aur/
│   ├── pdfapps/            # AUR source PKGBUILD
│   └── pdfapps-bin/        # AUR binary PKGBUILD
│
└── .github/workflows/
    └── build.yml           # CI/CD — Win/Linux/macOS + Store MSIX + Release
```

---

## Entry Point

### `pdfapps.py`

The main entry point. Bootstrapping flow:

1. **Dependency check**: verifies that `pypdf` and PyMuPDF are installed; shows an error dialog if not
2. **Running instance**: if PDF files were passed (e.g., double-click on a .pdf file) and PDFApps is already open, sends them to that window and exits (`app/single_instance.py`)
3. **QApplication**: creates the app with Fusion style
4. **Config loading**: reads the dark mode preference from the config file (see [`config.json` schema](#configjson-schema))
5. **Theme application** — sets palette and stylesheet based on saved preference
6. **MainWindow** — creates and shows the main window
7. **CLI arguments** — opens every PDF file passed, each in its own tab
8. **Event loop** — `app.exec()`

### `config.json` schema

The application stores user preferences in `config.json` at:

- **Linux**: `$XDG_CONFIG_HOME/pdfapps/config.json` (default `~/.config/pdfapps/`), unless `~/.pdfapps_config.json` already exists: then that file is used
- **Windows / macOS**: `~/.pdfapps_config.json` (legacy; macOS support for `~/Library/Application Support/PDFApps/` planned)

Schema:

| Key | Type | Default | Description |
|---|---|---|---|
| `language` | str | system locale | UI language code (`en`, `pt`, `es`, `fr`, `de`, `it`, `nl`, `zh`) |
| `dark_mode` | bool | `true` | Theme preference |
| `recent_files` | list[str] | `[]` | Paths to recently opened PDFs (max controlled by `max_recent_files`) |
| `max_recent_files` | int | `10` | Cap on the recent files list (clamped 1-50) |
| `splitter_sizes` | list[int] | (absent) | Saved widths of the viewer and tool panels |
| `sidebar_mode` | str | `full` | Sidebar state: `full`, `icons` or `hidden` |
| `tool_usage` | dict[str, int] | (absent) | Legacy: the per-tool use counter behind the old "Frequent" sidebar section. No longer read or written; configs that have it keep it untouched |

Example:

```json
{
  "language": "pt",
  "dark_mode": true,
  "recent_files": ["C:/path/to/file1.pdf", "C:/path/to/file2.pdf"],
  "max_recent_files": 10
}
```

## Environment Variables

PDFApps respects the following environment variables for platform integration and PyInstaller relaunch handling.

### Standard platform vars

| Var | Source | Behaviour |
|---|---|---|
| `XDG_CONFIG_HOME` | Linux XDG Base Directory spec | Overrides config path location (`<XDG_CONFIG_HOME>/pdfapps/`) |
| `FLATPAK_ID` | set by Flatpak runtime | Skips the update check |
| `SNAP` | set by snapd runtime | Skips the update check; file dialogs start in the real home folder (`SNAP_REAL_HOME`) |
| `APPIMAGE` | set by AppImage runtime | Skips the update check |
| `APPDIR` | set by AppImage AppRun | Not read by the app |

### PyInstaller internals (auto-managed)

These are cleared by `_restart_app` before relaunching, and by `app/update_apply.py` before `os.execve()` in the Linux self-update, to prevent stale state contamination. Do not set manually.

- `_PYI_APPLICATION_HOME_DIR`
- `_PYI_PARENT_PROCESS_LEVEL`
- `_PYI_ARCHIVE_FILE`
- `_MEIPASS`, `_MEIPASS2`

Every variable whose name starts with `_PYI_` or `_MEIPASS` is cleared. See `_restart_app` in `app/window.py` for the relaunch contract.

**The inverse rule holds for the font subsetting child.** `app/_font_subset.py` starts the same executable as a child of the running application, and that child must inherit these variables untouched, along with `LD_LIBRARY_PATH`. Clearing them is right for a relaunch, which is a new application. Here it would make the bootloader unpack the whole bundle again for every compress. Do not "fix" it with a sweep or with `system_tool_env` (that one is for system binaries such as `gs`).

### Tesseract OCR

| Var | Behaviour |
|---|---|
| `TESSDATA_PREFIX` | Override the location of `tessdata/` directory; set automatically by `app/tools/ocr.py:_locate_tesseract`, on the tool's first show and before each run, when a non-standard install is detected |

---

## Main Window

### `app/window.py` — `MainWindow(QMainWindow)`

The central orchestrator. This is the largest and most important file.

#### Layout Construction (`__init__`)

The constructor builds the entire UI in this order:

1. **Window setup** — title, icon, size (1220×700, then maximized), status bar
2. **Workspace bar** — horizontal toolbar at the top:
   - Sidebar toggle button (hamburger `≡` / close `✕`)
   - Path label (`_breadcrumb`): `Workspace`, or `Workspace › Split` while a tool is open
   - Open PDF and Save (the app's one Save, the same as Ctrl+S) buttons, Print, Search buttons
   - Zoom widget (−, %, +, Reset)
   - Page navigation widget (‹, input, /total, ›)
   - Help, Language, Theme buttons
   - Update button (hidden, shown when update available)
3. **Body** — horizontal layout containing:
   - **Sidebar** (fixed 228px) — brand area, nav list (15 items in 6 groups), footer
   - **QSplitter** — tabbed viewer (left) + tool stack (right)
4. **Navigation wiring** — connects sidebar clicks to tool switching
5. **Theme loading** — applies saved dark/light preference

#### Navigation System

Tools are defined in `_NAV_GROUPS`, a list of sidebar groups, each with its tools:
```python
_NAV_GROUPS = [
    ("nav.group.organize", [
        ("nav.split", "fa5s.cut", TabDividir),
        ("nav.merge", "fa5s.object-group", TabJuntar),
        # ... 2 more tools ...
    ]),
    # ... 5 more groups ...
]
```

Each tool has a translation key, a Font Awesome icon and a Tab class. `NAV_ITEMS` is the flat list built from the groups, with the names translated, and its order is the order of the tool stack. Clicking an item in the sidebar `QListWidget` calls `_on_nav_clicked()`.

#### Methods Reference

**Properties:**

| Method | Returns | Description |
|--------|---------|-------------|
| `_viewer` | `PdfViewerPanel` | Returns the active tab's viewer panel |

**Tab Management:**

| Method | Parameters | Description |
|--------|-----------|-------------|
| `_add_viewer_tab(path="")` | `path: str` | Creates a new viewer tab; loads PDF if path given |
| `_update_tab_visibility()` | — | Shows/hides tab bar based on open document count |
| `_on_tab_changed(idx)` | `idx: int` | Switches active viewer when tab changes |
| `_close_tab(idx)` | `idx: int` | Closes tab; resets to placeholder if last tab |

**Navigation:**

| Method | Parameters | Description |
|--------|-----------|-------------|
| `_on_nav_clicked(item)` | `QListWidgetItem` | Toggles tool visibility; shows tool stack or viewer |
| `_try_auto_load(index)` | `index: int` | If the viewer has a PDF, passes its password to the tool and calls the tool's `auto_load(path)`, if it has one |
| `_edit_tool_idx()` | — | Returns the index of TabEditar in NAV_ITEMS |

**File Operations:**

| Method | Parameters | Description |
|--------|-----------|-------------|
| `_open_pdf()` | — | Opens file dialog, calls `_load_and_track()` |
| `_load_and_track(path)` | `path: str` | Loads PDF; opens new tab if current tab has a document |

**Page Navigation (workspace bar):**

| Method | Parameters | Description |
|--------|-----------|-------------|
| `_update_page_nav()` | — | Updates page input and total label from viewer scroll position |
| `_goto_prev_page()` | — | Scrolls viewer to previous page |
| `_goto_next_page()` | — | Scrolls viewer to next page |
| `_goto_input_page()` | — | Scrolls to the page number typed in the input field |
| `_setup_zoom_bar(active, canvas)` | `active: bool, canvas=None` | Connects/disconnects zoom buttons to a canvas |

**UI State:**

| Method | Parameters | Description |
|--------|-----------|-------------|
| `_toggle_sidebar()` | — | Cycles the sidebar: full, icons only, hidden |
| `_toggle_fullscreen()` | — | Toggles fullscreen (F11): hides/shows workspace bar, sidebar, status bar |
| `_start_presentation()` | — | Starts presentation mode (F5): opens `PresentationWidget` fullscreen |
| `_toggle_theme()` | — | Switches dark↔light mode and saves preference |
| `_apply_theme()` | — | Reapplies QSS, palette, and all icon colors |
| `_set_status(msg)` | `msg: str` | Shows message in status bar |
| `_show_language_menu()` | — | Shows language selection popup |
| `_set_language(code, name)` | `code: str, name: str` | Asks to restart; if accepted, saves the language and restarts the app |

**Drag & Drop:**

| Method | Parameters | Description |
|--------|-----------|-------------|
| `dragEnterEvent(e)` | `QDragEnterEvent` | Accepts the drop when a dragged item is a PDF or a folder |
| `dropEvent(e)` | `QDropEvent` | Opens each dropped PDF, and the PDFs inside a dropped folder, with `_load_and_track()` |

**Auto-Update:** in `UpdateController` (`app/update_controller.py`), not in the window. The window creates it with the update button and calls its `check_async()` 2 seconds after startup; the steps are in [Update Flow (Windows)](#update-flow-windows).

---

## Base Page (Tool Template)

### `app/base.py` — `BasePage(QWidget)`

Abstract base class that every tool tab but the visual editor inherits from. Provides a consistent 3-section layout:

```
┌──────────────────────────────┐
│ ToolHeader                   │  ← Fixed at top (icon + title + description)
│ (icon, title, desc)          │
├──────────────────────────────┤
│                              │
│ Scrollable form area         │  ← self._form (QVBoxLayout)
│                              │     Subclasses add their widgets here
│ [DropFileEdit]               │
│ [Options GroupBox]           │
│ [Output DropFileEdit]        │
│                              │
├──────────────────────────────┤
│ ActionBar (primary button)   │  ← Fixed at bottom
└──────────────────────────────┘
```

#### Methods

| Method | Parameters | Description |
|--------|-----------|-------------|
| `__init__(icon, title, desc, action_text, status_fn)` | icon: str, title/desc/action_text: str, status_fn: callable | Creates layout with header, scroll area, action bar |
| `_run()` | — | Override point — called when action button is clicked |
| `paintEvent(event)` | — | Ensures stylesheet backgrounds render correctly |

#### Key Attributes

- `self._form` — `QVBoxLayout` inside the scroll area; add your tool's widgets here
- `self._status` — callable to update the status bar: `self._status("Done!")`

---

## Constants & Design Tokens

### `app/constants.py`

Central location for all color constants, version, and paths.

```python
APP_VERSION = "X.Y.Z"
GITHUB_REPO = "nelsonduarte/PDFApps"
DESKTOP = ...  # the Desktop folder; in a snap, the real home folder
```

#### Dark Theme Colors

| Constant | Value | Usage |
|----------|-------|-------|
| `ACCENT` | `#14B8A6` | Primary teal — buttons, selections, active states |
| `ACCENT_H` | `#0D9488` | Hover state |
| `ACCENT_P` | `#0F766E` | Pressed state |
| `BG_BASE` | `#0B0F12` | Window background |
| `BG_SIDE` | `#11161A` | Sidebar background |
| `BG_CARD` | `#182127` | Cards, headers, tab bar |
| `BG_INPUT` | `#1D2A33` | Input fields, drop zones |
| `BG_INNER` | `#121B22` | Scroll area / canvas background |
| `BORDER` | `#2A3944` | Borders and separators |
| `TEXT_PRI` | `#E6F4F1` | Primary text |
| `TEXT_SEC` | `#B0C4BE` | Secondary / muted text |

#### Light Theme Colors

Prefixed with `_L`: `_LA` (accent), `_LB` (base bg), `_LS` (sidebar bg), `_LC` (card bg), `_LI` (input bg), `_LN` (inner bg), `_LO` (border), `_LP` (primary text), `_LQ` (secondary text).

---

## Stylesheets

### `app/styles.py`

Two complete Qt Style Sheets: `STYLE` (dark) and `STYLE_LIGHT` (light). Both use Python f-string formatting with the color constants.

#### Key QSS Selectors

| Selector | Widget | Notes |
|----------|--------|-------|
| `#sidebar` | Left navigation panel | Fixed width 228px |
| `#brand_area` | Logo + app name area | Top of sidebar |
| `#nav_list` | Tool navigation list | Custom selected/hover states |
| `#nav_list::item:selected` | Active tool | Teal accent background |
| `#workspace_bar` | Top toolbar | Dark header with border-bottom |
| `#workspace_title` | "Workspace" label | Bold, primary text |
| `#viewer_tabs` | Tab bar | Closable tabs |
| `#content_area` | Tool stack container | — |
| `#tool_header` | Tool header section | Icon + title + description |
| `#action_bar` | Bottom action bar | Fixed at bottom of tool |
| `#btn_primary` | Primary action button | Teal background, white text |
| `#drop_zone` | File drop widget | Dashed border, hover highlight |
| `#theme_btn` | Theme/language/help buttons | 28×28, bordered |
| `#page_input` | Page number input | Small text field in nav |
| `QStatusBar` | Bottom status bar | Subtle text, thin |
| `QSplitter::handle` | Splitter between panels | 1px, border color |

---

## Widgets

### `app/widgets.py`

#### `DropFileEdit(QWidget)` — File Selector with Drag & Drop

The primary input widget, used by most tools. Supports both "open" mode (select existing file) and "save" mode (choose output path).

**Signals:**

| Signal | Type | Description |
|--------|------|-------------|
| `path_changed` | `Signal(str)` | Emitted whenever the file path changes |

**Constructor:**
```python
DropFileEdit(
    placeholder: str = None,   # hint text (e.g., "Drop PDF here")
    filters: str = None,       # file dialog filter (e.g., "PDF (*.pdf)")
    save: bool = False,        # True = save dialog, False = open dialog
    default_name: str = "result.pdf",  # default filename for save dialog
    *,
    document: bool = False,    # True = the PDF the tool works on; the window loads it in the viewer
)
```

**Methods:**

| Method | Returns | Description |
|--------|---------|-------------|
| `path()` | `str` | Returns the current file path (empty if none) |
| `set_path(p)` | — | Sets path, updates UI display, emits `path_changed` |
| `clear()` | — | Resets to placeholder state; does not emit `path_changed` |

**Drag & Drop:**
- `dragEnterEvent` — accepts when the first file has an extension of the filter
- `dropEvent` — calls `set_path()` with the first accepted file, and says so when more than one was dropped
- `_browse()` — opens native file dialog (save or open mode)

#### `MultiDropWidget(QWidget)` — Multi-File Drop Zone

Used by Merge for accepting several PDF files.

**Constructor:**
```python
MultiDropWidget(on_drop_callback: callable)
# callback receives list of PDF file paths
```

**Behavior:**
- Accepts multiple file drops
- Filters to `.pdf` files only
- Calls `on_drop_callback(paths)` with the filtered list

---

## Utilities

### `app/utils.py`

A collection of helper functions used across the application.

#### Resource Management

| Function | Signature | Description |
|----------|-----------|-------------|
| `resource_path` | `(rel: str) -> str` | Resolves paths for both dev mode and PyInstaller bundles. Uses `sys._MEIPASS` when frozen. |

#### Theme Helpers

| Function | Signature | Description |
|----------|-----------|-------------|
| `_make_palette` | `(dark: bool) -> QPalette` | Creates a complete `QPalette` with all color roles for dark or light theme |
| `_paint_bg` | `(widget: QWidget)` | Forces a `QWidget` subclass to honour stylesheet backgrounds via `QStyleOption` painting |

#### Page Parsing

| Function | Signature | Description |
|----------|-----------|-------------|
| `parse_pages` | `(text: str, total: int) -> list[int]` | Parses `"1,3,5-7"` into `[0, 2, 4, 5, 6]` (zero-indexed). Raises `ValueError` if out of range. |

#### File Dialogs

| Function | Signature | Description |
|----------|-----------|-------------|
| `pick_pdfs` | `(parent) -> list[str]` | Multi-select PDF file dialog |
| `pick_folder` | `(parent) -> str` | Directory selection dialog |

#### UI Factories

These create pre-styled widgets used by `BasePage` and tools:

| Function | Signature | Returns | Description |
|----------|-----------|---------|-------------|
| `ToolHeader` | `(icon_name, title, desc)` | `QWidget` | Fixed header with icon button (36×36), title, and description |
| `ActionBar` | `(btn_text, slot)` | `(QWidget, QPushButton)` | Bottom bar with primary action button |
| `section` | `(text)` | `QLabel` | Uppercase section label |
| `info_lbl` | `()` | `QLabel` | Empty info/status label |
| `primary_btn` | `(text)` | `QPushButton` | Teal primary button |
| `danger_btn` | `(text)` | `QPushButton` | Red danger button |
| `scrolled` | `(widget)` | `QScrollArea` | Wraps widget in frameless scroll area |

#### Compression Pipeline

```python
_compress_pdf(
    src: str,                # source PDF path
    dst: str,                # destination PDF path
    level: str = "recommended",  # "extreme" | "recommended" | "low"
    progress_fn = None,      # callback(stage: str, current: int, total: int) → False to cancel
                             # stage "passB_fonts_skipped" is a notice, not a step of the bar
    password: str | None = None  # password of an encrypted source
) -> tuple[int, int]         # (before_size, after_size) in bytes
```

**Three-pass strategy** — runs all available passes, keeps the smallest result:

| Pass | Engine | What it Does |
|------|--------|-------------|
| **A** | Ghostscript (if installed) | Full page re-render with image downsampling |
| **B** | PyMuPDF | Font subsetting (in a child process, skipped if the child fails), image rewrite |
| **C** | pikepdf (if installed) | Structural optimization, object stream compression |

**Compression levels:**

| Level | DPI | DPI, black and white scans | JPEG quality |
|-------|-----|----------------------------|--------------|
| `"extreme"` | 72 | 200 | 40% |
| `"recommended"` | 150 | 200 | 65% |
| `"low"` | 300 | 300 | 80% |

**Raises:** `CancelledError` if cancelled, `ValueError` if no compression gain, `RuntimeError` if no pass gave a valid file.

#### Ghostscript Detection

| Function | Signature | Description |
|----------|-----------|-------------|
| `_find_gs` | `() -> str \| None` | Searches PATH, then Windows common install paths for `gswin64c`, `gswin32c`, or `gs` |

#### Exceptions

| Class | Description |
|-------|-------------|
| `CancelledError` | Raised when user cancels a long-running operation |
| `WrongPasswordError` | Raised when the stored password does not open the PDF |

---

## Internationalization (i18n)

### `app/i18n.py`

The translation system. All user-facing strings go through the `t()` function.

#### Core Function

```python
from app.i18n import t

t("app.name")                          # → "PDFApps"
t("tool.split.desc")                   # → "Split the PDF into multiple files by page ranges."
t("update.available", version="1.8")   # → format string with kwargs
```

**Fallback chain:** current language → English → raw key string.

#### Functions Reference

| Function | Signature | Description |
|----------|-----------|-------------|
| `t` | `(key: str, **kwargs) -> str` | Returns translated string. Supports `str.format(**kwargs)`. |
| `init` | `()` | Initializes i18n: loads JSON, detects language. Called once at import. |
| `get_language` | `() -> str` | Returns active language code (e.g., `"pt"`) |
| `set_language` | `(lang: str)` | Changes language and saves to config |
| `available_languages` | `() -> list[str]` | Returns list of available language codes |
| `get_recent_files` | `() -> list[str]` | Returns recent file paths from config |
| `add_recent_file` | `(path: str)` | Adds path to recent list (deduplicates, at most `max_recent_files`) |

#### Internal Functions

| Function | Description |
|----------|-------------|
| `_load_translations()` | Loads `translations.json` into global `_TRANSLATIONS` dict |
| `_detect_system_language()` | Detects OS language via Windows `kernel32.GetUserDefaultUILanguage()` or `locale.getlocale()` |
| `_load_config_language()` | Reads saved language from the config file |
| `_save_config_language(lang)` | Writes language to config file |

#### Language Detection Priority

1. Saved preference in the config file
2. Windows API: `kernel32.GetUserDefaultUILanguage()` → maps LCID to language code
3. Unix: `locale.getlocale()` → extracts language prefix
4. Otherwise: English

#### `app/translations.json` Structure

```json
{
  "en": {
    "app.name": "PDFApps",
    "app.subtitle": "PDF Editor",
    "app.credits": "pypdf  +  PySide6",
    "workspace.title": "Workspace",
    "nav.split": "Split",
    "tool.split.name": "Split PDF",
    "tool.split.desc": "Split the PDF into multiple files by page ranges.",
    "tool.split.btn": "Split PDF",
    "tool.split.source": "Source file",
    "update.available": "A new version ({version}) is available!",
    ...
  },
  "pt": { ... },
  "es": { ... },
  "fr": { ... },
  "de": { ... },
  "zh": { ... },
  "it": { ... },
  "nl": { ... }
}
```

**Supported languages:** EN, PT, ES, FR, DE, ZH, IT, NL (8 total, 300+ keys each)

#### How to Add a Translation Key

1. Add the key to **all 8 language blocks** in `app/translations.json`
2. Use `t("your.new.key")` in code
3. For format strings: `t("your.key", name=value)` — use `{name}` in the JSON value

#### How to Add a New Language

1. Add a new block in `translations.json` with the language code as key
2. In `app/window.py`, add the code to `_lang_labels`, `_langs` and `_labels`
3. Add the installer and uninstaller texts: `_INSTALLER_STRINGS` in `installer.py` and `_UNINSTALL_STRINGS` in `uninstaller.py`
4. Add the code to the system language detection: `_detect_system_language()` in `app/i18n.py` and `_detect_lang()` in `installer.py` and `uninstaller.py`
5. Add its Tesseract language to `UI_TO_TESSERACT` in `app/tools/_ocr_langs.py`

---

## Viewer System

The viewer is split into two layers: a high-level panel (UI) and a low-level canvas (rendering).

### `app/viewer/panel.py` — `PdfViewerPanel(QWidget)`

The viewer UI wrapper. Each open tab in the viewer holds one `PdfViewerPanel`.

#### Layout

```
┌──────────────────────────────────────────────────┐
│ QSplitter (horizontal)                           │
│ ┌──────────┬──────────────────────────────────┐  │
│ │ Contents │ _SelectCanvas (scroll area)      │  │
│ │ (if any) │ continuous page scroll           │  │
│ │ and      │                                  │  │
│ │ Pages    │                                  │  │
│ └──────────┴──────────────────────────────────┘  │
├──────────────────────────────────────────────────┤
│ [🔍 Search input] [▲] [▼] [✕]  n/m results       │  ← hidden by default
├──────────────────────────────────────────────────┤
│ Selection status: "Drag to select and copy"      │
└──────────────────────────────────────────────────┘
```

> The viewer's own header (`_hdr`) exists but is permanently hidden — all viewer
> controls (open, bookmarks, zoom, page nav, night mode, print, search) live in
> the `MainWindow` workspace bar at the top. `_refresh_viewer_top_buttons()` is
> called whenever a tab changes to sync the bookmark/night-mode buttons to the
> active viewer.

#### Bookmarks panel

`_populate_toc(doc)` reads `doc.get_toc()` (PyMuPDF) which returns
`[[level, title, page], ...]`. Builds a `QTreeWidget` hierarchy using a stack to
track levels. Each item stores the 0-indexed page in `Qt.ItemDataRole.UserRole`.
On click, `_on_toc_clicked` calls `_canvas.scroll_to_page(idx)` and sets the
scrollbar value.
When the PDF has no outline, the Contents tab and `_toc_top_btn` (in MainWindow) are hidden; the Pages tab (thumbnails) stays.

#### Night reading mode

`_canvas.set_night_mode(active)` toggles a flag, forces the canvas background to
black, and invalidates the page cache so all pages re-render through `_PageJob`
with `night_mode=True`. The job calls `pix.invert_irect()` after `get_pixmap()`
but before PNG conversion. **Independent from the app theme** — works with light
app + night-mode PDF or vice versa. State is per-`_SelectCanvas` (per tab).

#### Methods

**Loading & State:**

| Method | Signature | Description |
|--------|-----------|-------------|
| `load` | `(path: str)` | Loads a PDF. Handles password-protected files (shows dialog). Updates header. |
| `current_path` | `() -> str` | Returns path of currently loaded PDF |

**Search (Ctrl+F):**

| Method | Description |
|--------|-------------|
| `_toggle_search()` | Shows/hides the search bar |
| `_close_search()` | Closes search bar, clears highlights |
| `_on_search_text_changed(text)` | Triggers search as user types |
| `_do_search(query)` | Searches all pages for text, builds highlight list |
| `_search_next()` | Moves to next match |
| `_search_prev()` | Moves to previous match |
| `_update_search_highlight()` | Updates highlight colors and scrolls to current match |

**Navigation:**

| Method | Description |
|--------|-------------|
| `_prev_page()` | Scrolls to previous page |
| `_next_page()` | Scrolls to next page |
| `_update_page_label()` | Updates "Page X / Y" display based on scroll position |
| `_zoom_fit()` | Resets zoom to fit width |

**Other:**

| Method | Description |
|--------|-------------|
| `_print_pdf()` | Opens the print dialog and prints the chosen pages, in the chosen order and number of copies |
| `update_theme(dark)` | Updates all icon colors for theme change |
| `_on_text_copied(text)` | Shows "Copied!" status for 4 seconds |
| `eventFilter(obj, event)` | Handles Ctrl+Wheel zoom and viewport resize |

### `app/viewer/canvas.py` — `_SelectCanvas(QWidget)`

The low-level continuous-scroll PDF renderer. This is the most performance-critical component.

#### Constants

| Constant | Value | Description |
|----------|-------|-------------|
| `_PAGE_GAP` | `4` | Pixels between pages in continuous scroll |
| `_BUFFER_PGS` | `2` | Extra pages to pre-render above/below visible area |
| `_MAX_THREADS` | `2` | Maximum concurrent render workers |
| `_NOTE_ICON_SIZE` | `22` | Annotation note icon size in pixels |

#### Architecture

```
_SelectCanvas
├── _entries: list[_PageEntry]        # one per page
│   └── _PageEntry
│       ├── y_off: int                # vertical offset in canvas
│       ├── w, h: int                 # page dimensions at current zoom
│       ├── pixmap: QPixmap | None    # rendered image (None = not yet rendered)
│       ├── words: list | None        # text words for search/selection
│       └── annots: list[(pymupdf.Rect, str)]# PDF annotations
│
├── QThreadPool (max 2 workers)
│   └── _PageJob (QRunnable)          # renders one page in background
│       ├── Opens pymupdf.Document
│       ├── Renders at zoom × devicePixelRatio
│       ├── Extracts word list
│       └── Emits _RenderSignals.page_ready
│
└── paintEvent()                      # only draws visible entries
```

#### Signals

| Signal | Type | Description |
|--------|------|-------------|
| `zoom_changed` | `Signal(int)` | Current zoom percentage (e.g., 150) |
| `text_copied` | `Signal(str)` | Text copied to clipboard (empty if no text layer) |
| `doc_replaced` | `Signal(object)` | The document was closed and reopened; carries the new one |

#### Key Methods

**Document Management:**

| Method | Signature | Description |
|--------|-----------|-------------|
| `load` | `(doc, page_idx=0, path="", password="")` | Loads pymupdf.Document, creates page entries, triggers initial render |
| `close_doc` | `()` | Closes document, clears all page entries and pixmaps |
| `page_count` | `() -> int` | Returns total number of pages |

**Navigation & Zoom:**

| Method | Signature | Description |
|--------|-----------|-------------|
| `scroll_to_page` | `(idx: int) -> int` | Returns Y offset for given page index |
| `page_at_y` | `(y: int) -> int` | Returns page index at given Y position |
| `zoom_in` | `()` | Zoom in by 1.25× (max 4.0×) |
| `zoom_out` | `()` | Zoom out by ÷1.25 (min 0.2×) |
| `zoom_reset` | `()` | Reset zoom to fit-width |

**Search:**

| Method | Signature | Description |
|--------|-----------|-------------|
| `set_search_highlights` | `(highlights: list, current: int=-1)` | Sets search result rects to paint. Each item: `(page_idx, pymupdf.Rect)`, in PDF points. |

**Rendering Pipeline (internal):**

| Method | Description |
|--------|-------------|
| `_layout_and_schedule()` | Calculates page dimensions at current zoom, positions entries vertically, loads annotations, schedules visible page renders |
| `_visible_range()` | Returns `(first_page, last_page)` indices currently visible (+ buffer) |
| `_schedule_visible()` | Queues `_PageJob` for each unrendered visible page |
| `_on_page_ready(gen, idx, image, words)` | Slot on the GUI thread for the worker's signal; converts the `QImage` with `QPixmap.fromImage` and stores the pixmap and words in `_entries[idx]` |
| `_invalidate_and_relayout()` | Clears all pixmaps and re-layouts (e.g., after zoom change) |
| `_load_annotations()` | Reads PDF annotations (comments/notes) from all pages |

**Text Selection (internal):**

| Method | Description |
|--------|-------------|
| `_find_closest_word(pos)` | Returns `(page_idx, word_idx)` for the word nearest to screen position |
| `_compute_selection()` | Builds selection rectangles and extracts text between drag start and end |
| `_clear_selection()` | Resets selection state |

**Paint & Input:**

| Method | Description |
|--------|-------------|
| `paintEvent(_)` | Paints: background → page pixmaps → placeholder text → annotations → search highlights → selection rects |
| `mousePressEvent(e)` | Starts text selection drag |
| `mouseMoveEvent(e)` | Updates selection while dragging |
| `mouseReleaseEvent(e)` | Completes selection, copies text to clipboard |
| `contextMenuEvent(e)` | Shows right-click menu (Copy / Delete annotation) |

#### `_PageJob(QRunnable)` — Background Page Renderer

Runs in `QThreadPool`. Each job:

1. Opens `pymupdf.Document(path)` independently (thread-safe)
2. Renders page at `zoom × devicePixelRatio` for crisp display, into a `QImage` (`app/page_image.py`; Qt guarantees `QImage` on any thread, `QPixmap` only where the platform declares `ThreadedPixmaps`)
3. Extracts word list via `page.get_text("words")`
4. Emits `page_ready(generation, page_index, image, words)`

The `generation` counter prevents stale results from a previous zoom level being applied.

### `app/viewer/presentation.py` — `PresentationWidget(QWidget)`

A standalone fullscreen widget for slideshow-style PDF viewing. Launched via F5 or the toolbar button.

- Opens as a **top-level window** (`Qt.WindowType.Window`) in fullscreen state
- Renders one page at a time, scaled to fit the screen
- Black background with the page centered
- Cursor hidden at the start; it shows when the mouse moves. The pen, highlighter and eraser have their own cursors, and the laser pointer shows a red dot instead

**Keyboard Navigation:**

| Key | Action |
|-----|--------|
| `Right`, `Down`, `Space`, `PageDown` | Next page |
| `Left`, `Up`, `Backspace`, `PageUp` | Previous page |
| `Home` | First page |
| `End` | Last page |
| `Escape` | Close presentation |
| `P`, `H`, `E`, `L` | Pen, highlighter, eraser, laser pointer |
| `C` | Clear the annotations of the page |
| `1` to `6` | Color of the pen or highlighter |

**Page counter overlay:** Shows `"3 / 15"` at the bottom center, auto-hides after 3 seconds via `QTimer`, re-shown on every page change.

**Methods:**

| Method | Description |
|--------|-------------|
| `__init__(path, password, start_page, total_pages, dark_mode=True)` | Creates widget, initialises all attributes before `setWindowState` (avoids `resizeEvent` crash) |
| `_render()` | Renders the current page at screen-fit zoom × DPR and stores the pixmap; the document is opened once, in `__init__` |
| `_update_counter()` | Updates counter label text and position, starts hide timer |
| `paintEvent(_)` | Fills black, draws centered pixmap |
| `keyPressEvent(e)` | Handles all navigation keys |
| `resizeEvent(_)` | Repositions counter and re-renders (guarded by `_ready` flag) |

**Important implementation detail:** All instance attributes (`_counter`, `_hide_timer`, etc.) must be created **before** calling `setWindowState(WindowFullScreen)`, because Qt fires `resizeEvent` immediately during that call.

### Fullscreen Mode (F11)

Fullscreen is handled directly in `MainWindow._toggle_fullscreen()`:

- **Enter:** Hides `_workspace_bar`, `_sidebar`, and status bar; calls `showFullScreen()`
- **Exit:** Restores visibility (respecting `_sidebar_collapsed` state); calls `showMaximized()`
- Bound to F11 via `QShortcut`

---

## Editor System

The editor is split into five files: the tool tab (UI + logic), the canvas (rendering + interaction), the dialogs, and two without Qt that write the edits to the PDF, `apply_edits.py` and `text_reinsert.py`.

### `app/editor/tab.py` — `TabEditar(QWidget)`

The visual PDF editor tool. Does **not** inherit from `BasePage` — it has its own layout because the editor needs a canvas + control panel side-by-side.

#### Layout

```
┌──────────────────────────────────────────────────────────┐
│ ToolHeader (icon, "Edit PDF", description)               │
├──────────────────────────┬───────────────────────────────┤
│                          │ Control panel (fixed 380px)   │
│ PdfEditCanvas            │ ┌───────────────────────────┐ │
│ (QScrollArea)            │ │ PDF file selector         │ │
│                          │ │ Page navigation (‹ n/m ›) │ │
│ Shows all pages in       │ │                           │ │
│ continuous scroll, with  │ │ Mode buttons:             │ │
│ overlays drawn on top    │ │  [Redact/Censor]          │ │
│                          │ │  [Add Text]               │ │
│                          │ │  [Add Image]              │ │
│                          │ │  [Highlight]              │ │
│                          │ │  [Note/Comment]           │ │
│                          │ │  [Fill Forms]             │ │
│                          │ │  [Signature]              │ │
│                          │ │  [Draw]                   │ │
│                          │ │  [Select]                 │ │
│                          │ │                           │ │
│                          │ │ [Undo] [Redo] [Clear]     │ │
│                          │ └───────────────────────────┘ │
├──────────────────────────┴───────────────────────────────┤
│ ActionBar — "Apply and Save"                             │
└──────────────────────────────────────────────────────────┘
```

#### 9 Editing Modes

| # | Mode | Mouse Action | Creates Overlay | Dialog |
|---|------|-------------|----------------|--------|
| 1 | Redact/Censor | Draw rectangle | `{type: "redact", rect, fill, page}` | — |
| 2 | Add Text | Click point | `{type: "text", point, text, size, color, font, page}` | inline |
| 3 | Add Image | Draw rectangle | `{type: "image", rect, path, page}` | File picker |
| 4 | Highlight | Draw rectangle | `{type: "highlight", rect, color, page}` | — |
| 5 | Note/Comment | Click point | `{type: "note", point, text, page}` | `_NoteDialog` |
| 6 | Fill Forms | Auto-detect | Form field table | — |
| 7 | Signature | Draw rectangle | `{type: "signature", rect, path, page}` | `_SignatureDialog` |
| 8 | Draw | Drag freehand | `{type: "draw", points, color, width, page}` | — |
| 9 | Select | Text selection | — | — |

In Add Text, a click on existing text edits it in place (`{type: "text_edit", ...}`).

#### Overlay System

Edits are stored as a list of dicts in `self._pending`. Each dict contains:
```python
{
    "type": "redact",           # overlay type
    "page": 0,                  # page index
    "rect": pymupdf.Rect(...),  # bounding rectangle (PDF coordinates)
    "fill": (0, 0, 0),          # fill color (RGB, 0-1 range)
}
```

Overlays are painted by `PdfEditCanvas.paintEvent()` on top of the PDF pixmap. When the user clicks "Apply and Save", all overlays are applied permanently to the PDF via PyMuPDF.

#### Methods

**PDF Management:**

| Method | Description |
|--------|-------------|
| `_pick_pdf()` | Opens file picker |
| `_load_pdf(path)` | Loads PDF, loads existing annotations and form fields |
| `_close_pdf()` | Closes PDF and resets all state |
| `auto_load(path)` | Auto-loads PDF if the field is empty (called by MainWindow) |
| `_load_existing_annotations()` | Reads existing PDF text annotations as note overlays |
| `_load_form_fields(path)` | Reads PDF form fields into editable table |

**Editing:**

| Method | Description |
|--------|-------------|
| `_on_mode_btn(btn)` | Handles mode button click, updates cursor and canvas state |
| `_on_rect(page_idx, pdf_rect)` | Called when user draws a rectangle on canvas |
| `_on_point(page_idx, pdf_pt)` | Called when user clicks a point on canvas |
| `_on_stroke(page_idx, pdf_points)` | Called when user finishes a freehand stroke |
| `_on_text_edit_committed(page_idx, edit)` | Called when text written or edited on the page is confirmed |
| `_add(edit)` | Adds edit dict to `_pending` list, clears redo stack |
| `_undo()` | Removes last edit, pushes to redo stack |
| `_redo()` | Pops from redo stack, pushes to pending |
| `_on_note_deleted(overlay)` | Removes the note from the pending list; for a note already in the PDF, also queues its deletion |
| `_clear_pending()` | Clears all pending edits and redo stack |
| `_pick_image()` | Opens image file picker (for Add Image mode) |

**Saving:**

| Method | Description |
|--------|-------------|
| `_run(*, always_ask=False)` | Applies all pending edits to PDF via PyMuPDF and saves to user-selected path |
| `_apply_forms(out)` | Applies form field changes from the table widget |

**Navigation:**

| Method | Description |
|--------|-------------|
| `_update_nav()` | Updates "Page X / Y" label and button states |
| `_prev_page()` | Goes to previous page |
| `_next_page()` | Goes to next page |

**Theme:**

| Method | Description |
|--------|-------------|
| `update_theme(dark)` | Updates mode button colors and icons for theme |

### `app/editor/canvas.py` — `PdfEditCanvas(QWidget)`

Continuous-scroll canvas for the editor. Renders all pages vertically with a 4px gap. Overlays are drawn at the correct page offset.

#### Signals

| Signal | Type | Description |
|--------|------|-------------|
| `rect_selected` | `Signal(int, object)` | User finished drawing a rectangle (page_idx, pymupdf.Rect in PDF coords) |
| `point_clicked` | `Signal(int, object)` | User clicked a point (page_idx, pymupdf.Point in PDF coords) |
| `note_deleted` | `Signal(dict)` | User deleted a note overlay via context menu |
| `zoom_changed` | `Signal(int)` | Zoom percentage changed |
| `stroke_finished` | `Signal(int, object)` | User finished a freehand stroke (page_idx, list of (x, y) tuples in PDF coords) |
| `text_edit_committed` | `Signal(int, dict)` | User confirmed a change to existing text (page_idx, edit) |
| `text_inserted` | `Signal(int, dict)` | User confirmed new text (page_idx, edit) |

#### Methods

| Method | Signature | Description |
|--------|-----------|-------------|
| `load` | `(path: str, password: str = "")` | Opens PDF with PyMuPDF, lays out all pages and renders the visible ones in the background |
| `set_page` | `(idx: int)` | Sets the current page index; does not scroll |
| `set_overlays` | `(overlays: list)` | Sets ALL overlay dicts to paint (all pages) |
| `set_select_mode` | `(active: bool)` | Marks the drag as a text selection (blue rectangle) |
| `get_span_at` | `(page_idx, pdf_pt) -> dict\|None` | Returns closest text span on given page |
| `close_doc` | `()` | Fully closes document and resets canvas |
| `release_doc` | `()` | Closes PyMuPDF doc to release file lock |
| `zoom_in` / `zoom_out` / `zoom_reset` | `()` | Zoom controls (1.25× steps) |
| `page_count` | `() -> int` | Total pages |
| `scroll_to_page` | `(idx: int) -> int` | Returns Y offset for a page index |
| `page_at_y` | `(y: int) -> int` | Returns page index at Y position |
| `_page_and_local` | `(sx, sy) -> (page_idx, lx, ly)` | Converts screen coords to page-local coords |
| `_to_pdf` | `(page_idx, sx, sy)` | Converts page-local screen → PDF coordinates |
| `paintEvent` | `(_)` | Paints all page pixmaps + overlays with page Y offsets |
| `mouseReleaseEvent` | `(e)` | Emits `rect_selected(page_idx, rect)`, `point_clicked(page_idx, point)` or `stroke_finished(page_idx, points)` |
| `contextMenuEvent` | `(e)` | Right-click menu to delete note annotations |

### `app/editor/dialogs.py` — Editor Dialogs

| Dialog | Purpose | Key Attributes |
|--------|---------|---------------|
| `_PdfPasswordDialog` | Password input for encrypted PDFs | `.password()` → str |
| `_NoteDialog` | Note/comment input | `.edit` (QTextEdit) |
| `_SignatureDialog` | Create signature (3 tabs: draw/type/import) | `.result_path()` → str (PNG path) |
| `_SignatureCanvas` | Freehand drawing widget (used inside `_SignatureDialog`) | `.to_image()` → QImage, `.is_empty()`, `.clear()` |

`_TextDialog` and `_TextEditDialog` are still in the file, but the app no longer opens them: Add Text writes directly on the page.

---

## Tool System

All tools but the visual editor live in `app/tools/` and inherit from `BasePage`. A new tool follows this pattern:

```python
from app.base import BasePage
from app.i18n import t
# The PDF work, in a module that does not import PySide6
from app.pdf_ops.my_tool import process_pdf
from app.widgets import DropFileEdit


class TabMyTool(BasePage):
    def __init__(self, status_fn):
        super().__init__(
            icon="fa5s.wrench",
            title=t("tool.my_tool.name"),
            desc=t("tool.my_tool.desc"),
            action_text=t("tool.my_tool.btn"),
            status_fn=status_fn,
        )
        # Add widgets to self._form
        self._src = DropFileEdit(t("tool.my_tool.source"), document=True)
        self._out = DropFileEdit(save=True)
        self._form.addWidget(self._src)
        self._form.addWidget(self._out)
        # ... options, etc.

    def _run(self):
        # Called when action button is clicked
        src = self._src.path()
        if not src or not self._maybe_prompt_password(src):
            return
        out = self._resolve_output_file_guarded(self._out, src)
        if not out:
            return
        password = self._pdf_password

        def do_work(worker):  # runs in a worker thread: no widgets here
            # None means cancelled: return something else when it is done
            return process_pdf(src, out, password,
                               report=worker.progress.emit,
                               should_cancel=worker.is_cancelled)

        def on_done(_result):
            self._status(t("app.ready"))

        self._run_background(do_work, total=100,
                             label=t("tool.my_tool.name"), on_done=on_done)
```

`process_pdf` opens `src` itself and checks the password: when `doc.needs_pass and not doc.authenticate(password)`, the file is still locked, so raise an exception defined in the module (`WrongPasswordError` is in `app/utils.py`, which imports PySide6). It calls `report(percent, text)` with 0 to 100, returns `None` when `should_cancel()` is true, and returns something else when it is done. It saves with `atomic_pdf_write(doc, out, sources=[src], save_opts={"encryption": pymupdf.PDF_ENCRYPT_KEEP})` from `app/pdf_io.py`, which keeps the password of the source, and closes `doc` in a `finally`.

### Tool Reference

| # | Class | File | Library | Description |
|---|-------|------|---------|-------------|
| 1 | `TabDividir` | `split.py` | pypdf | Split by page ranges. Table widget for defining ranges + output names. |
| 2 | `TabJuntar` | `merge.py` | pypdf | Merge multiple PDFs. Drag-reorder list + move up/down buttons. |
| 3 | `TabRotar` | `rotate.py` | pypdf | Rotate pages of the PDF open in the active tab. Page range input + angle combo (90° to the right / 180° / 90° to the left). Rotate button, no toast. |
| 4 | `TabExtrair` | `extract.py` | pypdf | Extract page subsets. Page range input. |
| 5 | `TabReordenar` | `reorder.py` | pypdf | Drag-reorder pages. Page list with up/down/delete/reset. |
| 6 | `TabComprimir` | `compress.py` | gs/PyMuPDF/pikepdf | 3-pass compression. Level combo (Extreme/Recommended/Low). Shows before/after sizes. |
| 7 | `TabEncriptar` | `encrypt.py` | pypdf | Encrypt/decrypt. Mode toggle, owner + user password fields. |
| 8 | `TabMarcaDagua` | `watermark.py` | pypdf | Overlay watermark PDF. Layer position (below/above content). |
| 9 | `TabOCR` | `ocr.py` | pytesseract/PyMuPDF | Add text layer to scanned PDFs. Language combo listing the languages `tesseract --list-langs` reports, first selected by the UI language. Progress dialog. |
| 10 | `TabConverter` | `convert.py` | PyMuPDF/docx | Export to PNG/JPG/DOCX/TXT/PPTX/XLSX/HTML/EPUB. DPI selection for images. Output folder. |
| 11 | `TabEditar` | `editor/tab.py` | PyMuPDF | Visual editor (see [Editor System](#editor-system)). Not a BasePage subclass. |
| 12 | `TabImport` | `import_pdf.py` | PyMuPDF/PIL | Import TXT/images/Markdown/DOCX/PPTX/XLSX/HTML/EPUB → PDF. Type combo, file list. Batch support. |
| 13 | `TabInfo` | `info.py` | pypdf | Read-only metadata display: path, size, pages, author, title, dates, page size, encryption. |
| 14 | `TabPageNumbers` | `page_numbers.py` | PyMuPDF | Add page numbers. Position, format, font size, starting number, first page and pages to number. |
| 15 | `TabNUp` | `nup.py` | PyMuPDF | Several pages per sheet (2, 4, 6, 9 or 16). Paper size and orientation. |

### Adding a New Tool

1. Create `app/tools/my_tool.py` with a class inheriting `BasePage`, and `app/pdf_ops/my_tool.py` with its PDF work, as in the example above
2. Add translation keys to `app/translations.json` (all 8 languages):
   ```json
   "nav.my_tool": "My Tool",
   "tool.my_tool.name": "My Tool",
   "tool.my_tool.desc": "Description of what it does",
   "tool.my_tool.btn": "Run",
   "tool.my_tool.source": "Source PDF"
   ```
3. Import it in `app/window.py` and add it to its group in `_NAV_GROUPS`:
   ```python
   from app.tools.my_tool import TabMyTool

   ("nav.my_tool", "fa5s.wrench", TabMyTool),
   ```
4. The tool then appears in the sidebar and follows the theme. To open with the PDF of the viewer already loaded, it also needs an `auto_load(path)` method, which the window calls when the tool opens (see `TabPageNumbers.auto_load`). The window defines 15 tool shortcuts and asserts that limit, so a 16th tool needs that code changed too.

---

## Auto-Updater

### `app/updater.py`

Checks for updates via the GitHub Releases API and downloads/installs them.

#### Functions

| Function | Signature | Description |
|----------|-----------|-------------|
| `check_for_update` | `(cancel_holder: dict \| None = None) -> dict \| None` | Fetches latest release from GitHub API. Returns the release dict if the remote version is newer, else `None`; always `None` where another updater is in charge (Microsoft Store, Snap, Flatpak, AUR). |
| `_find_asset` | `(release: dict) -> dict \| None` | Finds platform-specific binary: `PDFAppsSetup.exe` (Win), `PDFApps-macOS.dmg`, `PDFApps-Linux-x86_64.tar.gz` |
| `_download` | `(url, dest, signals, expected_hash=None, cancel_holder=None)` | Downloads the file and checks its SHA256. Refuses a URL that is not HTTPS and a release with no published hash. Emits `signals.progress(0-100)`, then `signals.finished(path)`, `signals.error(msg)` or `signals.cancelled()`. |
| `_apply_update_windows` | `(downloaded_installer: str)` | Runs installer with `ShellExecuteW(None, "runas", ...)`. Raises `OSError` if return ≤ 32. |
| `_apply_update_macos_dmg` | `(dmg_path: str)` | Opens the `.dmg` for the user to drag the new `.app` to Applications, then quits. |
| `_replaces_running_binary` | `(asset_name: str) -> bool` | Whether this update swaps the executable and `os.execve()`s into it (Linux). Decided by the asset's name, never by the download's temp path. |

### `app/update_apply.py`

The Linux self-update, with no Qt import. Every message it raises is translated, for the dialog to show.

| Function | Signature | Description |
|----------|-----------|-------------|
| `install_new_binary` | `(downloaded: str, asset_name: str, expected_version: str) -> InstalledUpdate` | Blocks for seconds; runs off the GUI thread. Refuses anything but a `.tar.gz` holding one ELF named `PDFApps`, refuses outside a frozen build, runs the staged copy with `--version` and refuses it unless it reports the release tag, copies the installed binary to a backup in the temp dir, refuses while another PDFApps runs from the same binary, then swaps with one `os.replace`. Raises `UpdateError` with the installed binary untouched. |
| `restart_into` | `(update: InstalledUpdate, before_exec=None) -> None` | On the GUI thread: runs `before_exec`, then `os.execve()` with the PyInstaller variables swept and `PDFAPPS_UPDATE_BACKUP` naming the backup. If either fails, puts the backup back and raises `UpdateError` (or the `UpdateBlocked` the callback raised); `RestoreFailed` names the backup when even that failed, and marks it so no later update deletes it. |
| `discard_backup_after_update` | `(environ=None) -> None` | Called by `pdfapps.py` once the new window is shown: deletes the one backup named in `PDFAPPS_UPDATE_BACKUP` (only a backup of this binary, in the temp dir, owned by this user, without a failed-restore mark) and removes the variable. An update also sweeps backups earlier ones left behind. |
| `refuse_if_running_elsewhere` | `() -> None` | Raises `UpdateError` while another process of this user runs the same binary (read from `/proc/*/exe`, its own ancestors and descendants excluded, so a task's child running the same binary is not taken for another window). Replacing the file under it breaks that instance's next import. |

#### Classes

**`_Signals(QObject)`** — cross-thread communication:

| Signal | Type | When |
|--------|------|------|
| `progress` | `Signal(int)` | Download progress 0-100 |
| `finished` | `Signal(str)` | Download completed (path to file) |
| `error` | `Signal(str)` | Download failed (error message) |
| `cancelled` | `Signal()` | User closed the dialog during the download |

**`UpdateDialog(QDialog)`** — download and install UI:

| Method | Description |
|--------|-------------|
| `__init__(release, parent, *, confirm_discard=None, before_exec=None)` | Shows version info, install button, progress bar. The two callbacks matter only on Linux, where `execve` skips `MainWindow.closeEvent`; `UpdateController` passes `MainWindow._confirm_update_restart` and `MainWindow._prepare_update_restart`. |
| `_start_download()` | On Linux, first refuses while another instance runs the binary and asks `confirm_discard` (False: stop; `UpdateError`: shown as the reason). Then creates the QThread worker and starts the download |
| `_on_progress(pct)` | Updates progress bar |
| `_on_finished(path)` | Windows: runs the installer and quits. macOS: opens the `.dmg`. Linux: `_start_install(path)` |
| `_start_install(path)` | Runs `install_new_binary` in an `_InstallWorker` on its own QThread; the dialog cannot be closed meanwhile |
| `_on_installed(update)` | `restart_into(update, before_exec=...)`; on failure shows the message and keeps the button off after a failed restore |
| `_on_error(msg)` | Shows error in status label |

**`_InstallWorker(QObject)`**: runs `install_new_binary` off the GUI thread and emits `installed(InstalledUpdate)` or `failed(exception)`.

#### Critical Design Constraint

> The installer must **never** use `uac_admin=True` in its PyInstaller manifest. It must self-elevate via `ShellExecuteW("runas")` at startup. This ensures backward compatibility — old app versions using `subprocess.Popen` can still launch the installer without `WinError 740`.

---

## Installer & Uninstaller

Both use **tkinter** (not PySide6) so they run as lightweight standalone executables.

### `installer.py`

Cross-platform GUI installer with:

- **8-language support** — auto-detects OS language, same detection as the main app
- **Installation steps:**
  1. Copy `PDFApps.exe` and `PDFAppsUninstall.exe` to chosen folder
  2. Create desktop shortcut (optional)
  3. Create Start Menu / application menu entry (optional)
  4. Download and install Tesseract OCR (optional)
  5. Download and install Ghostscript (optional)
  6. Register the PDF file association (Windows and Linux)

- **Platform-specific behavior:**
  - **Windows:** Registry keys (`HKCU\Software\PDFApps`, ProgID `PDFApps.Document`), shortcuts via shell
  - **macOS:** `.app` bundle creation, Homebrew integration
  - **Linux:** `.desktop` file, `update-desktop-database`

- **Self-elevation:** Calls `ShellExecuteW("runas")` at startup if not already admin (Windows only). The spec has `uac_admin=False`.

### `uninstaller.py`

- Confirmation dialog → removes installation folder, shortcuts, registry entries
- 8-language support with same OS detection

### PyInstaller Specs

**`installer.spec`** — bundles `PDFApps.exe` + `PDFAppsUninstall.exe` + `icon.ico` as data files. Excludes PySide6/pypdf/qtawesome/PIL (not needed). **`uac_admin=False`**.

**`uninstaller.spec`** — bundles `icon.ico`. Excludes PySide6/pypdf/qtawesome/PIL.

---

## Build & Release

### Build Order

```bash
# 1. Build main app
python -m PyInstaller --clean --noconfirm pdfapps.spec

# 2. Build uninstaller (must exist before installer)
python -m PyInstaller --clean --noconfirm uninstaller.spec

# 3. Build installer (bundles PDFApps.exe + PDFAppsUninstall.exe from dist/)
python -m PyInstaller --clean --noconfirm installer.spec
```

> **Important:** Always use `venv/Scripts/python.exe -m PyInstaller`, not the `pyinstaller` command directly — it may silently use the wrong Python.

### PyInstaller Data Files

The main app spec (`pdfapps.spec`) must explicitly include:

| Data | Why |
|------|-----|
| `qtawesome/fonts` | Font Awesome icons fail at runtime without bundled fonts |
| `icon.ico` | Window icon |
| `pdfapps.svg` | Sidebar brand logo |
| `app/translations.json` | i18n strings |

The spec also leaves out what PyMuPDF 2.x brings and the app does not use: three packages (`numpy`, `onnxruntime` and `networkx`, through `excludes`) and the data files of PyMuPDF's `pymupdf/layout` folder, the models of its page layout analysis. Any of them that got in would only make the executable larger. `tests/test_frozen_excludes.py` fails if `app/` or `pdfapps.py` starts to use one.

### Version Bumping

Before any release, the version changes in 13 files. The script in the "Bump version everywhere" step of `.github/workflows/release.yml` changes them all. Run the script on a branch and open a pull request; the workflow itself commits, tags and pushes without one. After the merge, a `vX.Y.Z` tag on `main` starts the build below.

### CI/CD (`.github/workflows/build.yml`)

Triggered on `v*` tag push. Builds on three platforms (matrix strategy):

| Platform | Builds | Release Asset |
|----------|--------|--------------|
| `windows-latest` | `PDFApps.exe` + `PDFAppsSetup.exe` + `PDFAppsUninstall.exe` + `PDFApps-<version>.msix` | `PDFAppsSetup.exe` |
| `ubuntu-22.04` | `PDFApps` → `PDFApps-Linux-x86_64.tar.gz` | `PDFApps-Linux-x86_64.tar.gz` |
| `macos-latest` | `PDFApps.app` → `PDFApps-macOS.dmg` | `PDFApps-macOS.dmg` |

Only these three are release assets, the names `app/updater.py` downloads. The `.msix` is for the Microsoft Store only: it is not published on the release, and the workflow keeps it as the `PDFApps-MSIX-Store` artifact of the run, to download and upload in Partner Center.

---

## Key Data Flows

### PDF Loading (Viewer)

```
User opens PDF (file dialog / drag & drop / CLI argument)
  │
  ▼
MainWindow._load_and_track(path)
  ├── If current tab has a document → _add_viewer_tab(path) (new tab)
  └── PdfViewerPanel.load(path)
        ├── Open the file with PyMuPDF
        ├── If encrypted → ask for the password (_PdfPasswordDialog)
        ├── Update header (filename, page count)
        └── _SelectCanvas.load(doc)
              ├── Create _PageEntry slots (one per page)
              ├── Calculate page layouts at current zoom
              └── _schedule_visible()
                    ├── Determine viewport + buffer range
                    └── Queue _PageJob for each unrendered page
                          ├── (in thread) PyMuPDF renders page → QImage
                          ├── (in thread) Extract word list for search
                          └── Emit page_ready signal
                                └── Canvas converts to QPixmap, stores it, calls update()
```

### Tool Execution

```
User selects tool from sidebar
  │
  ▼
MainWindow._on_nav_clicked(item)
  ├── stack.setCurrentIndex(row)     # show tool UI
  ├── stack.setVisible(True)          # show tool stack
  ├── _tab_container.setVisible(...)  # only the editor hides the viewer
  └── _try_auto_load(row)            # load current PDF if tool supports it
        │
        ▼
User fills form → clicks action button
  │
  ▼
BasePage._run() (overridden by tool)
  ├── Validate inputs
  ├── Process PDF (pypdf / PyMuPDF / pytesseract / etc.)
  ├── Show progress dialog if needed
  ├── Save output file
  └── Update status bar
```

### Theme Switch

```
User clicks theme button (☀ / 🌙)
  │
  ▼
MainWindow._toggle_theme()
  ├── self._dark_mode = not self._dark_mode
  ├── _apply_theme()
  │     ├── Set QSS globally: STYLE or STYLE_LIGHT
  │     ├── Update QPalette via _make_palette(dark)
  │     ├── Recreate sidebar toggle button icons
  │     ├── Update all sidebar nav icons with new color
  │     ├── Update all workspace bar button icons
  │     ├── Call update_theme(dark) on every PdfViewerPanel
  │     └── Call update_theme(dark) on the tools that have it, the file fields and the open presentation
  └── Save the preference to the config file
```

### Compression Pipeline

```
TabComprimir._run()
  │
  ▼
_compress_pdf(src, dst, level, progress_fn)
  ├── Pass A: Ghostscript (if installed)
  │     └── Re-render entire PDF with image downsampling
  │         DPI and quality depend on level
  │
  ├── Pass B: PyMuPDF
  │     ├── Subset fonts in a child process (app/_font_subset.py);
  │     │   if it crashes, hangs or writes junk: carry on without it
  │     ├── Rewrite images with reduced quality
  │     └── Save with deflate compression
  │
  ├── Pass C: pikepdf (if installed)
  │     └── Structural optimization + object stream compression
  │
  └── Compare all results → keep smallest → copy to dst
      Return (before_size, after_size)
```

### Update Flow (Windows)

```
App startup
  │
  ▼
UpdateController.check_async()
  └── QThread → check_for_update()
        ├── GET https://api.github.com/repos/.../releases/latest
        ├── Compare tag_name vs APP_VERSION
        └── If newer → emit the worker's done signal
              │
              ▼
        _notify_update() → show the update button and ask to install
              │
              ▼
User says yes or clicks the update button → show_update_dialog() → UpdateDialog
  ├── _start_download() → QThread → _download()
  │     ├── Downloads PDFAppsSetup.exe to temp dir
  │     └── Progress bar updates via signals
  │
  └── _on_finished(path)
        ├── _apply_update_windows(path)
        │     └── ShellExecuteW(None, "runas", path) → UAC prompt
        │           └── Installer runs with admin privileges
        ├── Show "restart" message
        └── QApplication.quit()
```

---

## Conventions & Guidelines

### Code Style

- **Commits:** English, conventional commits format (`feat:`, `fix:`, `chore:`, `refactor:`)
- **Language:** Code and comments in English; user-facing strings via `t()` i18n system
- **Imports:** Standard library → PySide6/Qt → third-party → app modules

### Icons & DPI

- Always use `QPushButton` + `setIcon()` + `setIconSize()` — Qt handles DPI scaling automatically
- **Never** use `QLabel` + pixmap with hardcoded `setDevicePixelRatio()`
- Every `qta.icon()` with a color must have a corresponding update in `_apply_theme()` for theme switching
- Store buttons as `self._` instance attributes if they need icon updates later

### Theme Awareness

- Use color constants from `app.constants` — never hardcode hex in `setStyleSheet()`
- After adding any icon button, verify it updates in `_apply_theme()` / `update_theme()`
- **Dialogs:** Use `_theme_colors(parent)` from `editor/dialogs.py` to get `(pri, sec, bg, border)` based on the parent's `_dark_mode`. Never use `TEXT_PRI` / `TEXT_SEC` directly in dialog `setStyleSheet()` — those are always dark.
- **Canvas:** Both viewer and editor canvas use `_bg_color` updated via `set_dark_mode(dark)` — never hardcode `BG_INNER` in `paintEvent()`
- Test every UI change in both dark and light mode

### Security

When writing code that handles files, user input, or external processes, follow these rules:

**File operations:**
- Always sanitize user-provided filenames with `os.path.basename()` before joining to an output directory — prevents path traversal (`../../etc/evil`)
- Never use `tar.extractall()` or `zip.extractall()` without validating member paths — prevents ZIP slip attacks
- Reject archive members that contain `..`, start with `/`, or are symlinks/hardlinks

**Subprocess calls:**
- Never use `shell=True` with user-controlled input
- Use list form (`["cmd", "arg"]`), not string form (`"cmd arg"`)
- Escape parameters when constructing PowerShell or shell commands (use single quotes with `''` escaping)
- Don't forward `sys.argv` to elevated processes — pass empty string or validated args only

**Installer:**
- The installer spec must have `uac_admin=False` — it self-elevates via `ShellExecuteW("runas")`
- This ensures backward compatibility with old updaters using `subprocess.Popen`

**Dependencies:**
- Run `pip-audit` before releases to check for known CVEs
- Keep minimum versions in `requirements.txt` updated when vulnerabilities are patched
- The `Security - Python dependencies` workflow (`.github/workflows/security-deps.yml`) checks this in CI, but only on the events listed below, and a red run does not block a merge; see [CI security check](#ci-security-check)

### CI security check

The `security-deps` workflow runs `pip-audit` against `requirements.txt` and against its floors (every line pinned to its `>=` bound by `scripts/requirements_floors.py`) on every PR that touches those files. It also runs weekly (Monday 06:00 UTC) as a safety net so newly-published CVEs are caught even when the pins have not changed.

| Trigger | When |
|---|---|
| `pull_request` | The PR, to any base branch, modifies `requirements.txt`, `scripts/requirements_floors.py`, or the workflow itself |
| `push` to `main` | The push modifies `requirements.txt` or `scripts/requirements_floors.py` (a change to the workflow alone does not trigger it) |
| `schedule` | Weekly, Monday 06:00 UTC |
| `workflow_dispatch` | Manual: `gh workflow run security-deps.yml` |

**What it does:**
- Posts (or updates) a single comment on the PR with the `pip-audit` findings for `requirements.txt` and its floors, plus an informational outdated-packages table
- Runs `pip-audit --strict` as a final gate: the job fails if any known vulnerability is reported, or if pip-audit cannot complete after three attempts. The job (`pip-audit + outdated check`) is not a required check on `main`, so a failure shows as red and does not block a merge

The PR comment is posted via the `gh` CLI (no third-party action), so there is no external supply-chain dependency in the security workflow itself.

### Before a Release

- [ ] Version bumped by the script (13 files)
- [ ] All translation keys present in all 8 languages
- [ ] Tested in both dark and light mode
- [ ] Tested tool execution with real PDFs
- [ ] Tested failure paths (invalid input, missing files, cancelled operations)
- [ ] Tested backward compatibility (old updater versions can launch the new installer)
- [ ] Run `pip-audit` — zero known vulnerabilities
- [ ] Run the app from source: `python pdfapps.py`

---

## License

PDFApps is licensed under the [MIT License](LICENSE). By contributing, you agree that your contributions will be licensed under the same license.
