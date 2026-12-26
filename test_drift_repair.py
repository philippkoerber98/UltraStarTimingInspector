from dataclasses import replace
from pathlib import Path

import pytest

from core import parse_txt
from global_timing import DRIFT, GAP
import repair


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    root = tmp_path/"songs"
    root.mkdir()
    audio = root/"test.mp3"
    audio.write_bytes(b"fixture")
    path = root/"test.txt"
    raw = "#TITLE:Größe\r\n#BPM:260,74\r\n#GAP:7740\r\n#MP3:test.mp3\r\n: 0 2 0 abc\r\nE\r\n".encode("utf-8-sig")
    path.write_bytes(raw)
    plan = repair.Plan(str(path), "Test", 7740, 7774, repair.digest(raw), str(audio),
                       repair.file_digest(audio), {"accepted": True},
                       kind=DRIFT, old_bpm=260.74, new_bpm=264.189558, combined=True)
    calls = []

    def prepare(root, path, *, refresh_audio=False, kind=None):
        calls.append(kind)
        return plan

    monkeypatch.setattr(repair, "prepare", prepare)
    return root, path, raw, plan, tmp_path/"backups", calls


def test_combined_uses_one_transaction_and_only_changes_two_headers(candidate):
    root, path, raw, plan, backups, calls = candidate
    same_path_gap = replace(plan, kind=GAP, new_bpm=None, combined=False)
    registry = {plan.path:same_path_gap}
    registry.update({plan.path:plan})
    assert repair.selected_plans(registry, [plan.path, plan.path]) == [plan]
    assert repair.apply_plan(root, backups, plan)[0] == "Dry-Run bestanden"
    assert path.read_bytes() == raw and not backups.exists()
    state, folder, _ = repair.apply_plan(root, backups, plan, dry_run=False, confirmed=True)
    assert state == "Repariert" and calls == [DRIFT, DRIFT]
    assert path.read_bytes() == raw.replace(b"260,74", b"264.189558").replace(b"7740", b"7774")
    assert (parse_txt(path).bpm, parse_txt(path).gap) == (264.189558, 7774)
    manifest = Path(folder)/"manifest.json"
    assert len(list(repair.backups_for(path, backups))) == 1
    assert repair.apply_plan(root, backups, plan, dry_run=False, confirmed=True)[0] == "Neu geprüft"
    repair.restore(root, manifest, confirmed=True)
    assert path.read_bytes() == raw


def test_drift_without_proof_or_bpm_values_is_not_eligible(candidate):
    root, path, raw, plan, backups, calls = candidate
    for blocked in (replace(plan, verification={"accepted": False}), replace(plan, new_bpm=None)):
        assert repair.selected_plans({plan.path:blocked}, [plan.path]) == []
        assert repair.apply_plan(root, backups, blocked, dry_run=False, confirmed=True)[0] == "Gesperrt"
    assert path.read_bytes() == raw and not calls and not backups.exists()


def test_updated_bpm_requires_a_new_confirmation(candidate, monkeypatch):
    root, path, raw, plan, backups, _ = candidate
    changed = replace(plan, new_bpm=264.199558)
    monkeypatch.setattr(repair, "prepare", lambda *args, **kwargs: changed)
    state, _, pending = repair.apply_plan(root, backups, plan, dry_run=False, confirmed=True)
    assert state == "Neu geprüft" and pending == changed
    assert path.read_bytes() == raw and not backups.exists()


def test_bad_postwrite_bpm_triggers_byte_exact_rollback(candidate, monkeypatch):
    root, path, raw, plan, backups, _ = candidate
    monkeypatch.setattr(repair, "parse_txt", lambda path: replace(parse_txt(path), bpm=plan.old_bpm))
    state, _, _ = repair.apply_plan(root, backups, plan, dry_run=False, confirmed=True)
    assert state == "Zurückgesetzt" and path.read_bytes() == raw
    manifest, _ = next(repair.backups_for(path, backups))
    assert (manifest.parent/"original.txt").read_bytes() == raw
