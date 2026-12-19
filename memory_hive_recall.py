"""Local-first HiveCode recall indexer for Memory Hive.

Python stdlib + SQLite only. Markdown files remain source of truth; the SQLite
index and visible HiveCodes are derived, rebuildable citation accelerators.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from typing import Iterable

DATE_RE = re.compile(r"(20\d{2})[-/](\d{2})[-/](\d{2})")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}")
SECRET_RE = re.compile(r"sk-[A-Za-z0-9]{12,}|FAKE_DO_NOT_USE_[A-Za-z0-9_-]+|[A-Za-z0-9_-]{24,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,}")
STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "from", "into", "about", "what",
    "how", "when", "where", "which", "who", "why", "are", "was", "were", "have",
    "has", "had", "not", "but", "can", "could", "should", "would", "will", "just",
    "your", "our", "you", "they", "them", "their", "its", "all", "any", "more",
    "some", "than", "then", "also", "been", "being", "use", "using", "used",
    "things", "stuff", "make", "made", "need", "want", "like", "get", "see",
}
BOILERPLATE_HEADINGS = {
    "what happened", "generalizable rule", "content", "facts", "preferences",
    "lessons learned", "how to add entries", "format", "summary", "context",
    "notes", "sources", "who", "projects", "boundaries", "themes", "quick facts",
    "whos active", "current priorities", "recent learnings", "documentation",
}


def _simhash64(text: str) -> str:
    """Compute a 64-bit token SimHash hex digest."""
    v = [0] * 64
    for tok in set(w.lower() for w in WORD_RE.findall(text) if w.lower() not in STOPWORDS):
        h = int(hashlib.md5(tok.encode("utf-8")).hexdigest()[:16], 16)
        for i in range(64):
            v[i] += 1 if (h >> i) & 1 else -1
    out = 0
    for i in range(64):
        if v[i] > 0:
            out |= 1 << i
    return f"{out:016x}"


@dataclass(frozen=True)
class Chunk:
    rel_path: str
    kind: str
    text: str
    start_line: int
    end_line: int
    start_byte: int
    end_byte: int
    heading_path: str = ""
    code: str = ""
    chunk_id: int = 0

    @property
    def source_key(self) -> str:
        return f"{self.rel_path}:{self.kind}:{self.start_line}-{self.end_line}"


@dataclass(frozen=True)
class FileRecord:
    rel_path: str
    kind: str
    agent: str
    sha256: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class CodeRecord:
    code: str
    source_key: str
    rel_path: str
    start_line: int
    end_line: int
    checksum: str


@dataclass(frozen=True)
class BuildResult:
    hive_root: Path
    db_path: Path
    files: dict[str, FileRecord]
    chunks: list[Chunk]
    codes: list[CodeRecord]

    @property
    def visible_codes(self) -> list[str]:
        return [record.code for record in self.codes]

    @property
    def chunk_hashes(self) -> dict[str, str]:
        return {record.source_key: record.checksum for record in self.codes}


@dataclass(frozen=True)
class DriftResult:
    changed_chunks: int
    unchanged_chunks: int


@dataclass(frozen=True)
class IndexStatus:
    schema_version: str
    file_count: int
    chunk_count: int
    code_count: int
    fts5: str
    db_bytes: int


@dataclass(frozen=True)
class Citation:
    rel_path: str
    start_line: int
    end_line: int
    start_byte: int
    end_byte: int
    agent: str
    kind: str


@dataclass(frozen=True)
class QueryResult:
    chunk_id: int
    code: str
    score: float
    reason: str
    citation: Citation
    snippet: str


@dataclass(frozen=True)
class ResolveResult:
    chunk_id: int
    code: str
    citation: Citation
    text: str
    status: str
    guidance: str
    stale: bool


@dataclass(frozen=True)
class BundleResult:
    text: str
    estimated_tokens: int
    results: list[QueryResult]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _base36_from_hex(hex_text: str, length: int = 6) -> str:
    n = int(hex_text[:16], 16)
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, rem = divmod(n, 36)
        out = alphabet[rem] + out
    return (out or "0")[-length:].rjust(length, "0")


def _line_offsets(raw: bytes) -> list[int]:
    offsets = [0]
    for i, b in enumerate(raw):
        if b == 10:
            offsets.append(i + 1)
    return offsets


def _span(offsets: list[int], raw_len: int, start_line: int, end_line: int) -> tuple[int, int]:
    start = offsets[start_line - 1]
    end = offsets[end_line] if end_line < len(offsets) else raw_len
    return start, end


def _rel(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def classify_file(rel_path: str) -> tuple[str, str]:
    parts = rel_path.split("/")
    if parts[:1] == ["agents"] and len(parts) >= 3:
        return "agent", parts[1]
    if parts[:2] == ["learnings", "raw"] and len(parts) >= 4:
        return "learning", parts[2]
    if parts[:2] == ["learnings", "distilled"]:
        return "distilled", "-"
    if parts[:1] == ["knowledge"]:
        return "knowledge", "-"
    if parts[:1] == ["registry"]:
        return "registry", "-"
    if parts[:1] == ["tasks"]:
        return "task", "-"
    if rel_path == "index.md":
        return "index", "-"
    return "other", "-"


def _heading_path(levels: dict[int, str]) -> str:
    return " > ".join(levels[i] for i in sorted(levels) if levels[i])


def _is_heading(line: str) -> bool:
    return bool(re.match(r"^#{1,6}\s+", line))


def _is_bullet(line: str) -> bool:
    return bool(re.match(r"^\s*([-*+] |\d+\. )", line))


def _is_log_line(line: str) -> bool:
    return bool(re.match(r"^\d{4}-\d{2}-\d{2}\s+[—-]\s+", line))


def _emit(rel_path: str, kind: str, text_lines: list[str], start_line: int, end_line: int, offsets: list[int], raw_len: int, heading: str) -> Chunk:
    start_byte, end_byte = _span(offsets, raw_len, start_line, end_line)
    return Chunk(rel_path, kind, "".join(text_lines), start_line, end_line, start_byte, end_byte, heading)


def chunk_file(path: Path, *, hive_root: Path | None = None) -> list[Chunk]:
    hive_root = hive_root or path.parent
    rel_path = _rel(path, hive_root)
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    lines = text.splitlines(keepends=True)
    offsets = _line_offsets(raw)
    chunks: list[Chunk] = []
    headings: dict[int, str] = {}
    i = 0

    if lines and lines[0].strip() == "---":
        j = 1
        while j < len(lines) and lines[j].strip() != "---":
            j += 1
        if j < len(lines):
            end = j + 1
            chunks.append(_emit(rel_path, "frontmatter", lines[0:end], 1, end, offsets, len(raw), ""))
            i = end

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        line_no = i + 1
        if not stripped:
            i += 1
            continue
        if _is_heading(line):
            m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line.rstrip("\n"))
            level = len(m.group(1)) if m else 1
            h_title = (m.group(2).strip() if m else stripped.lstrip("# "))
            headings = {k: v for k, v in headings.items() if k < level}
            headings[level] = h_title
            h_norm = re.sub(r"[^a-z0-9 ]+", "", h_title.lower()).strip()
            if h_norm not in BOILERPLATE_HEADINGS and len(WORD_RE.findall(h_title)) >= 4:
                chunks.append(_emit(rel_path, "heading_section", [line], line_no, line_no, offsets, len(raw), _heading_path(headings)))
            i += 1
            continue
        if line.startswith("```"):
            start = i
            i += 1
            while i < len(lines):
                if lines[i].startswith("```"):
                    i += 1
                    break
                i += 1
            chunks.append(_emit(rel_path, "code_block", lines[start:i], start + 1, i, offsets, len(raw), _heading_path(headings)))
            continue
        if _is_log_line(line):
            chunks.append(_emit(rel_path, "log_line", [line], line_no, line_no, offsets, len(raw), _heading_path(headings)))
            i += 1
            continue
        if _is_bullet(line):
            start = i
            i += 1
            while i < len(lines) and lines[i].strip() and (lines[i].startswith("  ") or lines[i].startswith("\t")):
                i += 1
            chunks.append(_emit(rel_path, "bullet", lines[start:i], start + 1, i, offsets, len(raw), _heading_path(headings)))
            continue
        if line.lstrip().startswith("|"):
            start = i
            i += 1
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                i += 1
            chunks.append(_emit(rel_path, "table", lines[start:i], start + 1, i, offsets, len(raw), _heading_path(headings)))
            continue
        start = i
        i += 1
        while i < len(lines):
            nxt = lines[i]
            if not nxt.strip() or _is_heading(nxt) or nxt.startswith("```") or _is_bullet(nxt) or _is_log_line(nxt) or nxt.lstrip().startswith("|"):
                break
            i += 1
        chunks.append(_emit(rel_path, "paragraph", lines[start:i], start + 1, i, offsets, len(raw), _heading_path(headings)))
    return chunks


def _date_code(rel_path: str, text: str) -> str:
    m = DATE_RE.search(rel_path) or DATE_RE.search(text)
    return f"{m.group(1)[2:]}{m.group(2)}{m.group(3)}" if m else "000000"


def _topic_code(text: str, heading_path: str) -> str:
    words = [w.lower().strip("_-") for w in WORD_RE.findall((heading_path + " " + text).lower())]
    stop = {"the", "and", "for", "with", "this", "that", "must", "should", "source", "line", "lines"}
    words = [w for w in words if w not in stop]
    return ("-".join(words[:2])[:18].strip("-") or "ctx") if words else "ctx"


def _kind_code(kind: str) -> str:
    return {
        "frontmatter": "0f", "heading_section": "0h", "bullet": "0b",
        "log_line": "0l", "paragraph": "0p", "code_block": "0c", "table": "0t",
    }.get(kind, "0x")


def make_code(chunk: Chunk, agent: str, used: dict[str, int] | None = None) -> str:
    text_hash = _sha256(chunk.text.encode("utf-8"))
    sig = _base36_from_hex(_sha256((chunk.rel_path + "\n" + chunk.heading_path + "\n" + chunk.text.lower()).encode("utf-8")), 7)
    base = ":".join(["hc", "v1", _kind_code(chunk.kind), agent or "-", _date_code(chunk.rel_path, chunk.text), _topic_code(chunk.text, chunk.heading_path), sig, text_hash[:8]])
    if used is None:
        return base
    n = used.get(base, 0)
    used[base] = n + 1
    return base if n == 0 else f"{base}~{n+1}"


def iter_markdown_files(hive_root: Path) -> Iterable[Path]:
    skip = {".git", ".hivecode", ".checkpoints", "_archive", "_archived", "node_modules", "__pycache__"}
    for path in sorted(hive_root.rglob("*.md")):
        if not any(part in skip for part in path.parts):
            yield path


def _db_path(hive_root: Path) -> Path:
    return hive_root / ".hivecode" / "index.sqlite"


def _freshness_marker_age(hive_root: str | os.PathLike[str]) -> float | None:
    """Seconds since the index was last confirmed fresh, or None if unknown.

    Unknown (missing, unreadable, malformed) is treated as expired by callers.
    """
    try:
        marker = _db_path(Path(hive_root)).parent / ".recall-fresh"
        ts = float(marker.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return time.time() - ts


def _touch_freshness_marker(hive_root: str | os.PathLike[str]) -> None:
    """Record the moment the index was last confirmed fresh.

    The wrapper's recall fast path treats a marker younger than
    MEMORY_HIVE_RECALL_TTL as proof of freshness and skips its find-based
    staleness check; every successful update or build rewrites it. Best-effort:
    a failed marker write must never fail the update itself.
    """
    try:
        marker_dir = _db_path(Path(hive_root)).parent
        marker = marker_dir / ".recall-fresh"
        tmp = marker_dir / f".recall-fresh.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(f"{int(time.time())}\n")
        os.replace(tmp, marker)
    except OSError:
        pass


def _invalidate_freshness(hive_root: str | os.PathLike[str]) -> None:
    """Force the next recall to reindex.

    The wrapper skips its staleness check while the freshness marker is younger
    than MEMORY_HIVE_RECALL_TTL (45s by default). Any write through the CLI or
    MCP path drops the marker so a line learned a second ago is recallable a
    second later, instead of after the TTL.
    """
    try:
        (_db_path(Path(hive_root)).parent / ".recall-fresh").unlink()
    except OSError:
        pass


def _init_db(con: sqlite3.Connection) -> str:
    con.executescript("""
    PRAGMA journal_mode=WAL;
    PRAGMA synchronous=NORMAL;
    PRAGMA temp_store=MEMORY;
    PRAGMA mmap_size=268435456;
    DROP TABLE IF EXISTS chunks_fts;
    DROP TABLE IF EXISTS skill_fts;
    DROP TABLE IF EXISTS files;
    DROP TABLE IF EXISTS chunks;
    DROP TABLE IF EXISTS codes;
    DROP TABLE IF EXISTS tokens;
    DROP TABLE IF EXISTS sketches;
    DROP TABLE IF EXISTS skills;
    DROP TABLE IF EXISTS bundle_cache;
    DROP TABLE IF EXISTS access_log;
    DROP TABLE IF EXISTS meta;
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE files (id INTEGER PRIMARY KEY, rel_path TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, agent TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, indexed_at INTEGER NOT NULL);
    CREATE TABLE chunks (id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL, ordinal INTEGER NOT NULL, chunk_type TEXT NOT NULL, heading_path TEXT NOT NULL, start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, start_byte INTEGER NOT NULL, end_byte INTEGER NOT NULL, text_sha256 TEXT NOT NULL, text TEXT NOT NULL, source_key TEXT NOT NULL, FOREIGN KEY(file_id) REFERENCES files(id));
    CREATE TABLE codes (chunk_id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, checksum TEXT NOT NULL, FOREIGN KEY(chunk_id) REFERENCES chunks(id));
    CREATE TABLE tokens (chunk_id INTEGER NOT NULL, token TEXT NOT NULL, weight REAL NOT NULL);
    CREATE TABLE sketches (chunk_id INTEGER PRIMARY KEY, simhash64 TEXT NOT NULL);
    CREATE TABLE skills (id INTEGER PRIMARY KEY, name TEXT NOT NULL, rel_path TEXT NOT NULL, description TEXT NOT NULL, tags TEXT NOT NULL, text TEXT NOT NULL, sha256 TEXT NOT NULL);
    CREATE TABLE bundle_cache (cache_key TEXT PRIMARY KEY, created_at TEXT NOT NULL, source_fingerprint TEXT NOT NULL, query TEXT NOT NULL, agent TEXT, max_tokens INTEGER NOT NULL, payload_json TEXT NOT NULL);
    CREATE TABLE access_log (ts TEXT NOT NULL, query_hash TEXT NOT NULL, chunk_id INTEGER NOT NULL, action TEXT NOT NULL, agent TEXT, task_kind TEXT);
    CREATE INDEX idx_files_rel_path ON files(rel_path);
    CREATE INDEX idx_files_hash ON files(sha256);
    CREATE INDEX idx_chunks_file ON chunks(file_id);
    CREATE INDEX idx_codes_code ON codes(code);
    CREATE INDEX idx_tokens_token ON tokens(token);
    CREATE INDEX idx_tokens_chunk ON tokens(chunk_id);
    CREATE INDEX idx_access_chunk ON access_log(chunk_id);
    """)
    try:
        con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(text, heading_path, rel_path)")
        con.execute("CREATE VIRTUAL TABLE skill_fts USING fts5(name, description, tags, text, rel_path)")
        return "available"
    except sqlite3.OperationalError:
        return "unavailable"


def _index_markdown_file(
    con: sqlite3.Connection,
    root: Path,
    path: Path,
    *,
    used_codes: dict[str, int],
    fts5: str,
    indexed_at: int,
    data: bytes | None = None,
) -> tuple[FileRecord, list[Chunk], list[CodeRecord]]:
    rel_path = _rel(path, root)
    data = path.read_bytes() if data is None else data
    stat = path.stat()
    kind, agent = classify_file(rel_path)
    record = FileRecord(rel_path, kind, agent, _sha256(data), len(data), int(stat.st_mtime_ns))
    cur = con.execute(
        "INSERT INTO files(rel_path, kind, agent, sha256, size, mtime_ns, indexed_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
        (record.rel_path, record.kind, record.agent, record.sha256, record.size, record.mtime_ns, indexed_at),
    )
    file_id_raw = cur.lastrowid
    if file_id_raw is None:
        raise RuntimeError(f"failed to index file: {rel_path}")
    file_id = int(file_id_raw)
    chunks: list[Chunk] = []
    codes: list[CodeRecord] = []
    for ordinal, chunk in enumerate(chunk_file(path, hive_root=root), start=1):
        code = make_code(chunk, agent, used_codes)
        checksum = _sha256(chunk.text.encode("utf-8"))
        ccur = con.execute(
            """INSERT INTO chunks(file_id, ordinal, chunk_type, heading_path, start_line, end_line, start_byte, end_byte, text_sha256, text, source_key) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (file_id, ordinal, chunk.kind, chunk.heading_path, chunk.start_line, chunk.end_line, chunk.start_byte, chunk.end_byte, checksum, chunk.text, chunk.source_key),
        )
        chunk_id_raw = ccur.lastrowid
        if chunk_id_raw is None:
            raise RuntimeError(f"failed to index chunk in {rel_path}:{chunk.start_line}-{chunk.end_line}")
        chunk_id = int(chunk_id_raw)
        chunk_with_code = Chunk(**{**asdict(chunk), "code": code, "chunk_id": chunk_id})
        chunks.append(chunk_with_code)
        con.execute("INSERT INTO codes(chunk_id, code, checksum) VALUES(?, ?, ?)", (chunk_id, code, checksum))
        if fts5 == "available":
            con.execute("INSERT INTO chunks_fts(rowid, text, heading_path, rel_path) VALUES(?, ?, ?, ?)", (chunk_id, chunk.text, chunk.heading_path, rel_path))
        con.execute("INSERT INTO sketches(chunk_id, simhash64) VALUES(?, ?)", (chunk_id, _simhash64(chunk.text)))
        codes.append(CodeRecord(code, chunk.source_key, rel_path, chunk.start_line, chunk.end_line, checksum))
    return record, chunks, codes


def _code_base_and_count(code: str) -> tuple[str, int]:
    base, sep, suffix = code.rpartition("~")
    if sep and suffix.isdigit():
        return base, int(suffix)
    return code, 1


def _load_used_codes(con: sqlite3.Connection) -> dict[str, int]:
    used: dict[str, int] = {}
    for row in con.execute("SELECT code FROM codes"):
        base, count = _code_base_and_count(row[0])
        used[base] = max(used.get(base, 0), count)
    return used


def _delete_indexed_file(con: sqlite3.Connection, rel_path: str) -> int:
    row = con.execute("SELECT id FROM files WHERE rel_path=?", (rel_path,)).fetchone()
    if row is None:
        return 0
    file_id = int(row[0])
    cnt_row = con.execute("SELECT COUNT(*) FROM chunks WHERE file_id=?", (file_id,)).fetchone()
    cnt = int(cnt_row[0]) if cnt_row else 0
    if cnt > 0:
        sub = "SELECT id FROM chunks WHERE file_id=?"
        try:
            con.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({sub})", (file_id,))
        except sqlite3.OperationalError:
            pass
        for tbl in ("tokens", "sketches", "codes", "access_log"):
            con.execute(f"DELETE FROM {tbl} WHERE chunk_id IN ({sub})", (file_id,))
        con.execute("DELETE FROM chunks WHERE file_id=?", (file_id,))
    con.execute("DELETE FROM files WHERE id=?", (file_id,))
    return cnt


def build_index(hive_root: str | os.PathLike[str], *, force: bool = False) -> BuildResult:
    root = Path(hive_root).resolve()
    db_path = _db_path(root)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    files: dict[str, FileRecord] = {}
    chunks: list[Chunk] = []
    codes: list[CodeRecord] = []
    used_codes: dict[str, int] = {}
    with sqlite3.connect(str(db_path)) as con:
        fts5 = _init_db(con)
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', '1')")
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('fts5', ?)", (fts5,))
        now = int(time.time())
        for path in iter_markdown_files(root):
            record, file_chunks, file_codes = _index_markdown_file(con, root, path, used_codes=used_codes, fts5=fts5, indexed_at=now)
            files[record.rel_path] = record
            chunks.extend(file_chunks)
            codes.extend(file_codes)
        con.commit()
    try:
        build_skill_index(root)
    except Exception:
        pass
    _touch_freshness_marker(root)
    return BuildResult(root, db_path, files, chunks, codes)


def compare_code_sets(before: list[str], after: list[str]) -> DriftResult:
    before_set, after_set = set(before), set(after)
    return DriftResult(len(before_set.symmetric_difference(after_set)), len(before_set & after_set))


def _connect_existing(hive_root: str | os.PathLike[str]) -> sqlite3.Connection:
    root = Path(hive_root).resolve()
    db_path = _db_path(root)
    if not db_path.exists():
        raise FileNotFoundError(f"HiveCode index missing at {db_path}; run recall build first")
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    return con


def index_status(hive_root: str | os.PathLike[str]) -> IndexStatus:
    root = Path(hive_root).resolve()
    db_path = _db_path(root)
    with _connect_existing(root) as con:
        def scalar(sql: str, default=0):
            row = con.execute(sql).fetchone()
            return row[0] if row and row[0] is not None else default
        return IndexStatus(
            schema_version=str(scalar("SELECT value FROM meta WHERE key='schema_version'", "")),
            file_count=int(scalar("SELECT count(*) FROM files")),
            chunk_count=int(scalar("SELECT count(*) FROM chunks")),
            code_count=int(scalar("SELECT count(*) FROM codes")),
            fts5=str(scalar("SELECT value FROM meta WHERE key='fts5'", "unavailable")),
            db_bytes=db_path.stat().st_size,
        )


def get_file_record(hive_root: str | os.PathLike[str], rel_path: str) -> FileRecord:
    with _connect_existing(hive_root) as con:
        row = con.execute("SELECT rel_path, kind, agent, sha256, size, mtime_ns FROM files WHERE rel_path = ?", (rel_path,)).fetchone()
    if row is None:
        raise KeyError(rel_path)
    return FileRecord(row["rel_path"], row["kind"], row["agent"], row["sha256"], int(row["size"]), int(row["mtime_ns"]))


def stats(hive_root: str | os.PathLike[str]) -> dict[str, int]:
    status = index_status(hive_root)
    with _connect_existing(hive_root) as con:
        token_count = int(con.execute("SELECT count(*) FROM tokens").fetchone()[0])
    return {"files": status.file_count, "chunks": status.chunk_count, "tokens": token_count, "codes": status.code_count, "db_bytes": status.db_bytes}


def _indexed_file_rows(hive_root: str | os.PathLike[str]) -> list[sqlite3.Row]:
    with _connect_existing(hive_root) as con:
        return con.execute("SELECT rel_path, sha256, size, mtime_ns FROM files ORDER BY rel_path").fetchall()


def source_fingerprint(hive_root: str | os.PathLike[str]) -> str:
    parts = []
    for row in _indexed_file_rows(hive_root):
        parts.append(f"{row['rel_path']}:{row['sha256']}:{row['size']}:{row['mtime_ns']}")
    return _sha256("\n".join(parts).encode("utf-8"))


def doctor(hive_root: str | os.PathLike[str]) -> dict[str, object]:
    root = Path(hive_root).resolve()
    status = index_status(root)
    stale: list[str] = []
    missing: list[str] = []
    for row in _indexed_file_rows(root):
        path = root / row["rel_path"]
        if not path.exists():
            stale.append(row["rel_path"])
            missing.append(row["rel_path"])
            continue
        data = path.read_bytes()
        if _sha256(data) != row["sha256"] or path.stat().st_mtime_ns != int(row["mtime_ns"]):
            stale.append(row["rel_path"])
    return {"ok": len(stale) == 0, "schema_version": status.schema_version, "fts5": status.fts5 == "available", "files_indexed": status.file_count, "stale_files": stale, "missing_files": missing, "source_fingerprint": source_fingerprint(root)}


def update_index(hive_root: str | os.PathLike[str]) -> dict[str, int | str]:
    root = Path(hive_root).resolve()
    existing = {row["rel_path"]: row for row in _indexed_file_rows(root)}
    current_paths: set[str] = set()
    changed_files: list[tuple[Path, bytes]] = []
    touched_updates: list[tuple[int, int, str]] = []
    skipped = 0
    touched_same_content = 0
    now_ts = int(time.time())

    for path in iter_markdown_files(root):
        rel_path = _rel(path, root)
        current_paths.add(rel_path)
        st = path.stat()
        row = existing.get(rel_path)
        size = int(st.st_size)
        mtime_ns = int(st.st_mtime_ns)
        if row and int(row["size"]) == size and int(row["mtime_ns"]) == mtime_ns:
            skipped += 1
            continue
        data = path.read_bytes()
        sha = _sha256(data)
        if row and row["sha256"] == sha and int(row["size"]) == size:
            touched_same_content += 1
            skipped += 1
            touched_updates.append((mtime_ns, now_ts, rel_path))
            continue
        changed_files.append((path, data))

    if touched_updates:
        with _connect_existing(root) as con:
            con.executemany("UPDATE files SET mtime_ns=?, indexed_at=? WHERE rel_path=?", touched_updates)
            con.commit()

    deleted_paths = sorted(set(existing) - current_paths)
    if changed_files or deleted_paths:
        with _connect_existing(root) as con:
            fts_row = con.execute("SELECT value FROM meta WHERE key='fts5'").fetchone()
            fts5 = str(fts_row[0]) if fts_row else "unavailable"
            for rel_path in sorted([_rel(path, root) for path, _ in changed_files] + deleted_paths):
                _delete_indexed_file(con, rel_path)
            used_codes = _load_used_codes(con)
            now = int(time.time())
            for path, data in sorted(changed_files, key=lambda item: _rel(item[0], root)):
                _index_markdown_file(con, root, path, used_codes=used_codes, fts5=fts5, indexed_at=now, data=data)
            con.commit()

    _touch_freshness_marker(root)
    return {
        "ok": 1,
        "changed_files": len(changed_files),
        "skipped_files": skipped,
        "deleted_files": len(deleted_paths),
        "touched_same_content": touched_same_content,
        "source_fingerprint": source_fingerprint(root),
    }


def gc_index(hive_root: str | os.PathLike[str]) -> dict[str, int]:
    """Remove stale entries from the index without destroying the whole index."""
    root = Path(hive_root).resolve()
    stale = doctor(root)["stale_files"]
    removed = 0
    if not stale:
        return {"removed_files": 0}
    try:
        with _connect_existing(root) as conn:
            for stale_path in stale:
                removed += _delete_indexed_file(conn, str(stale_path))
            conn.commit()
    except Exception:
        # Fall back to full rebuild if incremental cleanup fails
        build_index(root, force=True)
        removed = len(stale)
    return {"removed_files": removed}


def _citation(row: sqlite3.Row) -> Citation:
    return Citation(row["rel_path"], int(row["start_line"]), int(row["end_line"]), int(row["start_byte"]), int(row["end_byte"]), row["agent"], row["kind"])


def _query_terms(text: str) -> list[str]:
    raw = [w.lower() for w in WORD_RE.findall(text)]
    filtered = [w for w in raw if w not in STOPWORDS]
    return filtered or raw


def _authority_multiplier(rel_path: str, kind: str) -> float:
    rp = rel_path.lower()
    if kind in ("knowledge", "distilled") or rp.startswith(("knowledge/", "learnings/distilled/")):
        mult = 2.6
    elif rp.endswith("memory.md") or rp.endswith("writing-voice.md"):
        mult = 2.0
    elif kind == "learning" or rp.startswith("learnings/raw/"):
        mult = 1.35
    else:
        mult = 0.85
    if "2026-12" in rp:
        mult *= 1.15
    elif "2026-10" in rp or "2026-11" in rp:
        mult *= 1.08
    return mult


def _score(text: str, heading: str, rel_path: str, q_terms: list[str]) -> float:
    hay = (text + " " + heading + " " + rel_path).lower()
    if not q_terms:
        return 0.0
    exact = " ".join(q_terms)
    score = 10.0 if exact and exact in hay else 0.0
    for term in q_terms:
        score += hay.count(term) * 3.0
    return score


def _fts_query_text(text: str) -> str:
    terms = _query_terms(text)
    # Quote tokens so hyphenated user phrases split into safe FTS terms instead
    # of being parsed as column/filter syntax.
    return " OR ".join(f'"{t}"' for t in terms) if terms else text.replace('"', ' ')


def _query_rows(hive_root: str | os.PathLike[str], text: str, *, limit: int, for_agent: str | None = None, use_fts: bool = True) -> list[sqlite3.Row]:
    terms = _query_terms(text)
    cand_limit = max(limit * 12, 80)
    with _connect_existing(hive_root) as con:
        meta_row = con.execute("SELECT value FROM meta WHERE key='fts5'").fetchone()
        status = str(meta_row[0]) if meta_row else "unavailable"
        rows: list[sqlite3.Row] = []
        if use_fts and status == "available" and terms:
            sql = """SELECT ch.id AS chunk_id, co.code, ch.text, ch.heading_path, ch.start_line, ch.end_line, ch.start_byte, ch.end_byte, f.rel_path, f.kind, f.agent, bm25(chunks_fts) AS bm25_score, ch.chunk_type AS chunk_type
                     FROM chunks_fts
                     JOIN chunks ch ON ch.id = chunks_fts.rowid
                     JOIN files f ON f.id=ch.file_id
                     JOIN codes co ON co.chunk_id=ch.id
                     WHERE chunks_fts MATCH ?"""
            params: list[object] = [_fts_query_text(text)]
            if for_agent:
                sql += " AND (f.kind != 'agent' OR f.agent IN (?, 'main'))"
                params.append(for_agent)
            sql += " ORDER BY bm25_score ASC, f.rel_path ASC, ch.start_line ASC LIMIT ?"
            params.append(cand_limit)
            rows = con.execute(sql, params).fetchall()
        if not rows and terms:
            sql = """SELECT ch.id AS chunk_id, co.code, ch.text, ch.heading_path, ch.start_line, ch.end_line, ch.start_byte, ch.end_byte, f.rel_path, f.kind, f.agent, ch.chunk_type AS chunk_type
                     FROM chunks ch JOIN files f ON f.id=ch.file_id JOIN codes co ON co.chunk_id=ch.id"""
            params = []
            if for_agent:
                sql += " WHERE (f.kind != 'agent' OR f.agent IN (?, 'main'))"
                params.append(for_agent)
            sql += " ORDER BY ch.id DESC LIMIT ?"
            params.append(cand_limit * 4)
            rows = con.execute(sql, params).fetchall()

        # Hebbian access_log boost scoped strictly to candidate chunk_ids
        access_counts: dict[int, int] = {}
        if rows:
            cids = [int(r["chunk_id"]) for r in rows]
            placeholders = ",".join("?" for _ in cids)
            try:
                for cid, cnt in con.execute(f"SELECT chunk_id, COUNT(*) FROM access_log WHERE chunk_id IN ({placeholders}) GROUP BY chunk_id", cids):
                    access_counts[int(cid)] = int(cnt)
            except sqlite3.OperationalError:
                pass

    ranked = []
    for row in rows:
        # Frontmatter is metadata (date/agent/context/confidence), not memory;
        # spending a bundle slot on it pushes real content out of the budget.
        if "chunk_type" in row.keys() and row["chunk_type"] == "frontmatter":
            continue
        raw_txt = row["text"].strip()
        if raw_txt.startswith("#"):
            h_clean = re.sub(r"[^a-z0-9 ]+", "", raw_txt.lstrip("#").strip().lower()).strip()
            if h_clean in BOILERPLATE_HEADINGS:
                continue
        base = _score(row["text"], row["heading_path"], row["rel_path"], terms)
        if base <= 0:
            continue
        mult = _authority_multiplier(row["rel_path"], row["kind"])
        agent_boost = 1.25 if (for_agent and row["agent"] == for_agent) else 1.0
        hebbian = 1.0 + 0.05 * math.log1p(access_counts.get(int(row["chunk_id"]), 0))
        ranked.append((base * mult * agent_boost * hebbian, row))

    ranked.sort(key=lambda x: (-x[0], x[1]["rel_path"], x[1]["start_line"]))

    # Enforce per-file diversity cap and normalized-body deduplication across both query() and bundle()
    out: list[sqlite3.Row] = []
    per_file: dict[str, int] = {}
    seen_norm: set[str] = set()
    for _, row in ranked:
        rp = row["rel_path"]
        if per_file.get(rp, 0) >= 2:
            continue
        norm_body = re.sub(r"[^a-z0-9]+", " ", re.sub(r"^#+\s*", "", row["text"].strip()).lower()).strip()
        if len(norm_body) < 8 or norm_body in seen_norm:
            continue
        seen_norm.add(norm_body)
        per_file[rp] = per_file.get(rp, 0) + 1
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _redact(text: str) -> str:
    return SECRET_RE.sub("[REDACTED]", text)


def sanitize_name(raw: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", raw.strip().lower())
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s[:32]


QUIET_HEARTBEAT_RE = re.compile(
    r"("
    r"\bquiet[- ](?:pass|window|exit|verification\s+tick|with-receipt\s+tick|receipt\s+tick)\b|"
    r"\bfully\s+quiet\b|\bno\s+new\s+activity\b|\b0\s+new\s+activity\b|"
    r"\bsteady,\s*no\s+writes\b|\b0\s+new\s+arrivals\b[^\n]*\b0\s+archived\b|"
    r"\b0\s+replies,\s*0\s+drafts,\s*0\s+apps\b|"
    r"\b(?:clean|sweep\s+clean|clean\s+watchdog)\s+pass\b[^\n]*\b0\s+findings\b|"
    r"\bsweep\s+clean\s*\(0\s+findings\b|"
    r"\bwatchdog\s+(?:clean|exit\s+0)\b[^\n]*\b(?:0\s+findings|apply\s+no-op)\b|"
    r"\b0\s+actionable\b|\bnothing\s+new\s+to\s+sync\b"
    r")",
    re.IGNORECASE,
)
REAL_CHANGE_RE = re.compile(
    r"\b("
    r"merged\s+pr|opened\s+pr|created\s+pr|pr\s+#\d+\s+opened|"
    r"deployed\s+to|archived\s+[1-9]\d*|reverted\s+commit|salvaged\s+run|"
    r"research\s+topic\s+\d+/\d+[^\n]*executed"
    r")\b",
    re.IGNORECASE,
)
MAX_LOG_LINES = 120
KEEP_LOG_LINES = 60
ROTATE_MIN_BYTES = 12_288


def is_quiet_heartbeat(text: str) -> bool:
    return bool(QUIET_HEARTBEAT_RE.search(text)) and not bool(REAL_CHANGE_RE.search(text))


def append_silo_log(hive_root: str | os.PathLike[str], agent: str, what: str, *, force: bool = False) -> tuple[bool, str]:
    root = Path(hive_root).expanduser().resolve()
    log_path = root / "agents" / agent / "log.md"
    if not log_path.is_file():
        return False, f"no silo log at {log_path} — create the agent first: memory-hive add {agent}"
    if not force and is_quiet_heartbeat(what):
        return True, f"skipped quiet heartbeat (no-op): {what}"
    today = datetime.now().strftime("%Y-%m-%d")
    line = f"- {today} — {what}"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    try:
        if log_path.stat().st_size >= ROTATE_MIN_BYTES:
            all_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            dated_idx = [i for i, ln in enumerate(all_lines) if re.match(r"^(?:[-*]\s+)?20\d{2}-\d{2}-\d{2}", ln)]
            if len(dated_idx) > MAX_LOG_LINES:
                first_d, cut = dated_idx[0], dated_idx[-KEEP_LOG_LINES]
                tmp_path = log_path.parent / f".log.{os.getpid()}.{time.time_ns()}.tmp"
                tmp_path.write_text("".join(all_lines[:first_d] + all_lines[cut:]), encoding="utf-8")
                arch_dir = root / "_archive" / "logs"
                arch_dir.mkdir(parents=True, exist_ok=True)
                with open(arch_dir / f"{agent}-log-archive.md", "a", encoding="utf-8") as af:
                    af.writelines(all_lines[first_d:cut])
                os.replace(tmp_path, log_path)
    except OSError:
        pass
    _invalidate_freshness(root)
    return True, f"logged: {line}\n  -> {log_path}"


def _backend_status(hive_root: str | os.PathLike[str], use_fts: bool = True) -> tuple[str, str]:
    status = index_status(hive_root)
    if not use_fts:
        return "lexical", "forced"
    if status.fts5 == "available":
        return "fts5", "none"
    return "lexical", "fts5-unavailable"


def query(hive_root: str | os.PathLike[str], text: str, *, limit: int = 5, for_agent: str | None = None, use_fts: bool = True) -> list[QueryResult]:
    rows = _query_rows(hive_root, text, limit=limit, for_agent=for_agent, use_fts=use_fts)
    terms = _query_terms(text)
    backend, _ = _backend_status(hive_root, use_fts=use_fts)
    reason = "fts5-term-match" if backend == "fts5" else "lexical-term-match"
    out: list[QueryResult] = []
    for row in rows:
        score = _score(row["text"], row["heading_path"], row["rel_path"], terms) * _authority_multiplier(row["rel_path"], row["kind"])
        out.append(QueryResult(int(row["chunk_id"]), row["code"], round(score, 2), reason, _citation(row), _redact(row["text"])))
    if out:
        try:
            qhash = _sha256(text.encode("utf-8"))[:16]
            ts = datetime.now(timezone.utc).isoformat()
            with _connect_existing(hive_root) as con:
                for r in out:
                    con.execute(
                        "INSERT INTO access_log(ts, query_hash, chunk_id, action, agent, task_kind) VALUES(?, ?, ?, ?, ?, ?)",
                        (ts, qhash, r.chunk_id, "query", for_agent or "-", "recall"),
                    )
                con.commit()
        except sqlite3.OperationalError:
            pass
    return out


def resolve_code(hive_root: str | os.PathLike[str], code: str) -> ResolveResult:
    with _connect_existing(hive_root) as con:
        row = con.execute("""SELECT ch.id AS chunk_id, co.code, co.checksum, ch.text, ch.start_line, ch.end_line, ch.start_byte, ch.end_byte, f.rel_path, f.kind, f.agent
                             FROM codes co JOIN chunks ch ON ch.id=co.chunk_id JOIN files f ON f.id=ch.file_id WHERE co.code=?""", (code,)).fetchone()
    if row is None:
        return _resolve_path_lines(hive_root, code)
    path = Path(hive_root).resolve() / row["rel_path"]
    current = path.read_bytes()[int(row["start_byte"]):int(row["end_byte"])]
    stale = _sha256(current) != row["checksum"]
    return ResolveResult(int(row["chunk_id"]), code, _citation(row), _redact(current.decode("utf-8", errors="replace")), "STALE" if stale else "OK", "Rebuild the HiveCode index before using this citation." if stale else "Citation is current.", stale)


def _resolve_path_lines(hive_root: str | os.PathLike[str], code: str) -> ResolveResult:
    root = Path(hive_root).resolve()
    match = re.match(r"^(.+):(\d+)(?:-(\d+))?$", code)
    if match is None:
        raise KeyError(code)
    raw_path, start_raw, end_raw = match.groups()
    start_line = int(start_raw)
    end_line = int(end_raw or start_raw)
    if start_line <= 0 or end_line < start_line:
        raise KeyError(code)

    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = root / raw_path
    path = path.resolve()
    try:
        rel_path = path.relative_to(root).as_posix()
    except ValueError as exc:
        raise KeyError(code) from exc
    if not path.exists() or not path.is_file():
        raise KeyError(code)

    raw = path.read_bytes()
    offsets = _line_offsets(raw)
    line_count = len(raw.splitlines())
    if start_line > line_count:
        raise KeyError(code)
    end_line = min(end_line, line_count)
    start_byte, end_byte = _span(offsets, len(raw), start_line, end_line)
    kind, agent = classify_file(rel_path)
    text = raw[start_byte:end_byte].decode("utf-8", errors="replace")
    citation = Citation(rel_path, start_line, end_line, start_byte, end_byte, agent, kind)
    return ResolveResult(0, code, citation, _redact(text), "OK", "Citation is current.", False)


def query_json(hive_root: str | os.PathLike[str], text: str, *, limit: int = 5, for_agent: str | None = None, use_fts: bool = True) -> dict[str, object]:
    backend, fallback = _backend_status(hive_root, use_fts=use_fts)
    matched_skills = []
    try:
        matched_skills = [s for s in query_skills(hive_root, text, limit=5) if float(s.get("score", 0.0)) > 0]
    except Exception:
        pass
    return {
        "query": text,
        "backend": backend,
        "fallback": fallback,
        "index": asdict(index_status(hive_root)),
        "matched_skills": matched_skills,
        "results": [
            {"code": r.code, "score": r.score, "reason": r.reason, "citation": asdict(r.citation), "snippet": r.snippet}
            for r in query(hive_root, text, limit=limit, for_agent=for_agent, use_fts=use_fts)
        ],
    }


def _estimated_tokens(text: str) -> int:
    return int(math.ceil(len(text) / 4))


def _bundle_entry(r: QueryResult) -> str:
    return f"[{r.code}] {r.citation.rel_path}:{r.citation.start_line}-{r.citation.end_line}\n{r.snippet.strip()}"


def bundle(hive_root: str | os.PathLike[str], text: str, *, max_tokens: int = 1200, for_agent: str | None = None) -> BundleResult:
    results = query(hive_root, text, limit=20, for_agent=for_agent)
    header = f"HiveCode Recall Bundle: {text}"
    kept: list[QueryResult] = []

    def render(extra: QueryResult | None = None) -> str:
        entries = [_bundle_entry(r) for r in kept]
        if extra is not None:
            entries.append(_bundle_entry(extra))
        return "\n".join([header] + entries)

    for r in results:
        if _estimated_tokens(render(r)) <= max_tokens:
            kept.append(r)
        elif not kept:
            # The first entry alone busts the budget: clip it rather than
            # returning an empty bundle.
            budget_chars = max(0, max_tokens * 4 - len(header) - 120)
            out = header + "\n" + _bundle_entry(r)[:budget_chars].rstrip()
            return BundleResult(out, _estimated_tokens(out), [r])

    # Scoping to an agent promises that agent's own silo when it matches, even
    # when curated shared truth outranks it. Trade the weakest hit for it.
    if for_agent and not any(
        k.citation.kind == "agent" and k.citation.agent == for_agent for k in kept
    ):
        own = next(
            (r for r in results if r.citation.kind == "agent" and r.citation.agent == for_agent),
            None,
        )
        if own is not None and own not in kept:
            if _estimated_tokens(render(own)) > max_tokens and len(kept) > 1:
                kept.pop()
            if _estimated_tokens(render(own)) <= max_tokens:
                kept.append(own)

    out = render()
    return BundleResult(out, _estimated_tokens(out), kept)


def bundle_json(hive_root: str | os.PathLike[str], text: str, *, max_tokens: int = 1200, for_agent: str | None = None, cache: bool = False) -> dict[str, object]:
    root = Path(hive_root).resolve()
    fp = source_fingerprint(root)
    cache_key = _sha256(f"{text}\0{for_agent or ''}\0{max_tokens}\0{fp}".encode("utf-8"))
    if cache:
        with _connect_existing(root) as con:
            row = con.execute("SELECT payload_json FROM bundle_cache WHERE cache_key=? AND source_fingerprint=?", (cache_key, fp)).fetchone()
            if row:
                payload = json.loads(row["payload_json"])
                payload["cache_hit"] = True
                return payload
    built = bundle(root, text, max_tokens=max_tokens, for_agent=for_agent)
    payload = {
        "query": text,
        "estimated_tokens": built.estimated_tokens,
        "max_tokens": max_tokens,
        "source_fingerprint": fp,
        "cache_hit": False,
        "text": built.text,
        "results": [
            {"code": r.code, "score": r.score, "reason": r.reason, "citation": asdict(r.citation), "snippet": r.snippet}
            for r in built.results
        ],
    }
    if cache:
        with _connect_existing(root) as con:
            con.execute("INSERT OR REPLACE INTO bundle_cache(cache_key, created_at, source_fingerprint, query, agent, max_tokens, payload_json) VALUES(?, ?, ?, ?, ?, ?, ?)", (cache_key, datetime.now(timezone.utc).isoformat(), fp, text, for_agent, max_tokens, json.dumps(payload, sort_keys=True)))
            con.commit()
    return payload




def _parse_skill_frontmatter(text: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            for line in text[4:end].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip().strip('"')
    return meta


def _default_skill_roots() -> list[tuple[str, Path]]:
    return [
        ("agents", Path.home() / ".agents" / "skills"),
        ("factory", Path.home() / ".factory" / "skills"),
        ("hermes", Path(os.environ.get("HERMES_SKILLS_DIR") or (Path.home() / ".hermes" / "skills"))),
        ("antigravity-builtin", Path.home() / ".gemini" / "antigravity" / "builtin" / "skills"),
        ("antigravity-plugins", Path.home() / ".gemini" / "config" / "plugins"),
        ("claude", Path.home() / ".claude" / "skills"),
        ("cursor", Path.home() / ".cursor" / "skills"),
        ("codex", Path.home() / ".codex" / "skills"),
    ]


def build_skill_index(hive_root: str | os.PathLike[str], *, skills_root: str | os.PathLike[str] | None = None) -> dict[str, int]:
    root = Path(hive_root).resolve()
    if skills_root is not None:
        skill_roots = [(Path(skills_root).expanduser().resolve().name, Path(skills_root).expanduser().resolve())]
    else:
        skill_roots = []
        seen: set[Path] = set()
        for label, path in _default_skill_roots():
            resolved = path.expanduser().resolve()
            if resolved.exists() and resolved not in seen:
                seen.add(resolved)
                skill_roots.append((label, resolved))
    by_name: dict[str, dict[str, object]] = {}
    for label, skills in skill_roots:
        if not skills.exists():
            continue
        for path in sorted(skills.rglob("SKILL.md")):
            if any(part in (".archive", "node_modules", ".git") for part in path.parts):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            meta = _parse_skill_frontmatter(text)
            name = (meta.get("name") or path.parent.name).strip()
            key = name.lower()
            desc = meta.get("description", "").strip()
            home_str = str(Path.home())
            p_str = str(path)
            display_path = ("~" + p_str[len(home_str):]) if p_str.startswith(home_str) else p_str
            if key in by_name:
                platforms = by_name[key]["platforms"]
                assert isinstance(platforms, list)
                if label not in platforms:
                    platforms.append(label)
                continue
            by_name[key] = {
                "name": name,
                "rel_path": display_path,
                "desc": desc,
                "extra_tags": meta.get("tags", ""),
                "platforms": [label],
                "text": text,
                "sha": _sha256(text.encode("utf-8")),
            }
    with _connect_existing(root) as con:
        con.execute("DELETE FROM skills")
        try:
            con.execute("DELETE FROM skill_fts")
        except sqlite3.OperationalError:
            pass
        count = 0
        for item in sorted(by_name.values(), key=lambda d: str(d["name"]).lower()):
            platforms = ",".join(item["platforms"])  # type: ignore[arg-type]
            tags = f"{platforms} {item['extra_tags']}".strip()
            desc = f"[{platforms}] {item['desc']}".strip()
            cur = con.execute(
                "INSERT INTO skills(name, rel_path, description, tags, text, sha256) VALUES(?, ?, ?, ?, ?, ?)",
                (item["name"], item["rel_path"], desc, tags, item["text"], item["sha"]),
            )
            try:
                con.execute(
                    "INSERT INTO skill_fts(rowid, name, description, tags, text, rel_path) VALUES(?, ?, ?, ?, ?, ?)",
                    (int(cur.lastrowid), item["name"], desc, tags, item["text"], item["rel_path"]),
                )
            except sqlite3.OperationalError:
                pass
            count += 1
        con.commit()
    return {"skills": count}


SKILL_SYNONYMS = {
    "ui": ("design", "taste", "creative-ui-libraries", "no-ai-ui-fluff", "motion-design", "extract-taste"),
    "landing": ("design", "taste", "creative-ui-libraries", "no-ai-ui-fluff", "motion-design"),
    "frontend": ("design", "creative-ui-libraries", "no-ai-ui-fluff", "react-best-practices"),
    "animation": ("motion-design", "creative-ui-libraries"),
    "motion": ("motion-design", "creative-ui-libraries"),
    "polish": ("extract-taste", "no-ai-ui-fluff", "creative-ui-libraries", "motion-design"),
    "css": ("creative-ui-libraries", "no-ai-ui-fluff"),
    "kalshi": ("kalshi-current-tick", "kalshi-entry-margin", "kalshi-live-close", "kalshi-pin-close"),
    "15m": ("kalshi-current-tick", "kalshi-entry-margin", "kalshi-live-close", "kalshi-pin-close"),
    "strike": ("kalshi-entry-margin", "kalshi-pin-close"),
    "swarm": ("cohort", "run-workflow"),
    "team": ("cohort",),
    "verify": ("verify-claims", "verification"),
    "fixed": ("verify-claims",),
    "vilya": ("vilya-orchestrator",),
    "deck": ("vilya-orchestrator",),
    "x": ("xurl", "x-intel"),
    "twitter": ("xurl", "x-intel"),
    "tweet": ("xurl", "x-intel"),
}


def query_skills(hive_root: str | os.PathLike[str], text: str, *, limit: int = 5) -> list[dict[str, object]]:
    base_terms = _query_terms(text)
    expanded = list(base_terms)
    for t in base_terms:
        for syn in SKILL_SYNONYMS.get(t, ()):
            if syn not in expanded:
                expanded.append(syn)
    expanded_text = " ".join(expanded)
    with _connect_existing(hive_root) as con:
        rows = []
        try:
            rows = con.execute(
                """SELECT s.name, s.rel_path, s.description, s.tags, s.text, bm25(skill_fts) AS bm25_score
                   FROM skill_fts JOIN skills s ON s.id=skill_fts.rowid
                   WHERE skill_fts MATCH ? ORDER BY bm25_score ASC LIMIT ?""",
                (_fts_query_text(expanded_text), max(limit * 4, 20)),
            ).fetchall()
        except sqlite3.OperationalError:
            pass
        if not rows:
            rows = con.execute("SELECT name, rel_path, description, tags, text FROM skills").fetchall()
    ranked = []
    min_terms = 2 if len(base_terms) >= 3 else 1
    for row in rows:
        name_l = row["name"].lower()
        desc_l = (row["description"] or "").lower()
        hay = f"{name_l} {desc_l} {(row['tags'] or '').lower()}"
        matched_base = sum(1 for t in base_terms if t in hay)
        name_hit = name_l in expanded or any(t in name_l for t in base_terms if len(t) >= 4)
        if not name_hit and matched_base < min_terms:
            continue
        score = sum(hay.count(t) * 4 for t in base_terms)
        score += sum(hay.count(t) * 2 for t in expanded if t not in base_terms)
        if name_l in expanded:
            score += 8
        if score >= 8 or (len(base_terms) == 1 and score >= 4):
            ranked.append((score, row))
    ranked.sort(key=lambda x: (-x[0], x[1]["name"]))
    return [{"name": r["name"], "rel_path": r["rel_path"], "description": r["description"], "score": float(score)} for score, r in ranked[:limit]]


def bench(hive_root: str | os.PathLike[str]) -> dict[str, object]:
    root = Path(hive_root).resolve()
    if not _db_path(root).exists():
        build_index(root, force=True)
    t0 = time.perf_counter(); q = query(root, "memory recall", limit=5); query_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter(); b = bundle(root, "memory recall", max_tokens=400); bundle_ms = (time.perf_counter() - t0) * 1000
    return {"ok": True, "query_ms": round(query_ms, 3), "bundle_ms": round(bundle_ms, 3), "results": len(q), "bundle_tokens": b.estimated_tokens, **stats(root)}

def _hive_from_args(ns: argparse.Namespace) -> Path:
    return Path(ns.hive or os.environ.get("MEMORY_HIVE_DIR") or ".")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="memory_hive_recall")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("build", "update", "doctor", "stats", "gc", "bench"):
        p = sub.add_parser(name)
        p.add_argument("--hive")
        p.add_argument("--json", action="store_true")
    q = sub.add_parser("query")
    q.add_argument("query")
    q.add_argument("--hive")
    q.add_argument("--json", action="store_true")
    q.add_argument("--limit", type=int, default=5)
    q.add_argument("--for-agent", "--for", dest="for_agent")
    b = sub.add_parser("bundle")
    b.add_argument("query")
    b.add_argument("--hive")
    b.add_argument("--max-tokens", type=int, default=1200)
    b.add_argument("--for-agent", "--for", dest="for_agent")
    b.add_argument("--json", action="store_true")
    b.add_argument("--cache", action="store_true")
    e = sub.add_parser("expand")
    e.add_argument("code")
    e.add_argument("--hive")
    e.add_argument("--json", action="store_true")
    sk = sub.add_parser("skills")
    sk.add_argument("action", choices=["build", "query"])
    sk.add_argument("query", nargs="?")
    sk.add_argument("--hive")
    sk.add_argument("--skills-root")
    sk.add_argument("--limit", type=int, default=5)
    sk.add_argument("--json", action="store_true")
    lw = sub.add_parser("log-write")
    lw.add_argument("what")
    lw.add_argument("--hive")
    lw.add_argument("--agent", default="main")
    lw.add_argument("--force", action="store_true")
    ns = parser.parse_args(argv)
    hive = _hive_from_args(ns)
    # Merged sync handshake (MEMORY_HIVE_RECALL_SYNC=1): the wrapper defers the
    # pre-recall index refresh into this process instead of forking a second
    # python just for `update`. A freshness marker (.recall-fresh, rewritten
    # after every successful update/build) makes the refresh a no-op while it
    # is younger than MEMORY_HIVE_RECALL_TTL. The wrapper tolerates a failed
    # refresh and serves the existing index, so mirror that fail-open behavior.
    if ns.cmd in ("query", "bundle", "expand") and os.environ.get("MEMORY_HIVE_RECALL_SYNC") == "1":
        try:
            ttl = 45.0
            _ttl_raw = os.environ.get("MEMORY_HIVE_RECALL_TTL")
            if _ttl_raw is not None:
                ttl = max(0.0, float(_ttl_raw))
        except ValueError:
            ttl = 45.0
        try:
            _age = _freshness_marker_age(hive)
            if _age is None or not (_age < ttl):
                update_index(hive)
        except Exception:
            pass
    try:
        if ns.cmd == "build":
            built = build_index(hive, force=True)
            payload = {"ok": True, "index_path": str(hive / ".hivecode" / "index.sqlite"), "files": len(built.files), "chunks": len(built.chunks), "codes": len(built.codes)}
        elif ns.cmd == "update":
            payload = update_index(hive)
        elif ns.cmd == "doctor":
            payload = doctor(hive)
        elif ns.cmd == "stats":
            payload = stats(hive)
        elif ns.cmd == "gc":
            payload = gc_index(hive)
        elif ns.cmd == "bench":
            payload = bench(hive)
        elif ns.cmd == "query":
            payload = query_json(hive, ns.query, limit=ns.limit, for_agent=ns.for_agent)
        elif ns.cmd == "bundle":
            if ns.json:
                print(json.dumps(bundle_json(hive, ns.query, max_tokens=ns.max_tokens, for_agent=ns.for_agent, cache=ns.cache), sort_keys=True))
            elif ns.cache:
                print(bundle_json(hive, ns.query, max_tokens=ns.max_tokens, for_agent=ns.for_agent, cache=True)["text"])
            else:
                print(bundle(hive, ns.query, max_tokens=ns.max_tokens, for_agent=ns.for_agent).text)
            return 0
        elif ns.cmd == "expand":
            resolved = resolve_code(hive, ns.code)
            if ns.json:
                print(json.dumps(asdict(resolved), sort_keys=True))
            else:
                print(resolved.text)
            return 0
        elif ns.cmd == "skills":
            if ns.action == "build":
                payload = build_skill_index(hive, skills_root=ns.skills_root)
            else:
                if not ns.query:
                    parser.error("skills query requires query text")
                payload = {"query": ns.query, "results": query_skills(hive, ns.query, limit=ns.limit)}
        elif ns.cmd == "log-write":
            ok, msg = append_silo_log(hive, ns.agent, ns.what, force=ns.force)
            if ok:
                print(msg)
                return 0
            print(f"ERROR: {msg}", file=sys.stderr)
            return 1
        else:
            parser.error("unknown command")
        print(json.dumps(payload, sort_keys=True) if getattr(ns, "json", False) else payload)
        return 0
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyError as exc:
        missing = exc.args[0] if exc.args else "citation"
        print(f"not found: {missing}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
