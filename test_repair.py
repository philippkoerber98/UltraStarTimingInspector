from dataclasses import replace
from pathlib import Path

import pytest

import repair


@pytest.fixture
def verified(tmp_path, monkeypatch):
    root = tmp_path / "songs"
    root.mkdir()
    audio = root / "sound.mp3"
    audio.write_bytes(b"fixture audio")
    path = root / "song.txt"
    original = b"#TITLE:Test\r\n#ARTIST:Demo\r\n#BPM:120\r\n#GAP:1500\r\n#MP3:sound.mp3\r\n: 0 1 4 hi\r\nE\r\n"
    path.write_bytes(original)
    plan = repair.Plan(str(path), "Demo – Test", 1500, 1000, repair.digest(original),
                       str(audio), repair.file_digest(audio), {"accepted": True, "before": {}, "after": {}})
    monkeypatch.setattr(repair, "prepare", lambda *args, **kwargs: plan)
    return root, path, original, plan, tmp_path/"backups"


@pytest.mark.parametrize("encoding", ["utf-8-sig", "cp1252", "utf-16", "utf-32"])
def test_only_gap_value_bytes_change(encoding):
    text = "#GAP:  +5,50 \r\n#TITLE:Größe\r\n: 0 1 4 hi\r\n"
    assert repair.gap_bytes(text.encode(encoding), -200) == text.replace("+5,50", "-200").encode(encoding)
    with pytest.raises(ValueError):
        repair.gap_bytes((text+"#GAP:10").encode(encoding), 0)


def test_multiple_selection_excludes_unverified():
    a = repair.Plan("a", "A", new_gap=1000, verification={"accepted": True})
    b = repair.Plan("b", "B", new_gap=1000, verification={"accepted": False})
    c = replace(a, path="c")
    assert repair.selected_plans({"a":a,"b":b,"c":c}, ["b","a","a"]) == [a]
    assert repair.selected_plans({"a":a,"b":b,"c":c}, ["a","c"]) == [a,c]


def test_dry_run_and_explicit_confirmation(verified):
    root, path, original, plan, backups = verified
    assert repair.apply_plan(root, backups, plan)[0] == "Dry-Run bestanden"
    with pytest.raises(PermissionError):
        repair.apply_plan(root, backups, plan, dry_run=False)
    assert path.read_bytes() == original and not backups.exists()


def test_denied_or_changed_candidates_do_not_write(verified, monkeypatch):
    root, path, original, plan, backups = verified
    denied = replace(plan, verification={"accepted": False})
    assert repair.apply_plan(root, backups, denied, confirmed=True, dry_run=False)[0] == "Gesperrt"
    monkeypatch.setattr(repair, "prepare", lambda *args, **kwargs: replace(denied, reason="Prüfung fehlgeschlagen"))
    assert repair.apply_plan(root, backups, plan, confirmed=True, dry_run=False)[0] == "Gesperrt"
    path.write_bytes(original + b"\r\n")
    assert repair.apply_plan(root, backups, plan, confirmed=True, dry_run=False)[0] == "Neu geprüft"
    assert path.read_bytes() == original + b"\r\n" and not backups.exists()


def test_changed_audio_is_reanalyzed_and_requires_new_confirmation(verified, monkeypatch):
    root, path, original, plan, backups = verified
    audio = Path(plan.audio_path)
    audio.write_bytes(b"changed")
    flags = []
    updated = replace(plan, audio_hash=repair.file_digest(audio))
    def analyze(*args, refresh_audio):
        flags.append(refresh_audio)
        return updated
    monkeypatch.setattr(repair, "prepare", analyze)
    state, _, pending = repair.apply_plan(root, backups, plan, dry_run=False, confirmed=True)
    assert (state, pending, flags) == ("Neu geprüft", updated, [True])
    assert path.read_bytes() == original and not backups.exists()


def test_backup_repair_and_restore(verified):
    root, path, original, plan, backups = verified
    state, folder, _ = repair.apply_plan(root, backups, plan, confirmed=True, dry_run=False)
    assert state == "Repariert"
    assert path.read_bytes() == original.replace(b"#GAP:1500", b"#GAP:1000")
    manifest = Path(folder)/"manifest.json"
    assert (Path(folder)/"original.txt").read_bytes() == original
    assert next(repair.backups_for(path, backups))[0] == manifest
    with pytest.raises(PermissionError):
        repair.restore(root, manifest)
    repair.restore(root, manifest, confirmed=True)
    assert path.read_bytes() == original


def test_failed_post_write_validation_rolls_back(verified, monkeypatch):
    root, path, original, plan, backups = verified
    def fail(_):
        raise ValueError("invalid result")
    monkeypatch.setattr(repair, "parse_txt", fail)
    state, _, _ = repair.apply_plan(root, backups, plan, confirmed=True, dry_run=False)
    assert state == "Zurückgesetzt"
    assert path.read_bytes() == original
    manifest, _ = next(repair.backups_for(path, backups))
    assert (manifest.parent/"original.txt").read_bytes() == original


def test_duet_dry_run_and_repair_are_limited_to_headers_and_voice_markers(tmp_path):
    root = tmp_path / "songs"
    root.mkdir()
    chart = root / "song.txt"
    original = ("#TITLE:Example [DUET]\r\n#ARTIST:Demo & Guest\r\n#BPM:120\r\n#GAP:500\r\n#MP3:sound.mp3\r\n"
                ": 0 8 0 first\r\n: 8 8 0 ending\r\n- 16\r\n: 0 8 4 second\r\n: 8 8 4 answer\r\n- 16\r\nE\r\n").encode()
    chart.write_bytes(original)
    plan = repair.prepare(root, chart, kind=repair.DUET)
    assert plan.accepted
    assert (plan.split_line, plan.p1_count, plan.p2_count) == (9, 2, 2) or plan.p1_count == 2
    assert plan.overlap_before > 0 and plan.overlap_after == 0
    assert plan.phrase_before == 0 and plan.phrase_after == 0
    backups = tmp_path / "backups"
    assert repair.apply_plan(root, backups, plan)[0] == "Dry-Run bestanden"
    assert chart.read_bytes() == original and not backups.exists()
    state, folder, _ = repair.apply_plan(root, backups, plan, confirmed=True, dry_run=False)
    assert state == "Repariert"
    rewritten = chart.read_bytes()
    parsed = repair.parse_txt(chart)
    assert parsed.voice_names == {1: "Stimme 1", 2: "Stimme 2"}
    assert [n.voice for n in parsed.notes] == [1, 1, 2, 2]
    assert [(n.kind, n.beat, n.length, n.pitch, n.text) for n in parsed.notes] == [
        (":", 0, 8, 0, "first"), (":", 8, 8, 0, "ending"),
        (":", 0, 8, 4, "second"), (":", 8, 8, 4, "answer")]
    assert b"#BPM:120\r\n#GAP:500\r\n" in rewritten
    manifest = Path(folder) / "manifest.json"
    assert repair.backups_for(chart, backups).__next__()[0] == manifest
    repair.restore(root, manifest, confirmed=True)
    assert chart.read_bytes() == original


def test_duet_preparation_keeps_existing_names_and_unverified_stays_locked(tmp_path):
    root = tmp_path / "songs"
    root.mkdir()
    chart = root / "song.txt"
    chart.write_text("#TITLE:Example [DUET]\n#ARTIST:Demo\n#P1:Existing One\n#P2:Existing Two\n"
                     "#BPM:120\n#GAP:0\n#MP3:x.mp3\n: 0 8 0 a\n: 8 8 0 b\n"
                     ": 0 8 2 c\n: 8 8 2 d\nE\n", encoding="utf-8")
    plan = repair.prepare(root, chart, kind=repair.DUET, p1_name="Changed", p2_name="Changed")
    assert plan.accepted
    assert plan.p1_header_present and plan.p2_header_present
    assert (plan.p1_name, plan.p2_name) == ("Existing One", "Existing Two")
    corrupted = chart.with_name("unverified.txt")
    corrupted.write_text("#TITLE:Example [DUET]\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n#MP3:x.mp3\n"
                         ": 0 8 0 a\n: 4 8 0 overlap\n: 2 4 0 reset\nE\n", encoding="utf-8")
    denied = repair.prepare(root, corrupted, kind=repair.DUET)
    assert not denied.accepted
    assert repair.apply_plan(root, tmp_path / "backups", denied, confirmed=True, dry_run=False)[0] == "Gesperrt"
    assert not (tmp_path / "backups").exists()


def test_duet_reset_alone_does_not_release_repair(tmp_path):
    root = tmp_path / "songs"
    root.mkdir()
    chart = root / "unconfirmed.txt"
    chart.write_text("#TITLE:Example [DUET]\n#ARTIST:Demo\n#BPM:120\n#GAP:0\n#MP3:x.mp3\n"
                     ": 100 4 0 a\n: 104 4 0 b\n: 0 4 2 c\n: 4 4 2 d\nE\n", encoding="utf-8")
    plan = repair.prepare(root, chart, kind=repair.DUET)
    assert plan.split_line and plan.p1_count == plan.p2_count == 2
    assert plan.overlap_before == plan.overlap_after == 0
    assert not plan.accepted
    assert "unabhängiger Konfliktbefund" in plan.reason
