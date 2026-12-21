"""Environment-driven configuration for clipping-agent.

Secrets live only in environment variables (or a git-ignored .env file).
Nothing in this module prints or logs secret values.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GRAPH_BASE = "https://graph.instagram.com"


def _truthy(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def find_bundled_binary(project_root: Path, name: str) -> str:
    """Look for an FFmpeg binary under <project>/tools/ffmpeg."""
    tools = project_root / "tools" / "ffmpeg"
    if not tools.is_dir():
        return ""
    patterns = (
        f"**/bin/{name}.exe",
        f"**/bin/{name}",
        f"**/{name}.exe",
        f"**/{name}",
    )
    for pattern in patterns:
        matches = sorted(p for p in tools.glob(pattern) if p.is_file())
        if matches:
            return str(matches[0])
    return ""


def resolve_binary(project_root: Path, name: str, env_value: str) -> str:
    """Resolve an executable: explicit env path, then bundled tools, then PATH."""
    if env_value:
        candidate = Path(env_value)
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(env_value)
        if found:
            return found
    bundled = find_bundled_binary(project_root, name)
    if bundled:
        return bundled
    return shutil.which(name) or ""


def _clean(env: Mapping[str, str], key: str, default: str = "") -> str:
    value = env.get(key)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


@dataclass(frozen=True)
class Settings:
    project_root: Path
    data_dir: Path
    out_dir: Path
    campaigns_dir: Path
    ffmpeg_bin: str
    ffprobe_bin: str
    log_level: str = "INFO"
    # Caption LLM
    llm_base_url: str = "http://127.0.0.1:4000/v1"
    llm_model: str = "free-chat"
    llm_api_key: str = ""
    llm_timeout: float = 60.0
    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    ollama_model: str = "qwen2.5:0.5b"
    # Instagram (publishing disabled by default)
    publish_enabled: bool = False
    ig_access_token: str = ""
    ig_user_id: str = ""
    ig_expected_username: str = "alligatr421"
    ig_graph_base: str = DEFAULT_GRAPH_BASE
    ig_api_version: str = "v27.0"
    ig_media_base_url: str = ""
    ig_poll_timeout: float = 120.0
    ig_poll_interval: float = 3.0

    @property
    def log_file(self) -> Path:
        return self.data_dir / "logs" / "clipagent.log"

    def secret_values(self) -> list[str]:
        """Every value that must never appear in logs or reports."""
        secrets = [self.ig_access_token, self.llm_api_key]
        if self.ig_access_token and len(self.ig_access_token) > 6:
            secrets.append(self.ig_access_token)
        return [s for s in dict.fromkeys(secrets) if s]

    def instagram_ready(self) -> tuple[bool, list[str]]:
        """Return (ready, missing_requirements) for real publishing."""
        missing: list[str] = []
        if not self.publish_enabled:
            missing.append("PUBLISH_ENABLED is not true")
        if not self.ig_access_token:
            missing.append("IG_ACCESS_TOKEN is not set")
        if not self.ig_user_id:
            missing.append("IG_USER_ID is not set")
        if not self.ig_media_base_url.lower().startswith("https://"):
            missing.append("IG_MEDIA_BASE_URL is not set to a public https:// URL")
        return (not missing), missing

    def ffmpeg_available(self) -> bool:
        return bool(self.ffmpeg_bin) and bool(self.ffprobe_bin)

    def public_summary(self) -> dict:
        """Safe-to-print configuration summary. Never includes secret values."""
        return {
            "project_root": str(self.project_root),
            "data_dir": str(self.data_dir),
            "out_dir": str(self.out_dir),
            "campaigns_dir": str(self.campaigns_dir),
            "ffmpeg_bin": self.ffmpeg_bin or "(not found)",
            "ffprobe_bin": self.ffprobe_bin or "(not found)",
            "llm_base_url": self.llm_base_url,
            "llm_model": self.llm_model,
            "llm_api_key_configured": bool(self.llm_api_key),
            "ollama_base_url": self.ollama_base_url,
            "ollama_model": self.ollama_model,
            "publish_enabled": self.publish_enabled,
            "ig_access_token_configured": bool(self.ig_access_token),
            "ig_user_id_configured": bool(self.ig_user_id),
            "ig_media_base_url_configured": bool(self.ig_media_base_url),
            "log_level": self.log_level,
        }


def load_settings(
    env: Mapping[str, str] | None = None,
    *,
    project_root: Path | None = None,
    use_dotenv: bool = True,
) -> Settings:
    """Build Settings from environment variables.

    When ``env`` is None, a project-root ``.env`` file (if present) is loaded
    without overriding variables that are already set in the environment.
    """
    root = (project_root or PROJECT_ROOT).resolve()
    if env is None:
        if use_dotenv:
            dotenv_path = root / ".env"
            if dotenv_path.is_file():
                load_dotenv(dotenv_path, override=False)
        env = os.environ

    def path_setting(key: str, default: Path) -> Path:
        raw = _clean(env, key)
        if not raw:
            return default
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = root / candidate
        return candidate.resolve()

    ffmpeg_bin = resolve_binary(root, "ffmpeg", _clean(env, "FFMPEG_BIN"))
    ffprobe_bin = resolve_binary(root, "ffprobe", _clean(env, "FFPROBE_BIN"))

    return Settings(
        project_root=root,
        data_dir=path_setting("CLIPAGENT_DATA_DIR", root / "data"),
        out_dir=path_setting("CLIPAGENT_OUT_DIR", root / "out"),
        campaigns_dir=path_setting("CLIPAGENT_CAMPAIGNS_DIR", root / "campaigns"),
        ffmpeg_bin=ffmpeg_bin,
        ffprobe_bin=ffprobe_bin,
        log_level=_clean(env, "LOG_LEVEL", "INFO").upper(),
        llm_base_url=_clean(env, "LLM_BASE_URL", "http://127.0.0.1:4000/v1").rstrip("/"),
        llm_model=_clean(env, "LLM_MODEL", "free-chat"),
        llm_api_key=_clean(env, "LLM_API_KEY", ""),
        llm_timeout=float(_clean(env, "LLM_TIMEOUT", "60")),
        ollama_base_url=_clean(env, "OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/"),
        ollama_model=_clean(env, "OLLAMA_MODEL", "qwen2.5:0.5b"),
        publish_enabled=_truthy(env.get("PUBLISH_ENABLED"), False),
        ig_access_token=_clean(env, "IG_ACCESS_TOKEN", ""),
        ig_user_id=_clean(env, "IG_USER_ID", ""),
        ig_expected_username=_clean(env, "IG_EXPECTED_USERNAME", "alligatr421"),
        ig_graph_base=_clean(env, "IG_GRAPH_BASE", DEFAULT_GRAPH_BASE).rstrip("/"),
        ig_api_version=_clean(env, "IG_API_VERSION", "v27.0"),
        ig_media_base_url=_clean(env, "IG_MEDIA_BASE_URL", "").rstrip("/"),
        ig_poll_timeout=float(_clean(env, "IG_POLL_TIMEOUT", "120")),
        ig_poll_interval=float(_clean(env, "IG_POLL_INTERVAL", "3")),
    )
