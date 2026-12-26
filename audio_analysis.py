"""Local Demucs and MMS forced alignment. Cached evidence is independent of chart timing."""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile
import unicodedata

import numpy as np

RATE = 16000
HOP = 320
VERSION = "mms-demucs-1"


def cache_root():
    return Path.home() / ".ultrastar_timing_inspector" / "audio"


def fingerprint(path):
    stat = path.stat()
    return f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}"


@lru_cache(maxsize=2)
def separator(device):
    import torch
    from demucs.api import Separator
    repo = Path(torch.hub.get_dir()) / "checkpoints"
    # This signature is the single checkpoint in the htdemucs default bag.
    checkpoint = repo / "955717e8-8726e21a.th"
    if not checkpoint.is_file():
        raise FileNotFoundError(f"Lokales HTDemucs-Modell fehlt: {checkpoint}")
    return Separator(model="955717e8", repo=repo, device=device, shifts=0)


@lru_cache(maxsize=2)
def acoustic_model(device):
    import torch
    from torchaudio.pipelines import MMS_FA
    checkpoint = Path(torch.hub.get_dir()) / "checkpoints" / "model.pt"
    if not checkpoint.is_file():
        raise FileNotFoundError(f"Lokales MMS-FA-Modell fehlt: {checkpoint}")
    return MMS_FA.get_model(with_star=False).eval().to(device)


def decode(path, rate, channels):
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    output = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path.resolve()), "-map", "0:a:0",
         "-ac", str(channels), "-ar", str(rate), "-f", "f32le", "pipe:1"],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs,
    )
    return np.frombuffer(output.stdout, dtype="<f4").reshape(-1, channels).T.copy()


def emissions(vocals, device):
    import torch
    model = acoustic_model(device)
    pieces = []
    # Keep one second of context on each side of the retained 16 s blocks.
    with torch.inference_mode():
        for start in range(0, len(vocals), 800 * HOP):
            left = max(0, start - 50 * HOP)
            right = min(len(vocals), start + 850 * HOP)
            block = torch.from_numpy(vocals[left:right]).unsqueeze(0).to(device)
            if block.shape[-1] < 400:
                break
            logits, _ = model(block)
            skip = (start - left) // HOP
            pieces.append(logits[0, skip:skip + 800].log_softmax(-1).cpu().numpy())
    return np.concatenate(pieces)


def cached_audio_features(path, keys=None):
    key = hashlib.sha256(f"{VERSION}|{fingerprint(path)}".encode()).hexdigest()
    dest = cache_root() / f"{key}.npz"
    if dest.is_file():
        with np.load(dest, allow_pickle=False) as data:
            return {key: data[key] for key in (data.files if keys is None else keys) if key in data}
    return None


def audio_features(path, *, refresh=False):
    key = hashlib.sha256(f"{VERSION}|{fingerprint(path)}".encode()).hexdigest()
    dest = cache_root() / f"{key}.npz"
    if dest.exists() and not refresh:
        cached = cached_audio_features(path)
        if cached is not None:
            return cached

    import librosa
    import torch
    from scipy.signal import resample_poly

    stereo = decode(path, 44100, 2)
    if stereo.shape[1] < 44100:
        raise ValueError("Audiowiedergabe unter einer Sekunde")
    preferred = "cuda" if torch.cuda.is_available() else "cpu"
    for device in dict.fromkeys((preferred, "cpu")):
        try:
            with torch.inference_mode():
                _, tracks = separator(device).separate_tensor(torch.from_numpy(stereo), 44100)
            vocals = resample_poly(tracks["vocals"].mean(dim=0).cpu().numpy(), 160, 441)
            log_probs = emissions(vocals, device)
            break
        except (torch.cuda.OutOfMemoryError, RuntimeError) as error:
            if device == "cpu" or not any(term in str(error).lower() for term in
                                          ("cuda", "cudnn", "cublas", "out of memory")):
                raise
            acoustic_model.cache_clear()
            separator.cache_clear()
        torch.cuda.empty_cache()

    rms = librosa.feature.rms(y=vocals, frame_length=1024, hop_length=HOP)[0]
    f0 = librosa.yin(vocals, fmin=65, fmax=950, sr=RATE, frame_length=1024, hop_length=HOP)
    # Reject low energy and low periodicity YIN guesses.
    frames = librosa.util.frame(np.pad(vocals, 512), frame_length=1024, hop_length=HOP).T
    lag = np.clip(np.rint(RATE / f0).astype(int), 1, 300)
    positions = np.arange(600)
    head = frames[:, :600]
    tail = frames[np.arange(len(frames))[:, None], lag[:, None] + positions]
    corr = np.sum(head * tail, axis=1) / np.maximum(
        np.linalg.norm(head, axis=1) * np.linalg.norm(tail, axis=1), 1e-10)
    f0[(corr < .72) | (rms < max(.0001, .015 * np.max(rms)))] = np.nan
    waveform = np.array([np.max(np.abs(block)) for block in np.array_split(stereo.mean(axis=0), 1800)])
    vocal_wave = np.array([np.max(np.abs(block)) for block in np.array_split(vocals, 1800)])
    result = dict(log_probs=log_probs, f0=f0, rms=rms, wave=waveform, vocal_wave=vocal_wave,
                  duration=np.array(stereo.shape[1] / 44100), device=np.array(device))
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, delete=False) as temp:
        temp_path = Path(temp.name)
        np.savez_compressed(temp, **result)
    try:
        temp_path.replace(dest)
    finally:
        temp_path.unlink(missing_ok=True)
    return result


def normalized(text):
    text = text.casefold().replace("’", "'").replace("ł", "l").replace("ø", "o")
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if c in "abcdefghijklmnopqrstuvwxyz'")


def align(notes, features):
    import torch
    import torchaudio
    labels = torchaudio.pipelines.MMS_FA.get_dict(star=None)
    parts = [normalized(note.text) for note in notes]
    targets = [labels[c] for part in parts for c in part]
    if not targets:
        raise ValueError("Kein Text im Alphabet des Alignment-Modells")
    log_probs = torch.from_numpy(features["log_probs"])
    # The global path spans the entire audio. CPU keeps the long CTC trellis out of VRAM.
    path, scores = torchaudio.functional.forced_align(
        log_probs.unsqueeze(0), torch.tensor([targets], dtype=torch.int32))
    spans = torchaudio.functional.merge_tokens(path[0], scores[0].exp())
    if len(spans) != len(targets):
        raise ValueError("Unvollständiger CTC-Pfad")
    output = {}
    offset = 0
    for index, part in enumerate(parts):
        if not part:
            continue
        chunk = spans[offset:offset + len(part)]
        offset += len(part)
        start, end = chunk[0].start, chunk[-1].end
        confidence = float(np.mean([token.score for token in chunk]))
        next_frame = spans[offset].start if offset < len(spans) else len(log_probs)
        output[index] = (start, end, confidence, next_frame)
    return output


def measure(song, features, tolerance):
    from scipy.stats import theilslopes

    from core import note_ms
    from global_timing import DRIFT, GAP, estimate
    from dataclasses import replace
    from voice_structure import inspect_voice_structure

    voices = inspect_voice_structure(song)
    if voices.status == "vermutetes Duett":
        song = replace(song, notes=[replace(note, voice=voice)
                                   for note, voice in zip(song.notes, voices.note_voices)])

    tracks = {}
    for index, note in enumerate(song.notes):
        tracks.setdefault(note.voice, []).append((index, note))
    segments = []
    alignment_errors = []
    for voice, indexed_notes in tracks.items():
        try:
            aligned = align([note for _, note in indexed_notes], features)
        except (ValueError, RuntimeError) as error:
            alignment_errors.append(str(error))
            continue
        word = 0
        for position, (index, note) in enumerate(indexed_notes):
            if position and (note.text[:1].isspace() or indexed_notes[position - 1][1].text[-1:].isspace()
                             or note.phrase != indexed_notes[position - 1][1].phrase):
                word += 1
            if position not in aligned:
                continue
            start, end, posterior, next_start = aligned[position]
            expected = note_ms(song, note.beat)
            expected_end = note_ms(song, note.beat + note.length)
            time_ms = start * 20 + 12.5
            inner = features["f0"][start:max(start + 1, end)]
            valid = inner[np.isfinite(inner)]
            midi = 69 + 12 * np.log2(valid / 440) if len(valid) and note.kind in ":*" else []
            # Chart pitch is relative to C. Ignore octaves for plausibility.
            pitch_error = float(np.median(np.abs((midi - note.pitch + 6) % 12 - 6))) if len(midi) else None
            support = posterior * (1 if pitch_error is None or pitch_error <= 2 else .75)
            stop_ms = None
            if pitch_error is not None and pitch_error <= 1.5 and len(valid) >= 2:
                # A length measurement needs an acoustic boundary. Stop at
                # sustained unvoiced audio or a new pitch, before the next token.
                stop = min(next_start, end + 75, len(features["f0"]) - 3)
                for frame in range(max(start + 3, end - 2), stop):
                    contour = features["f0"][frame:frame + 3]
                    contour = contour[np.isfinite(contour)]
                    if not len(contour) or np.all(np.abs(
                            (69 + 12*np.log2(contour/440) - note.pitch + 6) % 12 - 6) > 2):
                        if frame <= next_start - 2:
                            stop_ms = frame * 20.0
                        break
            segments.append(dict(note=index, voice=voice, word=word, expected_ms=expected,
                                 expected_end_ms=expected_end, actual_ms=time_ms,
                                 token_end_ms=end*20+12.5, actual_end_ms=stop_ms,
                                 offset_ms=time_ms-expected, confidence=support, pitch_error=pitch_error))

    words = {}
    for segment in segments:
        words.setdefault((segment["voice"], segment["word"]), []).append(segment)
    for group in words.values():
        onset = group[0]["actual_ms"]
        ending = group[-1]["token_end_ms"]
        for segment in group:
            segment.update(word_actual_ms=onset, word_token_end_ms=ending)
    anchors = [s for s in segments if s["confidence"] >= .48]
    total = len(song.notes)
    coverage = len(anchors) / total
    info = dict(coverage=coverage, anchors=len(anchors), notes=total, findings=[], segments=segments)
    global_result = (estimate(song, features, anchors, tolerance)
                     if voices.status != "ungeklärt" else
                     dict(windows=[], voice_structure_unclear=True))
    info.update(global_timing=global_result, alignment_errors=alignment_errors,
                unsupported_notes=sum(any(c.isalpha() and not normalized(c) for c in n.text)
                                      for n in song.notes),
                tokenless_notes=total-len(segments))
    for label, key in ((GAP, "gap_ms"), (DRIFT, "drift_ms")):
        metric = global_result.get(label)
        if metric is not None:
            info[key] = metric["ms"]
            if metric["state"] == "auffällig":
                info["findings"].append(dict(type=label, ms=metric["ms"], reliable=True))
    ctc_coverage = len(anchors) / max(len(segments), 1)
    info["ctc_text_coverage"] = ctc_coverage
    if len(anchors) < 10:
        return info
    x = np.array([s["expected_ms"] for s in anchors])
    y = np.array([s["offset_ms"] for s in anchors])
    origin = min(note_ms(song, n.beat) for n in song.notes)
    extent = max(note_ms(song, n.beat) for n in song.notes) - origin
    sample = np.linspace(0, len(x)-1, min(len(x), 500), dtype=int)
    slope = float(theilslopes(y[sample], x[sample]).slope) if np.ptp(x) else 0
    intercept = float(np.median(y - slope * (x-origin)))
    residuals = y - intercept - slope * (x-origin)
    noise = float(1.4826 * np.median(np.abs(residuals - np.median(residuals))))
    thirds = [int(np.sum((x-origin >= extent*k/3) & (x-origin <= extent*(k+1)/3))) for k in range(3)]
    pitch = [s["pitch_error"] for s in anchors if s["pitch_error"] is not None]
    pitch_match = float(np.mean(np.asarray(pitch) <= 2)) if pitch else 0
    reliable = (coverage >= .45 and min(thirds) >= 3 and noise <= 220
                and len(tracks) == 1 and len(pitch) >= .2*len(anchors) and pitch_match >= .55)
    drift = slope * extent
    info.update(ctc_gap_ms=intercept, ctc_drift_ms=drift, noise_ms=noise, pitch_match=pitch_match,
                reliable=reliable, confidence=float(np.median([s["confidence"] for s in anchors]))
                * min(1., coverage/.7) * max(0., 1-noise/600) * (.5 + .5*pitch_match))
    findings = info["findings"]
    # Local deviation uses the independent global trend when the two paths agree.
    if (GAP in global_result and DRIFT in global_result and
            global_result.get("ctc_agreement") is not None and
            global_result["ctc_agreement"] >= .65 and global_result["inliers"] >= 4):
        intercept = global_result[GAP]["ms"]
        slope = global_result[DRIFT]["ms"] / global_result["extent_ms"]
        residuals = y - intercept - slope * (x-origin)
    by_note = {segment["note"]:segment for segment in segments}
    def supported_local(segment):
        nearby = [by_note[i] for i in range(segment["note"]-3, segment["note"]+4)
                  if i != segment["note"] and i in by_note]
        return (len(tracks) == 1 and not song.parse_warnings and
                sum(item["confidence"] >= .35 and
                    abs(item["offset_ms"] - intercept - slope*(item["expected_ms"]-origin)) <= 220
                    for item in nearby) >= 2)

    for segment, residual in zip(anchors, residuals):
        segment["local_ms"] = float(residual)
        local_supported = (segment["confidence"] >= .65 and segment["pitch_error"] is not None
                           and segment["pitch_error"] <= 2 and supported_local(segment))
        segment["local_reliable"] = bool(local_supported)
        segment["local_confidence"] = segment["confidence"] if local_supported else 0.
        local_limit = max(tolerance, 3.5*noise, 220)
        if abs(residual) >= local_limit and segment["confidence"] >= .65 and (
                segment["pitch_error"] is not None and segment["pitch_error"] <= 2):
            findings.append(dict(type="Lokale Notenposition", ms=float(residual), note=segment["note"],
                                 reliable=bool(local_supported)))
        if segment["actual_end_ms"] is not None:
            duration_error = ((segment["actual_end_ms"] - segment["actual_ms"]) -
                              (segment["expected_end_ms"] - segment["expected_ms"]) * (1+slope))
            segment["length_ms"] = duration_error
            segment["length_reliable"] = bool(local_supported)
            segment["length_confidence"] = segment["confidence"] if local_supported else 0.
            if abs(duration_error) >= max(tolerance, 3.5*noise, 300) and segment["confidence"] >= .65:
                findings.append(dict(type="Notenlänge", ms=duration_error, note=segment["note"],
                                     reliable=bool(local_supported)))
    return info
