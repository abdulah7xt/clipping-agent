from __future__ import annotations

from pathlib import Path

import pytest

from clipagent.config import PROJECT_ROOT, load_settings
from clipagent.media import generate_demo_logo, generate_synthetic_footage


@pytest.fixture
def settings(tmp_path: Path):
    return load_settings(
        env={"CLIPAGENT_DATA_DIR": str(tmp_path / "data"), "LOG_LEVEL": "INFO"},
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
