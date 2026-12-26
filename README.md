# UltraStar Timing Inspector

Desktopprogramm für die lokale Prüfung von UltraStar-TXT-Charts und ihren Audioaufnahmen. Die PySide6-Oberfläche zeigt Analysebefunde, Timing-Kennzahlen und Unsicherheiten, bietet einen manuellen Timing-Editor und kann ausgewählte, unabhängig verifizierte Korrekturen mit Backup ausführen.

## Grundlage und Lizenz

Dieses Projekt wurde als Erweiterung des MIT-lizenzierten [USDX Fix Gap GUI von Vincent Tietz](https://github.com/vtietz/usdxfixgapgui) begonnen. Die Upstream-Lizenz und ihr Copyright-Hinweis sind in [`LICENSE.upstream-MIT`](LICENSE.upstream-MIT) erhalten. Der verwendete Upstream-Stand war `867a9c0587b5601c2990ae57a8d7a0ff7608b9e0`. Das Projekt behält die MIT-Lizenz bei; Details stehen in [`LICENSE`](LICENSE) und [`NOTICE`](NOTICE).

Die Anwendung verwendet Python, PySide6, PyTorch/TorchAudio, Demucs, FFmpeg, NumPy, SciPy und SoundFile. Demucs dient der lokalen Gesangstrennung. Die lokale TorchAudio-MMS_FA-CTC-Ausrichtung unterstützt Text-/Gesangsanker. Diese Verfahren liefern Schätzungen und ersetzen keine unabhängige menschliche Referenzprüfung. Verfügbare Modelle werden aus dem lokalen Cache geladen. Die Anwendung lädt Songs oder Liedtexte nicht zu einem Webdienst hoch.

## Start unter Windows

1. Installiere Python 3.11 und FFmpeg und stelle sicher, dass `ffmpeg.exe` über `PATH` erreichbar ist.
2. Erstelle im übergeordneten Ordner die virtuelle Umgebung `.venv` und installiere die passenden Pakete aus `requirements.txt`. Für GPU-Betrieb muss ein zur lokalen CUDA-Umgebung passender PyTorch-/TorchAudio-Build installiert sein. Ohne CUDA kann PyTorch die CPU verwenden.
3. Starte `install-and-run.bat` per Doppelklick.
4. Wähle den Ordner deiner Songs und starte die Analyse.

`install-and-run.bat` verwendet die bereits vorhandene `.venv` im übergeordneten UltraStarPlay-Ordner. Die Anwendung benötigt Schreibzugriff auf ihr Benutzerprofilverzeichnis für Cache, Sitzung und Berichte. Songdateien werden beim Analysieren nicht verändert.

## Funktionen

- Scan mit Pause, Fortsetzen, Abbruch, Cache-Wiederverwendung und Fortsetzung gespeicherter Ergebnisse.
- Getrennte Befunde für GAP, Timing-Drift, lokale Notenpositionen und Notenlängen. Unsichere oder unvollständige Messungen werden entsprechend ausgewiesen.
- Sortier- und filterbare Ergebnistabelle mit individueller Checkbox sowie Auswahl aller sichtbaren Zeilen über den Tabellenkopf.
- Ordner-Schaltfläche je Tabellenzeile zum Öffnen des Verzeichnisses der zugehörigen TXT-Datei.
- **CSV exportieren** speichert alle geladenen Ergebnisse, TXT-/Audiopfad, Status, Timingabweichung, Sicherheit, aktuelle TXT-GAP-/BPM-Werte, Kennzahlen pro Fehlerart und vorhandene Reparaturfreigaben. Der Export enthält auch ausgefilterte Zeilen.
- Timing-Editor mit Wellenform, optionaler isolierter Gesangsspur, Notenanzeige, Wiedergabe, Schleife, Geschwindigkeitswahl und unmittelbarer GAP-/BPM-Vorschau. Die Schaltfläche im Editor öffnet den Songordner.
- Geführte manuelle Prüfung mit dauerhaftem Status und Wiederaufnahme.
- GAP- und Drift-Korrekturvorschläge mit unabhängiger Nachprüfung. Automatische Reparatur bleibt auf freigegebene Befunde beschränkt. Änderungen erfolgen nach Bestätigung, mit Backup, atomarem Schreiben und Wiederherstellungsmöglichkeit.
- Duett-Strukturprüfung und manuell bestätigbare Duett-Markierungen. Notenpositionen oder Liedtexte werden nicht erfunden.

## Daten und Datenschutz

Audio-Merkmale, Analysezustand und Berichte liegen unter `%USERPROFILE%\\.ultrastar_timing_inspector`. Backups liegen separat unter `gap-backups`. Wähle für eine Analyse möglichst einen Songordner, auf den du Zugriff hast. Der CSV-Export ist eine vom Nutzer gewählte Datei und kann lokale Pfade sowie songbezogene Analysewerte enthalten.

## Tests

```powershell
..\.venv\Scripts\python.exe -m pytest -q
```

Die Tests decken Parser, Timing- und Reparaturlogik, Duettstruktur, UI-Zustände und manuelle Prüfung ab. Audioergebnisse hängen zusätzlich von den vorhandenen lokalen Audiodateien, Modellen und deren Qualität ab.

## Projektstruktur

- `main.py` – Hauptfenster, Ergebnisliste, Bericht und Reparaturabläufe
- `timing_editor.py` – Wiedergabe und visueller Timing-Editor
- `core.py`, `global_timing.py`, `audio_analysis.py` – Dateiverarbeitung und Analyse
- `repair.py`, `manual_review.py`, `voice_structure.py` – sichere Reparatur, manuelle Prüfung und Duettstruktur
- `test_*.py` – automatisierte Regressionstests
- `install-and-run.bat` – Windows-Startskript
