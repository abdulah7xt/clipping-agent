"""Universal campaign intake: read campaign instructions from URLs/files and
collect the authorized assets they point at.

Supported sources (``intake`` CLI command):
  * a local brief file (``.txt``/``.md``/``.yaml``/``.json``) or PDF (``.pdf``);
  * a public web page (HTML is reduced to text);
  * a Google Docs link (exported as plain text through the public export URL);
  * a BloxClips campaign link (``https://footage.bloxclips.com/<slug>``), which
    resolves to the campaign's public JSON manifest of official assets.

Asset collection only downloads files that the campaign itself publishes
(video -> ``footage/``, audio -> ``music/``, image -> ``assets/``). It never
downloads "finished video" example uploads, skips files that already exist with
the expected size, resumes partial files with an HTTP Range request, and
verifies every file size afterwards. Nothing is downloaded unless the campaign
brief confirms authorization (``--rights-holder``) and ``--download-assets`` is
passed.
"""

from __future__ import annotations

import html as html_module
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote, urljoin, urlparse

from .brief import BriefError, CampaignBrief, parse_brief_data, parse_brief_text, slugify
from .config import Settings
from .extract import Transport, extract_requirements
from .onboarding import resolve_campaign_dir
from .util import utc_now

DEFAULT_TIMEOUT = 60
DEFAULT_MAX_ASSETS_BYTES = 2 * 1024**3  # ask before more than 2 GB of new downloads
CHUNK_SIZE = 1024 * 256
USER_AGENT = "clipping-agent/1.0 (campaign intake; authorized assets only)"

MEDIA_KINDS: dict[str, str] = {
    ".mp4": "video", ".mov": "video", ".m4v": "video", ".webm": "video", ".mkv": "video",
    ".mp3": "audio", ".wav": "audio", ".m4a": "audio", ".aac": "audio", ".ogg": "audio",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".gif": "image",
}
ASSET_DIRS = {"video": "footage", "audio": "music", "image": "assets", "other": "assets"}
BLOXCLIPS_FILES_BASE = "https://files.bloxclips.com"
FINISHED_FOLDER_NAMES = {"finished videos", "refs"}


class IntakeError(RuntimeError):
    """Raised when a campaign source cannot be read or assets cannot be collected."""


@dataclass
class SourceDocument:
    origin: str
    kind: str  # web | google-doc | pdf | text | campaign-platform
    text: str = ""
    links: list[str] = field(default_factory=list)
    final_url: str = ""
    content_type: str = ""
    manifest: dict | None = None

    def public_summary(self) -> dict:
        return {
            "origin": self.origin,
            "kind": self.kind,
            "final_url": self.final_url,
            "content_type": self.content_type,
            "text_chars": len(self.text),
            "media_links": len(self.links),
            "campaign_manifest": self.manifest is not None,
        }


@dataclass(frozen=True)
class AssetEntry:
    name: str
    kind: str
    size: int
    url: str
    dest_rel: str


HttpGet = Callable[..., Any]


# --- fetching ----------------------------------------------------------------


def _default_get(url: str, *, timeout: float = DEFAULT_TIMEOUT, headers: dict | None = None, stream: bool = False):
    import requests

    merged = {"User-Agent": USER_AGENT}
    merged.update(headers or {})
    return requests.get(url, timeout=timeout, headers=merged, stream=stream)


def _status(response: Any) -> int:
    return int(getattr(response, "status_code", 0) or 0)


def _header(response: Any, name: str) -> str:
    headers = getattr(response, "headers", {}) or {}
    try:
        value = headers.get(name)
    except AttributeError:
        value = None
    return str(value or "")


def _body_text(response: Any) -> str:
    text = getattr(response, "text", None)
    if text is not None:
        return str(text)
    content = getattr(response, "content", b"") or b""
    return content.decode("utf-8", errors="replace") if isinstance(content, bytes) else str(content)


def _body_bytes(response: Any) -> bytes:
    content = getattr(response, "content", None)
    if isinstance(content, bytes):
        return content
    return _body_text(response).encode("utf-8")


def html_to_text(html: str) -> str:
    """Reduce HTML to readable text (scripts/styles dropped, list items kept)."""
    without = re.sub(r"(?is)<(script|style|noscript|template)[^>]*>.*?</\1>", " ", html or "")
    without = re.sub(r"(?i)<br\s*/?>", "\n", without)
    without = re.sub(r"(?i)<li[^>]*>", "\n- ", without)
    without = re.sub(r"(?i)</(p|div|li|h[1-6]|tr|section|article|header|footer|pre|table)>", "\n", without)
    without = re.sub(r"(?s)<[^>]+>", " ", without)
    text = html_module.unescape(without)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


_HREF_RE = re.compile(r"""(?:href|src|data-src)\s*=\s*["']([^"'#]+)["']""", re.IGNORECASE)


def extract_media_links(html: str, base_url: str) -> list[str]:
    """Absolute links to media files referenced by a page (videos/audio/images)."""
    found: list[str] = []
    for raw in _HREF_RE.findall(html or ""):
        absolute = urljoin(base_url, html_module.unescape(raw.strip()))
        parsed = urlparse(absolute)
        if parsed.scheme not in {"http", "https"}:
            continue
        if Path(unquote(parsed.path)).suffix.lower() not in MEDIA_KINDS:
            continue
        if absolute not in found:
            found.append(absolute)
    return found


def google_docs_export_url(url: str) -> str | None:
    """Public plain-text export URL for a Google Docs document link, if it is one."""
    parsed = urlparse(url)
    if parsed.netloc.lower() not in {"docs.google.com", "docs.googleusercontent.com"}:
        return None
    match = re.search(r"/document/(?:u/\d+/)?d/([A-Za-z0-9_-]{10,})", parsed.path)
    if not match:
        return None
    return f"https://docs.google.com/document/d/{match.group(1)}/export?format=txt"


def bloxclips_campaign_slug(url: str) -> str | None:
    """Campaign slug for a BloxClips footage link (same rule as the site)."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host != "footage.bloxclips.com" and not host.endswith(".bloxclips.com"):
        return None
    first = unquote(parsed.path).strip("/").split("/")[0] if parsed.path.strip("/") else ""
    return slugify(first) if first else None


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - pypdf is a declared dependency
        raise IntakeError("PDF intake needs the 'pypdf' package: pip install pypdf") from exc
    import io

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise IntakeError("this PDF is encrypted; export an unlocked copy and try again")
        pages = [page.extract_text() or "" for page in reader.pages]
    except IntakeError:
        raise
    except Exception as exc:  # noqa: BLE001 - malformed PDFs raise many exception types
        raise IntakeError(f"could not read the PDF: {exc}") from exc
    text = "\n".join(pages).strip()
    if not text:
        raise IntakeError("the PDF contains no extractable text (is it a scan?); export it as text and retry")
    return text


def _request(url: str, get: HttpGet, timeout: float):
    try:
        response = get(url, timeout=timeout)
    except IntakeError:
        raise
    except Exception as exc:  # noqa: BLE001 - network libraries raise various errors
        raise IntakeError(f"could not fetch {url}: {exc}") from exc
    status = _status(response)
    if status in {401, 403}:
        raise IntakeError(
            f"{url} requires login or permission (HTTP {status}). Open it in a browser, "
            "or export/publish it and pass the downloaded file or a public link."
        )
    if status == 404:
        raise IntakeError(f"{url} was not found (HTTP 404). Check the link.")
    if status >= 400:
        raise IntakeError(f"could not fetch {url}: HTTP {status}")
    return response


def _campaign_platform_document(url: str, slug: str, get: HttpGet, timeout: float) -> SourceDocument:
    manifest_url = f"{BLOXCLIPS_FILES_BASE}/camp/{slug}.json"
    response = _request(manifest_url, get, timeout)
    try:
        manifest = json.loads(_body_text(response))
    except json.JSONDecodeError as exc:
        raise IntakeError(f"the campaign manifest at {manifest_url} is not valid JSON") from exc
    if not isinstance(manifest, dict) or "files" not in manifest:
        raise IntakeError(f"the campaign manifest at {manifest_url} has an unexpected format")
    return SourceDocument(
        origin=url,
        kind="campaign-platform",
        text="",
        final_url=manifest_url,
        content_type="application/json",
        manifest=manifest,
    )


def fetch_source(
    target: str | Path,
    *,
    get: HttpGet | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> SourceDocument:
    """Read a campaign source: local file, web page, Google Doc, PDF or BloxClips link."""
    getter = get or _default_get
    raw = str(target).strip()
    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"}:
        slug = bloxclips_campaign_slug(raw)
        if slug:
            return _campaign_platform_document(raw, slug, getter, timeout)
        export_url = google_docs_export_url(raw)
        url = export_url or raw
        response = _request(url, getter, timeout)
        content_type = _header(response, "Content-Type").lower()
        final_url = str(getattr(response, "url", "") or url)
        if "application/pdf" in content_type or url.lower().endswith(".pdf"):
            return SourceDocument(
                origin=raw, kind="pdf", text=_pdf_text(_body_bytes(response)),
                final_url=final_url, content_type=content_type or "application/pdf",
            )
        body = _body_text(response)
        if "html" in content_type or "<html" in body[:500].lower():
            return SourceDocument(
                origin=raw,
                kind="google-doc" if export_url else "web",
                text=html_to_text(body),
                links=extract_media_links(body, final_url),
                final_url=final_url,
                content_type=content_type or "text/html",
            )
        return SourceDocument(
            origin=raw, kind="google-doc" if export_url else "web", text=body,
            final_url=final_url, content_type=content_type or "text/plain",
        )

    path = Path(raw).expanduser()
    if not path.is_file():
        raise IntakeError(f"campaign source not found: {path}")
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return SourceDocument(
            origin=str(path), kind="pdf", text=_pdf_text(path.read_bytes()),
            final_url=str(path.resolve()), content_type="application/pdf",
        )
    if suffix in {".html", ".htm"}:
        body = path.read_text(encoding="utf-8-sig", errors="replace")
        return SourceDocument(
            origin=str(path), kind="web", text=html_to_text(body),
            links=extract_media_links(body, path.resolve().as_uri()),
            final_url=str(path.resolve()), content_type="text/html",
        )
    if suffix in {".txt", ".md", ".markdown", ".yaml", ".yml", ".json"}:
        return SourceDocument(
            origin=str(path), kind="text", text=path.read_text(encoding="utf-8-sig", errors="replace"),
            final_url=str(path.resolve()), content_type="text/plain",
        )
    raise IntakeError(
        f"unsupported campaign source type {suffix or '(none)'}: {path} "
        "(use .txt, .md, .yaml, .json, .html or .pdf)"
    )


# --- assets ------------------------------------------------------------------


def _folder_chain(folders: dict[str, dict], folder_id: str) -> tuple[list[str], list[str]]:
    names: list[str] = []
    ids: list[str] = []
    current = folder_id
    while current in folders and folders[current].get("parent") is not None:
        names.append(str(folders[current].get("name") or ""))
        ids.append(current)
        current = folders[current]["parent"]
    return list(reversed(names)), list(reversed(ids))


def manifest_assets(manifest: dict) -> list[AssetEntry]:
    """Official campaign files from a BloxClips-style manifest (example uploads excluded)."""
    folders = {str(f.get("id")): f for f in manifest.get("folders") or [] if isinstance(f, dict)}
    entries: list[AssetEntry] = []
    for item in manifest.get("files") or []:
        if not isinstance(item, dict):
            continue
        names, ids = _folder_chain(folders, str(item.get("folder") or ""))
        if any(name.casefold() in FINISHED_FOLDER_NAMES for name in names) or "refs" in ids:
            continue
        name = str(item.get("name") or "").strip()
        key = str(item.get("url") or "").strip()
        if not name or not key:
            continue
        suffix = Path(name).suffix.lower()
        kind = MEDIA_KINDS.get(suffix) or str(item.get("kind") or "other")
        url = BLOXCLIPS_FILES_BASE + "/" + "/".join(quote(segment) for segment in key.split("/"))
        dest = Path(ASSET_DIRS.get(kind, "assets"), *names, name)
        entries.append(AssetEntry(name=name, kind=kind, size=int(item.get("size") or 0), url=url, dest_rel=dest.as_posix()))
    return entries


def link_assets(links: list[str]) -> list[AssetEntry]:
    """Asset entries for media links found on a web page (no folder structure)."""
    entries: list[AssetEntry] = []
    seen: set[str] = set()
    for url in links:
        parsed = urlparse(url)
        name = Path(unquote(parsed.path)).name or "asset"
        if url in seen or not name:
            continue
        seen.add(url)
        kind = MEDIA_KINDS.get(Path(name).suffix.lower(), "other")
        entries.append(
            AssetEntry(name=name, kind=kind, size=0, url=url, dest_rel=Path(ASSET_DIRS.get(kind, "assets"), name).as_posix())
        )
    return entries


def _stream_to_file(response: Any, path: Path, mode: str) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    iter_content = getattr(response, "iter_content", None)
    with path.open(mode + "b") as handle:
        if callable(iter_content):
            for chunk in iter_content(chunk_size=CHUNK_SIZE):
                if chunk:
                    handle.write(chunk)
                    written += len(chunk)
        else:
            data = _body_bytes(response)
            handle.write(data)
            written += len(data)
    return written


def download_assets(
    entries: list[AssetEntry],
    campaign_dir: str | Path,
    *,
    get: HttpGet | None = None,
    yes: bool = False,
    max_total_bytes: int | None = DEFAULT_MAX_ASSETS_BYTES,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """Download asset entries into the campaign folder, resuming and verifying sizes."""
    getter = get or _default_get
    root = Path(campaign_dir)
    pending: list[AssetEntry] = []
    skipped: list[dict] = []
    for entry in entries:
        dest = root / entry.dest_rel
        if dest.is_file() and (entry.size <= 0 or dest.stat().st_size == entry.size):
            skipped.append({"path": entry.dest_rel, "size": dest.stat().st_size})
        else:
            pending.append(entry)
    pending_total = sum(entry.size for entry in pending)
    if max_total_bytes is not None and pending_total > max_total_bytes and not yes:
        raise IntakeError(
            f"{len(pending)} asset(s) totalling {pending_total / 1e9:.2f} GB still need downloading, "
            f"above the {max_total_bytes / 1e9:g} GB limit. Re-run with --yes (or --max-assets-gb) to confirm."
        )

    downloaded: list[dict] = []
    failed: list[dict] = []
    for entry in pending:
        dest = root / entry.dest_rel
        existing = dest.stat().st_size if dest.is_file() else 0
        if entry.size and existing >= entry.size:
            dest.unlink(missing_ok=True)
            existing = 0
        headers = {"Range": f"bytes={existing}-"} if existing else {}
        try:
            response = getter(entry.url, timeout=timeout, headers=headers, stream=True)
        except Exception as exc:  # noqa: BLE001 - network libraries raise various errors
            failed.append({"path": entry.dest_rel, "error": str(exc)[:200]})
            continue
        status = _status(response)
        if status == 416:  # requested range past the end: the file is already complete
            if entry.size and existing == entry.size:
                skipped.append({"path": entry.dest_rel, "size": existing})
                continue
            failed.append({"path": entry.dest_rel, "error": "HTTP 416 for a partial file; delete it and retry"})
            continue
        if status >= 400:
            failed.append({"path": entry.dest_rel, "error": f"HTTP {status}"})
            continue
        append = bool(existing) and status == 206
        written = _stream_to_file(response, dest, "a" if append else "w")
        final_size = dest.stat().st_size if dest.is_file() else 0
        if entry.size and final_size != entry.size:
            failed.append(
                {"path": entry.dest_rel, "error": f"size mismatch: got {final_size}, expected {entry.size}"}
            )
            continue
        downloaded.append({"path": entry.dest_rel, "size": final_size, "resumed": append, "written": written})
    return {"downloaded": downloaded, "skipped": skipped, "failed": failed, "pending_bytes": pending_total}


# --- campaign creation -------------------------------------------------------


def _guess_title(doc: SourceDocument) -> str:
    for line in doc.text.splitlines():
        cleaned = line.strip().lstrip("#").strip()
        if cleaned:
            return cleaned[:80]
    if doc.manifest is not None:
        site = doc.manifest.get("site") or {}
        if site.get("campaign"):
            return str(site["campaign"])
    parsed = urlparse(doc.origin)
    if parsed.scheme:
        segment = unquote(parsed.path).strip("/").split("/")[-1] or parsed.netloc
        return segment
    return Path(doc.origin).stem


def intake_campaign(
    settings: Settings,
    target: str | Path,
    *,
    campaign: str | None = None,
    title: str | None = None,
    rights_holder: str = "",
    phrases: list[str] | None = None,
    banned: list[str] | None = None,
    onscreen: list[str] | None = None,
    hashtags: list[str] | None = None,
    mentions: list[str] | None = None,
    allowed_channels: list[str] | None = None,
    prohibited_uses: list[str] | None = None,
    intended_use: str | None = None,
    clips: int | None = None,
    duration_min: float | None = None,
    duration_max: float | None = None,
    aspect_ratio: str | None = None,
    download: bool = False,
    yes: bool = False,
    max_assets_bytes: int | None = DEFAULT_MAX_ASSETS_BYTES,
    force: bool = False,
    get: HttpGet | None = None,
    use_llm: bool = True,
    transport: Transport | None = None,
) -> dict:
    """Fetch a campaign source, write ``brief.yaml`` and optionally its assets."""
    doc = fetch_source(target, get=get)
    extraction: dict = {"fields": {}, "source": "none", "warnings": [], "dropped": []}
    if use_llm and doc.text.strip():
        extraction = extract_requirements(doc.text, settings, transport=transport)
    guessed_title = (title or "").strip() or _guess_title(doc)
    if not guessed_title:
        raise IntakeError("could not determine a campaign title; pass --title")
    campaign_dir = resolve_campaign_dir(settings, campaign or slugify(guessed_title))
    brief_path = campaign_dir / "brief.yaml"
    if brief_path.exists() and not force:
        raise IntakeError(
            f"a brief already exists at {brief_path}; choose another --campaign name or pass --force"
        )

    text = doc.text
    if text.strip() and not re.search(r"(?im)^\s*title\s*:", text):
        text = f"Title: {guessed_title}\n{text}"
    try:
        brief: CampaignBrief = parse_brief_text(text) if text.strip() else parse_brief_text(f"Title: {guessed_title}")
    except BriefError as exc:
        raise IntakeError(f"could not turn the campaign source into a brief: {exc}") from exc

    data = brief.model_dump(by_alias=True)
    data["campaign_id"] = slugify(campaign or guessed_title)
    data["title"] = guessed_title
    extracted = extraction.get("fields") or {}
    for key in ("mandatory_phrases", "banned_phrases", "onscreen_phrases", "hashtags", "mentions"):
        if extracted.get(key):
            data[key] = list(dict.fromkeys(list(data.get(key) or []) + extracted[key]))
    if extracted.get("description") and not str(data.get("description") or "").strip():
        data["description"] = extracted["description"]
    if extracted.get("tone"):
        data.setdefault("caption", {})["tone"] = extracted["tone"]
    if extracted.get("aspect_ratio"):
        data["aspect_ratio"] = extracted["aspect_ratio"]
    if phrases:
        data["mandatory_phrases"] = list(dict.fromkeys(list(data.get("mandatory_phrases") or []) + phrases))
    if banned:
        data["banned_phrases"] = list(dict.fromkeys(list(data.get("banned_phrases") or []) + banned))
    if onscreen:
        data["onscreen_phrases"] = list(dict.fromkeys(list(data.get("onscreen_phrases") or []) + onscreen))
    if hashtags:
        data["hashtags"] = list(dict.fromkeys(list(data.get("hashtags") or []) + hashtags))
    if mentions:
        data["mentions"] = list(dict.fromkeys(list(data.get("mentions") or []) + mentions))
    if clips is not None:
        data.setdefault("selection", {})["clip_count"] = int(clips)
    if duration_min is not None:
        data.setdefault("duration", {})["min"] = float(duration_min)
    if duration_max is not None:
        data.setdefault("duration", {})["max"] = float(duration_max)
    if aspect_ratio:
        data["aspect_ratio"] = aspect_ratio
    footage = data.setdefault("footage", {})
    if not footage.get("allowed_dirs"):
        footage["allowed_dirs"] = ["footage"]
    if rights_holder.strip():
        footage["authorization"] = {
            "confirmed": True,
            "rights_holder": rights_holder.strip(),
            "note": f"Authorization supplied during intake on {utc_now()[:10]}.",
        }
    usage = footage.setdefault("usage_rules", {})
    if extracted.get("intended_use") and not usage.get("intended_use"):
        usage["intended_use"] = extracted["intended_use"]
    if extracted.get("allowed_channels"):
        usage["allowed_channels"] = list(
            dict.fromkeys(list(usage.get("allowed_channels") or []) + extracted["allowed_channels"])
        )
    if extracted.get("prohibited_uses"):
        usage["prohibited_uses"] = list(
            dict.fromkeys(list(usage.get("prohibited_uses") or []) + extracted["prohibited_uses"])
        )
    if allowed_channels:
        usage["allowed_channels"] = list(dict.fromkeys(allowed_channels))
    if prohibited_uses:
        usage["prohibited_uses"] = list(dict.fromkeys(prohibited_uses))
    if intended_use:
        usage["intended_use"] = intended_use
    final_brief = parse_brief_data(data)

    campaign_dir.mkdir(parents=True, exist_ok=True)
    source_note = f"# Campaign source: {doc.origin}\n# Fetched: {utc_now()}\n\n"
    if doc.manifest is not None:
        (campaign_dir / "source_manifest.json").write_text(
            json.dumps(doc.manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    elif doc.text.strip():
        (campaign_dir / "source.md").write_text(source_note + doc.text, encoding="utf-8")
    import yaml

    brief_path.write_text(
        "# Campaign brief generated by `python -m clipagent intake`.\n"
        "# Edit any value, then run: python -m clipagent run <this file>\n"
        + yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    entries = manifest_assets(doc.manifest) if doc.manifest is not None else link_assets(doc.links)
    assets: dict = {
        "available": len(entries),
        "total_bytes": sum(entry.size for entry in entries),
        "downloaded": [],
        "skipped": [],
        "failed": [],
    }
    if download:
        if not final_brief.footage.authorization.is_authorized():
            raise IntakeError(
                "asset download needs confirmed authorization: pass --rights-holder \"Name\" "
                "(your statement that you may use the campaign assets)"
            )
        assets.update(
            download_assets(entries, campaign_dir, get=get, yes=yes, max_total_bytes=max_assets_bytes)
        )
    return {
        "campaign_dir": str(campaign_dir),
        "brief_path": str(brief_path),
        "brief": final_brief,
        "source": doc.public_summary(),
        "extraction": {
            "source": extraction.get("source", "none"),
            "applied": sorted((extraction.get("fields") or {}).keys()),
            "dropped": list(extraction.get("dropped") or []),
            "warnings": list(extraction.get("warnings") or []),
        },
        "assets": assets,
        "asset_entries": entries,
    }
