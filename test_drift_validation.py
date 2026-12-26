from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from core import Note, Song, note_ms
from drift_validation import propose_drift, uncharted_vocal_sections, verify_drift
from gap_validation import AudioAnchor, Evidence
from global_timing import DRIFT
from repair import timing_header_bytes


def fixture(scale=1.012, shift=0, nonlinear=lambda _: 0):
    chart = Song(Path("chart.txt"), bpm=150, gap=2000,
                 notes=[Note(":", 100 + i*150, 2, 0, "test") for i in range(9)])

    def matched(beat, index, source):
        time = scale * note_ms(chart, beat) + shift + nonlinear(index)
        return AudioAnchor(f"{source}:{index}:{beat}", time, beat, .8, source, index)

    primary = tuple(matched(note.beat, i, "Pitch") for i, note in enumerate(chart.notes))
    secondary = tuple(matched(chart.notes[i].beat + delta, i, "CTC")
                      for i in (1, 3, 5, 7) for delta in (-.5, .5))
    evidence = Evidence(primary[::2], primary[1::2], secondary)
    metric = dict(global_timing={DRIFT:dict(reliable=True, state="auffällig", confidence=.8)})
    return chart, evidence, metric


@pytest.mark.parametrize(("scale","shift"), [(1.012,0.), (.988,0.), (1.017,580.), (.984,-450.)])
def test_affine_correction_from_frozen_anchors(scale, shift):
    chart, evidence, metric = fixture(scale, shift)
    identities = [(a.identity, a.audio_ms) for a in evidence.validation]
    plan = propose_drift(chart, evidence)
    assert plan.bpm == pytest.approx(chart.bpm/scale, abs=1e-6)
    assert plan.gap == round(scale*chart.gap+shift)
    corrected = replace(chart, bpm=plan.bpm, gap=plan.gap)
    result = verify_drift(chart, corrected, evidence, metric)
    assert result["accepted"], result["reasons"]
    assert abs(result["after"]["drift_ms"]) < .1
    assert max(map(abs, result["after"]["landmarks_ms"])) < 1
    assert [(a.identity, a.audio_ms) for a in evidence.validation] == identities


def test_wrong_slope_and_wrong_gap_are_rejected():
    chart, evidence, metric = fixture(1.012, 650.)
    plan = propose_drift(chart, evidence)
    for wrong in (replace(chart, bpm=chart.bpm*plan.scale, gap=plan.gap),
                  replace(chart, bpm=plan.bpm, gap=chart.gap)):
        assert not verify_drift(chart, wrong, evidence, metric)["accepted"]


def test_constant_gap_is_not_drift():
    chart, evidence, metric = fixture(1, 850)
    plan = propose_drift(chart, evidence)
    outcome = verify_drift(chart, replace(chart, bpm=plan.bpm, gap=plan.gap), evidence, metric)
    assert plan.bpm == chart.bpm
    assert not outcome["accepted"]


@pytest.mark.parametrize("nonlinear", [lambda i: 1100*(i >= 4), lambda i: 95*(i-4)**2])
def test_section_step_and_curvature_are_not_affine(nonlinear):
    chart, evidence, metric = fixture(nonlinear=nonlinear)
    plan = propose_drift(chart, evidence)
    corrected = replace(chart, bpm=plan.bpm, gap=plan.gap)
    outcome = verify_drift(chart, corrected, evidence, metric)
    assert not outcome["accepted"]
    assert any("Abschnitte widersprechen" in message for message in outcome["reasons"])


def test_lacks_independent_text_or_end_coverage():
    chart, evidence, metric = fixture()
    plan = propose_drift(chart, evidence)
    corrected = replace(chart, bpm=plan.bpm, gap=plan.gap)
    for reduced in (replace(evidence, text=()), replace(evidence, validation=evidence.validation[:2]),
                    replace(evidence, validation=evidence.correction)):
        assert not verify_drift(chart, corrected, reduced, metric)["accepted"]


def test_uncharted_voicing_needs_additional_token_peaks():
    song, evidence, metric = fixture()
    plan = propose_drift(song, evidence)
    corrected = replace(song, bpm=plan.bpm, gap=plan.gap)
    features = dict(rms=np.ones(7200), f0=np.full(7200,220.),
                    log_probs=np.column_stack([np.zeros(7200), np.full(7200,-3.)]))
    assert uncharted_vocal_sections(corrected, features) == []
    features["log_probs"][100:200:10] = [-3., -.05]
    extra = uncharted_vocal_sections(corrected, features)
    assert extra and not verify_drift(song, corrected, evidence, metric, uncharted=extra)["accepted"]


def test_drift_header_updates_preserve_other_bytes():
    raw = "#GAP:123\r\n#BPM:280,30\r\n#TITLE:Größe\r\n: 10 5 0 ABC\r\n".encode("utf-8-sig")
    corrected = timing_header_bytes(timing_header_bytes(raw, "BPM", "277.776"), "GAP", "290")
    assert corrected == raw.replace(b"123", b"290").replace(b"280,30", b"277.776")
