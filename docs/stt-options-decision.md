# STT options decision

Date: 2026-12-22
Status: **evaluation only - no STT engine or model is installed or active.**

## Verified environment

- `clipagent/transcribe.py` supports `faster_whisper` and `whisper` backends; `available_backend()` returns none here.
- No whisper/vosk command is on PATH, no model cache exists (`models/`, `~/.cache/whisper`, `~/.cache/huggingface` absent).
- Briefs keep `transcribe_audio: false`; subtitle provenance is `caption_text`, never presented as a transcript.
- No download, install, paid or remote transcription service was used for this decision.

## Options compared

| Option | License | Offline after model | Runtime | Approx. disk | Approx. RAM | Quality | Integration |
| --- | --- | --- | --- | --- | --- | --- | --- |
| faster-whisper | MIT | yes | CTranslate2, CPU int8 | hundreds of MB (small) to a few GB | ~1-4 GB | strong for short-form speech | already supported (`faster_whisper`) |
| openai-whisper | MIT | yes | PyTorch | hundreds of MB to several GB | ~2-8 GB | strong but slower on CPU | already supported (`whisper`) |
| whisper.cpp | MIT | yes | C++ CPU | model-dependent | low-moderate | good, efficient | new code needed |
| Vosk | Apache-2.0 | yes | Kaldi-based | tens to hundreds of MB | low | lower accuracy | new code needed |
| Windows built-in speech | OS component | yes | Windows | none extra | low | unverified for file transcription | no supported file API integrated |

Approximate hardware figures are planning estimates and must be verified before any download. Model-weight licenses must be checked separately from the tool license.

## Recommendation

If the owner approves a one-time local model download (a gated action), start with **faster-whisper** and a small/base model: it is already supported, runs on CPU, stays offline after the download, and plugs into the existing provenance path. Compare its transcript against the caption text on the ForgeGUI sample before trusting it for editing. Do not install or download anything until approved.

## Provenance behavior

When a real backend runs, `subtitle_provenance` labels cues `speech_transcription` with `verified_against_speech: true` and a note that recognition errors are possible. Without a backend it labels caption-text cues as on-screen text, not a transcript. This is unchanged.

## Limitations

- No engine was benchmarked here, so quality/RAM figures are not measured on this machine.
- Whisper-class models can mis-hear game names and slang; human review stays required.
- STT does not replace campaign compliance, safe-area or quality gates.

```json
{
  "stt_active": false,
  "installed": [],
  "downloaded": [],
  "options": [
    {"name": "faster-whisper", "license": "MIT", "offline_after_model": true, "integration": "already supported"},
    {"name": "openai-whisper", "license": "MIT", "offline_after_model": true, "integration": "already supported"},
    {"name": "whisper.cpp", "license": "MIT", "offline_after_model": true, "integration": "new code needed"},
    {"name": "Vosk", "license": "Apache-2.0", "offline_after_model": true, "integration": "new code needed"},
    {"name": "Windows built-in speech", "license": "OS component", "offline_after_model": true, "integration": "no file API integrated"}
  ],
  "approval_required": "one-time local model download and package install"
}
```
