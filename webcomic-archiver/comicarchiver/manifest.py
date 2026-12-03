"""The manifest: the complete reading order with where everything came from.

Two files are written to the output folder:

``manifest.json``     machine-readable; every volume, chapter, post and image
                      with source URL, publication date, checksum and state.
``READING_ORDER.md``  the same order for humans, plus the list of problems.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .order import Entry, ReadingOrder, iso_date
from .store import ImageRow, Store

SCHEMA_VERSION = 1


def _image(img: ImageRow, page: int | None, duplicate_of: dict[str, str]) -> dict:
    out = {
        "index": img.idx + 1,
        "page": page,
        "status": img.status,
        "source_url": img.url if not img.url.startswith("file:") else None,
        "fetched_url": img.fetched_url,
        "origin": img.origin or None,
        "file": img.path,
        "sha256": img.sha256,
        "bytes": img.bytes,
        "format": img.format,
        "width": img.width,
        "height": img.height,
        "declared_original_size": [img.decl_width, img.decl_height] if img.decl_width else None,
        "error": img.error if img.status != "ok" else None,
    }
    if img.sha256 and duplicate_of.get(img.sha256) not in (None, f"{img.blog}/{img.post_id}/{img.idx + 1}"):
        out["duplicate_of"] = duplicate_of[img.sha256]
    return {k: v for k, v in out.items() if v is not None}


def _post(entry: Entry, pages: list[int | None], duplicate_of: dict[str, str]) -> dict:
    p = entry.post
    out = {
        "blog": p.blog,
        "post_id": p.post_id if p.post_id > 0 else None,
        "source_url": p.url or None,
        "published": iso_date(p.timestamp) or None,
        "type": p.type,
        "title": p.title or None,
        "summary": p.summary or None,
        "tags": p.tags,
        "reblog": {"from": p.reblog_from, "root": p.reblog_root} if p.is_reblog else None,
        "obtained_via": p.source,
        "images": [_image(img, page, duplicate_of) for img, page in zip(entry.images, pages)],
    }
    return {k: v for k, v in out.items() if v is not None}


def build_manifest(order: ReadingOrder, store: Store) -> dict:
    series = order.series
    duplicate_of: dict[str, str] = {}
    for vo in order.volumes:
        for e in vo.entries:
            for img in e.images:
                if img.sha256 and img.status == "ok":
                    duplicate_of.setdefault(img.sha256, f"{img.blog}/{img.post_id}/{img.idx + 1}")
    volumes = []
    for number, vo in enumerate(order.volumes, 1):
        v = vo.volume
        page = 0
        chapters = []
        for chapter in vo.chapters:
            posts = []
            for e in chapter.entries:
                pages = []
                for img in e.images:
                    if img.status == "ok":
                        page += 1
                        pages.append(page)
                    else:
                        pages.append(None)
                posts.append(_post(e, pages, duplicate_of))
            dates = [e.post.timestamp for e in chapter.entries if e.post.timestamp]
            chapters.append({
                "title": chapter.title, "group": chapter.group or None, "posts": posts,
                "post_count": len(posts), "image_count": chapter.image_count,
                "first_published": iso_date(min(dates)) if dates else None,
                "last_published": iso_date(max(dates)) if dates else None,
            })
        states = Counter(img.status for e in vo.entries for img in e.images)
        volumes.append({
            "number": number, "id": v.id, "title": v.title, "role": v.role, "optional": v.optional,
            "note": v.note or None, "blog": v.blog, "source": series.base_url(v.blog),
            "first_page_url": v.first_page_url or None,
            "selection": {
                "order": v.order, "tags_any": v.tags_any, "tags_all": v.tags_all,
                "exclude_tags": v.exclude_tags, "reblogs": v.reblogs,
            },
            "post_count": len(vo.entries), "image_count": vo.image_count, "pages_available": page,
            "image_states": dict(states), "chapters": chapters,
        })
    unplaced = {
        blog: [
            {"post_id": e.post.post_id, "source_url": e.post.url, "published": iso_date(e.post.timestamp) or None,
             "is_reblog": e.post.is_reblog, "tags": e.post.tags, "images": len(e.images), "summary": e.post.summary[:120]}
            for e in entries
        ]
        for blog, entries in order.unplaced.items()
    }
    sources = []
    for blog in series.blogs:
        info = store.blog(blog) or {}
        sources.append({
            "blog": blog, "url": series.base_url(blog), "title": info.get("title") or series.sources[blog].title or None,
            "posts_reported_by_site": info.get("total_posts"), "posts_archived": store.count_posts(blog),
            "listing_complete": bool(info.get("complete")), "read_via": info.get("adapter") or None,
            "limitation": info.get("note") or None,
        })
    levels = Counter(i.level for i in order.issues)
    return {
        "manifest_version": SCHEMA_VERSION,
        "generated": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": f"comicarchiver {__version__}",
        "series": {
            "id": series.id, "title": series.title, "creator": series.creator, "creator_url": series.creator_url or None,
            "description": series.description or None, "attribution": series.attribution or None,
            "usage_note": series.usage_note or None, "related_not_included": series.related_not_included,
        },
        "sources": sources,
        "totals": {
            "volumes": len(volumes), "posts": sum(v["post_count"] for v in volumes),
            "images": sum(v["image_count"] for v in volumes),
            "pages_available": sum(v["pages_available"] for v in volumes),
        },
        "reading_order": volumes,
        "unplaced": unplaced,
        "issues": {"counts": dict(levels), "items": [i.as_dict() for i in order.issues]},
    }


def write_manifest(order: ReadingOrder, store: Store, out_dir: Path) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = build_manifest(order, store)
    json_path = out_dir / "manifest.json"
    json_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path = out_dir / "READING_ORDER.md"
    md_path.write_text(render_markdown(manifest), encoding="utf-8")
    return json_path, md_path


def render_markdown(m: dict) -> str:
    s = m["series"]
    lines = [f"# {s['title']} - reading order", ""]
    lines.append(f"Created by **{s['creator']}**" + (f" ({s['creator_url']})" if s.get("creator_url") else "") + ".")
    if s.get("attribution"):
        lines += ["", s["attribution"]]
    if s.get("usage_note"):
        lines += ["", f"_{s['usage_note']}_"]
    t = m["totals"]
    lines += ["", f"Generated {m['generated']} by {m['generator']}. "
              f"{t['volumes']} volumes, {t['posts']} posts, {t['pages_available']} of {t['images']} pages in the library.", ""]
    lines += ["## Sources", "", "| Blog | Address | Posts archived | Read via | Notes |", "|---|---|---|---|---|"]
    for src in m["sources"]:
        count = f"{src['posts_archived']}" + (f" of {src['posts_reported_by_site']}" if src.get("posts_reported_by_site") else "")
        note = src.get("limitation") or ("complete" if src["listing_complete"] else "listing not complete")
        lines.append(f"| {src['blog']} | {src['url']} | {count} | {src.get('read_via') or '-'} | {note} |")
    lines += ["", "## Order", ""]
    for v in m["reading_order"]:
        flag = " (optional)" if v["optional"] else ""
        lines.append(f"### {v['number']}. {v['title']} - {v['role']}{flag}")
        lines.append("")
        lines.append(f"Source: {v['source']} - {v['post_count']} posts, {v['pages_available']} of {v['image_count']} pages available.")
        if v.get("first_page_url"):
            lines.append(f"Creator's own starting link: {v['first_page_url']}")
        if v.get("note"):
            lines.append(f"\n{v['note']}")
        lines.append("")
        group = None
        for c in v["chapters"]:
            if c.get("group") and c["group"] != group:
                group = c["group"]
                if lines[-1] != "":
                    lines.append("")
                lines.append(f"**{group}**")
                lines.append("")
            span = ""
            if c.get("first_published"):
                a, b = c["first_published"][:10], c["last_published"][:10]
                span = f", {a}" + (f" to {b}" if b != a else "")
            first = next((p.get("source_url") for p in c["posts"] if p.get("source_url")), "")
            link = f" - starts at {first}" if first else ""
            lines.append(f"- {c['title']} - {c['post_count']} posts, {c['image_count']} pages{span}{link}")
        lines.append("")
    if s.get("related_not_included"):
        lines += ["## Related projects that are not part of this reading order", ""]
        for r in s["related_not_included"]:
            lines.append(f"- **{r.get('title', '?')}**" + (f" ({r['url']})" if r.get("url") else "") + (f" - {r['why']}" if r.get("why") else ""))
        lines.append("")
    items = m["issues"]["items"]
    lines += ["## Checks", ""]
    if not items:
        lines.append("No problems found.")
    else:
        counts = m["issues"]["counts"]
        lines.append(", ".join(f"{counts.get(k, 0)} {k}(s)" for k in ("error", "warning", "info")) + ".")
        lines.append("")
        by_code = Counter(i["code"] for i in items)
        shown: Counter = Counter()
        for i in items:
            shown[i["code"]] += 1
            if shown[i["code"]] > 25:
                continue
            where = " ".join(str(x) for x in (i.get("volume"), i.get("url") or i.get("post_id")) if x)
            lines.append(f"- **{i['level']}** `{i['code']}` {i['message']}" + (f" [{where}]" if where else ""))
        for code, n in by_code.items():
            if n > 25:
                lines.append(f"- ... and {n - 25} more `{code}` (all are in manifest.json)")
    lines.append("")
    return "\n".join(lines)
