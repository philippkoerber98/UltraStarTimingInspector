from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "usdxfixgapgui-upstream" / "src"))

from core import Result, discover, parse_txt, run_scan, structural_issues
from voice_structure import inspect_voice_structure


def write_chart(path: Path, body: str, title="Example [DUET]", headers=""):
    path.write_text(f"#TITLE:{title}\n#ARTIST:Example\n#BPM:120\n#GAP:0\n#MP3:x.mp3\n{headers}{body}E\n",
                    encoding="utf-8")
    return path


def test_unmarked_two_block_duet_is_suspected_and_cross_voice_overlap_is_ignored(tmp_path):
    path = write_chart(tmp_path / "suspected.txt",
                       ": 0 8 0 first\n: 8 8 0 line\n: 16 4 0 end\n- 20\n"
                       ": 0 8 4 other\n: 8 8 4 singer\n- 16\n")
    song = parse_txt(path)
    info = inspect_voice_structure(song)
    assert info.status == "vermutetes Duett"
    assert info.note_voices == (1, 1, 1, 2, 2)
    assert not structural_issues(song, include_uncertain=False)
    assert "Ungeklärte Stimm-/Duettstruktur" in structural_issues(song)


def test_explicit_voices_can_overlap_but_each_voice_is_checked(tmp_path):
    path = write_chart(tmp_path / "explicit.txt",
                       "P1\n: 0 8 0 first\n: 8 4 0 line\n- 12\n"
                       "P2\n: 0 8 4 other\n: 8 4 4 singer\n- 12\n",
                       headers="#P1:One\n#P2:Two\n")
    song = parse_txt(path)
    info = inspect_voice_structure(song)
    assert info.status == "explizit gekennzeichnet"
    assert info.note_voices == (1, 1, 2, 2)
    assert not structural_issues(song)


def test_real_same_voice_overlap_remains_a_structural_error(tmp_path):
    path = write_chart(tmp_path / "bad.txt", ": 0 8 0 first\n: 4 4 0 overlap\n", title="Bad")
    assert "Notenüberschneidung" in structural_issues(parse_txt(path), include_uncertain=False)


def test_duet_title_without_single_clear_reset_is_unresolved(tmp_path):
    path = write_chart(tmp_path / "unclear.txt", ": 0 4 0 one\n: 4 4 0 two\n")
    assert inspect_voice_structure(parse_txt(path)).status == "ungeklärt"


def test_non_chart_txt_files_are_excluded_but_incomplete_charts_remain(tmp_path):
    root = tmp_path / "songs"
    root.mkdir()
    (root / "readme.txt").write_text("This is a list of files\n", encoding="utf-8")
    (root / "placeholder.txt").write_text("#COVER:cover.jpg\n#VIDEO:video.mp4\n", encoding="utf-8")
    (root / "broken-chart.txt").write_text("#TITLE:Missing notes\n#ARTIST:Example\n#BPM:120\n", encoding="utf-8")
    assert discover(root) == [root / "broken-chart.txt"]


def test_stale_cached_duet_result_is_refreshed_without_library_rescan(tmp_path, monkeypatch):
    import core

    root = tmp_path / "songs"
    root.mkdir()
    path = write_chart(root / "duet.txt", ": 0 8 0 first\n: 8 8 0 end\n: 0 8 4 other\n: 8 8 4 singer\n")
    old = Result(str(path), "Example", "Example [DUET]", "Struktur", None, .2, "Fehlerhaft")
    new = Result(str(path), "Example", "Example [DUET]", "Vermutetes Duett", None, .2, "Teilweise analysierbar")
    calls = []
    stored = []
    monkeypatch.setattr(core, "analysis_cache_key", lambda song, tolerance: "cached-key")
    monkeypatch.setattr(core, "cache_get", lambda root, key: old)
    monkeypatch.setattr(core, "cache_put", lambda root, key, result: stored.append(result))
    monkeypatch.setattr(core, "analyze", lambda song, tolerance: calls.append(song) or new)
    results = run_scan(root, 200, lambda *args: None, {"paused": False, "cancel": False})
    assert results == [new]
    assert len(calls) == 1
    assert stored == [new]

