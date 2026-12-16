def _reading_list(method="GET", data=None):
    host = os.environ.get("READER_HOST", "browser-reader")
    port = int(os.environ.get("READER_PORT", "8080"))
    body = None if data is None else json.dumps(data).encode()
    request = urllib.request.Request("http://%s:%d/api/list" % (host, port), data=body,
                                     method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


@tool("reading_list_add", "Save a public article to the owner's Reading list. Fetches fresh safe Reader metadata, deduplicates the canonical address and stores no article body or cookies.",
      {"url": {"type": "string"}}, ["url"])
def reading_list_add(url):
    return _reading_list("POST", {"url": url})


@tool("reading_list_list", "List the owner's saved article metadata, newest first, including read status. Does not fetch article bodies.")
def reading_list_list():
    return _reading_list()


PAGE_TEXT_MAX = 100000


def _devtools(path, method="GET"):
    _, raw = http(method, path, timeout=30)
    return json.loads(raw) if raw else {}


class _WS:
    """Minimal WebSocket client for one Chrome DevTools target (text frames only)."""

    def __init__(self, url):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((up_addr(), UP_PORT), timeout=60)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n") % (u.path, up_addr(), UP_PORT, key)
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("DevTools closed the connection")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("DevTools refused the WebSocket")
        self.buf = head.split(b"\r\n\r\n", 1)[1]
        self.n = 0

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                raise ConnectionError("DevTools closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                                (bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n)))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        msg = b""
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)
            op = b1 & 0x0F
            if op == 8:
                raise ConnectionError("DevTools closed the WebSocket")
            if op in (0, 1):
                msg += payload
                if b1 & 0x80:
                    return json.loads(msg)

    def call(self, method, params=None):
        self.n += 1
        self.send({"id": self.n, "method": method, "params": params or {}})
        while True:
            m = self.recv()
            if m.get("id") == self.n:
                if "error" in m:
                    raise RuntimeError(m["error"].get("message"))
                return m.get("result") or {}

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _check_url(url):
    if urllib.parse.urlparse(str(url)).scheme not in ("http", "https"):
        raise ValueError("only http(s) URLs")
    return str(url)


def _with_page(url, fn, width=1280, height=800, wait_ms=1500):
    target = _devtools("/json/new?" + urllib.parse.quote(_check_url(url), safe=""), "PUT")
    ws = _WS(target["webSocketDebuggerUrl"])
    try:
        ws.call("Emulation.setDeviceMetricsOverride", {"width": int(width), "height": int(height), "deviceScaleFactor": 1, "mobile": False})
        ws.call("Page.enable")
        ws.call("Page.navigate", {"url": url})
        deadline = time.time() + 30
        while time.time() < deadline:
            state = ws.call("Runtime.evaluate", {"expression": "document.readyState", "returnByValue": True})
            if state.get("result", {}).get("value") == "complete":
                break
            time.sleep(0.25)
        time.sleep(max(0, min(int(wait_ms), 10000)) / 1000)
        return fn(ws)
    finally:
        ws.close()
        try:
            _devtools("/json/close/" + target["id"])
        except Exception:
            pass


@tool("browser_status", "Check the shared Browser is up: Chromium version, open tabs, the DevTools address other apps use, and any open human handoff.")
def browser_status():
    v = _devtools("/json/version")
    tabs = [{"id": t.get("id"), "url": t.get("url"), "title": t.get("title")} for t in _devtools("/json/list") if t.get("type") == "page"]
    return {"ok": True, "browser": v.get("Browser"), "tabs": tabs,
            "devtools_for_apps": "http://browser:9222 (Puppeteer/Playwright connect over the Runtipi network)",
            "handoff": _handoff_public()}


@tool("read_page", "Open a URL in the shared headless browser (JavaScript runs) and return the page title and visible text.",
      {"url": {"type": "string"}, "wait_ms": {"type": "integer", "description": "Extra wait after load, max 10000 (default 1500)"}},
      ["url"])
def read_page(url, wait_ms=1500):
    def get(ws):
        r = ws.call("Runtime.evaluate", {"expression": "JSON.stringify({title: document.title, url: location.href, text: document.body ? document.body.innerText : ''})",
                                         "returnByValue": True})
        d = json.loads(r.get("result", {}).get("value") or "{}")
        d["text"] = (d.get("text") or "")[:PAGE_TEXT_MAX]
        return d
    return _with_page(url, get, wait_ms=wait_ms)


@tool("screenshot", "Open a URL in the shared headless browser and return a PNG screenshot.",
      {"url": {"type": "string"}, "width": {"type": "integer", "description": "Viewport width, default 1280"},
       "height": {"type": "integer", "description": "Viewport height, default 800"},
       "full_page": {"type": "boolean", "description": "Capture the whole page, not just the viewport"},
       "wait_ms": {"type": "integer", "description": "Extra wait after load, max 10000 (default 1500)"}},
      ["url"])
def screenshot(url, width=1280, height=800, full_page=False, wait_ms=1500):
    width, height = max(200, min(int(width), 3840)), max(200, min(int(height), 4000))

    def shot(ws):
        r = ws.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": bool(full_page)})
        return {"_content": [{"type": "image", "data": r["data"], "mimeType": "image/png"},
                             {"type": "text", "text": "Screenshot of %s (%dx%d%s)" % (url, width, height, ", full page" if full_page else "")}]}
    return _with_page(url, shot, width, height, wait_ms)



# ---- human handoff: the owner takes over this same live browser from a phone ----

import hmac
import secrets
import threading

CONTROL_PORT = int(os.environ.get("ENGINE_CONTROL_PORT", "6081"))
VNC_WS_PORT = int(os.environ.get("ENGINE_VNC_WS_PORT", "6080"))
PUBLIC_URL = os.environ.get("BROWSER_PUBLIC_URL", "").strip().rstrip("/") or "/browser"
HANDOFF_PREFIX = "/handoff"
COOKIE = "browser_handoff"
PURPOSES = ("captcha", "login", "otp", "consent", "payment", "verification", "other")
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip", "via",
                 "tailscale-user-login", "tailscale-user-name", "tailscale-headers-info")
HANDOFF = {}
HANDOFF_LOCK = threading.Lock()
_ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _secret(n):
    return "".join(secrets.choice(_ALNUM) for _ in range(n))


# The handoff runs in its own headful Chromium (browser-handoff), never in the shared engine Reader and
# agents use, so an owner's signed-in session stays apart from everything else.
HANDOFF_HOST = os.environ.get("HANDOFF_HOST", "").strip() or UP_HOST


def _on_handoff(fn):
    def call(*a, **k):
        token = ENGINE_HOST.set(HANDOFF_HOST)
        try:
            return fn(*a, **k)
        finally:
            ENGINE_HOST.reset(token)
    call.__name__ = fn.__name__
    return call


def _engine(method, path, obj=None, timeout=30):
    token = ENGINE_HOST.set(HANDOFF_HOST)  # the control port lives on the handoff engine only
    try:
        url = "http://%s:%d%s" % (up_addr(), CONTROL_PORT, path)
    finally:
        ENGINE_HOST.reset(token)
    data = None if obj is None else json.dumps(obj).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}").get("error")
        except ValueError:
            detail = None
        raise RuntimeError("browser engine: %s" % (detail or e.code))


def _active():
    """The current handoff, or {} once it has expired or the engine has dropped it."""
    h = HANDOFF
    if not h or h.get("owner_done") or time.time() >= h["expires_at"]:
        return {}
    return h


def _link(h, base_url=None):
    base = (base_url or PUBLIC_URL).strip().rstrip("/")
    if base.endswith(HANDOFF_PREFIX):
        base = base[: -len(HANDOFF_PREFIX)]
    path = HANDOFF_PREFIX + "/#" + h["token"]
    return (base + path) if base else None, path


def _handoff_public(h=None, include_link=False):
    h = h if h is not None else HANDOFF
    if not h:
        return {"active": False}
    out = {"active": bool(_active()), "owner_done": bool(h.get("owner_done")),
           "completed_at": h.get("completed_at"), "session_id": h["session_id"], "purpose": h["purpose"], "note": h["note"],
           "tab_id": h["tab_id"], "started_at": int(h["started_at"]), "expires_at": int(h["expires_at"]),
           "expires_in_s": max(0, int(h["expires_at"] - time.time())),
           "owner_opened": bool(h.get("opened_at")), "owner_last_seen_s_ago":
               int(time.time() - h["seen_at"]) if h.get("seen_at") else None}
    if include_link:
        url, path = _link(h, h.get("base_url"))
        out["handoff_url"] = url
        out["handoff_path"] = path
    return out


def _page_tabs():
    return [t for t in _devtools("/json/list") if t.get("type") == "page"]


def _tab_summary(tab_id):
    for t in _page_tabs():
        if t.get("id") == tab_id:
            return {"id": tab_id, "url": t.get("url"), "title": t.get("title")}
    return None


@tool("start_handoff",
      "Hand the signed-in browser (its own Chromium, apart from Reader and read_page) to the owner on their phone for a step only a human should do (CAPTCHA, one-time code, "
      "login, consent, payment, identity check). Optionally opens a URL first. Returns a private link to send the owner; "
      "the agent keeps the same tabs, cookies and session and resumes after the owner says done. Calling it again while a "
      "handoff is open returns the same link (pass replace=true for a fresh link).",
      {"url": {"type": "string", "description": "http(s) page to open in a new focused tab first (optional)"},
       "tab_id": {"type": "string", "description": "Existing tab to show the owner instead (from browser_status)"},
       "purpose": {"type": "string", "enum": list(PURPOSES), "description": "Why the human is needed (default other)"},
       "note": {"type": "string", "description": "One short line shown in status, e.g. 'Solve the CAPTCHA on the signup form'"},
       "ttl_s": {"type": "integer", "description": "Link lifetime in seconds, 60-3600 (default 900)"},
       "base_url": {"type": "string", "description": "Owner-reachable address of this Browser app (its view url, e.g. "
                                                     "https://box.tailnet.ts.net:8793); defaults to BROWSER_PUBLIC_URL"},
       "replace": {"type": "boolean", "description": "Revoke an open handoff and issue a new link"}})
@_on_handoff
def start_handoff(url=None, tab_id=None, purpose="other", note="", ttl_s=900, base_url=None, replace=False):
    purpose = purpose if purpose in PURPOSES else "other"
    ttl = max(60, min(int(ttl_s or 900), 3600))
    if base_url and urllib.parse.urlparse(str(base_url)).scheme not in ("http", "https"):
        raise ValueError("base_url must be an http(s) address")
    with HANDOFF_LOCK:
        h = _active()
        engine_state = _engine("GET", "/session")
        if h and engine_state.get("active") and not replace:
            if base_url:
                h["base_url"] = base_url
            return {"ok": True, "reused": True, **_handoff_public(h, include_link=True),
                    "tab": _tab_summary(h["tab_id"]), "send_to_owner": _owner_message(h)}
        if url:
            tab = _devtools("/json/new?" + urllib.parse.quote(_check_url(url), safe=""), "PUT")
            tab_id = tab["id"]
            old = HANDOFF.get("tab_id")
            if old and old != tab_id:  # a new sign-in replaces the last one's tab, so the owner's tab strip stays short
                try:
                    _devtools("/json/close/" + old)
                except Exception:
                    pass
        elif tab_id:
            if not _tab_summary(tab_id):
                raise ValueError("no open tab with id %s" % tab_id)
        else:
            tabs = _page_tabs()
            if not tabs:
                tab_id = _devtools("/json/new?about:blank", "PUT")["id"]
            else:
                tab_id = tabs[0]["id"]
        http("GET", "/json/activate/" + tab_id, timeout=10)  # plain-text reply, not JSON
        token, ws_secret = _secret(32), _secret(32)
        _engine("POST", "/session", {"password": token[:8], "ws_secret": ws_secret, "ttl": ttl})
        now = time.time()
        HANDOFF.clear()
        HANDOFF.update(session_id="ho_" + _secret(10), token=token, ws_secret=ws_secret, purpose=purpose,
                       note=str(note or "")[:200], tab_id=tab_id, started_at=now, expires_at=now + ttl,
                       base_url=base_url, opened_at=None, seen_at=None)
        h = HANDOFF
        out = {"ok": True, "reused": False, **_handoff_public(h, include_link=True), "tab": _tab_summary(tab_id),
               "send_to_owner": _owner_message(h)}
        if not out["handoff_url"]:
            out["warning"] = ("No owner-reachable address is configured. Prefix handoff_path with the Browser app's "
                              "view address (wizard apps list --json: view.url, without /handoff/) or pass base_url.")
        return out


def _owner_message(h):
    url, path = _link(h, h.get("base_url"))
    what = {"captcha": "solve a CAPTCHA", "login": "sign in", "otp": "enter a one-time code", "consent": "approve a consent step",
            "payment": "confirm a payment", "verification": "verify your identity"}.get(h["purpose"], "finish a step")
    return "I need you to %s in my browser%s: %s  Tap ‘Done, give it back’ when finished." % (
        what, (" (" + h["note"] + ")") if h["note"] else "", url or path)


@tool("handoff_status",
      "Is a human handoff open, has the owner opened the link, how long until it expires, and which page the shared tab is on now.")
@_on_handoff
def handoff_status():
    h = HANDOFF
    engine_state = _engine("GET", "/session")
    out = _handoff_public(h)
    out["engine_active"] = bool(engine_state.get("active"))
    if h:
        out["tab"] = _tab_summary(h["tab_id"])
        if not engine_state.get("active") and not h.get("owner_done"):
            out["active"] = False
            out["detail"] = "the viewer stopped (expired or the engine restarted); start a new handoff if still needed"
    return out


@tool("end_handoff",
      "End the human handoff: revoke the link and stop the viewer. The browser, its tabs and the session stay as they are, so the agent resumes where the owner left off.")
@_on_handoff
def end_handoff():
    with HANDOFF_LOCK:
        had = bool(HANDOFF)
        tab = HANDOFF.get("tab_id")
        HANDOFF.clear()
        r = _engine("DELETE", "/session")
    return {"ok": True, "ended": had or bool(r.get("stopped")), "tab": _tab_summary(tab) if tab else None}


SIGNED_IN_LINKS_MAX = 2000


@tool("read_signed_in_page",
      "Read a page in the signed-in browser, where the owner signed in during a handoff (for example their own "
      "Instagram, TikTok or Reddit following/subscriptions page). Read-only: it opens the page, optionally scrolls to "
      "load more, and returns the title, visible text and links. It never clicks, types, follows, likes or posts.",
      {"url": {"type": "string"},
       "scrolls": {"type": "integer", "description": "Scroll to the bottom this many times to load more, 0-40 (default 0)"},
       "wait_ms": {"type": "integer", "description": "Extra wait after load and after each scroll, max 10000 (default 1500)"},
       "collect": {"type": "boolean", "description": "Scroll one screen per step and keep the links seen at every step, for lists "
                   "that drop rows scrolled out of view (X's following list and timelines). Default false"}},
      ["url"])
@_on_handoff
def read_signed_in_page(url, scrolls=0, wait_ms=1500, collect=False):
    h = _active()
    if h and h.get("seen_at") and time.time() - h["seen_at"] < 60:
        raise RuntimeError("the owner is using the signed-in browser right now; try again after they tap Done")
    wait = max(0, min(int(wait_ms), 10000)) / 1000
    scrolls = max(0, min(int(scrolls or 0), 40))

    def snapshot(ws):
        r = ws.call("Runtime.evaluate", {"expression": "JSON.stringify({title: document.title, url: location.href, "
                                         "text: document.body ? document.body.innerText : '', links: Array.from(document.links)"
                                         ".slice(0, %d).map(a => ({href: a.href, text: (a.innerText || '').trim().slice(0, 120)}))})" % SIGNED_IN_LINKS_MAX,
                                         "returnByValue": True})
        return json.loads(r.get("result", {}).get("value") or "{}")

    def get(ws):
        seen = {}  # collect: every link seen on the way down, in page order (a virtual list keeps only the rows in view)
        for _ in range(scrolls):
            if collect:
                for link in snapshot(ws).get("links") or []:
                    seen.setdefault(link.get("href"), link)
                ws.call("Runtime.evaluate", {"expression": "(document.scrollingElement||document.body).scrollBy(0, Math.round(innerHeight*0.8))"})
            else:
                ws.call("Runtime.evaluate", {"expression": "(document.scrollingElement||document.body).scrollTo(0, 1e9);"
                                             "document.querySelectorAll('[role=dialog] *').forEach(e=>{if(e.scrollHeight>e.clientHeight+20)e.scrollTop=1e9})"})
            time.sleep(wait)
        d = snapshot(ws)
        if collect:
            for link in d.get("links") or []:
                seen.setdefault(link.get("href"), link)
            d["links"] = list(seen.values())[:SIGNED_IN_LINKS_MAX]
        d["text"] = (d.get("text") or "")[:PAGE_TEXT_MAX]
        return d
    return _with_page(url, get, width=500, height=900, wait_ms=wait_ms)


def _cookie_token(headers):
    for part in headers.get("cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return ""


def _authorized(headers):
    h = _active()
    return bool(h) and hmac.compare_digest(_cookie_token(headers).encode(), h["token"].encode())


# ---- the same handoff for other Wizard apps (Wizard Social's Connect screen) ----
# An app that `uses: [browser]` calls these on the app network with its App Manager grant (X-Wizard-Grant, hashed in
# /wizard/grants.json `incoming`). It may only open a sign-in on a site and later read pages on that same site.
CONSUMER = "/consumer/v1/"
GRANTS_FILE = os.environ.get("WIZARD_GRANTS_FILE", "/wizard/grants.json")
CONSUMER_SITES = {}  # caller app id -> sites it asked the owner to sign in to


def _grant_caller(token):
    if not token or len(token) > 256:
        return None
    try:
        with open(GRANTS_FILE, "rb") as f:
            doc = json.loads(f.read(256 * 1024))
    except (OSError, ValueError):
        return None
    import hashlib
    digest = hashlib.sha256(token.encode()).hexdigest()
    for row in (doc.get("incoming") if isinstance(doc, dict) else None) or []:
        if isinstance(row, dict) and hmac.compare_digest(str(row.get("sha256", "")), digest) \
                and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}", str(row.get("from", ""))):
            return row["from"]
    return None


def _site(url):
    host = (urllib.parse.urlparse(str(url)).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _json_body(body):
    try:
        d = json.loads(body or b"{}")
    except ValueError:
        raise ValueError("send JSON")
    if not isinstance(d, dict):
        raise ValueError("send a JSON object")
    return d


def _consumer_start(caller, body):
    try:
        d = _json_body(body)
        url = _check_url(d.get("url") or "")
    except ValueError as e:
        return ("respond", 400, {"error": str(e)}, "")
    reason = str(d.get("reason") or "Sign in")[:160]
    with HANDOFF_LOCK:
        busy = bool(_active()) and HANDOFF.get("caller") != caller  # someone else's handoff (the agent's, another app's)
    if busy:
        return ("respond", 409, {"error": "The owner is in another sign-in right now. Try again in a few minutes."}, "")
    out = start_handoff(url=url, purpose="login", note=reason, replace=True)
    HANDOFF["caller"] = caller
    CONSUMER_SITES.setdefault(caller, set()).add(_site(url))
    return ("respond", 200, {"url": out.get("handoff_url") or out.get("handoff_path"), "path": out.get("handoff_path"),
                             "expires_in_s": out.get("expires_in_s"), "session_id": out.get("session_id")}, "")


def _consumer_read(caller, body):
    try:
        d = _json_body(body)
        url = _check_url(d.get("url") or "")
    except ValueError as e:
        return ("respond", 400, {"error": str(e)}, "")
    site = _site(url)
    if site not in CONSUMER_SITES.get(caller, ()):
        return ("respond", 403, {"error": "Ask the owner to sign in to %s first (POST %shandoff)." % (site, CONSUMER)}, "")
    try:
        page = read_signed_in_page(url, scrolls=d.get("scrolls") or 0, wait_ms=d.get("wait_ms") or 1500,
                                  collect=d.get("collect") is True)
    except (RuntimeError, ValueError, OSError) as e:
        return ("respond", 409, {"error": str(e)}, "")
    return ("respond", 200, page, "")


def _consumer(method, path, headers):
    if any(k in PROXY_HEADERS or k.startswith(("x-forwarded-", "tailscale-user-")) or
           k in ("origin", "cookie", "authorization", "sec-fetch-site", "x-wizard-origin") for k in headers):
        return ("respond", 403, {"error": "only Wizard apps on this box, with their App Manager grant"}, "")
    caller = _grant_caller(headers.get("x-wizard-grant", ""))
    if not caller:
        return ("respond", 401, {"error": "a Wizard app grant (X-Wizard-Grant) is required"}, "")
    if path == CONSUMER + "handoff" and method == "GET":
        h = HANDOFF if HANDOFF.get("caller") == caller else {}
        return ("respond", 200, {"active": bool(h) and bool(_active()), "owner_opened": bool(h.get("opened_at")),
                                 "owner_done": bool(h.get("owner_done")), "session_id": h.get("session_id")}, "")
    if path == CONSUMER + "handoff" and method == "POST":
        return ("body", lambda b: _consumer_start(caller, b))
    if path == CONSUMER + "read" and method == "POST":
        return ("body", lambda b: _consumer_read(caller, b))
    return ("respond", 404, {"error": "not found"}, "")


def route(method, target, headers):
    """Handoff viewer under /handoff/, the apps' /consumer/v1/, DevTools for direct callers only, else unchanged."""
    path, _, query = target.partition("?")
    if path.startswith(CONSUMER):
        return _consumer(method, path, headers)
    if path == HANDOFF_PREFIX:
        return ("respond", 301, None, "Location: handoff/\r\n")
    if path.startswith(HANDOFF_PREFIX + "/"):
        rest = path[len(HANDOFF_PREFIX):]
        if rest == "/state":
            h = _active()
            ok = _authorized(headers)
            if ok:
                h["seen_at"] = time.time()
            return ("respond", 200, {"active": bool(h), "authorized": ok}, "")
        if rest == "/done":
            if method != "POST":
                return ("respond", 405, {"error": "use POST"}, "Allow: POST\r\n")
            with HANDOFF_LOCK:
                if not _authorized(headers):
                    return ("respond", 401, {"error": "handoff ended or invalid"}, "")
                _engine("DELETE", "/session")
                HANDOFF.update(owner_done=True, completed_at=int(time.time()))
            return ("respond", 200, {"ok": True, "owner_done": True}, "")
        if rest == "/websockify" or rest.startswith("/control/"):
            if not _authorized(headers):
                return ("respond", 401, {"error": "this handoff link has ended or is not valid"}, "")
            h = HANDOFF
            h["seen_at"] = time.time()
            if rest == "/websockify":
                h["opened_at"] = h.get("opened_at") or time.time()
                auth = base64.b64encode(("handoff:" + h["ws_secret"]).encode()).decode()
                return ("proxy", HANDOFF_HOST, VNC_WS_PORT, "/websockify", ("cookie", "authorization"),
                        ["Authorization: Basic " + auth])
            return ("proxy", HANDOFF_HOST, CONTROL_PORT, rest + ("?" + query if query else ""), ("cookie", "authorization"), [])
        if method not in ("GET", "HEAD"):
            return ("respond", 405, {"error": "the viewer is read-only"}, "Allow: GET, HEAD\r\n")
        return ("proxy", HANDOFF_HOST, CONTROL_PORT, rest, ("cookie", "authorization"), [])
    # DevTools has no password. Other apps and the host call it directly; anything arriving through a
    # reverse proxy (Tailscale Serve, the Wizard gateway) is a remote client and gets no DevTools.
    if any(k in PROXY_HEADERS or k.startswith(("x-forwarded-", "tailscale-user-")) for k in headers):
        return ("respond", 403, {"error": "DevTools is only for apps on this box; the owner's page is /handoff/"}, "")
    return None


ROUTE = route
