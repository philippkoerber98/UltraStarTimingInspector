import time
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from main import Main
app=QApplication([])
win=Main()
win.show()
start=time.monotonic()
win.begin_cached()
while win.thread and time.monotonic()-start<180:
    QTest.qWait(20)
print("loaded",len(win.results),"time",round(time.monotonic()-start,1),win.report_status.text(),flush=True)
assert win.thread is None
assert len(win.results)>1500
start=time.monotonic()
win.set_filter("manual")
print("manual",len(win.manual_queue()),"time",round(time.monotonic()-start,1),flush=True)
win.set_filter("ready")
print("repairable",sum(not win.table.isRowHidden(r) for r in range(win.table.rowCount())),flush=True)
win.close()
