"""SQLite store — the source of truth for papermine.

The Obsidian vault, ``graph.html`` and the dashboard JSON are projections of
this database (regenerated from it).

Legacy ``pm add`` tables
------------------------
papers      one row per paper (OpenAlex id is the primary key); ``refs`` keeps
            its OpenAlex ``referenced_works``; ``summary_level`` ('brief'|'full')
            and ``summary_source`` ('abstract'|'fulltext') qualify the summary
edges       typed relations paper --(rel, theme)--> paper. Themes are free-text
            labels on edges: ``raw_theme`` is the label as first produced by the
            LLM, ``theme`` its canonical (consolidated) form, ``consolidated``
            flags edges already mapped (there is no separate themes table)
papers_fts  FTS5 over title + abstract + summary

v0.3 corpus / knowledge-base tables (see SPEC §3)
-------------------------------------------------
corpus (+ corpus_fts), topic_hits, judgments, summaries, works, refs,
paper_works, runs; digests (topic-neutral 8-aspect digests, docs/live-search.md).

Helpers never commit; callers own transactions (commit per batch/paper). JSON
list/dict columns are encoded/decoded by the helpers. Connections use WAL and a
30 s busy timeout; keep write transactions short (never hold one across an LLM
or network call).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from ..config import CFG, ensure_dirs

BUSY_TIMEOUT_MS = 30_000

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
    summarized_at TEXT,
    summary_level  TEXT,                     -- 'brief' | 'full'
    summary_source TEXT,                     -- 'abstract' | 'fulltext'
    refs        TEXT DEFAULT '[]'            -- OpenAlex referenced_works (short ids)
);

CREATE TABLE IF NOT EXISTS edges (
    src   TEXT NOT NULL,       -- paper id
    dst   TEXT NOT NULL,       -- paper id
    rel   TEXT NOT NULL,       -- 'builds_on' | 'related' | 'shares_theme'
    theme TEXT,                -- canonical theme label
    note  TEXT,
    raw_theme TEXT,            -- label as originally produced
    consolidated INTEGER DEFAULT 0,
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

-- ---------------------------------------------------------------- v0.3 corpus
CREATE TABLE IF NOT EXISTS corpus (
    id TEXT PRIMARY KEY,
    venue_key TEXT NOT NULL,
    venue_name TEXT NOT NULL,
    year INTEGER, track TEXT, tier TEXT,
    title TEXT NOT NULL, authors TEXT DEFAULT '[]', abstract TEXT,
    pdf_url TEXT, landing_url TEXT, doi TEXT, arxiv_id TEXT, openreview_id TEXT, pub_date TEXT,
    ext TEXT DEFAULT '{}',
    pdf_path TEXT, text_chars INTEGER,
    ingested_at TEXT DEFAULT (datetime('now')), updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_corpus_venue ON corpus(venue_key);
CREATE INDEX IF NOT EXISTS idx_corpus_doi ON corpus(doi);
CREATE INDEX IF NOT EXISTS idx_corpus_arxiv ON corpus(arxiv_id);
CREATE VIRTUAL TABLE IF NOT EXISTS corpus_fts USING fts5(
    title, abstract, content='corpus', content_rowid='rowid',
    tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS corpus_ai AFTER INSERT ON corpus BEGIN
    INSERT INTO corpus_fts(rowid, title, abstract)
    VALUES (new.rowid, new.title, coalesce(new.abstract,''));
END;
CREATE TRIGGER IF NOT EXISTS corpus_ad AFTER DELETE ON corpus BEGIN
    INSERT INTO corpus_fts(corpus_fts, rowid, title, abstract)
    VALUES ('delete', old.rowid, old.title, coalesce(old.abstract,''));
END;
CREATE TRIGGER IF NOT EXISTS corpus_au AFTER UPDATE OF title, abstract ON corpus BEGIN
    INSERT INTO corpus_fts(corpus_fts, rowid, title, abstract)
    VALUES ('delete', old.rowid, old.title, coalesce(old.abstract,''));
    INSERT INTO corpus_fts(rowid, title, abstract)
    VALUES (new.rowid, new.title, coalesce(new.abstract,''));
END;

CREATE TABLE IF NOT EXISTS topic_hits (
    topic TEXT NOT NULL, paper_id TEXT NOT NULL,
    variant_hits TEXT DEFAULT '[]', name_hits TEXT DEFAULT '[]',
    provisional INTEGER NOT NULL DEFAULT 0, channel TEXT DEFAULT 'fts',
    screened_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (topic, paper_id)
);
CREATE TABLE IF NOT EXISTS judgments (
    topic TEXT NOT NULL, paper_id TEXT NOT NULL, judge TEXT NOT NULL,
    pass TEXT NOT NULL DEFAULT 'abstract',
    score INTEGER NOT NULL, variants TEXT DEFAULT '[]', d INTEGER, m INTEGER, f INTEGER,
    datasets TEXT DEFAULT '[]', methods TEXT DEFAULT '[]', frameworks TEXT DEFAULT '[]',
    evidence_modality TEXT, domain TEXT, rationale TEXT,
    judged_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (topic, paper_id, judge, pass)
);
CREATE TABLE IF NOT EXISTS summaries (
    paper_id TEXT PRIMARY KEY, model TEXT NOT NULL, level TEXT NOT NULL,
    source_chars INTEGER, json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS works (
    key TEXT PRIMARY KEY,
    title TEXT, year INTEGER, venue TEXT, doi TEXT, arxiv_id TEXT, openalex_id TEXT, s2_id TEXT,
    cited_by INTEGER, url TEXT, paper_id TEXT,
    fetched_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS refs (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    source TEXT NOT NULL,
    is_key INTEGER DEFAULT 0, intent TEXT, stance TEXT, note TEXT,
    PRIMARY KEY (src, dst)
);
CREATE TABLE IF NOT EXISTS paper_works (
    paper_id TEXT PRIMARY KEY, openalex_id TEXT, s2_id TEXT, ref_count INTEGER,
    resolved_via TEXT, resolved_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, cmd TEXT, args TEXT,
    started_at TEXT DEFAULT (datetime('now')), finished_at TEXT, stats TEXT DEFAULT '{}'
);

-- glm semantic triage over the WHOLE corpus (one row per paper per topic, including
-- score-0 papers, so runs are resumable). 'input' records what the model saw.
CREATE TABLE IF NOT EXISTS triage (
    topic TEXT NOT NULL, paper_id TEXT NOT NULL, model TEXT NOT NULL,
    score INTEGER NOT NULL, variants TEXT DEFAULT '[]', why TEXT,
    input TEXT NOT NULL DEFAULT 'abstract',          -- 'abstract' | 'title'
    triaged_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (topic, paper_id)
);
CREATE INDEX IF NOT EXISTS idx_triage_score ON triage(topic, score);

-- topic-neutral 8-aspect digests (papermine/llm/digest.py, one per paper, shared by
-- every live search). coverage / checks / data are JSON.
CREATE TABLE IF NOT EXISTS digests (
    paper_id TEXT PRIMARY KEY, version TEXT, model TEXT, think TEXT,
    level TEXT,                                      -- 'fulltext' | 'abstract'
    source_chars INTEGER, coverage TEXT, checks TEXT, data TEXT, seconds REAL,
    created_at TEXT DEFAULT (datetime('now'))
);
"""

# Columns added to legacy tables after v0.2: (table, column, DDL type).
_MIGRATIONS = (
    ("papers", "summary_level", "TEXT"),
    ("papers", "summary_source", "TEXT"),
    ("papers", "refs", "TEXT DEFAULT '[]'"),
    ("edges", "raw_theme", "TEXT"),
    ("edges", "consolidated", "INTEGER DEFAULT 0"),
)

_SCHEMA_READY: set[str] = set()


# =========================================================================== connection
def _open() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(CFG.db_path, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate(conn: sqlite3.Connection) -> None:
    added: set[tuple[str, str]] = set()
    for table, col, ddl in _MIGRATIONS:
        if col not in _columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            added.add((table, col))
    if ("papers", "summary_level") in added:
        # Pre-v0.3 rows: depth-0 papers were summarised in full, others briefly;
        # a stored PDF means the summary was made from the full text.
        conn.execute("""UPDATE papers SET
                          summary_level = CASE WHEN coalesce(depth,0)=0 THEN 'full' ELSE 'brief' END,
                          summary_source = CASE WHEN pdf_path IS NOT NULL THEN 'fulltext' ELSE 'abstract' END
                        WHERE summarized_at IS NOT NULL""")
    if ("edges", "raw_theme") in added:
        conn.execute("UPDATE edges SET raw_theme = theme WHERE raw_theme IS NULL")
    conn.commit()


def _apply_schema(conn: sqlite3.Connection) -> None:
    """Run SCHEMA + migrations; rebuild any FTS index created over existing rows."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.executescript(SCHEMA)
    for fts, base in (("papers_fts", "papers"), ("corpus_fts", "corpus")):
        if fts not in have and base in have:
            conn.execute(f"INSERT INTO {fts}({fts}) VALUES ('rebuild')")
    _migrate(conn)
    _SCHEMA_READY.add(str(Path(CFG.db_path).resolve()))


def _ensure_schema(conn: sqlite3.Connection) -> None:
    if str(Path(CFG.db_path).resolve()) not in _SCHEMA_READY:
        _apply_schema(conn)


def connect() -> sqlite3.Connection:
    """Open the DB (WAL, busy_timeout=30 s), creating/migrating the schema once."""
    conn = _open()
    _ensure_schema(conn)
    return conn


def init_db() -> None:
    """Create / migrate the schema (idempotent)."""
    conn = _open()
    try:
        _apply_schema(conn)
    finally:
        conn.close()


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    """Connection that commits on success, rolls back on error, always closes."""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# =========================================================================== JSON utils
def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=isinstance(v, dict))


def _loads(s: Optional[str], default: Any) -> Any:
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default


def _jlist(v: Any) -> str:
    if v is None:
        return "[]"
    if isinstance(v, str):
        return _dumps([v])
    return _dumps(list(v))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _norm_ts(ts: Optional[str]) -> Optional[str]:
    """Normalise an ISO timestamp to SQLite's 'YYYY-MM-DD HH:MM:SS' (UTC)."""
    if ts is None or ts == "":
        return None
    try:
        dt = datetime.fromisoformat(str(ts).strip())
    except ValueError:
        return str(ts)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def safe_fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 query: every whitespace-separated token
    becomes a quoted string (implicit AND), so '-', ':', quotes and AND/OR/NOT
    are literal. Returns '' for blank input."""
    return " ".join('"' + t.replace('"', '""') + '"' for t in (text or "").split())


# =========================================================================== legacy papers
def get_paper(conn: sqlite3.Connection, pid: str) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM papers WHERE id = ?", (pid,)).fetchone()


_PAPER_COLS = ("id", "title", "year", "authors", "venue", "doi", "cited_by",
               "abstract", "pdf_path", "note_path", "depth", "topics", "refs")


def upsert_paper(conn: sqlite3.Connection, p: dict[str, Any]) -> None:
    """Insert or update a paper (None = keep). ``depth`` keeps the minimum seen
    (a user-requested depth-0 paper is never demoted); an existing
    ``note_path`` is kept (stable vault filenames; use :func:`set_note_path`)."""
    p = dict(p)
    for k in ("authors", "topics", "refs"):
        if isinstance(p.get(k), (list, tuple)):
            p[k] = json.dumps(list(p[k]), ensure_ascii=False) if p[k] else None
    existing = get_paper(conn, p["id"])
    if existing is None:
        cols = [c for c in _PAPER_COLS if p.get(c) is not None or c == "id"]
        conn.execute(
            f"INSERT INTO papers ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
            tuple(p.get(c) for c in cols),
        )
        return
    sets, vals = [], []
    for c in _PAPER_COLS:
        if c == "id":
            continue
        if c == "depth":
            sets.append("depth = min(coalesce(?, depth), coalesce(depth, ?))")
            vals += [p.get(c), p.get(c)]
        elif c == "note_path":
            sets.append("note_path = coalesce(note_path, ?)")
            vals.append(p.get(c))
        else:
            sets.append(f"{c} = coalesce(?, {c})")
            vals.append(p.get(c))
    conn.execute(f"UPDATE papers SET {', '.join(sets)} WHERE id = ?", (*vals, p["id"]))


def set_summary(conn, pid: str, *, contribution, dataset, methods, summary,
                level: Optional[str] = None, source: Optional[str] = None) -> bool:
    """Store a legacy summary. An all-empty summary is NOT stored (and does not
    stamp summarized_at), so the paper is retried later. Returns True if stored."""
    fields = (contribution, dataset, methods, summary)
    if not any((f or "").strip() for f in fields):
        return False
    conn.execute(
        """UPDATE papers SET contribution=?, dataset=?, methods=?, summary=?,
               summary_level=?, summary_source=?, summarized_at=datetime('now')
           WHERE id=?""",
        (*fields, level, source, pid),
    )
    return True


def set_note_path(conn, pid: str, note_path: str) -> None:
    conn.execute("UPDATE papers SET note_path=? WHERE id=?", (note_path, pid))


def note_path_owner(conn, note_path: str) -> Optional[str]:
    """Id of the paper that owns ``note_path`` (None if free)."""
    row = conn.execute("SELECT id FROM papers WHERE note_path = ? LIMIT 1",
                       (note_path,)).fetchone()
    return row[0] if row else None


def paper_refs(conn) -> dict[str, set[str]]:
    """paper id -> set of OpenAlex ids it references (stored ``refs``)."""
    return {r["id"]: set(_loads(r["refs"], []))
            for r in conn.execute("SELECT id, refs FROM papers")}


def edge_exists(conn, src: str, dst: str, rel: str) -> bool:
    return conn.execute("SELECT 1 FROM edges WHERE src=? AND dst=? AND rel=?",
                        (src, dst, rel)).fetchone() is not None


def add_edge(conn, src: str, dst: str, rel: str, theme: str = None, note: str = None):
    """Upsert an edge. A *new* raw theme label (different from the stored raw
    label) replaces the canonical one and marks the edge for re-consolidation;
    re-adding the same raw label keeps the consolidated canonical theme."""
    conn.execute(
        """INSERT INTO edges (src, dst, rel, theme, note, raw_theme, consolidated)
           VALUES (?,?,?,?,?,?,0)
           ON CONFLICT(src, dst, rel) DO UPDATE SET
             theme = CASE WHEN excluded.theme IS NULL
                            OR excluded.theme = coalesce(edges.raw_theme, edges.theme)
                          THEN edges.theme ELSE excluded.theme END,
             consolidated = CASE WHEN excluded.theme IS NULL
                            OR excluded.theme = coalesce(edges.raw_theme, edges.theme)
                          THEN edges.consolidated ELSE 0 END,
             raw_theme = coalesce(excluded.raw_theme, edges.raw_theme, edges.theme),
             note = coalesce(excluded.note, edges.note)""",
        (src, dst, rel, theme, note, theme),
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
        "SELECT DISTINCT theme FROM edges WHERE theme IS NOT NULL AND theme != '' "
        "ORDER BY theme")]


def count_themes(conn) -> int:
    return conn.execute(
        "SELECT COUNT(DISTINCT theme) FROM edges WHERE theme IS NOT NULL AND theme != ''"
    ).fetchone()[0]


def theme_labels(conn, *, consolidated: Optional[bool] = None, raw: bool = False) -> list[str]:
    """Distinct labels. ``raw=True`` returns original labels; ``consolidated``
    filters by the consolidation flag."""
    col = "coalesce(raw_theme, theme)" if raw else "theme"
    sql = f"SELECT DISTINCT {col} FROM edges WHERE theme IS NOT NULL AND theme != ''"
    if consolidated is not None:
        sql += " AND coalesce(consolidated,0) = ?"
        rows = conn.execute(sql + " ORDER BY 1", (1 if consolidated else 0,))
    else:
        rows = conn.execute(sql + " ORDER BY 1")
    return [r[0] for r in rows if r[0]]


def apply_theme_mapping(conn, mapping: dict[str, str], *, full: bool = False) -> int:
    """Apply a label mapping in ONE step (no chained remaps).

    Incremental (default): maps the ``theme`` of not-yet-consolidated edges.
    ``full=True``: maps every edge from its raw label. All themed edges end up
    ``consolidated=1``. Returns the number of edges whose theme changed.
    """
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _theme_map (old TEXT PRIMARY KEY, new TEXT)")
    conn.execute("DELETE FROM _theme_map")
    conn.executemany("INSERT OR REPLACE INTO _theme_map(old, new) VALUES (?, ?)",
                     [(o, n) for o, n in mapping.items() if o and n])
    src = "coalesce(edges.raw_theme, edges.theme)" if full else "edges.theme"
    where = "edges.theme IS NOT NULL" + ("" if full else " AND coalesce(edges.consolidated,0) = 0")
    before = conn.total_changes
    conn.execute(
        f"""UPDATE edges SET theme = (SELECT new FROM _theme_map WHERE old = {src})
            WHERE {where} AND {src} IN (SELECT old FROM _theme_map)
              AND edges.theme IS NOT (SELECT new FROM _theme_map WHERE old = {src})""")
    changed = conn.total_changes - before
    conn.execute(f"UPDATE edges SET consolidated = 1 WHERE {where}")
    conn.execute("DELETE FROM _theme_map")
    return changed


def all_papers(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM papers ORDER BY id").fetchall()


def builds_on_edges(conn) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM edges WHERE rel = 'builds_on' ORDER BY src, dst").fetchall()


# =========================================================================== corpus
CORPUS_COLS = ("id", "venue_key", "venue_name", "year", "track", "tier", "title",
               "authors", "abstract", "pdf_url", "landing_url", "doi", "arxiv_id",
               "openreview_id", "pub_date", "ext", "pdf_path", "text_chars",
               "ingested_at", "updated_at")


def _empty(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or \
        (isinstance(v, (list, tuple, dict)) and len(v) == 0)


def _decode_corpus(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["authors"] = _loads(d.get("authors"), [])
    d["ext"] = _loads(d.get("ext"), {})
    return d


def upsert_corpus(conn, rec: dict) -> None:
    """Insert or update one corpus record.

    Keys are corpus columns (unknown keys are ignored); ``authors`` is a list,
    ``ext`` a dict. On update, missing/None/empty values keep the stored value
    (coalesce) and ``ext`` is merged key-by-key. Sets ``updated_at``.
    """
    if not rec.get("id"):
        raise ValueError("upsert_corpus: rec['id'] is required")
    vals = {k: rec[k] for k in CORPUS_COLS if k in rec and not _empty(rec[k])}
    vals.pop("updated_at", None)
    if "authors" in vals:
        vals["authors"] = _jlist(vals["authors"])
    new_ext = vals.pop("ext", None)
    old = conn.execute("SELECT ext FROM corpus WHERE id = ?", (rec["id"],)).fetchone()
    if old is None:
        for req in ("venue_key", "venue_name", "title"):
            if req not in vals:
                raise ValueError(f"upsert_corpus: new record {rec['id']!r} needs {req!r}")
        vals["ext"] = _dumps(dict(new_ext or {}))
        vals["updated_at"] = _now()
        cols = list(vals)
        conn.execute(f"INSERT INTO corpus ({','.join(cols)}) VALUES "
                     f"({','.join('?' * len(cols))})", tuple(vals[c] for c in cols))
        return
    vals.pop("id")
    vals.pop("ingested_at", None)
    if new_ext:
        merged = _loads(old["ext"], {})
        merged.update(new_ext)
        vals["ext"] = _dumps(merged)
    vals["updated_at"] = _now()
    sets = ", ".join(f"{c} = ?" for c in vals)
    conn.execute(f"UPDATE corpus SET {sets} WHERE id = ?", (*vals.values(), rec["id"]))


def get_corpus(conn, pid: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM corpus WHERE id = ?", (pid,)).fetchone()
    return _decode_corpus(row) if row else None


def iter_corpus(conn, *, venue_keys: Optional[list[str]] = None) -> Iterator[dict]:
    """Yield decoded corpus records (ordered by venue_key, id)."""
    sql, args = "SELECT * FROM corpus", ()
    if venue_keys:
        sql += f" WHERE venue_key IN ({','.join('?' * len(venue_keys))})"
        args = tuple(venue_keys)
    for row in conn.execute(sql + " ORDER BY venue_key, id", args).fetchall():
        yield _decode_corpus(row)


def corpus_counts(conn) -> dict[str, dict]:
    """venue_key -> {'papers': n, 'with_abstract': n}."""
    return {r[0]: {"papers": r[1], "with_abstract": r[2]} for r in conn.execute(
        """SELECT venue_key, COUNT(*),
                  SUM(CASE WHEN abstract IS NOT NULL AND trim(abstract) != '' THEN 1 ELSE 0 END)
           FROM corpus GROUP BY venue_key ORDER BY venue_key""")}


def set_corpus_fields(conn, pid: str, **fields) -> None:
    """Set specific corpus columns (values replace; authors list / ext dict are
    JSON-encoded). Unknown column names raise ValueError. Sets updated_at."""
    bad = [k for k in fields if k not in CORPUS_COLS or k == "id"]
    if bad:
        raise ValueError(f"set_corpus_fields: unknown column(s) {bad}")
    if not fields:
        return
    vals = dict(fields)
    if "authors" in vals:
        vals["authors"] = _jlist(vals["authors"])
    if "ext" in vals:
        vals["ext"] = _dumps(dict(vals["ext"] or {}))
    vals.setdefault("updated_at", _now())
    sets = ", ".join(f"{c} = ?" for c in vals)
    conn.execute(f"UPDATE corpus SET {sets} WHERE id = ?", (*vals.values(), pid))


def fts_corpus_ids(conn, query: str, *, venue_keys: Optional[list[str]] = None) -> list[str]:
    """Corpus ids matching a raw FTS5 query (trusted topic queries), best first."""
    sql = ("SELECT c.id FROM corpus_fts f JOIN corpus c ON c.rowid = f.rowid "
           "WHERE corpus_fts MATCH ?")
    args: list[Any] = [query]
    if venue_keys:
        sql += f" AND c.venue_key IN ({','.join('?' * len(venue_keys))})"
        args += list(venue_keys)
    sql += " ORDER BY bm25(corpus_fts), c.id"
    return [r[0] for r in conn.execute(sql, args)]


def rebuild_corpus_fts(conn) -> None:
    """Rebuild corpus_fts from corpus (e.g. after a VACUUM renumbered rowids)."""
    conn.execute("INSERT INTO corpus_fts(corpus_fts) VALUES ('rebuild')")


# =========================================================================== topic hits
def set_topic_hit(conn, topic: str, pid: str, *, variant_hits, name_hits,
                  provisional: int, channel: str = "fts") -> None:
    conn.execute(
        """INSERT INTO topic_hits (topic, paper_id, variant_hits, name_hits, provisional,
                                   channel, screened_at)
           VALUES (?,?,?,?,?,?,datetime('now'))
           ON CONFLICT(topic, paper_id) DO UPDATE SET
             variant_hits=excluded.variant_hits, name_hits=excluded.name_hits,
             provisional=excluded.provisional, channel=excluded.channel,
             screened_at=excluded.screened_at""",
        (topic, pid, _jlist(variant_hits), _jlist(name_hits), int(provisional), channel),
    )


def get_topic_hits(conn, topic: str, *, min_provisional: int = 0) -> list[dict]:
    rows = conn.execute(
        """SELECT * FROM topic_hits WHERE topic = ? AND provisional >= ?
           ORDER BY provisional DESC, paper_id""", (topic, int(min_provisional))).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["variant_hits"] = _loads(d["variant_hits"], [])
        d["name_hits"] = _loads(d["name_hits"], [])
        out.append(d)
    return out


# =========================================================================== judgments
_JLIST_COLS = ("variants", "datasets", "methods", "frameworks")


def _opt_int(v: Any) -> Optional[int]:
    return None if v is None or v == "" else int(v)


def upsert_judgment(conn, topic: str, pid: str, *, judge: str, pass_: str = "abstract",
                    score: int, variants=(), d=None, m=None, f=None, datasets=(),
                    methods=(), frameworks=(), evidence_modality=None, domain=None,
                    rationale: str = "", judged_at: Optional[str] = None) -> None:
    """Insert/replace one judgment (key: topic, paper_id, judge, pass).
    ``score`` must be 0..3; ``judged_at`` defaults to now (ISO input is
    normalised to 'YYYY-MM-DD HH:MM:SS' UTC)."""
    score = int(score)
    if not 0 <= score <= 3:
        raise ValueError(f"judgment score must be 0..3, got {score}")
    if pass_ not in ("abstract", "fulltext"):
        raise ValueError(f"judgment pass must be 'abstract' or 'fulltext', got {pass_!r}")
    if not judge:
        raise ValueError("judgment judge is required")
    conn.execute(
        """INSERT INTO judgments (topic, paper_id, judge, pass, score, variants, d, m, f,
                                  datasets, methods, frameworks, evidence_modality, domain,
                                  rationale, judged_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, coalesce(?, datetime('now')))
           ON CONFLICT(topic, paper_id, judge, pass) DO UPDATE SET
             score=excluded.score, variants=excluded.variants, d=excluded.d, m=excluded.m,
             f=excluded.f, datasets=excluded.datasets, methods=excluded.methods,
             frameworks=excluded.frameworks, evidence_modality=excluded.evidence_modality,
             domain=excluded.domain, rationale=excluded.rationale,
             judged_at=excluded.judged_at""",
        (topic, pid, judge, pass_, score, _jlist(variants), _opt_int(d), _opt_int(m),
         _opt_int(f), _jlist(datasets), _jlist(methods), _jlist(frameworks),
         evidence_modality, domain, rationale or "", _norm_ts(judged_at)),
    )


def set_triage(conn, topic: str, pid: str, *, model: str, score: int, variants=(),
               why: str = "", input_: str = "abstract") -> None:
    """Upsert the glm semantic-triage result for one paper (score 0..3)."""
    score = int(score)
    if not 0 <= score <= 3:
        raise ValueError(f"triage score must be 0..3, got {score}")
    if input_ not in ("abstract", "title"):
        raise ValueError(f"triage input must be 'abstract' or 'title', got {input_!r}")
    conn.execute(
        """INSERT INTO triage (topic, paper_id, model, score, variants, why, input, triaged_at)
           VALUES (?,?,?,?,?,?,?, datetime('now'))
           ON CONFLICT(topic, paper_id) DO UPDATE SET model=excluded.model,
             score=excluded.score, variants=excluded.variants, why=excluded.why,
             input=excluded.input, triaged_at=excluded.triaged_at""",
        (topic, pid, model, score, _jlist(variants), why or "", input_),
    )


def get_triage(conn, topic: str, *, min_score: int = 0,
               input_: Optional[str] = None) -> list[dict]:
    sql = "SELECT * FROM triage WHERE topic = ? AND score >= ?"
    args: list = [topic, int(min_score)]
    if input_:
        sql += " AND input = ?"
        args.append(input_)
    out = []
    for r in conn.execute(sql + " ORDER BY paper_id", args):
        d = dict(r)
        d["variants"] = _loads(d["variants"], [])
        out.append(d)
    return out


def triaged_ids(conn, topic: str) -> set[str]:
    return {r[0] for r in conn.execute("SELECT paper_id FROM triage WHERE topic = ?", (topic,))}


def triage_counts(conn, topic: str) -> dict:
    """{'total': n, 'by_score': {0..3: n}, 'title_only': n}"""
    by = {s: 0 for s in range(4)}
    for s, n in conn.execute("SELECT score, count(*) FROM triage WHERE topic=? GROUP BY score",
                             (topic,)):
        by[int(s)] = n
    title = conn.execute("SELECT count(*) FROM triage WHERE topic=? AND input='title'",
                         (topic,)).fetchone()[0]
    return {"total": sum(by.values()), "by_score": by, "title_only": title}


def _decode_judgment(row: sqlite3.Row) -> dict:
    d = dict(row)
    for c in _JLIST_COLS:
        d[c] = _loads(d[c], [])
    d["rationale"] = d.get("rationale") or ""
    return d


def get_judgments(conn, topic: str, pid: Optional[str] = None) -> list[dict]:
    sql, args = "SELECT * FROM judgments WHERE topic = ?", [topic]
    if pid is not None:
        sql += " AND paper_id = ?"
        args.append(pid)
    rows = conn.execute(sql + " ORDER BY paper_id, judged_at, judge, pass", args)
    return [_decode_judgment(r) for r in rows]


def is_auto_judge(judge: str) -> bool:
    """True for LLM pre-screen judges (glm-*, or the configured screen model)."""
    j = (judge or "").strip()
    return j.lower().startswith("glm") or j == CFG.models.screen


def _judgment_rank(j: dict) -> tuple:
    # Precedence: curated (non-glm) > glm; 'fulltext' > 'abstract'; latest judged_at.
    return (not is_auto_judge(j["judge"]), j["pass"] == "fulltext",
            j.get("judged_at") or "", j["judge"])


def final_judgment(conn, topic: str, pid: str) -> Optional[dict]:
    """The authoritative judgment for one paper (None if unjudged).

    Precedence: non-glm (curated, e.g. 'claude-*') over glm; then 'fulltext'
    pass over 'abstract'; then latest judged_at (judge name breaks ties).
    """
    js = get_judgments(conn, topic, pid)
    return max(js, key=_judgment_rank) if js else None


def final_scores(conn, topic: str) -> dict[str, dict]:
    """paper_id -> final judgment (see :func:`final_judgment`) for all judged papers."""
    best: dict[str, dict] = {}
    for j in get_judgments(conn, topic):
        cur = best.get(j["paper_id"])
        if cur is None or _judgment_rank(j) > _judgment_rank(cur):
            best[j["paper_id"]] = j
    return dict(sorted(best.items()))


# =========================================================================== summaries v2
def set_summary_v2(conn, pid: str, *, model: str, level: str, source_chars: Optional[int],
                   data: dict) -> None:
    if level not in ("fulltext", "abstract"):
        raise ValueError(f"summary level must be 'fulltext' or 'abstract', got {level!r}")
    conn.execute(
        """INSERT INTO summaries (paper_id, model, level, source_chars, json, created_at)
           VALUES (?,?,?,?,?,datetime('now'))
           ON CONFLICT(paper_id) DO UPDATE SET model=excluded.model, level=excluded.level,
             source_chars=excluded.source_chars, json=excluded.json,
             created_at=excluded.created_at""",
        (pid, model, level, _opt_int(source_chars), _dumps(data)),
    )


def get_summary_v2(conn, pid: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM summaries WHERE paper_id = ?", (pid,)).fetchone()
    if not row:
        return None
    return {"model": row["model"], "level": row["level"], "source_chars": row["source_chars"],
            "created_at": row["created_at"], "data": _loads(row["json"], {})}


# =========================================================================== digests (v3)
DIGEST_COLS = ("version", "model", "think", "level", "source_chars", "coverage", "checks",
               "data", "seconds")
_DIGEST_JSON = ("coverage", "checks", "data")


def set_digest(conn, pid: str, **fields) -> None:
    """Insert or update the digest of one paper.

    ``fields`` are :data:`DIGEST_COLS` (``coverage`` / ``checks`` / ``data`` are
    dicts, JSON-encoded here). On update only the given columns change; every
    call stamps ``created_at``. Unknown names or a ``level`` other than
    'fulltext' / 'abstract' raise ValueError."""
    bad = [k for k in fields if k not in DIGEST_COLS]
    if bad:
        raise ValueError(f"set_digest: unknown column(s) {bad}")
    if "level" in fields and fields["level"] not in ("fulltext", "abstract"):
        raise ValueError(f"digest level must be 'fulltext' or 'abstract', got {fields['level']!r}")
    vals = dict(fields)
    for k in _DIGEST_JSON:
        if k in vals:
            vals[k] = None if vals[k] is None else _dumps(vals[k])
    if "source_chars" in vals:
        vals["source_chars"] = _opt_int(vals["source_chars"])
    if "seconds" in vals and vals["seconds"] is not None:
        vals["seconds"] = float(vals["seconds"])
    cols = list(vals)
    upd = ", ".join([f"{c}=excluded.{c}" for c in cols] + ["created_at=excluded.created_at"])
    conn.execute(
        f"""INSERT INTO digests (paper_id, {', '.join(cols + ['created_at'])})
            VALUES ({', '.join('?' * (len(cols) + 1))}, datetime('now'))
            ON CONFLICT(paper_id) DO UPDATE SET {upd}""",
        (pid, *(vals[c] for c in cols)),
    )


def get_digest(conn, pid: str) -> Optional[dict]:
    """``{paper_id, version, model, think, level, source_chars, coverage, checks,
    data, seconds, created_at}`` (JSON columns decoded, ``{}`` when empty) or None."""
    row = conn.execute("SELECT * FROM digests WHERE paper_id = ?", (pid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    for k in _DIGEST_JSON:
        d[k] = _loads(d.get(k), {})
    return d


# =========================================================================== works / refs
WORK_COLS = ("key", "title", "year", "venue", "doi", "arxiv_id", "openalex_id", "s2_id",
             "cited_by", "url", "paper_id")


def upsert_work(conn, w: dict) -> None:
    """Insert/update a cited work by ``key``; None/empty values keep stored ones."""
    if not w.get("key"):
        raise ValueError("upsert_work: w['key'] is required")
    vals = {k: w.get(k) for k in WORK_COLS}
    vals = {k: (None if _empty(v) else v) for k, v in vals.items()}
    upd = ", ".join(f"{c}=coalesce(excluded.{c}, works.{c})" for c in WORK_COLS if c != "key")
    conn.execute(
        f"""INSERT INTO works ({','.join(WORK_COLS)}, fetched_at)
            VALUES ({','.join('?' * len(WORK_COLS))}, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET {upd}, fetched_at=datetime('now')""",
        tuple(vals[c] for c in WORK_COLS),
    )


def get_work(conn, key: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM works WHERE key = ?", (key,)).fetchone()
    return dict(row) if row else None


def add_ref(conn, src: str, dst: str, *, source: str, is_key: bool = False,
            intent: Optional[str] = None, stance: Optional[str] = None,
            note: Optional[str] = None) -> None:
    """Upsert a reference edge. ``is_key`` is OR-ed; intent/stance/note are
    coalesced (new non-null wins); the first ``source`` is kept."""
    conn.execute(
        """INSERT INTO refs (src, dst, source, is_key, intent, stance, note)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(src, dst) DO UPDATE SET
             is_key = max(refs.is_key, excluded.is_key),
             intent = coalesce(excluded.intent, refs.intent),
             stance = coalesce(excluded.stance, refs.stance),
             note = coalesce(excluded.note, refs.note)""",
        (src, dst, source, 1 if is_key else 0, intent, stance, note),
    )


def refs_of(conn, src: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM refs WHERE src = ? ORDER BY dst", (src,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["is_key"] = bool(d["is_key"])
        out.append(d)
    return out


def set_paper_work(conn, pid: str, *, openalex_id: Optional[str] = None,
                   s2_id: Optional[str] = None, ref_count: Optional[int] = None,
                   resolved_via: Optional[str] = None) -> None:
    conn.execute(
        """INSERT INTO paper_works (paper_id, openalex_id, s2_id, ref_count, resolved_via,
                                    resolved_at)
           VALUES (?,?,?,?,?,datetime('now'))
           ON CONFLICT(paper_id) DO UPDATE SET
             openalex_id=coalesce(excluded.openalex_id, paper_works.openalex_id),
             s2_id=coalesce(excluded.s2_id, paper_works.s2_id),
             ref_count=coalesce(excluded.ref_count, paper_works.ref_count),
             resolved_via=coalesce(excluded.resolved_via, paper_works.resolved_via),
             resolved_at=excluded.resolved_at""",
        (pid, openalex_id, s2_id, _opt_int(ref_count), resolved_via),
    )


def get_paper_work(conn, pid: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM paper_works WHERE paper_id = ?", (pid,)).fetchone()
    return dict(row) if row else None


# =========================================================================== runs
def start_run(conn, cmd: str, args: dict) -> int:
    cur = conn.execute("INSERT INTO runs (cmd, args) VALUES (?, ?)", (cmd, _dumps(args or {})))
    return int(cur.lastrowid)


def finish_run(conn, run_id: int, stats: dict) -> None:
    conn.execute("UPDATE runs SET finished_at = datetime('now'), stats = ? WHERE id = ?",
                 (_dumps(stats or {}), run_id))
