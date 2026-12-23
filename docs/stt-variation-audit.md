# STT and variation audit

Date: 2026-12-21
Scope: `clipagent/transcribe.py`, `clipagent/select.py`, `clipagent/pipeline.py`,
Phase 2 limitations in `AUTOMATION_PLAN.md`.
Method: code and environment inspection only. Nothing was installed or
downloaded for this audit.

## 1. Speech-to-text capability actually installed here

**None.** Verified:

- `available_backend()` checks for `faster_whisper` and `whisper`; neither module
  is installed in `.venv` (`pip list` shows no whisper, vosk, torch or
  ctranslate2 packages).
- No `whisper`/`whisper-cpp`/`vosk` command is on PATH.
- No local model cache is present: `models/` does not exist, and neither
  `~/.cache/whisper` nor `~/.cache/huggingface` exists.

Consequence: when a brief sets `transcribe_audio: true`, the pipeline raises
`TranscriptionUnavailable`, records a warning, and falls back to an author SRT
sidecar or to the caption text. It never invents dialogue, and
`subtitle_provenance` labels the result as on-screen text rather than a
transcript. This is honest behavior, not a working transcription feature.

## 2. Free/local STT options and trade-offs

These are open-source, locally runnable options to evaluate. No cost claim is
made and none is installed:

| Option | Strengths | Trade-offs |
| --- | --- | --- |
| `faster-whisper` (CTranslate2) | Already supported by `transcribe.py`; CPU int8 is much faster than PyTorch; word timestamps | Needs a one-time model download and the `faster-whisper` package; RAM depends on model size |
| `openai-whisper` | Already supported; reference implementation, many model sizes | PyTorch is heavy; slower on CPU; needs a one-time model download |
| `whisper.cpp` | Very efficient CPU inference, single binary, GGML models | New integration code needed; not one of the current backends |
| Vosk | Small models, streaming, low resource use | Lower accuracy than Whisper-class models; new integration code needed |
| Windows built-in speech | No extra runtime | No supported file-transcription API integrated here; would be new code |

Recommendation: if the owner approves a one-time local model download (a gated
action), start with `faster-whisper` using a small/base model, then compare its
transcript against the caption text on the existing ForgeGUI sample. Do not
install or download anything automatically.

## 3. How variations currently differ

From `pipeline.py` and `select.py`:

- For each selected window, N variations are rendered (`selection.variations`).
- Variation 1 starts at the window start. Each later variation shifts the clip
  start by `min((variation - 1) * 0.4, max_shift)` seconds, where `max_shift` is
  the remaining source duration after the window end.
- Captions are generated independently per variation and de-duplicated through
  `used_captions`.

So variations are the **same scene window**, with a small time shift and
different captions - not different scenes. With a 15 s window on a 16.4 s source
the shift is at most 1.4 s.

## 4. Bounded improvement options for variations

1. Select distinct non-overlapping windows when more variations are requested
   than `clip_count` (change `select_clips` to request additional windows,
   respecting `min_gap_seconds`). Medium risk: brief duration limits still
   apply.
2. Vary the crop/framing or caption style per variation. Low risk, but it is
   cosmetic rather than a different edit.
3. Keep the time-shift approach and label variations honestly as "same scene,
   different caption and offset" in the review UI. Lowest risk, no new
   capability.

Recommended: option 1 with tests, since it produces genuinely different
scenes; otherwise keep the current behavior and label it clearly.

## 5. Risks and limits

- Any STT engine requires a model download, which needs explicit approval and
  disk/RAM planning.
- Whisper-class models can mis-transcribe names and game terms; subtitles must
  stay reviewable and provenance must remain explicit.
- Selecting additional windows can reduce per-window quality; the existing
  quality scoring should choose among them and the brief duration rules must
  still hold.

## 6. Recommended next steps

1. Owner decision on a one-time STT model download (blocked until approved).
2. If approved: install one engine, transcribe the sample, and compare against
   caption text; keep provenance.
3. Implement variation option 1 behind tests, or document the current behavior
   as final.
