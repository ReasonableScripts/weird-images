"""PDF: one file per volume, with a bookmark for every chapter.

Built with img2pdf, which places JPEG and PNG data into the PDF without
re-encoding it, so pages keep their original quality. The only pixels that are
touched are ones a PDF cannot hold as-is: transparency is flattened onto white
and only the first frame of an animation is used (both losslessly re-saved as
PNG). Chapters are converted one at a time to keep memory use bounded.
"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from .. import __version__
from ..order import ReadingOrder
from ..store import Store
from . import Page, chapter_label, credits_page, volume_pages, volume_stem

MAX_PT = 14000.0  # PDF pages may not exceed 14400pt; leave a margin
DIRECT_FORMATS = {"JPEG", "PNG"}


def _layout(imgwidthpx, imgheightpx, ndpi):
    """One screen pixel = 0.75pt (96 dpi), shrunk only if the page would be too big."""
    w, h = imgwidthpx * 0.75, imgheightpx * 0.75
    scale = min(1.0, MAX_PT / max(w, h))
    w, h = max(3.0, w * scale), max(3.0, h * scale)
    return w, h, w, h


def _png_bytes(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def _embeddable(page: Page) -> bytes:
    """The file's own bytes when a PDF can hold them, else a lossless PNG."""
    img = page.image
    if img.format in DIRECT_FORMATS and (img.frames or 1) == 1:
        with Image.open(page.path) as im:
            alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            odd = im.mode in ("CMYK", "I;16", "I", "F") and img.format == "PNG"
            interlaced = img.format == "PNG" and im.info.get("interlace")
            if not alpha and not odd and not interlaced:
                return page.path.read_bytes()
    with Image.open(page.path) as im:
        im.seek(0)
        frame = im.convert("RGBA")
        flat = Image.new("RGB", frame.size, (255, 255, 255))
        flat.paste(frame, mask=frame.split()[-1])
        return _png_bytes(flat)


def export_pdf(order: ReadingOrder, store: Store, out_dir: Path, *, credits: bool = True,
               drop_duplicates: bool = False, log=print) -> list[Path]:
    try:
        import img2pdf
        import pikepdf
    except ImportError as exc:
        raise RuntimeError("PDF export needs img2pdf: pip install img2pdf") from exc

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    total = len(order.volumes)
    series = order.series
    for number, vo in enumerate(order.volumes, 1):
        pages = volume_pages(store, vo, drop_duplicates=drop_duplicates)
        if not pages:
            log(f"pdf: volume {number} '{vo.volume.title}' has no pages in the library yet - skipped")
            continue
        target = out_dir / f"{volume_stem(series, order, vo)}.pdf"
        tmp = target.with_suffix(".pdf.tmp")
        doc = pikepdf.Pdf.new()
        bookmarks: list[tuple[str, int]] = []

        def append(blobs: list[bytes]) -> None:
            part = pikepdf.Pdf.open(io.BytesIO(img2pdf.convert(blobs, layout_fun=_layout)))
            doc.pages.extend(part.pages)

        if credits:
            append([_png_bytes(credits_page(series, vo, number, total, len(pages)))])
            bookmarks.append(("Credits and sources", 0))
        for ci, chapter in enumerate(vo.chapters):
            mine = [p for p in pages if p.chapter_index == ci]
            if not mine:
                continue
            bookmarks.append((chapter_label(chapter), len(doc.pages)))
            for start in range(0, len(mine), 40):  # bounded batches
                append([_embeddable(p) for p in mine[start:start + 40]])
        with doc.open_outline() as outline:
            for title, page_index in bookmarks:
                outline.root.append(pikepdf.OutlineItem(title, page_index))
        with doc.open_metadata(set_pikepdf_as_editor=False) as meta:
            meta["dc:title"] = f"{series.title} - {vo.volume.title}"
            meta["dc:creator"] = [series.creator]
            meta["dc:source"] = series.base_url(vo.volume.blog)
            meta["dc:description"] = (
                f"Volume {number} of {total}. {series.attribution} "
                "Personal offline reading copy; see manifest.json for the source of every page."
            ).strip()
            meta["xmp:CreatorTool"] = f"comicarchiver {__version__}"
        doc.docinfo["/Title"] = f"{series.title} - {vo.volume.title}"
        doc.docinfo["/Author"] = series.creator
        doc.docinfo["/Subject"] = series.base_url(vo.volume.blog)
        doc.docinfo["/Creator"] = f"comicarchiver {__version__}"
        doc.Root.PageMode = pikepdf.Name.UseOutlines
        doc.save(tmp)
        doc.close()
        tmp.replace(target)
        written.append(target)
        log(f"pdf: {target.name} ({len(pages)} pages, {len(bookmarks)} bookmarks)")
    return written
