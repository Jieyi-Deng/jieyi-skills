# jieyi-skills

> A small, focused collection of [Agent Skills](https://docs.anthropic.com/en/docs/claude-code/skills) for building and studying a personal LLM knowledge vault — capture sources from X and YouTube, then turn your notes into interactive study pages.

![Skills](https://img.shields.io/badge/skills-3-blue)
![Built for Claude Code](https://img.shields.io/badge/built%20for-Claude%20Code-7c3aed)
![License](https://img.shields.io/badge/license-MIT-green)

These skills automate the two ends of a knowledge-management loop:

1. **Ingest** — pull raw sources (tweets, YouTube transcripts) into a structured vault, deterministically and with consistent naming + frontmatter.
2. **Review** — generate a single-file, offline interactive study page from the processed notes.

Each skill ships as a `SKILL.md` plus a self-contained Python script (declared with [PEP 723](https://peps.python.org/pep-0723/) inline dependencies, so `uv run` handles installs for you).

---

## Table of contents

- [Requirements](#requirements)
- [Installation](#installation)
- [Skills](#skills)
  - [jieyi-fetch-x-post](#jieyi-fetch-x-post)
  - [jieyi-fetch-youtube-transcript](#jieyi-fetch-youtube-transcript)
  - [jieyi-interactive-html-from-notes](#jieyi-interactive-html-from-notes)
- [How it works: the vault model](#how-it-works-the-vault-model)
- [Configuration](#configuration)
- [Repository structure](#repository-structure)
- [Heads up](#heads-up)
- [Credits](#credits)
- [License](#license)

---

## Requirements

- **[Claude Code](https://docs.anthropic.com/en/docs/claude-code)** (or any agent that supports the Skills format).
- **Python 3.9+**.
- **[uv](https://docs.astral.sh/uv/)** (recommended) — it reads each script's inline dependency block and runs in an isolated venv, so you never `pip install` anything by hand. Without `uv`, plain `python3` works too (you install the deps once).
- **A YouTube Data API v3 key** — only for `jieyi-fetch-youtube-transcript` ([get one here](https://developers.google.com/youtube/v3/getting-started)). The X and HTML skills need no keys.

---

## Installation

> Replace `your-username` below with your own GitHub handle once you've pushed this repo.

### Option A — Manual (works everywhere)

Clone the repo and copy the skills you want into your agent's skills directory:

```bash
git clone https://github.com/your-username/jieyi-skills.git

# Copy into a project (recommended — install only what you need):
cp -r jieyi-skills/skills/jieyi-fetch-x-post            <your-project>/.claude/skills/
cp -r jieyi-skills/skills/jieyi-fetch-youtube-transcript <your-project>/.claude/skills/
cp -r jieyi-skills/skills/jieyi-interactive-html-from-notes <your-project>/.claude/skills/

# …or install user-wide for every project:
cp -r jieyi-skills/skills/* ~/.claude/skills/
```

### Option B — `skills` CLI

If you use the [`skills`](https://www.npmjs.com/package/skills) package manager:

```bash
# All skills
npx skills add your-username/jieyi-skills

# A single skill
npx skills add your-username/jieyi-skills/jieyi-fetch-x-post
```

> **Tip:** install skills per-project rather than all-at-once. Every installed skill adds to the agent's context, so keeping only the ones a project needs keeps things lean.

---

## Skills

### jieyi-fetch-x-post

Capture a public X (Twitter) post — full text, author, engagement, quoted tweet, and media — as an **immutable raw source** in your vault, then hand off to the agent to write the processed note.

- **Why a skill:** agents must not scrape `x.com` directly (logged-out requests hit a splash page; authenticated scraping is off-limits). This routes through the public **fxtwitter** API (`api.fxtwitter.com`) — no auth, no key.
- **Triggers:** pasting an `x.com` / `twitter.com` status URL (query params OK), a bare 19+ digit tweet ID, or "save this tweet / archive this X post / add this to the wiki".
- **Inputs:** status URL, or bare tweet ID. (A bare `@handle` is intentionally *not* supported — there's no reliable anonymous "latest tweet" endpoint.)
- **Writes to:** `00_Raw/Sources/Web_Posts/<Author> - <theme>.md` with full frontmatter (URL, sha256 dedup key, author, engagement, quoted-tweet fields).

```bash
uv run skills/jieyi-fetch-x-post/scripts/fetch_x_post.py "https://x.com/karpathy/status/2053872850101285137"
```

Flags: `--vault <path>`, `--no-write` (dry run to stdout), `--include-thread` (also capture the parent of a reply).

---

### jieyi-fetch-youtube-transcript

Capture a YouTube video's title, URL, and **full timestamped transcript** as a raw source in your vault.

- **Why a skill:** server IPs get rate-limited (`RequestBlocked`) and naming/frontmatter must stay consistent. The script resolves `@handle → channel → latest upload`, fetches metadata via the YouTube Data API v3, and pulls captions via `youtube-transcript-api` (through a proxy when configured).
- **Triggers:** "ingest / save / grab the transcript of" a video; a `watch` / `youtu.be` / `/shorts` / `/embed` URL; a bare 11-char video ID; or a channel `@handle` (fetches the most recent upload).
- **Inputs:** video URL, 11-char video ID, or channel handle.
- **Writes to:** `00_Raw/Sources/YouTube/<title>.md` with each transcript line prefixed `[mm:ss]`.
- **Needs:** `YOUTUBE_API_KEY`; a proxy (`HTTPS_PROXY`) is mandatory server-side, optional on a local machine.

```bash
uv run skills/jieyi-fetch-youtube-transcript/scripts/fetch_youtube.py "@sequoiacapital"
```

Flags: `--api-key`, `--proxy`, `--vault <path>`, `--no-write`, `--allow-no-transcript` (capture metadata even without captions), `--languages en,zh-Hans,…`.

---

### jieyi-interactive-html-from-notes

Turn a set of **processed** vault notes (a course, a topic, a project folder) into one **standalone, offline interactive HTML study page** — no Obsidian required to read it.

- **Why a skill:** building a study UI by hand (parsing frontmatter, slugifying anchors, generating flashcards, wiring search/filter, inlining everything) is mechanical and error-prone.
- **Triggers:** "make a study page / review page / flashcards / interactive HTML" from notes.
- **Inputs:** file paths, a directory, or a `--topic` resolved through your vault manifest. Raw (`00_Raw/`) paths are auto-routed to their processed (`10_Wiki/`) counterparts.
- **Output:** a single self-contained `.html` (embedded CSS + JS + JSON payload) with six tabs — **Overview · Concepts · Notes · Questions · Study Mode · Connections** — plus live search, tag/type filters, a flashcard mode with `localStorage` progress, and a dark-mode toggle. Written **outside** the vault by default; your notes are never modified.

```bash
uv run skills/jieyi-interactive-html-from-notes/scripts/generate_interactive_html.py \
  --topic "portable-information-structures" \
  --output ~/Desktop/pis_study.html \
  --title "PIS — Study Guide"
```

Flags: `--input <file|dir …>`, `--topic <name>`, `--title`, `--output`, `--vault <path>`.

---

## How it works: the vault model

These skills are built around a structured personal knowledge vault (an Obsidian-friendly "llm-wiki-vault") with three layers. Understanding the layout explains where files land and why the ingest skills stop where they do:

| Layer | Path | Role |
| --- | --- | --- |
| **Raw** | `00_Raw/Sources/…` | Immutable captures — exactly what the source said, never edited in place. The ingest skills write here. |
| **Wiki** | `10_Wiki/Source_Notes/`, `Concepts/`, `Entities/` | Processed, FAIR-lite notes with summaries, tags, and `[[wikilinks]]`. The agent writes these *after* a capture. |
| **Meta** | `90_Meta/` | `vault_manifest.json`, indexes, and a log that route and track everything. |

**Division of labour:** the bundled scripts only do the deterministic part — fetching and writing the **raw** file. Synthesis (the processed note, manifest updates, index/log edits) needs judgement and stays with the agent. Each `SKILL.md` carries the authoritative post-processing checklist. The skills never run `git` — committing is always your call.

---

## Configuration

Set these as environment variables (e.g. in your shell profile or a project `.env`) or pass the CLI overrides shown above.

| Variable | Used by | Required | Purpose |
| --- | --- | --- | --- |
| `YOUTUBE_API_KEY` | `jieyi-fetch-youtube-transcript` | Yes | YouTube Data API v3 key for metadata/handle resolution. |
| `HTTPS_PROXY` / `HTTP_PROXY` | `jieyi-fetch-youtube-transcript` | Server-side only | Outbound proxy to avoid `RequestBlocked` from rate-limited IPs. |

Never paste API keys into chat or commit them — keep them in env vars.

---

## Repository structure

```
jieyi-skills/
├── README.md
└── skills/
    ├── jieyi-fetch-x-post/
    │   ├── SKILL.md
    │   └── scripts/fetch_x_post.py
    ├── jieyi-fetch-youtube-transcript/
    │   ├── SKILL.md
    │   └── scripts/fetch_youtube.py
    └── jieyi-interactive-html-from-notes/
        ├── SKILL.md
        ├── scripts/generate_interactive_html.py
        └── templates/interactive_note_page.html
```

---

## Heads up

These skills were written for a **specific vault layout** (`00_Raw/` · `10_Wiki/` · `90_Meta/`, with a `90_Meta/vault_manifest.json`). They are not generic, drop-in utilities — to use them as-is you'll want a vault with the same conventions, or you'll need to adapt the paths in each `SKILL.md` and script. The capture logic (fxtwitter, YouTube transcript, HTML generation) is reusable on its own; the file-routing assumes the vault.

---

## Credits

Inspired by [JimLiu/baoyu-skills](https://github.com/JimLiu/baoyu-skills) — thanks for popularising the shareable-skills format.

## License

[MIT](LICENSE)
