#!/usr/bin/env python3
"""Serve the build output for manual testing.

    python tools/serve.py                 # http://0.0.0.0:12000 serving dist/
    python tools/serve.py --port 12001 --directory dist

Only purpose: hand a browser the generated .epub files (and the preview page) with
sensible content types. Nothing here is needed to build books.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import socketserver
from pathlib import Path
from typing import ClassVar


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map: ClassVar[dict[str, str]] = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".epub": "application/epub+zip",
        ".smil": "application/smil+xml",
        # show source files in the browser instead of downloading them
        ".py": "text/plain; charset=utf-8",
        ".toml": "text/plain; charset=utf-8",
        ".md": "text/plain; charset=utf-8",
        ".json": "text/plain; charset=utf-8",
        ".cfg": "text/plain; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
    }

    def log_message(self, fmt: str, *args) -> None:
        print(f"{self.address_string()} {fmt % args}", flush=True)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=12000)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--directory", default="dist")
    args = parser.parse_args()

    directory = Path(args.directory).resolve()
    if not directory.is_dir():
        parser.error(f"directory not found: {directory} (run `paper2epub build` first)")

    handler = functools.partial(Handler, directory=str(directory))
    with Server((args.bind, args.port), handler) as httpd:
        print(f"serving {directory} on http://{args.bind}:{args.port}", flush=True)
        httpd.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
