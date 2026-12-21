# The Knock protocol

How an app signs its users in through Knock. Any language will do: it is HTTP calls with JSON. With [Sign in with Knock](LOGIN.md#sign-in-with-knock) an app needs only `/verify`, `/check` and `/signout`; with a login page of its own, also `/send`.

**Ask the app's owner first which way they want:** Knock's login as a pop-up over the app, or [a login page of their own](LOGIN.md#a-login-page-of-your-own).

**If the app already has a login, add Knock next to it as another option. Don't replace it.** [How to do that](LOGIN.md#adding-knock-to-an-app-that-already-has-a-login).

## Who does what

| Part | Role |
|---|---|
| **Browser** | Shows the app's login, or Knock's in a frame. Never sees the app key. |
| **App server** | Holds the app key, makes every call below, sets the cookie. |
| **Knock** | Makes and checks codes, keeps sessions, chooses the messenger. |
| **Messenger** | Brings the code to the user: Telegram, Matrix, ntfy or any command. Set up in Knock; apps only see its name. |

```
Browser            App server               Knock            Messenger
   │ send me a code    │                       │                  │
   ├──────────────────►│ POST /send            │                  │
   │                   ├──────────────────────►│ "Your app code…" │
   │                   │                       ├─────────────────►│ ──► user
   │     request       │ request, channel      │                  │
   │◄──────────────────┤◄──────────────────────┤                  │
   │ request + code    │                       │                  │
   ├──────────────────►│ POST /verify          │                  │
   │                   ├──────────────────────►│                  │
   │    Set-Cookie     │ token                 │                  │
   │◄──────────────────┤◄──────────────────────┤                  │
   │ any page + cookie │ GET /check            │                  │
   ├──────────────────►├──────────────────────►│                  │
   │     the page      │ 200                   │                  │
   │◄──────────────────┤◄──────────────────────┤                  │
```

## Rules for every call

- Register the app once with `knock app add NAME`. Send the key it prints with each call: `Authorization: Bearer <key>`. Keep it on the server.
- `POST` bodies are JSON objects of at most 4096 bytes, with a `Content-Length`. Answers are JSON.
- An error is `{"error": "text"}`, written to be shown to the user.
- Knock answers only private network addresses, over plain HTTP. Don't put it on the internet.
- Ignore fields you don't know: more may be added.

## POST /send

Sends a code to the user.

```json
{ "channel": "Telegram" }
```

| Field | |
|---|---|
| `channel` | Optional: a name from `/info`. Without it, Knock uses its default. |

`200`:

```json
{ "request": "q1w2e3…", "channel": "Telegram", "seconds": 120 }
```

The user gets one line, with the name the app was registered under: "Knock knock! Your Media code is 482913". Knock's owner can change the text (`message` in its config).

Only this `request`, from this app, can use the code. Give it to the page. The answer comes once the messenger has taken the message, so allow 60 seconds.

## POST /verify

Checks a code and starts a session.

```json
{ "request": "q1w2e3…", "code": "123456", "agent": "Mozilla/5.0 …", "address": "10.0.0.9" }
```

`agent` is the browser's `User-Agent` and `address` its IP address. They name the browser in `knock devices`.

`200`:

```json
{ "token": "…", "cookie": "knock", "max_age": 7776000 }
```

Set it in the browser, and keep the token nowhere else:

    Set-Cookie: <cookie>=<token>; Path=/; Max-Age=<max_age>; HttpOnly; SameSite=Strict

**With the login frame**, send what it gave you instead. Knock already knows the browser:

```json
{ "grant": "…" }
```

The answer is the same. A grant works once, within 60 seconds, and only with the key of the app it was made for.

`401` means the code or the grant is wrong, used or expired. An 8-digit spare code, made with `knock code`, needs no `request`.

## GET /check

Is this browser signed in? Pass on its `Cookie` header, and its IP address as `X-Forwarded-For`.

`200` is yes:

```json
{ "by": "code", "device": "Chrome on Android" }
```

`by` is `code`, or the name of another sign-in that Knock trusts; `device` is then `null`. `401` is no. **Treat everything else, and no answer, as no.** You may remember a yes for up to 20 seconds.

## POST /signout

Signs this browser out of **your app only**; its other apps stay signed in. Pass on the browser's `Cookie` header, with `{}` as the body.

`200` gives `{"signed_out": 1}`. From then on `/check` answers `401` to your app for this browser, even if a sign-in that Knock trusts would let it in, until it signs in with a new code.

- **Don't clear the cookie.** Other apps on the host use the same one.
- If the answer also has `token`, `cookie` and `max_age`, set that cookie as after `/verify`. This happens when a trusted sign-in had let the browser in: the cookie remembers that it left.
- `401` means the browser was already signed out of your app. Treat it as done.

`{"all": true}` ends the code sessions of every browser, in every app.

## The login frame

Knock's page server (port 8341, `ui` in its config) has these for browsers. `knock.js` does all of this for you.

| | |
|---|---|
| `GET /knock.js` | The script an app's login page loads |
| `GET /login?app=NAME&origin=ORIGIN` | The login, for an iframe. `403` unless the owner registered `ORIGIN` for that app; no other page can show it. |

The frame tells the page around it, with `postMessage` and only at that origin:

- `{"knock": "grant", "grant": "…"}`: the code was right. Post the grant to your own server.
- `{"knock": "ready"}`: the login is there. If this doesn't come, take the frame away again.
- `{"knock": "signed-in"}`: this browser is signed in to your app already, so no code was sent. Reload the page. This happens when a link in another app or site opened yours: the browser then holds the cookie back once.
- `{"knock": "close"}`: the user closed it.

Check `event.origin` and `event.source`. Answer `{"knock": "error", "error": "text"}` to show an error in the frame.

## GET /info

```json
{ "app": "My panel", "channels": ["Telegram", "Phone"], "cookie": "knock", "max_age": 7776000,
  "frame": { "url": "http://192.168.1.10:8341", "addresses": ["http://192.168.1.10:3000"] } }
```

The first channel is the default. `frame` says where the login frame is and from which addresses your app may open it, or is `null`. If the page is open at another address, offer your other login there. `GET /health` answers `{"ok": true}` and needs no key.

## Statuses

| Status | Meaning | What the app does |
|---|---|---|
| `400` | malformed call, or no such channel | fix the call |
| `401` | not signed in, or a bad code | show the login, or the error |
| `403` | unknown app key, or not a private address | log it; tell the user `502` |
| `404` | no such call | fix the call |
| `429` | too many codes, or too many wrong ones | show the error |
| `500` | a fault in Knock | treat as no |
| `502` | the messenger could not send | show the error; offer another channel or a spare code |

## Limits

| | |
|---|---|
| Code | 6 digits, 2 minutes, one use, 5 tries |
| Spare code | 8 digits, 10 minutes, one use, 5 tries |
| Sending | one per 20 seconds and 5 per 15 minutes, for all apps together |
| Wrong codes | 20 a day, for everyone together. Then only a spare code works. |
| Session | ends after 30 days without use (`days` in Knock's config), and after 90 days in any case |

## What an app must do

1. Keep the key and the token out of pages, answers, logs and repos.
2. Let nobody in through Knock without a `200` from `/check`. An existing login of the app keeps working beside it.
3. Refuse changes whose `Origin` is not its own. Browsers share cookies between ports of one host, so other apps' pages send the same cookie.
4. Take `agent` and `address` from the connection, not from what the page claims.
5. Accept a grant only in a `POST` with a JSON body and your own `Origin`, and never log it.

## Try it

With `knock app add Test`, and its key in `KEY`:

```sh
K=http://127.0.0.1:8340
curl -H "Authorization: Bearer $KEY" $K/info
curl -H "Authorization: Bearer $KEY" -d '{}' $K/send
curl -H "Authorization: Bearer $KEY" -d '{"request": "…", "code": "…"}' $K/verify
curl -H "Authorization: Bearer $KEY" -H "Cookie: knock=…" $K/check
```

## Adding a messenger

Knock's owner does this, not the app: `knock channel add NAME`, or by hand in Knock's config file. See [Messengers](README.md#messengers).
