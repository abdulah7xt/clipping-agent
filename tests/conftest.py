from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from clipagent.brief import load_brief
from clipagent.config import PROJECT_ROOT, load_settings
from clipagent.media import generate_demo_logo, generate_synthetic_footage
from clipagent.pipeline import run_campaign


@pytest.fixture
def settings(tmp_path: Path):
    return load_settings(
        env={
            "CLIPAGENT_DATA_DIR": str(tmp_path / "data"),
            "CLIPAGENT_OUT_DIR": str(tmp_path / "out"),
            "LOG_LEVEL": "INFO",
        },
        project_root=PROJECT_ROOT,
        use_dotenv=False,
    )


@pytest.fixture(scope="session")
def _media_settings():
    return load_settings(env={}, project_root=PROJECT_ROOT, use_dotenv=False)


@pytest.fixture(scope="session")
def synthetic_video(tmp_path_factory, _media_settings) -> Path:
    """A 36s synthetic test video with ~6s scenes, generated locally by ffmpeg."""
    out = tmp_path_factory.mktemp("media") / "synthetic-36s.mp4"
    return generate_synthetic_footage(_media_settings, out, total_seconds=36, segment_seconds=6)


@pytest.fixture(scope="session")
def demo_logo(tmp_path_factory, _media_settings) -> Path:
    out = tmp_path_factory.mktemp("media") / "logo.png"
    return generate_demo_logo(_media_settings, out)


def base_brief_data(campaign_id: str = "test-camp") -> dict:
    """Small, fast campaign used by pipeline/workflow/CLI tests (270x480, 3-4s clips)."""
    return {
        "campaign_id": campaign_id,
        "title": "Test Campaign",
        "description": "A short test campaign for the clipping agent.",
        "mandatory_phrases": ["Built for creators"],
        "hashtags": ["#TestTag", "#SecondTag"],
        "mentions": ["@test_brand"],
        "logo": {"required": True, "asset": "assets/logo.png", "position": "bottom-right"},
        "footage": {
            "allowed_dirs": ["footage"],
            "authorization": {
                "confirmed": True,
                "rights_holder": "Test Suite",
                "note": "Locally generated synthetic footage",
            },
        },
        "audience": {"geographies": ["US"], "demographics": ["18-34"], "languages": ["en"]},
        "aspect_ratio": "9:16",
        "duration": {"min": 3, "max": 4},
        "selection": {"clip_count": 2, "scene_threshold": 0.3},
        "subtitles_enabled": True,
        "export": {"width": 270, "height": 480, "fps": 30, "crf": 32, "preset": "ultrafast"},
        "caption": {"max_length": 400},
    }


@pytest.fixture
def make_campaign(tmp_path: Path, synthetic_video: Path, demo_logo: Path):
    """Create a temp campaign folder with synthetic footage, logo and brief.yaml."""

    def _make(campaign_id: str = "test-camp", mutate=None, brief_text: str | None = None):
        data = base_brief_data(campaign_id)
        if mutate is not None:
            mutate(data)
        campaign_dir = tmp_path / campaign_id
        (campaign_dir / "footage").mkdir(parents=True, exist_ok=True)
        (campaign_dir / "assets").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(synthetic_video, campaign_dir / "footage" / "demo.mp4")
        shutil.copyfile(demo_logo, campaign_dir / "assets" / "logo.png")
        brief_path = campaign_dir / "brief.yaml"
        if brief_text is not None:
            brief_path.write_text(brief_text, encoding="utf-8")
        else:
            brief_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
        brief = load_brief(brief_path)
        return brief, brief_path, campaign_dir

    return _make


@pytest.fixture
def render_campaign(settings, make_campaign):
    """Build a campaign and run the real pipeline (no LLM) against synthetic footage."""

    def _render(mutate=None, campaign_id: str = "test-camp", use_llm: bool = False):
        brief, brief_path, campaign_dir = make_campaign(campaign_id=campaign_id, mutate=mutate)
        result = run_campaign(settings, brief, brief_path, use_llm=use_llm)
        return {
            "brief": brief,
            "brief_path": brief_path,
            "campaign_dir": campaign_dir,
            "out_dir": Path(result["out_dir"]),
            "settings": settings,
            "result": result,
        }

    return _render


@pytest.fixture
def single_rendered_campaign(render_campaign):
    """One validated clip, fast render, for workflow tests."""

    def _mutate(data: dict) -> None:
        data["selection"]["clip_count"] = 1

    return render_campaign(mutate=_mutate)
