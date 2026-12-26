"""Persistent, file-bound decisions for the manual timing queue."""
import json
import sqlite3
from pathlib import Path

from audio_analysis import fingerprint
from core import db_path
from repair import file_digest

STATUSES = ("Prüfung offen", "Ungeprüft", "Manuell korrigiert", "Original bestätigt",
            "Übersprungen", "Erneute Prüfung erforderlich")
DONE = {"Manuell korrigiert", "Original bestätigt"}


def snapshot(path):
    chart = Path(path)
    if not chart.is_file():
        return None
    from core import parse_txt
    song = parse_txt(chart)
    return dict(txt=file_digest(chart),
                audio=fingerprint(song.audio) if song.audio and song.audio.is_file() else None)


class ReviewStore:
    def __init__(self, root, database=None):
        self.root = str(Path(root).resolve())
        self.database = database or db_path(Path(root))
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS manual_review "
                "(root TEXT NOT NULL, path TEXT NOT NULL, status TEXT NOT NULL, snapshot TEXT, "
                "PRIMARY KEY(root,path))")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS manual_review_position "
                "(root TEXT PRIMARY KEY, path TEXT)")

    def known_paths(self):
        with sqlite3.connect(self.database) as connection:
            return {row[0] for row in connection.execute(
                "SELECT path FROM manual_review WHERE root=? AND status <> 'Ungeprüft'", (self.root,))}

    def status(self, path):
        with sqlite3.connect(self.database) as connection:
            row = connection.execute(
                "SELECT status,snapshot FROM manual_review WHERE root=? AND path=?",
                (self.root, str(path))).fetchone()
        if not row:
            self.set_status(path, "Ungeprüft")
            return "Ungeprüft"
        try:
            current = snapshot(path)
        except (OSError, ValueError):
            current = None
        if current != json.loads(row[1]):
            self.set_status(path, "Erneute Prüfung erforderlich")
            return "Erneute Prüfung erforderlich"
        return row[0]

    def set_status(self, path, status):
        if status not in STATUSES:
            raise ValueError("Unbekannter Prüfstatus")
        proof = snapshot(path)
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO manual_review VALUES(?,?,?,?)",
                (self.root, str(path), status, json.dumps(proof)))

    def position(self):
        with sqlite3.connect(self.database) as connection:
            row = connection.execute(
                "SELECT path FROM manual_review_position WHERE root=?", (self.root,)).fetchone()
        return row[0] if row else None

    def set_position(self, path):
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO manual_review_position VALUES(?,?)",
                (self.root, str(path) if path else None))


def review_required(result, plan, status):
    if status == "Prüfung offen": return True
    if status in DONE:
        return False
    if plan and plan.accepted:
        return False
    if status in {"Übersprungen", "Erneute Prüfung erforderlich"}:
        return True
    metrics = result.metrics
    return bool((plan and not plan.accepted) or
                any(metrics.get(key, {}).get("state") == "auffällig"
                    for key in ("GAP", "Timing-Drift")))


def priority(result):
    values = [abs(metric["ms"]) for key in ("GAP", "Timing-Drift")
              if (metric := result.metrics.get(key, {})).get("ms") is not None]
    if result.deviation_ms is not None:
        values.append(abs(result.deviation_ms))
    return max(values, default=0)


def blocking_reason(result, plan):
    if plan and plan.reason:
        return plan.reason
    if plan and plan.verification:
        reasons = plan.verification.get("reasons") or []
        if reasons:
            return " ".join(reasons)
    if result.metrics.get("Duett", {}).get("conflict"):
        return "Die Stimmen liefern widersprüchliche Zeitmessungen."
    if "Stimmstruktur ungeklärt" in result.error_type:
        return "Die Stimmen lassen sich noch nicht eindeutig zuordnen."
    if result.metrics.get("Timing-Drift", {}).get("state") == "auffällig":
        return "Der Zeitversatz verändert sich im Song. Eine automatische Korrektur ist nicht bestätigt."
    if result.metrics.get("GAP", {}).get("state") == "auffällig":
        return "Der globale Versatz ist auffällig. Es fehlen ausreichende unabhängige Prüfabschnitte."
    return "Für diesen Song liegt keine bestätigte automatische Timing-Korrektur vor."
