"""Prepare blinded listening trials and score manually annotated reference times."""
import argparse
import csv
from html import escape
import json
from pathlib import Path
from statistics import median

from audio_analysis import audio_features, decode, measure, normalized
from core import note_ms, parse_txt
from pilot import HOLDOUT


def prepare(root, output):
    import soundfile as sf
    output.mkdir(parents=True, exist_ok=True)
    records = []
    sections = []
    for pattern in (HOLDOUT[0], HOLDOUT[2], HOLDOUT[4], HOLDOUT[5]):
        song = parse_txt(next(root.rglob(pattern)))
        info = measure(song, audio_features(song.audio), 200)
        audio = decode(song.audio, 22050, 1)[0]
        segments = {segment["note"]:segment for segment in info["segments"]}
        used = []
        for fraction in (.18, .5, .82):
            candidates = [i for i in range(1,len(song.notes)) if i not in used
                          and normalized(song.notes[i].text) and song.notes[i].voice == 1
                          and note_ms(song, song.notes[i].beat - song.notes[i-1].beat -
                                      song.notes[i-1].length) - song.gap >= 210]
            if not candidates:
                continue
            index = min(candidates, key=lambda i: abs(i/len(song.notes)-fraction))
            used.append(index)
            note = song.notes[index]
            expected = note_ms(song, note.beat)
            first = max(0, round(expected - 1100 - 190*fraction))
            last = round(expected + 1450)
            trial = f"R{len(records)+1:02d}"
            filename = f"{trial}.wav"
            sf.write(output/filename, audio[round(first*22.05):round(last*22.05)], 22050)
            segment = segments.get(index, {})
            records.append(dict(id=trial, title=song.title, chart_ms=expected, clip_start_ms=first,
                                chart_end_ms=note_ms(song,note.beat+note.length),
                                automatic_onset_ms=segment.get("actual_ms"),
                                automatic_end_ms=segment.get("actual_end_ms")))
            sections.append(f'<section data-id="{trial}"><h2>{trial} · {escape(song.title)}</h2>'
                            f'<p>Gesuchte Silbe: <strong>{escape(note.text.strip())}</strong></p>'
                            f'<audio controls preload="metadata" src="{filename}"></audio>'
                            '<p><label>Abspieltempo <select class="speed"><option value="1">Normal</option><option value="0.75">Langsam (75 %)</option><option value="0.5">Sehr langsam (50 %)</option><option value="0.35">Extra langsam (35 %)</option></select></label></p>'
                            '<div class="position-controls">'
                            '<label>Position im Clip <input class="position" type="number" min="0" step="1" disabled> ms</label>'
                            '<button type="button" data-step="-50" disabled>−50 ms</button>'
                            '<button type="button" data-step="-10" disabled>−10 ms</button>'
                            '<button type="button" data-step="10" disabled>+10 ms</button>'
                            '<button type="button" data-step="50" disabled>+50 ms</button>'
                            '</div>'
                            '<p><label>Einsatz (ms im Clip) <input class="on" type="number" min="0"></label> '
                            '<button data-for="on">Wiedergabeposition übernehmen</button></p>'
                            '<p><label>Ende (ms im Clip) <input class="off" type="number" min="0"></label> '
                            '<button data-for="off">Wiedergabeposition übernehmen</button></p></section>')
    (output/"predictions.json").write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding="utf8")
    (output/"review.html").write_text("""<!doctype html><html lang="de"><meta charset="utf-8">
<title>UltraStar · Hörprüfung</title>
<style>body{font:17px system-ui;max-width:740px;margin:36px auto;padding:0 16px}
section{padding:10px 0;border-top:1px solid #bbb}input{width:7em}audio{width:100%}button{padding:.35rem}select{font-size:1rem;padding:.3rem}
.position-controls{display:flex;align-items:center;gap:.45rem;flex-wrap:wrap;margin:.6rem 0}
.position-controls label{font-variant-numeric:tabular-nums}
.position{width:5.5em}</style>
<h1>Gesangseinsätze und Notengrenzen überprüfen</h1>
<p>Markiere den hörbaren Beginn der angegebenen Silbe und, wenn eindeutig, das Ende der gesungenen Note.
Bei unklaren Stellen lass das jeweilige Feld leer. Die Position im Clip wird in Millisekunden angezeigt. Pausiere zum Markieren. Mit ±10 ms oder ±50 ms kannst du die Position verschieben. Klick anschließend auf „Wiedergabeposition übernehmen“ beim Einsatz oder Ende.</p>
<button id="export">Bestätigte Zeiten als CSV speichern</button>
"""+"".join(sections)+r"""
<script>
for (const section of document.querySelectorAll("section[data-id]")) {
 const audio = section.querySelector("audio");
 const speed = section.querySelector(".speed");
 const speedStorageKey = "usi-review-speed";
 try {
  const savedSpeed = localStorage.getItem(speedStorageKey);
  if (Array.from(speed.options).some(option => option.value === savedSpeed)) {
   speed.value = savedSpeed;
  }
 } catch {}
 const applySpeed = () => {
  audio.defaultPlaybackRate = Number(speed.value);
  audio.playbackRate = Number(speed.value);
 };
 applySpeed();
 audio.addEventListener("loadedmetadata", applySpeed);
 speed.addEventListener("change", () => {
  applySpeed();
  try { localStorage.setItem(speedStorageKey, speed.value); } catch {}
 });
 const position = section.querySelector(".position");
 const steps = section.querySelectorAll("[data-step]");
 let animation;
 const elapsedMs = () => Math.round(audio.currentTime * 1000);

 function updatePosition() {
  if (document.activeElement !== position) position.value = elapsedMs();
 }

 function syncDuration() {
  if (!Number.isFinite(audio.duration)) return;
  position.disabled = false;
  position.max = Math.round(audio.duration * 1000);
  for (const button of steps) button.disabled = false;
  updatePosition();
 }

 function seek(ms) {
  if (!Number.isFinite(ms) || !Number.isFinite(audio.duration)) return;
  audio.pause();
  audio.currentTime = Math.min(audio.duration, Math.max(0, ms / 1000));
  position.value = elapsedMs();
 }

 function animate() {
  updatePosition();
  if (!audio.paused && !audio.ended) animation = requestAnimationFrame(animate);
 }

 for (const event of ["loadedmetadata", "durationchange"]) audio.addEventListener(event, syncDuration);
 for (const event of ["timeupdate", "seeked", "pause", "ended"]) audio.addEventListener(event, updatePosition);
 audio.addEventListener("play", () => {
  cancelAnimationFrame(animation);
  animate();
 });
 position.addEventListener("change", () => {
  if (position.value === "") position.value = elapsedMs();
  else seek(position.valueAsNumber);
 });
 position.addEventListener("keydown", event => {
  if (event.key === "Enter") position.blur();
 });
 position.addEventListener("blur", updatePosition);
 for (const button of steps) button.onclick = () => seek(elapsedMs() + Number(button.dataset.step));
 syncDuration();
}
for(const field of document.querySelectorAll("input.on, input.off")) {
 const key="usi-reference-15-"+field.closest("section").dataset.id+"-"+field.className
 try { field.value=localStorage.getItem(key)||""; } catch {}
 field.addEventListener("input",()=>{
  try { localStorage.setItem(key,field.value); } catch {}
 })
}
for(const button of document.querySelectorAll("[data-for]")) button.onclick=()=>{
 const section=button.closest("section"), audio=section.querySelector("audio")
 audio.pause()
 const field=section.querySelector("."+button.dataset.for)
 field.value=Math.round(audio.currentTime*1000)
 field.dispatchEvent(new Event("input"))
}
document.getElementById("export").onclick=()=>{
 const rows=["id,onset_ms,end_ms"]
 for(const item of document.querySelectorAll("section")) rows.push([item.dataset.id,item.querySelector(".on").value,item.querySelector(".off").value].join(","))
 const url=URL.createObjectURL(new Blob([rows.join("\n")],{type:"text/csv"}))
 const link=document.createElement("a"); link.href=url; link.download="bestaetigte-zeiten.csv"; link.click()
 setTimeout(()=>URL.revokeObjectURL(url),2000)
}
</script></html>""",encoding="utf8")


def score(output, annotations):
    predictions = {row["id"]:row for row in json.loads((output/"predictions.json").read_text(encoding="utf8"))}
    with annotations.open(newline="", encoding="utf-8-sig") as file:
        rows = list(csv.DictReader(file))
    for label, chart_key in (("onset", "chart_ms"),("end", "chart_end_ms")):
        errors = {"chart":[], "automatic":[]}
        for row in rows:
            if not row.get(label+"_ms"):
                continue
            reference = predictions[row["id"]]
            actual = reference["clip_start_ms"] + float(row[label+"_ms"])
            errors["chart"].append(reference[chart_key] - actual)
            automatic = reference["automatic_"+label+"_ms"]
            if automatic is not None:
                errors["automatic"].append(automatic - actual)
        for method, values in errors.items():
            summary = dict(n=len(values), median_bias_ms=median(values),
                           median_abs_error_ms=median(abs(x) for x in values)) if values else dict(n=0)
            print(label, method, summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("songs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--score", type=Path)
    args = parser.parse_args()
    if args.score:
        score(args.output,args.score)
    else:
        prepare(args.songs,args.output)
