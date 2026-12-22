"""Runs Knock on a spare port with a fake messenger and a fake trusted page. python3 test.py"""
import http.client, json, os, re, subprocess, sys, tempfile, threading, time, unittest, unittest.mock
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.environ.update(KNOCK_CONFIG=str(tmp / "config.json"), KNOCK_STATE=str(tmp / "s/state.json"))
import knock


class Other(BaseHTTPRequestHandler):
    """Like some panels: lets its own machine in without a cookie, unless an address is passed on."""
    def do_GET(self):
        ok = "X-Forwarded-For" not in self.headers or "panel=yes" in self.headers.get("Cookie", "")
        self.send_response(200 if ok else 401); self.send_header("Content-Length", "0"); self.end_headers()
    def log_message(self, *a): pass


class Messenger(BaseHTTPRequestHandler):
    """Stands in for Telegram, Matrix and ntfy, and keeps what it was sent."""
    got, status = [], 200
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.got.append((self.command, self.path, self.headers.get("Authorization"), body))
        out = json.dumps({"result": [{"message": {"chat": {"id": 77, "type": "private", "first_name": "Bo"}}}]}).encode()
        self.send_response(self.status); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
    do_PUT = do_POST
    def log_message(self, *a): pass


def up(cls, handler):
    s = cls(("127.0.0.1", 0), handler); threading.Thread(target=s.serve_forever, daemon=True).start(); return s.server_address[1]


OTHER, PORT, PAGE = up(HTTPServer, Other), up(knock.Server, knock.Handler), up(knock.Server, knock.Page)
CHAT = f"http://127.0.0.1:{up(HTTPServer, Messenger)}"
BOX = tmp / "box"


def call(path, body=None, cookie="", key="good", **headers):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
              {"Cookie": cookie, "Authorization": f"Bearer {key}", **headers})
    r = c.getresponse(); out = r.status, json.loads(r.read()); c.close()
    return out


def page(path, body=None, cookie="", origin=None, raw=False, kind="application/json"):
    """Call the page's server as a browser does. Returns status, JSON or text, headers."""
    c = http.client.HTTPConnection("127.0.0.1", PAGE, timeout=10)
    c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
              {"Cookie": cookie, "Origin": origin or f"http://127.0.0.1:{PAGE}", "Content-Type": kind, "User-Agent": AGENT["agent"]})
    r = c.getresponse(); text = r.read().decode(); c.close()
    return r.status, text if raw else json.loads(text), r.headers


AGENT = {"agent": "Mozilla/5.0 (Linux; Android 15) Chrome/140", "address": "10.0.0.9"}


class Test(unittest.TestCase):
    def setUp(self):
        self.write(["sh", "-c", f"cat > {BOX}"])
        knock.Handler.codes = knock.Codes(); knock.sign_out()

    def write(self, command):
        knock.CONFIG.write_text(json.dumps({"channels": {"Bot": {"command": command}}, "trust": {"Panel": f"http://127.0.0.1:{OTHER}/"},
                                            "apps": {"first": knock.digest("good"), "second": knock.digest("second")}}))

    def ask(self):
        status, j = call("/send", AGENT)
        self.assertEqual(status, 200, j)
        return j["request"], re.search(r"\b\d{6}\b", BOX.read_text()).group()

    def verify(self, code, request="", **kw): return call("/verify", {**AGENT, "request": request, "code": code}, **kw)

    def test_each_app_waits_for_its_own_sign_in(self):
        self.assertEqual(call("/check")[0], 401)
        request, code = self.ask()
        self.assertEqual(BOX.read_text(), f"Knock knock! Your first code is {code}")
        self.assertEqual(self.verify(code, request, key="second")[0], 401)  # only for the app that asked
        status, j = self.verify(code, request)
        self.assertEqual(status, 200); cookie = f"{j['cookie']}={j['token']}"
        self.assertEqual(call("/check", cookie=cookie)[0], 200)
        self.assertEqual(call("/check", cookie=cookie, key="second")[0], 401)  # nobody chose Knock there
        self.assertTrue(self.press("second", cookie)[0]); self.assertEqual(call("/check", cookie=cookie, key="second")[0], 200)
        self.assertEqual(self.verify(code, request)[0], 401)  # works once
        self.assertNotIn(j["token"], knock.STATE.read_text())
        self.assertEqual(call("/signout", {}, cookie)[0], 200); self.assertEqual(call("/check", cookie=cookie)[0], 401)
        self.assertEqual(call("/check", cookie=cookie, key="second")[0], 200)  # signing out of one app leaves the others alone
        self.assertEqual(call("/signout", {}, cookie)[0], 401)
        self.assertEqual(call("/signout", {"all": True}, cookie, key="second")[0], 200)
        for key in ("good", "second"): self.assertEqual(call("/check", cookie=cookie, key=key)[0], 401)

    def test_only_registered_apps(self):
        for key in ("", "bad", knock.digest("good")):
            for path, body in (("/check", None), ("/info", None), ("/send", {}), ("/verify", {}), ("/signout", {})):
                self.assertEqual(call(path, body, key=key)[0], 403, path)
        self.assertEqual(call("/")[0], 404)

    def test_app_commands(self):
        def run(*a): return subprocess.run([sys.executable, "knock.py", *a], capture_output=True, text=True)
        key = run("app", "add", "New app").stdout.strip()
        self.assertEqual(call("/info", key=key)[1]["app"], "New app"); self.assertNotIn(key, knock.CONFIG.read_text())
        self.assertTrue(run("app", "add", "New app").returncode)
        run("app", "remove", "New app"); self.assertEqual(call("/info", key=key)[0], 403)

    def test_tries(self):
        request, code = self.ask()
        for _ in range(5): self.assertEqual(self.verify("000000" if code != "000000" else "111111", request)[0], 401)
        self.assertEqual(self.verify(code, request)[0], 401)

    def test_guessing_is_paused(self):
        for _ in range(knock.WRONG // knock.TRIES):
            knock.Handler.codes.sent.clear(); request, code = self.ask()
            bad = "000000" if code != "000000" else "111111"
            for _ in range(knock.TRIES): self.assertEqual(self.verify(bad, request)[0], 401)
        knock.Handler.codes.sent.clear()
        self.assertEqual(call("/send", {})[0], 429)
        spare = subprocess.run([sys.executable, "knock.py", "code"], capture_output=True, text=True).stdout.splitlines()[0]
        self.assertEqual(self.verify(spare)[0], 200)

    def test_ends_after_90_days_of_use(self):
        token = knock.new_session("x", "-")
        self.assertTrue(knock.session(token))
        with knock.editing() as d: d["sessions"][knock.digest(token)]["created"] -= knock.MAX_DAYS * 86400 + 1
        self.assertIsNone(knock.session(token))

    def test_idle_limit(self):
        with knock.configuring() as c: c["days"] = 2
        got = call("/verify", self.frame()[1])[1]; cookie = f"knock={got['token']}"; start = time.time()
        self.assertEqual(got["max_age"], knock.MAX_DAYS * 86400)  # a short idle limit must not end a cookie in use
        def after(days):
            with unittest.mock.patch.object(knock.time, "time", return_value=start + days * 86400): return call("/check", cookie=cookie)[0]
        self.assertEqual([after(d) for d in (1.5, 3, 4.5, 6.6)], [200, 200, 200, 401])

    def test_trust_never_hears_the_server_itself(self):
        seen, guest = [], knock.new_session("x", "-", "first", guest=True)
        def get(h):
            seen.append(h.headers["X-Forwarded-For"]); h.send_response(401); h.send_header("Content-Length", "0"); h.end_headers()
        with unittest.mock.patch.object(Other, "do_GET", get):
            for a in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "0.0.0.0", "nonsense", "10.0.0.9"):
                call("/check", cookie=f"a=b; knock={guest}", **{"X-Forwarded-For": a})
        self.assertEqual(seen, ["192.0.2.1"] * 5 + ["10.0.0.9"])

    def test_expiry_and_limits(self):
        request, code = self.ask()
        self.assertEqual(call("/send", {})[0], 429)
        knock.Handler.codes.open[request]["expires"] = 0
        self.assertEqual(self.verify(code, request)[0], 401)
        knock.Handler.codes.sent = [time.time() - 60] * 5
        self.assertEqual(call("/send", {})[0], 429)

    def test_failed_channel_and_spare_code(self):
        self.write(["false"])
        self.assertEqual(call("/send", {})[0], 502)
        out = subprocess.run([sys.executable, "knock.py", "code"], capture_output=True, text=True).stdout.splitlines()[0]
        status, j = self.verify(out)
        self.assertEqual(status, 200); self.assertEqual(call("/check", cookie="knock=" + j["token"])[0], 200)
        self.assertEqual(self.verify(out)[0], 401)

    def press(self, app, cookie=""):
        """Press “Sign in with Knock” in an app. Whether Knock knew the browser, and the cookie it set."""
        knock.set_addresses(app, [self.APP]); status, j, h = page("/api/enter", {"app": app, "origin": self.APP}, cookie)
        self.assertEqual(status, 200, j); return j["signed_in"], (h["Set-Cookie"] or "").split(";")[0]

    def test_trust(self):
        self.assertFalse(self.press("first", "panel=no")[0]); self.assertEqual(call("/check", cookie="panel=yes")[0], 401)  # not without a press
        known, cookie = self.press("first", "panel=yes"); self.assertTrue(known); both = f"panel=yes; {cookie}"
        self.assertEqual(call("/check", cookie=both)[1]["by"], "Panel"); self.assertEqual(call("/check", cookie=both, key="second")[0], 401)
        self.assertEqual(call("/check", cookie=cookie)[0], 401)  # only while the panel says so
        self.assertEqual(self.press("second", both), (True, "")); self.assertEqual(call("/check", cookie=both, key="second")[0], 200)

    def test_own_message(self):
        for text, want in (("{app}: {code} ({minutes} min) {x}", "first: 012345 (2 min) {x}"), ("no code here", "Knock knock! Your first code is 012345"), (5, "Knock knock! Your first code is 012345")):
            knock.CONFIG.write_text(json.dumps({**json.loads(knock.CONFIG.read_text()), "message": text}))
            self.assertEqual(knock.code_message("first", "012345"), want)

    def test_sign_out_beats_trust(self):
        both = f"panel=yes; {self.press('first', 'panel=yes')[1]}"; self.press("second", both)
        self.assertEqual(call("/signout", {}, both)[0], 200); self.assertEqual(call("/check", cookie=both)[0], 401)
        self.assertFalse(self.press("first", both)[0])  # it takes a code now
        self.assertEqual(call("/check", cookie=both, key="second")[0], 200)

    def test_old_session(self):
        token = knock.new_session("x", "y")
        with knock.editing() as d: d["sessions"][knock.digest(token)]["seen"] -= 31 * 86400
        self.assertEqual(call("/check", cookie=f"knock={token}")[0], 401)

    def test_messengers(self):
        auth = "Bearer T0KEN"
        for c, method, path, key in (
                ({"type": "telegram", "server": CHAT, "token": "T0KEN", "chat": "77"}, "POST", "/botT0KEN/sendMessage", None),
                ({"type": "matrix", "server": CHAT + "/", "token": "T0KEN", "room": "!a:b"}, "PUT", "/_matrix/client/v3/rooms/%21a%3Ab/send/m.room.message/", auth),
                ({"type": "ntfy", "server": CHAT, "topic": "top"}, "POST", "/top", None),
                ({"type": "ntfy", "server": CHAT, "topic": "top", "token": "T0KEN"}, "POST", "/top", auth)):
            Messenger.got.clear()
            self.assertIsNone(knock.transmit(c, "Your code is 123456"))
            got = Messenger.got[0]
            self.assertEqual((got[0], got[2]), (method, key)); self.assertTrue(got[1].startswith(path), got[1]); self.assertIn("123456", got[3])
            Messenger.status = 403
            try: self.assertEqual(knock.transmit(c, "x"), "HTTP 403")
            finally: Messenger.status = 200
        for bad in (None, {"type": "telegram"}, {"type": "pigeon", "server": "x"}, {"type": "ntfy", "server": "nonsense", "topic": "x"},
                    {"type": "telegram", "token": "T0 KEN\n", "chat": "1"}):
            problem = knock.transmit(bad, "x"); self.assertTrue(problem); self.assertNotIn("KEN", problem)

    def test_channel_commands(self):
        def run(*a, typed=""): return subprocess.run([sys.executable, "knock.py", *a], input=typed, capture_output=True, text=True)
        out = run("channel", "add", "Phone", typed=f"ntfy\n{CHAT}\nrandom\n\n\n")
        self.assertEqual(out.returncode, 0, out.stderr)
        saved = json.loads(knock.CONFIG.read_text())["channels"]["Phone"]
        self.assertEqual(saved["type"], "ntfy"); self.assertGreater(len(saved["topic"]), 20); self.assertNotIn("token", saved)
        self.assertEqual(knock.CONFIG.stat().st_mode & 0o777, 0o600)
        self.assertEqual(call("/info")[1]["channels"], ["Bot", "Phone"])
        self.assertEqual(call("/send", {**AGENT, "channel": "Phone"})[1]["channel"], "Phone")
        run("channel", "default", "Phone"); self.assertEqual(call("/info")[1]["channels"], ["Phone", "Bot"])
        self.assertTrue(run("channel", "add", "Phone").returncode)
        self.assertTrue(run("channel", "add", "Bad", typed="command\nfalse\n").returncode); self.assertNotIn("Bad", knock.CONFIG.read_text())
        run("channel", "remove", "Bot"); self.assertEqual(call("/info")[1]["channels"], ["Phone"])
        self.assertTrue(run("channel", "remove", "Phone").returncode)

    def test_finds_telegram_chat(self):
        with unittest.mock.patch("builtins.input", side_effect=["no", "", "yes"]):
            self.assertEqual(knock.find_chat({"server": CHAT, "token": "T"}), "77")
        Messenger.got.clear()
        with unittest.mock.patch("builtins.input", side_effect=["yes", "55"]):  # a bot in use is never read from
            self.assertEqual(knock.find_chat({"server": CHAT, "token": "T"}), "55")
        self.assertEqual(Messenger.got, [])

    APP = "http://10.0.0.5:3000"

    def frame(self, **more):
        knock.set_addresses("first", [self.APP]); who = {"app": "first", "origin": self.APP}
        status, j, _ = page("/api/send", who); self.assertEqual(status, 200, j)
        code = re.search(r"\b\d{6}\b", BOX.read_text()).group()
        return page("/api/verify", {**who, "request": j["request"], "code": code, **more})

    def test_login_frame(self):
        self.assertIn("Your first code is", (self.frame(), BOX.read_text())[1])
        knock.Handler.codes = knock.Codes(); status, j, headers = self.frame()
        self.assertEqual(status, 200); self.assertEqual(list(j), ["grant"]); self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(call("/verify", j, key="second")[0], 401)  # only for the app it was made for
        status, got = call("/verify", j); self.assertEqual(status, 200)
        self.assertEqual(call("/check", cookie=f"knock={got['token']}")[1]["device"], "Chrome on Android")
        self.assertEqual(call("/verify", j)[0], 401)  # once
        knock.Handler.codes = knock.Codes(); j = self.frame()[1]
        with unittest.mock.patch.object(knock.time, "time", return_value=time.time() + knock.GRANT_SECONDS + 1): self.assertEqual(call("/verify", j)[0], 401)

    def test_one_press_when_knock_knows_the_browser(self):
        mine = f"knock={call('/verify', self.frame()[1])[1]['token']}"; BOX.write_text("")
        for cookie, known in ((mine, True), ("", False), ("knock=wrong", False), (self.owner().replace("knock-manage=", "knock="), False)):
            self.assertEqual(self.press("second", cookie)[0], known)
        self.assertEqual(call("/signout", {}, mine)[0], 200); self.assertFalse(self.press("first", mine)[0])
        self.assertEqual(page("/api/enter", {"app": "first", "origin": "http://10.0.0.6:1"}, mine)[0], 403)
        self.assertEqual(page("/api/enter", {"app": "second", "origin": self.APP}, mine, origin=self.APP)[0], 403)  # an app can't press for the user
        self.assertEqual(page("/api/enter", {}, mine)[1], {"signed_in": False})

    def test_a_new_code_keeps_the_other_apps(self):
        old = f"knock={call('/verify', self.frame()[1])[1]['token']}"; self.press("second", old); call("/signout", {}, old)
        for frame in (True, False):
            knock.Handler.codes = knock.Codes(); who = {"app": "first", "origin": self.APP}
            if frame:
                j = page("/api/send", who)[1]; code = re.search(r"\b\d{6}\b", BOX.read_text()).group()
                got = call("/verify", page("/api/verify", {**who, "request": j["request"], "code": code}, old)[1])[1]
            else: request, code = self.ask(); got = self.verify(code, request, cookie=old)[1]
            new = f"knock={got['token']}"
            for key in ("good", "second"): self.assertEqual(call("/check", cookie=new, key=key)[0], 200); self.assertEqual(call("/check", cookie=old, key=key)[0], 401)
            old = new; call("/signout", {}, old)

    def test_frame_only_for_registered_addresses(self):
        path = "/login?app={}&origin={}"
        self.assertEqual(page(path.format("first", self.APP), raw=True)[0], 403)
        knock.set_addresses("first", ["http://10.0.0.5:3000/", "HTTPS://Photos.home:443"])
        status, _, h = page(path.format("first", self.APP), raw=True)
        self.assertEqual(status, 200); self.assertTrue(h["Content-Security-Policy"].endswith("frame-ancestors " + self.APP))
        self.assertEqual(page(path.format("first", "https://photos.home"), raw=True)[0], 200)
        for app, origin in (("second", self.APP), ("first", "http://10.0.0.6:3000"), ("first", "*"), ("first", ""), ("nope", self.APP), ("/manage", self.APP)):
            self.assertEqual(page(path.format(app, origin), raw=True)[0], 403)
            self.assertEqual(page("/api/send", {"app": app, "origin": origin})[0], 403); self.assertEqual(page("/api/verify", {"app": app, "origin": origin})[0], 403)
        for bad in ("*", "http://a b", "http://x/;script-src *", "javascript://x", "http://x;", "x"):
            with self.assertRaises(knock.Problem): knock.set_addresses("first", [bad])

    def test_app_calls_on_the_page_address(self):
        def there(path, body=None, key="good"):
            with unittest.mock.patch(f"{__name__}.PORT", PAGE): return call(path, body, key=key)
        for path, body in (("/check", None), ("/info", None), ("/send", {}), ("/verify", {}), ("/signout", {})): self.assertEqual(there(path, body, "bad")[0], 403)
        self.assertEqual(there("/info")[1]["frame"], None); knock.set_addresses("first", [self.APP]); self.assertEqual(there("/info")[1]["frame"], None)
        for ui, url in (({"host": "10.0.0.2"}, "http://10.0.0.2:8341"), ({"host": "0.0.0.0", "url": "https://k.home/"}, "https://k.home"), ({"host": "0.0.0.0"}, None)):
            with knock.configuring() as c: c["ui"] = ui
            self.assertEqual(there("/info")[1]["frame"], url and {"url": url, "addresses": [self.APP]})
        self.assertEqual(there("/send", {})[0], 200)

    def owner(self):
        knock.Handler.codes = knock.Codes(); status, j, _ = page("/api/send", {}); self.assertEqual(status, 200, j)
        self.assertIn("Knock settings", BOX.read_text())
        status, _, h = page("/api/verify", {"request": j["request"], "code": re.search(r"\b\d{6}\b", BOX.read_text()).group()}); self.assertEqual(status, 200)
        self.assertIn("HttpOnly; SameSite=Strict", h["Set-Cookie"]); return h["Set-Cookie"].split(";")[0]

    def test_page_needs_its_own_sign_in(self):
        request, code = self.ask(); app = self.verify(code, request)[1]["token"]
        for cookie in ("", "panel=yes", f"knock={app}", f"knock-manage={app}"):
            self.assertEqual(page("/api/state", cookie=cookie)[0], 401); self.assertEqual(page("/api/docs/LOGIN.md", cookie=cookie)[0], 401)
            for action in knock.Page.ACTIONS: self.assertEqual(page(action, {}, cookie)[0], 401, action)
            self.assertIn("Manage Knock", page("/", cookie=cookie, raw=True)[1])
        mine = self.owner(); self.assertEqual(page("/api/state", cookie=mine)[0], 200)
        self.assertEqual(call("/check", cookie=mine.replace("-manage", ""))[0], 401)  # nor does it open apps
        for origin, kind in (("http://127.0.0.1:1", "application/json"), ("null", "application/json"), (None, "text/plain")):
            self.assertEqual(page("/api/spare", {}, mine, origin, kind=kind)[0], 403)
        for path in ("/api/state/", "/docs/../knock.py", "/api/docs/CLAUDE.local.md", "/config.json"): self.assertEqual(page(path, cookie=mine)[0], 404)
        with knock.editing() as d: d["sessions"][knock.digest(mine.split("=")[1])]["created"] -= knock.MANAGE_SECONDS + 1
        self.assertEqual(page("/api/state", cookie=mine)[0], 401)

    def test_manage(self):
        mine = self.owner()
        def do(action, want=200, **data):
            status, j, _ = page("/api/" + action, data, mine); self.assertEqual(status, want, j); return j
        def state(): return page("/api/state", cookie=mine)[1]
        key = do("app-add", name="New", addresses="http://a:1, http://b")["key"]
        self.assertEqual(call("/info", key=key)[1]["app"], "New"); self.assertEqual(state()["apps"][-1], {"name": "New", "addresses": ["http://a:1", "http://b"]})
        do("app-add", 409, name="New"); do("app-add", 400, name="/manage"); do("app-add", 400, name="Bad", addresses="nonsense")
        do("app-address", name="New", addresses=""); do("app-address", 404, name="Nope"); do("app-remove", name="New"); self.assertEqual(call("/info", key=key)[0], 403)
        do("channel-add", 400, name="Evil", type="command", command="true"); do("channel-add", 400, name="File", type="ntfy", server="file:///etc", topic="x")
        do("channel-add", 400, name="Half", type="telegram", token="T0KEN")
        do("channel-add", name="Phone", type="ntfy", server=CHAT, topic="secret-topic", token="T0KEN"); do("channel-test", name="Phone"); do("channel-default", name="Phone")
        self.assertEqual([c["name"] for c in state()["channels"]], ["Phone", "Bot"]); do("channel-remove", name="Phone"); do("channel-remove", 409, name="Bot")
        do("settings", 400, message="none", days=3); do("settings", 400, message="{code}", days=True); do("settings", 400, message="{code}", days=91)
        do("settings", message="Hi {code}", days=3); self.assertEqual((state()["message"], state()["days"]), ("Hi {code}", 3))
        spare = do("spare")["code"]; token = self.verify(spare)[1]["token"]
        other = next(b for b in state()["browsers"] if not b["manage"]); do("signout", 404, id=""); do("signout", id=other["id"])
        self.assertEqual(call("/check", cookie=f"knock={token}")[0], 401)
        knock.new_session("x", "-"); self.assertEqual(do("signout", all=True)["signed_out"], 1)
        kept = knock.LOG.read_text() + json.dumps(state())
        for secret in (key, spare, spare.replace(" ", ""), token, mine.split("=")[1], "T0KEN", "secret-topic"): self.assertNotIn(secret, kept)
        self.assertEqual(knock.LOG.stat().st_mode & 0o777, 0o600)
        do("leave"); self.assertEqual(page("/api/state", cookie=mine)[0], 401)

    def test_first_setup(self):
        with knock.configuring() as c: c["channels"], c["ui"] = {}, {"host": "10.0.0.2", "port": 9000}
        def run(*a): return subprocess.run([sys.executable, "knock.py", "setup", *a], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
        out = run("--first"); self.assertIn("http://10.0.0.2:9000", out); code = re.search(r"\d{4} \d{4}", out).group()
        status, _, h = page("/api/verify", {"code": code}); self.assertEqual(status, 200); mine = h["Set-Cookie"].split(";")[0]
        self.assertEqual(page("/api/verify", {"code": code})[0], 401)  # once
        self.assertEqual(page("/api/channel-add", {"name": "Phone", "type": "ntfy", "server": CHAT, "topic": "t"}, mine)[0], 200)
        self.assertEqual(run("--first"), ""); self.assertIn("Code", run())  # later it still gets the owner in

    def test_edit_messenger(self):
        mine = self.owner()
        def do(action, want=200, **data):
            status, j, _ = page("/api/" + action, data, mine); self.assertEqual(status, want, j); return j
        def saved(): return knock.config()["channels"]
        do("channel-add", name="Phone", type="ntfy", server=CHAT, topic="secret", token="T0KEN"); sent = len(Messenger.got)
        do("channel-edit", old="Phone", name="My phone", server=CHAT); self.assertEqual(len(Messenger.got), sent)  # only a name: no test
        self.assertEqual(saved()["My phone"], {"type": "ntfy", "server": CHAT, "topic": "secret", "token": "T0KEN"}); self.assertEqual(list(saved()), ["Bot", "My phone"])
        do("channel-edit", 400, old="My phone", name="My phone", server="http://127.0.0.1:1"); self.assertEqual(len(Messenger.got), sent)  # the token stays home
        do("channel-edit", old="My phone", name="My phone", server=CHAT, topic="other"); self.assertEqual(Messenger.got[-1][1:3], ("/other", "Bearer T0KEN"))
        do("channel-edit", 409, old="My phone", name="Bot", server=CHAT); do("channel-edit", 404, old="Nope", name="x")
        do("channel-edit", old="Bot", name="Mine", type="command", command="true"); self.assertEqual(saved()["Mine"]["command"][0], "sh")  # a command only gets a new name

    def test_telegram_chats(self):
        mine, real = self.owner(), knock.telegram; token = "123:ABC"
        def ask(**data): return page("/api/telegram-chats", data, mine)
        with unittest.mock.patch.object(knock, "telegram", lambda c, *a: real({**c, "server": CHAT}, *a)):
            before = len(Messenger.got); self.assertEqual(ask(token=token)[0], 400); self.assertEqual(ask(token="../x", unused=True)[0], 400)
            self.assertEqual(len(Messenger.got), before)  # never reads a bot that may be in use
            self.assertEqual(ask(token=token, unused=True)[1], {"chats": [{"id": "77", "name": "Bo"}]})
            with unittest.mock.patch.object(Messenger, "status", 409): status, j, _ = ask(token=token, unused=True); self.assertEqual(status, 502); self.assertNotIn(token, j["error"])

    def test_trust_from_the_page(self):
        mine = self.owner()
        def add(name, url): return page("/api/trust-add", {"name": name, "url": url}, mine)[0]
        self.assertEqual(add("Open", f"{CHAT}/"), 400)  # not a page that can say no
        with unittest.mock.patch.object(Other, "do_GET", lambda h: (h.send_response(200), h.send_header("Content-Length", "0"), h.end_headers())): self.assertEqual(add("Open", f"http://127.0.0.1:{OTHER}/"), 400)
        for name, url in (("code", f"http://127.0.0.1:{OTHER}/"), ("x", "file:///etc/passwd"), ("x", "http://127.0.0.1:1/"), ("x", "http://a b/")): self.assertEqual(add(name, url), 400)
        self.assertEqual(list(knock.config()["trust"]), ["Panel"]); self.assertEqual(add("Two", f"http://127.0.0.1:{OTHER}/"), 200); self.assertEqual(add("Two", f"http://127.0.0.1:{OTHER}/"), 409)
        for name in ("Panel", "Two"): self.assertEqual(page("/api/trust-remove", {"name": name}, mine)[0], 200)
        self.assertEqual(call("/check", cookie="panel=yes")[0], 401)

    def test_new_key_and_resume(self):
        mine = self.owner(); key = page("/api/app-key", {"name": "first"}, mine)[1]["key"]
        self.assertEqual(call("/info")[0], 403); self.assertEqual(call("/info", key=key)[0], 200); self.assertEqual(page("/api/app-key", {"name": "nope"}, mine)[0], 404)
        knock.Handler.codes.wrong = [time.time()] * knock.WRONG; self.assertTrue(page("/api/state", cookie=mine)[1]["paused"])
        page("/api/resume", {}, mine); self.assertFalse(page("/api/state", cookie=mine)[1]["paused"])

    def test_move_the_page(self):
        mine = self.owner(); busy = knock.Server(("127.0.0.1", 0), knock.Page); free = knock.Server(("127.0.0.1", 0), knock.Page); port = free.server_address[1]; free.server_close()
        def move(**data): return page("/api/address", {"host": "127.0.0.1", "url": "", **data}, mine)
        for bad in ({"port": "9000"}, {"port": 80}, {"port": 9000, "host": "8.8.8.8"}, {"port": 9000, "url": "nonsense"}): self.assertEqual(move(**bad)[0], 400)
        self.assertEqual(move(port=busy.server_address[1])[0], 409); self.assertNotIn("ui", knock.config()); busy.server_close()
        self.assertEqual(move(port=port)[1]["url"], f"http://127.0.0.1:{port}")
        with unittest.mock.patch(f"{__name__}.PAGE", port): self.assertEqual(page("/api/state", cookie=mine)[1]["ui"]["port"], port)
        self.assertEqual(move(port=port, url="https://knock.home/")[1]["url"], "https://knock.home")

    def test_shows_which_apps_a_browser_uses(self):
        request, code = self.ask(); cookie = f"knock={self.verify(code, request)[1]['token']}"; mine = self.owner()
        def seen(): return next((b["app"], b["apps"]) for b in page("/api/state", cookie=mine)[1]["browsers"] if not b["manage"])
        self.assertEqual(seen(), ("first", ["first"]))
        self.press("second", cookie); self.assertEqual(seen(), ("first", ["first", "second"]))
        before = knock.STATE.stat().st_mtime_ns; call("/check", cookie=cookie, key="second"); self.assertEqual(knock.STATE.stat().st_mtime_ns, before)
        call("/signout", {}, cookie); self.assertEqual(seen(), ("first", ["second"]))

    def test_quiet_when_nothing_happened(self):
        knock.LOG.unlink(missing_ok=True)
        subprocess.run([sys.executable, "knock.py", "signout", "nobody"], capture_output=True); self.assertEqual(knock.history(), [])
        with unittest.mock.patch("socketserver.BaseServer.handle_error") as loud:
            for error, count in ((ConnectionResetError, 0), (ValueError, 1)):
                try: raise error
                except error: knock.Server.handle_error(None, None, None) if error is ConnectionResetError else knock.Server.handle_error(object.__new__(knock.Server), None, None)
                self.assertEqual(loud.call_count, count)

    def test_history(self):
        knock.LOG.unlink(missing_ok=True); request, code = self.ask()
        self.verify("000000" if code != "000000" else "111111", request); self.verify(code, request)
        self.assertEqual([e["what"] for e in knock.history()], ["in", "wrong", "sent"]); self.assertNotIn(code, knock.LOG.read_text())
        with unittest.mock.patch.multiple(knock, LOG_BYTES=500, LOG_KEEP=5):
            for i in range(50): knock.record("changed", text=str(i))
        self.assertLess(knock.LOG.stat().st_size, 700); self.assertEqual(knock.history()[0]["text"], "49")


unittest.main()
