# End-to-end reliability report

Date: 2026-12-21
Scope: one complete local chain from intake to a validated video, using synthetic
footage owned by this project. No network downloads, no publishing.

## Entry command

```powershell
.\.venv\Scripts\python.exe -m clipagent intake out\e2e\intake-source.md `
  --campaign e2e-reliability --title "E2E Reliability Demo" `
  --rights-holder "clipping-agent project (synthetic test footage)" `
  --phrase "Built for creators" --duration-min 3 --duration-max 4 --clips 1 `
  --aspect 9:16 --intended-use instagram-reels --allowed-channel instagram `
  --no-llm --process
```

`--process` chains intake into ingest, selection, captioning, rendering and
validation in one run.

## Stage evidence

| Stage | Artifact | Verified value |
| --- | --- | --- |
| Intake | `campaigns/e2e-reliability/brief.yaml` | SHA-256 `1b9a15b4e096e2dfef6387d5f86f2538ff39cafaf01fe84b825915c83ae126ad`; campaign `e2e-reliability`; mandatory phrase "Built for creators" |
| Ingest | `out/e2e-reliability/ingest_manifest.json` | 1 authorized asset, 0 errors; source SHA-256 `5cfc8a6aaf4d36ce36394e6d20147d3c717df82803ed57a32898d7c0eb49c47a` |
| Selection | `out/e2e-reliability/selection.json` | window 0.0-4.0 s; score 4.5; quality 1.00 |
| Captions | `out/e2e-reliability/clips/clip-01/captions.ass` | burned-in, source `caption_text` |
| Subtitle text | `clip.json` | "E2E Reliability Demo - Built for creators" |
| Render | `out/e2e-reliability/clips/clip-01/clip.mp4` | SHA-256 `252a14dc02bc353d4ca70cf3aeb2b7a2e87118eddc1ba11782d7a5aad7a42ef0`, 1,505,149 bytes |
| Media probe | ffprobe (independent) | H.264 1080x1920 yuv420p 30 fps, AAC 44.1 kHz stereo, 4.000 s |
| Decode | `ffmpeg -i clip.mp4 -f null -` | exit 0, no errors |
| Validation | `out/e2e-reliability/validation_report.json` | PASS, 1/1 clip valid, 36 checks passed, 0 failed, 0 warnings |
| Creative QA | `clip.json` `creative` | 3 ranked hooks, Instagram caption checks, beat timing skipped with reason |

## Limitations

- **No local speech-to-text**: neither `faster_whisper` nor `whisper` is installed
  and no model cache exists. The brief keeps `transcribe_audio: false`; beat
  timing is skipped with an explicit reason and no transcript is invented.
- Captions are timed from caption text, not transcribed speech.
- No human playback or listening was performed; verification is ffprobe, full
  decode and metadata inspection.
- No platform upload, account access or engagement metric was involved; 40% T1
  and 1% engagement remain unmeasured account/post metrics.
- Footage is locally generated synthetic media, not a real campaign asset.
