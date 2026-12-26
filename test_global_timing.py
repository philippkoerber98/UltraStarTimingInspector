import numpy as np
import pytest

from core import Note, Song
from global_timing import DRIFT, GAP, estimate


def test_independent_pitch_and_activity_recover_gap_without_ctc():
    rng = np.random.default_rng(42)
    starts = np.arange(60, 4800, 29)
    notes = []
    rms = np.zeros(5300)
    f0 = np.full(len(rms), np.nan)
    for start in starts:
        duration = int(rng.integers(10, 25))
        pitch = int(rng.integers(0, 12))
        notes.append(Note(":", int(start), duration, pitch, ""))
        a = start + 35
        rms[a:a+duration] = 0.1
        f0[a:a+duration] = 440 * 2**((60 + pitch - 69) / 12)
    song = Song(None, bpm=750, notes=notes)
    result = estimate(song, dict(rms=rms, f0=f0), [], 200)
    assert result[GAP]["state"] == "auffällig"
    assert abs(result[GAP]["ms"] - 700) <= 40
    assert result[DRIFT]["state"] == "im Toleranzbereich"


def test_silent_stem_cannot_confirm_global_timing():
    song = Song(None, bpm=120, notes=[Note(":", 0, 1, 0, ""), Note(":", 300, 1, 0, "")])
    result = estimate(song, dict(rms=np.zeros(3000), f0=np.full(3000, np.nan)), [], 200)
    assert not result["windows"]
    assert GAP not in result


def duet_signal(second_lag=35, slope=0.):
    rng = np.random.default_rng(42)
    notes, anchors = [], []
    rms = np.zeros(15500)
    f0 = np.full(len(rms), np.nan)
    for voice, lag, progression in ((1, 35, 0), (2, second_lag, 25)):
        for start in range(60 + progression, 14300, 57):
            duration, pitch = (int(rng.integers(10, 34)), int(rng.integers(0, 12)))
            notes.append(Note(":", start, duration, pitch, "", voice))
            a = round(start * (1+slope) + lag)
            end = a + round(duration * (1+slope))
            rms[a:end] = .1
            f0[a:end] = 440 * 2**((60 + pitch - 69) / 12)
            anchors.append(dict(voice=voice, expected_ms=start*20, actual_ms=a*20+12.5,
                                offset_ms=(a-start)*20+12.5, pitch_error=0, confidence=.9))
    return Song(None, bpm=750, notes=notes), dict(rms=rms, f0=f0), anchors


def test_duet_common_gap_with_overlapping_notes():
    measured = estimate(*duet_signal(), 200)
    assert measured["overlap_ms"] > 0
    assert not measured["voice_conflict"]
    assert measured[GAP]["state"] == "auffällig"
    assert abs(measured[GAP]["ms"] - 700) <= 80
    assert measured[DRIFT]["state"] == "im Toleranzbereich"


@pytest.mark.parametrize("slope", [.004, -.004])
def test_duet_common_linear_drift(slope):
    measured = estimate(*duet_signal(slope=slope), 200)
    assert not measured["voice_conflict"]
    assert measured[DRIFT]["state"] == "auffällig"
    assert abs(measured[DRIFT]["ms"] - measured["extent_ms"]*slope) <= 200


def test_duet_conflicting_voices_never_authorize_shared_correction():
    measured = estimate(*duet_signal(second_lag=80), 200)
    assert measured["voice_conflict"]
    assert not measured["correction_allowed"]
    assert measured[GAP]["state"] == "unsicher"
