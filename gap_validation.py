"""Read-only GAP proposal and validation using frozen, disjoint audio evidence."""

from dataclasses import dataclass
from statistics import median

from scipy.stats import theilslopes

from core import Song, note_ms, proposed_gap, structural_issues
from global_timing import DRIFT, GAP


@dataclass(frozen=True, slots=True)
class AudioAnchor:
    identity: str
    audio_ms: float
    beat: float
    confidence: float
    source: str
    section: int

    def residual(self, chart: Song) -> float:
        return self.audio_ms - note_ms(chart, self.beat)


@dataclass(frozen=True, slots=True)
class Evidence:
    correction: tuple[AudioAnchor, ...]
    validation: tuple[AudioAnchor, ...]
    text: tuple[AudioAnchor, ...]


def freeze_evidence(chart, analysis):
    """Call once using the original chart. Section IDs refer to its 15 s windows."""
    windows = sorted(analysis["global_timing"]["windows"], key=lambda w: w["section"])
    anchors = tuple(
        AudioAnchor(
            f'window:{w["section"]}', w["time_ms"] + w["offset_ms"],
            (w["time_ms"] - chart.gap) * chart.bpm / 15000,
            float(w["score"]),
            "Pitch und Gesangsaktivität" if w["pitch_and_activity"] else "Gesangsaktivität / Pitch schwach",
            w["section"],
        ) for w in windows
    )
    correction, validation = anchors[::2], anchors[1::2]
    held_out = {a.section for a in validation}
    text = tuple(
        AudioAnchor(f'note:{s["note"]}', s["actual_ms"], chart.notes[s["note"]].beat,
                    s["confidence"], "CTC", int(s["expected_ms"] // 15000))
        for s in analysis["segments"]
        if s["confidence"] >= .48 and int(s["expected_ms"] // 15000) in held_out
        and 1000 <= s["expected_ms"] % 15000 <= 14000
    )
    return Evidence(correction, validation, text)


def propose(chart, evidence):
    """Fit a constant GAP change exclusively to the correction sections."""
    if len(evidence.correction) < 3:
        return None
    return round(proposed_gap(chart.gap, median(a.residual(chart) for a in evidence.correction)))


def _statistics(chart, anchors, span):
    if len(anchors) < 3:
        return None
    positions = [note_ms(chart, a.beat) for a in anchors]
    residuals = [a.residual(chart) for a in anchors]
    spread = max(positions) - min(positions)
    if spread < max(15000, .30 * span):
        return None
    offset = median(residuals)
    return dict(
        offset_ms=offset, abs_ms=median(abs(r) for r in residuals),
        drift_ms=float(theilslopes(residuals, positions).slope * span),
        agreement=sum(abs(r - offset) <= 160 for r in residuals) / len(residuals),
        score=median(a.confidence for a in anchors), spread_ms=spread,
    )


def verify(original, corrected, evidence, analysis, tolerance=200):
    """Evaluate the same fixed anchors against two TXT timelines."""
    timing = analysis["global_timing"]
    gap, drift = timing.get(GAP, {}), timing.get(DRIFT, {})
    result = dict(accepted=False, reasons=[], before=None, after=None, text_sections=0,
                  text_anchors=0, gap_confidence=gap.get("confidence", 0.))
    if (original.bpm != corrected.bpm or original.notes != corrected.notes or
            original.relative != corrected.relative or original.audio != corrected.audio or
            original.parse_warnings or corrected.parse_warnings or
            structural_issues(original) or structural_issues(corrected)):
        result["reasons"].append("TXT-Struktur oder Audiozuordnung ungültig.")
        return result

    groups = (evidence.correction, evidence.validation)
    all_sections = [a.section for group in groups for a in group]
    if len(set(all_sections)) != len(all_sections):
        result["reasons"].append("Korrektur- und Prüfabschnitte überlappen.")
        return result
    span = timing["extent_ms"]
    fit, before = (_statistics(original, group, span) for group in groups)
    after = _statistics(corrected, evidence.validation, span)
    result.update(before=before, after=after, fit=fit)
    if not (fit and before and after):
        result["reasons"].append("Zu wenige unabhängige Abschnitte oder zu geringe Zeitabdeckung.")
        return result

    if (not gap.get("reliable") or gap.get("state") != "auffällig" or abs(gap.get("ms", 0)) < 500 or
            gap.get("confidence", 0) < .65 or not drift.get("reliable") or
            drift.get("state") != "im Toleranzbereich"):
        result["reasons"].append("GAP- oder Drift-Ausgangsbefund erfüllt die Voraussetzungen nicht.")
    if min(fit["agreement"], after["agreement"]) < .75 or min(fit["score"], after["score"]) < .24:
        result["reasons"].append("Abschnitte bestätigen keinen konsistenten Versatz.")
    if not (after["abs_ms"] < before["abs_ms"] and after["abs_ms"] <= tolerance):
        result["reasons"].append("Die absolute Abweichung sinkt nicht ausreichend.")
    if (abs(after["drift_ms"]) > tolerance or abs(before["drift_ms"]) > tolerance or
            abs(after["drift_ms"] - before["drift_ms"]) > 1e-6):
        result["reasons"].append("Drift in den Prüfabschnitten ist nicht im Toleranzbereich.")

    by_section = {}
    validation_sections = {a.section for a in evidence.validation}
    for anchor in evidence.text:
        if anchor.section in validation_sections:
            by_section.setdefault(anchor.section, []).append(anchor)
    confirmed = []
    for group in by_section.values():
        before_text = [abs(a.residual(original)) for a in group]
        after_text = [abs(a.residual(corrected)) for a in group]
        if len(group) >= 2 and median(after_text) < median(before_text) and median(after_text) <= tolerance:
            confirmed.extend(group)
    result["text_anchors"] = len(confirmed)
    result["text_sections"] = len({a.section for a in confirmed})
    if result["text_sections"] < 2:
        result["reasons"].append("Zu wenige Prüfabschnitte mit unabhängiger CTC-Bestätigung.")
    if len(by_section) >= 2 and result["text_sections"] * 2 <= len(by_section):
        result["reasons"].append("CTC in den Prüfabschnitten ist widersprüchlich.")
    result["accepted"] = not result["reasons"]
    return result
