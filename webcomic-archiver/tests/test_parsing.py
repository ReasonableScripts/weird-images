"""Reading Tumblr's formats: media URLs, the JSON feed, theme HTML, series files."""

from pathlib import Path

import pytest

from comicarchiver import tumblr
from comicarchiver.config import ConfigError, load_series, norm_tag, parse_when, post_id_from

NEW = "https://64.media.tumblr.com/cdad230b44f7ea8a913a2f7153a87c70/14dac0f9d2a4411c-64/s{w}x{h}/{sig}.png"
OLD = "https://66.media.tumblr.com/0123456789abcdef0123456789abcdef/tumblr_m1abcdEFG1qz9x8yo1_{size}.png"


def test_media_key_is_shared_by_every_size_of_one_image():
    a = NEW.format(w=1280, h=1920, sig="aa" * 20)
    b = NEW.format(w=540, h=810, sig="bb" * 20)
    assert tumblr.media_key(a) == tumblr.media_key(b) == "cdad230b44f7ea8a913a2f7153a87c70/14dac0f9d2a4411c-64"
    assert tumblr.media_key(OLD.format(size=500)) == tumblr.media_key(OLD.format(size=1280)) == "tumblr_m1abcdEFG1qz9x8yo1"
    assert tumblr.media_key("https://x/tumblr_inline_abc123_540.gif") == "tumblr_inline_abc123"


def test_candidates_are_ranked_largest_first_and_legacy_names_upgrade():
    urls = [NEW.format(w=540, h=810, sig="b" * 40), NEW.format(w=2048, h=3072, sig="c" * 40), NEW.format(w=1280, h=1920, sig="a" * 40)]
    ranked = tumblr.rank_candidates(urls)
    assert [tumblr.size_hint(u) for u in ranked] == [2048, 1280, 540]
    # Signed new-style URLs must never be rewritten...
    assert tumblr.old_style_largest(urls[0]) is None
    # ...but legacy names have a predictable largest rendition.
    ranked = tumblr.rank_candidates([OLD.format(size=500)])
    assert ranked == [OLD.format(size=1280), OLD.format(size=500)]
    assert tumblr.old_style_largest(OLD.format(size=1280)) is None


def test_inline_images_use_srcset_and_skip_avatars():
    big, small = NEW.format(w=1280, h=1920, sig="a" * 40), NEW.format(w=640, h=960, sig="b" * 40)
    fragment = (
        f'<figure class="tmblr-full" data-orig-height="1800" data-orig-width="1200">'
        f'<img src="{small}" srcset="{small} 640w, {big} 1200w"></figure>'
        '<img src="https://64.media.tumblr.com/avatar_abcdef_64.png">'
        '<img src="https://assets.tumblr.com/images/x.gif">'
        f'<p><img src="{small}"></p>'  # the same picture again
    )
    refs = tumblr.images_from_html(fragment)
    assert len(refs) == 1
    assert refs[0].url == big and (refs[0].width, refs[0].height) == (1200, 1800)
    assert refs[0].candidates == [big, small]


def test_feed_payload_accepts_jsonp_and_plain_json():
    doc = '{"posts-total": 0, "posts": []}'
    assert tumblr.parse_api_payload(f"var tumblr_api_read = {doc};\n")["posts"] == []
    assert tumblr.parse_api_payload(doc)["posts-total"] == 0
    with pytest.raises(Exception):
        tumblr.parse_api_payload("<html>login</html>")


def test_feed_posts_become_records(server):
    posts = {int(p["id"]): tumblr.post_from_api("alpha", p) for p in server.posts("alpha")}
    single, photoset, answer, text, reblog = posts[1001], posts[1002], posts[1003], posts[1004], posts[1005]
    assert single.type == "photo" and len(single.images) == 1 and single.slug == "page-one"
    assert single.images[0].url.endswith("_1280.png") and single.timestamp == 1_330_000_000 + 86400
    assert len(photoset.images) == 3 and len({i.key for i in photoset.images}) == 3
    assert answer.question == "What happens next?" and len(answer.images) == 2
    assert tumblr.size_hint(answer.images[0].url) == 1280 and answer.images[0].width == 1600
    assert text.images == [] and text.title == "Schedule note"
    assert reblog.is_reblog and reblog.reblog_from == "someoneelse"
    assert not single.is_reblog


def test_theme_pages_are_read_without_the_feed(server, session):
    crawler = tumblr.HtmlCrawler(session, "alpha", server.base("alpha"))
    urls = crawler.listing(1)
    assert [tumblr.post_id_from_url(u) for u in urls] == sorted((int(p["id"]) for p in server.posts("alpha")), reverse=True)
    assert crawler.listing(2) == []
    post = crawler.post(f"{server.base('alpha')}/post/1002")
    assert post.post_id == 1002 and post.source == "html"
    assert len(post.images) == 3  # avatars and note icons are ignored
    assert all(tumblr.size_hint(i.url) == 1280 for i in post.images)
    assert post.tags == ["story"] and post.timestamp == 1_330_000_000 + 2 * 86400
    assert crawler.post(f"{server.base('alpha')}/post/1005").is_reblog


def test_series_helpers():
    assert norm_tag("Doctor+Whooves ") == "doctor whooves"
    assert post_id_from("https://x.tumblr.com/post/14549156267/slug") == 14549156267
    assert post_id_from(77) == 77
    assert parse_when("2023-12-20") == 1703030400
    with pytest.raises(ValueError):
        post_id_from("https://x.tumblr.com/about")


def test_bundled_series_file_is_valid():
    series = load_series(Path(__file__).resolve().parent.parent / "series" / "jitterbug_jive.toml")
    assert [v.id for v in series.volumes][:3] == ["lovestruck-derpy", "discord-whooves", "the-time-master"]
    assert [v.role for v in series.volumes][:2] == ["prequel", "main"]
    main = series.volume("discord-whooves")
    assert len(main.chapters) == 26 and len({c.group for c in main.chapters}) == 4
    starts = [c.start_post for c in main.chapters]
    assert starts == sorted(starts) and len(set(starts)) == 26  # arcs are listed in publication order
    assert series.base_url("askdiscordwhooves") == "https://askdiscordwhooves.tumblr.com"
    assert all(v.optional for v in series.volumes[3:])


@pytest.mark.parametrize("bad", [
    '[series]\nid="x"\ntitle="t"\ncreator="c"\n',  # no volumes
    '[series]\nid="x"\ntitle="t"\ncreator="c"\n[[volume]]\nid="v"\ntitle="t"\nblog="https://a.tumblr.com"\n',
    '[series]\nid="x"\ntitle="t"\ncreator="c"\n[[volume]]\nid="v"\ntitle="t"\nblog="a"\ntypo_key=1\n',
    '[series]\nid="x"\ntitle="t"\ncreator="c"\n[[volume]]\nid="v"\ntitle="t"\nblog="a"\norder="explicit"\n',
])
def test_bad_series_files_are_rejected_with_a_reason(tmp_path, bad):
    path = tmp_path / "bad.toml"
    path.write_text(bad)
    with pytest.raises(ConfigError):
        load_series(path)
