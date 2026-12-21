"""Official Instagram Graph API publisher (Reels only).

Adapted from the API-call pattern in the user's existing photo publisher:
token sent only in the Authorization header, token scrubbed from errors,
container -> status polling -> media_publish, plus a ``me`` selftest.

Nothing here runs unless PUBLISH_ENABLED=true, credentials are configured,
the clip has been explicitly approved, and the caller invokes publish.
"""

from __future__ import annotations

import time
from typing import Callable
from urllib.parse import urlparse

from .config import Settings
from .logging_setup import redact

POLL_STATUSES = {"FINISHED", "ERROR", "EXPIRED"}


class PublishError(RuntimeError):
    """Raised when an Instagram Graph API call fails."""


def _scrub(text: str, settings: Settings) -> str:
    cleaned = redact(str(text), settings.secret_values())
    return " ".join(cleaned.split())[:600]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _api_url(settings: Settings, path: str) -> str:
    return f"{settings.ig_graph_base}/{settings.ig_api_version}/{path.lstrip('/')}"


def _error_message(response, settings: Settings) -> str:
    detail = ""
    try:
        data = response.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            title = error.get("error_user_title") or ""
            message = error.get("error_user_msg") or error.get("message") or ""
            detail = f"{title}: {message}".strip(": ") if title else str(message)
        elif error:
            detail = str(error)
    if not detail:
        detail = str(getattr(response, "text", "") or "")[:300]
    return _scrub(f"HTTP {getattr(response, 'status_code', '?')}: {detail.strip()}", settings)


def _json_or_error(response, settings: Settings) -> dict:
    if getattr(response, "status_code", 0) >= 400:
        raise PublishError(_error_message(response, settings))
    try:
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        raise PublishError(f"Instagram API returned invalid JSON: {type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise PublishError("Instagram API returned an unexpected response shape")
    if "error" in data:
        raise PublishError(_scrub(str(data["error"]), settings))
    return data


def _require_https(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise PublishError("Instagram requires a public https:// video URL (check IG_MEDIA_BASE_URL).")


def selftest(settings: Settings, *, http=None) -> dict:
    """Verify the access token identity without printing it.

    Passes only when the token belongs to IG_EXPECTED_USERNAME and its user id
    equals IG_USER_ID (both must match before publishing is allowed).
    """
    if not settings.ig_access_token:
        raise PublishError("IG_ACCESS_TOKEN is not set. Configure it in .env (never commit or share it).")
    session = http if http is not None else _new_session()
    try:
        response = session.get(
            _api_url(settings, "me"),
            headers=_headers(settings.ig_access_token),
            params={"fields": "id,username"},
            timeout=30,
        )
    except Exception as exc:  # noqa: BLE001
        raise PublishError(_scrub(f"Could not reach the Instagram API: {type(exc).__name__}: {exc}", settings)) from exc
    data = _json_or_error(response, settings)
    username = str(data.get("username") or "")
    user_id = str(data.get("id") or "")
    expected_username = settings.ig_expected_username.lstrip("@")
    username_match = bool(username) and username.casefold() == expected_username.casefold()
    id_match = bool(settings.ig_user_id) and user_id == settings.ig_user_id
    if username_match and id_match:
        message = f"Token is valid for @{username} and its id matches IG_USER_ID."
    elif not username_match:
        message = f"Token belongs to @{username or '(unknown)'}, expected @{expected_username} (IG_EXPECTED_USERNAME)."
    elif not settings.ig_user_id:
        message = f"Token is valid for @{username}, but IG_USER_ID is not set."
    else:
        message = f"Token user id {user_id or '(missing)'} does not match IG_USER_ID."
    return {
        "ok": bool(username_match and id_match),
        "username": username,
        "user_id": user_id,
        "username_matches": username_match,
        "id_matches": id_match,
        "message": message,
    }


def _wait_for_container(
    settings: Settings,
    *,
    http,
    container_id: str,
    sleep_fn: Callable[[float], None],
    logger=None,
) -> list[str]:
    statuses: list[str] = []
    deadline = time.monotonic() + max(0.0, settings.ig_poll_timeout)
    headers = _headers(settings.ig_access_token)
    while True:
        try:
            response = http.get(
                _api_url(settings, container_id),
                headers=headers,
                params={"fields": "status_code"},
                timeout=30,
            )
        except Exception as exc:  # noqa: BLE001
            raise PublishError(_scrub(f"Could not poll container status: {type(exc).__name__}: {exc}", settings)) from exc
        data = _json_or_error(response, settings)
        status = str(data.get("status_code") or "")
        if not statuses or statuses[-1] != status:
            statuses.append(status)
        if logger:
            logger.info("instagram container status", extra={"container_id": container_id, "status": status})
        if status == "FINISHED":
            return statuses
        if status in {"ERROR", "EXPIRED"}:
            raise PublishError(f"Instagram video container {container_id} ended with status {status}.")
        if time.monotonic() >= deadline:
            raise PublishError(
                f"Timed out after {settings.ig_poll_timeout:g}s waiting for container {container_id} "
                f"(last status: {status or 'unknown'})."
            )
        sleep_fn(settings.ig_poll_interval)


def publish_reel(
    settings: Settings,
    *,
    video_url: str,
    caption: str,
    http=None,
    sleep_fn: Callable[[float], None] = time.sleep,
    logger=None,
) -> dict:
    """Publish one Reel: create container, poll until FINISHED, then media_publish."""
    if not settings.ig_access_token or not settings.ig_user_id:
        raise PublishError("IG_ACCESS_TOKEN and IG_USER_ID must both be set before publishing.")
    _require_https(video_url)
    if not caption.strip():
        raise PublishError("Refusing to publish a clip with an empty caption.")
    session = http if http is not None else _new_session()
    headers = _headers(settings.ig_access_token)

    try:
        create = session.post(
            _api_url(settings, f"{settings.ig_user_id}/media"),
            headers=headers,
            data={"media_type": "REELS", "video_url": video_url, "caption": caption},
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001
        raise PublishError(_scrub(f"Could not create the media container: {type(exc).__name__}: {exc}", settings)) from exc
    created = _json_or_error(create, settings)
    container_id = str(created.get("id") or "")
    if not container_id:
        raise PublishError("Instagram did not return a container id.")
    if logger:
        logger.info("instagram media container created", extra={"container_id": container_id})

    statuses = _wait_for_container(settings, http=session, container_id=container_id, sleep_fn=sleep_fn, logger=logger)

    try:
        publish = session.post(
            _api_url(settings, f"{settings.ig_user_id}/media_publish"),
            headers=headers,
            data={"creation_id": container_id},
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001
        raise PublishError(_scrub(f"Could not publish the media container: {type(exc).__name__}: {exc}", settings)) from exc
    published = _json_or_error(publish, settings)
    media_id = str(published.get("id") or "")
    if not media_id:
        raise PublishError("Instagram did not return a published media id.")
    if logger:
        logger.info("instagram reel published", extra={"media_id": media_id})
    return {"container_id": container_id, "media_id": media_id, "statuses": statuses, "video_url": video_url}


def _new_session():
    import requests

    return requests.Session()
