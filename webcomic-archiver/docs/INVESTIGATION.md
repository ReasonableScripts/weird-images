# Investigation notes

What was looked at, what it showed, and what was deliberately not done.
Date of the investigation: 2026-12-03.

## 1. The series and its reading order

Source: the creator's own pages, each read once as an ordinary page view.

| Page | What it establishes |
|---|---|
| `jitterbugjive.tumblr.com/projects` ("Blog List") | The creator's full list of project blogs, with which are collaborations and which are discontinued. |
| `askdiscordwhooves.tumblr.com/` | A pinned note with the reading instructions: start from the "First Page" link; **read Lovestruck Derpy first**; read **The Time Master after Discord Whooves**; the remaining side blogs come **after everything else**. The story ended on 20 December 2023. |
| `askdiscordwhooves.tumblr.com/tableofcontents` | The story is divided into 4 seasons and 26 arcs; each arc links to the post that opens it. |
| `askdiscordwhooves.tumblr.com/otherblogs` | "Connected blogs": Lovestruck Derpy (prequel), The Time Master (side blog), Torchwood V:ESO. |
| `lovestruck-derpy.tumblr.com/` | Its "First Page" link redirects to the chronological listing of the tag `derpy hooves`. |
| `whoovesnassistant.tumblr.com/FAQ` | Doctor Whooves and Assistant is an audio series whose FAQ says it is unrelated to Discord Whooves. |

Resulting order (encoded in `series/jitterbug_jive.toml`):

1. **Lovestruck Derpy** - prequel - `lovestruck-derpy.tumblr.com`
2. **Discord Whooves** - main story, Seasons 1-4 / Arcs 1-26 - `askdiscordwhooves.tumblr.com`
3. **The Time Master** - side story (collaboration) - `askthetimemaster.tumblr.com`
4. **Tantamount Time Turner** - side story - `tantamount-time-turner.tumblr.com`
5. **Torchwood V:ESO** - side story (discontinued) - `torchwoodv.tumblr.com`
6. **Valtavia** - side story - `valtavia.tumblr.com`

Not part of this storyline's reading order: Doctor Whooves and Assistant (audio,
stated unrelated), My Magic Grandpa (separate webseries on its own site), and
the other blogs on the creator's list (Once Upon a Calamity, Bedeviled Dotty,
WTF? I'm a Magical Girl's Familiar?!, The Character Lounge, Life With Jitters,
Maddening Chaos, Ponies of Fort Neighers, Docs in a Box, CrappleJack, Jitter Pony).

### Why "reading order" is not "sort by date"

* The prequel was published alongside the main story but is read before it.
* Within a blog the creator's path is the *chronological listing of one tag*
  ("First Page" link), not every post: these blogs also carry announcements,
  fan-art reblogs and moderator posts.
* Chapters are defined by the creator's table of contents (the post that opens
  each arc), not by calendar boundaries.

### What is not verified

These points could not be confirmed without reading the blogs' post lists, and
are marked `UNVERIFIED` in the series file:

* **How completely the tags cover the story.** Tags on the main blog are not
  uniform. After fetching, `comicarchiver check` reports original image posts
  that no volume selected, and `comicarchiver tags` shows the tag statistics.
* **Where each story ends on blogs that kept posting.** Lovestruck Derpy still
  posts announcements that may share the story tag; a `before = <date>` cut-off
  may be wanted.
* **Selection rules for the four side blogs** (default: every original image
  post, oldest first), and the address of `tantamount-time-turner`, which is
  taken from the creator's @mention.
* **Order among the last three side blogs** - the creator gives none; they are
  kept in the order the creator lists them.

No statement by the creator about saving or archiving was found on the pages
read (neither permission nor prohibition).

## 2. How Tumblr presents a blog (what the tool reads)

| Surface | Use |
|---|---|
| `https://<blog>.tumblr.com/robots.txt` | Rules for automated clients. General clients: everything except `/random`, `/day`, `/privacy/consent` and two ad paths, with `Crawl-delay: 1`. A list of named crawlers is disallowed entirely (see section 4). |
| `https://<blog>.tumblr.com/api/read/json?num=50&start=N` | The keyless public JSON feed: 50 posts per request, newest first, with id, permalink, timestamp, tags, reblog origin, and every available size of every photo. **Primary source.** Not requested during this investigation; the parser follows the feed's documented field names. |
| `/page/N` | Theme-rendered listing. Includes a JSON-LD `ItemList` of post permalinks (confirmed on a front page). **Fallback** listing. |
| `/post/<id>/<slug>` | Permalink page; images carry `srcset`. **Fallback** per-post source. |
| `/tagged/<tag>/chrono` | Oldest-first tag listing - the creator's "First Page" links. Reproduced locally by filtering the feed, so it is not crawled. |
| `/archive`, `/sitemap.xml`, `/rss` | Exist; not needed. |

Image addresses, as seen in a front page's HTML:

* Current form: `https://64.media.tumblr.com/<id>/<key>-<nn>/s<W>x<H>/<signature>.png`,
  offered through `srcset` in sizes from `s75x75_c1` up to `s2048x3072`. Each
  size has its own signature, so a larger size **cannot** be derived by editing
  the URL; the tool picks the largest one the post itself lists.
* Legacy form: `.../tumblr_<id>_<size>.<ext>` (500, 540, 1280...). Here `_1280`
  is always the largest public rendition, so it is tried first.
* `.pnj` / `.gifv` suffixes mean "PNG or JPEG / GIF or video, as negotiated";
  the tool asks for the image and names the file after what it actually receives.
* The media host answers an image URL with an HTML viewer page when the request
  prefers `text/html`; the tool's `Accept` header asks for image types only and
  it refuses an HTML answer rather than scraping it.
* `64.media.tumblr.com/robots.txt` is 404 (no rules); `static.tumblr.com/robots.txt`
  is 403 from file storage, which RFC 9309 also treats as "no rules".

Limits of what can be preserved: the largest *publicly served* rendition is the
ceiling. When a post declares an original larger than what was served, `check`
reports `below-original-size`.

## 3. Existing tools considered

| Tool | Verdict |
|---|---|
| **gallery-dl** | Mature Tumblr support, but through the authenticated v2 API (needs an API key for sustained use) and it has no notion of reading order, chapters or exports. Supported as an *alternative downloader*: `import-gallery-dl` reads its output. |
| **Requests + BeautifulSoup** | Used: the JSON feed and the HTML fallback need nothing more. |
| **Playwright** | Optional (`fetch --engine browser`): for themes that render with JavaScript, and - with `--headed` - so that you can answer a consent prompt yourself. Never used to log in or to click through a gate automatically. |
| **Pillow** | Used for integrity checks, perceptual hashes and the credits page - never to re-encode a page. |
| **img2pdf** (+ pikepdf) | Used: embeds JPEG/PNG data in the PDF without re-encoding; pikepdf adds chapter bookmarks and metadata. |

## 4. What was not done here, and why

**The blogs' post lists and images were not bulk-downloaded while building this
tool.** Tumblr's `robots.txt` for these blogs names a set of AI-company
crawlers - Anthropic's `ClaudeBot` and `anthropic-ai` among them - and
disallows them from the whole site. This tool was built by an Anthropic AI
agent working in Anthropic's cloud; a full crawl run from there, under a
different client name, would have sidestepped a restriction aimed at exactly
that kind of agent. The investigation was therefore limited to the handful of
single page views listed in section 1 plus `robots.txt` files, and the complete
workflow was instead exercised against a local stand-in server
(`tests/mock_tumblr.py`) that serves the same surfaces with generated
placeholder pages.

The same `robots.txt` allows general clients with a one-second crawl delay.
Running `comicarchiver run` yourself, on your own computer, as your own
personal archiving client, is within those rules: the tool identifies itself
honestly, obeys every `Disallow`, and waits at least the requested delay.

Other things the tool will not do, by design:

* log in, supply cookies, or pass a login / consent / age gate (it stops and
  reports the blog as unavailable);
* disguise itself as a browser or as another crawler;
* rewrite signed image URLs to reach sizes the site does not offer;
* download from hosts outside Tumblr's media hosts unless you allow them;
* upload anything anywhere - the library and the exports stay in local folders
  that are excluded from version control.

When something cannot be fetched, the manifest says which source and why, and
`comicarchiver import` accepts pages you saved by hand.
