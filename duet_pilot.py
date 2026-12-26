from __future__ import annotations

import json
from html import escape
import re
import shutil
import tempfile
from pathlib import Path

from core import parse_txt
from repair import DUET, apply_plan, backups_for, corrected_chart_bytes, digest, prepare, restore
from structural_audit import source_paths


def signature(song):
    return [(n.kind, n.beat, n.length, n.pitch, n.text) for n in song.notes or []]


def clean_name(value):
    return re.sub(r"[<>:\"/\\|?*]", "_", value).strip(" .")


def run(output: Path):
    library = Path(__file__).resolve().parents[1] / "songs"
    targets = {"Summer Wine [DUET]", "Für immer jung [DUET]"}
    songs = [(path, parse_txt(path)) for path in source_paths()]
    songs = [(path, song) for path, song in songs if song.title in targets]
    if {song.title for _, song in songs} != targets:
        raise ValueError("Die beiden gewünschten Pilotcharts wurden nicht eindeutig gefunden.")
    output.mkdir(parents=True, exist_ok=True)
    test_root = output / "testversionen"
    test_root.mkdir(parents=True, exist_ok=True)
    reports = []

    with tempfile.TemporaryDirectory(prefix="usi-duet-tx-") as temp_dir:
        temp_base = Path(temp_dir)
        for original_path, original_song in songs:
            if not original_song.audio or not original_song.audio.is_file():
                raise FileNotFoundError(f"Audio fehlt: {original_song.title}")
            original_hash = digest(original_path.read_bytes())
            audio_hash = digest(original_song.audio.read_bytes())
            initial_plan = prepare(library, original_path, kind=DUET)
            if not initial_plan.accepted:
                raise ValueError(f"Pilotfreigabe gesperrt: {original_song.title}: {initial_plan.reason}")

            temp_song_dir = temp_base / clean_name(original_song.title)
            temp_song_dir.mkdir(parents=True)
            temp_chart = temp_song_dir / original_path.name
            temp_audio = temp_song_dir / original_song.audio.name
            shutil.copy2(original_path, temp_chart)
            shutil.copy2(original_song.audio, temp_audio)
            temp_original = temp_chart.read_bytes()
            temp_original_hash = digest(temp_original)
            plan = prepare(temp_base, temp_chart, kind=DUET,
                           p1_name=initial_plan.p1_name, p2_name=initial_plan.p2_name,
                           evidence_audio=original_song.audio)
            if not plan.accepted:
                raise ValueError(f"Temporäre Verifizierung gesperrt: {original_song.title}: {plan.reason}")
            expected = corrected_chart_bytes(temp_original, plan)
            backup_root = temp_base.parent / f"{temp_base.name}-{clean_name(original_song.title)}-backups"
            dry_status, _, _ = apply_plan(temp_base, backup_root, plan, dry_run=True)
            if dry_status != "Dry-Run bestanden" or temp_chart.read_bytes() != temp_original or backup_root.exists():
                raise AssertionError(f"Dry-Run-Prüfung fehlgeschlagen: {original_song.title}; status={dry_status}; "
                                     f"TXT unverändert={temp_chart.read_bytes() == temp_original}; "
                                     f"Backupordner vorhanden={backup_root.exists()}")

            write_status, folder, _ = apply_plan(temp_base, backup_root, plan,
                                                 confirmed=True, dry_run=False)
            if write_status != "Repariert" or temp_chart.read_bytes() != expected:
                raise AssertionError(f"Temporäre Reparatur fehlgeschlagen: {original_song.title} / {write_status}")
            rewritten = parse_txt(temp_chart)
            if signature(rewritten) != signature(parse_txt(original_path)):
                raise AssertionError(f"Noteninhalt änderte sich: {original_song.title}")
            if rewritten.voice_names != {1: plan.p1_name, 2: plan.p2_name}:
                raise AssertionError(f"Stimmnamen wurden nicht korrekt eingelesen: {original_song.title}")
            if [note.voice for note in rewritten.notes] != ([1] * plan.p1_count + [2] * plan.p2_count):
                raise AssertionError(f"Nicht alle Noten wurden einer Stimme zugeordnet: {original_song.title}")
            if temp_audio.read_bytes() != original_song.audio.read_bytes():
                raise AssertionError(f"Temporäres Audio wurde verändert: {original_song.title}")
            manifest = next(backups_for(temp_chart, backup_root))[0]
            if (manifest.parent / "original.txt").read_bytes() != temp_original:
                raise AssertionError(f"Backup stimmt nicht bytegenau: {original_song.title}")
            restore(temp_base, manifest, confirmed=True)
            if temp_chart.read_bytes() != temp_original:
                raise AssertionError(f"Wiederherstellung fehlgeschlagen: {original_song.title}")

            # Deliver a separate corrected TXT plus its local audio for the user's app check.
            deliver_dir = test_root / clean_name(f"{original_song.artist} - {original_song.title}")
            deliver_dir.mkdir(parents=True, exist_ok=True)
            deliver_chart = deliver_dir / original_path.name
            deliver_audio = deliver_dir / original_song.audio.name
            deliver_chart.write_bytes(expected)
            shutil.copy2(original_song.audio, deliver_audio)
            delivered = parse_txt(deliver_chart)
            if signature(delivered) != signature(parse_txt(original_path)):
                raise AssertionError(f"Gelieferte Testversion änderte Noten: {original_song.title}")
            if delivered.voice_names != {1: plan.p1_name, 2: plan.p2_name}:
                raise AssertionError(f"Gelieferte Stimmheader fehlen: {original_song.title}")
            if (digest(original_path.read_bytes()) != original_hash
                    or digest(original_song.audio.read_bytes()) != audio_hash):
                raise AssertionError(f"Originaldatei verändert: {original_song.title}")
            reports.append({
                "artist": original_song.artist,
                "title": original_song.title,
                "original_path": str(original_path),
                "original_sha256_before_after_equal": True,
                "audio_sha256_before_after_equal": True,
                "split_line": plan.split_line,
                "p1_count": plan.p1_count,
                "p2_count": plan.p2_count,
                "overlap_before_after": [plan.overlap_before, plan.overlap_after],
                "phrase_conflict_before_after": [plan.phrase_before, plan.phrase_after],
                "dry_run": dry_status,
                "temporary_repair": write_status,
                "restore": "bytegenau erfolgreich",
                "only_expected_insertions": expected == corrected_chart_bytes(temp_original, plan),
                "corrected_txt_sha256": digest(expected),
                "test_copy_txt": str(deliver_chart),
                "test_copy_audio": str(deliver_audio),
                "voice_names": {"P1": plan.p1_name, "P2": plan.p2_name},
                "audio_text_evidence": (plan.verification or {}).get("audio_text_evidence"),
            })

    (output / "pilot-reparatur.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    rows = []
    for row in reports:
        relative = Path(row["test_copy_txt"]).relative_to(output)
        rows.append("<tr>" + "".join(f"<td>{escape(str(value))}</td>" for value in (
            row["artist"] + " – " + row["title"], f'Zeile {row["split_line"]}',
            f'{row["p1_count"]} / {row["p2_count"]}',
            f'{row["overlap_before_after"][0]} → {row["overlap_before_after"][1]}',
            f'{row["phrase_conflict_before_after"][0]} → {row["phrase_conflict_before_after"][1]}',
            row["dry_run"], row["temporary_repair"], row["restore"])) +
            f'<td><a href="{escape(relative.as_posix())}">TXT-Testkopie</a></td></tr>')
    html = """<!doctype html><html lang="de"><meta charset="utf-8"><title>Duett-Pilot</title>
<style>body{font:16px system-ui;max-width:1100px;margin:2em auto}table{border-collapse:collapse;width:100%}
th,td{border:1px solid #bbb;padding:.55em;text-align:left}th{background:#eee}</style>
<h1>Duett-Reparatur · temporärer Pilot</h1>
<p>Beide Charts wurden nur in temporären Kopien verändert. Dry-Run, vollständige Reparatur,
erneutes Einlesen und bytegenaue Rücksicherung waren erfolgreich. Original-TXT und Original-Audio
haben unveränderte SHA-256-Prüfsummen. Angefasst wurden in den Testkopien nur die erforderlichen
#P1/#P2-Namensheader sowie P1/P2-Stimmwechsel.</p>
<table><thead><tr><th>Song</th><th>Trennstelle</th><th>Noten P1/P2</th><th>Überschneidungen vor/nach</th>
<th>Phrasenkonflikte vor/nach</th><th>Dry-Run</th><th>Schreibtest</th><th>Wiederherstellung</th><th>Testversion</th></tr></thead>
<tbody>""" + "".join(rows) + "</tbody></table><p>JSON-Detaildaten stehen in <code>pilot-reparatur.json</code>.</p></html>"
    (output / "pilot-reparatur.html").write_text(html, encoding="utf-8")
    (test_root / "README.txt").write_text(
        "UltraStar Play-Testkopien\n\nDiese Ordner enthalten korrigierte TXT-Kopien und die dazugehörige lokale Audiodatei. "
        "Die Originalbibliothek wurde nicht verändert. Zum Testen einen der Songordner in UltraStar Play "
        "als Songordner hinzufügen.\n", encoding="utf-8")
    return reports


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "duett-bericht"
    rows = run(target)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
