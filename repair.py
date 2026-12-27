"""Read-only GAP verification and explicitly confirmed TXT transactions."""
from dataclasses import asdict, dataclass, replace
from hashlib import file_digest as hash_file, sha256
import json
import math
import os
from pathlib import Path
import re
import stat
from struct import pack, unpack
from tempfile import NamedTemporaryFile, TemporaryDirectory, mkdtemp

from audio_analysis import audio_features, measure
from core import parse_txt, structural_issues
from gap_validation import freeze_evidence, propose, verify
from drift_validation import propose_drift, uncharted_vocal_sections, verify_drift
from global_timing import DRIFT, GAP
from voice_structure import inspect_voice_structure

TOLERANCE = 200
VERSION = 1
DUET = "Duett"
MANUAL = "Manuell bestätigt"
HEADER_PREFIX = r"(?im)^(?:\ufeff|\xef\xbb\xbf)?[ \t]*#"


@dataclass(frozen=True)
class Plan:
    path: str
    title: str
    old_gap: float | None = None
    new_gap: int | None = None
    txt_hash: str = ""
    audio_path: str = ""
    audio_hash: str = ""
    verification: dict | None = None
    reason: str = ""
    version: int = VERSION
    kind: str = GAP
    old_bpm: float | None = None
    new_bpm: float | None = None
    combined: bool = False
    split_line: int | None = None
    p1_count: int = 0
    p2_count: int = 0
    overlap_before: int = 0
    overlap_after: int = 0
    phrase_before: int = 0
    phrase_after: int = 0
    p1_name: str = "Stimme 1"
    p2_name: str = "Stimme 2"
    p1_header_present: bool = False
    p2_header_present: bool = False
    manual_note_changes: int = 0
    manual_note_deletions: int = 0

    @property
    def accepted(self):
        common = bool(self.version == VERSION and self.verification and self.verification.get("accepted")
                      and not self.reason)
        if self.kind == DUET:
            return bool(common and self.split_line and self.p1_count > 0 and self.p2_count > 0
                        and self.p1_name.strip() and self.p2_name.strip())
        return bool(common and self.new_gap is not None
                    and (self.kind == GAP or (self.kind == DRIFT and self.old_bpm is not None
                                             and self.new_bpm is not None)))


def digest(data):
    return sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as file:
        return hash_file(file, "sha256").hexdigest()


def song_path(root, source):
    path = Path(source).resolve(strict=True)
    if path.suffix.casefold() != ".txt" or not path.is_relative_to(Path(root).resolve(strict=True)):
        raise ValueError("TXT liegt außerhalb des gewählten Songordners.")
    return path


def gap_bytes(raw, new_gap):
    return timing_header_bytes(raw, 'GAP', str(new_gap))


def timing_header_bytes(raw, tag, value):
    if tag not in {'GAP', 'BPM'} or not re.fullmatch(r'[-+]?\d+(?:[.,]\d+)?', value):
        raise ValueError('Ungültiger Timing-Header.')
    # Latin-1 is a byte-for-codepoint view here. UTF-16/32 require BOM-aware
    # decoding, with round-trip equality checked before replacing the number.
    encoding = "latin-1"
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        encoding = "utf-32-le" if raw[:1] == b"\xff" else "utf-32-be"
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16-le" if raw[:1] == b"\xff" else "utf-16-be"
    view = raw.decode(encoding)
    pattern = HEADER_PREFIX + tag + ":"
    matches = list(re.finditer(pattern + r"[ \t]*([-+]?\d+(?:[.,]\d+)?)[ \t]*\r?$", view))
    headers = re.findall(pattern, view)
    if len(headers) != 1 or len(matches) != 1 or view.encode(encoding) != raw:
        raise ValueError(f"Kein eindeutig und verlustfrei änderbarer {tag}-Header.")
    start, end = matches[0].span(1)
    return (view[:start] + value + view[end:]).encode(encoding)


def prepare(root, source, *, refresh_audio=False, kind=GAP, capture=None,
            p1_name="Stimme 1", p2_name="Stimme 2", evidence_audio=None):
    """Produce a confirmed or denied plan for one current song without writing it."""
    if kind == DUET:
        return prepare_duet(root, source, p1_name=p1_name, p2_name=p2_name,
                            evidence_audio=evidence_audio)
    path = Path(source)
    values = dict(path=str(path), title=path.stem, kind=kind)
    try:
        path = song_path(root, source)
        raw = path.read_bytes()
        original = parse_txt(path)
        values.update(path=str(path), title=f"{original.artist} – {original.title}",
                      old_gap=original.gap, old_bpm=original.bpm, txt_hash=digest(raw))
        if not original.audio or original.parse_warnings or structural_issues(original):
            return Plan(**values, reason="Audio fehlt oder TXT-Struktur ist nicht sicher reparierbar.")
        original.audio = original.audio.resolve(strict=True)
        values.update(audio_path=str(original.audio), audio_hash=file_digest(original.audio))
        # Also validate the replaceable field before any proposal is accepted.
        gap_bytes(raw, round(original.gap))
        features = audio_features(original.audio, refresh=refresh_audio)
        analysis = measure(original, features, TOLERANCE)
        timing = analysis["global_timing"]
        if len({note.voice for note in original.notes}) > 1 and not timing.get("correction_allowed"):
            return Plan(**values, reason="Die Stimmen bestätigen keine gemeinsame globale Korrektur.")
        values["combined"] = (timing.get(GAP, {}).get("state") == "auffällig"
                              and timing.get(DRIFT, {}).get("state") == "auffällig")
        evidence = freeze_evidence(original, analysis)
        if kind == DRIFT:
            transformation = propose_drift(original, evidence)
            if transformation is None:
                return Plan(**values, reason="Zu wenige unabhängige Anker für die Zeittransformation.")
            values.update(new_gap=transformation.gap, new_bpm=transformation.bpm)
            if transformation.gap < 0:
                return Plan(**values, reason="Der vorgeschlagene GAP ist negativ und wird für Drift nicht geschrieben.")
        elif kind == GAP:
            new_gap = propose(original, evidence)
            if new_gap is None:
                return Plan(**values, reason="Zu wenige unabhängige Korrekturanker.")
            values.update(new_gap=new_gap, new_bpm=original.bpm)
        else:
            raise ValueError("Unbekannter Reparaturtyp.")
        preview = Plan(**values)
        corrected_bytes = corrected_chart_bytes(raw, preview)
        with TemporaryDirectory(prefix="usi-timing-") as directory:
            chart = Path(directory) / "probe.txt"
            chart.write_bytes(corrected_bytes)
            corrected = parse_txt(chart)
        corrected.audio = original.audio
        _check_written_timing(corrected, preview)
        if kind == DRIFT:
            proof = verify_drift(original, corrected, evidence, analysis,
                                 uncharted=uncharted_vocal_sections(corrected, features), tolerance=TOLERANCE)
            if proof["accepted"]:
                post = measure(corrected, features, TOLERANCE)["global_timing"]
                proof["independent_refit"] = {key: post.get(key) for key in (GAP, DRIFT)}
                if any((post.get(key) or {}).get("state") != "im Toleranzbereich" for key in (GAP, DRIFT)):
                    proof["reasons"].append("Erneute vollständige Messung bestätigt nicht beide globalen Werte.")
                    proof["accepted"] = False
        else:
            proof = verify(original, corrected, evidence, analysis, TOLERANCE)
            if proof["accepted"] and timing.get("voices"):
                post = measure(corrected, features, TOLERANCE)["global_timing"]
                if (not post.get("correction_allowed") or any(
                        post.get(key, {}).get("state") != "im Toleranzbereich" for key in (GAP, DRIFT))):
                    proof["accepted"] = False
                    proof["reasons"].append("Die erneute Messung bestätigt nicht beide Stimmen nach der Korrektur.")
        proof.update(correction_anchors=len(evidence.correction), verification_anchors=len(evidence.validation))
        if digest(path.read_bytes()) != values["txt_hash"] or file_digest(original.audio) != values["audio_hash"]:
            return Plan(**values, reason="Dateien wurden während der Verifizierung geändert.")
        if capture is not None:
            capture.update(original=original, corrected=corrected, evidence=evidence)
        return Plan(**values, verification=proof)
    except Exception as error:
        return Plan(**values, reason=f"{type(error).__name__}: {error}")


def _voice_overlap_count(notes, voices):
    grouped = {}
    for note, voice in zip(notes, voices):
        grouped.setdefault(voice, []).append(note)
    count = 0
    for group in grouped.values():
        ordered = sorted(group, key=lambda note: (note.beat, note.line))
        active = []
        for note in ordered:
            active = [old for old in active if old.beat + old.length > note.beat]
            count += sum(note.beat < old.beat + old.length and note.beat + note.length > old.beat
                         for old in active)
            active.append(note)
    return count


def _voice_phrase_conflicts(song, voices, split_line=None):
    grouped = {}
    for note, voice in zip(song.notes or [], voices):
        grouped.setdefault(voice, []).append(note)
    conflicts = 0
    for line, parsed_voice, beat in getattr(song, "phrase_markers", ()):
        voice = (1 if line < split_line else 2) if split_line is not None else parsed_voice
        conflicts += any(note.beat < beat < note.beat + note.length for note in grouped.get(voice, ()))
    return conflicts


def _voice_headers(raw):
    from core import decode_txt

    text = decode_txt_from_bytes(raw)
    values = {1: [], 2: []}
    for line_number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped == "E":
            break
        if not stripped.startswith("#") or ":" not in stripped:
            if stripped:
                break
            continue
        key, value = stripped[1:].split(":", 1)
        key = key.strip().upper()
        if key in {"P1", "P2"}:
            values[int(key[1])].append((line_number, value.strip()))
    return values


def decode_txt_from_bytes(raw):
    for encoding in ("utf-8-sig", "utf-32", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("TXT-Kodierung kann für die Stimmheader nicht gelesen werden.")


def prepare_duet(root, source, *, p1_name="Stimme 1", p2_name="Stimme 2", evidence_audio=None):
    """Verify a suspected two-block duet without changing its source file."""
    path = Path(source)
    values = dict(path=str(path), title=path.stem, kind=DUET,
                  p1_name=p1_name or "", p2_name=p2_name or "")
    try:
        path = song_path(root, source)
        raw = path.read_bytes()
        original = parse_txt(path)
        values.update(path=str(path), title=f"{original.artist} – {original.title}",
                      old_gap=original.gap, old_bpm=original.bpm, txt_hash=digest(raw))
        voice_info = inspect_voice_structure(original)
        if voice_info.status != "vermutetes Duett" or voice_info.split_note_index is None:
            return Plan(**values, reason="Keine eindeutige vermutete Zwei-Block-Duettstruktur.")
        if original.parse_warnings:
            return Plan(**values, reason="Nicht lesbare Noten-/Strukturzeilen verhindern eine sichere Zuordnung.")
        if len(voice_info.note_voices) != len(original.notes or []):
            return Plan(**values, reason="Stimmzuordnung deckt nicht alle Noten ab.")

        name_headers = _voice_headers(raw)
        if any(len(name_headers[voice]) > 1 for voice in (1, 2)):
            return Plan(**values, reason="Doppelte #P1/#P2-Header sind nicht eindeutig.")
        p1_present, p2_present = bool(name_headers[1]), bool(name_headers[2])
        p1_existing = name_headers[1][0][1] if p1_present else ""
        p2_existing = name_headers[2][0][1] if p2_present else ""
        if (p1_present and not p1_existing) or (p2_present and not p2_existing):
            return Plan(**values, reason="Leerer vorhandener Stimmname wird nicht überschrieben.")
        p1_name = p1_existing if p1_present else (p1_name or "Stimme 1").strip()
        p2_name = p2_existing if p2_present else (p2_name or "Stimme 2").strip()
        if not p1_name or not p2_name:
            return Plan(**values, reason="Stimmbezeichnungen dürfen nicht leer sein.")

        if evidence_audio:
            reference = Path(evidence_audio).resolve(strict=True)
            if not original.audio or not original.audio.is_file() or file_digest(original.audio) != file_digest(reference):
                return Plan(**values, reason="Audio der Testkopie stimmt nicht mit dem bestätigten lokalen Referenzaudio überein.")
            original.audio = reference

        notes = original.notes or []
        split = voice_info.split_note_index
        before_voices = tuple(note.voice for note in notes)
        p1_count = split
        p2_count = len(notes) - split
        before_overlap = _voice_overlap_count(notes, before_voices)
        after_overlap = _voice_overlap_count(notes, voice_info.note_voices)
        before_phrase = _voice_phrase_conflicts(original, before_voices)
        after_phrase = _voice_phrase_conflicts(original, voice_info.note_voices, voice_info.split_line)
        current_issues = structural_issues(original, include_uncertain=False)
        temporal_issues = [issue for issue in current_issues
                           if issue in {"Notenüberschneidung", "Noten nicht chronologisch sortiert",
                                        "Phrasenmarker innerhalb einer Note", "Doppelte Phrasenmarker",
                                        "Ungültige Notenlänge", "Ungültige negative Notenposition"}]
        values.update(split_line=voice_info.split_line, p1_count=p1_count, p2_count=p2_count,
                      overlap_before=before_overlap, overlap_after=after_overlap,
                      phrase_before=before_phrase, phrase_after=after_phrase,
                      p1_name=p1_name, p2_name=p2_name,
                      p1_header_present=p1_present, p2_header_present=p2_present)
        reasons = []
        if p1_count < 2 or p2_count < 2:
            reasons.append("Beide Stimmblöcke müssen mindestens zwei Noten enthalten.")
        if after_overlap or after_phrase:
            reasons.append("Die vermutete Trennung beseitigt nicht alle stimminternen Konflikte.")
        if temporal_issues:
            reasons.append("Weitere Strukturfehler bleiben bestehen: " + ", ".join(temporal_issues))

        audio_evidence = None
        # A reset alone is insufficient. If the file contains no overlap/phrase evidence
        # that separation would resolve, require cached local text alignment for both blocks.
        has_structural_corroboration = before_overlap > 0 or before_phrase > 0
        if not has_structural_corroboration and not reasons:
            audio_evidence = _cached_duet_text_evidence(original, voice_info.note_voices)
            if not audio_evidence or not audio_evidence["accepted"]:
                reasons.append("Kein unabhängiger Konfliktbefund und unzureichende lokale Text-/Tonhöhenevidenz.")

        values["audio_path"] = str(original.audio.resolve()) if original.audio and original.audio.is_file() else ""
        values["audio_hash"] = file_digest(original.audio) if values["audio_path"] else ""
        proof = dict(accepted=not reasons, reasons=reasons,
                     before=dict(time_resets=1, overlap_pairs=before_overlap,
                                 phrase_marker_conflicts=before_phrase),
                     after=dict(time_resets=0, overlap_pairs=after_overlap,
                                phrase_marker_conflicts=after_phrase),
                     p1_notes=p1_count, p2_notes=p2_count,
                     split_line=voice_info.split_line,
                     corroboration="[DUET]-Titel, genau ein Rücksprung, zwei intern geordnete Blöcke, "
                                   "stimmbezogen konfliktfreie Struktur" if has_structural_corroboration
                                   else "Lokaler Text-/Tonhöhenabgleich beider Stimmblöcke",
                     audio_text_evidence=audio_evidence,
                     manual_confirmation_required=True)
        preview = Plan(**values, verification=proof,
                       reason="" if not reasons else " ".join(reasons))
        corrected = corrected_chart_bytes(raw, preview)
        with TemporaryDirectory(prefix="usi-duet-check-") as directory:
            temp_chart = Path(directory) / "probe.txt"
            temp_chart.write_bytes(corrected)
            parsed = parse_txt(temp_chart)
        _check_duet_written(original, parsed, preview)
        if digest(path.read_bytes()) != values["txt_hash"]:
            return Plan(**values, verification=proof, reason="TXT wurde während der Prüfung geändert.")
        return preview
    except Exception as error:
        return Plan(**values, reason=f"{type(error).__name__}: {error}")


def _cached_duet_text_evidence(song, note_voices):
    if not song.audio or not song.audio.is_file():
        return None
    from audio_analysis import VERSION as AUDIO_VERSION, audio_features, cache_root, fingerprint, measure
    key = sha256(f"{AUDIO_VERSION}|{fingerprint(song.audio)}".encode()).hexdigest()
    feature_path = cache_root() / f"{key}.npz"
    if not feature_path.is_file():
        return None
    from dataclasses import replace
    separated = replace(song, notes=[replace(note, voice=voice)
                                     for note, voice in zip(song.notes or [], note_voices)])
    features = audio_features(song.audio)  # Existing cache only; no refresh is requested.
    info = measure(separated, features, TOLERANCE)
    evidence = {}
    for voice in (1, 2):
        note_count = sum(note.voice == voice for note in separated.notes or [])
        anchors = [segment for segment in info["segments"]
                   if segment["voice"] == voice and segment["confidence"] >= .48]
        pitch = [segment for segment in anchors if segment["pitch_error"] is not None]
        evidence[str(voice)] = dict(note_count=note_count, anchors=len(anchors),
            coverage=len(anchors) / max(note_count, 1),
            median_score=float(__import__("statistics").median([a["confidence"] for a in anchors])) if anchors else 0.,
            pitch_checked=len(pitch),
            pitch_match=(sum(a["pitch_error"] <= 2 for a in pitch) / len(pitch) if pitch else None))
    accepted = all(evidence[str(v)]["coverage"] >= .35 and evidence[str(v)]["median_score"] >= .6
                   and evidence[str(v)]["pitch_match"] is not None and evidence[str(v)]["pitch_match"] >= .7
                   for v in (1, 2))
    return dict(accepted=accepted, device=str(features["device"].item()), voices=evidence,
                source="existing local Demucs/MMS feature cache")


def corrected_chart_bytes(raw, plan):
    if plan.kind == DUET:
        return duet_chart_bytes(raw, plan)
    if plan.kind == DRIFT:
        raw = timing_header_bytes(raw, "BPM", f"{plan.new_bpm:.6f}")
    return gap_bytes(raw, plan.new_gap)


def manual_timing_bytes(raw, gap, bpm, original):
    if not math.isfinite(gap) or not math.isfinite(bpm) or bpm <= 0:
        raise ValueError("GAP muss endlich und BPM muss größer als null sein.")
    if bpm != original.bpm:
        raw = timing_header_bytes(raw, "BPM", f"{bpm:.9f}".rstrip("0").rstrip("."))
    if gap != original.gap:
        value = f"{gap:.6f}".rstrip("0").rstrip(".")
        # Older charts may rely on the implicit GAP of zero.
        if not re.search(HEADER_PREFIX + "GAP:", decode_txt_from_bytes(raw)):
            raw = _insert_missing_gap(raw, value)
        else:
            raw = timing_header_bytes(raw, "GAP", value)
    return raw


def _insert_missing_gap(raw, value):
    for bom, encoding in ((b"\xff\xfe\x00\x00", "utf-32-le"),
                          (b"\x00\x00\xfe\xff", "utf-32-be"),
                          (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"),
                          (b"\xef\xbb\xbf", "utf-8"), (b"", "latin-1")):
        if raw.startswith(bom):
            payload = raw[len(bom):]
            view = payload.decode(encoding)
            match = re.search(r"\r\n|\n|\r", view)
            newline = match[0] if match else "\n"
            return bom + (f"#GAP:{value}{newline}").encode(encoding) + payload


def save_manual_timing(root, backup_root, source, expected_hash, gap, bpm, *, confirmed=False):
    if not confirmed:
        raise PermissionError("Manuelle Timing-Änderung wurde nicht bestätigt.")
    path = song_path(root, source)
    raw = path.read_bytes()
    if digest(raw) != expected_hash:
        raise ValueError("Die TXT wurde seit dem Öffnen geändert. Bitte öffne den Editor erneut.")
    original = parse_txt(path)
    corrected = manual_timing_bytes(raw, gap, bpm, original)
    if raw == corrected:
        return "Unverändert", "", None

    def check(chart):
        if (chart.bpm <= 0 or _note_signature(chart) != _note_signature(original)
                or [n.voice for n in chart.notes] != [n.voice for n in original.notes]
                or chart.voice_names != original.voice_names or chart.audio != original.audio
                or chart.parse_warnings != original.parse_warnings
                or not math.isclose(chart.bpm, bpm, rel_tol=0, abs_tol=5.1e-10)
                or not math.isclose(chart.gap, gap, rel_tol=0, abs_tol=5.1e-7)):
            raise ValueError("Nachprüfung der manuellen Timing-Werte fehlgeschlagen.")

    audio = original.audio
    plan = Plan(str(path), original.title, old_gap=original.gap, new_gap=gap,
                old_bpm=original.bpm, new_bpm=bpm, txt_hash=expected_hash, kind=MANUAL,
                audio_path=str(audio) if audio else "", audio_hash=file_digest(audio) if audio else "")
    return commit_chart(root, backup_root, path, raw, corrected, plan, check)


def manual_chart_bytes(raw, original, edited_notes, gap, bpm):
    """Apply manual note edits by original TXT line while preserving untouched bytes."""
    original_by_line = {note.line: note for note in original.notes or []}
    edited_by_line = {}
    for note, voice in edited_notes:
        if note.line not in original_by_line or note.line in edited_by_line:
            raise ValueError("Notenbearbeitung enthält eine unbekannte oder doppelte Zeilenzuordnung.")
        edited_by_line[note.line] = note

    if raw.startswith(b"\xff\xfe\x00\x00"):
        bom, encoding = raw[:4], "utf-32-le"
    elif raw.startswith(b"\x00\x00\xfe\xff"):
        bom, encoding = raw[:4], "utf-32-be"
    elif raw.startswith(b"\xff\xfe"):
        bom, encoding = raw[:2], "utf-16-le"
    elif raw.startswith(b"\xfe\xff"):
        bom, encoding = raw[:2], "utf-16-be"
    elif raw.startswith(b"\xef\xbb\xbf"):
        bom, encoding = raw[:3], "utf-8"
    else:
        bom = b""
        try:
            raw.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            encoding = "cp1252"
    content = raw[len(bom):].decode(encoding)
    note_line = re.compile(r"^([ \t]*)([^\s#])([ \t]+)(-?\d+)([ \t]+)(-?\d+)([ \t]+)(-?\d+)([ \t]*)(.*)$")
    output = []
    seen = set()
    for line_number, line in enumerate(content.splitlines(keepends=True), 1):
        note = edited_by_line.get(line_number)
        if line_number not in original_by_line:
            output.append(line)
            continue
        seen.add(line_number)
        if note is None:
            continue
        if note.length <= 0:
            raise ValueError(f"Notenzeile {line_number} hat eine ungültige Länge.")
        ending = ""
        body = line
        if body.endswith("\r\n"):
            body, ending = body[:-2], "\r\n"
        elif body.endswith(("\n", "\r")):
            body, ending = body[:-1], body[-1:]
        match = note_line.fullmatch(body)
        if not match:
            raise ValueError(f"Notenzeile {line_number} kann nicht verlustfrei bearbeitet werden.")
        if (note.kind, note.beat, note.length, note.pitch, note.text) == (
                original_by_line[line_number].kind, original_by_line[line_number].beat,
                original_by_line[line_number].length, original_by_line[line_number].pitch,
                original_by_line[line_number].text):
            output.append(line)
            continue
        indent, kind, sep1, _, sep2, _, sep3, _, sep_text, _ = match.groups()
        new_line = (f"{indent}{note.kind}{sep1}{note.beat}{sep2}{note.length}{sep3}{note.pitch}"
                    f"{sep_text}{note.text}{ending}")
        output.append(new_line)
    if seen != set(original_by_line):
        raise ValueError("TXT-Zeilennummern haben sich seit dem Einlesen geändert.")
    corrected = bom + "".join(output).encode(encoding)
    return manual_timing_bytes(corrected, gap, bpm, original)


def save_manual_chart(root, backup_root, source, expected_hash, gap, bpm, edited_notes, *, confirmed=False):
    if not confirmed:
        raise PermissionError("Manuelle Chart-Änderung wurde nicht bestätigt.")
    path = song_path(root, source)
    raw = path.read_bytes()
    if digest(raw) != expected_hash:
        raise ValueError("Die TXT wurde seit dem Öffnen geändert. Bitte öffne den Editor erneut.")
    original = parse_txt(path)
    edited_notes = tuple((replace(note), voice) for note, voice in edited_notes)
    corrected = manual_chart_bytes(raw, original, edited_notes, gap, bpm)
    if raw == corrected:
        return "Unverändert", "", None
    original_issues = set(structural_issues(original, include_uncertain=False))
    expected_notes = [(note.kind, note.beat, note.length, note.pitch, note.text, note.voice)
                      for note, _ in edited_notes]
    original_by_line = {note.line: note for note in original.notes or []}
    edited_by_line = {note.line: note for note, _ in edited_notes}
    note_changes = sum((note.kind, note.beat, note.length, note.pitch, note.text) !=
                       (original_by_line[line].kind, original_by_line[line].beat,
                        original_by_line[line].length, original_by_line[line].pitch,
                        original_by_line[line].text)
                       for line, note in edited_by_line.items())
    note_deletions = len(set(original_by_line) - set(edited_by_line))
    from voice_structure import inspect_voice_structure
    original_voice_info = inspect_voice_structure(original)
    original_overlaps = _voice_overlap_count(original.notes or [], original_voice_info.note_voices)

    def check(chart):
        actual_notes = [(note.kind, note.beat, note.length, note.pitch, note.text, note.voice)
                        for note in chart.notes or []]
        if actual_notes != expected_notes:
            raise ValueError("Notenpositionen, Längen, Tonhöhen, Texte oder Stimmen stimmen nach dem Schreiben nicht.")
        if ((chart.artist, chart.title, chart.audio, chart.voice_names) !=
                (original.artist, original.title, original.audio, original.voice_names)):
            raise ValueError("Metadaten oder Audioreferenz wurden unerwartet verändert.")
        if chart.parse_warnings and not set(chart.parse_warnings).issubset(set(original.parse_warnings)):
            raise ValueError("Die Änderung hat neue nicht lesbare TXT-Zeilen erzeugt.")
        voice_info = inspect_voice_structure(chart)
        if _voice_overlap_count(chart.notes or [], voice_info.note_voices) > original_overlaps:
            raise ValueError("Die Änderung hat zusätzliche stimminterne Notenüberlappungen erzeugt.")
        if not math.isclose(chart.bpm, bpm, rel_tol=0, abs_tol=5.1e-10):
            raise ValueError("BPM stimmt nach dem Schreiben nicht mit der Vorschau überein.")
        if not math.isclose(chart.gap, gap, rel_tol=0, abs_tol=5.1e-7):
            raise ValueError("GAP stimmt nach dem Schreiben nicht mit der Vorschau überein.")
        new_issues = set(structural_issues(chart, include_uncertain=False)) - original_issues
        if new_issues:
            raise ValueError("Die Änderung erzeugt neue Strukturprobleme: " + ", ".join(sorted(new_issues)))

    audio = original.audio
    plan = Plan(str(path), original.title, old_gap=original.gap, new_gap=gap,
                old_bpm=original.bpm, new_bpm=bpm, txt_hash=expected_hash, kind=MANUAL,
                audio_path=str(audio) if audio else "", audio_hash=file_digest(audio) if audio else "",
                manual_note_changes=note_changes, manual_note_deletions=note_deletions)
    return commit_chart(root, backup_root, path, raw, corrected, plan, check)


def _insert_text_lines(raw, lines_to_insert):
    """Insert ASCII UltraStar lines while preserving every original byte."""
    if raw.startswith(b"\xff\xfe\x00\x00"):
        encoding = "utf-32-le"
        bom = b"\xff\xfe\x00\x00"
        content = raw[4:].decode(encoding)
    elif raw.startswith(b"\x00\x00\xfe\xff"):
        encoding = "utf-32-be"
        bom = b"\x00\x00\xfe\xff"
        content = raw[4:].decode(encoding)
    elif raw.startswith(b"\xff\xfe"):
        encoding = "utf-16-le"
        bom = b"\xff\xfe"
        content = raw[2:].decode(encoding)
    elif raw.startswith(b"\xfe\xff"):
        encoding = "utf-16-be"
        bom = b"\xfe\xff"
        content = raw[2:].decode(encoding)
    elif raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8"
        bom = b"\xef\xbb\xbf"
        content = raw[3:].decode(encoding)
    else:
        bom = b""
        try:
            encoding = "utf-8"
            content = raw.decode(encoding)
        except UnicodeDecodeError:
            encoding = "cp1252"
            content = raw.decode(encoding)
    newline_match = re.search(r"\r\n|\n|\r", content)
    newline = newline_match.group(0) if newline_match else "\n"
    lines = content.splitlines(keepends=True)
    if not lines:
        raise ValueError("Leere TXT-Datei kann nicht als Duett ergänzt werden.")

    def line_text(line):
        return line.rstrip("\r\n")

    note_pattern = re.compile(r"^\s*[^\s#]\s+\d+\s+\d+\s+-?\d+(?:\s|$)")
    note_indices = [i for i, line in enumerate(lines) if note_pattern.match(line_text(line))]
    if not note_indices:
        raise ValueError("Keine Notenzeilen für die Stimmwechsel gefunden.")
    first_note = note_indices[0]
    split_index = lines_to_insert["split_line"] - 1
    if split_index < first_note or split_index >= len(lines) or not note_pattern.match(line_text(lines[split_index])):
        raise ValueError("Gespeicherte Trennstelle stimmt nicht mehr mit einer Notenzeile überein.")
    # Insert lower body line index first so the original split line stays stable.
    lines.insert(split_index, "P2" + newline)
    lines.insert(first_note, "P1" + newline)

    headers = []
    if not lines_to_insert["p1_header_present"]:
        headers.append(f"#P1:{lines_to_insert['p1_name']}{newline}")
    if not lines_to_insert["p2_header_present"]:
        headers.append(f"#P2:{lines_to_insert['p2_name']}{newline}")
    if headers:
        body_index = next((i for i, line in enumerate(lines)
                           if line_text(line).strip() and not line_text(line).lstrip().startswith("#")), None)
        if body_index is None:
            raise ValueError("Notenteil fehlt.")
        lines[body_index:body_index] = headers
    output = bom + "".join(lines).encode(encoding)
    if (output[len(bom):].decode(encoding).encode(encoding) != output[len(bom):]):
        raise ValueError("TXT-Kodierung konnte nicht bytegenau erhalten werden.")
    return output


def duet_chart_bytes(raw, plan):
    return _insert_text_lines(raw, dict(split_line=plan.split_line,
        p1_header_present=plan.p1_header_present, p2_header_present=plan.p2_header_present,
        p1_name=plan.p1_name, p2_name=plan.p2_name))


def _note_signature(song):
    return [(note.kind, note.beat, note.length, note.pitch, note.text) for note in song.notes or []]


def _check_duet_written(original, corrected, plan):
    from voice_structure import inspect_voice_structure

    info = inspect_voice_structure(corrected)
    if info.status != "explizit gekennzeichnet" or set(info.note_voices) != {1, 2}:
        raise ValueError("P1/P2-Stimmwechsel wurden beim erneuten Einlesen nicht erhalten.")
    if _note_signature(original) != _note_signature(corrected):
        raise ValueError("Noten-, Text-, Tonhöhen- oder Längeninhalt hat sich verändert.")
    if (sum(voice == 1 for voice in info.note_voices) != plan.p1_count
            or sum(voice == 2 for voice in info.note_voices) != plan.p2_count):
        raise ValueError("Notenzahl pro Stimme stimmt nicht mit der Vorschau überein.")
    if corrected.voice_names.get(1) != plan.p1_name or corrected.voice_names.get(2) != plan.p2_name:
        raise ValueError("Stimmnamen wurden nicht wie vorgesehen eingelesen.")
    if structural_issues(corrected, include_uncertain=False):
        raise ValueError("Strukturprüfung nach dem Schreiben ist nicht fehlerfrei.")


def _check_written_timing(chart, plan):
    if plan.kind == DUET:
        info = inspect_voice_structure(chart)
        if (info.status != "explizit gekennzeichnet" or
                sum(voice == 1 for voice in info.note_voices) != plan.p1_count or
                sum(voice == 2 for voice in info.note_voices) != plan.p2_count or
                chart.voice_names.get(1) != plan.p1_name or chart.voice_names.get(2) != plan.p2_name or
                structural_issues(chart, include_uncertain=False)):
            raise ValueError("Gespeicherte P1/P2-Stimmstruktur besteht die Nachprüfung nicht.")
        return
    if chart.gap != plan.new_gap or (plan.new_bpm is not None and chart.bpm != plan.new_bpm):
        raise ValueError("Geschriebene BPM/GAP stimmen nicht mit dem Vorschlag überein.")
    if plan.kind == DRIFT:
        # Simulate readers using single precision. Demand <1 ms error up to the last note.
        stored_bpm = unpack("f", pack("f", chart.bpm))[0]
        last_beat = max(abs(note.beat) + note.length for note in chart.notes)
        if (stored_bpm <= 0 or abs(15000 * last_beat * (1/stored_bpm - 1/chart.bpm)) >= 1):
            raise ValueError("BPM-Rundungsfehler erreicht mindestens 1 ms am Chartende.")


def reprepare(root, path, plan, *, refresh_audio=False):
    if plan.kind == DUET:
        return prepare(root, path, kind=DUET, p1_name=plan.p1_name, p2_name=plan.p2_name,
                       evidence_audio=plan.audio_path or None)
    if plan.kind == DRIFT:
        return prepare(root, path, refresh_audio=refresh_audio, kind=DRIFT)
    return prepare(root, path, refresh_audio=refresh_audio)


def atomic_write(path, data, mode=None):
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".usi-", delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if mode is not None:
            temporary.chmod(stat.S_IMODE(mode))
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def plans_from_file(path):
    if not path.exists():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {row["path"]: Plan(**row) for row in rows}


def save_plans(path, plans):
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps([asdict(p) for p in plans.values()], ensure_ascii=False, indent=2).encode("utf-8"))


def selected_plans(plans, selected_paths):
    return [plans[path] for path in dict.fromkeys(selected_paths)
            if path in plans and plans[path].accepted]


def _snapshot_matches(plan, path, raw):
    audio_ok = (not plan.audio_path or
                (Path(plan.audio_path).is_file() and file_digest(Path(plan.audio_path)) == plan.audio_hash))
    return digest(raw) == plan.txt_hash and audio_ok


def apply_plan(root, backup_root, plan, *, confirmed=False, dry_run=True):
    """Return status, detail, and any refreshed pending plan. Live writes require consent."""
    if not plan.accepted:
        return "Gesperrt", "Keine unabhängige Bestätigung.", None
    if not dry_run and not confirmed:
        raise PermissionError("Schreibende Reparatur wurde nicht bestätigt.")
    path = song_path(root, plan.path)
    raw = path.read_bytes()
    audio = Path(plan.audio_path) if plan.audio_path else None
    audio_changed = bool(audio and (not audio.is_file() or file_digest(audio) != plan.audio_hash))
    matches = digest(raw) == plan.txt_hash and not audio_changed
    # Rerun the same independent verification even for a saved approval.
    current = reprepare(root, path, plan, refresh_audio=audio_changed)
    if (not matches or current.txt_hash != plan.txt_hash or current.audio_hash != plan.audio_hash
            or current.audio_path != plan.audio_path or current.new_gap != plan.new_gap
            or current.kind != plan.kind
            or (plan.new_bpm is not None and current.new_bpm != plan.new_bpm)
            or (plan.kind == DUET and (current.split_line != plan.split_line
                or current.p1_name != plan.p1_name or current.p2_name != plan.p2_name
                or current.p1_header_present != plan.p1_header_present
                or current.p2_header_present != plan.p2_header_present))):
        return "Neu geprüft", "Dateistand oder Vorschlag geändert. Erneute Bestätigung erforderlich.", current
    if not current.accepted:
        return "Gesperrt", current.reason or " ".join(current.verification["reasons"]), current
    if dry_run:
        return "Dry-Run bestanden", "Verifiziert. Keine Datei geschrieben.", current

    corrected = corrected_chart_bytes(raw, current)
    return commit_chart(root, backup_root, path, raw, corrected, current,
                        lambda chart: _check_written_timing(chart, current))


def commit_chart(root, backup_root, path, raw, corrected, current, check):
    backup_root = Path(backup_root).resolve()
    if backup_root.is_relative_to(Path(root).resolve()):
        raise ValueError("Backup muss außerhalb der Songbibliothek liegen.")
    mode = path.stat().st_mode
    backup_root.mkdir(parents=True, exist_ok=True)
    prefix = {DUET: "duet-", MANUAL: "manual-"}.get(current.kind, "gap-")
    folder = Path(mkdtemp(prefix=prefix, dir=backup_root))
    atomic_write(folder/"original.txt", raw)
    record = dict(path=str(path), original_hash=digest(raw), corrected_hash=digest(corrected),
                  old_gap=current.old_gap, new_gap=current.new_gap, mode=mode,
                  kind=current.kind, old_bpm=current.old_bpm, new_bpm=current.new_bpm,
                  manual_note_changes=current.manual_note_changes,
                  manual_note_deletions=current.manual_note_deletions)
    atomic_write(folder/"manifest.json", json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))
    if (folder/"original.txt").read_bytes() != raw:
        raise OSError("Backup konnte nicht verifiziert werden.")
    if not _snapshot_matches(current, path, path.read_bytes()):
        if current.kind == MANUAL:
            return "Neu geprüft", "TXT oder Audio wurde vor dem Austausch geändert.", None
        return "Neu geprüft", "Datei wurde vor dem Austausch geändert. Erneute Bestätigung erforderlich.", reprepare(root, path, current, refresh_audio=True)

    atomic_write(path, corrected, mode)
    try:
        if path.read_bytes() != corrected:
            raise OSError("Kontrolle der gespeicherten TXT fehlgeschlagen.")
        check(parse_txt(path))
        if current.audio_path and file_digest(Path(current.audio_path)) != current.audio_hash:
            raise OSError("Audio hat sich während der Reparatur geändert.")
    except Exception as error:
        atomic_write(path, raw, mode)
        if path.read_bytes() != raw:
            raise OSError(f"Rücknahme fehlgeschlagen. Originalbackup unter {folder}") from error
        return "Zurückgesetzt", f"{error} Backup unter {folder}", None
    return "Repariert", str(folder), None


def backups_for(path, backup_root):
    for manifest in sorted(backup_root.glob("*-*/manifest.json"),
                           key=lambda p: p.stat().st_mtime_ns, reverse=True):
        try:
            record = json.loads(manifest.read_text(encoding="utf-8"))
            if Path(record["path"]) == Path(path).resolve():
                yield manifest, record
        except (OSError, ValueError, KeyError):
            continue


def restore(root, manifest, *, confirmed=False):
    if not confirmed:
        raise PermissionError("Wiederherstellung wurde nicht bestätigt.")
    record = json.loads(manifest.read_text(encoding="utf-8"))
    path = song_path(root, record["path"])
    raw = (manifest.parent/"original.txt").read_bytes()
    if digest(raw) != record["original_hash"]:
        raise ValueError("Backup stimmt nicht mit seinem Prüfwert überein.")
    if digest(path.read_bytes()) != record["corrected_hash"]:
        raise ValueError("Die aktuelle TXT entspricht nicht der zugehörigen Reparatur.")
    atomic_write(path, raw, record["mode"])
    if path.read_bytes() != raw:
        raise OSError("Wiederherstellung konnte nicht verifiziert werden.")
