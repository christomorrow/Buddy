"""Native Buddy interface. Widgets emit intent; services own all side effects."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import html
import json
import math

from PySide6.QtCore import QEvent, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPolygonF, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from buddy.config import Settings, normalize_live_response_instructions
from buddy.permissions import BASIC_TASKS, DEFAULT_ALLOWED_BASIC_TASKS
from buddy import __version__


_STYLE = """
QWidget { background: #10151d; color: #e8edf4; font-family: 'Segoe UI'; font-size: 13px; }
QMainWindow { background: #10151d; }
QLabel { background: transparent; }
QLabel#brand_mark { background: #80e4c3; color: #102d27; border-radius: 20px; font-size: 23px; font-weight: 700; }
QLabel#brand_title { font-size: 25px; font-weight: 650; color: #f5f8fc; }
QLabel#brand_subtitle, QLabel#hint_label { color: #8e9dae; font-size: 12px; }
QLabel#version_label { color: #9fbaae; background: #1b2b26; border-radius: 5px; padding: 3px 7px; font-size: 11px; }
QLabel#status_label { color: #80e4c3; background: #193029; border: 1px solid #2c4b41; border-radius: 12px; padding: 5px 12px; }
QLabel#section_title { font-size: 16px; font-weight: 600; color: #f3f6fa; }
QLabel#download_progress_label { color: #80e4c3; padding: 5px 0; }
QLabel#api_test_status { color: #8e9dae; }
QLabel#api_test_status[state="success"] { color: #80e4c3; }
QLabel#api_test_status[state="error"] { color: #f0a5aa; }
QLabel#api_test_status[state="pending"] { color: #f4d7a0; }
QLabel#api_key_storage_status { color: #8e9dae; }
QLabel#api_key_storage_status[state="saved"], QLabel#api_key_storage_status[state="cleared"] { color: #80e4c3; }
QLabel#api_key_storage_status[state="error"] { color: #f0a5aa; }
QLabel#api_key_storage_status[state="pending"] { color: #f4d7a0; }
QLabel[downloadState="ready"] { color: #80e4c3; }
QLabel[downloadState="error"] { color: #f0a5aa; }
QFrame#surface_card { background: #171e29; border: 1px solid #293342; border-radius: 12px; }
QFrame#approval_card { background: #30291e; border: 1px solid #78613d; border-radius: 10px; }
QLabel#approval_title { color: #f4d7a0; font-size: 15px; font-weight: 600; }
QTextBrowser { background: #171e29; border: none; padding: 10px; selection-background-color: #30574c; }
QTextBrowser#activity_view { background: #171e29; font-size: 12px; }
QPlainTextEdit { background: #111823; border: 1px solid #354154; border-radius: 8px; padding: 10px; selection-background-color: #30574c; }
QPlainTextEdit:focus, QLineEdit:focus, QComboBox:focus { border: 1px solid #80e4c3; }
QPlainTextEdit#approval_details { background: #211e19; border-color: #594b37; color: #e9d5b3; font-family: 'Cascadia Code', 'Consolas'; font-size: 11px; }
QLineEdit, QComboBox { background: #111823; border: 1px solid #354154; border-radius: 6px; padding: 7px 9px; min-height: 18px; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox::down-arrow { image: none; }
QComboBox QAbstractItemView { background: #1b2431; border: 1px solid #354154; selection-background-color: #30574c; }
QPushButton { background: #243042; border: 1px solid #3b4a60; border-radius: 7px; padding: 8px 13px; font-weight: 600; }
QPushButton:hover { background: #304059; border-color: #647790; }
QPushButton:pressed { background: #192334; }
QPushButton:disabled { color: #687688; background: #1b2430; border-color: #2a3443; }
QPushButton#run_button, QPushButton#approve_button { background: #80e4c3; color: #102c25; border-color: #80e4c3; }
QPushButton#run_button:hover, QPushButton#approve_button:hover { background: #a6f0d8; }
QPushButton#run_button:disabled { background: #27443b; color: #6c9587; border-color: #27443b; }
QPushButton#stop_button { color: #f0a5aa; background: #31252c; border-color: #65404b; }
QPushButton#stop_button:hover { background: #4b2c35; }
QPushButton:checked { background: #22473c; color: #9af0d3; border-color: #80e4c3; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: transparent; color: #8e9dae; border-bottom: 2px solid transparent; padding: 12px 22px; font-weight: 600; }
QTabBar::tab:selected { color: #80e4c3; border-bottom-color: #80e4c3; }
QTabBar::tab:hover { color: #e8edf4; }
QGroupBox { background: #171e29; border: 1px solid #293342; border-radius: 10px; margin-top: 16px; padding: 18px 15px 12px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 16px; padding: 0 5px; color: #a6efd7; }
QCheckBox { background: transparent; spacing: 9px; }
QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #556277; border-radius: 4px; background: #111823; }
QCheckBox::indicator:checked { background: #80e4c3; border-color: #80e4c3; image: none; }
QProgressBar { border: none; border-radius: 3px; background: #2b3543; min-height: 6px; max-height: 6px; }
QProgressBar::chunk { background: #80e4c3; border-radius: 3px; }
QProgressBar[downloadProgress="true"] { min-height: 18px; max-height: 18px; border: 1px solid #354154; border-radius: 4px; color: #f3f6fa; text-align: center; }
QProgressBar[downloadProgress="true"]::chunk { background: #376957; border-radius: 3px; }
QScrollArea { border: none; background: #10151d; }
QScrollBar:vertical { background: #141b25; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: #3a475b; min-height: 30px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
QSplitter::handle { background: #10151d; width: 12px; }
"""


def _label(text: str, name: str = "hint_label", wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setObjectName(name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return label


def _button(text: str, name: str, tooltip: str = "") -> QPushButton:
    button = QPushButton(text)
    button.setObjectName(name)
    if tooltip:
        button.setToolTip(tooltip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class SelectionComboBox(QComboBox):
    """Scrolling the page must not silently change a closed selector."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        # Keep the dropdown affordance visible under the dark Windows theme.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#9fbaae" if self.isEnabled() else "#687688"))
        x, y = self.width() - 13, self.height() / 2
        painter.drawPolygon(QPolygonF([QPointF(x - 4, y - 2), QPointF(x + 4, y - 2), QPointF(x, y + 3)]))
        painter.end()

    def wheelEvent(self, event) -> None:
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()

    def setEditable(self, editable: bool) -> None:
        super().setEditable(editable)
        if editable and self.lineEdit():
            self.lineEdit().installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:
        if (watched is self.lineEdit() and event.type() == QEvent.Type.Wheel
                and not self.view().isVisible()):
            event.ignore()
            return True
        return super().eventFilter(watched, event)


def _combo(name: str, choices: list[tuple[str, str]], current: str) -> QComboBox:
    combo = SelectionComboBox()
    combo.setObjectName(name)
    for label, value in choices:
        combo.addItem(label, value)
    index = combo.findData(current)
    combo.setCurrentIndex(max(index, 0))
    return combo


class BuddyWindow(QMainWindow):
    run_requested = Signal(str)
    recording_requested = Signal(bool)
    settings_changed = Signal(object)
    models_refresh_requested = Signal()
    model_download_requested = Signal(str)
    whisper_download_requested = Signal(str)
    workflow_save_requested = Signal(str)
    workflow_run_requested = Signal(str)
    pause_requested = Signal()
    resume_requested = Signal()
    stop_requested = Signal()
    approval_requested = Signal(bool)
    realtime_requested = Signal(bool)
    api_test_requested = Signal(str)
    api_key_clear_requested = Signal()

    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = replace(settings, allowed_basic_tasks=list(settings.allowed_basic_tasks))
        self._building = True
        self._busy = False
        self._recording = False
        self._realtime = False
        self._has_approval = False
        self._api_test_state = "idle"
        self._key_storage_state = "idle"
        self._model_catalogs: dict[str, list[dict]] = {"planner": [], "speech": []}
        self._download_states: dict[str, dict] = {}
        self._download_widgets: dict[str, tuple[QLabel, QProgressBar]] = {}
        self._allowed_task_checkboxes: dict[str, QCheckBox] = {}
        self.setObjectName("buddy_window")
        self.setWindowTitle(f"Buddy {__version__} · Desktop assistant")
        self.resize(1180, 820)
        self.setMinimumSize(850, 680)
        self.setStyleSheet(_STYLE)

        root = QWidget()
        root.setObjectName("root_widget")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(15)
        self.setCentralWidget(root)
        layout.addLayout(self._header())
        self.tabs = QTabWidget()
        self.tabs.setObjectName("main_tabs")
        self.tabs.addTab(self._assistant_tab(), "Assistant")
        self.tabs.addTab(self._settings_tab(), "Settings")
        self.tabs.addTab(self._allowed_tasks_tab(), "Allowed Tasks")
        layout.addWidget(self.tabs, 1)
        layout.addWidget(_label("Your desktop, with you in control.  Review actions · Pause anytime · Stop immediately"))
        self._shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        self._shortcut.activated.connect(self._run_task)
        self._building = False
        self.set_devices([])
        self.set_workflows([])
        self.set_busy(False)
        self._refresh_allowed_summary()
        self._update_guidance_apply_enabled()
        self.set_api_test_state("idle", "API key present · not tested" if self.settings.api_key else "Enter an API key to check the connection.")
        self.set_key_storage_state("idle", "Key available · secure storage status pending" if self.settings.api_key else "No API key entered.")
        self.set_model_catalog([{"name": self.settings.local_model, "installed": False}])
        self.set_whisper_models([{"name": name, "installed": False} for name in (
            "tiny", "tiny.en", "base", "base.en", "small", "small.en", "medium",
            "medium.en", "large-v2", "large-v3", "large-v3-turbo", "turbo", "distil-large-v3")])
        self.append_message("Buddy", "Ready when you are. Record a command or turn on live listening to start tasks by voice. Spoken commands start automatically; typed commands use Run task. Tasks follow your Allowed Tasks settings.")

    def _header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(12)
        mark = _label("b", "brand_mark")
        mark.setFixedSize(42, 42)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(mark)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        title_row = QHBoxLayout()
        title_row.setSpacing(9)
        title_row.addWidget(_label("Buddy", "brand_title"))
        self.version_label = _label(f"v{__version__}", "version_label")
        title_row.addWidget(self.version_label)
        title_row.addStretch()
        titles.addLayout(title_row)
        titles.addWidget(_label("Your desktop assistant", "brand_subtitle"))
        row.addLayout(titles)
        row.addStretch()
        self.status_label = _label("Ready", "status_label")
        self.status_label.setMaximumWidth(330)
        self.status_label.setWordWrap(True)
        row.addWidget(self.status_label)
        self.pause_button = _button("Pause", "pause_button", "Pause until you click Resume. Automatic resume applies only to mouse or keyboard takeover.")
        self.resume_button = _button("Resume", "resume_button", "Continue a paused task now. Mouse or keyboard takeover also resumes after 5 seconds without physical input.")
        self.stop_button = _button("Stop", "stop_button", "Stop automation and voice activity.")
        self.pause_button.clicked.connect(lambda: self.pause_requested.emit())
        self.resume_button.clicked.connect(lambda: self.resume_requested.emit())
        self.stop_button.clicked.connect(lambda: self.stop_requested.emit())
        row.addWidget(self.pause_button)
        row.addWidget(self.resume_button)
        row.addWidget(self.stop_button)
        return row

    def _assistant_tab(self) -> QWidget:
        tab = QWidget()
        tab.setObjectName("assistant_tab")
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 12, 0, 0)
        layout.setSpacing(12)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("assistant_splitter")
        splitter.setChildrenCollapsible(False)

        conversation_card = QFrame()
        conversation_card.setObjectName("surface_card")
        conversation_layout = QVBoxLayout(conversation_card)
        conversation_layout.setContentsMargins(14, 12, 14, 8)
        conversation_layout.addWidget(_label("Conversation", "section_title"))
        self.conversation_view = QTextBrowser()
        self.conversation_view.setObjectName("conversation_view")
        self.conversation_view.setOpenExternalLinks(False)
        conversation_layout.addWidget(self.conversation_view, 1)
        splitter.addWidget(conversation_card)

        sidebar = QWidget()
        sidebar.setMinimumWidth(260)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(12)
        activity_card = QFrame()
        activity_card.setObjectName("surface_card")
        activity_layout = QVBoxLayout(activity_card)
        activity_layout.setContentsMargins(14, 12, 14, 8)
        activity_layout.addWidget(_label("Activity", "section_title"))
        self.activity_view = QTextBrowser()
        self.activity_view.setObjectName("activity_view")
        self.activity_view.setOpenExternalLinks(False)
        self.activity_view.setMinimumHeight(65)
        self.activity_view.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        activity_layout.addWidget(self.activity_view, 1)
        sidebar_layout.addWidget(activity_card, 1)
        sidebar_layout.addWidget(self._workflows_card())
        sidebar.setMinimumHeight(280)
        sidebar_scroll = QScrollArea()
        sidebar_scroll.setObjectName("activity_workflows_scroll")
        sidebar_scroll.setWidgetResizable(True)
        sidebar_scroll.setMinimumWidth(260)
        sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sidebar_scroll.setWidget(sidebar)
        splitter.addWidget(sidebar_scroll)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([760, 300])
        layout.addWidget(splitter, 1)

        self.approval_card = QFrame()
        self.approval_card.setObjectName("approval_card")
        approval_layout = QVBoxLayout(self.approval_card)
        approval_layout.setContentsMargins(14, 12, 14, 12)
        approval_layout.setSpacing(7)
        approval_top = QHBoxLayout()
        self.approval_title = _label("Review next action", "approval_title")
        approval_top.addWidget(self.approval_title, 1)
        self.reject_button = _button("Reject", "reject_button")
        self.approve_button = _button("Allow action", "approve_button")
        self.reject_button.clicked.connect(lambda: self._answer_approval(False))
        self.approve_button.clicked.connect(lambda: self._answer_approval(True))
        approval_top.addWidget(self.reject_button)
        approval_top.addWidget(self.approve_button)
        approval_layout.addLayout(approval_top)
        self.approval_explanation = _label("", "approval_explanation", True)
        approval_layout.addWidget(self.approval_explanation)
        self.approval_details = QPlainTextEdit()
        self.approval_details.setObjectName("approval_details")
        self.approval_details.setReadOnly(True)
        self.approval_details.setFixedHeight(76)
        approval_layout.addWidget(self.approval_details)
        self.approval_card.hide()
        layout.addWidget(self.approval_card)

        voice_row = QHBoxLayout()
        voice_row.setSpacing(8)
        self.record_button = _button("Record", "record_button", "Record one command. Stop recording to transcribe and run it with your action approval settings.")
        self.record_button.setFixedWidth(130)
        self.record_button.setCheckable(True)
        self.record_button.toggled.connect(self._record_toggled)
        self.live_button = _button("Live listening", "live_button", "Listen continuously with local Whisper or OpenAI Realtime. Tasks still follow your action approval settings.")
        self.live_button.setFixedWidth(160)
        self.live_button.setCheckable(True)
        self.live_button.toggled.connect(self._live_toggled)
        self.voice_provider_combo = _combo("voice_provider_combo", [("Local Whisper", "local"), ("Cloud transcription", "cloud"), ("OpenAI Realtime", "realtime")], self.settings.voice_provider)
        self.voice_provider_combo.setMinimumWidth(165)
        self.voice_provider_combo.setMaximumWidth(205)
        self.voice_provider_combo.currentIndexChanged.connect(self._main_voice_changed)
        self.microphone_combo = SelectionComboBox()
        self.microphone_combo.setObjectName("microphone_combo")
        self.microphone_combo.setMinimumWidth(160)
        self.microphone_combo.setMaximumWidth(260)
        self.microphone_combo.currentIndexChanged.connect(self._main_mic_changed)
        self.level_bar = QProgressBar()
        self.level_bar.setObjectName("microphone_level")
        self.level_bar.setRange(0, 100)
        self.level_bar.setValue(0)
        self.level_bar.setTextVisible(False)
        self.level_bar.setFixedWidth(54)
        voice_row.addWidget(self.record_button)
        voice_row.addWidget(self.live_button)
        voice_row.addWidget(self.voice_provider_combo)
        voice_row.addWidget(self.microphone_combo, 1)
        voice_row.addStretch()
        voice_row.addWidget(self.level_bar)
        layout.addLayout(voice_row)

        composer_row = QHBoxLayout()
        composer_row.setSpacing(10)
        self.task_input = QPlainTextEdit()
        self.task_input.setObjectName("task_input")
        self.task_input.setPlaceholderText("What would you like Buddy to do?  e.g. Open Notepad and write a shopping list")
        self.task_input.setMinimumHeight(82)
        self.task_input.setMaximumHeight(108)
        self.task_input.textChanged.connect(self._update_run_enabled)
        composer_row.addWidget(self.task_input, 1)
        run_column = QVBoxLayout()
        run_column.setSpacing(5)
        self.run_button = _button("Run task  →", "run_button", "Run the command in the task box. Shortcut: Ctrl+Enter.")
        self.run_button.setMinimumHeight(43)
        self.run_button.setMinimumWidth(126)
        self.run_button.clicked.connect(self._run_task)
        run_column.addWidget(self.run_button)
        shortcut_label = _label("Ctrl + Enter")
        shortcut_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        run_column.addWidget(shortcut_label)
        run_column.addStretch()
        composer_row.addLayout(run_column)
        layout.addLayout(composer_row)
        return tab

    def _workflows_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("surface_card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)
        layout.addWidget(_label("Workflows", "section_title"))
        layout.addWidget(_label("Save a task you want to repeat.", wrap=True))
        self.workflow_name_input = QLineEdit()
        self.workflow_name_input.setObjectName("workflow_name_input")
        self.workflow_name_input.setPlaceholderText("Name this workflow")
        self.workflow_save_button = _button("Save", "workflow_save_button", "Save the last task using this workflow name.")
        self.workflow_save_button.clicked.connect(self._save_workflow)
        self.workflow_name_input.textChanged.connect(lambda text: self.workflow_save_button.setEnabled(bool(text.strip())))
        self.workflow_name_input.returnPressed.connect(self._save_workflow)
        self.workflow_save_button.setEnabled(False)
        save_row = QHBoxLayout()
        save_row.setSpacing(8)
        save_row.addWidget(self.workflow_name_input, 1)
        save_row.addWidget(self.workflow_save_button)
        layout.addLayout(save_row)
        self.workflow_combo = SelectionComboBox()
        self.workflow_combo.setObjectName("workflow_combo")
        self.workflow_run_button = _button("Replay", "workflow_run_button", "Run the selected saved workflow.")
        self.workflow_run_button.clicked.connect(self._run_workflow)
        replay_row = QHBoxLayout()
        replay_row.setSpacing(8)
        replay_row.addWidget(self.workflow_combo, 1)
        replay_row.addWidget(self.workflow_run_button)
        layout.addLayout(replay_row)
        card.setMinimumHeight(160)
        return card

    def _settings_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setObjectName("settings_scroll")
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("settings_tab")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 12, 10, 12)
        layout.setSpacing(12)
        layout.addWidget(_label("Make Buddy work your way", "section_title"))
        layout.addWidget(_label("Changes apply immediately. Choose values from the dropdowns; scrolling the page leaves them unchanged.", wrap=True))
        self.download_progress_label = _label("", "download_progress_label", True)
        self.download_progress_label.hide()
        layout.addWidget(self.download_progress_label)

        planner_box = QGroupBox("Task planning")
        planner_box.setObjectName("planner_settings_group")
        planner = QVBoxLayout(planner_box)
        planner.setSpacing(9)
        self.planner_provider_combo = _combo("planner_provider_combo", [("Local · Ollama", "local"), ("Cloud · OpenAI", "cloud"), ("Hybrid · local with cloud help", "hybrid")], self.settings.planner_provider)
        planner.addLayout(self._field("Planner", self.planner_provider_combo))
        planner.addWidget(_label("Local uses your downloaded model. Hybrid lets the controller request cloud help for tasks that need it.", wrap=True))
        self.ollama_url_input = self._line("ollama_url_input", self.settings.ollama_url)
        self.ollama_url_input.setReadOnly(True)
        self.ollama_url_input.setToolTip("Buddy manages its bundled Ollama runtime and private model storage.")
        planner.addLayout(self._field("Local runtime", self.ollama_url_input))
        self.local_model_combo = SelectionComboBox()
        self.local_model_combo.setObjectName("local_model_combo")
        self.local_model_combo.setEditable(True)
        self.local_model_combo.addItem(self.settings.local_model, self.settings.local_model)
        self.local_model_combo.setCurrentText(self.settings.local_model)
        local_row = QHBoxLayout()
        local_row.addWidget(self.local_model_combo, 1)
        self.models_refresh_button = _button("Refresh", "models_refresh_button")
        self.model_download_button = _button("Download model", "model_download_button")
        self.models_refresh_button.clicked.connect(lambda: self.models_refresh_requested.emit())
        self.model_download_button.clicked.connect(self._download_model)
        local_row.addWidget(self.models_refresh_button)
        local_row.addWidget(self.model_download_button)
        planner.addLayout(self._field("Local model", local_row))
        planner.addWidget(_label("All downloaded models are listed. Enter another Ollama tag to download it.", wrap=True))
        self.planner_model_detail = _label("", "planner_model_detail", True)
        planner.addWidget(self.planner_model_detail)
        self.runtime_status_label = _label("Bundled local runtime · checking availability", "runtime_status_label", True)
        planner.addWidget(self.runtime_status_label)
        planner.addLayout(self._download_controls("runtime"))
        planner.addLayout(self._download_controls("planner"))
        self.cloud_model_input = self._line("cloud_model_input", self.settings.cloud_model)
        planner.addLayout(self._field("Cloud task model", self.cloud_model_input))
        self.max_steps_combo = SelectionComboBox()
        self.max_steps_combo.setObjectName("max_steps_combo")
        step_values = list(range(1, 51))
        if self.settings.max_steps > 0 and self.settings.max_steps not in step_values:
            step_values.append(self.settings.max_steps)
            step_values.sort()
        for value in step_values:
            self.max_steps_combo.addItem(str(value), value)
        self.max_steps_combo.setCurrentIndex(max(0, self.max_steps_combo.findData(self.settings.max_steps)))
        planner.addLayout(self._field("Steps per task", self.max_steps_combo))
        layout.addWidget(planner_box)

        cloud_box = QGroupBox("OpenAI connection")
        cloud_box.setObjectName("cloud_settings_group")
        cloud = QVBoxLayout(cloud_box)
        self.api_key_input = self._line("api_key_input", self.settings.api_key)
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText("Paste your API key · saved securely")
        self.api_key_input.setClearButtonEnabled(True)
        self.api_key_input.setToolTip("Saved securely for this Windows account. Clear the field to remove the saved key.")
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key_input, 1)
        self.show_key_checkbox = QCheckBox("Show")
        self.show_key_checkbox.setObjectName("show_key_checkbox")
        self.show_key_checkbox.toggled.connect(lambda visible: self.api_key_input.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password))
        key_row.addWidget(self.show_key_checkbox)
        self.api_test_button = _button("Test API", "api_test_button", "Check credentials and model listings without running paid inference.")
        self.api_test_button.clicked.connect(self._test_api)
        key_row.addWidget(self.api_test_button)
        self.api_key_clear_button = _button("Remove saved key", "api_key_clear_button", "Remove the Windows saved key, including a credential that could not be loaded.")
        self.api_key_clear_button.clicked.connect(self._remove_saved_key)
        key_row.addWidget(self.api_key_clear_button)
        cloud.addLayout(self._field("API key", key_row))
        cloud.addWidget(_label("Keys are saved securely for your Windows account and kept across upgrades. Clear the field to remove the saved key. If it could not be loaded, use Remove saved key.", "api_key_storage_hint", True))
        self.api_key_storage_status_label = _label("", "api_key_storage_status", True)
        cloud.addWidget(self.api_key_storage_status_label)
        self.api_test_status_label = _label("", "api_test_status", True)
        cloud.addWidget(self.api_test_status_label)
        cloud.addWidget(_label("The test checks credentials and whether your chosen models are listed. It does not test paid inference or available credits.", wrap=True))
        cloud.addWidget(_label("Used for cloud planning, cloud transcription, and Realtime voice. Cloud requests send the task and relevant context to OpenAI.", wrap=True))
        layout.addWidget(cloud_box)

        voice_box = QGroupBox("Voice and microphone")
        voice_box.setObjectName("voice_settings_group")
        voice = QVBoxLayout(voice_box)
        voice.setSpacing(9)
        self.settings_voice_provider_combo = _combo("settings_voice_provider_combo", [("Local Whisper", "local"), ("Cloud transcription", "cloud"), ("OpenAI Realtime", "realtime")], self.settings.voice_provider)
        voice.addLayout(self._field("Voice provider", self.settings_voice_provider_combo))
        self.settings_microphone_combo = SelectionComboBox()
        self.settings_microphone_combo.setObjectName("settings_microphone_combo")
        voice.addLayout(self._field("Microphone", self.settings_microphone_combo))
        self.whisper_model_combo = SelectionComboBox()
        self.whisper_model_combo.setObjectName("whisper_model_combo")
        self.whisper_model_combo.setEditable(True)
        self.whisper_model_combo.addItems(["small.en", "medium.en", "large-v3"])
        self.whisper_model_combo.setCurrentText(self.settings.whisper_model)
        whisper_row = QHBoxLayout()
        whisper_row.addWidget(self.whisper_model_combo, 1)
        self.whisper_download_button = _button("Download Whisper", "whisper_download_button")
        self.whisper_download_button.clicked.connect(self._download_whisper)
        whisper_row.addWidget(self.whisper_download_button)
        voice.addLayout(self._field("Local speech model", whisper_row))
        self.speech_model_detail = _label("", "speech_model_detail", True)
        voice.addWidget(self.speech_model_detail)
        voice.addLayout(self._download_controls("speech"))
        self.whisper_device_combo = _combo("whisper_device_combo", [("CPU", "cpu"), ("CUDA · NVIDIA GPU", "cuda")], self.settings.whisper_device)
        voice.addLayout(self._field("Local speech device", self.whisper_device_combo))
        voice.addWidget(_label("Try small.en for a quick English test; choose large-v3 to test higher local accuracy and multiple languages. CUDA requires a compatible NVIDIA setup.", wrap=True))
        self.transcription_model_input = self._line("transcription_model_input", self.settings.transcription_model)
        voice.addLayout(self._field("Cloud transcription", self.transcription_model_input))
        self.realtime_model_input = self._line("realtime_model_input", self.settings.realtime_model)
        voice.addLayout(self._field("Realtime model", self.realtime_model_input))
        self.realtime_voice_input = self._line("realtime_voice_input", self.settings.realtime_voice)
        voice.addLayout(self._field("Realtime voice", self.realtime_voice_input))
        self.live_response_instructions_input = QPlainTextEdit(self.settings.live_response_instructions)
        self.live_response_instructions_input.setObjectName("live_response_instructions_input")
        self.live_response_instructions_input.setPlaceholderText("How should Buddy reply during Live listening?")
        self.live_response_instructions_input.setMinimumHeight(76)
        self.live_response_instructions_input.setMaximumHeight(90)
        guidance_row = QHBoxLayout()
        guidance_row.addWidget(self.live_response_instructions_input, 1)
        self.live_guidance_apply_button = _button("Apply guidance", "live_guidance_apply_button", "Save this guidance. Restart Live listening or start a new task to use it.")
        self.live_guidance_apply_button.clicked.connect(self._apply_live_guidance)
        guidance_row.addWidget(self.live_guidance_apply_button)
        voice.addLayout(self._field("Live response guidance", guidance_row))
        voice.addWidget(_label("Guides Realtime conversation and spoken task replies. Apply to save, then restart Live listening or start a new task to use changes. Up to 4,000 characters.", "live_response_guidance_hint", True))
        self.live_response_instructions_input.textChanged.connect(self._update_guidance_apply_enabled)
        self.language_input = self._line("language_input", self.settings.language)
        voice.addLayout(self._field("Speech language", self.language_input))
        voice.addWidget(_label("Spoken commands run automatically after transcription. Local live listening and OpenAI Realtime accept tasks by voice; cloud transcription uses Record / Stop. Tasks follow your action approval settings. Use Run task for typed commands.", wrap=True))
        self.speak_replies_checkbox = self._check("speak_replies_checkbox", "Speak Buddy's replies", self.settings.speak_replies)
        voice.addWidget(self.speak_replies_checkbox)
        self.voice_echo_guard_checkbox = self._check("voice_echo_guard_checkbox", "Speaker echo protection", self.settings.voice_echo_guard)
        voice.addWidget(self.voice_echo_guard_checkbox)
        voice.addWidget(_label("Mute the microphone while Buddy speaks and for a short time afterward. Turn this off when using a headset if you want to interrupt Buddy.", "voice_echo_guard_hint", True))
        layout.addWidget(voice_box)

        control_box = QGroupBox("Desktop control")
        control_box.setObjectName("control_settings_group")
        controls = QVBoxLayout(control_box)
        controls.setSpacing(12)
        self.preview_actions_checkbox = self._check("preview_actions_checkbox", "Always ask before every action", self.settings.preview_actions)
        self.pause_on_input_checkbox = self._check("pause_on_input_checkbox", "Pause on my mouse or keyboard input; resume after 5 idle seconds", self.settings.pause_on_input)
        self.share_screenshots_checkbox = self._check("share_screenshots_checkbox", "Allow screenshots to be shared with cloud planning", self.settings.share_screenshots)
        controls.addWidget(self.preview_actions_checkbox)
        controls.addWidget(self.pause_on_input_checkbox)
        controls.addWidget(_label("After you take over, Buddy waits for 5 seconds with no physical mouse or keyboard input, observes the desktop again, then resumes. Manual Pause and approval requests wait for you.", "pause_on_input_hint", True))
        controls.addWidget(self.share_screenshots_checkbox)
        controls.addWidget(_label("Screenshots can contain visible personal information. Leave sharing off when text and window details are sufficient.", wrap=True))
        layout.addWidget(control_box)
        layout.addWidget(_label(f"Buddy v{__version__} · Native Windows desktop assistant", "about_label"))
        layout.addStretch()
        scroll.setWidget(content)

        self.planner_provider_combo.currentIndexChanged.connect(self._emit_settings)
        self.whisper_device_combo.currentIndexChanged.connect(self._emit_settings)
        self.local_model_combo.currentTextChanged.connect(self._planner_model_changed)
        self.whisper_model_combo.currentTextChanged.connect(self._speech_model_changed)
        self.api_key_input.textChanged.connect(self._api_key_changed)
        self.max_steps_combo.currentIndexChanged.connect(self._emit_settings)
        self.settings_voice_provider_combo.currentIndexChanged.connect(self._settings_voice_changed)
        self.settings_microphone_combo.currentIndexChanged.connect(self._settings_mic_changed)
        for line in [self.ollama_url_input, self.cloud_model_input, self.api_key_input, self.transcription_model_input, self.realtime_model_input, self.realtime_voice_input, self.language_input]:
            line.editingFinished.connect(self._emit_settings)
        self.preview_actions_checkbox.toggled.connect(self._settings_preview_changed)
        for checkbox in [self.speak_replies_checkbox, self.voice_echo_guard_checkbox, self.pause_on_input_checkbox, self.share_screenshots_checkbox]:
            checkbox.toggled.connect(self._emit_settings)
        return scroll

    def _allowed_tasks_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setObjectName("allowed_tasks_scroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("allowed_tasks_tab")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 12, 10, 12)
        layout.setSpacing(12)
        layout.addWidget(_label("Tasks Buddy can run without asking", "section_title"))
        layout.addWidget(_label("Choose the basic tasks you want to allow. Unchecked tasks and actions outside this list need approval. Changes apply to the next action.", "allowed_tasks_intro", True))

        review_card = QFrame()
        review_card.setObjectName("surface_card")
        review_layout = QVBoxLayout(review_card)
        review_layout.setContentsMargins(15, 12, 15, 12)
        review_layout.setSpacing(7)
        self.allowed_preview_checkbox = self._check("allowed_preview_checkbox", "Always ask before every action", self.settings.preview_actions)
        self.allowed_preview_checkbox.toggled.connect(self._allowed_preview_changed)
        review_layout.addWidget(self.allowed_preview_checkbox)
        self.allowed_tasks_summary_label = _label("", "allowed_tasks_summary", True)
        review_layout.addWidget(self.allowed_tasks_summary_label)
        layout.addWidget(review_card)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        selected = set(self.settings.allowed_basic_tasks)
        for index, task in enumerate(BASIC_TASKS):
            card = QFrame()
            card.setObjectName("surface_card")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 11, 14, 11)
            card_layout.setSpacing(6)
            checkbox = self._check("allowed_task_" + task.id, task.label, task.id in selected)
            checkbox.setProperty("taskId", task.id)
            checkbox.setToolTip(task.description)
            checkbox.toggled.connect(self._emit_settings)
            self._allowed_task_checkboxes[task.id] = checkbox
            card_layout.addWidget(checkbox)
            card_layout.addWidget(_label(task.description, "allowed_task_description", True))
            card_layout.addStretch()
            grid.addWidget(card, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)

        actions = QHBoxLayout()
        self.allowed_defaults_button = _button("Restore default permissions", "allowed_defaults_button", "Restore the standard checklist and turn off Always ask before every action.")
        self.allowed_clear_button = _button("Clear checklist", "allowed_clear_button", "Remove every basic task from the no-approval list.")
        self.allowed_defaults_button.clicked.connect(self._restore_allowed_defaults)
        self.allowed_clear_button.clicked.connect(lambda: self._set_allowed_tasks([]))
        actions.addWidget(self.allowed_defaults_button)
        actions.addWidget(self.allowed_clear_button)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addWidget(_label("This list never permits sending messages, purchases, deleting files, overwriting files, or unrestricted typing without approval.", "allowed_tasks_boundary", True))
        layout.addStretch()
        scroll.setWidget(content)
        return scroll

    def _checked_basic_tasks(self) -> list[str]:
        return [task.id for task in BASIC_TASKS if self._allowed_task_checkboxes[task.id].isChecked()]

    def _refresh_allowed_summary(self) -> None:
        if self.preview_actions_checkbox.isChecked():
            text = "Every desktop action will be reviewed, including checked basic tasks."
        else:
            count = len(self._checked_basic_tasks())
            text = (f"{count} basic tasks are allowed without approval. Other actions still require review."
                    if count else "No basic tasks are allowed without approval.")
        self.allowed_tasks_summary_label.setText(text)

    def _settings_preview_changed(self, checked: bool) -> None:
        if self._building:
            return
        blocked = self.allowed_preview_checkbox.blockSignals(True)
        self.allowed_preview_checkbox.setChecked(checked)
        self.allowed_preview_checkbox.blockSignals(blocked)
        self._emit_settings()

    def _allowed_preview_changed(self, checked: bool) -> None:
        if self._building:
            return
        blocked = self.preview_actions_checkbox.blockSignals(True)
        self.preview_actions_checkbox.setChecked(checked)
        self.preview_actions_checkbox.blockSignals(blocked)
        self._emit_settings()

    def _set_allowed_tasks(self, task_ids: list[str]) -> None:
        selected = set(task_ids)
        for task_id, checkbox in self._allowed_task_checkboxes.items():
            blocked = checkbox.blockSignals(True)
            checkbox.setChecked(task_id in selected)
            checkbox.blockSignals(blocked)
        self._emit_settings()

    def _restore_allowed_defaults(self) -> None:
        for checkbox in (self.preview_actions_checkbox, self.allowed_preview_checkbox):
            blocked = checkbox.blockSignals(True)
            checkbox.setChecked(False)
            checkbox.blockSignals(blocked)
        self._set_allowed_tasks(list(DEFAULT_ALLOWED_BASIC_TASKS))

    @staticmethod
    def _line(name: str, value: str) -> QLineEdit:
        line = QLineEdit(value)
        line.setObjectName(name)
        return line

    @staticmethod
    def _check(name: str, label: str, checked: bool) -> QCheckBox:
        checkbox = QCheckBox(label)
        checkbox.setObjectName(name)
        checkbox.setChecked(checked)
        return checkbox

    @staticmethod
    def _field(label: str, control: QWidget | QHBoxLayout) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(12)
        caption = _label(label, "field_label")
        caption.setFixedWidth(160)
        row.addWidget(caption)
        if isinstance(control, QWidget):
            row.addWidget(control, 1)
        else:
            row.addLayout(control, 1)
        return row

    def _download_controls(self, kind: str) -> QVBoxLayout:
        row = QVBoxLayout()
        row.setSpacing(6)
        status = _label("", f"{kind}_download_status", True)
        progress = QProgressBar()
        progress.setObjectName(f"{kind}_download_progress_bar")
        progress.setProperty("downloadProgress", True)
        progress.setRange(0, 100)
        progress.setValue(0)
        progress.setTextVisible(True)
        progress.setFormat("%p%")
        status.hide()
        progress.hide()
        row.addWidget(status)
        row.addWidget(progress)
        self._download_widgets[kind] = (status, progress)
        return row

    @staticmethod
    def _combo_tag(combo: QComboBox) -> str:
        text = combo.currentText().strip()
        index = combo.currentIndex()
        if index >= 0 and text == combo.itemText(index).strip():
            value = combo.itemData(index)
            if isinstance(value, str):
                return value
        return text

    def _planner_model_changed(self, *_args) -> None:
        self._update_model_detail("planner")
        self._emit_settings()

    def _speech_model_changed(self, *_args) -> None:
        self._update_model_detail("speech")
        self._emit_settings()

    def _api_key_changed(self, text: str) -> None:
        if self._building:
            return
        self.set_api_test_state("idle", "Key changed · test this connection" if text.strip() else "Enter an API key to check the connection.")
        self.set_key_storage_state("pending", "Saving key securely…" if text.strip() else "Removing saved key…")
        self._emit_settings()

    def _guidance_text(self) -> str:
        return normalize_live_response_instructions(self.live_response_instructions_input.toPlainText())

    def _update_guidance_apply_enabled(self) -> None:
        self.live_guidance_apply_button.setEnabled(self._guidance_text() != self.settings.live_response_instructions)

    def _apply_live_guidance(self) -> None:
        text = self._guidance_text()
        if self.live_response_instructions_input.toPlainText() != text:
            self.live_response_instructions_input.setPlainText(text)
        self._emit_settings()

    def _remove_saved_key(self) -> None:
        self.api_key_input.clear()
        self.set_api_test_state("idle", "Enter an API key to check the connection.")
        self.set_key_storage_state("pending", "Removing saved key…")
        # An unreadable saved credential leaves the field empty, so textChanged
        # alone cannot express the user's explicit removal request.
        self.api_key_clear_requested.emit()

    def _test_api(self) -> None:
        key = self.api_key_input.text().strip()
        if not key or self._api_test_state == "pending":
            return
        self._emit_settings()
        self.set_api_test_state("pending", "Checking credentials and selected model listings…")
        self.api_test_requested.emit(key)

    def set_api_test_state(self, state: str, message: str) -> None:
        state = {"failure": "error", "failed": "error"}.get(state, state)
        if state not in {"idle", "pending", "success", "error"}:
            state = "idle"
        self._api_test_state = state
        key = self.api_key_input.text().strip()
        self.api_test_button.setVisible(bool(key))
        self.api_test_button.setEnabled(bool(key) and state != "pending")
        self.api_test_button.setText("Testing…" if state == "pending" else "Test API")
        safe_message = str(message).replace(key, "[API key]") if key else str(message)
        self.api_test_status_label.setText(safe_message)
        self.api_test_status_label.setProperty("state", state)
        self.api_test_status_label.style().unpolish(self.api_test_status_label)
        self.api_test_status_label.style().polish(self.api_test_status_label)

    def set_key_storage_state(self, state: str, message: str) -> None:
        """Storage feedback is independent of the read-only API connection test."""
        if state not in {"idle", "pending", "saved", "cleared", "error"}:
            state = "idle"
        self._key_storage_state = state
        key = self.api_key_input.text().strip()
        text = str(message).replace(key, "[API key]") if key else str(message)
        self.api_key_storage_status_label.setText(text)
        self.api_key_storage_status_label.setProperty("state", state)
        self.api_key_storage_status_label.style().unpolish(self.api_key_storage_status_label)
        self.api_key_storage_status_label.style().polish(self.api_key_storage_status_label)

    @staticmethod
    def _byte_size(value: float) -> str:
        value = max(0, float(value))
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1000 or unit == "TB":
                return f"{value:.1f} {unit}" if unit != "B" else f"{value:.0f} B"
            value /= 1000
        return ""

    def _populate_model_combo(self, kind: str) -> None:
        combo = self.local_model_combo if kind == "planner" else self.whisper_model_combo
        current = self._combo_tag(combo)
        blocked = combo.blockSignals(True)
        combo.clear()
        seen = set()
        for model in self._model_catalogs[kind]:
            name = str(model.get("name", "")).strip()
            if not name or name in seen:
                continue
            seen.add(name)
            state = "Downloading" if model.get("downloading") else "Ready" if model.get("installed") else "Not downloaded"
            combo.addItem(f"{name}  · {state}", name)
            details = []
            if model.get("recommended"):
                details.append("Recommended")
            if model.get("size_bytes"):
                details.append(self._byte_size(model["size_bytes"]))
            if model.get("description"):
                details.append(str(model["description"]))
            combo.setItemData(combo.count() - 1, " · ".join(details), Qt.ItemDataRole.ToolTipRole)
        index = combo.findData(current)
        if index >= 0:
            combo.setCurrentIndex(index)
        else:
            combo.setCurrentText(current)
        combo.blockSignals(blocked)
        self._update_model_detail(kind)

    def _update_model_detail(self, kind: str) -> None:
        combo = self.local_model_combo if kind == "planner" else self.whisper_model_combo
        label = self.planner_model_detail if kind == "planner" else self.speech_model_detail
        selected = self._combo_tag(combo)
        model = next((item for item in self._model_catalogs[kind] if str(item.get("name", "")) == selected), {})
        parts = []
        if model.get("recommended"):
            parts.append("Recommended")
        if model.get("size_bytes"):
            parts.append(self._byte_size(model["size_bytes"]))
        if model.get("description"):
            parts.append(str(model["description"]))
        label.setText(" · ".join(parts))
        label.setVisible(bool(parts))

    def set_model_catalog(self, models: list[dict]) -> None:
        self._model_catalogs["planner"] = [dict(model) for model in models]
        self._merge_active_download("planner")
        self._populate_model_combo("planner")

    def set_whisper_models(self, models: list[dict]) -> None:
        self._model_catalogs["speech"] = [dict(model) for model in models]
        self._merge_active_download("speech")
        self._populate_model_combo("speech")

    def _merge_active_download(self, kind: str) -> None:
        download = self._download_states.get(kind, {})
        if download.get("state") == "downloading":
            name = str(download.get("model", ""))
            for row in self._model_catalogs[kind]:
                if str(row.get("name", "")) == name:
                    row["downloading"] = True

    def set_runtime_status(self, text: str) -> None:
        self.runtime_status_label.setText(str(text))

    def set_download_state(self, payload: dict) -> None:
        kind = str(payload.get("kind", "planner"))
        if kind not in self._download_widgets:
            return
        state = str(payload.get("state", "downloading"))
        if state not in {"downloading", "ready", "error"}:
            return
        self._download_states[kind] = dict(payload)
        label, progress = self._download_widgets[kind]
        model = str(payload.get("model", "")).strip()
        message = str(payload.get("status", "")).strip()
        heading = "Local runtime" if kind == "runtime" else "Task model" if kind == "planner" else "Speech model"
        status_text = " · ".join(part for part in (heading, model, message or {"downloading": "Downloading", "ready": "Ready", "error": "Download failed"}[state]) if part)
        total = payload.get("total")
        completed = payload.get("completed")
        percent = payload.get("percent")
        try:
            if total is not None and float(total) > 0 and completed is not None:
                percent = 100 * float(completed) / float(total)
                status_text += f" · {self._byte_size(completed)} / {self._byte_size(total)}"
            percent = float(percent) if percent is not None else None
            if percent is not None and not math.isfinite(percent):
                percent = None
        except (TypeError, ValueError, OverflowError):
            percent = None
        if state == "downloading" and percent is None:
            progress.setRange(0, 0)
            progress.setFormat("Downloading")
        else:
            progress.setRange(0, 100)
            progress.setValue(100 if state == "ready" else round(max(0, min(100, percent or 0))))
            progress.setFormat("Complete · 100%" if state == "ready" else "Failed" if state == "error" else "%p%")
        label.setText(status_text)
        label.setProperty("downloadState", state)
        label.style().unpolish(label)
        label.style().polish(label)
        label.show()
        progress.show()
        if kind == "runtime":
            self.set_runtime_status(message or {"downloading": "Preparing bundled runtime", "ready": "Bundled runtime ready", "error": "Bundled runtime needs attention"}[state])
        else:
            button = self.model_download_button if kind == "planner" else self.whisper_download_button
            button.setEnabled(state != "downloading")
            button.setText("Downloading…" if state == "downloading" else "Download model" if kind == "planner" else "Download Whisper")
            if model and not any(str(row.get("name", "")) == model for row in self._model_catalogs[kind]):
                self._model_catalogs[kind].append({"name": model, "installed": False})
            for row in self._model_catalogs[kind]:
                if str(row.get("name", "")) == model:
                    row["downloading"] = state == "downloading"
                    if state == "ready":
                        row["installed"] = True
            self._populate_model_combo(kind)

    def _emit_settings(self, *_args) -> None:
        if self._building:
            return
        updated = replace(
            self.settings,
            planner_provider=self.planner_provider_combo.currentData(),
            ollama_url=self.ollama_url_input.text().strip(),
            local_model=self._combo_tag(self.local_model_combo),
            cloud_model=self.cloud_model_input.text().strip(),
            api_key=self.api_key_input.text().strip(),
            voice_provider=self.voice_provider_combo.currentData(),
            whisper_model=self._combo_tag(self.whisper_model_combo),
            whisper_device=self.whisper_device_combo.currentData(),
            transcription_model=self.transcription_model_input.text().strip(),
            realtime_model=self.realtime_model_input.text().strip(),
            realtime_voice=self.realtime_voice_input.text().strip(),
            live_response_instructions=self._guidance_text(),
            microphone=self.microphone_combo.currentData() if self.microphone_combo.currentData() is not None else -1,
            language=self.language_input.text().strip(),
            speak_replies=self.speak_replies_checkbox.isChecked(),
            voice_echo_guard=self.voice_echo_guard_checkbox.isChecked(),
            preview_actions=self.preview_actions_checkbox.isChecked(),
            allowed_basic_tasks=self._checked_basic_tasks(),
            pause_on_input=self.pause_on_input_checkbox.isChecked(),
            share_screenshots=self.share_screenshots_checkbox.isChecked(),
            max_steps=int(self.max_steps_combo.currentData()),
        )
        if updated != self.settings:
            self.settings = updated
            self.settings_changed.emit(replace(updated, allowed_basic_tasks=list(updated.allowed_basic_tasks)))
        self._refresh_allowed_summary()
        self._update_guidance_apply_enabled()

    def closeEvent(self, event) -> None:
        # Apply edits even if the user closes without leaving the input field.
        self._emit_settings()
        super().closeEvent(event)

    def _sync_combo(self, target: QComboBox, source: QComboBox) -> None:
        was_blocked = target.blockSignals(True)
        target.setCurrentIndex(target.findData(source.currentData()))
        target.blockSignals(was_blocked)

    def _main_voice_changed(self, *_args) -> None:
        if self._building:
            return
        self._sync_combo(self.settings_voice_provider_combo, self.voice_provider_combo)
        self._emit_settings()

    def _settings_voice_changed(self, *_args) -> None:
        if self._building:
            return
        self._sync_combo(self.voice_provider_combo, self.settings_voice_provider_combo)
        self._emit_settings()

    def _main_mic_changed(self, *_args) -> None:
        if self._building:
            return
        self._sync_combo(self.settings_microphone_combo, self.microphone_combo)
        self._emit_settings()

    def _settings_mic_changed(self, *_args) -> None:
        if self._building:
            return
        self._sync_combo(self.microphone_combo, self.settings_microphone_combo)
        self._emit_settings()

    def _run_task(self) -> None:
        if self._busy:
            return
        task = self.task_input.toPlainText().strip()
        if task:
            self._emit_settings()
            self.run_requested.emit(task)

    def _record_toggled(self, enabled: bool) -> None:
        self._emit_settings()
        self.recording_requested.emit(enabled)

    def _live_toggled(self, enabled: bool) -> None:
        self._emit_settings()
        self.realtime_requested.emit(enabled)

    def _download_model(self) -> None:
        self._emit_settings()
        model = self._combo_tag(self.local_model_combo)
        if model:
            self.model_download_requested.emit(model)

    def _download_whisper(self) -> None:
        self._emit_settings()
        model = self._combo_tag(self.whisper_model_combo)
        if model:
            self.whisper_download_requested.emit(model)

    def _save_workflow(self) -> None:
        name = self.workflow_name_input.text().strip()
        if name:
            self.workflow_save_requested.emit(name)

    def _run_workflow(self) -> None:
        name = self.workflow_combo.currentData()
        if not self._busy and name:
            self._emit_settings()
            self.workflow_run_requested.emit(str(name))

    def _answer_approval(self, allowed: bool) -> None:
        if not self._has_approval:
            return
        self.approve_button.setEnabled(False)
        self.reject_button.setEnabled(False)
        self.approval_requested.emit(allowed)

    def _update_run_enabled(self) -> None:
        self.run_button.setEnabled(not self._busy and bool(self.task_input.toPlainText().strip()))

    def append_message(self, role: str, text: str) -> None:
        color = "#80e4c3" if role.lower() not in {"user", "you"} else "#b5c9f5"
        safe_text = html.escape(str(text)).replace("\n", "<br>")
        safe_role = html.escape(str(role))
        stamp = datetime.now().strftime("%H:%M")
        self.conversation_view.append(f'<p style="margin-top:12px; margin-bottom:5px;"><b style="color:{color};">{safe_role}</b> <span style="color:#758499; font-size:10px;">{stamp}</span></p><p style="margin-top:0px; margin-bottom:15px; color:#e8edf4;">{safe_text}</p>')
        self.conversation_view.verticalScrollBar().setValue(self.conversation_view.verticalScrollBar().maximum())

    def append_event(self, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        safe_text = html.escape(str(text)).replace("\n", "<br>")
        self.activity_view.append(f'<p style="margin-bottom:10px;"><span style="color:#738298; font-size:10px;">{stamp}</span><br><span style="color:#b9c5d5;">{safe_text}</span></p>')
        self.activity_view.verticalScrollBar().setValue(self.activity_view.verticalScrollBar().maximum())

    def set_status(self, text: str) -> None:
        self.status_label.setText(str(text))
        self.status_label.setToolTip(str(text))

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.pause_button.setEnabled(self._busy)
        self.resume_button.setEnabled(self._busy)
        self.workflow_run_button.setEnabled(not self._busy and bool(self.workflow_combo.currentData()))
        self._update_run_enabled()

    def set_recording(self, recording: bool) -> None:
        self._recording = bool(recording)
        blocked = self.record_button.blockSignals(True)
        self.record_button.setChecked(self._recording)
        self.record_button.setText("Stop recording" if self._recording else "Record")
        self.record_button.blockSignals(blocked)
        self.live_button.setEnabled(not self._recording)
        self._update_voice_controls()

    def set_realtime(self, realtime: bool) -> None:
        self._realtime = bool(realtime)
        blocked = self.live_button.blockSignals(True)
        self.live_button.setChecked(self._realtime)
        self.live_button.setText("End live listening" if self._realtime else "Live listening")
        self.live_button.blockSignals(blocked)
        self.record_button.setEnabled(not self._realtime)
        self._update_voice_controls()

    def _update_voice_controls(self) -> None:
        enabled = not (self._recording or self._realtime)
        for widget in (self.voice_provider_combo, self.settings_voice_provider_combo, self.microphone_combo, self.settings_microphone_combo):
            widget.setEnabled(enabled)
        if enabled:
            self.set_level(0)

    def set_model_list(self, models: list[str]) -> None:
        current = self._combo_tag(self.local_model_combo)
        blocked = self.local_model_combo.blockSignals(True)
        self.local_model_combo.clear()
        for name in dict.fromkeys(str(model) for model in models):
            self.local_model_combo.addItem(name, name)
        self.local_model_combo.setCurrentText(current)
        self.local_model_combo.blockSignals(blocked)

    def set_workflows(self, workflows: list[str]) -> None:
        current = self.workflow_combo.currentData()
        blocked = self.workflow_combo.blockSignals(True)
        self.workflow_combo.clear()
        if workflows:
            for name in workflows:
                self.workflow_combo.addItem(str(name), str(name))
            index = self.workflow_combo.findData(current)
            if index >= 0:
                self.workflow_combo.setCurrentIndex(index)
        else:
            self.workflow_combo.addItem("No saved workflows", None)
        self.workflow_combo.blockSignals(blocked)
        self.workflow_combo.setEnabled(bool(workflows))
        self.workflow_run_button.setEnabled(bool(workflows) and not self._busy)

    def set_devices(self, devices: list[dict]) -> None:
        wanted = self.settings.microphone
        for combo in (self.microphone_combo, self.settings_microphone_combo):
            blocked = combo.blockSignals(True)
            combo.clear()
            combo.addItem("Default microphone", -1)
            seen = {-1}
            for device in devices:
                device_id = device.get("id", -1)
                if device_id in seen:
                    continue
                seen.add(device_id)
                combo.addItem(str(device.get("name", f"Microphone {device_id}")), device_id)
            index = combo.findData(wanted)
            combo.setCurrentIndex(max(0, index))
            combo.blockSignals(blocked)

    def show_approval(self, action: dict) -> None:
        name = str(action.get("action", "Action")).replace("_", " ")
        self.approval_title.setText(f"Review next action · {name}")
        self.approval_explanation.setText(str(action.get("explanation", "Buddy is waiting for your approval.")))
        args = action.get("args", {})
        try:
            details = json.dumps(args, ensure_ascii=False, indent=2, default=str)
        except (TypeError, ValueError):
            details = str(args)
        self.approval_details.setPlainText(details)
        self.approve_button.setEnabled(True)
        self.reject_button.setEnabled(True)
        self._has_approval = True
        self.approval_card.show()

    def clear_approval(self) -> None:
        self._has_approval = False
        self.approval_card.hide()
        self.approval_details.clear()
        self.approval_explanation.clear()

    def set_level(self, level: float) -> None:
        self.level_bar.setValue(max(0, min(100, round(float(level) * 100))))

    def set_download_progress(self, text: str) -> None:
        self.download_progress_label.setText(str(text))
        self.download_progress_label.setVisible(bool(str(text).strip()))

    def set_transcript(self, text: str) -> None:
        self.task_input.setPlainText(str(text))
