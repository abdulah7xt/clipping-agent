# Release package reproducibility

Date: 2026-12-22
Package: `C:\Users\HP\OneDrive\Desktop\Clipper-Release`
Method: independent re-read of `MANIFEST.sha256`, re-hash of every packaged file,
set comparison against the files actually present, FFprobe of the drafts, and a
read of the publishing-status declaration. The package was NOT modified.

## Results

- Packaged files: 14; manifest SHA-256
  `2a955666d48d0fea279e185ac8730d2a81b8dd34de34002741678f7cfba84e08`.
- Every manifest hash matches the file on disk, and the manifest lists exactly
  the files present (no missing or extra entry).
- The three drafts are byte-identical copies of the same clean master:
  SHA-256 `2b568832c55767cdacc879ee1352d6d4364e9d5051d698555c34c8d379bedca7`
  (1080x1920 H.264 30 fps, 15.000 s, AAC stereo).
- The YouTube Shorts copy remains labeled INTERNAL PREVIEW -
  NOT CAMPAIGN-APPROVED; TikTok and Instagram Reels are the only brief-listed
  destinations.
- `PUBLISHING-STATUS.md` still declares DRAFT ONLY, not published and not
  platform-approved. No publishing status changed.

## Independent verifier

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_release_package.py -q
```

Result: 6 passed, exit 0.

## Limits

- Reusing one master for three destination labels is intentional and is not
  three different creative edits.
- No human playback, OCR or platform upload check was performed.
