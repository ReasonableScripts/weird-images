"""Offline HTML reader: a small static site that works straight from disk.

    html/index.html      the library: every volume in reading order
    html/reader.html     the reader (continuous scroll or page-by-page)
    html/data/*.js       the reading order (loaded with <script>, so it works
                         from file:// without a web server)
    html/media/...       the pages (hard links to the library where possible)

No network access, no external fonts or scripts.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from bs4 import BeautifulSoup

from .. import __version__
from ..order import ReadingOrder, day
from ..store import Store
from . import chapter_label, safe_name

ASSETS = Path(__file__).with_name("reader_assets")
_ALLOWED = {
    "p", "br", "b", "strong", "i", "em", "u", "s", "strike", "del", "a", "blockquote", "ul", "ol",
    "li", "h1", "h2", "h3", "h4", "h5", "h6", "small", "sub", "sup", "span", "div", "hr", "pre", "code",
}
_DROP = ["script", "style", "iframe", "object", "embed", "form", "input", "button", "video", "audio",
         "svg", "link", "meta", "noscript", "img", "source", "textarea", "select"]


def clean_html(fragment: str) -> str:
    """Post text for display: formatting and links only - no scripts, no media."""
    if not fragment or not fragment.strip():
        return ""
    soup = BeautifulSoup(fragment, "html.parser")
    for tag in soup.find_all(_DROP):
        tag.decompose()
    for tag in list(soup.find_all(True)):
        if tag.name not in _ALLOWED:
            tag.unwrap()
            continue
        href = tag.get("href") if tag.name == "a" else None
        tag.attrs = {}
        if tag.name == "a":
            if href and re.match(r"https?://", href):
                tag["href"] = href
                tag["target"] = "_blank"
                tag["rel"] = "noopener noreferrer"
            else:
                tag.unwrap()
    text = str(soup).strip()
    return text if BeautifulSoup(text, "html.parser").get_text(strip=True) else ""


def _js(name: str, value) -> str:
    return f"{name} = {json.dumps(value, ensure_ascii=True, separators=(',', ':'))};\n"


def _place(src: Path, dest: Path, mode: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        if dest.stat().st_size == src.stat().st_size:
            return
        dest.unlink()
    if mode == "link":
        try:
            os.link(src, dest)
            return
        except OSError:
            pass  # different filesystem, or links unsupported
    shutil.copy2(src, dest)


def export_html(order: ReadingOrder, store: Store, out_dir: Path, *, media: str = "link",
                drop_duplicates: bool = False, manifest_files: tuple[Path, ...] = (), log=print) -> Path:
    """media: 'link' (hard link, falling back to copy), 'copy', or 'reference'
    (point at the library folder instead of duplicating; the two folders must
    then stay where they are)."""
    out_dir = Path(out_dir)
    data_dir = out_dir / "data"
    if data_dir.exists():
        shutil.rmtree(data_dir)
    data_dir.mkdir(parents=True)
    series = order.series
    volumes_meta = []
    seen: set[str] = set()
    for number, vo in enumerate(order.volumes, 1):
        v = vo.volume
        key = safe_name(v.id)
        chapters, page, cover = [], 0, None
        for chapter in vo.chapters:
            posts = []
            first_page = page + 1
            for e in chapter.entries:
                images = []
                for img in e.images:
                    path = store.abspath(img.path)
                    if img.status != "ok" or path is None or not path.exists():
                        continue
                    if drop_duplicates and img.sha256:
                        if img.sha256 in seen:
                            continue
                        seen.add(img.sha256)
                    if media == "reference":
                        src = os.path.relpath(path, out_dir).replace(os.sep, "/")
                    else:
                        _place(path, out_dir / img.path, media)
                        src = img.path.replace(os.sep, "/")
                    page += 1
                    cover = cover or src
                    images.append({"src": src, "w": img.width, "h": img.height, "n": page})
                missing = sum(1 for img in e.images if img.status != "ok")
                text = clean_html(e.post.body_html)
                if not images and not text and not e.post.question and not missing:
                    continue  # nothing to show for this post
                posts.append({
                    "id": e.post.post_id if e.post.post_id > 0 else None, "url": e.post.url, "date": day(e.post.timestamp),
                    "title": e.post.title, "ask": e.post.question, "html": text, "tags": e.post.tags,
                    "reblog": e.post.reblog_from if e.post.is_reblog else "", "images": images, "missing": missing,
                })
            dates = [e.post.timestamp for e in chapter.entries if e.post.timestamp]
            chapters.append({
                "title": chapter.title, "group": chapter.group, "label": chapter_label(chapter), "posts": posts,
                "first_page": first_page, "pages": page - first_page + 1,
                "from": day(min(dates)) if dates else "", "to": day(max(dates)) if dates else "",
            })
        (data_dir / f"{key}.js").write_text(
            "window.COMIC_VOLUMES = window.COMIC_VOLUMES || {};\n" + _js(f"window.COMIC_VOLUMES[{json.dumps(key)}]", {"chapters": chapters}),
            encoding="utf-8",
        )
        dates = [e.post.timestamp for e in vo.entries if e.post.timestamp]
        volumes_meta.append({
            "key": key, "number": number, "title": v.title, "role": v.role, "optional": v.optional, "note": v.note,
            "blog": v.blog, "source": series.base_url(v.blog), "pages": page, "posts": len(vo.entries), "cover": cover,
            "from": day(min(dates)) if dates else "", "to": day(max(dates)) if dates else "",
            "chapters": [{"label": c["label"], "title": c["title"], "group": c["group"], "pages": c["pages"],
                          "first_page": c["first_page"], "posts": len(c["posts"])} for c in chapters],
        })
        log(f"html: volume {number} '{v.title}' - {page} pages in {len(chapters)} chapter(s)")
    counts = {level: sum(1 for i in order.issues if i.level == level) for level in ("error", "warning", "info")}
    (data_dir / "series.js").write_text(_js("window.COMIC_SERIES", {
        "id": series.id, "title": series.title, "creator": series.creator, "creator_url": series.creator_url,
        "description": series.description, "attribution": series.attribution, "usage_note": series.usage_note,
        "related": series.related_not_included, "volumes": volumes_meta, "issues": counts,
        "generator": f"comicarchiver {__version__}",
        "docs": [p.name for p in manifest_files],
    }), encoding="utf-8")
    assets_out = out_dir / "assets"
    assets_out.mkdir(parents=True, exist_ok=True)
    for name in ("reader.css", "reader.js", "library.js"):
        shutil.copyfile(ASSETS / name, assets_out / name)
    title = _escape(series.title)
    for name in ("index.html", "reader.html"):
        (out_dir / name).write_text((ASSETS / name).read_text(encoding="utf-8").replace("__TITLE__", title), encoding="utf-8")
    for path in manifest_files:
        if Path(path).exists():
            shutil.copyfile(path, out_dir / Path(path).name)
    return out_dir / "index.html"


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
