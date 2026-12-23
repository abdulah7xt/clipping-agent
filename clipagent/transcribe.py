"""Optional local speech-to-text for accurate subtitles.

No speech-recognition model is bundled with this project and none is ever
downloaded automatically.  When the brief sets ``transcribe_audio: true`` the
pipeline uses a locally installed engine *and a locally cached model* if one
exists (faster-whisper or openai-whisper); otherwise it reports that
transcription is unavailable and falls back to sidecar SRT / caption text
instead of inventing dialogue.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import Settings
from .media import MediaError, run_command
from .subtitles import Cue

STT_BACKENDS = ("faster_whisper", "whisper")
DEFAULT_STT_MODEL = "small"

SegmentFn = Callable[[Path], "list[dict]"]


class TranscriptionUnavailable(RuntimeError):
    """Raised when no local speech-to-text engine/model is available."""


def available_backend() -> str | None:
    """Name of an installed STT library, if any (models may still be missing)."""
    for name in STT_BACKENDS:
        if importlib.util.find_spec(name):
            return name
    return None


def _model_caches() -> dict[str, bool]:
    home = Path.home()
    return {
        "whisper": (home / ".cache" / "whisper").is_dir(),
        "huggingface": (home / ".cache" / "huggingface").is_dir(),
        "project_models": (Path(__file__).resolve().parent.parent / "models").is_dir(),
    }


def capabilities(model: str = DEFAULT_STT_MODEL) -> dict:
    """Honest STT capability report: operational requires engine AND model.

    Neither is downloaded by this function; it only inspects what exists.
    """
    backend = available_backend()
    caches = _model_caches()
    engines = {name: importlib.util.find_spec(name) is not None for name in STT_BACKENDS}
    cached_model = False
    if backend == "whisper":
        cached_model = _cached_whisper_model(model) is not None
    elif backend == "faster_whisper":
        # Exact model cache cannot be proven cheaply; only a cache directory.
        cached_model = caches["huggingface"] or caches["project_models"]
    operational = backend is not None and cached_model
    if operational:
        reason = f"{backend} is installed and a local model cache was found."
    elif backend is None:
        reason = "No speech-to-text engine is installed; nothing will be downloaded automatically."
    else:
        reason = f"{backend} is installed but no cached '{model}' model was found; transcription is not operational."
    return {
        "backend": backend,
        "engines": engines,
        "model_caches": caches,
        "model": model,
        "cached_model_found": cached_model,
        "operational": operational,
        "reason": reason,
        "note": "Operational is only true with both an engine and a cached model; it is never inferred.",
    }


def extract_audio(
    settings: Settings,
    source: str | Path,
    start: float,
    duration: float,
    output: str | Path,
    *,
    timeout: float = 120,
) -> Path:
    """Extract the clip window as 16 kHz mono WAV for transcription."""
    if not settings.ffmpeg_bin:
        raise TranscriptionUnavailable("ffmpeg not found; cannot extract audio")
    wav = Path(output)
    wav.parent.mkdir(parents=True, exist_ok=True)
    command = [
        settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-nostats",
        "-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.05, duration):.3f}",
        "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", str(wav),
    ]
    try:
        proc = run_command(command, timeout=timeout)
    except MediaError as exc:
        raise TranscriptionUnavailable(f"could not extract audio: {exc}") from exc
    if proc.returncode != 0 or not wav.is_file() or wav.stat().st_size == 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        raise TranscriptionUnavailable(f"could not extract audio for transcription: {tail}")
    return wav


def _cached_whisper_model(model: str) -> Path | None:
    cache = Path.home() / ".cache" / "whisper"
    candidate = cache / f"{model}.pt"
    return candidate if candidate.is_file() else None


def _wav_samples(wav: Path):
    """Read our 16 kHz mono PCM WAV as float32 samples.

    Passing samples avoids faster-whisper's av-based file decoder (which can be
    incompatible with newer av releases) - FFmpeg already decoded the source.
    """
    import wave

    import numpy as np

    with wave.open(str(wav), "rb") as handle:
        frames = handle.readframes(handle.getnframes())
        channels = handle.getnchannels()
        sample_width = handle.getsampwidth()
    if sample_width != 2:
        raise TranscriptionUnavailable(f"expected 16-bit PCM WAV, got {sample_width * 8}-bit")
    data = np.frombuffer(frames, dtype=np.int16).astype("float32") / 32768.0
    if channels == 2:
        data = data.reshape(-1, 2).mean(axis=1)
    return data


def _default_segments(
    wav: Path, model: str, language: str | None, *, compute_type: str = "default", cpu_threads: int = 0
) -> list[dict]:
    backend = available_backend()
    if backend == "faster_whisper":
        from faster_whisper import WhisperModel

        try:
            loaded = WhisperModel(
                model,
                local_files_only=True,
                compute_type=compute_type,
                cpu_threads=cpu_threads,
            )  # never downloads
        except Exception as exc:  # noqa: BLE001 - model/cache errors vary by version
            raise TranscriptionUnavailable(
                f"faster-whisper is installed but the '{model}' model is not cached locally ({exc}); "
                "download it yourself once or set STT_MODEL to a cached model"
            ) from exc
        segments, _info = loaded.transcribe(_wav_samples(wav), language=language, word_timestamps=True)
        return [
            {
                "start": s.start,
                "end": s.end,
                "text": s.text,
                "words": [
                    {"word": w.word, "start": w.start, "end": w.end} for w in (s.words or [])
                ],
            }
            for s in segments
        ]
    if backend == "whisper":
        import whisper

        if _cached_whisper_model(model) is None:
            raise TranscriptionUnavailable(
                f"openai-whisper is installed but the '{model}' model is not cached locally; "
                "run whisper once yourself to download it (this agent never downloads models)"
            )
        result = whisper.load_model(model).transcribe(str(wav), language=language, word_timestamps=True)
        return [
            {
                "start": s.get("start", 0.0),
                "end": s.get("end", 0.0),
                "text": s.get("text", ""),
                "words": [
                    {"word": w.get("word", ""), "start": w.get("start", 0.0), "end": w.get("end", 0.0)}
                    for w in (s.get("words") or [])
                ],
            }
            for s in result.get("segments", [])
        ]
    raise TranscriptionUnavailable(
        "No speech-to-text engine is installed (faster-whisper or openai-whisper). "
        "Subtitles remain caption/sidecar-derived; dialogue is never invented."
    )


@dataclass(frozen=True)
class Word:
    """One word with measured timestamps (never invented)."""

    text: str
    start: float
    end: float


@dataclass
class TranscriptionResult:
    cues: list[Cue]
    words: list[Word]
    backend: str
    word_timestamps: bool

    def to_dict(self) -> dict:
        return {
            "backend": self.backend,
            "word_timestamps": self.word_timestamps,
            "cues": [{"start": cue.start, "end": cue.end, "text": cue.text} for cue in self.cues],
            "words": [{"text": word.text, "start": word.start, "end": word.end} for word in self.words],
        }


def _normalize_words(segments: list[dict], duration: float) -> list[Word]:
    """Keep only words with usable measured timestamps, clamped to the window."""
    words: list[Word] = []
    for segment in segments or []:
        for raw in segment.get("words") or []:
            text = " ".join(str(raw.get("word") or raw.get("text") or "").split())
            start, end = raw.get("start"), raw.get("end")
            if not text or start is None or end is None:
                continue
            s = max(0.0, float(start))
            e = min(float(duration), float(end))
            if e > s:
                words.append(Word(text, round(s, 3), round(e, 3)))
    words.sort(key=lambda item: (item.start, item.end))
    monotonic: list[Word] = []
    for word in words:
        if monotonic and word.start < monotonic[-1].start:
            continue
        monotonic.append(word)
    return monotonic


def transcribe(
    settings: Settings,
    source: str | Path,
    start: float,
    duration: float,
    *,
    workdir: str | Path,
    model: str = DEFAULT_STT_MODEL,
    language: str | None = None,
    segments_fn: SegmentFn | None = None,
    compute_type: str = "default",
    cpu_threads: int = 0,
) -> TranscriptionResult:
    """Transcribe one clip window, preserving word timestamps when the engine returns them."""
    backend = available_backend()
    if segments_fn is None and backend is None:
        raise TranscriptionUnavailable(
            "No speech-to-text engine is installed (faster-whisper or openai-whisper). "
            "Subtitles remain caption/sidecar-derived; dialogue is never invented."
        )
    wav = extract_audio(settings, source, start, duration, Path(workdir) / "transcript.wav")
    segments = (
        segments_fn(wav)
        if segments_fn is not None
        else _default_segments(wav, model, language, compute_type=compute_type, cpu_threads=cpu_threads)
    )
    cues: list[Cue] = []
    for segment in segments or []:
        text = " ".join(str(segment.get("text") or "").split())
        s = max(0.0, float(segment.get("start") or 0.0))
        e = min(float(duration), float(segment.get("end") or 0.0))
        if text and e > s:
            cues.append(Cue(round(s, 3), round(e, 3), text))
    if not cues:
        raise TranscriptionUnavailable("the speech-to-text engine returned no speech")
    words = _normalize_words(segments, duration)
    with_text = [segment for segment in segments or [] if str(segment.get("text") or "").strip()]
    with_words = [segment for segment in with_text if segment.get("words")]
    return TranscriptionResult(
        cues=cues,
        words=words,
        backend="injected" if segments_fn is not None else (backend or "injected"),
        word_timestamps=bool(words) and len(with_words) == len(with_text),
    )


def transcribe_cues(
    settings: Settings,
    source: str | Path,
    start: float,
    duration: float,
    *,
    workdir: str | Path,
    model: str = DEFAULT_STT_MODEL,
    language: str | None = None,
    segments_fn: SegmentFn | None = None,
    backend_available: bool | None = None,
) -> tuple[list[Cue], str]:
    """Backward-compatible wrapper: returns ``(cues, backend)``."""
    result = transcribe(
        settings,
        source,
        start,
        duration,
        workdir=workdir,
        model=model,
        language=language,
        segments_fn=segments_fn,
    )
    return result.cues, result.backend

