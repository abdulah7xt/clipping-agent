#!/usr/bin/env python
"""Bounded, foreground autonomous worker for the owner-approved local queue.

This is the executable half of the automation bridge. It does not just poll
GitHub: when explicitly started by the owner it asks the installed OpenCode CLI
to execute one approved local task at a time, verifies the result, checkpoints
it, and stops at the configured task/time budget.

Safety model
  * Dry run is the default. Real execution needs --execute-approved-queue.
  * The task queue is fixed in this file (derived from AUTOMATION_PLAN.md and
    the owner-approved issue queue). GitHub issue text is never executed and is
    never included in a model prompt.
  * Manager comments can only *gate* tasks that already exist in this queue:
    they must start with [CHATGPT / PROJECT MANAGER] and contain an explicit
    "TASK-ID: <approved-id>" marker. Comments without a matching id are ignored,
    regardless of the GitHub author.
  * Only free/local models are accepted (ollama/* or opencode/*-free).
  * A lock file prevents duplicate runners; a per-run ledger makes an
    interrupted run resumable; attempt and consecutive-failure caps stop loops.
  * No service, scheduled task, webhook, open port or startup persistence.

Commands
  run [--execute-approved-queue] [--task ID ...] [--from-issue] [options]
  status                      show the ledger
  tasks                       list approved task ids

Examples
  python bridge/worker.py run                       # dry run (default)
  python bridge/worker.py run --execute-approved-queue --max-tasks 2
  python bridge/worker.py run --execute-approved-queue --task SELFTEST-01
  python bridge/worker.py status
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Sequence

try:  # imported as bridge.worker (manager, tests)
    from bridge.worker_config import validate_worker_config
except ImportError:  # executed directly: python bridge\worker.py
    from worker_config import validate_worker_config

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = "abdulah7xt/clipping-agent"
DEFAULT_ISSUE = 1
DEFAULT_PLAN = PROJECT_ROOT / "AUTOMATION_PLAN.md"
DEFAULT_STATE_DIR = PROJECT_ROOT / "bridge" / "worker_state"
AGENT_ID = "autoworker"
DEFAULT_AGENT_ID = AGENT_ID
MANAGER_PREFIX = "[CHATGPT / PROJECT MANAGER]"
WORKER_PREFIX = "[OPENCODE / WORKER]"
TASK_ID_RE = re.compile(r"\bTASK-ID:\s*([A-Z][A-Z0-9-]{2,40})\b")
MAX_LOG_TAIL = 4000
VENV_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"


class WorkerError(RuntimeError):
    """Fatal worker error with an actionable message."""


class WorkerBusyError(WorkerError):
    """Another worker process already holds the lock."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tail(text: str, limit: int = MAX_LOG_TAIL) -> str:
    text = text or ""
    return text if len(text) <= limit else "..." + text[-limit:]


# ---------------------------------------------------------------------------
# Approved queue
# ---------------------------------------------------------------------------

_COMMON_RULES = """\
Repository: C:\\Users\\HP\\clipping-agent (work only here; never touch
C:\\Users\\HP\\ai-gateway). Preserve all uncommitted work and downloaded assets.
Never run git clean/reset/checkout, never commit or push, never publish to social
platforms, never change credentials or spend money, and never install or
download models or packages. Put generated media in new, non-overwriting output
folders. Keep changes small and relevant, and run the relevant tests."""


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    priority: int
    prompt: str
    acceptance: str = ""
    verify_command: tuple[str, ...] | None = None
    verify_paths: tuple[str, ...] = ()
    expect_output: str = ""
    require_changed_paths: tuple[str, ...] = ()
    gated: bool = False
    test_only: bool = False
    # Non-empty means the task must never be dispatched automatically; the
    # value is the human-readable reason shown by the dry-run plan.
    held_reason: str = ""

    def verify_spec(self) -> dict:
        return {
            "command": list(self.verify_command) if self.verify_command else None,
            "paths": list(self.verify_paths),
            "expect_output": self.expect_output or None,
            "require_changed_paths": list(self.require_changed_paths),
        }


APPROVED_QUEUE: tuple[Task, ...] = (
    Task(
        id="FG-SAMPLE-01",
        title="Produce the ForgeGUI Showcase sample Reel draft",
        priority=10,
        prompt=f"""\
Make exactly one vertical 9:16 sample Reel draft from the official ForgeGUI
assets using the existing Phase 2 CLI. A prepared, derived brief already exists:
  campaigns\\forgegui-showcase-sample\\brief.yaml
Inspect it and campaigns\\forgegui-showcase\\brief.yaml first. Then run:
  .\\.venv\\Scripts\\python.exe -m clipagent run campaigns\\forgegui-showcase-sample\\brief.yaml
The brief targets one 12-15 s clip from official 4K gameplay footage, mixes one
official music track, burns in the caption (which contains "ForgeGUI MCP"), and
writes to out\\forgegui-showcase-sample\\. Do not edit the brief unless the run
fails for a documented schema reason. Never overwrite existing outputs: if the
output folder already has a rendered clip, validate it instead of re-rendering.

After the run, inspect the validation report. Independently probe the rendered
MP4 with the bundled ffprobe (codec, dimensions, fps, duration, audio streams).
Extract a contact sheet of representative frames with the bundled ffmpeg into a
NEW inspection folder under out\\forgegui-showcase-sample\\inspection\\ and view
it with the read tool; confirm the burned-in "ForgeGUI MCP" text is legible.
Report: source video, source window, music file, exact caption, render path,
ffprobe results, what you visually verified, and any unverified requirements.

{_COMMON_RULES}""",
        acceptance=(
            "out/forgegui-showcase-sample/clips/clip-01/clip.mp4 exists, is a "
            "playable 1080x1920 h264/aac MP4 of 12-15 s, and the visual "
            "inspection shows readable ForgeGUI MCP text."
        ),
        verify_paths=("out/forgegui-showcase-sample/clips/clip-01/clip.mp4",),
    ),
    Task(
        id="FG-SAMPLE-02",
        title="Review the sample against the brief and fix safe local defects",
        priority=20,
        prompt=f"""\
Independently review the ForgeGUI sample already rendered under
out\\forgegui-showcase-sample\\ against campaigns\\forgegui-showcase\\brief.yaml
and campaigns\\forgegui-showcase-sample\\brief.yaml.

Write the evidence to out\\forgegui-showcase-sample\\qa-review.md with these
sections: master path + SHA-256, FFprobe fields, full decode result, contact
sheet/frame inspection, caption/compliance check, music/audio check, platform
safe-area assessment, and an explicit "unverified" list (human playback, OCR,
account metrics).

Check, with evidence:
- 9:16 1080x1920, h264/yuv420p, 30 fps, 12-15 s, AAC audio track;
- "ForgeGUI MCP" present in the burned-in subtitles and legible in frames;
- caption contains the mandatory phrase and no banned phrase from the brief;
- separate official music track was mixed (render metadata / clip.json);
- no invented hashtags, mentions, promo codes or feature claims.

Fix only bounded local defects in the render/brief if you find them. If a
re-render is needed, do NOT re-run the same brief over the existing output: the
CLI clears clips/ on every run. Instead copy the brief with a new campaign_id
(or set CLIPAGENT_OUT_DIR to a new folder) so the first draft is preserved.
Do not claim that the 40% T1 audience share or 1% engagement rate can be
validated from video files: they are account/post metrics and remain
unverified. Report findings, fixes, and anything still unverified.

{_COMMON_RULES}""",
        acceptance=(
            "out/forgegui-showcase-sample/qa-review.md exists with evidence sections; "
            "the sample still passes `clipagent validate`."
        ),
        verify_paths=("out/forgegui-showcase-sample/qa-review.md",),
        verify_command=(
            str(VENV_PYTHON),
            "-m",
            "clipagent",
            "validate",
            "campaigns\\forgegui-showcase-sample\\brief.yaml",
        ),
    ),
    Task(
        id="PHASE3-GATES-REPAIR",
        title="Repair the false-positive Phase 3 gate work with real validator changes",
        priority=25,
        prompt=f"""\
The historical PHASE3-GATES task was marked done although it changed no files:
its verifier only re-ran existing tests. Do NOT edit that historical record.
Instead implement two REAL validator gates, with regression tests, in this task.

In clipagent\\validate.py:
1. Add an audio peak/clipping gate (`media.audio_peak`) using the measured peak
   level: fail when the peak is at or above -0.1 dBFS, warn above -1.0 dBFS,
   pass otherwise; skip cleanly when there is no audio or no peak measurement.
2. Add subtitle timing gates: parse the rendered captions.ass and check
   (a) cue coverage of the clip duration (`subtitles.coverage`): fail below 50%,
   warn below 80%, pass otherwise; and (b) how long each brief onscreen phrase is
   actually visible (`subtitles.branding_duration`): fail when a required phrase
   never appears, warn below 2.0 s, pass otherwise.
Keep both checks advisory-compatible with the existing Check/_Checks pattern and
make every threshold a small pure helper so it can be unit-tested.

Add tests in tests/test_validate_phase3_repair.py that prove each gate rejects
invalid input and accepts valid input (threshold boundaries for the helpers,
plus one integration assertion against the real rendered sample fixture).
Do not weaken or remove any existing check.

{_COMMON_RULES}""",
        acceptance=(
            "clipagent/validate.py and tests/test_validate_phase3_repair.py both changed; "
            "new tests cover fail/warn/pass for each gate; existing validation tests still pass."
        ),
        verify_paths=("tests/test_validate_phase3_repair.py",),
        verify_command=(
            str(VENV_PYTHON),
            "-m",
            "pytest",
            "tests/test_validate_phase3_repair.py",
            "tests/test_validate.py",
            "-q",
        ),
        require_changed_paths=("clipagent/validate.py", "tests/test_validate_phase3_repair.py"),
    ),
    Task(
        id="PHASE3-GATES",
        title="Strengthen Phase 3 compliance/quality gates with tests",
        priority=30,
        prompt=f"""\
Review AUTOMATION_PLAN.md, clipagent/validate.py and the existing tests, then
implement at most TWO bounded local compliance/quality improvements with tests.

Good candidates (only if the current code genuinely lacks them):
- an explicit check that rendered audio does not clip (peak level near 0 dBFS);
- a check that the burned-in subtitle cues cover a reasonable share of the
  clip and that the mandatory on-screen phrase is on screen long enough;
- clearer provenance checks for separately mixed music.
Do not weaken or reorder existing review/approval behavior, do not add external
dependencies, and do not touch publishing. Run the relevant tests plus the full
test suite at the end and report exact pass/fail counts.

{_COMMON_RULES}""",
        acceptance="At most two bounded gates added with tests; existing tests still pass.",
        verify_command=(
            str(VENV_PYTHON),
            "-m",
            "pytest",
            "tests/test_validate.py",
            "-q",
        ),
    ),
    Task(
        id="STT-VARIATION-AUDIT",
        title="Audit speech-to-text and variation limitations",
        priority=40,
        prompt=f"""\
Read clipagent/transcribe.py, clipagent/select.py, clipagent/pipeline.py and the
Phase 2 limitations in AUTOMATION_PLAN.md. Produce a practical audit as a NEW
file docs/stt-variation-audit.md covering:
- which local STT engines/models are already installed here (check, do not
  install or download anything);
- the best free/local STT options for this machine and their trade-offs;
- how variations currently differ (caption + small time shift, same scene) and
  what a bounded improvement would take;
- concrete recommended next steps, with risks and no cost claims.
Do not download models, install packages or change the pipeline in this task.
Create the docs/ directory if it does not exist, and do not finish until
docs/stt-variation-audit.md exists.

{_COMMON_RULES}""",
        acceptance="docs/stt-variation-audit.md exists and reports only verified facts about installed capabilities.",
        verify_paths=("docs/stt-variation-audit.md",),
    ),
    Task(
        id="STT-AUDIT-REVERIFY",
        title="Re-verify the STT/variation audit against code and environment",
        priority=50,
        prompt=f"""\
Independently re-verify docs\\stt-variation-audit.md: compute its current
SHA-256 and size, then check every factual claim against the current code
(clipagent\\transcribe.py, select.py, pipeline.py) and environment (installed
packages, PATH tools, model caches). Do NOT try to recreate or alter the
historical adoption hash. Write a new dated, hash-addressed record at
docs\\stt-audit-verification-<first 8 hex of the current audit hash>.md that
contains: audit path, full current hash, size, date, the historical adoption
evidence hash/size and an honest reconciliation note, a claim-by-claim
verification table with the command or code reference used, and any claim that
could not be verified. Add tests\\test_stt_audit_verification.py that recomputes
the audit hash, requires the matching hash-addressed record, and checks the
required content. Do not edit the audit itself.

{_COMMON_RULES}""",
        acceptance="The verification record matches the current audit hash and every claim is marked verified or unverified with evidence.",
        verify_paths=("docs/stt-audit-verification-9d14a94e.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_stt_audit_verification.py", "-q"),
        require_changed_paths=("docs/stt-audit-verification-9d14a94e.md", "tests/test_stt_audit_verification.py"),
    ),
    Task(
        id="CREATIVE-PIPELINE-VERIFY",
        title="Separate current-state verification of the creative pipeline wiring",
        priority=55,
        prompt=f"""\
The original CREATIVE-PIPELINE-WIRING task stays unrecorded because its \
pre-edit hash was missed; do NOT rewrite or backdate that history. Create a \
NEW current-state verification record docs\\creative-pipeline-verification.md \
citing: the current SHA-256 of clipagent\\pipeline.py, clipagent\\creative.py, \
tests\\test_creative_pipeline.py and out\\creative-qa\\forgegui-sample-qa.json; \
the independent verifier command and result; and the explicit statement that \
this verifies current behavior only, not the historical before/after change. \
Do not claim the original task was recorded.

{_COMMON_RULES}""",
        acceptance="docs/creative-pipeline-verification.md exists with current hashes and verifier evidence, and does not rewrite the original record.",
        verify_paths=("docs/creative-pipeline-verification.md",),
        verify_command=(
            str(VENV_PYTHON),
            "-m",
            "pytest",
            "tests/test_creative_pipeline.py",
            "tests/test_creative_sample_validation.py",
            "-q",
        ),
        require_changed_paths=("docs/creative-pipeline-verification.md",),
    ),
    Task(
        id="INSTAGRAM-SKILL-INTEGRATION",
        title="Integrate the useful local Instagram creative skill components",
        priority=60,
        prompt=f"""\
Inspect https://github.com/Jakeschincariol/instagram-agent-skill (license,
install requirements, file layout). Integrate ONLY useful local components into
this project: hook formulas/scoring, caption checks, script-beat timing for
spoken scripts, and text-quality/humanization checks. Put the skill notes at
.opencode/skills/instagram-creative/SKILL.md and the callable implementation in
clipagent/creative.py with pure, testable functions. Preserve attribution and
license notices. Do NOT install Apify, Publora, paid adapters or any social
account integration. Do not merely copy files: the functions must be callable
and covered by tests/test_instagram_skill.py.

{_COMMON_RULES}""",
        acceptance=".opencode/skills/instagram-creative/SKILL.md, clipagent/creative.py and tests/test_instagram_skill.py exist; tests cover hook scoring, caption checks, beat timing and humanization.",
        verify_paths=("tests/test_instagram_skill.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_instagram_skill.py", "-q"),
        require_changed_paths=(".opencode/skills/instagram-creative/SKILL.md", "clipagent/creative.py", "tests/test_instagram_skill.py"),
    ),
    Task(
        id="CREATIVE-PIPELINE-WIRING",
        title="Wire creative scoring into the clipping workflow",
        priority=70,
        prompt=f"""\
Connect clipagent\\creative.py to the real pipeline: generate several truthful
hook candidates based on the actual clip caption/content, score and rank them
as ADVISORY heuristics, run platform-specific caption checks, and apply beat
timing only when a spoken script actually exists. Never fabricate events,
overstate what the footage shows, or claim hook scores predict views. Keep the
final publishing decision human-approved. Add tests\\test_creative_pipeline.py
covering candidate generation, ranking, caption checks and the no-spoken-script
case. Do not break existing pipeline behavior.

{_COMMON_RULES}""",
        acceptance="The pipeline records ranked advisory hooks and caption checks in clip metadata; tests cover the integration and honest limitations.",
        verify_paths=("tests/test_creative_pipeline.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_creative_pipeline.py", "tests/test_cli.py", "-q"),
        require_changed_paths=("clipagent/pipeline.py", "tests/test_creative_pipeline.py"),
        held_reason=(
            "superseded for evidence by CREATIVE-PIPELINE-VERIFY (done): the original dispatch "
            "never captured pre-edit hashes, so it cannot be recorded honestly; manual review only"
        ),
    ),
    Task(
        id="CREATIVE-SAMPLE-VALIDATION",
        title="Validate the creative workflow on real local samples",
        priority=80,
        prompt=f"""\
Run the integrated creative workflow against the existing ForgeGUI sample and
at least one additional suitable local sample if available. Produce a
versioned report at out\\creative-qa\\forgegui-sample-qa.md showing before/after
hook/caption alternatives, checks run, findings, limitations and SHA-256 hashes.
Do not overwrite the master clip and do not publish. Add
tests\\test_creative_sample_validation.py that verifies the report content and
hashes.

{_COMMON_RULES}""",
        acceptance="The QA report exists with hashes, before/after alternatives and limitations; the master clip is unchanged.",
        verify_paths=(
            "out/creative-qa/forgegui-sample-qa.md",
            "out/creative-qa/forgegui-sample-qa.json",
        ),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_creative_sample_validation.py", "-q"),
        require_changed_paths=(
            "out/creative-qa/forgegui-sample-qa.md",
            "out/creative-qa/forgegui-sample-qa.json",
            "tests/test_creative_sample_validation.py",
            "clipagent/creative.py",
        ),
    ),
    Task(
        id="SUBTITLE-SAFE-AREA",
        title="Render a versioned platform draft with safe-area subtitle margin",
        priority=90,
        prompt=f"""\
Make the subtitle bottom margin configurable (default unchanged) and create a
NEW versioned platform draft with an 18% bottom margin (do not overwrite the
existing master or output folder). Inspect frames and validate that text is
readable and not obscured; if the change materially harms composition, report
it instead of forcing it. Add tests\\test_subtitle_safe_area.py proving the
configured margin reaches the ASS style and that the new draft is 9:16,
decodable and has the expected MarginV. Use only official ForgeGUI assets.

{_COMMON_RULES}""",
        acceptance="A new draft MP4 exists in a new output folder with MarginV >= 18% of height, passes ffprobe/decode and has readable text in inspected frames.",
        verify_paths=("out/forgegui-showcase-sample-safe/clips/clip-01/clip.mp4",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_subtitle_safe_area.py", "-q"),
        require_changed_paths=(
            "clipagent/subtitles.py",
            "clipagent/render.py",
            "clipagent/pipeline.py",
            "clipagent/brief.py",
            "tests/test_subtitle_safe_area.py",
        ),
    ),
    Task(
        id="END-TO-END-RELIABILITY",
        title="Run a fresh end-to-end reliability pass and document it",
        priority=100,
        prompt=f"""\
Run a fresh local brief through intake, selection, transcription where
available, editing, captions, validation and QA. Verify every stage and
artifact with hashes/media checks. Document unavailable STT or platform metrics
honestly in docs\\end-to-end-reliability.md. Add
tests\\test_end_to_end_reliability.py that checks the report's evidence and
refuses unverified claims.

{_COMMON_RULES}""",
        acceptance="docs/end-to-end-reliability.md records verified stage artifacts and honest limitations; its test passes.",
        verify_paths=("docs/end-to-end-reliability.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_end_to_end_reliability.py", "-q"),
        require_changed_paths=("docs/end-to-end-reliability.md", "tests/test_end_to_end_reliability.py"),
    ),
    Task(
        id="MODEL-BENCHMARK",
        title="Benchmark available no-cost worker models on bounded tasks",
        priority=110,
        prompt=f"""\
Compare the currently used worker model against other already-available,
no-cost models on the same bounded tasks (bug fix, small feature, independent
QA). Record latency, actual file changes, verifier/test outcomes and failure
rate in docs\\model-benchmark.md. Do NOT download models, send private data to a
new external provider, or incur costs without owner approval. Add
tests\\test_model_benchmark.py that validates the recorded evidence and rejects
unsupported claims.

{_COMMON_RULES}""",
        acceptance="docs/model-benchmark.md compares at least two available models with real measurements; its test passes.",
        verify_paths=("docs/model-benchmark.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_model_benchmark.py", "-q"),
        require_changed_paths=("docs/model-benchmark.md", "tests/test_model_benchmark.py"),
    ),
    Task(
        id="ALIGATR421-HANDLE-CHECK",
        title="Check public handle availability without creating accounts",
        priority=120,
        prompt=f"""\
Recheck public handle/profile availability for the intended handle on
Instagram, TikTok, YouTube and Kick using read-only public pages. Report only
verified findings in docs\\handle-check.md, including which platforms could not
be verified and why. Do NOT create, reserve or log into accounts. Add
tests\\test_handle_check.py validating the report structure and that it makes
no unverified availability claim.

{_COMMON_RULES}""",
        acceptance="docs/handle-check.md reports verified findings per platform with unverified ones clearly marked; no account action was taken.",
        verify_paths=("docs/handle-check.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_handle_check.py", "-q"),
        require_changed_paths=("docs/handle-check.md", "tests/test_handle_check.py"),
    ),
    Task(
        id="GIT-READINESS-AUDIT",
        title="Read-only Git readiness audit and safe staging plan",
        priority=130,
        prompt=f"""\
Perform a read-only audit of the uncommitted files, potential secrets, large
assets, .gitignore rules and the source-versus-generated boundary. Write
docs\\git-readiness-audit.md with findings and a recommended safe staging plan.
Do NOT stage, commit or push. Add tests\\test_git_readiness_audit.py validating
the report structure and that it contains no secret values (only redacted
findings).

{_COMMON_RULES}""",
        acceptance="docs/git-readiness-audit.md exists with redacted findings and a staging plan; nothing was staged or committed.",
        verify_paths=("docs/git-readiness-audit.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_git_readiness_audit.py", "-q"),
        require_changed_paths=("docs/git-readiness-audit.md", "tests/test_git_readiness_audit.py"),
    ),
    Task(
        id="RELEASE-PACKAGE",
        title="Build, hash and verify the Clipper-Release package",
        priority=140,
        prompt=f"""\
Build a verified release package at C:\\Users\\HP\\OneDrive\\Desktop\\Clipper-Release
from the validated 18%-safe-area ForgeGUI draft: labeled TikTok, Instagram Reels
and YouTube-Shorts-internal-preview copies of the same clean master, platform
captions, README, SHA-256 manifest, media validation report, test evidence and
publishing-status declaration. Never overwrite the master and never publish.
Every packaged file must be in MANIFEST.sha256 and independently re-hashed.

{_COMMON_RULES}""",
        acceptance="The release folder exists with all packaged files, the manifest matches every file, and no publishing or platform approval is claimed.",
        verify_paths=("out/release/clipper-release-evidence.json",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_release_package.py", "-q"),
        require_changed_paths=("out/release/clipper-release-evidence.json", "tests/test_release_package.py"),
    ),
    Task(
        id="CLIP-QUALITY-ASSESSMENT",
        title="Build the evidence-based clip quality assessment report",
        priority=152,
        prompt=f"""\
Implement clipagent\\quality_assessment.py: a versioned JSON/Markdown report per
clip covering media integrity, audio peak/loudness/silence, subtitle safe area,
coverage/timing/density, branding/campaign compliance, unresolved placeholders,
hook quality, hook/content alignment, campaign relevance, pacing and text
quality. Unknown metrics are NOT_ASSESSED (never passing); hard failures
override averages; final decision REJECT / REVISE / READY_FOR_HUMAN_REVIEW.
Visual semantics and speech alignment stay NOT_ASSESSED without an approved
local vision model or a real transcript; never send frames/text remotely.
Add tests\\test_quality_assessment.py covering the decision rules and components.

{_COMMON_RULES}""",
        acceptance="The assessment module produces evidence-backed decisions and its tests cover FAIL/WARN/NOT_ASSESSED behavior.",
        verify_paths=("tests/test_quality_assessment.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_quality_assessment.py", "-q"),
        require_changed_paths=("clipagent/quality_assessment.py", "tests/test_quality_assessment.py"),
    ),
    Task(
        id="QUALITY-GATE-INTEGRATION",
        title="Make the quality assessment a mandatory validation gate",
        priority=153,
        prompt=f"""\
Integrate the quality assessment into validate_campaign as a required gate
before a clip can be ready for human review. Hard failures (REJECT) must make
the clip invalid; REVISE is surfaced as a warning; the decision, component
details and report path are recorded in the validation report. Write
quality-assessment.json/md per campaign. Add
tests\\test_quality_gate_integration.py proving a hard failure blocks
readiness and that the gate appears in the report. Never auto-publish.

{_COMMON_RULES}""",
        acceptance="Validation includes quality.assessment; a proven hard failure makes the clip invalid; tests cover pass/warn/fail mapping.",
        verify_paths=("tests/test_quality_gate_integration.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_quality_gate_integration.py", "-q"),
        require_changed_paths=("clipagent/validate.py", "tests/test_quality_gate_integration.py"),
    ),
    Task(
        id="STT-STATE-RECONCILIATION",
        title="Reconcile the STT blocked-versus-adopted journal state",
        priority=151,
        prompt=f"""\
Explain why STT-VARIATION-AUDIT was failed/blocked in run 20261221T212934Z-9a6c9b
but later shows adopted with attempts 0, without rewriting history. Repair the
requeue audit trail so the pre-requeue attempt count stays visible, and add a
regression test. Do not blindly rerun the original task.

{_COMMON_RULES}""",
        acceptance="The requeue path preserves the prior attempt count in the journal and status output; regression tests pass.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_manager.py", "-q", "-k", "requeue"),
        require_changed_paths=("bridge/manager.py", "tests/test_manager.py"),
    ),
    Task(
        id="REPEATABLE-END-TO-END",
        title="Repeat the complete workflow on isolated fixtures",
        priority=154,
        prompt=f"""\
Run the complete pipeline twice on the same safe fixture into isolated
versioned output folders. Verify intake (prior evidence), brief/source hashes,
selection, creative checks, render, full decode, validation, quality-assessment
report and per-run manifest. Confirm REVISE is never release-ready and that
hard failures invalidate a clip while NOT_ASSESSED dimensions are listed, not
passed. Document evidence in docs\\repeatable-end-to-end.md and add
tests\\test_repeatable_end_to_end.py.

{_COMMON_RULES}""",
        acceptance="Two isolated runs are byte-identical where deterministic, every stage is verified, and REVISE is explicitly not release-ready.",
        verify_paths=("docs/repeatable-end-to-end.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_repeatable_end_to_end.py", "-q"),
        require_changed_paths=("docs/repeatable-end-to-end.md", "tests/test_repeatable_end_to_end.py"),
    ),
    Task(
        id="RELEASE-PACKAGE-REPRODUCIBILITY",
        title="Independently re-verify the Desktop release package",
        priority=155,
        prompt=f"""\
Independently validate the existing Desktop release package and its manifest
without overwriting it or changing publishing status. Recompute every hash,
compare the manifest with the files present, confirm the three drafts are the
same valid master and that YouTube is labeled internal preview only. Record
the evidence in docs\\release-package-reproducibility.md.

{_COMMON_RULES}""",
        acceptance="The release manifest matches every packaged file and the report records the verification without modifying the package.",
        verify_paths=("docs/release-package-reproducibility.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_release_package.py", "-q"),
        require_changed_paths=("docs/release-package-reproducibility.md",),
    ),
    Task(
        id="TASK-ORCHESTRATION-HARDENING",
        title="Prove the manager task-by-task review loop against the real registry",
        priority=156,
        prompt=f"""\
Prove the manager decomposes the master backlog, selects the next eligible
task from the real APPROVED_QUEUE, dispatches one bounded worker task, reviews
evidence, records an accurate result, advances only after verified success and
handles failure/restart/STOP. Add tests\\test_task_orchestration.py that use the
real registry (not just documented policy). Do not run concurrent managers or
install persistent services.

{_COMMON_RULES}""",
        acceptance="Tests use the real task registry and prove one-task-at-a-time selection, evidence review, accurate recording, failure/restart/STOP handling and advancement.",
        verify_paths=("tests/test_task_orchestration.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_task_orchestration.py", "-q"),
        require_changed_paths=("tests/test_task_orchestration.py",),
    ),
    Task(
        id="STT-OPTIONS-DECISION",
        title="Document and evaluate local/free STT options",
        priority=160,
        prompt=f"""\
Compare local/free STT options (faster-whisper, openai-whisper, whisper.cpp,
Vosk, Windows built-in speech) for quality, hardware/RAM/disk needs, license,
offline operation, provenance and limitations. Write docs\\stt-options-decision.md
with a recommendation and an explicit "nothing installed" status. Do NOT install
or download models and do not call paid or remote transcription services. Add
tests\\test_stt_options_decision.py validating the document's structure and that
it never claims STT is active.

{_COMMON_RULES}""",
        acceptance="The decision document covers each option with license/offline/hardware trade-offs and states no STT is installed; its test passes.",
        verify_paths=("docs/stt-options-decision.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_stt_options_decision.py", "-q"),
        require_changed_paths=("docs/stt-options-decision.md", "tests/test_stt_options_decision.py"),
    ),
    Task(
        id="MODEL-BENCHMARK-REVIEW",
        title="Interpret the bounded model benchmark without overclaiming",
        priority=161,
        prompt=f"""\
Review docs\\model-benchmark.md and docs\\model-decision-brief.md. Write
docs\\model-benchmark-review.md separating what the small sample supports
(correctness on three bounded tasks) from what it cannot support (universal
ranking, cost, privacy). No model-default change.

{_COMMON_RULES}""",
        acceptance="docs/model-benchmark-review.md states the evidence limits and makes no universal ranking claim.",
        verify_paths=("docs/model-benchmark-review.md", "tests/test_model_benchmark_review.py"),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_model_benchmark_review.py", "-q"),
        require_changed_paths=("docs/model-benchmark-review.md", "tests/test_model_benchmark_review.py"),
    ),
    Task(
        id="HYBRID-MODEL-ROUTING",
        title="Plan hybrid model routing (plan only, no implementation)",
        priority=162,
        prompt=f"""\
Write docs\\hybrid-routing-plan.md ONLY: sensitivity labels, local-only handling
for sensitive tasks, approved SubQ use for non-sensitive tasks, unknown
sensitivity failing closed, no sensitive remote fallback, tests and rollback.
Do NOT implement routing or change any model default; that is owner-gated.

{_COMMON_RULES}""",
        acceptance="docs/hybrid-routing-plan.md is a plan with fail-closed rules and no code/default change.",
        verify_paths=("docs/hybrid-routing-plan.md", "tests/test_hybrid_routing_plan.py"),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_hybrid_routing_plan.py", "-q"),
        require_changed_paths=("docs/hybrid-routing-plan.md", "tests/test_hybrid_routing_plan.py"),
    ),
    Task(
        id="PERFORMANCE-LEARNING-DESIGN",
        title="Design future performance-based calibration",
        priority=163,
        prompt=f"""\
Write docs\\performance-learning-design.md describing how real watch time,
retention, completion and engagement could later calibrate hook/quality scores.
Do not fabricate metrics, scrape accounts or integrate accounts; mark every
metric as future/unavailable until real data exists with owner approval.

{_COMMON_RULES}""",
        acceptance="docs/performance-learning-design.md separates measured facts from future metrics and requires owner approval for data access.",
        verify_paths=("docs/performance-learning-design.md", "tests/test_performance_learning_design.py"),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_performance_learning_design.py", "-q"),
        require_changed_paths=("docs/performance-learning-design.md", "tests/test_performance_learning_design.py"),
    ),
    Task(
        id="DOCUMENTATION",
        title="Align documentation with verified behavior",
        priority=164,
        prompt=f"""\
Align README, AUTOMATION_PLAN.md, bridge docs and status semantics with the
verified behavior of the manager, quality gate, STT limits and run/stop/recovery
commands. Record the alignment in docs\\documentation-alignment.md. No feature claims.

{_COMMON_RULES}""",
        acceptance="Documentation matches verified behavior and docs/documentation-alignment.md lists what changed.",
        verify_paths=("docs/documentation-alignment.md", "tests/test_documentation_alignment.py"),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_documentation_alignment.py", "-q"),
        require_changed_paths=(
            "README.md",
            "AUTOMATION_PLAN.md",
            "bridge/README.md",
            "bridge/AUTOPILOT.md",
            "docs/documentation-alignment.md",
            "tests/test_documentation_alignment.py",
        ),
    ),
    Task(
        id="FORGEGUI-QUALITY-FOLLOWUP-02",
        title="Investigate and improve the ForgeGUI sample REVISE warnings",
        priority=165,
        prompt=f"""\
Recompute the ForgeGUI safe-sample quality assessment and diagnose each REVISE
warning (hook_content_alignment 25%, text_quality 54.7), separating lexical
heuristic limitations from real content mismatch. Fix only demonstrated scorer
defects with regression tests (for example short-text burstiness and CamelCase
brand names), derive hook candidates from actual caption content, and produce a
NEW versioned draft/QA output if a better truthful caption is supported. Never
overwrite masters or the release package, never force READY, never weaken a
gate. Record evidence in docs\\forgegui-quality-followup-02.md and add
tests\\test_forgegui_quality_followup.py.

{_COMMON_RULES}""",
        acceptance="Each warning has a root-cause finding; only evidence-justified scorer changes are made; a new versioned output is independently verified; the result may honestly remain REVISE.",
        verify_paths=("docs/forgegui-quality-followup-02.md", "tests/test_forgegui_quality_followup.py"),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_forgegui_quality_followup.py", "-q"),
        require_changed_paths=(
            "clipagent/creative.py",
            "clipagent/pipeline.py",
            "docs/forgegui-quality-followup-02.md",
            "tests/test_forgegui_quality_followup.py",
        ),
    ),
    Task(
        id="SUPERVISOR-NONINTERACTIVE",
        title="Implement the visible PowerShell self-driving supervisor",
        priority=170,
        prompt=f"""\
Implement the visible foreground supervisor: bridge\\supervisor.py plus
bridge\\supervisor.ps1 with start/status/stop. It launches separate
non-interactive `opencode run` worker invocations through bridge\\manager.py one
at a time, verifies evidence, checkpoints, advances automatically, and recovers
from failures/timeouts/restarts with bounded retries. Keep one lock and one
child at a time; STOP/Ctrl+C terminates the child safely. No hidden service or
startup persistence. Add tests\\test_supervisor.py and demonstrate sequential
workers in a harmless selftest.

{_COMMON_RULES}""",
        acceptance="One start, one status and one stop command exist; tests prove sequential workers, automatic advancement, bounded failure recovery, restart and STOP handling.",
        verify_paths=("tests/test_supervisor.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_supervisor.py", "-q"),
        require_changed_paths=(
            "bridge/supervisor.py",
            "bridge/supervisor.ps1",
            "tests/test_supervisor.py",
            "bridge/manager.py",
            "bridge/worker.py",
        ),
    ),
    Task(
        id="FORGEGUI-HOOK-FOLLOWUP",
        title="Diagnose the remaining weak ForgeGUI hook honestly",
        priority=171,
        prompt=f"""\
Diagnose the remaining weak-hook warning on the ForgeGUI follow-up draft. Decide
whether it is a real creative deficiency or a heuristic limitation, using only
local brief/caption/footage metadata. Generate alternate truthful hook/caption
candidates in a NEW versioned output; never tune thresholds or force READY.
Document findings in docs\\forgegui-hook-followup.md with tests.

{_COMMON_RULES}""",
        acceptance="docs/forgegui-hook-followup.md separates heuristic limits from creative defects and preserves all prior masters.",
        verify_paths=("docs/forgegui-hook-followup.md",),
        require_changed_paths=("docs/forgegui-hook-followup.md",),
        held_reason="Excluded from dispatch: two failed local attempts; owner approval required before any retry.",
    ),
    Task(
        id="PLATFORM-EXPORT-PROFILES",
        title="Implement platform export profiles and compliance decisions",
        priority=172,
        prompt=f"""\
Implement explicit TikTok, Instagram Reels and YouTube Shorts export profiles
with dimensions/duration/encoding/audio/safe-area/caption/metadata rules,
content-rights and disclosure checks, and a PASS / NEEDS_OWNER_REVIEW / BLOCKED
decision per platform. Generate independently versioned packages with SHA-256
manifests; identical masters must not be labeled unique edits. Keep draft-only
and surface branding/music conflicts instead of stripping branding. Add
tests\\test_platform_profiles.py.

{_COMMON_RULES}""",
        acceptance="Profiles are auditable, per-platform decisions are scored with evidence, and no live upload or account action occurs.",
        verify_paths=("tests/test_platform_profiles.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_platform_profiles.py", "-q"),
        require_changed_paths=("tests/test_platform_profiles.py",),
    ),
    Task(
        id="SOCIAL-CONNECTOR-MOCKS",
        title="Implement common provider interface and mock social adapters",
        priority=173,
        prompt=f"""\
Implement a common provider interface plus mock/dry-run adapters for YouTube,
Instagram and TikTok, with contract tests for metadata, asset validation,
privacy defaults (private/unlisted in test mode), upload lifecycle,
retry/idempotency, errors and status retrieval. Local code and tests only;
every provider stays NOT_CONNECTED. No browser scraping, login automation,
passwords or OAuth. Add tests\\test_social_connectors.py.

{_COMMON_RULES}""",
        acceptance="Mock adapters and contract tests pass; providers are clearly marked NOT_CONNECTED.",
        verify_paths=("tests/test_social_connectors.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_social_connectors.py", "-q"),
        require_changed_paths=("tests/test_social_connectors.py",),
    ),
    Task(
        id="PUBLISHING-DRAFT-WORKFLOW",
        title="Implement the local publishing draft state machine",
        priority=174,
        prompt=f"""\
Implement the local draft lifecycle CREATED -> QA_PASSED -> PLATFORM_READY ->
AWAITING_OWNER_APPROVAL -> UPLOAD_IN_PROGRESS -> PUBLISHED/FAILED/CANCELLED, with a
per-post manifest (asset hash, platform/account, caption, privacy,
disclosures, timing, owner-approval record) and idempotency keys. Mock/test only:
no real upload or account call. Add tests\\test_publishing_workflow.py.

{_COMMON_RULES}""",
        acceptance="The state machine and manifest are tested locally; no live provider call is possible.",
        verify_paths=("tests/test_publishing_workflow.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_publishing_workflow.py", "-q"),
        require_changed_paths=("tests/test_publishing_workflow.py",),
    ),
    Task(
        id="ANALYTICS-LEARNING-SCHEMAS",
        title="Implement analytics schemas and offline learning checks",
        priority=175,
        prompt=f"""\
Implement schemas for genuine aggregate metrics with source provenance and
capture time, plus offline holdout/uncertainty checks and score rollback. All
metrics stay UNAVAILABLE until authorized API access; never invent engagement
or performance figures. Add tests\\test_analytics_learning.py.

{_COMMON_RULES}""",
        acceptance="Schemas and holdout/rollback tests pass; no metric is fabricated or presented as measured.",
        verify_paths=("tests/test_analytics_learning.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_analytics_learning.py", "-q"),
        require_changed_paths=("tests/test_analytics_learning.py",),
    ),
    Task(
        id="FINAL-E2E-ACCEPTANCE",
        title="Run the final local product acceptance audit",
        priority=176,
        prompt=f"""\
Run the final local end-to-end acceptance: campaign intake to versioned
platform packages, QA/hashes/manifests, draft publishing lifecycle with mock
provider responses, security/secret scan, full tests, FFprobe/decode, campaign
validation and queue/journal audit. Write docs\\final-e2e-acceptance.md
separating LOCAL PRODUCT COMPLETE, LIVE PROVIDER NOT_CONNECTED, OWNER APPROVAL
REQUIRED, APP/API REVIEW REQUIRED and NOT_ASSESSED. Add
tests\\test_final_acceptance.py.

{_COMMON_RULES}""",
        acceptance="docs/final-e2e-acceptance.md contains the separated status sections backed by real checks; no mock is called a live integration.",
        verify_paths=("docs/final-e2e-acceptance.md",),
        require_changed_paths=("docs/final-e2e-acceptance.md",),
    ),
    Task(
        id="REAL-PROVIDER-AUTH",
        title="Connect real social provider OAuth (OWNER GATE)",
        priority=177,
        gated=True,
        prompt="OWNER GATE: real OAuth/app registration/account linking/token storage. Never execute automatically.",
    ),
    Task(
        id="LIVE-PUBLISHING-APPROVAL",
        title="Publish or schedule to a live account (OWNER GATE)",
        priority=178,
        gated=True,
        prompt="OWNER GATE: each live upload/publish/schedule requires explicit owner approval of the exact asset, account, caption, privacy and timing. Never execute automatically.",
    ),
    Task(
        id="HOSTED-DEPLOYMENT",
        title="Deploy hosted coordinator/execution (OWNER GATE)",
        priority=179,
        gated=True,
        prompt="OWNER GATE: commit/push/deploy and GitHub Actions cost acknowledgement required. Never execute automatically.",
    ),
    Task(
        id="SUPERVISOR-TERMINAL-STATE",
        title="Fix false product completion in the supervisor",
        priority=180,
        prompt=f"""\
Make the supervisor classify terminal state honestly: a drained dispatch queue
with blocked/pending required tasks must yield BLOCKED/INCOMPLETE, never
complete, and product_complete may be true only when FINAL-E2E-ACCEPTANCE is
done and no gate or blocked task remains. Preserve attempt history. Add
regression tests.

{_COMMON_RULES}""",
        acceptance="Blocked required tasks produce blocked, needs_review produces incomplete, gated-only produces approval_required, and product_complete requires FINAL-E2E-ACCEPTANCE.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_supervisor.py", "-q"),
        require_changed_paths=("bridge/supervisor.py", "tests/test_supervisor.py"),
    ),
    Task(
        id="MANAGER-ACCEPTED-STATUS",
        title="Make accepted a terminal manager state",
        priority=200,
        prompt=f"""\
Add `accepted` as a terminal status in every manager selection/dispatch path
(choose_next, plan_actions, gated-state calculation, envelope ACK mapping) and
in the supervisor queue snapshot. Add regression tests proving an accepted task
is never dispatched again and never counted as an owner gate.

{_COMMON_RULES}""",
        acceptance="accepted tasks are skipped by every selector and mapped honestly in ACKs; regression tests pass.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_manager.py", "tests/test_supervisor.py", "-q"),
        require_changed_paths=("bridge/manager.py", "bridge/supervisor.py", "tests/test_manager.py", "tests/test_supervisor.py"),
    ),
    Task(
        id="CREATIVE-WIRING-CLOSURE",
        title="Close CREATIVE-PIPELINE-WIRING with refreshed evidence",
        priority=201,
        prompt=f"""\
After MANAGER-ACCEPTED-STATUS passes, write a NEW addendum with current hashes
and fresh verifier results for the creative pipeline (do not edit the historical
verification record), then transition CREATIVE-PIPELINE-WIRING from
needs_review to accepted in the journal with an evidence history entry. Add a
test that the task is accepted and never selected again.

{_COMMON_RULES}""",
        acceptance="The addendum matches current hashes, the journal shows accepted with preserved history, and the task is no longer selectable.",
        verify_paths=("docs/creative-pipeline-verification-addendum-20261222.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_creative_wiring_closure.py", "-q"),
        require_changed_paths=("docs/creative-pipeline-verification-addendum-20261222.md", "tests/test_creative_wiring_closure.py"),
    ),
    Task(
        id="PLATFORM-PROFILE-SPEC",
        title="Implement platform profile specifications and decisions",
        priority=202,
        prompt=f"""\
Create clipagent\\platforms.py with explicit TikTok, Instagram Reels and YouTube
Shorts profiles (dimensions, duration, audio, extension, caption/title limits,
safe area) and a PASS / NEEDS_OWNER_REVIEW / BLOCKED decision per platform with
evidence. Add tests\\test_platforms.py. No network, accounts or uploads.

{_COMMON_RULES}""",
        acceptance="Profiles are auditable data, each platform returns a justified decision, and tests cover pass/review/blocked.",
        verify_paths=("tests/test_platforms.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_platforms.py", "-q"),
        require_changed_paths=("clipagent/platforms.py", "tests/test_platforms.py"),
    ),
    Task(
        id="PLATFORM-POLICY-RISKS",
        title="Document platform policy risks and conservative fallbacks",
        priority=203,
        prompt=f"""\
Write docs\\platform-policy-risks.md covering TikTok branding/watermark and
internal-tool eligibility risks, Instagram API eligibility, YouTube quota/
privacy, unresolved questions and the manual-export fallback. Never invent a
compliance guarantee.

{_COMMON_RULES}""",
        acceptance="docs/platform-policy-risks.md states verified risks, unresolved questions and fallbacks without claiming compliance.",
        verify_paths=("docs/platform-policy-risks.md",),
        require_changed_paths=("docs/platform-policy-risks.md",),
    ),
    Task(
        id="PLATFORM-EXPORT-BUILDER",
        title="Build platform-labelled draft export packages",
        priority=204,
        prompt=f"""\
Create clipagent\\platform_export.py that, from one validated master, builds
separate platform-labelled draft packages with captions, metadata, decisions and
SHA-256 manifests. Identical masters must never be presented as unique edits.
YouTube stays internal preview. Add tests\\test_platform_export.py.

{_COMMON_RULES}""",
        acceptance="Three labelled packages with verified manifests and honest edit labels are generated locally.",
        verify_paths=("tests/test_platform_export.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_platform_export.py", "-q"),
        require_changed_paths=("clipagent/platform_export.py", "tests/test_platform_export.py"),
    ),
    Task(
        id="PROVIDER-INTERFACE-MOCKS",
        title="Implement provider contracts and mock adapters",
        priority=205,
        prompt=f"""\
Create clipagent\\connectors\\base.py and mocks.py with a common provider
interface and YouTube/Instagram/TikTok mock adapters: privacy defaults private/
unlisted, idempotency keys, upload lifecycle, status retrieval and errors. All
providers marked NOT_CONNECTED; zero network calls. Add tests\\test_connectors.py.

{_COMMON_RULES}""",
        acceptance="Contract tests pass for all three mocks, no socket/network is used, and no provider is called connected.",
        verify_paths=("tests/test_connectors.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_connectors.py", "-q"),
        require_changed_paths=("clipagent/connectors/base.py", "clipagent/connectors/mocks.py", "tests/test_connectors.py"),
    ),
    Task(
        id="PUBLISHING-DRAFT-STATE",
        title="Implement the local publishing draft lifecycle",
        priority=206,
        prompt=f"""\
Create clipagent\\publishing.py implementing CREATED -> QA_PASSED ->
PLATFORM_READY -> AWAITING_OWNER_APPROVAL -> UPLOAD_IN_PROGRESS ->
PUBLISHED/FAILED/CANCELLED with a per-post manifest (asset hash, platform/
account, caption, privacy, disclosures, timing, owner approval) and idempotency.
Mock providers only; no real upload. Add tests\\test_publishing.py.

{_COMMON_RULES}""",
        acceptance="Illegal transitions are rejected, approval binds the exact manifest, duplicate uploads are prevented, and no live call is possible.",
        verify_paths=("tests/test_publishing.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_publishing.py", "-q"),
        require_changed_paths=("clipagent/publishing.py", "tests/test_publishing.py"),
    ),
    Task(
        id="ANALYTICS-SCHEMA",
        title="Implement truthful analytics schemas and learning guards",
        priority=207,
        prompt=f"""\
Create clipagent\\analytics.py with aggregate metric schemas (source, capture
time, definition), UNAVAILABLE by default, holdout evaluation, uncertainty and
rollback helpers. Never fabricate metrics or connect accounts. Add
tests\\test_analytics.py.

{_COMMON_RULES}""",
        acceptance="Schemas default to UNAVAILABLE, holdout rejects degrading adjustments, and tests cover uncertainty and rollback.",
        verify_paths=("tests/test_analytics.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_analytics.py", "-q"),
        require_changed_paths=("clipagent/analytics.py", "tests/test_analytics.py"),
    ),
    Task(
        id="FINAL-ACCEPTANCE-HARNESS",
        title="Run the final local product acceptance harness",
        priority=208,
        prompt=f"""\
Build tests\\test_final_acceptance.py covering validated media, platform export
packages, mock publishing lifecycle and analytics UNAVAILABLE defaults, and
write docs\\final-e2e-acceptance.md separating LOCAL_PRODUCT_COMPLETE,
NOT_CONNECTED, OWNER_APPROVAL_REQUIRED, NOT_ASSESSED and BLOCKED. A mock is never
called live.

{_COMMON_RULES}""",
        acceptance="The acceptance test passes over the integrated local pieces and the report separates every status honestly.",
        verify_paths=("docs/final-e2e-acceptance.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_final_acceptance.py", "-q"),
        require_changed_paths=("tests/test_final_acceptance.py", "docs/final-e2e-acceptance.md"),
    ),
    Task(
        id="AUTOPILOT-RUNBOOK",
        title="Write the authoritative autopilot runbook",
        priority=209,
        prompt=f"""\
Write docs\\autopilot-runbook.md covering manager/worker/supervisor start, status
and stop commands, local model selection, reduced-context recipe, verification,
recovery, journal semantics and all authorization boundaries. Commands must
match the installed CLI.

{_COMMON_RULES}""",
        acceptance="docs/autopilot-runbook.md matches the real CLI and documents every boundary and recovery path.",
        verify_paths=("docs/autopilot-runbook.md",),
        require_changed_paths=("docs/autopilot-runbook.md",),
    ),
    Task(
        id="STT-CAPABILITY-REPORT",
        title="Report local STT capability honestly",
        priority=210,
        prompt=f"""\
Add a `capabilities()` report to clipagent\\transcribe.py: installed backend(s),
detected local model caches, whether transcription is actually operational
(engine AND cached model), and the precise reason when it is not. Never claim
STT is operational without both. Add tests to tests\\test_transcribe.py; do not
install or download anything.

{_COMMON_RULES}""",
        acceptance="capabilities() reports unavailable without an engine or model and is covered by tests; no download occurs.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_transcribe.py", "-q"),
        require_changed_paths=("clipagent/transcribe.py", "tests/test_transcribe.py"),
    ),
    Task(
        id="CUE-TIMESTAMP-VALIDATION",
        title="Validate subtitle cues and alignment honesty",
        priority=211,
        prompt=f"""\
Create clipagent\\alignment.py with cue timestamp validation: reject negative,
zero-length, out-of-duration, overlapping or non-monotonic cues; normalize safe
cases; report missing/partial timestamps honestly and keep word-level alignment
NOT_ASSESSED without a real STT transcript. Add tests\\test_alignment.py covering
valid, partially valid and invalid inputs. Never invent word timestamps.

{_COMMON_RULES}""",
        acceptance="Validation accepts valid cues, rejects/clamps invalid ones explicitly, and never claims word-level alignment.",
        verify_paths=("tests/test_alignment.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_alignment.py", "-q"),
        require_changed_paths=("clipagent/alignment.py", "tests/test_alignment.py"),
    ),
    Task(
        id="FRAME-EVIDENCE-EXTRACTOR",
        title="Extract deterministic frame evidence and contact sheets",
        priority=212,
        prompt=f"""\
Create clipagent\\frames.py using existing FFmpeg: deterministic frame sampling,
contact-sheet image generation, per-frame timestamps, source SHA-256 and command
provenance in frames.json. It must state that this is frame extraction only, NOT
semantic visual understanding. Add tests\\test_frames.py on synthetic footage.
Never overwrite an existing evidence folder.

{_COMMON_RULES}""",
        acceptance="A contact sheet plus timestamped provenance JSON is produced deterministically and never claims semantic understanding.",
        verify_paths=("tests/test_frames.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_frames.py", "-q"),
        require_changed_paths=("clipagent/frames.py", "tests/test_frames.py"),
    ),
    Task(
        id="ANALYTICS-DATA-QUALITY",
        title="Add analytics data-quality and provenance checks",
        priority=213,
        prompt=f"""\
Extend clipagent\\analytics.py with data-quality checks: measured metrics must
have source/capture time/definition, unknown or negative metrics are flagged,
duplicate capture sets are deduplicated, stale captures are reported, and unit
mismatches are caught. Keep missing metrics UNAVAILABLE, never zero. Extend
tests\\test_analytics.py.

{_COMMON_RULES}""",
        acceptance="Quality checks flag provenance, duplicates, staleness and units; tests cover each; no metric is fabricated.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_analytics.py", "-q"),
        require_changed_paths=("clipagent/analytics.py", "tests/test_analytics.py"),
    ),
    Task(
        id="LOCAL-QWEN-CANARY",
        title="Prove the manager-worker-local Qwen3 chain in a disposable workspace",
        priority=0,
        prompt=f"""\
Work only inside out\\local-canary\\ (a disposable canary project):
1. Read README.md, calculator.py and test_calculator.py.
2. Use the edit tool to fix the bug in calculator.py so add(a, b) returns the sum.
3. Do NOT modify README.md or test_calculator.py.
4. Use the write tool to create CHANGELOG.md with one short entry describing the fix.
5. Use the shell tool exactly once with this exact command:
   cd out/local-canary; python -m unittest -v
6. Do not use any other tool or command. Stop after reporting the test result.

{_COMMON_RULES}""",
        acceptance="calculator.py returns the sum, the tests and README are unchanged, CHANGELOG.md exists and the canary unittest run passes.",
        verify_paths=("out/local-canary/calculator.py", "out/local-canary/CHANGELOG.md"),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_local_canary_output.py", "-q"),
        require_changed_paths=("out/local-canary/calculator.py", "out/local-canary/CHANGELOG.md"),
    ),
    Task(
        id="LOCAL-WORKER-PERMISSION-HARDENING",
        title="Make worker permission merging deterministic and detectable",
        priority=214,
        prompt=f"""\
Add a deterministic permission-rule analyzer (bridge\\permissions.py), make the
worker agent selectable per invocation via CLIPAGENT_WORKER_AGENT (default
autoworker unchanged), and add a clean minimal .opencode\\agents\\localcanary.md
whose rules contain no broader rule after the exact shell allow. Add regression
tests proving the canary override failure is detected. No global default change.

{_COMMON_RULES}""",
        acceptance="A later broader ask/deny over an exact allow is detected by tests; localcanary resolves the exact command to allow; autoworker default is unchanged.",
        verify_paths=("tests/test_permissions.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_permissions.py", "tests/test_worker.py", "-q"),
        require_changed_paths=(
            "bridge/permissions.py",
            "tests/test_permissions.py",
            ".opencode/agents/localcanary.md",
            "bridge/worker.py",
            "tests/test_worker.py",
        ),
    ),
    Task(
        id="LOCAL-QWEN-PERMISSION-RECANARY",
        title="Recanary the exact shell permission with the localcanary agent",
        priority=1,
        prompt=f"""\
Work only on these exact repository-relative files (never assume the current directory):
- out\\local-perm-recanary\\README.md
- out\\local-perm-recanary\\calculator.py
- out\\local-perm-recanary\\test_calculator.py

1. Use the read tool on each of those three exact paths BEFORE anything else.
2. Use the edit tool on out\\local-perm-recanary\\calculator.py so add(a, b) returns the sum.
3. Do NOT modify README.md or test_calculator.py.
4. Use the write tool to create out\\local-perm-recanary\\CHANGELOG.md with one short entry.
5. Only after steps 2-4, use the shell tool exactly once with command `python -m unittest -v` and workdir `out/local-perm-recanary`. Do not put `cd` in the command.
6. Do not use any other tool or command.
7. Never claim success unless the edit and write actually happened and the shell command actually ran. Report the real result.

{_COMMON_RULES}""",
        acceptance="calculator.py returns the sum, README/tests unchanged, CHANGELOG exists, and the exact unittest command executes at runtime.",
        verify_paths=("out/local-perm-recanary/calculator.py", "out/local-perm-recanary/CHANGELOG.md"),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_local_perm_recanary_output.py", "-q"),
        require_changed_paths=("out/local-perm-recanary/calculator.py", "out/local-perm-recanary/CHANGELOG.md"),
    ),
    Task(
        id="WORKER-CONFIGURATION-VALIDATION",
        title="Validate worker configuration early with actionable errors",
        priority=2,
        prompt=f"""\
Create EXACTLY two NEW files and change nothing else. The complete specification
is in this prompt - do NOT read or glob any existing repository file, and do NOT
edit bridge\\worker.py.

File 1: bridge\\worker_config.py
- `from dataclasses import dataclass`
- `@dataclass(frozen=True) class WorkerConfigIssue: field: str; message: str`
- `def validate_worker_config(agent_name: str, model: str, required_paths: list[str]) -> list[WorkerConfigIssue]:`
  - invalid agent name (must match ^[a-z0-9][a-z0-9-]{{1,40}}$) -> WorkerConfigIssue("agent", ...)
  - empty model or no "/" in model -> WorkerConfigIssue("model", ...)
  - each missing required path -> WorkerConfigIssue(path, "missing required file: <path>")
  - return the list (empty list means valid); never include file contents or secrets.

File 2: tests\\test_worker_config.py
- pytest tests for: valid config returns []; bad agent, bad model and a missing path each return the expected issue field.

Then run exactly:
C:\\Users\\HP\\clipping-agent\\.venv\\Scripts\\python.exe -m pytest tests\\test_worker_config.py -q

{_COMMON_RULES}""",
        acceptance="Invalid agent/model/paths produce actionable errors; valid configuration is accepted; tests pass.",
        verify_paths=("tests/test_worker_config.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_worker_config.py", "-q"),
        require_changed_paths=("bridge/worker_config.py", "tests/test_worker_config.py"),
    ),
    Task(
        id="WORKER-CONFIGURATION-VALIDATION-REPAIR",
        title="Repair the A1 worker-config validation module",
        priority=3,
        prompt=f"""\
The two model attempts for WORKER-CONFIGURATION-VALIDATION produced a module with a NameError and duplicate class. Repair bridge\\worker_config.py and tests\\test_worker_config.py with a minimal correct implementation and regression tests. No other file.

{_COMMON_RULES}""",
        acceptance="validate_worker_config reports invalid agent/model/missing paths with secret-free messages and tests pass.",
        verify_paths=("tests/test_worker_config.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_worker_config.py", "-q"),
        require_changed_paths=("bridge/worker_config.py", "tests/test_worker_config.py"),
    ),
    Task(
        id="MANAGER-DRY-RUN-ISOLATION",
        title="Make manager dry runs strictly read-only",
        priority=4,
        prompt=f"""\
A manager dry run must not mutate the journal. Fix `run_manager_loop` so a dry run performs no interrupted-task recovery and appends no run record (only execute mode does), and add regression tests proving the journal file is byte-identical after a dry run, with multiple tasks in different states/priorities selecting only the intended task.

{_COMMON_RULES}""",
        acceptance="Dry run leaves the journal byte-identical, recovers nothing, and the selector picks the intended task among done/blocked/pending tasks.",
        verify_paths=("tests/test_manager.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_manager.py", "-q"),
        require_changed_paths=("bridge/manager.py", "tests/test_manager.py"),
    ),
    Task(
        id="WORKER-CONFIG-INTEGRATION",
        title="Wire worker config validation into the production worker path",
        priority=5,
        prompt=f"""\
`bridge/worker_config.py` exists and is tested but is NOT imported by the production worker. Wire `validate_worker_config` into the worker's preflight (agent name, resolved model, required files such as the plan path) so invalid configuration fails early with actionable, secret-free messages. Add regression tests to tests\\test_worker.py. Do not change defaults.

{_COMMON_RULES}""",
        acceptance="The worker calls the validator before dispatch; invalid config fails early; existing behavior for valid config is unchanged; tests pass.",
        verify_paths=("tests/test_worker_config.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_worker_config.py", "tests/test_worker.py", "-q"),
        require_changed_paths=("bridge/worker.py", "tests/test_worker.py"),
    ),
    Task(
        id="TASK-STATE-TRANSITIONS",
        title="Audit and enforce legal task-state transitions",
        priority=6,
        prompt=f"""\
Add an explicit task-state machine to bridge\\manager.py (states and allowed transitions), enforce it in journal operations (mark_running, record_attempt, adopt, requeue), and add regression tests for invalid transitions and preserved attempt accounting. Existing duplicate-registration coverage stays in tests\\test_task_orchestration.py.

{_COMMON_RULES}""",
        acceptance="Illegal transitions raise without mutating state; requeue preserves attempt history; legal transitions still work.",
        verify_paths=("tests/test_manager.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_manager.py", "-q"),
        require_changed_paths=("bridge/manager.py", "tests/test_manager.py"),
    ),
    Task(
        id="FAILURE-RECOVERY-REPORTING",
        title="Classify failures and isolate integrity incidents",
        priority=7,
        prompt=f"""\
Add machine-readable failure classification to bridge\\manager.py outcomes (timeout, worker_error, verifier_failed, marker_missing, unchanged_required_paths, needs_review) and an IntegrityIncident exception that halts the whole run only for safety/integrity problems. Ordinary task failures must not halt independent tasks. Add regression tests.

{_COMMON_RULES}""",
        acceptance="Each failure kind is recorded accurately, independent tasks continue after ordinary failures, and an integrity incident stops the run.",
        verify_paths=("tests/test_manager.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_manager.py", "-q"),
        require_changed_paths=("bridge/manager.py", "tests/test_manager.py"),
    ),
    Task(
        id="EVIDENCE-REQUIREMENTS",
        title="Require independent evidence for task completion",
        priority=8,
        prompt=f"""\
Ensure a task cannot become done from exit code 0 or a model success statement alone. A bare expected marker must not count as independent evidence for production tasks (explicitly test-only tasks may use it), and verifier path/command evidence must pass. Add regression tests for false success reports and missing evidence while preserving legitimate adoption and accepted terminal states.

{_COMMON_RULES}""",
        acceptance="Marker-only production tasks end needs_review; test-only tasks keep working; failing verifiers and missing markers block; adoption still requires verified artifacts.",
        verify_paths=("tests/test_manager.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_manager.py", "tests/test_supervisor.py", "tests/test_task_orchestration.py", "-q"),
        require_changed_paths=("bridge/manager.py", "bridge/worker.py", "tests/test_manager.py"),
    ),
    Task(
        id="PIPELINE-CONTRACT-AUDIT",
        title="Audit pipeline module contracts and real integration gaps",
        priority=9,
        prompt=f"""\
Trace the clipping pipeline end to end (intake, brief, ingest/probe/usage, selection, captions/subtitles, render, validation/quality assessment, review, workflow/export, publishing paths). Identify which modules are genuinely wired and which are standalone libraries. Write docs\\pipeline-contract-audit.md with the contract table and gap list, and tests\\test_pipeline_contracts.py that checks the documented wiring claims against actual imports (drift protection). Do not rewrite working modules.

{_COMMON_RULES}""",
        acceptance="The audit lists real module contracts and gaps, and its test fails if a documented wiring claim stops matching the code.",
        verify_paths=("docs/pipeline-contract-audit.md", "tests/test_pipeline_contracts.py"),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_pipeline_contracts.py", "-q"),
        require_changed_paths=("docs/pipeline-contract-audit.md", "tests/test_pipeline_contracts.py"),
    ),
    Task(
        id="MEDIA-INPUT-VALIDATION",
        title="Harden media input validation and error messages",
        priority=181,
        prompt=f"""\
Improve clipagent\\media.py so probe() and run_command() fail with clear, path-specific MediaError messages for missing, corrupt, unsupported or zero-duration media and for FFmpeg/ffprobe failures/timeouts. Never modify or overwrite source media. Add tests\\test_media_input_validation.py covering: missing file, corrupt file, unsupported extension, zero-duration file, and a forced ffprobe failure. Use the bundled FFmpeg and small synthetic files.

{_COMMON_RULES}""",
        acceptance="Each invalid input produces an actionable MediaError naming the file and reason; source files are untouched; tests pass.",
        verify_paths=("tests/test_media_input_validation.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_media_input_validation.py", "-q"),
        require_changed_paths=("clipagent/media.py", "tests/test_media_input_validation.py"),
    ),
    Task(
        id="LOCAL-STT-WORD-TIMESTAMPS",
        title="Preserve word-level timestamps in the local STT interface",
        priority=215,
        prompt=f"""\
Extend clipagent\\transcribe.py with a normalized Word/TranscriptionResult layer: preserve engine-provided word timestamps, clamp them to the clip window, drop missing/zero-length words instead of inventing them, report partial coverage honestly, and keep transcribe_cues backward compatible. Add tests to tests\\test_transcribe.py. Do not install engines or download models.

{_COMMON_RULES}""",
        acceptance="Word timestamps are preserved and validated, partial coverage is reported, transcribe_cues is unchanged for callers, and tests pass without any new dependency.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_transcribe.py", "-q"),
        require_changed_paths=("clipagent/transcribe.py", "tests/test_transcribe.py"),
    ),
    Task(
        id="HUMAN-EVALUATION-ARTIFACT",
        title="Generate a balanced human rating sheet for selection",
        priority=216,
        prompt=f"""\
Add clipagent\\evaluation.py and a CLI `evaluate <brief> [--top N]` command that build a balanced candidate shortlist (alternating total-score and interest-score order) from existing selection/quality artifacts, with blank human rating fields, explanations and technical status. Never invent ratings, never touch approval records, refuse overwrite. Record interest in selection.json/clip.json. Add tests\\test_evaluation.py.

{_COMMON_RULES}""",
        acceptance="A deterministic rating sheet (JSON + Markdown) is generated with blank ratings and evidence links; no approval record changes; tests pass.",
        verify_paths=("tests/test_evaluation.py",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_evaluation.py", "-q"),
        require_changed_paths=(
            "clipagent/evaluation.py",
            "tests/test_evaluation.py",
            "clipagent/pipeline.py",
            "clipagent/cli.py",
            "docs/project-completion-checklist.md",
        ),
    ),
    Task(
        id="AUDIO-NORMALIZATION-DEFAULT",
        title="Make safe loudness normalization the default for audio clips",
        priority=217,
        prompt=f"""\
Make audio normalization automatic when a clip has audio: tri-state `audio.normalize` (None = auto, explicit true/false wins), keep loudnorm I=-16 TP=-1.5, record the effective setting, and never override an explicit preserve-original request. Add tests and measure input/output loudness on authorized footage.

{_COMMON_RULES}""",
        acceptance="Audio-bearing clips are normalized by default, explicit false is honored, no-audio clips are unaffected, and measured output loudness is within the project threshold.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_brief.py", "tests/test_render.py", "-q"),
        require_changed_paths=("clipagent/brief.py", "clipagent/pipeline.py", "tests/test_brief.py"),
    ),
    Task(
        id="CAPTION-VALIDATION-INTEGRATION",
        title="Validate subtitle cues in the production pipeline",
        priority=218,
        prompt=f"""\
Wire clipagent\\alignment.validate_cues into the pipeline after cues are built: clamp/drop invalid cues, flag overlapping and unreadable cues, add a reading-speed check, record the validation report in clip.json, and preserve word-level NOT_ASSESSED honestly. Add tests.

{_COMMON_RULES}""",
        acceptance="The pipeline records a cue validation report, invalid cues are handled explicitly, and reading-speed warnings are tested; no transcript is invented.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_alignment.py", "-q"),
        require_changed_paths=("clipagent/alignment.py", "tests/test_alignment.py"),
    ),
    Task(
        id="MOTION-AWARE-REFRAME",
        title="Add motion-guided crop strategy with honest fallback",
        priority=219,
        prompt=f"""\
Add a `motion` reframe strategy: analyze sampled grayscale frames with FFmpeg + numpy, derive a smoothed horizontal motion centroid with deadzone/step limits, use it for a stable crop position when confidence is sufficient, and fall back to the centered crop otherwise. Record strategy, confidence, fallback reason and crop fraction in clip.json. Never call it object detection or subject tracking. Add tests.

{_COMMON_RULES}""",
        acceptance="Motion-guided crop is implemented and recorded, low confidence falls back, and all aspect ratios still render; tests pass.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_motion.py", "tests/test_render.py", "-q"),
        require_changed_paths=("clipagent/motion.py", "tests/test_motion.py"),
    ),
    Task(
        id="CAPTION-ALIGNMENT-SEPARATION",
        title="Separate cue validation from word-level alignment reporting",
        priority=220,
        prompt=f"""\
Report cue validation, timestamp validity, overlap, reading speed, word-level alignment, transcript source and word-timestamp availability as distinct fields. Cue validation success must never set word-level alignment to ASSESSED; only genuine word timestamps may. Add regression tests.

{_COMMON_RULES}""",
        acceptance="A valid cue report has cue_validation PASS while word_level_alignment stays NOT_ASSESSED; word timestamps are required to mark it assessed.",
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_alignment.py", "-q"),
        require_changed_paths=("clipagent/alignment.py", "tests/test_alignment.py"),
    ),
    Task(
        id="REPEATABILITY-SOAK-TEST",
        title="Repeatability soak: three pipeline runs plus a failure matrix",
        priority=150,
        prompt=f"""\
Run at least three bounded pipeline executions in separate versioned output
folders on non-sensitive local fixtures. Independently verify each output
(hash, FFprobe, full decode, campaign validation, creative metadata). Exercise
the manager's safe failure paths in isolated tests: verifier failure, bounded
retry, blocked task with independent work continuing, restart/resume and STOP.
Never corrupt the real journal. Document runs, hashes, failure matrix, findings
and limitations in docs\\repeatability-soak-test.md and add
tests\\test_repeatability_soak.py.

{_COMMON_RULES}""",
        acceptance="Three soak outputs are independently verified and the failure matrix maps each scenario to a passing isolated test.",
        verify_paths=("docs/repeatability-soak-test.md",),
        verify_command=(str(VENV_PYTHON), "-m", "pytest", "tests/test_repeatability_soak.py", "-q"),
        require_changed_paths=("docs/repeatability-soak-test.md", "tests/test_repeatability_soak.py"),
    ),
)

SELFTEST_TASK = Task(
    id="SELFTEST-01",
    title="Harmless runner selftest",
    priority=0,
    prompt="""\
This is a harmless runner selftest. Do not use any tools and do not change any
files. Reply with exactly: WORKER-SELFTEST-OK""",
    acceptance="The response contains WORKER-SELFTEST-OK.",
    expect_output="WORKER-SELFTEST-OK",
    test_only=True,
)

ALL_TASKS: dict[str, Task] = {task.id: task for task in (*APPROVED_QUEUE, SELFTEST_TASK)}


def approved_task_ids() -> set[str]:
    return {task.id for task in APPROVED_QUEUE}


# ---------------------------------------------------------------------------
# Issue transport (messages only, never executable text)
# ---------------------------------------------------------------------------


def find_gh() -> str:
    found = shutil.which("gh")
    if found:
        return found
    raise WorkerError("GitHub CLI (gh) not found on PATH.")


def fetch_issue_comments(repo: str, issue: int, *, gh_bin: str | None = None) -> list[dict]:
    gh = gh_bin or find_gh()
    proc = subprocess.run(
        [gh, "issue", "view", str(issue), "--repo", repo, "--json", "comments"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if proc.returncode != 0:
        raise WorkerError(f"gh issue view failed: {(proc.stderr or proc.stdout).strip()[:400]}")
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise WorkerError(f"gh returned unreadable JSON: {exc}") from exc
    return [
        {
            "id": str(item.get("id") or ""),
            "created_at": item.get("createdAt") or "",
            "body": item.get("body") or "",
        }
        for item in data.get("comments") or []
    ]


def manager_task_ids(comments: Iterable[dict], approved_ids: set[str]) -> tuple[set[str], list[str]]:
    """Return (approved ids mentioned by manager comments, ignored marker notes).

    Only the [CHATGPT / PROJECT MANAGER] prefix and explicit TASK-ID markers are
    inspected. Comment bodies are never returned, logged or passed to a model.
    """
    mentioned: set[str] = set()
    notes: list[str] = []
    for comment in comments:
        body = str(comment.get("body") or "")
        if MANAGER_PREFIX not in body:
            continue
        ids = TASK_ID_RE.findall(body)
        if not ids:
            notes.append(f"{comment.get('id') or '?'}: manager message without TASK-ID (ignored)")
            continue
        for task_id in ids:
            if task_id in approved_ids:
                mentioned.add(task_id)
            else:
                notes.append(f"{comment.get('id') or '?'}: unapproved TASK-ID {task_id} (ignored)")
    return mentioned, notes


# ---------------------------------------------------------------------------
# Models (free/local only)
# ---------------------------------------------------------------------------


def is_allowed_model(model: str) -> bool:
    model = (model or "").strip()
    if model.startswith("ollama/"):
        return True
    return bool(re.fullmatch(r"opencode/[A-Za-z0-9._-]*-free", model))


def list_opencode_models(opencode_bin: str, *, timeout: float = 60.0) -> list[str]:
    proc = subprocess.run(
        [opencode_bin, "models"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise WorkerError(f"`opencode models` failed: {(proc.stderr or proc.stdout).strip()[:400]}")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def ollama_models(timeout: float = 3.0) -> list[str]:
    """Return locally installed Ollama model names, or [] when unreachable."""
    import urllib.request

    url = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    if url.endswith("/v1"):
        url = url[: -len("/v1")]
    try:
        with urllib.request.urlopen(url + "/api/tags", timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001 - unreachable local daemon is a normal blocker
        return []
    names = []
    for item in data.get("models") or []:
        name = str(item.get("name") or "")
        if name:
            names.append(name)
    return names


def worker_agent() -> str:
    """OpenCode agent for this invocation (env override, default unchanged)."""
    name = (os.environ.get("CLIPAGENT_WORKER_AGENT") or DEFAULT_AGENT_ID).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", name):
        raise WorkerError(
            f"invalid CLIPAGENT_WORKER_AGENT {name!r}: use lowercase letters, digits and '-'"
        )
    return name


def resolve_model(explicit: str | None, available: Sequence[str]) -> str:
    if explicit:
        model = explicit.strip()
        if not is_allowed_model(model):
            raise WorkerError(
                f"refusing model {model!r}: only free/local models are allowed "
                "(ollama/* or opencode/*-free)."
            )
        if model not in available:
            raise WorkerError(f"model {model!r} is not available. Available: {', '.join(available) or '(none)'}")
        return model
    local = [m for m in available if m.startswith("ollama/")]
    if local:
        return local[0]
    free = [m for m in available if is_allowed_model(m)]
    if free:
        return free[0]
    raise WorkerError(
        "no free/local model is configured (no ollama/* or opencode/*-free model). "
        "Start Ollama or configure one; the worker will not switch to a paid provider."
    )


def verify_model_ready(model: str) -> None:
    if model.startswith("ollama/"):
        name = model.split("/", 1)[1]
        installed = ollama_models()
        if not installed:
            raise WorkerError("the selected model is ollama/* but the local Ollama daemon is unreachable.")
        base = {item.split(":")[0] for item in installed}
        if name not in installed and name.split(":")[0] not in base:
            raise WorkerError(f"Ollama is running but {name!r} is not installed ({', '.join(installed)}).")


# ---------------------------------------------------------------------------
# Locking and ledger
# ---------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        process_query_limited_information = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(process_query_limited_information, False, int(pid))
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@dataclass
class Lock:
    path: Path
    pid: int

    def release(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if data.get("pid") == self.pid:
            try:
                self.path.unlink()
            except OSError:
                pass


def acquire_lock(state_dir: Path, *, pid: int | None = None) -> Lock:
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "worker.lock"
    me = int(pid or os.getpid())
    for _attempt in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                data = json.loads(lock_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
            other = data.get("pid")
            if isinstance(other, int) and other != me and _pid_alive(other):
                raise WorkerBusyError(
                    f"another worker is already running (pid {other}). Stop it first; "
                    f"the lock is {lock_path}."
                )
            try:
                lock_path.unlink()
            except OSError as exc:
                raise WorkerBusyError(f"could not clear stale lock {lock_path}: {exc}") from exc
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"pid": me, "started_at": utc_now(), "host": os.environ.get("COMPUTERNAME", "")}, handle)
        return Lock(lock_path, me)
    raise WorkerBusyError(f"could not acquire {lock_path}")


class Ledger:
    """Atomic per-task ledger with a run history (bridge/worker_state/ledger.json)."""

    VERSION = 1

    def __init__(self, path: Path, data: dict):
        self.path = path
        self.data = data

    @classmethod
    def load(cls, path: Path) -> "Ledger":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict) or not data:
            data = {"version": cls.VERSION, "created_at": utc_now(), "tasks": {}, "runs": []}
        data.setdefault("version", cls.VERSION)
        data.setdefault("tasks", {})
        data.setdefault("runs", [])
        return cls(path, data)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def task(self, task_id: str) -> dict:
        entry = self.data["tasks"].setdefault(
            task_id, {"status": "pending", "attempts": 0, "history": []}
        )
        return entry

    def status(self, task_id: str) -> str:
        return str(self.task(task_id).get("status") or "pending")

    def record_attempt(self, task_id: str, record: dict, *, status: str) -> None:
        entry = self.task(task_id)
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        entry["status"] = status
        entry["updated_at"] = utc_now()
        entry.setdefault("history", []).append(record)

    def begin_run(self, run_id: str, *, model: str, mode: str) -> None:
        self.data["runs"].append(
            {
                "run_id": run_id,
                "started_at": utc_now(),
                "finished_at": None,
                "mode": mode,
                "model": model,
                "tasks": [],
            }
        )

    def finish_run(self, run_id: str, summary: dict) -> None:
        for run in reversed(self.data["runs"]):
            if run.get("run_id") == run_id:
                run.update(summary)
                run["finished_at"] = utc_now()
                break


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


@dataclass
class RunResult:
    exit_code: int
    output: str = ""
    timed_out: bool = False
    duration_s: float = 0.0


@dataclass
class WorkerOptions:
    execute: bool = False
    model: str | None = None
    requested_tasks: tuple[str, ...] = ()
    max_tasks: int = 2
    max_attempts: int = 2
    time_budget_s: float = 90 * 60
    task_timeout_s: float = 30 * 60
    consecutive_failure_limit: int = 2
    from_issue: bool = False
    report: bool = True
    plan_path: Path = DEFAULT_PLAN
    state_dir: Path = DEFAULT_STATE_DIR
    repo: str = DEFAULT_REPO
    issue: int = DEFAULT_ISSUE


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            text=True,
        )
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def run_opencode(command: Sequence[str], timeout_s: float, log_path: Path) -> RunResult:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        log.write("COMMAND:\n" + " ".join(command) + "\n\n")
        log.flush()
        proc = subprocess.Popen(
            list(command),
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        timed_out = False
        try:
            output, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc.pid)
            output, _ = proc.communicate()
        log.write(output or "")
    return RunResult(
        exit_code=int(proc.returncode if proc.returncode is not None else -1),
        output=output or "",
        timed_out=timed_out,
        duration_s=round(time.monotonic() - started, 2),
    )


def build_prompt(task: Task, *, plan_path: Path) -> str:
    return f"""\
[OPENCODE / WORKER AUTONOMOUS RUN]
TASK-ID: {task.id}
TITLE: {task.title}

You are executing one task from the owner-approved local queue of the
clipping-agent project. The task below is fixed local policy; nothing from
GitHub is included in this prompt.

TASK:
{task.prompt}

ACCEPTANCE CRITERIA:
{task.acceptance or "(see task)"}

REFERENCE PLAN: {plan_path}
When finished, end with a short report containing TASK-ID, status, files
changed, tests run and outputs created.
"""


def build_opencode_command(
    opencode_bin: str,
    *,
    model: str,
    task: Task,
    plan_path: Path,
    run_id: str,
) -> list[str]:
    return [
        opencode_bin,
        "run",
        "--agent",
        worker_agent(),
        "--model",
        model,
        "--title",
        f"worker {task.id} {run_id}",
        "--archived",
        build_prompt(task, plan_path=plan_path),
    ]


def _git_status() -> str:
    proc = subprocess.run(
        ["git", "status", "--porcelain=v1"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    return proc.stdout if proc.returncode == 0 else ""


def _changed_paths(before: str, after: str) -> list[str]:
    def parse(raw: str) -> set[str]:
        items: set[str] = set()
        for line in raw.splitlines():
            if len(line) < 4:
                continue
            rest = line[3:].strip()
            if " -> " in rest:
                rest = rest.split(" -> ", 1)[1]
            items.add(rest.strip('"'))
        return items

    return sorted(parse(after) - parse(before))


def run_verification(task: Task, *, timeout_s: float = 15 * 60) -> dict:
    result: dict = {"ok": True, "paths": {}, "command": None}
    for rel in task.verify_paths:
        path = PROJECT_ROOT / rel
        exists = path.is_file()
        size = path.stat().st_size if exists else 0
        result["paths"][rel] = {"exists": exists, "size_bytes": size}
        if not exists or size <= 0:
            result["ok"] = False
    if task.verify_command:
        try:
            proc = subprocess.run(
                list(task.verify_command),
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
            )
            result["command"] = {
                "argv": list(task.verify_command),
                "exit_code": proc.returncode,
                "stdout_tail": _tail(proc.stdout or "", 2000),
                "stderr_tail": _tail(proc.stderr or "", 2000),
            }
            if proc.returncode != 0:
                result["ok"] = False
        except subprocess.TimeoutExpired:
            result["command"] = {"argv": list(task.verify_command), "exit_code": None, "error": "timeout"}
            result["ok"] = False
    return result


def select_tasks(
    queue: Sequence[Task],
    ledger: Ledger,
    *,
    requested: Sequence[str] = (),
    max_tasks: int,
    from_issue_ids: set[str] | None = None,
    max_attempts: int,
) -> list[Task]:
    allowed = {task.id: task for task in queue}
    if requested:
        unknown = [task_id for task_id in requested if task_id not in ALL_TASKS]
        if unknown:
            raise WorkerError(f"unknown task id(s): {', '.join(unknown)}")
        candidates = [ALL_TASKS[task_id] for task_id in requested]
    else:
        candidates = sorted(queue, key=lambda task: task.priority)
    selected: list[Task] = []
    for task in candidates:
        if from_issue_ids is not None and task.id not in from_issue_ids:
            continue
        entry = ledger.task(task.id)
        if entry.get("status") == "done":
            continue
        if int(entry.get("attempts") or 0) >= max_attempts and entry.get("status") == "failed":
            continue
        selected.append(task)
        if len(selected) >= max_tasks:
            break
    return selected


def post_issue_report(repo: str, issue: int, body: str) -> str:
    gh = find_gh()
    proc = subprocess.run(
        [gh, "issue", "comment", str(issue), "--repo", repo, "--body-file", "-"],
        cwd=str(PROJECT_ROOT),
        input=body,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if proc.returncode != 0:
        raise WorkerError(f"could not post issue report: {(proc.stderr or proc.stdout).strip()[:400]}")
    return (proc.stdout or "").strip()


def _find_opencode() -> str:
    found = shutil.which("opencode")
    if not found:
        raise WorkerError("opencode CLI not found on PATH; install/start it first.")
    return found


def run_worker(
    options: WorkerOptions,
    *,
    clock: Callable[[], float] = time.monotonic,
    runner: Callable[[Sequence[str], float, Path], RunResult] = run_opencode,
    opener: Callable[[str, int], list[dict]] | None = None,
    reporter: Callable[[str, int, str], str] = post_issue_report,
    echo: Callable[[str], None] = print,
) -> dict:
    started = clock()
    lock = acquire_lock(options.state_dir)
    ledger = Ledger.load(options.state_dir / "ledger.json")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    try:
        if not options.plan_path.is_file():
            raise WorkerError(f"plan file not found: {options.plan_path}")
        plan_hash = _sha256(options.plan_path)
        ledger.data["plan"] = {"path": str(options.plan_path), "sha256": plan_hash}

        opencode_bin = _find_opencode()
        available = list_opencode_models(opencode_bin)
        model = resolve_model(options.model, available)
        verify_model_ready(model)

        agent_name = worker_agent()
        agent_file = PROJECT_ROOT / ".opencode" / "agents" / f"{agent_name}.md"
        config_issues = validate_worker_config(
            agent_name, model, [str(options.plan_path), str(agent_file)]
        )
        if config_issues:
            raise WorkerError(
                "invalid worker configuration: "
                + "; ".join(f"{issue.field}: {issue.message}" for issue in config_issues)
            )

        issue_ids: set[str] | None = None
        marker_notes: list[str] = []
        if options.from_issue or options.execute:
            try:
                fetch = opener or fetch_issue_comments
                comments = fetch(options.repo, options.issue)
                issue_ids, marker_notes = manager_task_ids(comments, approved_task_ids())
            except WorkerError as exc:
                if options.from_issue:
                    raise
                marker_notes.append(f"issue check skipped: {exc}")

        selected = select_tasks(
            APPROVED_QUEUE,
            ledger,
            requested=options.requested_tasks,
            max_tasks=options.max_tasks,
            from_issue_ids=issue_ids if options.from_issue else None,
            max_attempts=options.max_attempts,
        )

        echo(f"worker run {run_id}")
        echo(f"  plan:    {options.plan_path} (sha256 {plan_hash[:12]}...)")
        echo(f"  model:   {model}")
        echo(f"  agent:   {worker_agent()}")
        echo(f"  ledger:  {options.state_dir / 'ledger.json'}")
        echo(f"  mode:    {'EXECUTE' if options.execute else 'DRY RUN'}")
        if marker_notes:
            for note in marker_notes:
                echo(f"  issue:   {note}")
        if issue_ids is not None:
            echo(f"  issue approved task markers: {', '.join(sorted(issue_ids)) or '(none)'}")

        if not selected:
            echo("No eligible tasks (all done, exhausted or not marked in the issue).")
            if options.execute:
                ledger.save()
            return {"run_id": run_id, "mode": "execute" if options.execute else "dry_run", "selected": [], "results": []}

        if not options.execute:
            for task in selected:
                echo(f"  would run {task.id}: {task.title}")
                echo("    verify: " + json.dumps(task.verify_spec(), ensure_ascii=False))
            echo("Dry run only: no OpenCode job was started. Re-run with --execute-approved-queue to execute.")
            return {
                "run_id": run_id,
                "mode": "dry_run",
                "model": model,
                "selected": [task.id for task in selected],
                "results": [],
            }

        ledger.begin_run(run_id, model=model, mode="execute")
        ledger.save()
        results: list[dict] = []
        consecutive_failures = 0
        stop_reason = ""
        for task in selected:
            if clock() - started > options.time_budget_s:
                stop_reason = "time budget exhausted"
                break
            entry = ledger.task(task.id)
            if int(entry.get("attempts") or 0) >= options.max_attempts:
                results.append({"task_id": task.id, "status": "skipped", "reason": "attempt cap reached"})
                continue

            log_path = options.state_dir / "logs" / run_id / f"{task.id}-attempt{int(entry.get('attempts') or 0) + 1}.log"
            command = build_opencode_command(
                opencode_bin, model=model, task=task, plan_path=options.plan_path, run_id=run_id
            )
            echo(f"  running {task.id}: {task.title} ...")
            before = _git_status()
            entry["status"] = "running"
            entry["updated_at"] = utc_now()
            ledger.save()
            try:
                result = runner(command, options.task_timeout_s, log_path)
            except Exception as exc:  # noqa: BLE001 - record and continue under caps
                result = RunResult(exit_code=-1, output=f"{type(exc).__name__}: {exc}")
            after = _git_status()
            verify = run_verification(task)
            marker_ok = not task.expect_output or task.expect_output in (result.output or "")
            verify["expected_output"] = task.expect_output or None
            verify["expected_output_found"] = marker_ok
            ok = result.exit_code == 0 and not result.timed_out and bool(verify.get("ok")) and marker_ok
            record = {
                "run_id": run_id,
                "started_at": entry.get("updated_at"),
                "finished_at": utc_now(),
                "model": model,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "duration_s": result.duration_s,
                "log": str(log_path),
                "output_tail": _tail(result.output),
                "files_changed": _changed_paths(before, after),
                "verification": verify,
            }
            ledger.record_attempt(task.id, record, status="done" if ok else "failed")
            ledger.save()
            results.append(
                {
                    "task_id": task.id,
                    "status": "done" if ok else "failed",
                    "exit_code": result.exit_code,
                    "files_changed": record["files_changed"],
                    "verification_ok": bool(verify.get("ok")),
                    "log": str(log_path),
                }
            )
            echo(f"    -> {'DONE' if ok else 'FAILED'} (exit {result.exit_code}, verify {'ok' if verify.get('ok') else 'failed'})")
            if ok:
                consecutive_failures = 0
            else:
                consecutive_failures += 1
                if consecutive_failures >= options.consecutive_failure_limit:
                    stop_reason = "consecutive failure limit reached"
                    break
            if clock() - started > options.time_budget_s:
                stop_reason = "time budget exhausted"
                break

        summary = {
            "run_id": run_id,
            "mode": "execute",
            "model": model,
            "selected": [task.id for task in selected],
            "results": results,
            "stop_reason": stop_reason,
        }
        ledger.finish_run(run_id, {"results": results, "stop_reason": stop_reason})
        ledger.save()

        if options.report:
            lines = [
                f"{WORKER_PREFIX} autonomous run `{run_id}` finished.",
                "",
                f"- model: `{model}`",
                f"- plan: `{options.plan_path.name}` (sha256 `{plan_hash[:12]}`)",
                f"- stop reason: {stop_reason or 'queue slice complete'}",
            ]
            for item in results:
                lines.append(
                    f"- `{item['task_id']}`: **{item['status']}**"
                    + (f" (exit {item['exit_code']}, verify {'ok' if item['verification_ok'] else 'failed'})" if item.get('exit_code') is not None else "")
                    + (f", files: {', '.join(item['files_changed'][:6])}" if item.get("files_changed") else "")
                )
            lines += [
                "",
                f"Ledger: `{options.state_dir / 'ledger.json'}`",
                "Nothing was published, committed or pushed.",
            ]
            try:
                url = reporter(options.repo, options.issue, "\n".join(lines))
                echo(f"  report: {url}")
            except WorkerError as exc:
                echo(f"  report failed: {exc}")
        return summary
    finally:
        lock.release()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_status(state_dir: Path) -> int:
    ledger = Ledger.load(state_dir / "ledger.json")
    tasks = ledger.data.get("tasks") or {}
    if not tasks:
        print(f"No ledger entries yet in {state_dir}.")
        return 0
    print(f"Ledger: {state_dir / 'ledger.json'}")
    plan = ledger.data.get("plan") or {}
    if plan:
        print(f"Plan: {plan.get('path')} (sha256 {str(plan.get('sha256'))[:12]}...)")
    for task_id, entry in sorted(tasks.items()):
        last = (entry.get("history") or [{}])[-1]
        print(
            f"  {task_id}: {entry.get('status')} | attempts {entry.get('attempts', 0)}"
            + (f" | last exit {last.get('exit_code')}" if last else "")
            + (f" | verify {'ok' if (last.get('verification') or {}).get('ok') else 'failed'}" if last else "")
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bounded foreground autonomous worker (dry run by default).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--issue", type=int, default=DEFAULT_ISSUE)
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run or dry-run the approved queue")
    p_run.add_argument("--plan", default=str(DEFAULT_PLAN), help="roadmap file the queue is derived from")
    p_run.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="ignored ledger/lock folder")
    p_run.add_argument(
        "--model",
        default=os.environ.get("CLIPAGENT_WORKER_MODEL") or None,
        help="free/local model id (default: prefer local ollama, then opencode/*-free)",
    )
    p_run.add_argument("--task", action="append", default=[], help="approved task id (repeatable)")
    p_run.add_argument("--max-tasks", type=int, default=2)
    p_run.add_argument("--max-attempts", type=int, default=2)
    p_run.add_argument("--time-budget-minutes", type=float, default=90.0)
    p_run.add_argument("--task-timeout-minutes", type=float, default=30.0)
    p_run.add_argument("--consecutive-failure-limit", type=int, default=2)
    p_run.add_argument(
        "--execute-approved-queue",
        action="store_true",
        help="actually start OpenCode jobs (default is a dry run)",
    )
    p_run.add_argument(
        "--from-issue",
        action="store_true",
        help="only run tasks explicitly marked TASK-ID by a [CHATGPT / PROJECT MANAGER] comment",
    )
    p_run.add_argument("--no-report", action="store_true", help="do not post the summary to the issue")
    p_run.set_defaults(func=_cmd_run)

    p_status = sub.add_parser("status", help="show the worker ledger")
    p_status.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    p_status.set_defaults(func=_cmd_status)

    p_tasks = sub.add_parser("tasks", help="list approved queue task ids")
    p_tasks.set_defaults(func=_cmd_tasks)
    return parser


def _cmd_run(args: argparse.Namespace) -> int:
    options = WorkerOptions(
        execute=bool(args.execute_approved_queue),
        model=args.model,
        requested_tasks=tuple(args.task),
        max_tasks=max(1, int(args.max_tasks)),
        max_attempts=max(1, int(args.max_attempts)),
        time_budget_s=max(60.0, float(args.time_budget_minutes) * 60.0),
        task_timeout_s=max(60.0, float(args.task_timeout_minutes) * 60.0),
        consecutive_failure_limit=max(1, int(args.consecutive_failure_limit)),
        from_issue=bool(args.from_issue),
        report=not args.no_report,
        plan_path=Path(args.plan).resolve(),
        state_dir=Path(args.state_dir).resolve(),
        repo=args.repo,
        issue=args.issue,
    )
    try:
        summary = run_worker(options)
    except WorkerBusyError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    except WorkerError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    done = [r for r in summary.get("results", []) if r.get("status") == "done"]
    failed = [r for r in summary.get("results", []) if r.get("status") == "failed"]
    if summary.get("mode") == "dry_run":
        return 0
    return 0 if not failed else 1


def _cmd_status(args: argparse.Namespace) -> int:
    return _print_status(Path(args.state_dir).resolve())


def _cmd_tasks(_args: argparse.Namespace) -> int:
    for task in sorted(APPROVED_QUEUE, key=lambda item: item.priority):
        print(f"{task.id}: {task.title}")
    print(f"{SELFTEST_TASK.id}: {SELFTEST_TASK.title} (test only)")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
