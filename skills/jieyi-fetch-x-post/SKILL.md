---
name: jieyi-fetch-x-post
description: Fetch an X (formerly Twitter) post and save its raw content into the llm-wiki-vault under 00_Raw/Sources/Web_Posts/, using the project's filename and frontmatter conventions. Trigger this skill whenever the user pastes an x.com or twitter.com status URL (with or without query params like ?s=20), provides a bare 19+ digit tweet ID, mentions an X/Twitter @handle and asks to ingest a post from them, or says things like "save this tweet", "archive this X post", "add this tweet to the wiki", "grab this thread", "process this Twitter post", or "ingest this X status". Use this skill instead of WebFetch — never scrape x.com directly because the public site is behind authentication and aggressive rate limiting. This skill uses the public fxtwitter API (api.fxtwitter.com), which is purpose-built for reading public tweets without auth. After the script writes the raw file, follow the post-processing instructions in this SKILL.md to produce the processed source note under 10_Wiki/Source_Notes/ and update the meta indexes — the user expects the full ingest, not just the raw capture.
---

# jieyi-fetch-x-post

Pull an X (Twitter) post's metadata + full text into the wiki vault as an **immutable raw source** under `00_Raw/Sources/Web_Posts/`, then guide the calling agent through producing the processed source note. This skill exists because:

1. **The vault has specific filename and frontmatter conventions** for X captures (see `00_Raw/Sources/Web_Posts/Thariq - Using Claude Code - The Unreasonable Effectiveness of HTML.md`). Reproducing them by hand drifts over time, so the deterministic part is delegated to one script.
2. **Agents must not scrape x.com directly.** Anonymous requests to x.com hit a logged-out splash page (no post body), and authenticated scraping is forbidden by the AGENTS.md safety rules. The bundled script calls the public **fxtwitter** API (`api.fxtwitter.com`), which exposes the tweet JSON anonymously and is the standard tool for this kind of ingest.
3. **The two-layer ingest workflow** (raw under `00_Raw/`, processed under `10_Wiki/Source_Notes/`, meta updates under `90_Meta/`) is non-trivial to remember from cold. The post-processing section below is the authoritative checklist so the agent can finish the job without re-deriving the steps.

The script handles only the raw capture. Synthesis, classification, and meta updates require judgment and stay with the agent — this matches the boundary used by the sibling `jieyi-fetch-youtube-transcript` skill.

## Inputs

The skill accepts any of:

- A full status URL — `https://x.com/<user>/status/<id>` or `https://twitter.com/<user>/status/<id>`, with or without trailing query params (`?s=20`, `?t=…`, etc.).
- A bare 19+ digit numeric status ID.
- A bare `@handle` or `https://x.com/<handle>` (no status). **Limitation:** fxtwitter has no reliable public endpoint for "the user's most recent tweet without auth", so the script fails loudly in this case and asks the agent to obtain a specific status URL from the user. Do not paper over this by scraping x.com — it will not work from a logged-out agent.

## How to invoke

The script supports two equivalent invocations. Prefer `uv run` when available — it auto-installs the inline-declared dep (`requests`).

```bash
# Preferred (uses PEP 723 inline metadata, isolated venv)
uv run "<vault>/.claude/skills/jieyi-fetch-x-post/scripts/fetch_x_post.py" "<target>"

# Fallback when uv is not installed (one-time: pip install requests)
python3 "<vault>/.claude/skills/jieyi-fetch-x-post/scripts/fetch_x_post.py" "<target>"
```

Where `<target>` is any of the input forms above. Common flags:

- `--vault <path>` — explicit vault root. Default: walk up from cwd until a dir containing both `00_Raw/` and `10_Wiki/` is found (same behaviour as `fetch_youtube.py`).
- `--no-write` — print the rendered markdown to stdout instead of writing into the vault. Useful for dry runs.
- `--include-thread` — when the post is a reply, also capture the immediate parent post that the API exposes via `replying_to_status`. Off by default because X frequently strips reply context for logged-out clients, so partial threads can be misleading. Turn this on only when the user explicitly asks for the thread context.

The script prints a JSON summary on success: `{path, tweet_id, author, url, has_quote, has_media, source_type}`.

## Output contract

One markdown file per post at:

```
<vault>/00_Raw/Sources/Web_Posts/<Author Display Name> - <theme>.md
```

Filename sanitization mirrors the convention used by `fetch_youtube.py` and matches existing files in `00_Raw/Sources/Web_Posts/`: colon → ` -`, filesystem-forbidden characters (`\ / ? * < > | "`) stripped, whitespace collapsed, trailing dots and spaces removed, max 180 chars. The theme falls back through three options: if the post is itself an X article the article title is used; else the script takes the first sentence if it fits in 100 chars; else the first ~12 words. This is a placeholder — the agent's post-processing step is where a great title actually gets written.

**Renaming is allowed (and encouraged) during post-processing.** AGENTS.md treats raw files as "immutable by default," but renaming for clarity is one of the explicit exceptions (the rule prohibits *editing*, *summarizing in place*, and *deleting*, not renaming when the new name better reflects the content). When you create the processed source note, if the heuristic theme reads badly, rename **both** the raw file and the processed note to the same better name — the `source_paths` in the processed note must match the renamed raw path. Keep `<Author Display Name> - <theme>.md` as the shape.

Frontmatter:

```yaml
---
source_url: "https://x.com/<screen_name>/status/<id>"
ingested: "YYYY-MM-DDTHH:MM:SSZ"
sha256: "<hex of raw_text>"   # dedup key; stable across re-runs
source_type: "x_post"          # or "x_thread" if --include-thread captured a parent
author: "<Display Name> (@<screen_name>)"
platform: "X"
posted: "<created_at from API>"
tweet_id: "<id>"
engagement: "<likes> likes, <retweets> reposts, <bookmarks> bookmarks, <views> views"
lang: "<lang code>"
is_note_tweet: <true|false>
quoted_tweet_url: ""           # filled when the post quotes another
quoted_tweet_id: ""
---
```

Body shape:

```markdown
# <Theme / first-line excerpt>

- Source URL: https://x.com/<user>/status/<id>
- Author: <Display Name> (@<screen_name>)
- Posted: <Mon May 11 16:20:21 +0000 2026>
- Accessed: <ISO timestamp>
- Tweet ID: <id>
- Engagement at capture: <likes> likes, <retweets> reposts, <bookmarks> bookmarks, <views> views
- Language: <lang>
[- Cover image: <url>             — only if media is attached]

> Raw capture via fxtwitter API. t.co short links are expanded using the API's `facets` array so the saved text preserves the real destination URLs.

---

<full post text — URL facets resolved to their `replacement` value>

[## Quoted tweet
> Cited: <quoted_url>
> Author: <quoted author>
> Posted: <quoted created_at>

<quoted text>]

[## Media
- <type>: <url>
...]
```

## Post-processing instructions for the calling agent

The script writes only the raw file. The agent that invoked the skill must finish the ingest. Do these steps in order:

1. **Read the just-written raw file.** The script's JSON summary tells you `path`. Read the file end-to-end before deciding tags or links — short tweets need a different summary than long note tweets or thread captures.

2. **Look up context cheaply before reading more files.** Read `90_Meta/vault_manifest.json`, `90_Meta/topic_index.md`, and `90_Meta/index.md`. These three together tell you which entities, concepts, and source notes already exist. Don't open `10_Wiki/` pages until you've identified candidates here — that's the token-saving rule from AGENTS.md.

3. **Check whether the post references existing wiki pages.** Specifically:
   - If the post **quotes another tweet** (`quoted_tweet_url` is set), check whether that quoted tweet has already been ingested at `10_Wiki/Source_Notes/`. The quoted-tweet URL plus author often resolve to a known wiki page. If so, link to it via `[[wikilink]]`.
   - Scan the post for `@mentions` and named entities. Anything in `10_Wiki/Entities/` should be linked.
   - Scan for concepts that match files in `10_Wiki/Concepts/`.

4. **Create the processed source note** at `10_Wiki/Source_Notes/<same-filename-as-raw>.md`. Use `90_Meta/templates/source_note.md` as the skeleton and `90_Meta/metadata_schema.md` for the FAIR-lite frontmatter rules. Required fields:

   ```yaml
   ---
   title: "<Author Display Name>: <Short Title or Theme>"
   aliases: [<3-5 alternative search terms, including the tweet's catchphrase if memorable>]
   type: "source_note"
   status: "processed"
   created: "<today, YYYY-MM-DD>"
   updated: "<today, YYYY-MM-DD>"
   tags: [<5-7 kebab-case topical tags; always include "source-note" and the platform tag, e.g. "x-post">]
   summary: "<one sentence summarizing the post's core claim or value>"
   source_paths: ["00_Raw/Sources/Web_Posts/<same-filename>.md"]
   source_urls: ["<the X URL>", <any external URLs the post links to, expanded from facets>]
   related: [<Obsidian [[wikilinks]] to relevant Entities, Concepts, Source_Notes, and Permanent_Notes>]
   source_type: "x_post"
   author: "<Display Name> (@<screen_name>)"
   platform: "X"
   date_accessed: "<today, YYYY-MM-DD>"
   confidence: "<medium for opinion posts, high for technical claims with citations, mixed for posts mixing both>"
   provenance: "Processed from a single-tweet X capture via the jieyi-fetch-x-post skill (fxtwitter API)."
   ---
   ```

   Body sections (use the template, omit a section if it would be empty):

   - `## Source Context` — who the author is, why this post matters in their work, any context the post assumes the reader has.
   - `## Summary` — 2–4 sentences. What the post argues. Stay close to the author's framing; do not editorialize.
   - `## Key Claims` — bulleted list of the distinct claims. For an opinionated post (e.g. a manifesto-style tweet), each top-level claim gets a bullet; supporting detail nests one level. For a link-share post, the claim is "the linked thing exists and matters because X."
   - `## Useful Details` — concrete examples, numbers, URLs the post cites, code snippets — anything reusable that's not the headline claim.
   - `## Connections` — explain *why* each `[[wikilink]]` in `related` is connected, one bullet per link. This is the section a future agent searches when answering "what else have we seen on this topic".
   - `## Open Questions` — what the post raises but doesn't answer, what would be worth ingesting next, what claims need verification.

5. **Append to `90_Meta/log.md`.** Match the existing format — see entries already in that file. Example:

   ```markdown
   ## YYYY-MM-DDTHH:MM:SSZ

   - Ingested X post `<short title>` by <author>.
   - Saved raw capture at `00_Raw/Sources/Web_Posts/<filename>.md`.
   - Created processed source note at `10_Wiki/Source_Notes/<filename>.md`.
   - <any concept/entity pages created or notably updated, one bullet each>
   - Updated `90_Meta/vault_manifest.json` (and `90_Meta/index.md` / `90_Meta/topic_index.md` if the post introduces a new topic).
   ```

   Use the same ISO timestamp the script wrote into the raw file's `ingested:` field for consistency.

6. **Update `90_Meta/vault_manifest.json`.** Append (don't replace) a routing entry to the `notes` array using the same shape as the existing entries. Required keys: `path`, `title`, `type`, `status`, `updated`, `tags`. Do **not** copy the full note text into the manifest — it stays a lightweight router.

7. **Update `90_Meta/index.md` and `90_Meta/topic_index.md` only if the post introduces a notable new topic, concept, or entity** that doesn't already have routing in those files. For most single-tweet ingests this is unnecessary — the manifest entry is enough.

8. **Stop before running git operations.** Per AGENTS.md, the git pull/commit/push sequence is the user's call. Print a one-line summary of what was changed and let the user trigger the commit. Do not run `git add`, `git commit`, or `git push` from this flow unless the user explicitly asks.

## Boundaries

- **This skill only writes raw files** under `00_Raw/Sources/Web_Posts/`. Processed notes, manifest updates, log appends, and index updates are the calling agent's responsibility (see post-processing section).
- **No git operations.** The script does not run `git pull` or `git commit`. The agent should not either, unless the user explicitly says so.
- **If the raw file already exists, the script overwrites it** and prints a notice to stderr. Re-fetching is safe because fxtwitter responses are deterministic for a given tweet ID; only the `engagement` numbers and `ingested` timestamp drift between runs.
- **No LLM synthesis in the script.** Everything in the raw file comes from the fxtwitter response; there is no rephrasing, no summarization, no judgment in the script. That keeps the raw layer auditable.

## Failure modes worth knowing

- **`HTTP 404 from fxtwitter`** — the tweet is deleted, the account is suspended/private, or the URL is malformed. The script prints the exact API response. Verify the URL works in a browser (logged-out incognito) — if x.com itself shows "this post is from a private account", there is nothing to ingest.
- **`Could not parse <target> as a status URL or ID`** — the user pasted something that doesn't match any of the accepted input forms. Ask for a full status URL.
- **`Username-only input not supported`** — fxtwitter has no anonymous "latest tweet for user" endpoint. The script fails loudly. Ask the user for a specific status URL.
- **`Network error / DNS / timeout`** — fxtwitter is occasionally unreachable from some networks; retry once, then surface the error. If the proxy is set, verify it can reach `api.fxtwitter.com`.
- **`HTTP 200 but missing fields`** — fxtwitter occasionally returns minimal data for very new tweets, age-restricted content, or community-noted posts. The script captures whatever is present and leaves missing fields blank rather than failing.

## Test target

The canonical smoke test is `https://x.com/karpathy/status/2053872850101285137?s=20` — an Andrej Karpathy note tweet that **quotes Thariq's HTML article** (already in the wiki at `10_Wiki/Source_Notes/Thariq - Using Claude Code - The Unreasonable Effectiveness of HTML.md`). The script should:

1. Write `00_Raw/Sources/Web_Posts/Andrej Karpathy - <short theme>.md`.
2. Set `source_type: "x_post"` and `is_note_tweet: true` in the frontmatter.
3. Include a `## Quoted tweet` section with Thariq's URL and the quoted snippet.
4. Print a JSON summary with `has_quote: true`.

A correct post-processing pass should then produce a processed source note that **links to `[[Thariq - Using Claude Code - The Unreasonable Effectiveness of HTML]]`** in `related:`, because the post is a direct response to that article.
