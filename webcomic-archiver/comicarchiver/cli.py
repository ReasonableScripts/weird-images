"""Command line for comicarchiver. Run ``comicarchiver --help``."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from . import DEFAULT_USER_AGENT, __version__
from .config import ConfigError, Series, load_series, norm_tag
from .download import download_images, images_in_order, verify_library
from .fetch import browser_renderer, fetch_blog
from .importer import import_folder, import_gallery_dl
from .manifest import write_manifest
from .net import Blocked, NetError, PoliteSession
from .order import ReadingOrder, build_order, day, run_checks
from .store import Store
from .tumblr import V1Api, chrono_tag_url

DEFAULT_SERIES = Path(__file__).resolve().parent.parent / "series" / "jitterbug_jive.toml"
FORMATS = ("cbz", "pdf", "html")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="comicarchiver",
        description="Personal offline archive of a Tumblr-hosted webcomic, in its intended reading order.",
        epilog="Typical first run:  comicarchiver run      (safe to stop and re-run; it resumes)",
    )
    p.add_argument("--version", action="version", version=f"comicarchiver {__version__}")
    p.add_argument("--series", type=Path, default=DEFAULT_SERIES, help="series definition (TOML). Default: the bundled Jitterbug Jive file")
    p.add_argument("--library", type=Path, default=Path("library"), help="where posts, images and state are kept (default: ./library)")
    p.add_argument("--output", type=Path, default=Path("output"), help="where the manifest and reading formats are written (default: ./output)")
    p.add_argument("--delay", type=float, default=1.0, help="seconds between requests to one host; never less than the site's Crawl-delay (default: 1.0)")
    p.add_argument("--contact", default="", help="optional contact note appended to the User-Agent")
    p.add_argument("--quiet", action="store_true", help="only print summaries and problems")
    sub = p.add_subparsers(dest="command", required=True, metavar="command")

    sub.add_parser("plan", help="show the reading order this series file defines (no network)")
    sub.add_parser("probe", help="check each blog: robots.txt, availability, post count (one or two requests per blog)")

    f = sub.add_parser("fetch", help="read each blog's post list into the library (resumable)")
    _fetch_args(f)

    d = sub.add_parser("download", help="download the images of the reading order (resumable)")
    _download_args(d)

    i = sub.add_parser("import", help="add images you saved by hand")
    i.add_argument("folder", type=Path)
    i.add_argument("--volume", help="append pictures that match no known page to this volume")
    i.add_argument("--after-post", type=int, help="with --volume: place them right after this post id")
    i.add_argument("--map", type=Path, help="CSV/JSON mapping: file, post, index, date, source_url, title")

    g = sub.add_parser("import-gallery-dl", help="add a folder downloaded with gallery-dl --write-metadata")
    g.add_argument("folder", type=Path)

    c = sub.add_parser("check", help="look for missing pages, duplicates and ordering problems")
    c.add_argument("--strict", action="store_true", help="exit with status 1 if any error is found")
    c.add_argument("--all", action="store_true", help="list every issue instead of a sample per kind")

    b = sub.add_parser("build", help="write the manifest and the reading formats")
    _build_args(b)

    sub.add_parser("status", help="how much of each volume is in the library")
    t = sub.add_parser("tags", help="tag statistics for a blog, to tune which posts a volume selects")
    t.add_argument("--blog", action="append")
    t.add_argument("--top", type=int, default=30)
    sub.add_parser("verify", help="re-read every downloaded file; damaged ones are queued again")

    r = sub.add_parser("run", help="fetch, download, check and build in one go")
    _fetch_args(r)
    _download_args(r)
    _build_args(r)
    return p


def _fetch_args(a) -> None:
    a.add_argument("--blog", action="append", help="only this blog (repeatable)")
    a.add_argument("--update", action="store_true", help="look for posts newer than the last complete listing")
    a.add_argument("--restart", action="store_true", help="forget the saved position and list from the start")
    a.add_argument("--adapter", choices=("auto", "api", "html"), default="auto", help="auto = public JSON feed, falling back to reading the HTML pages")
    a.add_argument("--engine", choices=("http", "browser"), default="http", help="for the HTML adapter: plain requests or a real browser (Playwright)")
    a.add_argument("--headed", action="store_true", help="with --engine browser: show the window (so you can answer a consent prompt yourself)")
    a.add_argument("--browser-path", help="with --engine browser: path to a Chromium executable")
    a.add_argument("--max-pages", type=int, help="stop after this many listing pages per blog (resume later)")


def _download_args(a) -> None:
    a.add_argument("--volume", action="append", help="only this volume id (repeatable)")
    a.add_argument("--all-posts", action="store_true", help="also download images of posts outside the reading order")
    a.add_argument("--limit", type=int, help="download at most this many images this run")
    a.add_argument("--retry", default="failed", help="comma list of states to try again: failed,missing,blocked,external (default: failed)")
    a.add_argument("--allow-host", action="append", default=[], help="additional image host to download from (repeatable)")


def _build_args(a) -> None:
    a.add_argument("--formats", default=",".join(FORMATS), help="comma list of cbz,pdf,html (default: all)")
    a.add_argument("--no-credits", action="store_true", help="omit the generated credits page from CBZ/PDF")
    a.add_argument("--drop-duplicates", action="store_true", help="leave out byte-identical repeats of an earlier page")
    a.add_argument("--html-media", choices=("link", "copy", "reference"), default="link", help="how the HTML reader gets its images (default: hard link, else copy)")


class App:
    def __init__(self, args, out=print):
        self.args = args
        self.out = out
        self.say = (lambda *_a, **_k: None) if args.quiet else out
        self.series: Series = load_series(args.series)
        self.store = Store(args.library)
        self._session: PoliteSession | None = None

    @property
    def session(self) -> PoliteSession:
        if self._session is None:
            agent = DEFAULT_USER_AGENT + (f" {self.args.contact}" if self.args.contact else "")
            self._session = PoliteSession(user_agent=agent, delay=self.args.delay, log=self.say)
        return self._session

    def order(self, checks: bool = True) -> ReadingOrder:
        order = build_order(self.series, self.store)
        if checks:
            run_checks(order, self.store)
        return order

    # ---------------------------------------------------------------- plan
    def plan(self) -> int:
        s = self.series
        self.out(f"{s.title} - by {s.creator}" + (f" ({s.creator_url})" if s.creator_url else ""))
        if s.description:
            self.out(s.description)
        self.out("")
        for n, v in enumerate(s.volumes, 1):
            flag = " [optional]" if v.optional else ""
            self.out(f"{n}. {v.title}  ({v.role}){flag}")
            self.out(f"   source   {s.base_url(v.blog)}")
            rule = []
            if v.order == "explicit":
                rule.append(f"{len(v.posts)} listed posts, in the listed order")
            else:
                if v.tags_any:
                    rule.append("tagged " + " or ".join(repr(t) for t in v.tags_any))
                if v.tags_all:
                    rule.append("tagged all of " + ", ".join(repr(t) for t in v.tags_all))
                if v.exclude_tags:
                    rule.append("not tagged " + ", ".join(repr(t) for t in v.exclude_tags))
                rule.append("reblogs " + ("included" if v.reblogs == "include" else "excluded"))
                rule.append("oldest first")
            self.out(f"   select   {'; '.join(rule)}")
            if v.first_page_url:
                self.out(f"   starts   {v.first_page_url}")
            if v.chapters:
                self.out(f"   chapters {len(v.chapters)}: {v.chapters[0].title} ... {v.chapters[-1].title}")
            if v.note:
                self.out(f"   note     {v.note}")
        if s.related_not_included:
            self.out("\nNot part of this reading order:")
            for r in s.related_not_included:
                self.out(f" - {r.get('title')}: {r.get('why', '')}")
        return 0

    # ---------------------------------------------------------------- probe
    def probe(self) -> int:
        self.out(f"client identification: {self.session.user_agent}\n")
        worst = 0
        for blog in self.series.blogs:
            base = self.series.base_url(blog)
            api = V1Api(self.session, blog, base)
            self.out(f"{blog}  {base}")
            try:
                rules = self.session.describe_robots(api.url(0, 1))
                self.out(f"  robots.txt: {rules['robots_txt']}; feed allowed: {rules['allowed']}; crawl delay: {rules['crawl_delay']:g}s")
                data, posts = api.page(0, 1)
                info = data.get("tumblelog") or {}
                newest = day(posts[0].timestamp) if posts else "-"
                self.out(f"  public JSON feed: OK - \"{info.get('title', '')}\", {data.get('posts-total')} posts, newest {newest}")
            except Blocked as exc:
                worst = 2
                self.out(f"  NOT AVAILABLE to this tool: {exc}")
                self.out("  -> not bypassed. Save the pages by hand and use 'import', or see the README.")
            except NetError as exc:
                worst = max(worst, 1)
                self.out(f"  JSON feed failed ({exc}); 'fetch --adapter html' may still work")
            for v in self.series.volumes:
                if v.blog == blog and v.tags_any:
                    self.out(f"  volume '{v.id}' follows {chrono_tag_url(base, v.tags_any[0])}")
        return worst

    # ---------------------------------------------------------------- fetch
    def fetch(self) -> int:
        a = self.args
        blogs = a.blog or self.series.blogs
        unknown = [b for b in blogs if b not in self.series.sources]
        if unknown:
            raise ConfigError(f"not a blog of this series: {', '.join(unknown)}")
        render = close = None
        if a.engine == "browser":
            render, close = browser_renderer(headed=a.headed, executable_path=a.browser_path, user_agent=self.session.user_agent)
        limited = []
        try:
            for blog in blogs:
                report = fetch_blog(
                    self.session, self.store, blog, self.series.base_url(blog),
                    adapter="html" if a.engine == "browser" else a.adapter,
                    update=a.update, restart=a.restart, max_pages=a.max_pages, render=render, log=self.say,
                )
                state = "complete" if report.complete else ("LIMITED" if report.limitation else "partial")
                self.out(f"{blog}: {self.store.count_posts(blog)} posts in the library (+{report.new_posts} new) - {state}")
                if report.limitation:
                    limited.append(blog)
                    self.out(f"  {report.limitation}")
        except KeyboardInterrupt:
            self.out("interrupted - progress is saved; run the same command again to resume")
            return 130
        finally:
            if close:
                close()
        return 2 if limited else 0

    # ---------------------------------------------------------------- download
    def download(self) -> int:
        a = self.args
        order = self.order(checks=False)
        if a.volume:
            for vid in a.volume:
                self.series.volume(vid)
            order.volumes = [vo for vo in order.volumes if vo.volume.id in a.volume]
        rows = images_in_order(order, include_unplaced=a.all_posts)
        retry = tuple(s.strip() for s in a.retry.split(",") if s.strip())
        try:
            report = download_images(self.session, self.store, self.series, rows, retry=retry, limit=a.limit,
                                     extra_hosts=a.allow_host, log=self.say)
        except Blocked as exc:
            self.out(f"download stopped: {exc}")
            return 2
        self.out(
            f"images: {report.done} downloaded ({report.bytes / 1e6:.1f} MB), {report.skipped} already present/skipped, "
            f"{report.failed} failed, {report.missing} gone, {report.blocked} refused, {report.external} external"
        )
        for line in report.problems[:20]:
            self.out(f"  {line}")
        if len(report.problems) > 20:
            self.out(f"  ... {len(report.problems) - 20} more; see 'check'")
        if report.interrupted:
            return 130
        return 1 if (report.failed or report.blocked) else 0

    # ---------------------------------------------------------------- import
    def import_(self) -> int:
        a = self.args
        report = import_folder(self.store, self.series, a.folder, volume_id=a.volume, after_post=a.after_post,
                               mapping=a.map, log=self.say)
        self._import_summary(report)
        return 0

    def import_gallery_dl(self) -> int:
        report = import_gallery_dl(self.store, self.series, self.args.folder, log=self.say)
        self._import_summary(report)
        return 0

    def _import_summary(self, report) -> None:
        self.out(
            f"imported: {report.matched} matched to known pages, {report.added} added as manual pages, "
            f"{report.duplicates} already present, {len(report.unmatched)} unmatched, {len(report.invalid)} invalid"
        )
        for name in report.unmatched[:15]:
            self.out(f"  unmatched: {name}")
        for name in report.invalid[:15]:
            self.out(f"  invalid: {name}")

    # ---------------------------------------------------------------- check
    def check(self, order: ReadingOrder | None = None) -> int:
        order = order or self.order()
        issues = order.issues
        counts = Counter(i.level for i in issues)
        if not issues:
            self.out("checks: no problems found")
            return 0
        self.out(f"checks: {counts.get('error', 0)} error(s), {counts.get('warning', 0)} warning(s), {counts.get('info', 0)} note(s)")
        show_all = getattr(self.args, "all", False)
        per_code: Counter = Counter()
        total = Counter(i.code for i in issues)
        for issue in sorted(issues, key=lambda i: ("error", "warning", "info").index(i.level)):
            per_code[issue.code] += 1
            if not show_all and per_code[issue.code] > 5:
                continue
            where = " ".join(str(x) for x in (issue.volume, issue.url or issue.post_id) if x)
            self.out(f"  {issue.level:7} {issue.code}: {issue.message}" + (f"  [{where}]" if where else ""))
        if not show_all:
            for code, n in total.items():
                if n > 5:
                    self.out(f"  ... {n - 5} more '{code}' (use check --all, or see manifest.json)")
        return 1 if (getattr(self.args, "strict", False) and counts.get("error")) else 0

    # ---------------------------------------------------------------- build
    def build(self, order: ReadingOrder | None = None) -> int:
        a = self.args
        formats = [f.strip().lower() for f in a.formats.split(",") if f.strip()]
        bad = [f for f in formats if f not in FORMATS]
        if bad:
            raise ConfigError(f"unknown format(s): {', '.join(bad)} (choose from {', '.join(FORMATS)})")
        order = order or self.order()
        out = Path(a.output)
        json_path, md_path = write_manifest(order, self.store, out)
        self.out(f"manifest: {json_path}")
        self.out(f"reading order: {md_path}")
        if not any(vo.image_count for vo in order.volumes):
            self.out("no pages in the library yet - reading formats skipped (run fetch and download, or import)")
            return 0
        if "cbz" in formats:
            from .export.cbz import export_cbz

            files = export_cbz(order, self.store, out / "cbz", credits=not a.no_credits, drop_duplicates=a.drop_duplicates, log=self.say)
            self.out(f"cbz: {len(files)} file(s) in {out / 'cbz'}")
        if "pdf" in formats:
            from .export.pdf import export_pdf

            try:
                files = export_pdf(order, self.store, out / "pdf", credits=not a.no_credits, drop_duplicates=a.drop_duplicates, log=self.say)
                self.out(f"pdf: {len(files)} file(s) in {out / 'pdf'}")
            except RuntimeError as exc:
                self.out(f"pdf: skipped - {exc}")
        if "html" in formats:
            from .export.html import export_html

            index = export_html(order, self.store, out / "html", media=a.html_media, drop_duplicates=a.drop_duplicates,
                                manifest_files=(json_path, md_path), log=self.say)
            self.out(f"html: open {index}")
        return 0

    # ---------------------------------------------------------------- status
    def status(self) -> int:
        order = self.order(checks=False)
        self.out(f"library: {self.store.library.resolve()}")
        for blog in self.series.blogs:
            info = self.store.blog(blog) or {}
            listing = "complete" if info.get("complete") else ("not started" if not info else "partial")
            total = info.get("total_posts")
            self.out(f"  {blog}: {self.store.count_posts(blog)}" + (f"/{total}" if total else "") + f" posts listed ({listing})"
                     + (f" - {info['note']}" if info.get("note") else ""))
        self.out("")
        for n, vo in enumerate(order.volumes, 1):
            states = Counter(img.status for e in vo.entries for img in e.images)
            have, total = states.get("ok", 0), sum(states.values())
            rest = ", ".join(f"{count} {state}" for state, count in sorted(states.items()) if state != "ok")
            self.out(f"{n}. {vo.volume.title}: {len(vo.entries)} posts, {have}/{total} pages" + (f" ({rest})" if rest else ""))
        return 0

    def tags(self) -> int:
        for blog in self.args.blog or self.series.blogs:
            posts = self.store.posts(blog)
            images = self.store.all_images(blog)
            with_images = [p for p in posts if images.get((p.blog, p.post_id))]
            originals = [p for p in with_images if not p.is_reblog]
            self.out(f"{blog}: {len(posts)} posts; {len(with_images)} with images ({len(originals)} original, {len(with_images) - len(originals)} reblogs)")
            counts = Counter(norm_tag(t) for p in with_images for t in p.tags)
            reblogged = Counter(norm_tag(t) for p in with_images if p.is_reblog for t in p.tags)
            for tag, n in counts.most_common(self.args.top):
                self.out(f"  {n:6}  {tag}" + (f"  ({reblogged[tag]} reblogs)" if reblogged[tag] else ""))
            untagged = sum(1 for p in with_images if not p.tags)
            if untagged:
                self.out(f"  {untagged:6}  (no tags)")
        return 0

    def verify(self) -> int:
        checked, problems = verify_library(self.store, log=self.out)
        self.out(f"verified {checked} file(s); {len(problems)} problem(s)" + (" - run download to fetch them again" if problems else ""))
        return 1 if problems else 0

    def run(self) -> int:
        code = self.fetch()
        if code == 130:
            return code
        dl = self.download()
        if dl == 130:
            return dl
        order = self.order()
        self.check(order)
        self.build(order)
        return max(code, dl)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        app = App(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    handler = {"import": app.import_, "import-gallery-dl": app.import_gallery_dl}.get(args.command) or getattr(app, args.command)
    try:
        return handler()
    except (ConfigError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted - progress is saved; run the same command again to resume", file=sys.stderr)
        return 130
    finally:
        app.store.close()


if __name__ == "__main__":
    raise SystemExit(main())
