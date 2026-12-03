"""A deliberately polite HTTP client.

* identifies itself honestly (see ``DEFAULT_USER_AGENT``);
* reads robots.txt for every origin and refuses disallowed URLs;
* waits between requests (never less than the site's Crawl-delay);
* never follows a redirect into a login / consent / age wall - it stops and
  reports the wall instead of trying to get around it;
* retries transient failures with backoff and resumes partial downloads.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests

from . import DEFAULT_USER_AGENT, USER_AGENT_TOKEN

TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 522, 524}
# Ask for the stored file itself. No text/html (Tumblr answers that with a
# viewer page) and no preference for webp/avif (that can trigger a transcode).
IMAGE_ACCEPT = "image/png,image/jpeg,image/gif,image/*;q=0.8,*/*;q=0.5"
PAGE_ACCEPT = "text/html,application/json;q=0.9,*/*;q=0.5"
# Paths on www.tumblr.com that mean "you may not see this without logging in,
# consenting or confirming your age". We report these; we do not work around them.
WALL_MARKERS = ("/login", "/register", "/privacy/consent", "/safe-mode", "/blog/view/", "/communities")


class NetError(Exception):
    """A request that failed for good (after retries)."""

    def __init__(self, message: str, url: str = "", status: int | None = None):
        super().__init__(message)
        self.url = url
        self.status = status


class Blocked(NetError):
    """The site said no. Never retried, never bypassed."""


class RobotsDisallowed(Blocked):
    pass


class AccessWall(Blocked):
    pass


class NotFound(NetError):
    pass


@dataclass
class DownloadResult:
    path: Path
    bytes: int
    content_type: str
    resumed_from: int
    final_url: str


class PoliteSession:
    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        delay: float = 1.0,
        timeout: float = 60.0,
        max_retries: int = 4,
        respect_robots: bool = True,
        sleep=time.sleep,
        clock=time.monotonic,
        log=None,
    ):
        if USER_AGENT_TOKEN not in user_agent.lower():
            # Keep the identification honest even when a contact string is added.
            user_agent = f"{DEFAULT_USER_AGENT} {user_agent}"
        self.user_agent = user_agent
        self.delay = max(0.0, float(delay))
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.respect_robots = respect_robots
        self._sleep = sleep
        self._clock = clock
        self._log = log or (lambda msg: None)
        self._robots: dict[str, RobotFileParser | None] = {}
        self._last_hit: dict[str, float] = {}
        self.requests_made = 0
        self.http = requests.Session()
        self.http.headers.update({"User-Agent": user_agent, "Accept-Language": "en"})

    # ------------------------------------------------------------ robots
    @staticmethod
    def origin(url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"

    def _robots_for(self, url: str) -> RobotFileParser | None:
        origin = self.origin(url)
        if origin in self._robots:
            return self._robots[origin]
        parser: RobotFileParser | None = RobotFileParser()
        robots_url = origin + "/robots.txt"
        try:
            self._wait(origin, 0.0)
            resp = self.http.get(
                robots_url, timeout=self.timeout, allow_redirects=True, headers={"Accept": "text/plain,*/*"}
            )
            self.requests_made += 1
            # RFC 9309: 4xx = there is no robots.txt (file-storage hosts answer
            # 403 for any missing file); 5xx / 429 = unreachable, so stay away.
            if resp.status_code >= 500 or resp.status_code == 429:
                raise NetError(f"robots.txt answered {resp.status_code}", robots_url, resp.status_code)
            elif resp.status_code >= 400:
                parser = None
            else:
                parser.parse(resp.text.splitlines())
        except (requests.RequestException, NetError) as exc:
            # Cannot read the rules -> assume we are not welcome right now.
            raise Blocked(
                f"could not read {robots_url} ({exc}); not fetching from this host until it can be read",
                robots_url,
            ) from exc
        self._robots[origin] = parser
        return parser

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parser = self._robots_for(url)
        return True if parser is None else parser.can_fetch(USER_AGENT_TOKEN, url)

    def crawl_delay(self, url: str) -> float:
        delay = self.delay
        if self.respect_robots:
            parser = self._robots_for(url)
            if parser is not None:
                site = parser.crawl_delay(USER_AGENT_TOKEN)
                if site:
                    delay = max(delay, float(site))
        return delay

    def describe_robots(self, url: str) -> dict:
        """What robots.txt says about ``url`` for this client (for reports)."""
        parser = self._robots_for(url) if self.respect_robots else None
        return {
            "origin": self.origin(url),
            "robots_txt": "not consulted" if not self.respect_robots else ("none" if parser is None else "present"),
            "allowed": self.allowed(url),
            "crawl_delay": self.crawl_delay(url),
        }

    # ------------------------------------------------------------ pacing
    def _wait(self, origin: str, delay: float) -> None:
        last = self._last_hit.get(origin)
        if last is not None and delay > 0:
            remaining = delay - (self._clock() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last_hit[origin] = self._clock()

    def _backoff(self, attempt: int, resp=None) -> float:
        wait = min(120.0, 2.0 * (2 ** attempt))
        if resp is not None:
            retry_after = resp.headers.get("Retry-After", "")
            if retry_after.isdigit():
                wait = max(wait, min(600.0, float(retry_after)))
        return wait

    # ------------------------------------------------------------ requests
    def _check(self, url: str, requested: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise Blocked(f"refusing non-http(s) URL {url}", url)
        req_host = urlsplit(requested).netloc.lower()
        if parts.netloc.lower() != req_host and parts.netloc.lower().endswith("tumblr.com"):
            if any(parts.path.startswith(m) or m in parts.path for m in WALL_MARKERS) or (
                parts.netloc.lower() == "www.tumblr.com" and req_host.endswith(".tumblr.com")
                and not req_host.endswith("media.tumblr.com")
            ):
                raise AccessWall(
                    f"{requested} redirects to {url}: the blog is only viewable through a "
                    "login / consent / age gate. Not bypassing it.",
                    requested,
                )
        if not self.allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows {url} for '{USER_AGENT_TOKEN}'", url)

    def _send(self, url: str, headers: dict | None, stream: bool):
        """One logical GET, following redirects by hand so every hop is vetted."""
        current = url
        for _hop in range(6):
            self._check(current, url)
            self._wait(self.origin(current), self.crawl_delay(current))
            resp = self.http.get(
                current, headers=headers, timeout=self.timeout, stream=stream, allow_redirects=False
            )
            self.requests_made += 1
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                target = urljoin(current, resp.headers["Location"])
                resp.close()
                current = target
                continue
            return resp
        raise NetError(f"too many redirects from {url}", url)

    def get(self, url: str, *, headers: dict | None = None, stream: bool = False, accept: str = PAGE_ACCEPT):
        """GET with pacing, robots, wall detection and retries. Returns the response."""
        merged = {"Accept": accept, **(headers or {})}
        last_error = ""
        for attempt in range(self.max_retries + 1):
            resp = None
            try:
                resp = self._send(url, merged, stream)
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code in TRANSIENT_STATUS:
                    last_error = f"HTTP {resp.status_code}"
                else:
                    return self._final(resp, url)
            if attempt < self.max_retries:
                wait = self._backoff(attempt, resp)
                self._log(f"  retry {attempt + 1}/{self.max_retries} in {wait:.0f}s: {url} ({last_error})")
                if resp is not None:
                    resp.close()
                self._sleep(wait)
        status = resp.status_code if resp is not None else None
        if resp is not None:
            resp.close()
        raise NetError(f"giving up on {url} after {self.max_retries + 1} attempts ({last_error})", url, status)

    def _final(self, resp, url: str):
        if resp.status_code in (404, 410):
            resp.close()
            raise NotFound(f"HTTP {resp.status_code} for {url}", url, resp.status_code)
        if resp.status_code in (401, 403, 451):
            resp.close()
            raise Blocked(f"HTTP {resp.status_code} for {url}: access refused by the server", url, resp.status_code)
        if resp.status_code >= 400:
            resp.close()
            raise NetError(f"HTTP {resp.status_code} for {url}", url, resp.status_code)
        return resp

    def get_text(self, url: str, **kwargs) -> tuple[str, str]:
        resp = self.get(url, **kwargs)
        try:
            resp.encoding = resp.encoding if resp.encoding and resp.encoding.lower() != "iso-8859-1" else "utf-8"
            return resp.text, resp.url
        finally:
            resp.close()

    # ------------------------------------------------------------ downloads
    def download(self, url: str, dest: Path, accept: str = IMAGE_ACCEPT) -> DownloadResult:
        """Fetch ``url`` to ``dest`` atomically, resuming a previous partial file.

        Bytes are written to ``<dest>.part``; a sidecar remembers which URL and
        validator the partial data belongs to, so an interrupted transfer picks
        up where it stopped (HTTP Range) instead of starting again.
        """
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        meta_path = dest.with_name(dest.name + ".part.json")
        last_error = ""
        for attempt in range(self.max_retries + 1):
            offset, validator = self._partial_state(part, meta_path, url)
            headers = {}
            if offset:
                headers["Range"] = f"bytes={offset}-"
                if validator:
                    headers["If-Range"] = validator
            resp = None
            try:
                try:
                    resp = self._single(url, headers, accept)
                except NetError as exc:
                    if exc.status == 416 and offset:
                        _unlink(part, meta_path)  # stale partial; start over
                        continue
                    raise
                ctype = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if ctype.startswith("text/html"):
                    raise Blocked(
                        f"{url} returned an HTML page instead of the image "
                        "(viewer/consent page). Not bypassing it.",
                        url,
                    )
                if resp.status_code == 206 and offset:
                    mode, start = "ab", offset
                else:
                    mode, start = "wb", 0
                expected = resp.headers.get("Content-Length")
                expected_total = start + int(expected) if expected and expected.isdigit() else None
                meta_path.write_text(
                    json.dumps({"url": url, "validator": resp.headers.get("ETag") or resp.headers.get("Last-Modified") or ""})
                )
                written = start
                with part.open(mode) as fh:
                    # Small chunks: when a connection drops, only the last
                    # incomplete chunk is lost and the rest is kept for resuming.
                    for chunk in resp.iter_content(chunk_size=8192):
                        if chunk:
                            fh.write(chunk)
                            written += len(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())
                if expected_total is not None and written != expected_total:
                    raise requests.ConnectionError(f"short read: got {written} of {expected_total} bytes")
                if written == 0:
                    raise NetError(f"{url} returned an empty body", url)
                os.replace(part, dest)
                _unlink(meta_path)
                return DownloadResult(dest, written, ctype, start, resp.url)
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < self.max_retries:
                    wait = self._backoff(attempt)
                    self._log(f"  transfer interrupted, resuming in {wait:.0f}s: {url} ({last_error})")
                    self._sleep(wait)
            finally:
                if resp is not None:
                    resp.close()
        raise NetError(f"giving up on {url} after {self.max_retries + 1} attempts ({last_error})", url)

    def _single(self, url: str, headers: dict, accept: str):
        """A streaming GET with status retries but without consuming the body."""
        return self.get(url, headers=headers, stream=True, accept=accept)

    @staticmethod
    def _partial_state(part: Path, meta_path: Path, url: str) -> tuple[int, str]:
        if not part.exists():
            _unlink(meta_path)
            return 0, ""
        try:
            meta = json.loads(meta_path.read_text())
        except (OSError, ValueError):
            meta = {}
        if meta.get("url") != url:
            _unlink(part, meta_path)
            return 0, ""
        return part.stat().st_size, meta.get("validator", "")


def _unlink(*paths: Path) -> None:
    for p in paths:
        try:
            p.unlink()
        except FileNotFoundError:
            pass
