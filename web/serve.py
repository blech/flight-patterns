#!/usr/bin/env python3
"""Serve web/ for development, telling the browser not to cache, so edits to app.js show on reload.
Listens on every interface, IPv6 and IPv4, so localhost works whichever it resolves to.

    python3 web/serve.py            # http://localhost:8800
    python3 web/serve.py 9000
"""
import functools
import http.server
import socket
import sys
from pathlib import Path


class NoCache(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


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
