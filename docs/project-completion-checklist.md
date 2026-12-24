# Project completion checklist

Canonical tracker for the local clipping product. Status is evidence-based, not
"a module exists". Last updated: 2026-12-23.

Legend: COMPLETE / PARTIAL / MISSING / BLOCKED (owner or external) / NOT_ASSESSED.

| Area | Status | Source | Verification evidence | Remaining limitation | Owner action |
| --- | --- | --- | --- | --- | --- |
| Brief parsing and intake | COMPLETE | `brief.py`, `intake.py` | unit tests + full suite | login-walled pages unreadable | none |
| Authorized footage and provenance | COMPLETE | `footage.py`, `media.py`, `usage.py` | ingest/usage tests | rights are declared, not verified legally | none |
| Media probe and technical quality | COMPLETE | `media.py`, `quality.py` | black/freeze/blur/audio tests | no perceptual content judgment | none |
| Scene detection, selection, interest ranking, redundancy | COMPLETE | `select.py` | `test_select`, `test_interest_ranking` (12), `test_selection_structure` (4), increment 11 real-footage before/after (legacy dense windows replaced by held-shot-boundary windows) | no human labels; frame statistics only; no visual-semantic event understanding | none |
| Clip extraction and rendering | COMPLETE | `render.py`, `pipeline.py` | render tests, acceptance run | - | none |
| Reframing | PARTIAL | `render.py`, `motion.py`, `framing_previews.py` | `test_render`, `test_motion` (5), 3-way controlled comparison (2026-12-23), integrated comparative previews on both real acceptance clips (increment 10) | crop / blur_pad / motion-guided static crop; no subject tracking; no editorial superiority claimed; previews are drafts only |
| Captions and subtitles | PARTIAL | `captions.py`, `subtitles.py`, `transcribe.py`, `alignment.py` | caption/subtitle tests, cue validation + reading-speed tests, phrase-duration enforcement (branding 1.43s -> 2.00s verified), real tiny-model run | no speech-containing authorized footage to validate transcript quality | none |
| Audio processing | COMPLETE | `render.py`, `brief.py`, `pipeline.py` | music/normalization tests, `test_music.py` (11); measured -22.08 -> -16.16 LUFS, true peak -1.45 dBFS | loudnorm can raise noise on very quiet sources; auto music is opt-in and needs a v1 `LICENSES.json` with explicitly permitted rights; no speech-aware ducking (no reliable speech intervals) | none |
| Technical + editorial quality gate | COMPLETE | `validate.py`, `quality_assessment.py` | quality tests, real sample REVISE, increment 11 hook-provenance gate tests (unsupported top hook => REJECT) | editorial judgments are heuristics, not ground truth | none |
| Safe automatic correction | PARTIAL | `manager.py`, workflow | retry/block tests | no automatic media re-render repair |
| Human review, approve, reject, restore | COMPLETE | `workflow.py`, `review.py`, `cli.py` | workflow/review tests | - | none |
| REVISE acknowledgement and REJECT gates | COMPLETE | `workflow.py`, `validate.py` | 6 focused safeguard tests | - | none |
| Platform-ready draft export | COMPLETE | `platforms.py`, `platform_export.py`, `cli.py` | 9 CLI tests + manifest checks + increment 11 media-hash freshness binding (tampered/stale/missing-hash/missing-media blocked) | platform rules are local approximations; no real-campaign approval | none |
| Human evaluation artifact | COMPLETE (capture + offline review + validated import) / real ratings pending | `evaluation.py`, `editorial_ratings.py`, `review_session.py`, `external_eval.py`, `review.py`, `cli.py` | `test_evaluation.py`, `test_ratings.py`, `test_editorial_ratings.py` (25), `test_review_workstation.py` (7), `test_browser_workstation.py` (real Chrome); increment 10 acceptance used explicitly labelled test-fixture ratings/reviews/reports | legacy selection-rating sheet and extended editorial rating collection are stored separately and never reinterpreted; no real owner ratings or independent AI evaluations exist yet, so no weight tuning and no approval/publishing effect | YES for real ratings/evaluations |
| Publishing | BLOCKED | `instagram.py`, `connectors/`, `publishing.py` | mock contract tests | real accounts/OAuth/app review needed | YES |
| Analytics and performance feedback | MISSING | `analytics.py` (schemas only) | schema tests | no authorized data source | YES |
| Local orchestration (manager/supervisor) | COMPLETE | `bridge/manager.py`, `supervisor.py` | manager/supervisor tests | hosted execution not deployed | YES for hosting |
| Task journal, retries, recovery | COMPLETE | `bridge/manager.py` | transition/recovery/STOP tests | - | none |
| CLI integration | COMPLETE | `cli.py` | CLI tests | - | none |
| Fresh isolated campaign acceptance | COMPLETE (run) / human review pending | `docs/acceptance-20261223-fresh-campaign.md`, `docs/milestone-20261223-branding-reframe.md` | latest increment 11 fresh copied run: 2 clips, 70 checks / 66 passed / 0 failed / 4 warnings; earlier 68-check and 66-check runs remain historical evidence | both clips are REVISE; none approved | YES for approval |
| Real-campaign platform-export smoke | BLOCKED | `spring-launch` legacy campaign + fresh acceptance | manifest verified earlier; fresh run has no approved clip | no current-gate clip is human-approved, so export remains blocked | YES for approval |
| Documentation and runbooks | PARTIAL | `README.md`, `docs/` | documentation drift tests | README is long; `origin/master` is synchronized after each accepted milestone | none |
| Visual-semantic understanding | NOT_ASSESSED | - | - | no approved local vision model |
| Speech alignment | NOT_ASSESSED | `alignment.py` | cue validation tests | no real transcript |

## Next actions (dependency order)

1. Obtain a short speech-containing clip the owner owns, validate tiny-model word timestamps, then wire transcript-grounded selection.
2. Decide the vertical-reframe strategy per content type (crop vs blur-pad vs future subject tracking).
3. Owner authorizes a real provider/OAuth path before any publishing work.
4. Owner approves a source-synchronization plan for the remote repository.

Nothing on this checklist counts as live social integration; real providers are `NOT_CONNECTED`.

## 2026-12-23 - hook evidence, pacing and fresh-topic acceptance

- Hooks now carry provenance (`source`, `evidence`, `verification`, `unsupported_claims`, `reason`). Caption or campaign-title evidence never proves a visual event; unsupported claims are downgraded. Visual-semantic understanding remains NOT_ASSESSED.
- Pacing: windows denser than 4 cuts/s receive a bounded penalty (over-fragmentation).
- Fresh-topic acceptance: one `Get-Random` draw over cooking/science/nature/travel/sports/history/technology chose **science**. The only authorized local footage is Roblox gameplay, which does not depict science. The campaign is **BLOCKED** for lack of a matching authorized source; the topic was not rerolled and no footage was downloaded.

## 2026-12-23 - external evaluation import + weighted completion

- Implemented `clipagent/external_eval.py` and `import-evaluation <brief> --file <report.json>`: third-party AI reports are schema-validated (evaluator, ISO date, known clip ID, matching SHA-256, numeric in-duration timestamps, severities, confidence, KEEP/REVISE/REJECT verdict), stored uniquely under `out/<campaign>/external-evaluations/`, shown as labelled opinions on the review page, and can never touch approval, quality, publishing or campaign state.
- Storyboard/contact-sheet wiring into the review page, the external evaluator package generator and the isolated acceptance-fresh-2 editorial evaluation folder are NOT completed yet.
- Weighted completion (evidence-based, conservative): intake/media 9/10; selection/extraction 9/15; hook/story accuracy 4/15; editing/framing/captions/audio 11/15; technical/editorial validation 8/10; human + independent AI evaluation 4/10; platform drafts/approval 7/10; actual publishing 1/10; real analytics/learning 1/5. Total = 54/100. The 75-80% target is NOT honestly reachable without completed hooks, printed storyboards, real human ratings, approved real-campaign drafts and provider connections.

## 2026-12-23 - evaluation integrity (increment 3, partial)

- Stored third-party evaluations are revalidated before display: structurally malformed reports are INVALID; a report whose SHA-256 no longer matches the current clip media is marked STALE with a reason and shown only in a clearly labelled historical section. Files are never deleted, and stale reports are never presented as current feedback.
- Regression tests cover a campaign rerun with changed clip bytes (stale), structural invalidity, and preservation of the stored report; importing/displaying reports still never changes campaign or approval state.
- NOT completed in this increment: frame/contact-sheet storyboards in the review page, the editorial evidence timeline, the evaluation-package generator, and the isolated acceptance-fresh-2 editorial folder.
- Weighted completion remains 54/100 - no category gained enough verified evidence to change it.

## 2026-12-23 - evaluation integrity completion (increment 4, partial)

- `load_external_evaluations` now always compares against the current clip mapping (an explicit empty mapping yields UNMATCHED), performs complete structural validation independently of media, validates finding timestamps against the current clip duration, and reports unparseable JSON under a separate `_unparseable` diagnostic instead of attaching it to a clip.
- Statuses are CURRENT, STALE, INVALID and UNMATCHED; historical files are never deleted and all reports remain labelled opinions. Regression tests cover empty/partial mappings, changed bytes, matching hash, malformed fields, invalid date/digest/findings/severity, missing suggested changes, invalid confidence/verdict, out-of-duration timestamps and corrupt JSON; campaign/approval state is untouched.
- NOT completed in this increment: frame/contact-sheet storyboards in review, the editorial evidence timeline, the `prepare-evaluation` package generator, extended editorial rating artifact, the isolated acceptance-fresh-2 evaluation package and review page.
- Weighted completion remains 54/100.

## 2026-12-23 - visual evidence (increment 5, partial)

- Invalid current-clip durations (missing, zero, negative, NaN, infinite) now make a stored evaluation INVALID with a clear reason; they can never be CURRENT. Regression tests added.
- New `clipagent storyboard <brief> [--clip ID]` command and `frames.clip_storyboard()`: real frames from the rendered clip (<=12), clip-relative and source-relative timestamps, frame SHA-256, contact sheet, per-clip non-overwriting evidence folders. The offline review page displays the contact sheet and timestamp table when the evidence exists; it states that frames are not semantic understanding.
- Real footage: generated storyboards for both `acceptance-fresh-2` clips in a NEW isolated folder (clip-01 source 0.0-4.5s, clip-02 9.7-14.2s; 10 frames each, contact sheets present). The original campaign and review page were not modified.
- NOT completed: editorial evidence timeline, `prepare-evaluation` package generator, two-evaluator comparison, extended editorial rating artifact, and a new acceptance review page.
- Weighted completion: 55/100 (human/AI evaluation category 5/10 for integrated storyboard evidence; no credit for external evaluation or human ratings, which do not exist).

## 2026-12-23 - editorial evaluation package + evaluator comparison (increment 6, partial)

- New `clipagent/editorial_package.py` and CLI `prepare-evaluation <brief> [--clip] [--out-root]`: unique non-overwriting packages containing real clip copies, storyboards, timelines, sanitized metadata, two independent evaluator prompts/templates, a blank human editorial rating template, README and prompt file. Disk space is checked first and media hashes are verified after copying.
- New `compare-evaluations` command: compares two imported opinions of the SAME clip hash (refuses different hashes, same evaluator identity and malformed reports), reporting agreements/disagreements/conflicts without averaging them into a score.
- Real footage: generated a package for both `acceptance-fresh-2` clips (manifest hashes matched copied media, 10 storyboard frames each, timelines present, 4 templates). The original campaign was not modified.
- NOT completed: review-workstation integration of the package/timeline/comparison, comparative framing previews, validated import of the extended human editorial rating artifact, and a new acceptance review page.
- Weighted completion: 56/100 (human/AI evaluation 6/10 for the verified package+comparison machinery; no credit for external evaluations or human ratings that do not exist). The 60% target was NOT reached.

## 2026-12-23 - package/comparison integrity hardening (increment 7, partial)

- `prepare-evaluation` now validates requested clip IDs against the real campaign inventory before any path use; traversal, absolute paths, separators, empty and unknown IDs are rejected.
- `compare-evaluations` verifies both reports against the CURRENT media hash and duration (missing, zero, negative, non-finite or non-numeric durations are rejected), validates timestamps, and refuses stale/historical reports. Lexical overlap is now explicitly advisory (`ADVISORY_OVERLAP`/`ADVISORY_DIVERGENCE`) with the underlying statements shown; it is never presented as semantic agreement.
- Tests: 19 in tests\test_editorial_package.py (traversal, stale hash, invalid durations, out-of-range timestamps, advisory labelling, state preservation).
- NOT completed: integrated offline review workstation for the acceptance clips, comparative framing previews in a new workspace, and validated human editorial rating import/submission.
- Weighted completion remains 56/100; the 60% target is not reached (no new category evidence awarded).

## 2026-12-23 - mandatory current-media validation for comparisons (increment 8, partial)

- `compare_evaluations` now REFUSES to run without the current clip inventory; invalid campaign metadata (missing/blank hash, invalid duration) raises a clear ValueError instead of a traceback.
- Timestamp boundaries tested (exactly at duration accepted; 5.0001, negative, boolean, NaN and infinite rejected), with stale, malformed and duplicate-evaluator handling preserved.
- 22 tests in tests\test_editorial_package.py.
- NOT delivered: the integrated offline review workstation for the acceptance clips, comparative framing previews and validated human-rating import.
- Weighted completion remains 56/100; no category increase is claimed.

## 2026-12-23 - offline review workstation with persisted review sessions (increment 9)

- New `clipagent/review_session.py` and `record-review <brief> --file <session.json>`: schema-versioned human decisions (KEEP/REJECT/NEEDS_REVISION), notes, reviewer, current-media hash validation, unique append-only storage under `out/<campaign>/review-sessions/`. It never touches approval, rating, evaluator or publishing state.
- `review.html` now includes a per-clip decision/notes form and a JSON download for the review session, alongside the existing player, captions, validation details, external evaluations, storyboard and selection-rating controls.
- Real acceptance on a COPIED acceptance-fresh-2 workspace: both clip players present, both review forms present, a session recorded and reloaded/validated, a stale-hash session rejected, and the ORIGINAL campaign's state.json, review.html and both clip hashes unchanged.
- Weighted completion: 57/100 (human/independent AI evaluation 7/10 for a demonstrated, persisted review workstation on real clips; no credit for external AI evaluations or owner ratings that do not exist).

## 2026-12-23 - comparative framing preview generation (increment 10, partial)

- New `clipagent/framing_previews.py` and CLI `framing-previews <brief> [--clip] [--out-root]`: renders crop, blur-pad and motion variants from each clip's real source window into a unique non-overwriting folder, records per-mode status/sha256/size/reframe metadata, marks stale originals and never replaces the reviewed clips.
- Tests: 4 in tests\test_framing_previews.py (manifest and hashes, 1080x1920 probe, original clip unchanged, unique runs, per-mode failure recorded, unsafe clip id rejected).
- NOT demonstrated on the real acceptance clips and NOT integrated into the review workstation in this increment; browser acceptance, extended editorial rating import and evaluator-workflow integration remain incomplete.
- Weighted completion remains 57/100: the rubric awards the framing point only after integration and demonstration on current acceptance media.

## 2026-12-23 - integrated offline editorial review workstation (increment 10)

- `clipagent/editorial_ratings.py` + `record-editorial-ratings <brief> --file <ratings.json>`: validates `editorial-rating-collection/v1` (8 editorial fields per clip rated 1-5, reviewer, date, optional timestamped observations/revision instructions; rejects untouched template/null fields, stale clip hashes and malformed files). Stored separately under `out/<campaign>/editorial-ratings/` with unique append-only names, labelled `HUMAN RATINGS ONLY`, never reinterpreted as the legacy selection-rating sheet, and never touching approval or publishing state.
- `clipagent/review.py`: the offline page integrates current-media re-probe and validation hash binding, a seekable measured timeline with package timeline validation, comparative framing preview cards (crop/blur_pad/motion; stale/tampered previews are not embedded), local evaluator package status/templates/links, imported report identities/statuses, pairwise comparison details (advisory lexical overlap, disagreements, human inspection), saved review sessions and saved extended editorial ratings. All untrusted content is escaped and the page loads no external resources.
- Evaluator workflow CLI: `prepare-evaluation`, `import-evaluation`, `compare-evaluations` refresh `review.html`; stale reports are refused at import/compare, duplicate evaluator identities are exposed and refused for comparison, and malformed JSON/fields fail with understandable errors and nonzero exit without storing artifacts.
- Browser acceptance used the local installed Chrome on the generated offline page (`file://`), not static HTML inference: both real clips loaded and decoded at 1080x1920/5s; play/pause advanced/held `currentTime` (~0.64s / ~0.66s); real mouse clicks on timeline seek buttons moved clip-01 to 0.65s and clip-02 to 0.40s; all 3 comparative previews per clip loaded as real 1080x1920/5s video and the crop preview played; the DOM form downloaded `review-session.json`; `record-review` stored it and reload showed it as CURRENT; stale/malformed review sessions were rejected with nonzero exit. Screenshots were saved as browser artifacts.
- Real acceptance on a COPIED `acceptance-fresh-2` workspace: revalidation bound both real clip SHA-256 hashes (`clip-01` `d15cd2e68fdb82c7...`, `clip-02` `428cd6443fed5760...`) with 70 checks / 68 passed / 0 failed / 2 warnings; the framing preview package was reused on a second run with original clip hashes unchanged; evaluator package media hashes matched and both timelines validated (25 and 42 measured entries); 4 explicitly labelled test-fixture evaluator reports (NOT real AI evaluations) were imported and 2 comparisons saved (clip-01 verdict conflict True; clip-02 conflict False with disagreement on 3 fields); 1 explicitly labelled test-fixture extended rating collection (NOT real owner ratings) was imported. On a secondary copy, stale/tampered previews, stale review session, stale rating and stale external report were all withheld from current evidence, and regenerated previews did not overwrite the stale package.
- Protected state: the original 59-file acceptance tree was unchanged; copied `state.json` and `selection.json` stayed unchanged from the post-`validate` baseline, the legacy rating sheet stayed unchanged, both clip hashes stayed unchanged, no approvals were set and no publishing was attempted.
- Tests: full suite **744 passed**; focused additions include `test_editorial_ratings.py` (25), `test_review_workstation.py` (7), `test_browser_workstation.py` (real Chrome), `test_framing_previews.py` (5) and evaluator CLI workflow coverage.
- Weighted completion: **60/100** (baseline 56; the previous increment's 57/100 claim is retracted back to the 56 baseline because the integrated acceptance conditions were not yet proven). Breakdown: intake/media 9/10; selection/extraction 9/15; hook/story accuracy 4/15; editing/framing/captions/audio 12/15 (+1 for comparative previews integrated and demonstrated on current acceptance media); technical/editorial validation 9/10 (+1 for integrated timeline/current-media validation on real clips); human + independent AI evaluation 8/10 (+2 for the integrated workstation, validated extended human-rating import and same-current-media evaluator workflow working together); platform drafts/approval 7/10; actual publishing 1/10; real analytics/learning 1/5. Total = 9+9+4+12+9+8+7+1+1 = 60/100.
- Limitations / unperformed owner actions: ratings, reviews and evaluator reports in acceptance are explicitly labelled automated test fixtures, NOT owner ratings or real independent AI evaluations. Real owner watching/ratings/approval, a real external evaluator run and live publishing remain owner actions. No GitHub CI is configured, so verification is local tests + local Chrome + GitHub synchronization only; browser proof used local Chrome via a stdlib CDP harness, not a cross-browser matrix.

## 2026-12-23 - shot/event-aware selection, grounded hooks and platform-draft freshness (increment 11)

- `clipagent/select.py` + `pipeline.py`: held-shot boundaries (cuts opening a shot held >= 0.35s), variable end candidates at held cuts/source end inside the duration rules, bounded micro-cut burst penalty, held-shot/clean-boundary bonuses, low-activity dead-tail penalty, accurate audio note (`audio present; no silence detected` when audio exists and no silence), and structured `structure` metadata (scene changes, held shots, micro cuts, cuts/s, start/end boundary, dead tail, tail/source median motion) persisted in `selection.json` and `clip.json`.
- `clipagent/creative.py` + `quality_assessment.py`: caption hooks are exact truthful clauses split on sentence and comma/semicolon boundaries; the frontload proper-name bug is fixed; unsupported-claim detection uses word boundaries and an expanded list (`wrong`, `everything`, `steal`, `best`, etc.); unsupported template hooks are excluded from ranked candidates (neutral fallback when none are backed); the quality gate fails hook and hook/content alignment when the top hook's provenance is `unsupported_claim`, and pacing uses structured selection evidence/dead-tail metadata.
- `clipagent/cli.py`: `platform-export` now requires the validation report's non-empty `clip_sha256` to equal the current `clips/<clip_id>/clip.mp4` SHA-256; missing media, missing hash binding, stale report hash and tampered media are refused before any draft package is written.
- Real acceptance on a FRESH copied `acceptance-fresh-2` workspace (original footage `Titan Slayers 1.mp4`, no LLM, never publishes): selection replaced legacy dense windows `0-5s` and `9.7-14.7s` with held-boundary windows `2.067-5.833s` (3.766s, 5 cuts, 1.328 cuts/s, both boundaries held) and `5.833-9.7s` (3.867s, 11 cuts, 2.845 cuts/s, 3 held shots, both boundaries held, interest 0.6688); both audio notes corrected and no dead tail. Fresh validation: 70 checks / 66 passed / 0 failed / 4 warnings; both clips valid, quality `REVISE` (hook advisory WARN, alignment PASS 100%, pacing PASS).
- Hook evidence on both fresh clips: top hook `"me and bro built Titan Slayers"` (caption clause, 51.2 OK, frontload payload detected at word 5, provenance `caption_backed_visual_unverified`, no unsupported claims); all 3 candidates are caption-backed exact substrings. Negative gate on a secondary copy: injecting the old unsupported template `"Nobody tells you Fresh Acceptance - Titan Slayers"` as top hook made `validate` exit 1 with `REJECT` and hard failures `hook` + `hook_content_alignment`.
- Platform/approval boundary on the copied workspace: pre-approval export and unapproved clip-02 were blocked; clip-01 approval required explicit `--accept-quality-review` acknowledgement of `REVISE`; tampered media, stale report hash, missing hash binding and missing media each failed with nonzero exit and wrote no drafts; restoring exact bytes allowed `platform-export` (3 platform folders, manifest hash verified, `published: false`, no `publish_log.json`).
- Protected state: original 59-file acceptance tree, increment 10 workspace (175 files), real footage SHA-256 (`900c0b3e...`), brief copy and copied clip hashes were unchanged; approvals existed only in the temporary copied workspace; no publishing was attempted.
- Tests: focused additions `test_selection_structure.py` (4), `test_hook_evidence.py` (6), `test_platform_export_cli.py` (+2 freshness tests), plus updated intentional unsupported-claim provenance expectation; full suite count recorded in the final report.
- Weighted completion: **66/100** (previous 60/100, +6; 70/100 NOT reached). Breakdown: intake/media 9/10; selection/extraction 11/15 (+2 for shot/event-aware boundaries, micro-cut suppression, dead-tail penalty and real-footage before/after); hook/story accuracy 7/15 (+3 for truthful clause hooks, frontload fix, unsupported-claim exclusion and provenance gate); editing/framing/captions/audio 12/15; technical/editorial validation 9/10; human + independent AI evaluation 8/10 (no new real human or independent AI evaluation occurred); platform drafts/approval 8/10 (+1 for media-hash freshness binding demonstrated positive/negative); actual publishing 1/10; real analytics/learning 1/5. Total = 9+11+7+12+9+8+8+1+1 = 66/100. Remaining gap to 70 is real human/independent evaluation, visual-semantic/speech understanding, real-campaign approval and live publishing/analytics, none of which occurred here.
