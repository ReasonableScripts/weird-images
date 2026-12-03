"""Listing, downloading, ordering and checking - including stop-and-resume."""

from __future__ import annotations

import pytest

from comicarchiver.config import load_series
from comicarchiver.download import download_images, images_in_order, verify_library
from comicarchiver.fetch import fetch_blog
from comicarchiver.net import PoliteSession
from comicarchiver.order import FRONT_MATTER, build_order, run_checks


def fetch_all(session, store, series, quiet, **kwargs):
    return {b: fetch_blog(session, store, b, series.base_url(b), log=quiet, **kwargs) for b in series.blogs}


def download_all(session, store, series, quiet, **kwargs):
    order = build_order(series, store)
    return download_images(session, store, series, images_in_order(order), log=quiet, **kwargs)


# ------------------------------------------------------------------ listing
def test_listing_reads_every_post_in_pages_of_fifty(server, session, store, series, quiet):
    reports = fetch_all(session, store, series, quiet)
    assert reports["beta"].complete and reports["beta"].new_posts == 64 and reports["beta"].pages == 2
    assert store.count_posts("alpha") == 11 and store.blog("beta")["total_posts"] == 64
    assert len(server.requests_for("/b/beta/api/read/json")) == 2
    # Running again costs nothing.
    before = len(server.log)
    assert fetch_blog(session, store, "beta", series.base_url("beta"), log=quiet).complete
    assert len(server.log) == before


def test_listing_resumes_where_it_stopped(server, session, store, series, quiet):
    first = fetch_blog(session, store, "beta", series.base_url("beta"), max_pages=1, log=quiet)
    assert not first.complete and store.count_posts("beta") == 50
    assert not store.blog("beta")["complete"]
    second = fetch_blog(session, store, "beta", series.base_url("beta"), log=quiet)
    assert second.resumed and second.complete and store.count_posts("beta") == 64
    starts = [e[1].split("start=")[1] for e in server.requests_for("/b/beta/api/read/json")]
    assert starts == ["0", "45"]  # page two again from a small overlap, not from the top


def test_listing_survives_a_crash_mid_way(server, store, series, quiet, fake_time):
    server.fail("start=50", "500", times=99)
    flaky = PoliteSession(delay=0, sleep=fake_time.sleep, clock=fake_time.clock, max_retries=1)
    report = fetch_blog(flaky, store, "beta", series.base_url("beta"), log=quiet)
    assert not report.complete and "run again to resume" in report.limitation
    assert store.count_posts("beta") == 50  # the first page was kept
    server.faults.clear()
    assert fetch_blog(flaky, store, "beta", series.base_url("beta"), log=quiet).complete
    assert store.count_posts("beta") == 64


def test_update_only_reads_the_front_of_the_blog(server, session, store, series, quiet):
    fetch_all(session, store, series, quiet)
    server.add_photo("beta", 2066, 1_340_000_000, ["main"], [server.image("B page 66")], "<p>Page 66</p>")
    before = len(server.requests_for("/b/beta/api/read/json"))
    report = fetch_blog(session, store, "beta", series.base_url("beta"), update=True, log=quiet)
    assert report.new_posts == 1 and store.count_posts("beta") == 65
    assert len(server.requests_for("/b/beta/api/read/json")) - before == 2  # new page, then a page of known posts


def test_html_crawl_is_used_when_the_feed_is_not_served(server, session, store, series, quiet):
    server.feed_enabled = False
    report = fetch_blog(session, store, "alpha", series.base_url("alpha"), log=quiet)
    assert report.adapter == "html" and report.complete and store.count_posts("alpha") == 11
    assert store.blog("alpha")["adapter"] == "html"
    assert len(store.images_for("alpha", 1002)) == 3


def test_a_refused_blog_is_recorded_not_bypassed(server, session, store, series, quiet):
    server.fail("/b/alpha/", "403", times=99)
    report = fetch_blog(session, store, "alpha", series.base_url("alpha"), log=quiet)
    assert "access refused" in report.limitation and store.count_posts("alpha") == 0
    assert len(server.requests_for("/b/alpha/")) == 1  # asked once, took no for an answer
    order = build_order(series, store)
    codes = {i.code for i in run_checks(order, store)}
    assert "blog-not-archived" in codes


# ------------------------------------------------------------------ downloads
def test_download_states_and_original_quality(server, session, store, series, quiet):
    fetch_all(session, store, series, quiet)
    report = download_all(session, store, series, quiet)
    assert report.missing == 1 and report.external == 1 and report.failed == 0
    img = store.images_for("alpha", 1003)[0]
    # The largest rendition on offer (1280px) is taken, not the 640px one embedded
    # in the post; the post declares a 1600px original, so the shortfall is flagged.
    assert img.status == "ok" and (img.width, img.height) == (1280, 720) and "/s1280x" in img.fetched_url
    assert (img.decl_width, img.decl_height) == (1600, 900)
    flagged = [i for i in run_checks(build_order(series, store), store) if i.code == "below-original-size"]
    assert [i.post_id for i in flagged] == [1003]
    # Bytes on disk are exactly what the server holds.
    served = next(e for path, e in server.images.items() if path in img.fetched_url)
    assert store.abspath(img.path).read_bytes() == served[0].data(served[1])
    assert store.images_for("alpha", 1009)[0].status == "missing"
    assert store.images_for("alpha", 1010)[0].status == "external"
    assert store.images_for("alpha", 1005)[0].status == "pending"  # fan-art reblog: outside the reading order
    assert not server.requests_for("example.invalid")


def test_download_resumes_and_skips_what_it_has(server, session, store, series, quiet):
    fetch_all(session, store, series, quiet)
    first = download_all(session, store, series, quiet, limit=10)
    assert first.done + first.missing + first.external == 10
    media_requests = len(server.requests_for("/media/"))
    second = download_all(session, store, series, quiet)
    assert second.skipped >= first.done and second.done > 0
    third = download_all(session, store, series, quiet)
    assert third.done == 0 and len(server.requests_for("/media/")) == media_requests + second.done


def test_failed_images_are_retried_next_run_and_fall_back_a_size(server, store, series, quiet, fake_time):
    one_try = PoliteSession(delay=0, sleep=fake_time.sleep, clock=fake_time.clock, max_retries=0)
    fetch_all(one_try, store, series, quiet)
    best = store.images_for("beta", 2001)[0].candidates[0]
    server.fail(best.split("/media/")[1], "500", times=1)
    report = download_all(one_try, store, series, quiet)
    assert report.failed == 1 and store.images_for("beta", 2001)[0].status == "failed"
    again = download_all(one_try, store, series, quiet)
    assert again.done == 1 and store.images_for("beta", 2001)[0].status == "ok"
    # When the largest rendition is gone for good, the next one down is used and flagged.
    row = store.images_for("beta", 2002)[0]
    store.update_image("beta", 2002, 0, status="pending")
    store.abspath(row.path).unlink()
    server.fail(row.candidates[0].split("/media/")[1], "404", times=99)
    download_all(one_try, store, series, quiet)
    row = store.images_for("beta", 2002)[0]
    assert row.status == "ok" and row.fetched_url == row.candidates[1]


def test_verify_requeues_damaged_files(server, session, store, series, quiet):
    fetch_all(session, store, series, quiet)
    download_all(session, store, series, quiet)
    a, b = store.images_for("beta", 2003)[0], store.images_for("beta", 2004)[0]
    data = store.abspath(a.path).read_bytes()
    store.abspath(a.path).write_bytes(data[: len(data) // 2])  # truncated on disk
    store.abspath(b.path).unlink()
    checked, problems = verify_library(store, log=quiet)
    assert checked > 60 and len(problems) == 2
    assert store.images_for("beta", 2003)[0].status == "pending"
    assert download_all(session, store, series, quiet).done == 2
    assert store.abspath(store.images_for("beta", 2003)[0].path).read_bytes() == data


# ------------------------------------------------------------------ ordering
@pytest.fixture()
def archived(server, session, store, series, quiet):
    fetch_all(session, store, series, quiet)
    download_all(session, store, series, quiet)
    return store


def test_reading_order_follows_the_series_file(archived, series):
    order = build_order(series, archived)
    prequel, main = order.volumes
    # Tag match is case-insensitive; the text-only post, the untagged post and
    # the fan-art reblog are left out.
    assert [e.post.post_id for e in prequel.entries] == [1001, 1002, 1003, 1006, 1007, 1009, 1010, 1011]
    assert [c.title for c in main.chapters] == ["Arc 1", "Arc 2", "Arc 3"]
    assert [len(c.entries) for c in main.chapters] == [20, 19, 25]
    assert main.chapters[1].entries[0].post.post_id == 2021
    assert [e.post.post_id for e in order.unplaced["alpha"]] == [1005, 1008]


def test_explicit_order_moves_and_overrides(archived, series_path, server):
    text = series_path.read_text().replace(
        'blog = "alpha"\ntags_any = ["story"]\nreblogs = "include"',
        'blog = "alpha"\ntags_any = ["story"]\nreblogs = "include"\ninclude_posts = [1008]\nexclude_posts = [1006]\n'
        '[[volume.move]]\npost = 1011\nafter = 1001\n[[volume.move]]\npost = 1003\nbefore = 1002',
    )
    text += '\n[[volume]]\nid = "extras"\ntitle = "Extras"\nrole = "extra"\nblog = "beta"\norder = "explicit"\nposts = [2065, 2001, 9999]\n'
    series_path.write_text(text)
    series = load_series(series_path, base_template=server.base_template)
    order = build_order(series, archived)
    assert [e.post.post_id for e in order.volumes[0].entries] == [1001, 1011, 1003, 1002, 1007, 1008, 1009, 1010]
    assert [e.post.post_id for e in order.volumes[2].entries] == [2065, 2001]
    codes = [i.code for i in order.issues]
    assert "listed-post-missing" in codes and codes.count("post-in-two-volumes") == 2


def test_chapter_whose_opening_post_is_absent_is_anchored_and_reported(archived, series_path, server):
    series_path.write_text(series_path.read_text().replace("start_post = 2021", "start_post = 2030").replace(
        'title = "Arc 1"\n  start_post = 2001', 'title = "Arc 1"\n  start_post = 2005'))
    series = load_series(series_path, base_template=server.base_template)
    order = build_order(series, archived)
    main = order.volumes[1]
    assert [c.title for c in main.chapters] == [FRONT_MATTER, "Arc 1", "Arc 2", "Arc 3"]
    assert [len(c.entries) for c in main.chapters] == [4, 25, 10, 25]
    assert main.chapters[2].entries[0].post.post_id == 2031  # first post after the missing 2030
    assert any(i.code == "chapter-start-missing" and i.post_id == 2030 for i in order.issues)


def test_checks_find_missing_duplicate_and_misordered_pages(archived, series):
    order = build_order(series, archived)
    issues = run_checks(order, archived)
    by_code: dict[str, list] = {}
    for i in issues:
        by_code.setdefault(i.code, []).append(i)
    assert [i.post_id for i in by_code["page-missing"]] == [1009]
    assert [i.post_id for i in by_code["page-external"]] == [1010]
    assert [i.post_id for i in by_code["duplicate-image"]] == [1006] and "alpha post 1001" in by_code["duplicate-image"][0].message
    assert [i.post_id for i in by_code["near-duplicate-image"]] == [1007]
    gap = by_code["numbering-gap"]
    assert len(gap) == 1 and gap[0].post_id == 2031 and "page 30" in gap[0].message
    # Page 29 links nothing; page 31's predecessor is absent - but every 'Next page'
    # link that exists agrees with the order, so no link warnings.
    assert "link-order-mismatch" not in by_code and "linked-page-not-in-order" not in by_code
    assert "1 original image post(s) on 'alpha'" in by_code["unplaced-posts"][0].message
    assert {i.level for i in by_code["page-missing"]} == {"error"}


def test_checks_notice_order_that_contradicts_the_creators_links(archived, series_path, server):
    series_path.write_text(series_path.read_text().replace(
        'blog = "beta"\ntags_any = ["main"]', 'blog = "beta"\ntags_any = ["main"]\nexclude_posts = [2011]\n[[volume.move]]\npost = 2005\nafter = 2007'))
    series = load_series(series_path, base_template=server.base_template)
    order = build_order(series, archived)
    codes = [i.code for i in run_checks(order, archived)]
    assert "link-order-mismatch" in codes  # 2004 says next is 2005, but 2006 follows
    assert "linked-page-not-in-order" in codes  # 2010 says next is 2011, which was excluded
    assert "numbering-out-of-order" in codes


def test_checks_report_pages_not_yet_downloaded(server, session, store, series, quiet):
    fetch_blog(session, store, "beta", series.base_url("beta"), max_pages=1, log=quiet)
    order = build_order(series, store)
    issues = run_checks(order, store)
    codes = {i.code for i in issues}
    assert {"page-not-downloaded", "listing-incomplete", "blog-not-archived"} <= codes


def test_a_blog_that_does_not_exist_is_reported(server, session, store, series_path, quiet):
    series_path.write_text(series_path.read_text() + '\n[[volume]]\nid = "ghost"\ntitle = "Ghost"\nblog = "ghost"\noptional = true\n')
    series = load_series(series_path, base_template=server.base_template)
    report = fetch_blog(session, store, "ghost", series.base_url("ghost"), log=quiet)
    assert report.limitation.startswith("not found") and not report.complete
    assert "not found" in store.blog("ghost")["note"]


def test_undated_posts_are_slotted_by_id_and_moves_are_noted(archived, series_path, server):
    archived.db.execute("UPDATE posts SET timestamp = NULL WHERE blog = 'beta' AND post_id IN (2001, 2033, 2065)")
    archived.db.commit()
    series_path.write_text(series_path.read_text().replace(
        'blog = "beta"\ntags_any = ["main"]', 'blog = "beta"\ntags_any = ["main"]\n[[volume.move]]\npost = 2050\nbefore = 2045'))
    series = load_series(series_path, base_template=server.base_template)
    order = build_order(series, archived)
    ids = [e.post.post_id for e in order.volumes[1].entries]
    expected = [2000 + n for n in range(1, 66) if n != 30]
    expected.remove(2050)
    expected.insert(expected.index(2045), 2050)
    assert ids == expected
    assert any(i.code == "placed-out-of-date-order" for i in run_checks(order, archived))
