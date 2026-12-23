import json
from pathlib import Path

import pytest

from clipagent.brief import load_brief
from clipagent.intake import (
    AssetEntry,
    IntakeError,
    bloxclips_campaign_slug,
    download_assets,
    extract_media_links,
    fetch_source,
    google_docs_export_url,
    html_to_text,
    intake_campaign,
    manifest_assets,
)


class FakeResponse:
    def __init__(self, text="", *, status_code=200, content=None, content_type="text/html; charset=utf-8", url=""):
        self.status_code = status_code
        self.text = text
        self.content = content if content is not None else text.encode("utf-8")
        self.headers = {"Content-Type": content_type}
        self.url = url


class FakeGetter:
    """Records requests and returns queued responses per URL (or one for any URL)."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, timeout=60, headers=None, stream=False):
        self.calls.append({"url": url, "headers": dict(headers or {}), "stream": stream})
        if isinstance(self.responses, dict):
            item = self.responses.get(url)
            if isinstance(item, list):
                return item.pop(0)
            if item is not None:
                return item
            raise AssertionError(f"unexpected request: {url}")
        return self.responses.pop(0)


class FakeStream:
    def __init__(self, chunks, *, status_code=200):
        self._chunks = chunks
        self.status_code = status_code
        self.headers = {}

    def iter_content(self, chunk_size=1024):
        yield from self._chunks


def test_html_to_text_strips_markup_and_keeps_list_items() -> None:
    html = (
        "<html><head><style>x{}</style><script>bad()</script></head>"
        "<body><h1>Campaign &amp; Rules</h1><p>Use only <b>official</b> footage.</p>"
        "<ul><li>Must include: ForgeGUI MCP</li><li>No players hooks</li></ul></body></html>"
    )
    text = html_to_text(html)
    assert "Campaign & Rules" in text
    assert "Use only official footage." in text
    assert "- Must include: ForgeGUI MCP" in text
    assert "bad()" not in text and "x{}" not in text


def test_extract_media_links_finds_only_media() -> None:
    html = (
        '<a href="/assets/gameplay.mp4">v</a><a href="music/track.mp3">m</a>'
        '<a href="page.html">p</a><img src="logo.png"><script src="app.js"></script>'
    )
    links = extract_media_links(html, "https://cdn.example.com/campaign/")
    assert links == [
        "https://cdn.example.com/assets/gameplay.mp4",
        "https://cdn.example.com/campaign/music/track.mp3",
        "https://cdn.example.com/campaign/logo.png",
    ]


def test_google_docs_export_url_normalizes_public_doc_links() -> None:
    assert google_docs_export_url("https://docs.google.com/document/d/abc123DEF456ghi/edit?usp=sharing") == (
        "https://docs.google.com/document/d/abc123DEF456ghi/export?format=txt"
    )
    assert google_docs_export_url("https://docs.google.com/document/u/0/d/abc123DEF456ghi") is not None
    assert google_docs_export_url("https://example.com/document/d/x") is None
    assert google_docs_export_url("https://docs.google.com/spreadsheets/d/x") is None


def test_bloxclips_campaign_slug_matches_the_site_rule() -> None:
    assert bloxclips_campaign_slug("https://footage.bloxclips.com/forgegui-showcase-campaign") == "forgegui-showcase-campaign"
    assert bloxclips_campaign_slug("https://footage.bloxclips.com/ForgeGUI%20Showcase#/videos") == "forgegui-showcase"
    assert bloxclips_campaign_slug("https://footage.bloxclips.com/") is None
    assert bloxclips_campaign_slug("https://example.com/forgegui") is None


def test_fetch_source_reads_local_text_and_html(tmp_path: Path) -> None:
    text_file = tmp_path / "rules.txt"
    text_file.write_text("Title: Local\nMust include: ForgeGUI MCP\n", encoding="utf-8")
    doc = fetch_source(text_file)
    assert doc.kind == "text" and "ForgeGUI MCP" in doc.text

    html_file = tmp_path / "rules.html"
    html_file.write_text('<h1>Rules</h1><a href="https://cdn.example.com/clip.mp4">clip</a>', encoding="utf-8")
    doc = fetch_source(html_file)
    assert doc.kind == "web"
    assert "Rules" in doc.text
    assert doc.links and doc.links[0] == "https://cdn.example.com/clip.mp4"

    with pytest.raises(IntakeError, match="campaign source not found"):
        fetch_source(tmp_path / "missing.txt")
    bad = tmp_path / "data.csv"
    bad.write_text("a,b", encoding="utf-8")
    with pytest.raises(IntakeError, match="unsupported campaign source type"):
        fetch_source(bad)


def test_fetch_source_web_page_and_google_doc_use_public_urls() -> None:
    page = FakeResponse(
        '<html><h1>Spring Campaign</h1><a href="/media/hero.mp4">video</a></html>',
        url="https://brand.example.com/campaign",
    )
    getter = FakeGetter({"https://brand.example.com/campaign": page})
    doc = fetch_source("https://brand.example.com/campaign", get=getter)
    assert doc.kind == "web"
    assert "Spring Campaign" in doc.text
    assert doc.links == ["https://brand.example.com/media/hero.mp4"]
    assert getter.calls[0]["url"] == "https://brand.example.com/campaign"

    doc_response = FakeResponse("Title: Doc Campaign\nMust include: ForgeGUI MCP\n", content_type="text/plain")
    getter = FakeGetter(
        {"https://docs.google.com/document/d/abc123DEF456ghi/export?format=txt": doc_response}
    )
    doc = fetch_source("https://docs.google.com/document/d/abc123DEF456ghi/edit", get=getter)
    assert doc.kind == "google-doc"
    assert "Doc Campaign" in doc.text
    assert getter.calls[0]["url"].endswith("/export?format=txt")


def test_fetch_source_reports_login_required_instead_of_bypassing() -> None:
    getter = FakeGetter({"https://private.example.com/campaign": FakeResponse("", status_code=403)})
    with pytest.raises(IntakeError, match="requires login or permission"):
        fetch_source("https://private.example.com/campaign", get=getter)


def _tiny_pdf(text: str) -> bytes:
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"<</Type /Catalog /Pages 2 0 R>>",
        b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
        b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources <</Font <</F1 5 0 R>>>>>>",
        b"<</Length %d>>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<</Size {len(objects) + 1} /Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_fetch_source_extracts_text_from_pdf(tmp_path: Path) -> None:
    pdf = tmp_path / "campaign.pdf"
    pdf.write_bytes(_tiny_pdf("ForgeGUI MCP rules"))
    doc = fetch_source(pdf)
    assert doc.kind == "pdf"
    assert "ForgeGUI MCP" in doc.text


def test_fetch_source_bloxclips_campaign_resolves_manifest() -> None:
    manifest = {
        "site": {"campaign": "ForgeGUI Showcase Campaign"},
        "folders": [{"id": "root", "name": "Root", "parent": None}],
        "files": [],
        "refs": [],
    }
    response = FakeResponse(json.dumps(manifest), content_type="application/json")
    getter = FakeGetter({"https://files.bloxclips.com/camp/forgegui-showcase-campaign.json": response})
    doc = fetch_source("https://footage.bloxclips.com/forgegui-showcase-campaign", get=getter)
    assert doc.kind == "campaign-platform"
    assert doc.manifest == manifest
    assert getter.calls[0]["url"].endswith("/camp/forgegui-showcase-campaign.json")


def test_manifest_assets_skip_finished_videos_and_map_folders() -> None:
    manifest = {
        "folders": [
            {"id": "root", "name": "Root", "parent": None},
            {"id": "refs", "name": "Finished videos", "parent": "root"},
            {"id": "game", "name": "Gameplay", "parent": "root"},
            {"id": "one", "name": "Game One", "parent": "game"},
            {"id": "music", "name": "Music", "parent": "root"},
        ],
        "files": [
            {"id": "a", "name": "Clip 1.mp4", "folder": "one", "size": 10, "url": "o/aaa/Clip 1.mp4", "kind": "video"},
            {"id": "b", "name": "Song.mp3", "folder": "music", "size": 20, "url": "o/bbb/Song.mp3", "kind": "audio"},
            {"id": "c", "name": "Example.mp4", "folder": "refs", "size": 30, "url": "o/ccc/Example.mp4", "kind": "video"},
        ],
    }
    entries = manifest_assets(manifest)
    by_name = {entry.name: entry for entry in entries}
    assert set(by_name) == {"Clip 1.mp4", "Song.mp3"}
    assert by_name["Clip 1.mp4"].dest_rel == "footage/Gameplay/Game One/Clip 1.mp4"
    assert by_name["Song.mp3"].dest_rel == "music/Music/Song.mp3"
    assert by_name["Clip 1.mp4"].url == "https://files.bloxclips.com/o/aaa/Clip%201.mp4"


def test_download_assets_skips_complete_files_and_resumes_partials(tmp_path: Path) -> None:
    complete = tmp_path / "footage" / "done.mp4"
    complete.parent.mkdir(parents=True)
    complete.write_bytes(b"x" * 8)
    partial = tmp_path / "footage" / "partial.mp4"
    partial.write_bytes(b"y" * 4)

    entries = [
        AssetEntry("done.mp4", "video", 8, "https://files.example/done.mp4", "footage/done.mp4"),
        AssetEntry("partial.mp4", "video", 10, "https://files.example/partial.mp4", "footage/partial.mp4"),
    ]
    getter = FakeGetter(
        {"https://files.example/partial.mp4": FakeStream([b"y" * 6], status_code=206)}
    )
    result = download_assets(entries, tmp_path, get=getter)
    assert [item["path"] for item in result["skipped"]] == ["footage/done.mp4"]
    assert result["failed"] == []
    downloaded = result["downloaded"][0]
    assert downloaded["path"] == "footage/partial.mp4" and downloaded["resumed"] is True
    assert partial.read_bytes() == b"y" * 10
    assert getter.calls[0]["headers"]["Range"] == "bytes=4-"

    # A server that ignores Range restarts the file instead of corrupting it.
    partial.write_bytes(b"y" * 4)
    getter = FakeGetter({"https://files.example/partial.mp4": FakeStream([b"z" * 10], status_code=200)})
    result = download_assets([entries[1]], tmp_path, get=getter)
    assert result["downloaded"][0]["resumed"] is False
    assert partial.read_bytes() == b"z" * 10


def test_download_assets_verifies_sizes_and_requires_confirmation(tmp_path: Path) -> None:
    entry = AssetEntry("big.mp4", "video", 100, "https://files.example/big.mp4", "footage/big.mp4")
    getter = FakeGetter({"https://files.example/big.mp4": FakeStream([b"short"], status_code=200)})
    result = download_assets([entry], tmp_path, get=getter)
    assert result["downloaded"] == []
    assert result["failed"] and "size mismatch" in result["failed"][0]["error"]

    with pytest.raises(IntakeError, match="above the"):
        download_assets([entry], tmp_path, get=getter, max_total_bytes=50)
    # With confirmation the size limit is not applied.
    getter = FakeGetter({"https://files.example/big.mp4": FakeStream([b"a" * 100], status_code=200)})
    result = download_assets([entry], tmp_path, get=getter, max_total_bytes=50, yes=True)
    assert result["downloaded"][0]["size"] == 100


from types import SimpleNamespace


def _fake_settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        campaigns_dir=tmp_path / "campaigns",
        llm_base_url="",
        llm_model="",
        llm_api_key="",
        ollama_base_url="",
        ollama_model="",
        llm_timeout=5.0,
        secret_values=lambda: [],
    )


def test_intake_campaign_writes_brief_source_and_protects_existing(tmp_path: Path) -> None:
    source = tmp_path / "campaign.md"
    source.write_text(
        "Title: Intake Campaign\n"
        "Must include: ForgeGUI MCP\n"
        "Banned phrases: robux\n"
        "Allowed channels: instagram; tiktok\n"
        "Prohibited uses: resale\n"
        "Clips: 2\n",
        encoding="utf-8",
    )
    settings = _fake_settings(tmp_path)
    result = intake_campaign(settings, source, campaign="intake-camp", rights_holder="Studio Nine")
    brief = load_brief(result["brief_path"])
    assert brief.campaign_id == "intake-camp"
    assert brief.mandatory_phrases == ["ForgeGUI MCP"]
    assert brief.banned_phrases == ["robux"]
    assert brief.footage.authorization.is_authorized()
    assert brief.footage.usage_rules.allowed_channels == ["instagram", "tiktok"]
    assert (tmp_path / "campaigns" / "intake-camp" / "source.md").is_file()

    with pytest.raises(IntakeError, match="already exists"):
        intake_campaign(settings, source, campaign="intake-camp", rights_holder="Studio Nine")
    forced = intake_campaign(settings, source, campaign="intake-camp", rights_holder="Studio Nine", force=True)
    assert forced["brief_path"] == result["brief_path"]

    # Downloading assets requires explicit authorization.
    html = tmp_path / "page.html"
    html.write_text('<h1>Page Campaign</h1><a href="clip.mp4">clip</a>', encoding="utf-8")
    with pytest.raises(IntakeError, match="rights-holder"):
        intake_campaign(settings, html, campaign="page-camp", download=True)

class FakeTransport:
    def __init__(self, content):
        self.content = content
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append(url)
        return {"choices": [{"message": {"content": self.content}}]}


def test_intake_campaign_merges_grounded_ai_extraction(tmp_path: Path) -> None:
    source = tmp_path / "brief.txt"
    source.write_text("Title: AI Campaign\nWe showcase ForgeGUI MCP and #ForgeGUI.\n", encoding="utf-8")
    settings = _fake_settings(tmp_path)
    settings.llm_base_url = "http://llm.local/v1"
    settings.llm_model = "fake-model"
    transport = FakeTransport(
        json.dumps(
            {
                "mandatory_phrases": ["ForgeGUI MCP", "Invented Phrase"],
                "hashtags": ["#ForgeGUI", "#MadeUp"],
                "banned_phrases": ["robux"],
                "tone": "playful",
            }
        )
    )
    result = intake_campaign(settings, source, campaign="ai-camp", transport=transport)
    brief = load_brief(result["brief_path"])
    assert "ForgeGUI MCP" in brief.mandatory_phrases
    assert "Invented Phrase" not in brief.mandatory_phrases
    assert brief.hashtags == ["#ForgeGUI"]
    assert brief.banned_phrases == ["robux"]
    assert brief.caption.tone == "playful"
    assert result["extraction"]["source"] == "gateway"
    assert any("Invented Phrase" in item for item in result["extraction"]["dropped"])
    assert len(transport.calls) == 1
