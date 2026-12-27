from __future__ import annotations

import logging
import csv
import sys
from collections import Counter
from datetime import datetime
from dataclasses import replace
from pathlib import Path
from tempfile import mkdtemp

from PySide6.QtCore import QThread, QUrl, Qt, Signal, QTimer, QSize
from PySide6.QtGui import QDesktopServices, QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton, QSpinBox,
    QMenu, QToolButton, QInputDialog, QComboBox, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from core import METRICS, Result, export_report, run_scan
from drift_preflight import timing_text
from global_timing import DRIFT, GAP
from repair import DUET, MANUAL, apply_plan, backups_for, file_digest, plans_from_file, prepare, restore, save_plans, selected_plans
from manual_review import STATUSES as REVIEW_STATUSES, ReviewStore, blocking_reason, priority, review_required

from design import theme, button, row, label, icon

APP_DATA = Path.home() / ".ultrastar_timing_inspector"


from PySide6.QtWidgets import QStyledItemDelegate
from PySide6.QtGui import QPen
from PySide6.QtCore import QRectF

OPEN = "Prüfung offen"

def paint_check(painter, rect, state):
    painter.save()
    painter.setRenderHint(painter.RenderHint.Antialiasing)
    x,y=rect.center().x()-8,rect.center().y()-8
    painter.setPen(QPen(QColor("#72859C"),1))
    painter.setBrush(QColor("#111824" if state==Qt.Unchecked else "#63E2C2"))
    painter.drawRoundedRect(QRectF(x,y,16,16),3,3)
    painter.setPen(QPen(QColor("#102B27"),2))
    if state==Qt.Checked:
        painter.drawLine(x+3,y+8,x+7,y+12)
        painter.drawLine(x+7,y+12,x+13,y+4)
    elif state==Qt.PartiallyChecked:
        painter.drawLine(x+3,y+8,x+13,y+8)
    painter.restore()

class CheckHeader(QHeaderView):
    state=Qt.Unchecked
    def paintSection(self,painter,rect,index):
        painter.save()
        super().paintSection(painter,rect,index)
        painter.restore()
        if index==0: paint_check(painter,rect,self.state)

class CheckColumn(QStyledItemDelegate):
    def paint(self,painter,option,index):
        paint_check(painter,option.rect,Qt.CheckState(index.data(Qt.CheckStateRole)))
    def editorEvent(self,event,model,option,index):
        from PySide6.QtCore import QEvent
        if event.type()==QEvent.MouseButtonRelease and event.button()==Qt.LeftButton:
            value=Qt.Unchecked if index.data(Qt.CheckStateRole)==2 else Qt.Checked
            return model.setData(index,value,Qt.CheckStateRole)
        if event.type() in (QEvent.MouseButtonPress,QEvent.MouseButtonDblClick): return False
        return super().editorEvent(event,model,option,index)


class SearchLineEdit(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.search_glyph = QLabel(self)
        self.search_glyph.setPixmap(icon("search").pixmap(QSize(16, 16)))
        self.search_glyph.setFixedSize(20, 20)
        self.search_glyph.setAlignment(Qt.AlignCenter)
        self.search_glyph.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setTextMargins(30, 0, 5, 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.search_glyph.move(6, max(0, (self.height() - self.search_glyph.height()) // 2))

class StatusComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        arrow = icon("down", "#ACB9CB" if self.isEnabled() else "#798598")
        arrow.paint(painter, self.width() - 24, (self.height() - 16) // 2, 16, 16)


class NumericItem(QTableWidgetItem):
    def __init__(self, label, value):
        super().__init__(label)
        self.value = value

    def __lt__(self, other):
        return self.value < other.value


class ScanThread(QThread):
    progress = Signal(int, int, object, object)
    outcome = Signal(str, str, bool)

    def __init__(self, root, tolerance, parent=None, cached=False, only_paths=None, force_paths=None):
        super().__init__(parent)
        self.root = root
        self.tolerance = tolerance
        self.cached = cached
        self.only_paths = only_paths
        self.force_paths = force_paths
        self.control = {"paused": False, "cancel": False}
        self.stale_paths = set()

    def run(self):
        if self.cached:
            try:
                from core import analysis_cache_key, cache_latest_for_path, parse_txt, db_path
                import sqlite3, json
                from contextlib import closing
                database = db_path(self.root)
                if database.exists():
                    with closing(sqlite3.connect(database)) as conn:
                        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='results'").fetchone()
                        if exists:
                            entries={}
                            # Cached payloads may contain large per-song segment arrays.
                            # Restrict the rows fetched from the shared user database to
                            # the selected directory before decoding those payloads.
                            folder_name = self.root.name
                            if folder_name:
                                escaped = folder_name.replace("!", "!!").replace("%", "!%").replace("_", "!_")
                                query = "SELECT key,data FROM results WHERE data LIKE ? ESCAPE '!'"
                                rows = conn.execute(query, (f"%{escaped}%",))
                            else:
                                rows = conn.execute("SELECT key,data FROM results")
                            for key, raw in rows:
                                try:
                                    result=Result(**json.loads(raw))
                                    if Path(result.path).is_relative_to(self.root):
                                        entries.setdefault(result.path,{})[key]=result
                                except (TypeError, ValueError):
                                    continue
                            for index, (path, versions) in enumerate(entries.items(), 1):
                                if self.control["cancel"]:
                                    break
                                try:
                                    key=analysis_cache_key(parse_txt(Path(path)),self.tolerance)
                                    result=versions.get(key)
                                except (OSError, ValueError):
                                    continue
                                if result is None:
                                    result=cache_latest_for_path(self.root,Path(path))
                                    if result is not None:
                                        self.stale_paths.add(result.path)
                                if result:
                                    self.progress.emit(index,len(entries),None,result)
                self.outcome.emit("", "", self.control["cancel"])
            except Exception as error:
                self.outcome.emit("", str(error), False)
            return
        folder = None
        handler = None
        logger = logging.getLogger("core")
        try:
            parent = APP_DATA / "berichte"
            parent.mkdir(parents=True, exist_ok=True)
            folder = Path(mkdtemp(prefix=datetime.now().strftime("%Y-%m-%d_%H-%M-%S_"), dir=parent))
            handler = logging.FileHandler(folder / "ablauf.log", encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logger.addHandler(handler)
            results = run_scan(self.root, self.tolerance, self.progress.emit, self.control,
                               only_paths=self.only_paths, force_paths=self.force_paths)
            cancelled = self.control["cancel"]
            if results:
                export_report(results, folder / "analyse", complete=not cancelled)
            message = "" if results or cancelled else "Im gewählten Ordner wurden keine TXT-Dateien gefunden."
            self.outcome.emit(str(folder), message, cancelled)
        except Exception as error:
            logger.exception("Analyse oder Bericht konnte nicht abgeschlossen werden")
            self.outcome.emit(str(folder or ""), str(error), self.control["cancel"])
        finally:
            if handler:
                logger.removeHandler(handler)
                handler.close()


class RepairThread(QThread):
    outcome = Signal(object, str)

    def __init__(self, work, parent):
        super().__init__(parent)
        self.work = work

    def run(self):
        try:
            self.outcome.emit(self.work(), "")
        except Exception as error:
            self.outcome.emit([], str(error))


class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("UltraStar Timing Inspector")
        self.resize(1250, 770)
        self.results = {}
        self.counts = Counter()
        self.thread = None
        self.repair_thread = None
        self.registry = APP_DATA / "gap-freigaben.json"
        self.backup_root = APP_DATA / "gap-backups"
        try:
            self.plans = plans_from_file(self.registry)
        except (OSError, ValueError, TypeError):
            self.plans = {}
        self.eta = None
        self.close_pending = False
        self.selection = {}
        self.selection_root = None
        self.folder = None
        self.settings = APP_DATA / "settings.ini"
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        default_root = Path(r"D:/Programme/UltraStarPlay-v1.7.1-beta1-Windows64/songs")
        last = self.settings.read_text(encoding="utf-8").strip() if self.settings.exists() else ""
        self.root = QLineEdit(last or str(default_root))
        self.complete = False
        self._review_status = {}
        self.stale_paths = set()
        self._review_known = set()
        self.setMinimumSize(900, 580)
        theme(self)
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(22, 18, 22, 14)
        layout.setSpacing(12)

        heading = row(layout)
        heading.addWidget(label("Timing Inspector", "title"))
        heading.addStretch()
        self.menu = QMenu(self)
        self.more = QToolButton()
        self.more.setText("Weitere Optionen")
        self.more.setIcon(icon("more"))
        self.more.setPopupMode(QToolButton.InstantPopup)
        self.more.setMenu(self.menu)
        heading.addWidget(self.more)
        paths = row(layout)
        self.root.setReadOnly(True)
        self.root.setToolTip("Ordner der UltraStar-Songs")
        paths.addWidget(self.root, 1)
        self.pick_button = button(paths, "Ordner wählen", self.pick, "folder")
        self.start = button(paths, "Analyse starten", self.begin, "wave", role="primary")
        self.pause = button(paths, "", lambda: self.set_pause(True), "pause", "Nach aktuellem Song pausieren")
        self.resume = button(paths, "", lambda: self.set_pause(False), "play", "Analyse fortsetzen")
        self.cancel = button(paths, "", self.stop, "stop", "Analyse abbrechen")
        self.tol = QSpinBox(self)
        self.tol.setRange(50, 1000)
        self.tol.setValue(200)
        self.tol.hide()
        self.menu.addAction("Timing-Toleranz einstellen …", self.set_tolerance)
        self.load_cached = self.menu.addAction("Gespeicherte Ergebnisse aktualisieren", self.begin_cached)
        self.menu.addSeparator()
        self.open_reports = self.menu.addAction("Berichtsordner öffnen", self.show_reports)
        self.export = self.menu.addAction("Bericht exportieren …", self.report)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(7)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        self.report_status = label("Songordner wählen oder vorhandene Ergebnisse laden.")
        self.report_status.setWordWrap(True)
        layout.addWidget(self.report_status)

        toolbar = row(layout)
        self.filterbox = SearchLineEdit()
        self.filterbox.setPlaceholderText("Interpret, Titel oder Fehler suchen")
        self.filterbox.setMinimumWidth(185)
        toolbar.addWidget(self.filterbox, 1)
        self.status_filter = StatusComboBox()
        self.status_filter.setObjectName("statusFilter")
        self.status_filter.addItem("Alle Status", "")
        self.status_filter.setMinimumWidth(145)
        for status in REVIEW_STATUSES:
            self.status_filter.addItem(status, status)
        toolbar.addWidget(self.status_filter)
        self.csv_button = button(toolbar, "CSV exportieren", self.export_table_csv, "export")
        views = row(layout)
        self.all_filter = button(views, "Alle Songs", lambda: self.set_filter("all"))
        self.manual_only = button(views, "Manuell prüfen", lambda: self.set_filter("manual"))
        self.verified_only = button(views, "Reparierbar", lambda: self.set_filter("ready"))
        self.duet_only = button(views, "Duett-Reparatur", lambda: self.set_filter("duet"),
                                tip="Vermutete Duette und Duett-Reparaturvorschläge anzeigen")
        for control in (self.all_filter, self.manual_only, self.verified_only, self.duet_only):
            control.setCheckable(True)
        views.addStretch()
        self.review_start = button(views, "Prüfung fortsetzen", self.start_manual_review, "play")
        self.all_filter.setChecked(True)
        self.manual_only.toggled.connect(self.manual_filter_changed)
        self.verified_only.toggled.connect(self.apply_filter)
        self.filterbox.textChanged.connect(self.apply_filter)
        self.status_filter.currentIndexChanged.connect(self.apply_filter)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeader(CheckHeader(Qt.Horizontal,self.table))
        self.table.setItemDelegateForColumn(0,CheckColumn(self.table))
        self.table.setHorizontalHeaderLabels(
            ["", "", "Interpret", "Titel", "Fehlertyp", "Versatz (ms)", "Sicherheit", "Status"])
        self.table.horizontalHeaderItem(0).setToolTip("Alle sichtbaren Songs auswählen oder abwählen")
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        # Qt subtracts the table item's horizontal padding from the cell widget.
        for column, width in enumerate((42, 48, 150, 200, 190, 110, 95, 220)):
            self.table.setColumnWidth(column, width)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setStretchLastSection(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.sortItems(2,Qt.AscendingOrder)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self.header_click)
        self.table.model().layoutChanged.connect(self.apply_filter)
        self.table.itemChanged.connect(self.update_selection)
        self.table.currentCellChanged.connect(self.detail)
        self.table.cellDoubleClicked.connect(lambda r, _: self.open_timing_editor(r))
        self.detailbox = QTextEdit()
        self.detailbox.setReadOnly(True)
        self.detailbox.setMaximumHeight(150)
        self.detailbox.hide()
        layout.addWidget(self.table, 1)
        layout.addWidget(self.detailbox)

        self.stats = label("")
        self.stats.setWordWrap(True)
        layout.addWidget(self.stats)
        actions = row(layout)
        self.details_button = button(actions, "Details", lambda: self.detailbox.setVisible(not self.detailbox.isVisible()))
        self.edit_timing = button(actions, "Timing bearbeiten", self.open_timing_editor, "edit")
        self.restore_button = button(actions, "Wiederherstellen …", self.restore_current,
                                     tip="Originaldatei des markierten Songs aus dem Backup wiederherstellen")
        actions.addStretch()
        self.reanalyze_button = button(actions, "Song erneut analysieren", self.reanalyze_selected, "wave")
        self.verify_repairs = button(actions, "Reparatur prüfen", self.verify_selected, "check",
                                     "Prüft, ob die ausgewählten Songs automatisch korrigiert werden können. Schreibt keine Songdateien.")
        self.repair = button(actions, "Ausgewählte Songs reparieren …", self.repair_selected, role="primary")
        self.setCentralWidget(widget)
        self.root.textChanged.connect(self.refresh_stats)
        self.refresh_controls()
        self.refresh_stats()

    def set_filter(self, name):
        self.duet_only.setChecked(name == "duet")
        self.all_filter.setChecked(name == "all")
        self.manual_only.setChecked(name == "manual")
        self.verified_only.setChecked(name == "ready")
        self.apply_filter()

    def set_tolerance(self):
        value, ok = QInputDialog.getInt(self, "Timing-Toleranz", "Toleranz in Millisekunden",
                                        self.tol.value(), 50, 1000, 10)
        if ok and value != self.tol.value():
            self.tol.setValue(value)
            self.begin_cached()

    def pick(self):
        path = QFileDialog.getExistingDirectory(self, "Songverzeichnis wählen", self.root.text())
        if path:
            self.root.setText(path)
            self.selection.clear()
            self.begin_cached()

    def open_timing_editor(self, row=None):
        if self.thread or self.repair_thread:
            return
        from repair import song_path
        from timing_editor import TimingEditor

        root = self.current_root()
        cell = self.table.item(self.table.currentRow() if row is None else row, 0)
        if cell:
            source = cell.data(Qt.UserRole)
            if self.manual_only.isChecked() and source in self.manual_queue():
                self.start_manual_review(source)
                return
        else:
            source, _ = QFileDialog.getOpenFileName(self, "Songchart wählen", str(root), "UltraStar (*.txt)")
            if not source:
                return
        try:
            path = song_path(root, source)
            editor = TimingEditor(root, self.backup_root, path, result=self.results.get(str(path)),
                                  plan=self.plans.get(str(path)), parent=self)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Timing bearbeiten", str(error))
            return
        editor.saved.connect(lambda path, backup: self.editor_saved(path,backup,editor.keep_open.isChecked()))
        editor.exec()
        editor.deleteLater()

    def editor_saved(self,path,backup,keep_open):
        self.review_store().set_status(path,OPEN if keep_open else "Manuell korrigiert")
        self._review_known.add(path)
        self._review_status.pop(path,None)
        self.repair_outcome([(path,OPEN if keep_open else MANUAL,backup,None)],"")

    def restore_open_rows(self):
        from core import parse_txt
        store=self.review_store()
        self._review_known=store.known_paths()
        for path in self._review_known:
            if not Path(path).is_file() or store.status(path)!=OPEN: continue
            self.plans.pop(path,None)
            if path not in self.results:
                try:
                    song=parse_txt(Path(path))
                except (ValueError,OSError):
                    continue
                count=len(self.results)+1
                self.add_result(count,count,None,Result(path,song.artist,song.title,"Timing",None,0,OPEN))
            else:
                self.results[path].status=OPEN
        for row in range(self.table.rowCount()):
            path=self.table.item(row,0).data(Qt.UserRole)
            if self.results[path].status==OPEN:
                self.table.item(row,7).setText(OPEN)
                self.register_status_filter(OPEN)
                if self.results[path].deviation_ms is None: self.table.item(row,5).setText("—")

    def review_store(self):
        root = self.current_root()
        if getattr(self, "_review_root", None) != root:
            self._review_root = root
            self._review_store = ReviewStore(root)
            self._review_status.clear()
            self._review_known = self._review_store.known_paths()
        return self._review_store

    def manual_filter_changed(self):
        if self.manual_only.isChecked():
            self.verified_only.setChecked(False)
            self.table.sortItems(4, Qt.SortOrder.DescendingOrder)
        self.apply_filter()

    def cached_status(self, store, path):
        if path not in self._review_status:
            self._review_status[path] = store.status(path) if path in self._review_known else "Ungeprüft"
        return self._review_status[path]

    def manual_queue(self):
        store = self.review_store()
        self._review_known = store.known_paths()
        self._review_status.clear()
        return sorted((result.path for result in self.results.values()
                       if review_required(result, self.plans.get(result.path), self.cached_status(store, result.path))),
                      key=lambda path: (-priority(self.results[path]), path.casefold()))

    def load_cached_results(self):
        if self.thread or self.repair_thread:
            return
        from core import analysis_cache_key, cache_get, cache_latest_for_path, discover, parse_txt
        root = self.current_root()
        self.results.clear()
        self.counts.clear()
        self.table.setRowCount(0)
        self._loading_cached = True
        self.table.setSortingEnabled(False)
        loaded = 0
        try:
            for path in discover(root):
                try:
                    song = parse_txt(path)
                    result = cache_get(root, analysis_cache_key(song, self.tol.value()))
                    stale = result is None
                    if stale:
                        result = cache_latest_for_path(root, path)
                except (OSError, ValueError):
                    continue
                if result:
                    loaded += 1
                    self.add_result(loaded, loaded, None, result)
                    if stale:
                        self.stale_paths.add(result.path)
                        self.refresh_stale_row(result.path)
            self.restore_open_rows()
        finally:
            self._loading_cached = False
            self.table.setSortingEnabled(True)
        self.apply_filter()
        self.report_status.setText(f"{loaded} gespeicherte Ergebnisse geladen")
        self.refresh_stats()

    def refresh_stale_row(self, path):
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.UserRole) == path:
                status = self.table.item(row, 7)
                status.setText("Analyse veraltet")
                self.register_status_filter("Analyse veraltet")
                status.setToolTip("TXT- oder Audiodatei wurde seit der letzten Analyse geändert. Song auswählen und einzeln neu analysieren.")
                status.setForeground(QColor("#F2C281"))
                break

    def reanalyze_selected(self):
        if self.thread or self.repair_thread:
            return
        paths = self.chosen_paths()
        if not paths:
            QMessageBox.information(self, "Songs erneut analysieren", "Bitte wähle mindestens einen Song über seine Checkbox aus.")
            return
        missing = [path for path in paths if not Path(path).is_file()]
        if missing:
            QMessageBox.warning(self, "Songs erneut analysieren", f"{len(missing)} ausgewählte TXT-Datei(en) wurden nicht gefunden. Aktualisiere die Songliste.")
            return
        self.progress.setRange(0, 0)
        count = len(paths)
        self.report_status.setText(f"{count} ausgewählte(r) Song(s) werden einzeln neu analysiert …")
        self._loading_cached = True
        self.thread = ScanThread(self.current_root(), self.tol.value(), self,
                                 only_paths=set(paths), force_paths=set(paths))
        self.thread.progress.connect(self.add_result)
        self.thread.outcome.connect(self.finished)
        self.thread.finished.connect(self.thread_finished)
        self.thread.start()
        self.refresh_controls()
        self.refresh_stats()

    def start_manual_review(self, start_path=None):
        if self.thread or self.repair_thread:
            return
        if not self.results:
            self.load_cached_results()
        queue = self.manual_queue()
        if not queue:
            QMessageBox.information(self, "Manuelle Prüfung", "Keine offenen Timing-Befunde in der Ergebnisliste.")
            return
        store = self.review_store()
        current = start_path if start_path in queue else store.position()
        index = queue.index(current) if current in queue else 0
        while 0 <= index < len(queue):
            path = queue[index]
            store.set_position(path)
            result = self.results[path]
            chart = Path(path)
            try:
                from core import parse_txt, note_ms
                from timing_editor import TimingEditor
                song = parse_txt(chart)
                times = sorted(note_ms(song, note.beat) for note in song.notes)
                sections = [round(times[round((len(times)-1)*fraction)])
                            for fraction in (0, .5, 1)]
                stale = store.status(path) == "Erneute Prüfung erforderlich"
                editor = TimingEditor(self.current_root(), self.backup_root, chart,
                                      result=None if stale else result,
                                      plan=None if stale else self.plans.get(path), parent=self)
                editor.configure_review(index+1, len(queue),
                                        ("Dateien wurden seit der letzten Prüfung geändert. Messvorschläge prüfen."
                                         if stale else blocking_reason(result, self.plans.get(path))), sections)
            except (OSError, ValueError, IndexError) as error:
                QMessageBox.warning(self, "Manuelle Prüfung", f"{chart.name}\n{error}")
                store.set_status(path, "Erneute Prüfung erforderlich")
                index += 1
                continue
            action = []
            editor.saved.connect(lambda path, backup: self.editor_saved(path,backup,editor.keep_open.isChecked()))
            editor.review_decision.connect(action.append)
            editor.exec()
            editor.deleteLater()
            if not action:
                break
            decision = action[0]
            if decision == "Zurück":
                index = max(0, index-1)
            else:
                store.set_status(path, decision)
                self._review_known.add(path)
                index += 1
            self._review_status.pop(path, None)
            self.apply_filter()
        store.set_position(queue[index] if index < len(queue) else None)

    def begin_cached(self):
        self.begin(cached=True)

    def begin(self, cached=False):
        if self.thread is not None or self.repair_thread is not None:
            return
        path = Path(self.root.text().strip()).expanduser()
        if not self.root.text().strip() or not path.is_dir():
            QMessageBox.warning(self, "Songverzeichnis", "Bitte wähle einen vorhandenen Ordner.")
            return
        path = path.resolve()
        self.settings.write_text(str(path), encoding="utf-8")
        self._review_status.clear()
        self._review_known = self.review_store().known_paths()
        self.stale_paths.clear()
        if self.selection_root != path:
            self.selection.clear()
            self.selection_root = path
        self.results.clear()
        self.counts.clear()
        self.table.setRowCount(0)
        self.detailbox.clear()
        self.eta = None
        self.folder = None
        self.progress.setRange(0, 0)
        self.report_status.setText("Songdateien werden gesucht …")
        self._loading_cached = True
        self.table.setSortingEnabled(False)
        self.thread = ScanThread(path, self.tol.value(), self, cached=cached)
        self.thread.progress.connect(self.add_result)
        self.thread.outcome.connect(self.finished)
        self.thread.finished.connect(self.thread_finished)
        self.thread.start()
        self.refresh_controls()
        self.refresh_stats()

    def set_pause(self, paused):
        if self.thread and not self.thread.control["cancel"]:
            self.thread.control["paused"] = paused
            self.report_status.setText("Pause nach dem aktuellen Song angefordert." if paused else "Analyse läuft …")
            self.refresh_controls()
            self.refresh_stats()

    def stop(self):
        if self.thread:
            self.thread.control["cancel"] = True
            self.thread.control["paused"] = False
            self.report_status.setText("Der aktuelle Song wird beendet und gespeichert …")
            self.refresh_controls()

    def add_result(self, number, total, eta, result):
        for existing_row in range(self.table.rowCount() - 1, -1, -1):
            item = self.table.item(existing_row, 0)
            if item and item.data(Qt.UserRole) == result.path:
                self.table.removeRow(existing_row)
        self.results[result.path] = result
        self.stale_paths.discard(result.path)
        self.counts[result.status] += 1
        self.eta = eta
        self.progress.setRange(0, total)
        self.progress.setValue(number)
        self.progress.setFormat(f"{number} / {total} Songs")
        if self.thread and not any(self.thread.control.values()):
            self.report_status.setText("Gespeicherte Ergebnisse werden geladen …" if self.thread.cached else f"Analyse läuft · {number} / {total} Songs")
        sorting = self.table.isSortingEnabled() and not getattr(self, "_loading_cached", False)
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        row = self.table.rowCount()
        self.table.insertRow(row)
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        check.setCheckState(Qt.Checked if self.selection.get(result.path, False) else Qt.Unchecked)
        check.setData(Qt.UserRole, result.path)
        self.table.setItem(row, 0, check)
        folder_cell = QWidget(self.table)
        folder_layout = QHBoxLayout(folder_cell)
        folder_layout.setContentsMargins(0, 0, 0, 0)
        folder_layout.setSpacing(0)
        folder_button = QToolButton(self.table)
        folder_button.setObjectName("rowFolder")
        folder_button.setIcon(icon("folder"))
        folder_button.setIconSize(QSize(18, 18))
        folder_button.setFixedSize(26, 26)
        folder_button.setCursor(Qt.PointingHandCursor)
        folder_button.setToolTip("Ordner dieser TXT-Datei in Explorer öffnen")
        folder_button.setAccessibleName("Songordner öffnen")
        folder_button.clicked.connect(lambda checked=False, button=folder_button: self.open_table_song_folder(button))
        folder_layout.addWidget(folder_button, 0, Qt.AlignCenter)
        self.table.setCellWidget(row, 1, folder_cell)
        deviation = result.deviation_ms
        values = (
            QTableWidgetItem(result.artist), QTableWidgetItem(result.title), QTableWidgetItem(result.error_type),
            NumericItem("—" if deviation is None else f"{abs(deviation):.0f}", abs(deviation) if deviation is not None else -1),
            NumericItem(f"{result.confidence:.0%}", result.confidence), QTableWidgetItem("Global unauffällig" if result.status == "Kein signifikanter globaler Timingfehler erkannt" else result.status),
        )
        plan = self.plans.get(result.path)
        if plan:
            values[-1].setText("Reparatur verifiziert" if plan.accepted else "Manuell prüfen")
            values[-1].setToolTip(self.plan_summary(plan))
            values[-1].setForeground(QColor("#66E3C6" if plan.accepted else "#F2C281"))
        if result.path in self.stale_paths:
            values[-1].setText("Analyse veraltet")
            values[-1].setToolTip("TXT- oder Audiodatei wurde seit der letzten Analyse geändert. Song auswählen und einzeln neu analysieren.")
            values[-1].setForeground(QColor("#F2C281"))
        self.register_status_filter(values[-1].text())
        for column, item in enumerate(values, 2):
            self.table.setItem(row, column, item)
        self.table.setSortingEnabled(sorting)
        self.table.blockSignals(False)
        if not getattr(self, "_loading_cached", False):
            self.apply_filter()

    def apply_filter(self, *_):
        if getattr(self, "_loading_cached", False):
            return
        self.all_filter.setChecked(not any(control.isChecked() for control in
                                           (self.manual_only, self.verified_only, self.duet_only)))
        query = self.filterbox.text().strip().casefold()
        chosen_status = self.status_filter.currentData()
        store = self.review_store() if self.manual_only.isChecked() or chosen_status in REVIEW_STATUSES else None
        for row in range(self.table.rowCount()):
            match = not query or any(query in item.text().casefold() for col in range(2, 8)
                                     if (item := self.table.item(row, col)) is not None)
            if self.duet_only.isChecked():
                check = self.table.item(row, 0)
                match = bool(match and check and self.is_duet_candidate(check.data(Qt.UserRole)))
            if self.verified_only.isChecked():
                item = self.table.item(row, 0)
                plan = self.plans.get(item.data(Qt.UserRole)) if item else None
                match = bool(match and plan and plan.accepted)
            if self.manual_only.isChecked():
                item = self.table.item(row, 0)
                path = item.data(Qt.UserRole) if item else None
                match = bool(match and path in self.results and review_required(
                    self.results[path], self.plans.get(path), self.cached_status(store, path)))
                if path in self.results:
                    self.table.item(row, 7).setToolTip(
                        f'{self.cached_status(store, path)} · {blocking_reason(self.results[path], self.plans.get(path))}')
            if chosen_status:
                check = self.table.item(row, 0)
                path = check.data(Qt.UserRole) if check else None
                if chosen_status in REVIEW_STATUSES:
                    status_match = bool(path and self.cached_status(store, path) == chosen_status)
                else:
                    status_match = self.table.item(row, 7).text() == chosen_status
                match = bool(match and status_match)
            self.table.setRowHidden(row, not match)
        self.refresh_stats()

    def register_status_filter(self, status):
        if status and self.status_filter.findData(status) < 0:
            self.status_filter.addItem(status, status)

    def update_selection(self, item):
        if item.column() == 0:
            self.selection[item.data(Qt.UserRole)] = item.checkState() == Qt.Checked
            self.refresh_stats()

    def header_click(self, column):
        if column != 0:
            return
        visible = [self.table.item(row, 0) for row in range(self.table.rowCount()) if not self.table.isRowHidden(row)]
        checked = bool(visible) and not all(item.checkState() == Qt.Checked for item in visible)
        self.table.blockSignals(True)
        for item in visible:
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.selection[item.data(Qt.UserRole)] = checked
        self.table.blockSignals(False)
        self.refresh_stats()

    def refresh_stats(self):
        visible = [self.table.item(row, 0) for row in range(self.table.rowCount())
                   if not self.table.isRowHidden(row) and self.table.item(row, 0) is not None]
        active = sum(item.checkState() == Qt.Checked for item in visible)
        header=self.table.horizontalHeader()
        header.state=Qt.Unchecked if not active else Qt.Checked if active==len(visible) else Qt.PartiallyChecked
        header.viewport().update()
        running = bool(self.thread or self.repair_thread)
        duet_mode = self.duet_only.isChecked()
        repairable = len(self.approved_selection())
        self.repair.setText("Duette reparieren …" if duet_mode else "Auswahl reparieren …")
        self.repair.setVisible(bool(repairable))
        self.repair.setEnabled(bool(repairable) and not running)
        self.verify_repairs.setText("Duette prüfen" if duet_mode else "Reparatur prüfen")
        self.verify_repairs.setVisible(bool(active))
        self.verify_repairs.setEnabled(bool(active) and not running)
        self.stats.setText(f"{len(visible):,} von {len(self.results):,} Songs  ·  {active} ausgewählt".replace(",", "."))
        selected = [item for item in visible if item.checkState() == Qt.Checked]
        if active == 1:
            self.check_result_freshness(selected[0].data(Qt.UserRole))
        self.reanalyze_button.setText("Song erneut analysieren" if active == 1 else "Ausgewählte Songs erneut analysieren")
        self.reanalyze_button.setEnabled(active > 0 and not running)
        if self.thread and self.eta is not None and not self.thread.control["paused"]:
            minutes, seconds = divmod(round(self.eta), 60)
            self.stats.setText(self.stats.text()+f"  ·  Restzeit {minutes} min {seconds:02d} s")

    def check_result_freshness(self, path):
        if path in self.stale_paths or path not in self.results:
            return
        result = self.results[path]
        if result.error_type in {"Audioanalyse", "Audio fehlt", "Lesefehler"}:
            return
        try:
            from core import analysis_cache_key, cache_get, parse_txt
            current = parse_txt(Path(path))
            up_to_date = cache_get(self.current_root(), analysis_cache_key(current, self.tol.value()))
        except (OSError, ValueError):
            up_to_date = None
        if up_to_date is None:
            self.stale_paths.add(path)
            self.refresh_stale_row(path)

    def refresh_controls(self):
        running = self.thread is not None or self.repair_thread is not None
        scanning = self.thread is not None
        paused = scanning and self.thread.control["paused"]
        stopping = scanning and self.thread.control["cancel"]
        ready = not running
        for widget in (self.root, self.pick_button, self.start, self.more, self.filterbox,
                       self.status_filter, self.all_filter, self.verified_only, self.manual_only,
                       self.duet_only, self.review_start, self.edit_timing, self.restore_button):
            widget.setEnabled(ready)
        self.start.setVisible(not scanning)
        self.pause.setVisible(scanning and not self.thread.cached and not paused)
        self.resume.setVisible(scanning and not self.thread.cached and paused)
        self.cancel.setVisible(scanning)
        self.pause.setEnabled(scanning and not stopping)
        self.resume.setEnabled(scanning and not stopping)
        self.cancel.setEnabled(scanning and not stopping)
        self.progress.setVisible(scanning)
        self.open_reports.setEnabled(self.folder is not None)
        self.export.setEnabled(bool(self.results) and ready)

    def detail(self, row, *_):
        cell = self.table.item(row, 0) if row >= 0 else None
        result = self.results.get(cell.data(Qt.UserRole)) if cell else None
        if not result:
            self.detailbox.clear()
            return
        self.check_result_freshness(result.path)
        lines = [f"{result.artist} — {result.title}",
                 ("Analyse veraltet · TXT- oder Audiodatei seit der letzten Analyse geändert"
                  if result.path in self.stale_paths else result.status)]
        for label in METRICS:
            metric = result.metrics.get(label, {})
            value = metric.get("ms")
            estimate = f" · {value:+.0f} ms" if value is not None else ""
            lines.append(f'{label} · {metric.get("state", "unsicher")}{estimate}')
        plan = self.plans.get(result.path)
        if plan:
            lines += ["", self.plan_summary(plan)]
        self.detailbox.setPlainText("\n".join([*lines, "", result.detail, result.path]))

    def finished(self, folder, error, cancelled):
        self.folder = Path(folder) if folder else None
        self.complete = not cancelled and not error
        if self.progress.maximum() == 0:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
        if error:
            self.report_status.setText(f"Durchlauf beendet · {error}")
        elif cancelled:
            self.report_status.setText("Abgebrochen. „Analyse starten“ verwendet gespeicherte Ergebnisse.")
        elif self.thread and self.thread.only_paths:
            count = len(self.thread.only_paths)
            self.report_status.setText(f"Einzelanalyse abgeschlossen · {count} ausgewählte(r) Song(s) aktualisiert.")
        else:
            self.report_status.setText("Durchlauf abgeschlossen. Analyse und Top 15 liegen im Berichtsordner.")

    def thread_finished(self):
        cached = self.thread.cached
        stale = set(self.thread.stale_paths)
        self.thread.deleteLater()
        self.thread = None
        self._loading_cached = False
        if cached:
            self.merge_saved_plans()
        self.stale_paths.update(stale)
        for path in stale:
            self.refresh_stale_row(path)
        self._loading_cached=True
        self.restore_open_rows()
        self._loading_cached=False
        self.table.setSortingEnabled(True)
        self.apply_filter()
        if cached and self.complete:
            self.complete = False
            if stale:
                self.report_status.setText(f"{len(self.results)} gespeicherte Ergebnisse geladen · {len(stale)} veraltet. Veraltete Songs einzeln auswählen und neu analysieren.")
            else:
                self.report_status.setText(f"{len(self.results)} gespeicherte Ergebnisse geladen. Neue Songs mit „Analyse starten“ hinzufügen.")
        self.refresh_controls()
        self.refresh_stats()
        if self.close_pending:
            self.close()

    def show_reports(self):
        if self.folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))

    def open_table_song_folder(self, button):
        row = self.table.indexAt(button.mapTo(self.table.viewport(), button.rect().center())).row()
        item = self.table.item(row, 0) if row >= 0 else None
        path = item.data(Qt.UserRole) if item else None
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve().parent)))

    def export_table_csv(self):
        if not self.results:
            QMessageBox.information(self, "CSV exportieren", "Es liegen noch keine Analyseergebnisse vor.")
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "Analyseergebnisse als CSV speichern", "analyse-export.csv", "CSV-Datei (*.csv)")
        if not filename:
            return
        from core import parse_txt
        review_store = self.review_store()
        self._review_known = review_store.known_paths()
        self._review_status.clear()

        fields = ["Interpret", "Titel", "TXT-Pfad", "Audiopfad", "Status", "Manueller Prüfstatus", "Fehlertyp",
                  "Abweichung (ms)", "Sicherheit", "GAP (ms)", "BPM"]
        for metric in METRICS:
            fields.extend((f"{metric} Status", f"{metric} (ms)", f"{metric} Sicherheit", f"{metric} Details"))
        fields.extend(("Reparaturtyp", "Reparatur verifiziert", "Reparaturdetails", "Analysedetails"))
        try:
            with open(filename, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                for result in sorted(self.results.values(), key=lambda entry: (entry.artist.casefold(), entry.title.casefold())):
                    try:
                        song = parse_txt(Path(result.path))
                        gap, bpm = song.gap, song.bpm
                    except (OSError, ValueError):
                        gap = bpm = ""
                    row_data = {
                        "Interpret": result.artist, "Titel": result.title, "TXT-Pfad": result.path,
                        "Audiopfad": result.audio, "Status": result.status,
                        "Manueller Prüfstatus": self.cached_status(review_store, result.path),
                        "Fehlertyp": result.error_type,
                        "Abweichung (ms)": "" if result.deviation_ms is None else result.deviation_ms,
                        "Sicherheit": result.confidence, "GAP (ms)": gap, "BPM": bpm,
                        "Analysedetails": result.detail,
                    }
                    for metric_name in METRICS:
                        metric = result.metrics.get(metric_name, {})
                        row_data[f"{metric_name} Status"] = metric.get("state", "")
                        row_data[f"{metric_name} (ms)"] = metric.get("ms", "")
                        row_data[f"{metric_name} Sicherheit"] = metric.get("confidence", "")
                        row_data[f"{metric_name} Details"] = repr(metric)
                    plan = self.plans.get(result.path)
                    if plan:
                        row_data["Reparaturtyp"] = plan.kind
                        row_data["Reparatur verifiziert"] = plan.accepted
                        row_data["Reparaturdetails"] = self.plan_summary(plan)
                    writer.writerow(row_data)
        except OSError as error:
            QMessageBox.warning(self, "CSV exportieren", f"Die CSV-Datei konnte nicht geschrieben werden.\n{error}")
            return
        self.report_status.setText(f"CSV exportiert · {filename}")

    def report(self):
        if not self.results:
            return
        destination = str((self.folder or APP_DATA) / "analyse-export.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Bericht exportieren", destination, "CSV (*.csv)")
        if path:
            try:
                export_report(list(self.results.values()), Path(path).with_suffix(""), self.complete)
            except OSError as error:
                QMessageBox.warning(self, "Bericht konnte nicht exportiert werden", str(error))

    def current_root(self):
        return Path(self.root.text().strip()).expanduser().resolve()

    def chosen_paths(self):
        if not self.root.text().strip():
            return []
        root = self.current_root()
        return [item.data(Qt.UserRole) for r in range(self.table.rowCount())
                if not self.table.isRowHidden(r) and (item := self.table.item(r, 0))
                and item.checkState() == Qt.Checked and Path(item.data(Qt.UserRole)).is_relative_to(root)]

    def approved_selection(self):
        approved = selected_plans(self.plans, self.chosen_paths())
        return [plan for plan in approved if plan.kind == DUET] if self.duet_only.isChecked() else approved

    def is_duet_candidate(self, path):
        result = self.results[path]
        plan = self.plans.get(path)
        return bool((plan and plan.kind == DUET) or
                    ("Vermutetes Duett" in result.error_type and result.status not in {"Repariert", MANUAL}))

    @staticmethod
    def plan_summary(plan):
        proof = plan.verification or {}
        before, after = proof.get("before"), proof.get("after")
        if plan.kind == DUET:
            split = f"TXT-Zeile {plan.split_line}" if plan.split_line else "keine sichere Trennstelle"
            if before and after:
                conflicts = (f" · Überschneidungen {before.get('overlap_pairs', 0)} → {after.get('overlap_pairs', 0)}"
                             f" · Phrasenmarker {before.get('phrase_marker_conflicts', 0)} → {after.get('phrase_marker_conflicts', 0)}")
            else:
                conflicts = ""
            state = "manuell bestätigbar" if plan.accepted else "gesperrt"
            reason = plan.reason or " ".join(proof.get("reasons", []))
            return (f"Duett · {state} · Trennstelle {split} · P1 {plan.p1_count} Noten · P2 {plan.p2_count} Noten"
                    f"{conflicts} · Namen {plan.p1_name} / {plan.p2_name}" + (f" · {reason}" if reason else ""))
        if plan.kind == DRIFT:
            timeline = timing_text(proof)
            difference = f" · {timeline}" if timeline else ""
        else:
            difference = f' · Median |Abweichung| {before["abs_ms"]:.0f} → {after["abs_ms"]:.0f} ms' if before and after else ""
        reason = plan.reason or " ".join(proof.get("reasons", []))
        gaps = f" · GAP {plan.old_gap:g} → {plan.new_gap:g} ms" if plan.old_gap is not None and plan.new_gap is not None else ""
        state = "Reparatur verifiziert" if plan.accepted else "Reparatur gesperrt"
        bpm = f" · BPM {plan.old_bpm:g} → {plan.new_bpm:.6f}" if plan.old_bpm is not None and plan.new_bpm is not None else ""
        kind = f"{plan.kind} (GAP und Drift gemeinsam)" if plan.kind == DRIFT and plan.combined else plan.kind
        return f"{kind} · {state}{bpm}{gaps}{difference}" + (f" · {reason}" if reason else "")

    def merge_saved_plans(self):
        from core import parse_txt
        root = self.current_root()
        self._loading_cached = True
        try:
            for path, plan in self.plans.items():
                chart = Path(path)
                if path in self.results or not chart.is_relative_to(root):
                    continue
                try:
                    if plan.txt_hash != file_digest(chart):
                        continue
                    song = parse_txt(chart)
                except (OSError, ValueError):
                    continue
                proof = plan.verification or {}
                before = proof.get("before") or {}
                result = Result(path, song.artist, song.title, plan.kind,
                                before.get("offset_ms", before.get("drift_ms")),
                                proof.get("gap_confidence", proof.get("confidence", 0.)),
                                "Reparatur verifiziert" if plan.accepted else "Reparatur gesperrt",
                                self.plan_summary(plan))
                self.add_result(len(self.results)+1, len(self.results)+1, None, result)
        finally:
            self._loading_cached = False

    def launch_repair_job(self, work):
        self.repair_thread = RepairThread(work, self)
        self.repair_thread.outcome.connect(self.repair_outcome)
        self.repair_thread.finished.connect(self.repair_finished)
        self.repair_thread.start()
        self.report_status.setText("Timing-Prüfung läuft …")
        self.refresh_controls()
        self.refresh_stats()

    def verify_selected(self):
        if self.thread or self.repair_thread:
            return
        root = self.current_root()
        candidates = []
        for path in self.chosen_paths():
            metrics = self.results[path].metrics
            result = self.results[path]
            plan = self.plans.get(path)
            if self.is_duet_candidate(path):
                candidates.append((path, DUET))
            elif self.duet_only.isChecked():
                continue
            elif (plan and plan.kind == DRIFT) or metrics.get(DRIFT, {}).get("state") == "auffällig":
                candidates.append((path, DRIFT))
            elif plan or metrics.get(GAP, {}).get("state") == "auffällig":
                candidates.append((path, GAP))
        if not candidates:
            QMessageBox.information(self, "Timing-Prüfung", "Keine ausgewählten Timing-Kandidaten.")
            return

        def work():
            checks = [prepare(root, path, kind=kind) for path, kind in candidates]
            return [(plan.path, "Verifiziert" if plan.accepted else "Gesperrt", self.plan_summary(plan), plan) for plan in checks]

        self.launch_repair_job(work)

    def repair_selected(self):
        if self.thread or self.repair_thread:
            return
        approved = self.approved_selection()
        if not approved:
            return
        root = self.current_root()
        dialog = QDialog(self)
        dialog.setWindowTitle("Duett-Reparatur prüfen und speichern" if self.duet_only.isChecked()
                              else "Korrekturen prüfen und speichern")
        dialog.resize(850, 600)
        layout = QVBoxLayout(dialog)
        selected = len(self.chosen_paths())
        layout.addWidget(QLabel(f"{selected} ausgewählt · {len(approved)} verifiziert · {selected-len(approved)} werden übersprungen"))
        timing_plans = [plan for plan in approved if plan.kind != DUET]
        if timing_plans:
            listing = QTextEdit()
            listing.setReadOnly(True)
            listing.setPlainText("\n\n".join(f"{plan.title}\n{self.plan_summary(plan)}" for plan in timing_plans))
            layout.addWidget(listing)
        duet_edits = {}
        if any(plan.kind == DUET for plan in approved):
            layout.addWidget(QLabel("Duett-Vorschau · bestehende Stimmnamen bleiben unverändert"))
            duet_preview = QTextEdit()
            duet_preview.setReadOnly(True)
            duet_rows = []
            for plan in approved:
                if plan.kind != DUET:
                    continue
                row = QHBoxLayout()
                row.addWidget(QLabel(f"{plan.title} · P1"))
                p1 = QLineEdit(plan.p1_name)
                p1.setEnabled(not plan.p1_header_present)
                row.addWidget(p1)
                row.addWidget(QLabel("P2"))
                p2 = QLineEdit(plan.p2_name)
                p2.setEnabled(not plan.p2_header_present)
                row.addWidget(p2)
                layout.addLayout(row)
                duet_edits[plan.path] = (p1, p2, plan)
                duet_rows.append((plan, p1, p2))

            def update_duet_preview(*_):
                parts = []
                for plan, p1, p2 in duet_rows:
                    lines = [f"{plan.title}",
                             f"Trennstelle vor TXT-Zeile {plan.split_line} · P1 {plan.p1_count} Noten · P2 {plan.p2_count} Noten",
                             f"Überschneidungen {plan.overlap_before} → {plan.overlap_after} · "
                             f"Phrasenmarker {plan.phrase_before} → {plan.phrase_after}"]
                    if not plan.p1_header_present:
                        lines.append(f"+ #P1:{p1.text()}")
                    else:
                        lines.append(f"= #P1:{plan.p1_name} (bestehend)")
                    if not plan.p2_header_present:
                        lines.append(f"+ #P2:{p2.text()}")
                    else:
                        lines.append(f"= #P2:{plan.p2_name} (bestehend)")
                    lines.extend(("+ P1 vor der ersten Note", f"+ P2 vor der Note an Zeile {plan.split_line}",
                                  "Geändert werden nur diese Header-/Stimmwechselzeilen."))
                    parts.append("\n".join(lines))
                duet_preview.setPlainText("\n\n".join(parts))

            for _, p1, p2 in duet_rows:
                p1.textChanged.connect(update_duet_preview)
                p2.textChanged.connect(update_duet_preview)
            update_duet_preview()
            layout.addWidget(duet_preview, 1)
        layout.addWidget(label("Beim Speichern wird jede Korrektur erneut geprüft und ein Backup angelegt."))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        preview = buttons.addButton("Vorschau ohne Speichern", QDialogButtonBox.ActionRole)
        write = buttons.addButton("Mit Backup speichern", QDialogButtonBox.AcceptRole)
        write.setObjectName("primary")
        preview.clicked.connect(lambda: dialog.done(2))
        buttons.button(QDialogButtonBox.Cancel).setDefault(True)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        decision = dialog.exec()
        if decision not in (2, QDialog.Accepted):
            return
        dry = decision == 2
        if duet_edits:
            updated = []
            for plan in approved:
                if plan.kind == DUET:
                    p1, p2, _ = duet_edits[plan.path]
                    plan = replace(plan, p1_name=p1.text().strip(), p2_name=p2.text().strip())
                    if not plan.p1_name or not plan.p2_name:
                        QMessageBox.warning(self, "Stimmbezeichnungen", "Beide Stimmbezeichnungen müssen einen Wert haben.")
                        return
                    self.plans[plan.path] = plan
                updated.append(plan)
            approved = updated

        def work():
            rows = []
            for plan in approved:
                try:
                    state, detail, pending = apply_plan(root, self.backup_root, plan,
                                                       confirmed=not dry, dry_run=dry)
                except Exception as error:
                    state, detail, pending = "Fehler", str(error), None
                rows.append((plan.path, state, detail, pending))
            return rows

        self.launch_repair_job(work)

    def repair_outcome(self, rows, error):
        if error:
            self.report_status.setText(error)
            return
        lines = []
        for path, state, detail, pending in rows:
            if pending:
                self.plans[path] = pending
            elif state in {"Repariert", "Wiederhergestellt", "Zurückgesetzt", "Fehler", MANUAL, OPEN}:
                self.plans.pop(path, None)
            state_item = self.results.get(path)
            if state_item:
                state_item.status = state
                if state in (MANUAL,OPEN):
                    state_item.metrics.clear()
                    state_item.deviation_ms = None
                    state_item.confidence = 0.
                    state_item.error_type = "Timing" if state==OPEN else MANUAL
                    state_item.detail = "Timing-Werte gespeichert. Messwerte vor der Änderung sind veraltet."
            lines.append(f"{Path(path).stem} · {state}\n{detail}")
        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        for row in range(self.table.rowCount()):
            check = self.table.item(row, 0)
            item = self.results.get(check.data(Qt.UserRole)) if check else None
            if item:
                self.table.item(row, 7).setText(item.status)
                self.register_status_filter(item.status)
                if item.status in (MANUAL,OPEN):
                    self.table.item(row, 7).setToolTip("")
                    self.table.item(row, 4).setText(item.error_type)
                    self.table.setItem(row, 5, NumericItem("—", -1))
                    self.table.setItem(row, 6, NumericItem(f"{item.confidence:.0%}", item.confidence))
        self.table.setSortingEnabled(sorting)
        self.counts = Counter(result.status for result in self.results.values())
        try:
            save_plans(self.registry, self.plans)
        except OSError as exc:
            lines.append(f"Freigaben konnten nicht gespeichert werden. {exc}")
        self.report_status.setText(f"Timing-Vorgang abgeschlossen · {len(rows)} Songs · Details unten")
        self.apply_filter()
        self._review_status.clear()
        self.detailbox.setPlainText("\n\n".join(lines))
        self.detailbox.show()

    def repair_finished(self):
        self.repair_thread.deleteLater()
        self.repair_thread = None
        self.refresh_controls()
        self.refresh_stats()

    def restore_current(self):
        if self.thread or self.repair_thread:
            return
        item = self.table.item(self.table.currentRow(), 0)
        if not item:
            QMessageBox.information(self, "Original wiederherstellen", "Bitte wähle eine Songzeile.")
            return
        path = item.data(Qt.UserRole)
        try:
            current_digest = file_digest(Path(path))
            backup = next(((manifest, record) for manifest, record in backups_for(path, self.backup_root)
                           if record["corrected_hash"] == current_digest), None)
        except (OSError, KeyError) as error:
            QMessageBox.warning(self, "Original wiederherstellen", str(error))
            return
        if backup is None:
            QMessageBox.information(self, "Original wiederherstellen", "Für diesen Dateistand liegt kein passendes Backup vor.")
            return
        manifest, record = backup
        if record.get("kind") == DUET:
            question = (f'{Path(path).stem}\n\nP1/P2-Stimmwechsel und ergänzte Stimmheader aus dem Backup '
                        "wiederherstellen?")
        elif record.get("kind") == MANUAL and (record.get("manual_note_changes") or record.get("manual_note_deletions")):
            question = (f'{Path(path).stem}\n\nManuelle Notenänderungen '
                        f'({record.get("manual_note_changes", 0)} geändert, '
                        f'{record.get("manual_note_deletions", 0)} entfernt) und die gespeicherten '
                        "GAP/BPM-Werte aus dem Backup wiederherstellen?")
        else:
            bpm = ""
            if record.get("kind") in {DRIFT, MANUAL}:
                bpm = f'\nBPM {record["new_bpm"]:g} → {record["old_bpm"]:g}'
            question = f'{Path(path).stem}\n\nGAP {record["new_gap"]:g} → {record["old_gap"]:g} ms{bpm} wiederherstellen?'
        answer = QMessageBox.question(self, "Original wiederherstellen", question,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            root = self.current_root()

            def work():
                restore(root, manifest, confirmed=True)
                return [(path, "Wiederhergestellt", str(manifest.parent), None)]

            self.launch_repair_job(work)

    def closeEvent(self, event):
        if self.repair_thread:
            event.ignore()
        elif self.thread:
            self.close_pending = True
            self.stop()
            event.ignore()
        else:
            super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = Main()
    window.show()
    if window.current_root().is_dir():
        QTimer.singleShot(0, window.begin_cached)
    sys.exit(app.exec())

