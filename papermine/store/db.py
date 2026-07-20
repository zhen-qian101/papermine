"""SQLite index over the knowledge base.

The Obsidian vault (markdown files) is the human-facing source of truth; this DB
is the machine index that makes the graph *incremental* — it records every paper
we've seen, the themes, and the typed edges between papers, so a newly added
paper can connect to everything already in the base.

Tables
------
papers   one row per paper (OpenAlex id is the primary key)
themes   theme/topic clusters discovered across the base
edges    typed relations: paper --(rel, theme)--> paper
papers_fts  FTS5 over title + abstract + summary
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from ..config import CFG, ensure_dirs

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    id          TEXT PRIMARY KEY,          -- OpenAlex short id (W...)
    title       TEXT NOT NULL,
    year        INTEGER,
    authors     TEXT DEFAULT '[]',
    venue       TEXT,
    doi         TEXT,
    cited_by    INTEGER DEFAULT 0,
    abstract    TEXT,
    pdf_path    TEXT,
    note_path   TEXT,                        -- path in the Obsidian vault
    depth       INTEGER DEFAULT 0,           -- 0 = user-requested, 1 = related, ...
    contribution TEXT,
    dataset     TEXT,
    methods     TEXT,
    summary     TEXT,
    topics      TEXT DEFAULT '[]',
    added_at    TEXT DEFAULT (datetime('now')),
    summarized_at TEXT
);

CREATE TABLE IF NOT EXISTS edges (
    src   TEXT NOT NULL,       -- paper id
    dst   TEXT NOT NULL,       -- paper id
    rel   TEXT NOT NULL,       -- 'builds_on' | 'related' | 'shares_theme'
    theme TEXT,
    note  TEXT,
    PRIMARY KEY (src, dst, rel)
);

CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);

CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
    title, abstract, summary, content='papers', content_rowid='rowid',
    tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS papers_ai AFTER INSERT ON papers BEGIN
    INSERT INTO papers_fts(rowid, title, abstract, summary)
    VALUES (new.rowid, new.title, coalesce(new.abstract,''), coalesce(new.summary,''));
END;
CREATE TRIGGER IF NOT EXISTS papers_ad AFTER DELETE ON papers BEGIN
    INSERT INTO papers_fts(papers_fts, rowid, title, abstract, summary)
    VALUES ('delete', old.rowid, old.title, coalesce(old.abstract,''), coalesce(old.summary,''));
END;
CREATE TRIGGER IF NOT EXISTS papers_au AFTER UPDATE ON papers BEGIN
    INSERT INTO papers_fts(papers_fts, rowid, title, abstract, summary)
    VALUES ('delete', old.rowid, old.title, coalesce(old.abstract,''), coalesce(old.summary,''));
    INSERT INTO papers_fts(rowid, title, abstract, summary)
    VALUES (new.rowid, new.title, coalesce(new.abstract,''), coalesce(new.summary,''));
END;
"""


def connect() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(CFG.db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db() -> None:
    with connect() as c:
        c.executescript(SCHEMA)


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_paper(conn: sqlite3.Connection, pid: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM papers WHERE id = ?", (pid,)).fetchone()


def upsert_paper(conn: sqlite3.Connection, p: dict[str, Any]) -> None:
    p = dict(p)
    for k in ("authors", "topics"):
        if isinstance(p.get(k), list):
            p[k] = json.dumps(p[k], ensure_ascii=False)
    cols = ("id", "title", "year", "authors", "venue", "doi", "cited_by",
            "abstract", "pdf_path", "note_path", "depth", "topics")
    existing = get_paper(conn, p["id"])
    if existing is None:
        conn.execute(
            f"INSERT INTO papers ({','.join(cols)}) VALUES ({','.join('?'*len(cols))})",
            tuple(p.get(c) for c in cols),
        )
    else:
        sets = ", ".join(f"{c}=coalesce(?,{c})" for c in cols if c != "id")
        conn.execute(
            f"UPDATE papers SET {sets} WHERE id=?",
            tuple(p.get(c) for c in cols if c != "id") + (p["id"],),
        )


def set_summary(conn, pid: str, *, contribution, dataset, methods, summary) -> None:
    conn.execute(
        """UPDATE papers SET contribution=?, dataset=?, methods=?, summary=?,
               summarized_at=datetime('now') WHERE id=?""",
        (contribution, dataset, methods, summary, pid),
    )


def set_note_path(conn, pid: str, note_path: str) -> None:
    conn.execute("UPDATE papers SET note_path=? WHERE id=?", (note_path, pid))


def add_edge(conn, src: str, dst: str, rel: str, theme: str = None, note: str = None):
    conn.execute(
        """INSERT INTO edges (src, dst, rel, theme, note) VALUES (?,?,?,?,?)
           ON CONFLICT(src, dst, rel) DO UPDATE SET
               theme=coalesce(excluded.theme, theme),
               note=coalesce(excluded.note, note)""",
        (src, dst, rel, theme, note),
    )


def neighbors(conn, pid: str) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT e.*, p.title AS dst_title FROM edges e
           JOIN papers p ON p.id = e.dst WHERE e.src = ?""", (pid,)).fetchall()


def is_summarized(conn, pid: str) -> bool:
    row = get_paper(conn, pid)
    return bool(row and row["summarized_at"])


def all_themes(conn) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT theme FROM edges WHERE theme IS NOT NULL AND theme != ''")]


def remap_theme(conn, old: str, new: str) -> None:
    conn.execute("UPDATE edges SET theme = ? WHERE theme = ?", (new, old))


def all_papers(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM papers").fetchall()


def builds_on_edges(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM edges WHERE rel = 'builds_on'").fetchall()
