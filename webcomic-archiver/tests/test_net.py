"""The polite client: robots.txt, pacing, walls, retries, resumable transfers."""

import pytest

from comicarchiver import USER_AGENT_TOKEN
from comicarchiver.net import AccessWall, Blocked, NetError, NotFound, PoliteSession, RobotsDisallowed


def test_robots_disallow_is_obeyed_and_never_requested(server, session):
    with pytest.raises(RobotsDisallowed):
        session.get(f"{server.origin}/private/thing")
    with pytest.raises(RobotsDisallowed):
        session.get(f"{server.base('alpha')}/day/2012/01/01")
    assert not server.requests_for("/private") and not server.requests_for("/day/")
    assert session.allowed(f"{server.base('alpha')}/api/read/json")
    assert len(server.requests_for("/robots.txt")) == 1  # fetched once, then cached


def test_client_identifies_itself_honestly(server, session):
    session.get(f"{server.base('alpha')}/").close()
    agents = {headers["user-agent"] for _m, _p, headers in server.log}
    assert len(agents) == 1 and USER_AGENT_TOKEN in agents.pop()
    assert "Mozilla" not in session.user_agent
    # A custom contact note is added to, not substituted for, the identification.
    assert USER_AGENT_TOKEN in PoliteSession(user_agent="me@example.invalid").user_agent


def test_crawl_delay_from_robots_overrides_a_shorter_setting(fake_time):
    from mock_tumblr import MockTumblr, build_demo

    srv = MockTumblr(crawl_delay=3).start()
    build_demo(srv)
    try:
        s = PoliteSession(delay=0.5, sleep=fake_time.sleep, clock=fake_time.clock)
        assert s.crawl_delay(f"{srv.base('alpha')}/") == 3.0
        for _ in range(3):
            s.get(f"{srv.base('alpha')}/").close()
        assert [round(x, 3) for x in fake_time.sleeps] == [3.0, 3.0, 3.0]  # one after robots.txt, then between pages
    finally:
        srv.stop()


def test_unreadable_robots_means_do_not_fetch(server, session):
    server.fail("/robots.txt", "500", times=10)
    with pytest.raises(Blocked):
        session.get(f"{server.base('alpha')}/")
    assert not server.requests_for("/b/alpha")


def test_transient_errors_are_retried_with_backoff(server, session, fake_time):
    server.fail("/b/alpha/page/1", "500", times=2)
    resp = session.get(f"{server.base('alpha')}/page/1")
    assert resp.status_code == 200
    assert fake_time.sleeps[-2:] == [2.0, 4.0]
    server.fail("/b/beta/page/1", "429", times=1)
    assert session.get(f"{server.base('beta')}/page/1").status_code == 200
    server.fail("/b/beta/page/2", "500", times=99)
    with pytest.raises(NetError):
        session.get(f"{server.base('beta')}/page/2")


def test_not_found_and_refusals_are_not_retried(server, session):
    with pytest.raises(NotFound):
        session.get(f"{server.base('alpha')}/post/999999")
    server.fail("/b/alpha/post/1001", "403", times=5)
    with pytest.raises(Blocked):
        session.get(f"{server.base('alpha')}/post/1001")
    assert len(server.requests_for("/post/1001")) == 1


def test_login_and_consent_walls_stop_the_client(session):
    # Decided from the redirect target alone - nothing is requested from the wall.
    with pytest.raises(AccessWall):
        session._check("https://www.tumblr.com/login?redirect_to=%2Fblog", "https://someblog.tumblr.com/")
    with pytest.raises(AccessWall):
        session._check("https://www.tumblr.com/privacy/consent?redirect=x", "https://someblog.tumblr.com/api/read/json")
    with pytest.raises(Blocked):
        session._check("ftp://example.invalid/x", "ftp://example.invalid/x")


def test_redirect_into_a_wall_is_reported_not_followed(server, session, monkeypatch):
    seen = []
    real = session._check

    def spy(url, requested):
        seen.append(url)
        return real(url, requested)

    monkeypatch.setattr(session, "_check", spy)
    server.fail("/b/alpha/page/3", "login")
    # The mock is not on tumblr.com, so the generic rule applies: the hop is vetted
    # (robots for the new origin) before anything is sent to it.
    with pytest.raises(Blocked):
        session.get(f"{server.base('alpha')}/page/3")
    assert seen[-1].startswith("https://www.tumblr.com/login")


def test_download_is_atomic_and_keeps_original_bytes(server, session, tmp_path):
    img = server.image("net test")
    dest = tmp_path / "out" / "page.png"
    result = session.download(img.url(1280), dest)
    assert dest.read_bytes() == img.data(1280) and result.bytes == len(img.data(1280))
    assert not dest.with_name("page.png.part").exists() and not dest.with_name("page.png.part.json").exists()
    accept = server.requests_for(img.path(1280))[0][2]["accept"]
    assert "text/html" not in accept and "webp" not in accept


def test_interrupted_download_resumes_with_a_range_request(server, tmp_path, fake_time):
    img = server.image("resume test", width=300, height=300, noise=True)  # ~270 kB of static
    data = img.data(1280)
    assert len(data) > 100_000
    dest = tmp_path / "page.png"
    server.fail(img.path(1280), "truncate", times=1)
    # No retries: the first attempt dies half-way, like a dropped connection.
    once = PoliteSession(delay=0, sleep=fake_time.sleep, clock=fake_time.clock, max_retries=0)
    with pytest.raises(NetError):
        once.download(img.url(1280), dest)
    part = dest.with_name("page.png.part")
    assert part.exists() and len(data) // 3 < part.stat().st_size < len(data) and not dest.exists()
    kept = part.stat().st_size
    # A later run continues from the bytes already on disk.
    again = PoliteSession(delay=0, sleep=fake_time.sleep, clock=fake_time.clock, max_retries=0)
    result = again.download(img.url(1280), dest)
    assert result.resumed_from == kept and dest.read_bytes() == data and not part.exists()
    last = server.requests_for(img.path(1280))[-1][2]
    assert last["range"] == f"bytes={kept}-" and "if-range" in last


def test_stale_partial_from_another_url_is_discarded(server, session, tmp_path):
    img = server.image("stale test")
    dest = tmp_path / "page.png"
    dest.with_name("page.png.part").write_bytes(b"leftover from something else")
    session.download(img.url(1280), dest)
    assert dest.read_bytes() == img.data(1280)
    assert "range" not in server.requests_for(img.path(1280))[-1][2]


def test_viewer_page_instead_of_image_is_refused(server, session, tmp_path):
    img = server.image("viewer test")
    server.fail(img.path(1280), "html", times=1)
    with pytest.raises(Blocked):
        session.download(img.url(1280), tmp_path / "x.png")
    assert not (tmp_path / "x.png").exists()


def test_missing_robots_file_means_no_restrictions_even_when_answered_with_403(server, session):
    # File-storage hosts answer 403 for any file that does not exist (RFC 9309: 4xx = no rules).
    server.fail("/robots.txt", "403", times=1)
    assert session.allowed(f"{server.origin}/private/thing")
    assert session.describe_robots(f"{server.origin}/x")["robots_txt"] == "none"
