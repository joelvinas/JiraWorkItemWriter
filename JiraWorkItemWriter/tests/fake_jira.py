"""A scriptable fake of the Atlassian gateway, shared by the tests.

Rules are matched on method and on the part of the path after /rest/api/ (for
example "3/field" or "2/issue/TRASH-12"), by prefix. Each rule holds a list of
responses; they are used in order and the last one repeats.

    fake = FakeJira()
    fake.on("GET", "3/field", [(500, None), (200, [...])])
    with fake:
        client = JiraClient(creds, gateway=fake.gateway)
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

CLOUD_ID = "11111111-2222-3333-4444-555555555555"


class FakeJira:
    def __init__(self):
        self.rules: list[dict] = []
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length) if length else b""
                parts = urlsplit(self.path)
                rest = parts.path.split("/rest/api/", 1)[-1]
                record = {
                    "method": self.command,
                    "path": parts.path,
                    "rest": rest,
                    "query": {k: v[0] if len(v) == 1 else v for k, v in parse_qs(parts.query).items()},
                    "auth": self.headers.get("Authorization"),
                    "body": json.loads(raw) if raw else None,
                }
                outer.requests.append(record)
                status, body, headers = outer._reply(self.command, rest, record)
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                if body is None:
                    self.end_headers()
                    return
                data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_header("Content-Type", "text/plain" if isinstance(body, str) else "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _handle

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.gateway = f"http://127.0.0.1:{self.server.server_port}/ex/jira"

    def on(self, method: str, prefix: str, responses) -> "FakeJira":
        """responses: a (status, body[, headers]) tuple, a list of them, or a function(record) -> (status, body)."""
        if callable(responses):
            self.rules.append({"method": method, "prefix": prefix, "fn": responses, "used": 0})
            return self
        if isinstance(responses, tuple):
            responses = [responses]
        self.rules.append({"method": method, "prefix": prefix, "responses": list(responses), "used": 0})
        return self

    def _reply(self, method: str, rest: str, record: dict | None = None):
        for rule in self.rules:
            if rule["method"] == method and rest.startswith(rule["prefix"]):
                rule["used"] += 1
                if "fn" in rule:
                    resp = rule["fn"](record)
                else:
                    resp = rule["responses"][min(rule["used"] - 1, len(rule["responses"]) - 1)]
                return (tuple(resp) + (None,))[:3] if len(resp) == 2 else resp
        return 404, {"errorMessages": [f"fake: no rule for {method} {rest}"], "errors": {}}, None

    def seen(self, method: str | None = None, prefix: str = "") -> list[dict]:
        return [r for r in self.requests if (method is None or r["method"] == method) and r["rest"].startswith(prefix)]

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
