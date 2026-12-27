import os
from pathlib import Path

import pytest

from repair import MANUAL, backups_for, digest, restore, save_manual_timing


@pytest.fixture
def chart(tmp_path):
    songs = tmp_path / "songs"
    songs.mkdir()
    path = songs / "test.txt"
    raw = (b"\xef\xbb\xbf#TITLE:Duett\r\n#BPM:120,25\r\n#GAP:100\r\n#P1:One\r\n#P2:Two\r\n"
           b"P1\r\n: 10 5 0 first\r\nP2\r\n: 10 5 4 second\r\nE\r\n")
    path.write_bytes(raw)
    return songs, tmp_path / "backups", path, raw


def test_manual_confirmation_staleness_and_restore(chart):
    root, backups, path, raw = chart
    with pytest.raises(PermissionError):
        save_manual_timing(root, backups, path, digest(raw), 900, 120.5)
    with pytest.raises(ValueError, match="seit dem Öffnen"):
        save_manual_timing(root, backups, path, digest(raw+b" "), 900, 120.5, confirmed=True)
    assert path.read_bytes() == raw and not backups.exists()
    status, _, _ = save_manual_timing(root, backups, path, digest(raw), 900.25, 120.5, confirmed=True)
    assert status == "Repariert"
    assert path.read_bytes() == raw.replace(b"120,25", b"120.5").replace(b"#GAP:100", b"#GAP:900.25")
    manifest, record = next(backups_for(path, backups))
    assert record["kind"] == MANUAL
    restore(root, manifest, confirmed=True)
    assert path.read_bytes() == raw


def test_manual_editor_preview_history_and_confirmation(chart, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from core import Result
    from timing_editor import TimingEditor

    app = QApplication.instance() or QApplication([])
    root, backups, path, raw = chart
    result = Result(str(path), "", "Duett", "GAP", 800, .8, "Fehlerhaft",
                    metrics={"GAP": {"ms": 800, "state": "auffällig", "position_ms": 850}})
    editor = TimingEditor(root, backups, path, result=result)
    editor.suggestion.click()
    assert editor.gap.value() == 900
    revised_x = editor.note_items[0].rect().x()
    editor.comparison.setCurrentIndex(1)
    assert editor.note_items[0].rect().x() < revised_x
    editor.comparison.setCurrentIndex(0)
    editor.gap.setValue(900)
    editor.bpm.setValue(122)
    editor.undo.click()
    assert editor.bpm.value() == 120.25
    editor.redo.click()
    assert editor.bpm.value() == 122
    editor.set_duration(5000)
    editor.set_loop(300, 900)
    assert editor.loop == (300, 900)
    assert editor.clock.text().startswith("00:00.300")
    editor.zoom(1.5)
    assert editor.timeline.transform().m11() == 1.5
    assert path.read_bytes() == raw
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.No)
    editor.save_timing()
    assert path.read_bytes() == raw and not backups.exists()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    editor.save_timing()
    assert b"#GAP:900\r\n" in path.read_bytes()
    assert b"#BPM:122\r\n" in path.read_bytes()
    manifest, _ = next(backups_for(path, backups))
    restore(root, Path(manifest), confirmed=True)
    assert path.read_bytes() == raw
    app.processEvents()


def test_structure_popup_shows_readable_line_diagnostics(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from core import Result
    from timing_editor import TimingEditor

    app = QApplication.instance() or QApplication([])
    path = tmp_path / "broken-lyric-line.txt"
    path.write_text("#TITLE:Missing line\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n: 0 4 60\n: 8 4 60 words\nE\n", encoding="utf-8")
    result = Result(str(path), "Demo", "Missing line", "Struktur", None, 0, "Unsicher",
                    "Nicht unterstützte oder ungültige Zeile im Notenteil")
    editor = TimingEditor(tmp_path, tmp_path / "backups", path, result=result)
    assert not editor.structure_button.isHidden()
    assert "Nicht lesbare Noten-/Strukturzeile" in editor.structure_report
    assert "Betroffene Zeile(n): 5" in editor.structure_report
    assert "Die App ergänzt oder ändert hier nichts." in editor.structure_report
    editor.close()
    app.processEvents()


def test_note_overlap_highlight_jump_shorten_and_edit_preview(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from timing_editor import TimingEditor

    app = QApplication.instance() or QApplication([])
    path = tmp_path / "overlap.txt"
    original = ("#TITLE:Overlap\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n"
                "P1\n: 0 10 5 previous\n: 6 4 7 next\n"
                "P2\n: 2 3 12 other voice\nE\n").encode()
    path.write_bytes(original)
    editor = TimingEditor(tmp_path, tmp_path / "backups", path)
    assert len(editor.conflicting_notes()) == 1
    assert editor.conflict_picker.count() == 2
    assert editor.note_line_to_item[6].brush().color().name() == "#ff5a6f"
    assert editor.note_line_to_item[9].brush().color().name() != "#ff5a6f"

    editor.conflict_picker.setCurrentIndex(1)
    editor.jump_to_conflict()
    assert editor.selected_note_line == 7
    editor.shorten_previous_note()
    assert next(n for n, _ in editor.notes if n.line == 6).length == 6
    assert not editor.conflicting_notes()

    editor.select_note_by_line(7)
    editor.note_start.setValue(8)
    editor.note_length.setValue(7)
    editor.note_text.setText("edited text")
    editor.apply_note_edit()
    changed = next(n for n, _ in editor.notes if n.line == 7)
    assert (changed.beat, changed.length, changed.text) == (8, 7, "edited text")
    editor.delete_selected_note()
    assert all(n.line != 7 for n, _ in editor.notes)
    editor.undo.click()
    assert any(n.line == 7 and n.text == "edited text" for n, _ in editor.notes)
    assert path.read_bytes() == original
    editor.close()
    app.processEvents()


def test_note_edit_save_uses_confirmation_backup_and_restore(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from repair import backups_for, restore
    from timing_editor import TimingEditor
    from core import parse_txt

    app = QApplication.instance() or QApplication([])
    songs = tmp_path / "songs"
    songs.mkdir()
    path = songs / "save-note.txt"
    raw = b"#TITLE:Save note\n#ARTIST:Demo\n#BPM:120\n#GAP:75\n: 0 4 0 original\nE\n"
    path.write_bytes(raw)
    backups = tmp_path / "backups"
    editor = TimingEditor(songs, backups, path)
    editor.select_note_by_line(5)
    editor.note_start.setValue(2)
    editor.note_length.setValue(8)
    editor.note_text.setText("updated")
    editor.apply_note_edit()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    assert editor.save_timing() is True
    saved = parse_txt(path)
    assert (saved.notes[0].beat, saved.notes[0].length, saved.notes[0].text) == (2, 8, "updated")
    manifest, _ = next(backups_for(path, backups))
    restore(songs, manifest, confirmed=True)
    assert path.read_bytes() == raw
    editor.close()
    app.processEvents()
