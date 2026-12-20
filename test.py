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


OTHER, PORT = up(HTTPServer, Other), up(knock.Server, knock.Handler)
CHAT = f"http://127.0.0.1:{up(HTTPServer, Messenger)}"
BOX = tmp / "box"


def call(path, body=None, cookie="", key="good", **headers):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
              {"Cookie": cookie, "Authorization": f"Bearer {key}", **headers})
    r = c.getresponse(); out = r.status, json.loads(r.read()); c.close()
    return out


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

    def test_sign_in_counts_for_every_app(self):
        self.assertEqual(call("/check")[0], 401)
        request, code = self.ask()
        self.assertEqual(BOX.read_text(), f"Knock knock! Your first code is {code}")
        self.assertEqual(self.verify(code, request, key="second")[0], 401)  # only for the app that asked
        status, j = self.verify(code, request)
        self.assertEqual(status, 200); cookie = f"{j['cookie']}={j['token']}"
        self.assertEqual(call("/check", cookie=cookie)[0], 200); self.assertEqual(call("/check", cookie=cookie, key="second")[0], 200)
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

    def test_trust_never_hears_the_server_itself(self):
        seen = []
        def get(h):
            seen.append(h.headers["X-Forwarded-For"]); h.send_response(401); h.send_header("Content-Length", "0"); h.end_headers()
        with unittest.mock.patch.object(Other, "do_GET", get):
            for a in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "0.0.0.0", "nonsense", "10.0.0.9"):
                call("/check", cookie="a=b", **{"X-Forwarded-For": a})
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

    def test_trust(self):
        self.assertEqual(call("/check", cookie="panel=no")[0], 401)
        self.assertEqual(call("/check", cookie="panel=yes")[1]["by"], "Panel")

    def test_own_message(self):
        for text, want in (("{app}: {code} ({minutes} min) {x}", "first: 012345 (2 min) {x}"), ("no code here", "Knock knock! Your first code is 012345"), (5, "Knock knock! Your first code is 012345")):
            knock.CONFIG.write_text(json.dumps({**json.loads(knock.CONFIG.read_text()), "message": text}))
            self.assertEqual(knock.code_message("first", "012345"), want)

    def test_sign_out_beats_trust(self):
        request, code = self.ask(); both = f"panel=yes; knock={self.verify(code, request)[1]['token']}"
        self.assertNotIn("token", call("/signout", {}, both)[1])
        self.assertEqual(call("/check", cookie=both)[0], 401); self.assertEqual(call("/check", cookie=both, key="second")[1]["by"], "code")
        # without a code session the app gets a cookie to set, which says only that the browser left
        status, j = call("/signout", {}, "panel=yes"); self.assertEqual(status, 200)
        left = f"panel=yes; {j['cookie']}={j['token']}"
        self.assertEqual(call("/check", cookie=left)[0], 401); self.assertEqual(call("/check", cookie=left, key="second")[1]["by"], "Panel")
        self.assertEqual(call("/check", cookie=f"knock={j['token']}", key="second")[0], 401)
        self.assertNotIn("token", call("/signout", {}, left, key="second")[1]); self.assertEqual(call("/check", cookie=left, key="second")[0], 401)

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


unittest.main()
