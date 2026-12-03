from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mock_tumblr import MockTumblr, build_demo  # noqa: E402

from comicarchiver.config import load_series  # noqa: E402
from comicarchiver.net import PoliteSession  # noqa: E402
from comicarchiver.store import Store  # noqa: E402

SERIES_TOML = """
[series]
id = "demo"
title = "Demo Saga"
creator = "Test Author"
creator_url = "https://example.invalid/author"
attribution = "All pages by Test Author."
usage_note = "Personal offline copy."
related_not_included = [ { title = "Unrelated", why = "not part of it" } ]

[[volume]]
id = "prequel"
title = "The Prequel"
role = "prequel"
blog = "alpha"
tags_any = ["story"]
reblogs = "include"

[[volume]]
id = "main"
title = "The Main Story"
role = "main"
blog = "beta"
tags_any = ["main"]
  [[volume.chapter]]
  group = "Season 1"
  title = "Arc 1"
  start_post = 2001
  [[volume.chapter]]
  group = "Season 1"
  title = "Arc 2"
  start_post = 2021
  [[volume.chapter]]
  group = "Season 2"
  title = "Arc 3"
  start_post = 2041
"""


class FakeTime:
    """A clock that only moves when the code under test sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture()
def server():
    srv = MockTumblr().start()
    build_demo(srv)
    yield srv
    srv.stop()


@pytest.fixture()
def fake_time():
    return FakeTime()


@pytest.fixture()
def session(fake_time):
    return PoliteSession(delay=0.0, sleep=fake_time.sleep, clock=fake_time.clock, max_retries=3)


@pytest.fixture()
def series_path(tmp_path):
    path = tmp_path / "series.toml"
    path.write_text(SERIES_TOML, encoding="utf-8")
    return path


@pytest.fixture()
def series(series_path, server):
    return load_series(series_path, base_template=server.base_template)


@pytest.fixture()
def store(tmp_path):
    s = Store(tmp_path / "library")
    yield s
    s.close()


@pytest.fixture()
def quiet():
    return lambda *args, **kwargs: None
