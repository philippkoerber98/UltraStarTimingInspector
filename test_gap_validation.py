from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from core import Note, Song, note_ms
from gap_validation import freeze_evidence, propose, verify


def fixture(shift=1000):
    chart = Song(Path("reference.txt"), bpm=150, gap=2000, notes=[
        Note(":", section * 150 + beat, 2, 0, "test")
        for section in range(8) for beat in (0, 4)
    ])
    windows = [
        dict(section=section, time_ms=note_ms(chart, section * 150), offset_ms=shift,
             score=.65, pitch_and_activity=True)
        for section in range(8)
    ]
    text = [
        dict(note=index, expected_ms=note_ms(chart, chart.notes[index].beat),
             actual_ms=note_ms(chart, chart.notes[index].beat) + shift + (10 if index % 2 else -10),
             confidence=.8)
        for section in range(1, 8, 2) for index in (section * 2, section * 2 + 1)
    ]
    info = dict(global_timing=dict(windows=windows, extent_ms=105000, GAP=dict(
        reliable=True, state="auffällig", ms=shift, confidence=.8
    ), **{"Timing-Drift":dict(reliable=True, state="im Toleranzbereich")}), segments=text)
    return chart, info


@pytest.mark.parametrize("shift", [500, -500, 1000, -1000])
def test_frozen_anchors_use_same_audio_times_in_both_directions(shift):
    chart, info = fixture(shift)
    anchors = freeze_evidence(chart, info)
    identities_and_audio = tuple((a.identity, a.audio_ms) for a in anchors.validation)
    assert len({a.identity for a in anchors.text}) == len(anchors.text)
    gap = propose(chart, anchors)
    assert gap == chart.gap + shift
    fixed = replace(chart, gap=gap)
    wrong = replace(chart, gap=chart.gap-shift)
    supported = verify(chart, fixed, anchors, info)
    rejected = verify(chart, wrong, anchors, info)
    assert supported["accepted"] and supported["before"]["abs_ms"] == abs(shift)
    assert supported["after"]["abs_ms"] == 0
    assert not rejected["accepted"] and rejected["after"]["abs_ms"] == 2*abs(shift)
    assert identities_and_audio == tuple((a.identity, a.audio_ms) for a in anchors.validation)
    with pytest.raises(FrozenInstanceError):
        anchors.validation[0].audio_ms = 0


def test_rejects_missing_or_shared_validation_sections():
    chart, info = fixture()
    anchors = freeze_evidence(chart, info)
    corrected = replace(chart, gap=propose(chart, anchors))
    assert not verify(chart, corrected, replace(anchors, validation=()), info)["accepted"]
    assert not verify(chart, corrected, replace(anchors, validation=anchors.correction), info)["accepted"]


def test_agreeing_wrong_activity_matches_need_independent_text_support():
    chart, info = fixture()
    anchors = freeze_evidence(chart, info)
    wrong_text = tuple(replace(a, audio_ms=a.audio_ms-1000) for a in anchors.text)
    corrected = replace(chart, gap=propose(chart, anchors))
    result = verify(chart, corrected, replace(anchors, text=wrong_text), info)
    assert result["after"]["abs_ms"] == 0
    assert not result["accepted"] and result["text_sections"] == 0


def test_rejects_drift_and_structural_changes():
    chart, info = fixture()
    anchors = freeze_evidence(chart, info)
    corrected = replace(chart, gap=propose(chart, anchors))
    drifted = tuple(replace(a, audio_ms=a.audio_ms+i*110) for i,a in enumerate(anchors.validation))
    result = verify(chart, corrected, replace(anchors, validation=drifted), info)
    assert not result["accepted"] and abs(result["after"]["drift_ms"]) > 200
    assert not verify(chart, replace(corrected, notes=corrected.notes[:-1]), anchors, info)["accepted"]
