"""Platform export profiles and evidence-based decisions.

Local data only: no network, no account access and no upload. A PASS decision
never means the content was published or approved by the platform.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

PASS = "PASS"
NEEDS_OWNER_REVIEW = "NEEDS_OWNER_REVIEW"
BLOCKED = "BLOCKED"
_SEVERITY = {PASS: 0, NEEDS_OWNER_REVIEW: 1, BLOCKED: 2}


@dataclass(frozen=True)
class PlatformProfile:
    id: str
    label: str
    channel: str
    width: int
    height: int
    min_duration: float
    max_duration: float
    video_codec: str
    audio_codec: str
    allowed_extensions: tuple[str, ...]
    max_caption_chars: int
    max_title_chars: int
    hashtag_limit: int
    recommended_bottom_margin: float
    campaign_approved: bool
    policy_review_required: bool = False
    notes: tuple[str, ...] = ()


PROFILES: dict[str, PlatformProfile] = {
    "tiktok": PlatformProfile(
        id="tiktok",
        label="TikTok",
        channel="tiktok",
        width=1080,
        height=1920,
        min_duration=3.0,
        max_duration=600.0,
        video_codec="h264",
        audio_codec="aac",
        allowed_extensions=(".mp4", ".mov"),
        max_caption_chars=2200,
        max_title_chars=0,
        hashtag_limit=5,
        recommended_bottom_margin=0.18,
        campaign_approved=True,
        policy_review_required=True,
        notes=(
            "TikTok API sharing guidelines may prohibit superimposed branding/watermarks; "
            "verify eligibility before any API use (see docs/platform-policy-risks.md).",
        ),
    ),
    "instagram_reels": PlatformProfile(
        id="instagram_reels",
        label="Instagram Reels",
        channel="instagram",
        width=1080,
        height=1920,
        min_duration=3.0,
        max_duration=900.0,
        video_codec="h264",
        audio_codec="aac",
        allowed_extensions=(".mp4", ".mov"),
        max_caption_chars=2200,
        max_title_chars=0,
        hashtag_limit=5,
        recommended_bottom_margin=0.18,
        campaign_approved=True,
        notes=("Requires an eligible professional account and app review for real publishing.",),
    ),
    "youtube_shorts": PlatformProfile(
        id="youtube_shorts",
        label="YouTube Shorts",
        channel="youtube",
        width=1080,
        height=1920,
        min_duration=1.0,
        max_duration=180.0,
        video_codec="h264",
        audio_codec="aac",
        allowed_extensions=(".mp4", ".mov"),
        max_caption_chars=5000,
        max_title_chars=100,
        hashtag_limit=3,
        recommended_bottom_margin=0.18,
        campaign_approved=False,
        notes=("Not listed in the ForgeGUI campaign brief: internal preview only.",),
    ),
}


@dataclass
class PlatformDecision:
    platform: str
    decision: str
    reasons: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def evaluate_platform(
    profile: PlatformProfile,
    *,
    width: int,
    height: int,
    duration: float,
    extension: str,
    video_codec: str,
    audio_codec: str,
    has_audio: bool,
    caption: str,
    title: str = "",
    hashtags: int = 0,
    margin_fraction: float | None = None,
    campaign_channels: tuple[str, ...] = (),
) -> PlatformDecision:
    """Return PASS / NEEDS_OWNER_REVIEW / BLOCKED with explicit reasons."""
    reasons: list[str] = []
    blocked: list[str] = []
    review: list[str] = []

    if (width, height) != (profile.width, profile.height):
        blocked.append(f"dimensions {width}x{height} != {profile.width}x{profile.height}")
    if not (profile.min_duration <= duration <= profile.max_duration):
        blocked.append(f"duration {duration:g}s outside {profile.min_duration:g}-{profile.max_duration:g}s")
    if extension.lower() not in profile.allowed_extensions:
        blocked.append(f"extension {extension!r} not in {profile.allowed_extensions}")
    if video_codec != profile.video_codec:
        blocked.append(f"video codec {video_codec!r} != {profile.video_codec!r}")
    if not has_audio:
        blocked.append("no audio track")
    elif audio_codec != profile.audio_codec:
        blocked.append(f"audio codec {audio_codec!r} != {profile.audio_codec!r}")
    if len(caption) > profile.max_caption_chars:
        blocked.append(f"caption {len(caption)} > {profile.max_caption_chars} chars")
    if profile.max_title_chars and len(title) > profile.max_title_chars:
        blocked.append(f"title {len(title)} > {profile.max_title_chars} chars")

    if not profile.campaign_approved:
        review.append("platform is not approved by the campaign brief")
    elif campaign_channels and profile.channel not in campaign_channels:
        review.append(f"platform {profile.channel!r} not in campaign channels {campaign_channels}")
    if hashtags > profile.hashtag_limit:
        review.append(f"{hashtags} hashtags > {profile.hashtag_limit}")
    if margin_fraction is not None and margin_fraction < profile.recommended_bottom_margin:
        review.append(
            f"subtitle margin {margin_fraction:.0%} below recommended {profile.recommended_bottom_margin:.0%}"
        )
    if profile.policy_review_required:
        review.append("platform policy risk documented - owner review required")

    if blocked:
        decision = BLOCKED
        reasons = blocked + review
    elif review:
        decision = NEEDS_OWNER_REVIEW
        reasons = review
    else:
        decision = PASS
        reasons = ["all technical and campaign checks passed locally"]
    return PlatformDecision(
        platform=profile.id,
        decision=decision,
        reasons=reasons,
        evidence={
            "width": width,
            "height": height,
            "duration": duration,
            "extension": extension,
            "caption_chars": len(caption),
            "title_chars": len(title),
            "hashtags": hashtags,
            "margin_fraction": margin_fraction,
            "campaign_approved": profile.campaign_approved,
        },
    )


def evaluate_all(**kwargs) -> dict[str, PlatformDecision]:
    return {key: evaluate_platform(profile, **kwargs) for key, profile in PROFILES.items()}


def overall_decision(decisions: dict[str, PlatformDecision]) -> str:
    worst = max((item.decision for item in decisions.values()), key=lambda value: _SEVERITY[value], default=PASS)
    return worst

