import numpy as np
import pytest

from core import Note, Song, note_ms, proposed_gap
from dataclasses import replace
from global_timing import GAP, estimate


@pytest.mark.parametrize("injected_ms", [200, -200, 500, -500, 1000, -1000])
def test_gap_offset_sign_and_reversal(injected_ms):
    rng = np.random.default_rng(42)
    notes = []
    rms = np.zeros(5400)
    f0 = np.full(len(rms), np.nan)
    for start in range(120, 4800, 29):
        length = int(rng.integers(10, 25))
        pitch = int(rng.integers(0, 12))
        notes.append(Note(":", start, length, pitch, ""))
        rms[start:start+length] = 0.1
        f0[start:start+length] = 440 * 2**((60 + pitch - 69) / 12)
    song = Song(None, bpm=750, gap=injected_ms, notes=notes)
    features = dict(rms=rms, f0=f0)
    before = estimate(song, features, [], 200)
    assert before[GAP]["reliable"] and before["inliers"] >= 4
    measured = before[GAP]["ms"]
    assert measured == pytest.approx(-injected_ms, abs=20)
    corrected = replace(song, gap=proposed_gap(song.gap, measured))
    assert note_ms(corrected, notes[0].beat) == pytest.approx(notes[0].beat*20, abs=20)
    for chart, expected in ((corrected, 0), (replace(song, gap=song.gap-measured), -2*injected_ms)):
        after = estimate(chart, features, [], 200)
        assert after[GAP]["reliable"]
        assert after[GAP]["ms"] == pytest.approx(expected, abs=25)
