"""Reading formats built from the local library: CBZ, PDF, offline HTML."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..config import Series
from ..order import ChapterOrder, Entry, ReadingOrder, VolumeOrder, day
from ..store import ImageRow, Store


@dataclass
class Page:
    path: Path
    image: ImageRow
    entry: Entry
    chapter_index: int
    number: int  # 1-based within the volume


def volume_pages(store: Store, vo: VolumeOrder, *, drop_duplicates: bool = False, seen: set[str] | None = None) -> list[Page]:
    """Every page of a volume that exists on disk, in reading order."""
    pages: list[Page] = []
    seen = seen if seen is not None else set()
    for ci, chapter in enumerate(vo.chapters):
        for entry in chapter.entries:
            for img in entry.images:
                path = store.abspath(img.path)
                if img.status != "ok" or path is None or not path.exists():
                    continue
                if drop_duplicates and img.sha256:
                    if img.sha256 in seen:
                        continue
                    seen.add(img.sha256)
                pages.append(Page(path, img, entry, ci, len(pages) + 1))
    return pages


def safe_name(text: str) -> str:
    keep = "".join(c if c.isalnum() or c in "-_." else "-" for c in text.strip().lower())
    while "--" in keep:
        keep = keep.replace("--", "-")
    return keep.strip("-") or "untitled"


def volume_stem(series: Series, order: ReadingOrder, vo: VolumeOrder) -> str:
    number = order.volumes.index(vo) + 1
    return f"{safe_name(series.id)}-v{number:02d}-{safe_name(vo.volume.id)}"


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow
        return ImageFont.load_default()


def credits_page(series: Series, vo: VolumeOrder, number: int, total: int, page_count: int) -> Image.Image:
    """A generated front page that carries the attribution into every export."""
    w, h = 1200, 1600
    im = Image.new("RGB", (w, h), (250, 249, 246))
    d = ImageDraw.Draw(im)
    ink, soft, rule = (28, 28, 32), (95, 95, 105), (200, 198, 190)
    y = 150
    d.text((90, y), series.title, font=_font(64), fill=ink)
    y += 100
    d.text((90, y), f"Volume {number} of {total}", font=_font(30), fill=soft)
    y += 50
    for line in textwrap.wrap(vo.volume.title, 34):
        d.text((90, y), line, font=_font(52), fill=ink)
        y += 66
    y += 16
    d.line((90, y, w - 90, y), fill=rule, width=3)
    y += 40

    def block(label: str, text: str, size: int = 28, width: int = 66) -> None:
        nonlocal y
        if not text:
            return
        d.text((90, y), label.upper(), font=_font(20), fill=soft)
        y += 32
        for para in text.split("\n"):
            for line in textwrap.wrap(para, width) or [""]:
                d.text((90, y), line, font=_font(size), fill=ink)
                y += size + 10
        y += 22

    block("Created by", series.creator + (f"  -  {series.creator_url}" if series.creator_url else ""))
    block("Original publication", f"{series.base_url(vo.volume.blog)}")
    dates = [e.post.timestamp for e in vo.entries if e.post.timestamp]
    if dates:
        block("Published", f"{day(min(dates))} to {day(max(dates))}")
    block("In this volume", f"{len(vo.chapters)} chapter(s), {len(vo.entries)} posts, {page_count} pages"
          + (f"  -  {vo.volume.role}" if vo.volume.role else ""))
    if vo.volume.note:
        block("Reading note", vo.volume.note, 24, 78)
    if series.attribution:
        block("Attribution", series.attribution, 24, 78)
    block("About this copy", series.usage_note or "Personal offline reading copy. Not for redistribution.", 24, 78)
    d.text((90, h - 90), "Source of every page: see manifest.json / READING_ORDER.md", font=_font(20), fill=soft)
    return im


def chapter_label(chapter: ChapterOrder) -> str:
    return f"{chapter.group}: {chapter.title}" if chapter.group else chapter.title
