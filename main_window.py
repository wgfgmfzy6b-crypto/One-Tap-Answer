"""Dashboard, processing feedback, and Windows tray controls."""
from __future__ import annotations

import asyncio
import ctypes
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes

from PySide6.QtCore import QObject, Signal, Qt, QPropertyAnimation, QEasingCurve, QTimer
from PySide6.QtGui import QAction, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMainWindow, QPushButton, QSpinBox,
    QSystemTrayIcon, QMenu, QVBoxLayout, QWidget, QTabWidget, QStackedWidget,
    QScrollArea, QButtonGroup, QGraphicsOpacityEffect, QTextEdit,
)

from app.core.hotkey_manager import HotkeyManager
from app.core.logger import log
from app.core.notification_manager import NotificationManager
from app.core.ollama_client import OllamaClient
from app.core.paths import resource_path
from app.core.screenshot_manager import ScreenshotManager
from app.core.web_search import LangSearchClient, WebSearchError
from app.ui.processing_indicator import ProcessingIndicator
from app.ui.styles import STYLE


class Signals(QObject):
    result = Signal(object)
    stage = Signal(str)
    capture = Signal()


class SearchSettingsSignals(QObject):
    finished = Signal(bool, str, int)


class TitleBar(QFrame):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._drag_origin = None
        self.setObjectName("topBar")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition().toPoint() - self.window.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.window.move(event.globalPosition().toPoint() - self._drag_origin)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_origin = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window._toggle_maximized()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setWindowTitle("OneTap AI")
        self.setWindowIcon(QIcon(str(resource_path("icon.png"))))
        self._window_size_ready = False
        self._window_size_timer = QTimer(self)
        self._window_size_timer.setSingleShot(True)
        self._window_size_timer.setInterval(400)
        self._window_size_timer.timeout.connect(self._save_window_size)
        self._set_screen_aware_minimum()
        self._restore_window_size()
        self._window_size_ready = True
        self.setStyleSheet(STYLE)
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="onetap")
        self._busy = False
        self._request_started = 0.0
        self._current_stage = "Ready"
        self._signals = Signals()
        self._signals.result.connect(self._request_finished)
        self._signals.stage.connect(self._set_processing_stage)
        self._signals.capture.connect(self.request_answer)
        self.screenshot = ScreenshotManager()
        self.notifier = NotificationManager()
        self.hotkey = HotkeyManager(self._hotkey_pressed)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._save_window_size)
        self._build_ui()
        self._build_tray()
        self._refresh_hotkey()
        self.refresh_models()

    def _set_screen_aware_minimum(self):
        screen = QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else None
        if available is None or available.isEmpty():
            self.setMinimumSize(820, 600)
        else:
            self.setMinimumSize(min(820, available.width()), min(600, available.height()))

    def _restore_window_size(self):
        screen = QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else None
        requested_width = self.settings.get("window_width", 830)
        requested_height = self.settings.get("window_height", 720)
        try:
            requested_width = int(requested_width)
            requested_height = int(requested_height)
        except (TypeError, ValueError):
            requested_width, requested_height = 830, 720
        minimum = self.minimumSize()
        if available is not None and not available.isEmpty():
            width = min(max(requested_width, minimum.width()), max(minimum.width(), available.width()))
            height = min(max(requested_height, minimum.height()), max(minimum.height(), available.height()))
        else:
            width = max(requested_width, minimum.width())
            height = max(requested_height, minimum.height())
        self.resize(width, height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "_window_size_ready", False):
            self._window_size_timer.start()

    def _save_window_size(self):
        timer = getattr(self, "_window_size_timer", None)
        if timer is not None:
            timer.stop()
        if not getattr(self, "_window_size_ready", False):
            return
        width, height = self.width(), self.height()
        if width <= 0 or height <= 0:
            return
        if hasattr(self.settings, "set_window_size"):
            self.settings.set_window_size(width, height)
        else:
            self.settings.set("window_width", width)
            self.settings.set("window_height", height)

    def _build_ui(self):
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(14, 12, 14, 12)
        root_layout.setSpacing(10)

        titlebar = TitleBar(self)
        title_layout = QHBoxLayout(titlebar)
        title_layout.setContentsMargins(15, 9, 9, 9)
        icon = QLabel()
        icon.setPixmap(QPixmap(str(resource_path("icon.png"))).scaled(
            34, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        title_layout.addWidget(icon)
        branding = QVBoxLayout()
        branding.setSpacing(0)
        brand = QLabel("OneTap AI")
        brand.setObjectName("brand")
        tagline = QLabel("Just Tap. Get your answer.")
        tagline.setObjectName("tagline")
        branding.addWidget(brand)
        branding.addWidget(tagline)
        title_layout.addLayout(branding)
        title_layout.addStretch()
        self.title_ollama_status = QLabel("OLLAMA · CONNECTING")
        self.title_ollama_status.setObjectName("warning")
        title_layout.addWidget(self.title_ollama_status)
        for text, name, callback in (("—", "titleControl", self.showMinimized),
                                     ("□", "titleControl", self._toggle_maximized),
                                     ("×", "closeControl", self.close)):
            button = QPushButton(text)
            button.setObjectName(name)
            button.setFixedSize(36, 32)
            button.setAccessibleName({"—": "Minimize OneTap AI", "□": "Maximize or restore OneTap AI",
                                      "×": "Close OneTap AI"}[text])
            button.clicked.connect(callback)
            title_layout.addWidget(button)
        root_layout.addWidget(titlebar)

        body = QHBoxLayout()
        body.setSpacing(10)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sideBar")
        self.sidebar.setFixedWidth(214)
        side_layout = QVBoxLayout(self.sidebar)
        side_layout.setContentsMargins(9, 12, 9, 12)
        side_layout.setSpacing(4)
        side_header = QHBoxLayout()
        self.sidebar_caption = QLabel("WORKSPACE")
        self.sidebar_caption.setObjectName("eyebrow")
        side_header.addWidget(self.sidebar_caption)
        side_header.addStretch()
        self.collapse_button = QPushButton("‹")
        self.collapse_button.setObjectName("titleControl")
        self.collapse_button.setFixedSize(30, 28)
        self.collapse_button.setAccessibleName("Collapse sidebar")
        self.collapse_button.clicked.connect(self._toggle_sidebar)
        side_header.addWidget(self.collapse_button)
        side_layout.addLayout(side_header)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = {}
        navigation = [
            ("overview", "◈", "Overview"), ("history", "◷", "History"),
            ("hotkeys", "⌨", "Hotkeys"), ("answer_modes", "✦", "Answer Modes"),
            ("answering_ai", "◉", "Answering AI"), ("offline", "◌", "Offline Answers"),
            ("web_search", "⌕", "Web Search"), ("settings", "⚙", "Settings"),
            ("updates", "↻", "Updates"), ("feedback", "✉", "Feedback"),
            ("about", "ⓘ", "About"),
        ]
        for key, glyph, label in navigation:
            button = QPushButton(f"{glyph}  {label}")
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.setMinimumHeight(40)
            button.setAccessibleName(label)
            button.setToolTip(label)
            button.clicked.connect(lambda checked=False, page=key: self._navigate(page))
            self.nav_group.addButton(button)
            self.nav_buttons[key] = (button, glyph, label)
            side_layout.addWidget(button)
        side_layout.addStretch()
        local_note = QLabel("LOCAL AI\nOllama on this device")
        local_note.setObjectName("muted")
        local_note.setWordWrap(True)
        side_layout.addWidget(local_note)
        body.addWidget(self.sidebar)

        self.pages = QStackedWidget()
        self.pages.setObjectName("pageStack")
        self.page_widgets = {}
        self.page_layouts = {}
        for key, title, subtitle in [
            ("overview", "Overview", "Your local answer workspace at a glance."),
            ("history", "Answer history", "Recent answers and their search sources."),
            ("hotkeys", "Hotkeys", "Capture your screen from anywhere with the global shortcut."),
            ("answer_modes", "Answer modes", "Concise answer delivery and notification behavior."),
            ("answering_ai", "Answering AI", "Choose the vision model and configure the local Ollama connection."),
            ("offline", "Offline answers", "Use your local Ollama model without sending screenshots to a cloud service."),
            ("web_search", "Web search", "Use LangSearch when a question needs current information."),
            ("settings", "Settings", "Configure OneTap AI and its local services."),
            ("updates", "Updates", "Application version and update status."),
            ("feedback", "Feedback", "Feedback options for this local application."),
            ("about", "About OneTap AI", "A fast screen-answer assistant powered by local vision AI."),
        ]:
            page, content_layout = self._make_page(title, subtitle)
            self.page_widgets[key] = page
            self.page_layouts[key] = content_layout
            self.pages.addWidget(page)
        self._build_overview_page()
        self._build_history_page()
        self._build_hotkeys_page()
        self._build_answer_modes_page()
        self._build_answering_ai_page()
        self._build_offline_page()
        self._build_web_search_page()
        self._build_settings_page()
        self._build_info_pages()
        body.addWidget(self.pages, 1)
        root_layout.addLayout(body, 1)

        self.status_label = QLabel("Ready · Ctrl + Enter captures the screen")
        self.status_label.setObjectName("muted")
        root_layout.addWidget(self.status_label)
        self.setCentralWidget(root)
        self.nav_buttons["overview"][0].setChecked(True)

    def _make_page(self, title, subtitle):
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(12)
        heading = QLabel(title)
        heading.setObjectName("pageTitle")
        description = QLabel(subtitle)
        description.setObjectName("pageSubtitle")
        description.setWordWrap(True)
        page_layout.addWidget(heading)
        page_layout.addWidget(description)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(1, 5, 8, 9)
        content_layout.setSpacing(12)
        scroll.setWidget(content)
        page_layout.addWidget(scroll, 1)
        return page, content_layout

    def _card(self, title=None):
        card = QFrame()
        card.setObjectName("glassCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(17, 15, 17, 15)
        layout.setSpacing(9)
        if title:
            heading = QLabel(title)
            heading.setObjectName("sectionTitle")
            layout.addWidget(heading)
        return card, layout

    def _feature_card(self, glyph, title, detail, page_key):
        card = QFrame()
        card.setObjectName("featureCard")
        card.setMinimumHeight(103)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 12, 15, 12)
        icon = QLabel(glyph)
        icon.setObjectName("cyan")
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        body = QLabel(detail)
        body.setObjectName("muted")
        body.setWordWrap(True)
        layout.addWidget(icon)
        layout.addWidget(heading)
        layout.addWidget(body)
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        card.mousePressEvent = lambda event, key=page_key: self._navigate(key)
        return card

    def _build_overview_page(self):
        layout = self.page_layouts["overview"]
        hero, hero_layout = self._card()
        hero_row = QHBoxLayout()
        hero_copy = QVBoxLayout()
        eyebrow = QLabel("YOUR SCREEN, ANSWERED")
        eyebrow.setObjectName("eyebrow")
        hero_title = QLabel("Answers, in one tap.")
        hero_title.setStyleSheet("font-size:18pt;font-weight:700;color:#FFFFFF;")
        hero_description = QLabel("Capture a question and let your local vision model do the work.")
        hero_description.setObjectName("muted")
        hero_description.setWordWrap(True)
        hero_copy.addWidget(eyebrow)
        hero_copy.addWidget(hero_title)
        hero_copy.addWidget(hero_description)
        hero_row.addLayout(hero_copy, 1)
        self.overview_state = QLabel("READY")
        self.overview_state.setObjectName("positive")
        self.overview_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overview_state.setStyleSheet("background:rgba(52,211,153,24);border:1px solid rgba(52,211,153,78);border-radius:12px;padding:12px 17px;")
        hero_row.addWidget(self.overview_state, 0, Qt.AlignmentFlag.AlignTop)
        hero_layout.addLayout(hero_row)
        layout.addWidget(hero)

        status_row = QHBoxLayout()
        self.connection = QLabel("Checking Ollama...")
        self.connection.setObjectName("value")
        self.web_status_value = QLabel()
        self.web_status_value.setObjectName("value")
        self.hotkey_value = QLabel(self.settings.get("hotkey").upper())
        self.hotkey_value.setObjectName("value")
        self.model_value = QLabel(self.settings.get("model"))
        self.model_value.setObjectName("value")
        for title, value in (("OLLAMA", self.connection), ("WEB SEARCH", self.web_status_value),
                             ("GLOBAL HOTKEY", self.hotkey_value), ("VISION MODEL", self.model_value)):
            card, card_layout = self._card()
            label = QLabel(title)
            label.setObjectName("eyebrow")
            card_layout.addWidget(label)
            card_layout.addWidget(value)
            status_row.addWidget(card, 1)
        layout.addLayout(status_row)

        model_card, model_layout = self._card("Answering AI")
        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Active vision model"))
        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(260)
        self.model_combo.currentTextChanged.connect(self._model_changed)
        model_row.addWidget(self.model_combo, 1)
        refresh = QPushButton("↻  Refresh")
        refresh.clicked.connect(self.refresh_models)
        model_row.addWidget(refresh)
        test = QPushButton("Test Ollama")
        test.clicked.connect(self.test_connection)
        model_row.addWidget(test)
        model_layout.addLayout(model_row)
        self.test_notification_button = QPushButton("Test notification")
        self.test_notification_button.clicked.connect(self._test_notification)
        model_row.addWidget(self.test_notification_button)
        layout.addWidget(model_card)

        self.processing = ProcessingIndicator()
        layout.addWidget(self.processing)
        feature_head = QLabel("QUICK ACCESS")
        feature_head.setObjectName("eyebrow")
        layout.addWidget(feature_head)
        feature_grid = QHBoxLayout()
        features = [
            ("⌨", "Hotkeys", f"{self.settings.get('hotkey').upper()} global shortcut", "hotkeys"),
            ("✦", "Answer Modes", "Concise answers and toast alerts", "answer_modes"),
            ("◉", "Answering AI", "Local Qwen vision through Ollama", "answering_ai"),
            ("◌", "Offline Answers", "Screenshots stay on this device", "offline"),
            ("⌕", "Web Search", "LangSearch for current questions", "web_search"),
        ]
        for glyph, title, detail, key in features:
            feature_grid.addWidget(self._feature_card(glyph, title, detail, key), 1)
        layout.addLayout(feature_grid)
        layout.addStretch()
        self._refresh_page_status()

    def _build_history_page(self):
        layout = self.page_layouts["history"]
        card, card_layout = self._card("Recent answers")
        self.history = QListWidget()
        self.history.setAccessibleName("Recent answers and source URLs")
        self.history.setWordWrap(True)
        self.history.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        card_layout.addWidget(self.history)
        actions = QHBoxLayout()
        actions.addStretch()
        clear = QPushButton("Clear history")
        clear.clicked.connect(self.history.clear)
        actions.addWidget(clear)
        card_layout.addLayout(actions)
        layout.addWidget(card, 1)

    def _build_hotkeys_page(self):
        layout = self.page_layouts["hotkeys"]
        card, form = self._card("Global screen capture")
        self.hotkeys_page_value = QLabel(self.settings.get("hotkey").upper())
        self.hotkeys_page_value.setObjectName("value")
        self.hotkey_enabled_value = QLabel("Enabled" if self.settings.get("hotkey_enabled") else "Disabled")
        self.hotkey_enabled_value.setObjectName("positive" if self.settings.get("hotkey_enabled") else "warning")
        form.addWidget(QLabel("Shortcut"))
        form.addWidget(self.hotkeys_page_value)
        form.addWidget(self.hotkey_enabled_value)
        hint = QLabel("The shortcut is registered with Windows RegisterHotKey, so it works while another application is active.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        form.addWidget(hint)
        buttons = QHBoxLayout()
        toggle = QPushButton("Toggle shortcut")
        toggle.clicked.connect(lambda: self.shortcut_action.setChecked(not self.shortcut_action.isChecked()))
        configure = QPushButton("Configure shortcut")
        configure.setObjectName("primary")
        configure.clicked.connect(self.open_settings)
        buttons.addWidget(toggle)
        buttons.addWidget(configure)
        buttons.addStretch()
        form.addLayout(buttons)
        layout.addWidget(card)
        layout.addStretch()

    def _build_answer_modes_page(self):
        layout = self.page_layouts["answer_modes"]
        card, content = self._card("Answer delivery")
        content.addWidget(QLabel(f"Maximum answer size · {self.settings.get('max_tokens')} tokens"))
        content.addWidget(QLabel("Answers are cleaned and formatted before being shown."))
        content.addWidget(QLabel("Windows notifications · " + ("Enabled" if self.settings.get("notifications_enabled") else "Disabled")))
        content.addWidget(QLabel("Thinking mode · " + ("Disabled for faster inference" if self.settings.get("disable_thinking") else "Model default")))
        content.addWidget(QLabel("Notification text contains the final answer only."))
        configure = QPushButton("Configure answer behavior")
        configure.setObjectName("primary")
        configure.clicked.connect(self.open_settings)
        content.addWidget(configure, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(card)
        layout.addStretch()

    def _build_answering_ai_page(self):
        layout = self.page_layouts["answering_ai"]
        card, content = self._card("Local Ollama connection")
        self.ai_connection_detail = QLabel("Checking Ollama...")
        self.ai_connection_detail.setObjectName("value")
        content.addWidget(self.ai_connection_detail)
        content.addWidget(QLabel(f"Server · {self.settings.get('server_url')}"))
        content.addWidget(QLabel(f"Selected model · {self.settings.get('model')}"))
        content.addWidget(QLabel("Vision screenshots are sent to Ollama running on this device."))
        actions = QHBoxLayout()
        test = QPushButton("Test Ollama connection")
        test.clicked.connect(self.test_connection)
        configure = QPushButton("Configure model and server")
        configure.setObjectName("primary")
        configure.clicked.connect(self.open_settings)
        actions.addWidget(test)
        actions.addWidget(configure)
        actions.addStretch()
        content.addLayout(actions)
        layout.addWidget(card)
        layout.addStretch()

    def _build_offline_page(self):
        layout = self.page_layouts["offline"]
        card, content = self._card("Local processing")
        content.addWidget(QLabel("Screenshot capture and vision inference use the local Ollama service."))
        content.addWidget(QLabel("Web search is only used when the question needs current information."))
        content.addWidget(QLabel("Offline answers are available while the local model is installed and Ollama is running."))
        test = QPushButton("Check local Ollama")
        test.setObjectName("primary")
        test.clicked.connect(self.test_connection)
        content.addWidget(test, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(card)
        layout.addStretch()

    def _build_web_search_page(self):
        layout = self.page_layouts["web_search"]
        card, content = self._card("LangSearch")
        self.web_page_status = QLabel()
        self.web_page_status.setObjectName("value")
        self.web_page_usage = QLabel()
        self.web_page_usage.setObjectName("muted")
        content.addWidget(QLabel("Connection status"))
        content.addWidget(self.web_page_status)
        content.addWidget(self.web_page_usage)
        content.addWidget(QLabel("The app searches only when its local question assessment says current information is needed."))
        actions = QHBoxLayout()
        test = QPushButton("Open connection test")
        test.clicked.connect(lambda: self.open_settings(initial_tab=1))
        configure = QPushButton("Manage API key")
        configure.setObjectName("primary")
        configure.clicked.connect(lambda: self.open_settings(initial_tab=1))
        actions.addWidget(test)
        actions.addWidget(configure)
        actions.addStretch()
        content.addLayout(actions)
        layout.addWidget(card)
        self._refresh_page_status()

    def _build_settings_page(self):
        layout = self.page_layouts["settings"]
        card, content = self._card("Application preferences")
        content.addWidget(QLabel("Shortcut, model, screenshot size, notifications, and application behavior are available in Settings."))
        button = QPushButton("Open settings")
        button.setObjectName("primary")
        button.clicked.connect(self.open_settings)
        content.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(card)
        layout.addStretch()

    def _build_info_pages(self):
        updates, update_layout = self._card("Update status")
        update_layout.addWidget(QLabel("Automatic update checks are not configured for this local build."))
        self.page_layouts["updates"].addWidget(updates)
        self.page_layouts["updates"].addStretch()
        feedback, feedback_layout = self._card("Feedback")
        feedback_layout.addWidget(QLabel("Write feedback here, then copy it into the channel where this build was provided."))
        self.feedback_text = QTextEdit()
        self.feedback_text.setAccessibleName("Feedback draft")
        self.feedback_text.setPlaceholderText("Describe an issue or suggestion…")
        self.feedback_text.setMinimumHeight(120)
        feedback_layout.addWidget(self.feedback_text)
        copy_feedback = QPushButton("Copy feedback")
        copy_feedback.setObjectName("primary")
        copy_feedback.clicked.connect(self._copy_feedback)
        feedback_layout.addWidget(copy_feedback, 0, Qt.AlignmentFlag.AlignLeft)
        feedback_layout.addWidget(QLabel("No diagnostics or screenshots are sent automatically."))
        self.page_layouts["feedback"].addWidget(feedback)
        self.page_layouts["feedback"].addStretch()
        about, about_layout = self._card("Built for fast local answers")
        about_layout.addWidget(QLabel("OneTap AI captures the screen containing your pointer and asks a local Ollama vision model."))
        about_layout.addWidget(QLabel("Default model · Qwen 3.5 4B"))
        about_layout.addWidget(QLabel("Web search · LangSearch, only when current information is needed"))
        self.page_layouts["about"].addWidget(about)
        self.page_layouts["about"].addStretch()

    def _copy_feedback(self):
        text = self.feedback_text.toPlainText().strip()
        if not text:
            self.status_label.setText("Write feedback before copying it.")
            return
        QApplication.clipboard().setText(text)
        self.status_label.setText("Feedback copied to the clipboard.")

    def _navigate(self, key):
        page = self.page_widgets.get(key)
        if page is None:
            return
        self.pages.setCurrentWidget(page)
        button = self.nav_buttons[key][0]
        if not button.isChecked():
            button.setChecked(True)
        self._refresh_page_status()
        effect = QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(effect)
        animation = QPropertyAnimation(effect, b"opacity", self)
        animation.setDuration(135)
        animation.setStartValue(0.82)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.finished.connect(lambda p=page: p.setGraphicsEffect(None))
        self._page_animation = animation
        animation.start()

    def _toggle_sidebar(self):
        collapsed = self.sidebar.width() > 100
        self.sidebar.setFixedWidth(70 if collapsed else 214)
        self.sidebar_caption.setVisible(not collapsed)
        self.collapse_button.setText("›" if collapsed else "‹")
        self.collapse_button.setAccessibleName("Expand sidebar" if collapsed else "Collapse sidebar")
        for button, glyph, label in self.nav_buttons.values():
            button.setText(glyph if collapsed else f"{glyph}  {label}")
            button.setToolTip(label)
            button.setStyleSheet("text-align:center;" if collapsed else "")

    def _toggle_maximized(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def showEvent(self, event):
        super().showEvent(event)
        if os.name == "nt":
            try:
                hwnd = int(self.winId())
                dwm = ctypes.WinDLL("dwmapi")
                dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                                       ctypes.c_void_p, wintypes.DWORD]
                dwm.DwmSetWindowAttribute.restype = ctypes.c_long
                dark = ctypes.c_int(1)
                backdrop = ctypes.c_int(3)  # Windows 11 transient acrylic backdrop.
                dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 20, ctypes.byref(dark), ctypes.sizeof(dark))
                dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 38, ctypes.byref(backdrop), ctypes.sizeof(backdrop))
            except (AttributeError, OSError, TypeError):
                pass  # The layered QColor/QSS surfaces remain as the fallback.

    def _refresh_page_status(self):
        configured = bool(self.settings.get("langsearch_api_key"))
        web_enabled = self.settings.get("search_enabled")
        web_text = "Ready to search" if configured and web_enabled else ("API key needed" if web_enabled else "Disabled")
        for label_name in ("web_status_value", "web_page_status"):
            label = getattr(self, label_name, None)
            if label is not None:
                label.setText(web_text)
                label.setObjectName("positive" if configured and web_enabled else "warning")
                label.style().unpolish(label)
                label.style().polish(label)
        if hasattr(self, "web_page_usage"):
            used = getattr(self.settings, "search_usage_today", lambda: 0)()
            self.web_page_usage.setText(f"OneTap today: {used:,} tokens (local total)")
        if hasattr(self, "hotkey_value"):
            self.hotkey_value.setText(self.settings.get("hotkey").upper())
        if hasattr(self, "hotkeys_page_value"):
            self.hotkeys_page_value.setText(self.settings.get("hotkey").upper())
            enabled = self.settings.get("hotkey_enabled")
            self.hotkey_enabled_value.setText("Enabled" if enabled else "Disabled")
            self.hotkey_enabled_value.setObjectName("positive" if enabled else "warning")
        if hasattr(self, "model_value"):
            self.model_value.setText(self.model_combo.currentText() or self.settings.get("model"))

    def _build_tray(self):
        self.tray = QSystemTrayIcon(self)
        self.tray.setIcon(QIcon(str(resource_path("icon.png"))))
        self.tray.activated.connect(self._tray_activated)
        self.tray_menu = QMenu(self)
        self.open_action = QAction("Open OneTap AI", self)
        self.open_action.triggered.connect(self.bring_to_front)
        self.current_action = QAction("OneTap AI - Ready", self)
        self.current_action.setEnabled(False)
        self._update_tray_tooltip("Ready")
        self.settings_action = QAction("Settings...", self)
        self.settings_action.triggered.connect(self.open_settings)
        self.shortcut_action = QAction("Enable shortcut", self)
        self.shortcut_action.setCheckable(True)
        self.shortcut_action.setChecked(self.settings.get("hotkey_enabled"))
        self.shortcut_action.toggled.connect(self._set_shortcut_enabled)
        self.exit_action = QAction("Exit", self)
        self.exit_action.triggered.connect(self._exit_app)
        for action in (self.open_action, self.current_action):
            self.tray_menu.addAction(action)
        self.tray_menu.addSeparator()
        for action in (self.settings_action, self.shortcut_action):
            self.tray_menu.addAction(action)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(self.exit_action)
        self.tray.setContextMenu(self.tray_menu)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        else:
            log.warning("Windows system tray is unavailable")

    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.bring_to_front()

    def _update_tray_tooltip(self, status):
        mapping = {
            "Ready": "Ready",
            "Capturing screenshot...": "Capturing screenshot...",
            "Connecting to Ollama...": "Connecting to Ollama...",
            "Sending screenshot...": "Processing...",
            "AI is processing...": "AI is generating an answer...",
            "Receiving answer...": "Processing...",
            "Formatting answer...": "Processing...",
            "Searching the web...": "Searching the web...",
            "Completed!": "Answer ready",
            "Error occurred": "Error occurred",
        }
        text = f"OneTap AI - {mapping.get(status, status)}"
        self.tray.setToolTip(text[:127])
        self.current_action.setText(text)
        self._current_stage = status

    def _set_processing_stage(self, stage):
        if not self._busy:
            return
        self.processing.set_stage(stage, self.model_combo.currentText())
        self.status_label.setText(stage)
        self._update_tray_tooltip(stage)
        if hasattr(self, "overview_state"):
            self._set_label_state(self.overview_state,
                                  "SEARCHING" if stage == "Searching the web..." else "PROCESSING",
                                  "cyan" if stage == "Searching the web..." else "warning")
        log.info("Processing stage: %s", stage)

    @staticmethod
    def _set_label_state(label, text, object_name):
        label.setText(text)
        label.setObjectName(object_name)
        label.style().unpolish(label)
        label.style().polish(label)
        label.update()

    def bring_to_front(self):
        if self.isMinimized() or not self.isVisible():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)

    def refresh_models(self):
        self.connection.setText("Loading models...")
        self._pool.submit(self._run_async, self._fetch_models())

    async def _fetch_models(self):
        client = self._client()
        try:
            return await client.list_models()
        finally:
            await client.close()

    def _run_async(self, coro):
        try:
            result = asyncio.run(coro)
            self._signals.result.emit(("models", result))
        except Exception as exc:
            self._signals.result.emit(("models_error", str(exc)))

    def _request_finished(self, payload):
        kind, value = payload
        if kind == "models":
            self.connection.setText("Connected | Ollama ready")
            self._set_label_state(self.title_ollama_status, "OLLAMA · READY", "positive")
            self.ai_connection_detail.setText("Connected · Ollama is ready")
            old = self.settings.get("model")
            self.model_combo.blockSignals(True)
            self.model_combo.clear()
            for item in value:
                name = item.get("name", "")
                if name:
                    self.model_combo.addItem(name, item)
                    capabilities = item.get("capabilities", [])
                    if "vision" in capabilities:
                        self.model_combo.setItemData(self.model_combo.count() - 1,
                                                     "Vision capable", Qt.ItemDataRole.ToolTipRole)
            index = self.model_combo.findText(old)
            if index >= 0:
                self.model_combo.setCurrentIndex(index)
            elif self.model_combo.count():
                self.settings.set("model", self.model_combo.currentText())
            self.model_combo.blockSignals(False)
            if not value:
                self.connection.setText("Connected | no models installed")
                self._set_label_state(self.title_ollama_status, "OLLAMA · NO MODEL", "warning")
                self.ai_connection_detail.setText("Connected · no models installed")
            self._refresh_page_status()
            log.info("Ollama model list refreshed: %d model(s)", len(value))
        elif kind == "models_error":
            self.connection.setText("Disconnected | check Ollama")
            self._set_label_state(self.title_ollama_status, "OLLAMA · OFFLINE", "negative")
            self.ai_connection_detail.setText("Disconnected · check Ollama")
            self.status_label.setText(value)
            log.error("Ollama model refresh failed")
        elif kind == "answer":
            self._busy = False
            answer, model, timings, did_search, source_urls = value
            self.processing.set_completed()
            self.status_label.setText("Completed!" + (" | Web search used" if did_search else ""))
            self._update_tray_tooltip("Completed!")
            self._set_label_state(self.overview_state, "ANSWER READY", "positive")
            history_text = answer
            if source_urls:
                history_text += "\n\nSources:\n" + "\n".join(source_urls)
            self.history.insertItem(0, history_text)
            while self.history.count() > 12:
                self.history.takeItem(12)
            if self.settings.get("notifications_enabled"):
                # Notifications carry the final answer only, never processing state or citations.
                native = self.notifier.show_answer(answer, model)
                log.info("Answer notification dispatched: native=%s", native)
            log.info("Inference completed: model=%s capture_ms=%.1f total_ms=%.1f web_search=%s",
                     model, timings[0], timings[1], did_search)
        elif kind == "error":
            self._busy = False
            message = str(value)
            self.processing.set_error(message)
            self.status_label.setText(message)
            self._update_tray_tooltip("Error occurred")
            self._set_label_state(self.overview_state, "ERROR", "negative")
            self.history.insertItem(0, "Error: " + message)
            log.error("Request failed: %s", message)

    def _client(self):
        return OllamaClient(self.settings.get("server_url"), self.settings.get("timeout"))

    def test_connection(self):
        self.refresh_models()

    def _test_notification(self):
        model = self.model_combo.currentText() or "No model selected"
        self.notifier.show_answer("OneTap AI notifications are ready.", model)

    def _model_changed(self, model):
        if model and self.settings.get("remember_model"):
            self.settings.set("model", model)
        if model and hasattr(self, "model_value"):
            self.model_value.setText(model)

    def _hotkey_pressed(self):
        log.info("Global shortcut fired")
        self._signals.capture.emit()

    def request_answer(self):
        if self._busy and self.settings.get("prevent_duplicates"):
            return
        model = self.model_combo.currentText()
        if not model:
            message = "No model selected. Install a vision model in Ollama first."
            self.status_label.setText(message)
            self._update_tray_tooltip("Error occurred")
            return
        self._busy = True
        self._request_started = time.perf_counter()
        self.processing.set_running(True, "Capturing screenshot...", model)
        self._set_label_state(self.overview_state, "PROCESSING", "warning")
        self.status_label.setText("Capturing screenshot...")
        self._update_tray_tooltip("Capturing screenshot...")
        log.info("Screenshot request started: model=%s", model)
        self._pool.submit(self._answer_worker, model, self._request_started)

    def _answer_worker(self, model, request_started):
        try:
            image, capture_ms = self.screenshot.capture(
                self.settings.get("max_image_width"), self.settings.get("max_image_height"))
            log.info("Screenshot captured: %.1f ms", capture_ms)
            self._signals.stage.emit("Connecting to Ollama...")
            client = self._client()

            async def do_work():
                try:
                    self._signals.stage.emit("Sending screenshot...")
                    assessment, _ = await client.assess_screenshot(
                        model, image, max_tokens=1024,
                        disable_thinking=self.settings.get("disable_thinking"),
                        on_stage=self._signals.stage.emit)
                    questions = assessment["questions"]
                    search_questions = [item for item in questions
                                        if item.get("readable") and item.get("needs_search")]
                    search_context = {}
                    if search_questions:
                        self._signals.stage.emit("Searching the web...")
                        if not self.settings.get("search_enabled"):
                            raise WebSearchError("This question needs current information, but web search is disabled in Settings.")
                        search = LangSearchClient(self.settings.get("langsearch_api_key"), timeout=min(self.settings.get("timeout"), 25))
                        try:
                            responses = await asyncio.gather(*(
                                search.search(item["search_query"]) for item in search_questions))
                        finally:
                            await search.close()
                        for item, response in zip(search_questions, responses):
                            search_context[item["id"]] = response.results
                            self.settings.add_search_usage(response.input_tokens, response.output_tokens)
                        self._signals.stage.emit("Sending screenshot...")
                    else:
                        self._signals.stage.emit("Formatting answer...")
                    answer, _ = await client.answer_questions(
                        model, image, questions, search_context,
                        max_tokens=self.settings.get("max_tokens"),
                        disable_thinking=self.settings.get("disable_thinking"),
                        on_stage=self._signals.stage.emit)
                    source_urls = []
                    for results in search_context.values():
                        for result in results:
                            url = result.get("url", "")
                            if url and url not in source_urls:
                                source_urls.append(url)
                    return answer, bool(search_questions), source_urls
                finally:
                    await client.close()

            answer, did_search, source_urls = asyncio.run(do_work())
            total_ms = (time.perf_counter() - request_started) * 1000
            self._signals.result.emit(("answer", (answer, model, (capture_ms, total_ms), did_search, source_urls)))
        except Exception as exc:
            self._signals.result.emit(("error", str(exc)))

    def _refresh_hotkey(self):
        if not self.settings.get("hotkey_enabled"):
            self.hotkey.unregister()
            self.shortcut_action.setChecked(False)
            return
        ok, message = self.hotkey.register(self.settings.get("hotkey"))
        self.shortcut_action.blockSignals(True)
        self.shortcut_action.setChecked(ok)
        self.shortcut_action.setText("Disable shortcut" if ok else "Enable shortcut")
        self.shortcut_action.blockSignals(False)
        log.info("Global shortcut registration: %s", "ready" if ok else "failed")
        if not ok:
            log.warning("Shortcut registration failed: %s", message)
            self.status_label.setText(message)
            self._update_tray_tooltip("Error occurred")

    def _set_shortcut_enabled(self, enabled):
        if enabled:
            ok, message = self.hotkey.register(self.settings.get("hotkey"))
            if not ok:
                self.shortcut_action.blockSignals(True)
                self.shortcut_action.setChecked(False)
                self.shortcut_action.blockSignals(False)
                self.status_label.setText(message)
                return
        else:
            self.hotkey.unregister()
        self.settings.set("hotkey_enabled", enabled)
        self.shortcut_action.setText("Disable shortcut" if enabled else "Enable shortcut")
        self._refresh_page_status()

    def open_settings(self, *_args, initial_tab=0):
        dialog = SettingsDialog(self.settings, self)
        dialog.tabs.setCurrentIndex(initial_tab)
        if dialog.exec():
            self.refresh_models()
            self._refresh_hotkey()
        self._refresh_page_status()

    def _exit_app(self):
        self._save_window_size()
        self.hotkey.unregister()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.tray.hide()
        QApplication.quit()

    def closeEvent(self, event):
        self._save_window_size()
        if self.settings.get("minimize_to_tray") and self.tray.isVisible():
            event.ignore()
            self.hide()
        else:
            self.hotkey.unregister()
            self._pool.shutdown(wait=False, cancel_futures=True)
            event.accept()


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("OneTap AI Settings")
        self.setWindowIcon(QIcon(str(resource_path("icon.png"))))
        self.resize(540, 680)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.tabs = QTabWidget()
        general_page = QWidget()
        general_layout = QVBoxLayout(general_page)
        general_layout.addLayout(form)
        layout.addWidget(self.tabs)
        self.url = QLineEdit(settings.get("server_url"))
        form.addRow("Ollama server URL", self.url)
        self.hotkey = QLineEdit(settings.get("hotkey"))
        form.addRow("Global shortcut", self.hotkey)
        self.tokens = QSpinBox()
        self.tokens.setRange(16, 1024)
        self.tokens.setValue(settings.get("max_tokens"))
        form.addRow("Maximum output tokens", self.tokens)
        self.timeout = QSpinBox()
        self.timeout.setRange(10, 600)
        self.timeout.setValue(settings.get("timeout"))
        form.addRow("Request timeout (seconds)", self.timeout)
        self.maxw = QSpinBox()
        self.maxw.setRange(640, 7680)
        self.maxw.setValue(settings.get("max_image_width"))
        form.addRow("Maximum image width", self.maxw)
        self.maxh = QSpinBox()
        self.maxh.setRange(480, 4320)
        self.maxh.setValue(settings.get("max_image_height"))
        form.addRow("Maximum image height", self.maxh)
        self.checks = {}
        options = [
            ("hotkey_enabled", "Enable global shortcut"),
            ("notifications_enabled", "Show answer notifications"),
            ("disable_thinking", "Disable thinking mode where supported"),
            ("prevent_duplicates", "Prevent duplicate requests"),
            ("minimize_to_tray", "Minimize to system tray"),
            ("remember_model", "Remember selected model"),
            ("search_enabled", "Search the web when current information is needed"),
            ("start_with_windows", "Start with Windows"),
            ("launch_minimized", "Launch minimized"),
        ]
        for key, label in options:
            check = QCheckBox(label)
            check.setChecked(settings.get(key))
            self.checks[key] = check
            form.addRow(check)
        hint = QLabel("The screenshot stays local to Ollama. Only the extracted search query is sent to LangSearch.")
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        general_layout.addWidget(hint)
        buttons = QHBoxLayout()
        save = QPushButton("Save settings")
        save.setObjectName("primary")
        cancel = QPushButton("Cancel")
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        general_layout.addLayout(buttons)
        self.tabs.addTab(general_page, "General")

        web_page = QWidget()
        web_layout = QVBoxLayout(web_page)
        web_form = QFormLayout()
        self.search_key = QLineEdit(settings.get("langsearch_api_key"))
        self.search_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.search_key.setPlaceholderText("Enter your LangSearch API key")
        web_form.addRow("LangSearch API key", self.search_key)
        self.search_status = QLabel("Configured" if settings.get("langsearch_api_key") else "Not configured")
        self.search_status.setObjectName("muted")
        web_form.addRow("Connection status", self.search_status)
        self.search_usage = QLabel(f"OneTap today: {settings.search_usage_today():,} tokens (local total)")
        self.search_usage.setObjectName("muted")
        web_form.addRow("Daily usage", self.search_usage)
        web_layout.addLayout(web_form)
        search_buttons = QHBoxLayout()
        save_key = QPushButton("Save API Key")
        clear_key = QPushButton("Clear API Key")
        test_search = QPushButton("Test Connection")
        for button in (save_key, clear_key, test_search):
            search_buttons.addWidget(button)
        search_buttons.addStretch()
        web_layout.addLayout(search_buttons)
        web_hint = QLabel("LangSearch supplies per-request token usage. The daily figure is OneTap AI's local total; account-wide remaining allowance is shown in the LangSearch dashboard.")
        web_hint.setWordWrap(True)
        web_hint.setObjectName("muted")
        web_layout.addWidget(web_hint)
        web_layout.addStretch()
        self.tabs.addTab(web_page, "Web Search")
        self._search_signals = SearchSettingsSignals(self)
        self._search_signals.finished.connect(self._search_test_finished)
        save_key.clicked.connect(self._save_search_key)
        clear_key.clicked.connect(self._clear_search_key)
        test_search.clicked.connect(self._test_search_connection)
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self._save)

    def _save_search_key(self):
        key = self.search_key.text().strip()
        self.settings.set("langsearch_api_key", key)
        self.search_status.setText("Configured" if key else "Not configured")

    def _clear_search_key(self):
        self.settings.set("langsearch_api_key", "")
        self.search_key.clear()
        self.search_status.setText("Not configured")

    def _test_search_connection(self):
        key = self.search_key.text().strip() or self.settings.get("langsearch_api_key")
        self.search_status.setText("Testing connection...")

        def worker():
            async def run():
                client = LangSearchClient(key, timeout=12)
                try:
                    return await client.search("LangSearch web search API connectivity check", count=1)
                finally:
                    await client.close()
            try:
                response = asyncio.run(run())
                this_request = response.input_tokens + response.output_tokens
                self._search_signals.finished.emit(True, f"Connected | test used {this_request} tokens", this_request)
            except WebSearchError as exc:
                self._search_signals.finished.emit(False, str(exc), 0)
        threading.Thread(target=worker, daemon=True, name="langsearch-test").start()

    def _search_test_finished(self, ok, message, used):
        if ok:
            self.settings.add_search_usage(0, used)
        self.search_status.setText(message)
        self.search_usage.setText(f"OneTap today: {self.settings.search_usage_today():,} tokens (local total)")

    def _save(self):
        self.settings.set("server_url", self.url.text().strip().rstrip("/"))
        self.settings.set("hotkey", self.hotkey.text().strip().lower())
        self.settings.set("max_tokens", self.tokens.value())
        self.settings.set("timeout", self.timeout.value())
        self.settings.set("max_image_width", self.maxw.value())
        self.settings.set("max_image_height", self.maxh.value())
        for key, check in self.checks.items():
            self.settings.set(key, check.isChecked())
        self.accept()
