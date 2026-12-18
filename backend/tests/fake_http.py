"""A stand-in for requests.Session: routes (method, path[, DAX]) to canned responses. No network."""
from __future__ import annotations

import json as _json
from collections.abc import Callable
from typing import Any

BASE = "https://api.powerbi.com/v1.0/myorg"


class FakeResponse:
    def __init__(self, status: int = 200, body: Any = None, headers: dict | None = None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.text = body if isinstance(body, str) else _json.dumps(body) if body is not None else ""
        self.content = self.text.encode()

    def json(self) -> Any:
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


def ok(body: Any) -> FakeResponse:
    return FakeResponse(200, body)


def err(status: int, code: str = "", message: str = "", headers: dict | None = None) -> FakeResponse:
    return FakeResponse(status, {"error": {"code": code, "message": message}}, headers)


def rows(*rs: dict) -> FakeResponse:
    """An executeQueries response with one table."""
    return ok({"results": [{"tables": [{"rows": list(rs)}]}]})


Handler = FakeResponse | list[FakeResponse] | Callable[[dict | None], FakeResponse]


class FakeSession:
    def __init__(self, routes: dict[tuple, Handler] | None = None):
        # key: ("GET", "/groups/ws/reports") or ("POST", "/groups/ws/datasets/d1/executeQueries", "EVALUATE ...")
        self.routes = routes or {}
        self.calls: list[dict] = []

    def request(self, method: str, url: str, json: dict | None = None, headers: dict | None = None,
                timeout: float | None = None) -> FakeResponse:
        assert url.startswith(BASE), url
        path = url[len(BASE):]
        self.calls.append({"method": method, "path": path, "json": json, "headers": headers})
        dax = (json or {}).get("queries", [{}])[0].get("query") if json else None
        handler = self.routes.get((method, path, dax)) or self.routes.get((method, path))
        if handler is None:
            return err(404, "NotFound", f"no fake route for {method} {path} {dax or ''}")
        if isinstance(handler, list):
            return handler.pop(0) if len(handler) > 1 else handler[0]
        if callable(handler):
            return handler(json)
        return handler

    def count(self, method: str, path_part: str, dax: str | None = None) -> int:
        return sum(1 for c in self.calls if c["method"] == method and path_part in c["path"]
                   and (dax is None or (c["json"] or {}).get("queries", [{}])[0].get("query") == dax))
