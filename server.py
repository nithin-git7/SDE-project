"""Local evaluation server. The trusted app supplies identity, never the model."""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

from catalog import Refusal, tools
from service import Service


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Refusal("Duplicate JSON fields are ambiguous.")
    return result


class Handler(BaseHTTPRequestHandler):
    def respond(self, data, status=200):
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/tools":
            self.respond(list(tools.values()))
        else:
            self.respond(
                {"ok": False, "error": {"code": "not_found", "message": "Use GET /tools."}}, 404
            )

    def read_body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 65536:
                raise ValueError
            body = json.loads(self.rfile.read(size).decode(), object_pairs_hook=unique_object)
            json.dumps(body, ensure_ascii=False).encode()
            return body
        except (ValueError, RecursionError):
            raise Refusal("Expected valid UTF-8 JSON up to 64 KiB.") from None

    def do_POST(self):
        try:
            if self.path == "/reset":
                self.server.service.reset()
                data = {}
            elif self.path.startswith("/tools/"):
                data = self.server.service.call(self.path[7:], self.read_body())
            else:
                raise Refusal("Unknown endpoint.", "not_found")
            self.respond({"ok": True, "data": data})
        except Refusal as exc:
            self.respond({"ok": False, "error": exc.error})
        except OSError:
            self.respond(
                {
                    "ok": False,
                    "error": {
                        "code": "invalid_request",
                        "message": "Storage unavailable. Verify state before retrying.",
                    },
                },
                500,
            )


def make_server(port, service):
    server = HTTPServer(("127.0.0.1", port), Handler)
    server.service = service
    return server


if __name__ == "__main__":
    with make_server(int(os.getenv("PORT", "8000")), Service()) as server:
        print(f"Listening on port {server.server_port}", flush=True)
        server.serve_forever()
