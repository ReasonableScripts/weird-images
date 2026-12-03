"""Try the whole tool without touching any real website.

    python tests/demo.py [folder]        (default: ./demo)

Starts the local stand-in server from ``mock_tumblr.py`` (two made-up blogs
with generated placeholder pages), then runs the real command line against it:
fetch -> download -> check -> build. Open ``<folder>/output/html/index.html``
afterwards to see the offline reader.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from conftest import SERIES_TOML  # noqa: E402
from mock_tumblr import MockTumblr, build_demo  # noqa: E402

from comicarchiver import cli  # noqa: E402


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "demo").resolve()
    root.mkdir(parents=True, exist_ok=True)
    series = root / "series.toml"
    series.write_text(SERIES_TOML, encoding="utf-8")
    server = MockTumblr(crawl_delay=None).start()
    build_demo(server)
    os.environ["COMICARCHIVER_BASE_URL"] = server.base_template
    try:
        common = ["--series", str(series), "--library", str(root / "library"), "--output", str(root / "output"), "--delay", "0"]
        code = cli.main([*common, "--quiet", "run"])
        print()
        cli.main([*common, "status"])
    finally:
        server.stop()
    print(f"\nrequests served by the stand-in server: {len(server.log)}")
    print(f"offline reader: {root / 'output' / 'html' / 'index.html'}")
    return 0 if code in (0, 1) else code


if __name__ == "__main__":
    raise SystemExit(main())
