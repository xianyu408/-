from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length)
        try:
            parsed = json.loads(body.decode("utf-8", errors="replace"))
            print(json.dumps(parsed, ensure_ascii=False, indent=2), flush=True)
        except Exception:
            print(repr(body[:2000]), flush=True)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format, *args):  # noqa: A002
        return


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 18080), Handler)
    print("Listening on http://127.0.0.1:18080/callback", flush=True)
    server.serve_forever()
