---
name: jieyi-interactive-html-from-notes
description: Generate a standalone interactive HTML study page from a selected set of processed llm-wiki-vault Markdown notes (e.g. one course, one topic, one project folder). Trigger this skill when the user asks for a "study guide", "review page", "interactive HTML", "study mode", "flashcards", or any visual/interactive review artifact built from existing vault notes — typical phrasings "make a study page from these notes", "turn my IMT course notes into an HTML review", "generate an interactive review for the Portable Information Structures notes", "build a flashcard page for [topic]". Inputs may be a list of Markdown files, a folder of notes under 10_Wiki/, or a topic/course name that maps to notes via 90_Meta/vault_manifest.json. The output is a single self-contained .html artifact (embedded CSS+JS, no external runtime) written OUTSIDE the vault by default; raw and processed notes are never modified.
---

# jieyi-interactive-html-from-notes

Turn a selected group of llm-wiki-vault Markdown notes into one standalone interactive HTML study page. The page is meant for review and learning, not for editing the wiki — it is a **derived artifact**, not a vault file.

This skill exists because:

1. The wiki is optimized for agent retrieval and Obsidian browsing, not for cramming, flashcard review, cross-note search, or sharing a topic page with someone who doesn't have Obsidian installed.
2. Generating that kind of interactive review by hand (parsing frontmatter, slugifying anchors, building flashcards, wiring up search/filter UI, embedding everything into one file) is mechanical and error-prone, so it is delegated to one script + one template.

The script does the rest: collects input files (paths, dir, or `--topic` filter against `vault_manifest.json`), parses YAML frontmatter, splits sections by heading, extracts wikilinks/tags/themes/questions, generates flashcards, and renders the result into a single self-contained HTML file.

## When to use this skill

Use when the user wants:

- An interactive review/study page built from existing processed notes.
- A flashcard or quiz interface over a topic.
- A shareable single-file HTML summary of a course/module/project that doesn't depend on Obsidian.
- A way to search/filter/explore one slice of the vault visually.

Do **not** use this skill to:

- Create or modify notes inside the vault (that's the ingest workflow, not this skill).
- Replace `90_Meta/index.md` or other navigation files.
- Generate generic AI-written content not grounded in the input notes — the page must faithfully reflect the source Markdown.

## Inputs

Accepted via the CLI script (any combination, but at least one must resolve to ≥1 Markdown file):

| Input form | Flag | Example |
| --- | --- | --- |
| One or more file paths | `--input <file> [<file> ...]` | `--input "10_Wiki/Concepts/Portable Information Structures.md"` |
| A directory (recursively scanned for `*.md`) | `--input <dir>` | `--input 10_Wiki/Projects/UW/Portable_Information_Structures` |
| A topic/course/tag name resolved via `vault_manifest.json` | `--topic <name>` | `--topic portable-information-structures` |
| Page title | `--title "..."` | `--title "PIS Study Guide"` |
| Output path | `--output <path>` | `--output ~/Desktop/pis_study.html` |
| Vault root override | `--vault <path>` | (defaults to walking up from cwd) |

`--topic` matches a note when the topic string (case-insensitive) appears in the note's `tags`, `aliases`, `path`, or `title` in the manifest. `--input` and `--topic` can be combined; the union of resolved files is used. Non-Markdown files are silently skipped.

### Raw → processed auto-routing (important)

**This skill always generates HTML from processed wiki notes under `10_Wiki/`, never from raw notes under `00_Raw/`.** Raw notes are immutable source material without FAIR-lite frontmatter; they don't carry the summaries, concepts, types, and tags the study page is built from.

When the user (or agent) passes a `00_Raw/` path via `--input`, the script:

1. Reads `90_Meta/vault_manifest.json`.
2. Finds every processed note whose `source_paths` field contains that raw path.
3. Substitutes the raw path with the resolved processed note(s) — one raw file may map to multiple processed notes (e.g. concept page + class synthesis + question page derived from the same class transcript).
4. Emits a warning and skips the input if no processed counterpart exists yet.

If after substitution the corpus is empty (all raw inputs lacked processed counterparts), the script exits non-zero with an actionable message telling the agent to process the raw files first using the ingest workflow in `AGENTS.md`. This is intentional — the alternative would be a thin, mostly-empty HTML page built from unparseable raw text, which is worse than a clear error.

Inputs already under `10_Wiki/` are used as-is. `--topic` already resolves through the manifest, so no extra routing is needed there.

Notes parsed by this skill may contain:

- YAML frontmatter (any subset of FAIR-lite fields)
- Obsidian-style wikilinks `[[Concept]]` and `[[Concept|alias]]`
- Standard Markdown links, headings, bullet/numbered lists, blockquotes, tables, fenced code blocks
- Tags arrays, controlled `type` and `status` values
- Notes with missing or partial frontmatter (handled gracefully — title falls back to the first `# H1` or the filename stem)

## Output

A single `.html` file written to the path given by `--output` (default: `./interactive_<slugified-title>.html` in the current working directory). The file:

- Is self-contained: HTML + embedded `<style>` + embedded `<script>` + JSON data payload. No external CDN, no build step.
- Opens directly in any modern browser via `file://`.
- Contains six tabbed sections: **Overview** · **Concepts** · **Notes** · **Questions** · **Study Mode** · **Connections**.
- Includes a header search box that filters concepts/notes/questions live, and tag/type chips for one-click filtering.
- Expand/collapse cards, sticky tab nav, dark-mode toggle, and a flashcard study mode with shuffle + "mark known/unknown" backed by `localStorage`.
- Preserves traceability: every concept card, note section, and flashcard shows the **source file path** (relative to the vault root if detected) and any `source_paths` / `source_urls` from frontmatter, so the reader can jump back to the original Markdown.
- Includes a generation footer with timestamp, source-note count, and the input arguments used (for reproducibility).

By default the HTML is **not** written inside the vault. To deliberately co-locate it (e.g. `<vault>/output/...`), pass an explicit `--output` path under the vault. The `output/` folder convention is fine; `00_Raw/`, `10_Wiki/`, and `90_Meta/` should not be used.

## How to invoke

Prefer `uv run` (auto-installs the inline deps `PyYAML`, `markdown`). Fallback: `pip install pyyaml markdown` then `python3`.

```bash
# Whole folder of notes (recursive)
uv run llm-wiki-vault/.claude/skills/jieyi-interactive-html-from-notes/scripts/generate_interactive_html.py \
  --input "llm-wiki-vault/10_Wiki/Projects/UW/Portable_Information_Structures" \
  --output ~/Desktop/pis_study.html \
  --title "Portable Information Structures - Study Guide"

# A handful of specific files
uv run .../generate_interactive_html.py \
  --input "10_Wiki/Concepts/Portable Information Structures.md" \
          "10_Wiki/Concepts/FAIR Principles for Agentic Knowledge Bases.md" \
          "10_Wiki/Concepts/Information Stories.md" \
  --output output/pis_concepts.html \
  --title "PIS Core Concepts"

# Topic filter via the manifest
uv run .../generate_interactive_html.py \
  --topic "portable-information-structures" \
  --output output/pis_full.html \
  --title "PIS - Everything"
```

The script prints a JSON summary on success (output path, note count, concept count, question count, flashcard count, byte size). Progress goes to stderr.

## Step-by-step workflow (for the agent)

When invoked, follow this order:

1. **Decide the input scope.** If the user named a course/topic, prefer `--topic` (manifest lookup). If they pointed at a folder, prefer `--input <dir>`. If they pasted file paths, prefer `--input <file> [<file> ...]`. When ambiguous, ask once, then proceed.
2. **Pass paths through verbatim — don't pre-route raw to processed.** The script handles `00_Raw/ → 10_Wiki/` routing internally via the manifest. If the user names raw files, pass those paths directly; the script will substitute them. (This keeps the agent's reasoning simple and avoids drift if the manifest changes.)
3. **Pick a title.** Use the user's wording if given; otherwise derive from the common course/topic in the input notes' frontmatter (`course`, top tag, or shared path segment).
4. **Pick an output path.** Default to `./interactive_<slug>.html`. If the user mentions Desktop / Downloads / a project folder, honor that. Do NOT write into `00_Raw/`, `10_Wiki/`, or `90_Meta/`.
5. **Run the script.** Capture the JSON summary; surface any `WARN:` lines from stderr (these usually mean a raw input had no processed counterpart yet). If the script exits non-zero, surface the stderr message verbatim — it has actionable next steps.
6. **Quality-check the output.** Confirm the file exists, is non-empty, and contains at least one concept or note card (the script's summary covers this — surface a warning if `flashcards: 0` or `notes: 0`).
7. **Do not commit the HTML or update the vault manifest.** Generated HTML is a derived artifact, not a vault note. Skip `90_Meta/log.md`, `vault_manifest.json`, and `git add/commit/push` for the HTML itself. The agent may commit the *skill files* (`SKILL.md` + `scripts/` + `templates/`) using the normal vault git workflow described in `AGENTS.md`.

## Source-note parsing rules

- **Frontmatter**: parsed with `yaml.safe_load`. Missing/invalid frontmatter is tolerated — the script falls back to filename stem for title and empty defaults for everything else.
- **Title**: `frontmatter.title` > first `# H1` line > filename stem.
- **Sections**: split on heading regex `^#{1,6}\s+`. Each section keeps its level, heading text, slugified anchor, and body Markdown.
- **Wikilinks**: `[[Target]]` and `[[Target|Alias]]` are rewritten to anchor links if `Target` matches a note title/alias in the same study page; otherwise rendered as bold styled text so they remain visible but don't break.
- **Tags**: from frontmatter `tags`. Aggregated and ranked by frequency to surface the top "themes".
- **Concepts**: notes with `type: concept_note` are elevated into the Concepts tab. Their `summary` becomes a flashcard answer paired with "What is `<title>`?".
- **Entities**: notes with `type: entity_note` are surfaced similarly with "Who/what is `<title>`?".
- **Questions**: bullet points under sections whose heading matches `/(discussion |open |review |study |key |FAQ)?questions?/i` are extracted into the Questions tab and used as flashcard fronts. Any `type: question_note` is added as-is.
- **Definitions/examples**: sections whose heading matches `/^(definition|working definition|example|framework)s?/i` become flashcard cards bound to the parent concept.

## HTML generation rules

- Single file. Embedded `<style>` and `<script>`. No external assets.
- JSON payload injected as `const DATA = {...}`. The serializer escapes `</` → `<\/` to prevent script-tag breakout from note content.
- Default layout: sticky top nav with tabs, sidebar of source-note titles, main panel with cards. Responsive (sidebar collapses below 900px).
- Dark mode toggle persists via `localStorage["interactive-notes:dark"]`. Study-mode progress persists via `localStorage["interactive-notes:known:<page-id>"]`.
- All HTML strings derived from note content are emitted through `markdown.markdown(..., extensions=["extra","sane_lists","toc"])`, then injected into the DOM as-is — the script trusts vault content. (Don't run this on untrusted Markdown.)
- The generator script does NOT bundle the original Markdown text into the HTML by default. Only frontmatter, rendered section HTML, extracted concepts/questions, and source paths are embedded — enough to study from, but not a duplicate of the raw notes.

## Traceability requirements

Every concept card, question card, note section, and flashcard must show:

- The source note's **title**, and
- The source note's **relative path** (relative to the detected vault root if available, otherwise the absolute path supplied).

When the source frontmatter has `source_paths` (raw vault sources) or `source_urls` (external URLs), those are shown on the note's expanded view as well, so the reader can trace a concept all the way back to the original raw transcript / class note / web post.

## Quality checks

The script self-checks and exits non-zero if:

- No Markdown files resolved from the inputs (empty corpus).
- The output path's parent could not be created.
- The template file is missing or unreadable.

After it exits 0, the agent should additionally verify (cheaply, from the JSON summary):

- `notes >= 1`
- `output_path` exists and `bytes > 5000` (a near-empty page would be smaller).
- If the user named a specific topic, the count of notes feels right (≥2 for most topics — warn if only 1, because a single-note page often means the topic name didn't match the manifest).

## Example user requests

Each of these should trigger this skill:

- "Based on these Markdown notes from my IMT course, generate an interactive HTML study page."
- "Turn my PIS notes (weeks 1-5 and weeks 6-8) into a study guide I can open in the browser."
- "Make a flashcard page for the Bitcoin notes."
- "Build a review HTML for everything tagged `prompt-engineering`."
- "Can you generate an interactive review of the Leopold AI Infrastructure project folder?"

## Boundaries

- **Only processed `10_Wiki/` notes are studied.** Raw `00_Raw/` inputs are auto-routed to their processed counterparts via the manifest; if there is no counterpart, the input is skipped with a warning. Raw notes are never parsed directly into the study page.
- **This skill only writes ONE HTML file**, outside the vault by default. It does not modify raw or processed notes, the manifest, indexes, or logs.
- **No git operations.** Skill files themselves can be committed via the normal vault workflow; the generated HTML should not be.
- **No network calls.** The script reads local files only.
- **No frontend framework.** The template is plain HTML + CSS + vanilla JS so the artifact stays small, auditable, and offline-friendly.
- **No content fabrication.** The page reflects what the notes actually contain. Empty sections (no questions, no concepts) are shown as empty rather than filled with generated guesses.
