import os
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")

def test_gap_step_buttons(tmp_path):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
    from timing_editor import TimingEditor
    app=QApplication.instance() or QApplication([])
    path=tmp_path/"test.txt"
    raw=b"#ARTIST:Demo\n#TITLE:Timingtest\n#BPM:120\n#GAP:12300\n: 0 4 0 test\n: 8 4 2 tone\nE\n"
    path.write_bytes(raw)
    editor=TimingEditor(tmp_path,tmp_path/"backups",path)
    editor.show()
    app.processEvents()
    for delta, control in editor.steps.items():
        before=editor.gap.value()
        note=editor.note_items[0].rect().x()
        QTest.mouseClick(control,Qt.LeftButton)
        assert editor.gap.value()==before+delta
        assert abs(editor.note_items[0].rect().x()-note-editor.scale_ms(delta))<1e-5
        assert editor.bpm.value()==120
    assert editor.gap.value()==12300
    editor.steps[1000].click()
    editor.undo.click()
    assert editor.gap.value()==12300
    editor.redo.click()
    assert editor.gap.value()==13300
    editor.comparison.setCurrentIndex(1)
    assert not editor.save.isEnabled()
    editor.steps[-10].click()
    assert editor.comparison.currentIndex()==0 and editor.gap.value()==13290
    assert path.read_bytes()==raw
    editor.close()

def test_filters_header_and_visible_selection(tmp_path):
    from PySide6.QtWidgets import QApplication
    from main import Main
    from core import Result
    app=QApplication.instance() or QApplication([])
    window=Main()
    window.root.setText(str(tmp_path))
    for i in range(3):
        path=tmp_path/f"{i}.txt"
        path.write_text("#TITLE:Demo\n#BPM:120\n#GAP:100\n: 0 4 0 la\nE\n")
        window.add_result(i+1,3,None,Result(str(path),"Demo",f"Song {i}","GAP",500,.8,"Fehlerhaft",
                          metrics={"GAP":{"state":"auffällig","ms":500}}))
    window.show()
    app.processEvents()
    assert window.chosen_paths()==[]
    window.header_click(0)
    assert len(window.chosen_paths())==3
    window.filterbox.setText("Song 1")
    assert len(window.chosen_paths())==1
    window.header_click(0)
    assert not window.chosen_paths()
    window.filterbox.clear()
    assert len(window.chosen_paths())==2
    window.close()

def test_song_folder_button_and_csv_export(tmp_path, monkeypatch):
    import csv
    from PySide6.QtWidgets import QApplication, QFileDialog
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from main import Main
    from core import Result

    app=QApplication.instance() or QApplication([])
    song_dir=tmp_path/"Artist"/"Song"
    song_dir.mkdir(parents=True)
    path=song_dir/"Song.txt"
    path.write_text("#TITLE:Song\n#ARTIST:Artist\n#BPM:123.5\n#GAP:420\n: 0 4 0 test\nE\n",encoding="utf-8")
    window=Main()
    window.root.setText(str(tmp_path))
    window.add_result(1,1,None,Result(str(path),"Artist","Song","GAP",420,.85,"Fehlerhaft",
        metrics={"GAP":{"state":"auffällig","ms":420,"confidence":.9},"Timing-Drift":{"state":"ok","ms":2}}))
    opened=[]
    monkeypatch.setattr(QDesktopServices,"openUrl",lambda url: opened.append(url.toLocalFile()))
    folder_button=window.table.cellWidget(0,1)
    folder_button.click()
    assert opened==[QUrl.fromLocalFile(str(song_dir.resolve())).toLocalFile()]

    output=tmp_path/"results.csv"
    monkeypatch.setattr(QFileDialog,"getSaveFileName",lambda *args:(str(output),"CSV-Datei (*.csv)"))
    window.export_table_csv()
    with output.open(encoding="utf-8-sig",newline="") as stream:
        row=next(csv.DictReader(stream))
    assert row["GAP (ms)"]=="420"
    assert row["BPM"]=="123.5"
    assert row["GAP (ms)"] and row["GAP Status"]=="auffällig"
    assert row["Abweichung (ms)"]=="420"
    assert row["GAP Details"]
    window.close()

def test_startup_loads_cached_result(tmp_path):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from main import Main
    from core import Result, parse_txt, analysis_cache_key, cache_put
    app=QApplication.instance() or QApplication([])
    path=tmp_path/"test.txt"
    path.write_text("#TITLE:Demo\n#ARTIST:Demo\n#BPM:120\n#GAP:100\n: 0 4 0 test\nE\n")
    cache_put(tmp_path,analysis_cache_key(parse_txt(path),200),
              Result(str(path),"Demo","Demo","GAP",350,.8,"Fehlerhaft",
                     metrics={"GAP":{"state":"auffällig","ms":350}}))
    window=Main()
    window.settings=tmp_path/"settings.ini"
    window.root.setText(str(tmp_path))
    window.show()
    window.begin_cached()
    for _ in range(400):
        if window.thread is None: break
        QTest.qWait(20)
    assert window.thread is None
    assert len(window.results)==1
    assert not window.chosen_paths()
    window.set_filter("manual")
    assert not window.table.isRowHidden(0)
    window.set_filter("ready")
    assert window.table.isRowHidden(0)
    window.close()
