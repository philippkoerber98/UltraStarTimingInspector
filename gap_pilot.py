"""Run the six-song GAP validation without writing to the song library."""
import argparse
from dataclasses import asdict
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import soundfile as sf

from audio_analysis import audio_features, decode, measure
from core import note_ms, parse_txt
from gap_validation import freeze_evidence, propose, verify

CANDIDATES = (
    "Slipknot - Before I Forget", "Basshunter - All I Ever Wanted",
    "Queen - Another One Bites The Dust", "Nina Chuba - Wildberry Lillet",
    "Lizzo - Juice", "System of a Down - Deer Dance",
)


def test_song(source, temporary):
    raw = source.read_bytes()
    original = parse_txt(source)
    analysis = measure(original, audio_features(original.audio), 200)
    evidence = freeze_evidence(original, analysis)
    proposed = propose(original, evidence)
    if proposed is None:
        raise ValueError(f"{source.name}: keine Korrekturanker")
    match, = re.finditer(rb"(?im)^(?:\xef\xbb\xbf)?#GAP:[ \t]*([-+]?\d+(?:[.,]\d+)?)[ \t]*\r?$", raw)
    start, end = match.span(1)
    target = temporary / "variant.txt"
    row = dict(title=f"{original.artist} – {original.title}", original_gap=original.gap,
               proposed_gap=proposed, anchors=asdict(evidence), variants={})
    for label, gap in (("plus", proposed), ("minus", round(2*original.gap-proposed))):
        changed = raw[:start] + str(gap).encode("ascii") + raw[end:]
        target.write_bytes(changed)
        corrected = parse_txt(target)
        assert corrected.gap == gap
        corrected.audio = original.audio
        result = verify(original, corrected, evidence, analysis)
        row["variants"][label] = dict(gap=gap, **result)
    assert sha256(source.read_bytes()).digest() == sha256(raw).digest()
    return row, original, evidence


def listening_sections(row, song, evidence, folder, song_index, *, corrected=None):
    # Choose separated held-out sections. Prefer an actual note with a CTC match
    # as a listening cue. For other sections show the section center explicitly.
    available = evidence.validation
    if not available:
        return []
    indices = (0, len(available)//2, len(available)-1) if corrected else (0, len(available)-1)
    selections = [available[i] for i in dict.fromkeys(indices)]
    wave = decode(song.audio, 22050, 1)[0]
    sections = []
    for index, window in enumerate(selections):
        text = [a for a in evidence.text if a.section == window.section]
        anchor = max(text, key=lambda a: a.confidence, default=window)
        times = [note_ms(song, anchor.beat),
                 note_ms(corrected, anchor.beat) if corrected else note_ms(song, anchor.beat) + row["proposed_gap"] - song.gap,
                 anchor.audio_ms]
        start = max(0, min(times) - 1200)
        end = min(len(wave)/22.05, max(times) + 1450)
        filename = f"song-{song_index+1}-stelle-{index+1}.wav"
        sf.write(folder / filename, wave[round(start*22.05):round(end*22.05)], 22050)
        labels = ["TXT vorher", "TXT nachher", "Erkannter Audiozeitpunkt"]
        buttons = "".join(
            f'<button type="button" data-time="{(time-start)/1000:.3f}">{label} {(time-start):.0f} ms</button>'
            for label, time in zip(labels, times)
        )
        note_info = f"Note {int(anchor.identity.split(':')[1])+1}" if anchor.source == "CTC" else "Mitte des Analyseabschnitts"
        sections.append(f'<section><h3>Stelle {index+1} · {note_info} · ab {start/1000:.1f} s</h3>'
                        f'<audio controls preload="metadata" src="{filename}"></audio>'
                        f'<div>{buttons}</div><output>0 ms</output>'
                        '<label> Tempo <select><option value="1">100 %</option>'
                        '<option value="0.75">75 %</option><option value="0.5">50 %</option>'
                        '<option value="0.35">35 %</option></select></label></section>')
    return sections


def write_report(folder, rows, clips):
    def metrics(variant):
        before, after = variant["before"], variant["after"]
        if not (before and after):
            return "—", "—"
        return (f'{before["abs_ms"]:.0f} → {after["abs_ms"]:.0f} ms',
                f'{before["drift_ms"]:+.0f} → {after["drift_ms"]:+.0f} ms')

    parts = []
    for row, listening in zip(rows, clips):
        plus, minus = row["variants"]["plus"], row["variants"]["minus"]
        absolute, drift = metrics(plus)
        reverse, _ = metrics(minus)
        concordance = (f'{plus["before"]["agreement"]:.0%} → {plus["after"]["agreement"]:.0%}'
                       if plus["before"] and plus["after"] else "—")
        reasons = "Unabhängig bestätigt" if plus["accepted"] else "Nicht verifiziert. " + " ".join(plus["reasons"])
        parts.append(f'<article><h2>{escape(row["title"])}</h2>'
                     f'<p>GAP {row["original_gap"]:.0f} → {row["proposed_gap"]:.0f} ms · {escape(reasons)}</p>'
                     f'<p>{len(row["anchors"]["correction"])} Korrekturanker · {len(row["anchors"]["validation"])} Prüfanker · '
                     f'{plus["text_anchors"]} bestätigende CTC-Anker in {plus["text_sections"]} Prüfabschnitten · '
                     f'GAP-Sicherheit im Ausgangsbefund {plus["gap_confidence"]:.0%}</p>'
                     f'<p>Median |Abweichung| {absolute} · Drift {drift} · Übereinstimmung der Prüfanker {concordance} · Gegenrichtung {reverse}</p>'
                     + "".join(listening) + "</article>")
    write_listening_page(folder, "GAP-Prüfung für sechs Songs", "".join(parts))
    (folder/"messwerte.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def write_listening_page(folder, heading, articles):
    (folder/"bericht.html").write_text("""<!doctype html><html lang="de"><meta charset="utf-8">
<title>Timing-Prüfung · Vorher und Nachher</title>
<style>body{font:16px system-ui;max-width:850px;margin:2rem auto;padding:0 1rem;color:#172135}
article{border-top:1px solid #adb9c6;padding-bottom:1.2rem}section{background:#eff4f9;padding:.6rem 1rem;margin:.75rem 0}
button,select{margin:.3rem;padding:.4rem}audio{width:100%}output{font-variant-numeric:tabular-nums}</style>
<h1>""" + escape(heading) + """</h1>
<p>Die Hörstellen zeigen denselben Ausschnitt mit den erwarteten TXT-Zeiten vor und nach der Korrektur.
Die Tasten springen zu den Markierungen. Prüfe den hörbaren Gesangseinsatz. Ein erkannter Audiozeitpunkt
ist eine Schätzung. Bei einer Abschnittsmitte markiert er keinen einzelnen Einsatz.</p>
""" + articles + """
<script>
for (const section of document.querySelectorAll("section")) {
 const audio = section.querySelector("audio");
 const speed = section.querySelector("select");
 const output = section.querySelector("output");
 speed.onchange = () => { audio.defaultPlaybackRate = audio.playbackRate = Number(speed.value); };
 for (const button of section.querySelectorAll("button")) button.onclick = () => {
  audio.pause();
  audio.currentTime = Number(button.dataset.time);
 };
 const update = () => { output.textContent = Math.round(audio.currentTime * 1000) + " ms"; };
 audio.addEventListener("timeupdate", update);
 audio.addEventListener("seeked", update);
}
</script></html>""", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("songs", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.songs.resolve()):
        parser.error("Der Ausgabepfad muss außerhalb der Songbibliothek liegen.")
    args.output.mkdir(parents=True, exist_ok=True)
    rows, clips = [], []
    with TemporaryDirectory() as work:
        for index, name in enumerate(CANDIDATES):
            source = next(args.songs.rglob(name + ".txt"))
            row, song, evidence = test_song(source, Path(work))
            rows.append(row)
            clips.append(listening_sections(row, song, evidence, args.output, index))
            print(name, row["variants"]["plus"], flush=True)
    write_report(args.output, rows, clips)


if __name__ == "__main__":
    main()
