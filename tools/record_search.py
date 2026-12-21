"""Ephemeral local search over explicitly selected public-source research pages.

No source acquisition, filesystem discovery, network, persistence, or publication.
Callers must establish eligibility; this module cannot establish privacy or rights.
"""
from dataclasses import dataclass
from datetime import date
import re
import sqlite3
from urllib.parse import urlsplit

KINDS = frozenset({"agenda", "report", "minutes", "bylaw", "transcript"})
MAX_PAGES = 5000
MAX_CHARS = 10_000_000
WORD = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(frozen=True)
class Page:
    municipality: str
    meeting_id: str
    meeting_date: str
    kind: str
    document_id: str
    sha256: str
    page: int
    source_url: str
    title: str
    text: str
    eligibility: str  # explicit caller assertion, NOT publication approval
    item: str = ""

    def validate(self):
        for value in (self.municipality, self.meeting_id, self.document_id, self.title):
            if not isinstance(value, str) or not value.strip() or len(value) > 500:
                raise ValueError("invalid record identity or title")
        if self.eligibility != "selected_public_source":
            raise ValueError("page not explicitly selected as public-source research")
        if self.kind not in KINDS or not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("invalid source kind or version")
        if type(self.page) is not int or self.page < 1:
            raise ValueError("invalid physical page")
        if not isinstance(self.meeting_date, str) or date.fromisoformat(self.meeting_date).isoformat() != self.meeting_date:
            raise ValueError("invalid ISO date")
        if not isinstance(self.source_url, str) or len(self.source_url) > 2048 or any(c.isspace() or ord(c) < 32 for c in self.source_url):
            raise ValueError("invalid source URL")
        u = urlsplit(self.source_url)
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            raise ValueError("source must be an HTTPS URL without credentials")
        if not isinstance(self.text, str) or not isinstance(self.item, str) or len(self.item) > 100:
            raise ValueError("invalid text or item")


def _expression(query, phrase):
    if not isinstance(query, str) or len(query) > 300:
        raise ValueError("query must contain at most 300 characters")
    tokens = WORD.findall(query)
    if not tokens or len(tokens) > 30:
        raise ValueError("query must contain 1–30 words")
    # Operators, wildcards and quotes from callers never enter FTS grammar.
    if phrase:
        return '"' + ' '.join(tokens) + '"'
    return ' AND '.join('"' + t + '"' for t in tokens)


def search(pages, query, *, municipality, kind=None, meeting_id=None,
           version=None, phrase=False, sort="relevance", limit=20, offset=0):
    """Return plain-text hits and count; every version remains separately visible.

    Scope must be explicit. Results are unverified research, never publishable by
    this function. Input must come from a vetted adapter, not arbitrary workspace
    scanning. Render snippets as text (never HTML).
    """
    if not isinstance(municipality, str) or not municipality.strip():
        raise ValueError("municipality scope required")
    if kind is not None and kind not in KINDS:
        raise ValueError("invalid kind")
    if version is not None and not re.fullmatch(r"[0-9a-f]{64}", version):
        raise ValueError("invalid version filter")
    if sort not in ("relevance", "newest"):
        raise ValueError("invalid sort")
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= MAX_PAGES:
        raise ValueError("invalid pagination")
    expression = _expression(query, phrase)
    rows, seen, chars = [], set(), 0
    for n, p in enumerate(pages):
        if n >= MAX_PAGES:
            raise ValueError("page limit exceeded")
        p.validate()
        chars += len(p.text) + len(p.title)
        if chars > MAX_CHARS:
            raise ValueError("corpus size limit exceeded")
        key = (p.municipality, p.meeting_id, p.document_id, p.sha256, p.page, p.item)
        if key in seen:
            raise ValueError("duplicate page identity")
        seen.add(key)
        if p.municipality == municipality:
            rows.append(p)
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE VIRTUAL TABLE records USING fts5(title, body, tokenize='unicode61')")
        con.execute("""CREATE TABLE refs (id INTEGER PRIMARY KEY, meeting_id TEXT, meeting_date TEXT,
                    kind TEXT, document_id TEXT, sha256 TEXT, page INT, source_url TEXT, item TEXT)""")
        con.executemany("INSERT INTO records(rowid,title,body) VALUES(?,?,?)",
                        ((i, p.title, p.text) for i, p in enumerate(rows, 1)))
        con.executemany("INSERT INTO refs VALUES(?,?,?,?,?,?,?,?,?)",
                        ((i, p.meeting_id, p.meeting_date, p.kind, p.document_id, p.sha256,
                          p.page, p.source_url, p.item) for i, p in enumerate(rows, 1)))
        filters, params = ["records MATCH ?"], [expression]
        for column, value in (("kind", kind), ("meeting_id", meeting_id), ("sha256", version)):
            if value is not None:
                filters.append("refs." + column + " = ?")
                params.append(value)
        where = " FROM records JOIN refs ON records.rowid=refs.id WHERE " + " AND ".join(filters)
        total = con.execute("SELECT count(*)" + where, params).fetchone()[0]
        order = ("bm25(records), " if sort == "relevance" else "") + "refs.meeting_date DESC, refs.meeting_id, refs.document_id, refs.sha256, refs.page, refs.item"
        con.row_factory = sqlite3.Row
        hits = con.execute("""SELECT records.title, snippet(records,1,'','',' … ',24) AS excerpt,
                    refs.meeting_id, refs.meeting_date, refs.kind, refs.document_id, refs.sha256,
                    refs.page, refs.source_url, refs.item""" + where + " ORDER BY " + order +
                    " LIMIT ? OFFSET ?", [*params, limit, offset]).fetchall()
        return {"municipality": municipality, "total": total, "status": "unverified_research",
                "hits": [dict(r) for r in hits]}
    finally:
        con.close()
