"""Run BPM/GAP drift trials on temporary TXT copies and export local listening cues."""
import argparse
from dataclasses import asdict
from html import escape
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from audio_analysis import audio_features, measure
from core import parse_txt
from drift_validation import propose_drift, uncharted_vocal_sections, verify_drift
from gap_pilot import listening_sections, write_listening_page
from gap_validation import freeze_evidence
from global_timing import DRIFT, GAP
from repair import gap_bytes, timing_header_bytes

CANDIDATES = ("Rex Gildo - Fiesta Mexicana", "Torfrock - Beinhart")


def trial(path, work, output, index):
    raw = path.read_bytes()
    original = parse_txt(path)
    features = audio_features(original.audio)
    baseline = measure(original, features, 200)
    evidence = freeze_evidence(original, baseline)
    plan = propose_drift(original, evidence)
    if plan is None:
        raise ValueError(f"Keine messbare Zeittransformation für {path.stem}.")
    expected = gap_bytes(timing_header_bytes(raw, "BPM", f"{plan.bpm:.6f}"), plan.gap)
    target = work/"trial.txt"
    target.write_bytes(expected)
    corrected = parse_txt(target)
    corrected.audio = original.audio
    assert (corrected.bpm, corrected.gap) == (plan.bpm, plan.gap)
    proof = verify_drift(original, corrected, evidence, baseline,
                         uncharted=uncharted_vocal_sections(corrected, features))
    post = measure(corrected, features, 200)["global_timing"]
    proof["independent_refit"] = {key:post.get(key) for key in (GAP, DRIFT)}
    if any(post.get(key, {}).get("state") != "im Toleranzbereich" for key in (GAP, DRIFT)):
        proof["reasons"].append("Erneute vollständige Messung bestätigt nicht beide globalen Werte.")
        proof["accepted"] = False
    assert path.read_bytes() == raw
    row = dict(song=path.stem, previous=dict(bpm=original.bpm, gap=original.gap),
               proposed=asdict(plan), proof=proof, evidence=asdict(evidence))
    heard = listening_sections(row, original, evidence, output, index, corrected=corrected)
    return row, heard


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("songs", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.songs.resolve()):
        parser.error("Die Ausgabe muss außerhalb der Songbibliothek liegen.")
    args.output.mkdir(parents=True, exist_ok=True)
    results, articles = [], []
    with TemporaryDirectory(prefix="usi-drift-") as directory:
        for index, name in enumerate(CANDIDATES):
            source = next(args.songs.rglob(name+".txt"))
            row, clips = trial(source, Path(directory), args.output, index)
            results.append(row)
            before, after = row["previous"], row["proposed"]
            proof = row["proof"]
            message = "Im Pilot bestätigt." if proof["accepted"] else "Gesperrt. " + " ".join(proof["reasons"])
            timing = (" · ".join(f"{label} {start:+.0f} → {end:+.0f} ms"
                                for label, start, end in zip(("Anfang", "Mitte", "Ende"),
                                     proof["before"]["landmarks_ms"], proof["after"]["landmarks_ms"]))
                      if proof["before"] and proof["after"] else "Zeitabdeckung reicht für den Vergleich nicht aus.")
            articles.append(f'<article><h2>{escape(row["song"])}</h2><p>{escape(message)}</p>'
                            f'<p>BPM {before["bpm"]:g} → {after["bpm"]:.6f} · GAP {before["gap"]:g} → {after["gap"]} ms</p>'
                            f'<p>Geschätzter Audio-minus-TXT-Versatz · {timing}</p>'
                            + "".join(clips) + "</article>")
            print(name, proof["accepted"], proof["reasons"], flush=True)
    write_listening_page(args.output, "Timing-Drift · Hörvergleich auf TXT-Kopien", "".join(articles))
    (args.output/"messwerte.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
