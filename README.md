# UltraStar Timing Inspector

A local desktop application for inspecting UltraStar TXT charts against their audio recordings. The PySide6 interface presents analysis findings, timing metrics, and uncertainty estimates. It also provides a manual timing editor and can apply selected, independently verified corrections with backups.

## Origin and license

This project began as an extension of Vincent Tietz's MIT-licensed [USDX Fix Gap GUI](https://github.com/vtietz/usdxfixgapgui). The upstream license and its copyright notice are preserved in [`LICENSE.upstream-MIT`](LICENSE.upstream-MIT). The upstream revision used as the starting point was `867a9c0587b5601c2990ae57a8d7a0ff7608b9e0`. This project remains MIT-licensed. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE) for details.

The application uses Python, PySide6, PyTorch/TorchAudio, Demucs, FFmpeg, NumPy, SciPy, and SoundFile. Demucs is used for local vocal separation. Local TorchAudio MMS_FA CTC alignment supports text and vocal anchors. These methods provide estimates and do not replace independent human reference checks. Available models are loaded from the local cache. Songs and lyrics are not uploaded to a web service.

## Run on Windows

1. Install Python 3.11 and FFmpeg, and make sure `ffmpeg.exe` is available on `PATH`.
2. Create a virtual environment named `.venv` in the parent directory and install the compatible packages from `requirements.txt`. GPU acceleration requires a PyTorch/TorchAudio build compatible with the local CUDA environment. PyTorch can use the CPU when CUDA is unavailable.
3. Double-click `install-and-run.bat`.
4. Choose your song folder and start the analysis.

`install-and-run.bat` uses the existing `.venv` in the parent UltraStarPlay directory. The application needs write access to its user-profile data directory for its cache, session state, and reports. Song files are not changed during analysis.

## Features

- Scan controls for pausing, resuming, cancelling, reusing cached audio data, and resuming saved results.
- Separate findings for GAP, timing drift, local note positions, and note lengths. Uncertain or incomplete measurements are labelled accordingly.
- Sortable and filterable results table with individual checkboxes and a header checkbox for selecting all visible rows.
- Search by artist, title, or error and filter the result list by analysis or manual-review status.
- A folder button in each table row opens the directory containing that song's TXT file.
- **Export CSV** saves all loaded results, TXT/audio paths, status, timing deviation, confidence, current TXT GAP/BPM values, per-error-type metrics, and any repair approvals. Filtered-out rows are included.
- **Refresh changed songs individually** marks cached results stale when a TXT or its audio changes and lets you select one song and run a fresh analysis without rescanning the library.
- Timing editor with waveform, optional isolated vocal track, note display, playback, looping, playback-speed options, and immediate GAP/BPM preview. Its folder button opens the song directory.
- Note overlaps are highlighted in red with jump-to-conflict navigation. In the editor, notes can be moved, extended or shortened, deleted, and their text can be edited. The previous note can be shortened to the selected note's onset. Note edits remain a preview until explicitly confirmed, then use an outside-library backup and post-write validation.
- Guided manual review with persistent review status and resume support.
- GAP and drift correction proposals with independent verification. Automatic repairs are limited to approved findings. Changes require confirmation and use backups, atomic writes, and restore support.
- Duet structure inspection and manually confirmed duet markers. The application does not invent note positions or lyrics.

## Data and privacy

Audio features, analysis state, and reports are stored under `%USERPROFILE%\\.ultrastar_timing_inspector`. Backups are stored separately under `gap-backups`. Choose a song folder you can access. The CSV export is saved to a location selected by the user and can contain local paths and song analysis data.

## Tests

```powershell
..\.venv\Scripts\python.exe -m pytest -q
```

The tests cover parsing, timing and repair logic, duet structure, UI state, and manual review. Audio results also depend on the locally available recordings, models, and their quality.

## Project structure

- `main.py` — main window, results table, reports, and repair workflows
- `timing_editor.py` — playback and visual timing editor
- `core.py`, `global_timing.py`, `audio_analysis.py` — file processing and analysis
- `repair.py`, `manual_review.py`, `voice_structure.py` — safe repairs, manual review, and duet structure
- `test_*.py` — automated regression tests
- `install-and-run.bat` — Windows launcher
