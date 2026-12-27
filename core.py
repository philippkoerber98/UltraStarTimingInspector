from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

LOG = logging.getLogger(__name__)
METRICS = ("GAP", "Timing-Drift", "Lokale Notenposition", "Notenlänge")

AUDIO_EXTS = {".mp3", ".ogg", ".wav", ".flac", ".m4a", ".opus", ".wma"}

@dataclass
class Note:
    kind: str
    beat: int
    length: int
    pitch: int
    text: str
    voice: int = 1
    phrase: int = 0
    line: int = 0

@dataclass
class Song:
    txt: Path
    artist: str = ""
    title: str = ""
    audio: Path | None = None
    bpm: float = 0
    gap: float = 0
    relative: bool = False
    notes: list[Note] | None = None
    parse_warnings: tuple[str, ...] = ()
    voice_markers: tuple[tuple[int, int], ...] = ()
    voice_names: dict[int, str] = field(default_factory=dict)
    phrase_markers: tuple[tuple[int, int, int], ...] = ()

@dataclass
class Result:
    path: str
    artist: str
    title: str
    error_type: str
    deviation_ms: float | None
    confidence: float
    status: str
    detail: str = ""
    waveform: list[float] | None = None
    segments: list[dict] | None = None
    metrics: dict = field(default_factory=dict)
    audio: str = ""


def decode_txt(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    raise ValueError("Encoding nicht lesbar")


def parse_txt(path: Path) -> Song:
    text = decode_txt(path)
    tags: dict[str, str] = {}
    notes: list[Note] = []
    for line in text.splitlines():
        if line.startswith("#") and ":" in line:
            key, value = line[1:].split(":", 1)
            tags[key.strip().upper()] = value.strip()
    relative = tags.get("RELATIVE", "no").casefold() == "yes"
    voice = 1
    phrase = 0
    offsets = {}
    warnings = []
    voice_markers = []
    phrase_markers = []
    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.lstrip()
        if not line or line.startswith("#"):
            continue
        if line.strip() == "E":
            break
        if match := re.fullmatch(r"P\s*([1-9])\s*", line):
            voice = int(match[1])
            voice_markers.append((line_number, voice))
            phrase += 1
        elif match := re.fullmatch(r"-\s+(-?\d+)(?:\s+(-?\d+))?\s*", line):
            marker_beat = int(match[1]) + offsets.get(voice, 0)
            phrase_markers.append((line_number, voice, marker_beat))
            phrase += 1
            if relative:
                offsets[voice] = offsets.get(voice, 0) + int(match[2] or match[1])
        elif match := re.fullmatch(r"([:*RFG])\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)(?:[ \t](.*))?", line):
            notes.append(Note(match[1], int(match[2]) + offsets.get(voice, 0),
                              int(match[3]), int(match[4]), match[5] or "", voice, phrase, line_number))
        else:
            warnings.append("Nicht unterstützte oder ungültige Zeile im Notenteil")
    bpm = float(tags.get("BPM", "0").replace(",", "."))
    audio = path.parent / tags.get("AUDIO", tags.get("MP3", ""))
    gap = float(tags.get("GAP", "0").replace(",", "."))
    if not math.isfinite(gap):
        raise ValueError("Ungültiges GAP")
    voice_names = {number: tags[f"P{number}"] for number in range(1, 10) if f"P{number}" in tags}
    return Song(path, tags.get("ARTIST", ""), tags.get("TITLE", ""), audio if audio.is_file() else None,
                bpm, gap, relative, notes, tuple(dict.fromkeys(warnings)), tuple(voice_markers),
                voice_names, tuple(phrase_markers))


def note_ms(song: Song, beat: float) -> float:
    """Expected TXT time in milliseconds, including the current GAP."""
    return beat * 15000.0 / song.bpm + song.gap


def required_gap_change(measured_audio_minus_txt_ms: float) -> float:
    """Convert audio-minus-TXT deviation to the required change in GAP."""
    return measured_audio_minus_txt_ms


def proposed_gap(current_gap_ms: float, measured_audio_minus_txt_ms: float) -> float:
    return current_gap_ms + required_gap_change(measured_audio_minus_txt_ms)


def structural_issues(song: Song, *, include_uncertain: bool = True) -> list[str]:
    issues = []
    if not math.isfinite(song.bpm) or song.bpm <= 0 or not song.notes:
        return ["Ungültiges BPM oder keine Noten"]
    from voice_structure import inspect_voice_structure

    voice_info = inspect_voice_structure(song)
    previous = {}
    for note_index, n in enumerate(song.notes):
        voice = voice_info.note_voices[note_index] if note_index < len(voice_info.note_voices) else n.voice
        prev_start, prev_end = previous.get(voice, (-math.inf, -math.inf))
        if n.length <= 0:
            issues.append("Ungültige Notenlänge")
        if n.beat < 0:
            issues.append("Ungültige negative Notenposition")
        if n.beat < prev_start:
            issues.append("Noten nicht chronologisch sortiert")
        if n.beat < prev_end and n.kind not in ("F", "G"):
            issues.append("Notenüberschneidung")
        previous[voice] = n.beat, max(prev_end, n.beat + n.length)

    marker_voice_by_line = {line: voice for line, voice in getattr(song, "voice_markers", ())}
    if voice_info.status == "vermutetes Duett" and voice_info.split_line is not None:
        inferred_split_line = voice_info.split_line
        marker_voice_by_line = {line: (1 if line < inferred_split_line else 2)
                                for line, _, _ in getattr(song, "phrase_markers", ())}
    by_voice_notes = {}
    for index, n in enumerate(song.notes):
        voice = voice_info.note_voices[index] if index < len(voice_info.note_voices) else n.voice
        by_voice_notes.setdefault(voice, []).append(n)
    previous_marker = {}
    for line, parsed_voice, beat in getattr(song, "phrase_markers", ()):
        voice = marker_voice_by_line.get(line, parsed_voice)
        prev_marker = previous_marker.get(voice)
        if prev_marker is not None and prev_marker[0] == line - 1:
            issues.append("Doppelte Phrasenmarker")
        previous_marker[voice] = (line, beat)
        if any(note.beat < beat < note.beat + note.length for note in by_voice_notes.get(voice, ())):
            issues.append("Phrasenmarker innerhalb einer Note")

    if voice_info.status == "explizit gekennzeichnet":
        for header in voice_info.metadata_issues:
            issues.append(f"Fehlender Stimmname {header}")
    elif include_uncertain and voice_info.status in {"vermutetes Duett", "ungeklärt"}:
        issues.append("Ungeklärte Stimm-/Duettstruktur")
    return list(dict.fromkeys(issues))


def analyze(song: Song, tolerance: int = 200) -> Result:
    from audio_analysis import audio_features, measure

    from voice_structure import inspect_voice_structure
    voice_info = inspect_voice_structure(song)
    issues = structural_issues(song, include_uncertain=False)
    if not song.notes or not math.isfinite(song.bpm) or song.bpm <= 0:
        return Result(str(song.txt), song.artist, song.title, "Struktur", None, 0, "Unsicher", ", ".join(issues))
    if song.audio is None:
        return Result(str(song.txt), song.artist, song.title, "Audio fehlt", None, 0, "Unsicher")
    try:
        features = audio_features(song.audio)
        info = measure(song, features, tolerance)
    except Exception as error:
        return Result(str(song.txt), song.artist, song.title, "Audioanalyse", None, 0, "Unsicher",
                      f"{type(error).__name__}: {error}")
    from global_timing import DRIFT, GAP

    timing = info["global_timing"]
    findings = info["findings"]
    confirmed = [f for f in findings if f.get("reliable") and not song.parse_warnings]
    metrics = {}
    if "ctc_gap_ms" in info and "ctc_drift_ms" in info:
        metrics["Text-Alignment"] = dict(gap_ms=info["ctc_gap_ms"],
                                         drift_ms=info["ctc_drift_ms"],
                                         uncertainty_ms=info.get("noise_ms"),
                                         confidence=info.get("confidence"),
                                         reliable=info.get("reliable", False),
                                         extent_ms=timing.get("extent_ms"))
    for key in (GAP, DRIFT):
        metric = timing.get(key, {}) if voice_info.status != "ungeklärt" else {}
        metrics[key] = dict(metric, state="unsicher" if song.parse_warnings else metric.get("state", "unsicher"),
                            windows=timing.get("inliers", 0), extent_ms=timing.get("extent_ms"),
                            origin_ms=timing.get("origin_ms"))
    states = [metrics[key]["state"] for key in (GAP, DRIFT)]
    local_count = sum(bool(s.get("local_reliable")) for s in info["segments"])
    length_count = sum(bool(s.get("length_reliable")) for s in info["segments"])
    local_complete = min(local_count, length_count) == info["notes"]
    global_findings = [f for f in confirmed if f["type"] in (GAP, DRIFT)]
    local_findings = [f for f in confirmed if f["type"] not in (GAP, DRIFT)]
    if issues or global_findings:
        status = "Fehlerhaft"
    elif voice_info.status == "vermutetes Duett":
        status = "Teilweise analysierbar"
    elif all(state == "im Toleranzbereich" for state in states) and local_complete and not findings and not song.parse_warnings:
        status = "Vollständig synchron"
    elif all(state == "im Toleranzbereich" for state in states):
        status = "Kein signifikanter globaler Timingfehler erkannt"
    elif any(state != "unsicher" for state in states) or local_count or length_count:
        status = "Teilweise analysierbar"
    else:
        status = "Unsicher"
    types = list(dict.fromkeys(f["type"] for f in global_findings))
    types.extend(dict.fromkeys(f'Hinweis: {f["type"]}' for f in local_findings))
    if voice_info.status == "vermutetes Duett":
        types.append("Vermutetes Duett")
    elif voice_info.status == "ungeklärt":
        types.append("Stimmstruktur ungeklärt")
    if issues:
        types.insert(0, "Struktur")
    peak = max(global_findings or local_findings, key=lambda x: abs(x["ms"]), default={}).get("ms")
    detail = (f'{features["device"].item().upper()} · {info["anchors"]}/{info["notes"]} '
              f'CTC-Anker · Audio {float(features["duration"]):.1f} s')
    for key in (GAP, DRIFT):
        metric = timing.get(key)
        if metric is not None:
            detail += (f' · {key} {metric["ms"]:+.0f} ± {metric["uncertainty_ms"]:.0f} ms '
                       f'({metric["state"]})')
        else:
            detail += f" · {key} unsicher"
    detail += f" · Lokale Position {local_count}/{info['notes']} · Länge {length_count}/{info['notes']}"
    if "duet_version" in timing:
        joint = timing.get("joint", {})
        metrics["Duett"] = dict(version=timing["duet_version"], conflict=timing.get("voice_conflict", False),
                                original=(song.gap, song.bpm),
                                joint_gap=joint.get(GAP, {}), joint_drift=joint.get(DRIFT, {}))
        for voice, fit in timing.get("voices", {}).items():
            source = fit if fit.get(GAP, {}).get("reliable") else fit["text_pitch"]
            metrics["Duett"][voice] = {key: source[key] for key in (GAP, DRIFT) if key in source}
            if fit["onset_gap"]:
                onset = fit["onset_gap"]
                metrics["Duett"][voice]["Einsatzversatz"] = onset
                detail += f' · P{voice} Text/Tonhöhe {onset["ms"]:+.0f} ms ({onset["sections"]} Abschnitte)'
            values = " · ".join(f'{key} {source[key]["ms"]:+.0f} ms ({source[key]["state"]})'
                                for key in (GAP, DRIFT) if key in source)
            detail += f' · P{voice} {values or "unsicher"}'
        if timing.get("voice_conflict"):
            detail += " · Widersprüchliche Stimm-/Gesamtmessungen"
    if issues or song.parse_warnings:
        detail += " · " + ", ".join([*issues, *song.parse_warnings])
    if voice_info.status in {"vermutetes Duett", "ungeklärt", "explizit gekennzeichnet"}:
        detail += f" · Stimmstruktur {voice_info.status}: {voice_info.explanation}"
    if info.get("alignment_errors"):
        detail += " · " + ", ".join(info["alignment_errors"])
    global_scores = [timing[key]["confidence"] for key in (GAP, DRIFT) if key in timing]
    by_note = {segment["note"]:segment for segment in info["segments"]}
    for label, count in zip(METRICS[2:], (local_count, length_count)):
        matching = [f for f in findings if f["type"] == label]
        trusted = [f for f in local_findings if f["type"] == label]
        candidate = max(trusted or matching, key=lambda f: abs(f["ms"]), default=None)
        state = ("Hinweis" if trusted else "unsicher" if matching or count != info["notes"]
                 else "im Toleranzbereich")
        metrics[label] = dict(state=state, checked=count, total=info["notes"],
                              candidates=len(matching), ms=candidate["ms"] if candidate else None,
                              confidence=by_note[candidate["note"]]["confidence"] if trusted else 0.,
                              position_ms=by_note[candidate["note"]]["expected_ms"] if candidate else None)
    if global_findings:
        reliable_windows = [w for w in timing["windows"] if w.get("inlier")]
        for finding in global_findings:
            metric = metrics[finding["type"]]
            metric["position_ms"] = (max(reliable_windows, key=lambda w: w["time_ms"]) if finding["type"] == DRIFT
                                     else max(reliable_windows, key=lambda w: w["score"]))["time_ms"]
    if timing.get("joint", {}).get(GAP, {}).get("state") == "auffällig":
        sections = [w["time_ms"] for w in timing["joint"]["windows"] if w.get("inlier")]
        if sections:
            metrics["Duett"]["review_ms"] = sorted({sections[0], sections[len(sections)//2], sections[-1]})
    scores = [timing[f["type"]]["confidence"] if f["type"] in timing
              else by_note[f["note"]]["confidence"] for f in confirmed] if confirmed else global_scores
    return Result(str(song.txt), song.artist, song.title, ", ".join(types) or "Audioabgleich",
                  peak, max(scores, default=info.get("confidence", 0.)), status,
                  detail, metrics=metrics, audio=str(song.audio.resolve()))


def discover(root: Path) -> list[Path]:
    return sorted((path for path in root.rglob("*.txt") if is_song_chart_candidate(path)),
                  key=lambda p: str(p).casefold())


def is_song_chart_candidate(path: Path) -> bool:
    """Exclude prose/list TXT files while retaining incomplete charts for reporting."""
    try:
        text = decode_txt(path)
    except (OSError, ValueError):
        return True  # Preserve unreadable candidates as explicit errors in the scan.
    headers = set()
    saw_note = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line == "E":
            break
        if line.startswith("#") and ":" in line:
            headers.add(line[1:].split(":", 1)[0].strip().upper())
            continue
        if re.match(r"^[:*RFG!]\s+-?\d+\s+-?\d+\s+-?\d+(?:\s|$)", line):
            saw_note = True
            break
    return saw_note or bool(headers & {"ARTIST", "TITLE", "BPM", "GAP", "MP3", "AUDIO"})


def analysis_cache_key(song: Song, tolerance: int) -> str:
    from audio_analysis import fingerprint, VERSION

    audio_key = fingerprint(song.audio) if song.audio else "missing"
    st = song.txt.stat()
    key = f"library-1|{VERSION}|{song.txt.resolve()}|{st.st_size}|{st.st_mtime_ns}|{audio_key}|{tolerance}"
    return hashlib.sha256(key.encode()).hexdigest()


def run_scan(root: Path, tolerance: int, callback: Callable, control,
             only_paths: set[str] | None = None, force_paths: set[str] | None = None) -> list[Result]:
    paths = discover(root)
    if only_paths is not None:
        wanted = {str(Path(path).resolve()) for path in only_paths}
        paths = [path for path in paths if str(path.resolve()) in wanted]
    force_paths = {str(Path(path).resolve()) for path in (force_paths or set())}
    results = []
    work_seconds = 0.
    fresh = 0
    for i, p in enumerate(paths):
        while control["paused"] and not control["cancel"]:
            time.sleep(.15)
        if control["cancel"]:
            break
        started = time.monotonic()
        cached = None
        refreshed = False
        try:
            song = parse_txt(p)
            key = analysis_cache_key(song, tolerance)
            try:
                cached = None if str(p.resolve()) in force_paths else cache_get(root, key)
            except (sqlite3.Error, ValueError, OSError, TypeError):
                LOG.exception("Cache konnte nicht gelesen werden: %s", p)
            result = cached or analyze(song, tolerance)
            if cached:
                # Only the seven suspected unmarked duet charts need a structural refresh.
                # audio_features() inside analyze() returns their existing local NPZ cache.
                from voice_structure import inspect_voice_structure
                from global_timing import DUET_TIMING_VERSION
                voice_status = inspect_voice_structure(song).status
                if (voice_status in {"vermutetes Duett", "explizit gekennzeichnet"}
                        and ((cached.metrics.get("Duett") or {}).get("version") != DUET_TIMING_VERSION)
                        and (song.audio is not None or (
                            voice_status == "vermutetes Duett" and "Vermutetes Duett" not in cached.error_type))):
                    result = analyze(song, tolerance)
                    refreshed = True
            if (not cached or refreshed) and result.error_type != "Audioanalyse":
                try:
                    cache_put(root, key, result)
                except (sqlite3.Error, OSError):
                    LOG.exception("Cache konnte nicht geschrieben werden: %s", p)
        except Exception as exc:
            LOG.exception("Song konnte nicht verarbeitet werden: %s", p)
            result = Result(str(p), "", p.stem, "Lesefehler", None, 0, "Unsicher", str(exc))
        if not cached or refreshed:
            fresh += 1
        if result.error_type in {"Audioanalyse", "Audio fehlt", "Struktur", "Lesefehler"} and result.status == "Unsicher":
            LOG.warning("%s: %s (%s)", result.error_type, p, result.detail)
        elif "Nicht unterstützte oder ungültige Zeile" in result.detail:
            LOG.warning("Teilweise unterstütztes TXT-Format: %s (%s)", p, result.detail)
        results.append(result)
        work_seconds += time.monotonic() - started
        remaining = len(paths) - i - 1
        eta = work_seconds / (i + 1) * remaining if fresh or not remaining else None
        callback(i + 1, len(paths), eta, result)
    return results


def db_path(root: Path) -> Path:
    p = Path.home() / ".ultrastar_timing_inspector" / "cache.sqlite3"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def cache_get(root: Path, key: str):
    with closing(sqlite3.connect(db_path(root))) as db, db:
        db.execute("create table if not exists results (key text primary key, data text not null)")
        row = db.execute("select data from results where key=?", (key,)).fetchone()
    return Result(**json.loads(row[0])) if row else None


def cache_latest_for_path(root: Path, path: Path):
    """Return the most recently stored analysis for a chart, even when its files changed."""
    database = db_path(root)
    needle = json.dumps(str(Path(path).resolve()), ensure_ascii=True)[1:-1]
    with closing(sqlite3.connect(database)) as db:
        exists = db.execute("select 1 from sqlite_master where type='table' and name='results'").fetchone()
        if not exists:
            return None
        rows = db.execute("select data from results where instr(data, ?) > 0 order by rowid desc",
                          (needle,))
        for (raw,) in rows:
            try:
                result = Result(**json.loads(raw))
            except (TypeError, ValueError):
                continue
            if str(Path(result.path).resolve()) == str(Path(path).resolve()):
                return result
    return None


def cache_put(root: Path, key: str, result: Result):
    with closing(sqlite3.connect(db_path(root))) as db, db:
        db.execute("create table if not exists results (key text primary key, data text not null)")
        db.execute("insert or replace into results values (?,?)", (key, json.dumps(asdict(result), ensure_ascii=False)))


def report_priority(result: Result):
    global_issue = any(result.metrics.get(key, {}).get("state") == "auffällig" for key in METRICS[:2])
    local_hint = any(result.metrics.get(key, {}).get("state") == "Hinweis" for key in METRICS[2:])
    tier = 0 if global_issue else 1 if local_hint else 2 if result.status == "Fehlerhaft" else (
        3 if any(result.metrics.get(key, {}).get("state", "unsicher") == "unsicher" for key in METRICS[:2]) else 4)
    return tier, -abs(result.deviation_ms or 0), -result.confidence, result.artist.casefold(), result.title.casefold()


def export_report(results: list[Result], base: Path, complete: bool = True):
    import csv
    from html import escape

    ranked = sorted(results, key=report_priority)
    chosen = [r for r in ranked if report_priority(r)[0] <= 1][:15]
    fields = ["Interpret", "Titel", "Status", "Fehlertyp", "Abweichung (ms)", "Sicherheit", *METRICS, "Details", "TXT"]

    def metric_text(result, name):
        metric = result.metrics.get(name, {})
        text = metric.get("state", "unsicher")
        if metric.get("ms") is not None:
            text += f' · {metric["ms"]:+.0f} ms'
        if "uncertainty_ms" in metric:
            text += f' ± {metric["uncertainty_ms"]:.0f} ms · {metric["windows"]} Abschnitte'
        if "checked" in metric:
            text += f' · {metric["checked"]}/{metric["total"]} geprüft'
        if metric.get("confidence", 0):
            text += f' · Sicherheit {metric["confidence"]:.0%}'
        return text

    def cells(result):
        return [result.artist, result.title, result.status, result.error_type,
                "" if result.deviation_ms is None else f"{result.deviation_ms:+.0f}",
                f"{result.confidence:.0%}", *(metric_text(result, key) for key in METRICS),
                result.detail, result.path]

    mode = "Vollständiger Durchlauf" if complete else "Zwischenstand"
    for suffix, title, rows in (("", "Priorisierte Analyseergebnisse", ranked),
                                ("-top15", "Bis zu 15 Songs zur Hörprüfung", chosen)):
        target = base.with_name(base.name + suffix)
        with target.with_name(target.name + ".csv").open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file, delimiter=";")
            writer.writerow(fields)
            for item in rows:
                writer.writerow(cells(item))
        headings = fields + (["Hörstellen"] if suffix else [])
        table_rows = []
        for item in rows:
            row = "".join(f"<td>{escape(value)}</td>" for value in cells(item))
            if suffix:
                links = []
                for key in METRICS:
                    metric = item.metrics.get(key, {})
                    if metric.get("state") not in {"auffällig", "Hinweis"} or not item.audio or metric.get("position_ms") is None:
                        continue
                    start = max(0., metric["position_ms"]/1000 - 2)
                    url = Path(item.audio).as_uri() + f"#t={start:.3f}"
                    links.append(f'<a href="{escape(url, quote=True)}">{escape(key)} ab {start:.1f} s</a>')
                row += "<td>" + "<br>".join(links) + "</td>"
            table_rows.append("<tr>" + row + "</tr>")
        header = "".join(f"<th>{escape(name)}</th>" for name in headings)
        target.with_name(target.name + ".html").write_text(
            '<!doctype html><html lang="de"><meta charset="utf-8"><title>UltraStar Timing Inspector</title>'
            '<style>body{font:15px system-ui;margin:2rem;color:#172135}table{border-collapse:collapse}'
            'th,td{border:1px solid #d5dce7;padding:.45rem;vertical-align:top}th{background:#edf2f8}</style>'
            f"<h1>{title}</h1><p>{mode} · {len(rows)} Songs · Globale Fehler zuerst, danach lokale Hinweise.</p>"
            "<p>Ein lokaler Hinweis sollte vor jeder Korrektur gehört werden. Positive Abweichungen liegen später im Audio.</p>"
            f"<table><thead><tr>{header}</tr></thead><tbody>{''.join(table_rows)}</tbody></table></html>",
            encoding="utf-8")
