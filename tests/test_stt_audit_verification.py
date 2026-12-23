"""Verifies that the STT/variation audit has a matching, honest verification record."""

from __future__ import annotations

import hashlib
from pathlib import Path

from clipagent import transcribe

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "docs" / "stt-variation-audit.md"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _record_text() -> tuple[Path, str]:
    digest = _sha256(AUDIT)
    record = ROOT / "docs" / f"stt-audit-verification-{digest[:8].lower()}.md"
    assert record.is_file(), f"missing hash-addressed verification record {record.name}"
    return record, record.read_text(encoding="utf-8")


def test_record_matches_current_audit_hash_and_size():
    digest = _sha256(AUDIT)
    _, text = _record_text()
    lowered = text.lower()
    assert digest.lower() in lowered
    assert str(AUDIT.stat().st_size) in text
    assert "2026-12-21" in text


def test_record_has_required_sections():
    _, text = _record_text()
    for section in ("## Claim verification", "## Environment checks", "## Not verified", "## Conclusion"):
        assert section in text


def test_record_is_honest_about_the_historical_adoption_hash():
    _, text = _record_text()
    lowered = text.lower()
    assert "d22a5e3d5364f490" in lowered
    assert "cannot be recomputed" in lowered or "cannot be" in lowered


def test_transcribe_backends_match_the_audit_claim():
    assert transcribe.STT_BACKENDS == ("faster_whisper", "whisper")
