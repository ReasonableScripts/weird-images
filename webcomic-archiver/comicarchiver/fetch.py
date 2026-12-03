"""Walking a blog's post listing into the local store - resumably.

The listing is walked newest-to-oldest. After every page the position is
written to the database, so stopping (Ctrl-C, crash, lost connection) costs at
most one page of work. Later runs with ``update=True`` only read the front of
the blog until they meet posts that are already known.
"""

from __future__ import annotations

from dataclasses import dataclass

from .net import AccessWall, Blocked, NetError, NotFound, PoliteSession
from .store import Store
from .tumblr import API_PAGE_SIZE, HtmlCrawler, V1Api, post_id_from_url

OVERLAP = 5  # posts re-read when resuming, in case the listing shifted


@dataclass
class FetchReport:
    blog: str
    adapter: str = ""
    new_posts: int = 0
    seen_posts: int = 0
    pages: int = 0
    complete: bool = False
    resumed: bool = False
    limitation: str = ""  # human-readable reason when the blog could not be read


def fetch_blog(
    session: PoliteSession,
    store: Store,
    blog: str,
    base_url: str,
    *,
    adapter: str = "auto",
    update: bool = False,
    restart: bool = False,
    max_pages: int | None = None,
    render=None,
    log=print,
    on_page=None,
) -> FetchReport:
    """Bring the store's copy of ``blog``'s post list up to date.

    adapter: "api" (JSON feed), "html" (page crawl) or "auto" (feed first,
    falling back to the crawl when the feed is not served).
    """
    state = store.blog(blog) or {}
    if restart:
        state = {}
        store.save_blog(blog, base_url=base_url, cursor={}, complete=0, adapter="")
    chosen = adapter if adapter != "auto" else (state.get("adapter") or "api")
    report = FetchReport(blog=blog, adapter=chosen)
    try:
        if chosen == "api":
            try:
                return _fetch_api(session, store, blog, base_url, state, update, max_pages, log, on_page, report)
            except Blocked:
                raise
            except (NotFound, NetError) as exc:
                if adapter != "auto" or store.count_posts(blog):
                    raise
                log(f"[{blog}] JSON feed unavailable ({exc}); falling back to the HTML crawl")
                report.adapter = "html"
                state = {}
        return _fetch_html(session, store, blog, base_url, state, update, max_pages, render, log, on_page, report)
    except Blocked as exc:
        kind = "login/consent wall" if isinstance(exc, AccessWall) else "access refused"
        report.limitation = f"{kind}: {exc}"
        store.save_blog(blog, base_url=base_url, note=report.limitation)
        log(f"[{blog}] NOT FETCHED - {report.limitation}")
        return report
    except NotFound as exc:
        report.limitation = f"not found: no public blog answers at {base_url} ({exc.status}). It may have been renamed, deleted or made private."
        store.save_blog(blog, base_url=base_url, note=report.limitation)
        log(f"[{blog}] NOT FETCHED - {report.limitation}")
        return report
    except NetError as exc:
        report.limitation = f"network error (progress saved; run again to resume): {exc}"
        log(f"[{blog}] stopped - {report.limitation}")
        return report


def _fetch_api(session, store, blog, base_url, state, update, max_pages, log, on_page, report) -> FetchReport:
    api = V1Api(session, blog, base_url)
    cursor = dict(state.get("cursor") or {})
    was_complete = bool(state.get("complete"))
    if was_complete and not update:
        report.complete = True
        log(f"[{blog}] post list already complete ({store.count_posts(blog)} posts); use --update to look for new posts")
        return report

    start = 0
    catching_up = was_complete and update
    if not catching_up and cursor.get("next_start"):
        report.resumed = True
        # Step back a little: posts published since the last run push the rest
        # towards the back, so re-reading a few known ones can never leave a gap.
        start = max(0, int(cursor["next_start"]) - OVERLAP)
    while True:
        data, posts = api.page(start, API_PAGE_SIZE)
        total = int(data.get("posts-total") or 0)
        if report.resumed and report.pages == 0 and cursor.get("total") is not None:
            removed = int(cursor["total"]) - total
            if removed > OVERLAP:
                # Posts were deleted meanwhile and the rest moved forward.
                start = max(0, start - removed)
                data, posts = api.page(start, API_PAGE_SIZE)
            log(f"[{blog}] resuming post list at offset {start} of {total}")
        info = data.get("tumblelog") or {}
        new_here = 0
        for post in posts:
            if store.upsert_post(post, commit=False):
                new_here += 1
        report.new_posts += new_here
        report.seen_posts += len(posts)
        report.pages += 1
        start += len(posts)
        done = not posts or start >= total or (catching_up and new_here == 0)
        cursor = {"next_start": 0 if done else start, "total": total}
        store.save_blog(
            blog, title=info.get("title", ""), description=info.get("description", ""), base_url=base_url,
            total_posts=total, adapter="api", cursor=cursor, complete=1 if (done or was_complete) else 0, note="",
        )
        log(f"[{blog}] listing {min(start, total)}/{total} posts read (+{new_here} new)")
        if on_page:
            on_page(report)
        if done:
            report.complete = True
            return report
        if max_pages is not None and report.pages >= max_pages:
            log(f"[{blog}] stopping after {report.pages} page(s) as requested; run again to continue")
            return report


def _fetch_html(session, store, blog, base_url, state, update, max_pages, render, log, on_page, report) -> FetchReport:
    crawler = HtmlCrawler(session, blog, base_url, render=render)
    cursor = dict(state.get("cursor") or {}) if state.get("adapter") == "html" else {}
    was_complete = bool(state.get("complete")) and state.get("adapter") == "html"
    if was_complete and not update:
        report.complete = True
        log(f"[{blog}] post list already complete ({store.count_posts(blog)} posts); use --update to look for new posts")
        return report
    catching_up = was_complete and update
    page = 1 if catching_up else int(cursor.get("next_page") or 1)
    report.resumed = page > 1
    known = store.post_ids(blog)
    while True:
        urls = crawler.listing(page)
        new_here = 0
        for url in urls:
            pid = post_id_from_url(url)
            if pid in known:
                continue
            post = crawler.post(url)
            store.upsert_post(post)
            known.add(post.post_id)
            new_here += 1
        report.new_posts += new_here
        report.seen_posts += len(urls)
        report.pages += 1
        done = not urls or (catching_up and new_here == 0)
        store.save_blog(
            blog, base_url=base_url, adapter="html", total_posts=len(known),
            cursor={"next_page": 1 if done else page + 1}, complete=1 if (done or was_complete) else 0, note="",
        )
        log(f"[{blog}] page {page}: {len(urls)} posts listed (+{new_here} new)")
        if on_page:
            on_page(report)
        if done:
            report.complete = True
            return report
        page += 1
        if max_pages is not None and report.pages >= max_pages:
            log(f"[{blog}] stopping after {report.pages} page(s) as requested; run again to continue")
            return report


def browser_renderer(headed: bool = False, executable_path: str | None = None, user_agent: str | None = None):
    """Optional: read pages through a real browser (Playwright).

    Useful for themes that build the page with JavaScript, and - with
    ``headed=True`` - lets *you* answer a cookie/consent prompt yourself in the
    window that opens. It does not log in and does not dismiss anything for you.
    Returns ``(render, close)``.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError("the browser engine needs Playwright: pip install playwright && playwright install chromium") from exc
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=not headed, executable_path=executable_path)
    context = browser.new_context(user_agent=user_agent) if user_agent else browser.new_context()
    page = context.new_page()

    def render(url: str) -> str:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:  # noqa: BLE001 - slow trackers must not fail the read
            pass
        return page.content()

    def close() -> None:
        context.close()
        browser.close()
        pw.stop()

    return render, close
