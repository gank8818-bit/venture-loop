"""HTTP smoke tests using only synthetic, in-memory runner snapshots."""

from copy import deepcopy
from http.client import HTTPConnection
import json
from threading import Thread
import unittest
from unittest.mock import MagicMock, patch

from venture_loop.dashboard import make_server, serve

_AT = "2027-01-02T09:10:00+08:00"
_ID = "fixture-run-02"
_RUN = {
    "id": _ID, "campaign_id": "fixture-week", "date": "2027-01-02", "day": 2,
    "theme": "Verify the exact candidate", "lane": "creation", "status": "held",
    "current_node": "review", "reason": "Awaiting <test> evidence & review",
    "started_at": _AT, "updated_at": _AT, "ended_at": _AT,
}
_LANE = {
    "label": "Creation", "start": "build", "nodes": [
        {"id": "build", "label": "Build", "kind": "task", "action": "build", "next": "review"},
        {"id": "review", "label": "Review", "kind": "control",
         "routes": {"HOLD": "@held", "REWORK": "build", "PASS": "@succeeded"}},
    ],
}
_STATUS = {
    "schema": "venture-loop/status-v1", "studio": "Venture Loop", "mode": "fixture",
    "timezone": "Asia/Shanghai", "as_of": _AT, "stop": False, "workflow_hash": "a" * 64,
    "schedule": {"shortlist": "21:30", "brief": "06:50", "creation": "07:20",
                 "video_not_before": "09:00", "shortlist_cutoff": "06:35"},
    "campaigns": [{"id": "fixture-week", "start": "2027-01-01", "days": 7,
                   "slug": "sample", "name": "Synthetic Campaign"}],
    "runs": [_RUN], "graph": {"lanes": {"creation": _LANE}},
}
_DETAIL = {
    "run": _RUN, "lane": _LANE,
    "attempts": [{"node": "review", "attempt": 1, "status": "held", "started_at": _AT,
                  "ended_at": _AT, "reason": _RUN["reason"], "summary": "Agent reported a hold"}],
    "events": [{"at": _AT, "node": "review", "type": "held", "message": _RUN["reason"]}],
    "package": {"id": "synthetic-fingerprint", "manifest_sha256": "b" * 64},
}


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.status_calls = 0
        self.detail_ids = []
        self.status_snapshot = deepcopy(_STATUS)
        self.detail_snapshot = deepcopy(_DETAIL)
        self.details_fail = False
        self.server = make_server(self.status, self.detail, port=0)
        self.addCleanup(self.server.server_close)
        self.worker = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.worker.start()
        self.addCleanup(self.worker.join, 2)
        self.addCleanup(self.server.shutdown)

    def status(self):
        self.status_calls += 1
        return self.status_snapshot

    def detail(self, run_id):
        self.detail_ids.append(run_id)
        if self.details_fail:
            raise RuntimeError("private exception text and /private/logs")
        return self.detail_snapshot if run_id in (_ID, "run example ü") else None

    def request(self, path, method="GET", *, hosts=None, headers=()):
        host, port = self.server.server_address
        client = HTTPConnection(host, port, timeout=3)
        try:
            client.putrequest(method, path, skip_host=True)
            for value in (f"127.0.0.1:{port}",) if hosts is None else hosts:
                client.putheader("Host", value)
            for name, value in headers:
                client.putheader(name, value)
            client.endheaders()
            response = client.getresponse()
            return response.status, response.headers, response.read()
        finally:
            client.close()

    def assert_no_store(self, headers):
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cross-Origin-Resource-Policy"], "same-origin")
        self.assertIsNone(headers["Access-Control-Allow-Origin"])

    def test_loopback_and_fixed_assets(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path, mime, marker in [
            ("/", "text/html", b"Operations desk"),
            ("/dashboard.css", "text/css", b".step"),
            ("/dashboard.js", "text/javascript", b"/api/status"),
        ]:
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get_content_type(), mime)
                self.assertIn(marker, body)
                self.assert_no_store(headers)
                csp = headers["Content-Security-Policy"]
                self.assertIn("default-src 'none'", csp)
                self.assertIn("script-src 'self'", csp)
                self.assertIn("style-src 'self'", csp)
                self.assertIn("connect-src 'self'", csp)
                self.assertIn("frame-ancestors 'none'", csp)
                self.assertNotIn("'unsafe-inline'", csp)
                self.assertNotIn("'unsafe-eval'", csp)
        self.assertEqual(self.detail_ids, [])
        self.assertEqual(self.status_calls, 0)

    def test_status_is_fresh_and_omits_nonpublic_fields(self):
        self.status_snapshot["env"] = "private env value"
        self.status_snapshot["campaigns"][0]["workflow_source"] = "private configured graph"
        self.status_snapshot["runs"][0]["log"] = "private raw log"
        nodes = self.status_snapshot["graph"]["lanes"]["creation"]["nodes"]
        nodes[0]["instruction"] = "private graph instruction"
        code, headers, body = self.request("/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assert_no_store(headers)
        self.assertEqual(json.loads(body), _STATUS)
        self.status_snapshot["workflow_hash"] = "c" * 64
        nodes[0]["label"] = "Updated display label"
        _, headers, body = self.request("/api/status", headers=(("If-None-Match", '"any-stale-value"'),))
        self.assert_no_store(headers)
        current = json.loads(body)
        self.assertEqual(current["workflow_hash"], "c" * 64)
        self.assertEqual(current["graph"]["lanes"]["creation"]["nodes"][0]["label"], "Updated display label")
        self.assertEqual(self.status_calls, 2)

    def test_detail_only_returns_public_metadata_and_decodes_id(self):
        self.detail_snapshot["attempts"][0]["output"] = {"raw": "private output"}
        self.detail_snapshot["events"][0]["raw"] = "private raw event"
        self.detail_snapshot["package"]["artifact_path"] = "/private/installer"
        code, headers, body = self.request(f"/api/runs/{_ID}")
        self.assertEqual(code, 200)
        self.assert_no_store(headers)
        self.assertEqual(json.loads(body), _DETAIL)
        code, _, _ = self.request("/api/runs/run%20example%20%C3%BC")
        self.assertEqual(code, 200)
        self.assertEqual(self.detail_ids, [_ID, "run example ü"])

    def test_unknown_run_and_callback_failure_are_generic(self):
        code, headers, body = self.request("/api/runs/no-such-run")
        self.assertEqual(code, 404)
        self.assert_no_store(headers)
        self.assertEqual(json.loads(body), {"error": "Not Found"})
        self.details_fail = True
        code, headers, body = self.request(f"/api/runs/{_ID}")
        self.assertEqual(code, 500)
        self.assert_no_store(headers)
        self.assertEqual(json.loads(body), {"error": "Internal Server Error"})

    def test_empty_status_is_available(self):
        self.status_snapshot.update(mode=None, campaigns=[], runs=[])
        code, _, body = self.request("/api/status")
        self.assertEqual(code, 200)
        value = json.loads(body)
        self.assertIsNone(value["mode"])
        self.assertEqual(value["campaigns"], [])
        self.assertEqual(value["runs"], [])
        self.assertEqual(value["graph"], _STATUS["graph"])

    def test_strict_host(self):
        port = self.server.server_port
        for host in ("localhost", f"LOCALHOST:{port}", "127.0.0.1", f"127.0.0.1:{port}"):
            with self.subTest(host=host):
                self.assertEqual(self.request("/api/status", hosts=(host,))[0], 200)
        for hosts in ((), ("example.test",), ("localhost.example.test",), ("127.0.0.1.evil.test",),
                      ("localhost.",), ("localhost:0",), ("localhost, localhost",),
                      ("localhost", "localhost"), ("[::1]",)):
            with self.subTest(hosts=hosts):
                code, headers, _ = self.request("/api/status", hosts=hosts)
                self.assertEqual(code, 400)
                self.assert_no_store(headers)
        self.assertEqual(self.status_calls, 4)

    def test_non_get_never_calls_runner(self):
        for method in ("POST", "HEAD", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "UNSUPPORTED"):
            with self.subTest(method=method):
                code, headers, _ = self.request("/api/status", method)
                self.assertEqual(code, 405)
                self.assertEqual(headers["Allow"], "GET")
        for headers in ((('Content-Length', '1'),), (('Transfer-Encoding', 'chunked'),)):
            self.assertEqual(self.request("/api/status", headers=headers)[0], 400)
        self.assertEqual(self.status_calls, 0)
        self.assertEqual(self.detail_ids, [])

    def test_unlisted_paths_are_not_served(self):
        for path in ("/env", "/artifacts/installer", "/logs", "/dashboard.py", "/ux-brief.json",
                     "/index.html", "/api/status?raw=1", "//api/status", "http://localhost/api/status",
                     "/api/runs/", "/api/runs/run/more", "/api/runs/..", "/api/runs/%2e%2e",
                     "/api/runs/run%2fmore", "/api/runs/run%5cmore", "/api/runs/run%00more",
                     "/api/runs/run%GG", "/api/runs/run%ff"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.status_calls, 0)
        self.assertEqual(self.detail_ids, [])


class ServeTests(unittest.TestCase):
    def test_serve_prints_bound_url_and_returns_on_interrupt(self):
        server = MagicMock()
        server.__enter__.return_value = server
        server.server_port = 54321
        server.serve_forever.side_effect = KeyboardInterrupt
        status_cb = lambda: _STATUS
        detail_cb = lambda _: _DETAIL
        with patch("venture_loop.dashboard.make_server", return_value=server) as factory:
            with patch("builtins.print") as output:
                self.assertIsNone(serve(status_cb, detail_cb, 0))
        factory.assert_called_once_with(status_cb, detail_cb, 0)
        output.assert_called_once_with("Venture Loop dashboard: http://127.0.0.1:54321", flush=True)
        server.__exit__.assert_called_once()


if __name__ == "__main__":
    unittest.main()
