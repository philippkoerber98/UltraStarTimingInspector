"""Reproduce the seven-song check against existing local audio caches."""
import json
import shutil
from dataclasses import replace
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audio_analysis import cached_audio_features, measure
from core import parse_txt
from global_timing import DRIFT, GAP
from repair import _note_signature, digest, file_digest, prepare, restore, save_manual_timing
from structural_audit import source_paths
from voice_structure import inspect_voice_structure


def compact(fit):
    return {name: fit[name] for name in (GAP, DRIFT) if name in fit}


def run():
    base = Path(__file__).parent / "duett-bericht"
    copies = {parse_txt(path).title: path for path in (base / "testversionen").glob("*/*.txt")}
    records = []
    with TemporaryDirectory(prefix="usi-duet-timing-") as directory:
        root = Path(directory) / "songs"
        root.mkdir()
        for path in source_paths():
            song = parse_txt(path)
            if "[DUET]" not in song.title.upper():
                continue
            features = cached_audio_features(song.audio)
            if features is None:
                raise RuntimeError(f"Audio-Cache fehlt: {song.title}")
            original_hash = file_digest(path)
            original_status = inspect_voice_structure(song).status
            source = copies.get(song.title, path)
            temp = root / path.name
            raw = source.read_bytes()
            temp.write_bytes(raw)
            trial = replace(parse_txt(temp), audio=song.audio)
            timing = measure(trial, features, 200)["global_timing"]
            voices = {key: dict(acoustic=compact(fit), text_pitch=compact(fit["text_pitch"]),
                                onset_gap=fit["onset_gap"], exclusive_anchors=fit["exclusive_anchors"])
                      for key, fit in timing.get("voices", {}).items()}
            entry = dict(artist=song.artist, title=song.title, original_structure=original_status,
                         tested_structure=inspect_voice_structure(trial).status,
                         existing_marked_copy=source != path, original_gap_ms=trial.gap,
                         shared=compact(timing), acoustic_joint=compact(timing["joint"]) if "joint" in timing else {},
                         voices=voices, conflict=timing.get("voice_conflict"),
                         automatic_gate=timing.get("correction_allowed", False),
                         overlap_ms=timing.get("overlap_ms"))
            if source != path:
                temp.write_bytes(path.read_bytes())
                original_trial = replace(parse_txt(temp), audio=song.audio)
                original_timing = measure(original_trial, features, 200)["global_timing"]
                entry.update(original_shared=compact(original_timing),
                             original_joint=compact(original_timing.get("joint", {})),
                             original_voice_unclear=original_timing.get("voice_structure_unclear", False),
                             same_note_sequence_as_original=_note_signature(original_trial) == _note_signature(trial))
                temp.write_bytes(raw)
            if "Summer Wine" in song.title:
                gap = timing[GAP]
                assert gap["state"] == "auffällig" and gap["ms"] > 500, entry
                assert len(voices) == 2 and all(v["onset_gap"]["ms"] > 500 for v in voices.values()), entry
                assert entry["original_joint"][GAP]["state"] == "auffällig", entry
                audio_copy = root / song.audio.name
                shutil.copyfile(song.audio, audio_copy)
                assert file_digest(audio_copy) == file_digest(song.audio)
                assert parse_txt(temp).audio == audio_copy
                with patch("repair.audio_features", return_value=features):
                    plan = prepare(root, temp, kind=GAP)
                entry.update(automatic_verified=plan.accepted, automatic_gap_ms=plan.new_gap,
                             automatic_reason=plan.reason,
                             automatic_verification=plan.verification)
                candidate = round(trial.gap + median(v["onset_gap"]["ms"] for v in voices.values()))
                status, backup, _ = save_manual_timing(root, Path(directory) / "backups", temp, digest(raw),
                                                       candidate, trial.bpm, confirmed=True)
                assert status == "Repariert", (status, backup)
                after = measure(replace(parse_txt(temp), audio=song.audio), features, 200)["global_timing"]
                assert abs(after["joint"][GAP]["ms"]) < abs(timing["joint"][GAP]["ms"])
                restore(root, Path(backup) / "manifest.json", confirmed=True)
                assert temp.read_bytes() == raw
                entry.update(manual_trial_gap_ms=candidate, manual_trial_shared=compact(after),
                             manual_trial_joint=compact(after["joint"]), restored_byte_exact=True)
            assert file_digest(path) == original_hash
            records.append(entry)
    if len(records) != 7:
        raise ValueError(f"Sieben Duette erwartet, {len(records)} gefunden.")
    (base / "timing-pilot.json").write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    return records


if __name__ == "__main__":
    for row in run():
        print(row["title"], row["shared"], row["automatic_gate"])
