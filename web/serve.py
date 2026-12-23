#!/usr/bin/env python3
"""Serve web/ for development, telling the browser not to cache, so edits to app.js show on reload.
Listens on every interface, IPv6 and IPv4, so localhost works whichever it resolves to.

    python3 web/serve.py            # http://localhost:8800
    python3 web/serve.py 9000
"""
import functools
import json
import http.server
import re
import socket
import sys
from pathlib import Path

# the player's day addresses, /<region>/<date>, are all index.html (as web/_redirects has Netlify do), for every
# region in regions.json; and so are the diversions pages, /diversions/<region>/<date>/<airport>, and the events pages,
# /events/<region>/<date>/<code> (but not /events itself, the table page, nor its files)
REGIONS = json.loads((Path(__file__).resolve().parent / "regions.json").read_text())
ROUTE = re.compile(rf"^(/({'|'.join(map(re.escape, [*REGIONS, 'diversions']))})(/[^?#]*)?"
                   rf"|/events/({'|'.join(map(re.escape, REGIONS))})(/[^?#]*)?)(?:[?#].*)?$")


class NoCache(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_head(self):
        if ROUTE.match(self.path) and not Path(self.translate_path(self.path)).is_file():
            self.path = "/index.html"
        return super().send_head()


class DualStack(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8800
    root = Path(__file__).resolve().parent
    with DualStack(("::", port), functools.partial(NoCache, directory=str(root))) as httpd:
        print(f"serving {root} on http://localhost:{port}", flush=True)
        httpd.serve_forever()
