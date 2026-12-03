# comicarchiver

A personal, offline archive of a Tumblr-hosted webcomic - in the order it is
meant to be read, not the order it happens to appear on the blog.

It ships with the reading order for Jitterbug Jive's **Discord Whooves**
storyline (prequel, main story in 4 seasons / 26 arcs, side blogs), taken from
the creator's own table of contents and reading instructions. Any other
Tumblr comic can be described with a small TOML file.

```
fetch ──▶ download ──▶ check ──▶ build
post lists   original     missing pages,   manifest.json, READING_ORDER.md,
(resumable)  images       duplicates,      one CBZ + one PDF per volume,
             (resumable)  ordering         offline HTML reader
```

Everything stays in two local folders (`library/`, `output/`), both excluded
from git. Every page keeps its creator credit, source URL and publication date.

## Quick start (on your own computer)

Python 3.11 or newer.

```bash
cd webcomic-archiver
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e .

comicarchiver plan      # the reading order that will be used (no network)
comicarchiver probe     # robots.txt + availability of each blog (a few requests)
comicarchiver run       # fetch, download, check, build - stop any time, re-run to resume
```

Then open `output/html/index.html`, or load `output/cbz/*.cbz` / `output/pdf/*.pdf`
in your reader of choice.

Not sure yet? `python tests/demo.py` runs the complete workflow against a local
stand-in server with generated placeholder pages and builds a demo library in
`./demo` - nothing is requested from any real site.

### After the first fetch: confirm the selection

The series file was written from the creator's navigation pages, not from the
post lists, so a few filters are marked `UNVERIFIED` (see
[docs/INVESTIGATION.md](docs/INVESTIGATION.md)). Two commands show whether they fit:

```bash
comicarchiver tags      # tag statistics per blog: what the story posts are actually tagged
comicarchiver check     # missing pages, duplicates, chapters that could not be anchored,
                        # and original image posts that no volume selected
```

Adjust `series/jitterbug_jive.toml` (it is meant to be edited), re-run
`comicarchiver check`, and only then spend time on `download`.

## Commands

| Command | What it does |
|---|---|
| `plan` | Print the reading order the series file defines. No network. |
| `probe` | For each blog: robots.txt verdict, crawl delay, whether the public feed answers, post count. |
| `fetch` | Read each blog's post list into the library. `--update` looks for new posts, `--max-pages N` works in instalments, `--adapter html` reads theme pages instead of the feed, `--engine browser [--headed]` reads them through Playwright. |
| `download` | Download the images of the reading order, in reading order. `--volume ID`, `--limit N`, `--retry failed,missing`, `--all-posts`, `--allow-host HOST`. |
| `import FOLDER` | Add images you saved by hand (see below). |
| `import-gallery-dl FOLDER` | Add a folder downloaded with `gallery-dl --write-metadata`. |
| `check` | Report problems. `--strict` exits 1 on errors, `--all` lists everything. |
| `build` | Write the manifest and the reading formats. `--formats cbz,pdf,html`, `--drop-duplicates`, `--no-credits`, `--html-media link\|copy\|reference`. |
| `status` | Progress per blog and per volume. |
| `tags` | Tag statistics, to tune which posts a volume selects. |
| `verify` | Re-read every downloaded file; damaged or missing ones are queued again. |
| `run` | `fetch` + `download` + `check` + `build`. |

Global options: `--series FILE`, `--library DIR`, `--output DIR`, `--delay SECONDS`,
`--contact TEXT` (added to the User-Agent), `--quiet`.

## Stopping and resuming

* **Post lists**: the position is saved after every page of 50 posts. A resumed
  run steps back five posts and continues; a finished list is never re-read
  unless you pass `--update` (which reads only until it meets known posts).
* **Images**: each image has a state in `library/archive.sqlite3`
  (`pending`, `ok`, `failed`, `missing`, `blocked`, `external`). Finished files
  are skipped. An interrupted transfer leaves a `.part` file and continues with
  an HTTP Range request. `failed` images are retried on the next run; `missing`
  (404) and `blocked` (refused) are not, unless you ask with `--retry`.
* **Exports** are rebuilt from the library and can be regenerated at any time.

## Quality and integrity

* Files are saved exactly as served - no resizing, no re-encoding. The largest
  rendition the post offers is used; if it is smaller than the original size the
  post declares, `check` says so (`below-original-size`).
* Every file is fully decoded after download (catching truncation), then
  recorded with its SHA-256, size, format and dimensions.
* **CBZ** stores the original files uncompressed, plus `ComicInfo.xml`
  (series, volume, creator, source, chapter bookmarks).
* **PDF** embeds JPEG/PNG data without re-encoding and has a bookmark per
  chapter. Only what a PDF cannot hold is converted, losslessly: transparency is
  flattened onto white, and an animation contributes its first frame.
* **HTML reader**: continuous-scroll or page-by-page, chapter menu grouped by
  season, keyboard navigation (`?` lists the keys), remembers where you stopped,
  light/dark, shows each post's date, tags, text and a link to the original.
  Works from `file://`; loads nothing from the network.
* A generated credits page (creator, source blog, dates, usage note) opens every
  CBZ and PDF. `--no-credits` leaves it out.

## What `check` looks for

| Code | Meaning |
|---|---|
| `page-not-downloaded`, `page-failed`, `page-missing`, `page-blocked`, `page-external` | A page of the reading order is not in the library, and why. |
| `file-missing`, `file-changed` | A downloaded file disappeared or changed on disk (run `verify`). |
| `duplicate-image`, `near-duplicate-image` | Byte-identical repeats, and look-alike re-uploads (perceptual hash). |
| `chapter-start-missing`, `chapter-empty`, `chapters-out-of-order` | A chapter's opening post is not among the selected posts, so the boundary was approximated. |
| `numbering-gap`, `numbering-out-of-order` | "Page 12 / Part 3"-style numbers in titles, captions or tags skip or go backwards. |
| `link-order-mismatch`, `linked-page-not-in-order` | The creator's own next/previous links disagree with the order. |
| `unplaced-posts` | Original image posts on a blog that no volume selected - candidates for `include_posts`. |
| `listing-incomplete`, `listing-short`, `blog-not-archived` | A blog's post list is partial, shorter than the site reports, or unavailable. |
| `below-original-size` | The site served a smaller image than the post declares. |

## When something cannot be downloaded

The tool reports the limitation (in the console, `manifest.json` and
`READING_ORDER.md`) and carries on with the rest. It does **not** log in, pass
consent or age gates, disguise its identity or guess at image URLs.

Save the pages yourself in a browser and import them:

```bash
comicarchiver import ~/Downloads/saved-pages
```

* Files keep their Tumblr names when saved, so each one is matched to the page
  it belongs to automatically (any size variant of the same image matches).
* Pictures that match nothing are listed; add them to a volume with
  `--volume discord-whooves` (appended in natural file-name order) and
  optionally `--after-post 14549156267`.
* For exact placement use `--map pages.csv` with columns
  `file, post, index, date, source_url, title, blog` (`post` may be a post URL).

Imported pages are marked `origin: import` in the manifest.

### Using gallery-dl instead

```bash
pip install gallery-dl
gallery-dl --write-metadata -d gdl https://askdiscordwhooves.tumblr.com/
comicarchiver import-gallery-dl gdl
```

gallery-dl uses Tumblr's authenticated API and will ask for your own API key
for sustained use; follow its documentation.

## Describing another series

```toml
[series]
id = "my-comic"
title = "My Comic"
creator = "Its Author"

[[volume]]
id = "book-1"
title = "Book One"
role = "main"                # main | prequel | sequel | side-story | extra
blog = "someblog"            # https://someblog.tumblr.com
tags_any = ["comic"]         # posts carrying any of these tags (case-insensitive)
exclude_tags = ["fanart"]
reblogs = "exclude"          # or "include"
# after = 2014-01-01 / before = 2016-01-01 / from_post / to_post
# include_posts = [...] / exclude_posts = [...]      explicit overrides
# order = "explicit" with posts = [...]              a hand-written order

  [[volume.chapter]]         # chapters start at a post
  group = "Part I"
  title = "Chapter 1"
  start_post = 123456789

  [[volume.move]]            # re-seat a page that was posted out of sequence
  post = 123456999
  after = 123456789
```

Volumes are read in the order they appear in the file.

## Being a considerate client

* Identifies itself as `comicarchiver/<version> (personal offline reading archive; non-commercial)`.
* Reads `robots.txt` for every host and never requests a disallowed URL.
* One request at a time, at least `--delay` seconds apart (default 1.0) and never
  faster than the site's `Crawl-delay`.
* Backs off on 429/5xx, honouring `Retry-After`.
* A complete listing costs one request per 50 posts; each image is requested once.

The archive is for your own reading. The comic belongs to its creator: do not
redistribute or re-upload the library or the exports, and do not commit them
(`.gitignore` already excludes `library/`, `output/` and `demo/`).

## Development

```bash
pip install -e ".[test]"
pytest
```

The tests start `tests/mock_tumblr.py`, a local stand-in for Tumblr that serves
robots.txt, the JSON feed, theme pages and media with HTTP Range, and can be
told to fail, rate-limit, cut transfers short or answer with a viewer page.

```
comicarchiver/
  config.py     series files            net.py       polite HTTP client
  tumblr.py     feed + HTML parsers     store.py     SQLite state
  fetch.py      resumable listing       download.py  resumable image download
  importer.py   manual / gallery-dl     order.py     reading order + checks
  manifest.py   manifest + order doc    export/      cbz, pdf, html reader
series/jitterbug_jive.toml              docs/INVESTIGATION.md
```
