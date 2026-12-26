import json
import shutil
from pathlib import Path
INSTALL = Path(r"D:\Programme\UltraStarPlay-v1.7.1-beta1-Windows64\UltraStarTimingInspector")

import pytest

from core import Result, parse_txt
from manual_review import ReviewStore, review_required
from repair import Plan, backups_for, digest, file_digest, restore


@pytest.fixture
def real_copies(tmp_path, monkeypatch):
    import manual_review

    monkeypatch.setattr(manual_review, "db_path", lambda _: tmp_path / "reviews.sqlite3")
    root = tmp_path / "songs"
    root.mkdir()
    source = INSTALL / "duett-bericht" / "testversionen"
    paths = []
    for folder in sorted(source.iterdir()):
        if not folder.is_dir():
            continue
        destination = root / folder.name
        destination.mkdir()
        for item in folder.iterdir():
            if item.suffix.lower() in {".txt", ".mp3"}:
                shutil.copy2(item, destination / item.name)
        paths.append(next(destination.glob("*.txt")))
    assert len(paths) == 2
    return root, paths


def result_for(path, *, deviation=750):
    song = parse_txt(path)
    return Result(str(path), song.artist, song.title, "GAP", deviation, .5, "Fehlerhaft",
                  metrics={"GAP": {"ms": deviation, "state": "auffällig",
                                   "uncertainty_ms": 70, "position_ms": 20_000},
                           "Timing-Drift": {"ms": 45, "state": "im Toleranzbereich",
                                            "uncertainty_ms": 30},
                           "Text-Alignment": {"gap_ms": deviation-70, "drift_ms": 40,
                                              "uncertainty_ms": 45}})


def qt_app():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def button(dialog, label):
    from PySide6.QtWidgets import QPushButton
    return next(widget for widget in dialog.findChildren(QPushButton) if widget.text() == label)


def test_real_copy_candidates_preview_and_confirmed_save_restore(real_copies, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from timing_editor import TimingEditor

    app = qt_app()
    root, paths = real_copies
    path = paths[1]
    original = path.read_bytes()
    result = result_for(path)
    editor = TimingEditor(root, tmp_path / "backups", path, result=result)
    from PySide6.QtTest import QTest
    for _ in range(100):
        if editor.player.duration() > 0:
            break
        QTest.qWait(50)
    assert editor.player.duration() > 0
    assert editor.comparison.count() == 4
    assert editor.comparison.itemText(2) == "Akustischer Vorschlag"
    assert editor.comparison.itemText(3) == "Text-Alignment + Einsätze"
    editor.seek(15_000)
    editor.set_values(2110, editor.original[1])
    editor.comparison.setCurrentIndex(1)
    assert editor.gap.value() == 2110
    editor.comparison.setCurrentIndex(2)
    expected_gap = editor.original[0] + 750 - 45 * (
        editor.original[0] + 15000*min(note.beat for note, _ in editor.notes)/editor.original[1]
    ) / (15000*(max(note.beat for note, _ in editor.notes)
                - min(note.beat for note, _ in editor.notes))/editor.original[1])
    # Global fit uses the first onset as its origin, not audio time zero.
    expected_gap += 45 * editor.original[0] / (15000*(max(n.beat for n,_ in editor.notes)-min(n.beat for n,_ in editor.notes))/editor.original[1])
    assert abs(editor.gap.value() - expected_gap) < .001
    assert abs((editor.gap.value()+15000*min(n.beat for n,_ in editor.notes)/editor.bpm.value()) -
               (editor.original[0]+15000*min(n.beat for n,_ in editor.notes)/editor.original[1])-750)<.01
    assert editor.player.position() == 15_000
    editor.comparison.setCurrentIndex(3)
    assert editor.gap.value() <= editor.original[0] + 680
    assert editor.player.position() == 15_000
    assert "±" in editor.message.text()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    editor.save_timing()
    assert parse_txt(path).gap == editor.gap.value()
    manifest, _ = next(backups_for(path, tmp_path / "backups"))
    restore(root, manifest, confirmed=True)
    assert path.read_bytes() == original
    app.processEvents()


def test_verified_and_locked_candidates(real_copies, tmp_path):
    from timing_editor import TimingEditor

    app = qt_app()
    root, paths = real_copies
    path = paths[0]
    song = parse_txt(path)
    verified = Plan(str(path), song.title, old_gap=song.gap, new_gap=2100,
                    old_bpm=song.bpm, new_bpm=song.bpm, txt_hash=digest(path.read_bytes()),
                    audio_path=str(song.audio.resolve()), audio_hash=file_digest(song.audio),
                    verification={"accepted": True})
    editor = TimingEditor(root, tmp_path / "backups", path, result=result_for(path), plan=verified)
    assert editor.comparison.itemText(2) == "Automatisch verifizierter Vorschlag"
    editor.comparison.setCurrentIndex(2)
    assert editor.gap.value() == 2100
    editor.close()
    denied = Plan(str(path), song.title, txt_hash=digest(path.read_bytes()),
                  verification={"accepted": False}, reason="Prüfabschnitte fehlen")
    editor = TimingEditor(root, tmp_path / "backups", path, result=result_for(path), plan=denied)
    assert "verifiziert" not in editor.comparison.itemText(2).lower()
    editor.close()
    app.processEvents()


def test_existing_analysis_result_on_temporary_real_song_copy(tmp_path):
    from core import analysis_cache_key, cache_get
    from timing_editor import TimingEditor

    app = qt_app()
    original_folder = (INSTALL.parent / "songs" / "1960s" /
                       "Nancy Sinatra & Lee Hazlewood - Summer Wine [DUET]")
    original = next(original_folder.glob("*.txt"))
    source_song = parse_txt(original)
    result = cache_get(original.parent.parent, analysis_cache_key(source_song, 200))
    if result is None:
        pilot = json.loads((INSTALL / "duett-bericht" /
                            "timing-pilot.json").read_text(encoding="utf-8"))
        row = next(item for item in pilot if item["title"] == source_song.title)
        result = Result(str(original), source_song.artist, source_song.title,
                        "GAP, Vermutetes Duett", row["original_joint"]["GAP"]["ms"],
                        row["original_joint"]["GAP"]["confidence"], "Fehlerhaft",
                        metrics={"GAP": row["original_shared"]["GAP"],
                                 "Timing-Drift": row["original_shared"]["Timing-Drift"],
                                 "Duett": {"joint_gap": row["original_joint"]["GAP"],
                                           "joint_drift": row["original_joint"]["Timing-Drift"],
                                           "original": (source_song.gap, source_song.bpm)}})
    root = tmp_path / "songs"
    folder = root / original.parent.name
    folder.mkdir(parents=True)
    chart = folder / original.name
    shutil.copy2(original, chart)
    shutil.copy2(source_song.audio, folder / source_song.audio.name)
    original_hash = file_digest(original)
    editor = TimingEditor(root, tmp_path / "backups", chart, result=result)
    assert editor.original == (source_song.gap, source_song.bpm)
    assert editor.comparison.count() >= 3
    editor.comparison.setCurrentIndex(2)
    assert editor.gap.value() != 0
    editor.close()
    assert file_digest(original) == original_hash
    app.processEvents()


def test_review_resume_skip_previous_and_stale_file(real_copies, tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QDialog
    from main import Main

    app = qt_app()
    root, paths = real_copies
    main = Main()
    main.root.setText(str(root))
    for number, path in enumerate(paths):
        main.add_result(number+1, 2, None, result_for(path, deviation=900-number*300))
    main.manual_only.setChecked(True)
    assert len(main.manual_queue()) == 2
    store = ReviewStore(root)
    actions = iter(("Überspringen", "Original ist korrekt und weiter"))

    def click_next():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog)
        button(dialog, next(actions)).click()
        QTimer.singleShot(30, click_next) if store.position() == str(paths[0]) else None

    # Drive real modal dialogs from the Qt event loop.
    QTimer.singleShot(30, click_next)
    main.start_manual_review()
    assert store.status(paths[0]) == "Übersprungen"
    assert store.status(paths[1]) == "Original bestätigt"
    assert store.position() is None
    assert main.manual_queue() == [str(paths[0])]
    reopened = ReviewStore(root)
    assert reopened.status(paths[0]) == "Übersprungen"
    reopened.set_position(paths[0])
    assert ReviewStore(root).position() == str(paths[0])
    audio = parse_txt(paths[0]).audio
    before = audio.stat().st_mtime_ns
    import os
    os.utime(audio, ns=(before+1_000_000, before+1_000_000))
    assert reopened.status(paths[0]) == "Erneute Prüfung erforderlich"
    paths[1].write_bytes(paths[1].read_bytes() + b"\n")
    assert reopened.status(paths[1]) == "Erneute Prüfung erforderlich"
    assert review_required(main.results[str(paths[1])], None, reopened.status(paths[1]))
    main.close()
    app.processEvents()


def test_review_back_then_confirmed_save_and_reopen(real_copies, tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox
    from core import analysis_cache_key, cache_put
    from main import Main

    app = qt_app()
    root, paths = real_copies
    for path in paths:
        result = result_for(path)
        cache_put(root, analysis_cache_key(parse_txt(path), 200), result)
    main = Main()
    main.root.setText(str(root))
    main.backup_root = tmp_path / "backups"
    main.load_cached_results()
    assert len(main.results) == 2
    store = ReviewStore(root)
    sequence = ["Überspringen", "Zurück zum vorherigen Song",
                "Original ist korrekt und weiter", "Korrektur übernehmen und weiter"]
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)

    def drive():
        dialog = QApplication.activeModalWidget()
        assert dialog
        choice = sequence.pop(0)
        if choice == "Korrektur übernehmen und weiter":
            dialog.gap.setValue(dialog.original[0] + 500)
        button(dialog, choice).click()
        if sequence:
            QTimer.singleShot(30, drive)

    QTimer.singleShot(30, drive)
    main.start_manual_review()
    assert store.status(paths[0]) == "Original bestätigt"
    assert store.status(paths[1]) == "Manuell korrigiert"
    assert store.position() is None
    assert next(backups_for(paths[1], main.backup_root))[1]["kind"] == "Manuell bestätigt"
    main.close()
    reopened = Main()
    reopened.root.setText(str(root))
    reopened.backup_root = tmp_path / "backups"
    reopened.load_cached_results()
    assert reopened.review_store().status(paths[0]) == "Original bestätigt"
    assert reopened.review_store().status(paths[1]) == "Manuell korrigiert"
    assert reopened.manual_queue() == []
    reopened.close()
    app.processEvents()
