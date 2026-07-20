"""Obsidian vault writer.

The knowledge base *is* a folder of markdown notes on /mnt/sandisk. Each paper is
one note; each relationship is a ``[[wikilink]]`` that Obsidian renders as an
edge in its graph view. Theme notes act as Maps-of-Content (MOC) hubs so related
papers cluster. Because links are plain text and notes are keyed by a stable
slug, re-adding or cross-linking papers is naturally incremental.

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


def _yaml_list(items) -> str:
    if not items:
        return "[]"
    return "\n" + "\n".join(f"  - {json.dumps(str(i), ensure_ascii=False)}" for i in items)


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
    related: list[dict],   # [{slug, title, rel, theme, reason}]
) -> Path:
    """Write/overwrite one paper note. Returns the file path."""
    lines: list[str] = ["---"]
    lines.append(f"title: {json.dumps(title, ensure_ascii=False)}")
    lines.append(f"year: {year if year else 'null'}")
    lines.append(f"authors:{_yaml_list(authors)}")
    if venue:
        lines.append(f"venue: {json.dumps(venue, ensure_ascii=False)}")
    if doi:
        lines.append(f"doi: {json.dumps(doi, ensure_ascii=False)}")
    lines.append(f"openalex: {openalex_id}")
    lines.append(f"cited_by: {cited_by}")
    lines.append(f"depth: {depth}")
    lines.append(f"tags:{_yaml_list(['paper'] + [f'theme/{theme_slug(t)}' for t in themes])}")
    lines.append("---")
    lines.append("")
    lines.append(f"# {title}")
    meta = " · ".join(x for x in [
        ", ".join(authors[:6]) + (" et al." if len(authors) > 6 else ""),
        str(year) if year else None,
        venue,
        f"{cited_by} citations",
    ] if x)
    if meta:
        lines.append(f"*{meta}*")
    if pdf_path:
        lines.append(f"\nPDF: `{pdf_path}`")
    lines.append("")

    lines.append("## Main contribution")
    lines.append(contribution or "_pending_")
    lines.append("\n## Dataset")
    lines.append(dataset or "_pending_")
    lines.append("\n## Approach / methodology")
    lines.append(methods or "_pending_")
    if summary:
        lines.append("\n## Summary")
        lines.append(summary)

    if themes:
        lines.append("\n## Themes")
        lines.append(" ".join(f"[[{theme_slug(t)}|{t}]]" for t in themes))

    if related:
        lines.append("\n## Builds on / related works")
        # Group by theme for readability
        by_theme: dict[str, list[dict]] = {}
        for r in related:
            by_theme.setdefault(r.get("theme") or "Other", []).append(r)
        for theme, items in by_theme.items():
            lines.append(f"\n**{theme}**")
            for r in items:
                link = f"[[{r['slug']}|{r['title']}]]"
                reason = f" — {r['reason']}" if r.get("reason") else ""
                lines.append(f"- {link}{reason}")

    path = _papers_dir() / f"{slug}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def clear_theme_hubs() -> None:
    """Remove all theme hub notes (rebuilt fresh from the DB)."""
    d = _themes_dir()
    for f in d.glob("*.md"):
        f.unlink()


def prune_papers(valid_slugs: set[str]) -> int:
    """Delete paper notes whose slug isn't in the current DB (orphans). Returns count."""
    d = _papers_dir()
    n = 0
    for f in d.glob("*.md"):
        if f.stem not in valid_slugs:
            f.unlink()
            n += 1
    return n


def upsert_theme_note(theme: str, paper_slug: str, paper_title: str) -> Path:
    """Add a paper to a theme hub note (create if missing), avoiding duplicates."""
    tslug = theme_slug(theme)
    path = _themes_dir() / f"{tslug}.md"
    link_line = f"- [[{paper_slug}|{paper_title}]]"
    if path.exists():
        content = path.read_text(encoding="utf-8")
        if f"[[{paper_slug}|" in content or f"[[{paper_slug}]]" in content:
            return path
        content = content.rstrip() + "\n" + link_line + "\n"
        path.write_text(content, encoding="utf-8")
        return path
    header = (
        "---\n"
        f"title: {json.dumps(theme, ensure_ascii=False)}\n"
        "tags:\n  - theme\n"
        "---\n\n"
        f"# {theme}\n\n"
        "Papers in this theme:\n\n"
        f"{link_line}\n"
    )
    path.write_text(header, encoding="utf-8")
    return path
