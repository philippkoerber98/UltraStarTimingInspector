"""Read-only affine timing proposals from fixed correction and validation anchors."""

from dataclasses import dataclass
from math import isfinite
from statistics import median

import numpy as np
from scipy.stats import theilslopes

from core import note_ms, structural_issues
from global_timing import DRIFT

MIN_CONFIDENCE = .65


@dataclass(frozen=True)
class DriftPlan:
    bpm: float
    gap: int
    scale: float


def _fit(chart, anchors, first_beat):
    """Residual line in milliseconds, relative to the first sung beat."""
    if len(anchors) < 3 or len({anchor.beat for anchor in anchors}) < 3:
        return None
    t0 = note_ms(chart, first_beat)
    times = [note_ms(chart, a.beat) - t0 for a in anchors]
    residuals = [a.residual(chart) for a in anchors]
    slope = float(theilslopes(residuals, times).slope)
    intercept = median(r - slope * t for r, t in zip(residuals, times))
    errors = [abs(r - intercept - slope * t) for r, t in zip(residuals, times)]
    return dict(slope=slope, intercept=intercept, errors=errors,
                median_abs_ms=median(abs(r) for r in residuals))


def propose_drift(chart, evidence):
    """If audio = scale * TXT + shift, BPM' = BPM/scale and GAP' = scale*GAP+shift."""
    if not chart.notes or structural_issues(chart):
        return None
    first_beat = min(n.beat for n in chart.notes)
    fit = _fit(chart, evidence.correction, first_beat)
    if not fit:
        return None
    scale = 1 + fit["slope"]
    if not isfinite(scale) or scale <= 0:
        return None
    shift = fit["intercept"] - fit["slope"] * note_ms(chart, first_beat)
    bpm = round(chart.bpm / scale, 6)
    if bpm <= 0:
        return None
    return DriftPlan(bpm, round(scale * chart.gap + shift), scale)


def uncharted_vocal_sections(chart, features):
    """Flag sustained voicing plus distinct CTC token peaks in chart gaps."""
    log_probs = features["log_probs"]
    count = min(len(log_probs), len(features["f0"]), len(features["rms"]))
    if count < 100:
        return []
    covered = np.zeros(count, dtype=bool)
    for note in chart.notes:
        first = max(0, int((note_ms(chart, note.beat) - 320) // 20))
        last = min(count, int((note_ms(chart, note.beat + note.length) + 320) // 20) + 1)
        if last > first:
            covered[first:last] = True
    logits = log_probs[:count]
    best = logits.argmax(axis=1)
    token_frames = (best != 0) & (logits[np.arange(count), best] > np.log(.55))
    previous = np.r_[False, token_frames[:-1] & (best[:-1] == best[1:])]
    peaks = token_frames & ~previous
    rms = features["rms"][:count]
    voiced = np.isfinite(features["f0"][:count]) & (rms > .18 * np.percentile(rms, 90))
    changes = np.diff(np.r_[False, ~covered, False].astype(int))
    findings = []
    for left, right in zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)):
        for start in range(int(left), int(right) - 99, 50):
            if voiced[start:start + 100].mean() >= .5 and peaks[start:start + 100].sum() >= 4:
                findings.append(start * 20)
                break
    return findings


def _covered(anchors, first, last):
    width = last - first
    beats = sorted(a.beat for a in anchors)
    return (len(beats) >= 4 and beats[-1] - beats[0] >= .60 * width and
            max(b - a for a, b in zip([first, *beats], [*beats, last])) <= .32 * width)


def verify_drift(original, corrected, evidence, analysis, *, uncharted=(), tolerance=200):
    """Validate a parsed trial chart on withheld windows and matching CTC anchors."""
    result = dict(accepted=False, reasons=[], before=None, after=None, text_sections=0,
                  uncharted_ms=list(uncharted))
    reasons = result["reasons"]
    if (original.notes != corrected.notes or original.relative != corrected.relative or
            original.audio != corrected.audio or original.parse_warnings or corrected.parse_warnings or
            structural_issues(original) or structural_issues(corrected) or
            not isfinite(corrected.gap)):
        reasons.append("TXT-Struktur oder Audiozuordnung ungültig.")
        return result

    first, last = min(n.beat for n in original.notes), max(n.beat for n in original.notes)
    width = last - first
    groups = (evidence.correction, evidence.validation)
    sections = [a.section for group in groups for a in group]
    if width <= 0 or len(sections) != len(set(sections)) or not all(
            _covered(group, first, last) for group in groups):
        reasons.append("Zu wenige getrennte Anker oder zu geringe Abdeckung über den Song.")
        return result

    correction = _fit(original, evidence.correction, first)
    before = _fit(original, evidence.validation, first)
    after = _fit(corrected, evidence.validation, first)
    for key, chart, fit in (("before", original, before), ("after", corrected, after)):
        chart_span = note_ms(chart, last) - note_ms(chart, first)
        fit["drift_ms"] = fit["slope"] * chart_span
        fit["landmarks_ms"] = [fit["intercept"] + fraction * fit["drift_ms"] for fraction in (0, .5, 1)]
        result[key] = fit
    metric = analysis["global_timing"].get(DRIFT, {})
    result["confidence"] = metric.get("confidence", 0.)
    if abs(before["drift_ms"]) < tolerance:
        reasons.append("Kein signifikanter linearer Drift auf den unabhängigen Prüfankern.")
    if not metric.get("reliable") or metric.get("state") != "auffällig" or result["confidence"] < MIN_CONFIDENCE:
        reasons.append("Drift-Ausgangsbefund erfüllt die Freigabeschwelle nicht.")
    if (abs(correction["intercept"] - before["intercept"]) > tolerance or
            max(correction["errors"] + before["errors"]) > 1.2 * tolerance):
        reasons.append("Abschnitte widersprechen der linearen Zuordnung. Abschnittssprung oder andere Version möglich.")
    if (abs(after["drift_ms"]) >= min(tolerance, abs(before["drift_ms"])) or
            max(map(abs, after["landmarks_ms"])) > tolerance or
            after["median_abs_ms"] >= before["median_abs_ms"] or
            max(abs(a.residual(corrected)) for a in evidence.validation) > tolerance):
        reasons.append("Restabweichung oder Drift bleibt in den Prüfabschnitten zu groß.")
    if uncharted:
        reasons.append("Stimm- und Textsignale in unnotierten Abschnitten. Abweichende Version möglich.")

    withheld = {a.section for a in evidence.validation}
    text = {}
    for a in evidence.text:
        if a.section in withheld:
            text.setdefault(a.section, []).append(a)
    available = [group for group in text.values() if len(group) >= 2]
    supported = [group for group in available
                 if median(abs(a.residual(corrected)) for a in group) <= tolerance
                 and median(abs(a.residual(corrected)) for a in group) < median(abs(a.residual(original)) for a in group)]
    result["text_sections"] = len(supported)
    text_beats = [a.beat for group in supported for a in group]
    if (len(supported) < 3 or len(supported) != len(available) or
            max(text_beats) - min(text_beats) < .30 * width or
            min(text_beats) > first + .50 * width or max(text_beats) < first + .70 * width):
        reasons.append("Zu wenig unabhängige Textbestätigung über den Song oder widersprüchliche Textanker.")
    result["accepted"] = not reasons
    return result
