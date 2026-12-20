#!/usr/bin/env python3
"""Knock: one sign-in for all the panels in a home lab, with one-time codes sent by a messaging bot.
It has no page: each app shows its own login and talks to Knock with its own key.

  knock serve            run the service
  knock app add NAME     register an app and print its key, once
  knock app remove NAME  forget an app
  knock apps             list registered apps
  knock channel add NAME      set up a messenger: asks for its details, sends a test, saves it
  knock channel default NAME  send codes there unless an app asks for another
  knock channel remove NAME   forget a messenger
  knock channels              list messengers; the first is the default
  knock code             make a spare code here, for when the messenger is down
  knock devices          list signed-in browsers
  knock signout [ID]     sign out one browser, or all of them
  knock test [CHANNEL]   send a test message
"""
import fcntl
import getpass
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

HOME = Path.home()
CONFIG = Path(os.environ.get("KNOCK_CONFIG") or HOME / ".config/knock/config.json")
STATE = Path(os.environ.get("KNOCK_STATE") or HOME / ".local/state/knock/state.json")
COOKIE = "knock"
CODE_SECONDS, TRIES = 120, 5
CODE_GAP, CODES, CODES_WINDOW = 20, 5, 900  # wait between codes; at most this many per window
WRONG, WRONG_WINDOW = 20, 86400  # wrong codes a day, from everyone together, before codes are paused
MAX_DAYS = 90  # a sign-in ends after this long, however often it is used
SPARE_SECONDS = 600
MESSAGE = "Knock knock! Your {app} code is {code}"  # unless the config has its own "message"
HELLO = "Knock knock! Just testing. I'll bring your sign-in codes here."
MAX_BODY = 4096


class Problem(Exception):
    def __init__(self, text, status=400):
        super().__init__(text)
        self.status = status


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect to a sign-in page means no."""
    def redirect_request(self, *args):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def config():
    return json.loads(CONFIG.read_text())


def write(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent)  # created with mode 600
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


# ---------------------------------------------------------------- state, shared by the service and the commands
def load():
    try:
        data = json.loads(STATE.read_text())
    except FileNotFoundError:
        data = {}
    data.setdefault("sessions", {})
    return data


@contextmanager
def editing():
    STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(STATE.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load()
        before = json.dumps(data)
        yield data
        if json.dumps(data) == before:
            return
        write(STATE, data)


def max_age():
    return int(config().get("days", 30)) * 86400


def alive(s, now):
    return now - s["seen"] <= max_age() and now - s["created"] <= MAX_DAYS * 86400


def session(token):
    """The browser this cookie belongs to, or None. Only a hash of the cookie is stored."""
    if not token:
        return None
    key, now = digest(token), time.time()
    found = load()["sessions"].get(key)
    if not found or not alive(found, now):
        return None
    if now - found["seen"] > 3600:
        with editing() as data:
            if key not in data["sessions"]:
                return None
            data["sessions"][key]["seen"] = now
    return found


def new_session(device, address, **more):
    token, now = secrets.token_urlsafe(32), time.time()
    with editing() as data:
        data["sessions"] = {k: s for k, s in data["sessions"].items() if alive(s, now)}
        data["sessions"][digest(token)] = {"device": device, "address": address, "created": now, "seen": now, **more}
    return token


def leave(token, app):
    """Sign this browser out of one app; its other apps stay signed in. False if there is no such session."""
    key = digest(token or "")
    with editing() as data:
        found = data["sessions"].get(key)
        if found and app not in found.setdefault("out", []):
            found["out"].append(app)
    return bool(found)


def sign_out(match=lambda key: True):
    with editing() as data:
        gone = [k for k in data["sessions"] if match(k)]
        for k in gone:
            del data["sessions"][k]
    return len(gone)


# ---------------------------------------------------------------- channels
# What each built-in type needs in its settings: key, question, default. Keys in SECRET are typed unseen.
TYPES = {
    "telegram": (("token", "Bot token, from @BotFather", None), ("chat", "Chat ID (empty: find it for me)", "")),
    "matrix": (("server", "Homeserver address, such as https://matrix.org", None), ("token", "Access token of the sending account", None),
               ("room", "Room ID, such as !abc:matrix.org", None)),
    "ntfy": (("server", "Server", "https://ntfy.sh"), ("topic", "Topic; whoever knows it can read your codes", "random"),
             ("token", "Access token (empty: none)", "")),
    "command": (("command", "Command that gets the message on stdin", None),),
}
SECRET = {"token"}


def telegram(c, method, body):
    url = f"{c.get('server') or 'https://api.telegram.org'}/bot{c['token']}/{method}"
    with OPENER.open(urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=20) as r:
        return json.load(r)


def transmit(c, text):
    """Send the text with these channel settings. Returns what went wrong, or None. Never put an exception's
    own text in there: it can hold an address with a token in it."""
    try:
        kind = c.get("type", "command")
        if kind == "command":
            p = subprocess.run(c["command"], input=text.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=45)
            return f"exit code {p.returncode}" if p.returncode else None
        if kind == "telegram":
            telegram(c, "sendMessage", {"chat_id": c["chat"], "text": text})
            return None
        server, headers = c["server"].rstrip("/"), {"Authorization": f"Bearer {c['token']}"} if c.get("token") else {}
        if kind == "matrix":
            url = f"{server}/_matrix/client/v3/rooms/{quote(c['room'], safe='')}/send/m.room.message/{secrets.token_hex(16)}"
            request = urllib.request.Request(url, json.dumps({"msgtype": "m.text", "body": text}).encode(),
                                             {**headers, "Content-Type": "application/json"}, method="PUT")
        elif kind == "ntfy":
            request = urllib.request.Request(f"{server}/{quote(c['topic'], safe='')}", text.encode(), {**headers, "Priority": "high"})
        else:
            return "unknown type"
        with OPENER.open(request, timeout=20):
            return None
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except (KeyError, TypeError, AttributeError):
        return "a setting is missing or wrong"
    except (OSError, ValueError, subprocess.TimeoutExpired, http.client.HTTPException) as e:
        return type(e).__name__


def deliver(name, text):
    """Send the text through a channel. The text is never logged: it holds the code."""
    problem = transmit(config()["channels"].get(name), text)
    if problem:
        print(f"{name}: sending failed: {problem}", file=sys.stderr, flush=True)
    return not problem


def ask(question, default=None, secret=False):
    prompt = f"{question}{f' [{default}]' if default else ''}: "
    while True:
        answer = (getpass.getpass if secret and sys.stdin.isatty() else input)(prompt).strip()
        if answer or default is not None:
            return answer or default


def find_chat(c):
    """The private chat that last wrote to this Telegram bot. Telegram lets only one program read a bot's messages,
    so this never reads from a bot that is in use: that would interrupt it. Sending disturbs nobody."""
    if ask("Does another program already use this bot, such as an agent? yes/no").lower() not in ("n", "no"):
        print("Then Knock won't read its messages, so it isn't interrupted. In a private chat the chat ID is your\n"
              "Telegram user ID, a number; the settings or log of the program that uses the bot often show it.")
        return ask("Chat ID")
    input("Send your bot any message in Telegram, then press Enter here. ")
    try:
        chats = [u["message"]["chat"] for u in telegram(c, "getUpdates", {})["result"] if "message" in u]
    except (OSError, ValueError, KeyError, http.client.HTTPException) as e:
        sys.exit(f"Telegram did not answer as expected ({getattr(e, 'code', type(e).__name__)}). Check the token.")
    chat = next((x for x in reversed(chats) if x.get("type") == "private"), None)
    if not chat:
        sys.exit("No message found. Write to the bot first, then try again.")
    if ask(f"Send codes to {chat.get('first_name', '')} (@{chat.get('username', 'no username')}, {chat['id']})? yes/no").lower() not in ("y", "yes"):
        sys.exit("Nothing saved.")
    return str(chat["id"])


def add_channel(name):
    kind = ask(f"Type ({', '.join(TYPES)})").lower()
    if kind not in TYPES:
        sys.exit(f"No such type: {kind}")
    made = {"type": kind}
    for key, question, default in TYPES[kind]:
        value = ask(question, default, key in SECRET)
        if key == "topic" and value == "random":
            value = f"knock-{secrets.token_urlsafe(18)}"
            print(f"Subscribe to this topic in the ntfy app now: {value}")
            input("Then press Enter here. ")
        if key == "chat" and not value:
            value = find_chat(made)
        if key == "command":
            value = shlex.split(value)
        if value:
            made[key] = value
    problem = transmit(made, HELLO)
    if problem:
        sys.exit(f"The test message was not sent: {problem}. Nothing saved.")
    c = config()
    c.setdefault("channels", {})[name] = made
    write(CONFIG, c)
    print(f"Test message sent, {name} saved. If it did not arrive: knock channel remove {name}")


def code_message(app, code):
    text = config().get("message")
    if not isinstance(text, str) or "{code}" not in text:
        text = MESSAGE  # a message without the code would lock everyone out
    for name, value in (("app", app), ("code", code), ("minutes", str(CODE_SECONDS // 60))):
        text = text.replace("{" + name + "}", value)
    return text


class Codes:
    def __init__(self):
        self.lock = threading.Lock()
        self.open, self.sent, self.wrong = {}, [], []

    def check_wrong(self):
        """Without this, someone who keeps asking for codes and guessing gets in sooner or later. Call with the lock."""
        now = time.time()
        self.wrong = [t for t in self.wrong if now - t < WRONG_WINDOW]
        if len(self.wrong) >= WRONG:
            raise Problem("Too many wrong codes today, so codes are paused. Run “knock code” on the server to get in.", 429)

    def send(self, channel, app):
        """Send a code and return the request it belongs to; the code is of no use without it, or to another app."""
        with self.lock:
            self.check_wrong()
            now = time.time()
            self.sent = [t for t in self.sent if now - t < CODES_WINDOW]
            if len(self.sent) >= CODES:
                raise Problem("Too many codes were sent. Try again in a few minutes.", 429)
            if self.sent and now - self.sent[-1] < CODE_GAP:
                raise Problem("A code was just sent. Wait a moment before asking again.", 429)
            self.sent.append(now)
        request, code = secrets.token_urlsafe(16), f"{secrets.randbelow(10 ** 6):06d}"
        entry = {"app": app, "code": code, "expires": time.time() + 45 + CODE_SECONDS, "tries": TRIES}
        with self.lock:
            self.open = {k: v for k, v in self.open.items() if v["expires"] > time.time()}
            self.open[request] = entry
        ok = deliver(channel, code_message(app, code))
        with self.lock:
            if not ok:
                self.open.pop(request, None)
            else:
                entry["expires"] = time.time() + CODE_SECONDS  # sending takes a while; start counting now
        if not ok:
            raise Problem(f"{channel} could not send the code. Run “knock code” on the server to get one there.", 502)
        return request

    def use(self, app, request, code):
        code = re.sub(r"\D", "", code)
        if len(code) == 8:
            return self.use_spare(code)
        with self.lock:
            self.check_wrong()
            entry = self.open.get(request)
            if not entry or entry["app"] != app or entry["expires"] < time.time():
                raise Problem("That code has expired. Ask for a new one.", 401)
            entry["tries"] -= 1
            good = hmac.compare_digest(entry["code"], code)
            if good or not entry["tries"]:
                del self.open[request]
            if not good:
                self.wrong.append(time.time())
                if len(self.wrong) == WRONG:
                    print("too many wrong codes: codes are paused", file=sys.stderr, flush=True)
        if not good:
            raise Problem("Wrong code." if entry["tries"] else "Wrong code too many times. Ask for a new one.", 401)

    @staticmethod
    def use_spare(code):
        with editing() as data:
            spare = data.get("spare")
            good = bool(spare and spare["expires"] > time.time() and hmac.compare_digest(spare["hash"], digest(code)))
            if spare:
                spare["tries"] -= 1
                if good or spare["tries"] <= 0:
                    del data["spare"]
        if not good:
            raise Problem("Wrong code.", 401)


# ---------------------------------------------------------------- service
def device_name(agent):
    system = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Mac OS", "Mac"),
                                  ("Windows", "Windows"), ("Linux", "Linux")) if k in agent), "an unknown device")
    browser = next((n for k, n in (("Edg", "Edge"), ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("Safari", "Safari"))
                    if k in agent), None)
    return f"{browser} on {system}" if browser else system


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "Knock", ""
    timeout = 30
    codes = Codes()

    def log_message(self, *args):
        pass

    def send(self, body, status=200):
        body = json.dumps(body).encode()
        self.send_response(status)
        for k, v in (("Content-Type", "application/json"), ("Content-Length", str(len(body))), ("Cache-Control", "no-store")):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except CookieError:
            return None
        return cookie and cookie.value

    def trusted(self):
        """Name of another sign-in (config "trust") that accepts this browser's cookies, or None."""
        cookies = self.headers.get("Cookie")
        if not cookies:
            return None
        for name, url in config().get("trust", {}).items():
            # With an address, the other page does not take this for a request from the server itself.
            # The server's own address would do just that, so it is never passed on.
            address = self.headers.get("X-Forwarded-For", "").strip()
            try:
                ip = ipaddress.ip_address(address)
                if (getattr(ip, "ipv4_mapped", None) or ip).is_loopback or ip.is_unspecified:
                    address = "192.0.2.1"
            except ValueError:
                address = "192.0.2.1"
            try:
                with OPENER.open(urllib.request.Request(url, headers={"Cookie": cookies, "X-Forwarded-For": address}), timeout=4) as r:
                    if r.status == 200:
                        return name
            except (OSError, ValueError, http.client.HTTPException):  # includes every HTTP error status
                pass
        return None

    def who(self, app):
        s = session(self.token())
        if s and app in s.get("out", []):
            return None  # signed out here; a trusted sign-in must not let the browser straight back in
        if s and not s.get("guest"):
            return {"by": "code", "device": s["device"]}
        name = self.trusted()
        return {"by": name, "device": None} if name else None

    def app(self):
        """Name of the registered app that is calling. 403, because 401 means "this browser is not signed in"."""
        kind, _, key = self.headers.get("Authorization", "").partition(" ")
        hashed = digest(key.strip())
        for name, known in config().get("apps", {}).items():
            if kind == "Bearer" and hmac.compare_digest(hashed, known):
                return name
        raise Problem("Unknown app key.", 403)

    def answer(self, handle):
        try:
            if not ipaddress.ip_address(self.client_address[0].replace("::ffff:", "")).is_private:
                raise Problem("Home network only.", 403)
            handle()
        except Problem as e:
            self.send({"error": str(e)}, status=e.status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            print(f"{self.command} {urlsplit(self.path).path}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            self.send({"error": "Something went wrong. The service log has the details."}, status=500)

    def do_GET(self):
        self.answer(self.get)

    do_HEAD = do_GET

    def do_POST(self):
        self.answer(self.post)

    def get(self):
        path = urlsplit(self.path).path
        if path == "/health":
            return self.send({"ok": True})
        if path not in ("/check", "/info"):
            raise Problem("Knock has no pages. Sign in from one of your apps.", 404)
        app = self.app()
        if path == "/info":
            return self.send({"app": app, "channels": list(config()["channels"]), "cookie": COOKIE, "max_age": max_age()})
        who = self.who(app)
        return self.send(who or {"error": "Sign in first."}, status=200 if who else 401)

    def post(self):
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit()) or int(length) > MAX_BODY:
            self.close_connection = True
            raise Problem("Bad request.", 400)
        raw = self.rfile.read(int(length))
        app = self.app()
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise Problem("Bad request.", 400)
        if self.path == "/send":
            channels = list(config()["channels"])
            if not channels:
                raise Problem("No messenger is set up. Run “knock channel add” on the server.", 502)
            channel = data.get("channel") or channels[0]
            if channel not in channels:
                raise Problem("No such channel.", 400)
            request = self.codes.send(channel, app)
            return self.send({"request": request, "channel": channel, "seconds": CODE_SECONDS})
        if self.path == "/verify":
            device, address = self.browser(data)
            self.codes.use(app, str(data.get("request") or ""), str(data.get("code") or ""))
            print(f"signed in: {device} at {address}, through {app}", flush=True)
            return self.send({"token": new_session(device, address), "cookie": COOKIE, "max_age": max_age()})
        if self.path == "/signout":
            who = self.who(app)
            if not who:
                raise Problem("Sign in first.", 401)
            gone = sign_out() if data.get("all") is True else 1
            if leave(session(self.token()) and self.token(), app) or not self.trusted():
                return self.send({"signed_out": gone})
            # Let in by a trusted sign-in only: this cookie remembers that the browser left this app.
            token = new_session(f"signed in by {who['by']}", "-", guest=True, out=[app])
            return self.send({"signed_out": gone, "token": token, "cookie": COOKIE, "max_age": max_age()})
        raise Problem("Not found.", 404)

    @staticmethod
    def browser(data):
        """Device and address as the app saw them, for the list of signed-in browsers; keep them plain."""
        address = re.sub(r"[^0-9a-fA-F:.]", "", str(data.get("address") or ""))[:45].removeprefix("::ffff:")
        return device_name(str(data.get("agent") or "")), address or "an unknown address"


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


def main(args):
    action = args[0] if args else "help"
    if action == "serve":
        c = config()
        server = Server((c.get("host", "127.0.0.1"), int(c.get("port", 8340))), Handler)
        print(f"Knock on http://{server.server_address[0]}:{server.server_address[1]}/", flush=True)
        return server.serve_forever()
    if action == "code":
        code = f"{secrets.randbelow(10 ** 8):08d}"
        with editing() as data:
            data["spare"] = {"hash": digest(code), "expires": time.time() + SPARE_SECONDS, "tries": TRIES}
        return print(f"{code[:4]} {code[4:]}\nWorks once, for {SPARE_SECONDS // 60} minutes. Type it in an app's login where it asks for a code.")
    if action == "apps":
        return print("\n".join(config().get("apps", {})) or "No apps yet: knock app add NAME")
    if action == "app":
        verb, name = (args[1:] + ["", ""])[:2]
        if verb not in ("add", "remove") or not re.fullmatch(r"[\w .-]{1,30}", name):
            sys.exit("Usage: knock app add|remove NAME")
        c, key = config(), secrets.token_urlsafe(32)
        apps = c.setdefault("apps", {})
        if (name in apps) == (verb == "add"):
            sys.exit(f"{name} is already registered; remove it first for a new key" if name in apps else f"No app named {name}")
        if verb == "add":
            apps[name] = digest(key)
        else:
            del apps[name]
        write(CONFIG, c)
        return print(key if verb == "add" else f"Removed {name}.")
    if action == "channels":
        return print("\n".join(f"{n:<20} {c.get('type', 'command')}" for n, c in config()["channels"].items()) or "None yet: knock channel add NAME")
    if action == "channel":
        verb, name = (args[1:] + ["", ""])[:2]
        if verb not in ("add", "default", "remove") or not re.fullmatch(r"[\w .-]{1,30}", name):
            sys.exit("Usage: knock channel add|default|remove NAME")
        c = config()
        channels = c.setdefault("channels", {})
        if (name in channels) == (verb == "add"):
            sys.exit(f"{name} already exists; remove it first" if name in channels else f"No channel named {name}")
        if verb == "add":
            return add_channel(name)
        if verb == "remove" and len(channels) == 1:
            sys.exit(f"{name} is the only channel; add another first")
        chosen = channels.pop(name)
        if verb == "default":
            c["channels"] = {name: chosen, **channels}
        write(CONFIG, c)
        return print(f"Removed {name}." if verb == "remove" else f"{name} is now the default.")
    if action == "devices":
        for key, s in sorted(load()["sessions"].items(), key=lambda i: -i[1]["seen"]):
            print(f"{key[:8]}  {s['device']:<24} {s['address']:<16} last used {time.strftime('%Y-%m-%d %H:%M', time.localtime(s['seen']))}"
                  + (f"  signed out of {', '.join(s['out'])}" if s.get("out") else ""))
        return None
    if action == "signout":
        count = sign_out((lambda k: k.startswith(args[1])) if len(args) > 1 and args[1] else (lambda k: True))
        return print(f"Signed out: {count}")
    if action == "test":
        name = args[1] if len(args) > 1 else next(iter(config()["channels"]), "")
        if name not in config()["channels"]:
            sys.exit("No such channel: knock channels")
        ok = deliver(name, HELLO)
        print("Sent." if ok else "Not sent.")
        return sys.exit(0 if ok else 1)
    print(__doc__.strip())


if __name__ == "__main__":
    main(sys.argv[1:])
