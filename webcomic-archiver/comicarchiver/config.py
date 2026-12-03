"""Series definition files.

A series file (TOML) describes *what* to archive and - more importantly - the
order it is meant to be read in: an ordered list of volumes (one per blog or
storyline), each with a rule for selecting story posts and an optional list of
chapters marked by the post that opens them.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


class ConfigError(ValueError):
    """The series file is malformed."""


@dataclass
class Chapter:
    title: str
    start_post: int | None = None  # post id that opens the chapter
    group: str = ""  # e.g. "Season 1"; shown as a heading in tables of contents


@dataclass
class Move:
    """Re-seat one post relative to another (for out-of-date-order pages)."""

    post: int
    after: int | None = None
    before: int | None = None


@dataclass
class Volume:
    id: str
    title: str
    blog: str
    role: str = "main"  # main | prequel | sequel | side-story | extra
    note: str = ""
    optional: bool = False
    # --- selection -------------------------------------------------------
    tags_any: list[str] = field(default_factory=list)
    tags_all: list[str] = field(default_factory=list)
    exclude_tags: list[str] = field(default_factory=list)
    reblogs: str = "exclude"  # include | exclude
    types: list[str] = field(default_factory=list)  # empty = any post type
    after: int | None = None  # unix time, inclusive
    before: int | None = None  # unix time, exclusive
    from_post: int | None = None
    to_post: int | None = None
    include_posts: list[int] = field(default_factory=list)
    exclude_posts: list[int] = field(default_factory=list)
    require_images: bool = True
    # --- ordering --------------------------------------------------------
    order: str = "chronological"  # chronological | explicit
    posts: list[int] = field(default_factory=list)  # for order = "explicit"
    moves: list[Move] = field(default_factory=list)
    chapters: list[Chapter] = field(default_factory=list)
    first_page_url: str = ""  # the creator's own "start here" link, for the record

    @property
    def tags_any_norm(self) -> set[str]:
        return {norm_tag(t) for t in self.tags_any}

    @property
    def tags_all_norm(self) -> set[str]:
        return {norm_tag(t) for t in self.tags_all}

    @property
    def exclude_tags_norm(self) -> set[str]:
        return {norm_tag(t) for t in self.exclude_tags}


@dataclass
class Source:
    blog: str
    base_url: str
    title: str = ""
    note: str = ""


@dataclass
class Series:
    id: str
    title: str
    creator: str
    creator_url: str = ""
    description: str = ""
    attribution: str = ""
    usage_note: str = ""
    related_not_included: list[dict] = field(default_factory=list)
    sources: dict[str, Source] = field(default_factory=dict)
    volumes: list[Volume] = field(default_factory=list)
    media_hosts: list[str] = field(default_factory=list)
    path: Path | None = None

    def volume(self, volume_id: str) -> Volume:
        for v in self.volumes:
            if v.id == volume_id:
                return v
        raise ConfigError(
            f"no volume with id {volume_id!r}; known: {', '.join(v.id for v in self.volumes)}"
        )

    @property
    def blogs(self) -> list[str]:
        seen: list[str] = []
        for v in self.volumes:
            if v.blog not in seen:
                seen.append(v.blog)
        return seen

    def base_url(self, blog: str) -> str:
        return self.sources[blog].base_url


DEFAULT_BASE_TEMPLATE = "https://{blog}.tumblr.com"
DEFAULT_MEDIA_HOSTS = ["media.tumblr.com", "static.tumblr.com"]
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_BLOG_RE = re.compile(r"^[A-Za-z0-9-]+$")
ROLES = {"main", "prequel", "sequel", "side-story", "extra"}


def norm_tag(tag: str) -> str:
    """Tumblr tags compare case-insensitively; '+' and '-' in URLs mean spaces."""
    return re.sub(r"\s+", " ", tag.replace("+", " ").strip().lower())


def parse_when(value) -> int | None:
    """Accept a unix time, a TOML date/datetime, or an ISO string."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ConfigError(f"not a date: {value!r}")
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, datetime):
        dt = value
    elif hasattr(value, "year") and hasattr(value, "month"):  # datetime.date
        dt = datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ConfigError(f"not a date: {value!r}") from exc
    else:
        raise ConfigError(f"not a date: {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _ints(values, what: str) -> list[int]:
    out = []
    for v in values or []:
        try:
            out.append(post_id_from(v))
        except ValueError as exc:
            raise ConfigError(f"{what}: {exc}") from exc
    return out


def post_id_from(value) -> int:
    """A post id, given as a number or as any Tumblr post URL."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    m = re.search(r"/post/(\d+)", text)
    if m:
        return int(m.group(1))
    raise ValueError(f"cannot read a post id from {value!r}")


def _unknown_keys(table: dict, allowed: set[str], where: str) -> None:
    extra = set(table) - allowed
    if extra:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(sorted(extra))}")


_VOLUME_KEYS = {
    "id", "title", "blog", "role", "note", "optional", "tags_any", "tags_all",
    "exclude_tags", "reblogs", "types", "after", "before", "from_post", "to_post",
    "include_posts", "exclude_posts", "require_images", "order", "posts", "move",
    "chapter", "first_page_url",
}


def _volume(raw: dict, index: int) -> Volume:
    where = f"volume #{index + 1}"
    for key in ("id", "title", "blog"):
        if not raw.get(key):
            raise ConfigError(f"{where}: missing '{key}'")
    where = f"volume {raw['id']!r}"
    _unknown_keys(raw, _VOLUME_KEYS, where)
    if not _ID_RE.match(raw["id"]):
        raise ConfigError(f"{where}: id must be lowercase letters, digits, '.', '_' or '-'")
    if not _BLOG_RE.match(raw["blog"]):
        raise ConfigError(f"{where}: blog must be a Tumblr blog name, not a URL")
    role = raw.get("role", "main")
    if role not in ROLES:
        raise ConfigError(f"{where}: role must be one of {', '.join(sorted(ROLES))}")
    reblogs = raw.get("reblogs", "exclude")
    if reblogs not in ("include", "exclude"):
        raise ConfigError(f"{where}: reblogs must be 'include' or 'exclude'")
    order = raw.get("order", "chronological")
    if order not in ("chronological", "explicit"):
        raise ConfigError(f"{where}: order must be 'chronological' or 'explicit'")
    posts = _ints(raw.get("posts"), f"{where} posts")
    if order == "explicit" and not posts:
        raise ConfigError(f"{where}: order = 'explicit' needs a 'posts' list")
    chapters = []
    for c in raw.get("chapter", []):
        _unknown_keys(c, {"title", "start_post", "group"}, f"{where} chapter")
        if not c.get("title"):
            raise ConfigError(f"{where}: every chapter needs a title")
        start = c.get("start_post")
        chapters.append(
            Chapter(
                title=str(c["title"]),
                start_post=post_id_from(start) if start not in (None, "") else None,
                group=str(c.get("group", "")),
            )
        )
    if chapters and any(c.start_post is None for c in chapters[1:]):
        raise ConfigError(f"{where}: every chapter after the first needs a start_post")
    moves = []
    for m in raw.get("move", []):
        _unknown_keys(m, {"post", "after", "before"}, f"{where} move")
        if "post" not in m or (("after" in m) == ("before" in m)):
            raise ConfigError(f"{where}: a move needs 'post' and exactly one of 'after'/'before'")
        moves.append(
            Move(
                post=post_id_from(m["post"]),
                after=post_id_from(m["after"]) if "after" in m else None,
                before=post_id_from(m["before"]) if "before" in m else None,
            )
        )
    return Volume(
        id=raw["id"],
        title=str(raw["title"]),
        blog=raw["blog"],
        role=role,
        note=str(raw.get("note", "")).strip(),
        optional=bool(raw.get("optional", False)),
        tags_any=[str(t) for t in raw.get("tags_any", [])],
        tags_all=[str(t) for t in raw.get("tags_all", [])],
        exclude_tags=[str(t) for t in raw.get("exclude_tags", [])],
        reblogs=reblogs,
        types=[str(t) for t in raw.get("types", [])],
        after=parse_when(raw.get("after")),
        before=parse_when(raw.get("before")),
        from_post=post_id_from(raw["from_post"]) if raw.get("from_post") else None,
        to_post=post_id_from(raw["to_post"]) if raw.get("to_post") else None,
        include_posts=_ints(raw.get("include_posts"), f"{where} include_posts"),
        exclude_posts=_ints(raw.get("exclude_posts"), f"{where} exclude_posts"),
        require_images=bool(raw.get("require_images", True)),
        order=order,
        posts=posts,
        moves=moves,
        chapters=chapters,
        first_page_url=str(raw.get("first_page_url", "")),
    )


def load_series(path: str | os.PathLike, base_template: str | None = None) -> Series:
    """Load and validate a series file.

    ``base_template`` (or the COMICARCHIVER_BASE_URL environment variable)
    replaces the default ``https://{blog}.tumblr.com`` address pattern; it is
    how the test-suite points the tool at a local stand-in server.
    """
    path = Path(path)
    try:
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise ConfigError(f"series file not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc

    _unknown_keys(raw, {"series", "source", "volume"}, str(path))
    head = raw.get("series") or {}
    for key in ("id", "title", "creator"):
        if not head.get(key):
            raise ConfigError(f"{path}: [series] is missing '{key}'")
    _unknown_keys(
        head,
        {"id", "title", "creator", "creator_url", "description", "attribution",
         "usage_note", "related_not_included", "media_hosts"},
        "[series]",
    )
    if not _ID_RE.match(head["id"]):
        raise ConfigError("[series] id must be lowercase letters, digits, '.', '_' or '-'")

    volumes = [_volume(v, i) for i, v in enumerate(raw.get("volume", []))]
    if not volumes:
        raise ConfigError(f"{path}: no [[volume]] entries - nothing to archive")
    ids = [v.id for v in volumes]
    if len(ids) != len(set(ids)):
        raise ConfigError(f"{path}: volume ids must be unique")

    template = base_template or os.environ.get("COMICARCHIVER_BASE_URL") or DEFAULT_BASE_TEMPLATE
    sources: dict[str, Source] = {}
    declared = raw.get("source") or {}
    for blog in {v.blog for v in volumes} | set(declared):
        entry = declared.get(blog) or {}
        _unknown_keys(entry, {"base_url", "title", "note"}, f"[source.{blog}]")
        base = (entry.get("base_url") if not base_template else None) or template.format(blog=blog)
        sources[blog] = Source(
            blog=blog,
            base_url=base.rstrip("/"),
            title=str(entry.get("title", "")),
            note=str(entry.get("note", "")).strip(),
        )

    return Series(
        id=head["id"],
        title=str(head["title"]),
        creator=str(head["creator"]),
        creator_url=str(head.get("creator_url", "")),
        description=str(head.get("description", "")).strip(),
        attribution=str(head.get("attribution", "")).strip(),
        usage_note=str(head.get("usage_note", "")).strip(),
        related_not_included=list(head.get("related_not_included", [])),
        sources=sources,
        volumes=volumes,
        media_hosts=[str(h).lower() for h in head.get("media_hosts", DEFAULT_MEDIA_HOSTS)],
        path=path,
    )
