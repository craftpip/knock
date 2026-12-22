#!/usr/bin/env python3
"""Knock: one sign-in for all the panels in a home lab, with one-time codes sent by a messaging bot.
An app opens Knock's login in a frame, or shows its own, and talks to Knock with its own key.
The owner manages it all on Knock's page (ui.html), if "ui" is in the config.

  knock setup            choose where its page opens, and get a link and a code to open it
  knock serve            run the service
  knock app add NAME [ADDRESS...]      register an app and print its key, once; ADDRESS, such as
                                       http://192.168.1.10:3000, may open the login frame
  knock app address NAME [ADDRESS...]  change those addresses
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
import base64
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
import socket
import struct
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
from urllib.parse import parse_qs, quote, urlsplit

HOME = Path.home()
CONFIG = Path(os.environ.get("KNOCK_CONFIG") or HOME / ".config/knock/config.json")
STATE = Path(os.environ.get("KNOCK_STATE") or HOME / ".local/state/knock/state.json")
COOKIE = "knock"
CODE_SECONDS, TRIES = 120, 5
CODE_GAP, CODES, CODES_WINDOW = 20, 5, 900  # wait between codes; at most this many per window
WRONG, WRONG_WINDOW = 20, 86400  # wrong codes a day, from everyone together, before codes are paused
MAX_DAYS = 90  # a sign-in ends after this long, however often it is used
COOKIE_SECONDS = MAX_DAYS * 86400  # apps set the cookie only once, so it must outlast the idle limit, which is checked here
SPARE_SECONDS = 600
MESSAGE = "Knock knock! Your {app} code is {code}"  # unless the config has its own "message"
HELLO = "Knock knock! Just testing. I'll bring your sign-in codes here."
MAX_BODY = 4096
MANAGE, MANAGE_COOKIE, MANAGE_SECONDS = "/manage", "knock-manage", 12 * 3600  # the owner's page; no app can have this name
GRANT_SECONDS = 60  # for the app to swap what the login frame gave it for a session
HERE = Path(__file__).resolve().parent
LOG, LOG_BYTES, LOG_KEEP = STATE.with_name("log.jsonl"), 400_000, 1000


class Problem(Exception):
    def __init__(self, text, status=400, guess=False):
        super().__init__(text)
        self.status, self.guess = status, guess  # guess: someone typed a wrong code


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


@contextmanager
def configuring():
    """Change the config. Nothing is saved if the block fails."""
    with open(CONFIG.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        c = config()
        yield c
        write(CONFIG, c)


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


def record(what, **more):
    """Add a line to the history on the owner's page. Never pass a code, a token or a key."""
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(LOG.with_suffix(".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with os.fdopen(os.open(LOG, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600), "r+") as f:
                f.write(json.dumps({"at": int(time.time()), "what": what, **more}, ensure_ascii=False) + "\n")
                f.flush()
                if f.tell() > LOG_BYTES:
                    f.seek(0)
                    lines = f.readlines()[-LOG_KEEP:]
                    f.truncate(0)
                    f.writelines(lines)
    except OSError as e:  # a full disk must not keep anyone out
        print(f"history not written: {type(e).__name__}", file=sys.stderr, flush=True)


def history(count=300):
    """The newest events first."""
    found = []
    try:
        for line in reversed(LOG.read_text().splitlines()[-count:]):
            try:
                found.append(json.loads(line))
            except ValueError:
                pass
    except FileNotFoundError:
        pass
    return found


def max_age():
    return int(config().get("days", 30)) * 86400


def alive(s, now):
    if s.get("manage"):
        return now - s["created"] <= MANAGE_SECONDS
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


def used(token, s, app):
    """Remember that this browser opened this app, for the owner's page. Written at most once an hour for each app."""
    now = time.time()
    if now - s.get("apps", {}).get(app, 0) > 3600:
        with editing() as data:
            if digest(token) in data["sessions"]:
                data["sessions"][digest(token)].setdefault("apps", {})[app] = now


def enter(token, app):
    """The user chose Knock's login in this app. True if the browser was not in it yet."""
    with editing() as data:
        apps = data["sessions"].get(digest(token), {}).setdefault("apps", {})
        new = app not in apps
        apps[app] = time.time()
    return new


def new_session(device, address, app=None, old=None, **more):
    """A session for this app. The browser has one cookie for all apps, so what it was signed in to before, under
    the key old, moves along."""
    token, now = secrets.token_urlsafe(32), time.time()
    with editing() as data:
        before = data["sessions"].get(old)
        if app:
            more = {"app": app, "apps": {app: now}, **more}
            if before and alive(before, now) and not before.get("manage"):
                # Apps entered through another panel's login needed that login; this one doesn't vouch for them.
                more["apps"] = {**({} if before.get("guest") else before.get("apps", {})), app: now}
                more["out"] = [a for a in before.get("out", []) if a != app]
                del data["sessions"][old]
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


def check_name(name):
    if not re.fullmatch(r"[\w .-]{1,30}", name) or not name.strip():
        raise Problem("A name has 1 to 30 letters, digits, spaces, dots or dashes.")


def origins(addresses):
    """Where an app is opened in the browser, as browsers write it in Origin."""
    found = []
    for address in addresses:
        m = re.fullmatch(r"(https?)://([a-z0-9.-]+|\[[0-9a-f:]+\])(?::(\d{1,5}))?/?", str(address).strip().lower())
        if not m:
            raise Problem(f"Not an address such as http://192.168.1.10:3000: {str(address)[:80]}")
        scheme, host, port = m.groups()
        found.append(f"{scheme}://{host}" + (f":{int(port)}" if port and int(port) != {"http": 80, "https": 443}[scheme] else ""))
    return list(dict.fromkeys(found))


def set_addresses(name, addresses):
    found = origins(addresses)
    with configuring() as c:
        if name not in c.get("apps", {}):
            raise Problem(f"No app named {name}", 404)
        c.setdefault("addresses", {})[name] = found
    record("changed", text=f"Addresses of {name} changed")


def add_app(name, addresses=()):
    check_name(name)
    found = origins(addresses)
    key = secrets.token_urlsafe(32)
    with configuring() as c:
        apps = c.setdefault("apps", {})
        if name in apps:
            raise Problem(f"{name} is already registered; remove it first for a new key", 409)
        apps[name] = digest(key)
        c.setdefault("addresses", {})[name] = found
    record("changed", text=f"App {name} added")
    return key


def new_key(name):
    """A new key for an app; the old one stops working."""
    key = secrets.token_urlsafe(32)
    with configuring() as c:
        if name not in c.get("apps", {}):
            raise Problem(f"No app named {name}", 404)
        c["apps"][name] = digest(key)
    record("changed", text=f"New key for {name}")
    return key


def remove_app(name):
    with configuring() as c:
        if c.get("apps", {}).pop(name, None) is None:
            raise Problem(f"No app named {name}", 404)
        c.get("addresses", {}).pop(name, None)
    record("changed", text=f"App {name} removed")


def save_channel(name, made, old=None):
    """Send a test message, and save the messenger only if that was sent. With old, it replaces that one."""
    check_name(name)
    channels = config().get("channels", {})
    if old and old not in channels:
        raise Problem(f"No channel named {old}", 404)
    if name != old and name in channels:
        raise Problem(f"{name} already exists; remove it first", 409)
    problem = None if old and made == channels[old] else transmit(made, HELLO)  # only a new name: nothing to test
    if problem:
        raise Problem(f"The test message was not sent: {problem}. Nothing saved.", 502)
    with configuring() as c:
        channels = c.setdefault("channels", {})
        c["channels"] = {name if n == old else n: made if n == old else x for n, x in channels.items()} if old else {**channels, name: made}
    record("changed", text=f"Messenger {name} {'changed' if old else 'added'}")


def add_trust(name, url):
    """Accept another sign-in, but never a page that also says yes to a stranger: that would open every app to everyone."""
    check_name(name)
    if name.strip().lower() == "code":  # /check says "code" for Knock's own sign-in
        raise Problem("Choose another name.")
    if len(url) > 300 or not re.fullmatch(r"https?://[^\s/@]+(/\S*)?", url):
        raise Problem("The address starts with http:// or https://")
    if name in config().get("trust", {}):
        raise Problem(f"{name} already exists; remove it first", 409)
    try:
        with OPENER.open(urllib.request.Request(url, headers={"X-Forwarded-For": "192.0.2.1"}), timeout=5):
            raise Problem("That address also says yes without a login, so everyone could get in. Nothing saved.")
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308, 401, 403):
            raise Problem(f"Without a login that address answers HTTP {e.code}; it should be 401 or 403. Nothing saved.") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise Problem("That address doesn't answer. Nothing saved.") from None
    with configuring() as c:
        c.setdefault("trust", {})[name] = url
    record("changed", text=f"Logins of {name} are now accepted")


def remove_trust(name):
    with configuring() as c:
        if c.get("trust", {}).pop(name, None) is None:
            raise Problem("No such login.", 404)
    record("changed", text=f"Logins of {name} are no longer accepted")


def own_addresses():
    """This machine's private addresses, without those of containers and virtual machines."""
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for _, name in socket.if_nameindex():
            if re.match(r"lo$|docker|br-|veth|virbr|cni|flannel|podman", name):
                continue
            try:
                raw = fcntl.ioctl(s, 0x8915, struct.pack("256s", name.encode()[:15]))[20:24]  # SIOCGIFADDR
            except OSError:  # it has no address
                continue
            if ipaddress.ip_address(raw).is_private:
                found.append(socket.inet_ntoa(raw))
    return list(dict.fromkeys(found))


def page_url(c):
    ui = c.get("ui") or {}
    return (ui.get("url") or f"http://{ui.get('host', '127.0.0.1')}:{ui.get('port', 8341)}").rstrip("/")


def setup(first=False):
    """Get the owner into the page, also before there is a messenger. After an install, only if nothing is set up yet."""
    c = config()
    if first and c.get("channels"):
        return
    ui = c.get("ui") or {}
    if sys.stdin.isatty():
        now = ui.get("host", "127.0.0.1")
        places = list(dict.fromkeys([*([] if now == "127.0.0.1" else [now]), *own_addresses(), "127.0.0.1"]))
        print("\nWhere should Knock's page open?")
        for i, place in enumerate(places, 1):
            print(f"  {i}. {place}{'  (only on this machine)' if place == '127.0.0.1' else ''}")
        answer = ask("Number", "1")
        if not answer.isdigit() or not 1 <= int(answer) <= len(places):
            sys.exit("No such number. Nothing changed.")
        host = places[int(answer) - 1]
        if host != now or not ui:
            with configuring() as c:
                c["ui"] = {"port": 8341, **ui, "host": host}
            if subprocess.run(["systemctl", "--user", "restart", "knock"], capture_output=True).returncode:
                print("Now restart Knock, so that it uses this address.")
    elif not ui:
        sys.exit("Knock's page is off. Run “knock setup” in a terminal to turn it on.")
    print(f"\nOpen   {page_url(config())}\nCode   {spare_code()}\n\n"
          f"The code works once, for {SPARE_SECONDS // 60} minutes. For a new one: knock setup")


def change_channel(verb, name):
    with configuring() as c:
        channels = c.setdefault("channels", {})
        if name not in channels:
            raise Problem(f"No channel named {name}", 404)
        if verb == "remove" and len(channels) == 1:
            raise Problem(f"{name} is the only channel; add another first", 409)
        chosen = channels.pop(name)
        if verb == "default":
            c["channels"] = {name: chosen, **channels}
    record("changed", text=f"Messenger {name} removed" if verb == "remove" else f"Messenger {name} is now the default")


def spare_code():
    code = f"{secrets.randbelow(10 ** 8):08d}"
    with editing() as data:
        data["spare"] = {"hash": digest(code), "expires": time.time() + SPARE_SECONDS, "tries": TRIES}
    record("changed", text="Spare code made")
    return f"{code[:4]} {code[4:]}"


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
    save_channel(name, made)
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

    def send(self, channel, app, label=None):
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
        ok = deliver(channel, code_message(label or app, code))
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
                    record("paused")
        if not good:
            raise Problem("Wrong code." if entry["tries"] else "Wrong code too many times. Ask for a new one.", 401, guess=True)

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
            raise Problem("Wrong code.", 401, guess=bool(spare))


class Grants:
    """What the login frame hands to the app's page once the code was right. Worth nothing without the app's key."""
    def __init__(self):
        self.lock, self.open = threading.Lock(), {}

    def make(self, app, device, address, old):
        grant, now = secrets.token_urlsafe(32), time.time()
        with self.lock:
            self.open = {k: g for k, g in self.open.items() if g[0] > now}
            self.open[digest(grant)] = (now + GRANT_SECONDS, app, device, address, old)
        return grant

    def use(self, grant, app):
        with self.lock:
            found = self.open.get(digest(grant))
            if not found or found[0] < time.time() or found[1] != app:
                raise Problem("That sign-in has expired. Try again.", 401)
            del self.open[digest(grant)]
        return found[2:]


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
    codes, grants = Codes(), Grants()

    def log_message(self, *args):
        pass

    def send(self, body, status=200, kind="application/json", **headers):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                     "X-Content-Type-Options": "nosniff", **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def token(self, name=COOKIE):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(name)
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
        if s and s.get("manage"):
            return None  # for the owner's page only
        if not s or app not in s.get("apps", {}) or app in s.get("out", []):
            return None  # each app waits until the user chooses Knock in it, also when another app is open already
        name = self.trusted() if s.get("guest") else "code"  # a guest is in only while the other panel says so
        if name:
            used(self.token(), s, app)
        return {"by": name, "device": s["device"] if name == "code" else None} if name else None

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
            raise Problem("Nothing here. Sign in from one of your apps.", 404)
        app = self.app()
        if path == "/info":
            return self.send({"app": app, "channels": list(config()["channels"]), "cookie": COOKIE, "max_age": COOKIE_SECONDS, "frame": self.frame(app)})
        who = self.who(app)
        return self.send(who or {"error": "Sign in first."}, status=200 if who else 401)

    @staticmethod
    def frame(app):
        """Where this app finds the login frame, and from which addresses it may open it; None if it can't."""
        c = config()
        ui, addresses = c.get("ui") or {}, c.get("addresses", {}).get(app)
        host = ui.get("host", "127.0.0.1")
        url = ui.get("url") or (f"http://{host}:{ui.get('port', 8341)}" if host not in ("", "0.0.0.0", "::") else None)
        return {"url": url.rstrip("/"), "addresses": addresses} if ui and url and addresses else None

    def body(self):
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit()) or int(length) > MAX_BODY:
            self.close_connection = True
            raise Problem("Bad request.", 400)
        return self.rfile.read(int(length))

    @staticmethod
    def fields(raw):
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise Problem("Bad request.", 400)
        return data

    def send_code(self, data, app, label=None):
        channels = list(config()["channels"])
        if not channels:
            raise Problem("No messenger is set up. Run “knock channel add” on the server.", 502)
        channel = data.get("channel") or channels[0]
        if channel not in channels:
            raise Problem("No such channel.", 400)
        try:
            request = self.codes.send(channel, app, label)
        except Problem as e:
            if e.status == 502:
                record("failed", app=label or app, channel=channel)
            raise
        record("sent", app=label or app, channel=channel)
        return self.send({"request": request, "channel": channel, "seconds": CODE_SECONDS})

    def use_code(self, data, app, device, address, label=None):
        code = str(data.get("code") or "")
        try:
            self.codes.use(app, str(data.get("request") or ""), code)
        except Problem as e:
            if e.guess:
                record("wrong", app=label or app, device=device, address=address)
            raise
        record("in", app=label or app, device=device, address=address, spare=len(re.sub(r"\D", "", code)) == 8)
        print(f"signed in: {device} at {address}, through {label or app}", flush=True)

    def post(self):
        raw = self.body()
        app = self.app()
        data = self.fields(raw)
        if self.path == "/send":
            return self.send_code(data, app)
        if self.path == "/verify":
            if data.get("grant"):
                device, address, old = self.grants.use(str(data["grant"]), app)
            else:
                (device, address), old = self.browser(data), digest(self.token() or "")
                self.use_code(data, app, device, address)
            return self.send({"token": new_session(device, address, app, old), "cookie": COOKIE, "max_age": COOKIE_SECONDS})
        if self.path == "/signout":
            who = self.who(app)
            if not who:
                raise Problem("Sign in first.", 401)
            everyone = data.get("all") is True
            gone = sign_out() if everyone else 1
            record("ended" if everyone else "out", app=app, device=who["device"] or f"signed in by {who['by']}")
            leave(self.token(), app)
            return self.send({"signed_out": gone})
        raise Problem("Not found.", 404)

    @staticmethod
    def browser(data):
        """Device and address as the app saw them, for the list of signed-in browsers; keep them plain."""
        address = re.sub(r"[^0-9a-fA-F:.]", "", str(data.get("address") or ""))[:45].removeprefix("::ffff:")
        return device_name(str(data.get("agent") or "")), address or "an unknown address"


class Page(Handler):
    """What browsers open: the login frame for apps, and the owner's page. That page can send codes elsewhere, so an
    app's sign-in or a trusted one doesn't open it: it needs its own code, and that sign-in is short."""
    FILES = {"/font.woff2": "font/woff2", "/logo.svg": "image/svg+xml", "/logo-dark.svg": "image/svg+xml", "/icon.svg": "image/svg+xml"}
    DOCS = ("LOGIN.md", "PROTOCOL.md", "README.md")
    LABEL = "Knock settings"

    def owner(self):
        s = session(self.token(MANAGE_COOKIE))
        return s if s and s.get("manage") else None

    def page(self, name, ancestors="'none'"):
        page = (HERE / name).read_bytes()
        # Only the script and style in this file may run, and only these addresses may show it in a frame.
        allow = [" ".join(f"'sha256-{base64.b64encode(hashlib.sha256(m).digest()).decode()}'"
                          for m in re.findall(b"<%s>(.*?)</%s>" % (tag, tag), page, re.S)) for tag in (b"script", b"style")]
        self.send(page, kind="text/html; charset=utf-8", Referrer_Policy="no-referrer", Content_Security_Policy=
                  f"default-src 'none'; script-src {allow[0]}; style-src {allow[1]}; img-src 'self'; font-src 'self'; "
                  f"connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors {ancestors}")

    @staticmethod
    def framed(app, origin):
        """Refuse unless the owner registered this address for this app."""
        c = config()
        if app not in c.get("apps", {}) or origin not in c.get("addresses", {}).get(app, []):
            raise Problem("This address may not use Knock. Its owner can add it: knock app address NAME ADDRESS", 403)

    def get(self):
        url = urlsplit(self.path)
        path, query = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        if path in ("/check", "/info", "/health"):  # for apps on other machines or in containers; they need their key here too
            return super().get()
        if path == "/":
            return self.page("ui.html" if self.owner() else "login.html")
        if path == "/login":
            self.framed(query.get("app"), query.get("origin"))
            return self.page("login.html", query["origin"])
        if path == "/knock.js":
            return self.send((HERE / "knock.js").read_bytes(), kind="text/javascript; charset=utf-8")
        if path == "/api/channels":
            return self.send({"channels": list(config()["channels"])})
        if path in self.FILES:
            return self.send((HERE / "docs" / path[1:]).read_bytes(), kind=self.FILES[path])
        if path == "/api/state":
            if not self.owner():
                raise Problem("Sign in first.", 401)
            return self.send(self.state())
        if path.startswith("/api/docs/") and path[10:] in self.DOCS:
            if not self.owner():
                raise Problem("Sign in first.", 401)
            return self.send((HERE / path[10:]).read_bytes(), kind="text/plain; charset=utf-8")
        raise Problem("Not found.", 404)

    def state(self):
        c, now, codes = config(), time.time(), self.codes
        here = {digest(t) for t in (self.token(), self.token(MANAGE_COOKIE)) if t}
        with codes.lock:
            paused = sum(now - t < WRONG_WINDOW for t in codes.wrong) >= WRONG
        return {
            "browsers": [{"id": k[:16], "here": k in here, "manage": bool(s.get("manage")), "out": s.get("out", []), "app": s.get("app"),
                          "apps": [a for a in s.get("apps", {}) if a not in s.get("out", [])],
                          **{f: s[f] for f in ("device", "address", "created", "seen")}}
                         for k, s in sorted(load()["sessions"].items(), key=lambda i: -i[1]["seen"]) if alive(s, now) and not s.get("guest")],
            "log": history(), "paused": paused, "apps": [{"name": n, "addresses": c.get("addresses", {}).get(n, [])} for n in c.get("apps", {})], "trust": [{"name": n, "url": u} for n, u in c.get("trust", {}).items()],
            # No tokens, and no topics: whoever knows a topic can read the codes.
            "channels": [{"name": n, "type": x.get("type", "command"), **{k: x[k] for k in ("server", "chat", "room") if k in x}} for n, x in c["channels"].items()],
            "ui": {"host": "127.0.0.1", "port": 8341, "url": "", **(c.get("ui") or {})}, "places": own_addresses(),
            "message": c.get("message") or MESSAGE, "days": max_age() // 86400, "port": int(c.get("port", 8340)), "max_days": MAX_DAYS}

    def enter(self, app, secure):
        """The user pressed “Sign in with Knock” in this app. If Knock knows the browser, from a code in another app or
        through a panel it trusts, that is enough. After signing out of the app it takes a code. None if it needs one."""
        s, headers = session(self.token()), {}
        if s and (s.get("manage") or app in s.get("out", [])):
            return None
        if (not s or s.get("guest")) and not self.trusted():
            return None
        device, address = self.browser({"agent": self.headers.get("User-Agent"), "address": self.client_address[0]})
        if s:
            new = enter(self.token(), app)
        else:
            token, new = new_session(device, address, app, guest=True), True
            headers["Set_Cookie"] = f"{COOKIE}={token}; Path=/; Max-Age={COOKIE_SECONDS}; HttpOnly; SameSite=Strict{secure}"
        if new:
            record("in", app=app, device=device, address=address, known=True)
        return headers

    def post(self):
        if self.path in ("/send", "/verify", "/signout"):
            return super().post()
        raw = self.body()
        # Pages on other ports of this host send the same cookies, so only this page's own calls count.
        origin, host = self.headers.get("Origin", ""), self.headers.get("Host", "")
        if not host or origin not in (f"http://{host}", f"https://{host}") or self.headers.get_content_type() != "application/json":
            raise Problem("Only Knock's own page can do this.", 403)
        data = self.fields(raw)
        secure = "; Secure" if origin.startswith("https:") else ""
        if self.path in ("/api/send", "/api/verify", "/api/enter"):
            app, label = MANAGE, self.LABEL
            if data.get("app") is not None:
                app, label = data["app"], None
                self.framed(app, data.get("origin"))
            if self.path == "/api/enter":
                known = None if app == MANAGE else self.enter(app, secure)
                return self.send({"signed_in": known is not None}, **(known or {}))
            if self.path == "/api/send":
                return self.send_code(data, app, label)
            device, address = self.browser({"agent": self.headers.get("User-Agent"), "address": self.client_address[0]})
            self.use_code(data, app, device, address, label)
            if app != MANAGE:
                return self.send({"grant": self.grants.make(app, device, address, digest(self.token() or ""))})
            token = new_session(device, address, manage=True)
            return self.send({"ok": True}, Set_Cookie=f"{MANAGE_COOKIE}={token}; Path=/; Max-Age={MANAGE_SECONDS}; HttpOnly; SameSite=Strict{secure}")
        if not self.owner():
            raise Problem("Sign in first.", 401)
        action = getattr(self, "do_" + self.path[5:].replace("-", "_"), None) if self.path in self.ACTIONS else None
        if not action:
            raise Problem("Not found.", 404)
        return self.send(action({k: v.strip() if isinstance(v, str) else v for k, v in data.items()}) or {"ok": True})

    ACTIONS = {f"/api/{a}" for a in ("leave", "signout", "spare", "app-add", "app-address", "app-remove", "channel-add", "channel-test",
                                     "channel-default", "channel-remove", "settings", "app-key", "channel-edit", "telegram-chats",
                                     "trust-add", "trust-remove", "resume", "address")}
    server = None  # the running one; "address" replaces it

    def do_leave(self, data):
        mine = digest(self.token(MANAGE_COOKIE))
        sign_out(lambda k: k == mine)
        record("out", app=self.LABEL)

    def do_signout(self, data):
        """One browser, or with "all" every browser but the one this page is open in."""
        chosen, mine = str(data.get("id") or ""), digest(self.token(MANAGE_COOKIE))
        if data.get("all") is True:
            gone = sign_out(lambda k: k != mine)
            record("ended", app=self.LABEL)
            return {"signed_out": gone}
        if not re.fullmatch(r"[0-9a-f]{16}", chosen):
            raise Problem("No such browser.", 404)
        device = next((s["device"] for k, s in load()["sessions"].items() if k.startswith(chosen)), None)
        if not sign_out(lambda k: k.startswith(chosen)):
            raise Problem("That browser is already signed out.", 404)
        return record("removed", device=device, app=self.LABEL)

    def do_spare(self, data):
        return {"code": spare_code(), "minutes": SPARE_SECONDS // 60}

    def do_app_add(self, data):
        return {"key": add_app(str(data.get("name") or ""), self.addresses(data))}

    def do_app_address(self, data):
        set_addresses(data.get("name"), self.addresses(data))

    @staticmethod
    def addresses(data):
        return re.split(r"[\s,]+", data["addresses"]) if data.get("addresses") and isinstance(data["addresses"], str) else []

    def do_app_remove(self, data):
        remove_app(str(data.get("name") or ""))

    def do_app_key(self, data):
        return {"key": new_key(data.get("name"))}

    def do_channel_add(self, data):
        save_channel(str(data.get("name") or ""), self.channel(data))

    def do_channel_edit(self, data):
        """Change a messenger. A token or topic left empty stays as it is."""
        name, old = str(data.get("name") or ""), config()["channels"].get(data.get("old"))
        if not old:
            raise Problem("No such messenger.", 404)
        if old.get("type", "command") == "command":
            return save_channel(name, old, data["old"])
        given = {k: data.get(k) for k, _, _ in TYPES[old["type"]]}
        moved = "server" in given and str(given["server"] or "").rstrip("/") != str(old.get("server", "")).rstrip("/")
        for key in ("token", "topic"):
            if key in given and not given[key] and old.get(key):
                if key == "token" and moved:
                    raise Problem("For another server, fill in the token again.")  # never send the old one there
                given[key] = old[key]
        return save_channel(name, {**old, **self.channel({**given, "type": old["type"]})}, data["old"])

    def do_telegram_chats(self, data):
        """Who wrote to a new bot. Reading would interrupt another program that uses it, so the owner has to say there is none."""
        token = str(data.get("token") or "")
        if not re.fullmatch(r"\d+:[\w-]+", token, re.A):
            raise Problem("Fill in the bot token first. It looks like 123456:ABC…")
        if data.get("unused") is not True:
            raise Problem("Only for a bot that no other program uses.")
        try:
            chats = [u["message"]["chat"] for u in telegram({"token": token}, "getUpdates", {})["result"] if "message" in u]
        except urllib.error.HTTPError as e:
            raise Problem({401: "Telegram doesn't know this token.", 404: "Telegram doesn't know this token.",
                           409: "Another program uses this bot. Fill in the chat ID yourself."}.get(e.code, f"Telegram answered HTTP {e.code}."), 502) from None
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            raise Problem("Telegram can't be reached.", 502) from None
        found = {str(c["id"]): " ".join(filter(None, (c.get("first_name"), c.get("last_name")))) or c.get("username") or "No name"
                 for c in chats if c.get("type") == "private"}
        return {"chats": [{"id": i, "name": n} for i, n in found.items()]}

    def do_trust_add(self, data):
        add_trust(str(data.get("name") or ""), str(data.get("url") or ""))

    def do_trust_remove(self, data):
        remove_trust(data.get("name"))

    def do_resume(self, data):
        with self.codes.lock:
            self.codes.wrong.clear()
        record("changed", text="Codes resumed")

    def do_address(self, data):
        """Move this page and the login frame, without a restart. The old address goes on for a few seconds, for the answer."""
        ui, port = config().get("ui") or {}, data.get("port")
        host, url = data.get("host"), origins([data["url"]])[0] if data.get("url") else ""
        if host not in (ui.get("host", "127.0.0.1"), "127.0.0.1", *own_addresses()):
            raise Problem("Choose one of this machine's addresses.")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise Problem("The port is a number from 1024 to 65535.")
        moved = (host, port) != (ui.get("host", "127.0.0.1"), int(ui.get("port", 8341)))
        if moved:
            try:
                page = Server((host, port), Page)
            except OSError as e:
                raise Problem(f"{host}:{port} can't be used: {e.strerror}. Nothing saved.", 409) from None
        with configuring() as c:
            c["ui"] = {k: v for k, v in {**ui, "host": host, "port": port, "url": url}.items() if v}
        if moved:
            old, Page.server = Page.server, page
            threading.Thread(target=page.serve_forever, daemon=True).start()
            if old:
                threading.Timer(3, lambda: (old.shutdown(), old.server_close())).start()
        record("changed", text="Address of this page changed")
        return {"url": page_url(config())}

    @staticmethod
    def channel(data):
        """The settings of a messenger, checked."""
        kind = data.get("type")
        if kind not in TYPES or kind == "command":  # a command could run anything on this machine
            raise Problem("Add this type on the server: knock channel add NAME")
        made = {"type": kind}
        for key, question, default in TYPES[kind]:
            value = data.get(key) or ("" if default == "random" else default)
            if value and (not isinstance(value, str) or len(value) > 500 or not value.isprintable()):
                raise Problem(f"Not a valid {key}.")
            if not value and not (key == "token" and default == ""):
                raise Problem(f"Fill in the {key}.")
            if key == "server" and not re.match(r"https?://[^/]", value):
                raise Problem("The server address starts with https:// or http://")
            if value:
                made[key] = value
        return made

    def do_channel_test(self, data):
        name = data.get("name")
        if name not in config()["channels"]:
            raise Problem("No such messenger.", 404)
        if not deliver(name, HELLO):
            raise Problem(f"{name} could not send the test message. The service log says why.", 502)

    def do_channel_default(self, data):
        change_channel("default", data.get("name"))

    def do_channel_remove(self, data):
        change_channel("remove", data.get("name"))

    def do_settings(self, data):
        text, days = data.get("message"), data.get("days")
        if not isinstance(text, str) or "{code}" not in text or len(text) > 300:
            raise Problem("The message needs {code} in it, and at most 300 characters.")
        if type(days) is not int or not 1 <= days <= MAX_DAYS:
            raise Problem(f"Days is a number from 1 to {MAX_DAYS}.")
        with configuring() as c:
            c.update(message=text, days=days)
        record("changed", text="Settings changed")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        """A phone that drops its connection is not worth a traceback in the log."""
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


def serve_page(ui):
    """After a restart of the machine its network address can take a while to appear; the apps don't wait for that."""
    address, told = (ui.get("host", "127.0.0.1"), int(ui.get("port", 8341))), False
    while True:
        try:
            page = Server(address, Page)
            break
        except OSError as e:
            if not told:
                print(f"page on {address[0]}:{address[1]}: {e.strerror}; trying again", file=sys.stderr, flush=True)
            told = True
            time.sleep(5)
    Page.server = page
    print(f"Its page on http://{address[0]}:{address[1]}/", flush=True)
    page.serve_forever()


def main(args):
    action = args[0] if args else "help"
    if action == "serve":
        c = config()
        server = Server((c.get("host", "127.0.0.1"), int(c.get("port", 8340))), Handler)
        print(f"Knock on http://{server.server_address[0]}:{server.server_address[1]}/", flush=True)
        if c.get("ui"):
            threading.Thread(target=serve_page, args=(c["ui"],), daemon=True).start()
        return server.serve_forever()
    if action == "setup":
        return setup("--first" in args)
    if action == "code":
        return print(f"{spare_code()}\nWorks once, for {SPARE_SECONDS // 60} minutes. Type it in an app's login where it asks for a code.")
    if action == "apps":
        return print("\n".join(config().get("apps", {})) or "No apps yet: knock app add NAME")
    if action == "app":
        verb, name = (args[1:] + ["", ""])[:2]
        if verb not in ("add", "address", "remove") or not name:
            sys.exit("Usage: knock app add|address NAME [ADDRESS...], or knock app remove NAME")
        if verb == "add":
            return print(add_app(name, args[3:]))
        if verb == "address":
            set_addresses(name, args[3:])
            return print(f"{name} opens the login frame from: {', '.join(origins(args[3:])) or 'nowhere'}")
        remove_app(name)
        return print(f"Removed {name}.")
    if action == "channels":
        return print("\n".join(f"{n:<20} {c.get('type', 'command')}" for n, c in config()["channels"].items()) or "None yet: knock channel add NAME")
    if action == "channel":
        verb, name = (args[1:] + ["", ""])[:2]
        if verb not in ("add", "default", "remove") or not name:
            sys.exit("Usage: knock channel add|default|remove NAME")
        if verb == "add":
            check_name(name)
            if name in config().get("channels", {}):
                sys.exit(f"{name} already exists; remove it first")
            return add_channel(name)
        change_channel(verb, name)
        return print(f"Removed {name}." if verb == "remove" else f"{name} is now the default.")
    if action == "devices":
        for key, s in sorted(load()["sessions"].items(), key=lambda i: -i[1]["seen"]):
            print(f"{key[:8]}  {s['device']:<24} {s['address']:<16} last used {time.strftime('%Y-%m-%d %H:%M', time.localtime(s['seen']))}"
                  + (f"  signed out of {', '.join(s['out'])}" if s.get("out") else ""))
        return None
    if action == "signout":
        count = sign_out((lambda k: k.startswith(args[1])) if len(args) > 1 and args[1] else (lambda k: True))
        if count:
            record("ended" if len(args) < 2 else "removed", app="the server's command line", device="A browser")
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
    try:
        main(sys.argv[1:])
    except Problem as e:
        sys.exit(str(e))
