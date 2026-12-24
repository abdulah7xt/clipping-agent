# clipping-agent

A safe, campaign-driven short-form video clipping agent for TikTok, Instagram Reels and YouTube Shorts (internal preview), plus other vertical/landscape formats. It is topic-agnostic: any campaign brief with authorized footage can be processed.

It reads a YAML/JSON **campaign brief**, uses **only locally supplied, explicitly
authorized footage**, checks that footage and campaign use against the brief's
**usage rules**, selects the strongest windows using FFmpeg quality analysis,
renders clips with FFmpeg, generates captions (local LLM with a deterministic
fallback and quality scoring), burns in captions and overlays the campaign logo,
**validates every campaign rule before a clip can be approved**, lets you
**review, edit, approve or reject each clip**, and then either builds a
ready-to-post **draft export package** (default) or — only when explicitly
enabled, configured and verified — publishes approved clips through the official
Instagram Graph API.

Nothing is ever published automatically. With publishing disabled (the default)
`publish` simply produces the draft export.

---

## Safety model

- **Authorized footage only.** Footage must live inside the brief's
  `footage.allowed_dirs`, and `footage.authorization.confirmed` must be `true`.
  Every ingested asset is recorded with its SHA-256; validation fails if the
  source file later changes, disappears, or sits outside the allowed folders.
- **Machine-checkable usage rules, not legal verification.** `footage.usage_rules`
  records what you say the footage may be used for (channels, prohibited uses,
  extension/resolution/duration limits, rights expiry, required credit).
  Ingest, selection and validation check them automatically, but they are only
  as correct as the values you supply: the agent never verifies licensing
  legally or infers rights from a file existing.
- **Explicit per-clip approval, rejection and review.** `run` never approves
  anything. `approve` only accepts clips that passed validation, approval is
  recorded per clip, and a rejected clip is excluded from approval, export and
  publishing until it is explicitly restored. Editing a caption re-renders the
  clip, re-validates it and clears its approval.
- **Draft/export by default.** `PUBLISH_ENABLED=false` (default) plus missing
  credentials or a non-HTTPS media host means `publish` falls back to the export
  package. Nothing in that package has been posted.
- **Publishing is opt-in and verified.** Real publishing needs
  `PUBLISH_ENABLED=true`, `IG_ACCESS_TOKEN`, `IG_USER_ID`, and a public HTTPS
  `IG_MEDIA_BASE_URL`. `ig-selftest` verifies the token belongs to the expected
  account before anything is posted. Tokens are only sent in the
  `Authorization: Bearer` header, never stored in state/log/report files, and
  are redacted (`***`) from errors and logs.
- **Duplicate guard.** `publish_log.json` and the per-clip `published` status
  prevent a clip from being posted twice.
- **No platform-restriction bypasses.** Project caps are enforced (30 hashtags,
  2200 caption characters); platform limits change over time, so recheck them
  before posting.
- **Honest verification scope.** Logo/subtitle validation is based on the
  renderer's own record of what it applied plus probing the output file. It is
  not a pixel-level OCR check — always eyeball a clip before approving.

---

## Requirements

- Python 3.12+ (tested on 3.12.10)
- FFmpeg and ffprobe with `libx264` and `libass` (tested with FFmpeg 9.1 on
  Windows and FFmpeg 7.1.6 inside Docker)
- Optional: a local OpenAI-compatible LLM endpoint you explicitly configure via `LLM_BASE_URL`
  and/or local Ollama for generated captions. Without either, deterministic
  caption templates are used.
- Optional: Docker Desktop with Compose for the containerised workflow

---

## Quick start (Windows PowerShell)

```powershell
cd C:\Users\HP\clipping-agent
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt

# Optional configuration: copy the template, then edit.
# Never commit .env. Defaults work out of the box for the demo.
Copy-Item .env.example .env

# 1. Check configuration, FFmpeg and publishing readiness
.\.venv\Scripts\python.exe -m clipagent doctor

# 2. Inspect the example brief
.\.venv\Scripts\python.exe -m clipagent brief show campaigns\example.yaml

# 3. Generate synthetic test footage + logo (local FFmpeg, no downloads)
.\.venv\Scripts\python.exe -m clipagent make-demo-footage campaigns\example.yaml

# 4. Select, caption, render and validate clips (never publishes)
.\.venv\Scripts\python.exe -m clipagent run campaigns\example.yaml

# 5. Review every clip + caption, edit captions, approve or reject each one
.\.venv\Scripts\python.exe -m clipagent review campaigns\example.yaml
#    (also writes out\demo-launch\review.html - open it in a browser)
.\.venv\Scripts\python.exe -m clipagent caption campaigns\example.yaml --clip clip-01 --text "New caption text"
.\.venv\Scripts\python.exe -m clipagent reject campaigns\example.yaml --clip clip-02 --reason "Weak hook"
.\.venv\Scripts\python.exe -m clipagent restore campaigns\example.yaml --clip clip-02
.\.venv\Scripts\python.exe -m clipagent approve campaigns\example.yaml --clip clip-01 --by "Your Name"
#    or approve every validated clip: --all

# 6. Build the draft export package (always safe, never posts)
.\.venv\Scripts\python.exe -m clipagent export campaigns\example.yaml

# 7. Publish path. With default config this falls back to the export package.
.\.venv\Scripts\python.exe -m clipagent publish campaigns\example.yaml
```

### Starting a campaign from scratch (beginner flow)

```powershell
# Create campaigns\my-campaign\ with copied footage, logo and a valid brief.yaml
.\.venv\Scripts\python.exe -m clipagent new my-campaign --title "My Campaign" --footage C:\videos\shoot.mp4 --logo C:\brand\logo.png --phrase "Built for creators" --hashtag "#MyLaunch" --mention "@my_brand"

# Or answer a few prompts instead of flags (omit --title):
.\.venv\Scripts\python.exe -m clipagent new my-campaign

# Then the normal loop:
.\.venv\Scripts\python.exe -m clipagent run campaigns\my-campaign\brief.yaml
.\.venv\Scripts\python.exe -m clipagent review campaigns\my-campaign\brief.yaml
```

`new` copies footage into `footage/`, the logo into `assets/`, and writes a
commented `brief.yaml` that it validates before saving. Everything it produces
is a normal campaign you can edit by hand.

### Universal campaign intake (URL, Google Doc, PDF or campaign platform)

```powershell
# Read a campaign page / Google Doc / PDF / BloxClips campaign link into a brief
.\.venv\Scripts\python.exe -m clipagent intake "https://footage.bloxclips.com/my-campaign" --campaign my-campaign

# Also collect the official assets it lists (authorization is your statement)
.\.venv\Scripts\python.exe -m clipagent intake "https://footage.bloxclips.com/my-campaign" --campaign my-campaign --download-assets --rights-holder "Your Name"

# Any web page, Google Docs link or local file works too
.\.venv\Scripts\python.exe -m clipagent intake "https://docs.google.com/document/d/<doc-id>/edit"
.\.venv\Scripts\python.exe -m clipagent intake C:\briefs\campaign.pdf --campaign my-campaign
```

Intake saves the fetched text as `source.md` (or `source_manifest.json` for
campaign platforms), turns recognised campaign directives into brief fields,
and refuses to overwrite an existing `brief.yaml` without `--force`. Asset
downloads go to `footage/`, `music/` and `assets/`, skip files already present
with the right size, resume partial files, verify every size, and ask before
downloading more than 2 GB (`--yes` or `--max-assets-gb`). Pages behind a login
are reported, never bypassed.

### FFmpeg on Windows without a system install

`doctor` looks for `FFMPEG_BIN` / `FFPROBE_BIN`, then `ffmpeg` on `PATH`, then a
project-local copy under `tools/ffmpeg/**/bin/`. A portable FFmpeg 9.1 build is
already extracted at
`tools\ffmpeg\ffmpeg-9.1-full_build\bin\{ffmpeg,ffprobe}.exe` and is found
automatically. `tools/` is git-ignored.

To install it elsewhere, either add FFmpeg to `PATH` or set `FFMPEG_BIN` and
`FFPROBE_BIN` in `.env`.

---

## Commands

All commands are `python -m clipagent <command>`.

| Command | Purpose |
| --- | --- |
| `doctor` | Print resolved config (secrets hidden), FFmpeg versions, caption backends, subtitle limitations and publishing readiness with a checklist of missing prerequisites. |
| `new <folder> [flags]` | Beginner intake: copy footage/logo into a new campaign folder and write a validated `brief.yaml`. Prompts interactively when `--title` is omitted. |
| `intake <url-or-file> [--campaign NAME] [--download-assets]` | Universal intake: read campaign instructions from a web page, Google Doc, PDF, plain brief or BloxClips campaign link, write `brief.yaml` (keeping the source text in `source.md`), and optionally collect the official assets it lists. |
| `brief show <brief> [--json]` | Parse and validate a brief; show mandatory phrases, hashtags, mentions, logo, footage authorization/usage rules, audience, resolution. |
| `make-demo-footage <brief> [--seconds 36] [--force]` | Generate synthetic testsrc footage into the brief's footage folder and a demo logo. |
| `ingest <brief>` | Authorize and register footage; writes `ingest_manifest.json`; rejects unauthorized/outside files or files violating usage rules. |
| `run <brief> [--clips N] [--no-llm] [--json]` | Full pipeline: ingest → probe/usage check → shot/event-aware quality scene selection (held-shot boundaries, micro-cut suppression, dead-tail penalty) → render (crop to target ratio, subtitles, logo) → caption → write `clip.json` → validate → write reports/state/review page. Exit 0 only if validation passes. `--no-llm` forces templates. |
| `validate <brief> [--json]` | Re-run all checks against the existing renders and update `state.json` (an approved clip that now fails is downgraded to `draft`; rejections are preserved). Exit 1 if invalid. |
| `status <brief> [--json]` | Show per-clip workflow status, approvals, rejections, caption edits and export info. |
| `review <brief> [--json] [--framing-previews] [--force-previews]` | Print each clip's caption, subtitle provenance, failures/warnings and next commands; refreshes the offline integrated `review.html` (media/timeline/framing previews/evaluator workflow/saved sessions and ratings). `--framing-previews` renders or reuses comparative crop/blur_pad/motion drafts. |
| `framing-previews <brief> [--clip ID] [--force]` | Render comparative crop, blur-pad and motion drafts from current clip source windows into a unique non-overwriting package; reuses valid current previews unless `--force`. Never replaces clips. |
| `prepare-evaluation <brief> [--clip ID] [--out-root DIR]` | Build a local evaluator package (real clip copies, measured timelines, storyboards, prompts and blank templates) under `out/<campaign>/editorial-evaluations/`; verifies media hashes after copying. |
| `import-evaluation <brief> --file <report.json>` | Validate an external evaluator report against the current clip hash/duration and store it uniquely under `out/<campaign>/external-evaluations/`; stale or malformed reports are refused. Never approves or publishes. |
| `compare-evaluations <brief> --first A --second B` | Compare two reports of the same current clip, refusing stale reports and duplicate evaluator identity; overlap is advisory, conflicts are surfaced and saved under `external-evaluations/comparisons/`. |
| `record-editorial-ratings <brief> --file <ratings.json>` | Validate a completed `editorial-rating-collection/v1` (8 editorial fields 1-5 per clip) against current clip hashes and store it separately under `out/<campaign>/editorial-ratings/`; never reinterpreted as the legacy selection-rating sheet. |
| `record-review <brief> --file <session.json>` | Validate a review session (KEEP/REJECT/NEEDS_REVISION, notes, reviewer) against current clip hashes and store it uniquely under `out/<campaign>/review-sessions/`; never changes approval or publishing state. |
| `caption <brief> --clip ID (--text T \| --file F) [--exact] [--by NAME]` | Correct a caption: by default missing required phrases/mentions/hashtags are re-applied; `--exact` keeps your text verbatim. Re-renders the clip, re-validates and clears approval. |
| `reject <brief> (--clip ID ... \| --all) [--reason R] [--by NAME]` | Reject clips; they are excluded from approval/export/publish until restored. Stale draft exports are removed. |
| `restore <brief> (--clip ID ... \| --all)` | Undo rejection; the clip returns to `validated`/`draft` and must be re-approved. |
| `approve <brief> (--clip ID ... \| --all) [--by NAME]` | Explicitly approve validated clips. Refuses invalid or rejected clips and prints the failing checks with fixes. |
| `export <brief> [--clip ID ...]` | Build `out/<campaign>/export/` and `out/<campaign>/<campaign>-export.zip` from approved clips. |
| `platform-export <brief> [--clip ID ...]` | Build platform-labelled draft packages (TikTok, Instagram Reels, YouTube Shorts internal preview) under `out/<campaign>/platform-drafts/` from approved clips. Enforces the validation/quality gate, verifies the validation report's `clip_sha256` matches current `clip.mp4` (refuses stale/tampered/missing media), writes SHA-256 manifests and never uploads or publishes. |
| `evaluate <brief> [--top N]` | Build a balanced human rating sheet (`out/<campaign>/evaluation/rating-sheet.{json,md}`) from existing selection and quality artifacts. Ratings stay blank; nothing is approved or published. |
| `record-ratings <brief> --file <sheet.json>` | Import and validate a completed rating sheet (schema, campaign and clip IDs, integer 1-5 ratings, comments) and write a new dated submission report under `out/<campaign>/evaluation/submissions/`. Never overwrites prior submissions and never changes selection weights or approvals. |
| `publish <brief> [--clip ID ...] [--dry-run]` | Publish approved clips via the Instagram Graph API when fully configured; otherwise (or with `--dry-run`) export instead. |
| `ig-selftest` | Verify `IG_ACCESS_TOKEN` belongs to `IG_EXPECTED_USERNAME` and `IG_USER_ID` via `GET /me`. Never posts. |

Exit codes: `0` success, `1` validation/workflow/config error, `2` usage error.

---

## Campaign brief reference

See `campaigns/example.yaml` for a complete annotated example.

```yaml
campaign_id: demo-launch            # also the output folder name
title: "Demo Launch"
description: "..."

mandatory_phrases: ["Built for creators"]   # must appear verbatim in every caption
banned_phrases: ["robux", "play now"]       # captions containing these are rejected
onscreen_phrases: ["ForgeGUI MCP"]          # must appear in the burned-in subtitle text
hashtags: ["#DemoLaunch", "#ClipAgent"]     # appended deterministically (max 30 total)
mentions: ["@demo_brand"]                   # appended deterministically

logo:
  required: true
  asset: assets/logo.png            # relative to the brief folder
  position: bottom-right            # top-left | top-right | bottom-left | bottom-right
  width_fraction: 0.18
  opacity: 0.9

footage:
  allowed_dirs: [footage]           # ONLY files under these folders are used
  assets: []                        # optional explicit file list
  authorization:
    confirmed: true                 # required gate; false/omitted => nothing ingested
    rights_holder: "..."
    note: "..."
  usage_rules:                      # machine-checked; NOT a legal verification
    intended_use: instagram-reels   # checked against prohibited_uses
    allowed_channels: [instagram]   # a campaign that targets Instagram fails if this omits instagram
    prohibited_uses: [resale]       # matched case-insensitively against intended_use
    allowed_extensions: [.mp4, .mov]
    min_width: 1080                 # source footage minimums (probe-based)
    min_height: 1920
    min_source_seconds: 10
    max_source_seconds: 600
    rights_valid_until: "2027-12-31"  # YYYY-MM-DD; expired rights block the campaign
    attribution: "Footage: Studio Nine"  # must appear verbatim in every caption

audience:
  geographies: ["US", "CA"]
  demographics: ["18-34"]
  languages: ["en"]

aspect_ratio: "9:16"                # 9:16 (1080x1920) | 1:1 (1080x1080) | 4:5 (1080x1350) | 16:9 (1920x1080)
duration: {min: 5, max: 12}         # seconds per clip
selection: {clip_count: 2, scene_threshold: 0.3, min_gap_seconds: 0, variations: 1}
subtitles_enabled: true
transcribe_audio: false            # optional local STT (needs an installed engine + cached model)
audio:
  music: music/track.mp3           # optional separate music track, mixed under footage audio
  music_volume: 0.25               # 0..2
  normalize: false                 # loudness-normalize the final mix
  loop_music: true
  fade_out: 1.0
export:
  fps: 30
  crf: 26
  preset: veryfast
  audio_bitrate: "128k"
  # width/height override the aspect-ratio preset resolution
caption:
  max_length: 400                   # capped at 2200
  tone: "clear, upbeat and concise"
  templates: ["{title} — {phrase}"]
```

### Using your own authorized footage

1. Create `campaigns/<name>/brief.yaml` (or run
   `python -m clipagent new <name> --title ... --footage ...`) and put **only
   authorized** videos under a folder listed in `footage.allowed_dirs`
   (e.g. `campaigns/<name>/footage/`).
2. Set `footage.authorization.confirmed: true` and record the rights holder.
3. Fill in `footage.usage_rules` with the terms you actually have (channels,
   prohibited uses, rights expiry, required credit, source minimums). Ingest
   rejects files that violate them and validation re-checks every clip.
4. Optionally place a logo at the `logo.asset` path.
5. Optionally provide `<video-name>.srt` sidecars next to source videos; cues
   falling inside a selected window are shifted and burned in. Without an SRT,
   cues are generated from the caption body text across the clip duration.
   Neither is a speech transcript (see limitations).
6. Run `doctor`, `brief show`, `run`, then `review` and approve/reject clips.

### Captions

`run` asks one backend for several numbered caption candidates, scores each one
with a deterministic heuristic (grounding in the brief, mandatory phrase,
attribution, length, clichés, placeholders, invented numbers, repetition,
similarity to earlier clips) and keeps the best. Backends are tried in order:

1. **Gateway** — `LLM_BASE_URL` (default `http://127.0.0.1:4000/v1`, model
   `free-chat`); sends `LLM_API_KEY` if set.
2. **Ollama** — `OLLAMA_BASE_URL` (default `http://127.0.0.1:11434/v1`, model
   `qwen2.5:0.5b`).
3. **Deterministic templates** — `caption.templates` from the brief, or
   `{title} — {phrase}`.

After any backend, the agent post-processes the caption: strips model-invented
hashtags/mentions, enforces mandatory phrases and footage attribution, appends
brief hashtags and mentions, trims to `min(caption.max_length, 2200)`, caps
hashtags at 30, and records warnings in `clip.json`. A candidate with a severe
issue (placeholder text, a duplicate sentence, or a duplicate of an earlier
clip's caption) is discarded in favour of the template. `caption.quality` in
`clip.json` records the method (`heuristic-v1`), per-candidate scores, the
selected option and the final score, so the choice is explainable.

---

## Configuration (environment variables / `.env`)

Copy `.env.example` to `.env`. Existing environment variables take precedence.
Secrets are never printed by `doctor` or included in state/reports/logs.

| Variable | Default | Notes |
| --- | --- | --- |
| `CLIPAGENT_DATA_DIR` | `data` | Runtime data (logs, state dir). |
| `CLIPAGENT_OUT_DIR` | `out` | Campaign outputs (`<out>/<campaign_id>/`). |
| `CLIPAGENT_CAMPAIGNS_DIR` | `campaigns` | Demo-footage helper / container mount. |
| `FFMPEG_BIN`, `FFPROBE_BIN` | auto-discovered | Explicit binaries; otherwise PATH or `tools/ffmpeg`. |
| `LOG_LEVEL` | `INFO` | Structured JSON logs are written to `data/logs/clipagent.log`. |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_TIMEOUT` | gateway, `free-chat`, empty, `60` | Primary caption backend. |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | `http://127.0.0.1:11434/v1`, `qwen2.5:0.5b` | Fallback caption backend. |
| `PUBLISH_ENABLED` | `false` | Must be exactly `true` to publish. |
| `IG_ACCESS_TOKEN` | empty | Instagram user access token. |
| `IG_USER_ID` | empty | Instagram business/user id. |
| `IG_EXPECTED_USERNAME` | `alligatr421` | Account the token must belong to. |
| `IG_GRAPH_BASE` | `https://graph.instagram.com` | Graph API host. |
| `IG_API_VERSION` | `v27.0` | Graph API version. |
| `IG_MEDIA_BASE_URL` | empty | Public **https** base URL serving `<clip_id>.mp4`. |
| `IG_POLL_TIMEOUT` | `120` | Seconds to wait for a media container to finish processing. |
| `IG_POLL_INTERVAL` | `3` | Seconds between container status polls. |

---

## Workflow statuses

```
draft -> validated -> approved -> exported -> published
  |          |            |          |
  +----------+------------+----------+-> rejected -> (restore) validated/draft
                          \-> publish_failed (approval kept; retry allowed)
```

- `run` resets the campaign's state (approvals are cleared) and deletes
  previously rendered `clips/` and `export/` before rendering fresh clips.
  Published history is sticky.
- `validate` preserves approvals only when clips still pass; a failing clip is
  reset to `draft` and must be fixed, re-run and re-approved. A rejected clip
  stays rejected until you restore it (re-validation alone does not undo a
  human decision).
- `approve` refuses clips that are not `validated` (including rejected ones) and
  prints each failing check with its fix.
- `reject` clears the approval, excludes the clip from approval/export/publish
  and removes a stale draft export package. Published clips cannot be rejected.
- `restore` returns a rejected clip to `validated`/`draft`; approval must be
  given again explicitly.
- `caption` (edit) re-renders the clip with the new caption/subtitles,
  re-validates it, clears approval and invalidates a stale export.
- `export` and `publish` only accept `approved` / `exported` (and
  `publish_failed` for publish retries).
- `publish` with no credentials, `PUBLISH_ENABLED=false`, missing HTTPS URL or
  `--dry-run` produces the draft export instead and exits 0.
- A failed real publish marks the clip `publish_failed`, records the redacted
  error, and allows retry via `publish`.

---

## Quality assessment gate

`validate` also runs an evidence-based per-clip assessment, written to
`quality-assessment.json` and `quality-assessment.md`, covering media
integrity, audio peak/loudness/silence, subtitle safe area/coverage/timing/
density, branding and campaign compliance, unresolved placeholders, hook
quality, hook/content alignment, campaign relevance, pacing and text quality.
Hooks are grounded in exact caption clauses; template hooks with unsupported
claims are excluded from ranked candidates, and a top hook whose provenance is
`unsupported_claim` is a hard failure for hook and hook/content alignment.
Pacing uses structured selection evidence (scene changes, cuts/s, dead tail)
when present, with legacy reason parsing as fallback. Unknown metrics are
`NOT_ASSESSED`, never silently passed. Visual-semantic quality and speech
alignment stay `NOT_ASSESSED` here because no approved local vision model or
real transcript exists; no frame or text is sent to a remote model.

Decisions:

- `READY_FOR_HUMAN_REVIEW` - no hard failure and no warning; `release_ready`
  is true.
- `REVISE` - warnings or missing subjective evidence; `release_ready` is false.
  The clip stays reviewable but is not release-ready.
- `REJECT` - a hard failure; the `quality.assessment` check fails and the clip
  is invalid.

`release_ready` is not permission to publish: explicit approval, account
authorization and the owner's per-post decision are still required.

## Local automation manager

`bridge/manager.py` is the local, **foreground** autopilot supervisor. After one
start it selects the next eligible task from the fixed registry in
`bridge/worker.py`, dispatches one task at a time through `opencode run`,
verifies the result independently, checkpoints it in
`bridge/manager_state/journal.json`, and continues. It is bounded by iteration,
time, attempt and consecutive-failure limits, is protected by a lock, and stops
at a `STOP` file.

```powershell
.\.venv\Scripts\python.exe bridge\manager.py run                 # dry run
.\.venv\Scripts\python.exe bridge\manager.py run --execute --max-iterations 12 --time-budget-minutes 480
.\.venv\Scripts\python.exe bridge\manager.py status
.\.venv\Scripts\python.exe bridge\manager.py requeue --task <ID> --reason "..."
New-Item -ItemType File bridge\manager_state\STOP
```

Journal states include `pending`, `running`, `interrupted`, `failed`,
`blocked`, `needs_review`, `done` and `adopted`. `attempts` counts the current
cycle; after a manual requeue the counter resets but `attempts_before_requeue`
and the full history keep earlier failures auditable. `adopted` means an
existing artifact passed independent verification - not that a worker ran.

This is not a hosted service: it stops when the process ends or the PC sleeps or
shuts down. A GitHub-hosted coordinator is drafted only and not deployed.

## Current capability status (2026-12-22)

| Area | Status |
| --- | --- |
| Local clipping pipeline, quality gate, manager supervisor | Implemented and tested |
| Hosted coordinator / cloud execution | Draft only, not deployed; owner approval required |
| Hybrid model routing | Plan only (`docs/hybrid-routing-plan.md`); no automatic sensitivity routing is active |
| Performance/engagement metrics | Unavailable - no account or analytics connection |
| Speech-to-text | Not installed or downloaded; subtitles remain caption/sidecar-derived |
| Instagram handle verification | Unverified - the public page is behind a login/checkpoint wall |
| Publishing, accounts, OAuth | Not connected; publishing stays opt-in and owner-gated |

---

## Validation checks

For every clip (each failure includes an actionable `fix` in the JSON/Markdown
reports):

- **Media:** `media.file`, `media.probe`, `media.dimensions` (matches brief
  resolution), `media.duration` (within brief `duration.min`/`max`),
  `media.codec` (H.264/yuv420p), `media.fps` (within 0.5 of `export.fps`),
  `media.audio_track`, `media.file_size`.
- **Video/audio quality** (independent FFmpeg analysis, cached per file):
  `media.black_frames` (mostly black => fail, noticeable black => warn),
  `media.frozen` (long freezes => fail/warn), `media.sharpness` (soft => warn,
  very blurred => fail), `media.audio_level` (effectively silent audio =>
  warn), `media.audio_peak` (peak at/above -0.1 dBFS => fail, above -1.0 dBFS
  => warn), `media.quality` (analysis itself failed => warn, never silently
  treated as a pass).
- **Provenance:** `provenance.authorization` (brief authorization confirmed),
  `provenance.source_file` (inside `allowed_dirs` and SHA-256 matches ingest
  record), `provenance.window` (valid, non-zero source window),
  `provenance.usage_rules` (per-file rules against the recorded source;
  `not_checked` rules are reported as warnings with the reason).
- **Branding/subtitles:** `branding.logo`, `subtitles.burned` (based on render
  metadata recorded in `clip.json`), `subtitles.provenance` (always states
  that cues are sidecar/caption-derived and that no speech-to-text exists),
  `subtitles.required_text` (every `onscreen_phrases` entry appears in the
  burned-in subtitle text - presence only, legibility is not OCR-verified),
  `subtitles.coverage` (cue coverage below 50% => fail, below 80% => warn),
  `subtitles.branding_duration` (a required phrase never fully visible => fail,
  under 2 s => warn).
- **Caption:** `caption.present`, `caption.length`, `caption.hashtag_count`
  (project cap 30), `caption.mandatory_phrases`, `caption.banned_phrases`,
  `caption.required_hashtags`, `caption.required_mentions`,
  `caption.footage_attribution` (when the brief requires a credit).
- **Quality assessment:** `quality.assessment` (see the quality gate section;
  `REJECT` fails the clip, `REVISE` warns, `READY_FOR_HUMAN_REVIEW` passes).
- **Campaign-level:** `campaign.clips` (all expected clips present and valid),
  `campaign.ingest_manifest`, `campaign.required_assets` (logo/footage files
  referenced by the brief exist), `campaign.footage_usage` (campaign-level
  usage rules: channel, prohibited use, rights expiry).

Reports are written to `out/<campaign_id>/validation_report.json` and
`validation_report.md`.

---

## Outputs

```
out/<campaign_id>/
  ingest_manifest.json       authorized footage + hashes + usage-rule checks
  selection.json             chosen source windows, scores, reasons, structure (held/micro cuts, boundaries, dead tail), source quality
  review.html                beginner review page: clips, captions, status, checks, commands
  clips/clip-01/
    clip.mp4                 final rendered clip
    captions.ass             subtitle file used for burn-in
    caption.txt              caption including hashtags/mentions
    clip.json                source, selection, render, media, caption, validation metadata
  state.json                 per-clip workflow status, approvals, rejections, edits, exports, publish ids
  validation_report.json/.md
  export/                    draft package from approved clips
    README.txt               manual posting checklist
    clip-01/{clip.mp4,caption.txt,metadata.json}
    validation_report.md/.json
  <campaign>-export.zip      zipped export package
  publish_log.json           only created after a real successful publish
```

---

## Enabling real Instagram publishing

Publishing is **off by default**. To enable it you need all of the following:

1. An Instagram professional account with an access token that has publishing
   permission for the target account (`instagram_content_publish` /
   `instagram_business_content_publish` as applicable).
2. A public HTTPS host for the video files. The agent sends
   `video_url = <IG_MEDIA_BASE_URL>/<clip_id>.mp4`, e.g. with base
   `https://cdn.example.com/clips` it expects
   `https://cdn.example.com/clips/clip-01.mp4`. The export package stores clips
   as `<clip_id>/clip.mp4`, so upload/rename each approved clip to
   `<clip_id>.mp4` at that base URL before publishing. The URL must be publicly
   reachable by Instagram during processing.
3. Configure `.env`:

   ```dotenv
   PUBLISH_ENABLED=true
   IG_ACCESS_TOKEN=...            # never commit or share; not echoed by the CLI
   IG_USER_ID=...
   IG_EXPECTED_USERNAME=alligatr421
   IG_MEDIA_BASE_URL=https://your-host.example/clips
   ```

4. Verify the token/account without posting:

   ```powershell
   .\.venv\Scripts\python.exe -m clipagent doctor
   .\.venv\Scripts\python.exe -m clipagent ig-selftest
   ```

   `ig-selftest` calls `GET https://graph.instagram.com/v27.0/me?fields=id,username`
   and passes only if the username and id match the expected values.

5. Approve explicitly, upload the clips, then publish:

   ```powershell
   .\.venv\Scripts\python.exe -m clipagent approve campaigns\example.yaml --clip clip-01 --by "Your Name"
   .\.venv\Scripts\python.exe -m clipagent publish campaigns\example.yaml --dry-run   # optional: preview export
   .\.venv\Scripts\python.exe -m clipagent publish campaigns\example.yaml
   ```

Publishing flow per approved clip: `POST /<ig_user_id>/media` with
`media_type=REELS`, `video_url` and `caption` → poll `GET /<container_id>?fields=status_code`
until `FINISHED` → `POST /<ig_user_id>/media_publish` with `creation_id`. On
success the clip becomes `published`, its `media_id` is saved in `state.json`
and `publish_log.json`, and repeat runs skip it.

**Retrying / resetting:** a failed clip is marked `publish_failed` with the
redacted error and its approval intact; fix the cause and run `publish` again.
If you intentionally want to reset duplicate history, delete
`out/<campaign_id>/publish_log.json` (only do this if you removed the post on
Instagram; the duplicate guard is deliberate).

**Security notes:** tokens are only sent in the `Authorization` header (never in
query strings/bodies), are redacted from error messages and logs, and are never
written to `state.json`, `publish_log.json`, reports or exports.

---

## Docker

A single-service Compose setup is included. The image is `python:3.12-slim`
with FFmpeg and Liberation fonts (Arial alias used for subtitle styling),
running as a non-root user with no exposed ports.

```powershell
cd C:\Users\HP\clipping-agent
docker compose build
docker compose run --rm clip-agent doctor
docker compose run --rm clip-agent run campaigns/example.yaml --no-llm
docker compose run --rm clip-agent approve campaigns/example.yaml --all --by docker
docker compose run --rm clip-agent publish campaigns/example.yaml
```

- `campaigns/`, `out/`, and `data/` are bind-mounted into the container, so
  rendered clips/exports appear on the host.
- `.env` is optional (loaded via `env_file` when present) and never baked into
  the image.
- Inside the container `127.0.0.1` is the container itself. To use captions
  from a host LLM, either use `--no-llm` or point the endpoints at the host
  (e.g. `LLM_BASE_URL=http://host.docker.internal:4000/v1`,
  `OLLAMA_BASE_URL=http://host.docker.internal:11434/v1`); if unreachable the
  agent automatically falls back to deterministic templates.

Host-side Docker Compose was used for verification; inside the container the
bundled FFmpeg 7.1.6 and fonts are used.

---

## Tests

```powershell
cd C:\Users\HP\clipping-agent
.\.venv\Scripts\python.exe -m pytest
```

The suite covers config, logging/redaction, brief parsing (including
usage rules, banned phrases and on-screen text), media probing/synthetic
generation, FFmpeg quality analysis, footage authorization and usage-rule
rejection, scene selection with quality weighting, subtitles and provenance,
rendering (including separate music mixing, normalization and fades), caption
backends/fallbacks/requirement enforcement/multi-candidate scoring/manual
captions, AI requirement extraction with grounding safeguards, validation rules
and reports, Instagram API behavior with a fake HTTP session (token handling,
polling, errors, scrubbing), workflow gating/state/export/duplicate guard/
rejection/restoration/caption editing, review-page generation, campaign
onboarding (`new`), universal intake (web, Google Docs, PDF, campaign platform,
resumable asset downloads), clip variations, optional transcription plumbing
and CLI end-to-end runs. Tests generate synthetic footage locally and use
temporary output directories; they never call real APIs.

---

## Known limitations

- **Verification depth:** logo and subtitle checks rely on the renderer's
  metadata plus ffprobe output of the encoded file, not visual/OCR inspection.
  Review clips (or open `review.html`) before approving.
- **No bundled speech-to-text:** STT is optional (`transcribe_audio: true`) and
  only works when a local engine (faster-whisper/openai-whisper) *and* a locally
  cached model exist - nothing is downloaded automatically. Without them,
  subtitles come from an optional author-supplied `<footage>.srt` sidecar
  (shifted to each clip window) or from caption body text spread across the
  clip duration, and every clip records `verified_against_speech: false` with
  an explanation. Dialogue is never invented.
- **Usage rules are declarations, not legal advice:** the agent checks the
  values you put in `footage.usage_rules`; it cannot confirm you actually hold
  those rights. Rules needing media metadata are marked `not_checked` when it is
  unavailable instead of being treated as passed.
- **Small local models:** `qwen2.5:0.5b` can produce generic copy. Candidate
  scoring, dedup and required-element enforcement reduce the damage, but human
  review of caption wording before approval is recommended.
- **Quality heuristics are conservative thresholds:** black/freeze/blur/volume
  detection catches obvious problems; it does not judge composition, faces or
  content suitability. Selection uses held-shot boundaries, micro-cut
  suppression and dead-tail motion statistics, and hooks use caption-grounded
  clauses plus lexical claim checks; neither understands visual events or
  predicts retention, and no human labels exist.
- **Fixed resolution:** the brief's resolution (or `export.width/height`) is
  authoritative; clips are rendered at that exact size and validation enforces
  it. There is no CLI preview-resolution override.
- **Rerun semantics:** approval is per clip and per run; re-running the pipeline
  resets approvals and requires re-approval (rejections are re-created only by
  rejecting again).
- **Publishing untested against live Instagram:** the publisher was verified
  with mocked HTTP responses and against the API behavior expected from the
  Graph API; live end-to-end publishing requires your own token, account and
  HTTPS host (not available in this environment).
- **Windows console encoding:** CLI output is ASCII-only and tolerates legacy
  code pages; report/export files are UTF-8.
- **Quality decisions are not release permission:** `REVISE` and any
  `NOT_ASSESSED` subjective dimension mean the clip is not release-ready; only
  `READY_FOR_HUMAN_REVIEW` sets `release_ready`. None of them authorize
  publishing.
- **Foreground automation only:** the local manager runs while its process is
  alive and the PC is awake. No hosted execution is deployed.
- **Performance metrics are unavailable:** no account or analytics connection exists, so
  watch time, retention, engagement and earnings cannot be measured or
  predicted by this project.
- **Hybrid model routing is not active:** only a plan exists; model defaults
  were not changed.
- **Instagram handle remains unverified:** the public page is behind a
  login/checkpoint wall, so availability is not guessed.
