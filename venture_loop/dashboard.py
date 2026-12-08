"""Local, read-only HTTP view of the runner's structured snapshots."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

_Snapshot = Mapping[str, Any]
_StatusFn = Callable[[], _Snapshot]
_DetailFn = Callable[[str], _Snapshot | None]

_WEB = Path(__file__).with_name("web")
_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
}
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_JSON = "application/json; charset=utf-8"
_RUN_FIELDS = (
    "id", "campaign_id", "date", "day", "theme", "lane", "status", "current_node",
    "reason", "started_at", "updated_at", "ended_at",
)


def _fields(value: _Snapshot, *names: str) -> dict[str, Any]:
    # Only the public scalar fields travel to the browser. Callbacks supply
    # display-safe summaries; do not pass through arbitrary metadata objects.
    result = {}
    for name in names:
        if name in value and type(value[name]) in (str, int, float, bool, type(None)):
            result[name] = value[name]
    return result


def _lane(value: _Snapshot) -> dict[str, Any]:
    nodes = []
    for item in value.get("nodes", ()):
        node = _fields(item, "id", "label", "kind", "action", "next")
        routes = item.get("routes")
        if isinstance(routes, Mapping):
            node["routes"] = {
                choice: destination for choice, destination in routes.items()
                if isinstance(choice, str) and isinstance(destination, str)
            }
        nodes.append(node)
    return {**_fields(value, "label", "start"), "nodes": nodes}


def _status_view(value: _Snapshot) -> dict[str, Any]:
    return {
        **_fields(value, "schema", "studio", "mode", "timezone", "as_of", "stop", "workflow_hash", "delivery"),
        "schedule": _fields(
            value.get("schedule", {}), "shortlist", "brief", "creation",
            "video_not_before", "shortlist_cutoff",
        ),
        "campaigns": [
            _fields(item, "id", "start", "days", "slug", "name")
            for item in value.get("campaigns", ())
        ],
        "runs": [_fields(item, *_RUN_FIELDS) for item in value.get("runs", ())],
        "graph": {"lanes": {
            name: _lane(lane) for name, lane in value.get("graph", {}).get("lanes", {}).items()
        }},
    }


def _detail_view(value: _Snapshot) -> dict[str, Any]:
    result = {
        "run": _fields(value["run"], *_RUN_FIELDS),
        "lane": _lane(value["lane"]),
        "attempts": [
            _fields(item, "node", "attempt", "status", "started_at", "ended_at", "reason", "summary")
            for item in value.get("attempts", ())
        ],
        "events": [
            _fields(item, "at", "node", "type", "message") for item in value.get("events", ())
        ],
    }
    if isinstance(value.get("package"), Mapping):
        result["package"] = _fields(value["package"], "id", "manifest_sha256")
    return result


def _run_id(path: str) -> str | None:
    prefix = "/api/runs/"
    if not path.startswith(prefix):
        return None
    segment = path[len(prefix):]
    if not segment or "/" in segment or re.search(r"%(?![0-9a-fA-F]{2})", segment):
        return None
    try:
        run_id = unquote(segment, errors="strict")
    except UnicodeError:
        return None
    if not run_id.isprintable() or run_id in (".", "..") or "/" in run_id or "\\" in run_id:
        return None
    return run_id


def make_server(status_fn: _StatusFn, detail_fn: _DetailFn, port: int = 8787) -> ThreadingHTTPServer:
    """Bind IPv4 loopback and return an unstarted server (port 0 is supported)."""
    assets = {
        path: (media_type, (_WEB / name).read_bytes())
        for path, (name, media_type) in _ASSETS.items()
    }

    class DashboardHandler(BaseHTTPRequestHandler):
        timeout = 10  # Bound idle socket reads; callbacks are supplied by the runner.

        def log_message(self, format: str, *args: Any) -> None:
            # Do not log request targets, headers or runner data.
            pass

        def _respond(self, status: int, media_type: str, body: bytes, *, allow_get: bool = False) -> None:
            self.send_response_only(status)
            self.send_header("Date", self.date_time_string())
            self.send_header("Content-Type", media_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")
            if allow_get:
                self.send_header("Allow", "GET")
            try:
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (ConnectionError, TimeoutError):
                # An aborted poll is normal when the operator changes scope.
                pass

        def _error(self, status: HTTPStatus) -> None:
            self._respond(
                status, _JSON, json.dumps({"error": status.phrase}).encode("utf-8"),
                allow_get=status == HTTPStatus.METHOD_NOT_ALLOWED,
            )

        def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
            # Base parser errors must not reflect attacker-provided strings.
            self._error(HTTPStatus(code))

        def parse_request(self) -> bool:
            if not super().parse_request():
                return False
            allowed_names = ("127.0.0.1", "localhost")
            allowed_hosts = (*allowed_names, *(f"{name}:{self.server.server_port}" for name in allowed_names))
            hosts = self.headers.get_all("Host", ())
            if self.headers.defects or len(hosts) != 1 or hosts[0].lower() not in allowed_hosts:
                self._error(HTTPStatus.BAD_REQUEST)
                return False
            if self.command != "GET":
                self._error(HTTPStatus.METHOD_NOT_ALLOWED)
                return False
            if (
                self.request_version == "HTTP/0.9"
                or self.headers.get_all("Content-Length", []) not in ([], ["0"])
                or "Transfer-Encoding" in self.headers
            ):
                self._error(HTTPStatus.BAD_REQUEST)
                return False
            # Reject absolute targets and the leading // normalization in the
            # stdlib parser. Request routing never resolves filesystem paths.
            target = self.requestline.split()[1]
            if not target.startswith("/") or target.startswith("//") or "?" in target or "#" in target:
                self._error(HTTPStatus.NOT_FOUND)
                return False
            return True

        def do_GET(self) -> None:
            if self.path in assets:
                media_type, body = assets[self.path]
                self._respond(HTTPStatus.OK, media_type, body)
                return
            run_id = _run_id(self.path)
            if self.path != "/api/status" and run_id is None:
                self._error(HTTPStatus.NOT_FOUND)
                return
            try:
                if run_id is None:
                    view = _status_view(status_fn())
                else:
                    detail = detail_fn(run_id)
                    view = None if detail is None else _detail_view(detail)
                body = json.dumps(view, ensure_ascii=True, allow_nan=False).encode("utf-8")
            except Exception:
                # Do not expose callback exception messages or tracebacks.
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            if view is None:
                self._error(HTTPStatus.NOT_FOUND)
                return
            self._respond(HTTPStatus.OK, _JSON, body)

    return ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)


def serve(status_fn: _StatusFn, detail_fn: _DetailFn, port: int = 8787) -> None:
    """Print the local URL and serve until interrupted; no runner mutations."""
    try:
        with make_server(status_fn, detail_fn, port) as server:
            print(f"Venture Loop dashboard: http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return
