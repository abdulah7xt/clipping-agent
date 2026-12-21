import io
import json
import logging
from pathlib import Path

from clipagent.config import load_settings
from clipagent.logging_setup import redact, setup_logging

SECRET_TOKEN = "IGQVJ-TOPSECRET-TOKEN-abcdef123456"
SECRET_KEY = "sk-llm-secret-key-abcdef123456"


def test_redact_masks_literals_and_token_shapes() -> None:
    text = f"Authorization: Bearer {SECRET_TOKEN} and key={SECRET_KEY} access_token=abc123"
    cleaned = redact(text, [SECRET_TOKEN, SECRET_KEY])
    assert SECRET_TOKEN not in cleaned
    assert SECRET_KEY not in cleaned
    assert "abc123" not in cleaned
    assert "***" in cleaned


def test_setup_logging_writes_json_and_redacts(tmp_path: Path) -> None:
    settings = load_settings(
        env={
            "IG_ACCESS_TOKEN": SECRET_TOKEN,
            "LLM_API_KEY": SECRET_KEY,
            "CLIPAGENT_DATA_DIR": str(tmp_path / "data"),
        },
        project_root=tmp_path,
        use_dotenv=False,
    )
    stream = io.StringIO()
    logger = setup_logging(settings, stream=stream)
    logger.info("publishing with token %s", SECRET_TOKEN, extra={"auth": f"Bearer {SECRET_TOKEN}"})
    logger.warning("api_key in text: %s", SECRET_KEY)

    for handler in logger.handlers:
        handler.flush()
    file_text = settings.log_file.read_text(encoding="utf-8")
    stream_text = stream.getvalue()
    for text in (file_text, stream_text):
        assert SECRET_TOKEN not in text
        assert SECRET_KEY not in text
        assert "***" in text
    lines = [json.loads(line) for line in file_text.strip().splitlines()]
    assert len(lines) == 2
    assert lines[0]["level"] == "INFO"
    assert lines[0]["logger"] == "clipagent"
    assert lines[0]["message"].startswith("publishing with token")
    assert lines[0]["auth"] == "Bearer ***"


def test_setup_logging_resets_handlers(tmp_path: Path) -> None:
    settings = load_settings(
        env={"CLIPAGENT_DATA_DIR": str(tmp_path / "data")}, project_root=tmp_path, use_dotenv=False
    )
    setup_logging(settings, stream=io.StringIO())
    first = len(logging.getLogger("clipagent").handlers)
    setup_logging(settings, stream=io.StringIO())
    second = len(logging.getLogger("clipagent").handlers)
    assert first == second == 2
