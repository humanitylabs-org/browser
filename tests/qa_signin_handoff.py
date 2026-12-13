#!/usr/bin/env python3
"""End-to-end check of the sign-in handoff on the real compose file (Docker, stdlib only).

Runs runtipi/docker-compose.yml with a local browser-handoff image and a fixture site whose following
page shows three accounts only to a signed-in browser, then checks, through the app's published port:
the agent gets a handoff link; the viewer, its state and the VNC WebSocket answer through the owner's
gateway only with the link's capability; the owner's sign-in lands in the signed-in browser; Done
revokes the link; read_signed_in_page reads the three accounts; the shared engine (Reader, read_page)
never sees that session; DevTools and MCP stay refused through the gateway.

  HANDOFF_IMAGE=browser-handoff:local python3 tests/qa_signin_handoff.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = os.environ.get("QA_PROJECT", "browser-signin-qa")
PORT = int(os.environ.get("APP_PORT", "18794"))
BASE = "http://127.0.0.1:%d" % PORT
IMAGE = os.environ.get("HANDOFF_IMAGE", "browser-handoff:local")
GATEWAY = {"X-Forwarded-For": "100.64.0.9", "Tailscale-User-Login": "owner@example.com"}
APP_KEY = "f" * 64  # the fixture grant Wizard Social would hold (its App Manager key for `uses: [browser]`)
APP = {"X-Wizard-Grant": APP_KEY}

FIXTURE = r'''
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        signed = "session=owner" in (self.headers.get("Cookie") or "")
        if self.path.startswith("/login?ok=1"):
            self.send_response(302)
            self.send_header("Set-Cookie", "session=owner; Path=/; HttpOnly")
            self.send_header("Location", "/following")
            self.end_headers()
            return
        if self.path.startswith("/following") and signed:
            body = "<title>Following</title><h1>You follow</h1>" + "".join(
                '<a href="/fixture_%s/">@fixture_%s</a>' % (n, n) for n in ("ada", "bo", "cy"))
        else:
            body = "<title>Sign in</title><h1>Sign in to see who you follow</h1><a href='/login?ok=1'>Sign in</a>"
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *a):
        pass
http.server.ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
'''

RESULTS = []


def check(name, ok, detail=None):
    RESULTS.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok or detail is None else "  " + str(detail)[:400]), flush=True)


def compose(*args, **kw):
    return subprocess.run(["docker", "compose", "-p", PROJECT, "-f", "runtipi/docker-compose.yml", "-f", OVERRIDE] + list(args),
                          cwd=ROOT, check=kw.get("check", True), capture_output=True, text=True)


def http(method, path, body=None, headers=None, timeout=60):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers=dict({"Content-Type": "application/json"}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def tool(name, args=None):
    code, raw = http("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": name, "arguments": args or {}}})
    res = json.loads(raw)["result"]
    text = res["content"][0]["text"]
    try:
        return json.loads(text), res.get("isError")
    except ValueError:
        return text, res.get("isError")


def upgrade(path, cookie):
    s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
    s.sendall(("GET %s HTTP/1.1\r\nHost: wizard\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: "
               "dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: binary\r\n"
               "X-Forwarded-For: 100.64.0.9\r\n%s\r\n" % (path, ("Cookie: browser_handoff=%s\r\n" % cookie) if cookie else "")).encode())
    line = s.recv(4096).split(b"\r\n", 1)[0]
    s.close()
    return line


def owner_signs_in():
    """The owner's tap on Sign in, inside the signed-in browser (what they do in the viewer)."""
    code = ("import urllib.request;r=urllib.request.Request('http://127.0.0.1:9222/json/new?http://fixture:8000/login?ok=1',"
            "method='PUT');print(urllib.request.urlopen(r).read()[:80])")
    return compose("exec", "-T", "browser-handoff", "python3", "-c", code, check=False)


def main():
    global OVERRIDE
    tmp = tempfile.mkdtemp(prefix="browser-signin-qa-")
    OVERRIDE = os.path.join(tmp, "override.json")
    import hashlib
    grants = os.path.join(tmp, "grants.json")
    with open(grants, "w") as f:
        json.dump({"incoming": [{"from": "wizard-social", "sha256": hashlib.sha256(APP_KEY.encode()).hexdigest()}]}, f)
    os.chmod(tmp, 0o755)
    os.chmod(grants, 0o644)
    with open(OVERRIDE, "w") as f:
        json.dump({**({"networks": {"default": {"ipam": {"config": [{"subnet": os.environ["QA_SUBNET"]}]}}}}
                      if os.environ.get("QA_SUBNET") else {}),  # when Docker's address pools are used up
                   "services": {
            "browser-handoff": {"image": IMAGE},
            "browser": {"volumes": [grants + ":/wizard/grants.json:ro"]},
            "fixture": {"image": "python:3.12-alpine@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4",
                        "command": ["python", "-c", FIXTURE]},
            # Where the pinned Reader image cannot be pulled (a machine without ghcr access), a stand-in
            # answers Reader's paths; nothing below depends on Reader beyond "still answers".
            **({"browser-reader": {"image": "python:3.12-alpine@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4",
                                   "command": ["python", "-m", "http.server", "8080", "-d", "/tmp"], "volumes": []}}
               if os.environ.get("QA_READER_STUB") else {})}}, f)
    os.environ["APP_PORT"] = str(PORT)
    try:
        up = compose("up", "-d", check=False)
        if up.returncode:
            raise SystemExit("compose up failed: " + up.stderr[-1500:])
        deadline, st = time.time() + 120, None
        while time.time() < deadline:
            try:
                st, _ = tool("handoff_status")
                if isinstance(st, dict) and "engine_active" in st:
                    break
            except Exception:
                pass
            time.sleep(2)
        check("the signed-in browser is up", isinstance(st, dict) and "engine_active" in st, st)

        started, err = tool("start_handoff", {"url": "http://fixture:8000/following", "purpose": "login",
                                              "note": "Sign in to see who you follow", "base_url": BASE})
        check("start_handoff returns a private link for the owner", not err and "#" in (started.get("handoff_url") or ""), started)
        token = started["handoff_url"].split("#", 1)[1]

        code, body = http("GET", "/handoff/", headers=GATEWAY)
        check("the viewer page loads through the owner's gateway", code == 200 and b"<html" in body.lower(), (code, body[:200]))
        code, body = http("GET", "/handoff/state", headers=dict(GATEWAY, Cookie="browser_handoff=" + token))
        check("the link's capability is accepted", code == 200 and json.loads(body).get("authorized") is True, body)
        code, body = http("GET", "/handoff/state", headers=dict(GATEWAY, Cookie="browser_handoff=wrong"))
        check("a wrong capability is not", json.loads(body).get("authorized") is False, body)
        check("the live screen opens with the capability", b" 101 " in upgrade("/handoff/websockify", token) + b" ",
              upgrade("/handoff/websockify", token))
        check("and not without it", b" 401 " in upgrade("/handoff/websockify", None) + b" ")

        signed = owner_signs_in()
        check("the owner signs in inside the signed-in browser", signed.returncode == 0, signed.stderr)
        time.sleep(2)
        code, body = http("POST", "/handoff/done", headers=dict(GATEWAY, Cookie="browser_handoff=" + token))
        check("Done, give it back", code == 200 and json.loads(body).get("owner_done") is True, body)
        st, _ = tool("handoff_status")
        check("the agent sees owner_done", st.get("owner_done") is True and st.get("active") is False, st)
        code, _ = http("GET", "/handoff/state", headers=dict(GATEWAY, Cookie="browser_handoff=" + token))
        check("the link no longer opens the screen", b" 401 " in upgrade("/handoff/websockify", token) + b" ")

        page, err = tool("read_signed_in_page", {"url": "http://fixture:8000/following", "wait_ms": 500})
        handles = sorted({l["text"] for l in (page.get("links") or []) if l["text"].startswith("@")}) if isinstance(page, dict) else []
        check("read_signed_in_page reads the three accounts", handles == ["@fixture_ada", "@fixture_bo", "@fixture_cy"], page)
        again, _ = tool("read_signed_in_page", {"url": "http://fixture:8000/following", "wait_ms": 500})
        check("a second read gives the same three, no more", sorted({l["text"] for l in again.get("links", []) if l["text"].startswith("@")}) == handles, again)
        shared, _ = tool("read_page", {"url": "http://fixture:8000/following", "wait_ms": 500})
        check("the shared browser (read_page, Reader) never sees that session", "Sign in" in (shared.get("title") or ""), shared)

        # The same, started by another Wizard app (Wizard Social's Connect screen) with its grant.
        code, body = http("POST", "/consumer/v1/handoff", {"url": "http://fixture:8000/following", "reason": "Sign in"})
        check("an app without its grant cannot start a sign-in", code == 401, (code, body))
        code, body = http("POST", "/consumer/v1/handoff", {"url": "http://fixture:8000/following"}, headers=dict(GATEWAY, **APP))
        check("nor through the owner's gateway", code == 403, (code, body))
        code, body = http("POST", "/consumer/v1/handoff", {"url": "http://fixture:8000/following", "reason": "Sign in"}, headers=APP)
        link = json.loads(body).get("url") or "" if code == 200 else ""
        check("an app with its grant gets the owner's sign-in link", code == 200 and link.startswith("/browser/handoff/#"), (code, body))
        app_token = link.split("#", 1)[-1]
        code, body = http("GET", "/consumer/v1/handoff", headers=APP)
        check("it sees the sign-in still open", json.loads(body).get("active") is True, body)
        code, body = http("POST", "/handoff/done", headers=dict(GATEWAY, Cookie="browser_handoff=" + app_token))
        code, body = http("GET", "/consumer/v1/handoff", headers=APP)
        check("and then the owner's Done", json.loads(body).get("owner_done") is True, body)
        code, body = http("POST", "/consumer/v1/read", {"url": "http://fixture:8000/following", "wait_ms": 500}, headers=APP)
        names = sorted({l["text"] for l in json.loads(body).get("links", []) if l["text"].startswith("@")}) if code == 200 else []
        check("the app reads the three accounts", names == ["@fixture_ada", "@fixture_bo", "@fixture_cy"], (code, body[:300]))
        code, body = http("POST", "/consumer/v1/read", {"url": "http://browser-reader:8080/"}, headers=APP)
        check("but no site it did not ask the owner to sign in to", code == 403, (code, body))

        for path in ("/json/version", "/json/list"):
            code, _ = http("GET", path, headers=GATEWAY)
            check("DevTools %s is refused through the gateway" % path, code == 403, code)
        code, _ = http("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=GATEWAY)
        check("MCP is refused through the gateway", code == 403, code)
        code, body = http("GET", "/", headers=GATEWAY)
        check("Reader still answers the owner", code == 200, code)
    finally:
        if not os.environ.get("QA_KEEP"):
            compose("down", "-v", "--remove-orphans", check=False)
    failed = [n for n, ok in RESULTS if not ok]
    print("%d checks, %d failed" % (len(RESULTS), len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
