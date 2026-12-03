"""CBZ: a zip of the original image files plus ComicInfo.xml.

Images are stored (not recompressed) byte-for-byte as downloaded, named so any
comic reader sorts them into reading order.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from .. import __version__
from ..order import ReadingOrder, VolumeOrder, day
from ..store import Store
from . import chapter_label, credits_page, volume_pages, volume_stem


def _comic_info(order: ReadingOrder, vo: VolumeOrder, number: int, pages, with_credits: bool) -> str:
    s, v = order.series, vo.volume
    dates = [e.post.timestamp for e in vo.entries if e.post.timestamp]
    year, month, dom = (day(min(dates)).split("-") if dates else ("", "", ""))
    offset = 1 if with_credits else 0
    page_xml = []
    if with_credits:
        page_xml.append('    <Page Image="0" Type="FrontCover" />')
    started: set[int] = set()
    for p in pages:
        bookmark = ""
        if p.chapter_index not in started:
            started.add(p.chapter_index)
            bookmark = f' Bookmark="{escape(chapter_label(vo.chapters[p.chapter_index]), {chr(34): "&quot;"})}"'
        page_xml.append(
            f'    <Page Image="{p.number - 1 + offset}" ImageWidth="{p.image.width or 0}" '
            f'ImageHeight="{p.image.height or 0}" ImageSize="{p.image.bytes or 0}"{bookmark} />'
        )
    notes = (
        f"Archived with comicarchiver {__version__} for personal offline reading. "
        f"{s.attribution} Sources and dates of every page: manifest.json."
    ).strip()
    fields = [
        ("Title", v.title), ("Series", s.title), ("Number", str(number)), ("Count", str(len(order.volumes))),
        ("Volume", str(number)), ("Summary", v.note or s.description), ("Notes", notes),
        ("Year", year.lstrip("0")), ("Month", month.lstrip("0")), ("Day", dom.lstrip("0")),
        ("Writer", s.creator), ("Penciller", s.creator), ("Web", s.base_url(v.blog)),
        ("PageCount", str(len(pages) + offset)), ("Format", "Web Comic"), ("Manga", "No"),
    ]
    body = "\n".join(f"  <{k}>{escape(val)}</{k}>" for k, val in fields if val)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ComicInfo xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema">\n'
        f"{body}\n  <Pages>\n" + "\n".join(page_xml) + "\n  </Pages>\n</ComicInfo>\n"
    )


def export_cbz(order: ReadingOrder, store: Store, out_dir: Path, *, credits: bool = True,
               drop_duplicates: bool = False, log=print) -> list[Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    total = len(order.volumes)
    for number, vo in enumerate(order.volumes, 1):
        pages = volume_pages(store, vo, drop_duplicates=drop_duplicates)
        if not pages:
            log(f"cbz: volume {number} '{vo.volume.title}' has no pages in the library yet - skipped")
            continue
        target = out_dir / f"{volume_stem(order.series, order, vo)}.cbz"
        tmp = target.with_suffix(".cbz.tmp")
        width = max(4, len(str(len(pages))))
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
            if credits:
                buf = io.BytesIO()
                credits_page(order.series, vo, number, total, len(pages)).save(buf, "PNG", optimize=True)
                zf.writestr(f"{'0' * width}_credits.png", buf.getvalue())
            for p in pages:
                ext = p.path.suffix.lower() or ".png"
                zf.write(p.path, f"{p.number:0{width}d}_c{p.chapter_index + 1:02d}{ext}")
            zf.writestr("ComicInfo.xml", _comic_info(order, vo, number, pages, credits))
        tmp.replace(target)
        written.append(target)
        log(f"cbz: {target.name} ({len(pages)} pages)")
    return written
