"""A tiny local HTTP server for provider tests (hand-written replies, no live service)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ripper.net.http import HttpClient, Limits

UA = "The Ripper tests/0 ( https://example.invalid/contact )"


class Server:
    """Serves canned replies. ``routes`` maps a path to a list of replies used in order
    (the last one repeats); a reply is (status, headers, body)."""

    def __init__(self):
        self.routes: dict[str, list] = {}
        self.requests: list[tuple[str, dict]] = []
        self.bodies: list[bytes] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get("Content-Length") or 0)
                outer.bodies.append(self.rfile.read(size))
                self.do_GET()

            def do_GET(self):
                path = self.path.split("?")[0]
                outer.requests.append((self.path, dict(self.headers)))
                replies = outer.routes.get(path)
                if not replies:
                    status, headers, body = 404, {}, b""
                else:
                    status, headers, body = replies[0] if len(replies) == 1 else replies.pop(0)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def json(self, path, data, status=200):
        self.routes[path] = [
            (status, {"Content-Type": "application/json"}, json.dumps(data).encode())
        ]

    def close(self):
        self.httpd.shutdown()


def fast_client(**kw):
    return HttpClient(
        UA,
        default=Limits(min_interval=0, timeout=5, retries=kw.pop("retries", 2)),
        sleep=lambda s: None,
        **kw,
    )
