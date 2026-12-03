"""comicarchiver - personal, offline webcomic archiver for Tumblr-hosted comics.

Builds a local, resumable archive of a comic spread over one or more Tumblr
blogs, puts it into the creator's intended reading order and exports it as
CBZ, PDF and an offline HTML reader, with a manifest of every source.
"""

__version__ = "0.1.0"

# Honest, stable client identification. robots.txt rules are evaluated for
# this token; it is never disguised as a browser or another crawler.
USER_AGENT_TOKEN = "comicarchiver"
DEFAULT_USER_AGENT = (
    f"{USER_AGENT_TOKEN}/{__version__} (personal offline reading archive; non-commercial)"
)
