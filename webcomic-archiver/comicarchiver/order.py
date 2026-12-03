"""Turning stored posts into the intended reading order - and checking it.

``build_order`` applies the series file: which posts belong to each volume,
how they are sequenced, and where each chapter begins. ``run_checks`` then
looks for the things that break a read-through: missing or broken pages,
repeated images, chapters that cannot be anchored, pages that look out of
sequence, and story-looking posts that were left out.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from .config import Series, Volume, norm_tag
from .imaging import hamming
from .store import ImageRow, PostRow, Store
from .tumblr import post_id_from_url

FRONT_MATTER = "Before the first chapter"


@dataclass
class Entry:
    post: PostRow
    images: list[ImageRow]


@dataclass
class ChapterOrder:
    title: str
    group: str = ""
    entries: list[Entry] = field(default_factory=list)

    @property
    def image_count(self) -> int:
        return sum(len(e.images) for e in self.entries)


@dataclass
class VolumeOrder:
    volume: Volume
    chapters: list[ChapterOrder] = field(default_factory=list)

    @property
    def entries(self) -> list[Entry]:
        return [e for c in self.chapters for e in c.entries]

    @property
    def image_count(self) -> int:
        return sum(c.image_count for c in self.chapters)


@dataclass
class Issue:
    level: str  # error | warning | info
    code: str
    message: str
    volume: str = ""
    blog: str = ""
    post_id: int | None = None
    url: str = ""

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in ("", None)}


@dataclass
class ReadingOrder:
    series: Series
    volumes: list[VolumeOrder]
    unplaced: dict[str, list[Entry]]  # blog -> image posts no volume selected
    issues: list[Issue] = field(default_factory=list)

    @property
    def placed(self) -> set[tuple[str, int]]:
        return {(e.post.blog, e.post.post_id) for v in self.volumes for e in v.entries}


def sort_key(post: PostRow):
    # Undated (manually imported) pages go last, in their import order.
    return (post.timestamp if post.timestamp is not None else float("inf"), post.seq, abs(post.post_id))


def _date_undated(posts: list[PostRow]) -> None:
    """Posts read from HTML sometimes carry no date. Tumblr ids rise with time,
    so such a post is slotted next to its neighbours by id (in memory only)."""
    real = sorted((p for p in posts if p.post_id > 0), key=lambda p: p.post_id)
    last = None
    for p in real:
        if p.timestamp is None:
            p.timestamp = last
        else:
            last = p.timestamp
    nxt = None
    for p in reversed(real):
        if p.timestamp is None:
            p.timestamp = nxt
        else:
            nxt = p.timestamp


def selects(volume: Volume, post: PostRow, images: list[ImageRow]) -> bool:
    """Does ``post`` belong to ``volume``?"""
    if post.blog != volume.blog:
        return False
    if post.post_id in volume.exclude_posts:
        return False
    if post.post_id in volume.include_posts or (post.volume_hint and post.volume_hint == volume.id):
        return True
    if post.volume_hint:
        return False
    if volume.order == "explicit":
        return post.post_id in volume.posts
    if volume.require_images and not images:
        return False
    if post.is_reblog and volume.reblogs == "exclude":
        return False
    if volume.types and post.type not in volume.types:
        return False
    tags = {norm_tag(t) for t in post.tags}
    if volume.tags_any and not (tags & volume.tags_any_norm):
        return False
    if volume.tags_all and not volume.tags_all_norm <= tags:
        return False
    if tags & volume.exclude_tags_norm:
        return False
    if volume.after is not None and (post.timestamp is None or post.timestamp < volume.after):
        return False
    if volume.before is not None and (post.timestamp is None or post.timestamp >= volume.before):
        return False
    if volume.from_post is not None and post.post_id < volume.from_post:
        return False
    if volume.to_post is not None and post.post_id > volume.to_post:
        return False
    return True


def build_order(series: Series, store: Store) -> ReadingOrder:
    images = store.all_images()
    issues: list[Issue] = []
    volumes: list[VolumeOrder] = []
    claimed: dict[tuple[str, int], str] = {}
    posts_by_blog = {blog: store.posts(blog) for blog in series.blogs}
    for posts in posts_by_blog.values():
        _date_undated(posts)

    for volume in series.volumes:
        chosen = [
            Entry(p, images.get((p.blog, p.post_id), []))
            for p in posts_by_blog.get(volume.blog, [])
            if selects(volume, p, images.get((p.blog, p.post_id), []))
        ]
        if volume.order == "explicit":
            rank = {pid: i for i, pid in enumerate(volume.posts)}
            chosen.sort(key=lambda e: (rank.get(e.post.post_id, len(rank)), sort_key(e.post)))
            for pid in volume.posts:
                if not any(e.post.post_id == pid for e in chosen):
                    issues.append(Issue("error", "listed-post-missing", f"post {pid} is listed in the reading order but is not in the archive", volume.id, volume.blog, pid))
        else:
            chosen.sort(key=lambda e: sort_key(e.post))
        chosen = _apply_moves(volume, chosen, issues)
        for e in chosen:
            key = (e.post.blog, e.post.post_id)
            if key in claimed:
                issues.append(Issue("warning", "post-in-two-volumes", f"post appears in both '{claimed[key]}' and '{volume.id}'", volume.id, e.post.blog, e.post.post_id, e.post.url))
            claimed.setdefault(key, volume.id)
        volumes.append(VolumeOrder(volume, _split_chapters(volume, chosen, issues)))

    unplaced: dict[str, list[Entry]] = {}
    for blog, posts in posts_by_blog.items():
        rest = [
            Entry(p, images.get((p.blog, p.post_id), []))
            for p in posts
            if (p.blog, p.post_id) not in claimed and images.get((p.blog, p.post_id))
        ]
        rest.sort(key=lambda e: sort_key(e.post))
        unplaced[blog] = rest
    return ReadingOrder(series, volumes, unplaced, issues)


def _apply_moves(volume: Volume, entries: list[Entry], issues: list[Issue]) -> list[Entry]:
    for move in volume.moves:
        anchor_id = move.after if move.after is not None else move.before
        ids = [e.post.post_id for e in entries]
        if move.post not in ids or anchor_id not in ids:
            absent = move.post if move.post not in ids else anchor_id
            issues.append(Issue("warning", "move-not-applied", f"move of post {move.post} skipped: post {absent} is not in this volume", volume.id, volume.blog, move.post))
            continue
        entry = entries.pop(ids.index(move.post))
        at = [e.post.post_id for e in entries].index(anchor_id)
        entries.insert(at + 1 if move.after is not None else at, entry)
    return entries


def _split_chapters(volume: Volume, entries: list[Entry], issues: list[Issue]) -> list[ChapterOrder]:
    if not volume.chapters:
        return [ChapterOrder(volume.title, "", entries)]
    ids = [e.post.post_id for e in entries]
    starts: list[tuple[int, int]] = []  # (index into entries, chapter number)
    for n, chapter in enumerate(volume.chapters):
        if chapter.start_post is None:
            starts.append((0, n))
            continue
        if chapter.start_post in ids:
            starts.append((ids.index(chapter.start_post), n))
            continue
        # The opening post is not selected (untagged, deleted, not fetched yet):
        # anchor on the first later post so the chapter is not silently merged.
        later = [i for i, e in enumerate(entries) if e.post.post_id > chapter.start_post and e.post.post_id > 0]
        at = min(later) if later else len(entries)
        if entries:
            issues.append(Issue("warning", "chapter-start-missing", f"chapter '{chapter.title}' opens with post {chapter.start_post}, which is not among this volume's selected posts; anchored at the next later post instead", volume.id, volume.blog, chapter.start_post))
        starts.append((at, n))
    result: list[ChapterOrder] = []
    ordered = sorted(starts, key=lambda s: (s[0], s[1]))
    if [n for _, n in ordered] != [n for _, n in starts] and entries:
        issues.append(Issue("warning", "chapters-out-of-order", "chapter opening posts do not occur in the order the chapters are listed", volume.id, volume.blog))
    first = ordered[0][0] if ordered else 0
    if first > 0:
        result.append(ChapterOrder(FRONT_MATTER, "", entries[:first]))
    for pos, (at, n) in enumerate(ordered):
        end = ordered[pos + 1][0] if pos + 1 < len(ordered) else len(entries)
        chapter = volume.chapters[n]
        result.append(ChapterOrder(chapter.title, chapter.group, entries[at:end]))
    return result


# --------------------------------------------------------------------- checks
_NUMBERED = re.compile(
    r"\b(page|pg|part|pt|chapter|ch|episode|ep)\.?\s*#?\s*(\d{1,4})\b(?:\s*(?:/|of)\s*(\d{1,4}))?", re.I
)
_NEXT_WORDS = re.compile(r"\bnext\b|\bcontinue[ds]?\b|→|»|>>", re.I)
_PREV_WORDS = re.compile(r"\bprev(ious)?\b|\bback\b|←|«|<<", re.I)
_LABELS = {"pg": "page", "pt": "part", "ch": "chapter", "ep": "episode"}


def run_checks(order: ReadingOrder, store: Store, *, near_threshold: int = 4, check_files: bool = True) -> list[Issue]:
    """Append every problem found to ``order.issues`` and return the list."""
    issues = order.issues
    series = order.series
    for blog in series.blogs:
        info = store.blog(blog)
        if info is None or not store.count_posts(blog):
            note = (info or {}).get("note") or "its post list has not been fetched yet"
            issues.append(Issue("error", "blog-not-archived", f"nothing archived from '{blog}': {note}", blog=blog))
        elif not info.get("complete"):
            issues.append(Issue("warning", "listing-incomplete", f"the post list of '{blog}' is only partly read ({store.count_posts(blog)} of {info.get('total_posts') or '?'}); run fetch again to resume", blog=blog))
        elif info.get("total_posts") and store.count_posts(blog) < info["total_posts"] and info.get("adapter") == "api":
            issues.append(Issue("warning", "listing-short", f"'{blog}' reports {info['total_posts']} posts but {store.count_posts(blog)} were listed; some may be hidden or removed", blog=blog))

    first_seen: dict[str, tuple[str, Entry, ImageRow]] = {}
    hashes: list[tuple[str, str, Entry, ImageRow]] = []
    for vo in order.volumes:
        v = vo.volume
        if not vo.entries:
            if store.count_posts(v.blog):
                issues.append(Issue("error" if not v.optional else "warning", "volume-empty", f"no posts selected for volume '{v.title}' - check its tags/filters against the blog's actual tags", v.id, v.blog))
            continue
        for chapter in vo.chapters:
            if not chapter.entries and chapter.title != FRONT_MATTER:
                issues.append(Issue("warning", "chapter-empty", f"chapter '{chapter.title}' has no pages", v.id, v.blog))
            _check_numbering(v, chapter, issues)
        _check_links(v, vo, issues)
        if v.order == "explicit" or v.moves:
            dated = [e for e in vo.entries if e.post.timestamp is not None and e.post.post_id > 0]
            back = [b for a, b in zip(dated, dated[1:]) if b.post.timestamp < a.post.timestamp]
            if back:
                sample = ", ".join(str(e.post.post_id) for e in back[:5])
                issues.append(Issue("info", "placed-out-of-date-order", f"{len(back)} post(s) are placed after a later-dated post, as the series file asks (e.g. {sample}); expected for flashbacks and inserts", v.id, v.blog))
        for e in vo.entries:
            if not e.images:
                issues.append(Issue("info", "post-without-images", "post in the reading order has no images (text only)", v.id, e.post.blog, e.post.post_id, e.post.url))
            for img in e.images:
                where = dict(volume=v.id, blog=e.post.blog, post_id=e.post.post_id, url=e.post.url)
                if img.status == "ok":
                    path = store.abspath(img.path)
                    if check_files and (path is None or not path.exists()):
                        issues.append(Issue("error", "file-missing", f"image {img.idx + 1} was downloaded but its file is gone: {img.path}", **where))
                        continue
                    if check_files and img.bytes is not None and os.path.getsize(path) != img.bytes:
                        issues.append(Issue("error", "file-changed", f"image {img.idx + 1} changed size on disk since download ({img.path}); run verify", **where))
                    if img.decl_width and img.width and img.width < img.decl_width:
                        issues.append(Issue("warning", "below-original-size", f"image {img.idx + 1} is {img.width}x{img.height} but the post declares an original of {img.decl_width}x{img.decl_height}", **where))
                    if img.sha256:
                        if img.sha256 in first_seen:
                            vol0, e0, i0 = first_seen[img.sha256]
                            same_post = (e0.post.blog, e0.post.post_id) == (e.post.blog, e.post.post_id)
                            issues.append(Issue("warning", "duplicate-image", f"image {img.idx + 1} is byte-identical to image {i0.idx + 1} of " + ("the same post" if same_post else f"{e0.post.blog} post {e0.post.post_id} ({vol0})"), **where))
                        else:
                            first_seen[img.sha256] = (v.id, e, img)
                            if img.phash:
                                hashes.append((img.phash, v.id, e, img))
                elif img.status == "pending":
                    issues.append(Issue("error", "page-not-downloaded", f"image {img.idx + 1} has not been downloaded yet", **where))
                elif img.status == "external":
                    issues.append(Issue("warning", "page-external", f"image {img.idx + 1} is hosted outside Tumblr's media hosts and was not fetched: {img.url}", **where))
                else:
                    label = {"missing": "is gone from the server", "blocked": "was refused by the server", "failed": "failed to download"}.get(img.status, img.status)
                    detail = img.url if img.status == "missing" else (img.error or img.url)
                    issues.append(Issue("error", f"page-{img.status}", f"image {img.idx + 1} {label}: {detail}", **where))
    _check_near_duplicates(hashes, near_threshold, issues)

    for blog, entries in order.unplaced.items():
        originals = [e for e in entries if not e.post.is_reblog]
        if originals:
            tags = Counter(norm_tag(t) for e in originals for t in e.post.tags)
            top = ", ".join(f"{t} ({n})" for t, n in tags.most_common(6)) or "no tags"
            issues.append(Issue("info", "unplaced-posts", f"{len(originals)} original image post(s) on '{blog}' are in no volume (most common tags: {top}). See the manifest's 'unplaced' list; add them with include_posts or widen the tag filter if they are story pages.", blog=blog))
    order.issues = issues
    return issues


def _check_numbering(volume: Volume, chapter: ChapterOrder, issues: list[Issue]) -> None:
    runs: dict[str, list[tuple[int, Entry]]] = {}
    for e in chapter.entries:
        text = " ".join([e.post.title, e.post.summary[:160], " ".join(e.post.tags)])
        m = _NUMBERED.search(text)
        if m:
            label = _LABELS.get(m.group(1).lower(), m.group(1).lower())
            runs.setdefault(label, []).append((int(m.group(2)), e))
    for label, run in runs.items():
        if len(run) < 3:
            continue
        for (a, ea), (b, eb) in zip(run, run[1:]):
            where = dict(volume=volume.id, blog=eb.post.blog, post_id=eb.post.post_id, url=eb.post.url)
            if b < a and b != 1:
                issues.append(Issue("warning", "numbering-out-of-order", f"'{label} {b}' comes after '{label} {a}' in chapter '{chapter.title}'", **where))
            elif b > a + 1:
                gap = f"{label} {a + 1}" if b == a + 2 else f"{label}s {a + 1}-{b - 1}"
                issues.append(Issue("warning", "numbering-gap", f"possible missing {gap} in chapter '{chapter.title}' (jumps from {a} to {b})", **where))
            elif b == a:
                issues.append(Issue("info", "numbering-repeat", f"'{label} {b}' appears twice in a row in chapter '{chapter.title}'", **where))


def _check_links(volume: Volume, vo: VolumeOrder, issues: list[Issue]) -> None:
    """Creators often link 'next'/'previous' in captions; our order should agree."""
    entries = vo.entries
    index = {e.post.post_id: i for i, e in enumerate(entries)}
    for i, e in enumerate(entries):
        if "<a" not in e.post.body_html:
            continue
        soup = BeautifulSoup(e.post.body_html, "html.parser")
        for a in soup.find_all("a", href=True):
            target = post_id_from_url(a["href"])
            if target is None or target == e.post.post_id or not _same_blog(a["href"], volume.blog, e.post.url):
                continue
            text = a.get_text(" ", strip=True)
            where = dict(volume=volume.id, blog=e.post.blog, post_id=e.post.post_id, url=e.post.url)
            for words, step, name in ((_NEXT_WORDS, 1, "next"), (_PREV_WORDS, -1, "previous")):
                if not words.search(text):
                    continue
                if target not in index:
                    issues.append(Issue("warning", "linked-page-not-in-order", f"the post links post {target} as its {name} page, but that post is not in this volume", **where))
                elif index[target] != i + step:
                    issues.append(Issue("warning", "link-order-mismatch", f"the post links post {target} as its {name} page, but the reading order puts a different post there", **where))
                break


def _same_blog(href: str, blog: str, post_url: str) -> bool:
    """Is ``href`` a post on the blog that ``post_url`` belongs to?"""
    if "://" not in href:
        return True  # relative link
    if post_url and "/post/" in post_url and href.split("/post/")[0] == post_url.split("/post/")[0]:
        return True
    host = href.split("://", 1)[1].split("/", 1)[0].lower()
    return host == f"{blog.lower()}.tumblr.com"


def _check_near_duplicates(hashes, threshold: int, issues: list[Issue]) -> None:
    """Flag re-uploads/resaves: nearly identical pictures that are not byte-identical."""
    buckets: dict[str, list] = {}
    for item in hashes:
        buckets.setdefault(item[0][:4], []).append(item)
    reported: set[tuple] = set()
    items = sorted(hashes, key=lambda h: h[0])
    for group in list(buckets.values()) + [items[i:i + 2] for i in range(len(items) - 1)]:
        for a in range(len(group)):
            for b in range(a + 1, len(group)):
                ha, va, ea, ia = group[a]
                hb, vb, eb, ib = group[b]
                if ia.sha256 == ib.sha256 or hamming(ha, hb) > threshold:
                    continue
                if not ia.width or not ib.width or abs(ia.width / ia.height - ib.width / ib.height) > 0.02:
                    continue
                if ha in ("0" * 16, "f" * 16) or hb in ("0" * 16, "f" * 16):
                    continue  # flat images hash alike without being alike
                key = tuple(sorted([(ea.post.blog, ea.post.post_id, ia.idx), (eb.post.blog, eb.post.post_id, ib.idx)]))
                if key in reported:
                    continue
                reported.add(key)
                issues.append(Issue("info", "near-duplicate-image", f"image {ib.idx + 1} looks the same as image {ia.idx + 1} of {ea.post.blog} post {ea.post.post_id} ({va}) - possibly a re-upload or a resized copy", vb, eb.post.blog, eb.post.post_id, eb.post.url))


def iso_date(timestamp: int | None) -> str:
    if timestamp is None:
        return ""
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def day(timestamp: int | None) -> str:
    return iso_date(timestamp)[:10]
