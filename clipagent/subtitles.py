"""Subtitle cues, SRT sidecar import and ASS (burn-in) generation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_SRT_TIME = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_TAG_STRIP = re.compile(r"(?<!\w)[#@][A-Za-z0-9_]+")

SUBTITLE_SOURCE_NONE = "none"
SUBTITLE_SOURCE_SIDECAR = "sidecar_srt"
SUBTITLE_SOURCE_CAPTION = "caption_text"
SUBTITLE_SOURCE_STT = "speech_transcription"
SPEECH_TRANSCRIPTION_AVAILABLE = False  # only true when a local STT engine actually ran

_NO_STT_NOTE = (
    "No speech-to-text engine was used for these cues, so they are never "
    "presented as verified spoken dialogue."
)


def subtitle_provenance(source: str, cue_count: int = 0, *, sidecar: str = "") -> dict:
    """Describe honestly where burned-in subtitle cues came from.

    There is no local transcription model, so neither source is a verified
    transcript.  The returned record makes that limitation machine-readable
    instead of implying the words were transcribed from speech.
    """
    normalized = str(source or "none")
    if normalized in {"stt", SUBTITLE_SOURCE_STT} and cue_count > 0:
        return {
            "source": SUBTITLE_SOURCE_STT,
            "label": "local speech transcription",
            "verified_against_speech": True,
            "transcript": True,
            "cue_count": cue_count,
            "note": (
                "Subtitles were transcribed from the clip audio by a local speech-to-text "
                "engine; review them for recognition errors before approving."
            ),
        }
    if normalized in {"sidecar", SUBTITLE_SOURCE_SIDECAR} and cue_count > 0:
        where = f"author-supplied SRT sidecar ({sidecar})" if sidecar else "an author-supplied SRT sidecar"
        note = (
            f"Subtitles were taken from {where}; they were not verified against the audio. "
            + _NO_STT_NOTE
        )
        return {
            "source": SUBTITLE_SOURCE_SIDECAR,
            "label": "author-supplied SRT sidecar",
            "verified_against_speech": False,
            "transcript": False,
            "cue_count": cue_count,
            "note": note,
        }
    if normalized in {"caption", SUBTITLE_SOURCE_CAPTION} and cue_count > 0:
        note = (
            "Subtitles were generated from the approved caption text and timed evenly across "
            "the clip; they are on-screen text, not a transcript of spoken words. " + _NO_STT_NOTE
        )
        return {
            "source": SUBTITLE_SOURCE_CAPTION,
            "label": "caption text (not speech transcription)",
            "verified_against_speech": False,
            "transcript": False,
            "cue_count": cue_count,
            "note": note,
        }
    return {
        "source": SUBTITLE_SOURCE_NONE,
        "label": "none",
        "verified_against_speech": False,
        "transcript": False,
        "cue_count": 0,
        "note": "No subtitle cues were burned in. " + _NO_STT_NOTE,
    }


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str


def _clean_line(text: str) -> str:
    return " ".join(text.replace("\r", " ").replace("\n", " ").split())


def parse_srt(text: str) -> list[Cue]:
    """Parse SubRip text. Tolerates BOM, CRLF, missing indices and '.' ms separator."""
    cues: list[Cue] = []
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    for block in re.split(r"\n\s*\n", cleaned):
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        match = None
        time_index = -1
        for idx, line in enumerate(lines):
            match = _SRT_TIME.search(line)
            if match:
                time_index = idx
                break
        if not match or time_index < 0:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = match.groups()
        start = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1.ljust(3, "0")) / 1000.0
        end = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2.ljust(3, "0")) / 1000.0
        body = _clean_line(" ".join(lines[time_index + 1 :]))
        if end > start and body:
            cues.append(Cue(round(start, 3), round(end, 3), body))
    return cues


def sidecar_srt_path(source: str | Path) -> Path:
    """Author-supplied transcript sidecar: ``<footage name>.srt`` next to the footage."""
    path = Path(source)
    return path.with_suffix(".srt")


def cues_from_sidecar(source: str | Path, start: float, duration: float) -> list[Cue]:
    """Read a sidecar SRT (if present) and shift its cues into a clip window."""
    srt = sidecar_srt_path(source)
    if not srt.is_file():
        return []
    try:
        parsed = parse_srt(srt.read_text(encoding="utf-8-sig"))
    except OSError:
        return []
    window_end = start + duration
    out: list[Cue] = []
    for cue in parsed:
        if cue.end <= start + 0.01 or cue.start >= window_end - 0.01:
            continue
        s = max(cue.start, start) - start
        e = min(cue.end, window_end) - start
        if e - s >= 0.15:
            out.append(Cue(round(s, 3), round(e, 3), cue.text))
    return out


def _wrap(text: str, max_chars: int) -> list[str]:
    words = text.split()
    chunks: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = word
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def split_caption_text(text: str, max_chars: int = 42) -> list[str]:
    """Turn caption body text into short readable subtitle lines.

    Hashtags and @mentions are removed (they are not spoken words).
    """
    cleaned = _TAG_STRIP.sub(" ", text or "")
    cleaned = _clean_line(cleaned)
    if not cleaned:
        return []
    chunks: list[str] = []
    for sentence in _SENTENCE_SPLIT.split(cleaned):
        sentence = sentence.strip()
        if not sentence:
            continue
        if len(sentence) <= max_chars:
            chunks.append(sentence)
            continue
        for part in re.split(r"(?<=[,;:])\s+", sentence):
            part = part.strip()
            if not part:
                continue
            if len(part) <= max_chars:
                chunks.append(part)
            else:
                chunks.extend(_wrap(part, max_chars))
    return chunks


def build_cues_from_text(text: str, duration: float, *, max_chars: int = 42) -> list[Cue]:
    """Distribute caption text across the clip duration, weighted by line length."""
    chunks = split_caption_text(text, max_chars=max_chars)
    if not chunks or duration <= 0:
        return []
    weights = [max(len(chunk), 8) for chunk in chunks]
    total = float(sum(weights))
    cues: list[Cue] = []
    elapsed = 0.0
    for i, (chunk, weight) in enumerate(zip(chunks, weights)):
        seg = duration * weight / total
        start = 0.0 if i == 0 else cues[-1].end
        end = duration if i == len(chunks) - 1 else round(start + seg, 2)
        if end <= start:
            end = round(min(duration, start + 0.2), 2)
        if end > start:
            cues.append(Cue(round(start, 2), round(end, 2), chunk))
    return cues


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    total_cs = int(round(seconds * 100))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    m = (total_s // 60) % 60
    h = total_s // 3600
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    # Braces start override blocks in ASS; backslashes can start escapes.
    return _clean_line(text).replace("\\", "/").replace("{", "(").replace("}", ")")


def write_ass(
    cues: list[Cue],
    output_path: str | Path,
    *,
    width: int,
    height: int,
    font_name: str = "Arial",
    margin_v_fraction: float = 0.12,
) -> Path:
    """Write an Advanced SubStation Alpha file sized for the target resolution."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    font_size = max(16, int(round(height * 0.042)))
    outline = max(1, int(round(height * 0.0026)))
    margin_v = max(16, int(round(height * max(0.0, min(0.45, margin_v_fraction)))))
    margin_lr = max(10, int(round(width * 0.06)))
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
        f"-1,0,0,0,100,100,0,0,1,{outline},0,2,{margin_lr},{margin_lr},{margin_v},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for cue in cues:
        if cue.end <= cue.start or not cue.text.strip():
            continue
        lines.append(
            f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},Default,,0,0,0,,{_ass_escape(cue.text)}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
