"""PDFApps – MainWindow: application main window."""

import contextlib
import os
import time
from dataclasses import dataclass

from PySide6.QtCore import (
    QEvent, QItemSelectionModel, Qt, QSize, QThreadPool, QTimer,
)
from PySide6.QtGui import QIcon
from shiboken6 import isValid
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QListWidget, QListWidgetItem,
    QStackedWidget, QSplitter, QStatusBar, QFrame,
    QApplication, QLineEdit, QMenu, QTabBar,
    QMessageBox,
)
from PySide6.QtGui import QColor
import qtawesome as qta

from app import _browser
from app._subprocess_env import is_bootloader_var
from app.constants import ACCENT, TEXT_PRI, TEXT_SEC, _LQ, DESKTOP, BORDER
from app.constants import TOOL_PANEL_MIN_WIDTH
from app.i18n import t, set_language, get_language, add_recent_file
from app.pdf_io import is_inside, remove_pipeline_result, resolves_to_any
from app.pipeline_leftovers import PipelineLeftovers
from app.styles import STYLE, STYLE_LIGHT
from app.utils import ask_save_path, resource_path, show_error, _make_palette
from app.widgets import DropFileEdit
from app.single_instance import SingleInstanceServer
from app.update_controller import UpdateController
from app.viewer.panel import PdfViewerPanel
from app.tools.split import TabDividir
from app.tools.merge import TabJuntar
from app.tools.rotate import TabRotar
from app.tools.extract import TabExtrair
from app.tools.reorder import TabReordenar
from app.tools.compress import TabComprimir
from app.tools.encrypt import TabEncriptar
from app.tools.watermark import TabMarcaDagua
from app.tools.ocr import TabOCR
from app.tools.convert import TabConverter
from app.editor.tab import TabEditar
from app.tools.info import TabInfo
from app.tools.import_pdf import TabImport
from app.tools.page_numbers import TabPageNumbers
from app.tools.nup import TabNUp


# Stamp of a result whose file is gone (MainWindow._work_at_risk). Not None:
# None is a result whose stat failed otherwise, which may still be there.
_RESULT_GONE = "gone"

# How long closing the window waits for page renders that have a pipeline
# result open, in all (MainWindow._close_pipeline_files). Not measured. The
# thumbnails' workers have a limit of their own.
_CLOSE_JOIN_MS = 3000


@dataclass(frozen=True)
class DocumentRef:
    """The active tab's document, as ``MainWindow._active_document`` reads
    it: the tab's viewer, the file it shows (the original or the working
    copy), the original and the viewer's password (the spelling that
    opened it). No page count: the viewer's is MuPDF's, and a tool counts
    the pages of the reader it writes from (see ``TabRotar._run``)."""
    viewer: object
    path: str
    original: str
    password: str

# Grouped sidebar tools — order here = stack index order.
_NAV_GROUPS = [
    ("nav.group.organize", [
        ("nav.split",         "fa5s.cut",                TabDividir),
        ("nav.merge",         "fa5s.object-group",       TabJuntar),
        ("nav.reorder",       "fa5s.sort",               TabReordenar),
        ("nav.extract",       "fa5s.file-export",        TabExtrair),
    ]),
    ("nav.group.transform", [
        ("nav.rotate",        "fa5s.sync-alt",           TabRotar),
        ("nav.compress",      "fa5s.compress-arrows-alt",TabComprimir),
        ("nav.page_numbers",  "fa5s.list-ol",            TabPageNumbers),
        ("nav.nup",           "fa5s.th",                 TabNUp),
    ]),
    ("nav.group.security", [
        ("nav.encrypt",       "fa5s.lock",               TabEncriptar),
        ("nav.watermark",     "fa5s.stamp",              TabMarcaDagua),
    ]),
    ("nav.group.convert", [
        ("nav.ocr",           "fa5s.eye",                TabOCR),
        ("nav.convert",       "fa5s.exchange-alt",       TabConverter),
        ("nav.import",        "fa5s.file-import",        TabImport),
    ]),
    ("nav.group.annotate", [
        ("nav.edit",          "fa5s.edit",               TabEditar),
    ]),
    ("nav.group.inspect", [
        ("nav.info",          "fa5s.info-circle",        TabInfo),
    ]),
]

# Flat list for stack building — order must match grouped order above.
_NAV_KEYS = [(key, icon, cls) for _, tools in _NAV_GROUPS for key, icon, cls in tools]

def _build_nav_items():
    return [(t(key), icon, cls) for key, icon, cls in _NAV_KEYS]

NAV_ITEMS = _build_nav_items()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(t("app.name"))
        _ico_path = resource_path("icon.ico")
        if os.path.exists(_ico_path):
            self.setWindowIcon(QIcon(_ico_path))
        else:
            _svg = resource_path("pdfapps.svg")
            if os.path.exists(_svg):
                self.setWindowIcon(QIcon(_svg))
        self.resize(1220, 700)
        self.showMaximized()
        self.setMinimumSize(860, 540)

        self._sb = QStatusBar(); self.setStatusBar(self._sb)
        self._sb.showMessage(t("app.ready"))
        self.setAcceptDrops(True)

        central = QWidget()
        root_v = QVBoxLayout(central)
        root_v.setContentsMargins(0, 0, 0, 0)
        root_v.setSpacing(0)

        self._workspace_bar = QWidget(); self._workspace_bar.setObjectName("workspace_bar")
        wb_h = QHBoxLayout(self._workspace_bar)
        wb_h.setContentsMargins(16, 10, 16, 10)
        wb_h.setSpacing(8)

        def _a11y(btn, tip):
            """Set both tooltip and accessible name on a button."""
            btn.setToolTip(tip)
            btn.setAccessibleName(tip)

        self._sidebar_toggle_btn = QPushButton()
        self._ico_bars = qta.icon("fa5s.bars", color=TEXT_PRI)
        self._ico_times = qta.icon("fa5s.times", color=TEXT_PRI)
        self._sidebar_toggle_btn.setIcon(self._ico_bars)
        self._sidebar_toggle_btn.setObjectName("viewer_nav_btn")
        self._sidebar_toggle_btn.setFixedSize(28, 28)
        _a11y(self._sidebar_toggle_btn, t("sidebar.collapse_expand"))
        self._sidebar_toggle_btn.clicked.connect(self._toggle_sidebar)
        wb_h.addWidget(self._sidebar_toggle_btn)

        self._breadcrumb = QLabel(t("workspace.title"))
        self._breadcrumb.setObjectName("workspace_title")
        wb_h.addWidget(self._breadcrumb, 1)

        self._open_pdf_btn = QPushButton()
        self._open_pdf_btn.setIcon(qta.icon("fa5s.folder-open", color=TEXT_PRI))
        self._open_pdf_btn.setObjectName("viewer_nav_btn")
        self._open_pdf_btn.setFixedSize(28, 28)
        _a11y(self._open_pdf_btn, t("btn.open_pdf"))
        self._open_pdf_btn.clicked.connect(self._open_pdf)
        wb_h.addWidget(self._open_pdf_btn)

        # The app's one Save, the same as Ctrl+S. Never turned off: with
        # nothing to save, a click says so in the status bar.
        self._save_btn = QPushButton()
        self._save_btn.setIcon(qta.icon("fa5s.save", color=TEXT_PRI))
        self._save_btn.setObjectName("viewer_nav_btn")
        self._save_btn.setFixedSize(28, 28)
        _a11y(self._save_btn, t("btn.save") + " (Ctrl+S)")
        # A method with no parameter: clicked(bool) would hand its checked
        # flag to _try_save_pipeline as the viewer, and nothing would save.
        self._save_btn.clicked.connect(self._save_current_tool)
        wb_h.addWidget(self._save_btn)

        # Recent button removed — recents shown in viewer placeholder

        self._toc_top_btn = QPushButton()
        self._toc_top_btn.setIcon(qta.icon("fa5s.bookmark", color=TEXT_PRI))
        self._toc_top_btn.setObjectName("viewer_nav_btn")
        self._toc_top_btn.setFixedSize(28, 28)
        _a11y(self._toc_top_btn, t("viewer.toc"))
        self._toc_top_btn.setVisible(False)
        self._toc_top_btn.clicked.connect(lambda: self._viewer._toggle_toc())
        wb_h.addWidget(self._toc_top_btn)

        self._night_top_btn = QPushButton()
        self._night_top_btn.setIcon(qta.icon("fa5s.moon", color=TEXT_PRI))
        self._night_top_btn.setObjectName("viewer_nav_btn")
        self._night_top_btn.setFixedSize(28, 28)
        _a11y(self._night_top_btn, t("viewer.night_mode"))
        self._night_top_btn.setCheckable(True)
        self._night_top_btn.clicked.connect(self._toggle_night_mode_top)
        wb_h.addWidget(self._night_top_btn)

        self._print_top_btn = QPushButton()
        self._print_top_btn.setIcon(qta.icon("fa5s.print", color=TEXT_PRI))
        self._print_top_btn.setObjectName("viewer_nav_btn")
        self._print_top_btn.setFixedSize(28, 28)
        _a11y(self._print_top_btn, t("viewer.print"))
        self._print_top_btn.clicked.connect(lambda: self._viewer._print_pdf())
        wb_h.addWidget(self._print_top_btn)

        self._present_btn = QPushButton()
        self._present_btn.setIcon(qta.icon("fa5s.tv", color=TEXT_PRI))
        self._present_btn.setObjectName("viewer_nav_btn")
        self._present_btn.setFixedSize(28, 28)
        _a11y(self._present_btn, t("viewer.presentation") + " (F5)")
        self._present_btn.clicked.connect(self._start_presentation)
        wb_h.addWidget(self._present_btn)

        self._search_top_btn = QPushButton()
        self._search_top_btn.setIcon(qta.icon("fa5s.search", color=TEXT_PRI))
        self._search_top_btn.setObjectName("viewer_nav_btn")
        self._search_top_btn.setFixedSize(28, 28)
        _a11y(self._search_top_btn, t("search.placeholder") + " (Ctrl+F)")
        self._search_top_btn.clicked.connect(lambda: self._viewer._toggle_search())
        wb_h.addWidget(self._search_top_btn)

        # zoom widget
        self._zoom_widget = QWidget()
        zw_h = QHBoxLayout(self._zoom_widget); zw_h.setContentsMargins(0,0,0,0); zw_h.setSpacing(4)
        _zm = QPushButton(); _zm.setIcon(qta.icon("fa5s.search-minus", color=TEXT_PRI))
        _zm.setFixedSize(28, 28); _zm.setObjectName("viewer_nav_btn"); _a11y(_zm, t("zoom.out"))
        self._lbl_zoom = QLabel("100%"); self._lbl_zoom.setMinimumWidth(42); self._lbl_zoom.setAlignment(Qt.AlignmentFlag.AlignCenter)
        _zp = QPushButton(); _zp.setIcon(qta.icon("fa5s.search-plus", color=TEXT_PRI))
        _zp.setFixedSize(28, 28); _zp.setObjectName("viewer_nav_btn"); _a11y(_zp, t("zoom.in"))
        _z0 = QPushButton(t("zoom.reset")); _z0.setObjectName("viewer_nav_btn"); _z0.setFixedHeight(28)
        _a11y(_z0, t("zoom.reset_tip"))
        zw_h.addWidget(_zm); zw_h.addWidget(self._lbl_zoom); zw_h.addWidget(_zp); zw_h.addWidget(_z0)
        self._zoom_widget.setVisible(False)
        self._zm_btn = _zm; self._zp_btn = _zp; self._z0_btn = _z0
        wb_h.addWidget(self._zoom_widget)

        # page navigation widget
        self._page_nav_widget = QWidget()
        pn_h = QHBoxLayout(self._page_nav_widget); pn_h.setContentsMargins(0,0,0,0); pn_h.setSpacing(4)
        _prev_pg = QPushButton(); _prev_pg.setIcon(qta.icon("fa5s.chevron-left", color=TEXT_PRI))
        _prev_pg.setFixedSize(28, 28); _prev_pg.setObjectName("viewer_nav_btn"); _a11y(_prev_pg, t("nav.prev_page"))
        self._page_input = QLineEdit("1"); self._page_input.setFixedWidth(40); self._page_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._page_input.setObjectName("page_input")
        self._page_total_lbl = QLabel(t("nav.page_total")); self._page_total_lbl.setMinimumWidth(30)
        _next_pg = QPushButton(); _next_pg.setIcon(qta.icon("fa5s.chevron-right", color=TEXT_PRI))
        _next_pg.setFixedSize(28, 28); _next_pg.setObjectName("viewer_nav_btn"); _a11y(_next_pg, t("nav.next_page"))
        pn_h.addWidget(_prev_pg); pn_h.addWidget(self._page_input)
        pn_h.addWidget(self._page_total_lbl); pn_h.addWidget(_next_pg)
        self._page_nav_widget.setVisible(False)
        self._prev_pg_btn = _prev_pg; self._next_pg_btn = _next_pg
        _prev_pg.clicked.connect(self._goto_prev_page)
        _next_pg.clicked.connect(self._goto_next_page)
        self._page_input.returnPressed.connect(self._goto_input_page)
        wb_h.addWidget(self._page_nav_widget)

        # (tool badge removed — breadcrumb replaces it)

        # Undo/redo buttons for editor (hidden by default)
        self._undo_top_btn = QPushButton()
        self._undo_top_btn.setIcon(qta.icon("fa5s.undo", color=TEXT_PRI))
        self._undo_top_btn.setObjectName("viewer_nav_btn")
        self._undo_top_btn.setFixedSize(28, 28)
        _a11y(self._undo_top_btn, t("btn.undo") if "btn.undo" != t("btn.undo") else "Undo (Ctrl+Z)")
        self._undo_top_btn.setVisible(False)
        wb_h.addWidget(self._undo_top_btn)
        self._redo_top_btn = QPushButton()
        self._redo_top_btn.setIcon(qta.icon("fa5s.redo", color=TEXT_PRI))
        self._redo_top_btn.setObjectName("viewer_nav_btn")
        self._redo_top_btn.setFixedSize(28, 28)
        _a11y(self._redo_top_btn, t("btn.redo") if "btn.redo" != t("btn.redo") else "Redo (Ctrl+Y)")
        self._redo_top_btn.setVisible(False)
        wb_h.addWidget(self._redo_top_btn)

        self._help_btn = QPushButton("?")
        self._help_btn.setObjectName("theme_btn")
        _a11y(self._help_btn, t("help.tip"))
        self._help_btn.setFixedSize(28, 28)
        self._help_btn.clicked.connect(lambda: _browser.open("https://pdf-apps.com/docs#first-steps"))
        wb_h.addWidget(self._help_btn)

        _lang_labels = {"en": "EN", "pt": "PT", "es": "ES", "fr": "FR", "de": "DE", "zh": "ZH", "it": "IT", "nl": "NL"}
        self._lang_btn = QPushButton(_lang_labels.get(get_language(), "EN"))
        self._lang_btn.setObjectName("theme_btn")
        _a11y(self._lang_btn, t("lang.selector"))
        self._lang_btn.setFixedSize(28, 28)
        self._lang_btn.clicked.connect(self._show_language_menu)
        wb_h.addWidget(self._lang_btn)

        self._theme_btn = QPushButton("☀")
        self._theme_btn.setObjectName("theme_btn")
        _a11y(self._theme_btn, t("theme.toggle"))
        self._theme_btn.setFixedSize(28, 28)
        self._theme_btn.clicked.connect(self._toggle_theme)
        wb_h.addWidget(self._theme_btn)

        # Update button — hidden by default, shown when update is available
        self._update_btn = QPushButton()
        self._update_btn.setIcon(qta.icon("fa5s.arrow-circle-up", color=ACCENT))
        self._update_btn.setObjectName("viewer_nav_btn")
        self._update_btn.setFixedSize(28, 28)
        _a11y(self._update_btn, t("update.check"))
        self._update_btn.setVisible(False)
        self._update_btn.setStyleSheet(
            f"QPushButton {{ border: 1.5px solid {ACCENT}; border-radius: 6px; }}"
            f"QPushButton:hover {{ background: rgba(20,184,166,0.15); }}"
        )
        # Auto-update subsystem lives in a dedicated controller. The window
        # keeps the toolbar button (part of this layout) and hands it over
        # so the controller can reveal it and drive its click.
        self._update_controller = UpdateController(self, self._update_btn)
        self._update_btn.clicked.connect(self._update_controller.show_update_dialog)
        wb_h.addWidget(self._update_btn)
        # R11-M7: defer the update check 2s past __init__ so the main
        # window can finish painting + showMaximized before any network
        # I/O races the UI. Previously fired before the window was even
        # visible, occasionally stalling first paint on slow networks.
        QTimer.singleShot(
            2000,
            lambda: self._update_controller.check_async() if isValid(self) else None,
        )

        root_v.addWidget(self._workspace_bar)

        body = QWidget(); body.setObjectName("workspace_shell")
        main_h = QHBoxLayout(body)
        main_h.setContentsMargins(10, 10, 10, 0)
        main_h.setSpacing(0)

        # ── Sidebar ──────────────────────────────────────────────────────────
        self._sidebar = QWidget(); self._sidebar.setObjectName("sidebar")
        self._sidebar.setFixedWidth(228)
        sb_lay  = QVBoxLayout(self._sidebar)
        sb_lay.setContentsMargins(0, 0, 0, 0)
        sb_lay.setSpacing(0)

        brand = QWidget(); brand.setObjectName("brand_area")
        bh = QHBoxLayout(brand); bh.setContentsMargins(12, 10, 10, 10); bh.setSpacing(8)
        ico_lbl = QLabel()
        from PySide6.QtGui import QPixmap as _QPixmap
        from PySide6.QtSvg import QSvgRenderer
        from PySide6.QtGui import QPainter, QImage
        _svg_path = resource_path("pdfapps.svg")
        _h = 36  # target height
        # Honor actual display DPR rather than assuming HiDPI (PR-J #4 pattern).
        dpr = self.devicePixelRatioF() if hasattr(self, 'devicePixelRatioF') else 1.0
        if dpr <= 0:
            dpr = 1.0
        if os.path.exists(_svg_path):
            renderer = QSvgRenderer(_svg_path)
            vb = renderer.viewBox()
            ratio = vb.width() / vb.height() if vb.height() else 1.0
            _w = int(_h * ratio)
            img = QImage(int(_w * dpr), int(_h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
            img.fill(0)
            p = QPainter(img)
            renderer.render(p)
            p.end()
            _app_pix = _QPixmap.fromImage(img)
            _app_pix.setDevicePixelRatio(dpr)
        else:
            _w = _h
            _ico_path = resource_path("icon.ico")
            _app_pix = _QPixmap(_ico_path).scaled(
                int(_w * dpr), int(_h * dpr), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            _app_pix.setDevicePixelRatio(dpr)
        ico_lbl.setPixmap(_app_pix)
        ico_lbl.setObjectName("app_icon")
        ico_lbl.setFixedSize(_w, _h)
        ico_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bh.addWidget(ico_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        brand_text = QVBoxLayout(); brand_text.setContentsMargins(0, 0, 0, 0); brand_text.setSpacing(1)
        self._brand_title = QLabel(t("app.name")); self._brand_title.setObjectName("app_title")
        self._brand_sub = QLabel(t("app.subtitle")); self._brand_sub.setObjectName("app_sub")
        brand_text.addWidget(self._brand_title); brand_text.addWidget(self._brand_sub)
        bh.addLayout(brand_text, 1)
        sb_lay.addWidget(brand)

        sep = QFrame(); sep.setObjectName("nav_sep"); sep.setFixedHeight(1)
        sb_lay.addWidget(sep)

        self._nav_search = QLineEdit()
        self._nav_search.setPlaceholderText("🔍 " + t("nav.search"))
        self._nav_search.setClearButtonEnabled(True)
        self._nav_search.setObjectName("nav_search")
        self._nav_search.textChanged.connect(self._filter_nav)
        sb_lay.addWidget(self._nav_search)

        self.nav = QListWidget(); self.nav.setObjectName("nav_list")
        self.nav.setSpacing(0)
        self.nav.setIconSize(QSize(18, 18))

        tool_idx = 0
        for group_key, tools in _NAV_GROUPS:
            # Separator line between groups (skip before first group)
            if tool_idx > 0:
                sep_item = QListWidgetItem()
                sep_item.setFlags(Qt.ItemFlag.NoItemFlags)
                sep_item.setData(Qt.ItemDataRole.UserRole, -1)
                sep_item.setSizeHint(QSize(0, 24))
                self.nav.addItem(sep_item)
                sep_line = QFrame()
                sep_line.setFixedHeight(1)
                sep_line.setStyleSheet(f"background:{BORDER}; margin: 0 8px 0 4px;")
                self.nav.setItemWidget(sep_item, sep_line)
            # Section header (non-selectable)
            hdr = QListWidgetItem(t(group_key).upper())
            hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            hdr.setData(Qt.ItemDataRole.UserRole, -1)
            hdr.setForeground(QColor(TEXT_SEC))
            from PySide6.QtGui import QFont as _QF
            f = _QF(); f.setPointSize(9); f.setBold(True); f.setLetterSpacing(_QF.SpacingType.AbsoluteSpacing, 1.5)
            hdr.setFont(f)
            hdr.setSizeHint(QSize(0, 26))
            self.nav.addItem(hdr)
            for key, icon_name, _ in tools:
                item = QListWidgetItem(qta.icon(icon_name, color=TEXT_SEC), t(key))
                item.setData(Qt.ItemDataRole.UserRole, tool_idx)
                # Tooltip with tool description
                desc_key = key.replace("nav.", "tool.") + ".desc"
                tip = t(desc_key)
                if tip != desc_key:
                    item.setToolTip(tip)
                self.nav.addItem(item)
                tool_idx += 1
        sb_lay.addWidget(self.nav, 1)

        self._footer_w = QWidget(); self._footer_w.setObjectName("sidebar")
        footer_h = QHBoxLayout(self._footer_w)
        footer_h.setContentsMargins(14, 8, 14, 10); footer_h.setSpacing(0)
        from app.constants import APP_VERSION
        footer_lbl = QLabel(f"v{APP_VERSION}  ·  {t('app.credits')}"); footer_lbl.setObjectName("sidebar_footer")
        footer_h.addWidget(footer_lbl, 1)
        sb_lay.addWidget(self._footer_w)
        self._sidebar_collapsed = False
        # Load saved theme preference
        self._dark_mode = True
        try:
            from app.i18n import _CONFIG_PATH
            import json
            with open(_CONFIG_PATH, "r", encoding="utf-8") as _cf:
                self._dark_mode = json.load(_cf).get("dark_mode", True)
        except Exception:
            pass
        self._qapp: QApplication = QApplication.instance()  # type: ignore[assignment]

        # ── Tool stack (hidden by default) ─────────────────────────
        self.stack = QStackedWidget(); self.stack.setObjectName("content_area")
        for _, __, cls in NAV_ITEMS:
            self.stack.addWidget(cls(self._set_status))
        self.stack.setVisible(False)

        # ── Tabbed viewer ──────────────────────────────────────────────
        self._tab_container = QWidget()
        tc_lay = QVBoxLayout(self._tab_container)
        tc_lay.setContentsMargins(0, 0, 0, 0)
        tc_lay.setSpacing(0)

        tab_row = QHBoxLayout(); tab_row.setContentsMargins(0, 0, 0, 0); tab_row.setSpacing(0)
        self._tab_bar = QTabBar()
        self._tab_bar.setTabsClosable(True)
        # Fixed order until tab reordering is supported (redesign step
        # I10): a tab's index is also its index in self._viewers and
        # self._viewer_stack, which code across this class relies on (for
        # example _on_tab_changed and _close_tab), and nothing handles
        # tabMoved, so a dragged tab would show and close another tab's
        # document.
        self._tab_bar.setMovable(False)
        self._tab_bar.setExpanding(False)
        self._tab_bar.setObjectName("viewer_tabs")
        self._current_tool = -1
        self._tab_bar.currentChanged.connect(self._on_tab_changed)
        self._tab_bar.tabCloseRequested.connect(self._close_tab)
        self._tab_bar.setVisible(False)
        tab_row.addWidget(self._tab_bar, 1)
        tc_lay.addLayout(tab_row)

        self._viewer_stack = QStackedWidget()
        self._viewers: list[PdfViewerPanel] = []
        # Create first empty viewer
        self._add_viewer_tab()
        tc_lay.addWidget(self._viewer_stack, 1)

        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setHandleWidth(1)
        self._splitter.setChildrenCollapsible(False)
        self._splitter.addWidget(self._tab_container)
        self._splitter.addWidget(self.stack)
        self._splitter.setCollapsible(0, False)
        self._splitter.setCollapsible(1, True)

        main_h.addWidget(self._sidebar)
        main_h.addWidget(self._splitter, 1)
        root_v.addWidget(body, 1)
        self.setCentralWidget(central)

        # Restore saved layout
        try:
            from app.i18n import _CONFIG_PATH
            import json
            with open(_CONFIG_PATH, "r", encoding="utf-8") as _cf:
                _saved = json.load(_cf)
            sizes = _saved.get("splitter_sizes")
            if (isinstance(sizes, list)
                    and len(sizes) == self._splitter.count()
                    and all(isinstance(s, int) and s >= 0 for s in sizes)
                    and sum(sizes) > 0):
                self._splitter.setSizes(sizes)
            # Restore sidebar mode: full (default) | icons | hidden.
            # _toggle_sidebar cycles full -> icons -> hidden -> full.
            mode = _saved.get("sidebar_mode")
            if mode == "icons":
                self._toggle_sidebar()
            elif mode == "hidden":
                self._toggle_sidebar()
                self._toggle_sidebar()
        except Exception:
            pass

        self._current_tool = -1
        self.nav.itemClicked.connect(self._on_nav_clicked)
        # A click moves the sidebar's current row on the press, before
        # itemClicked: the row it was on and the list's scroll are kept
        # here (eventFilter), as (row, scroll), for a tool that may not
        # open to put them back.
        self._nav_before_click = None
        self._nav_viewport = self.nav.viewport()
        self._nav_viewport.installEventFilter(self)
        # Only a tool's document field loads the viewer (see DropFileEdit).
        # Connected after the pages are built, so the tool's own slot runs
        # first: Qt calls a signal's slots in the order they were connected.
        for i in range(self.stack.count()):
            for dfe in self.stack.widget(i).findChildren(DropFileEdit):
                if dfe.is_document():
                    dfe.path_changed.connect(self._load_document_field)

        # Pipeline: connect tool signals to reload viewer with result
        from app.base import BasePage
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            if isinstance(w, BasePage):
                w.pipeline_done.connect(self._on_pipeline_done)
            # Only Rotate reads the document from the window, at each click,
            # and hands its result back with the tab that asked.
            bind = getattr(w, "bind_document_source", None)
            if callable(bind):
                bind(self._active_document)
            rotation_done = getattr(w, "rotation_done", None)
            if rotation_done is not None:
                rotation_done.connect(self._on_rotation_done)
        # Per-viewer pipeline state: {viewer_id: {original_path, temp_path,
        # tools}}; "tools" is optional (see _pipeline_entry).
        self._pipeline_state: dict[int, dict] = {}
        # Pages' temp folders that could not be deleted when their time came.
        self._leftovers = PipelineLeftovers(
            self._pipeline_files_in_use, self._has_running_task, self)
        self._editor.document_changed.connect(self._leftovers.sweep)
        # Set by _confirm_update_restart: the work the user agreed to lose.
        self._update_agreed_loss = None

        # Keyboard shortcuts
        from PySide6.QtGui import QShortcut, QKeySequence
        QShortcut(QKeySequence("F5"), self, self._start_presentation)
        QShortcut(QKeySequence("F11"), self, self._toggle_fullscreen)
        QShortcut(QKeySequence("Ctrl+O"), self, self._open_pdf)
        QShortcut(QKeySequence("Ctrl+P"), self, lambda: self._viewer._print_pdf())
        # R11-M9: scope shortcuts that could otherwise be triggered while
        # editing a QTextEdit / QLineEdit. PgUp/PgDown previously paged
        # the viewer behind any open editor; Ctrl+S/Ctrl+W could fire
        # mid-typing in a tool input. WidgetWithChildrenShortcut routes
        # the key through the focused widget first.
        sc_close = QShortcut(QKeySequence("Ctrl+W"), self, self._close_current_tab)
        sc_save  = QShortcut(QKeySequence("Ctrl+S"), self, self._save_current_tool)
        sc_pgup  = QShortcut(QKeySequence("PgUp"), self, self._goto_prev_page)
        sc_pgdn  = QShortcut(QKeySequence("PgDown"), self, self._goto_next_page)
        for sc in (sc_close, sc_save, sc_pgup, sc_pgdn):
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        # Quick tool shortcuts: Ctrl+1..9 for tools 1-9,
        # Ctrl+Shift+1..6 for tools 10-15. Tools beyond idx=14 have no
        # dedicated shortcut — guard against silent overflow.
        assert len(NAV_ITEMS) <= 15, (
            f"Only 15 tool shortcuts are defined (Ctrl+1..9, "
            f"Ctrl+Shift+1..6) but NAV_ITEMS has {len(NAV_ITEMS)}.")
        for idx in range(len(NAV_ITEMS)):
            if idx < 9:
                QShortcut(QKeySequence(f"Ctrl+{idx+1}"), self,
                          lambda i=idx: self._activate_tool(i))
            else:
                QShortcut(QKeySequence(f"Ctrl+Shift+{idx-8}"), self,
                          lambda i=idx: self._activate_tool(i))
        self._fullscreen = False

        # Apply saved theme (if light mode was saved)
        if not self._dark_mode:
            self._apply_theme()

        # Single-instance IPC: when the user double-clicks another PDF
        # in Explorer/Finder while PDFApps is running, that second
        # process forwards the paths here via QLocalSocket instead of
        # spawning a redundant second window. See app/single_instance.py
        # for the wire format. Construction is no-op-safe if the
        # socket fails to bind, so the running instance keeps working.
        self._instance_server = SingleInstanceServer(self)
        self._instance_server.new_paths.connect(self._on_second_instance)

    # ── Viewer property (always returns the active tab's viewer) ──────
    @property
    def _viewer(self) -> PdfViewerPanel:
        idx = self._viewer_stack.currentIndex()
        if 0 <= idx < len(self._viewers):
            return self._viewers[idx]
        return self._viewers[0]

    def _load_document_field(self, path: str) -> None:
        """A tool's document field changed: show it in the current tab.

        ``self._viewer`` and its ``load`` (which ``_add_viewer_tab``
        replaces per tab) are read at the call, not at connect time."""
        self._viewer.load(path)

    def _add_viewer_tab(self, path: str = "") -> PdfViewerPanel:
        v = PdfViewerPanel()
        self._viewers.append(v)
        self._viewer_stack.addWidget(v)
        idx = self._tab_bar.addTab(t("viewer.title"))
        self._tab_bar.setCurrentIndex(idx)
        self._update_tab_visibility()
        # Wire up scroll → page nav
        v._canvas_scroll.verticalScrollBar().valueChanged.connect(
            lambda _: self._update_page_nav())
        # Wrap load to update tab title + recent files + page nav
        original_load = v.load
        def _make_wrapped(viewer, orig, tab_idx_ref):
            def _wrapped(*args, track=True, **kwargs):
                # `track` is consumed here (not forwarded to the real load):
                # pipeline results are TEMPORARY files and must not pollute
                # the recent-files list. User-opened documents keep the
                # default track=True so they still register as recents.
                orig(*args, **kwargs)
                if args:
                    if track:
                        add_recent_file(args[0])
                    name = os.path.basename(args[0])
                    # Find this viewer's current tab index
                    for i in range(len(self._viewers)):
                        if self._viewers[i] is viewer:
                            self._tab_bar.setTabText(i, name)
                            self._tab_bar.setTabToolTip(i, args[0])
                            break
                from PySide6.QtCore import QTimer
                QTimer.singleShot(100, self._update_page_nav)
                self._update_tab_visibility()
                if self._current_tool == -1:
                    self._setup_zoom_bar(True, canvas=viewer._canvas)
                self._refresh_tool_document_state()
            return _wrapped
        v.load = _make_wrapped(v, original_load, idx)
        if path:
            v.load(path)
        return v

    def _update_tab_visibility(self):
        has_doc = any(v.current_path() for v in self._viewers)
        self._tab_bar.setVisible(has_doc)

    def _on_tab_changed(self, idx: int):
        if idx < 0 or idx >= len(self._viewers):
            return
        self._viewer_stack.setCurrentIndex(idx)
        self._update_page_nav()
        if self._current_tool == -1:
            self._setup_zoom_bar(True, canvas=self._viewer._canvas)
        self._refresh_viewer_top_buttons()
        self._refresh_tool_document_state()

    def _close_tab(self, idx: int):
        viewer = self._viewers[idx] if idx < len(self._viewers) else self._viewers[0]
        if self._viewer_has_unsaved(viewer):
            # R11-M11: default to Cancel — Discard is destructive and
            # an accidental Enter should not throw away pipeline work.
            ans = QMessageBox.question(
                self, t("msg.warning"), t("pipeline.unsaved_prompt"),
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if ans == QMessageBox.StandardButton.Cancel:
                return
            if ans == QMessageBox.StandardButton.Save:
                self._try_save_pipeline(viewer)
                return  # save_pipeline reloads, don't close
        # Before the cleanup, which deletes the file this tab still shows.
        # The editor may be on it too, and stays there with edits not applied.
        viewer.release_document()
        if self._viewer_has_unsaved(viewer):
            self._editor.release_working_copy(
                self._pipeline_state[id(viewer)]["temp_path"])
        self._cleanup_pipeline(id(viewer))
        if self._tab_bar.count() <= 1:
            # Last tab — close document and reset to placeholder
            viewer = self._viewers[0]
            viewer._canvas.close_doc()
            # The panel survives as an empty placeholder, so nothing
            # will ever deliver closeEvent to it; without this the
            # password of the document just closed stays cached for the
            # rest of the session, reachable by the next document loaded
            # into the same tab.
            self._wipe_password_holder(viewer)
            viewer._pymupdf_doc = None
            viewer._current_path = ""
            viewer._viewer_splitter.setVisible(False)
            viewer._toc_tree.clear()
            viewer._toc_tree.setVisible(False)
            viewer._toc_btn.setVisible(False)
            viewer._sel_status.setVisible(False)
            viewer._placeholder.setVisible(True)
            viewer._hdr.setVisible(False)
            viewer._name_lbl.setText(t("viewer.title"))
            self._tab_bar.setTabText(0, t("viewer.title"))
            self._tab_bar.setTabToolTip(0, "")
            self._update_tab_visibility()
            self._update_page_nav()
            self._setup_zoom_bar(False)
            self._page_nav_widget.setVisible(False)
            self._refresh_viewer_top_buttons()
            # No document now, Rotate open or not: its button goes off, and
            # the panel stays open (the user closes it).
            self._refresh_tool_document_state()
            return
        viewer = self._viewers.pop(idx)
        # The stack before the bar, as in _add_viewer_tab. removeTab emits
        # currentChanged at once when the closed tab is the current one or
        # left of it, and _on_tab_changed moves the stack to the bar's new
        # index; with the closed panel still in the stack, removeWidget
        # then shifted that index once more. Closing a tab two or more
        # places left of the current one left the stack, and with it
        # self._viewer (Ctrl+S, the tools), on the tab left of the one
        # highlighted.
        self._viewer_stack.removeWidget(viewer)
        self._tab_bar.removeTab(idx)
        viewer._canvas.close_doc()
        # PdfViewerPanel.closeEvent would wipe this, but deleteLater()
        # destroys the widget without ever delivering closeEvent, and the
        # panel has already left self._viewers so _wipe_all_pdf_passwords
        # can no longer reach it either. Wipe here, before both.
        self._wipe_password_holder(viewer)
        viewer.deleteLater()
        self._update_tab_visibility()
        self._update_page_nav()
        # No _refresh_tool_document_state here, unlike the last-tab branch:
        # when the closed tab was the current one or left of it, removeTab
        # above already ran _on_tab_changed, which refreshes the open tool
        # with the stack in step; closing a tab right of the current one
        # leaves the active document as it was.

    def _open_tool_by_name(self, tool_name: str):
        for i, (name, _, _) in enumerate(NAV_ITEMS):
            if name == tool_name:
                if not self._may_open_tool(i):
                    return
                # Find the nav row with matching tool index
                for r in range(self.nav.count()):
                    if self.nav.item(r).data(Qt.ItemDataRole.UserRole) == i:
                        self.nav.setCurrentRow(r)
                        break
                self._current_tool = i
                self.stack.setCurrentIndex(i)
                self.stack.setVisible(True)
                self._tab_container.setVisible(False)
                self._breadcrumb.setText(f"{t('workspace.title')}  ›  {name}")
                self._try_auto_load(i)
                return

    def _try_auto_load(self, index: int):
        widget = self.stack.widget(index)
        path = self._viewer.current_path()
        if path:
            # Propagate the viewer's PDF password so compact-mode tools
            # don't re-prompt the user for the same encrypted file.
            viewer_pwd = getattr(self._viewer, "_pdf_password", "")
            if hasattr(widget, "_pdf_password"):
                widget._pdf_password = viewer_pwd
            fn = getattr(widget, "auto_load", None)
            if callable(fn):
                fn(path)
        # Toggle "compact mode" for tools that support it: when a viewer PDF
        # is loaded, hide the source/output pickers so the user can act with
        # a single button.
        compact_fn = getattr(widget, "set_compact_mode", None)
        if callable(compact_fn):
            compact_fn(bool(path), path or "")
        self._refresh_tool_document_state()

    def _edit_tool_idx(self) -> int:
        return next(i for i, (_, __, cls) in enumerate(NAV_ITEMS) if cls is TabEditar)

    @property
    def _editor(self) -> TabEditar:
        return self.stack.widget(self._edit_tool_idx())

    def _setup_zoom_bar(self, active: bool, canvas=None):
        self._zoom_widget.setVisible(active)
        # Disconnect previous connections safely
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for btn in (self._zm_btn, self._zp_btn, self._z0_btn):
                try:
                    btn.clicked.disconnect()
                except (RuntimeError, TypeError):
                    pass
        if canvas is None:
            canvas = getattr(self.stack.widget(self._edit_tool_idx()), '_canvas', None)
        if canvas is None:
            return
        if active:
            self._zm_btn.clicked.connect(canvas.zoom_out)
            self._zp_btn.clicked.connect(canvas.zoom_in)
            self._z0_btn.clicked.connect(canvas.zoom_reset)
            canvas.zoom_changed.connect(lambda pct: self._lbl_zoom.setText(f"{pct}%"))
            self._lbl_zoom.setText(f"{round(canvas._zoom_factor * 100)}%")

    def _activate_tool(self, tool_idx: int):
        """Activate a tool by its stack index (for keyboard shortcuts)."""
        for r in range(self.nav.count()):
            it = self.nav.item(r)
            if it.data(Qt.ItemDataRole.UserRole) == tool_idx:
                # Asked before the current row moves: setCurrentRow scrolls
                # the list to the row, and a refusal after it would leave
                # the list scrolled there.
                if tool_idx != self._current_tool and not self._may_open_tool(tool_idx):
                    return
                self.nav.setCurrentRow(r)
                self._on_nav_clicked(it)
                return

    def eventFilter(self, watched, event):
        # A double click whose first press was on another row (or none)
        # is turned by the view into a press, which moves the current row
        # as any press does, and its release is a click.
        if (watched is self._nav_viewport
                and event.type() in (QEvent.Type.MouseButtonPress,
                                     QEvent.Type.MouseButtonDblClick)):
            self._nav_before_click = (self.nav.currentRow(),
                                      self.nav.verticalScrollBar().value())
        return super().eventFilter(watched, event)

    def _filter_nav(self, text: str):
        """Show/hide nav items based on search text."""
        q = text.lower().strip()
        visible_groups = set()
        for r in range(self.nav.count()):
            it = self.nav.item(r)
            tool_idx = it.data(Qt.ItemDataRole.UserRole)
            if tool_idx is not None and tool_idx >= 0:
                match = not q or q in it.text().lower()
                it.setHidden(not match)
                if match:
                    visible_groups.add(r)
        # Show/hide group headers: visible if any child below is visible
        for r in range(self.nav.count()):
            it = self.nav.item(r)
            if it.data(Qt.ItemDataRole.UserRole) == -1:
                # Header — show if any tool below (until next header) is visible
                has_visible = False
                for r2 in range(r + 1, self.nav.count()):
                    it2 = self.nav.item(r2)
                    if it2.data(Qt.ItemDataRole.UserRole) == -1:
                        break
                    if not it2.isHidden():
                        has_visible = True; break
                it.setHidden(not has_visible)

    def _active_document(self):
        """The active tab's document as a ``DocumentRef``, or None when the
        tab shows none. Read anew at each call: the tab, its document and
        its working copy all change under an open tool. A path alone is
        not a document: a load that fails after closing the previous one
        leaves the old path with no document."""
        viewer = self._viewer
        path = viewer.current_path()
        doc = getattr(viewer, "_pymupdf_doc", None)
        if not path or doc is None:
            return None
        ps = self._pipeline_state.get(id(viewer))
        original = (ps.get("original_path") if ps and ps.get("temp_path")
                    else "") or path
        return DocumentRef(viewer=viewer, path=path, original=original,
                           password=getattr(viewer, "_pdf_password", "") or "")

    def _may_open_tool(self, row: int) -> bool:
        """Whether the tool at ``row`` may open now. A page that works only
        on the open document (``requires_document``) does not open without
        one in the active tab, and says why."""
        page = self.stack.widget(row)
        if getattr(page, "requires_document", False) and self._active_document() is None:
            QMessageBox.warning(self, t("msg.warning"), t("msg.open_pdf_first"))
            return False
        return True

    def _restore_nav_selection(self, row_before: int,
                               scroll_before: int | None = None) -> None:
        """Put the sidebar back as it was before a click moved it to a tool
        that did not open: the open tool's row current and selected, or,
        with no tool open, nothing selected and the current row back on
        ``row_before``; the list's scroll back on ``scroll_before``, when
        given."""
        # setCurrentRow scrolls to the row it is given, which may be out of
        # view; the press of the click it undoes did not scroll the list,
        # so neither does this.
        auto_scroll = self.nav.hasAutoScroll()
        self.nav.setAutoScroll(False)
        try:
            if self._current_tool >= 0:
                for r in range(self.nav.count()):
                    if (self.nav.item(r).data(Qt.ItemDataRole.UserRole)
                            == self._current_tool):
                        self.nav.setCurrentRow(r)
                        return
            self.nav.clearSelection()
            self.nav.setCurrentRow(row_before,
                                   QItemSelectionModel.SelectionFlag.NoUpdate)
        finally:
            self.nav.setAutoScroll(auto_scroll)
            # The press also started the view's delayed auto scroll, which
            # fires a little after the double-click interval. The warning
            # box runs its own event loop: left open that long, it has let
            # that scroll bring a pressed row only partly in view fully in.
            if scroll_before is not None:
                self.nav.verticalScrollBar().setValue(scroll_before)

    def _on_nav_clicked(self, item):
        # The row and scroll the press (eventFilter) found; a call with no
        # press before it has moved nothing (_activate_tool asks
        # _may_open_tool before it moves the row).
        before = self._nav_before_click
        self._nav_before_click = None
        row_before, scroll_before = before or (self.nav.currentRow(), None)
        row = item.data(Qt.ItemDataRole.UserRole)
        if row is None or row < 0:
            self.nav.clearSelection()
            return  # clicked a section header
        # Before any change of state: a tool that may not open leaves the
        # window as it was. Closing the open tool is always allowed.
        if row != self._current_tool and not self._may_open_tool(row):
            self._restore_nav_selection(row_before, scroll_before)
            return
        edit_idx = self._edit_tool_idx()
        if row == self._current_tool:
            self.nav.clearSelection()
            self._current_tool = -1
            self.stack.setVisible(False)
            self._tab_container.setVisible(True)
            self._breadcrumb.setText(t("workspace.title"))
            self._setup_zoom_bar(True, canvas=self._viewer._canvas)
            self._undo_top_btn.setVisible(False)
            self._redo_top_btn.setVisible(False)
        else:
            self._setup_zoom_bar(False)
            self._current_tool = row
            self.stack.setCurrentIndex(row)
            self.stack.setVisible(True)
            # Editor takes the whole area (it has its own canvas);
            # other tools open as a fixed-width side panel with the viewer
            # still visible.
            if row == edit_idx:
                self.stack.setMinimumWidth(0)
                self.stack.setMaximumWidth(16777215)
                self._tab_container.setVisible(False)
                self._setup_zoom_bar(True)
                # Show undo/redo in workspace bar. Disconnect the previous
                # handler first (if any) so switching in/out of the editor
                # doesn't accumulate connections and multi-fire on click.
                edit_w = self.stack.widget(edit_idx)
                self._undo_top_btn.setVisible(True)
                self._redo_top_btn.setVisible(True)
                prev = getattr(self, "_undo_redo_handlers", None)
                if prev is not None:
                    try: self._undo_top_btn.clicked.disconnect(prev[0])
                    except (RuntimeError, TypeError): pass
                    try: self._redo_top_btn.clicked.disconnect(prev[1])
                    except (RuntimeError, TypeError): pass
                self._undo_top_btn.clicked.connect(edit_w._undo)
                self._redo_top_btn.clicked.connect(edit_w._redo)
                self._undo_redo_handlers = (edit_w._undo, edit_w._redo)
            else:
                self.stack.setMinimumWidth(TOOL_PANEL_MIN_WIDTH)
                self.stack.setMaximumWidth(600)
                self._tab_container.setVisible(True)
                self._undo_top_btn.setVisible(False)
                self._redo_top_btn.setVisible(False)
                # Ensure the splitter allocates space for the tool panel
                total = self._splitter.width()
                tool_w = max(380, min(450, total // 3))
                self._splitter.setSizes([total - tool_w, tool_w])
            self._breadcrumb.setText(f"{t('workspace.title')}  ›  {NAV_ITEMS[row][0]}")
            self._try_auto_load(row)

    def _open_pdf(self):
        from PySide6.QtWidgets import QFileDialog
        paths, _ = QFileDialog.getOpenFileNames(
            self, t("btn.open_pdf"), DESKTOP, t("file_filter.pdf"))
        for path in paths:
            self._load_and_track(path)

    def _load_and_track(self, path: str):
        """Load PDF — opens in new tab if current tab already has a document."""
        if self._viewer.current_path():
            self._add_viewer_tab(path)
        else:
            self._viewer.load(path)
        add_recent_file(path)
        # R10 #5: rebuild the recents list across every open viewer
        # so the next return-to-placeholder shows the up-to-date list.
        for v in self._viewers:
            refresh = getattr(v, "_refresh_recents", None)
            if callable(refresh):
                with contextlib.suppress(Exception):
                    refresh()
        self._refresh_viewer_top_buttons()

    def _on_second_instance(self, paths: list):
        """Handle PDFs forwarded from a second invocation.

        Each path is loaded as a new tab (mirroring drag-and-drop
        semantics) and the main window is brought to the foreground so
        the user sees the result immediately instead of wondering why
        the click "did nothing". ``raise_`` + ``activateWindow`` is the
        cross-platform incantation; ``showNormal`` is the only one of
        the three that un-minimises on every supported OS.
        """
        import logging as _logging
        _wlog = _logging.getLogger(__name__)
        for path in paths:
            if isinstance(path, str) and os.path.isfile(path) \
                    and path.lower().endswith(".pdf"):
                try:
                    self._load_and_track(path)
                except Exception as exc:
                    _wlog.warning(
                        "second instance: failed to load %s: %s",
                        path, exc,
                    )
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def _clear_recent(self):
        # Route through _update_config so the read-modify-write cycle is
        # serialized with other config writes (theme toggle, recent
        # files) — otherwise a concurrent writer can race and resurrect
        # the cleared list.
        from app.i18n import _update_config
        try:
            _update_config(lambda cfg: cfg.__setitem__("recent_files", []))
        except Exception:
            pass
        # R11 M5: mirror the _load_and_track refresh pattern so every
        # open viewer's recents list updates immediately. Without this
        # the user clears recents but the placeholder pane still shows
        # the old entries until the next reload.
        for v in self._viewers:
            refresh = getattr(v, "_refresh_recents", None)
            if callable(refresh):
                with contextlib.suppress(Exception):
                    refresh()

    def _set_status(self, msg: str):
        self._sb.showMessage(msg)

    # ── Page navigation (workspace bar) ───────────────────────────────────

    def _update_page_nav(self):
        """Update the page nav widget from the viewer's scroll position."""
        canvas = self._viewer._canvas
        entries = canvas._entries
        if not entries:
            self._page_nav_widget.setVisible(False)
            return
        self._page_nav_widget.setVisible(True)
        sb_val = self._viewer._canvas_scroll.verticalScrollBar().value()
        idx = canvas.page_at_y(sb_val)
        total = len(entries)
        self._page_input.setText(str(idx + 1))
        self._page_total_lbl.setText(f"/ {total}")
        self._prev_pg_btn.setEnabled(idx > 0)
        self._next_pg_btn.setEnabled(idx < total - 1)

    def _goto_prev_page(self):
        canvas = self._viewer._canvas
        if not canvas._entries:
            return
        sb = self._viewer._canvas_scroll.verticalScrollBar()
        idx = canvas.page_at_y(sb.value())
        if idx > 0:
            sb.setValue(canvas.scroll_to_page(idx - 1))

    def _goto_next_page(self):
        canvas = self._viewer._canvas
        if not canvas._entries:
            return
        sb = self._viewer._canvas_scroll.verticalScrollBar()
        idx = canvas.page_at_y(sb.value())
        if idx < len(canvas._entries) - 1:
            sb.setValue(canvas.scroll_to_page(idx + 1))

    def _goto_input_page(self):
        """Navigate to the page number typed by the user."""
        canvas = self._viewer._canvas
        if not canvas._entries:
            return
        try:
            page_num = int(self._page_input.text())
        except ValueError:
            return
        page_num = max(1, min(page_num, len(canvas._entries)))
        self._page_input.setText(str(page_num))
        sb = self._viewer._canvas_scroll.verticalScrollBar()
        sb.setValue(canvas.scroll_to_page(page_num - 1))

    def _show_language_menu(self):
        _langs = [("en", "English"), ("pt", "Português"), ("es", "Español"), ("fr", "Français"), ("de", "Deutsch"), ("zh", "中文"), ("it", "Italiano"), ("nl", "Nederlands")]
        menu = QMenu(self)
        current = get_language()
        for code, name in _langs:
            action = menu.addAction(f"  {'● ' if code == current else '  '}{name}")
            action.triggered.connect(lambda checked, c=code, n=name: self._set_language(c, n))
        menu.exec(self._lang_btn.mapToGlobal(self._lang_btn.rect().bottomLeft()))

    def _set_language(self, code: str, name: str):
        if code == get_language():
            return
        # Prompt before persisting. Tooltips, menus and many labels are
        # cached at widget construction, so a full restart is required to
        # apply the new language consistently. If the user declines, keep
        # everything as it was instead of leaving a mixed state.
        ans = QMessageBox.question(
            self, t("lang.selector"), t("lang.restart", lang=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        if ans != QMessageBox.StandardButton.Yes:
            return
        set_language(code)
        _labels = {"en": "EN", "pt": "PT", "es": "ES", "fr": "FR", "de": "DE", "zh": "ZH", "it": "IT", "nl": "NL"}
        self._lang_btn.setText(_labels.get(code, "EN"))
        self._restart_app()

    def _restart_app(self):
        """Restart the application as a fully detached process.
        Frozen PyInstaller builds relaunch the exe directly; source runs
        relaunch the original .py via the current Python interpreter."""
        # This path leaves through QApplication.exit(0), which unwinds
        # the event loop directly: Qt never delivers closeEvent here, so
        # neither the worker drain nor the sweep that run there cover the
        # language-change restart. Do both explicitly, in the same order
        # closeEvent uses, rather than letting the outgoing process
        # linger with every cached password still in its heap.
        self._wait_for_workers_on_all_pages()
        # Runs AFTER the worker wait above so no background thread is
        # still reading a password while we wipe it.
        self._wipe_all_pdf_passwords()
        import sys
        from PySide6.QtCore import QProcess, QProcessEnvironment
        pdf_args = [a for a in sys.argv[1:] if a.lower().endswith(".pdf")]
        if getattr(sys, "frozen", False):
            program = sys.executable
            args = pdf_args
            cwd = os.path.dirname(sys.executable) or os.getcwd()
        else:
            script = os.path.abspath(sys.argv[0])
            program = sys.executable
            args = [script] + pdf_args
            cwd = os.path.dirname(script) or os.getcwd()
        # PyInstaller --onefile uses several env vars to coordinate the
        # two-phase bootloader handoff: _PYI_APPLICATION_HOME_DIR (the
        # extracted temp path), _PYI_PARENT_PROCESS_LEVEL (phase marker)
        # and _PYI_ARCHIVE_FILE, plus the legacy _MEIPASS2. The parent
        # deletes its temp folder on exit, so the child must perform its
        # own extraction instead of reusing ours. We must clear ALL of
        # these — leaving any one set makes the child's bootloader think
        # it's a child-phase launch and either reuse the about-to-be-
        # deleted folder or, if some vars are missing, abort with
        # "_PYI_APPLICATION_HOME_DIR environment variable is not defined!".
        proc = QProcess()
        proc.setProgram(program)
        proc.setArguments(args)
        proc.setWorkingDirectory(cwd)
        env = QProcessEnvironment.systemEnvironment()
        for _k in list(env.keys()):
            if is_bootloader_var(_k):
                env.remove(_k)
        proc.setProcessEnvironment(env)
        proc.startDetached()
        QApplication.instance().exit(0)

    # ── Drag & drop PDF on window ──────────────────────────────────────────
    def dragEnterEvent(self, e):
        if not e.mimeData().hasUrls():
            return
        for url in e.mimeData().urls():
            # R10 #12: accept folders + .pdf files. Drop iterates the
            # folder for PDFs at dropEvent time so we can't validate
            # contents here, but a folder drop should not be silently
            # ignored either.
            local = url.toLocalFile()
            if not local:
                continue
            if (local.lower().endswith(".pdf")
                    or os.path.isdir(local)):
                e.acceptProposedAction()
                return

    def dropEvent(self, e):
        # R10 #12: accept folders (open every .pdf inside) and warn
        # the user when a web URL is dropped instead of silently
        # ignoring it.
        for url in e.mimeData().urls():
            path = url.toLocalFile()
            if not path:
                # Non-file URL (http/https/ftp...). Surface a friendly
                # one-shot warning rather than swallowing the drop.
                scheme = url.scheme().lower() if url.isValid() else ""
                if scheme in ("http", "https", "ftp"):
                    QMessageBox.warning(
                        self, t("msg.warning"),
                        t("viewer.drop_url_not_supported"))
                    return
                continue
            if os.path.isdir(path):
                # Case-insensitive walk avoids double-loading on Windows /
                # macOS HFS+ where glob("*.pdf") and glob("*.PDF") return
                # the same files. Single os.listdir pass + extension filter
                # works correctly on both case-sensitive and -insensitive FSes.
                try:
                    entries = os.listdir(path)
                except OSError:
                    entries = []
                pdfs = sorted(
                    os.path.join(path, f) for f in entries
                    if f.lower().endswith(".pdf")
                    and os.path.isfile(os.path.join(path, f))
                )
                # R10 review nit: dropping a folder used to silently open
                # every PDF inside it. A folder with 200 PDFs would
                # flood the tab bar and lock the UI for several seconds
                # with no escape. Confirm above a reasonable threshold
                # before we start spawning tabs.
                if len(pdfs) > 20:
                    reply = QMessageBox.question(
                        self, t("msg.confirm"),
                        t("viewer.drop_many_pdfs_confirm", count=len(pdfs)),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    if reply != QMessageBox.StandardButton.Yes:
                        continue
                for pdf in pdfs:
                    self._load_and_track(pdf)
                continue
            if path.lower().endswith(".pdf"):
                self._load_and_track(path)


    def _toggle_night_mode_top(self):
        active = self._night_top_btn.isChecked()
        self._viewer._canvas.set_night_mode(active)

    def _refresh_viewer_top_buttons(self):
        """Show/hide TOC button and sync night btn for the active viewer."""
        try:
            v = self._viewer
            self._toc_top_btn.setVisible(v._toc_tree.topLevelItemCount() > 0)
            self._night_top_btn.setChecked(v._canvas._night_mode)
        except Exception:
            self._toc_top_btn.setVisible(False)
            self._night_top_btn.setChecked(False)

    # ── Keyboard shortcut helpers ────────────────────────────────────────
    def _close_current_tab(self):
        idx = self._tab_bar.currentIndex()
        if idx >= 0:
            self._close_tab(idx)

    def _save_current_tool(self):
        """The one Save: the top bar's button and Ctrl+S. It never runs a
        tool. In order:

        1. the active tab has a result not saved yet: the Save dialog,
           for that tab (``_try_save_pipeline``);
        2. the editor is open: its "Apply and save", always through the
           Save dialog (``TabEditar.apply_and_save_as``). Before the next
           check: the editor can hold a PDF of its own with none in the tab;
        3. the active tab has no document: the status bar says to open one;
        4. otherwise the status bar says there is nothing to save.

        A box would interrupt a click on a button that is always on, so 3
        and 4 use the status bar, as the editor does for its own two."""
        if self._viewer_has_unsaved():
            self._try_save_pipeline()
        elif self._current_tool == self._edit_tool_idx():
            self.stack.widget(self._current_tool).apply_and_save_as()
        elif self._active_document() is None:
            self._sb.showMessage(t("msg.open_pdf_first"))
        else:
            self._sb.showMessage(t("pipeline.nothing_to_save"))

    # ── Pipeline ─────────────────────────────────────────────────────────
    def _pipeline_entry(self, viewer, tool: str) -> dict:
        """``viewer``'s pipeline state, made on its first result, with
        ``tool`` added to the tools that made the chain: "rotate" for
        Rotate, "other" for the rest. A state written by hand may lack
        ``tools``: read it with ``.get("tools", set())``."""
        ps = self._pipeline_state.get(id(viewer))
        if ps is None:
            ps = {"original_path": viewer.current_path(), "temp_path": None}
            self._pipeline_state[id(viewer)] = ps
        ps.setdefault("tools", set()).add(tool)
        return ps

    def _show_pipeline_result(self, viewer, path: str, message: str) -> None:
        """Show a pipeline result in ``viewer``'s tab, marked unsaved. The
        tab is the viewer's own, found with ``indexOf``: not the current
        one, which may be another by the time the result arrives."""
        ps = self._pipeline_state[id(viewer)]
        replaced = ps.get("temp_path")
        ps["temp_path"] = path
        # Told now, not when the editor opens the result: it can keep it
        # open after the tab, and this state with it, is gone.
        self._editor.note_result_original(path, ps["original_path"])
        editor_left = False
        if replaced and self._editor._doc_path:
            # No tab shows it from here on, and the last save deletes it.
            self._editor.release_working_copy(replaced)
            editor_left = not self._editor._doc_path
        # Reload the viewer with the pipeline result. track=False keeps the
        # temporary pipeline file out of the recent-files list (it would
        # otherwise show up until the lexists filter self-heals it).
        viewer.load(path, track=False)
        if editor_left and self._current_tool == self._edit_tool_idx():
            # On screen: on to what the tab shows, as when it was opened.
            self._try_auto_load(self._current_tool)
        # Mark tab as dirty
        idx = self._viewer_stack.indexOf(viewer)
        orig_name = os.path.basename(ps["original_path"])
        self._tab_bar.setTabText(idx, f"● {orig_name}")
        self._sb.showMessage(message)

    def _on_rotation_done(self, result) -> None:
        """Rotate made a new working copy for ``result.viewer``'s tab. A
        tab closed since the click gets nothing, and the copy is deleted
        now, not left for the next cleanup or the window's close: made from
        an encrypted PDF it is a decrypted copy."""
        viewer = result.viewer
        if not any(v is viewer for v in self._viewers) or not isValid(viewer):
            self._discard_rotation_result(result.path)
            return
        self._pipeline_entry(viewer, "rotate")
        # Not pipeline.applied: with no toast, the status bar is all Rotate
        # shows, and its own message says the pages turned.
        self._show_pipeline_result(viewer, result.path,
                                   t("tool.rotate.status.applied"))

    def _discard_rotation_result(self, path: str) -> None:
        """Delete a result no tab will show, with the folder its click made
        (``remove_pipeline_result``): only inside the tool pages' pipeline
        temp folders, and never a folder a tab still shows a file from."""
        from app.base import BasePage
        pages = (self.stack.widget(i) for i in range(self.stack.count()))
        dirs = [p._pipeline_tmp_dir for p in pages if isinstance(p, BasePage)]
        keep = [v.current_path() for v in self._viewers if isValid(v)]
        for ps in self._pipeline_state.values():
            keep += [ps.get("temp_path"), ps.get("original_path")]
        if not remove_pipeline_result(path, dirs, keep):
            import logging as _logging
            _logging.getLogger("pdfapps").info(
                "Rotate result for a closed tab left in place: %s", path)

    def _on_pipeline_done(self, temp_path: str):
        """A tool finished in pipeline mode — reload result in viewer."""
        viewer = self._viewer
        self._pipeline_entry(viewer, "other")
        self._show_pipeline_result(viewer, temp_path, t("pipeline.applied"))
        # Re-auto-load the current tool so it picks up the new file
        if self._current_tool >= 0:
            w = self.stack.widget(self._current_tool)
            fn = getattr(w, "auto_load", None)
            if callable(fn):
                # Reset drop_in/drop_out so auto_load can set the new path
                # and the next run generates a fresh temp output
                for attr in ("drop_in", "drop_out"):
                    drop = getattr(w, attr, None)
                    if drop:
                        drop.clear()
                fn(temp_path)

    def _save_pipeline(self, viewer=None) -> bool:
        """Save a tab's pipeline result to a user-chosen file: ``viewer``'s,
        or the current tab's. True once saved, False when there was nothing
        to save or the Save dialog gave no path to write (Cancel, or an
        answer it refused). The OSError of a failed write propagates, with
        the destination as it was: nothing writes onto it in place.

        The answer may be the original: the result is still that document,
        and the Save dialog has just asked before replacing it."""
        import shutil
        import tempfile
        if viewer is None:
            viewer = self._viewer
        vid = id(viewer)
        ps = self._pipeline_state.get(vid)
        if not ps or not ps.get("temp_path"):
            return False
        orig = ps["original_path"]
        base, ext = os.path.splitext(os.path.basename(orig))
        suggested = os.path.join(os.path.dirname(orig), base + "_edited" + ext)
        path = ask_save_path(self, t("btn.choose"), suggested,
                             t("file_filter.pdf"), (orig,))
        if not path:
            return False
        # R11-M6: warn if the destination is reached through a symlink,
        # for an audit trail. os.replace does not follow a link at the
        # destination: it replaces the link itself with the saved file and
        # leaves the link's target as it was. A linked folder in the path
        # is followed, as by any open.
        try:
            if os.path.lexists(path) and os.path.realpath(path) != os.path.abspath(path):
                import logging as _logging
                _logging.getLogger("pdfapps").warning(
                    "Pipeline save destination is a symlink: %s -> %s",
                    path, os.path.realpath(path))
        except Exception:
            pass
        # R11-M5: copy to a sibling temp file, then os.replace it into
        # place. No copy straight onto the destination as a last resort,
        # neither when the folder refuses the temp file nor when the
        # replace is refused (on Windows, a file another program holds open
        # with write sharing but no delete sharing): shutil.copy2 opens the
        # destination truncating it and only then copies, so a crash, a
        # full disk or a drive pulled out mid-copy leaves it cut short.
        # The OSError propagates instead, and the tab keeps the result to
        # try again or save elsewhere.
        dst_dir = os.path.dirname(path) or "."
        fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=dst_dir)
        os.close(fd)
        try:
            shutil.copyfile(ps["temp_path"], tmp)
            os.replace(tmp, path)
        except Exception:
            with contextlib.suppress(Exception):
                os.unlink(tmp)
            raise
        # Load the saved file in the viewer (replaces temp)
        viewer.load(path)
        idx = self._viewer_stack.indexOf(viewer)
        self._tab_bar.setTabText(idx, os.path.basename(path))
        self._tab_bar.setTabToolTip(idx, path)
        # Before the cleanup, which deletes the result: an editor opened on
        # it was left there, and its next save went into the temp folder
        # (on Windows, holding the file open, it kept it from the cleanup)
        # or, with the file gone, said to open a PDF with one open.
        self.stack.widget(self._edit_tool_idx()).follow_saved_copy(
            ps["temp_path"], path)
        # Cleanup pipeline state
        self._cleanup_pipeline(vid)
        self._sb.showMessage(t("pipeline.saved"))
        return True

    def _try_save_pipeline(self, viewer=None) -> bool:
        """``_save_pipeline`` for a gesture of the user's (the top bar's
        Save and Ctrl+S, through ``_save_current_tool``, and Save in a close
        prompt): a write that fails is shown through ``show_error``, not
        left to ``sys.excepthook`` as an
        unexpected error, and False comes back. ``_save_pipeline`` raises
        before it touches the result, so the tab keeps it to try again."""
        try:
            return self._save_pipeline(viewer)
        except OSError as exc:
            show_error(self, exc)
            return False

    def _cleanup_pipeline(self, viewer_id: int):
        """Drop a viewer's pipeline state. When it had some, and no tab in
        ``self._viewers`` is still marked unsaved, the tool pages' temp
        dirs go too (``_delete_tool_folders``). A tab marked unsaved on a
        file that is gone (``_RESULT_GONE``) keeps them as well.

        A tool page keeps one temp dir for the results it makes in every
        tab, so deleting the dirs when one tab's result was saved or
        discarded deleted the results the other tabs had not saved yet.
        The tabs are read from ``self._viewers``, not from the keys of
        ``self._pipeline_state``: an entry left behind by a tab that is
        gone must not keep the dirs forever.
        """
        ps = self._pipeline_state.pop(viewer_id, None)
        if not ps:
            return
        if any(self._viewer_has_unsaved(v) for v in self._viewers):
            return
        self._delete_tool_folders()

    def _delete_tool_folders(self, only_results: bool = False) -> None:
        """Delete every tool page's temp folder, whole, or with
        ``only_results`` only what the pages made there (``_leftovers``).
        For when no tab has a result to save any more: this does not ask.

        A page with a task still running may be writing in its folder: the
        progress dialog closes at 100 %, before the file is written, and on
        Cancel, before the task ends, and the window can be used meanwhile.
        That folder goes to ``_leftovers``, which deletes the results only.
        So does one that would not go, one with a result the editor is on
        with edits not applied yet, and one with a file of the user's open
        in the window.
        """
        from app.base import BasePage
        for i in range(self.stack.count()):
            page = self.stack.widget(i)
            if not isinstance(page, BasePage):
                continue
            folder, results = page._pipeline_tmp_dir, page._pipeline_results
            if not folder:
                continue
            if (only_results or page.has_running_workers()
                    or not self._editor.release_working_copy(*results)
                    or self._users_file_open_in(folder, results)):
                left = page.give_up_pipeline()
            else:
                left = page.cleanup_pipeline()
            if left:
                self._leftovers.add(*left)
        self._leftovers.sweep()

    def _users_file_open_in(self, folder: str, results: list[str]) -> bool:
        """Does a tab or the editor show a file in ``folder`` that is none
        of ``results``: one the user saved there, by hand or with a tool
        outside the pipeline?"""
        shown = [v.current_path() for v in self._viewers if isValid(v)]
        return any(p and is_inside(p, folder)
                   and not resolves_to_any(p, results)
                   for p in [*shown, self._editor._doc_path])

    def _made_results(self) -> list[str]:
        """Every pipeline result not deleted yet: the tool pages' and those
        in ``_leftovers``."""
        from app.base import BasePage
        pages = (self.stack.widget(i) for i in range(self.stack.count()))
        return [r for p in pages if isinstance(p, BasePage)
                for r in p._pipeline_results] + self._leftovers.results()

    def _close_pipeline_files(self) -> None:
        """For ``closeEvent``: close whatever the window has open of the
        pipeline results, which go next; the editor even with edits not
        applied, as the app is ending. Page renders already running have
        the file open too, and are waited for, ``_CLOSE_JOIN_MS`` at most
        in all, not counting the thumbnails' workers, which have a limit of
        their own (``_stop_all_workers``). With no result it does nothing,
        and the close waits for no render."""
        results = self._made_results()
        if not results:
            return
        self._editor.release_working_copy(*results, force=True)
        # The presentation is a window of its own, with the file open for as
        # long as it lives, which can be longer than this one.
        presentation = getattr(self, "_presentation", None)
        if (presentation is not None and isValid(presentation)
                and resolves_to_any(presentation._path, results)):
            presentation.close()
        deadline = time.monotonic() + _CLOSE_JOIN_MS / 1000

        def left_ms() -> int:
            return max(0, int((deadline - time.monotonic()) * 1000))

        for v in self._viewers:
            if isValid(v):
                v.release_document(left_ms())
        # The editor's renders, the only ones there.
        pool = QThreadPool.globalInstance()
        pool.clear()
        pool.waitForDone(left_ms())

    def _pipeline_files_in_use(self) -> list[str]:
        """What ``_leftovers`` must not delete: the results the tabs have not
        saved, and the editor's document, edited or not. Not every file a
        tab shows, unlike ``_discard_rotation_result``: a tab is off its
        result once that is saved or discarded, before the cleanup."""
        unsaved = [self._pipeline_state[id(v)]["temp_path"]
                   for v in self._viewers if self._viewer_has_unsaved(v)]
        return unsaved + [self._editor._doc_path or ""]

    def _viewer_has_unsaved(self, viewer=None) -> bool:
        """Check if a viewer has unsaved pipeline changes."""
        v = viewer or self._viewer
        ps = self._pipeline_state.get(id(v))
        return bool(ps and ps.get("temp_path"))

    def _refresh_tool_document_state(self) -> None:
        """Tell the open tool page, when it asks (``on_document_state``),
        whether the active tab has a document. Called wherever that may
        change. Only buttons follow it: no field, no ``path_changed``, no
        ``load``; a page that acts on the document still reads it at the
        click."""
        if self._current_tool < 0:
            return
        fn = getattr(self.stack.widget(self._current_tool),
                     "on_document_state", None)
        if callable(fn):
            fn(self._active_document() is not None)

    # ── Fullscreen & Presentation ──────────────────────────────────────────
    def _toggle_fullscreen(self):
        self._fullscreen = not self._fullscreen
        if self._fullscreen:
            self._workspace_bar.setVisible(False)
            self._sidebar.setVisible(False)
            self._sb.setVisible(False)
            self.showFullScreen()
        else:
            self._workspace_bar.setVisible(True)
            if not self._sidebar_collapsed:
                self._sidebar.setVisible(True)
            self._sb.setVisible(True)
            self.showMaximized()

    def _start_presentation(self):
        viewer = self._viewer
        if not viewer._current_path:
            return
        canvas = viewer._canvas
        sb = viewer._canvas_scroll.verticalScrollBar()
        start_page = canvas.page_at_y(sb.value()) if canvas.page_count() > 0 else 0
        from app.viewer.presentation import PresentationWidget
        try:
            pres = PresentationWidget(
                viewer._current_path,
                getattr(viewer, "_pdf_password", ""),
                start_page,
                canvas.page_count(),
                dark_mode=self._dark_mode,
            )
        except Exception as e:
            from app.utils import show_error
            show_error(self, e)
            return
        # Capture identity at connect time so the destroyed signal of an
        # earlier instance (queued after F5 → Esc → F5) does NOT clobber a
        # freshly-assigned new instance.
        pres.destroyed.connect(
            lambda _=None, w=pres: setattr(self, "_presentation", None)
            if getattr(self, "_presentation", None) is w else None)
        self._presentation = pres
        self._presentation.show()

    @staticmethod
    def _wipe_password_holder(holder) -> None:
        """Drop the PDF password cached on one holder (tool page or viewer).

        The single-holder primitive behind :meth:`_wipe_all_pdf_passwords`,
        also called directly by ``_close_tab`` for a panel the sweep can
        no longer reach. Two deliberate choices, both bought with bugs:
        the attribute lookup lives *inside* the ``suppress`` because
        ``getattr(..., None)`` only swallows ``AttributeError``, so a
        holder raising anything else used to abort the whole sweep and
        take ``release_worker()`` and the layout persistence with it; and
        there is deliberately **no** ``shiboken6.isValid`` guard, because
        the secret lives in the Python ``__dict__`` that outlives the C++
        widget, so skipping a dead wrapper would leave behind exactly the
        secret this exists to drop.
        """
        with contextlib.suppress(Exception):
            clear_fn = getattr(holder, "_clear_pdf_password", None)
            if callable(clear_fn):
                clear_fn()

    def _wait_for_workers_on_all_pages(self) -> None:
        """Cancel and drain the background workers of every tool page.

        Extracted from ``closeEvent`` because ``_restart_app`` needs the
        exact same guarantee and did not have it: it leaves through
        ``QApplication.exit(0)`` without ever reaching ``closeEvent``, so
        a compress / OCR / convert QThread was still running while
        :meth:`_wipe_all_pdf_passwords` emptied the password it was
        reading, and was then destroyed mid-flight.

        Every call must stay *before* the password sweep, never after.
        """
        for i in range(self.stack.count()):
            page = self.stack.widget(i)
            # See _wipe_all_pdf_passwords: the lookup is inside the
            # suppress because ``getattr(..., None)`` only swallows
            # AttributeError, and one hostile page must not abort the
            # remaining pages or the caller's teardown.
            with contextlib.suppress(Exception):
                wait_fn = getattr(page, "wait_for_workers", None)
                if callable(wait_fn):
                    wait_fn()

    def _wipe_all_pdf_passwords(self) -> None:
        """Drop the PDF passwords cached by the tool pages and the viewers.

        ``_clear_pdf_password`` existed on BasePage, PdfViewerPanel and
        TabEditar, but nothing in production ever reached the tool pages:
        Qt does not deliver ``closeEvent`` to child widgets, so the
        viewer's own handler never fired either. The encrypt tool's
        ``_written_pwd`` map, merge's ``_pwd_map`` and both
        ``_pdf_password`` attributes survived intact until the process
        died.

        Scope: every widget in ``self.stack`` plus every entry of
        ``self._viewers``, and nothing else. Copies deeper in the tree
        are **not** reached and still live until the process exits. An
        AST enumeration of ``self._password = ...`` under ``app/`` finds
        **11 write sites in 7 classes**, none of them in either list:
        ``_SelectCanvas`` and ``_PageJob`` (app/viewer/canvas.py),
        ``ThumbnailPanel`` and ``ThumbnailWorker``
        (app/viewer/thumbnails.py), ``PdfEditCanvas`` and
        ``_EditPageJob`` (app/editor/canvas.py), and
        ``PresentationWidget`` (app/viewer/presentation.py), whose window
        hangs off ``self._presentation``. ``ThumbnailWorker._password``
        has been observed alive *after* this sweep in a real scenario
        (encrypted PDF, thumbnails rendered). They all use a differently
        named attribute, so handing them to ``wipe_pdf_password`` would
        create an unrelated ``_pdf_password`` on them and clear nothing;
        closing the gap is a rename plus reaching the render jobs, not
        just an extra call site here.
        """
        holders = [self.stack.widget(i) for i in range(self.stack.count())]
        holders += list(self._viewers)
        for holder in holders:
            self._wipe_password_holder(holder)

    def _confirm_discard_unsaved(self) -> bool:
        """Ask about unsaved pipeline results and editor edits.

        False means the user chose Cancel and the window must stay. No
        teardown in here, only the prompts (and the save the user may ask
        for): ``closeEvent`` cleans up after a True. The Linux self-update
        asks through :meth:`_confirm_update_restart` instead.
        """
        # Check for unsaved pipeline changes
        for v in self._viewers:
            if self._viewer_has_unsaved(v):
                # R11-M11: default Cancel — Enter on close shouldn't
                # silently discard unsaved pipeline output.
                ans = QMessageBox.question(
                    self, t("msg.warning"), t("pipeline.unsaved_prompt"),
                    QMessageBox.StandardButton.Save
                    | QMessageBox.StandardButton.Discard
                    | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel)
                if ans == QMessageBox.StandardButton.Cancel:
                    return False
                if ans == QMessageBox.StandardButton.Save:
                    # v, not the current tab: it may be another one. A save
                    # that did not happen keeps the window open, as the
                    # teardown after a True deletes the result.
                    if not self._try_save_pipeline(v):
                        return False
                break  # only prompt once
        # Check for unsaved edits in the editor tool (drawings, redactions,
        # text edits, signatures, notes added but not yet applied/saved)
        edit_w = self.stack.widget(self._edit_tool_idx())
        # Use _user_pending so we don't prompt about pre-existing
        # annotations that the editor mirrored into _pending only for
        # canvas rendering (loading a PDF with notes should not look
        # like "unsaved edits").
        if edit_w and getattr(edit_w, "_user_pending", None):
            # R11-M11: default Cancel for the editor unsaved-edits prompt.
            ans = QMessageBox.question(
                self, t("msg.warning"), t("pipeline.unsaved_prompt"),
                QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if ans == QMessageBox.StandardButton.Cancel:
                return False
        return True

    # ── Linux self-update: its execve never reaches closeEvent ──────────
    def _has_running_task(self) -> bool:
        for i in range(self.stack.count()):
            fn = getattr(self.stack.widget(i), "has_running_workers", None)
            if callable(fn) and fn():
                return True
        return False

    def _work_at_risk(self) -> tuple[frozenset, frozenset]:
        """What a restart would lose: pipeline results, then editor edits.

        Results in every tab, not only the current one, as
        ``(viewer id, path, stamp)``. A result is told apart by its file's
        mtime and size as well as its path: a file written again at a
        result's path must not pass for the one the user agreed to lose.
        No tool run does that now, each one getting a folder of its own from
        ``_make_pipeline_temp``, but this does not rely on it. A result
        whose file is gone gets the stamp ``_RESULT_GONE``: the file sits
        in the system's temp folder, where something outside the app (a
        temp cleaner, the user) can delete it while its tab is still
        marked unsaved. Saving that one fails, but on Linux its viewer
        still has the document open (measured: pages on screen, text
        extractable, print to PDF works), so the restart would still
        lose it.
        """
        found: set[tuple[int, str, object]] = set()
        for v in self._viewers:
            if not self._viewer_has_unsaved(v):
                continue
            path = self._pipeline_state[id(v)]["temp_path"]
            stamp: object
            try:
                st = os.stat(path)
                stamp = (st.st_mtime_ns, st.st_size)
            except FileNotFoundError:
                stamp = _RESULT_GONE
            except OSError:
                stamp = None
            found.add((id(v), path, stamp))
        edit_w = self.stack.widget(self._edit_tool_idx())
        edits = frozenset(
            id(e) for e in (getattr(edit_w, "_user_pending", None) or ()))
        return frozenset(found), edits

    def _confirm_update_restart(self) -> bool:
        """The prompts of :meth:`_confirm_discard_unsaved`, for the update.

        Asked before the download. False is the user's Cancel. Raises
        ``UpdateBlocked``, which the dialog shows, when work would still be
        lost whatever the answer was: a task is running, a result is still
        not saved after Save (the save dialog was cancelled, or the save
        failed), or a tab other than the current one has a result whose
        file is still there (see :meth:`_work_at_risk`). That last one is
        refused before asking: Save here saves the current tab only, and
        the restart would lose the other tab's result, so the user saves
        each tab first. A result whose file is already gone cannot be
        saved any more, so it is asked about with Discard and Cancel only.
        What the user agreed to lose is remembered, so that
        :meth:`_prepare_update_restart` can tell it from work that appears
        during the download.
        """
        from app.update_apply import UpdateBlocked
        self._update_agreed_loss = None
        if self._has_running_task():
            raise UpdateBlocked(t("update.error.task_running"))
        results, edits = self._work_at_risk()
        on_disk = {r for r in results if r[2] != _RESULT_GONE}
        gone = results - on_disk
        if any(vid != id(self._viewer) for vid, _path, _stamp in on_disk):
            raise UpdateBlocked(t("update.error.unsaved_other_tab"))
        # Before the Save prompt, so that Cancel here leaves nothing done.
        if gone:
            ans = QMessageBox.question(
                self, t("msg.warning"), t("update.unsaved_gone_prompt"),
                QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if ans == QMessageBox.StandardButton.Cancel:
                return False
        if on_disk:
            ans = QMessageBox.question(
                self, t("msg.warning"), t("update.unsaved_prompt"),
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if ans == QMessageBox.StandardButton.Cancel:
                return False
            if ans == QMessageBox.StandardButton.Save:
                # The dialog only catches UpdateError: an unwritable folder
                # reached sys.excepthook as an unexpected error (measured).
                # The tab keeps its result either way.
                try:
                    self._save_pipeline()
                except OSError as exc:
                    raise UpdateBlocked(
                        t("update.error.save_failed", error=exc)) from exc
                if self._work_at_risk()[0] - gone:
                    raise UpdateBlocked(t("update.error.unsaved_work"))
        if edits:
            ans = QMessageBox.question(
                self, t("msg.warning"), t("update.unsaved_edits_prompt"),
                QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if ans == QMessageBox.StandardButton.Cancel:
                return False
        self._update_agreed_loss = self._work_at_risk()
        return True

    def _prepare_update_restart(self) -> None:
        """``before_exec`` of the self-update: closeEvent's teardown.

        The download takes seconds, and a task started before it can end
        meanwhile with a new result (measured: ready at 2.5 s, execve at
        8.6 s), or still be running, and draining would cancel it.
        Either way this raises ``UpdateBlocked``, and the old binary is
        put back, instead of losing the work in silence.

        Then the pipeline temp dirs go, as in closeEvent: they hold only
        results already saved or that the user chose to discard, and
        nothing else would ever remove them. If ``execve`` fails after
        this, the app goes on with the tabs still showing those results,
        from files now deleted, and no longer marked unsaved.
        """
        from app.update_apply import UpdateBlocked
        if self._has_running_task():
            raise UpdateBlocked(t("update.error.task_running"))
        agreed_results, agreed_edits = (
            self._update_agreed_loss or (frozenset(), frozenset()))
        results, edits = self._work_at_risk()
        if not results <= agreed_results:
            raise UpdateBlocked(t("update.error.unsaved_work"))
        if not edits <= agreed_edits:
            raise UpdateBlocked(t("update.error.unsaved_edits"))
        self._wait_for_workers_on_all_pages()
        # Edits not applied would keep the editor on a result, and the
        # result on the disk. The user agreed to lose those in
        # ``_user_pending``; form values were not asked about.
        self._editor.release_working_copy(*self._made_results(), force=True)
        for v in list(self._viewers):
            self._cleanup_pipeline(id(v))
        self._delete_tool_folders(only_results=True)

    def closeEvent(self, event):
        """Save layout state on close, prompt for unsaved pipeline changes."""
        if not self._confirm_discard_unsaved():
            event.ignore()
            return
        # Before the cleanup, for a task to end and close its files. One that
        # does not end in time loses its folder all the same (sweep_last).
        self._wait_for_workers_on_all_pages()
        self._close_pipeline_files()
        # Cleanup all pipeline temp files.
        for v in list(self._viewers):
            self._cleanup_pipeline(id(v))
        # With no result in any tab the pages still have their folders: a
        # run with no result (cancelled, or a Compress with nothing to
        # gain) leaves its own there, empty.
        self._delete_tool_folders(only_results=True)
        self._leftovers.sweep_last()
        # Runs AFTER the worker wait above so no background thread is
        # still reading a password while we wipe it.
        self._wipe_all_pdf_passwords()
        # Same for the update-check thread (usually a short HTTP
        # request, but the user can close the app immediately on
        # launch and Qt will warn if it's still running). Also drops
        # the QObject worker to release its closure / release dict
        # if the user closes the window before the check completes
        # (R8-H2 defensive path).
        self._update_controller.release_worker()
        try:
            from app.i18n import _update_config
            sizes = self._splitter.sizes()
            if self._sidebar_collapsed:
                mode = "hidden"
            elif self._sidebar.width() <= 60:
                mode = "icons"
            else:
                mode = "full"

            def _mutate(cfg: dict) -> None:
                cfg["splitter_sizes"] = sizes
                cfg["sidebar_mode"] = mode

            _update_config(_mutate)
        except Exception:
            pass
        super().closeEvent(event)

    def _toggle_sidebar(self):
        # Cycle: full → icons-only → hidden → full
        if not self._sidebar_collapsed and self._sidebar.width() > 60:
            # Full → icons-only
            self._sidebar_collapsed = False
            self._sidebar.setFixedWidth(52)
            self._nav_search.setVisible(False)
            self._footer_w.setVisible(False)
            # Hide text from nav items, keep icons
            for r in range(self.nav.count()):
                it = self.nav.item(r)
                idx = it.data(Qt.ItemDataRole.UserRole)
                if idx is not None and idx < 0:
                    it.setHidden(True)  # hide headers & separators
            self._sidebar_toggle_btn.setIcon(self._ico_bars)
        elif not self._sidebar_collapsed:
            # Icons-only → hidden
            self._sidebar_collapsed = True
            self._sidebar.setVisible(False)
            self._sidebar_toggle_btn.setIcon(self._ico_bars)
        else:
            # Hidden → full
            self._sidebar_collapsed = False
            self._sidebar.setVisible(True)
            self._sidebar.setFixedWidth(228)
            self._nav_search.setVisible(True)
            self._footer_w.setVisible(True)
            for r in range(self.nav.count()):
                it = self.nav.item(r)
                idx = it.data(Qt.ItemDataRole.UserRole)
                if idx is not None and idx < 0:
                    it.setHidden(False)
            self._sidebar_toggle_btn.setIcon(self._ico_times)
        # Re-layout viewer pages after sidebar width change
        from PySide6.QtCore import QTimer
        QTimer.singleShot(50, self._relayout_viewer)

    def _relayout_viewer(self):
        for v in self._viewers:
            if v._canvas._doc and v._canvas._zoom_factor == 1.0:
                v._canvas._layout_and_schedule()

    def _toggle_theme(self):
        self._dark_mode = not self._dark_mode
        self._apply_theme()
        # Save preference — routed through _update_config so a theme
        # toggle racing a recent-file write can't lose either mutation.
        from app.i18n import _update_config
        dark = self._dark_mode
        try:
            _update_config(lambda cfg: cfg.__setitem__("dark_mode", dark))
        except Exception:
            pass

    def _apply_theme(self):
        style = STYLE if self._dark_mode else STYLE_LIGHT
        nav_color = TEXT_SEC if self._dark_mode else _LQ
        bar_color = TEXT_PRI if self._dark_mode else _LQ
        self._qapp.setPalette(_make_palette(self._dark_mode))
        self._qapp.setStyleSheet(style)
        self._theme_btn.setText("☀" if self._dark_mode else "🌙")
        # Update sidebar nav icons (skip section headers)
        for r in range(self.nav.count()):
            it = self.nav.item(r)
            tool_idx = it.data(Qt.ItemDataRole.UserRole)
            if tool_idx is not None and tool_idx >= 0:
                _, icon_name, _ = _NAV_KEYS[tool_idx]
                it.setIcon(qta.icon(icon_name, color=nav_color))
            else:
                it.setForeground(QColor(nav_color))
        # Update workspace bar icons
        self._ico_bars = qta.icon("fa5s.bars", color=bar_color)
        self._ico_times = qta.icon("fa5s.times", color=bar_color)
        self._sidebar_toggle_btn.setIcon(
            self._ico_bars if self._sidebar_collapsed else self._ico_times)
        self._open_pdf_btn.setIcon(qta.icon("fa5s.folder-open", color=bar_color))
        self._save_btn.setIcon(qta.icon("fa5s.save", color=bar_color))
        # (recent button removed)
        self._toc_top_btn.setIcon(qta.icon("fa5s.bookmark", color=bar_color))
        self._night_top_btn.setIcon(qta.icon("fa5s.moon", color=bar_color))
        self._print_top_btn.setIcon(qta.icon("fa5s.print", color=bar_color))
        self._present_btn.setIcon(qta.icon("fa5s.tv", color=bar_color))
        self._undo_top_btn.setIcon(qta.icon("fa5s.undo", color=bar_color))
        self._redo_top_btn.setIcon(qta.icon("fa5s.redo", color=bar_color))
        self._search_top_btn.setIcon(qta.icon("fa5s.search", color=bar_color))
        self._zm_btn.setIcon(qta.icon("fa5s.search-minus", color=bar_color))
        self._zp_btn.setIcon(qta.icon("fa5s.search-plus", color=bar_color))
        self._prev_pg_btn.setIcon(qta.icon("fa5s.chevron-left", color=bar_color))
        self._next_pg_btn.setIcon(qta.icon("fa5s.chevron-right", color=bar_color))
        for v in self._viewers:
            v.update_theme(self._dark_mode)
        # Update all tools that support theme switching
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            if hasattr(w, 'update_theme'):
                w.update_theme(self._dark_mode)
        # Drop-file widgets and other leaf components carry hardcoded
        # icon colours that don't track palette changes. Walk every
        # tool page once and call update_theme on any descendant that
        # implements it — tools that don't override update_theme
        # themselves still get their DropFileEdit / MultiDropWidget
        # children refreshed.
        from app.widgets import DropFileEdit, MultiDropWidget
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            for cls in (DropFileEdit, MultiDropWidget):
                for child in w.findChildren(cls):
                    fn = getattr(child, "update_theme", None)
                    if callable(fn):
                        try: fn(self._dark_mode)
                        except RuntimeError: pass  # widget destroyed
        # Propagate theme change to the live presentation window (if any).
        pres = getattr(self, "_presentation", None)
        if pres is not None:
            from shiboken6 import isValid as _is_valid
            if _is_valid(pres):
                pres.update_theme(self._dark_mode)

