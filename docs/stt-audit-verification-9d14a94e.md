# STT/variation audit verification - 2026-12-21

Audit under review: `docs/stt-variation-audit.md`

- Current SHA-256: `9D14A94E6CF856A3F80DFC3F9652ED6E6DAFEDD3386847D1C7A307B674EA637E`
- Current size: 4426 bytes
- Historical adoption evidence (manager journal): SHA-256 `d22a5e3d5364f490019d654a5ce474d80cc3cc0ec6076a77da7983bccd3bed48`, 4438 bytes
- Reconciliation: the hashes differ. After adoption the file received one documented wording clarification: a hedged sentence about the home model cache was replaced by the verified fact that neither `~/.cache/whisper` nor `~/.cache/huggingface` exists. The older content is no longer available locally, so the adoption hash cannot be recomputed or altered; this record does not try to do that. Current content was re-read and re-checked instead.

## Claim verification

| Audit claim | Evidence (code or command) | Result |
| --- | --- | --- |
| Backends checked are `faster_whisper` and `whisper` | `clipagent/transcribe.py:21` `STT_BACKENDS = ("faster_whisper", "whisper")`; `:33-36` uses `importlib.util.find_spec` | Verified |
| Neither backend is installed | venv: `transcribe.available_backend() -> None`; `find_spec('faster_whisper') -> None`; `find_spec('whisper') -> None` | Verified |
| No whisper/whisper-cpp/vosk command on PATH | `Get-Command whisper|whisper-cpp|vosk` -> all absent | Verified |
| No `models/` directory | `Test-Path C:\Users\HP\clipping-agent\models` -> False | Verified |
| No whisper or Hugging Face cache | `Test-Path ~/.cache/whisper` -> False; `Test-Path ~/.cache/huggingface` -> False | Verified |
| Unavailable STT falls back with a warning, never invents dialogue | `clipagent/pipeline.py:253` catches `TranscriptionUnavailable`, appends a warning, then falls back to sidecar/caption text | Verified |
| Provenance labels caption text as not a speech transcript | `clipagent/subtitles.py:68` label `"caption text (not speech transcription)"` | Verified |
| Variations share the scene window with a 0.4 s start shift | `clipagent/pipeline.py:216-217` `max_shift = ...; shift = min((variation - 1) * 0.4, max_shift)` | Verified |
| Captions are generated independently and de-duplicated | `clipagent/pipeline.py:223,239,241` `used_captions` | Verified |

## Environment checks

```text
STT_BACKENDS: ('faster_whisper', 'whisper')
available_backend: None
find_spec faster_whisper: None
find_spec whisper: None
PATH whisper: False
PATH whisper-cpp: False
PATH vosk: False
models dir: False
whisper cache: False
hf cache: False
audit sha256: 9D14A94E6CF856A3F80DFC3F9652ED6E6DAFEDD3386847D1C7A307B674EA637E
audit size: 4426
```

## Not verified

- No real speech-to-text transcription was run: no engine or model exists locally and downloading one is a gated owner decision.
- The accuracy comparison of the listed STT options is advisory only; none was installed or benchmarked.
- The variation-improvement options are design proposals, not implemented behavior.

## Conclusion

Every factual claim in the audit that can be checked against the current code and environment is consistent with it. The audit remains an honest statement of current capability: no STT engine is installed, and variations are same-scene shifts with regenerated captions.
