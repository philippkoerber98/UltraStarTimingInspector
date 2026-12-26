"""Estimate global timing from the vocal activity and pitch, independently of lyrics."""
import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.stats import theilslopes

FRAME_MS = 20
GAP = "GAP"
DRIFT = "Timing-Drift"


def window_evidence(chart, pitch, activity, *, activity_mask=None):
    """Correlate disjoint chart windows against an extended audio neighborhood."""
    if len(chart) < 500 or not np.any(chart >= -1):
        return []
    active = chart >= -1
    pitched = chart >= 0
    template = gaussian_filter1d(active.astype(float), 2)
    offsets = np.arange(-300, 301)
    centers = []
    for left in range(0, len(chart), 750):
        right = min(len(chart), left + 750)
        idx = np.arange(left, right, 2)
        mask = pitched[idx]
        cue = template[idx]
        if len(idx) < 150 or np.sum(active[idx]) < 45:
            continue
        indices = idx[None, :] + offsets[:, None]
        valid = (indices >= 0) & (indices < len(activity))
        if not np.any(valid):
            continue
        indices = np.clip(indices, 0, len(activity) - 1)
        level = np.where(valid, activity[indices], 0)
        usable = np.ones(len(idx), dtype=bool) if activity_mask is None else activity_mask[idx]
        if usable.sum() < 90:
            continue
        reference = cue[usable] - cue[usable].mean()
        level = level[:, usable]
        centered = level - level.mean(axis=1, keepdims=True)
        rhythm = (np.einsum('ij,j->i', centered, reference)) / np.maximum(
            np.linalg.norm(centered, axis=1) * np.linalg.norm(reference), 1e-8)
        has_melody = mask.sum() >= 40 and len(np.unique(chart[idx[mask]])) >= 3
        melody = None
        if has_melody:
            observed = pitch[indices[:, mask]]
            distance = np.abs((observed - chart[idx[mask]] + 6) % 12 - 6)
            support = np.exp(-.5 * (distance / 1.1) ** 2) - .22
            melody = np.mean(np.where(np.isfinite(observed) & valid[:, mask], support, 0), axis=1)
        score = .58 * rhythm + .42 * melody if melody is not None else rhythm
        best = int(score.argmax())
        lag = offsets[best]
        other = np.max(score[np.abs(offsets - lag) >= 23])
        margin = score[best] - other
        near = np.abs(offsets - lag) <= 10
        corroborated = (melody is not None and np.max(melody[near]) >= .18
                        and np.max(rhythm[near]) >= .32)
        if abs(lag) < 295 and score[best] >= .24 and margin >= .035:
            center = float(np.mean(idx[active[idx]])) * FRAME_MS
            # The comparison reads audio at chart frame + lag.
            centers.append(dict(section=left // 750, time_ms=center, offset_ms=int(lag)*FRAME_MS,
                                score=float(score[best]), margin=float(margin),
                                pitch_and_activity=bool(corroborated)))
    return centers


def estimate(song, features, anchors, tolerance):
    from core import note_ms

    tolerance = max(1, tolerance)
    origin = min(note_ms(song, n.beat) for n in song.notes)
    extent = max(note_ms(song, n.beat) for n in song.notes) - origin
    result = dict(windows=[], origin_ms=origin, extent_ms=extent)
    if len({note.voice for note in song.notes}) > 1:
        result.update(duet_version=DUET_TIMING_VERSION, correction_allowed=False)
    if extent < 15000:
        return result
    rms = features["rms"]
    peak = float(np.percentile(rms, 95))
    if peak < 1e-5:
        return result
    envelope = np.clip((20*np.log10(np.maximum(rms / peak, 1e-6)) + 35) / 30, 0, 1)
    pitch = 69 + 12*np.log2(features["f0"]/440)
    activity = gaussian_filter1d(np.maximum(envelope*.72, np.isfinite(pitch)*.78), 2)
    charts = {voice: np.full(len(activity) + 301, -2, dtype=np.int16)
              for voice in {n.voice for n in song.notes}}
    for note in song.notes:
        chart = charts[note.voice]
        a = round(note_ms(song, note.beat) / FRAME_MS)
        b = round(note_ms(song, note.beat + note.length) / FRAME_MS)
        if b > 0 and a < len(chart):
            chart[max(0, a):min(len(chart), b)] = note.pitch % 12 if note.kind in ":*" else -1
    if len(charts) > 1:
        return estimate_voices(song, charts, activity, pitch, anchors, tolerance, origin, extent)
    windows = window_evidence(chart, pitch, activity)
    return fit_windows(windows, anchors, tolerance, origin, extent)


def fit_windows(windows, anchors, tolerance, origin, extent):
    result = dict(windows=windows, origin_ms=origin, extent_ms=extent)
    result["windows"] = windows
    if len(windows) < 4:
        return result
    x = np.array([w["time_ms"] - origin for w in windows])
    y = np.array([w["offset_ms"] for w in windows])
    if not np.ptp(x):
        return result
    slope = float(theilslopes(y, x).slope)
    gap = float(np.median(y - slope*x))
    inliers = np.abs(y - gap - slope*x) <= 160
    if inliers.sum() < 4 or np.ptp(x[inliers]) < .50*extent:
        return result
    slope = float(theilslopes(y[inliers], x[inliers]).slope)
    gap = float(np.median(y[inliers] - slope*x[inliers]))
    residual = y[inliers] - gap - slope*x[inliers]
    noise = max(30., float(1.4826*np.median(np.abs(residual))))
    drift = slope * extent
    strong = sum(w["pitch_and_activity"] for w, selected in zip(windows, inliers) if selected)
    ctc_error = [a["offset_ms"] - (gap + slope*(a["expected_ms"]-origin)) for a in anchors]
    ctc_agreement = (float(np.mean(np.abs(ctc_error) <= 240)) if len(ctc_error) >= 10 else None)
    if ctc_agreement is not None and ctc_agreement < .5:
        supported = False
    else:
        supported = bool(inliers.mean() >= .65 and noise <= 120 and (
            strong >= 3 or (ctc_agreement is not None and ctc_agreement >= .65 and strong >= 1)))
    xx = x[inliers]
    slope_error = 2*noise / np.sqrt(np.sum((xx - xx.mean())**2))
    bounds = (40 + 2*noise/np.sqrt(len(xx)) + slope_error*abs(xx.mean()),
              35 + slope_error*extent)
    for w, accepted in zip(windows, inliers):
        w["inlier"] = bool(accepted)
    result.update(ctc_agreement=ctc_agreement, inliers=int(inliers.sum()), noise_ms=noise,
                  pitch_activity_windows=strong)
    for key, value, bound in zip((GAP, DRIFT), (gap, drift), bounds):
        reliable = supported and bound <= tolerance and (key == GAP or np.ptp(xx) >= .65*extent)
        state = "unsicher"
        if reliable and abs(value) - bound >= tolerance:
            state = "auffällig"
        elif reliable and abs(value) + bound < tolerance:
            state = "im Toleranzbereich"
        result[key] = dict(ms=value, uncertainty_ms=float(bound), reliable=bool(reliable), state=state,
                           confidence=float(inliers.mean()*max(0., 1-bound/(2*tolerance)))
                           if reliable else 0.)
    return result


DUET_TIMING_VERSION = 1


def estimate_voices(song, charts, activity, pitch, anchors, tolerance, origin, extent):
    from core import note_ms

    stacked = np.stack(list(charts.values()))
    active = stacked >= -1
    counts = active.sum(axis=0)
    union = np.where(counts == 1, stacked.max(axis=0), np.where(counts > 1, -1, -2))
    joint = fit_windows(window_evidence(union, pitch, activity), anchors,
                        tolerance, origin, extent)
    result = dict(joint, joint=joint, voices={}, overlap_ms=int(np.count_nonzero(counts > 1)*FRAME_MS),
                  duet_version=DUET_TIMING_VERSION, correction_allowed=False)
    # CTC sees a mixed stem. A token during chart overlap, or one claimed
    # by two voices at the same acoustic instant, cannot confirm both.
    by_frame = {}
    for anchor in anchors:
        frame = round((anchor["actual_ms"] - 12.5) / FRAME_MS)
        by_frame.setdefault(frame, set()).add(anchor["voice"])
    for index, (voice, chart) in enumerate(charts.items()):
        other = counts - active[index]
        own = []
        for anchor in anchors:
            if anchor["voice"] != voice:
                continue
            expected = round(anchor["expected_ms"] / FRAME_MS)
            actual = round((anchor["actual_ms"] - 12.5) / FRAME_MS)
            if (0 <= expected < len(other) and not other[expected]
                    and not any(by_frame.get(frame, set()) - {voice}
                                for frame in range(actual-2, actual+3))):
                own.append(anchor)
        notes = [note for note in song.notes if note.voice == voice]
        start = min(note_ms(song, n.beat) for n in notes)
        span = max(note_ms(song, n.beat) for n in notes) - start
        masked = np.where(other == 0, chart, -2)
        windows = window_evidence(masked, pitch, activity, activity_mask=other == 0)
        measured = fit_windows(windows, own, tolerance, start, span)
        # Report text/pitch onset measurements separately from correlation.
        pitched = [a for a in own if a["confidence"] >= .65 and
                   a["pitch_error"] is not None and a["pitch_error"] <= 2]
        groups = {}
        for anchor in pitched:
            section = int(anchor["expected_ms"] // 15000)
            groups.setdefault(section, []).append(anchor)
        text_windows = [dict(section=section,
                             time_ms=float(np.median([a["expected_ms"] for a in group])),
                             offset_ms=float(np.median([a["offset_ms"] for a in group])),
                             score=float(np.median([a["confidence"] for a in group])),
                             pitch_and_activity=False)
                        for section, group in sorted(groups.items()) if len(group) >= 4]
        text = fit_windows(text_windows, [], tolerance, start, span)
        onset = {}
        if pitched:
            median = float(np.median([a["offset_ms"] for a in pitched]))
            consistent = [a for a in pitched if abs(a["offset_ms"] - median) <= tolerance]
            sections = {int(a["expected_ms"] // 15000) for a in consistent}
            onset = dict(ms=median, sections=len(sections), anchors=len(consistent),
                         supported=len(sections) >= 3 and len(consistent) >= 8
                         and len(consistent) >= .65 * len(pitched))
        measured.update(text_pitch=text, exclusive_anchors=len(own), onset_gap=onset)
        result["voices"][str(voice)] = measured

    def at(fit, time):
        return fit[GAP]["ms"] + fit[DRIFT]["ms"] * (time-fit["origin_ms"]) / fit["extent_ms"]

    votes = [joint]
    for voice in result["voices"].values():
        votes.extend((voice, voice["text_pitch"]))
    votes = [fit for fit in votes if all(key in fit for key in (GAP, DRIFT))]
    conflicting = any(abs(at(left, instant)-at(right, instant)) > tolerance
                      for i, left in enumerate(votes) for right in votes[i+1:]
                      if all(fit.get("inliers", 0) >= 4 and fit["noise_ms"] <= 120
                             for fit in (left, right))
                      for instant in (origin, origin + extent))
    supported = all(
        all(voice.get(key, {}).get("reliable") for key in (GAP, DRIFT))
        or (all(key in voice["text_pitch"] for key in (GAP, DRIFT))
            and voice["text_pitch"]["inliers"] >= 4
            and voice["text_pitch"]["inliers"] >= .65 * len(voice["text_pitch"]["windows"])
            and voice["text_pitch"]["noise_ms"] <= 120
            and all(voice["text_pitch"][key]["uncertainty_ms"] <= tolerance for key in (GAP, DRIFT)))
        for voice in result["voices"].values())
    result["voice_conflict"] = conflicting
    onset_votes = [voice["onset_gap"] for voice in result["voices"].values()
                   if voice["onset_gap"].get("supported")]
    stable_joint = joint.get(DRIFT, {}).get("state") == "im Toleranzbereich"
    if stable_joint and len(onset_votes) > 1:
        conflicting |= np.ptp([vote["ms"] for vote in onset_votes]) > tolerance
    result["voice_conflict"] = bool(conflicting)
    result["correction_allowed"] = bool(not conflicting and supported and
                                         all(joint.get(key, {}).get("reliable") for key in (GAP, DRIFT)))
    if not result["correction_allowed"]:
        for key in (GAP, DRIFT):
            if key in joint:
                result[key] = dict(joint[key], reliable=False, confidence=0., state="unsicher")
        if (not conflicting and stable_joint and len(onset_votes) == len(charts)
                and joint.get(GAP, {}).get("reliable")):
            gap = float(np.median([vote["ms"] for vote in onset_votes]))
            disagreement = abs(joint[GAP]["ms"] - gap)
            bound = joint[GAP]["uncertainty_ms"] + disagreement
            if bound <= tolerance:
                state = ("auffällig" if abs(gap) - bound >= tolerance else
                         "im Toleranzbereich" if abs(gap) + bound < tolerance else "unsicher")
                result[GAP] = dict(ms=gap, uncertainty_ms=bound, reliable=True, state=state,
                                   confidence=joint[GAP]["confidence"] * (1 - disagreement/(2*tolerance)))
    return result
