import json
from pathlib import Path

from clipagent.config import load_settings


def test_defaults_are_safe(tmp_path: Path) -> None:
    settings = load_settings(env={}, project_root=tmp_path, use_dotenv=False)
    assert settings.publish_enabled is False
    assert settings.ig_access_token == ""
    assert settings.ig_user_id == ""
    assert settings.instagram_ready()[0] is False
    missing = " ".join(settings.instagram_ready()[1])
    assert "PUBLISH_ENABLED" in missing
    assert "IG_ACCESS_TOKEN" in missing
    assert "IG_MEDIA_BASE_URL" in missing


def test_relative_dirs_resolve_under_project_root(tmp_path: Path) -> None:
    settings = load_settings(
        env={"CLIPAGENT_DATA_DIR": "mydata", "CLIPAGENT_OUT_DIR": "myout", "CLIPAGENT_CAMPAIGNS_DIR": "mybriefs"},
        project_root=tmp_path,
        use_dotenv=False,
    )
    assert settings.data_dir == (tmp_path / "mydata").resolve()
    assert settings.out_dir == (tmp_path / "myout").resolve()
    assert settings.campaigns_dir == (tmp_path / "mybriefs").resolve()
    assert settings.log_file == (tmp_path / "mydata" / "logs" / "clipagent.log")


def test_bool_parsing(tmp_path: Path) -> None:
    for raw in ("1", "true", "TRUE", "yes", "on"):
        s = load_settings(env={"PUBLISH_ENABLED": raw}, project_root=tmp_path, use_dotenv=False)
        assert s.publish_enabled is True, raw
    for raw in ("0", "false", "no", "off", ""):
        s = load_settings(env={"PUBLISH_ENABLED": raw}, project_root=tmp_path, use_dotenv=False)
        assert s.publish_enabled is False, raw


def test_public_summary_never_contains_secrets(tmp_path: Path) -> None:
    token = "IGQVJ-SUPER-SECRET-TOKEN-1234567890"
    api_key = "sk-super-secret-llm-key-98765"
    settings = load_settings(
        env={"IG_ACCESS_TOKEN": token, "LLM_API_KEY": api_key, "IG_USER_ID": "17841400000000000"},
        project_root=tmp_path,
        use_dotenv=False,
    )
    dumped = json.dumps(settings.public_summary())
    assert token not in dumped
    assert api_key not in dumped
    assert "17841400000000000" not in dumped
    summary = settings.public_summary()
    assert summary["ig_access_token_configured"] is True
    assert summary["llm_api_key_configured"] is True
    assert token in settings.secret_values()
    assert api_key in settings.secret_values()


def test_instagram_ready_requires_everything(tmp_path: Path) -> None:
    ready_env = {
        "PUBLISH_ENABLED": "true",
        "IG_ACCESS_TOKEN": "token-value",
        "IG_USER_ID": "12345",
        "IG_MEDIA_BASE_URL": "https://cdn.example.com/clips",
    }
    ready, missing = load_settings(env=ready_env, project_root=tmp_path, use_dotenv=False).instagram_ready()
    assert ready is True and missing == []

    http_env = dict(ready_env, IG_MEDIA_BASE_URL="http://cdn.example.com/clips")
    ready, missing = load_settings(env=http_env, project_root=tmp_path, use_dotenv=False).instagram_ready()
    assert ready is False
    assert any("https://" in item for item in missing)


def test_bundled_ffmpeg_is_discovered(tmp_path: Path) -> None:
    bin_dir = tmp_path / "tools" / "ffmpeg" / "ffmpeg-9.9" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "ffmpeg.exe").write_bytes(b"stub")
    (bin_dir / "ffprobe.exe").write_bytes(b"stub")
    settings = load_settings(env={}, project_root=tmp_path, use_dotenv=False)
    assert settings.ffmpeg_bin.endswith("ffmpeg.exe")
    assert settings.ffprobe_bin.endswith("ffprobe.exe")
    assert settings.ffmpeg_available() is True


def test_explicit_binary_path_wins(tmp_path: Path) -> None:
    explicit = tmp_path / "custom-ffmpeg.exe"
    explicit.write_bytes(b"stub")
    settings = load_settings(env={"FFMPEG_BIN": str(explicit)}, project_root=tmp_path, use_dotenv=False)
    assert settings.ffmpeg_bin == str(explicit)
