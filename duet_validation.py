from __future__ import annotations

"""Validate suspected two-block duets using cached audio features and temp TXT copies."""

import csv
import hashlib
import html
import json
import re
import statistics
import tempfile
import time
from dataclasses import replace
from pathlib import Path

from audio_analysis import VERSION, audio_features, cache_root, fingerprint, measure
from core import parse_txt, structural_issues
from structural_audit import sha256, source_paths
from voice_structure import inspect_voice_structure

VOICE_SWITCH = re.compile(r"^\s*P\s*[1-9]\s*$")
NOTE_LINE = re.compile(r"^\s*[:*RFG!]\s+\d+\s+\d+\s+-?\d+(?:\s|$)")
TEMPORAL_ISSUES = {"Notenüberschneidung", "Noten nicht chronologisch sortiert", "Phrasenmarker innerhalb einer Note"}


def interval_overlap_count(notes, note_voices):
    groups = {}
    for note, voice in zip(notes, note_voices):
        groups.setdefault(voice, []).append(note)
    total = 0
    for group in groups.values():
        ordered = sorted(group, key=lambda n: (n.beat, n.line))
        active = []
        for note in ordered:
            active = [old for old in active if old.beat + old.length > note.beat]
            total += sum(note.beat < old.beat + old.length and note.beat + note.length > old.beat
                         for old in active)
            active.append(note)
    return total


def phrase_inside_count(song, note_voices):
    by_voice = {}
    for note, voice in zip(song.notes or [], note_voices):
        by_voice.setdefault(voice, []).append(note)
    return sum(any(note.beat < beat < note.beat + note.length for note in by_voice.get(voice, ()))
               for _, voice, beat in getattr(song, "phrase_markers", ()))


def cached_feature_path(audio: Path) -> Path:
    return cache_root() / (hashlib.sha256(f"{VERSION}|{fingerprint(audio)}".encode()).hexdigest() + ".npz")


def install_temp_voice_markers(original_path: Path, destination: Path, split_line: int) -> None:
    original_text = original_path.read_text(encoding="utf-8-sig")
    newline = "\r\n" if "\r\n" in original_text else "\n"
    lines = original_text.splitlines(keepends=True)
    note_line_indexes = [index for index, line in enumerate(lines) if NOTE_LINE.match(line.rstrip("\r\n"))]
    if not note_line_indexes:
        raise ValueError(f"Keine Notenzeilen in {original_path}")
    split_index = next((index for index in note_line_indexes
                        if len("".join(lines[:index]).splitlines()) + 1 == split_line), None)
    if split_index is None:
        raise ValueError(f"Splitzeile {split_line} fehlt in {original_path}")
    lines.insert(split_index, "P2" + newline)
    first_note_index = note_line_indexes[0]
    if split_index <= first_note_index:
        raise ValueError("Split liegt vor dem ersten Notenblock")
    lines.insert(first_note_index, "P1" + newline)
    destination.write_text("".join(lines), encoding="utf-8", newline="")


def voice_audio_summary(info: dict, song, voice: int) -> dict:
    notes = [note for note in song.notes or [] if note.voice == voice]
    segments = [segment for segment in info.get("segments", []) if segment["voice"] == voice]
    supported = [segment for segment in segments if segment["confidence"] >= .48]
    pitched = [segment for segment in supported if segment["pitch_error"] is not None]
    return {
        "notes": len(notes),
        "ctc_anchors": len(supported),
        "ctc_anchor_coverage": round(len(supported) / max(len(notes), 1), 3),
        "median_ctc_score": round(statistics.median([s["confidence"] for s in supported]), 3) if supported else 0,
        "pitch_checked_anchors": len(pitched),
        "pitch_match_rate": round(sum(s["pitch_error"] <= 2 for s in pitched) / len(pitched), 3) if pitched else None,
    }


def validate(root: Path, outdir: Path) -> dict:
    candidates = []
    for path in source_paths():
        song = parse_txt(path)
        if "[DUET]" in (song.title or "").upper():
            candidates.append((path, song))
    if len(candidates) != 7:
        raise ValueError(f"Erwartet 7 markierte Kandidaten, gefunden {len(candidates)}")

    records = []
    all_before_overlap = all_after_overlap = 0
    all_before_phrases = all_after_phrases = 0
    all_before_resets = all_after_resets = 0
    unchanged = 0
    with tempfile.TemporaryDirectory(prefix="usi_duet_validation_") as temp_dir:
        temp_root = Path(temp_dir)
        for number, (path, original) in enumerate(candidates, 1):
            before_hash = sha256(path.read_bytes())
            resets = []
            previous = None
            for index, note in enumerate(original.notes or []):
                if previous is not None and note.beat < previous:
                    resets.append(index)
                previous = note.beat
            if len(resets) != 1:
                raise ValueError(f"{original.title}: genau ein Zeitrücksprung erwartet, gefunden {len(resets)}")
            split_index = resets[0]
            inferred = inspect_voice_structure(original)
            if inferred.status != "vermutetes Duett" or inferred.split_note_index != split_index:
                raise ValueError(f"{original.title}: konservative Duetterkennung schlägt fehl")

            flat_voices = tuple(note.voice for note in original.notes or [])
            before_overlap = interval_overlap_count(original.notes or [], flat_voices)
            before_phrases = phrase_inside_count(original, flat_voices)
            split_line = original.notes[split_index].line
            copy_path = temp_root / f"candidate_{number:02d}.txt"
            install_temp_voice_markers(path, copy_path, split_line)
            split_song = parse_txt(copy_path)
            split_song = replace(split_song, audio=original.audio)
            explicit = inspect_voice_structure(split_song)
            if explicit.status != "explizit gekennzeichnet" or set(explicit.note_voices) != {1, 2}:
                raise ValueError(f"{original.title}: temporäre P1/P2-Markierungen wurden nicht gelesen")
            after_overlap = interval_overlap_count(split_song.notes or [], explicit.note_voices)
            after_phrases = phrase_inside_count(split_song, explicit.note_voices)
            after_issues = structural_issues(split_song, include_uncertain=False)
            temporal_after = [issue for issue in after_issues if issue in TEMPORAL_ISSUES]
            if temporal_after or after_overlap or after_phrases:
                raise ValueError(f"{original.title}: stimmbezogene Zeitstruktur bleibt fehlerhaft: {temporal_after}")

            feature_path = cached_feature_path(original.audio) if original.audio else None
            if not feature_path or not feature_path.is_file():
                raise FileNotFoundError(f"Vorhandener Audio-Cache fehlt: {original.title}")
            # audio_features returns the existing NPZ. It never refreshes this cache here.
            features = audio_features(original.audio)
            started = time.perf_counter()
            alignment = measure(split_song, features, 200)
            align_elapsed = time.perf_counter() - started
            voices = {str(voice): voice_audio_summary(alignment, split_song, voice) for voice in (1, 2)}

            after_hash = sha256(path.read_bytes())
            if before_hash != after_hash:
                raise RuntimeError(f"Originaldatei verändert: {path}")
            unchanged += 1
            all_before_overlap += before_overlap
            all_after_overlap += after_overlap
            all_before_phrases += before_phrases
            all_after_phrases += after_phrases
            all_before_resets += len(resets)
            all_after_resets += len({
                i for i in range(1, len(split_song.notes or []))
                if split_song.notes[i].voice == split_song.notes[i - 1].voice
                and split_song.notes[i].beat < split_song.notes[i - 1].beat
            })
            records.append({
                "artist": original.artist,
                "title": original.title,
                "path": str(path),
                "status": inferred.status,
                "split_line": split_line,
                "notes_p1": split_index,
                "notes_p2": len(original.notes or []) - split_index,
                "before_time_reversals": len(resets),
                "after_time_reversals": all_after_resets,
                "before_overlap_pairs": before_overlap,
                "after_overlap_pairs": after_overlap,
                "before_phrase_markers_inside_other_note": before_phrases,
                "after_phrase_markers_inside_same_voice_note": after_phrases,
                "missing_voice_name_headers_in_temp_copy": list(explicit.metadata_issues),
                "cached_audio_feature_file": str(feature_path),
                "cached_device": str(features["device"].item()),
                "alignment_seconds": round(align_elapsed, 2),
                "audio_text_pitch_evidence": voices,
                "audio_identity_limit": "CTC/Text und Tonhöhenindikatoren können fehlende P1/P2-Markierungen stützen, beweisen aber die Identität einzelner Sänger nicht.",
                "original_sha256": before_hash,
            })

    chart_paths = [path for path in source_paths() if parse_txt(path).notes]
    remaining = []
    for path in chart_paths:
        song = parse_txt(path)
        issues = structural_issues(song, include_uncertain=False)
        if issues:
            remaining.append({"title": song.title or path.name, "path": str(path), "issues": issues})

    result = {
        "candidate_count": len(records),
        "unchanged_original_count": unchanged,
        "before": {"time_resets": all_before_resets, "overlap_pairs": all_before_overlap,
                   "phrase_markers_inside_another_note": all_before_phrases},
        "after": {"time_resets_within_voice": all_after_resets, "overlap_pairs_within_voice": all_after_overlap,
                  "phrase_markers_inside_same_voice_note": all_after_phrases},
        "remaining_structural_findings_in_21_candidates": remaining,
        "non_chart_files_excluded_by_discover": len(source_paths()) - len(chart_paths),
        "records": records,
        "scope": "Seven [DUET] TXT files; existing Demucs/MMS NPZ features reused. No refresh or full library audio scan.",
        "specification_note": "P1/P2 body markers support two voices. UltraStar v1 also requires #P1/#P2 name headers. Temporary copies only add body markers because singer names were not inferred or invented.",
    }
    outdir.mkdir(parents=True, exist_ok=True)
    json_path = outdir / "messwerte.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    csv_path = outdir / "stimmen.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["Interpret", "Titel", "Split-Zeile", "P1-Noten", "P2-Noten", "Überschneidungen vorher", "nachher", "Phrasenmarker vorher", "nachher", "P1 CTC-Abdeckung", "P2 CTC-Abdeckung", "Audio-Identitätsaussage"])
        for item in records:
            writer.writerow([item["artist"], item["title"], item["split_line"], item["notes_p1"], item["notes_p2"],
                item["before_overlap_pairs"], item["after_overlap_pairs"],
                item["before_phrase_markers_inside_other_note"], item["after_phrase_markers_inside_same_voice_note"],
                item["audio_text_pitch_evidence"]["1"]["ctc_anchor_coverage"],
                item["audio_text_pitch_evidence"]["2"]["ctc_anchor_coverage"],
                "Text-/Pitch-Hinweis; Sängeridentität nicht bewiesen"])

    song_rows = []
    for item in records:
        evidence = item["audio_text_pitch_evidence"]
        voice_cells = []
        for v in ("1", "2"):
            d = evidence[v]
            pitch = "—" if d["pitch_match_rate"] is None else f'{d["pitch_match_rate"]:.0%}'
            voice_cells.append(f"P{v}: {d['ctc_anchors']}/{d['notes']} CTC-Anker ({d['ctc_anchor_coverage']:.0%}), "
                               f"mittlerer Score {d['median_ctc_score']:.2f}, Tonhöhenpassung {pitch}")
        song_rows.append("<tr>" + "".join(f"<td>{html.escape(str(value))}</td>" for value in (
            item["artist"] + " — " + item["title"], item["split_line"], item["before_overlap_pairs"],
            item["after_overlap_pairs"], item["before_phrase_markers_inside_other_note"],
            item["after_phrase_markers_inside_same_voice_note"], "<br>".join(voice_cells))) + "</tr>")
    # Render line breaks in the evidence column without interpolating untrusted text.
    rendered = "".join(song_rows).replace("&lt;br&gt;", "<br>")
    html_path = outdir / "bericht.html"
    html_path.write_text(
        "<!doctype html><html lang='de'><meta charset='utf-8'><title>Duett-Strukturprüfung</title>"
        "<style>body{font:15px Segoe UI,Arial;max-width:1450px;margin:2rem auto;padding:0 1rem;color:#1c2733}"
        "table{border-collapse:collapse;width:100%}td,th{border:1px solid #d5dce2;padding:.45rem;vertical-align:top}"
        "th{background:#edf2f6}.summary{padding:1rem;background:#eef5f8;border-radius:8px}</style>"
        "<h1>Duett-Erkennung – temporärer Pilot</h1>"
        f"<div class='summary'><p>Vorher: {all_before_resets} Rücksprünge, {all_before_overlap} Notenüberschneidungen und "
        f"{all_before_phrases} Phrasenmarker-Konflikte in den sieben flach ausgewerteten Dateien.</p>"
        f"<p>Nach P1/P2-Gruppierung: {all_after_resets} Rücksprünge innerhalb einer Stimme, {all_after_overlap} "
        f"Überschneidungen innerhalb einer Stimme und {all_after_phrases} Phrasenmarker-Konflikte. "
        f"{unchanged}/{unchanged} Originale bytegenau unverändert.</p>"
        "<p>Die Dateistruktur stützt sieben vermutete Duette. Die vorhandenen CTC-/Tonhöhenwerte geben je Song unterschiedlich starke Hinweise, "
        "belegen aber keine Sängeridentität. Die temporären Kopien enthielten nur P1/P2-Bodymarker. Für v1-konforme Duette wären zusätzlich #P1/#P2-Stimmnamen nötig. Diese wurden nicht ergänzt oder geraten.</p>"
        f"<p>{len(remaining)} weitere Charts in der 21-Dateien-Kandidatenmenge behalten echte Strukturhinweise; die fünf Nicht-Charts werden aus der normalen Analyse ausgeschlossen. "
        "Die Audiofeatures stammen aus vorhandenen lokalen Caches. Keine vollständige Bibliotheksanalyse.</p></div>"
        "<table><thead><tr><th>Song</th><th>P2-Split-Zeile</th><th>Overlap vorher</th><th>nachher</th><th>Phrasenmarker vorher</th><th>nachher</th><th>Lokale Audiohinweise pro Stimme</th></tr></thead>"
        f"<tbody>{rendered}</tbody></table></html>", encoding="utf-8")
    return result


if __name__ == "__main__":
    library = Path(__file__).resolve().parents[1] / "songs"
    output = Path(__file__).resolve().parent / "duett-bericht"
    result = validate(library, output)
    print(json.dumps({key: result[key] for key in (
        "candidate_count", "unchanged_original_count", "before", "after",
        "non_chart_files_excluded_by_discover", "remaining_structural_findings_in_21_candidates")},
        ensure_ascii=False, indent=2))
    print(f"HTML: {output / 'bericht.html'}\nCSV: {output / 'stimmen.csv'}")
