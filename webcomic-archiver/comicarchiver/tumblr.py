"""Reading Tumblr's public, logged-out surfaces.

Two independent ways of listing a blog are implemented:

``V1Api``
    ``https://<blog>.tumblr.com/api/read/json`` - the keyless public JSON feed
    every public blog serves. One request returns up to 50 posts with dates,
    tags, reblog information and every available size of every photo.

``HtmlCrawler``
    Fallback for blogs whose JSON feed is unavailable: walks ``/page/N`` and
    reads each post's permalink page (JSON-LD, Open Graph and ``srcset``).
    Theme-dependent, so it is best effort.

Both produce the same ``Post`` records.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from .net import NetError, NotFound, PoliteSession

API_PAGE_SIZE = 50  # the feed's maximum

# https://64.media.tumblr.com/<id>/<key>-<nn>/s1280x1920/<signature>.png
_NEW_MEDIA = re.compile(r"/([0-9a-f]{20,})/([0-9a-f]{8,}-[0-9a-f]{2})/s(\d+)x(\d+)[^/]*/([^/]+)$")
# https://66.media.tumblr.com/<hash>/tumblr_<id>_1280.png   (also tumblr_inline_…)
_OLD_MEDIA = re.compile(r"/(tumblr_(?:inline_)?[A-Za-z0-9]+?)(?:_r\d+)?_(\d+|raw)(sq)?\.(\w+)$")
_OLD_NOSIZE = re.compile(r"/(tumblr_(?:inline_)?[A-Za-z0-9]+)\.(\w+)$")
_POST_URL = re.compile(r"/post/(\d+)(?:/([^/?#]*))?")
_SKIP_IMG = re.compile(r"/avatar_|/s\d+x\d+u?_c\d|assets\.tumblr\.com|/images/|px\.srvcs\.tumblr\.com", re.I)
HTML_FIELDS = (
    "photo-caption", "regular-body", "answer", "link-description", "quote-text",
    "quote-source", "video-caption", "audio-caption", "conversation-text",
)


@dataclass
class ImageRef:
    url: str  # best URL known for this image
    candidates: list[str] = field(default_factory=list)  # url first, then fallbacks
    width: int | None = None  # declared original size, when the source states it
    height: int | None = None
    alt: str = ""

    @property
    def key(self) -> str:
        return media_key(self.url)


@dataclass
class Post:
    blog: str
    post_id: int
    url: str
    type: str = ""
    slug: str = ""
    timestamp: int | None = None
    title: str = ""
    summary: str = ""
    question: str = ""
    body_html: str = ""
    tags: list[str] = field(default_factory=list)
    is_reblog: bool = False
    reblog_from: str = ""
    reblog_root: str = ""
    images: list[ImageRef] = field(default_factory=list)
    source: str = "api"
    raw: dict = field(default_factory=dict)


# ----------------------------------------------------------------- media URLs
def media_key(url: str) -> str:
    """An identifier shared by every size variant of the same stored image."""
    path = urlsplit(url).path
    m = _NEW_MEDIA.search(path)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    m = _OLD_MEDIA.search(path)
    if m:
        return m.group(1)
    m = _OLD_NOSIZE.search(path)
    if m:
        return m.group(1)
    return path.rsplit("/", 1)[-1] or url


def size_hint(url: str) -> int:
    """Rough pixel width a URL promises (0 when it does not say)."""
    path = urlsplit(url).path
    m = _NEW_MEDIA.search(path)
    if m:
        return int(m.group(3))
    m = _OLD_MEDIA.search(path)
    if m:
        return 100000 if m.group(2) == "raw" else int(m.group(2))
    return 0


def old_style_largest(url: str) -> str | None:
    """For legacy ``tumblr_<id>_<size>.<ext>`` names the largest public rendition
    is always ``_1280`` (the server returns the original when it is smaller).
    New-style URLs are individually signed and cannot be rewritten."""
    parts = urlsplit(url)
    m = _OLD_MEDIA.search(parts.path)
    if not m or m.group(3) or m.group(2) in ("1280", "raw"):
        return None
    head = parts.path[: m.start()]
    tail = parts.path[m.start():].replace(f"_{m.group(2)}.", "_1280.", 1)
    return f"{parts.scheme}://{parts.netloc}{head}{tail}"


def is_media_host(url: str, hosts: list[str]) -> bool:
    host = urlsplit(url).netloc.lower().split(":")[0]
    return any(host == h or host.endswith("." + h) for h in hosts)


def rank_candidates(urls: list[str]) -> list[str]:
    """Largest first, de-duplicated, with the legacy ``_1280`` upgrade tried first."""
    seen: list[str] = []
    for u in urls:
        if u and u not in seen:
            seen.append(u)
    seen.sort(key=size_hint, reverse=True)
    if seen:
        bigger = old_style_largest(seen[0])
        if bigger and bigger not in seen:
            seen.insert(0, bigger)
    return seen


def _parse_srcset(srcset: str) -> list[tuple[int, str]]:
    out = []
    for part in srcset.split(","):
        bits = part.strip().split()
        if not bits:
            continue
        width = 0
        if len(bits) > 1 and bits[1].endswith("w") and bits[1][:-1].isdigit():
            width = int(bits[1][:-1])
        out.append((width, bits[0]))
    return out


def _int(value) -> int | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def images_from_html(fragment: str, base_url: str = "") -> list[ImageRef]:
    """Every content image in an HTML fragment, in document order."""
    if not fragment or "<img" not in fragment:
        return []
    soup = BeautifulSoup(fragment, "html.parser")
    refs: list[ImageRef] = []
    seen: set[str] = set()
    for img in soup.find_all("img"):
        urls = []
        for width, u in sorted(_parse_srcset(img.get("srcset", "")), reverse=True):
            urls.append(urljoin(base_url, u))
        for attr in ("data-orig-src", "data-highres", "src", "data-src"):
            if img.get(attr):
                urls.append(urljoin(base_url, img[attr]))
        urls = [u for u in urls if u.startswith("http") and not _SKIP_IMG.search(u)]
        if not urls:
            continue
        figure = img.find_parent("figure")
        width = _int(img.get("data-orig-width")) or (_int(figure.get("data-orig-width")) if figure else None)
        height = _int(img.get("data-orig-height")) or (_int(figure.get("data-orig-height")) if figure else None)
        ranked = rank_candidates(urls)
        key = media_key(ranked[0])
        if key in seen:
            continue
        seen.add(key)
        refs.append(ImageRef(url=ranked[0], candidates=ranked, width=width, height=height, alt=img.get("alt", "") or ""))
    return refs


def html_to_text(fragment: str, limit: int = 240) -> str:
    if not fragment:
        return ""
    text = BeautifulSoup(fragment, "html.parser").get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def post_id_from_url(url: str) -> int | None:
    m = _POST_URL.search(url or "")
    return int(m.group(1)) if m else None


# ----------------------------------------------------------------- v1 JSON feed
def parse_api_payload(text: str) -> dict:
    """The feed is JSONP (``var tumblr_api_read = {...};``) unless debug=1."""
    text = text.strip()
    if text.startswith("var "):
        text = text[text.index("{"):]
    text = text.rstrip().rstrip(";").rstrip()
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise NetError(f"the JSON feed did not return JSON ({exc})") from exc
    if not isinstance(data, dict) or "posts" not in data:
        raise NetError("the JSON feed returned an unexpected document (no 'posts')")
    return data


def _photo_ref(photo: dict) -> ImageRef | None:
    urls = [v for k, v in photo.items() if k.startswith("photo-url-") and isinstance(v, str)]
    if not urls:
        return None
    ranked = rank_candidates(urls)
    return ImageRef(
        url=ranked[0], candidates=ranked, width=_int(photo.get("width")), height=_int(photo.get("height")),
        alt=html_to_text(photo.get("caption", ""), 200),
    )


def post_from_api(blog: str, raw: dict) -> Post:
    post_id = int(raw["id"])
    url = raw.get("url-with-slug") or raw.get("url") or ""
    ptype = raw.get("type", "")
    images: list[ImageRef] = []
    seen: set[str] = set()

    def add(ref: ImageRef | None) -> None:
        if ref and ref.key not in seen:
            seen.add(ref.key)
            images.append(ref)

    if ptype == "photo":
        photos = raw.get("photos") or []
        if photos:
            for p in photos:
                add(_photo_ref(p))
        else:
            add(_photo_ref(raw))
    for name in HTML_FIELDS:
        value = raw.get(name)
        if isinstance(value, str):
            for ref in images_from_html(value, url):
                add(ref)

    body = next((raw[n] for n in HTML_FIELDS if isinstance(raw.get(n), str) and raw[n].strip()), "")
    title = raw.get("regular-title") or raw.get("link-text") or ""
    question = html_to_text(raw.get("question", ""), 2000) if ptype == "answer" else ""
    tags = [str(t) for t in raw.get("tags", [])]
    ts = raw.get("unix-timestamp")
    reblog_from = raw.get("reblogged-from-name") or ""
    reblog_root = raw.get("reblogged-root-name") or ""
    return Post(
        blog=blog,
        post_id=post_id,
        url=url,
        type=ptype,
        slug=raw.get("slug", "") or "",
        timestamp=int(ts) if ts not in (None, "") else None,
        title=html_lib.unescape(str(title)).strip(),
        summary=html_to_text(body) or question[:240],
        question=question,
        body_html=body,
        tags=tags,
        is_reblog=bool(reblog_from or raw.get("reblogged-from-url")),
        reblog_from=reblog_from,
        reblog_root=reblog_root,
        images=images,
        source="api",
        raw=raw,
    )


class V1Api:
    def __init__(self, session: PoliteSession, blog: str, base_url: str):
        self.session = session
        self.blog = blog
        self.base_url = base_url.rstrip("/")

    def url(self, start: int, num: int = API_PAGE_SIZE) -> str:
        return f"{self.base_url}/api/read/json?debug=1&num={num}&start={start}"

    def page(self, start: int, num: int = API_PAGE_SIZE) -> tuple[dict, list[Post]]:
        text, _ = self.session.get_text(self.url(start, num))
        data = parse_api_payload(text)
        posts = [post_from_api(self.blog, raw) for raw in data.get("posts", [])]
        return data, posts


# ----------------------------------------------------------------- HTML fallback
def _jsonld(soup: BeautifulSoup) -> list[dict]:
    out = []
    for node in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(node.string or node.get_text() or "")
        except ValueError:
            continue
        out.extend(data if isinstance(data, list) else [data])
    return [d for d in out if isinstance(d, dict)]


def listing_post_urls(page_html: str, page_url: str) -> list[str]:
    """Post permalinks on a ``/page/N`` listing, in page order (newest first)."""
    soup = BeautifulSoup(page_html, "html.parser")
    host = urlsplit(page_url).netloc
    base_path = _blog_path_prefix(page_url)
    urls: list[str] = []
    for block in _jsonld(soup):
        if block.get("@type") == "ItemList":
            for item in block.get("itemListElement", []):
                if isinstance(item, dict) and item.get("url"):
                    urls.append(urljoin(page_url, item["url"]))
    if not urls:
        for a in soup.find_all("a", href=True):
            target = urljoin(page_url, a["href"])
            parts = urlsplit(target)
            if parts.netloc == host and parts.path.startswith(base_path + "/post/") and _POST_URL.search(parts.path):
                urls.append(target.split("#")[0].split("?")[0])
    seen, ordered = set(), []
    for u in urls:
        pid = post_id_from_url(u)
        if pid and pid not in seen and urlsplit(u).netloc == host:
            seen.add(pid)
            ordered.append(u)
    return ordered


def _blog_path_prefix(url: str) -> str:
    """'' for https://blog.tumblr.com/..., '/b/blog' for path-mounted test servers."""
    path = urlsplit(url).path
    for marker in ("/page/", "/post/", "/tagged/", "/api/"):
        if marker in path:
            return path.split(marker)[0].rstrip("/")
    return path.rstrip("/")


def post_from_html(blog: str, page_html: str, page_url: str) -> Post:
    """Read one permalink page. Themes differ, so several signals are combined."""
    soup = BeautifulSoup(page_html, "html.parser")
    post_id = post_id_from_url(page_url)
    if post_id is None:
        raise NetError(f"not a post URL: {page_url}", page_url)
    m = _POST_URL.search(page_url)
    slug = (m.group(2) or "") if m else ""

    timestamp, title, tags, ld_images = None, "", [], []
    for block in _jsonld(soup):
        when = block.get("datePublished") or block.get("dateCreated")
        if when and timestamp is None:
            timestamp = _iso_to_unix(when)
        title = title or str(block.get("headline") or "")
        image = block.get("image")
        if isinstance(image, dict):
            image = image.get("@list") or image.get("url")
        if isinstance(image, str):
            image = [image]
        for u in image or []:
            if isinstance(u, dict):
                u = u.get("url")
            if isinstance(u, str):
                ld_images.append(u)
        kw = block.get("keywords")
        if isinstance(kw, str):
            tags.extend(t.strip() for t in kw.split(",") if t.strip())
        elif isinstance(kw, list):
            tags.extend(str(t) for t in kw)
    if timestamp is None:
        node = soup.find("meta", property="article:published_time") or soup.find("time", datetime=True)
        if node:
            timestamp = _iso_to_unix(node.get("content") or node.get("datetime"))

    body = (
        soup.find("article")
        or soup.find(class_=re.compile(r"\bpost\b"))
        or soup.find(id=re.compile(r"post|content", re.I))
        or soup.body
        or soup
    )
    if not tags:
        prefix = _blog_path_prefix(page_url) + "/tagged/"
        for a in body.find_all("a", href=True):
            path = urlsplit(urljoin(page_url, a["href"])).path
            if path.startswith(prefix):
                # The link text is the tag as written; the URL form is lossy
                # (spaces become '-', '+' or %20 depending on the theme).
                tag = a.get_text(" ", strip=True).lstrip("#").strip()
                if not tag:
                    tag = unquote(path[len(prefix):].split("/")[0].replace("+", " "))
                if tag and tag not in tags:
                    tags.append(tag)

    for junk in body.find_all(class_=re.compile(r"notes|note-|related|avatar|reblog-controls", re.I)):
        junk.decompose()
    images = images_from_html(str(body), page_url)
    known = {ref.key for ref in images}
    extra = [u for u in ld_images if not _SKIP_IMG.search(u)]
    for meta in soup.find_all("meta", property="og:image"):
        if meta.get("content") and not _SKIP_IMG.search(meta["content"]):
            extra.append(meta["content"])
    for u in extra:
        if media_key(u) not in known:
            known.add(media_key(u))
            ranked = rank_candidates([u])
            images.append(ImageRef(url=ranked[0], candidates=ranked))

    reblog = soup.find(class_=re.compile(r"reblog(ged)?[-_ ]?(from|source|root)", re.I))
    caption = body.find(class_=re.compile(r"caption|body|text", re.I)) or body
    caption_html = "".join(str(c) for c in caption.contents) if caption is not soup else ""
    if not title:
        heading = body.find(["h1", "h2"])
        title = heading.get_text(" ", strip=True) if heading else ""
    return Post(
        blog=blog,
        post_id=post_id,
        url=page_url,
        type="photo" if images else "text",
        slug=slug,
        timestamp=timestamp,
        title=title.strip(),
        summary=html_to_text(caption_html),
        body_html=caption_html,
        tags=tags,
        is_reblog=reblog is not None,
        reblog_from=reblog.get_text(" ", strip=True)[:80] if reblog is not None else "",
        images=images,
        source="html",
        raw={"scraped_from": page_url},
    )


def _iso_to_unix(value) -> int | None:
    from datetime import datetime, timezone

    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


class HtmlCrawler:
    def __init__(self, session: PoliteSession, blog: str, base_url: str, render=None):
        self.session = session
        self.blog = blog
        self.base_url = base_url.rstrip("/")
        self.render = render  # optional callable(url) -> html, e.g. a real browser

    def _html(self, url: str) -> tuple[str, str]:
        if self.render is not None:
            if not self.session.allowed(url):
                from .net import RobotsDisallowed

                raise RobotsDisallowed(f"robots.txt disallows {url}", url)
            return self.render(url), url
        return self.session.get_text(url)

    def listing(self, page: int) -> list[str]:
        url = self.base_url + ("/" if page <= 1 else f"/page/{page}")
        try:
            text, final = self._html(url)
        except NotFound:
            if page <= 1:
                raise  # the blog itself is not there
            return []
        return listing_post_urls(text, final)

    def post(self, url: str) -> Post:
        text, final = self._html(url)
        return post_from_html(self.blog, text, final)


def chrono_tag_url(base_url: str, tag: str) -> str:
    """The oldest-first tag listing Tumblr themes link as "first page"."""
    return f"{base_url.rstrip('/')}/tagged/{quote(tag)}/chrono"


def tag_from_chrono_url(url: str) -> str | None:
    m = re.search(r"/tagged/([^/?#]+)", url or "")
    if not m:
        return None
    return unquote(m.group(1).replace("+", " "))


def api_query(url: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
