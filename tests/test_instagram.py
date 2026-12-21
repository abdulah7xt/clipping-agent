import json
from pathlib import Path

import pytest

from clipagent.config import load_settings
from clipagent.instagram import PublishError, publish_reel, selftest

TOKEN = "IGQVJ-SUPER-SECRET-TOKEN-abcdef123456"
USER_ID = "17841400000000000"


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, text: str | None = None, invalid_json: bool = False):
        self.status_code = status_code
        self._payload = payload
        self._invalid_json = invalid_json
        self.text = text if text is not None else (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._invalid_json:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    def __init__(self, post=None, get=None, repeat_get=None):
        self.post_responses = list(post or [])
        self.get_responses = list(get or [])
        self.repeat_get = repeat_get
        self.requests = []

    def post(self, url, headers=None, data=None, timeout=None):
        self.requests.append({"method": "POST", "url": url, "headers": dict(headers or {}), "data": dict(data or {}), "timeout": timeout})
        return self._next(self.post_responses, None)

    def get(self, url, headers=None, params=None, timeout=None):
        self.requests.append({"method": "GET", "url": url, "headers": dict(headers or {}), "params": dict(params or {}), "timeout": timeout})
        return self._next(self.get_responses, self.repeat_get)

    @staticmethod
    def _next(queue, repeat):
        if queue:
            item = queue.pop(0)
        elif repeat is not None:
            item = repeat
        else:
            raise AssertionError("unexpected HTTP call")
        if isinstance(item, Exception):
            raise item
        return item


def ready_settings(tmp_path: Path, **overrides):
    env = {
        "PUBLISH_ENABLED": "true",
        "IG_ACCESS_TOKEN": TOKEN,
        "IG_USER_ID": USER_ID,
        "IG_EXPECTED_USERNAME": "alligatr421",
        "IG_GRAPH_BASE": "https://graph.instagram.com",
        "IG_API_VERSION": "v27.0",
        "IG_MEDIA_BASE_URL": "https://cdn.example.com/clips",
        "IG_POLL_TIMEOUT": "5",
        "IG_POLL_INTERVAL": "0.01",
    }
    env.update(overrides)
    return load_settings(env=env, project_root=tmp_path, use_dotenv=False)


def test_selftest_ok_and_token_only_in_header(tmp_path: Path) -> None:
    session = FakeSession(get=[FakeResponse(payload={"id": USER_ID, "username": "alligatr421"})])
    result = selftest(ready_settings(tmp_path), http=session)
    assert result["ok"] is True
    assert result["username_matches"] and result["id_matches"]
    assert "@alligatr421" in result["message"]
    assert result["message"].find(TOKEN) == -1
    request = session.requests[0]
    assert request["url"] == "https://graph.instagram.com/v27.0/me"
    assert request["params"] == {"fields": "id,username"}
    assert request["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in request["url"]
    assert "access_token" not in request["params"]


def test_selftest_wrong_username_or_id_fails(tmp_path: Path) -> None:
    wrong_user = FakeSession(get=[FakeResponse(payload={"id": USER_ID, "username": "someone_else"})])
    result = selftest(ready_settings(tmp_path), http=wrong_user)
    assert result["ok"] is False and result["username_matches"] is False
    assert "@someone_else" in result["message"] and "@alligatr421" in result["message"]

    wrong_id = FakeSession(get=[FakeResponse(payload={"id": "999", "username": "alligatr421"})])
    result = selftest(ready_settings(tmp_path), http=wrong_id)
    assert result["ok"] is False and result["id_matches"] is False
    assert "IG_USER_ID" in result["message"]


def test_selftest_missing_token_never_calls_http(tmp_path: Path) -> None:
    session = FakeSession()
    with pytest.raises(PublishError, match="IG_ACCESS_TOKEN is not set"):
        selftest(ready_settings(tmp_path, IG_ACCESS_TOKEN=""), http=session)
    assert session.requests == []


def test_selftest_error_scrubs_token(tmp_path: Path) -> None:
    payload = {"error": {"message": f"Invalid OAuth access token {TOKEN}", "error_user_title": "Authorization Error"}}
    session = FakeSession(get=[FakeResponse(status_code=401, payload=payload)])
    with pytest.raises(PublishError) as excinfo:
        selftest(ready_settings(tmp_path), http=session)
    message = str(excinfo.value)
    assert "HTTP 401" in message and "Authorization Error" in message
    assert TOKEN not in message and "***" in message

    network = FakeSession(get=[ConnectionError(f"proxy rejected token {TOKEN}")])
    with pytest.raises(PublishError) as excinfo2:
        selftest(ready_settings(tmp_path), http=network)
    assert TOKEN not in str(excinfo2.value) and "***" in str(excinfo2.value)


def test_publish_reel_happy_path_and_headers(tmp_path: Path) -> None:
    session = FakeSession(
        post=[FakeResponse(payload={"id": "container-1"}), FakeResponse(payload={"id": "media-42"})],
        get=[FakeResponse(payload={"status_code": "IN_PROGRESS"}), FakeResponse(payload={"status_code": "FINISHED"})],
    )
    sleeps = []
    settings = ready_settings(tmp_path)
    result = publish_reel(
        settings,
        video_url="https://cdn.example.com/clips/clip-01.mp4",
        caption="Built for creators\n\n@test_brand\n\n#TestTag",
        http=session,
        sleep_fn=sleeps.append,
    )
    assert result["container_id"] == "container-1"
    assert result["media_id"] == "media-42"
    assert result["statuses"] == ["IN_PROGRESS", "FINISHED"]
    assert sleeps == [0.01]
    assert [r["method"] for r in session.requests] == ["POST", "GET", "GET", "POST"]
    create, poll1, poll2, publish = session.requests
    assert create["url"] == f"https://graph.instagram.com/v27.0/{USER_ID}/media"
    assert create["data"] == {
        "media_type": "REELS",
        "video_url": "https://cdn.example.com/clips/clip-01.mp4",
        "caption": "Built for creators\n\n@test_brand\n\n#TestTag",
    }
    assert poll1["url"] == "https://graph.instagram.com/v27.0/container-1"
    assert poll1["params"] == {"fields": "status_code"}
    assert poll2["url"] == poll1["url"]
    assert publish["url"] == f"https://graph.instagram.com/v27.0/{USER_ID}/media_publish"
    assert publish["data"] == {"creation_id": "container-1"}
    for request in session.requests:
        assert request["headers"]["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in request["url"]
        assert TOKEN not in json.dumps(request.get("data") or {})
        assert TOKEN not in json.dumps(request.get("params") or {})


def test_publish_reel_validates_inputs_before_any_http(tmp_path: Path) -> None:
    session = FakeSession()
    settings = ready_settings(tmp_path)
    with pytest.raises(PublishError, match="https://"):
        publish_reel(settings, video_url="http://cdn.example.com/clips/clip-01.mp4", caption="Hi", http=session)
    with pytest.raises(PublishError, match="empty caption"):
        publish_reel(settings, video_url="https://cdn.example.com/clips/clip-01.mp4", caption="   ", http=session)
    with pytest.raises(PublishError, match="must both be set"):
        publish_reel(ready_settings(tmp_path, IG_ACCESS_TOKEN=""), video_url="https://cdn.example.com/clips/clip-01.mp4", caption="Hi", http=session)
    with pytest.raises(PublishError, match="must both be set"):
        publish_reel(ready_settings(tmp_path, IG_USER_ID=""), video_url="https://cdn.example.com/clips/clip-01.mp4", caption="Hi", http=session)
    assert session.requests == []


def test_publish_reel_container_error_stops_before_media_publish(tmp_path: Path) -> None:
    session = FakeSession(
        post=[FakeResponse(payload={"id": "container-1"})],
        get=[FakeResponse(payload={"status_code": "IN_PROGRESS"}), FakeResponse(payload={"status_code": "ERROR"})],
    )
    with pytest.raises(PublishError, match="ended with status ERROR"):
        publish_reel(
            ready_settings(tmp_path, IG_POLL_INTERVAL="0"),
            video_url="https://cdn.example.com/clips/clip-01.mp4",
            caption="Hi",
            http=session,
            sleep_fn=lambda _s: None,
        )
    assert [r["method"] for r in session.requests] == ["POST", "GET", "GET"]


def test_publish_reel_timeout(tmp_path: Path) -> None:
    repeated = FakeResponse(payload={"status_code": "IN_PROGRESS"})
    session = FakeSession(post=[FakeResponse(payload={"id": "container-1"})], repeat_get=repeated)
    with pytest.raises(PublishError, match="Timed out"):
        publish_reel(
            ready_settings(tmp_path, IG_POLL_TIMEOUT="0.05", IG_POLL_INTERVAL="0"),
            video_url="https://cdn.example.com/clips/clip-01.mp4",
            caption="Hi",
            http=session,
            sleep_fn=lambda _s: None,
        )
    assert all(r["method"] == "GET" for r in session.requests[1:])


def test_publish_reel_api_error_scrubs_token(tmp_path: Path) -> None:
    payload = {"error": {"message": f"Token {TOKEN} is invalid", "error_user_msg": f"Session expired for {TOKEN}"}}
    session = FakeSession(post=[FakeResponse(status_code=400, payload=payload)])
    with pytest.raises(PublishError) as excinfo:
        publish_reel(ready_settings(tmp_path), video_url="https://cdn.example.com/clips/clip-01.mp4", caption="Hi", http=session)
    message = str(excinfo.value)
    assert "HTTP 400" in message and "Session expired" in message
    assert TOKEN not in message and "***" in message

    invalid_json = FakeSession(post=[FakeResponse(status_code=200, invalid_json=True)])
    with pytest.raises(PublishError, match="invalid JSON"):
        publish_reel(ready_settings(tmp_path), video_url="https://cdn.example.com/clips/clip-01.mp4", caption="Hi", http=invalid_json)

    network = FakeSession(post=[ConnectionError(f"reset with {TOKEN}")])
    with pytest.raises(PublishError) as excinfo2:
        publish_reel(ready_settings(tmp_path), video_url="https://cdn.example.com/clips/clip-01.mp4", caption="Hi", http=network)
    assert TOKEN not in str(excinfo2.value) and "***" in str(excinfo2.value)


def test_publish_reel_missing_ids_are_errors(tmp_path: Path) -> None:
    no_container = FakeSession(post=[FakeResponse(payload={})])
    with pytest.raises(PublishError, match="container id"):
        publish_reel(ready_settings(tmp_path), video_url="https://cdn.example.com/clips/clip-01.mp4", caption="Hi", http=no_container)

    no_media = FakeSession(
        post=[FakeResponse(payload={"id": "container-1"}), FakeResponse(payload={})],
        get=[FakeResponse(payload={"status_code": "FINISHED"})],
    )
    with pytest.raises(PublishError, match="media id"):
        publish_reel(ready_settings(tmp_path), video_url="https://cdn.example.com/clips/clip-01.mp4", caption="Hi", http=no_media)
