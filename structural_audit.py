from __future__ import annotations

"""Read-only structural audit of the original library's structural findings."""

import csv
import html
import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

APP_DATA = Path.home() / ".ultrastar_timing_inspector"
SOURCE_PHRASES = (
    "Notenüberschneidung",
    "Noten nicht chronologisch sortiert",
    "Ungültige Notenlänge",
    "Ungültiges BPM oder keine Noten",
)
NOTE_RE = re.compile(r'^([!-"$-~])\s+(\d+)\s+(\d+)\s+(-?\d+)\s+(.+)$')
VOICE_RE = re.compile(r"^P([0-9])$")
BREAK_RE = re.compile(r"^-\s+(\d+)$")
NUMBER_RE = re.compile(r"^\d+(?:[.,]\d+)?$")


@dataclass(frozen=True)
class NoteLine:
    line: int
    voice: int
    beat: int
    length: int
    kind: str
    text: str


@dataclass
class Audit:
    path: Path
    artist: str = ""
    title: str = ""
    kind: str = ""
    notes: list[NoteLine] = field(default_factory=list)
    findings: list[dict] = field(default_factory=list)
    core_metadata: dict = field(default_factory=dict)
    hash_before: str = ""
    hash_after: str = ""
    encoding: str = ""
    newline: str = ""
    final_newline: bool = False
    version: str = ""


def sha256(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def source_paths() -> list[Path]:
    db = APP_DATA / "cache.sqlite3"
    if not db.is_file():
        raise FileNotFoundError(f"Analyse-Cache fehlt: {db}")
    with sqlite3.connect(db) as con:
        rows = [json.loads(row[0]) for row in con.execute("SELECT data FROM results")]
    found = {}
    for row in rows:
        detail = row.get("detail", "")
        if any(phrase in detail for phrase in SOURCE_PHRASES):
            path = Path(row["path"])
            found[str(path.resolve()).casefold()] = path
    paths = sorted(found.values(), key=lambda p: str(p).casefold())
    if len(paths) != 21:
        raise ValueError(f"Erwartet wurden 21 eindeutige historische Strukturkandidaten, gefunden {len(paths)}")
    return paths


def add(a: Audit, category: str, line: int | str, detail: str, proposal: str, repairability: str,
        severity: str = "Prüfhinweis") -> None:
    label = f"{a.artist} — {a.title}".strip(" —") or a.path.name
    a.findings.append({
        "song": label,
        "path": str(a.path),
        "type": category,
        "line": str(line),
        "detail": detail,
        "proposal": proposal,
        "repairability": repairability,
        "severity": severity,
    })


def audit_path(path: Path) -> Audit:
    a = Audit(path=path)
    raw = path.read_bytes()
    a.hash_before = sha256(raw)
    try:
        text = raw.decode("utf-8-sig")
        a.encoding = "UTF-8" + (" mit BOM" if raw.startswith(b"\xef\xbb\xbf") else "")
    except UnicodeDecodeError:
        for encoding in ("utf-16", "cp1252", "latin-1"):
            try:
                text = raw.decode(encoding)
                a.encoding = encoding
                break
            except UnicodeDecodeError:
                continue
        else:
            add(a, "Nicht lesbare Kodierung", "—", "Datei nicht als Text dekodierbar.",
                "Kodierung aus verlässlicher Quelle bestimmen.", "Nein")
            a.kind = "Nicht lesbarer Text"
            a.hash_after = sha256(path.read_bytes())
            return a

    crlf_count = raw.count(b"\r\n")
    lf_count = raw.count(b"\n") - crlf_count
    cr_count = raw.count(b"\r") - crlf_count
    used_endings = [name for name, count in (("CRLF", crlf_count), ("LF", lf_count), ("CR", cr_count)) if count]
    a.newline = ", ".join(used_endings) if used_endings else "keine Zeilenumbrüche"
    if len(used_endings) > 1:
        add(a, "Gemischte Zeilenenden", "Dateiweit", f"Verwendet werden {a.newline}. Diese Zeilentrenner sind einzeln gültig.",
            "Keine Umwandlung nötig. Eine Vereinheitlichung wäre nur Formatkosmetik.", "Nicht erforderlich", "Ungewöhnlich, gültig")
    a.final_newline = raw.endswith((b"\n", b"\r"))
    lines = text.splitlines()
    headers: dict[str, list[tuple[int, str]]] = defaultdict(list)
    notes: list[NoteLine] = []
    breaks: list[tuple[int, int, int]] = []
    unparsed: list[tuple[int, str]] = []
    voice = 1
    body_started = False
    ended = False

    for line_no, line in enumerate(lines, 1):
        stripped = line.strip()
        if ended or not stripped:
            continue
        if stripped == "E":
            ended = True
            continue
        if not body_started and line.lstrip().startswith("#"):
            header = line.lstrip()[1:]
            if ":" in header:
                key, value = header.split(":", 1)
                headers[key.strip().upper()].append((line_no, value.strip()))
            else:
                unparsed.append((line_no, line))
            continue

        body_started = True
        voice_match = VOICE_RE.fullmatch(stripped)
        if voice_match:
            voice = int(voice_match.group(1))
            continue
        break_match = BREAK_RE.fullmatch(stripped)
        if break_match:
            breaks.append((line_no, voice, int(break_match.group(1))))
            continue
        note_match = NOTE_RE.fullmatch(line.lstrip())
        if note_match:
            notes.append(NoteLine(line_no, voice, int(note_match.group(2)), int(note_match.group(3)),
                                  note_match.group(1), note_match.group(5)))
        else:
            unparsed.append((line_no, line))

    a.artist = headers.get("ARTIST", [(0, "")])[0][1]
    a.title = headers.get("TITLE", [(0, "")])[0][1]
    a.version = headers.get("VERSION", [(0, "")])[0][1]
    a.notes = notes

    if not notes:
        if headers and not any(k in headers for k in ("ARTIST", "TITLE", "BPM", "MP3", "AUDIO")):
            a.kind = "Unvollständige Platzhalterdatei"
            add(a, "Keine UltraStar-Songdatei", "1–" + str(len(lines)),
                "Nur Cover-/Video-Referenzen, keine Kernmetadaten und keine Noten.",
                "Als Platzhalter aus dem Songscan ausschließen oder anhand einer verlässlichen Quelle vervollständigen.",
                "Nein")
        elif not headers:
            a.kind = "Textliste / Dokumentation"
            add(a, "Keine UltraStar-Songdatei", "1–" + str(len(lines)),
                "Die Datei enthält Fließtext bzw. eine Songliste und keinen UltraStar-Header oder Notenteil.",
                "Aus dem Songscan ausschließen. Keine Songdaten daraus ableiten.", "Nein")
        else:
            a.kind = "Unvollständige oder nicht unterstützte Datei"
            missing = [key for key in ("ARTIST", "TITLE", "BPM") if not headers.get(key)]
            add(a, "Fehlende Kernmetadaten / keine Noten", "1–" + str(len(lines)),
                "Keine Notenzeilen; fehlende Kernfelder: " + (", ".join(missing) or "Notenteil") + ".",
                "Nur mit einer autoritativen Songdatei vervollständigen.", "Nein", "Kandidat ist kein auswertbarer Chart")
        a.hash_after = sha256(path.read_bytes())
        return a

    a.kind = "UltraStar-Chart"
    for key in ("ARTIST", "TITLE", "BPM", "MP3", "AUDIO"):
        a.core_metadata[key] = headers.get(key, [])
    missing = [key for key in ("ARTIST", "TITLE", "BPM") if not headers.get(key)]
    if not headers.get("AUDIO") and not headers.get("MP3"):
        missing.append("MP3/AUDIO")
    if missing:
        add(a, "Fehlende Pflichtmetadaten", ",".join(missing),
            "Der Chart besitzt keine Werte für: " + ", ".join(missing) + ".",
            "Werte aus einer autoritativen Songquelle ergänzen.", "Nein", "Formatfehler")

    bpm = headers.get("BPM", [(0, "")])[0]
    if bpm[1] and not NUMBER_RE.fullmatch(bpm[1]):
        add(a, "Ungültiger BPM-Zeitwert", bpm[0], f"#BPM:{bpm[1]} entspricht nicht dem Zahlenformat.",
            "BPM aus einer verlässlichen Chart-/Audioquelle bestimmen.", "Nein", "Formatfehler")
    gap = headers.get("GAP", [(0, "")])[0]
    if gap[1].startswith("-") and NUMBER_RE.fullmatch(gap[1][1:]):
        add(a, "Negativer GAP-Wert (Legacy-Variante)", gap[0],
            f"#GAP:{gap[1]} ist im UltraStar-v1-Zahlenformat nicht vorgesehen, wird von älteren/anderen Playern aber teils akzeptiert.",
            "Unverändert lassen, bis das Verhalten des Zielplayers geprüft ist.", "Nein", "Kompatibilitätshinweis")
    elif gap[1] and not NUMBER_RE.fullmatch(gap[1]):
        add(a, "Ungültiger GAP-Zeitwert", gap[0], f"#GAP:{gap[1]} ist keine nichtnegative v1-Zahl.",
            "Wert nicht automatisch umdeuten. Bei negativem GAP nur nach Prüfung des Zielplayers eine kompatible Darstellung wählen.",
            "Nein", "Formatvariante / Kompatibilität")

    if a.version and not re.fullmatch(r"1\.\d+\.\d+", a.version):
        major = a.version.split(".", 1)[0]
        add(a, "Nicht unterstützte Formatversion", headers["VERSION"][0][0],
            f"#VERSION:{a.version}; diese Prüfung deckt Format v1 ab.",
            "Nicht automatisch umschreiben. Mit der passenden Formatversion prüfen.", "Nein", "Kompatibilitätshinweis")

    if headers.get("LANGUAGE"):
        ln, value = headers["LANGUAGE"][0]
        if value.casefold() == "de":
            add(a, "Metadatenvariante: LANGUAGE", ln,
                "#LANGUAGE:de verwendet einen ISO-639-1-Code; v1 beschreibt englische Sprachnamen nach ISO-639-2.",
                "Für v1 wäre „German“ naheliegend; vor Änderung Player-Kompatibilität prüfen.", "Nicht byte-/formatverlustfrei; keine automatische Reparatur", "Kompatibilitätshinweis")

    if a.version and not a.version.startswith("1."):
        pass
    # Ordering is explicitly a SHOULD in the v1 specification. Record each descent,
    # but do not label it an objectively invalid file.
    prior_by_voice: dict[int, NoteLine] = {}
    for note in notes:
        previous = prior_by_voice.get(note.voice)
        if previous and note.beat < previous.beat:
            add(a, "Nicht chronologische Notenreihenfolge", note.line,
                f"Beat fällt gegenüber Zeile {previous.line} von {previous.beat} auf {note.beat} (Stimme P{note.voice}).",
                "Noten nicht automatisch sortieren; bei Duettverdacht erst die beabsichtigte Stimmzuordnung klären.",
                "Nein; Reihenfolge/Voice-Zuordnung nicht eindeutig", "Formatempfehlung verletzt")
        prior_by_voice[note.voice] = note

    # Measure interval overlaps by beat rather than comparing adjacent file lines.
    # This avoids turning a backward section reset into hundreds of false overlaps.
    actual_overlaps: list[tuple[NoteLine, NoteLine]] = []
    by_voice: dict[int, list[NoteLine]] = defaultdict(list)
    for note in notes:
        by_voice[note.voice].append(note)
        if note.length == 0:
            add(a, "Null-Länge einer Note", note.line,
                f"Notenzeile hat Dauer 0 Beats (Start {note.beat}, Typ {note.kind}, Text {note.text!r}).",
                "Keine eindeutige Soll-Länge aus der Datei ableitbar.", "Nein; erfordert Original-/Editorreferenz", "Semantisch verdächtig")
        elif note.length < 0:
            add(a, "Negative Notenlänge", note.line, f"Dauer {note.length} Beats.",
                "Nicht automatisch ändern; ursprüngliche Dauer ist unbekannt.", "Nein", "Formatfehler")
    for voice_no, voice_notes in by_voice.items():
        ordered = sorted(voice_notes, key=lambda n: (n.beat, n.line))
        active: list[NoteLine] = []
        for note in ordered:
            active = [old for old in active if old.beat + old.length > note.beat]
            for old in active:
                actual_overlaps.append((old, note))
            active.append(note)
    if actual_overlaps:
        affected = sorted({line for pair in actual_overlaps for item in pair for line in (item.line,)})
        preview = "; ".join(f"{old.line}↔{new.line} (Beat {old.beat}–{old.beat + old.length} / {new.beat}–{new.beat + new.length})"
                             for old, new in actual_overlaps[:6])
        add(a, "Zeitliche Notenüberschneidung", ",".join(map(str, affected)),
            f"{len(actual_overlaps)} überlappende Notenpaare in der aktuell erkannten Stimme. Beispiele: {preview}. "
            "V1 formuliert „Noten sollen nicht überlappen“ als Empfehlung (SHOULD). Bei als Duett bezeichneten Dateien ohne Pn-Marker kann die Ein-Stimmen-Zählung die Ursache sein.",
            "Keine Längen kürzen und keine P2-Grenze einfügen, solange beabsichtigte Stimmen und Notenenden nicht belegt sind.",
            "Nein; nicht eindeutig", "Formatempfehlung / mögliche Voice-Zuordnung")

    # Phrase markers exactly at a note boundary are normal. Only strict interior is suspicious.
    for line_no, voice_no, beat in breaks:
        enclosing = [n for n in by_voice.get(voice_no, []) if n.beat < beat < n.beat + n.length]
        if enclosing:
            add(a, "End-of-phrase innerhalb einer Note", line_no,
                f"Marker bei Beat {beat} liegt innerhalb der Notenintervalle an Zeile(n) "
                + ",".join(str(n.line) for n in enclosing[:5]) + ".",
                "Marker nicht verschieben, solange die tatsächliche Silbengrenze nicht geprüft ist.",
                "Nein; Grenze nicht eindeutig", "Formatempfehlung verletzt")

    for line_no, line in unparsed:
        add(a, "Nicht lesbare Noten-/Strukturzeile", line_no, repr(line),
            "Originalzeile mit einem UltraStar-Editor prüfen; keine Inhalte ersetzen.", "Nein", "Formatfehler")

    # Duplicate headers have order/override semantics in player implementations.
    for key, values in headers.items():
        if key in {"ARTIST", "TITLE", "BPM", "GAP", "MP3", "AUDIO", "VERSION"} and len(values) > 1:
            add(a, "Doppelter Kernheader", ",".join(str(line) for line, _ in values),
                f"{key} kommt {len(values)} Mal vor.", "Nicht automatisch auswählen, welcher Wert gilt.", "Nein")
    a.hash_after = sha256(path.read_bytes())
    return a


def generate_report(output_dir: Path) -> tuple[Path, Path, list[Audit]]:
    audits = [audit_path(path) for path in source_paths()]
    if any(a.hash_before != a.hash_after for a in audits):
        raise RuntimeError("Eine Quelldatei hat sich während des ausschließlich lesenden Audits verändert.")
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "befunde.csv"
    html_path = output_dir / "bericht.html"
    fields = ["song", "path", "type", "line", "detail", "proposal", "repairability", "severity"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, delimiter=";")
        writer.writeheader()
        for a in audits:
            if not a.findings:
                a.findings.append({"song": f"{a.artist} — {a.title}".strip(" —"), "path": str(a.path),
                    "type": "Kein weiterer Strukturfehler", "line": "—", "detail": "Kein Befund in den geprüften Kategorien.",
                    "proposal": "Keine Änderung.", "repairability": "Nicht erforderlich", "severity": "Unauffällig"})
            writer.writerows(a.findings)
    counts = defaultdict(int)
    for a in audits:
        counts[a.kind] += 1
    source_export = Path.home() / "Desktop" / "analyse-export.csv"
    export_hash = sha256(source_export.read_bytes()) if source_export.is_file() else "nicht verfügbar"
    rows = []
    for a in audits:
        findings = a.findings or [{"type": "Kein weiterer Strukturfehler", "line": "—", "detail": "Kein Befund.",
                                   "proposal": "Keine Änderung.", "repairability": "Nicht erforderlich", "severity": "Unauffällig"}]
        blocks = "".join(
            "<tr>" + "".join(f"<td>{html.escape(str(item[k]))}</td>" for k in ("type", "line", "detail", "proposal", "repairability", "severity")) + "</tr>"
            for item in findings
        )
        rows.append(f"<section><h2>{html.escape(a.artist + ' — ' + a.title).strip(' —') or html.escape(a.path.name)}</h2>"
                    f"<p class=meta>{html.escape(a.kind)} · <a href='{html.escape(a.path.as_uri(), quote=True)}'>TXT öffnen</a> · SHA-256 {a.hash_before}</p>"
                    "<table><thead><tr><th>Fehlertyp</th><th>Zeile(n)</th><th>Befund</th><th>Vorschlag</th><th>Reparaturfähigkeit</th><th>Einordnung</th></tr></thead>"
                    f"<tbody>{blocks}</tbody></table></section>")
    html_path.write_text("""<!doctype html><html lang="de"><meta charset="utf-8"><title>UltraStar-Strukturprüfung</title>
<style>body{font:15px Segoe UI,Arial;margin:2rem auto;max-width:1450px;padding:0 1.2rem;color:#18212b}h1{margin-bottom:.2em}section{margin:2rem 0;padding:1rem;border:1px solid #ccd5de;border-radius:8px}table{border-collapse:collapse;width:100%;font-size:13px}th,td{border:1px solid #d5dce2;padding:.45rem;text-align:left;vertical-align:top}th{background:#edf2f6}.meta{color:#4a5865;overflow-wrap:anywhere}.summary{padding:1rem;background:#eef5f8;border-radius:8px}code{overflow-wrap:anywhere}</style>
<h1>Strukturprüfung der 21 historischen Kandidaten</h1>
<div class="summary"><p>Nur lesend geprüft. 21 unterschiedliche TXT-Dateien: """ +
        f"{counts['UltraStar-Chart']} echte UltraStar-Charts und {sum(v for k,v in counts.items() if k != 'UltraStar-Chart')} Listen-/Hinweis-/Platzhalterdateien. "
        "Es wurde keine Originaldatei geändert. Die 5 Nicht-Charts sind keine reparierbaren Songs.</p>"
        "<p>Die offizielle v1-Spezifikation stuft aufsteigende Notenreihenfolge und Nicht-Überlappung als „SHOULD“ ein. Das sind Empfehlungen und allein kein harter Syntaxfehler. „MUST“/Pflichtverletzungen werden separat markiert. „E“ beendet den Songbody; spätere Zeilen sind laut Spezifikation zu ignorieren.</p>"
        f"<p>Analysequelle: lokaler Cache mit den ursprünglichen Struktur-Befunden. CSV-Snapshot-SHA-256: {html.escape(export_hash)}. "
        f"Jede aktuelle TXT-Datei wurde vor/nach der Prüfung gehasht; alle {len(audits)} Hashpaare waren gleich. Zeilenangaben sind 1-basiert.</p></div>"
        + "".join(rows) + "<footer>Formatreferenz: <a href='https://github.com/UltraStar-Deluxe/format/blob/main/The%20UltraStar%20File%20Format%20(v1).md'>UltraStar File Format v1</a></footer></html>", encoding="utf-8")
    return html_path, csv_path, audits


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "struktur-bericht"
    html_path, csv_path, audits = generate_report(target)
    print(f"Charts: {sum(a.kind == 'UltraStar-Chart' for a in audits)}; Kandidaten gesamt: {len(audits)}")
    print(f"HTML: {html_path}\nCSV: {csv_path}")
    print(f"Originale unverändert: {sum(a.hash_before == a.hash_after for a in audits)}/{len(audits)}")
