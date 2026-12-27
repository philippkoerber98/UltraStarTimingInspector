from dataclasses import replace

import pytest

from core import parse_txt
from repair import backups_for, digest, restore, save_manual_chart


def test_manual_note_save_preserves_restores_and_never_partially_writes(tmp_path):
    songs = tmp_path / "songs"
    songs.mkdir()
    path = songs / "manual-notes.txt"
    raw = (b"\xef\xbb\xbf#TITLE:Note editing\r\n#ARTIST:Demo\r\n#BPM:120\r\n#GAP:250\r\n"
           b"#P1:One\r\n#P2:Two\r\nP1\r\n: 0 10 5 previous \r\n: 6 4 7 remove me\r\n"
           b"P2\r\n: 2 3 12 other voice\r\nE\r\n")
    path.write_bytes(raw)
    original = parse_txt(path)
    edited = [(replace(original.notes[0], length=6, text="changed text"), 1),
              (original.notes[2], 2)]
    backups = tmp_path / "backups"

    with pytest.raises(PermissionError):
        save_manual_chart(songs, backups, path, digest(raw), 250, 120, edited)
    assert path.read_bytes() == raw and not backups.exists()

    status, backup, _ = save_manual_chart(
        songs, backups, path, digest(raw), 250, 120, edited, confirmed=True)
    assert status == "Repariert"
    changed = parse_txt(path)
    assert [(n.kind, n.beat, n.length, n.pitch, n.text, n.voice) for n in changed.notes] == [
        (edited_note.kind, edited_note.beat, edited_note.length, edited_note.pitch,
         edited_note.text, voice) for edited_note, voice in edited]
    assert changed.voice_names == original.voice_names
    assert changed.gap == original.gap and changed.bpm == original.bpm
    assert b"#TITLE:Note editing\r\n#ARTIST:Demo\r\n#BPM:120\r\n#GAP:250\r\n" in path.read_bytes()
    manifest, record = next(backups_for(path, backups))
    assert str(manifest.parent) == backup and record["original_hash"] == digest(raw)
    restore(songs, manifest, confirmed=True)
    assert path.read_bytes() == raw


def test_manual_note_save_rejects_invalid_lengths_without_touching_original(tmp_path):
    songs = tmp_path / "songs"
    songs.mkdir()
    path = songs / "invalid-note.txt"
    path.write_text("#TITLE:Invalid\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n: 0 4 0 test\nE\n")
    raw = path.read_bytes()
    original = parse_txt(path)
    invalid = [(replace(original.notes[0], length=0), original.notes[0].voice)]
    with pytest.raises(ValueError, match="ungültige Länge"):
        save_manual_chart(songs, tmp_path / "backups", path, digest(raw), 0, 120, invalid, confirmed=True)
    assert path.read_bytes() == raw
    assert not (tmp_path / "backups").exists()


def test_manual_note_save_refuses_stale_txt_without_overwriting_user_change(tmp_path):
    songs = tmp_path / "songs"
    songs.mkdir()
    path = songs / "stale-note.txt"
    path.write_text("#TITLE:Stale\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n: 0 4 0 test\nE\n")
    original_bytes = path.read_bytes()
    original = parse_txt(path)
    edited = [(replace(original.notes[0], beat=4), original.notes[0].voice)]
    path.write_bytes(original_bytes + b"#COMMENT:User update\n")
    current_bytes = path.read_bytes()
    with pytest.raises(ValueError, match="seit dem Öffnen geändert"):
        save_manual_chart(songs, tmp_path / "backups", path, digest(original_bytes),
                          original.gap, original.bpm, edited, confirmed=True)
    assert path.read_bytes() == current_bytes
    assert not (tmp_path / "backups").exists()
