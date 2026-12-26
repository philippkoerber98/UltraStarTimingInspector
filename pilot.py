"""Run read-only pilot and evaluate injected changes against the original baseline."""
import argparse
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import perf_counter

from audio_analysis import audio_features, measure
from core import decode_txt, note_ms, parse_txt

PATTERNS = ("Bill Haley*Rock Around The Clock.txt", "ABBA*Dancing Queen.txt",
            "Nena*99 Luftballons.txt")
HOLDOUT = ("The Beatles - Yesterday.txt", "Queen - Bohemian Rhapsody.txt", "Adele - Hello.txt",
           "Eminem - Without Me.txt", "Rammstein - Sonne.txt", "Stromae - Alors on danse.txt",
           "Falco - Rock Me Amadeus.txt", "Metallica - Master Of Puppets.txt", "Taylor Swift - Shake It Off.txt",
           "Karol G & Shakira - TQG.txt", "AC_DC - Thunderstruck.txt", "ABBA - Waterloo.txt")
NOTE = re.compile(r"^([:*RFG]\s+)(-?\d+)(\s+)(-?\d+)(\s+.*)$")


def trial(path, folder, comparison=None):
    source = parse_txt(path)
    original_lines = decode_txt(path).splitlines()
    note_lines = [i for i, line in enumerate(original_lines) if NOTE.fullmatch(line)]
    if not source.audio or len(note_lines) != len(source.notes) or source.relative:
        raise ValueError(f"Pilotfixture unsuitable: {path.name}")
    start = perf_counter()
    features = audio_features(source.audio)
    feature_seconds = perf_counter() - start
    start = perf_counter()
    baseline = measure(source, features, 200)
    score_seconds = perf_counter() - start
    summary = {k: v for k, v in baseline.items() if k not in ("segments", "findings")}
    summary.update(song=path.stem, duration=float(features["duration"]),
                   device=str(features["device"]), feature_seconds=feature_seconds,
                   alignment_seconds=score_seconds, findings=baseline["findings"], changes=[])
    file = folder / "test.txt"
    original = {s["note"]: s for s in baseline["segments"]}

    def evaluate(name, edits, metric, injected, note=None):
        file.write_text("\n".join(edits), encoding="utf-8")
        variant = parse_txt(file)
        variant.audio = source.audio
        result = measure(variant, features, 200)
        after = {s["note"]: s for s in result["segments"]}
        if note is None:
            measured = (result[metric] - baseline[metric]
                        if metric in result and metric in baseline else None)
        else:
            before_value = original[note].get(metric)
            after_value = after[note].get(metric)
            measured = None if before_value is None or after_value is None else after_value - before_value
        category = {"gap_ms": "GAP", "drift_ms": "Timing-Drift",
                    "local_ms": "Lokale Notenposition", "length_ms": "Notenlänge"}[metric]
        findings = [f for f in result["findings"] if f["type"] == category and
                    (note is None or f.get("note") == note)]
        if note is None:
            state = result["global_timing"].get(category, {}).get("state", "unsicher")
        else:
            field = "local_reliable" if metric == "local_ms" else "length_reliable"
            state = "unsicher" if not after.get(note, {}).get(field) else (
                "auffällig" if any(f.get("reliable") for f in findings) else "kein Befund")
        tags = {(f["type"], f.get("note")) for f in result["findings"] if f.get("reliable")}
        baseline_tags = {(f["type"], f.get("note")) for f in baseline["findings"] if f.get("reliable")}
        injected_key = (category,note)
        summary["changes"].append(dict(test=name, kind=category, injected_ms=injected, measured_ms=measured,
                                       detected=bool(findings), state=state,
                                       confirmed=state == "auffällig",
                                       additional_types=sorted({kind for kind, idx in tags - baseline_tags
                                                                if (kind,idx) != injected_key}),
                                       note=note))

    for shift in (-1000, -500, -200, 200, 500, 1000):
        edited = [f"#GAP:{source.gap+shift}" if line.startswith("#GAP:") else line
                  for line in original_lines]
        if not any(line.startswith("#GAP:") for line in original_lines):
            edited.insert(0, f"#GAP:{shift}")
        evaluate(f"GAP {shift:+}", edited, "gap_ms", -shift)

    scale = 1.01
    edited = [f"#BPM:{source.bpm/scale}" if line.startswith("#BPM:") else line for line in original_lines]
    original_span = max(n.beat for n in source.notes) - min(n.beat for n in source.notes)
    evaluate("Drift 1 %", edited, "drift_ms", -original_span*(15000/source.bpm)*(scale-1))

    beat_ms = 15000 / source.bpm
    offset = round(500/beat_ms)
    for metric, case in (("local_ms", "Einzelne Note"), ("length_ms", "Notenlänge")):
        eligible = [s for index, s in original.items() if index + 1 < len(source.notes)
                    and s.get(metric) is not None and abs(s[metric]) < 200
                    and s["confidence"] >= .65 and s["pitch_error"] is not None
                    and s["pitch_error"] <= 2 and
                    source.notes[index+1].beat - source.notes[index].beat -
                    source.notes[index].length >= offset]
        fixed = next((x.get("note") for x in comparison or [] if x["test"] == case), None)
        if fixed is not None:
            index = fixed
        elif eligible:
            index = max(eligible, key=lambda s: s["confidence"])["note"]
        else:
            candidates = [i for i in range(len(source.notes)-1)
                          if source.notes[i+1].beat - source.notes[i].beat -
                          source.notes[i].length >= offset]
            index = max(candidates, key=lambda i: original.get(i, {}).get("confidence", 0), default=None)
            if index is None:
                summary["changes"].append(dict(test=case, skipped="Keine überlappungsfreie Prüfnote"))
                continue
        edited = original_lines.copy()
        match = NOTE.fullmatch(edited[note_lines[index]])
        beat, length = int(match[2]), int(match[4])
        if metric == "local_ms":
            beat += offset
        else:
            length += offset
        edited[note_lines[index]] = f"{match[1]}{beat}{match[3]}{length}{match[5]}"
        evaluate(case, edited, metric, -offset*beat_ms, index)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("songs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--chart", type=Path, action="append")
    parser.add_argument("--expanded", action="store_true")
    args = parser.parse_args()
    charts = args.chart or [next(args.songs.rglob(pattern)) for pattern in (*PATTERNS, *HOLDOUT) if args.expanded or pattern in PATTERNS]
    if args.expanded and len(charts) != 15:
        raise ValueError("Für den erweiterten Pilot sind 15 Charts vorgesehen")
    comparison = (Path(__file__).parent / "pilot-results.json")
    previous = {row["song"]:row["changes"] for row in json.loads(comparison.read_text(encoding="utf8"))}
    with TemporaryDirectory(prefix="usi-pilot-") as directory:
        rows = []
        for chart in charts:
            entry = trial(chart, Path(directory), previous.get(chart.stem))
            rows.append(entry)
            args.output.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            print(chart.stem, len(entry["changes"]), flush=True)
