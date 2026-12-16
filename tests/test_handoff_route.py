"""Routing and handoff-auth rules of the MCP front (stdlib only, no containers)."""
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_front():
    src = (ROOT / "mcp" / "front.py").read_text() + "\n" + (ROOT / "mcp" / "tools.py").read_text()
    ns = {"__name__": "front_under_test"}
    exec(compile(src, "front+tools", "exec"), ns)
    ns["UP_HOST"] = "browser-engine"
    return ns


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.f = load_front()
        self.route = self.f["ROUTE"]
        h = self.f["HANDOFF"]
        h.clear()
        h.update(session_id="ho_test", token="A" * 32, ws_secret="B" * 32, purpose="captcha", note="",
                 tab_id="T1", started_at=time.time(), expires_at=time.time() + 600, base_url=None,
                 opened_at=None, seen_at=None)

    def test_viewer_is_proxied_to_the_separate_handoff_engine(self):
        f = load_front()
        f["HANDOFF_HOST"] = "browser-handoff"
        r = f["ROUTE"]("GET", "/handoff/vnc.html", {})
        self.assertEqual((r[0], r[1]), ("proxy", "browser-handoff"))

    def test_handoff_tools_talk_to_the_handoff_engine(self):
        f = load_front()
        f["HANDOFF_HOST"] = "browser-handoff"
        hosts = []
        from unittest.mock import patch
        with patch.object(f["socket"], "gethostbyname", lambda h: hosts.append(h) or "127.0.0.1"), \
                patch.object(f["urllib"].request, "urlopen", side_effect=OSError("no engine here")):
            with self.assertRaises(OSError):
                f["TOOLS"]["handoff_status"][1]()
            self.assertEqual(set(hosts), {"browser-handoff"})
            hosts.clear()
            f["up_addr"]()
            self.assertEqual(hosts, ["browser-engine"])

    def _grants(self, f):
        import hashlib, json, tempfile
        path = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump({"incoming": [{"from": "wizard-social", "sha256": hashlib.sha256(b"k" * 64).hexdigest()}]}, path)
        path.close()
        f["GRANTS_FILE"] = path.name
        self.addCleanup(__import__("os").unlink, path.name)

    def test_apps_need_their_grant_and_never_come_through_the_gateway(self):
        f = load_front()
        self._grants(f)
        r = f["ROUTE"]("POST", "/consumer/v1/handoff", {"x-wizard-grant": "k" * 64, "x-forwarded-for": "100.64.0.2"})
        self.assertEqual(r[:2], ("respond", 403))
        r = f["ROUTE"]("POST", "/consumer/v1/handoff", {"x-wizard-grant": "k" * 64, "cookie": "a=b"})
        self.assertEqual(r[:2], ("respond", 403))
        r = f["ROUTE"]("POST", "/consumer/v1/handoff", {"x-wizard-grant": "x" * 64})
        self.assertEqual(r[:2], ("respond", 401))
        r = f["ROUTE"]("POST", "/consumer/v1/handoff", {"x-wizard-grant": "k" * 64})
        self.assertEqual(r[0], "body")

    def test_an_app_reads_only_sites_it_asked_the_owner_to_sign_in_to(self):
        f = load_front()
        self._grants(f)
        f["HANDOFF"].clear()
        f["start_handoff"] = lambda **k: {"handoff_path": "/handoff/#t", "handoff_url": "/browser/handoff/#t", "session_id": "s"}
        read = f["ROUTE"]("POST", "/consumer/v1/read", {"x-wizard-grant": "k" * 64})[1]
        self.assertEqual(read(b'{"url": "https://www.instagram.com/me/following/"}')[:2], ("respond", 403))
        start = f["ROUTE"]("POST", "/consumer/v1/handoff", {"x-wizard-grant": "k" * 64})[1]
        r = start(b'{"url": "https://www.instagram.com/accounts/login/", "reason": "Sign in to Instagram"}')
        self.assertEqual((r[1], r[2]["url"]), (200, "/browser/handoff/#t"))
        f["read_signed_in_page"] = lambda url, **k: {"url": url, "links": [], "asked": k}
        self.assertEqual(read(b'{"url": "https://www.instagram.com/me/following/"}')[1], 200)
        self.assertIs(read(b'{"url": "https://www.instagram.com/me/following/", "collect": true}')[2]["asked"]["collect"], True)
        self.assertIs(read(b'{"url": "https://www.instagram.com/me/following/"}')[2]["asked"]["collect"], False)
        self.assertEqual(read(b'{"url": "https://mail.example.com/"}')[1], 403)
        self.assertEqual(read(b'{"url": "file:///etc/passwd"}')[1], 400)

    def test_collect_keeps_links_a_virtual_list_dropped_while_scrolling(self):
        # X's following list keeps only the rows in view (wizard-social#40): collect reads the links at every step.
        f = self.f
        f["HANDOFF"].clear()
        rows = [["https://x.com/a", "https://x.com/b"], ["https://x.com/b", "https://x.com/c"], ["https://x.com/d"]]
        calls = []

        class WS:
            step = 0

            def call(self, method, params):
                expr = params["expression"]
                calls.append(expr)
                if "scrollBy" in expr:
                    WS.step = min(WS.step + 1, len(rows) - 1)
                    return {}
                links = [{"href": h, "text": h[-1]} for h in rows[WS.step]]
                return {"result": {"value": f["json"].dumps({"title": "Following", "url": "u", "text": "t", "links": links})}}
        f["_with_page"] = lambda url, fn, **k: fn(WS())
        page = f["read_signed_in_page"]("https://x.com/me/following", scrolls=2, wait_ms=0, collect=True)
        self.assertEqual([l["href"] for l in page["links"]], ["https://x.com/a", "https://x.com/b", "https://x.com/c", "https://x.com/d"])
        WS.step = 0
        page = f["read_signed_in_page"]("https://x.com/me/following", scrolls=2, wait_ms=0)  # default: as before
        self.assertEqual([l["href"] for l in page["links"]], ["https://x.com/a", "https://x.com/b"])
        self.assertTrue(any("scrollTo(0, 1e9)" in c for c in calls))

    def test_an_app_waits_while_someone_else_hands_off(self):
        f = self.f  # setUp opened an agent's handoff here
        self._grants(f)
        f["start_handoff"] = lambda **k: self.fail("must not replace another handoff")
        start = f["ROUTE"]("POST", "/consumer/v1/handoff", {"x-wizard-grant": "k" * 64})[1]
        self.assertEqual(start(b'{"url": "https://www.tiktok.com/login"}')[1], 409)  # setUp's agent handoff is open

    def test_devtools_passes_through_for_direct_callers(self):
        self.assertIsNone(self.route("GET", "/json/version", {"host": "127.0.0.1:8793"}))
        self.assertIsNone(self.route("GET", "/devtools/browser/x", {"host": "172.18.0.4:9222", "upgrade": "websocket"}))

    def test_devtools_refused_through_any_proxy(self):
        for header in ("x-forwarded-for", "tailscale-user-login", "forwarded", "x-forwarded-host"):
            r = self.route("GET", "/json/version", {"host": "127.0.0.1:8793", header: "x"})
            self.assertEqual((r[0], r[1]), ("respond", 403), header)

    def test_viewer_files_are_public_but_read_only(self):
        r = self.route("GET", "/handoff/client-1.3.0/vnc.html?x=1", {"x-forwarded-for": "100.64.0.2"})
        self.assertEqual(r[0], "proxy")
        self.assertEqual((r[2], r[3]), (self.f["CONTROL_PORT"], "/client-1.3.0/vnc.html"))
        self.assertIn("cookie", r[4])
        self.assertEqual(self.route("POST", "/handoff/index.html", {})[1], 405)
        self.assertEqual(self.route("GET", "/handoff", {})[1], 301)

    def test_stream_and_controls_need_the_capability_cookie(self):
        for path in ("/handoff/websockify", "/handoff/control/scroll?direction=down"):
            self.assertEqual(self.route("GET", path, {})[1], 401)
            self.assertEqual(self.route("GET", path, {"cookie": "browser_handoff=" + "C" * 32})[1], 401)
        ok = {"cookie": "other=1; browser_handoff=" + "A" * 32}
        ws = self.route("GET", "/handoff/websockify", ok)
        self.assertEqual((ws[0], ws[2], ws[3]), ("proxy", self.f["VNC_WS_PORT"], "/websockify"))
        self.assertTrue(ws[5][0].startswith("Authorization: Basic "))
        ctl = self.route("POST", "/handoff/control/scroll?direction=down", ok)
        self.assertEqual(ctl[3], "/control/scroll?direction=down")
        self.assertTrue(self.f["HANDOFF"]["opened_at"])

    def test_expired_handoff_refuses_and_reports_inactive(self):
        self.f["HANDOFF"]["expires_at"] = time.time() - 1
        ok = {"cookie": "browser_handoff=" + "A" * 32}
        self.assertEqual(self.route("GET", "/handoff/websockify", ok)[1], 401)
        self.assertEqual(self.route("GET", "/handoff/state", ok)[2], {"active": False, "authorized": False})

    def test_link_uses_base_url_and_fragment(self):
        h = self.f["HANDOFF"]
        url, path = self.f["_link"](h, "https://box.example.ts.net:8793/handoff/")
        self.assertEqual(path, "/handoff/#" + "A" * 32)
        self.assertEqual(url, "https://box.example.ts.net:8793/handoff/#" + "A" * 32)
        self.assertEqual(self.f["_link"](h, None)[0], "/browser/handoff/#" + "A" * 32)

    def test_existing_tools_still_listed(self):
        names = set(self.f["TOOLS"])
        self.assertTrue({"browser_status", "read_page", "screenshot"} <= names)
        self.assertTrue({"start_handoff", "handoff_status", "end_handoff"} <= names)


class KeepAliveTests(unittest.TestCase):
    """A client reusing a kept-alive socket after a DevTools call must not have its /mcp call sent upstream."""

    def test_second_request_on_socket_never_reaches_upstream(self):
        import asyncio
        f = load_front()
        seen = []

        async def upstream(reader, writer):  # like Chrome: ignores Connection: close, keeps the socket open
            while True:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                except Exception:
                    break
                seen.append(head.split(b"\r\n", 1)[0])
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length:2\r\nContent-Type:application/json\r\n\r\n{}")
                await writer.drain()

        async def run():
            up = await asyncio.start_server(upstream, "127.0.0.1", 0)
            f["UP_HOST"], f["UP_PORT"] = "127.0.0.1", up.sockets[0].getsockname()[1]
            f["ROUTE"] = None
            front = await asyncio.start_server(f["handle"], "127.0.0.1", 0)
            r, w = await asyncio.open_connection("127.0.0.1", front.sockets[0].getsockname()[1])
            w.write(b"GET /json/version HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            w.write(b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\n\r\n{}")
            await w.drain()
            data = await asyncio.wait_for(r.read(), 5)
            up.close()
            front.close()
            return data

        data = asyncio.run(run())
        self.assertIn(b"Connection: close", data)
        self.assertEqual(seen, [b"GET /json/version HTTP/1.1"])


if __name__ == "__main__":
    unittest.main()
