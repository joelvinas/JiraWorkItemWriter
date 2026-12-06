"""One HTTP path to Jira Cloud, through the Atlassian API gateway.

Ported from the retired JiraFieldChecker. Everything that talks to Jira (field
discovery, setup, creating and editing issues) goes through JiraClient, so the
retry rules and error handling live in one place.

Retry rules
  * 429 means "not processed", so it is retried for any method.
  * 5xx is retried for GET only. Retrying a POST after a 5xx could create a duplicate.
  * Anything else is returned to the caller as a JiraError.

Credentials are never logged, never put in exception messages and never shown in repr.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Callable, Iterator

import requests

from jwi.core.settings import GATEWAY, Credentials

ATTEMPTS = 4
TIMEOUT = 30
MAX_DELAY = 60


class JiraError(Exception):
    """Jira answered with an error status."""

    def __init__(self, method: str, path: str, status: int, detail: str):
        self.method, self.path, self.status, self.detail = method, path, status, detail
        super().__init__(f"{method} {path} -> {status} {detail}".rstrip())

    @property
    def forbidden(self) -> bool:
        return self.status in (401, 403)


def _detail(resp: requests.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        text = resp.text
        if "<html" in text[:500].lower() or text.lstrip().startswith("<!"):
            return "an HTML error page instead of JSON"  # for example when an account is switched off
        return " ".join(text.split())[:200]
    if not isinstance(body, dict):
        return str(body)[:200]
    parts = list(body.get("errorMessages", [])) + [f"{k}: {v}" for k, v in body.get("errors", {}).items()]
    if body.get("message"):  # api.atlassian.com gateway style
        parts.append(str(body["message"]))
    return "; ".join(parts)


class JiraClient:
    def __init__(
        self,
        creds: Credentials,
        gateway: str = GATEWAY,
        trace_path: str | Path | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.role = creds.role
        self._gateway = gateway.rstrip("/")
        self._cloud_id = creds.cloud_id
        self._sleep = sleep
        self.session = requests.Session()
        self.session.auth = creds.auth
        self.session.headers["Accept"] = "application/json"
        self.trace = open(trace_path, "a", encoding="utf-8") if trace_path else None
        # (method, path with numbers replaced by {n}) -> "status message", for calls refused with 401/403
        self.denied: dict[tuple[str, str], str] = {}

    def __repr__(self) -> str:
        return f"JiraClient(role={self.role!r})"

    def close(self) -> None:
        self.session.close()
        if self.trace:
            self.trace.close()

    def __enter__(self) -> "JiraClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ requests
    def url(self, path: str, api: int = 3) -> str:
        return f"{self._gateway}/{self._cloud_id}/rest/api/{api}{path}"

    def _log(self, method: str, path: str, api: int, kw: dict, resp: requests.Response) -> None:
        if not self.trace:
            return
        try:
            body = resp.json() if resp.content else None
        except ValueError:
            body = resp.text[:500]
        self.trace.write(
            json.dumps(
                {"method": method, "api": api, "path": path, "params": kw.get("params"), "body": kw.get("json"),
                 "status": resp.status_code, "response": body}
            )
            + "\n"
        )
        self.trace.flush()  # credentials are never logged

    def request(self, method: str, path: str, api: int = 3, **kw):
        for attempt in range(ATTEMPTS):
            resp = self.session.request(method, self.url(path, api), timeout=TIMEOUT, **kw)
            self._log(method, path, api, kw, resp)
            retryable = resp.status_code == 429 or (method == "GET" and resp.status_code >= 500)
            if retryable and attempt < ATTEMPTS - 1:
                try:
                    delay = float(resp.headers.get("Retry-After") or 2**attempt)
                except ValueError:
                    delay = 2**attempt
                self._sleep(min(delay, MAX_DELAY))
                continue
            break
        if not resp.ok:
            err = JiraError(method, path, resp.status_code, _detail(resp))
            if err.forbidden:
                self.denied[(method, re.sub(r"\d+", "{n}", path))] = f"{resp.status_code} {err.detail}".strip()
            raise err
        return resp.json() if resp.content else None

    def get(self, path: str, api: int = 3, **params):
        return self.request("GET", path, api, params=params)

    def post(self, path: str, body: dict, api: int = 3):
        return self.request("POST", path, api, json=body)

    def put(self, path: str, body: dict, api: int = 3):
        return self.request("PUT", path, api, json=body)

    def paged(self, path: str, keys: tuple[str, ...] = ("values",), api: int = 3, **params) -> Iterator[dict]:
        """Yield every item of a paged endpoint, following startAt / isLast / total."""
        start = 0
        while True:
            data = self.get(path, api=api, startAt=start, maxResults=50, **params)
            items = next((data[k] for k in keys if k in data), [])
            yield from items
            start += len(items)
            if not items or data.get("isLast") is True:
                return
            if "isLast" not in data:
                if "total" in data:  # authoritative: a page can be shorter than asked for and still not be the last
                    if start >= data["total"]:
                        return
                elif len(items) < data.get("maxResults", 50):
                    return

    # ------------------------------------------------------------------ helpers
    def whoami(self) -> str:
        """A one-line description of the authenticated account, or why it could not be read."""
        try:
            me = self.get("/myself")
            return f"{me.get('displayName', '?')} ({me.get('accountType', 'unknown account type')})"
        except JiraError as exc:
            return f"unknown (GET /myself -> {exc.status}; the token may lack the read:jira-user scope)"
