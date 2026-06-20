#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "requests>=2.31.0",
# ]
# ///
"""
Fetch an X (Twitter) post via the fxtwitter API and write a raw markdown
record into 00_Raw/Sources/Web_Posts/ of the llm-wiki-vault.

Inputs:
  - A status URL: https://x.com/<user>/status/<id>
                  https://twitter.com/<user>/status/<id>
    (trailing ?s=20 / ?t=... query params are stripped)
  - A bare 19+ digit numeric status ID.
  - A bare @handle or https://x.com/<handle> — fails loudly because
    fxtwitter has no public "latest tweet for handle" endpoint that works
    anonymously. The caller should ask the user for a specific status URL.

No API key. No proxy required. HTTP_PROXY/HTTPS_PROXY env vars are honored
if set.

Output:
  Writes <vault>/00_Raw/Sources/Web_Posts/<sanitized-title>.md and prints
  a JSON summary to stdout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import requests


FX_API = "https://api.fxtwitter.com"

# fxtwitter accepts /<anything>/status/<id> — the username segment isn't
# validated, so we can use a placeholder when we only have a status ID.
STATUS_ID_RE = re.compile(r"^\d{15,25}$")


# ---------- Input parsing -----------------------------------------------------


def parse_target(s: str) -> dict:
    """
    Resolve the input string into a structured target.

    Returns one of:
      {"kind": "status", "screen_name": str|None, "status_id": str}
      {"kind": "handle", "screen_name": str}
      {"kind": "unknown"}
    """
    s = s.strip()

    if STATUS_ID_RE.match(s):
        return {"kind": "status", "screen_name": None, "status_id": s}

    # Strip a leading @ for bare-handle inputs.
    if s.startswith("@") and "/" not in s and " " not in s:
        return {"kind": "handle", "screen_name": s[1:]}

    try:
        u = urllib.parse.urlparse(s)
    except ValueError:
        return {"kind": "unknown"}

    host = (u.netloc or "").lower()
    if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com",
                "mobile.twitter.com", "fxtwitter.com", "vxtwitter.com",
                "fixupx.com", "nitter.net"}:
        parts = [p for p in u.path.split("/") if p]
        # /<user>/status/<id>[/photo/N]
        if len(parts) >= 3 and parts[1] in {"status", "statuses"} and STATUS_ID_RE.match(parts[2]):
            return {"kind": "status", "screen_name": parts[0], "status_id": parts[2]}
        # /i/status/<id> — used by some link-share flows
        if len(parts) >= 3 and parts[0] == "i" and parts[1] == "status" and STATUS_ID_RE.match(parts[2]):
            return {"kind": "status", "screen_name": None, "status_id": parts[2]}
        # /<user> with no further segments → handle
        if len(parts) == 1 and parts[0] and not parts[0].startswith("i"):
            return {"kind": "handle", "screen_name": parts[0].lstrip("@")}

    return {"kind": "unknown"}


# ---------- HTTP plumbing -----------------------------------------------------


def build_proxies(proxy: Optional[str]) -> Optional[dict]:
    if proxy:
        return {"http": proxy, "https": proxy}
    http = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    https = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if http or https:
        return {"http": http or https, "https": https or http}
    return None


def fetch_tweet(status_id: str, screen_name: Optional[str], proxies: Optional[dict]) -> dict:
    """Hit api.fxtwitter.com and return the inner `tweet` object."""
    # fxtwitter is tolerant of the screen_name segment — use a placeholder
    # when we only have a status ID.
    handle = screen_name or "i"
    url = f"{FX_API}/{handle}/status/{status_id}"
    r = requests.get(
        url,
        proxies=proxies,
        timeout=30,
        headers={"User-Agent": "llm-wiki-vault/fetch-x-post"},
    )
    if r.status_code != 200:
        raise RuntimeError(
            f"fxtwitter returned HTTP {r.status_code} for {url}: {r.text[:400]}"
        )
    payload = r.json()
    tweet = payload.get("tweet")
    if not tweet:
        raise RuntimeError(
            f"fxtwitter returned no `tweet` object: {json.dumps(payload)[:400]}"
        )
    return tweet


# ---------- URL facet expansion -----------------------------------------------


def expand_facets(raw_text: str, facets: list[dict]) -> str:
    """
    Replace each t.co short URL in `raw_text` with its real destination.

    fxtwitter exposes a `raw_text` block whose text contains t.co links and
    a `facets` array that maps `[start, end]` index ranges to either the
    `replacement` (real URL) or `display` text. We splice in the
    `replacement` so the saved capture preserves the destination URL —
    t.co links rot once the tweet is deleted and are visually noisy.
    """
    if not facets:
        return raw_text

    # Sort by start index so we can splice front-to-back.
    sorted_facets = sorted(
        (f for f in facets if f.get("type") == "url" and f.get("indices")),
        key=lambda f: f["indices"][0],
    )

    out_parts: list[str] = []
    cursor = 0
    for f in sorted_facets:
        start, end = f["indices"][0], f["indices"][1]
        # fxtwitter uses character indices into raw_text — same units we read.
        if start < cursor:
            continue  # overlap; skip
        out_parts.append(raw_text[cursor:start])
        replacement = f.get("replacement") or f.get("display") or raw_text[start:end]
        out_parts.append(replacement)
        cursor = end
    out_parts.append(raw_text[cursor:])
    return "".join(out_parts)


# ---------- Formatting helpers ------------------------------------------------


def sanitize_filename(text: str) -> str:
    """Filename hygiene that mirrors the existing Web_Posts convention."""
    out = text.replace(":", " -")
    out = re.sub(r'[\\/?*<>|"\n\r\t]+', "", out)
    out = re.sub(r"\s+", " ", out).strip()
    out = out.rstrip(". ")
    if len(out) > 180:
        out = out[:180].rstrip()
    return out or "untitled"


_URL_IN_TEXT_RE = re.compile(r"https?://\S+")
_SENTENCE_END_RE = re.compile(r"[.!?]")


def derive_theme(text: str, article_title: Optional[str] = None,
                 max_words: int = 12, max_chars: int = 100) -> str:
    """
    Produce a short, filename-safe theme from the tweet text.

    Priority:
      1. If the post is itself an X article, use the article title verbatim.
      2. Else: take the first sentence (cut at . ! ?) if it fits in
         max_chars; otherwise take the first `max_words` words.

    This stays simple on purpose. The agent's post-processing step is the
    one that produces a great title — the SKILL.md explicitly permits
    renaming the raw+processed pair after synthesis. The heuristic just
    needs to keep the file findable in the meantime.
    """
    if article_title:
        return article_title.strip()

    cleaned = _URL_IN_TEXT_RE.sub("", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return "untitled"

    # Prefer a sentence boundary if one falls within max_chars.
    m = _SENTENCE_END_RE.search(cleaned[: max_chars + 1])
    if m and m.end() <= max_chars:
        candidate = cleaned[: m.start()].strip()
        if len(candidate.split()) >= 4:
            return _trim_punct(candidate)

    words = cleaned.split(" ")
    theme = " ".join(words[:max_words])
    if len(theme) > max_chars:
        theme = theme[:max_chars].rstrip()
        # Drop the trailing partial word so we don't end mid-word.
        if " " in theme:
            theme = theme.rsplit(" ", 1)[0]
    return _trim_punct(theme)


def _trim_punct(s: str) -> str:
    """Strip trailing dangling punctuation that reads badly in a filename."""
    return s.rstrip(" ,;:-—–")


def render_engagement(t: dict) -> str:
    parts = []
    for key, label in [
        ("likes", "likes"),
        ("retweets", "reposts"),
        ("bookmarks", "bookmarks"),
        ("views", "views"),
    ]:
        if t.get(key) is not None:
            parts.append(f"{t[key]} {label}")
    return ", ".join(parts)


def extract_media(t: dict) -> list[dict]:
    """Flatten fxtwitter's media object into a list of {type, url} dicts."""
    media = t.get("media") or {}
    out: list[dict] = []
    if not isinstance(media, dict):
        return out
    for key in ("photos", "videos", "gifs", "all"):
        items = media.get(key) or []
        if not isinstance(items, list):
            continue
        for m in items:
            url = m.get("url") or m.get("thumbnail_url")
            mtype = m.get("type") or key.rstrip("s")
            if url:
                out.append({"type": mtype, "url": url})
    # Dedup while preserving order.
    seen = set()
    dedup: list[dict] = []
    for m in out:
        if m["url"] in seen:
            continue
        seen.add(m["url"])
        dedup.append(m)
    return dedup


def escape_yaml(s: str) -> str:
    """Escape a string for use inside double-quoted YAML."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


# ---------- Markdown rendering ------------------------------------------------


def render_tweet_body(t: dict) -> tuple[str, str]:
    """
    Return (full_text_for_body, raw_text_for_hash).

    `full_text_for_body` is the human-readable text with t.co expanded.
    `raw_text_for_hash` is the verbatim raw_text — used for the sha256 so
    re-runs against the same tweet ID produce a stable hash.
    """
    raw_block = t.get("raw_text") or {}
    raw_text = raw_block.get("text") or t.get("text") or ""
    facets = raw_block.get("facets") or []
    body = expand_facets(raw_text, facets) if facets else (t.get("text") or raw_text)
    return body, raw_text


def render_markdown(t: dict, include_thread_parent: Optional[dict]) -> tuple[str, str, dict]:
    """
    Render the full markdown file content.

    Returns (markdown_text, filename, summary_dict) where summary_dict
    contains the fields the script prints to stdout on success.
    """
    author = t.get("author") or {}
    screen_name = author.get("screen_name") or ""
    display_name = author.get("name") or screen_name or "Unknown"
    status_id = str(t.get("id") or "")
    url = t.get("url") or f"https://x.com/{screen_name}/status/{status_id}"
    posted = t.get("created_at") or ""
    lang = t.get("lang") or ""
    is_note = bool(t.get("is_note_tweet"))

    body_text, raw_text = render_tweet_body(t)
    sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    ingested = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    engagement = render_engagement(t)
    media = extract_media(t)

    quote = t.get("quote") or {}
    has_quote = bool(quote)
    quoted_url = quote.get("url", "") if has_quote else ""
    quoted_id = str(quote.get("id", "")) if has_quote else ""

    source_type = "x_thread" if include_thread_parent else "x_post"

    # If the post itself is an X article (rare for typical tweets), prefer
    # the article's title — that matches the existing wiki convention.
    main_article = t.get("article") if isinstance(t.get("article"), dict) else None
    article_title = main_article.get("title") if main_article else None

    theme = derive_theme(body_text, article_title=article_title)
    filename_stem = sanitize_filename(f"{display_name} - {theme}")
    filename = f"{filename_stem}.md"

    # ---- frontmatter -------------------------------------------------------
    fm_lines = [
        "---",
        f'source_url: "{url}"',
        f'ingested: "{ingested}"',
        f'sha256: "{sha}"',
        f'source_type: "{source_type}"',
        f'author: "{escape_yaml(display_name)} (@{screen_name})"',
        'platform: "X"',
        f'posted: "{escape_yaml(posted)}"',
        f'tweet_id: "{status_id}"',
        f'engagement: "{escape_yaml(engagement)}"',
        f'lang: "{escape_yaml(lang)}"',
        f"is_note_tweet: {str(is_note).lower()}",
        f'quoted_tweet_url: "{quoted_url}"',
        f'quoted_tweet_id: "{quoted_id}"',
        "---",
    ]

    # ---- body --------------------------------------------------------------
    cover_image = ""
    # If the post has a primary photo, the first media URL is a fine cover.
    if media and media[0]["type"] in {"photo", "image"}:
        cover_image = media[0]["url"]

    header_lines = [
        f"# {theme}",
        "",
        f"- Source URL: {url}",
        f"- Author: {display_name} (@{screen_name})",
        f"- Posted: {posted}",
        f"- Accessed: {ingested}",
        f"- Tweet ID: {status_id}",
    ]
    if engagement:
        header_lines.append(f"- Engagement at capture: {engagement}")
    if lang:
        header_lines.append(f"- Language: {lang}")
    if cover_image:
        header_lines.append(f"- Cover image: {cover_image}")

    header_lines.extend([
        "",
        "> Raw capture via fxtwitter API. t.co short links are expanded "
        "using the API's `facets` array so the saved text preserves the "
        "real destination URLs.",
        "",
        "---",
        "",
        body_text.rstrip(),
        "",
    ])

    # Quoted tweet section
    if has_quote:
        q_author = quote.get("author") or {}
        q_screen = q_author.get("screen_name") or ""
        q_name = q_author.get("name") or q_screen
        q_raw = quote.get("raw_text") or {}
        q_text_raw = q_raw.get("text") or quote.get("text") or ""
        q_facets = q_raw.get("facets") or []
        q_text = expand_facets(q_text_raw, q_facets) if q_facets else q_text_raw

        q_article = quote.get("article") if isinstance(quote.get("article"), dict) else None
        # A bare-t.co quote with an article block means the quoted tweet is
        # an article-share with no comment body; the article URL is what we
        # actually want in the body.
        is_bare_tco = bool(re.fullmatch(r"\s*https?://t\.co/\S+\s*", q_text or ""))

        header_lines.extend([
            "## Quoted tweet",
            "",
            f"> Cited: {quote.get('url', '')}",
            f"> Author: {q_name} (@{q_screen})",
            f"> Posted: {quote.get('created_at', '')}",
            "",
        ])

        if q_article:
            art_id = q_article.get("id") or ""
            art_url = f"https://x.com/i/article/{art_id}" if art_id else ""
            preview = (q_article.get("preview_text") or "").strip()
            preview_snippet = preview[:300] + ("…" if len(preview) > 300 else "")
            header_lines.extend([
                f"- Quoted post is an X article: **{q_article.get('title', '')}**",
                f"- Article URL: {art_url}" if art_url else "",
                f"- Article modified at: {q_article.get('modified_at', '')}",
                "",
            ])
            if preview_snippet:
                header_lines.extend([
                    "Article preview:",
                    "",
                    f"> {preview_snippet}",
                    "",
                ])
            # Only include the bare t.co line if there's no article — it's redundant otherwise.
            if not is_bare_tco and q_text:
                header_lines.extend([q_text.rstrip(), ""])
        else:
            header_lines.extend([
                q_text.rstrip() if q_text else "_(quoted tweet has no text body — likely a link-only quote with media)_",
                "",
            ])
        # Drop any blank entries the conditional URL line might have produced.
        header_lines[:] = [ln for ln in header_lines if ln is not None]

    # Thread parent (only when --include-thread surfaces one)
    if include_thread_parent:
        p_author = include_thread_parent.get("author") or {}
        p_text_block = include_thread_parent.get("raw_text") or {}
        p_text = expand_facets(
            p_text_block.get("text") or include_thread_parent.get("text") or "",
            p_text_block.get("facets") or [],
        )
        header_lines.extend([
            "## Replying to (thread parent)",
            "",
            f"> Parent: {include_thread_parent.get('url', '')}",
            f"> Author: {p_author.get('name', '')} (@{p_author.get('screen_name', '')})",
            "",
            p_text.rstrip(),
            "",
        ])

    # Media section
    if media:
        header_lines.append("## Media")
        header_lines.append("")
        for m in media:
            header_lines.append(f"- {m['type']}: {m['url']}")
        header_lines.append("")

    markdown = "\n".join(fm_lines) + "\n\n" + "\n".join(header_lines)
    summary = {
        "tweet_id": status_id,
        "author": f"{display_name} (@{screen_name})",
        "url": url,
        "has_quote": has_quote,
        "has_media": bool(media),
        "source_type": source_type,
        "filename": filename,
    }
    return markdown, filename, summary


# ---------- Vault helpers -----------------------------------------------------


def find_vault_root(start: Path) -> Path:
    """Walk up from `start` until we find a dir with 00_Raw/ and 10_Wiki/."""
    p = start.resolve()
    for cand in [p, *p.parents]:
        if (cand / "00_Raw").is_dir() and (cand / "10_Wiki").is_dir():
            return cand
    raise RuntimeError(
        f"Could not locate llm-wiki-vault root from {start}. "
        "Pass --vault explicitly or run from inside the vault."
    )


# ---------- Main --------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "target",
        help="X status URL, 19+ digit status ID, or @handle (handle-only fails loudly).",
    )
    ap.add_argument(
        "--vault",
        default=None,
        help="llm-wiki-vault root. Defaults to walking up from cwd.",
    )
    ap.add_argument(
        "--proxy",
        default=None,
        help="Single proxy URL. Falls back to HTTP_PROXY/HTTPS_PROXY env vars.",
    )
    ap.add_argument(
        "--no-write",
        action="store_true",
        help="Print markdown to stdout instead of writing into the vault.",
    )
    ap.add_argument(
        "--include-thread",
        action="store_true",
        help="When the post is a reply, also capture the immediate parent.",
    )
    args = ap.parse_args()

    proxies = build_proxies(args.proxy)

    # 1. Resolve target to a status_id.
    target = parse_target(args.target)
    if target["kind"] == "handle":
        print(
            f"ERROR: handle-only input '@{target['screen_name']}' is not supported. "
            "fxtwitter has no anonymous 'latest tweet' endpoint. "
            "Ask the user to paste a specific status URL "
            f"(open https://x.com/{target['screen_name']} and copy a recent post's link).",
            file=sys.stderr,
        )
        return 2
    if target["kind"] != "status":
        print(
            f"ERROR: could not parse '{args.target}' as a status URL or 19+ digit ID.",
            file=sys.stderr,
        )
        return 2

    # 2. Fetch the tweet.
    print(f"Fetching tweet {target['status_id']}...", file=sys.stderr)
    tweet = fetch_tweet(target["status_id"], target["screen_name"], proxies)

    # 3. Optionally fetch the immediate thread parent.
    parent = None
    if args.include_thread and tweet.get("replying_to_status"):
        parent_id = str(tweet["replying_to_status"])
        try:
            print(f"  also fetching parent {parent_id}...", file=sys.stderr)
            parent = fetch_tweet(parent_id, tweet.get("replying_to"), proxies)
        except Exception as e:
            print(f"WARN: could not fetch thread parent: {e}", file=sys.stderr)

    # 4. Render.
    md, filename, summary = render_markdown(tweet, parent)

    if args.no_write:
        sys.stdout.write(md)
        return 0

    # 5. Write to the vault.
    vault = Path(args.vault).resolve() if args.vault else find_vault_root(Path.cwd())
    out_dir = vault / "00_Raw" / "Sources" / "Web_Posts"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / filename
    if out_path.exists():
        print(f"NOTE: {out_path} already exists; overwriting.", file=sys.stderr)
    out_path.write_text(md, encoding="utf-8")

    summary["path"] = str(out_path)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
