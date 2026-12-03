"""A local stand-in for Tumblr, for tests and demos.

Serves the same public surfaces the archiver reads - robots.txt, the keyless
JSON feed, theme-style listing/post pages and media files with HTTP Range -
for made-up blogs whose "pages" are generated placeholder images. It can also
misbehave on request (errors, rate limits, cut-off transfers, viewer pages) so
the resume and retry logic can be exercised without touching a real site.
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

from PIL import Image, ImageDraw, ImageFont

PER_PAGE = 15
SIZES = (1280, 640, 500, 250)


def placeholder(label: str, width: int = 400, height: int = 560, seed: int = 0, fmt: str = "PNG", alpha: bool = False,
                noise: bool = False) -> Image.Image:
    """An abstract numbered page: colour bands, a few shapes and a label.
    ``noise`` fills it with (deterministic) static so the file is large."""
    rnd = int(hashlib.sha256(f"{label}/{seed}".encode()).hexdigest(), 16)
    if noise:
        import random

        return Image.frombytes("RGB", (width, height), random.Random(rnd).randbytes(width * height * 3))

    def pick(n: int) -> int:
        nonlocal rnd
        rnd, value = divmod(rnd, n)
        return value

    base = (40 + pick(160), 40 + pick(160), 40 + pick(160))
    im = Image.new("RGBA" if alpha else "RGB", (width, height), base + ((255,) if alpha else ()))
    d = ImageDraw.Draw(im)
    for i in range(6):
        y0 = i * height // 6
        shade = tuple(min(255, c + 12 * i) for c in base)
        d.rectangle((0, y0, width, y0 + height // 6), fill=shade)
    for _ in range(7):
        x, y = pick(width), pick(height)
        r = 20 + pick(max(21, width // 4))
        colour = (pick(256), pick(256), pick(256))
        (d.ellipse if pick(2) else d.rectangle)((x - r, y - r, x + r, y + r), outline=colour, width=6)
    d.rectangle((12, 12, width - 12, height - 12), outline=(255, 255, 255), width=4)
    try:
        font = ImageFont.load_default(size=max(18, width // 9))
    except TypeError:
        font = ImageFont.load_default()
    d.text((28, 28), label, fill=(255, 255, 255), font=font)
    if alpha:
        d.rectangle((width - 70, height - 70, width - 20, height - 20), fill=(0, 0, 0, 0))
    return im


def encode(image: Image.Image, fmt: str = "PNG") -> bytes:
    buf = io.BytesIO()
    if fmt == "JPEG":
        image.convert("RGB").save(buf, "JPEG", quality=90)
    else:
        image.save(buf, fmt)
    return buf.getvalue()


class MockImage:
    """One stored picture, available in several widths like Tumblr media."""

    def __init__(self, server: "MockTumblr", label: str, *, width=400, height=560, seed=0, fmt="PNG",
                 style="new", alpha=False, source: "MockImage | None" = None, scale: float = 1.0, gone=False, noise=False):
        self.server, self.label, self.fmt, self.style, self.gone = server, label, fmt, style, gone
        if source is not None:  # a resized re-upload of another picture
            self.image = source.image.resize((int(source.image.width * scale), int(source.image.height * scale)), Image.Resampling.LANCZOS)
        else:
            self.image = placeholder(label, width, height, seed, fmt, alpha, noise)
        token = hashlib.sha256(f"{label}/{seed}/{style}/{id(self)}".encode()).hexdigest()
        self.id = token[:32]
        self.key = f"{token[32:48]}-{token[48:50]}"
        self.old_id = "tumblr_" + re.sub(r"[^a-z0-9]", "", token[:19]) + "o1"
        self.ext = {"PNG": "png", "JPEG": "jpg", "GIF": "gif"}[fmt]
        self._cache: dict[int, bytes] = {}

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height

    def data(self, size: int) -> bytes:
        size = min(size, self.width)
        if size not in self._cache:
            im = self.image
            if size < self.width:
                im = im.resize((size, max(1, round(self.height * size / self.width))), Image.Resampling.LANCZOS)
            self._cache[size] = encode(im, self.fmt)
        return self._cache[size]

    def path(self, size: int) -> str:
        if self.style == "old":
            return f"/media/{self.id}/{self.old_id}_{size}.{self.ext}"
        sig = hashlib.sha1(f"{self.id}/{size}".encode()).hexdigest()
        return f"/media/{self.id}/{self.key}/s{size}x{size * 3 // 2}/{sig}.{self.ext}"

    def url(self, size: int) -> str:
        return self.server.origin + self.path(size)


class MockTumblr:
    def __init__(self, crawl_delay: int | None = None):
        self.blogs: dict[str, dict] = {}
        self.images: dict[str, tuple[MockImage, int]] = {}  # path -> (image, size)
        self.log: list[tuple[str, str, dict]] = []  # (method, path, headers)
        self.faults: list[dict] = []
        self.crawl_delay = crawl_delay
        self.feed_enabled = True
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self.origin = ""

    # ------------------------------------------------------------- lifecycle
    def start(self) -> "MockTumblr":
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def do_GET(self):
                owner._handle(self)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.origin = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()

    @property
    def base_template(self) -> str:
        return self.origin + "/b/{blog}"

    def base(self, blog: str) -> str:
        return f"{self.origin}/b/{blog}"

    # ------------------------------------------------------------- content
    def add_blog(self, name: str, title: str = "") -> None:
        self.blogs[name] = {"title": title or name, "posts": []}

    def image(self, label: str, **kwargs) -> MockImage:
        img = MockImage(self, label, **kwargs)
        for size in SIZES:
            self.images[img.path(size)] = (img, size)
        return img

    def _sizes(self, img: MockImage) -> dict:
        return {f"photo-url-{s}": img.url(s) for s in SIZES}

    def _common(self, blog: str, post_id: int, ts: int, tags, ptype: str, slug: str, reblog_from: str) -> dict:
        url = f"{self.base(blog)}/post/{post_id}"
        post = {
            "id": str(post_id), "url": url, "url-with-slug": f"{url}/{slug}" if slug else url, "type": ptype,
            "date-gmt": "", "unix-timestamp": ts, "format": "html", "slug": slug, "tags": list(tags),
        }
        if reblog_from:
            post.update({"reblogged-from-url": f"https://{reblog_from}.tumblr.com/post/1", "reblogged-from-name": reblog_from,
                         "reblogged-root-name": reblog_from})
        return post

    def add_photo(self, blog, post_id, ts, tags, images, caption="", slug="", reblog_from=""):
        post = self._common(blog, post_id, ts, tags, "photo", slug, reblog_from)
        post["photo-caption"] = caption
        if len(images) == 1:
            post.update(self._sizes(images[0]), width=images[0].width, height=images[0].height, photos=[])
        else:
            post.update(self._sizes(images[0]), width=images[0].width, height=images[0].height)
            post["photos"] = [dict(self._sizes(i), offset=f"o{n}", caption="", width=i.width, height=i.height) for n, i in enumerate(images, 1)]
        self.blogs[blog]["posts"].append(post)
        return post

    def figure(self, img: MockImage) -> str:
        srcset = ", ".join(f"{img.url(s)} {min(s, img.width)}w" for s in sorted(SIZES))
        return (f'<figure class="tmblr-full" data-orig-height="{img.height}" data-orig-width="{img.width}">'
                f'<img src="{img.url(640)}" data-orig-height="{img.height}" data-orig-width="{img.width}" srcset="{srcset}" sizes="(max-width: 1280px) 100vw, 1280px"/></figure>')

    def add_answer(self, blog, post_id, ts, tags, question, images, text="", slug=""):
        post = self._common(blog, post_id, ts, tags, "answer", slug, "")
        post["question"] = question
        post["answer"] = "".join(self.figure(i) for i in images) + (f"<p>{text}</p>" if text else "")
        self.blogs[blog]["posts"].append(post)
        return post

    def add_text(self, blog, post_id, ts, tags, title, body, slug=""):
        post = self._common(blog, post_id, ts, tags, "regular", slug, "")
        post.update({"regular-title": title, "regular-body": body})
        self.blogs[blog]["posts"].append(post)
        return post

    def posts(self, blog: str) -> list[dict]:
        return sorted(self.blogs[blog]["posts"], key=lambda p: int(p["id"]), reverse=True)

    # ------------------------------------------------------------- faults
    def fail(self, contains: str, mode: str = "500", times: int = 1) -> None:
        """mode: 500 | 429 | 404 | 403 | truncate | html | login"""
        self.faults.append({"contains": contains, "mode": mode, "times": times})

    def _fault(self, path: str) -> str | None:
        with self._lock:
            for fault in self.faults:
                if fault["contains"] in path and fault["times"] > 0:
                    fault["times"] -= 1
                    return fault["mode"]
        return None

    def requests_for(self, contains: str) -> list[tuple[str, str, dict]]:
        return [entry for entry in self.log if contains in entry[1]]

    # ------------------------------------------------------------- serving
    def _send(self, h, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        h.send_response(status)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(body)

    def _handle(self, h) -> None:
        parts = urlsplit(h.path)
        path = parts.path
        with self._lock:
            self.log.append(("GET", h.path, {k.lower(): v for k, v in h.headers.items()}))
        mode = self._fault(h.path)
        if mode in ("500", "429", "404", "403"):
            extra = {"Retry-After": "1"} if mode == "429" else None
            return self._send(h, int(mode), b"fault", "text/plain", extra)
        if mode == "login":
            return self._send(h, 302, b"", "text/plain", {"Location": "https://www.tumblr.com/login?redirect_to=x"})
        if path == "/robots.txt":
            lines = ["User-agent: *", "Disallow: /private", "Disallow: /b/alpha/day"]
            if self.crawl_delay:
                lines.append(f"Crawl-delay: {self.crawl_delay}")
            lines += ["", "User-agent: SomeOtherBot", "Disallow: /", ""]
            return self._send(h, 200, "\n".join(lines).encode(), "text/plain")
        if path.startswith("/media/"):
            return self._media(h, path, mode)
        m = re.match(r"^/b/([A-Za-z0-9-]+)(/.*)?$", path)
        if not m or m.group(1) not in self.blogs:
            return self._send(h, 404, b"not found", "text/plain")
        blog, rest = m.group(1), m.group(2) or "/"
        query = parse_qs(parts.query)
        if rest == "/api/read/json":
            if not self.feed_enabled:
                return self._send(h, 404, b"not found", "text/plain")
            return self._feed(h, blog, query)
        if rest == "/" or re.match(r"^/page/\d+$", rest):
            page = int(rest.rsplit("/", 1)[-1]) if rest != "/" else 1
            return self._listing(h, blog, page)
        pm = re.match(r"^/post/(\d+)", rest)
        if pm:
            return self._post_page(h, blog, int(pm.group(1)))
        return self._send(h, 404, b"not found", "text/plain")

    def _feed(self, h, blog, query) -> None:
        posts = self.posts(blog)
        start = int(query.get("start", ["0"])[0])
        num = min(50, int(query.get("num", ["20"])[0]))
        doc = {
            "tumblelog": {"title": self.blogs[blog]["title"], "description": "", "name": blog},
            "posts-start": start, "posts-total": len(posts), "posts-type": False, "posts": posts[start:start + num],
        }
        body = json.dumps(doc)
        if "debug" not in query:
            body = f"var tumblr_api_read = {body};\n"
        self._send(h, 200, body.encode(), "application/json; charset=utf-8")

    def _listing(self, h, blog, page) -> None:
        posts = self.posts(blog)[(page - 1) * PER_PAGE: page * PER_PAGE]
        ld = {"@type": "ItemList", "url": self.base(blog),
              "itemListElement": [{"@type": "ListItem", "position": n, "url": p["url-with-slug"]} for n, p in enumerate(posts, 1)]}
        links = "".join(f'<article class="post"><a href="{html.escape(p["url-with-slug"])}">permalink</a></article>' for p in posts)
        nav = f'<a href="/b/{blog}/page/{page + 1}">Older posts</a>' if posts else ""
        body = (f"<!doctype html><html><head><title>{html.escape(self.blogs[blog]['title'])}</title>"
                f'<script type="application/ld+json">{json.dumps(ld)}</script></head><body>{links}{nav}</body></html>')
        self._send(h, 200, body.encode(), "text/html; charset=utf-8")

    def _post_page(self, h, blog, post_id) -> None:
        post = next((p for p in self.blogs[blog]["posts"] if int(p["id"]) == post_id), None)
        if post is None:
            return self._send(h, 404, b"not found", "text/plain")
        figures = ""
        photos = post.get("photos") or ([post] if post["type"] == "photo" else [])
        for photo in photos:
            srcset = ", ".join(f"{photo[f'photo-url-{s}']} {s}w" for s in sorted(SIZES))
            figures += f'<figure><img src="{photo["photo-url-500"]}" srcset="{srcset}" data-orig-width="{photo["width"]}" data-orig-height="{photo["height"]}"></figure>'
        text = post.get("photo-caption") or post.get("answer") or post.get("regular-body") or ""
        tags = "".join(f'<a href="/b/{blog}/tagged/{quote(t.replace(" ", "-"))}">#{html.escape(t)}</a> ' for t in post["tags"])
        when = __import__("datetime").datetime.fromtimestamp(post["unix-timestamp"], __import__("datetime").timezone.utc).isoformat()
        ld = {"@type": "SocialMediaPosting", "url": post["url"], "datePublished": when, "author": blog,
              "headline": post.get("regular-title", "")}
        reblog = f'<span class="reblogged-from">{post["reblogged-from-name"]}</span>' if post.get("reblogged-from-name") else ""
        body = (f'<!doctype html><html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body>'
                f'<header><img src="{self.origin}/media/avatar_abc_64.png"></header>'
                f'<article class="post">{reblog}{figures}<div class="caption">{text}</div><footer class="tags">{tags}</footer>'
                f'<ol class="notes"><li><img src="{self.origin}/media/avatar_def_16.png"></li></ol></article></body></html>')
        self._send(h, 200, body.encode(), "text/html; charset=utf-8")

    def _media(self, h, path, mode) -> None:
        entry = self.images.get(path)
        if entry is None or entry[0].gone:
            return self._send(h, 404, b"gone", "text/plain")
        img, size = entry
        if mode == "html" or "text/html" in h.headers.get("Accept", ""):
            return self._send(h, 200, b"<html><body>image viewer page</body></html>", "text/html")
        data = img.data(size)
        ctype = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif"}[img.ext]
        etag = '"' + hashlib.md5(data).hexdigest() + '"'
        start = 0
        rng = h.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d+)-", rng)
            if m:
                start = int(m.group(1))
                if start >= len(data):
                    return self._send(h, 416, b"", "text/plain", {"Content-Range": f"bytes */{len(data)}"})
        chunk = data[start:]
        h.send_response(206 if start else 200)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(chunk)))
        h.send_header("Accept-Ranges", "bytes")
        h.send_header("ETag", etag)
        if start:
            h.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        h.end_headers()
        if mode == "truncate":
            h.wfile.write(chunk[: len(chunk) // 2])
            h.wfile.flush()
            h.close_connection = True
            return
        h.wfile.write(chunk)


def build_demo(server: MockTumblr) -> None:
    """Two made-up blogs that together exercise every code path."""
    day = 86400
    t0 = 1_330_000_000
    server.add_blog("alpha", "Alpha (prequel)")
    a = server
    p1 = a.image("A page 1", style="old")
    set2 = [a.image(f"A set {n}", seed=n) for n in (1, 2, 3)]
    inline = [a.image("A ask 1", width=1600, height=900), a.image("A ask 2", fmt="JPEG")]
    a.add_photo("alpha", 1001, t0 + 1 * day, ["story", "page 1"], [p1], "<p>Page 1 of the prequel</p>", slug="page-one")
    a.add_photo("alpha", 1002, t0 + 2 * day, ["story"], set2, "<p>A three-image update</p>")
    a.add_answer("alpha", 1003, t0 + 3 * day, ["Story"], "What happens next?", inline, "An answer with pictures.")
    a.add_text("alpha", 1004, t0 + 4 * day, ["story"], "Schedule note", "<p>No update this week.</p>")
    a.add_photo("alpha", 1005, t0 + 5 * day, ["fanart"], [a.image("fan picture")], reblog_from="someoneelse")
    dup = a.image("A page 1", style="old")  # same picture uploaded again: identical bytes, new URL
    a.add_photo("alpha", 1006, t0 + 6 * day, ["story"], [dup], "<p>Reposted page</p>")
    near = a.image("near", source=set2[0], scale=0.5)
    a.add_photo("alpha", 1007, t0 + 7 * day, ["story"], [near], "<p>Smaller re-upload</p>")
    a.add_photo("alpha", 1008, t0 + 8 * day, [], [a.image("untagged page")], "<p>An untagged original</p>")
    a.add_photo("alpha", 1009, t0 + 9 * day, ["story"], [a.image("deleted page", gone=True)], "<p>Its image was removed</p>")
    a.add_text("alpha", 1010, t0 + 10 * day, ["story"], "Hosted elsewhere", '<p><img src="https://images.example.invalid/elsewhere.png"></p>')
    a.add_photo("alpha", 1011, t0 + 11 * day, ["story"], [a.image("A transparent", alpha=True)], "<p>Has transparency</p>")

    server.add_blog("beta", "Beta (main story)")
    t1 = t0 + 40 * day
    for n in range(1, 66):
        if n == 30:
            continue  # a page that is simply not there -> numbering gap
        caption = f"<p>Page {n}</p>"
        if n < 65 and n != 29:
            caption += f'<p><a href="{server.base("beta")}/post/{2000 + n + 1}">Next page</a></p>'
        server.add_photo("beta", 2000 + n, t1 + n * day, ["main"], [server.image(f"B page {n}", width=320, height=448, seed=n)], caption)
