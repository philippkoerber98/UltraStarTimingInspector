"""Playback and in-memory timing and note editing for a local chart."""
from math import ceil
from dataclasses import replace
from design import theme, icon, button, row, label, Number
from PySide6.QtWidgets import QFrame, QSizePolicy, QCheckBox, QSpinBox, QLineEdit
from PySide6.QtGui import QShortcut, QKeySequence, QFont

from PySide6.QtCore import QObject, QPointF, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QGraphicsScene, QGraphicsView, QGridLayout,
    QHBoxLayout, QLabel, QMessageBox, QPushButton, QSlider, QTextEdit, QVBoxLayout,
)

from audio_analysis import cached_audio_features, decode
from core import parse_txt
from repair import digest, file_digest, save_manual_timing, save_manual_chart
from voice_structure import inspect_voice_structure


class WaveData(QRunnable):
    class Signals(QObject):
        ready = Signal(object)

    def __init__(self, path):
        super().__init__()
        self.path = path
        self.signals = self.Signals()

    def run(self):
        try:
            import numpy as np

            data = cached_audio_features(self.path, ("wave", "vocal_wave", "rms", "duration"))
            if not data or "wave" not in data:
                # Decode only the mix, without Demucs or CTC.
                try:
                    import soundfile as sf
                    samples, rate = sf.read(self.path, dtype="float32", always_2d=True)
                    samples = samples.mean(axis=1)
                except (RuntimeError, ValueError, OSError):
                    samples, rate = decode(self.path, 8000, 1)[0], 8000
                data = {"wave": np.array([np.max(np.abs(block), initial=0)
                                         for block in np.array_split(samples, 1800)]),
                        "duration": len(samples) / rate}
        except Exception as error:
            data = str(error)
        try:
            self.signals.ready.emit(data)
        except RuntimeError:
            pass  # The editor was closed while the optional waveform was loading.


class Timeline(QGraphicsView):
    seek = Signal(int)
    loop_selected = Signal(int, int)
    pixels_per_second = 100

    def __init__(self, scene, parent):
        super().__init__(scene, parent)
        self.setMinimumHeight(300)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.drag_start = None
        self.editor = parent
        self.drag = None
        self.setMouseTracking(True)

    def target(self, point):
        for item in self.items(point.toPoint()):
            if item.data(0) in ("note", "last", "handle"):
                return item.data(0)

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.move_notes(event.position())
            return
        target = self.target(event.position())
        stretch = self.editor.stretch.isChecked()
        draggable = target in ("last", "handle") if stretch else bool(target)
        self.viewport().setCursor(Qt.SizeHorCursor if draggable else Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def move_notes(self, point):
        if self.drag[0] == "note":
            _, x, initial_beat, line, scale = self.drag
            delta_ms = (point.x()-x)*1000/scale
            delta_beats = round(delta_ms*self.editor.bpm.value()/15000)
            self.editor.update_note(line, beat=initial_beat+delta_beats, remember=False)
            return
        _, x, gap, bpm, stretch, scale = self.drag
        delta = (point.x()-x)*1000/scale
        e = self.editor
        if stretch:
            span = 15000*(e.end_beat-e.first_beat)/bpm
            new_bpm = 15000*(e.end_beat-e.first_beat)/max(1,span+delta)
            if not e.bpm.minimum() <= new_bpm <= e.bpm.maximum(): return
            gap += 15000*e.first_beat*(1/bpm-1/new_bpm)
            bpm = new_bpm
        else:
            gap += delta
        e.set_values(gap,bpm,remember=False)

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        width = self.pixels_per_second*self.transform().m11()
        interval = next((step for step in (0.25, 0.5, 1, 2, 5, 10, 30) if width*step>=76), 60)
        first = max(0, int(rect.left()/(self.pixels_per_second*interval)))
        last = max(first, int(rect.right()/(self.pixels_per_second*interval))+1)
        painter.save()
        painter.resetTransform()
        painter.fillRect(0, 0, self.viewport().width(), 24, QColor("#1D2938"))
        painter.setFont(QFont("Segoe UI", 9))
        painter.setPen(QColor("#A9BBD0"))
        for index in range(first, last+1):
            t=index*interval
            x=self.mapFromScene(QPointF(t*self.pixels_per_second,0)).x()
            if 0 <= x < self.viewport().width():
                seconds=int(t)
                suffix=f".{int(round((t-seconds)*1000)):03d}" if interval<1 else ""
                painter.drawLine(x, 19, x, 24)
                painter.drawText(x+4, 17, f"{seconds//60:02d}:{seconds%60:02d}{suffix}")
        painter.restore()

    def position_ms(self, point):
        return max(0, round(self.mapToScene(point.toPoint()).x() * 1000 / self.pixels_per_second))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            e = self.editor
            target = self.target(event.position())
            target_item = next((item for item in self.items(event.position().toPoint())
                                if item.data(0) in ("note", "last")), None)
            note_line = target_item.data(1) if target_item is not None else None
            if note_line is not None:
                e.select_note_by_line(note_line)
                target = self.target(event.position())
            stretch = e.stretch.isChecked()
            if target and e.comparison.currentIndex()!=1:
                if (note_line is not None and e.note_edit_mode.isChecked()
                        and not stretch and e.get_selected_note()):
                    note, _ = e.get_selected_note()
                    self.drag = ("note", event.position().x(), note.beat, note.line,
                                 self.pixels_per_second*self.transform().m11())
                    self.viewport().setCursor(Qt.SizeHorCursor)
                    event.accept()
                    return
                if not stretch or target in ("last","handle"):
                    self.drag = ("timing", event.position().x(),e.gap.value(),e.bpm.value(),stretch,
                                 self.pixels_per_second*self.transform().m11())
                    self.viewport().setCursor(Qt.SizeHorCursor)
                event.accept()
                return
            self.drag_start = self.position_ms(event.position())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self.drag is not None and event.button()==Qt.LeftButton:
            self.move_notes(event.position())
            self.drag = None
            self.editor.record()
            self.viewport().unsetCursor()
            event.accept()
            return
        if self.drag_start is None:
            return super().mouseReleaseEvent(event)
        end = self.position_ms(event.position())
        if abs(end - self.drag_start) >= 150:
            self.loop_selected.emit(*sorted((self.drag_start, end)))
        else:
            self.seek.emit(end)
        self.drag_start = None
        event.accept()


class TimingEditor(QDialog):
    saved = Signal(str, str)
    review_decision = Signal(str)

    def __init__(self, root, backup_root, path, *, result=None, plan=None, parent=None):
        super().__init__(parent)
        self.root, self.backup_root, self.path = root, backup_root, path
        self.snapshot = digest(path.read_bytes())
        self.song = song = parse_txt(path)
        self.result = result
        if digest(path.read_bytes()) != self.snapshot:
            raise ValueError("TXT wurde beim Öffnen geändert.")
        if not song.notes or song.bpm <= 0:
            raise ValueError("Für die Zeitdarstellung sind lesbare Noten und eine positive BPM nötig.")
        voice_info = inspect_voice_structure(song)
        self.notes = list(zip(song.notes, voice_info.note_voices))
        self.first_beat = min(n.beat for n,_ in self.notes)
        self.end_beat = max(n.beat+n.length for n,_ in self.notes)
        self.original = (song.gap, song.bpm)
        self.selected_note_line = None
        self.original_note_state = self.clone_note_state(self.notes)
        self.original_state = (self.original[0], self.original[1], self.original_note_state)
        self.history = [self.original_state]
        self.history_index = 0
        self.adjusting = False
        self.duration = ceil(max(0, *(song.gap + 15000*(n.beat+n.length)/song.bpm for n in song.notes)))
        self.loop = None
        self.wave_data = {}
        self.cursor = None
        self.loop_overlay = None
        self.note_items = []
        self.note_line_to_item = {}
        self.setWindowTitle(f"Timing bearbeiten · {song.title}")
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.durationChanged.connect(self.set_duration)
        self.player.positionChanged.connect(self.position_changed)
        self.player.mediaStatusChanged.connect(self.media_status_changed)
        self.player.errorOccurred.connect(lambda _, error: self.message.setText(error))
        self.scene = QGraphicsScene(self)
        self.timeline = Timeline(self.scene, self)
        self.timeline.seek.connect(self.seek)
        self.timeline.loop_selected.connect(self.set_loop)

        theme(self)
        self.resize(1120,735)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint,True)
        self.setMinimumSize(900,600)
        self.timeline.setMinimumHeight(155)
        self.timeline.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.timeline.setBackgroundBrush(QColor("#111824"))
        self.timeline.setToolTip("Klicken zum Springen · Ziehen für eine Schleife")
        layout=QVBoxLayout(self)
        layout.setContentsMargins(20,15,20,16)
        layout.setSpacing(9)
        top=row(layout)
        title=label(song.title,"title")
        title.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        title.setToolTip(song.title)
        top.addWidget(title,1)
        self.open_song_folder=button(top,"",self.open_song_directory,"folder","Songordner in Explorer öffnen")
        self.counter=label("","accent")
        top.addWidget(self.counter)
        self.comparison=QComboBox()
        self.comparison.addItems(["Meine Vorschau","Original"])
        self.comparison.setAccessibleName("Timing vergleichen")
        self.comparison.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.comparison.setToolTip("Vorschau wechseln, ohne die Wiedergabe zu unterbrechen")
        proposed, verified=self.proposal(result,plan)
        for candidate in self.candidates(result,plan if verified else None):
            self.add_variant(*candidate)
        top.addWidget(self.comparison)
        self.comparison.currentIndexChanged.connect(self.variant_changed)
        sub=row(layout)
        artist=label(song.artist)
        artist.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        sub.addWidget(artist,1)
        self.reason=label("")
        self.reason.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.reason.setAlignment(Qt.AlignRight)
        sub.addWidget(self.reason,3)
        self.legend=label("Mix  ·  Gesang  ·  Noten")
        spots=row(layout)
        self.points=sorted(song.gap+15000*n.beat/song.bpm for n,_ in self.notes)
        self.spot_times=[self.points[0],self.points[len(self.points)//2],self.points[-1]]
        self.spot_buttons=[]
        for i,name in enumerate(("Anfang","Mitte","Ende")):
            b=button(spots,name,lambda k=i:self.play_review_spot(round(self.spot_times[k])),tip="6 Sekunden als Schleife hören")
            self.spot_buttons.append(b)
        jump=QComboBox()
        jump.addItem("Weitere Hörstellen",None)
        for name,metric in (result.metrics if result else {}).items():
            if not isinstance(metric,dict):continue
            points=list(metric.get("review_ms",[]))
            if metric.get("position_ms") is not None and metric.get("state") in {"auffällig","Hinweis","unsicher"}:
                points.insert(0,metric["position_ms"])
            for point in points:
                jump.addItem(f"{name} · {self.time_label(point)}",point)
        jump.activated.connect(lambda i:self.play_review_spot(round(jump.itemData(i))) if i else None)
        if jump.count()>1:
            jump.setMaximumWidth(228)
            spots.addWidget(jump)
        else: jump.deleteLater()
        spots.addStretch()
        self.stretch=button(spots,"BPM strecken",self.toggle_stretch,
            tip="Letztes Notenende ziehen. Der erste Einsatz bleibt fest.")
        self.stretch.setCheckable(True)
        self.stretch.setEnabled(self.end_beat>self.first_beat)
        self.legend.setTextFormat(Qt.RichText)
        self.legend.setText('<span style="color:#67dac7">● Mix</span>　<span style="color:#B69FFF">● Gesang</span>')
        spots.addWidget(self.legend)
        button(spots,"",lambda:self.zoom(1/1.5),"out","Verkleinern")
        button(spots,"",lambda:self.zoom(1.5),"in","Vergrößern")
        self.conflict_row = row(layout)
        self.conflict_count = label("Keine Notenüberlappungen", "quiet")
        self.conflict_row.addWidget(self.conflict_count)
        self.conflict_picker = QComboBox()
        self.conflict_picker.setMinimumWidth(420)
        self.conflict_picker.setToolTip("Auswahl springt zur überlappenden Note")
        self.conflict_row.addWidget(self.conflict_picker, 1)
        self.conflict_jump = button(self.conflict_row, "Zum Konflikt", self.jump_to_conflict, "search")
        self.conflict_shortcut = button(self.conflict_row, "Vorherige Note kürzen", self.shorten_previous_note,
                                        tip="Kürzt die vorherige Note derselben Stimme bis zum Anfang der ausgewählten Note.")
        self.conflict_picker.activated.connect(lambda _: self.jump_to_conflict())
        layout.addWidget(self.timeline,1)
        note_card = QFrame()
        note_card.setObjectName("card")
        note_layout = QVBoxLayout(note_card)
        note_layout.setContentsMargins(10, 7, 10, 7)
        note_layout.setSpacing(5)
        edit_row = row(note_layout, 6)
        self.selected_note_label = label("Keine Note ausgewählt", "quiet")
        edit_row.addWidget(self.selected_note_label)
        edit_row.addWidget(label("Start Beat"))
        self.note_start = QSpinBox()
        self.note_start.setRange(-1000000, 1000000)
        self.note_start.setFixedWidth(105)
        edit_row.addWidget(self.note_start)
        edit_row.addWidget(label("Länge"))
        self.note_length = QSpinBox()
        self.note_length.setRange(1, 1000000)
        self.note_length.setFixedWidth(95)
        self.note_length.setSuffix(" Beats")
        edit_row.addWidget(self.note_length)
        edit_row.addWidget(label("Text"))
        self.note_text = QLineEdit()
        self.note_text.setPlaceholderText("Silben-/Worttext der ausgewählten Note")
        edit_row.addWidget(self.note_text, 1)
        self.apply_note_button = button(edit_row, "Notenänderung übernehmen", self.apply_note_edit, "check")
        self.delete_note_button = button(edit_row, "Notenzeile entfernen", self.delete_selected_note, "minus")
        mode_row = row(note_layout, 6)
        self.note_edit_mode = QCheckBox("Einzelne Note durch Ziehen verschieben")
        self.note_edit_mode.setToolTip("Aktiviert Verschieben der ausgewählten Note durch Ziehen. Ohne diese Option verschiebt Ziehen weiterhin das gesamte Timing.")
        mode_row.addWidget(self.note_edit_mode)
        mode_row.addStretch()
        mode_row.addWidget(label("Notenbearbeitung bleibt Vorschau bis zum bestätigten Speichern.", "quiet"))
        layout.addWidget(note_card)
        for control in (self.note_start, self.note_length, self.note_text, self.apply_note_button, self.delete_note_button):
            control.setEnabled(False)
        self.position=QSlider(Qt.Horizontal)
        self.position.setAccessibleName("Abspielposition")
        self.position.setMinimumHeight(17)
        self.position.sliderMoved.connect(self.seek)
        self.position.sliderReleased.connect(lambda:self.seek(self.position.value()))
        self.position.actionTriggered.connect(lambda _:self.seek(self.position.sliderPosition()))
        layout.addWidget(self.position)
        transport=row(layout)
        self.play_button=button(transport,"",self.toggle_play,"play","Abspielen / Pause (Leertaste)","play")
        self.play_button.setEnabled(bool(song.audio))
        self.player.playbackStateChanged.connect(self.play_state)
        self.clock=label("","heading")
        self.clock.setMinimumWidth(186)
        transport.addWidget(self.clock)
        speed=QComboBox()
        for rate in (.5,.75,1.):speed.addItem(f"{rate:.0%}",rate)
        speed.setCurrentIndex(2)
        speed.setToolTip("Wiedergabegeschwindigkeit")
        speed.currentIndexChanged.connect(lambda _:self.player.setPlaybackRate(speed.currentData()))
        transport.addWidget(speed)
        transport.addStretch()
        self.loop_start=0
        self.loop_label=label("Ziehen für Schleife")
        transport.addWidget(self.loop_label)
        self.loop_toggle=button(transport,"",self.toggle_loop,"loop","Schleife an / aus")
        self.loop_toggle.setCheckable(True)
        self.loop_toggle.setEnabled(bool(song.audio))
        for b in self.spot_buttons:b.setEnabled(bool(song.audio))
        self.last_loop=None
        QShortcut(QKeySequence(Qt.Key_Space),self,activated=self.toggle_play)
        card=QFrame()
        card.setObjectName("card")
        layout.addWidget(card)
        settings=QVBoxLayout(card)
        settings.setContentsMargins(14,12,14,12)
        settings.setSpacing(9)
        control=row(settings)
        control.addWidget(label("GAP","heading"))
        self.gap=Number()
        self.gap.setRange(-1e9,1e9)
        self.gap.setDecimals(6)
        self.gap.setSuffix(" ms")
        self.gap.setFixedWidth(148)
        self.gap.setSingleStep(10)
        self.gap.setToolTip("Startversatz aller Noten in Millisekunden")
        control.addWidget(self.gap)
        self.gap_readout=label("","accent")
        control.addWidget(self.gap_readout)
        control.addStretch()
        control.addWidget(label("BPM"))
        self.bpm=Number()
        self.bpm.setDecimals(9)
        self.bpm.setRange(.000000001,1e8)
        self.bpm.setFixedWidth(152)
        self.bpm.setSingleStep(.01)
        self.bpm.setToolTip("Tempo der Noten. Nur bei zunehmendem Versatz ändern.")
        control.addWidget(self.bpm)
        for box,v in zip((self.gap,self.bpm),self.original):
            box.setKeyboardTracking(False)
            box.setValue(v)
            box.valueChanged.connect(self.record)
        self.undo=button(control,"",lambda:self.history_move(-1),"undo","Rückgängig")
        self.redo=button(control,"",lambda:self.history_move(1),"redo","Wiederholen")
        button(control,"Zurücksetzen",lambda:self.set_values(*self.original),tip="GAP und BPM auf die gespeicherten Werte zurücksetzen")
        steps=row(settings,5)
        steps.addWidget(label("Früher"))
        self.steps={}
        for delta in (-5000,-1000,-500,-100,-50,-10,10,50,100,500,1000,5000):
            if delta==10:steps.addSpacing(9)
            name=f"{delta//1000:+d} s" if abs(delta)>=1000 else f"{delta:+d} ms"
            b=button(steps,name,lambda step=delta:self.set_values(self.gap.value()+step,self.bpm.value()),
                     tip="Noten und Text "+("früher" if delta<0 else "später")+" anzeigen")
            b.setStyleSheet("padding:0 3px;font-size:13px;")
            b.setAutoRepeat(True)
            b.setAutoRepeatDelay(480)
            b.setAutoRepeatInterval(105)
            steps.setStretchFactor(b,1)
            self.steps[delta]=b
        steps.addWidget(label("Später"))
        self.message=label("","quiet")
        self.message.setWordWrap(True)
        self.message.setMinimumHeight(20)
        layout.addWidget(self.message)
        self.structure_button = button(layout, "Strukturdetails anzeigen", self.toggle_structure_details, "search")
        self.structure_details = QTextEdit()
        self.structure_details.setReadOnly(True)
        self.structure_details.setObjectName("structureDetails")
        self.structure_details.setMaximumHeight(145)
        self.structure_details.hide()
        self.structure_report = self.build_structure_report(result)
        self.structure_button.setVisible(bool(self.structure_report))
        self.structure_details.setPlainText(self.structure_report)
        layout.addWidget(self.structure_details)
        self.keep_open=QCheckBox("Nach dem Speichern weiter prüfen")
        self.keep_open.setToolTip("Speichert mit Backup und behält den Song in der manuellen Prüfliste.")
        layout.addWidget(self.keep_open)
        self.review_controls=row(layout)
        self.suggestion=button(self.review_controls,"Vorschlag testen",lambda:self.set_values(*proposed) if proposed else None)
        self.suggestion.setVisible(proposed is not None and self.comparison.count()==2)
        self.suggestion.setEnabled(proposed is not None)
        self.review_controls.addStretch()
        self.save=button(self.review_controls,"Speichern …",self.save_timing,role="primary")
        self.update_actions()
        self.describe_preview()
        self.set_duration(self.duration)
        self.position_changed(0)
        self.loop_timer = QTimer(self, interval=25)
        self.loop_timer.timeout.connect(self.check_loop)
        self.loop_timer.start()
        if song.audio:
            self.player.setSource(QUrl.fromLocalFile(str(song.audio.resolve())))
            self.wave_worker = WaveData(song.audio)
            self.wave_worker.signals.ready.connect(self.wave_ready)
            QThreadPool.globalInstance().start(self.wave_worker)
        else:
            self.message.setText("Keine lokale Audiodatei gefunden · Notenvorschau verfügbar")

    def open_song_directory(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path.parent.resolve())))

    def build_structure_report(self, result):
        is_structural = bool(result and "Struktur" in result.error_type)
        if not is_structural and not self.song.parse_warnings:
            return ""
        lines = ["Strukturprüfung · nur lesende Diagnose", ""]
        if result and result.error_type:
            lines.append(f"Analyse-Fehlertyp: {result.error_type}")
        try:
            from structural_audit import audit_path
            audit = audit_path(self.path)
            findings = [finding for finding in audit.findings
                        if finding.get("type") != "Kein weiterer Strukturfehler"]
        except (OSError, UnicodeError, ValueError) as error:
            findings = []
            lines.append(f"Der detaillierte TXT-Prüfer konnte nicht ausgewertet werden: {error}")
        if findings:
            for finding in findings:
                lines.extend(("", f"{finding.get('severity', 'Befund')} · {finding.get('type', 'Struktur')}",
                              f"Betroffene Zeile(n): {finding.get('line', 'unbekannt')}",
                              finding.get("detail", "Keine weitere Erläuterung vorhanden."),
                              f"Vorgehen: {finding.get('proposal', 'Manuell prüfen.')}",
                              f"Automatische Reparatur: {finding.get('repairability', 'nicht bewertet')}"))
        else:
            lines.extend(("", "Für den gespeicherten Strukturhinweis wurden in der aktuellen TXT keine" 
                          " konkreten Zeilenbefunde reproduziert.",
                          "Der ursprüngliche Analysehinweis kann veraltet sein. Bitte Inhalt und Metadaten" 
                          " im Chart prüfen."))
        lines.extend(("", "Wichtig: Ein Formatbefund beweist nicht automatisch, dass Liedtext fehlt." 
                      " Fehlender Inhalt lässt sich sicher feststellen, wenn eine Zeile nicht lesbar ist" 
                      " oder ein erwarteter Textwert in der TXT fehlt. Die App ergänzt oder ändert hier nichts."))
        return "\n".join(lines)

    def toggle_structure_details(self):
        visible = not self.structure_details.isVisible()
        self.structure_details.setVisible(visible)
        self.structure_button.setText("Strukturdetails ausblenden" if visible else "Strukturdetails anzeigen")

    def toggle_stretch(self):
        self.draw_notes()
        if self.stretch.isChecked():
            self.timeline.centerOn(self.handle.sceneBoundingRect().center())
        self.describe_preview()

    def toggle_play(self):
        if not self.song.audio: return
        if self.player.isPlaying(): self.player.pause()
        else: self.player.play()

    def play_state(self,state):
        playing=state==QMediaPlayer.PlaybackState.PlayingState
        self.play_button.setIcon(icon("pause" if playing else "play","#102B27"))
        self.play_button.setToolTip("Pause (Leertaste)" if playing else "Abspielen (Leertaste)")

    def toggle_loop(self):
        if self.loop: self.clear_loop()
        else:
            start=min(max(0,self.duration-6000),self.player.position())
            self.set_loop(start,min(start+6000,self.duration))
            self.loop_toggle.setChecked(bool(self.loop))

    def describe_preview(self):
        i=self.comparison.currentIndex()
        delta=self.gap.value()-self.original[0]
        self.gap_readout.setText(f"{self.gap.value()/1000:.3f} s  ({delta:+.0f} ms)".replace(".",","))
        self.update_actions()
        self.stretch.setEnabled(i!=1 and self.end_beat>self.first_beat)
        if i!=1 and self.stretch.isChecked():
            self.message.setText("Orangefarbenes Ende ziehen · nach rechts langsamer, nach links schneller. Der erste Einsatz bleibt fest.")
            return
        if i==1:
            self.message.setText("Original wird angezeigt. Deine Vorschau bleibt erhalten.")
            return
        data=self.comparison.currentData()
        if data:
            self.message.setText(f'Geschätzter Restversatz {self.measure_text(data["gap_ms"])} {self.uncertainty_text(data["gap_uncertainty_ms"])}   ·   Drift {self.measure_text(data["drift_ms"])} {self.uncertainty_text(data["drift_uncertainty_ms"])}   ·   {data["source"]}')
        else:
            self.message.setText(f"Original: GAP {self.original[0]:g} ms   ·   BPM {self.original[1]:.9g}     |     Noten oder Silben ziehen, um den gesamten Text zu verschieben.")

    @staticmethod
    def time_label(ms):
        minutes, rest = divmod(max(0, round(ms)), 60000)
        seconds, fraction = divmod(rest, 1000)
        return f"{minutes:02d}:{seconds:02d}.{fraction:03d}"

    def proposal(self, result, plan):
        if (plan and plan.accepted and plan.txt_hash == self.snapshot and plan.new_gap is not None
                and self.song.audio and plan.audio_path == str(self.song.audio.resolve())
                and plan.audio_hash == file_digest(self.song.audio)):
            return (plan.new_gap, plan.new_bpm or self.original[1]), True
        if result and not result.metrics.get("Duett", {}).get("conflict"):
            gap = result.metrics.get("GAP", {})
            drift = result.metrics.get("Timing-Drift", {})
            duet = result.metrics.get("Duett", {})
            onsets = [voice.get("Einsatzversatz", {}) for key, voice in duet.items() if key.isdigit()]
            if (len(onsets) > 1 and all(onset.get("supported") for onset in onsets)
                    and gap.get("state") == "auffällig" and drift.get("state") == "im Toleranzbereich"):
                from statistics import median
                return (round(self.original[0]+median(onset["ms"] for onset in onsets)),
                        self.original[1]), False
            if gap.get("state") == "auffällig" and drift.get("state") != "auffällig":
                return (round(self.original[0]+gap["ms"]), self.original[1]), False
            joint_gap = duet.get("joint_gap", {})
            if (joint_gap.get("state") == "auffällig"
                    and duet.get("joint_drift", {}).get("state") == "im Toleranzbereich"):
                return (round(self.original[0]+joint_gap["ms"]), self.original[1]), False
        return None, False

    def candidates(self, result, plan):
        if not result:
            return []
        metrics = result.metrics
        options = []
        duet = metrics.get("Duett", {})
        acoustic = duet.get("joint_gap") or metrics.get("GAP", {})
        drift = duet.get("joint_drift") or metrics.get("Timing-Drift", {})
        chart_times = [self.original[0] + 15000*note.beat/self.original[1]
                       for note, _ in self.notes]
        span = max(chart_times) - min(chart_times)
        origin = min(chart_times)

        def candidate(label, gap_shift, drift_shift, gap_uncertainty, drift_uncertainty, source):
            if gap_shift is None:
                return
            slope = drift_shift / span if drift_shift is not None and span > 0 else None
            bpm = self.original[1] / (1 + slope) if slope is not None and 1 + slope > 0 else self.original[1]
            gap = self.original[0] + gap_shift - (slope or 0) * (origin-self.original[0])
            residual_gap = acoustic.get("ms")
            residual_drift = drift.get("ms")
            options.append((label, (round(gap, 3), round(bpm, 9)),
                            None if residual_gap is None else residual_gap-gap_shift,
                            None if residual_drift is None or slope is None else residual_drift-drift_shift,
                            gap_uncertainty, drift_uncertainty, source, False))

        if acoustic.get("ms") is not None:
            candidate("Akustischer Vorschlag", acoustic["ms"], drift.get("ms"),
                      acoustic.get("uncertainty_ms"), drift.get("uncertainty_ms"), "Gesang und Tonhöhe")
        text = metrics.get("Text-Alignment", {})
        if text.get("gap_ms") is not None:
            candidate("Text-Alignment + Einsätze", text["gap_ms"], text.get("drift_ms"),
                      text.get("uncertainty_ms"), text.get("uncertainty_ms"), "Text-Alignment")
        elif duet:
            onsets = [voice["Einsatzversatz"]["ms"] for key, voice in duet.items()
                      if key.isdigit() and voice.get("Einsatzversatz", {}).get("supported")]
            if len(onsets) >= 2:
                from statistics import median
                offset = median(onsets)
                candidate("Text-Alignment + Einsätze", offset, None,
                          max(abs(value-offset) for value in onsets), None, "Gesangseinsätze beider Stimmen")
        if plan and plan.accepted and plan.txt_hash == self.snapshot and plan.new_gap is not None:
            verified_values = (plan.new_gap, plan.new_bpm or self.original[1])
            if options:
                _, _, _, _, gap_unc, drift_unc, source, _ = options[0]
                first_beat = min(note.beat for note, _ in self.notes)
                last_beat = max(note.beat for note, _ in self.notes)
                original_start = self.original[0] + first_beat*15000/self.original[1]
                new_start = verified_values[0] + first_beat*15000/verified_values[1]
                original_span = (last_beat-first_beat)*15000/self.original[1]
                new_span = (last_beat-first_beat)*15000/verified_values[1]
                gap_error = None if acoustic.get("ms") is None else acoustic["ms"]-(new_start-original_start)
                drift_error = None if drift.get("ms") is None else drift["ms"]-(new_span-original_span)
                options[0] = ("Automatisch verifizierter Vorschlag", verified_values,
                              gap_error, drift_error, gap_unc, drift_unc, source, True)
            else:
                options.append(("Automatisch verifizierter Vorschlag", verified_values,
                                None, None, None, None, "unabhängige Nachprüfung", True))
        return options

    def variant_changed(self, index):
        if index < 0:return
        data=self.comparison.itemData(index)
        if data:
            self.set_values(*data["values"])
            self.comparison.blockSignals(True)
            self.comparison.setCurrentIndex(index)
            self.comparison.blockSignals(False)
        self.draw_notes()
        self.describe_preview()

    @staticmethod
    def measure_text(value):
        return "nicht messbar" if value is None else f"{value:+.0f} ms"

    @staticmethod
    def uncertainty_text(value):
        return "nicht messbar" if value is None else f"±{abs(value):.0f} ms"

    def add_variant(self, label, values, gap_error, drift_error,
                    gap_uncertainty, drift_uncertainty, source, verified=False):
        row = dict(values=values, gap_ms=gap_error, drift_ms=drift_error,
                   gap_uncertainty_ms=gap_uncertainty, drift_uncertainty_ms=drift_uncertainty,
                   source=source, verified=verified)
        self.comparison.addItem(label)
        self.comparison.setItemData(self.comparison.count()-1, row, Qt.ItemDataRole.UserRole)

    def update_actions(self):
        if not hasattr(self, "history") or not hasattr(self, "undo"):
            return
        self.undo.setEnabled(self.history_index > 0)
        self.redo.setEnabled(self.history_index < len(self.history)-1)
        self.save.setEnabled(self.history[self.history_index] != self.original_state
                             and self.comparison.currentIndex()!=1)
        selected = self.get_selected_note() is not None
        for control in (self.note_start, self.note_length, self.note_text, self.apply_note_button,
                        self.delete_note_button):
            control.setEnabled(selected and self.comparison.currentIndex()!=1)
        self.conflict_shortcut.setEnabled(self.previous_overlapping_note() is not None
                                          and self.comparison.currentIndex()!=1)

    @staticmethod
    def clone_note_state(notes):
        return tuple((replace(note), voice) for note, voice in notes)

    def capture_state(self):
        return self.gap.value(), self.bpm.value(), self.clone_note_state(self.notes)

    def record(self, *_):
        if self.adjusting:
            return
        state = self.capture_state()
        if state != self.history[self.history_index]:
            self.history[self.history_index+1:] = [state]
            self.history_index += 1
        self.comparison.setCurrentIndex(0)
        self.describe_preview()
        self.draw_notes()
        self.update_actions()

    def set_values(self, gap, bpm, *, remember=True):
        self.adjusting = True
        self.gap.setValue(gap)
        self.bpm.setValue(bpm)
        self.adjusting = False
        if remember:
            self.record()
        else:
            self.comparison.setCurrentIndex(0)
            self.describe_preview()
            self.draw_notes()
            self.update_actions()

    def history_move(self, delta):
        index = self.history_index + delta
        if 0 <= index < len(self.history):
            self.history_index = index
            gap, bpm, notes = self.history[index]
            self.notes = self.clone_note_state(notes)
            self.adjusting = True
            self.gap.setValue(gap)
            self.bpm.setValue(bpm)
            self.adjusting = False
            if self.selected_note_line not in {note.line for note, _ in self.notes}:
                self.selected_note_line = None
            self.comparison.setCurrentIndex(0)
            self.describe_preview()
            self.draw_notes()
            self.update_actions()

    def get_selected_note(self):
        return next(((note, voice) for note, voice in self.notes
                     if note.line == self.selected_note_line), None)

    def select_note_by_line(self, line):
        selected = next(((note, voice) for note, voice in self.notes if note.line == line), None)
        if not selected:
            return
        note, voice = selected
        self.selected_note_line = line
        self.note_start.setValue(note.beat)
        self.note_length.setValue(max(1, note.length))
        self.note_text.setText(note.text.rstrip())
        self.update_selected_note_label()
        self.draw_notes()
        self.update_actions()

    def update_selected_note_label(self):
        selected = self.get_selected_note()
        if not selected:
            self.selected_note_label.setText("Keine Note ausgewählt")
            return
        note, voice = selected
        self.note_start.setValue(note.beat)
        self.note_length.setValue(max(1, note.length))
        self.note_text.setText(note.text.rstrip())
        start_ms = self.gap.value() + 15000*note.beat/self.bpm.value()
        self.selected_note_label.setText(f"P{voice} · TXT-Zeile {note.line} · {self.time_label(start_ms)} · Tonhöhe {note.pitch}")

    def update_note(self, line, *, beat=None, length=None, text=None, remember=True):
        updated = []
        found = False
        for note, voice in self.notes:
            if note.line == line:
                found = True
                note = replace(note,
                    beat=note.beat if beat is None else int(beat),
                    length=note.length if length is None else int(length),
                    text=note.text if text is None else text)
            updated.append((note, voice))
        if not found:
            return False
        self.notes = updated
        if remember:
            self.record()
        self.select_note_by_line(line)
        return True

    def apply_note_edit(self):
        if self.selected_note_line is not None:
            selected = self.get_selected_note()
            text = self.note_text.text()
            if selected and text == selected[0].text.rstrip():
                text = selected[0].text
            self.update_note(self.selected_note_line, beat=self.note_start.value(),
                             length=self.note_length.value(), text=text)

    def delete_selected_note(self):
        if self.selected_note_line is None:
            return
        line = self.selected_note_line
        self.notes = [(note, voice) for note, voice in self.notes if note.line != line]
        self.selected_note_line = None
        self.selected_note_label.setText(f"Notenzeile {line} aus der Vorschau entfernt")
        self.record()
        self.update_actions()

    def previous_overlapping_note(self):
        selected = self.get_selected_note()
        if not selected:
            return None
        note, voice = selected
        candidates = [(previous, previous_voice) for previous, previous_voice in self.notes
                      if previous_voice == voice and previous.beat < note.beat
                      and previous.beat + previous.length > note.beat]
        return max(candidates, key=lambda pair: (pair[0].beat, pair[0].line), default=None)

    def shorten_previous_note(self):
        selected = self.get_selected_note()
        previous = self.previous_overlapping_note()
        if not selected or not previous:
            return
        note, _ = selected
        previous_note, _ = previous
        new_length = note.beat - previous_note.beat
        if new_length <= 0:
            self.message.setText("Die vorherige Note beginnt am selben oder nach dem aktuellen Einsatz und kann nicht sinnvoll gekürzt werden.")
            return
        self.update_note(previous_note.line, length=new_length)
        self.select_note_by_line(note.line)

    def conflicting_notes(self):
        conflicts = []
        by_voice = {}
        for note, voice in self.notes:
            by_voice.setdefault(voice, []).append(note)
        for voice, notes in by_voice.items():
            ordered = sorted(notes, key=lambda note: (note.beat, note.line))
            active = []
            for note in ordered:
                active = [previous for previous in active if previous.beat + previous.length > note.beat]
                for previous in active:
                    start_ms = self.gap.value() + 15000*note.beat/self.bpm.value()
                    end_ms = self.gap.value() + 15000*min(previous.beat+previous.length,
                                                          note.beat+note.length)/self.bpm.value()
                    conflicts.append((voice, previous.line, note.line, start_ms, end_ms))
                active.append(note)
        return conflicts

    def refresh_conflicts(self):
        conflicts = self.conflicting_notes()
        self.conflict_picker.blockSignals(True)
        self.conflict_picker.clear()
        self.conflict_picker.addItem("Alle erkannten Überlappungen", None)
        for voice, previous_line, line, start_ms, end_ms in conflicts:
            self.conflict_picker.addItem(
                f"P{voice} · Zeile {previous_line} ↔ {line} · {self.time_label(start_ms)}–{self.time_label(end_ms)}",
                (previous_line, line, start_ms))
        self.conflict_picker.blockSignals(False)
        self.conflict_count.setText(f"{len(conflicts)} Notenüberlappung(en) · rot markiert" if conflicts
                                    else "Keine Notenüberlappungen")
        self.conflict_shortcut.setEnabled(self.previous_overlapping_note() is not None
                                          and self.comparison.currentIndex()!=1)

    def jump_to_conflict(self):
        data = self.conflict_picker.currentData()
        if not data:
            return
        previous_line, line, start_ms = data
        self.select_note_by_line(line)
        self.seek(round(start_ms))
        x = self.scale_ms(start_ms)
        self.timeline.ensureVisible(x, 0, 100, self.scene.height(), 80, 0)

    def note_edit_summary(self):
        original = {note.line: note for note, _ in self.original_note_state}
        edited = {note.line: note for note, _ in self.notes}
        removed = len(set(original) - set(edited))
        changed = sum((note.kind, note.beat, note.length, note.pitch, note.text) !=
                      (original[line].kind, original[line].beat, original[line].length,
                       original[line].pitch, original[line].text)
                      for line, note in edited.items() if line in original)
        return changed, removed

    def scale_ms(self, milliseconds):
        return milliseconds * self.timeline.pixels_per_second / 1000

    def wave_ready(self, data):
        if isinstance(data, str):
            self.message.setText(f"Wellenform konnte nicht geladen werden. {data}")
            return
        self.wave_data = data
        self.set_duration(self.player.duration() or round(float(data["duration"])*1000))

    def set_duration(self, ms):
        if ms <= 0:
            return
        self.duration = ms
        self.position.setRange(0, ms)
        self.scene.clear()
        self.note_items = []
        self.loop_overlay = None
        data = self.wave_data
        for field, height, color in (("wave", 36, "#51BFAA"), ("vocal_wave", 103, "#AB8AF2")):
            values = data.get(field)
            if values is None and field == "vocal_wave":
                values = data.get("rms")
                if values is not None:
                    self.legend.setToolTip("Gesangshüllkurve aus dem Cache")
            if values is None:
                continue
            points = QPainterPath()
            peak = max(float(values.max()), 1e-8)
            width = self.scale_ms(float(data["duration"])*1000)
            stride = max(1, ceil(len(values)/2400))
            for index in range(0, len(values), stride):
                x = index * width / max(1, len(values)-1)
                level = float(max(values[index:index+stride])) * 30/peak
                points.moveTo(x, height-level)
                points.lineTo(x, height+level)
            pen=QPen(QColor(color),1.75)
            pen.setCosmetic(True)
            self.scene.addPath(points,pen)
        self.cursor = self.scene.addLine(0, 0, 0, 280, QPen(QColor("#FFB866"), 2))
        self.cursor.setZValue(10)
        self.draw_notes()
        self.draw_loop()
        self.position_changed(self.player.position())

    def draw_notes(self, *_):
        for item in self.note_items:
            self.scene.removeItem(item)
        self.note_items.clear()
        gap, bpm = (self.original if self.comparison.currentIndex()==1 else (self.gap.value(), self.bpm.value()))
        palette = ("#65D7EA", "#FFA5BE", "#73E9BC", "#FFC46B")
        if self.notes:
            self.first_beat = min(note.beat for note, _ in self.notes)
            self.end_beat = max(note.beat + note.length for note, _ in self.notes)
        lanes = {voice: i for i, voice in enumerate(sorted({voice for _, voice in self.notes}))}
        conflicts = self.conflicting_notes() if self.notes else []
        conflicted_lines = {line for _, a, b, _, _ in conflicts for line in (a, b)}
        end = self.scale_ms(self.duration)
        left = 0
        for note, voice in self.notes:
            x = self.scale_ms(gap + 15000*note.beat/bpm)
            width = max(2, self.scale_ms(15000*note.length/bpm))
            left, end = min(left, x), max(end, x+width)
            y = 163 + 54*lanes[voice] + (11-note.pitch % 12)
            color = QColor("#FF5A6F" if note.line in conflicted_lines else palette[lanes[voice] % len(palette)])
            border = QColor("#FFCCD2" if note.line in conflicted_lines else "#F3F7FC")
            rect = self.scene.addRect(x, y, width, 15, QPen(border, 1.2), QBrush(color))
            label = self.scene.addSimpleText(note.text)
            label.setBrush(QBrush(color))
            label.setPos(x, 142+54*lanes[voice])
            label.setFont(QFont("Segoe UI", 10))
            label.setFlag(label.GraphicsItemFlag.ItemIgnoresTransformations)
            label.setVisible(width*self.timeline.transform().m11() >= label.boundingRect().width()-2)
            tip = f"P{voice} · {note.text.strip()} · {self.time_label(gap+15000*note.beat/bpm)} · Tonhöhe {note.pitch}"
            rect.setToolTip(tip)
            label.setToolTip(tip)
            kind="last" if note.beat+note.length==self.end_beat else "note"
            rect.setData(0,kind)
            label.setData(0,kind)
            rect.setData(1, note.line)
            label.setData(1, note.line)
            rect.setZValue(3 if note.line == self.selected_note_line else 1)
            self.note_items += [rect, label]
            self.note_line_to_item[note.line] = rect
        if self.stretch.isChecked() and self.comparison.currentIndex()!=1:
            edge=self.scale_ms(gap+15000*self.end_beat/bpm)
            half=7/self.timeline.transform().m11()
            self.handle=self.scene.addRect(edge-half,139,2*half,54*len(lanes),
                QPen(Qt.NoPen),QBrush(QColor("#FFB866")))
            self.handle.setData(0,"handle")
            self.handle.setZValue(12)
            self.handle.setToolTip("Ziehen, um das Tempo aller Stimmen anzupassen")
            self.note_items.append(self.handle)
        for voice, lane in lanes.items():
            label = self.scene.addSimpleText(f"P{voice} · {self.song.voice_names.get(voice, f'Stimme {voice}')}")
            label.setBrush(QBrush(QColor(palette[lane % len(palette)])))
            label.setPos(left-145, 150+52*lane)
            self.note_items.append(label)
        self.scene.setSceneRect(left-150, 0, end-left+165, 165+52*len(lanes))
        if self.cursor:
            self.cursor.setLine(0, 0, 0, self.scene.height())
        self.refresh_conflicts()
        if self.selected_note_line is not None:
            self.update_selected_note_label()

    def zoom(self, factor):
        if .25 <= self.timeline.transform().m11()*factor <= 18:
            old = self.timeline.transform().m11()
            self.timeline.scale(factor, 1)
            self.draw_notes()
            if old != self.timeline.transform().m11():
                self.timeline.ensureVisible(QPointF(self.scale_ms(self.player.position()), 0).x(),
                                            0, 1, 1, 50, 0)

    def seek(self, ms):
        if self.loop and not self.loop[0] <= ms < self.loop[1]: self.clear_loop()
        value = max(0, min(self.duration, round(ms)))
        self.player.setPosition(value)
        self.position_changed(value)

    def position_changed(self, ms):
        self.clock.setText(f"{self.time_label(ms)} / {self.time_label(self.duration)}")
        if not self.position.isSliderDown():
            self.position.setValue(ms)
        if self.cursor:
            self.cursor.setX(self.scale_ms(ms))
            view_width=self.timeline.viewport().width()
            screen_x=self.timeline.mapFromScene(QPointF(self.cursor.x(),0)).x()
            if not self.timeline.drag and not self.stretch.isChecked() and (screen_x < view_width*.18 or screen_x > view_width*.76):
                self.timeline.centerOn(self.cursor.x(),self.scene.sceneRect().center().y())

    def set_loop_start(self, ms):
        self.clear_loop()
        self.loop_start = ms
        self.loop_label.setText(f"Ab {self.time_label(ms)} · Ende wählen")

    def set_loop(self, start, end):
        start, end = sorted((max(0, min(start, self.duration)), max(0, min(end, self.duration))))
        if end - start >= 150:
            self.loop = start, end
            self.loop_toggle.setChecked(True)
            self.loop_label.setText(f"{self.time_label(start)} – {self.time_label(end)}")
            self.draw_loop()
            self.seek(start)

    def configure_review(self, number, total, reason, positions):
        self.counter.setText(f"{number} von {total}")
        self.reason.setText(self.reason.fontMetrics().elidedText(reason,Qt.ElideRight,520))
        self.reason.setToolTip(reason)
        self.spot_times=list(positions)
        for b,point in zip(self.spot_buttons,positions):
            b.setToolTip(f"{b.text()} · {self.time_label(point)} als Schleife hören")
        self.save.setText("Korrektur übernehmen und weiter")
        self.save.clicked.disconnect()
        self.save.clicked.connect(lambda checked=False:self.save_and_next())
        def extra(text,decision,index):
            b=button(None,text,lambda:self.finish_review(decision))
            self.review_controls.insertWidget(index,b)
            return b
        back=extra("Zurück zum vorherigen Song","Zurück",0)
        back.setEnabled(number>1)
        extra("Überspringen","Übersprungen",1)
        extra("Original ist korrekt und weiter","Original bestätigt",self.review_controls.count()-1)

    def play_review_spot(self, point):
        self.set_loop(max(0, point-1500), min(self.duration, point+4500))
        self.player.play()

    def finish_review(self, action):
        self.review_decision.emit(action)
        self.accept()

    def save_and_next(self):
        if self.save_timing():
            self.review_decision.emit("Prüfung offen" if self.keep_open.isChecked() else "Manuell korrigiert")

    def clear_loop(self):
        self.loop = None
        self.loop_toggle.setChecked(False)
        self.loop_label.setText("Ziehen für Schleife")
        self.draw_loop()

    def draw_loop(self):
        if self.loop_overlay:
            self.scene.removeItem(self.loop_overlay)
            self.loop_overlay = None
        if self.loop:
            start, end = self.loop
            self.loop_overlay = self.scene.addRect(self.scale_ms(start), 0, self.scale_ms(end-start),
                                                   self.scene.height(), QPen(Qt.PenStyle.NoPen),
                                                   QBrush(QColor(48, 132, 196, 44)))

    def check_loop(self):
        if self.loop and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            if self.player.position() >= self.loop[1]:
                self.seek(self.loop[0])

    def media_status_changed(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.loop:
            self.seek(self.loop[0])
            self.player.play()

    def save_timing(self):
        if self.comparison.currentIndex()==1: return False
        gap, bpm = self.gap.value(), self.bpm.value()
        changed_notes, removed_notes = self.note_edit_summary()
        conflicts = len(self.conflicting_notes())
        message = (f"GAP {self.original[0]:g} → {gap:g} ms\n"
                   f"BPM {self.original[1]:.9f} → {bpm:.9f}\n\n"
                   + (f"Noten geändert: {changed_notes} · entfernt: {removed_notes}\n"
                      f"Verbleibende Überlappungen: {conflicts}\n\n" if changed_notes or removed_notes else "")
                   + ("Mit Backup speichern und Prüfung offen lassen?" if self.keep_open.isChecked() else "Mit Backup speichern und als korrigiert markieren?"))
        if QMessageBox.question(self, "Manuell speichern", message,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            if changed_notes or removed_notes:
                status, details, _ = save_manual_chart(
                    self.root, self.backup_root, self.path, self.snapshot, gap, bpm,
                    self.notes, confirmed=True)
            else:
                status, details, _ = save_manual_timing(self.root, self.backup_root, self.path,
                                                       self.snapshot, gap, bpm, confirmed=True)
            if status == "Repariert":
                self.saved.emit(str(self.path), details)
                self.accept()
                return True
            else:
                self.message.setText(f"{status} · {details}")
        except (OSError, ValueError) as error:
            self.message.setText(str(error))
        return False

    def done(self, result):
        self.loop_timer.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        super().done(result)
