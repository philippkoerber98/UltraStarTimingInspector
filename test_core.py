import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"usdxfixgapgui-upstream"/"src"))
from core import Song, Note, structural_issues, note_ms

def make(bpm=120,relative=False,gap=0):
    return Song(Path("unit.txt"),"Artist","Title",None,bpm,gap,relative,[Note(":",0,4,60,"hello"),Note(":",8,4,62,"world")])

def test_beat_conversion_accounts_for_gap_and_bpm():
    s=make(gap=250); assert note_ms(s,8)==1250

def test_synthetic_gap_shift_changes_absolute_reference():
    s=make(gap=400); assert note_ms(s,0)==400

def test_synthetic_timing_drift_is_detected_as_overlap_or_order_issue():
    s=make(); s.notes[1].beat=3; assert "Notenüberschneidung" in structural_issues(s)

def test_synthetic_local_note_shift_detected():
    s=make(); s.notes[1].beat=-1; assert "Noten nicht chronologisch sortiert" in structural_issues(s)

def test_zero_or_negative_note_length_is_invalid():
    s=make(); s.notes[0].length=0; assert "Ungültige Notenlänge" in structural_issues(s)

def test_parser_keeps_lyric_spacing_and_resolves_relative_voices(tmp_path):
    from core import parse_txt

    path = tmp_path / "chart.txt"
    path.write_text("#TITLE:A: B\n#BPM:120\n#GAP:500\n#RELATIVE:YES\n#P1:One\n#P2:Two\nP1\n"
                    ": 0 2 0 Hel\n: 2 2 1 lo \n- 4 8\n: 1 2 0 you\n"
                    "P2\n: 0 4 0 Oh\nE\n", encoding="utf-8")
    song = parse_txt(path)
    assert song.title == "A: B"
    assert [n.text for n in song.notes] == ["Hel", "lo ", "you", "Oh"]
    assert [note_ms(song, n.beat) for n in song.notes] == [500, 750, 1625, 500]
    assert not structural_issues(song)
