"""Fetching the images themselves - politely, verifiably and resumably.

Files are saved exactly as the server sent them (no re-encoding) under
``media/<blog>/<post id>/<nn>-<original file name>``. Every image has a state
in the database, so a run can stop anywhere and the next one continues with
whatever is still pending.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .config import Series
from .imaging import BadImage, inspect
from .net import Blocked, NetError, NotFound, PoliteSession
from .order import ReadingOrder
from .store import ImageRow, Store
from .tumblr import is_media_host


@dataclass
class DownloadReport:
    done: int = 0
    skipped: int = 0
    failed: int = 0
    missing: int = 0
    blocked: int = 0
    external: int = 0
    bytes: int = 0
    interrupted: bool = False
    problems: list[str] = field(default_factory=list)


def _safe_name(url: str) -> str:
    name = urlsplit(url).path.rsplit("/", 1)[-1] or "image"
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)[-120:]
    return name if "." in name else name + ".img"


def target_path(store: Store, row: ImageRow, url: str) -> Path:
    post_dir = f"{row.post_id}" if row.post_id >= 0 else f"manual{-row.post_id}"
    return store.media_dir / row.blog / post_dir / f"{row.idx + 1:02d}-{_safe_name(url)}"


def images_in_order(order: ReadingOrder, include_unplaced: bool = False) -> list[ImageRow]:
    rows = [img for vo in order.volumes for e in vo.entries for img in e.images]
    if include_unplaced:
        rows += [img for entries in order.unplaced.values() for e in entries for img in e.images]
    return rows


def download_images(
    session: PoliteSession,
    store: Store,
    series: Series,
    rows: list[ImageRow],
    *,
    retry: tuple[str, ...] = ("failed",),
    limit: int | None = None,
    extra_hosts: list[str] | None = None,
    log=print,
) -> DownloadReport:
    """Download every pending image in ``rows`` (already in reading order)."""
    report = DownloadReport()
    hosts = list(series.media_hosts) + list(extra_hosts or [])
    for blog in series.blogs:  # test servers / self-hosted mirrors serve media themselves
        host = urlsplit(series.base_url(blog)).netloc.lower().split(":")[0]
        if not host.endswith("tumblr.com") and host not in hosts:
            hosts.append(host)
    todo = []
    for row in rows:
        if row.status == "ok" and row.path and (store.library / row.path).exists():
            report.skipped += 1
        elif row.status in ("pending", "ok") or row.status in retry:
            todo.append(row)
        else:
            report.skipped += 1
    if limit is not None:
        todo = todo[:limit]
    total = len(todo)
    if not total:
        log("nothing to download - every selected image is already in the library")
        return report
    log(f"downloading {total} image(s); {report.skipped} already done or not retryable")
    try:
        for n, row in enumerate(todo, 1):
            outcome = _download_one(session, store, row, hosts)
            setattr(report, outcome.kind, getattr(report, outcome.kind) + 1)
            report.bytes += outcome.bytes
            if outcome.kind != "done":
                report.problems.append(f"{row.blog}/{row.post_id} image {row.idx + 1}: {outcome.message}")
            log(f"[{n}/{total}] {row.blog}/{row.post_id} #{row.idx + 1}: {outcome.message}")
    except KeyboardInterrupt:
        report.interrupted = True
        log("interrupted - progress is saved; run the same command again to resume")
    return report


@dataclass
class _Outcome:
    kind: str
    message: str
    bytes: int = 0


def _download_one(session: PoliteSession, store: Store, row: ImageRow, hosts: list[str]) -> _Outcome:
    candidates = row.candidates or [row.url]
    usable = [u for u in candidates if is_media_host(u, hosts)]
    attempts = row.attempts + 1
    if not usable:
        store.update_image(row.blog, row.post_id, row.idx, status="external", error="host not in the allowed media hosts", attempts=attempts)
        return _Outcome("external", f"skipped, hosted elsewhere ({urlsplit(row.url).netloc})")
    last = _Outcome("failed", "no candidate URL worked")
    for position, url in enumerate(usable):
        dest = target_path(store, row, url)
        try:
            result = session.download(url, dest)
            info = inspect(dest)
        except NotFound as exc:
            last = _Outcome("missing", f"gone from the server ({exc.status})")
            continue
        except Blocked as exc:
            last = _Outcome("blocked", f"refused: {exc}")
            continue
        except NetError as exc:
            last = _Outcome("failed", str(exc))
            break  # transient: keep the partial file, try again next run
        except BadImage as exc:
            dest.unlink(missing_ok=True)
            last = _Outcome("failed", f"downloaded file is not a valid image ({exc})")
            continue
        final = dest
        wanted = dest.with_suffix("." + info.extension)
        if dest.suffix.lower() in (".pnj", ".gifv", ".img") and wanted != dest:
            dest.replace(wanted)  # name the file after what it really contains
            final = wanted
        store.update_image(
            row.blog, row.post_id, row.idx, status="ok", origin="download",
            path=str(final.relative_to(store.library)), fetched_url=url, bytes=info.bytes, sha256=info.sha256,
            phash=info.phash, format=info.format, width=info.width, height=info.height, frames=info.frames,
            error=None, attempts=attempts, downloaded_at=time.time(),
        )
        note = "" if position == 0 else " (fallback size)"
        resumed = f", resumed at byte {result.resumed_from}" if result.resumed_from else ""
        return _Outcome("done", f"ok {info.width}x{info.height} {info.format} {info.bytes:,} B{note}{resumed}", info.bytes)
    store.update_image(row.blog, row.post_id, row.idx, status=last.kind, error=last.message, attempts=attempts)
    return last


def verify_library(store: Store, log=print) -> tuple[int, list[str]]:
    """Re-read every downloaded file; anything damaged goes back to 'pending'."""
    checked, problems = 0, []
    for rows in store.all_images().values():
        for row in rows:
            if row.status != "ok":
                continue
            checked += 1
            path = store.abspath(row.path)
            reason = ""
            if path is None or not path.exists():
                reason = "file is missing"
            else:
                try:
                    info = inspect(path)
                    if row.sha256 and info.sha256 != row.sha256:
                        reason = "content changed since download"
                except BadImage as exc:
                    reason = f"file is damaged ({exc})"
            if reason:
                problems.append(f"{row.blog}/{row.post_id} image {row.idx + 1}: {reason}")
                store.update_image(row.blog, row.post_id, row.idx, status="pending", error=reason)
                log(f"  {problems[-1]} -> queued for re-download")
    return checked, problems
