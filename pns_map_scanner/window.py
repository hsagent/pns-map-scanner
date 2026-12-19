from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog,
    QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from .connections import (
    CaptureInterface, find_capture_interfaces, find_game_connections,
    find_tshark_candidates, match_interface_for_ip,
)
from .models import PlayerFilter
from .shield import current_time_ms, format_shield_end_local, shield_cell_state
from .storage import PlayerStore

_SHIELD_END_ROLE = Qt.ItemDataRole.UserRole + 1
_SHIELD_FLAG_ROLE = Qt.ItemDataRole.UserRole + 2


def _console_python_executable(executable: str | None = None) -> str:
    current = Path(executable or sys.executable)
    if current.name.lower() == "pythonw.exe":
        candidate = current.with_name("python.exe")
        if candidate.is_file():
            return str(candidate)
    return str(current)


SCANNER_STYLE = """
QWidget { background: #1c1f23; color: #e5e9ed; font-size: 13px; }
QMainWindow { background: #171a1e; }
QListWidget { background: #202429; border: 1px solid #363c43; border-radius: 6px; outline: none; }
QListWidget::item { padding: 13px 8px; margin: 3px; border-radius: 4px; }
QListWidget::item:selected { background: #293c32; color: #8fe5b0; border: 1px solid #43b76c; }
QGroupBox { border: 1px solid #3b424b; border-radius: 6px; margin-top: 10px; padding: 12px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #8fe5b0; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit { background: #252a30; border: 1px solid #444d57; border-radius: 4px; padding: 5px; }
QPushButton { background: #30373f; border: 1px solid #4a545f; border-radius: 5px; padding: 7px 10px; }
QPushButton:hover { background: #3b454f; }
QPushButton:disabled { color: #828a93; background: #272c32; }
QPushButton[primary="true"] { background: #235c3d; border-color: #42bb72; }
QPushButton[danger="true"] { border-color: #bd5a63; }
QTableWidget { background: #20252a; alternate-background-color: #272d33; border: 1px solid #414a54; gridline-color: #353e47; selection-background-color: #315443; }
QHeaderView::section { background: #30373f; padding: 7px; border: 0; border-right: 1px solid #444d57; font-weight: 600; }
QLabel[muted="true"] { color: #a4afb9; }
QLabel[heading="true"] { font-size: 16px; font-weight: 600; color: #8fe5b0; }
QCheckBox { spacing: 6px; }
"""


class _SortableItem(QTableWidgetItem):
    """Sort the displayed page using values rather than numeric strings."""

    def __init__(self, text: str, value=None, *, key: int | None = None) -> None:
        super().__init__(text)
        self.sort_value = (value is None, value if value is not None else 0)
        self.setData(Qt.ItemDataRole.UserRole, key)
        self.setFlags(self.flags() & ~Qt.ItemFlag.ItemIsEditable)

    def __lt__(self, other: QTableWidgetItem) -> bool:
        if isinstance(other, _SortableItem):
            return self.sort_value < other.sort_value
        return super().__lt__(other)


def _text(value) -> str:
    return "—" if value is None or value == "" else str(value)


def _timestamp(value: int | None) -> str:
    if value is None or value <= 0:
        return "Нет"
    formatted = format_shield_end_local(value)
    return "Неизвестно" if formatted is None else formatted


class ScannerWindow(QMainWindow):
    PAGE_SIZE = 500
    POLL_MS = 3000
    SHIELD_REFRESH_MS = 1000
    LIVE_RECONNECT_MS = 2000

    def __init__(self, store: PlayerStore, source: Path | None = None) -> None:
        super().__init__()
        self.store = store
        self._offset = 0
        self._total = 0
        self._filters = PlayerFilter()
        self._resetting_filters = False
        self._refreshing = False
        self._live_process: QProcess | None = None
        self._live_stdout_buffer = b""
        self._live_capture_active = False
        self.setWindowTitle("PNS — Сканер карты")
        self.resize(1170, 740)
        self.setMinimumSize(850, 560)
        self.setStyleSheet(SCANNER_STYLE)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(self.POLL_MS)
        self.poll_timer.timeout.connect(self._poll_source)
        self.shield_timer = QTimer(self)
        self.shield_timer.setInterval(self.SHIELD_REFRESH_MS)
        self.shield_timer.timeout.connect(self.refresh_expired_shields)
        self.live_reconnect_timer = QTimer(self)
        self.live_reconnect_timer.setSingleShot(True)
        self.live_reconnect_timer.setInterval(self.LIVE_RECONNECT_MS)
        self.live_reconnect_timer.timeout.connect(self._restart_live_monitor_if_active)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)
        self.navigation = QListWidget()
        self.navigation.setFixedWidth(190)
        self.navigation.addItems([
            "Ручное сканирование", "Автосканирование",
            "Игроки и результаты", "Настройки",
        ])
        self.pages = QStackedWidget()
        self.pages.addWidget(self._manual_page())
        self.pages.addWidget(self._auto_page())
        self.pages.addWidget(self._players_page())
        self.pages.addWidget(self._settings_page())
        layout.addWidget(self.navigation)
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(central)
        self.navigation.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.navigation.setCurrentRow(2)
        self._restore_settings()
        saved_source = self._setting("source_path", "")
        initial_source = source if source is not None else saved_source
        self.set_source_path(initial_source, persist=False)
        if source is not None:
            self.show_legacy_source.setChecked(True)
        self._sync_active_database_widgets()
        self._load_page()

    @staticmethod
    def _label(text: str, *, heading: bool = False) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setProperty("heading" if heading else "muted", True)
        return label

    @staticmethod
    def _button(text: str, slot, *, primary=False, danger=False) -> QPushButton:
        button = QPushButton(text)
        button.setProperty("primary", primary)
        button.setProperty("danger", danger)
        button.clicked.connect(slot)
        return button

    def _manual_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._label("Наблюдение за данными карты", heading=True))

        active_db_group = QGroupBox("Рабочая база данных сканера")
        active_db_row = QHBoxLayout(active_db_group)
        self.active_db_edit = QLineEdit()
        self.active_db_edit.setReadOnly(True)
        active_db_row.addWidget(self.active_db_edit, 1)
        active_db_row.addWidget(self._button("Сменить базу…", self._choose_active_database))
        layout.addWidget(active_db_group)

        live_group = QGroupBox("Пассивный захват трафика карты (19/4 → 19/5 → 19/6)")
        live_layout = QGridLayout(live_group)
        self.live_source_combo = QComboBox()
        for text, value in (("Авто (ПК / LDPlayer)", "auto"), ("ПК-клиент", "pc"), ("LDPlayer", "ldplayer")):
            self.live_source_combo.addItem(text, value)
        self.live_port_combo = QComboBox()
        for port in (8013, 8085):
            self.live_port_combo.addItem(str(port), port)
        self.detect_live_button = self._button("Автоопределение", self.detect_live_environment)
        self.live_tshark_edit = QLineEdit()
        self.live_tshark_edit.setPlaceholderText("Путь к tshark.exe (определяется автоматически)…")
        self.live_interface_combo = QComboBox()
        self.live_interface_combo.addItem("Выберите адаптер или нажмите «Автоопределение»…", "")
        self.live_interface_combo.currentIndexChanged.connect(self._on_interface_combo_changed)
        self.live_interface_edit = QLineEdit()
        self.live_interface_edit.setPlaceholderText(r"\Device\NPF_{...}")
        live_layout.addWidget(QLabel("Источник"), 0, 0)
        live_layout.addWidget(self.live_source_combo, 0, 1)
        live_layout.addWidget(QLabel("Порт"), 0, 2)
        live_layout.addWidget(self.live_port_combo, 0, 3)
        live_layout.addWidget(self.detect_live_button, 0, 4)
        live_layout.addWidget(QLabel("tshark.exe"), 1, 0)
        live_layout.addWidget(self.live_tshark_edit, 1, 1, 1, 3)
        live_layout.addWidget(self._button("Выбрать…", self._choose_tshark), 1, 4)
        live_layout.addWidget(QLabel("Сетевой адаптер"), 2, 0)
        live_layout.addWidget(self.live_interface_combo, 2, 1, 1, 4)
        live_layout.addWidget(QLabel("Интерфейс Npcap"), 3, 0)
        live_layout.addWidget(self.live_interface_edit, 3, 1, 1, 4)
        live_actions = QHBoxLayout()
        self.live_monitor_button = self._button("Начать захват карты", self._toggle_live_monitor, primary=True)
        self.live_connection_status = self._label("Подключение игры ещё не проверялось.")
        live_actions.addWidget(self.live_monitor_button)
        live_actions.addWidget(self.live_connection_status, 1)
        live_layout.addLayout(live_actions, 4, 0, 1, 5)
        self.live_monitor_status = self._label(
            "Захват трафика остановлен. После старта откройте карту мира (19/4), чтобы зафиксировать регион."
        )
        live_layout.addWidget(self.live_monitor_status, 5, 0, 1, 5)
        live_layout.setColumnStretch(1, 1)
        layout.addWidget(live_group)

        self.show_legacy_source = QCheckBox("Дополнительно: наблюдение за внешней PlayersDB.db старого сканера")
        self.show_legacy_source.setChecked(False)
        layout.addWidget(self.show_legacy_source)

        self.legacy_group = QGroupBox("Наблюдение за внешней базой (только чтение)")
        self.legacy_group.setVisible(False)
        self.show_legacy_source.toggled.connect(self.legacy_group.setVisible)
        legacy_layout = QVBoxLayout(self.legacy_group)
        legacy_layout.addWidget(self._label(
            "Выберите базу существующего стороннего сканера. Данные читаются из неё каждые 3 секунды "
            "и сохраняются в рабочую базу этого приложения. Исходный файл остаётся без изменений."
        ))
        source_row = QHBoxLayout()
        self.source_path_edit = QLineEdit()
        self.source_path_edit.setReadOnly(True)
        self.source_path_edit.setPlaceholderText("Внешняя база старого сканера не выбрана")
        source_row.addWidget(self.source_path_edit, 1)
        source_row.addWidget(self._button("Выбрать внешнюю базу…", self._choose_source))
        legacy_layout.addLayout(source_row)
        actions = QHBoxLayout()
        self.watch_button = self._button("Наблюдать за базой", self._toggle_watch, primary=True)
        self.refresh_button = self._button("Обновить сейчас", self._refresh_source)
        actions.addWidget(self.watch_button)
        actions.addWidget(self.refresh_button)
        actions.addStretch()
        legacy_layout.addLayout(actions)
        self.watch_status = self._label("Наблюдение остановлено.")
        legacy_layout.addWidget(self.watch_status)
        layout.addWidget(self.legacy_group)

        self.import_log = QPlainTextEdit()
        self.import_log.setReadOnly(True)
        self.import_log.setMaximumBlockCount(100)
        self.import_log.setPlaceholderText("Здесь отображаются только итоги обновлений, без содержимого записей игроков.")
        layout.addWidget(self.import_log, 1)
        return page

    def _auto_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self._label("Автоматическое сканирование карты", heading=True))
        layout.addWidget(self._label("Автоматический обход карты отложен для следующих этапов разработки."))
        layout.addWidget(self._label(
            "Пассивный захват живого трафика карты (19/4 → 19/5 → 19/6) и наблюдение за внешней базой "
            "доступны на вкладке «Ручное сканирование»."
        ))
        start = QPushButton("Начать автосканирование")
        start.setEnabled(False)
        start.setToolTip("Будет доступно после подключения захвата и калибровки карты.")
        layout.addWidget(start, alignment=Qt.AlignmentFlag.AlignLeft)
        self.scan_plan_label = self._label("")
        layout.addWidget(self.scan_plan_label)
        layout.addStretch()
        return page

    def _players_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        header = QHBoxLayout()
        header.addWidget(self._label("Поиск игроков в базе", heading=True), 1)
        self.active_db_label = self._label("")
        header.addWidget(self.active_db_label)
        self.show_filters = QCheckBox("Показать фильтры")
        self.show_filters.setChecked(True)
        header.addWidget(self.show_filters)
        layout.addLayout(header)
        self.filters_box = QWidget()
        filters = QGridLayout(self.filters_box)
        filters.setContentsMargins(0, 0, 0, 0)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Часть имени игрока…")
        self.name_edit.textChanged.connect(self._on_filter_changed)
        self.name_edit.returnPressed.connect(self.apply_filters)
        filters.addWidget(self.name_edit, 0, 0, 1, 8)
        self.alliance_mode = QComboBox()
        for text, value in (("Содержит", "contains"), ("Совпадает", "equals"), ("Исключить", "excludes")):
            self.alliance_mode.addItem(text, value)
        self.alliance_mode.currentIndexChanged.connect(self._on_filter_changed)
        self.alliance_edit = QLineEdit()
        self.alliance_edit.setPlaceholderText("Тег альянса; список через запятую")
        self.alliance_edit.textChanged.connect(self._on_filter_changed)
        self.alliance_edit.returnPressed.connect(self.apply_filters)
        self.case_sensitive = QCheckBox("Учитывать регистр")
        self.case_sensitive.toggled.connect(self._on_filter_changed)
        self.region_spin = self._spin(0, 999999, 0)
        self.region_spin.setSpecialValueText("Все")
        self.region_spin.valueChanged.connect(self._on_filter_changed)
        filters.addWidget(QLabel("Альянс"), 1, 0)
        filters.addWidget(self.alliance_mode, 1, 1)
        filters.addWidget(self.alliance_edit, 1, 2, 1, 3)
        filters.addWidget(self.case_sensitive, 1, 5)
        filters.addWidget(QLabel("Регион"), 1, 6)
        filters.addWidget(self.region_spin, 1, 7)
        self.level_min = self._spin(0, 999, 0)
        self.level_max = self._spin(0, 999, 0)
        self.level_min.setSpecialValueText("Любой")
        self.level_max.setSpecialValueText("Любой")
        self.level_min.valueChanged.connect(self._on_filter_changed)
        self.level_max.valueChanged.connect(self._on_filter_changed)
        self.shield_combo = QComboBox()
        for text, value in (("Все", "all"), ("Со щитом", "active"), ("Нет", "none"), ("Истёк", "expired")):
            self.shield_combo.addItem(text, value)
        self.shield_combo.currentIndexChanged.connect(self._on_filter_changed)
        self.fire_combo = QComboBox()
        for text, value in (("Все", "all"), ("Горит", "yes"), ("Нет", "no")):
            self.fire_combo.addItem(text, value)
        self.fire_combo.currentIndexChanged.connect(self._on_filter_changed)
        filters.addWidget(QLabel("Уровень от"), 2, 0)
        filters.addWidget(self.level_min, 2, 1)
        filters.addWidget(QLabel("до"), 2, 2)
        filters.addWidget(self.level_max, 2, 3)
        filters.addWidget(QLabel("Щит"), 2, 4)
        filters.addWidget(self.shield_combo, 2, 5)
        filters.addWidget(QLabel("Огонь"), 2, 6)
        filters.addWidget(self.fire_combo, 2, 7)
        filters.setColumnStretch(2, 1)
        filters.setColumnStretch(5, 1)
        layout.addWidget(self.filters_box)
        self.show_filters.toggled.connect(self.filters_box.setVisible)
        actions = QGridLayout()
        for index, (text, slot, primary, danger) in enumerate((
            ("Импорт базы…", self._import_dialog, False, False),
            ("Все игроки", self.load_all, True, False),
            ("Обновить таблицу", self.apply_filters, False, False),
            ("Сбросить фильтры", self.reset_filters, False, False),
            ("Очистить таблицу", self.clear_table, False, False),
            ("Удалить выбранных", self.delete_selected, False, False),
            ("Очистить БД", self.clear_database, False, True),
        )):
            actions.addWidget(self._button(text, slot, primary=primary, danger=danger), index // 4, index % 4)
        layout.addLayout(actions)
        self.results_status = self._label("")
        layout.addWidget(self.results_status)
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "Имя игрока", "Уровень", "Альянс", "Регион", "Координаты",
            "Щит до", "Огонь", "Наблюдение", "ID игрока",
        ])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnHidden(7, True)
        self.table.setColumnHidden(8, True)
        self.table.setColumnWidth(0, 210)
        layout.addWidget(self.table, 1)
        paging = QHBoxLayout()
        self.previous_button = self._button("← Назад", self.previous_page)
        self.next_button = self._button("Далее →", self.next_page)
        self.page_label = QLabel()
        self.show_seen = QCheckBox("Наблюдение")
        self.show_seen.toggled.connect(self._toggle_seen_column)
        self.show_ids = QCheckBox("ID игроков")
        self.show_ids.toggled.connect(self._toggle_id_column)
        paging.addWidget(self.previous_button)
        paging.addWidget(self.page_label)
        paging.addWidget(self.next_button)
        paging.addStretch()
        paging.addWidget(self.show_seen)
        paging.addWidget(self.show_ids)
        layout.addLayout(paging)
        layout.addWidget(self._label(
            "Огонь и признаки щита отражают последнее наблюдение; данные могут устареть. "
            "Активный щит показывает местное время окончания и после истечения автоматически меняется на «Нет»."
        ))
        return page

    @staticmethod
    def _spin(low: int, high: int, value: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(low, high)
        spin.setValue(value)
        return spin

    def _settings_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.addWidget(self._label("Параметры сканера", heading=True))
        db_group = QGroupBox("Расположение базы данных сканера")
        db_layout = QVBoxLayout(db_group)
        self.db_path_edit = QLineEdit(str(getattr(self.store, "path", "")))
        self.db_path_edit.setReadOnly(True)
        self.db_path_edit.setPlaceholderText("Путь к собственной базе данных…")
        db_layout.addWidget(self.db_path_edit)
        layout.addWidget(db_group)
        layout.addWidget(self._label(
            "Параметры ниже сохраняются для этапа автоматического обхода карты."
        ))
        self.setting_widgets = {}
        groups = (
            ("Паузы и движения", (
                ("swipe_ms", "Длительность свайпа, мс", 333, 50, 5000),
                ("capture_start_ms", "Пауза после старта захвата, мс", 330, 0, 30000),
                ("swipe_pause_ms", "Пауза между свайпами, мс", 330, 0, 30000),
                ("capture_stop_ms", "Пауза перед остановкой захвата, мс", 330, 0, 30000),
                ("column_pause_ms", "Пауза между колонками, мс", 170, 0, 30000),
            )),
            ("Обычное сканирование", (
                ("auto_cycles", "Количество циклов", 5, 1, 1000),
                ("auto_moves", "Движений за цикл", 10, 1, 1000),
                ("auto_pause_ms", "Пауза между циклами, мс", 3000, 0, 60000),
            )),
            ("Весь регион", (
                ("region_moves", "Движений за цикл", 5, 1, 1000),
                ("region_cycles", "Циклов в колонке", 11, 1, 1000),
                ("region_columns", "Количество колонок", 25, 1, 1000),
                ("region_pause_ms", "Пауза между циклами, мс", 100, 0, 60000),
            )),
        )
        for title, definitions in groups:
            group = QGroupBox(title)
            form = QFormLayout(group)
            for key, label, value, low, high in definitions:
                spin = self._spin(low, high, value)
                self.setting_widgets[key] = spin
                spin.valueChanged.connect(self._update_scan_plan)
                form.addRow(label, spin)
            layout.addWidget(group)
        self.settings_plan_label = self._label("")
        layout.addWidget(self.settings_plan_label)
        layout.addWidget(self._button("Сохранить настройки", self._save_settings, primary=True))
        self.settings_status = self._label("")
        layout.addWidget(self.settings_status)
        layout.addStretch()
        scroll.setWidget(body)
        outer.addWidget(scroll)
        return page

    def _setting(self, key, default):
        try:
            return self.store.get_setting(key, default)
        except (ValueError, OSError, sqlite3.Error):
            return default

    def _restore_settings(self) -> None:
        settings = self._setting("scan_settings", {})
        if isinstance(settings, dict):
            for key, spin in self.setting_widgets.items():
                value = settings.get(key)
                if type(value) is int and spin.minimum() <= value <= spin.maximum():
                    spin.setValue(value)
        live_settings = self._setting("live_monitor_settings", {})
        if isinstance(live_settings, dict):
            source = live_settings.get("source")
            if isinstance(source, str):
                idx = self.live_source_combo.findData(source)
                if idx >= 0:
                    self.live_source_combo.setCurrentIndex(idx)
            port = live_settings.get("port")
            if type(port) is int:
                idx = self.live_port_combo.findData(port)
                if idx >= 0:
                    self.live_port_combo.setCurrentIndex(idx)
            tshark = live_settings.get("tshark")
            if isinstance(tshark, str):
                self.live_tshark_edit.setText(tshark)
            interface = live_settings.get("interface")
            if isinstance(interface, str):
                self.live_interface_edit.setText(interface)
        self._update_scan_plan()

    def _save_settings(self) -> None:
        try:
            self.store.set_setting("scan_settings", {key: spin.value() for key, spin in self.setting_widgets.items()})
        except (ValueError, OSError, sqlite3.Error):
            self.settings_status.setText("Не удалось сохранить настройки.")
            return
        self.settings_status.setText("Настройки сохранены в базе приложения.")

    def _update_scan_plan(self) -> None:
        names = ("region_columns", "region_cycles", "region_moves")
        if not all(name in self.setting_widgets for name in names):
            return
        columns, cycles, moves = (self.setting_widgets[key].value() for key in names)
        text = f"План региона: {columns} колонок × {cycles} циклов × {moves} движений = {columns * cycles * moves}."
        self.scan_plan_label.setText(text)
        if hasattr(self, "settings_plan_label"):
            self.settings_plan_label.setText(text)

    def _default_database_dir(self) -> str:
        store_path = getattr(self.store, "path", None)
        if store_path is not None:
            return str(Path(store_path).resolve().parent)
        return str(Path(__file__).resolve().parent.parent)

    def _is_active_database(self, path: str | Path) -> bool:
        store_path = getattr(self.store, "path", None)
        if store_path is None:
            return False
        try:
            cand = Path(path).expanduser().resolve()
            curr = Path(store_path).expanduser().resolve()
            return cand == curr or (cand.exists() and curr.exists() and cand.samefile(curr))
        except OSError:
            return False

    def _sync_active_database_widgets(self) -> None:
        store_path = getattr(self.store, "path", None)
        full_text = str(Path(store_path).resolve()) if store_path is not None else ""
        if hasattr(self, "active_db_edit"):
            self.active_db_edit.setText(full_text)
        if hasattr(self, "db_path_edit"):
            self.db_path_edit.setText(full_text)
        if hasattr(self, "active_db_label"):
            if full_text:
                self.active_db_label.setText(f"База: {Path(full_text).name}")
                self.active_db_label.setToolTip(full_text)
            else:
                self.active_db_label.setText("")
                self.active_db_label.setToolTip("")

    def switch_database(self, destination: str | Path) -> bool:
        target = Path(destination).expanduser().resolve()
        if self._is_active_database(target):
            self._sync_active_database_widgets()
            self._load_page()
            return True
        source_text = self.source_path_edit.text().strip()
        if source_text:
            try:
                src_resolved = Path(source_text).expanduser().resolve()
                if src_resolved == target or (src_resolved.exists() and target.exists() and src_resolved.samefile(target)):
                    QMessageBox.warning(
                        self, "Рабочая база сканера",
                        "Нельзя выбрать внешнюю базу-источник в качестве рабочей базы сканера.",
                    )
                    return False
            except OSError:
                pass
        try:
            new_store = PlayerStore(target)
            new_store.initialize()
        except (ValueError, OSError, sqlite3.Error) as exc:
            QMessageBox.warning(
                self, "Рабочая база сканера",
                f"Не удалось открыть или создать базу сканера:\n{exc}\n\n"
                "Для переноса записей из старой PlayersDB.db используйте кнопку «Импорт базы…».",
            )
            return False
        self.poll_timer.stop()
        self.stop_live_monitor()
        self.watch_button.setText("Наблюдать за базой")
        self.watch_status.setText("Наблюдение остановлено.")
        self.store = new_store
        self._offset = 0
        self._sync_active_database_widgets()
        self._load_page()
        return True

    def _choose_active_database(self) -> bool:
        store_path = getattr(self.store, "path", None)
        initial = str(Path(store_path).resolve()) if store_path is not None else str(Path(self._default_database_dir()) / "players.db")
        path, _ = QFileDialog.getSaveFileName(
            self, "Выбрать рабочую базу сканера", initial,
            "SQLite (*.db *.sqlite *.sqlite3);;Все файлы (*)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if path:
            return self.switch_database(path)
        return False

    def set_source_path(self, path: str | Path | None, *, persist: bool = True) -> None:
        self.poll_timer.stop()
        self.watch_button.setText("Наблюдать за базой")
        self.watch_status.setText("Наблюдение остановлено.")
        self.source_path_edit.setText(str(path) if path else "")
        if persist:
            try:
                self.store.set_setting("source_path", str(path) if path else "")
            except (ValueError, OSError, sqlite3.Error):
                self.watch_status.setText("Путь выбран, но сохранить настройку не удалось.")

    def _choose_source(self) -> bool:
        start_dir = self.source_path_edit.text().strip() or self._default_database_dir()
        path, _ = QFileDialog.getOpenFileName(self, "Выбрать базу игроков", start_dir, "SQLite (*.db *.sqlite *.sqlite3);;Все файлы (*)")
        if path:
            if self._is_active_database(path):
                self._load_page()
                self.results_status.setText(f"Эта база уже выбрана как рабочая ({Path(path).name}). Найдено в базе: {self._total}.")
                return False
            self.set_source_path(path)
            return True
        return False

    def _import_dialog(self) -> None:
        if self._choose_source():
            self._refresh_source()

    def _refresh_source(self, _checked=False, *, quiet: bool = False) -> bool:
        if self._refreshing:
            return False
        source = self.source_path_edit.text().strip()
        if not source:
            self.watch_status.setText("Сначала выберите базу-источник.")
            return False
        self._refreshing = True
        try:
            result = self.store.import_legacy(Path(source))
            message = (f"Добавлено: {result.inserted}; обновлено: {result.updated}; "
                       f"без изменений: {result.unchanged}; пропущено: {result.skipped}.")
            self.watch_status.setText(message)
            if not quiet or result.inserted or result.updated or result.skipped:
                self.import_log.appendPlainText(datetime.now().strftime("%H:%M:%S") + "  " + message)
            self._load_page()
            return True
        except (ValueError, OSError, sqlite3.Error):
            self.poll_timer.stop()
            self.watch_button.setText("Наблюдать за базой")
            self.watch_status.setText("Не удалось прочитать базу-источник. Проверьте файл и его формат. Наблюдение остановлено.")
            if not quiet:
                QMessageBox.warning(self, "Импорт базы", "База не прочитана. Нужен файл с поддерживаемой таблицей players. База только с данными мини-игр не подходит. Исходный файл не изменён.")
            return False
        finally:
            self._refreshing = False

    def _toggle_watch(self) -> None:
        if self.poll_timer.isActive():
            self.poll_timer.stop()
            self.watch_button.setText("Наблюдать за базой")
            self.watch_status.setText("Наблюдение остановлено.")
            return
        if self._refresh_source():
            self.poll_timer.start()
            self.watch_button.setText("Остановить наблюдение")

    def _poll_source(self) -> None:
        self._refresh_source(quiet=True)

    def _choose_tshark(self) -> bool:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выбрать tshark.exe", self.live_tshark_edit.text(), "tshark.exe (tshark.exe);;Все файлы (*)",
        )
        if path:
            self.live_tshark_edit.setText(path)
            return True
        return False

    def _on_interface_combo_changed(self, index: int) -> None:
        if index < 0:
            return
        device = self.live_interface_combo.itemData(index)
        if isinstance(device, str) and device:
            self.live_interface_edit.setText(device)

    def _set_interface_choices(self, interfaces: tuple[CaptureInterface, ...]) -> None:
        current_device = self.live_interface_edit.text().strip()
        self.live_interface_combo.blockSignals(True)
        try:
            self.live_interface_combo.clear()
            if not interfaces:
                self.live_interface_combo.addItem("Активные IPv4-адаптеры не найдены", "")
                return
            self.live_interface_combo.addItem("Выберите сетевой адаптер…", "")
            selected_idx = 0
            for idx, iface in enumerate(interfaces, start=1):
                self.live_interface_combo.addItem(f"{iface.label} — {iface.device}", iface.device)
                if current_device and current_device.upper() == iface.device.upper():
                    selected_idx = idx
            self.live_interface_combo.setCurrentIndex(selected_idx)
        finally:
            self.live_interface_combo.blockSignals(False)

    def detect_live_environment(self, _checked: bool = False) -> bool:
        """Auto-detect tshark.exe, operational Npcap adapters, and active game connection."""
        current_tshark = self.live_tshark_edit.text().strip()
        if not current_tshark or not Path(current_tshark).is_file():
            candidates = find_tshark_candidates()
            if candidates:
                self.live_tshark_edit.setText(str(candidates[0]))

        try:
            interfaces = find_capture_interfaces()
        except OSError:
            interfaces = ()
        self._set_interface_choices(interfaces)

        source_filter = str(self.live_source_combo.currentData())
        preferred_port = int(self.live_port_combo.currentData())
        ports_to_check = (preferred_port, 8085 if preferred_port == 8013 else 8013)
        matched_connections = ()
        matched_port = preferred_port
        for candidate_port in ports_to_check:
            try:
                conns = tuple(
                    item for item in find_game_connections(candidate_port)
                    if source_filter in ("auto", item.source)
                )
            except OSError:
                conns = ()
            if conns:
                matched_connections = conns
                matched_port = candidate_port
                break

        if len(matched_connections) == 1:
            conn = matched_connections[0]
            port_idx = self.live_port_combo.findData(matched_port)
            if port_idx >= 0:
                self.live_port_combo.setCurrentIndex(port_idx)
            matched_iface = match_interface_for_ip(interfaces, conn.local_ip)
            source_label = "ПК-клиент" if conn.source == "pc" else "LDPlayer"
            if matched_iface is not None:
                self.live_interface_edit.setText(matched_iface.device)
                combo_idx = self.live_interface_combo.findData(matched_iface.device)
                if combo_idx >= 0:
                    self.live_interface_combo.blockSignals(True)
                    self.live_interface_combo.setCurrentIndex(combo_idx)
                    self.live_interface_combo.blockSignals(False)
                self.live_connection_status.setText(
                    f"Подключение: {source_label} (PID {conn.process_id}), порт {conn.remote_port} → {matched_iface.friendly_name or matched_iface.device}."
                )
            else:
                self.live_connection_status.setText(
                    f"Подключение: {source_label} (PID {conn.process_id}), порт {conn.remote_port} (выберите интерфейс Npcap)."
                )
            return True

        if len(matched_connections) > 1:
            self.live_connection_status.setText(
                f"Найдено несколько подключений ({len(matched_connections)}) — выберите ПК-клиент или LDPlayer."
            )
            return False

        if not self.live_interface_edit.text().strip() and len(interfaces) == 1:
            self.live_interface_edit.setText(interfaces[0].device)
            self.live_interface_combo.blockSignals(True)
            self.live_interface_combo.setCurrentIndex(1)
            self.live_interface_combo.blockSignals(False)
        self.live_connection_status.setText("Активное подключение игры не найдено (порты 8013/8085).")
        return False

    def build_live_monitor_arguments(self) -> list[str]:
        tshark_text = self.live_tshark_edit.text().strip()
        interface = self.live_interface_edit.text().strip()
        store_path = getattr(self.store, "path", None)
        if not tshark_text:
            raise ValueError("Укажите путь к tshark.exe.")
        tshark_path = Path(tshark_text)
        if not tshark_path.is_absolute() or tshark_path.name.lower() != "tshark.exe" or not tshark_path.is_file():
            raise ValueError("Файл tshark.exe не найден или указан неверный путь.")
        if not interface:
            raise ValueError("Укажите интерфейс Npcap (например, \\Device\\NPF_{...}).")
        if store_path is None:
            raise ValueError("База данных приложения недоступна для живого захвата.")
        monitor_args = [
            "--listen",
            "--db", str(Path(store_path)),
            "--source", str(self.live_source_combo.currentData()),
            "--port", str(self.live_port_combo.currentData()),
            "--tshark", str(tshark_path),
            "--interface", interface,
            "--duration", "0",
        ]
        if getattr(sys, "frozen", False):
            return ["--monitor", *monitor_args]
        return ["-B", "-X", "utf8", "-m", "pns_map_scanner.monitor", *monitor_args]

    def _persist_live_monitor_settings(self) -> None:
        try:
            self.store.set_setting("live_monitor_settings", {
                "source": str(self.live_source_combo.currentData()),
                "port": int(self.live_port_combo.currentData()),
                "tshark": self.live_tshark_edit.text().strip(),
                "interface": self.live_interface_edit.text().strip(),
            })
        except (ValueError, OSError, sqlite3.Error):
            pass

    def _toggle_live_monitor(self) -> None:
        if self._live_capture_active or (
            self._live_process is not None and self._live_process.state() != QProcess.ProcessState.NotRunning
        ):
            self.stop_live_monitor()
            return
        if not self.live_tshark_edit.text().strip() or not self.live_interface_edit.text().strip():
            self.detect_live_environment()
        try:
            args = self.build_live_monitor_arguments()
        except ValueError as exc:
            self.live_monitor_status.setText(str(exc))
            return
        self._persist_live_monitor_settings()
        self._live_capture_active = True
        self.live_reconnect_timer.stop()
        self.live_monitor_button.setText("Остановить захват")
        self.live_monitor_status.setText("Запуск пассивного монитора…")
        self._spawn_live_monitor(args)

    def _spawn_live_monitor(self, args: list[str]) -> None:
        process = QProcess(self)
        if getattr(sys, "frozen", False):
            process.setWorkingDirectory(str(Path(sys.executable).resolve().parent))
            process.setProgram(sys.executable)
        else:
            process.setWorkingDirectory(str(Path(__file__).resolve().parent.parent))
            process.setProgram(_console_python_executable())
        process.setArguments(args)
        process.readyReadStandardOutput.connect(self._on_live_monitor_stdout)
        process.finished.connect(self._on_live_monitor_finished)
        process.errorOccurred.connect(self._on_live_monitor_error)
        self._live_stdout_buffer = b""
        self._live_process = process
        process.start()

    def _schedule_live_reconnect(self, message: str) -> None:
        if not self._live_capture_active:
            return
        self.live_monitor_button.setText("Остановить захват")
        self.live_monitor_status.setText(message)
        if not self.live_reconnect_timer.isActive():
            self.live_reconnect_timer.start()

    def _restart_live_monitor_if_active(self) -> None:
        if not self._live_capture_active:
            return
        if self._live_process is not None and self._live_process.state() != QProcess.ProcessState.NotRunning:
            return
        self.detect_live_environment()
        try:
            args = self.build_live_monitor_arguments()
        except ValueError:
            self._schedule_live_reconnect(
                "Ожидание параметров подключения игры… (нажмите «Остановить захват» для отмены)"
            )
            return
        self.live_monitor_status.setText("Переподключение пассивного монитора…")
        self._spawn_live_monitor(args)

    def stop_live_monitor(self) -> None:
        self._live_capture_active = False
        self.live_reconnect_timer.stop()
        process = self._live_process
        self._live_process = None
        self._live_stdout_buffer = b""
        if process is not None:
            try:
                process.readyReadStandardOutput.disconnect(self._on_live_monitor_stdout)
                process.finished.disconnect(self._on_live_monitor_finished)
                process.errorOccurred.disconnect(self._on_live_monitor_error)
            except (RuntimeError, TypeError):
                pass
            if process.state() != QProcess.ProcessState.NotRunning:
                process.terminate()
                if not process.waitForFinished(1500):
                    process.kill()
                    process.waitForFinished(1500)
            process.deleteLater()
        self.live_monitor_button.setText("Начать захват карты")
        self.live_monitor_status.setText("Захват трафика остановлен.")

    def _on_live_monitor_stdout(self) -> None:
        if self._live_process is None:
            return
        chunk = bytes(self._live_process.readAllStandardOutput())
        if not chunk:
            return
        self._live_stdout_buffer += chunk
        while b"\n" in self._live_stdout_buffer:
            raw_line, self._live_stdout_buffer = self._live_stdout_buffer.split(b"\n", 1)
            line = raw_line.decode("utf-8", errors="replace").strip()
            if line:
                self.handle_live_monitor_line(line)

    def _on_live_monitor_finished(self, exit_code: int, _exit_status) -> None:
        self._on_live_monitor_stdout()
        process = self._live_process
        self._live_process = None
        self._live_stdout_buffer = b""
        if process is not None:
            process.deleteLater()
        if self._live_capture_active:
            self.import_log.appendPlainText(
                datetime.now().strftime("%H:%M:%S") + "  Поток захвата прерван — автоматическое переподключение."
            )
            self._schedule_live_reconnect(
                "Соединение или поток прерваны — переподключение… (захват активен до нажатия «Остановить захват»)."
            )
            return
        self.live_monitor_button.setText("Начать захват карты")
        if exit_code != 0:
            self.live_monitor_status.setText(
                "Захват завершился с ошибкой. Проверьте подключение игры, tshark.exe и интерфейс."
            )

    def _on_live_monitor_error(self, _error) -> None:
        if self._live_capture_active:
            self._schedule_live_reconnect(
                "Ошибка процесса монитора — повторный запуск… (захват активен до нажатия «Остановить захват»)."
            )
            return
        self.live_monitor_status.setText("Не удалось запустить процесс пассивного монитора.")

    def handle_live_monitor_line(self, line: str) -> None:
        try:
            payload = json.loads(line)
        except ValueError:
            return
        if not isinstance(payload, dict):
            return
        status = payload.get("status")
        if status == "listening":
            self.live_monitor_status.setText(
                "Захват активен. Откройте карту мира (19/4), чтобы зафиксировать регион."
            )
            self.import_log.appendPlainText(
                datetime.now().strftime("%H:%M:%S") + "  Живой захват запущен (ожидание 19/4)."
            )
            return
        if status == "map_ingest":
            action = payload.get("action")
            active = bool(payload.get("active_context"))
            inserted = int(payload.get("inserted", 0) or 0)
            updated = int(payload.get("updated", 0) or 0)
            unchanged = int(payload.get("unchanged", 0) or 0)
            skipped = int(payload.get("skipped", 0) or 0)
            if action == "enter_opened":
                self.live_monitor_status.setText(
                    "Контекст карты активен (19/4). Захват замков выполняется."
                )
            elif action == "left_closed":
                self.live_monitor_status.setText(
                    "Выход с карты (19/6). Контекст сброшен; ожидание входа (19/4)."
                )
            elif action == "move_ignored_no_context":
                self.live_monitor_status.setText(
                    "Получено перемещение (19/5) без активного входа (19/4). Выйдите в город и откройте карту."
                )
            elif action in ("enter_rejected", "move_rejected") and not active:
                self.live_monitor_status.setText(
                    "Контекст карты сброшен. Ожидание нового входа (19/4)."
                )
            if inserted or updated or skipped:
                message = (
                    f"Живой захват: добавлено {inserted}; обновлено {updated}; "
                    f"без изменений {unchanged}; пропущено {skipped}."
                )
                self.live_monitor_status.setText(message)
                self.import_log.appendPlainText(
                    datetime.now().strftime("%H:%M:%S") + "  " + message
                )
                self._load_page()
            return
        if status == "failed":
            if self._live_capture_active:
                self.live_monitor_status.setText(
                    "Сбой потока захвата — выполняется переподключение…"
                )
                self.import_log.appendPlainText(
                    datetime.now().strftime("%H:%M:%S") + "  Сбой потока захвата — запланировано переподключение."
                )
            else:
                self.live_monitor_status.setText(
                    "Захват остановлен из-за ошибки потока или подключения."
                )
                self.import_log.appendPlainText(
                    datetime.now().strftime("%H:%M:%S") + "  Живой захват остановлен с ошибкой."
                )
            return
        if status == "summary":
            ingest = payload.get("map_ingest")
            if isinstance(ingest, dict):
                message = (
                    f"Итог живого захвата: добавлено {ingest.get('inserted', 0)}; "
                    f"обновлено {ingest.get('updated', 0)}; без изменений {ingest.get('unchanged', 0)}."
                )
                self.live_monitor_status.setText(message)
                self.import_log.appendPlainText(
                    datetime.now().strftime("%H:%M:%S") + "  " + message
                )

    def _on_filter_changed(self, *_args) -> None:
        if self._resetting_filters:
            return
        self.apply_filters()

    def _toggle_seen_column(self, show: bool) -> None:
        self.table.setColumnHidden(7, not show)
        if show:
            self.table.resizeColumnToContents(7)

    def _toggle_id_column(self, show: bool) -> None:
        self.table.setColumnHidden(8, not show)
        if show:
            self.table.resizeColumnToContents(8)

    def apply_filters(self) -> None:
        low, high = self.level_min.value(), self.level_max.value()
        if low and high and low > high:
            self.results_status.setText("Минимальный уровень не может быть больше максимального.")
            return
        self._filters = PlayerFilter(
            name=self.name_edit.text(), alliance=self.alliance_edit.text().strip(),
            alliance_mode=self.alliance_mode.currentData(), case_sensitive=self.case_sensitive.isChecked(),
            region=self.region_spin.value() or None, level_min=low or None, level_max=high or None,
            shield=self.shield_combo.currentData(), fire=self.fire_combo.currentData(),
        )
        self._offset = 0
        self._load_page()

    def load_all(self) -> None:
        self.reset_filters()

    def reset_filters(self) -> None:
        self._resetting_filters = True
        try:
            self.name_edit.clear()
            self.alliance_edit.clear()
            self.alliance_mode.setCurrentIndex(0)
            self.case_sensitive.setChecked(False)
            for spin in (self.region_spin, self.level_min, self.level_max):
                spin.setValue(0)
            self.shield_combo.setCurrentIndex(0)
            self.fire_combo.setCurrentIndex(0)
        finally:
            self._resetting_filters = False
        self._filters = PlayerFilter()
        self._offset = 0
        self._load_page()

    @staticmethod
    def _now_ms() -> int:
        return current_time_ms()

    def _load_page(self, *, now_ms: int | None = None) -> None:
        snapshot_ms = self._now_ms() if now_ms is None else now_ms
        try:
            total = self.store.count_players(self._filters, now_ms=snapshot_ms)
            if self._offset >= total:
                self._offset = max(0, ((total - 1) // self.PAGE_SIZE) * self.PAGE_SIZE)
            rows = self.store.list_players(
                self._filters, now_ms=snapshot_ms, limit=self.PAGE_SIZE, offset=self._offset,
            )
        except (ValueError, OSError, sqlite3.Error):
            self.clear_table()
            self.results_status.setText("Не удалось прочитать базу приложения.")
            return
        self._total = total
        self.table.setUpdatesEnabled(False)
        self.table.setSortingEnabled(False)
        try:
            has_active_shields = self._fill_table(rows, now_ms=snapshot_ms)
            # Measure once after the batch; continuous ResizeToContents can
            # stall Qt while replacing items in a visible full page.
            self.table.resizeColumnsToContents()
        finally:
            self.table.setSortingEnabled(True)
            self.table.setUpdatesEnabled(True)
        if has_active_shields:
            if not self.shield_timer.isActive():
                self.shield_timer.start()
        else:
            self.shield_timer.stop()
        shown = len(rows)
        first = self._offset + 1 if shown else 0
        self.results_status.setText(f"Найдено в базе: {total}. Показаны {first}–{self._offset + shown}.")
        self.page_label.setText(f"{self._offset // self.PAGE_SIZE + 1} / {max(1, (total + self.PAGE_SIZE - 1) // self.PAGE_SIZE)}")
        self.previous_button.setEnabled(self._offset > 0)
        self.next_button.setEnabled(self._offset + shown < total)

    def _fill_table(self, rows, *, now_ms: int | None = None) -> bool:
        snapshot_ms = self._now_ms() if now_ms is None else now_ms
        has_active_shields = False
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        for row, player in enumerate(rows):
            coords = f"{player.x}, {player.y}" if player.x is not None and player.y is not None else "—"
            alliance = player.union_tag or player.union_name
            shield, shield_sort, shield_tip = shield_cell_state(
                player.shield_end_ms, player.observed_has_shield, now_ms=snapshot_ms,
            )
            if (
                type(player.shield_end_ms) is int
                and player.shield_end_ms > snapshot_ms
                and shield_sort is not None
            ):
                has_active_shields = True
            fire = "Горит" if player.observed_had_fire is True else "Нет" if player.observed_had_fire is False else "—"
            values = [
                (_text(player.player_name), player.player_name.casefold()),
                (_text(player.city_level), player.city_level),
                (_text(alliance), alliance.casefold() if alliance else None),
                (_text(player.server_id), player.server_id),
                (coords, (player.x, player.y) if coords != "—" else None),
                (shield, shield_sort),
                (fire, player.observed_had_fire),
                (_text(player.last_seen_utc), player.last_seen_utc or None),
                (_text(player.player_id), self._id_sort_value(player.player_id)),
            ]
            for column, (display, value) in enumerate(values):
                item = _SortableItem(display, value, key=player.player_key)
                if column == 5:
                    item.setData(_SHIELD_END_ROLE, player.shield_end_ms)
                    item.setData(_SHIELD_FLAG_ROLE, player.observed_has_shield)
                    if shield_tip:
                        item.setToolTip(shield_tip)
                elif column == 7:
                    item.setToolTip("Время последнего наблюдения источником (UTC).")
                self.table.setItem(row, column, item)
        return has_active_shields

    def refresh_expired_shields(self, *, now_ms: int | None = None) -> int:
        snapshot_ms = self._now_ms() if now_ms is None else now_ms
        still_active = False
        expired_updates: list[tuple[_SortableItem, str, int | None, str]] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 5)
            if not isinstance(item, _SortableItem):
                continue
            end_ms = item.data(_SHIELD_END_ROLE)
            if type(end_ms) is not int or end_ms <= 0:
                continue
            if end_ms > snapshot_ms:
                if item.sort_value[0] is False:
                    still_active = True
                continue
            if item.text() != "Нет":
                text, sort_val, tip = shield_cell_state(
                    end_ms, item.data(_SHIELD_FLAG_ROLE), now_ms=snapshot_ms,
                )
                expired_updates.append((item, text, sort_val, tip))

        if expired_updates:
            was_updates = self.table.updatesEnabled()
            was_sorting = self.table.isSortingEnabled()
            self.table.setUpdatesEnabled(False)
            self.table.setSortingEnabled(False)
            try:
                for item, text, sort_val, tip in expired_updates:
                    item.sort_value = (sort_val is None, sort_val if sort_val is not None else 0)
                    item.setText(text)
                    item.setToolTip(tip)
            finally:
                self.table.setSortingEnabled(was_sorting)
                self.table.setUpdatesEnabled(was_updates)

        if not still_active:
            self.shield_timer.stop()
        return len(expired_updates)

    def next_page(self) -> None:
        if self._offset + self.PAGE_SIZE < self._total:
            self._offset += self.PAGE_SIZE
            self._load_page()

    def previous_page(self) -> None:
        if self._offset > 0:
            self._offset = max(0, self._offset - self.PAGE_SIZE)
            self._load_page()

    def clear_table(self) -> None:
        self.shield_timer.stop()
        self.table.setRowCount(0)
        self.results_status.setText("Таблица очищена. Записи остаются в базе.")
        self.page_label.setText("—")
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)

    def delete_selected(self) -> None:
        keys = {self.table.item(index.row(), 0).data(Qt.ItemDataRole.UserRole) for index in self.table.selectionModel().selectedRows()}
        keys.discard(None)
        if not keys:
            self.results_status.setText("Выберите строки для удаления.")
            return
        answer = QMessageBox.question(self, "Удалить игроков", f"Удалить выбранные записи ({len(keys)}) из базы приложения? Наблюдение остановится. Исходная база не изменится; при следующем импорте записи появятся снова.", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.poll_timer.stop()
        self.stop_live_monitor()
        self.watch_button.setText("Наблюдать за базой")
        self.watch_status.setText("Наблюдение остановлено.")
        try:
            self.store.delete_players(sorted(keys))
        except (ValueError, OSError, sqlite3.Error):
            self.results_status.setText("Удалить записи не удалось.")
            return
        self._load_page()

    def clear_database(self) -> None:
        answer = QMessageBox.question(self, "Очистить базу", "Удалить всех игроков из базы приложения? Исходная база и настройки останутся без изменений. При следующем импорте записи появятся снова.", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.poll_timer.stop()
        self.stop_live_monitor()
        self.watch_button.setText("Наблюдать за базой")
        try:
            self.store.clear()
        except (ValueError, OSError, sqlite3.Error):
            self.results_status.setText("Очистить базу не удалось.")
            return
        self._offset = 0
        self._load_page()

    def closeEvent(self, event) -> None:
        self.poll_timer.stop()
        self.shield_timer.stop()
        self.stop_live_monitor()
        super().closeEvent(event)

    @staticmethod
    def _id_sort_value(value):
        if value is None or value == "":
            return None
        value = str(value)
        return (0, int(value)) if value.isdecimal() else (1, value.casefold())
