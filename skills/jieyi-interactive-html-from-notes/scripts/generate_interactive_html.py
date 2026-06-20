#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "PyYAML>=6.0",
#     "markdown>=3.5",
# ]
# ///
"""
Generate a standalone interactive HTML study page from a set of
llm-wiki-vault Markdown notes.

Inputs (any combination, but at least one resolving to ≥1 .md file):
  --input <path> [<path> ...]   Files and/or directories (dirs are scanned
                                recursively for .md files).
  --topic <name>                Resolve via 90_Meta/vault_manifest.json
                                (matches against tags / aliases / path / title).

Output:
  --output <path>               Path to write the .html artifact.
                                Defaults to ./interactive_<slug>.html.

The script:
  1. Resolves the corpus.
  2. Parses YAML frontmatter, splits each note into sections by heading,
     extracts wikilinks/tags/questions/definitions.
  3. Builds a learning model (notes, concepts, questions, themes, flashcards,
     connection edges).
  4. Renders templates/interactive_note_page.html with the JSON payload
     embedded as `const DATA = {...}`.
  5. Writes the result and prints a JSON summary on stdout.

Original Markdown files are never modified.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

import yaml
import markdown as md_lib


# ---------- vault discovery ---------------------------------------------------


def find_vault_root(start: Path) -> Path | None:
    """Walk up from `start` looking for a directory with 00_Raw/ + 10_Wiki/."""
    p = start.resolve()
    for cand in [p, *p.parents]:
        if (cand / "00_Raw").is_dir() and (cand / "10_Wiki").is_dir():
            return cand
    return None


def detect_github_base_url(vault: Path | None) -> str:
    """Best-effort: derive https://github.com/<owner>/<repo>/blob/<branch> from the
    vault's git remote + current branch.

    Returns "" if anything fails (no git, not a repo, no remote, etc.). The
    graph view falls back to non-clickable nodes when this is empty.
    """
    if vault is None:
        return ""
    try:
        remote = subprocess.run(
            ["git", "-C", str(vault), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if remote.returncode != 0:
            return ""
        url = remote.stdout.strip()
        # SSH form: git@github.com:owner/repo.git
        m = re.match(r"git@github\.com:([^/]+)/([^/.]+?)(?:\.git)?$", url)
        owner_repo = None
        if m:
            owner_repo = f"{m.group(1)}/{m.group(2)}"
        else:
            # HTTPS form: https://github.com/owner/repo(.git)
            m = re.match(r"https?://github\.com/([^/]+)/([^/.]+?)(?:\.git)?/?$", url)
            if m:
                owner_repo = f"{m.group(1)}/{m.group(2)}"
        if not owner_repo:
            return ""
        branch = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        branch_name = branch.stdout.strip() if branch.returncode == 0 else "main"
        if not branch_name or branch_name == "HEAD":
            branch_name = "main"
        return f"https://github.com/{owner_repo}/blob/{branch_name}"
    except (OSError, subprocess.TimeoutExpired):
        return ""


def github_url_for(rel_path: str, base_url: str) -> str:
    if not base_url or not rel_path:
        return ""
    # URL-encode the path but keep '/' as separator.
    return base_url.rstrip("/") + "/" + quote(rel_path, safe="/")


def load_manifest(vault: Path | None) -> dict | None:
    if vault is None:
        return None
    mf = vault / "90_Meta" / "vault_manifest.json"
    if not mf.is_file():
        return None
    try:
        return json.loads(mf.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 — surface but don't crash
        print(f"WARN: could not parse manifest {mf}: {e}", file=sys.stderr)
        return None


# ---------- corpus resolution -------------------------------------------------


def collect_files_from_inputs(inputs: Iterable[str]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for raw in inputs:
        p = Path(raw).expanduser()
        if not p.exists():
            print(f"WARN: input not found: {p}", file=sys.stderr)
            continue
        if p.is_dir():
            for sub in sorted(p.rglob("*.md")):
                if sub.is_file() and sub.resolve() not in seen:
                    seen.add(sub.resolve())
                    found.append(sub)
        elif p.suffix.lower() == ".md":
            if p.resolve() not in seen:
                seen.add(p.resolve())
                found.append(p)
        else:
            print(f"WARN: skipping non-Markdown input: {p}", file=sys.stderr)
    return found


def route_raw_to_processed(
    files: list[Path],
    vault: Path | None,
    manifest: dict | None,
) -> tuple[list[Path], list[str]]:
    """Substitute any 00_Raw/ inputs with their processed 10_Wiki/ counterparts.

    The skill always generates HTML from processed wiki notes, never raw notes.
    For each raw input, look up the manifest for processed notes whose
    `source_paths` list contains that raw path, and use those instead.

    Files already under 10_Wiki/ are kept as-is. Files outside both layers
    are kept with a warning (covers ad-hoc paths users might pass).

    Returns (resolved_files, warning_messages).
    """
    warnings: list[str] = []
    if not files:
        return [], warnings
    if vault is None or manifest is None:
        # Without a vault + manifest, we can't route. Be strict: any raw file
        # in the input becomes a hard warning so the user knows to process it
        # before generating the study page.
        for f in files:
            if "/00_Raw/" in str(f):
                warnings.append(
                    f"'{f}' is under 00_Raw/ but no vault manifest is available — "
                    "skipping. Process this raw file into 10_Wiki/ first."
                )
        return [f for f in files if "/00_Raw/" not in str(f)], warnings

    # Build a raw_path → [processed_paths] map from the manifest.
    raw_to_processed: dict[str, list[str]] = {}
    for entry in manifest.get("notes", []):
        proc_path = entry.get("path")
        if not proc_path:
            continue
        for sp in entry.get("source_paths", []) or []:
            raw_to_processed.setdefault(str(sp).strip(), []).append(proc_path)

    resolved: list[Path] = []
    for f in files:
        try:
            rel = f.resolve().relative_to(vault.resolve())
            rel_str = str(rel).replace(os.sep, "/")
        except ValueError:
            # Outside the vault root.
            warnings.append(
                f"input '{f}' is outside the vault root — using as-is."
            )
            resolved.append(f)
            continue

        if rel_str.startswith("00_Raw/"):
            matches = raw_to_processed.get(rel_str, [])
            if not matches:
                warnings.append(
                    f"raw input '{rel_str}' has no processed wiki note in "
                    f"90_Meta/vault_manifest.json — skipping. Process this raw "
                    f"file into 10_Wiki/ first (see AGENTS.md Ingest Workflow)."
                )
                continue
            for pp in matches:
                p = vault / pp
                if p.is_file():
                    resolved.append(p)
                else:
                    warnings.append(
                        f"manifest entry for '{rel_str}' points to '{pp}', "
                        "but that file doesn't exist on disk — skipping."
                    )
        elif rel_str.startswith("10_Wiki/"):
            resolved.append(f)
        else:
            warnings.append(
                f"input '{rel_str}' is not under 00_Raw/ or 10_Wiki/ — using as-is."
            )
            resolved.append(f)

    return resolved, warnings


def collect_files_from_topic(topic: str, vault: Path | None) -> list[Path]:
    """Resolve a topic via the vault manifest.

    A note matches when the topic string (case-insensitive substring) appears
    in any of: tags[], aliases[], path, title.
    """
    if vault is None:
        print(
            "ERROR: --topic requires a detectable vault root. Pass --vault.",
            file=sys.stderr,
        )
        return []
    manifest = load_manifest(vault)
    if not manifest:
        print(
            "ERROR: --topic requires 90_Meta/vault_manifest.json to be present.",
            file=sys.stderr,
        )
        return []
    needle = topic.lower().strip()
    matched: list[Path] = []
    for entry in manifest.get("notes", []):
        haystack: list[str] = []
        haystack.append(str(entry.get("path", "")).lower())
        haystack.append(str(entry.get("title", "")).lower())
        for t in entry.get("tags", []) or []:
            haystack.append(str(t).lower())
        for a in entry.get("aliases", []) or []:
            haystack.append(str(a).lower())
        if any(needle in h for h in haystack):
            path = vault / entry["path"]
            if path.is_file():
                matched.append(path)
            else:
                print(f"WARN: manifest path missing on disk: {path}", file=sys.stderr)
    return matched


# ---------- markdown parsing --------------------------------------------------


FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
WIKILINK_RE = re.compile(r"\[\[([^\[\]|]+?)(?:\|([^\[\]]+))?\]\]")


def parse_frontmatter(text: str) -> tuple[dict, str]:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    raw = m.group(1)
    rest = text[m.end():]
    try:
        data = yaml.safe_load(raw) or {}
        if not isinstance(data, dict):
            data = {}
    except yaml.YAMLError as e:
        print(f"WARN: malformed YAML frontmatter ({e}); ignoring.", file=sys.stderr)
        data = {}
    return data, rest


def slugify(s: str) -> str:
    s = s.strip().lower()
    s = re.sub(r"[^a-z0-9\s\-_]", "", s)
    s = re.sub(r"[\s_]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s or "section"


def split_sections(body: str) -> list[dict]:
    """Split body into sections by heading.

    Each section: {level, heading, anchor, body_md}.
    Content before the first heading becomes an implicit "Intro" section if non-empty.
    """
    matches = list(HEADING_RE.finditer(body))
    sections: list[dict] = []
    if not matches:
        if body.strip():
            sections.append({
                "level": 0,
                "heading": "Body",
                "anchor": "body",
                "body_md": body.strip(),
            })
        return sections
    if matches[0].start() > 0:
        prologue = body[: matches[0].start()].strip()
        if prologue:
            sections.append({
                "level": 0,
                "heading": "Intro",
                "anchor": "intro",
                "body_md": prologue,
            })
    for i, m in enumerate(matches):
        level = len(m.group(1))
        heading = m.group(2).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        body_md = body[start:end].strip()
        sections.append({
            "level": level,
            "heading": heading,
            "anchor": slugify(heading),
            "body_md": body_md,
        })
    return sections


def extract_wikilinks(text: str) -> list[tuple[str, str]]:
    """Return list of (target, alias) for every wikilink in text."""
    out = []
    for m in WIKILINK_RE.finditer(text):
        target = m.group(1).strip()
        alias = (m.group(2) or m.group(1)).strip()
        out.append((target, alias))
    return out


def rewrite_wikilinks_for_html(text: str, title_to_anchor: dict[str, str]) -> str:
    """Rewrite [[X]] / [[X|Y]] to Markdown links when X is known in this page.

    Unknown wikilinks become bold-italic text so they remain visible but
    don't render as broken links.
    """
    def repl(m: re.Match[str]) -> str:
        target = m.group(1).strip()
        alias = (m.group(2) or m.group(1)).strip()
        anchor = title_to_anchor.get(target.lower())
        if anchor:
            return f"[{alias}](#{anchor})"
        # unknown — keep visible but inert
        return f"**_{alias}_**"
    return WIKILINK_RE.sub(repl, text)


def render_md_to_html(text: str, title_to_anchor: dict[str, str]) -> str:
    if not text.strip():
        return ""
    rewritten = rewrite_wikilinks_for_html(text, title_to_anchor)
    return md_lib.markdown(
        rewritten,
        extensions=["extra", "sane_lists", "toc"],
        output_format="html5",
    )


# ---------- note model --------------------------------------------------------


def note_title(fm: dict, body: str, path: Path) -> str:
    t = (fm.get("title") or "").strip()
    if t:
        return t
    # First H1
    h = re.search(r"^#\s+(.+?)\s*$", body, re.MULTILINE)
    if h:
        return h.group(1).strip()
    return path.stem


def normalize_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    if isinstance(v, str):
        return [v.strip()] if v.strip() else []
    return [str(v)]


def build_note(path: Path, vault: Path | None) -> dict:
    raw = path.read_text(encoding="utf-8")
    fm, body = parse_frontmatter(raw)
    title = note_title(fm, body, path)
    sections = split_sections(body)
    rel_path = str(path.relative_to(vault)) if vault and path.is_relative_to(vault) else str(path)
    return {
        "id": slugify(rel_path),
        "title": title,
        "anchor": slugify(title),
        "rel_path": rel_path,
        "abs_path": str(path),
        "frontmatter": {
            "aliases": normalize_list(fm.get("aliases")),
            "type": str(fm.get("type") or "").strip(),
            "status": str(fm.get("status") or "").strip(),
            "tags": [str(t).strip() for t in normalize_list(fm.get("tags"))],
            "summary": str(fm.get("summary") or "").strip(),
            "source_paths": normalize_list(fm.get("source_paths")),
            "source_urls": normalize_list(fm.get("source_urls")),
            "related": normalize_list(fm.get("related")),
            "created": str(fm.get("created") or "").strip(),
            "updated": str(fm.get("updated") or "").strip(),
            "course": str(fm.get("course") or "").strip(),
            "week": str(fm.get("week") or "").strip(),
        },
        "sections": sections,
        "wikilinks_raw": extract_wikilinks(body),
    }


# ---------- learning model ----------------------------------------------------


QUESTIONS_HEADING_RE = re.compile(
    r"^(discussion |open |review |study |key |faq |further )?questions?$|^faq$",
    re.IGNORECASE,
)
DEFINITION_HEADING_RE = re.compile(
    r"^(working\s+)?definition(s)?$|^examples?$|^framework(s)?$|^key\s+terms?$",
    re.IGNORECASE,
)
BULLET_RE = re.compile(r"^\s*[-*+]\s+(.+?)\s*$", re.MULTILINE)


def extract_bullet_questions(body_md: str) -> list[str]:
    """Pull bullet lines from a markdown block, treating each as one question."""
    bullets = [m.group(1).strip() for m in BULLET_RE.finditer(body_md)]
    return [b for b in bullets if b]


def build_learning_model(
    notes: list[dict],
    page_title: str,
    page_summary: str,
    github_base_url: str = "",
) -> dict:
    """Assemble the JSON payload the HTML template renders from."""
    # Build a lookup so wikilinks resolve to in-page anchors.
    title_to_anchor: dict[str, str] = {}
    for n in notes:
        title_to_anchor[n["title"].lower()] = f"note-{n['id']}"
        for alias in n["frontmatter"]["aliases"]:
            title_to_anchor.setdefault(alias.lower(), f"note-{n['id']}")

    # Render each note's sections to HTML once, with wikilinks resolved.
    for n in notes:
        for sec in n["sections"]:
            sec["body_html"] = render_md_to_html(sec["body_md"], title_to_anchor)
        n["summary_html"] = render_md_to_html(
            n["frontmatter"]["summary"], title_to_anchor
        ) if n["frontmatter"]["summary"] else ""

    # Concepts (elevated): concept_note + entity_note get cards.
    concepts: list[dict] = []
    for n in notes:
        t = n["frontmatter"]["type"]
        if t in ("concept_note", "entity_note"):
            concepts.append({
                "id": n["id"],
                "title": n["title"],
                "kind": "concept" if t == "concept_note" else "entity",
                "summary": n["frontmatter"]["summary"],
                "summary_html": n["summary_html"],
                "tags": n["frontmatter"]["tags"],
                "source_note_id": n["id"],
                "source_note_title": n["title"],
                "rel_path": n["rel_path"],
            })

    # Definitions / examples / frameworks — flashcard fodder.
    definition_cards: list[dict] = []
    for n in notes:
        for sec in n["sections"]:
            if DEFINITION_HEADING_RE.match(sec["heading"].strip()):
                definition_cards.append({
                    "front": f"{sec['heading']} — {n['title']}",
                    "back_html": sec["body_html"],
                    "source_note_id": n["id"],
                    "source_note_title": n["title"],
                    "rel_path": n["rel_path"],
                    "tags": n["frontmatter"]["tags"],
                })

    # Questions (from question_note frontmatter type + Questions sections).
    questions: list[dict] = []
    for n in notes:
        if n["frontmatter"]["type"] == "question_note":
            questions.append({
                "question": n["title"],
                "answer_html": n["summary_html"] or (n["sections"][0]["body_html"] if n["sections"] else ""),
                "source_note_id": n["id"],
                "source_note_title": n["title"],
                "rel_path": n["rel_path"],
                "tags": n["frontmatter"]["tags"],
            })
        for sec in n["sections"]:
            if QUESTIONS_HEADING_RE.match(sec["heading"].strip()):
                for q in extract_bullet_questions(sec["body_md"]):
                    # Strip trailing markdown emphasis
                    clean = re.sub(r"\s+", " ", q).strip()
                    if not clean:
                        continue
                    questions.append({
                        "question": clean,
                        "answer_html": "",  # bullet questions usually don't include answers
                        "source_note_id": n["id"],
                        "source_note_title": n["title"],
                        "rel_path": n["rel_path"],
                        "tags": n["frontmatter"]["tags"],
                    })

    # Flashcards (front/back pairs).
    flashcards: list[dict] = []
    for c in concepts:
        prompt = "What is" if c["kind"] == "concept" else "Who or what is"
        if c["summary"]:
            flashcards.append({
                "front": f"{prompt} **{c['title']}**?",
                "back_html": c["summary_html"] or f"<p>{html.escape(c['summary'])}</p>",
                "source_note_id": c["source_note_id"],
                "source_note_title": c["source_note_title"],
                "rel_path": c["rel_path"],
                "tags": c["tags"],
                "kind": c["kind"],
            })
    for d in definition_cards:
        flashcards.append({**d, "kind": "definition"})
    for q in questions:
        if q["answer_html"].strip():
            flashcards.append({
                "front": q["question"],
                "back_html": q["answer_html"],
                "source_note_id": q["source_note_id"],
                "source_note_title": q["source_note_title"],
                "rel_path": q["rel_path"],
                "tags": q["tags"],
                "kind": "question",
            })

    # Tag aggregation + themes (top N tags by frequency).
    tag_counter: Counter[str] = Counter()
    for n in notes:
        for t in n["frontmatter"]["tags"]:
            tag_counter[t] += 1
    tags = [{"tag": t, "count": c} for t, c in tag_counter.most_common()]
    themes = [t["tag"] for t in tags[:8]]

    # Types breakdown.
    type_counter: Counter[str] = Counter(
        n["frontmatter"]["type"] or "unspecified" for n in notes
    )
    type_breakdown = [{"type": t, "count": c} for t, c in type_counter.most_common()]

    # Build a title/alias lookup for edge resolution.
    in_page_titles = {n["title"].lower(): n["id"] for n in notes}
    for n in notes:
        for alias in n["frontmatter"]["aliases"]:
            in_page_titles.setdefault(alias.lower(), n["id"])

    # Edges: wikilinks (from body) + `related` (from frontmatter). Only edges
    # whose targets resolve to in-page notes are kept — broken or external
    # links are omitted, like Obsidian's local graph view.
    edges: list[dict] = []
    edge_seen: set[tuple[str, str, str]] = set()
    for n in notes:
        # Wikilink edges
        for target, _alias in n["wikilinks_raw"]:
            tid = in_page_titles.get(target.lower())
            if not tid or tid == n["id"]:
                continue
            key = (n["id"], tid, "wikilink")
            if key in edge_seen:
                continue
            edge_seen.add(key)
            edges.append({
                "from": n["id"],
                "to": tid,
                "label": target,
                "kind": "wikilink",
            })
        # Related-frontmatter edges
        for rel in n["frontmatter"]["related"]:
            tid = in_page_titles.get(rel.lower())
            if not tid or tid == n["id"]:
                continue
            key = (n["id"], tid, "related")
            if key in edge_seen:
                continue
            edge_seen.add(key)
            edges.append({
                "from": n["id"],
                "to": tid,
                "label": rel,
                "kind": "related",
            })

    # Node degree from undirected adjacency.
    degree: Counter[str] = Counter()
    for e in edges:
        degree[e["from"]] += 1
        degree[e["to"]] += 1

    def _node_kind(t: str) -> str:
        if t == "concept_note":
            return "concept"
        if t == "entity_note":
            return "entity"
        if t == "question_note":
            return "question"
        if t == "project_note":
            return "project"
        if t == "source_note":
            return "source"
        if t == "class_note":
            return "class"
        if t == "permanent_note":
            return "permanent"
        if t == "area_note":
            return "area"
        return "note"

    graph_nodes = []
    for n in notes:
        t = n["frontmatter"]["type"]
        graph_nodes.append({
            "id": n["id"],
            "label": n["title"],
            "kind": _node_kind(t),
            "type": t or "unspecified",
            "rel_path": n["rel_path"],
            "github_url": github_url_for(n["rel_path"], github_base_url),
            "degree": int(degree.get(n["id"], 0)),
        })

    graph = {"nodes": graph_nodes, "edges": edges}

    # Notes payload (HTML rendered, trimmed of intermediate fields).
    notes_payload = []
    for n in notes:
        notes_payload.append({
            "id": n["id"],
            "anchor": f"note-{n['id']}",
            "title": n["title"],
            "rel_path": n["rel_path"],
            "github_url": github_url_for(n["rel_path"], github_base_url),
            "frontmatter": n["frontmatter"],
            "summary_html": n["summary_html"],
            "sections": [
                {
                    "level": s["level"],
                    "heading": s["heading"],
                    "anchor": s["anchor"],
                    "body_html": s.get("body_html", ""),
                }
                for s in n["sections"]
            ],
        })

    return {
        "page_title": page_title,
        "page_summary": page_summary,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "github_base_url": github_base_url,
        "stats": {
            "notes": len(notes),
            "concepts": len([c for c in concepts if c["kind"] == "concept"]),
            "entities": len([c for c in concepts if c["kind"] == "entity"]),
            "questions": len(questions),
            "flashcards": len(flashcards),
            "tags": len(tags),
            "edges": len(edges),
        },
        "themes": themes,
        "tags": tags,
        "type_breakdown": type_breakdown,
        "notes": notes_payload,
        "concepts": concepts,
        "questions": questions,
        "flashcards": flashcards,
        "graph": graph,
        # Back-compat: legacy `connections` field kept as a flat edge list.
        "connections": edges,
    }


# ---------- summary derivation ------------------------------------------------


def derive_page_summary(notes: list[dict], title: str) -> str:
    """Cheap, faithful summary: first non-empty frontmatter summary, or counts."""
    for n in notes:
        s = n["frontmatter"]["summary"]
        if s:
            return s
    n_count = len(notes)
    return f"Interactive study page built from {n_count} note{'s' if n_count != 1 else ''}."


# ---------- HTML rendering ----------------------------------------------------


def safe_json_payload(obj: Any) -> str:
    """Serialize JSON safely for embedding inside <script>...</script>."""
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    # Prevent </script> in any string from terminating the script tag.
    text = text.replace("</", "<\\/")
    # Defensive: also escape U+2028 / U+2029 which break JS string literals.
    text = text.replace(" ", "\\u2028").replace(" ", "\\u2029")
    return text


def render_html(template_path: Path, data: dict, page_title: str) -> str:
    template = template_path.read_text(encoding="utf-8")
    payload = safe_json_payload(data)
    return (
        template
        .replace("__PAGE_TITLE__", html.escape(page_title))
        .replace("__GENERATED_AT__", html.escape(data["generated_at"]))
        .replace("__DATA__", payload)
    )


# ---------- main --------------------------------------------------------------


def derive_default_title(notes: list[dict]) -> str:
    # Prefer a shared `course` frontmatter field if all notes agree.
    courses = {n["frontmatter"]["course"] for n in notes if n["frontmatter"]["course"]}
    if len(courses) == 1:
        return f"{next(iter(courses))} - Study Guide"
    # Otherwise prefer the most common top tag.
    tags: Counter[str] = Counter()
    for n in notes:
        for t in n["frontmatter"]["tags"]:
            tags[t] += 1
    if tags:
        top, _ = tags.most_common(1)[0]
        pretty = top.replace("-", " ").title()
        return f"{pretty} - Study Guide"
    return "Study Guide"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--input",
        nargs="+",
        default=[],
        help="One or more Markdown files and/or directories.",
    )
    ap.add_argument(
        "--topic",
        default=None,
        help="Topic/course/tag name resolved via vault_manifest.json.",
    )
    ap.add_argument(
        "--output",
        default=None,
        help="Output HTML path. Default: ./interactive_<slug>.html in cwd.",
    )
    ap.add_argument(
        "--title",
        default=None,
        help="Page title. Default: derived from frontmatter.",
    )
    ap.add_argument(
        "--vault",
        default=None,
        help="Vault root override. Default: walk up from cwd.",
    )
    ap.add_argument(
        "--template",
        default=None,
        help="Override template path. Default: ../templates/interactive_note_page.html.",
    )
    ap.add_argument(
        "--github-base-url",
        default=None,
        help=(
            "Base URL for graph node links, e.g. "
            "'https://github.com/<owner>/<repo>/blob/<branch>'. "
            "Default: derived from the vault's git remote + current branch."
        ),
    )
    args = ap.parse_args()

    if not args.input and not args.topic:
        print("ERROR: provide --input and/or --topic.", file=sys.stderr)
        return 2

    # Resolve vault for relative paths and manifest lookups.
    vault = Path(args.vault).resolve() if args.vault else find_vault_root(Path.cwd())
    if vault:
        print(f"Vault root: {vault}", file=sys.stderr)
    else:
        print("WARN: no vault root detected (paths will be absolute).", file=sys.stderr)

    # Resolve the corpus.
    files: list[Path] = []
    if args.input:
        files.extend(collect_files_from_inputs(args.input))
    if args.topic:
        files.extend(collect_files_from_topic(args.topic, vault))

    # Always generate from processed wiki notes, not raw notes. Any 00_Raw/
    # input is auto-routed to the processed note(s) that list it under
    # source_paths in the manifest.
    manifest = load_manifest(vault)
    files, route_warnings = route_raw_to_processed(files, vault, manifest)
    for w in route_warnings:
        print(f"WARN: {w}", file=sys.stderr)

    # Dedup while preserving order.
    deduped: list[Path] = []
    seen: set[Path] = set()
    for f in files:
        rp = f.resolve()
        if rp in seen:
            continue
        seen.add(rp)
        deduped.append(f)
    files = deduped

    if not files:
        print(
            "ERROR: no processed wiki notes resolved.\n"
            "  - If you passed raw files under 00_Raw/, none of them have a "
            "processed counterpart in 90_Meta/vault_manifest.json yet. "
            "Process them into 10_Wiki/ first (see AGENTS.md Ingest Workflow).\n"
            "  - Or pass --input paths under 10_Wiki/ directly, or use --topic.",
            file=sys.stderr,
        )
        return 1

    print(f"Parsing {len(files)} note(s)...", file=sys.stderr)
    notes = [build_note(p, vault) for p in files]

    # Title + summary.
    page_title = args.title or derive_default_title(notes)
    page_summary = derive_page_summary(notes, page_title)

    # Resolve GitHub base URL for graph node links.
    github_base_url = (
        args.github_base_url
        if args.github_base_url is not None
        else detect_github_base_url(vault)
    )
    if github_base_url:
        print(f"GitHub base URL: {github_base_url}", file=sys.stderr)
    else:
        print(
            "WARN: no GitHub base URL detected — graph nodes will not be clickable.",
            file=sys.stderr,
        )

    print("Building learning model...", file=sys.stderr)
    model = build_learning_model(
        notes,
        page_title,
        page_summary,
        github_base_url=github_base_url,
    )

    # Template path.
    script_dir = Path(__file__).resolve().parent
    template_path = (
        Path(args.template).expanduser().resolve()
        if args.template
        else (script_dir.parent / "templates" / "interactive_note_page.html")
    )
    if not template_path.is_file():
        print(f"ERROR: template not found: {template_path}", file=sys.stderr)
        return 1

    print(f"Rendering template: {template_path}", file=sys.stderr)
    html_str = render_html(template_path, model, page_title)

    # Output path.
    if args.output:
        out_path = Path(args.output).expanduser().resolve()
    else:
        slug = slugify(page_title)
        out_path = Path.cwd() / f"interactive_{slug}.html"

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"ERROR: cannot create output parent {out_path.parent}: {e}", file=sys.stderr)
        return 1
    out_path.write_text(html_str, encoding="utf-8")

    summary = {
        "output_path": str(out_path),
        "bytes": os.path.getsize(out_path),
        "page_title": page_title,
        "notes": model["stats"]["notes"],
        "concepts": model["stats"]["concepts"],
        "entities": model["stats"]["entities"],
        "questions": model["stats"]["questions"],
        "flashcards": model["stats"]["flashcards"],
        "tags": model["stats"]["tags"],
        "graph_nodes": len(model["graph"]["nodes"]),
        "graph_edges": model["stats"]["edges"],
        "github_base_url": model["github_base_url"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
