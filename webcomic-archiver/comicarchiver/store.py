"""The archive's memory: a single SQLite file inside the library folder.

Everything needed to resume lives here - which posts are known, how far each
blog's listing has been walked, and the state of every image.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .tumblr import ImageRef, Post, media_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS blogs (
    blog TEXT PRIMARY KEY, title TEXT, description TEXT, base_url TEXT,
    total_posts INTEGER, adapter TEXT, cursor TEXT, complete INTEGER DEFAULT 0,
    note TEXT DEFAULT '', updated_at REAL
);
CREATE TABLE IF NOT EXISTS posts (
    blog TEXT NOT NULL, post_id INTEGER NOT NULL, url TEXT, type TEXT, slug TEXT,
    timestamp INTEGER, seq INTEGER DEFAULT 0, title TEXT, summary TEXT, question TEXT,
    body_html TEXT, tags TEXT, is_reblog INTEGER DEFAULT 0, reblog_from TEXT,
    reblog_root TEXT, source TEXT, volume_hint TEXT DEFAULT '', raw TEXT, fetched_at REAL,
    PRIMARY KEY (blog, post_id)
);
CREATE TABLE IF NOT EXISTS images (
    blog TEXT NOT NULL, post_id INTEGER NOT NULL, idx INTEGER NOT NULL,
    url TEXT, candidates TEXT, media_key TEXT, decl_width INTEGER, decl_height INTEGER,
    alt TEXT, status TEXT DEFAULT 'pending', origin TEXT DEFAULT '', path TEXT,
    fetched_url TEXT, bytes INTEGER, sha256 TEXT, phash TEXT, format TEXT,
    width INTEGER, height INTEGER, frames INTEGER, error TEXT, attempts INTEGER DEFAULT 0,
    downloaded_at REAL,
    PRIMARY KEY (blog, post_id, idx)
);
CREATE INDEX IF NOT EXISTS images_sha ON images (sha256);
CREATE INDEX IF NOT EXISTS images_key ON images (media_key);
CREATE INDEX IF NOT EXISTS images_status ON images (status);
"""

# pending  - known, not fetched yet
# ok       - file on disk, verified
# failed   - transient failure; will be retried
# missing  - the server says it is gone (404/410)
# blocked  - the server or robots.txt refused; never retried automatically
# external - hosted outside the allowed media hosts; left alone
IMAGE_STATES = ("pending", "ok", "failed", "missing", "blocked", "external")
_KEEP_ON_REFRESH = (
    "status", "origin", "path", "fetched_url", "bytes", "sha256", "phash", "format",
    "width", "height", "frames", "error", "attempts", "downloaded_at",
)


@dataclass
class ImageRow:
    blog: str
    post_id: int
    idx: int
    url: str
    candidates: list[str]
    media_key: str
    decl_width: int | None
    decl_height: int | None
    alt: str
    status: str
    origin: str
    path: str | None
    fetched_url: str | None
    bytes: int | None
    sha256: str | None
    phash: str | None
    format: str | None
    width: int | None
    height: int | None
    frames: int | None
    error: str | None
    attempts: int
    downloaded_at: float | None


@dataclass
class PostRow:
    blog: str
    post_id: int
    url: str
    type: str
    slug: str
    timestamp: int | None
    seq: int
    title: str
    summary: str
    question: str
    body_html: str
    tags: list[str]
    is_reblog: bool
    reblog_from: str
    reblog_root: str
    source: str
    volume_hint: str


class Store:
    def __init__(self, library: Path):
        self.library = Path(library)
        self.library.mkdir(parents=True, exist_ok=True)
        self.db_path = self.library / "archive.sqlite3"
        self.db = sqlite3.connect(self.db_path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    @property
    def media_dir(self) -> Path:
        return self.library / "media"

    def abspath(self, relative: str | None) -> Path | None:
        return self.library / relative if relative else None

    # ------------------------------------------------------------- blogs
    def blog(self, blog: str) -> dict | None:
        row = self.db.execute("SELECT * FROM blogs WHERE blog = ?", (blog,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["cursor"] = json.loads(out["cursor"]) if out["cursor"] else {}
        return out

    def save_blog(self, blog: str, **fields) -> None:
        current = self.blog(blog) or {}
        merged = {
            "title": current.get("title", ""), "description": current.get("description", ""),
            "base_url": current.get("base_url", ""), "total_posts": current.get("total_posts"),
            "adapter": current.get("adapter", ""), "cursor": current.get("cursor", {}),
            "complete": current.get("complete", 0), "note": current.get("note", ""),
        }
        merged.update(fields)
        self.db.execute(
            "INSERT OR REPLACE INTO blogs (blog, title, description, base_url, total_posts, adapter,"
            " cursor, complete, note, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (blog, merged["title"], merged["description"], merged["base_url"], merged["total_posts"],
             merged["adapter"], json.dumps(merged["cursor"]), int(bool(merged["complete"])),
             merged["note"], time.time()),
        )
        self.db.commit()

    # ------------------------------------------------------------- posts
    def has_post(self, blog: str, post_id: int) -> bool:
        return self.db.execute(
            "SELECT 1 FROM posts WHERE blog = ? AND post_id = ?", (blog, post_id)
        ).fetchone() is not None

    def upsert_post(self, post: Post, *, seq: int = 0, volume_hint: str = "", commit: bool = True) -> bool:
        """Store a post and its image list. Returns True when the post is new.

        Re-reading a post never throws away finished downloads: an image keeps
        its file and state as long as it is still the same stored image.
        """
        is_new = not self.has_post(post.blog, post.post_id)
        self.db.execute(
            "INSERT OR REPLACE INTO posts (blog, post_id, url, type, slug, timestamp, seq, title, summary,"
            " question, body_html, tags, is_reblog, reblog_from, reblog_root, source, volume_hint, raw,"
            " fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (post.blog, post.post_id, post.url, post.type, post.slug, post.timestamp, seq, post.title,
             post.summary, post.question, post.body_html, json.dumps(post.tags), int(post.is_reblog),
             post.reblog_from, post.reblog_root, post.source, volume_hint,
             json.dumps(post.raw, sort_keys=True), time.time()),
        )
        old = {r.idx: r for r in self.images_for(post.blog, post.post_id)}
        by_key = {r.media_key: r for r in old.values() if r.status == "ok"}
        self.db.execute("DELETE FROM images WHERE blog = ? AND post_id = ?", (post.blog, post.post_id))
        for idx, ref in enumerate(post.images):
            self._insert_image(post.blog, post.post_id, idx, ref, keep=by_key.get(ref.key) or _same(old.get(idx), ref))
        if commit:
            self.db.commit()
        return is_new

    def _insert_image(self, blog: str, post_id: int, idx: int, ref: ImageRef, keep: ImageRow | None) -> None:
        values = {
            "blog": blog, "post_id": post_id, "idx": idx, "url": ref.url,
            "candidates": json.dumps(ref.candidates or [ref.url]), "media_key": ref.key,
            "decl_width": ref.width, "decl_height": ref.height, "alt": ref.alt, "status": "pending",
            "origin": "", "attempts": 0,
        }
        if keep is not None:
            for name in _KEEP_ON_REFRESH:
                values[name] = getattr(keep, name)
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        self.db.execute(f"INSERT OR REPLACE INTO images ({cols}) VALUES ({marks})", tuple(values.values()))

    def posts(self, blog: str | None = None) -> list[PostRow]:
        sql = "SELECT * FROM posts"
        args: tuple = ()
        if blog:
            sql += " WHERE blog = ?"
            args = (blog,)
        return [_post_row(r) for r in self.db.execute(sql, args)]

    def post(self, blog: str, post_id: int) -> PostRow | None:
        row = self.db.execute("SELECT * FROM posts WHERE blog = ? AND post_id = ?", (blog, post_id)).fetchone()
        return _post_row(row) if row else None

    def post_ids(self, blog: str) -> set[int]:
        return {r[0] for r in self.db.execute("SELECT post_id FROM posts WHERE blog = ?", (blog,))}

    def count_posts(self, blog: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM posts WHERE blog = ?", (blog,)).fetchone()[0]

    # ------------------------------------------------------------- images
    def images_for(self, blog: str, post_id: int) -> list[ImageRow]:
        rows = self.db.execute(
            "SELECT * FROM images WHERE blog = ? AND post_id = ? ORDER BY idx", (blog, post_id)
        )
        return [_image_row(r) for r in rows]

    def all_images(self, blog: str | None = None) -> dict[tuple[str, int], list[ImageRow]]:
        sql = "SELECT * FROM images"
        args: tuple = ()
        if blog:
            sql += " WHERE blog = ?"
            args = (blog,)
        out: dict[tuple[str, int], list[ImageRow]] = {}
        for r in self.db.execute(sql + " ORDER BY blog, post_id, idx", args):
            row = _image_row(r)
            out.setdefault((row.blog, row.post_id), []).append(row)
        return out

    def update_image(self, blog: str, post_id: int, idx: int, **fields) -> None:
        sets = ", ".join(f"{name} = ?" for name in fields)
        self.db.execute(
            f"UPDATE images SET {sets} WHERE blog = ? AND post_id = ? AND idx = ?",
            (*fields.values(), blog, post_id, idx),
        )
        self.db.commit()

    def add_image(self, blog: str, post_id: int, ref: ImageRef) -> int:
        row = self.db.execute(
            "SELECT COALESCE(MAX(idx), -1) + 1 FROM images WHERE blog = ? AND post_id = ?", (blog, post_id)
        ).fetchone()
        idx = row[0]
        self._insert_image(blog, post_id, idx, ref, keep=None)
        self.db.commit()
        return idx

    def find_images(self, *, media_key_: str | None = None, sha256: str | None = None) -> list[ImageRow]:
        if media_key_ is not None:
            rows = self.db.execute("SELECT * FROM images WHERE media_key = ?", (media_key_,))
        else:
            rows = self.db.execute("SELECT * FROM images WHERE sha256 = ?", (sha256,))
        return [_image_row(r) for r in rows]

    def find_by_file_name(self, name: str) -> list[ImageRow]:
        """Images one of whose known URLs ends in ``/<name>`` (any size variant)."""
        escaped = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self.db.execute(
            "SELECT * FROM images WHERE candidates LIKE ? ESCAPE '\\'", (f'%/{escaped}"%',)
        )
        return [_image_row(r) for r in rows]

    def image_counts(self, blog: str | None = None) -> dict[str, int]:
        sql = "SELECT status, COUNT(*) FROM images"
        args: tuple = ()
        if blog:
            sql += " WHERE blog = ?"
            args = (blog,)
        return {r[0]: r[1] for r in self.db.execute(sql + " GROUP BY status", args)}

    def next_manual_id(self, blog: str) -> int:
        """Manually imported pages have no Tumblr post; give them negative ids."""
        row = self.db.execute("SELECT MIN(post_id) FROM posts WHERE blog = ?", (blog,)).fetchone()
        lowest = row[0] if row and row[0] is not None else 0
        return min(lowest, 0) - 1


def _same(row: ImageRow | None, ref: ImageRef) -> ImageRow | None:
    return row if row is not None and row.media_key == media_key(ref.url) else None


def _image_row(r: sqlite3.Row) -> ImageRow:
    return ImageRow(
        blog=r["blog"], post_id=r["post_id"], idx=r["idx"], url=r["url"],
        candidates=json.loads(r["candidates"] or "[]"), media_key=r["media_key"] or "",
        decl_width=r["decl_width"], decl_height=r["decl_height"], alt=r["alt"] or "",
        status=r["status"], origin=r["origin"] or "", path=r["path"], fetched_url=r["fetched_url"],
        bytes=r["bytes"], sha256=r["sha256"], phash=r["phash"], format=r["format"], width=r["width"],
        height=r["height"], frames=r["frames"], error=r["error"], attempts=r["attempts"] or 0,
        downloaded_at=r["downloaded_at"],
    )


def _post_row(r: sqlite3.Row) -> PostRow:
    return PostRow(
        blog=r["blog"], post_id=r["post_id"], url=r["url"] or "", type=r["type"] or "",
        slug=r["slug"] or "", timestamp=r["timestamp"], seq=r["seq"] or 0, title=r["title"] or "",
        summary=r["summary"] or "", question=r["question"] or "", body_html=r["body_html"] or "",
        tags=json.loads(r["tags"] or "[]"), is_reblog=bool(r["is_reblog"]),
        reblog_from=r["reblog_from"] or "", reblog_root=r["reblog_root"] or "",
        source=r["source"] or "", volume_hint=r["volume_hint"] or "",
    )
