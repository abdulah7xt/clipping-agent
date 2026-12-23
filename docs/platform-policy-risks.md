# Platform policy risks

Date: 2026-12-22
Status: documented risks only. This is not legal advice and it does not guarantee
platform compliance. No account is connected and nothing was uploaded.

## TikTok

- The TikTok API sharing guidelines may prohibit an API client from
  superimposing branding, watermarks or promotional text on uploaded videos.
  The ForgeGUI sample intentionally burns in "ForgeGUI MCP", which is a real
  conflict to resolve before any API integration.
- TikTok's guidelines also indicate that an app intended only as an internal
  utility for the owner's or a team's own accounts is not an acceptable
  intended use. Treat API eligibility as unproven.
- Conservative fallback: manual export and manual upload by the owner. Do not
  build a direct integration around a presumed exemption.
- Unresolved question: is there any eligible API use case for this account and
  content? Only TikTok's current documentation and review process can answer.

## Instagram

- Real publishing requires an eligible professional account, the correct
  Instagram content-publishing permission, and app review. None is connected.
- The campaign brief lists Instagram, but account eligibility is not verified.
- Conservative fallback: manual upload of the draft package.

## YouTube

- YouTube Shorts is NOT listed in the ForgeGUI campaign brief. Any YouTube
  copy is an internal portfolio preview only.
- Real uploads need OAuth, quota, and explicit privacy selection (default safe
  mode: private/unlisted). No integration exists.
- Conservative fallback: keep the internal preview file clearly labeled.

## General

- Platform policies, UI safe areas and hashtag caps change without notice; the
  numbers in this project are local approximations and must be rechecked before
  any real posting.
- No browser scraping, login automation or password storage is used.
- The owner must approve each real account connection and each live post.

## Unresolved questions

1. TikTok API eligibility for this project and content.
2. Whether burned-in campaign branding is allowed on each platform's API.
3. Current Instagram account eligibility and app-review status.
4. Current YouTube quota and privacy options.
