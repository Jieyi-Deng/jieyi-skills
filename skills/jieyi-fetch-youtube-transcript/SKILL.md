---
name: jieyi-fetch-youtube-transcript
description: Fetch a YouTube video's title, URL, and full transcript and save it as a raw markdown record in the llm-wiki-vault under 00_Raw/Sources/YouTube/. Trigger this skill whenever the user asks to ingest, save, fetch, download, archive, or "grab the transcript of" a YouTube video — whether they paste a video URL (youtube.com/watch, youtu.be, /shorts, /embed), a bare 11-char video ID, or a channel handle (@something or youtube.com/@something). When only a handle or channel URL is given (no specific video), automatically fetch the channel's most recent upload. Also trigger when the user asks for "the latest video from <channel>", or refers to a YouTube creator and wants the content brought into the wiki. Server-deployed agents must rely on this skill rather than scraping youtube.com directly, because it routes through a configured proxy and the YouTube Data API v3 to avoid RequestBlocked errors.
---

# jieyi-fetch-youtube-transcript

Pull a YouTube video's metadata + full transcript into the wiki vault as an **immutable raw source** under `00_Raw/Sources/YouTube/`. This skill exists because:

1. The agent often runs on a server whose IP YouTube rate-limits — direct scraping fails with `RequestBlocked`. The bundled script routes both metadata and transcript traffic through a configured proxy.
2. Naming and frontmatter for raw YouTube records follow a specific vault convention (see `00_Raw/Sources/YouTube/Andrej Karpathy - From Vibe Coding to Agentic Engineering.md`). Reproducing that by hand is error-prone, so it is delegated to one script.

The script does the rest: resolves `@handle` → channel → uploads playlist → latest videoId, fetches metadata via the YouTube Data API v3, and pulls the transcript via `youtube-transcript-api` (instance API, with `GenericProxyConfig` when a proxy is configured).

## Inputs

The skill accepts any of:

- A full video URL — `https://www.youtube.com/watch?v=...`, `https://youtu.be/...`, `/shorts/<id>`, `/embed/<id>`, `/live/<id>`.
- A bare 11-character video ID.
- A handle — `@sequoiacapital` or `https://www.youtube.com/@sequoiacapital`. With a handle, the channel's **most recent upload** is fetched automatically (uploads playlist → maxResults=1).

## Required configuration

Both must be available before invocation:

| Setting | Env var | CLI override |
| --- | --- | --- |
| YouTube Data API v3 key | `YOUTUBE_API_KEY` | `--api-key` |
| Outbound proxy (server-side only) | `HTTPS_PROXY` / `HTTP_PROXY` | `--proxy` |

The proxy is **mandatory on the server** to avoid `RequestBlocked`. Locally (e.g. macOS dev), it can be omitted. Never paste API keys into chat or commit them — keep them in env vars (per `AGENTS.md` Safety Rules).

## How to invoke

The script supports two equivalent invocations. Prefer `uv run` when available — it auto-installs the inline-declared deps (`youtube-transcript-api`, `requests`).

```bash
# Preferred (uses PEP 723 inline metadata)
uv run llm-wiki-vault/.claude/skills/jieyi-fetch-youtube-transcript/scripts/fetch_youtube.py "<target>"

# Fallback when uv is not installed (one-time: pip install youtube-transcript-api requests)
python3 llm-wiki-vault/.claude/skills/jieyi-fetch-youtube-transcript/scripts/fetch_youtube.py "<target>"
```

Where `<target>` is any of the input forms above. Common flags:

- `--vault <path>` — explicit vault root. Default: walk up from cwd until a dir containing both `00_Raw/` and `10_Wiki/` is found.
- `--no-write` — print the rendered markdown to stdout instead of writing into the vault. Useful for dry runs.
- `--allow-no-transcript` — still write the file (frontmatter + body without transcript) when the video has no captions. Default: fail loudly.
- `--languages en,zh-Hans,...` — override the language preference list for transcripts. Default: English variants first, then Mandarin variants.

The script prints a JSON summary on success: the absolute output path, video ID, title, URL, transcript language, and whether a transcript was captured.

## Output contract

One markdown file per video at:

```
<vault>/00_Raw/Sources/YouTube/<sanitized-title>.md
```

Filename sanitization mirrors the existing convention — the YouTube title with `:` rewritten to ` -`, filesystem-forbidden characters stripped, whitespace collapsed. The frontmatter matches the existing record's schema:

```yaml
---
source_type: "youtube_video"
title: "..."
source_url: "https://www.youtube.com/watch?v=..."
channel: "..."
author_or_speaker: ""        # left blank — Data API has no speaker field; the human/wiki agent fills this in if relevant
published: "YYYY-MM-DD"
duration: "M:SS" or "H:MM:SS"
ingested: "YYYY-MM-DDTHH:MM:SSZ"
transcript_language: "en"    # or "" if no transcript
raw_content_policy: "Full transcript captured via youtube-transcript-api; preserve verbatim."
---
```

The body has a header block with the same metadata (for human reading inside Obsidian), then a `## Transcript` section. Each transcript snippet is prefixed with `[mm:ss]` (or `[hh:mm:ss]` past one hour) so a downstream wiki agent can build a timestamp map without re-fetching.

## Boundaries

- **This skill only writes raw files** under `00_Raw/`. Per `AGENTS.md`, raw files are immutable. Producing the processed `10_Wiki/Source_Notes/` summary, updating `90_Meta/index.md`, and the git pull/commit/push workflow are the **caller's** responsibility, not this skill's. After the skill completes, follow the standard ingest workflow on the new file.
- **No git operations.** The script does not run `git pull` or `git commit`. The agent that called it should.
- **If the file already exists, it overwrites.** A note is printed to stderr. Re-fetching is harmless because raw YouTube records are deterministic.
- **No speaker inference.** `author_or_speaker` is intentionally left blank rather than guessed from the title. The wiki agent fills this in when creating the processed source note in `10_Wiki/Source_Notes/`.

## Failure modes worth knowing

- **`Transcript fetch failed: ... RequestBlocked`** — the proxy is missing or unreachable. Verify `HTTPS_PROXY` is set and the proxy can reach `youtube.com`.
- **`No channel found for handle @x`** — the handle string is wrong, or the API key is restricted. Try the channel URL directly.
- **`No transcript was found`** — the video has no captions (manual or auto-generated) in any of the requested languages. Either pass a wider `--languages` list or re-run with `--allow-no-transcript` to capture metadata only.
- **HTTP 403 from Data API** — the API key is missing/invalid or quota is exhausted. Each metadata call costs ~1–3 quota units; the daily free tier is 10,000 units.

## Test target

The canonical smoke test is `@sequoiacapital` (no specific video) — should resolve to that channel's most recent upload, write a properly named file under `00_Raw/Sources/YouTube/`, and print a JSON summary with a non-empty `transcript_language`.
