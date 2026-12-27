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
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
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
    item=window.table.item(0,0)
    position=window.table.visualItemRect(item).center()
    QTest.mouseClick(window.table.viewport(),Qt.LeftButton,pos=position)
    assert item.checkState()==Qt.Unchecked
    assert len(window.chosen_paths())==1
    QTest.mouseClick(window.table.viewport(),Qt.LeftButton,pos=position)
    assert item.checkState()==Qt.Checked
    assert len(window.chosen_paths())==2
    assert window.reanalyze_button.text()=="Ausgewählte Songs erneut analysieren"
    window.close()

def test_song_folder_button_and_csv_export(tmp_path, monkeypatch):
    import csv
    from PySide6.QtWidgets import QApplication, QFileDialog, QToolButton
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
    window.review_store().set_status(str(path), "Manuell korrigiert")
    opened=[]
    monkeypatch.setattr(QDesktopServices,"openUrl",lambda url: opened.append(url.toLocalFile()))
    folder_button=window.table.cellWidget(0,1).findChild(QToolButton)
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
    assert row["Manueller Prüfstatus"]=="Manuell korrigiert"
    window.close()


def test_status_filter_search_and_folder_icon_alignment(tmp_path):
    from PySide6.QtWidgets import QApplication, QToolButton
    from main import Main
    from core import Result

    app=QApplication.instance() or QApplication([])
    failed=tmp_path/"failed.txt"
    passed=tmp_path/"passed.txt"
    for path,title in ((failed,"Failed"),(passed,"Passed")):
        path.write_text(f"#TITLE:{title}\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n: 0 4 0 test\nE\n")
    window=Main()
    window.root.setText(str(tmp_path))
    window.add_result(1,2,None,Result(str(failed),"Demo","Failed","GAP",500,.8,"Fehlerhaft"))
    window.add_result(2,2,None,Result(str(passed),"Demo","Passed","Timing",None,.95,"Kein signifikanter globaler Timingfehler erkannt"))
    window.show()
    app.processEvents()
    window.status_filter.setCurrentIndex(window.status_filter.findData("Fehlerhaft"))
    assert [window.table.item(row,3).text() for row in range(window.table.rowCount())
            if not window.table.isRowHidden(row)]==["Failed"]
    window.status_filter.setCurrentIndex(0)
    window.filterbox.setText("Passed")
    assert not window.table.isRowHidden(1)
    assert window.filterbox.search_glyph.y()==(window.filterbox.height()-window.filterbox.search_glyph.height())//2
    folder_cell=window.table.cellWidget(0,1)
    folder_button=folder_cell.findChild(QToolButton)
    assert abs(folder_button.geometry().center().y()-folder_cell.height()/2)<=1
    assert folder_cell.rect().contains(folder_button.geometry())
    window.close()


def test_duet_repair_filter_and_selection(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    import main as main_module
    from core import Result
    from repair import DUET

    app = QApplication.instance() or QApplication([])
    window = main_module.Main()
    window.root.setText(str(tmp_path))
    duet = str(tmp_path / "duet.txt")
    solo = str(tmp_path / "solo.txt")
    window.add_result(1, 2, None, Result(duet, "Demo", "Duet", "Vermutetes Duett", None, 0, "Unsicher"))
    window.add_result(2, 2, None, Result(solo, "Demo", "Solo", "GAP", 600, .9, "Fehlerhaft"))
    window.header_click(0)
    window.duet_only.click()
    assert window.chosen_paths() == [duet]
    assert window.table.horizontalHeader().state == Qt.Checked
    assert window.verify_repairs.text() == "Duette prüfen"
    assert not window.approved_selection()

    plan = SimpleNamespace(path=duet, kind=DUET, accepted=True)
    calls = []

    def prepare(root, path, *, kind):
        calls.append((path, kind))
        return plan

    monkeypatch.setattr(main_module, "prepare", prepare)
    monkeypatch.setattr(window, "plan_summary", lambda plan: "")
    monkeypatch.setattr(window, "launch_repair_job", lambda work: work())
    window.verify_repairs.click()
    assert calls == [(duet, DUET)]
    window.plans[duet] = plan
    window.refresh_stats()
    assert window.approved_selection() == [plan]
    assert window.repair.text() == "Duette reparieren …"
    window.all_filter.click()
    assert set(window.chosen_paths()) == {duet, solo}
    window.close()

def test_repair_outcome_keeps_title_and_updates_correct_columns(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    import main as main_module
    from main import Main
    from core import Result

    app=QApplication.instance() or QApplication([])
    path=tmp_path/"original.txt"
    path.write_text("#TITLE:Original Song Title\n#ARTIST:Demo Artist\n#BPM:120\n#GAP:100\n: 0 4 0 test\nE\n")
    window=Main()
    window.root.setText(str(tmp_path))
    window.add_result(1,1,None,Result(str(path),"Demo Artist","Original Song Title","GAP",500,.82,"Fehlerhaft",
        metrics={"GAP":{"state":"auffällig","ms":500}}))
    monkeypatch.setattr(main_module,"save_plans",lambda *args,**kwargs:None)

    window.repair_outcome([(str(path),"Manuell bestätigt","backup",None)],"")

    assert window.table.item(0,3).text()=="Original Song Title"
    assert window.table.item(0,4).text()=="Manuell bestätigt"
    assert window.table.item(0,5).text()=="—"
    assert window.table.item(0,6).text()=="0%"
    assert window.table.item(0,7).text()=="Manuell bestätigt"
    window.close()

def test_restored_open_review_uses_status_column_without_changing_title(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from main import Main, OPEN

    app=QApplication.instance() or QApplication([])
    path=tmp_path/"open.txt"
    path.write_text("#TITLE:Recovered Title\n#ARTIST:Recovered Artist\n#BPM:120\n#GAP:250\n: 0 4 0 test\nE\n")
    class Store:
        def known_paths(self): return {str(path)}
        def status(self, candidate): return OPEN
    window=Main()
    window.root.setText(str(tmp_path))
    monkeypatch.setattr(window,"review_store",lambda:Store())
    window.restore_open_rows()
    assert window.table.rowCount()==1
    assert window.table.item(0,3).text()=="Recovered Title"
    assert window.table.item(0,4).text()=="Timing"
    assert window.table.item(0,7).text()==OPEN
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


def test_changed_cached_song_is_marked_and_can_be_reanalyzed_alone(tmp_path, monkeypatch):
    import main as main_module
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
    from main import Main
    from core import Result, parse_txt, analysis_cache_key, cache_put

    app=QApplication.instance() or QApplication([])
    path=tmp_path/"changed.txt"
    path.write_text("#TITLE:Before\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n: 0 4 0 test\nE\n")
    old=Result(str(path),"Demo","Before","Timing",None,.5,"Unsicher")
    cache_put(tmp_path,analysis_cache_key(parse_txt(path),200),old)
    path.write_text("#TITLE:After edit\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n: 0 4 0 test\nE\n")

    window=Main()
    window.settings=tmp_path/"settings.ini"
    window.root.setText(str(tmp_path))
    monkeypatch.setattr(main_module,"APP_DATA",tmp_path/"app")
    window.begin_cached()
    for _ in range(400):
        if window.thread is None: break
        QTest.qWait(20)
    assert str(path) in window.stale_paths
    assert window.table.item(0,7).text()=="Analyse veraltet"

    called={}
    def fake_scan(root,tolerance,callback,control,only_paths=None,force_paths=None):
        called["only_paths"]=only_paths
        called["force_paths"]=force_paths
        fresh_results=[]
        for target in sorted(only_paths):
            chart=Path(target)
            fresh=Result(target,"Demo",parse_txt(chart).title,"Timing",None,.7,"Teilweise analysierbar")
            cache_put(root,analysis_cache_key(parse_txt(chart),tolerance),fresh)
            fresh_results.append(fresh)
            callback(len(fresh_results),len(only_paths),None,fresh)
        return fresh_results
    monkeypatch.setattr(main_module,"run_scan",fake_scan)
    window.table.item(0,0).setCheckState(Qt.Checked)
    window.reanalyze_selected()
    for _ in range(400):
        if window.thread is None: break
        QTest.qWait(20)
    assert called=={"only_paths":{str(path)},"force_paths":{str(path)}}
    assert str(path) not in window.stale_paths
    assert window.table.rowCount()==1
    assert window.table.item(0,7).text()=="Teilweise analysierbar"
    path.write_text("#TITLE:Edited while open\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n: 0 4 0 test\nE\n")
    window.refresh_stats()
    assert str(path) in window.stale_paths
    assert window.table.item(0,7).text()=="Analyse veraltet"

    second=tmp_path/"second.txt"
    second.write_text("#TITLE:Second\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n: 0 4 0 test\nE\n")
    window.add_result(2,2,None,Result(str(second),"Demo","Second","Timing",None,.4,"Unsicher"))
    second_item=next(window.table.item(row,0) for row in range(window.table.rowCount())
                     if window.table.item(row,0).data(Qt.UserRole)==str(second))
    second_item.setCheckState(Qt.Checked)
    assert window.reanalyze_button.isEnabled()
    assert window.reanalyze_button.text()=="Ausgewählte Songs erneut analysieren"
    window.reanalyze_selected()
    for _ in range(400):
        if window.thread is None: break
        QTest.qWait(20)
    assert called["only_paths"]=={str(path),str(second)}
    assert called["force_paths"]=={str(path),str(second)}
    assert len(window.results)==2
    window.close()
