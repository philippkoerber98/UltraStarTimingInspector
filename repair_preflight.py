"""Read-only preflight of the saved library GAP candidates."""
import argparse
import csv
from html import escape
from pathlib import Path

from repair import prepare, save_plans


def write_report(folder, plans):
    folder.mkdir(parents=True, exist_ok=True)
    titles = ["Song", "Freigabe", "GAP vorher", "GAP vorgeschlagen", "Median vorher (ms)",
              "Median nachher (ms)", "GAP-Sicherheit", "Korrekturanker", "Prüfanker", "CTC-Abschnitte", "Begründung"]
    rows = []
    for plan in sorted(plans, key=lambda p: (not p.accepted, p.title.casefold())):
        proof = plan.verification or {}
        before, after = proof.get("before") or {}, proof.get("after") or {}
        reasons = plan.reason or " ".join(proof.get("reasons", []))
        rows.append([plan.title, "Verifiziert" if plan.accepted else "Gesperrt", plan.old_gap, plan.new_gap,
                     round(before["abs_ms"]) if before else None, round(after["abs_ms"]) if after else None,
                     f'{proof["gap_confidence"]:.0%}' if proof else "",
                     proof.get("correction_anchors"), proof.get("verification_anchors"),
                     proof.get("text_sections"), reasons])
    with (folder/"freigaben.csv").open("w", newline="", encoding="utf-8-sig") as file:
        csv.writer(file, delimiter=";").writerows([titles, *rows])
    header = "".join(f"<th>{escape(title)}</th>" for title in titles)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(value) if value is not None else '')}</td>"
                                 for value in row) + "</tr>" for row in rows)
    accepted = sum(plan.accepted for plan in plans)
    (folder/"freigaben.html").write_text(
        '<!doctype html><html lang="de"><meta charset="utf-8"><title>GAP-Reparaturfreigaben</title>'
        '<style>body{font:15px system-ui;margin:2rem;color:#172135}table{border-collapse:collapse}'
        'th,td{border:1px solid #d5dce7;padding:.45rem;vertical-align:top}th{background:#edf2f8}</style>'
        f'<h1>GAP-Reparaturfreigaben</h1><p>{accepted} verifiziert · {len(rows)-accepted} gesperrt</p>'
        f'<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>',
        encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("songs", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--registry", type=Path, required=True)
    args = parser.parse_args()
    if any(path.resolve().is_relative_to(args.songs.resolve()) for path in (args.output, args.registry)):
        parser.error("Die Ausgaben müssen außerhalb der Songbibliothek liegen.")
    plans = {}
    with args.report.open(newline="", encoding="utf-8-sig") as file:
        for row in csv.DictReader(file, delimiter=";"):
            if row["GAP"].split(" · ")[0] != "auffällig":
                continue
            plan = prepare(args.songs, row["TXT"])
            plans[plan.path] = plan
            print(f"{len(plans)} · {'verifiziert' if plan.accepted else 'gesperrt'} · {plan.title}", flush=True)
    save_plans(args.registry, plans)
    write_report(args.output, list(plans.values()))


if __name__ == "__main__":
    main()
