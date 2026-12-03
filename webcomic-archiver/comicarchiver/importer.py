"""Bringing in pages obtained some other way.

Three routes, for when the tool may not (or cannot) download something itself:

* ``import_folder`` - images you saved by hand (browser "Save image as...").
  Each file is matched to the page it belongs to by its Tumblr file name, then
  by content; files that match nothing can be appended to a volume.
* a mapping file (CSV/JSON) for exact placement: file -> post, position, date.
* ``import_gallery_dl`` - a folder written by ``gallery-dl --write-metadata``.

Imported files are copied into the library untouched and recorded with
``origin = import`` so the manifest shows how each page was obtained.
"""

from __future__ import annotations

import csv
import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import Series, parse_when, post_id_from
from .imaging import IMAGE_SUFFIXES, BadImage, inspect
from .store import ImageRow, Store
from .tumblr import ImageRef, Post, media_key


@dataclass
class ImportReport:
    matched: int = 0  # filled a known page
    added: int = 0  # new manual page
    duplicates: int = 0  # already in the library
    unmatched: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    posts_created: int = 0


def natural_key(path: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


def _image_files(folder: Path) -> list[Path]:
    files = [p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES]
    return sorted(files, key=lambda p: (str(p.parent), natural_key(p)))


def _store_file(store: Store, src: Path, row: ImageRow, info) -> str:
    post_dir = f"{row.post_id}" if row.post_id >= 0 else f"manual{-row.post_id}"
    name = re.sub(r"[^A-Za-z0-9._-]", "_", src.name)[-120:]
    dest = store.media_dir / row.blog / post_dir / f"{row.idx + 1:02d}-{name}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.resolve() != src.resolve():
        shutil.copy2(src, dest)
    return str(dest.relative_to(store.library))


def _fill(store: Store, row: ImageRow, src: Path, info) -> None:
    store.update_image(
        row.blog, row.post_id, row.idx, status="ok", origin="import", path=_store_file(store, src, row, info),
        fetched_url=None, bytes=info.bytes, sha256=info.sha256, phash=info.phash, format=info.format,
        width=info.width, height=info.height, frames=info.frames, error=None, downloaded_at=time.time(),
    )


def load_mapping(path: Path) -> dict[str, dict]:
    """``file`` -> placement. CSV columns / JSON keys: file, post (id or URL),
    index (1-based position in the post), date, source_url, title."""
    path = Path(path)
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else [dict(v, file=k) for k, v in data.items()]
    else:
        with path.open(newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
    out = {}
    for row in rows:
        name = (row.get("file") or row.get("filename") or "").strip()
        if name:
            out[Path(name).name] = row
    return out


def import_folder(
    store: Store,
    series: Series,
    folder: Path,
    *,
    volume_id: str | None = None,
    after_post: int | None = None,
    mapping: Path | None = None,
    log=print,
) -> ImportReport:
    folder = Path(folder)
    report = ImportReport()
    placement = load_mapping(mapping) if mapping else {}
    volume = series.volume(volume_id) if volume_id else None
    anchor = None
    if after_post is not None:
        if volume is None:
            raise ValueError("--after-post needs --volume")
        anchor = store.post(volume.blog, after_post)
        if anchor is None:
            raise ValueError(f"post {after_post} is not in the archive of '{volume.blog}'")
    manual_seq = int(time.time())  # keeps separate imports in the order they were made

    for src in _image_files(folder):
        try:
            info = inspect(src)
        except BadImage as exc:
            report.invalid.append(f"{src.name}: {exc}")
            log(f"  invalid   {src.name}: {exc}")
            continue
        spec = placement.get(src.name)
        if spec and (spec.get("post") or spec.get("post_id")):
            row = _place_by_mapping(store, series, volume, spec, src, report)
            if row is None:
                report.unmatched.append(src.name)
                log(f"  unmatched {src.name}: the mapping names a post on a blog this series does not use")
                continue
            _fill(store, row, src, info)
            report.matched += 1
            log(f"  placed    {src.name} -> {row.blog}/{row.post_id} image {row.idx + 1} (mapping file)")
            continue
        # 1. Same stored image, recognised by its Tumblr file name.
        known = store.find_images(media_key_=media_key("https://x/" + src.name)) or store.find_by_file_name(src.name)
        rows = [r for r in known if r.status != "ok"]
        if known and not rows and any(r.sha256 == info.sha256 for r in known):
            report.duplicates += 1
            log(f"  duplicate {src.name}: already in the library")
            continue
        if rows:
            for row in rows:
                _fill(store, row, src, info)
            report.matched += 1
            log(f"  matched   {src.name} -> {rows[0].blog}/{rows[0].post_id} image {rows[0].idx + 1} (file name)")
            continue
        # 2. Already have exactly these bytes.
        if store.find_images(sha256=info.sha256):
            report.duplicates += 1
            log(f"  duplicate {src.name}: already in the library")
            continue
        # 3. Unknown picture: append to a volume if one was named.
        if volume is None:
            report.unmatched.append(src.name)
            log(f"  unmatched {src.name}: not a known page (pass --volume to add it as a manual page)")
            continue
        manual_seq += 1
        post_id = store.next_manual_id(volume.blog)
        title = (spec or {}).get("title") or src.stem
        when = parse_when((spec or {}).get("date")) if spec and spec.get("date") else (anchor.timestamp if anchor else None)
        post = Post(
            blog=volume.blog, post_id=post_id, url=(spec or {}).get("source_url", ""), type="photo",
            timestamp=when, title=title, summary=f"Manually imported from {src.name}", source="manual",
            images=[ImageRef(url=(spec or {}).get("source_url") or f"file:{src.name}")],
            raw={"imported_from": src.name},
        )
        store.upsert_post(post, seq=manual_seq, volume_hint=volume.id)
        _fill(store, store.images_for(volume.blog, post_id)[0], src, info)
        report.added += 1
        report.posts_created += 1
        log(f"  added     {src.name} -> new manual page in '{volume.id}'")
    return report


def _place_by_mapping(store, series, volume, spec, src, report) -> ImageRow | None:
    target = spec.get("post") or spec.get("post_id")
    post_id = post_id_from(target)
    blog = spec.get("blog") or (volume.blog if volume else None)
    if not blog:
        m = re.search(r"https?://([A-Za-z0-9-]+)\.tumblr\.com/", str(target))
        blog = m.group(1) if m else None
    if not blog or blog not in series.sources:
        return None
    index = max(1, int(spec.get("index") or 1)) - 1
    if store.post(blog, post_id) is None:
        store.upsert_post(
            Post(blog=blog, post_id=post_id, url=str(target) if "://" in str(target) else "",
                 type="photo", timestamp=parse_when(spec.get("date")) if spec.get("date") else None,
                 title=spec.get("title", ""), source="manual", raw={"imported_from": src.name}),
            volume_hint=volume.id if volume else "",
        )
        report.posts_created += 1
    rows = store.images_for(blog, post_id)
    while len(rows) <= index:
        store.add_image(blog, post_id, ImageRef(url=spec.get("source_url") or f"file:{src.name}"))
        rows = store.images_for(blog, post_id)
    return rows[index]


def import_gallery_dl(store: Store, series: Series, folder: Path, *, log=print) -> ImportReport:
    """Read a ``gallery-dl --write-metadata`` download (``<file>.json`` sidecars)."""
    folder = Path(folder)
    report = ImportReport()
    groups: dict[tuple[str, int], list[tuple[int, Path, dict]]] = {}
    for sidecar in sorted(folder.rglob("*.json")):
        media = sidecar.with_suffix("")  # image.png.json -> image.png
        if not media.is_file() or media.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
        except ValueError:
            report.invalid.append(f"{sidecar.name}: unreadable metadata")
            continue
        blog = meta.get("blog_name") or (meta.get("blog") or {}).get("name")
        if blog not in series.sources or not meta.get("id"):
            report.unmatched.append(media.name)
            continue
        groups.setdefault((blog, int(meta["id"])), []).append((int(meta.get("num") or 1), media, meta))

    for (blog, post_id), items in sorted(groups.items()):
        items.sort(key=lambda t: t[0])
        meta = items[0][2]
        if store.post(blog, post_id) is None:
            refs = [ImageRef(url=(m.get("photo") or {}).get("url") or m.get("url") or f"file:{p.name}") for _, p, m in items]
            store.upsert_post(
                Post(
                    blog=blog, post_id=post_id, url=meta.get("post_url", ""), type=meta.get("type", "photo"),
                    slug=meta.get("slug", ""), timestamp=meta.get("timestamp"), title=meta.get("title") or "",
                    summary=(meta.get("summary") or "")[:240], body_html=meta.get("caption") or meta.get("body") or "",
                    tags=[str(t) for t in meta.get("tags", [])], is_reblog=bool(meta.get("reblogged")),
                    reblog_from=meta.get("reblogged_from_name") or "", reblog_root=meta.get("reblogged_root_name") or "",
                    images=refs, source="gallery-dl", raw={"gallery_dl": True},
                )
            )
            report.posts_created += 1
        rows = store.images_for(blog, post_id)
        for position, (num, media, _m) in enumerate(items):
            try:
                info = inspect(media)
            except BadImage as exc:
                report.invalid.append(f"{media.name}: {exc}")
                continue
            idx = num - 1 if 0 <= num - 1 < len(rows) else position
            if idx >= len(rows):
                idx = store.add_image(blog, post_id, ImageRef(url=f"file:{media.name}"))
                rows = store.images_for(blog, post_id)
            row = rows[idx]
            if row.status == "ok" and row.sha256 == info.sha256:
                report.duplicates += 1
                continue
            _fill(store, row, media, info)
            report.matched += 1
        log(f"  {blog}/{post_id}: {len(items)} file(s)")
    return report
