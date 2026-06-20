#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "youtube-transcript-api>=1.0.0",
#     "requests>=2.31.0",
# ]
# ///
"""
Fetch a YouTube video's metadata (via Data API v3) and transcript (via
youtube-transcript-api) and write a raw markdown record into
00_Raw/Sources/YouTube/ of the llm-wiki-vault.

Inputs:
  - A video URL (https://www.youtube.com/watch?v=..., https://youtu.be/...,
    /shorts/..., /embed/...) OR
  - An @handle (e.g. @sequoiacapital) — in which case the channel's most
    recent upload is used.

Required env vars (or CLI flags):
  - YOUTUBE_API_KEY           Data API v3 key (or --api-key)
  - HTTP_PROXY / HTTPS_PROXY  Outbound proxy for the server (or --proxy).
                              Required when running from a region/IP that
                              YouTube routinely rate-limits or blocks.

Output:
  Writes <vault>/00_Raw/Sources/YouTube/<sanitized-title>.md and prints the
  resulting absolute path on stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import requests
from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api.proxies import GenericProxyConfig


YT_DATA_API = "https://www.googleapis.com/youtube/v3"

# Languages tried in order. English first because most channels we ingest are
# English-language; Mandarin variants follow so Sequoia / Chinese-speaker
# interviews still get a hit before we give up.
DEFAULT_LANGS = ["en", "en-US", "en-GB", "zh-Hans", "zh-CN", "zh-Hant", "zh"]


# ---------- URL / handle parsing ----------------------------------------------

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def extract_video_id(url_or_id: str) -> Optional[str]:
    """Return an 11-char YouTube video ID if `url_or_id` is a video reference."""
    s = url_or_id.strip()
    if VIDEO_ID_RE.match(s):
        return s
    try:
        u = urllib.parse.urlparse(s)
    except ValueError:
        return None
    if not u.netloc:
        return None
    host = u.netloc.lower()
    if host.endswith("youtu.be"):
        vid = u.path.lstrip("/").split("/")[0]
        return vid if VIDEO_ID_RE.match(vid) else None
    if "youtube.com" in host or "youtube-nocookie.com" in host:
        qs = urllib.parse.parse_qs(u.query)
        if "v" in qs and VIDEO_ID_RE.match(qs["v"][0]):
            return qs["v"][0]
        # /shorts/<id>, /embed/<id>, /live/<id>
        parts = [p for p in u.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live", "v"}:
            return parts[1] if VIDEO_ID_RE.match(parts[1]) else None
    return None


def extract_handle(s: str) -> Optional[str]:
    """Return a bare handle string (without leading @) if `s` references one."""
    s = s.strip()
    if s.startswith("@") and " " not in s:
        return s[1:]
    # A youtube.com/@handle URL.
    try:
        u = urllib.parse.urlparse(s)
    except ValueError:
        return None
    if u.netloc and "youtube.com" in u.netloc.lower():
        parts = [p for p in u.path.split("/") if p]
        if parts and parts[0].startswith("@"):
            return parts[0][1:]
    return None


# ---------- HTTP plumbing -----------------------------------------------------


def build_proxies(proxy: Optional[str]) -> Optional[dict]:
    """Build a `requests`-style proxies dict from an explicit URL or env vars."""
    if proxy:
        return {"http": proxy, "https": proxy}
    http = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    https = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if http or https:
        return {"http": http or https, "https": https or http}
    return None


def yt_api_get(path: str, params: dict, api_key: str, proxies: Optional[dict]) -> dict:
    params = dict(params, key=api_key)
    r = requests.get(f"{YT_DATA_API}/{path}", params=params, proxies=proxies, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(
            f"YouTube Data API error {r.status_code} on {path}: {r.text[:400]}"
        )
    return r.json()


# ---------- YouTube Data API v3 lookups ---------------------------------------


def resolve_handle_to_uploads_playlist(
    handle: str, api_key: str, proxies: Optional[dict]
) -> tuple[str, str]:
    """Return (channel_id, uploads_playlist_id) for a given handle (no '@')."""
    data = yt_api_get(
        "channels",
        {"part": "contentDetails,snippet", "forHandle": f"@{handle}"},
        api_key,
        proxies,
    )
    items = data.get("items") or []
    if not items:
        raise RuntimeError(f"No channel found for handle @{handle}")
    ch = items[0]
    return ch["id"], ch["contentDetails"]["relatedPlaylists"]["uploads"]


def latest_video_id_from_playlist(
    playlist_id: str, api_key: str, proxies: Optional[dict]
) -> str:
    data = yt_api_get(
        "playlistItems",
        {"part": "contentDetails,snippet", "playlistId": playlist_id, "maxResults": 1},
        api_key,
        proxies,
    )
    items = data.get("items") or []
    if not items:
        raise RuntimeError(f"Uploads playlist {playlist_id} returned no items")
    return items[0]["contentDetails"]["videoId"]


def fetch_video_metadata(
    video_id: str, api_key: str, proxies: Optional[dict]
) -> dict:
    data = yt_api_get(
        "videos",
        {"part": "snippet,contentDetails", "id": video_id},
        api_key,
        proxies,
    )
    items = data.get("items") or []
    if not items:
        raise RuntimeError(f"No video found with id {video_id}")
    return items[0]


# ---------- Formatting helpers ------------------------------------------------


def iso8601_duration_to_human(s: str) -> str:
    """PT1H2M3S -> 1:02:03 ; PT4M30S -> 4:30 ; PT45S -> 0:45."""
    m = re.fullmatch(
        r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?",
        s or "",
    )
    if not m:
        return s or ""
    h, mn, sec = m.groups()
    h = int(h) if h else 0
    mn = int(mn) if mn else 0
    sec = int(float(sec)) if sec else 0
    if h:
        return f"{h}:{mn:02d}:{sec:02d}"
    return f"{mn}:{sec:02d}"


def sanitize_filename(title: str) -> str:
    """Strip path-hostile characters; preserve readability for Obsidian."""
    # Colon → ' - ' to mirror the existing convention
    # ('Andrej Karpathy: From Vibe Coding...' → 'Andrej Karpathy - From Vibe Coding...')
    out = title.replace(":", " -")
    # Strip the rest of the filesystem-forbidden set.
    out = re.sub(r'[\\/?*<>|"\n\r\t]+', "", out)
    # Collapse runs of whitespace.
    out = re.sub(r"\s+", " ", out).strip()
    # Trailing dots/spaces are illegal on some filesystems.
    out = out.rstrip(". ")
    if len(out) > 180:
        out = out[:180].rstrip()
    return out or "untitled"


def format_seconds(t: float) -> str:
    total = int(t)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


# ---------- Transcript fetch --------------------------------------------------


def fetch_transcript(video_id: str, proxy: Optional[str], languages: list[str]):
    proxy_config = None
    if proxy:
        proxy_config = GenericProxyConfig(http_url=proxy, https_url=proxy)
    else:
        http = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
        https = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        if http or https:
            proxy_config = GenericProxyConfig(
                http_url=http or https, https_url=https or http
            )
    api = YouTubeTranscriptApi(proxy_config=proxy_config) if proxy_config else YouTubeTranscriptApi()
    return api.fetch(video_id, languages=languages)


# ---------- Markdown rendering ------------------------------------------------


def render_markdown(meta_item: dict, transcript, transcript_lang: Optional[str]) -> str:
    snip = meta_item["snippet"]
    cd = meta_item["contentDetails"]
    video_id = meta_item["id"]
    title = snip["title"]
    channel = snip.get("channelTitle", "")
    published = (snip.get("publishedAt") or "")[:10]  # YYYY-MM-DD
    duration = iso8601_duration_to_human(cd.get("duration", ""))
    url = f"https://www.youtube.com/watch?v={video_id}"
    ingested = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Build the transcript body. Each snippet gets a [hh:mm:ss] prefix so
    # downstream agents can build timestamp maps without re-fetching.
    lines: list[str] = []
    if transcript is not None:
        for s in transcript.snippets:
            lines.append(f"[{format_seconds(s.start)}] {s.text}".rstrip())
    transcript_body = "\n".join(lines) if lines else "_(transcript unavailable)_"

    # author_or_speaker is left blank for the ingester to fill in — the Data
    # API has no notion of "speaker", and guessing from the title would be
    # unreliable. Channel name is captured separately.
    fm = (
        "---\n"
        'source_type: "youtube_video"\n'
        f'title: "{escape_yaml(title)}"\n'
        f'source_url: "{url}"\n'
        f'channel: "{escape_yaml(channel)}"\n'
        'author_or_speaker: ""\n'
        f'published: "{published}"\n'
        f'duration: "{duration}"\n'
        f'ingested: "{ingested}"\n'
        f'transcript_language: "{transcript_lang or ""}"\n'
        'raw_content_policy: "Full transcript captured via youtube-transcript-api; preserve verbatim."\n'
        "---\n"
    )

    body = (
        f"# {title}\n\n"
        f"- Video: {url}\n"
        f"- Channel: {channel}\n"
        f"- Published: {published}\n"
        f"- Duration: {duration}\n"
        f"- Ingested: {ingested}\n"
        f"- Transcript language: {transcript_lang or 'unknown'}\n\n"
        "## Transcript\n\n"
        f"{transcript_body}\n"
    )
    return fm + "\n" + body


def escape_yaml(s: str) -> str:
    """Escape a string for use inside double-quoted YAML."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


# ---------- Main --------------------------------------------------------------


def find_vault_root(start: Path) -> Path:
    """Walk up from `start` until we find a directory containing 00_Raw/."""
    p = start.resolve()
    for cand in [p, *p.parents]:
        if (cand / "00_Raw").is_dir() and (cand / "10_Wiki").is_dir():
            return cand
    raise RuntimeError(
        f"Could not locate llm-wiki-vault root from {start}. "
        "Pass --vault explicitly or run from inside the vault."
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "target",
        help="YouTube video URL, 11-char video ID, @handle, or youtube.com/@handle URL",
    )
    ap.add_argument("--api-key", default=os.environ.get("YOUTUBE_API_KEY"))
    ap.add_argument(
        "--proxy",
        default=None,
        help="Single proxy URL (e.g. http://user:pass@host:port). "
        "Falls back to HTTP_PROXY/HTTPS_PROXY env vars.",
    )
    ap.add_argument(
        "--vault",
        default=None,
        help="llm-wiki-vault root. Defaults to walking up from the cwd.",
    )
    ap.add_argument(
        "--languages",
        default=",".join(DEFAULT_LANGS),
        help="Comma-separated language preference list for transcripts.",
    )
    ap.add_argument(
        "--no-write",
        action="store_true",
        help="Print markdown to stdout instead of writing into the vault.",
    )
    ap.add_argument(
        "--allow-no-transcript",
        action="store_true",
        help="Still write the file even if no transcript could be fetched.",
    )
    args = ap.parse_args()

    if not args.api_key:
        print(
            "ERROR: YouTube Data API key required. Set YOUTUBE_API_KEY or pass --api-key.",
            file=sys.stderr,
        )
        return 2

    proxies = build_proxies(args.proxy)
    languages = [s.strip() for s in args.languages.split(",") if s.strip()]

    # 1. Resolve target -> video_id.
    handle = extract_handle(args.target)
    video_id = extract_video_id(args.target)
    if handle and not video_id:
        print(f"Resolving handle @{handle} → latest upload...", file=sys.stderr)
        _, uploads = resolve_handle_to_uploads_playlist(handle, args.api_key, proxies)
        video_id = latest_video_id_from_playlist(uploads, args.api_key, proxies)
        print(f"  → video_id={video_id}", file=sys.stderr)
    elif not video_id:
        print(
            f"ERROR: could not parse '{args.target}' as a video URL/ID or @handle.",
            file=sys.stderr,
        )
        return 2

    # 2. Metadata.
    print(f"Fetching metadata for {video_id}...", file=sys.stderr)
    meta = fetch_video_metadata(video_id, args.api_key, proxies)

    # 3. Transcript (best-effort).
    transcript = None
    transcript_lang: Optional[str] = None
    try:
        print("Fetching transcript...", file=sys.stderr)
        fetched = fetch_transcript(video_id, args.proxy, languages)
        transcript = fetched
        transcript_lang = getattr(fetched, "language_code", None) or getattr(
            fetched, "language", None
        )
    except Exception as e:
        msg = f"Transcript fetch failed: {e}"
        if not args.allow_no_transcript:
            print(f"ERROR: {msg}", file=sys.stderr)
            print(
                "  → Re-run with --allow-no-transcript to write the file anyway,",
                file=sys.stderr,
            )
            print(
                "    or check that the proxy is reachable and the video has captions.",
                file=sys.stderr,
            )
            return 1
        print(f"WARN: {msg}", file=sys.stderr)

    # 4. Render + write.
    md = render_markdown(meta, transcript, transcript_lang)

    if args.no_write:
        sys.stdout.write(md)
        return 0

    vault = Path(args.vault).resolve() if args.vault else find_vault_root(Path.cwd())
    out_dir = vault / "00_Raw" / "Sources" / "YouTube"
    out_dir.mkdir(parents=True, exist_ok=True)
    title = meta["snippet"]["title"]
    out_path = out_dir / f"{sanitize_filename(title)}.md"

    if out_path.exists():
        print(f"NOTE: {out_path} already exists; overwriting.", file=sys.stderr)
    out_path.write_text(md, encoding="utf-8")

    print(json.dumps({
        "path": str(out_path),
        "video_id": video_id,
        "title": title,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "transcript_language": transcript_lang,
        "has_transcript": transcript is not None,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
