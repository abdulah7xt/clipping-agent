# Instagram creative (local text advisor)

Use for: hook candidates, hook scoring, caption checks, spoken-script beat
timing and text humanization for short-form drafts.

This is a **local text-only** skill. It has no network access, no API keys, no
account integration and it does not post, comment, follow or DM. Publishing
stays a human decision.

## Attribution and license

Adapted from [Jakeschincariol/instagram-agent-skill](https://github.com/Jakeschincariol/instagram-agent-skill).

```
MIT License

Copyright (c) 2026 Jake Schincariol
```

The upstream project is MIT-licensed. This project reimplements a subset of its
ideas (hook scoring, caption linting, beat timing, humanization/detection) as
local Python functions in `clipagent/creative.py`. The full upstream MIT text is
in its LICENSE file; the copyright and permission notice above is preserved
here.

## What was integrated

| Capability | Function |
| --- | --- |
| Hook formulas and ranking | `hook_candidates`, `rank_hooks` |
| Five-property hook score | `score_hook` (LENGTH, SPECIFICITY, STAKES, FRONTLOAD, ADDRESS) |
| Caption lint + 125-char feed preview | `caption_checks` |
| Spoken-script beat sheet | `beat_sheet` |
| Text cleanup | `humanize_text` |
| Local AI-tell heuristics | `detect_ai_tells` |

## What was deliberately NOT integrated

Apify, Publora, paid adapters, browser automation, account login, posting,
commenting, DM automation, follower tools or any social account integration.

## Honest limits

- Hook scores are advisory heuristics. The upstream author measured that they
  catch weak hooks but do not predict which decent hook will perform
  (AUC 0.56, where 0.50 is a coin flip). Never present a score as a view
  prediction.
- Platform numbers go stale (for example, Instagram's hashtag cap changed from
  30 to 5 in December 2025). The local cap is a constant that must be rechecked.
- `detect_ai_tells` is a local heuristic panel, not a detector API and not a
  promise of being "undetectable".
- Beat timing is an estimate at a words-per-minute setting, not a measurement
  of the actual delivery.

## Usage

```python
from clipagent import creative

candidates = creative.hook_candidates("Roblox game development", limit=3)
ranked = creative.rank_hooks(candidates)
caption = creative.caption_checks("We built this with ForgeGUI MCP. What would you build?", keywords=["ForgeGUI"])
beats = creative.beat_sheet(script, target_seconds=30)
clean = creative.humanize_text(draft)
tells = creative.detect_ai_tells(clean["text"])
```
