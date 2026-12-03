"""Manifest, CBZ, PDF, HTML reader, manual imports and the command line."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import zipfile

import pytest

from comicarchiver import cli
from comicarchiver.download import download_images, images_in_order
from comicarchiver.export.cbz import export_cbz
from comicarchiver.export.html import clean_html, export_html
from comicarchiver.export.pdf import export_pdf
from comicarchiver.fetch import fetch_blog
from comicarchiver.importer import import_folder, import_gallery_dl
from comicarchiver.manifest import build_manifest, write_manifest
from comicarchiver.order import build_order, run_checks


@pytest.fixture()
def archived(server, session, store, series, quiet):
    for blog in series.blogs:
        fetch_blog(session, store, blog, series.base_url(blog), log=quiet)
    download_images(session, store, series, images_in_order(build_order(series, store)), log=quiet)
    return store


@pytest.fixture()
def order(archived, series):
    o = build_order(series, archived)
    run_checks(o, archived)
    return o


# ------------------------------------------------------------------ manifest
def test_manifest_records_order_sources_dates_and_attribution(order, archived, tmp_path, server):
    json_path, md_path = write_manifest(order, archived, tmp_path / "out")
    m = json.loads(json_path.read_text())
    assert m["series"]["creator"] == "Test Author" and m["series"]["attribution"] == "All pages by Test Author."
    assert [v["id"] for v in m["reading_order"]] == ["prequel", "main"]
    assert [v["role"] for v in m["reading_order"]] == ["prequel", "main"]
    main = m["reading_order"][1]
    assert [c["title"] for c in main["chapters"]] == ["Arc 1", "Arc 2", "Arc 3"] and main["pages_available"] == 64
    first = main["chapters"][0]["posts"][0]
    assert first["source_url"] == f"{server.base('beta')}/post/2001" and first["published"].startswith("2012-")
    image = first["images"][0]
    assert image["page"] == 1 and image["source_url"].startswith(server.origin) and image["status"] == "ok"
    assert hashlib.sha256((archived.library / image["file"]).read_bytes()).hexdigest() == image["sha256"]
    prequel = m["reading_order"][0]
    posts = {p["post_id"]: p for c in prequel["chapters"] for p in c["posts"]}
    assert posts[1006]["images"][0]["duplicate_of"] == "alpha/1001/1"
    assert posts[1009]["images"][0]["status"] == "missing" and "page" not in posts[1009]["images"][0]
    assert [p["post_id"] for p in m["unplaced"]["alpha"]] == [1005, 1008]
    assert m["issues"]["counts"]["error"] >= 1 and m["totals"]["volumes"] == 2
    assert {s["blog"]: s["listing_complete"] for s in m["sources"]} == {"alpha": True, "beta": True}
    text = md_path.read_text()
    assert "Test Author" in text and "### 2. The Main Story - main" in text and "**Season 1**" in text
    assert "page-missing" in text and "Unrelated" in text


# ------------------------------------------------------------------ CBZ
def test_cbz_holds_original_bytes_in_reading_order(order, archived, tmp_path):
    files = export_cbz(order, archived, tmp_path / "cbz", log=lambda *_: None)
    assert [f.name for f in files] == ["demo-v01-prequel.cbz", "demo-v02-main.cbz"]
    with zipfile.ZipFile(files[1]) as zf:
        names = zf.namelist()
        assert names[0] == "0000_credits.png" and names[-1] == "ComicInfo.xml"
        pages = [n for n in names if n[0].isdigit() and "credits" not in n]
        assert pages == sorted(pages) and len(pages) == 64
        assert all(info.compress_type == zipfile.ZIP_STORED for info in zf.infolist())
        rows = [img for e in order.volumes[1].entries for img in e.images]
        for name, row in list(zip(pages, rows))[:5]:
            assert zf.read(name) == archived.abspath(row.path).read_bytes()
        info = zf.read("ComicInfo.xml").decode()
    assert "<Series>Demo Saga</Series>" in info and "<Writer>Test Author</Writer>" in info
    assert "<PageCount>65</PageCount>" in info and 'Bookmark="Season 1: Arc 2"' in info and "<Web>http" in info


def test_exports_can_leave_out_exact_duplicates(order, archived, tmp_path):
    files = export_cbz(order, archived, tmp_path / "cbz", credits=False, drop_duplicates=True, log=lambda *_: None)
    with zipfile.ZipFile(files[0]) as zf:
        pages = [n for n in zf.namelist() if n != "ComicInfo.xml"]
    have = sum(1 for e in order.volumes[0].entries for img in e.images if img.status == "ok")
    assert len(pages) == have - 1


# ------------------------------------------------------------------ PDF
def test_pdf_has_every_page_bookmarks_and_untouched_image_data(order, archived, tmp_path):
    import pikepdf

    files = export_pdf(order, archived, tmp_path / "pdf", log=lambda *_: None)
    assert [f.name for f in files] == ["demo-v01-prequel.pdf", "demo-v02-main.pdf"]
    with pikepdf.Pdf.open(files[1]) as pdf:
        assert len(pdf.pages) == 65  # credits + 64
        with pdf.open_outline() as outline:
            titles = [item.title for item in outline.root]
            targets = [pdf.pages.index(pikepdf.Page(item.destination[0])) for item in outline.root]
        assert titles == ["Credits and sources", "Season 1: Arc 1", "Season 1: Arc 2", "Season 2: Arc 3"]
        assert targets == [0, 1, 21, 40]
        assert str(pdf.docinfo["/Author"]) == "Test Author" and "Main Story" in str(pdf.docinfo["/Title"])
        box = pdf.pages[1].mediabox
        assert (float(box[2]), float(box[3])) == (240.0, 336.0)  # 320x448 px at 96 dpi
    with pikepdf.Pdf.open(files[0]) as pdf:
        # JPEG pages are embedded as the very bytes that were downloaded.
        jpeg_row = next(img for e in order.volumes[0].entries for img in e.images if img.format == "JPEG")
        original = archived.abspath(jpeg_row.path).read_bytes()
        streams = [bytes(x.read_raw_bytes()) for page in pdf.pages for x in page.get_images().values()]
        assert original in streams
        ok = sum(1 for e in order.volumes[0].entries for img in e.images if img.status == "ok")
        assert len(pdf.pages) == ok + 1  # the transparent page was flattened, not dropped


# ------------------------------------------------------------------ HTML
def test_html_reader_is_self_contained(order, archived, tmp_path):
    out = tmp_path / "out"
    manifest_files = write_manifest(order, archived, out)
    index = export_html(order, archived, out / "html", manifest_files=manifest_files, log=lambda *_: None)
    html_dir = index.parent
    for name in ("index.html", "reader.html", "assets/reader.css", "assets/reader.js", "assets/library.js",
                 "data/series.js", "data/prequel.js", "data/main.js", "manifest.json", "READING_ORDER.md"):
        assert (html_dir / name).exists(), name
    for page in ("index.html", "reader.html"):
        text = (html_dir / page).read_text()
        assert "Demo Saga" in text and "http://" not in text and "https://" not in text  # nothing loaded from the network
    series_js = (html_dir / "data/series.js").read_text()
    meta = json.loads(series_js[series_js.index("{"): series_js.rindex("}") + 1])
    assert [v["key"] for v in meta["volumes"]] == ["prequel", "main"] and meta["volumes"][1]["pages"] == 64
    assert [c["first_page"] for c in meta["volumes"][1]["chapters"]] == [1, 21, 40]
    vol_js = (html_dir / "data/main.js").read_text()
    data = json.loads(vol_js[vol_js.index('] = ') + 4: vol_js.rindex("}") + 1])
    first = data["chapters"][0]["posts"][0]
    assert first["date"].startswith("2012-") and first["url"].endswith("/post/2001") and "Page 1" in first["html"]
    page_file = html_dir / first["images"][0]["src"]
    assert page_file.exists() and page_file.stat().st_size > 0
    row = order.volumes[1].entries[0].images[0]
    assert page_file.read_bytes() == archived.abspath(row.path).read_bytes()
    # Re-exporting is idempotent.
    export_html(order, archived, out / "html", manifest_files=manifest_files, log=lambda *_: None)
    assert page_file.exists()


def test_post_text_is_sanitised_for_the_reader():
    dirty = ('<p onclick="x()">Hi <b>there</b><script>alert(1)</script><img src="https://x/y.png">'
             '<a href="javascript:alert(1)">bad</a> <a href="https://example.invalid/p" class="k">good</a>'
             '<iframe src="https://x"></iframe><custom-tag>kept text</custom-tag></p>')
    clean = clean_html(dirty)
    assert "script" not in clean and "onclick" not in clean and "<img" not in clean and "iframe" not in clean
    assert "javascript:" not in clean and "bad" in clean
    assert '<a href="https://example.invalid/p" rel="noopener noreferrer" target="_blank">good</a>' in clean
    assert "<b>there</b>" in clean and "kept text" in clean and "custom-tag" not in clean
    assert clean_html('<figure><img src="x"></figure>') == ""


# ------------------------------------------------------------------ imports
def _saved_copy(archived, blog, post_id, dest_dir, name=None):
    row = archived.images_for(blog, post_id)[0]
    src = archived.abspath(row.path)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / (name or row.fetched_url.rsplit("/", 1)[-1])
    shutil.copy(src, target)
    return row, target


def test_hand_saved_images_fill_the_pages_they_belong_to(server, session, store, series, quiet, tmp_path):
    for blog in series.blogs:
        fetch_blog(session, store, blog, series.base_url(blog), log=quiet)
    assert store.images_for("beta", 2001)[0].status == "pending"
    saved = tmp_path / "saved"
    saved.mkdir()
    # What a browser's "Save image as..." produces: the server's file name.
    for post_id in (2001, 2002):
        row = store.images_for("beta", post_id)[0]
        img, size = next(e for path, e in server.images.items() if row.candidates[0].endswith(path))
        (saved / row.candidates[0].rsplit("/", 1)[-1]).write_bytes(img.data(size))
    legacy = store.images_for("alpha", 1001)[0]  # legacy name saved at a smaller size
    small = legacy.candidates[-1]
    img, size = next(e for path, e in server.images.items() if small.endswith(path))
    (saved / small.rsplit("/", 1)[-1]).write_bytes(img.data(size))
    (saved / "notes.txt").write_text("not an image")
    (saved / "broken.png").write_bytes(b"\x89PNG\r\n\x1a\n truncated")
    (saved / "mystery.png").write_bytes(server.image("mystery").data(1280))

    report = import_folder(store, series, saved, log=quiet)
    assert report.matched == 3 and report.unmatched == ["mystery.png"] and len(report.invalid) == 1
    row = store.images_for("beta", 2001)[0]
    assert row.status == "ok" and row.origin == "import" and store.abspath(row.path).exists()
    assert store.images_for("alpha", 1001)[0].status == "ok"
    # Nothing was fetched from the network for these pages.
    assert not server.requests_for("/media/")
    # Importing the same folder again changes nothing.
    again = import_folder(store, series, saved, log=quiet)
    assert again.matched == 0 and again.duplicates == 3
    manifest = build_manifest(build_order(series, store), store)
    first = manifest["reading_order"][1]["chapters"][0]["posts"][0]["images"][0]
    assert first["origin"] == "import" and first["source_url"].startswith(server.origin)


def test_unknown_pictures_can_be_added_to_a_volume_in_order(archived, series, quiet, tmp_path, server):
    extra = tmp_path / "extra"
    extra.mkdir()
    for n in (10, 2, 1):
        (extra / f"bonus {n}.png").write_bytes(server.image(f"bonus {n}", seed=n).data(1280))
    report = import_folder(archived, series, extra, volume_id="main", log=quiet)
    assert report.added == 3
    tail = [e.post.title for e in build_order(series, archived).volumes[1].entries[-3:]]
    assert tail == ["bonus 1", "bonus 2", "bonus 10"]  # natural order, after the dated pages
    # ...or slotted in right after a given post.
    mid = tmp_path / "mid"
    mid.mkdir()
    (mid / "insert.png").write_bytes(server.image("insert").data(1280))
    import_folder(archived, series, mid, volume_id="main", after_post=2029, log=quiet)
    ids = [e.post.post_id for e in build_order(series, archived).volumes[1].entries]
    at = ids.index(2029)
    assert ids[at + 1] < 0 and ids[at + 2] == 2031
    with pytest.raises(ValueError):
        import_folder(archived, series, mid, volume_id="main", after_post=424242, log=quiet)


def test_mapping_file_places_images_exactly(server, session, store, series, quiet, tmp_path):
    fetch_blog(session, store, "alpha", series.base_url("alpha"), log=quiet)
    folder = tmp_path / "manual"
    folder.mkdir()
    (folder / "scan-a.png").write_bytes(server.image("scan a").data(1280))
    (folder / "scan-b.png").write_bytes(server.image("scan b").data(1280))
    with (tmp_path / "map.csv").open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["file", "post", "index", "date", "blog"])
        writer.writeheader()
        writer.writerow({"file": "scan-a.png", "post": f"{server.base('alpha')}/post/1009", "index": 1, "blog": "alpha"})
        writer.writerow({"file": "scan-b.png", "post": "5555", "index": 2, "date": "2012-03-01", "blog": "alpha"})
    report = import_folder(store, series, folder, mapping=tmp_path / "map.csv", log=quiet)
    assert report.matched == 2 and report.posts_created == 1
    assert store.images_for("alpha", 1009)[0].status == "ok"  # the page whose image is gone from the server
    created = store.post("alpha", 5555)
    assert created.source == "manual" and created.timestamp == 1330560000
    assert [r.status for r in store.images_for("alpha", 5555)] == ["pending", "ok"]


def test_gallery_dl_downloads_can_be_imported(server, session, store, series, quiet, tmp_path):
    fetch_blog(session, store, "alpha", series.base_url("alpha"), log=quiet)
    folder = tmp_path / "gallery-dl" / "tumblr" / "alpha"
    folder.mkdir(parents=True)

    def write(post_id, num, label, **meta):
        name = f"tumblr_alpha_{post_id}_{num:02d}.png"
        (folder / name).write_bytes(server.image(label).data(1280))
        (folder / f"{name}.json").write_text(json.dumps(dict(
            {"category": "tumblr", "blog_name": "alpha", "id": post_id, "num": num, "type": "photo",
             "post_url": f"https://alpha.tumblr.com/post/{post_id}", "timestamp": 1_330_500_000,
             "tags": ["story"], "reblogged": False}, **meta)))

    write(1002, 2, "gdl second of set")
    write(1002, 1, "gdl first of set")
    write(7777, 1, "gdl new post", summary="A post the feed did not list")
    (folder / "tumblr_other_1_01.png.json").write_text(json.dumps({"blog_name": "other", "id": 1, "num": 1}))
    (folder / "tumblr_other_1_01.png").write_bytes(server.image("other").data(1280))
    report = import_gallery_dl(store, series, tmp_path / "gallery-dl", log=quiet)
    assert report.matched == 3 and report.posts_created == 1 and report.unmatched == ["tumblr_other_1_01.png"]
    assert [r.status for r in store.images_for("alpha", 1002)] == ["ok", "ok", "pending"]
    new = store.post("alpha", 7777)
    assert new.source == "gallery-dl" and new.tags == ["story"] and new.timestamp == 1_330_500_000
    assert 7777 in [e.post.post_id for e in build_order(series, store).volumes[0].entries]


# ------------------------------------------------------------------ CLI
def run_cli(server, series_path, tmp_path, *args, monkeypatch=None):
    lines: list[str] = []
    argv = ["--series", str(series_path), "--library", str(tmp_path / "lib"), "--output", str(tmp_path / "out"),
            "--delay", "0", *args]
    parsed = cli._parser().parse_args(argv)
    app = cli.App(parsed, out=lambda *a: lines.append(" ".join(str(x) for x in a)))
    try:
        handler = {"import": app.import_, "import-gallery-dl": app.import_gallery_dl}.get(parsed.command) or getattr(app, parsed.command)
        code = handler()
    finally:
        app.store.close()
    return code, "\n".join(lines)


@pytest.fixture()
def cli_env(server, series_path, monkeypatch):
    monkeypatch.setenv("COMICARCHIVER_BASE_URL", server.base_template)
    return server


def test_cli_full_run_then_rerun_is_a_no_op(cli_env, series_path, tmp_path):
    code, text = run_cli(cli_env, series_path, tmp_path, "--quiet", "run")
    assert code == 0, text
    out = tmp_path / "out"
    for name in ("manifest.json", "READING_ORDER.md", "cbz/demo-v02-main.cbz", "pdf/demo-v02-main.pdf", "html/index.html"):
        assert (out / name).exists(), name
    assert "alpha: 11 posts" in text and "checks:" in text and "numbering-gap" in text
    requests_before = len(cli_env.log)
    code, text = run_cli(cli_env, series_path, tmp_path, "--quiet", "run")
    assert code == 0 and "0 downloaded" in text
    # Second run: one robots.txt read and one retry of nothing - no listing, no media.
    new = [entry[1] for entry in cli_env.log[requests_before:]]
    assert not [p for p in new if "/media/" in p or "/api/" in p]


def test_cli_stop_and_resume(cli_env, series_path, tmp_path):
    code, _ = run_cli(cli_env, series_path, tmp_path, "--quiet", "fetch", "--max-pages", "1")
    assert code == 0
    code, text = run_cli(cli_env, series_path, tmp_path, "status")
    assert "beta: 50/64 posts listed (partial)" in text
    run_cli(cli_env, series_path, tmp_path, "--quiet", "fetch")
    code, _ = run_cli(cli_env, series_path, tmp_path, "--quiet", "download", "--limit", "7")
    code, text = run_cli(cli_env, series_path, tmp_path, "status")
    assert "beta: 64/64 posts listed (complete)" in text and "pending" in text
    code, text = run_cli(cli_env, series_path, tmp_path, "check", "--strict")
    assert code == 1 and "page-not-downloaded" in text
    run_cli(cli_env, series_path, tmp_path, "--quiet", "download")
    code, text = run_cli(cli_env, series_path, tmp_path, "status")
    assert "2. The Main Story: 64 posts, 64/64 pages" in text
    assert "1. The Prequel: 8 posts, 9/11 pages (1 external, 1 missing)" in text


def test_cli_probe_plan_tags_and_verify(cli_env, series_path, tmp_path):
    code, text = run_cli(cli_env, series_path, tmp_path, "plan")
    assert code == 0 and "1. The Prequel  (prequel)" in text and "tagged 'story'" in text
    assert not cli_env.log  # plan never touches the network
    code, text = run_cli(cli_env, series_path, tmp_path, "probe")
    assert code == 0 and "public JSON feed: OK" in text and "64 posts" in text and "comicarchiver/" in text
    run_cli(cli_env, series_path, tmp_path, "--quiet", "fetch")
    code, text = run_cli(cli_env, series_path, tmp_path, "tags", "--blog", "alpha")
    assert "alpha: 11 posts; 10 with images (9 original, 1 reblogs)" in text and "story" in text and "(no tags)" in text
    run_cli(cli_env, series_path, tmp_path, "--quiet", "download")
    code, text = run_cli(cli_env, series_path, tmp_path, "verify")
    assert code == 0 and "0 problem(s)" in text
    code, text = run_cli(cli_env, series_path, tmp_path, "build", "--formats", "cbz")
    assert code == 0 and (tmp_path / "out/cbz/demo-v01-prequel.cbz").exists() and not (tmp_path / "out/pdf").exists()


def test_cli_reports_a_blog_it_may_not_read(cli_env, series_path, tmp_path):
    cli_env.fail("/b/alpha/", "403", times=99)
    code, text = run_cli(cli_env, series_path, tmp_path, "probe")
    assert code == 2 and "NOT AVAILABLE to this tool" in text and "not bypassed" in text
    code, text = run_cli(cli_env, series_path, tmp_path, "--quiet", "run")
    assert code == 2 and "alpha: 0 posts" in text and "LIMITED" in text
    # The rest of the series is still archived and built.
    assert (tmp_path / "out/cbz/demo-v02-main.cbz").exists() and not (tmp_path / "out/cbz/demo-v01-prequel.cbz").exists()
    manifest = json.loads((tmp_path / "out/manifest.json").read_text())
    assert "access refused" in manifest["sources"][0]["limitation"]
    assert any(i["code"] == "blog-not-archived" for i in manifest["issues"]["items"])


def test_cli_main_reports_bad_input_cleanly(tmp_path, capsys):
    assert cli.main(["--series", str(tmp_path / "nope.toml"), "plan"]) == 2
    assert "series file not found" in capsys.readouterr().err
