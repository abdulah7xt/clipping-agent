from pathlib import Path

import pytest

from clipagent.brief import BriefError, load_brief
from clipagent.onboarding import create_campaign, resolve_campaign_dir


def test_create_campaign_copies_media_and_writes_a_valid_brief(
    settings, synthetic_video: Path, demo_logo: Path, tmp_path: Path
) -> None:
    target = tmp_path / "spring-campaign"
    created = create_campaign(
        settings,
        target,
        title="Spring Campaign",
        footage_paths=[synthetic_video],
        logo_path=demo_logo,
        description="Spring drop",
        mandatory_phrases=["Built for creators"],
        hashtags=["#Spring"],
        mentions=["@demo_brand"],
        clips=1,
        tone="warm",
        usage_rules={"intended_use": "instagram-reels", "attribution": "Footage: Owner"},
    )
    brief_path = Path(created["brief_path"])
    assert brief_path == target / "brief.yaml"
    assert brief_path.is_file()
    assert (target / "footage" / synthetic_video.name).is_file()
    assert (target / "assets" / demo_logo.name).is_file()

    brief = load_brief(brief_path)
    assert brief.campaign_id == "spring-campaign"
    assert brief.title == "Spring Campaign"
    assert brief.logo.required is True
    assert brief.logo.asset == f"assets/{demo_logo.name}"
    assert brief.mandatory_phrases == ["Built for creators"]
    assert brief.hashtags == ["#Spring"] and brief.mentions == ["@demo_brand"]
    assert brief.selection.clip_count == 1
    assert brief.caption.tone == "warm"
    assert brief.footage.usage_rules.intended_use == "instagram-reels"
    assert brief.footage.usage_rules.attribution == "Footage: Owner"
    assert brief.footage.authorization.confirmed is True

    # Existing briefs are never silently overwritten.
    with pytest.raises(BriefError, match="already exists"):
        create_campaign(settings, target, title="Again", footage_paths=[synthetic_video])
    forced = create_campaign(
        settings, target, title="Again", footage_paths=[synthetic_video], force=True
    )
    assert load_brief(forced["brief_path"]).title == "Again"


def test_create_campaign_accepts_a_folder_and_skips_duplicate_copies(
    settings, synthetic_video: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "raw"
    folder.mkdir()
    (folder / "a.mp4").write_bytes(synthetic_video.read_bytes())
    (folder / "b.mov").write_bytes(synthetic_video.read_bytes())
    (folder / "notes.txt").write_text("ignored", encoding="utf-8")

    created = create_campaign(settings, tmp_path / "batch", title="Batch", footage_paths=[folder])
    names = sorted(Path(item).name for item in created["footage_files"])
    assert names == ["a.mp4", "b.mov"]

    # Footage that already lives in the campaign's footage/ folder is reused, not copied again.
    target = tmp_path / "batch"
    reused = create_campaign(
        settings,
        target,
        title="Batch",
        footage_paths=[target / "footage" / "a.mp4"],
        force=True,
    )
    assert [Path(item).name for item in reused["footage_files"]] == ["a.mp4"]
    assert sorted(p.name for p in (target / "footage").iterdir()) == ["a.mp4", "b.mov"]


def test_create_campaign_rejects_bad_inputs(settings, tmp_path: Path) -> None:
    with pytest.raises(BriefError, match="title is required"):
        create_campaign(settings, tmp_path / "x", title="   ", footage_paths=[tmp_path / "whatever.mp4"])
    with pytest.raises(BriefError, match="Footage path not found"):
        create_campaign(settings, tmp_path / "y", title="Y", footage_paths=[tmp_path / "missing.mp4"])
    bad = tmp_path / "bad.txt"
    bad.write_text("hi", encoding="utf-8")
    with pytest.raises(BriefError, match="Unsupported footage file type"):
        create_campaign(settings, tmp_path / "z", title="Z", footage_paths=[bad])
    empty = tmp_path / "empty-folder"
    empty.mkdir()
    with pytest.raises(BriefError, match="No supported video files"):
        create_campaign(settings, tmp_path / "w", title="W", footage_paths=[empty])


def test_resolve_campaign_dir_handles_names_and_paths(settings, tmp_path: Path) -> None:
    assert resolve_campaign_dir(settings, "my-campaign") == (settings.campaigns_dir / "my-campaign").resolve()
    absolute = tmp_path / "somewhere" / "camp"
    assert resolve_campaign_dir(settings, absolute) == absolute.resolve()
