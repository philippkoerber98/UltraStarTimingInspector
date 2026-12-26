from pathlib import Path
import numpy as np
from PySide6.QtWidgets import QApplication
from main import Main
from core import Result
from timing_editor import TimingEditor
app=QApplication([])
base=Path("../work/ui-preview").resolve()
base.mkdir(exist_ok=True)
window=Main()
window.root.setText(str(base))
for i,(artist,title,kind,delay,conf) in enumerate([
 ("Beispielband","Song Eins","GAP",640,.92),
 ("Beispielband","Song Zwei","Timing-Drift",480,.79),
 ("Demo Artist","Song Drei","GAP",340,.81),
 ("Demo Artist","Song Vier","GAP",270,.67),
 ("Demo Artist","Song Fünf","GAP",210,.74),
 ("Demo Artist","Song Sechs","—",None,.64)]):
    path=base/f"sample{i}.txt"
    notes="".join(f": {n*8} 6 {n%6} la\n" for n in range(80))
    path.write_text(f"#ARTIST:{artist}\n#TITLE:{title}\n#BPM:240\n#GAP:12300\n"+notes+"E\n")
    window.add_result(i+1, 6, None, Result(str(path),artist,title,kind,delay,conf,"Fehlerhaft" if delay else "Unsicher",metrics={"GAP":{"state":"auffällig","ms":delay}} if delay else {}))
window.show()
app.processEvents()
window.grab().save("../work/main-preview.png")
editor=TimingEditor(base,base/"backups",base/"sample0.txt")
editor.set_duration(60000)
editor.wave_ready({"wave":np.abs(np.sin(np.arange(1800)*.62))*.7,"vocal_wave":np.abs(np.sin(np.arange(1800)*.25))*.45,"duration":60.})
editor.configure_review(1,57,"Automatischer Vorschlag nicht bestätigt.",[12300,32000,49000])
editor.show()
editor.seek(12500)
app.processEvents()
editor.grab().save("../work/editor-preview.png")
print("sizes",window.minimumSizeHint(),editor.minimumSizeHint(),flush=True)
editor.close();window.close()
