<h1><picture><source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.svg"><img src="docs/logo.svg" height="48" alt="Knock"></picture></h1>

Easy login for all the apps in your home lab. You don't have to remember a login for each one: your own bot sends you a one-time code on Telegram, Matrix or ntfy, you type it in, and you are in. Your apps stay locked to everyone else.

Each app shows its own login page until you choose **Sign in with Knock**. After the first code, that one click is enough in your other apps on the same host. Sign out of one and the others stay signed in.

**[Website](https://craftpip.github.io/knock/)** · [Install](#install) · [Protocol](PROTOCOL.md) · [Login page guide](LOGIN.md)

It works like “Sign in with Google”: an app adds one script tag, Knock's login opens over it in a frame, and the app's server gets a callback. Only, it asks for a code from your bot instead of a password. An app can also [build its own login page](LOGIN.md#a-login-page-of-your-own). Plain Python, no dependencies.

**Is it for you?** An app has to [support Knock](LOGIN.md), so it suits apps you write or can change. It doesn't put a login in front of other software by itself.

## Install

On a Linux machine that is always on, with Python 3.9 or newer and systemd:

```sh
git clone https://github.com/craftpip/knock.git
cd knock && ./install.sh
```

It asks at which address its page should open, then shows a link and a one-time code. Open the link, type the code, and the page takes you through the rest: connect your messenger, get a test message, add your first app.

It runs as a user service. To keep it running while you are logged out: `sudo loginctl enable-linger $USER`.

Code too old, or locked out later? `~/.local/bin/knock setup` shows a new one. You can also do it all [with commands](#commands).

The calls, for anyone connecting an app: **[PROTOCOL.md](PROTOCOL.md)**. How to build an app's login page: [LOGIN.md](LOGIN.md).

## Its own page

Signed-in browsers, the history of logins and wrong codes, your apps, messengers, settings and these guides, at the address you chose in the setup. To move it, use Settings on the page or `knock setup`. Until you choose, that is `http://127.0.0.1:8341`, which opens only on the machine Knock runs on. The login frame comes from the same address, and apps on other machines or in containers can make their calls there, with their key. It may have the same port as `host` if the addresses differ.

- It needs a code of its own, for “Knock settings”. Being signed in to an app doesn't open it. The sign-in ends after 12 hours.
- It never shows messenger tokens, ntfy topics or app keys; a new key is shown once.
- It accepts the login of another panel only if that panel says no to a stranger.
- It can't add a messenger of the type `command`, because that could run anything on the machine. Do that on the server.
- The history keeps the last 1000 or more events in `~/.local/state/knock/log.jsonl`, never a code.
- Without `ui` in the config there is no page and no frame.

## What an app does

Use [Sign in with Knock](LOGIN.md#sign-in-with-knock), or do it all yourself. **Connecting someone else's app? Ask its owner first which of the two they want.**

If the app already has a login, Knock is added **next to it as another option**, never instead of it: see [LOGIN.md](LOGIN.md#adding-knock-to-an-app-that-already-has-a-login).

1. On each request, ask `/check`. Anything but `200`, or no answer, means not signed in through Knock. Remember a yes for at most 20 seconds.
2. Signed out: show your own login, built as [LOGIN.md](LOGIN.md) recommends. Its button calls your server, which calls `/send`. Keep `request` in the page.
3. The user types the code; your server calls `/verify` and sets the cookie:
   `Set-Cookie: <cookie>=<token>; Path=/; Max-Age=<max_age>; HttpOnly; SameSite=Strict`
4. Refuse changes whose `Origin` is not your own: pages on other ports send the same cookie.

Browsers share cookies between ports of one host, so after a code for one app at `192.168.1.10`, Knock knows the browser in all of them. Each still waits for “Sign in with Knock”; then it opens without a new code. An app with a login page of its own asks for a code. An app on another host or name can use Knock too, but gets its own sign-in.

Example: [Termy](https://github.com/craftpip/termy), in `auth.js` and `ui/signin.js`.

## Settings

`~/.config/knock/config.json`, read again on every request (except `host`, `port` and `ui`):

| Key | What it is |
|---|---|
| `channels` | The messengers that can send codes (below). The first is the default. |
| `apps` | Registered apps, with a hash of each key |
| `addresses` | For each app, where you open it in the browser. Only these may show the login frame. |
| `ui` | `host` and `port` of Knock's own page and the login frame; `url` too if browsers reach it through another address, such as a reverse proxy |
| `trust` | Other sign-ins to accept instead of a code when you press “Sign in with Knock”: name → address that answers 200 only to signed-in browsers |
| `message` | What the bot sends: any text with `{code}` in it, and `{app}` or `{minutes}` if you like. Without `{code}`, Knock uses its own text. |
| `days` | A browser is signed out after this long without use, and after 90 days in any case |
| `host` | Where Knock listens: `127.0.0.1`, only for apps on the same machine. Apps on other machines or in containers use the address under `ui` instead. Calls are plain HTTP. |

### Messengers

`knock channel add NAME` asks for the details, sends a test message, and saves only if that was sent. `NAME` is what users read in "NAME sent you a code". Or write it into `channels` yourself:

```json
"channels": {
  "Telegram": { "type": "telegram", "token": "123:ABC", "chat": "987654" },
  "Matrix":   { "type": "matrix", "server": "https://matrix.org", "token": "…", "room": "!abc:matrix.org" },
  "Phone":    { "type": "ntfy", "server": "https://ntfy.sh", "topic": "a-long-random-name", "token": "only if the topic needs one" },
  "My bot":   { "type": "command", "command": ["/usr/local/bin/my-bot", "send"] }
}
```

- **Telegram:** use a bot you already have, or make one with @BotFather, and copy its token. Knock only sends with it, which doesn't disturb an agent that uses the same bot. For a new bot, the setup can find the chat ID after you write to it. For a bot already in use, enter the ID yourself: in a private chat it is your Telegram user ID.
- **Matrix:** use a separate account for sending, and invite it to a room with you. Knock doesn't encrypt, so make the room without encryption.
- **ntfy:** anyone who knows the topic can read the codes, and so sign in. Let the setup make a random one, or use a protected topic on your own server.
- **Command:** for any other messenger. It gets the message on stdin; exit code 0 within 45 seconds means sent. `type` may be left out.

#### Use the bot of an agent you already have

Ask your coding agent, on the machine Knock runs on:

> Add a messenger to Knock. Use the Telegram bot from my Hermes profile NAME. Follow https://github.com/craftpip/knock#messengers

For the agent: add one entry to `channels` in Knock's config, leave the other agent's files as they are, never print a token, and finish with `knock test NAME`.

- **Hermes:** `"command": ["/full/path/to/hermes", "-p", "PROFILE", "send", "-q", "-t", "telegram"]`. It sends to the profile's home channel and no token is copied; leave out `-p PROFILE` for the default profile. `matrix` and its other platforms work the same way.
- **OpenClaw:** a `telegram` entry. `token` is `channels.telegram.botToken` in `~/.openclaw/openclaw.json`, or the bot's own entry under `accounts`; `chat` is your Telegram user ID, often listed in `allowFrom`.

Only send codes to a private chat: everyone in a group could read them.

The file holds these tokens: keep it at mode 600 and out of any repo.

## Commands

    knock setup            choose the address of the page; a link and a code to open it
    knock app add NAME [ADDRESS...]   register an app; prints its key once
    knock app address NAME [ADDRESS...]   change where its login frame may open
    knock app remove NAME
    knock apps
    knock channel add NAME       set up a messenger
    knock channel default NAME   use it unless an app asks for another
    knock channel remove NAME
    knock channels
    knock code             a spare code, for when the messenger is down
    knock devices          signed-in browsers
    knock signout [ID]     sign out one, or all
    knock test [CHANNEL]   send a test message

## Limits

- Codes: 6 digits, 2 minutes, one use, 5 tries, only for the app and request that asked. One per 20 seconds, 5 per 15 minutes, for all apps together.
- 20 wrong codes in a day, from everyone together, pause codes. A spare code still works.
- A sign-in ends after 90 days, however often it is used.
- Spare codes: 8 digits, 10 minutes, one use, no `request` needed.
- Anything that can read the chat can read the code, including the bot's own account.
- Every service on the host gets the cookie, so only run services there that you trust.
- Plain HTTP, home network and WireGuard only. Don't publish it as it is.

## Work on it

`python3 test.py` runs the tests. `./deploy.sh HOST:/FOLDER` copies it to another machine over SSH, installs it and restarts the user service `knock`. Sessions are kept in `~/.local/state/knock/state.json`, as hashes.
