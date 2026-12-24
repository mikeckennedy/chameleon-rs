#!/usr/bin/env python3
# Copied from chameleon_partials (https://github.com/mikeckennedy/chameleon_partials,
# scripts/serve_docs.py), modified: serves site/ at /docs/chameleon-rs on port 8098.
"""Serve the committed site/ at /docs/chameleon-rs, as nginx does in production, so an asset or link
that breaks only in a subdirectory shows up in the preview. Port 8098, so it can run next to the
chameleon_partials preview (8099).

    venv/bin/python scripts/serve_docs.py   # -> http://127.0.0.1:8098/docs/chameleon-rs/
"""

from __future__ import annotations

import functools
import http.server
import socketserver
from pathlib import Path

PREFIX = '/docs/chameleon-rs'
PORT = 8098
ROOT = Path(__file__).resolve().parent.parent / 'site'


class SiteHandler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        c = path.split('?', 1)[0].split('#', 1)[0]
        if c.startswith(PREFIX):
            path = c[len(PREFIX) :] or '/'
        return super().translate_path(path)

    def send_head(self):
        if self.path in ('/', PREFIX):
            self.send_response(302)
            self.send_header('Location', PREFIX + '/')
            self.end_headers()
            return None
        return super().send_head()


class SiteServer(socketserver.TCPServer):
    allow_reuse_address = True


def main():
    if not ROOT.is_dir():
        raise SystemExit(f'Run build_docs.py first; {ROOT} missing')
    with SiteServer(('127.0.0.1', PORT), functools.partial(SiteHandler, directory=str(ROOT))) as httpd:
        print(f'-> http://127.0.0.1:{PORT}{PREFIX}/  (Ctrl+C to stop)')
        httpd.serve_forever()


if __name__ == '__main__':
    main()
