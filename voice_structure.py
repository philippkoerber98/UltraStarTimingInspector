"""Voice-aware interpretation of UltraStar body markers and conservative duet hints."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VoiceStructure:
    status: str
    note_voices: tuple[int, ...]
    marker_voices: tuple[int, ...]
    split_note_index: int | None = None
    split_line: int | None = None
    explanation: str = ""
    metadata_issues: tuple[str, ...] = ()


def inspect_voice_structure(song) -> VoiceStructure:
    notes = song.notes or []
    markers = tuple(getattr(song, "voice_markers", ()))
    marker_voices = tuple(sorted({voice for _, voice in markers}))
    body_voices = tuple(sorted({note.voice for note in notes}))
    names = getattr(song, "voice_names", {}) or {}

    if markers:
        if len(body_voices) < 2:
            return VoiceStructure("ungeklärt", tuple(n.voice for n in notes), marker_voices,
                                  explanation="Stimmwechsel vorhanden, aber weniger als zwei Stimmen enthalten Noten.")
        missing_names = tuple(f"#P{voice}" for voice in body_voices if not names.get(voice, "").strip())
        return VoiceStructure("explizit gekennzeichnet", tuple(n.voice for n in notes), marker_voices,
                              explanation="P-Stimmwechsel ordnen die Noten explizit Stimmen zu.",
                              metadata_issues=missing_names)

    resets = []
    previous = None
    for index, note in enumerate(notes):
        if previous is not None and note.beat < previous:
            resets.append(index)
        previous = note.beat

    duet_label = "[DUET]" in (song.title or "").upper()
    if duet_label and len(resets) == 1:
        split = resets[0]
        first = notes[:split]
        second = notes[split:]
        monotone = all(a.beat <= b.beat for group in (first, second)
                       for a, b in zip(group, group[1:]))
        if first and second and monotone:
            voices = (1,) * split + (2,) * (len(notes) - split)
            missing_names = tuple(f"#P{voice}" for voice in (1, 2) if not names.get(voice, "").strip())
            return VoiceStructure(
                "vermutetes Duett", voices, (), split_note_index=split,
                split_line=getattr(notes[split], "line", None),
                explanation="[DUET] und genau ein Beat-Rücksprung trennen zwei intern chronologische Blöcke. "
                            "Die TXT-Datei selbst enthält keine P1/P2-Markierungen.",
                metadata_issues=missing_names,
            )

    if duet_label or len([name for name in names.values() if name.strip()]) >= 2:
        return VoiceStructure("ungeklärt", tuple(n.voice for n in notes), marker_voices,
                              explanation=(f"Duett-/Mehrstimmenhinweis, aber {len(resets)} zeitliche Rücksprünge; "
                                           "zwei Stimmen lassen sich nicht eindeutig abgrenzen."))

    if resets:
        return VoiceStructure("ungeklärt", tuple(n.voice for n in notes), marker_voices,
                              explanation=f"{len(resets)} Beat-Rücksprung/Rücksprünge ohne belastbare Stimmenzuordnung.")
    return VoiceStructure("Einzelstimme", tuple(n.voice for n in notes), marker_voices,
                          explanation="Keine expliziten oder strukturell vermuteten Stimmwechsel.")

