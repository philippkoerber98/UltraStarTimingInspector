"""Read-only revalidation of all drift candidates in the saved library export."""
import argparse
import csv
from html import escape
import json
from pathlib import Path
import re

from core import analysis_cache_key, cache_get, parse_txt
from gap_pilot import listening_sections, write_listening_page
from global_timing import DRIFT, GAP
from repair import TOLERANCE, digest, plans_from_file, prepare, save_plans


def reference_id(plan):
    return "song-" + digest(f"{plan.path}|{plan.txt_hash}|{plan.audio_hash}|{plan.new_bpm}|{plan.new_gap}".encode())[:20]


def candidate_rows(report):
    with report.open(newline="", encoding="utf-8-sig") as file:
        rows = [row for row in csv.DictReader(file, delimiter=";")
                if row[DRIFT].split(" · ")[0] == "auffällig"]
    for row in rows:
        row["offset"] = int(re.search(r"· ([+-]?\d+) ms", row[DRIFT])[1])
    return sorted(rows, key=lambda row: -abs(row["offset"]))


def _historical_cache_status(root, path, row):
    try:
        song = parse_txt(path)
        cached = cache_get(root, analysis_cache_key(song, TOLERANCE))
    except (OSError, ValueError):
        return "Kein aktueller Analyse-Cache"
    metric = cached.metrics.get(DRIFT, {}) if cached else {}
    if metric.get("state") == "auffällig" and round(metric["ms"]) == row["offset"]:
        return "Historischer Driftwert stimmt mit aktuellem Cache überein"
    return "Historischer Befund nicht durch aktuellen Cache belegt"


def timing_text(proof):
    before, after = proof.get("before"), proof.get("after")
    if not (before and after):
        return ""
    return " · ".join(f"{label} {start:+.0f} → {end:+.0f} ms"
                      for label, start, end in zip(("Anfang", "Mitte", "Ende"),
                                                   before["landmarks_ms"], after["landmarks_ms"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("songs", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--registry", type=Path, required=True)
    args = parser.parse_args()
    if any(path.resolve().is_relative_to(args.songs.resolve()) for path in (args.output, args.registry)):
        parser.error("Die Ausgaben müssen außerhalb der Bibliothek liegen.")
    candidates = candidate_rows(args.report)
    args.output.mkdir(parents=True, exist_ok=True)
    audit, articles, pending = [], [], {}
    for i, row in enumerate(candidates):
        path = Path(row["TXT"])
        historical = _historical_cache_status(args.songs, path, row)
        captured = {}
        plan = prepare(args.songs, path, kind=DRIFT, capture=captured)
        pending[plan.path] = plan
        proof = plan.verification or {}
        source_type = "GAP und Drift" if row[GAP].split(" · ")[0] == "auffällig" else "Drift ohne bestätigten GAP-Fehler"
        chapters = []
        if plan.accepted:
            chapters = listening_sections({}, captured["original"], captured["evidence"], args.output,
                                           i, corrected=captured["corrected"])
        state = "Verifiziert" if plan.accepted else "Gesperrt"
        bpm, gap = "", ""
        if plan.new_bpm is not None:
            bpm = f"BPM {plan.old_bpm:g} → {plan.new_bpm:.6f}"
            gap = f"GAP {plan.old_gap:g} → {plan.new_gap} ms"
        reasons = plan.reason or " ".join(proof.get("reasons", []))
        timing = timing_text(proof)
        findings = (f'{proof.get("correction_anchors", 0)} Korrekturanker · {proof.get("verification_anchors", 0)} Prüfanker · '
                    f'{proof.get("text_sections", 0)} bestätigende Textabschnitte · {proof.get("confidence", 0):.0%} Drift-Sicherheit')
        live_type = "GAP und Drift" if plan.combined else "Kein kombinierter Befund"
        articles.append(
            f'<article id="{reference_id(plan)}"><h2>{escape(plan.title)}</h2>'
            f'<p>{state} · {escape(source_type)} im Export · {row["offset"]:+} ms</p>'
            f'<p>{historical} · {live_type} in der neuen Messung</p>'
            f'<p>{escape(" · ".join(part for part in (bpm, gap, timing) if part))}</p>'
            f'<p>{escape(findings)}{(" · " + escape(reasons)) if reasons else ""}</p>'
            + "".join(chapters) + "</article>")
        audit.append([plan.title, row["offset"], source_type, live_type, historical, state, plan.old_bpm,
                      plan.new_bpm, plan.old_gap, plan.new_gap, timing, proof.get("confidence"), reasons, plan.path])
        print(i+1, state, plan.title, flush=True)
    with (args.output/"freigaben.csv").open("w", newline="", encoding="utf-8-sig") as file:
        csv.writer(file, delimiter=";").writerows([
            ["Song", "Drift im Export (ms)", "Befund im Export", "Aktuelle Kombination", "Analyse-Cache",
             "Freigabe", "BPM vorher", "BPM nachher", "GAP vorher", "GAP nachher", "Versatz", "Sicherheit", "Begründung", "TXT"],
            *audit])
    count = sum(plan.accepted for plan in pending.values())
    intro = f"<p>{len(audit)} Kandidaten · {count} verifiziert · {len(audit)-count} gesperrt</p>"
    write_listening_page(args.output, "Timing-Drift · Freigaben und Hörvergleich", intro + "".join(articles))
    # One proposal per path. Drift candidates never retain a parallel GAP approval.
    existing = plans_from_file(args.registry)
    existing.update(pending)
    save_plans(args.registry, existing)


if __name__ == "__main__":
    main()
