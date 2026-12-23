# ForgeGUI MCP Showcase - campaign notes

Campaign for Roblox game developers (not players). Target outputs: TikTok and
Instagram Reels (vertical 9:16).

## Enforced automatically by the agent

- `ForgeGUI MCP` is a mandatory phrase: it is kept in the caption and must be
  in the burned-in subtitle text (`subtitles.required_text` check).
- Player-oriented hooks / invented claims in `banned_phrases` are rejected
  during caption candidate selection and blocked by `caption.banned_phrases`
  during validation.
- No hashtags or mentions are generated: none are configured in the brief.
- Only files under `footage/` are ingested, and only .mp4/.mov files.
- Usage rules: channels instagram + tiktok; prohibited uses resale,
  non-showcase-game content, unapproved paid promotion.
- Publishing stays disabled unless credentials and a public HTTPS host are
  deliberately configured.

## Cannot be verified or enforced by the video generator

- **40% T1 audience share** and **1% engagement rate** are account/post
  performance requirements. The generator cannot measure or guarantee audience
  composition or engagement, and this project never boosts, bots or buys views.
- The **five approved showcase games** are not known to the tool. Add only
  recordings of those games to `footage/`; the agent cannot tell which game a
  video shows.
- **No AI-generated thumbnails**: this pipeline produces no thumbnails at all,
  so nothing to enforce (N/A).
- **Music**: a separate music track can be mixed under the footage audio
  (`audio.music`, `music_volume`, `normalize`, `fade_out` in brief.yaml; official
  tracks are in `music/Music/<Genre>/`). Without `audio.music` the renderer uses
  only the footage's own audio.
- **Actual legibility** of on-screen text is not OCR-verified; the check only
  confirms the text is present in the burned subtitle track. Watch the clip.

## Asset status (checked)

- No ForgeGUI/BloxClips footage or music exists locally yet (project and
  Downloads checked by name). Put official assets in `footage/` before running.
- No official logo file exists locally; `logo.required` is false.

## Commands

```powershell
.\.venv\Scripts\python.exe -m clipagent brief show campaigns\forgegui-showcase\brief.yaml
.\.venv\Scripts\python.exe -m clipagent ingest campaigns\forgegui-showcase\brief.yaml
.\.venv\Scripts\python.exe -m clipagent run campaigns\forgegui-showcase\brief.yaml
.\.venv\Scripts\python.exe -m clipagent review campaigns\forgegui-showcase\brief.yaml
# then caption / reject / restore / approve per clip, and:
.\.venv\Scripts\python.exe -m clipagent export campaigns\forgegui-showcase\brief.yaml
```
