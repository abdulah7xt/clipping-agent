from pathlib import Path

import pytest

from clipagent.transcribe import (
    TranscriptionUnavailable,
    available_backend,
    transcribe,
    transcribe_cues,
)


def test_transcribe_cues_from_injected_segments(settings, synthetic_video: Path, tmp_path: Path) -> None:
    def fake_segments(wav: Path) -> list[dict]:
        assert wav.is_file()
        assert wav.name == "transcript.wav"
        return [
            {"start": 0.0, "end": 1.0, "text": "  hello   world "},
            {"start": 1.0, "end": 99.0, "text": "clamped to the window"},
            {"start": 2.0, "end": 2.0, "text": "zero length is dropped"},
        ]

    cues, backend = transcribe_cues(
        settings, synthetic_video, 0.0, 2.0, workdir=tmp_path, segments_fn=fake_segments
    )
    assert backend == "injected"
    assert [cue.text for cue in cues] == ["hello world", "clamped to the window"]
    assert cues[1].end == 2.0


def test_transcribe_unavailable_is_explicit(settings, synthetic_video: Path, tmp_path: Path, monkeypatch) -> None:
    import clipagent.transcribe as transcribe_module

    monkeypatch.setattr(transcribe_module, "available_backend", lambda: None)
    with pytest.raises(TranscriptionUnavailable, match="No speech-to-text engine"):
        transcribe_cues(settings, synthetic_video, 0, 2, workdir=tmp_path)


def test_transcribe_empty_segments_are_unavailable(settings, synthetic_video: Path, tmp_path: Path) -> None:
    with pytest.raises(TranscriptionUnavailable, match="no speech"):
        transcribe_cues(
            settings, synthetic_video, 0, 2, workdir=tmp_path, segments_fn=lambda _wav: []
        )


def test_available_backend_is_none_without_installed_engines(monkeypatch) -> None:
    import clipagent.transcribe as transcribe_module

    monkeypatch.setattr(transcribe_module.importlib.util, "find_spec", lambda _name: None)
    assert available_backend() is None
    monkeypatch.setattr(transcribe_module.importlib.util, "find_spec", lambda name: object() if name == "faster_whisper" else None)
    assert available_backend() == "faster_whisper"


def test_capabilities_unavailable_without_engine(monkeypatch) -> None:
    import clipagent.transcribe as transcribe_module

    monkeypatch.setattr(transcribe_module, "available_backend", lambda: None)
    report = transcribe_module.capabilities()
    assert report["operational"] is False
    assert "No speech-to-text engine" in report["reason"]


def test_capabilities_requires_a_cached_model(monkeypatch) -> None:
    import clipagent.transcribe as transcribe_module

    monkeypatch.setattr(transcribe_module, "available_backend", lambda: "whisper")
    monkeypatch.setattr(transcribe_module, "_cached_whisper_model", lambda model: None)
    assert transcribe_module.capabilities()["operational"] is False
    monkeypatch.setattr(transcribe_module, "_cached_whisper_model", lambda model: Path("cached-model.pt"))
    report = transcribe_module.capabilities()
    assert report["operational"] is True
    assert "installed" in report["reason"]


def test_word_timestamps_are_preserved(settings, synthetic_video: Path, tmp_path: Path) -> None:
    def segments(_wav: Path) -> list[dict]:
        return [
            {
                "start": 0.0,
                "end": 2.0,
                "text": "hello world",
                "words": [
                    {"word": "hello", "start": 0.0, "end": 0.5},
                    {"word": "world", "start": 0.5, "end": 1.0},
                ],
            }
        ]

    result = transcribe(settings, synthetic_video, 0, 2, workdir=tmp_path, segments_fn=segments)
    assert [(word.text, word.start, word.end) for word in result.words] == [
        ("hello", 0.0, 0.5),
        ("world", 0.5, 1.0),
    ]
    assert result.word_timestamps is True
    assert result.cues[0].text == "hello world"


def test_partial_word_timestamps_are_reported_as_partial(settings, synthetic_video: Path, tmp_path: Path) -> None:
    def segments(_wav: Path) -> list[dict]:
        return [
            {"start": 0.0, "end": 1.0, "text": "one", "words": [{"word": "one", "start": 0.0, "end": 0.5}]},
            {"start": 1.0, "end": 2.0, "text": "two"},
        ]

    result = transcribe(settings, synthetic_video, 0, 2, workdir=tmp_path, segments_fn=segments)
    assert [word.text for word in result.words] == ["one"]
    assert result.word_timestamps is False


def test_invalid_word_timestamps_are_clamped_or_dropped(settings, synthetic_video: Path, tmp_path: Path) -> None:
    def segments(_wav: Path) -> list[dict]:
        return [
            {
                "start": 0.0,
                "end": 2.0,
                "text": "a b c d",
                "words": [
                    {"word": "a", "start": -1.0, "end": 0.5},
                    {"word": "b", "start": 0.5, "end": 99.0},
                    {"word": "c", "start": None, "end": 1.0},
                    {"word": "d", "start": 1.5, "end": 1.5},
                ],
            }
        ]

    result = transcribe(settings, synthetic_video, 0, 2, workdir=tmp_path, segments_fn=segments)
    assert [(word.text, word.start, word.end) for word in result.words] == [
        ("a", 0.0, 0.5),
        ("b", 0.5, 2.0),
    ]


def test_transcribe_cues_remains_backward_compatible(settings, synthetic_video: Path, tmp_path: Path) -> None:
    cues, backend = transcribe_cues(
        settings, synthetic_video, 0, 2, workdir=tmp_path,
        segments_fn=lambda _wav: [{"start": 0.0, "end": 1.0, "text": "kept"}],
    )
    assert backend == "injected"
    assert [cue.text for cue in cues] == ["kept"]
