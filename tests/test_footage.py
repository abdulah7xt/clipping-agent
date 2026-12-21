import hashlib
import json
from pathlib import Path

from clipagent.brief import parse_brief_data
from clipagent.footage import discover_footage, ingest_manifest, save_manifest


def _brief(**overrides):
    data = {
        "campaign_id": "footage-test",
        "title": "Footage Test",
        "footage": {
            "allowed_dirs": ["footage"],
            "authorization": {"confirmed": True, "rights_holder": "Test owner", "note": "unit test"},
        },
    }
    data.update(overrides)
    return parse_brief_data(data)


def _make_campaign(tmp_path: Path) -> Path:
    campaign = tmp_path / "campaign"
    (campaign / "footage" / "nested").mkdir(parents=True)
    (campaign / "footage" / "a.mp4").write_bytes(b"fake-video-a")
    (campaign / "footage" / "nested" / "b.mov").write_bytes(b"fake-video-b")
    (campaign / "footage" / "notes.txt").write_text("ignore me", encoding="utf-8")
    (campaign / "outside.mp4").write_bytes(b"outside-video")
    return campaign


def test_unconfirmed_authorization_blocks_all_footage(tmp_path: Path) -> None:
    campaign = _make_campaign(tmp_path)
    brief = parse_brief_data(
        {
            "campaign_id": "no-auth",
            "title": "No Auth",
            "footage": {"allowed_dirs": ["footage"], "authorization": {"confirmed": False}},
        }
    )
    result = discover_footage(brief, campaign)
    assert result.assets == []
    assert result.ok is False
    assert any("authorization" in e.lower() for e in result.errors)


def test_confirmed_authorization_without_rights_holder_is_rejected(tmp_path: Path) -> None:
    brief = parse_brief_data(
        {
            "campaign_id": "no-holder",
            "title": "No Holder",
            "footage": {"allowed_dirs": ["footage"], "authorization": {"confirmed": True, "rights_holder": "  "}},
        }
    )
    result = discover_footage(brief, _make_campaign(tmp_path))
    assert result.assets == []
    assert result.errors


def test_authorized_scan_finds_videos_with_hashes(tmp_path: Path) -> None:
    campaign = _make_campaign(tmp_path)
    result = discover_footage(_brief(), campaign)
    assert result.ok is True
    names = sorted(Path(a.path).name for a in result.assets)
    assert names == ["a.mp4", "b.mov"]
    by_name = {Path(a.path).name: a for a in result.assets}
    assert by_name["a.mp4"].sha256 == hashlib.sha256(b"fake-video-a").hexdigest()
    assert by_name["a.mp4"].authorized_by.startswith("Test owner")
    assert by_name["b.mov"].campaign_relative == str(Path("footage") / "nested" / "b.mov") or by_name["b.mov"].campaign_relative.endswith("b.mov")
    assert result.rejected == []


def test_path_traversal_outside_allowed_dirs_is_rejected(tmp_path: Path) -> None:
    campaign = _make_campaign(tmp_path)
    brief = _brief(footage={"allowed_dirs": ["footage"], "assets": ["../outside.mp4", "footage/a.mp4"], "authorization": {"confirmed": True, "rights_holder": "Owner"}})
    result = discover_footage(brief, campaign)
    assert [Path(a.path).name for a in result.assets] == ["a.mp4"]
    assert any("outside" in r["reason"] for r in result.rejected)


def test_remote_urls_are_rejected_not_downloaded(tmp_path: Path) -> None:
    campaign = _make_campaign(tmp_path)
    brief = _brief(footage={"allowed_dirs": ["footage"], "assets": ["https://example.com/clip.mp4", "footage/a.mp4"], "authorization": {"confirmed": True, "rights_holder": "Owner"}})
    result = discover_footage(brief, campaign)
    assert [Path(a.path).name for a in result.assets] == ["a.mp4"]
    assert any("remote" in r["reason"].lower() for r in result.rejected)


def test_missing_allowed_directory_is_an_error(tmp_path: Path) -> None:
    brief = _brief(footage={"allowed_dirs": ["does-not-exist"], "authorization": {"confirmed": True, "rights_holder": "Owner"}})
    result = discover_footage(brief, tmp_path)
    assert result.assets == []
    assert any("does not exist" in e for e in result.errors)


def test_no_allowed_dirs_is_an_error(tmp_path: Path) -> None:
    brief = _brief(footage={"allowed_dirs": [], "authorization": {"confirmed": True, "rights_holder": "Owner"}})
    result = discover_footage(brief, tmp_path)
    assert result.assets == []
    assert any("allowed_dirs" in e for e in result.errors)


def test_manifest_round_trip(tmp_path: Path) -> None:
    campaign = _make_campaign(tmp_path)
    result = discover_footage(_brief(), campaign)
    manifest = ingest_manifest(_brief(), result)
    out = save_manifest(tmp_path / "state" / "manifest.json", manifest)
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["campaign_id"] == "footage-test"
    assert loaded["authorization"]["rights_holder"] == "Test owner"
    assert len(loaded["assets"]) == 2
    assert loaded["assets"][0]["sha256"]
