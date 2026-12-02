"""Obsidian vault writer (a projection of the SQLite store).

Each paper is one note; each relationship is a ``[[wikilink]]`` that Obsidian
renders as an edge in its graph view. Theme notes act as Maps-of-Content (MOC)
hubs so related papers cluster.

Generated notes carry ``generated_by: papermine`` in their frontmatter and keep
the generated body between ``%% papermine:begin %%`` / ``%% papermine:end %%``.
Anything you write *below the end marker* survives regeneration, and pruning
only ever deletes files papermine generated (never your own notes).
LLM/OpenAlex text is neutralised before writing (no raw HTML, image embeds or
injected wikilinks).

Vault layout (under storage.root/vault):
    papers/<slug>.md      one per paper
    themes/<theme>.md     one hub per theme/topic
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from ..config import CFG

_WS = re.compile(r"\s+")
_UNSAFE = re.compile(r"[^a-z0-9\- ]+")

GENERATED_KEY = "generated_by: papermine"
BEGIN = "%% papermine:begin — generated from the papermine DB; edits above the end marker are overwritten %%"
END = "%% papermine:end — write your own notes below this line %%"
_BEGIN_PREFIX = "%% papermine:begin"
_END_PREFIX = "%% papermine:end"


def _slugify(text: str) -> str:
    s = _UNSAFE.sub("", (text or "").lower())
    return _WS.sub("-", s.strip()) or "untitled"


def theme_slug(theme: str) -> str:
    return _slugify(theme)


def _papers_dir() -> Path:
    d = CFG.vault_dir / "papers"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _themes_dir() -> Path:
    d = CFG.vault_dir / "themes"
    d.mkdir(parents=True, exist_ok=True)
    return d


def paper_note_name(slug: str) -> str:
    """The wikilink target (filename without extension)."""
    return slug


# --------------------------------------------------------------------------- sanitising
def md_text(s: Optional[str]) -> str:
    """Neutralise untrusted text for markdown: no raw HTML, no image/note
    embeds, no injected wikilinks."""
    s = (s or "").replace("<", "&lt;")
    s = s.replace("![", "!\\[")
    s = s.replace("[[", "\\[\\[").replace("]]", "\\]\\]")
    return s


def _alias(s: Optional[str]) -> str:
    """Text safe inside a ``[[target|alias]]`` wikilink."""
    s = _WS.sub(" ", s or "").strip()
    return (s.replace("|", "/").replace("[", "(").replace("]", ")")
             .replace("<", "&lt;")) or "untitled"


def _yaml_list(items) -> str:
    if not items:
        return "[]"
    return "\n" + "\n".join(f"  - {json.dumps(str(i), ensure_ascii=False)}" for i in items)


# --------------------------------------------------------------------------- ownership
def _frontmatter(text: str) -> str:
    if not text.startswith("---\n"):
        return ""
    end = text.find("\n---", 4)
    return text[4:end] if end != -1 else ""


def is_generated(text: str) -> bool:
    """True if a note was written by papermine (marker, or a pre-v0.3 signature)."""
    fm = _frontmatter(text)
    if GENERATED_KEY in fm:
        return True
    # pre-v0.3 paper note / theme hub written by papermine (no marker yet)
    if "\nopenalex: " in "\n" + fm and "\ndepth: " in "\n" + fm:
        return True
    return "tags:\n  - theme" in fm and "Papers in this theme:" in text


def _is_generated_file(path: Path) -> bool:
    try:
        return is_generated(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return False


def _user_tail(path: Path) -> str:
    """User-written content to carry over when regenerating ``path``."""
    if not path.exists():
        return ""
    try:
        old = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    idx = old.find(_END_PREFIX)
    if idx != -1:
        nl = old.find("\n", idx)
        return old[nl + 1:].strip("\n") if nl != -1 else ""
    if is_generated(old):
        return ""
    return old.strip("\n")  # a user's own file at this path: keep all of it


def _write_generated(path: Path, frontmatter: list[str], body: list[str]) -> Path:
    tail = _user_tail(path)
    lines = ["---", *frontmatter, GENERATED_KEY, "---", "", BEGIN, "", *body, "", END]
    text = "\n".join(lines) + "\n"
    if tail:
        text += "\n" + tail + "\n"
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------------------- notes
def write_paper_note(
    *,
    slug: str,
    title: str,
    year: Optional[int],
    authors: list[str],
    venue: Optional[str],
    doi: Optional[str],
    openalex_id: str,
    cited_by: int,
    depth: int,
    pdf_path: Optional[str],
    contribution: str,
    dataset: str,
    methods: str,
    summary: str,
    themes: list[str],
    related: list[dict],   # [{slug, title, theme|None, reason}]
) -> Path:
    """Write/regenerate one paper note (user text below the end marker is kept)."""
    fm = [
        f"title: {json.dumps(title, ensure_ascii=False)}",
        f"year: {year if year else 'null'}",
        f"authors:{_yaml_list(authors)}",
    ]
    if venue:
        fm.append(f"venue: {json.dumps(venue, ensure_ascii=False)}")
    if doi:
        fm.append(f"doi: {json.dumps(doi, ensure_ascii=False)}")
    fm += [
        f"openalex: {openalex_id}",
        f"cited_by: {cited_by}",
        f"depth: {depth}",
        f"tags:{_yaml_list(['paper'] + [f'theme/{theme_slug(t)}' for t in themes])}",
    ]

    body: list[str] = [f"# {md_text(title)}"]
    meta = " · ".join(x for x in [
        ", ".join(authors[:6]) + (" et al." if len(authors) > 6 else ""),
        str(year) if year else None,
        venue,
        f"{cited_by} citations",
    ] if x)
    if meta:
        body.append(f"*{md_text(meta)}*")
    if pdf_path:
        body.append(f"\nPDF: `{pdf_path.replace('`', '')}`")
    body.append("")
    body.append("## Main contribution")
    body.append(md_text(contribution) or "_pending_")
    body.append("\n## Dataset")
    body.append(md_text(dataset) or "_pending_")
    body.append("\n## Approach / methodology")
    body.append(md_text(methods) or "_pending_")
    if summary:
        body.append("\n## Summary")
        body.append(md_text(summary))

    if themes:
        body.append("\n## Themes")
        body.append(" ".join(f"[[{theme_slug(t)}|{_alias(t)}]]" for t in themes))

    if related:
        body.append("\n## Builds on / related works")
        by_theme: dict[str, list[dict]] = {}
        for r in related:
            by_theme.setdefault(r.get("theme") or "", []).append(r)
        for theme in sorted(by_theme, key=lambda t: (t == "", t)):
            body.append(f"\n**{md_text(theme) if theme else 'Also cites (in this base)'}**")
            for r in by_theme[theme]:
                link = f"[[{r['slug']}|{_alias(r['title'])}]]"
                reason = f" — {md_text(r['reason'])}" if r.get("reason") else ""
                body.append(f"- {link}{reason}")

    return _write_generated(_papers_dir() / f"{slug}.md", fm, body)


def write_theme_note(theme: str, members: list[tuple[str, str]]) -> Path:
    """Write/regenerate one theme hub listing ``members`` [(slug, title)]."""
    path = _themes_dir() / f"{theme_slug(theme)}.md"
    fm = [f"title: {json.dumps(theme, ensure_ascii=False)}", "tags:\n  - theme"]
    body = [f"# {md_text(theme)}", "", "Papers in this theme:", ""]
    seen: set[str] = set()
    for slug, title in sorted(members, key=lambda m: (m[1] or "").lower()):
        if slug in seen:
            continue
        seen.add(slug)
        body.append(f"- [[{slug}|{_alias(title)}]]")
    return _write_generated(path, fm, body)


def clear_theme_hubs(keep: Optional[set[str]] = None) -> int:
    """Delete papermine-generated theme hubs whose slug is not in ``keep``.
    User-created notes in themes/ are never touched. Returns count."""
    keep = keep or set()
    n = 0
    for f in _themes_dir().glob("*.md"):
        if f.stem not in keep and _is_generated_file(f):
            f.unlink()
            n += 1
    return n


def prune_papers(valid_slugs: set[str]) -> int:
    """Delete papermine-generated paper notes whose slug isn't in the DB.
    User-created notes in papers/ are never touched. Returns count."""
    n = 0
    for f in _papers_dir().glob("*.md"):
        if f.stem not in valid_slugs and _is_generated_file(f):
            f.unlink()
            n += 1
    return n
