# Add Knock's login to an app

> **Ask first.** There are two ways to do this. Before you write any code, ask the app's owner which one they want: the pop-up, or a login page of their own. That goes for coding agents too: don't choose for them.

Two ways. Both can stand beside a login the app already has.

1. **Sign in with Knock**, recommended: Knock's own login opens in a frame over your page, like “Sign in with Google”. You add one script tag and one callback.
2. **[A login page of your own](#a-login-page-of-your-own)**, in your app's style. More work.

The calls themselves are in [PROTOCOL.md](PROTOCOL.md).

## Sign in with Knock

It works like OAuth's code flow: the user signs in at Knock, your page gets a one-time grant, and your server swaps it for a session with its own key. It is not an OAuth 2.0 or OpenID Connect server, so ready-made OAuth clients can't connect to it.

```
your page      button  ──►  Knock's login in a frame  ──►  the code from your bot
your page      ◄──  a grant, good once for 60 seconds
your server    POST /verify with the grant and your key  ──►  Knock
your server    ◄──  a token: set it as a cookie, done
```

**1. Register the app** on Knock's page, or with `knock app add NAME http://192.168.1.10:3000`. The address is where you open the app in your browser; add each one you use. Keep the key it prints in your server's config.

**2. On your login page**, where the button should be:

```html
<script src="http://192.168.1.10:8341/knock.js" data-app="NAME" data-callback="/knock/callback"></script>
```

It makes a button “Sign in with Knock”. Pressing it opens the login; no code is sent until the user asks for one there. To use a button of your own, add `data-button="#its-id"`; it gets the Knock icon.

**3. On your server**, the callback. It gets `{"grant": "…"}` as JSON. In Python:

```python
# POST /knock/callback. Refuse it unless Origin is your own address and the body is JSON.
request = urllib.request.Request("http://127.0.0.1:8340/verify", json.dumps({"grant": data["grant"]}).encode(),
                                 {"Authorization": f"Bearer {KNOCK_KEY}"})
with urllib.request.urlopen(request, timeout=10) as answer:
    s = json.load(answer)
set_cookie = f"{s['cookie']}={s['token']}; Path=/; Max-Age={s['max_age']}; HttpOnly; SameSite=Strict"
# Answer 200 with that Set-Cookie and {"ok": true}. The page reloads by itself.
# If Knock answers an error, pass on its status and {"error": "text"}: the frame shows it.
```

**4. On each request**, ask `/check` as [PROTOCOL.md](PROTOCOL.md#get-check) says, and add [sign-out](#4-add-sign-out).

- The callback must work while signed out.
- If your app sends a `Content-Security-Policy`, allow Knock's address in `script-src` and `frame-src`.
- An app on `https://` can only load Knock over `https://` too: put Knock's page behind the same reverse proxy.
- The script runs in your page, so load it only from a Knock you run yourself.

## Adding Knock to an app that already has a login

**Add Knock as one more way to sign in, side by side with the login that is there. Never replace, hide or remove the existing login.** Only the app's owner may decide to do that later.

- **Both work.** A browser is signed in if the app's own session says so, *or* if Knock's `/check` says yes. Leave the existing accounts, passwords, sessions and cookies as they are, and don't name a cookie of your own `knock`.
- **Off until it is set up.** Knock's address and key go in the app's config. Without them the app looks and works exactly as before.
- **One page, two choices.** Keep the existing form where it is. Below it put a line with "or", then Knock's button: the frame's, or **Get OTP from CHANNEL** on a page of your own.
- **Independent.** If Knock is down, the existing login still works, and the other way round.
- **Apps with several users:** Knock says only that its owner is at the door, not which user it is. Let the app's config name the one account that a code signs in to, and never guess it. Until it is named, don't offer Knock.

An app with no login yet gets Knock alone.

To have a coding agent do it, tell it:

> Add Knock to this app as an extra login option, next to the existing login. First ask me which way I want: the “Sign in with Knock” pop-up, or a login page of our own. Don't remove or change the existing login. Follow https://github.com/craftpip/knock/blob/main/LOGIN.md and https://github.com/craftpip/knock/blob/main/PROTOCOL.md.

## A login page of your own

If the frame doesn't suit your app, build the page as below. It then works and reads the same as Knock's own.

    browser  ──►  your server  ──►  Knock  ──►  messaging bot  ──►  the user's chat

The page talks only to your server. Your server holds the app key and talks to Knock.

## 1. Get a key

On the machine Knock runs on: `knock app add NAME`. It prints the key once. Keep it in your server's config, never in the page or the repo. `NAME` appears in the message the user gets, so use the app's real name.

## 2. Add the routes to your server

| Route | What your server does | Answer to the page |
|---|---|---|
| any page, signed out | asks `/check` | `401` with the login page, in place, no redirect |
| any API call, signed out | asks `/check` | `401` and `{"error": "Sign in first."}` |
| `POST /api/sign-in/send` | calls `/send` | `request`, `channel`, `seconds` |
| `POST /api/sign-in/verify` | calls `/verify` with `request`, `code`, `agent`, `address`, then sets the cookie | `{"ok": true}`, never the token |
| `POST /api/sign-out` | calls `/signout` with the browser's `Cookie` header; sets a cookie only if the answer has a `token` | `signed_out` |

The cookie, with the values `/verify` returned:

    Set-Cookie: <cookie>=<token>; Path=/; Max-Age=<max_age>; HttpOnly; SameSite=Strict

Rules for these routes:

- The three `POST` routes work only with a JSON body and an `Origin` that is your own address. Refuse the rest with `403`. The two sign-in routes must work while signed out.
- Take `agent` from the `User-Agent` header and `address` from the connection, never from the page's JSON.
- Wait up to 60 seconds for `/send`: the bot can be slow. A few seconds is enough for `/check`.
- Pass Knock's errors on as `{"error": "text"}` with the same status. Two exceptions: `403` from Knock means your key is wrong, and no answer means Knock is down. Answer `502` for both.
- If `/check` fails for any reason, the user is not signed in through Knock. The app's own session, if it has one, still counts.
- Send the login page with `Cache-Control: no-store` and `Content-Security-Policy: frame-ancestors 'none'`.

## 3. Build the page

One narrow column, readable at 320 px wide, in your app's own colours, light and dark. From top to bottom:

1. Your logo and the heading **Sign in to NAME**.
2. One line saying what happens now.
3. The code field and the **Sign in** button, only once there is a code to type.
4. The error, if any.
5. The other ways on: a new code, or a spare code.

With an existing login on the page, that form comes first, then "or", then Knock's button:

```
Sign in to NAME

[ Username            ]
[ Password            ]
[       Sign in       ]
 ───────── or ─────────
[ Get OTP from CHANNEL ]
   Use a spare code
```

Once a code is sent, the code field takes the place of the form, with **Use my password** below it to go back.

### The states

| State | The line says | Main button | Other buttons |
|---|---|---|---|
| Start | Get your one-time code (OTP) from CHANNEL. | Get OTP from CHANNEL | Use a spare code |
| Sending | (same) | Sending… (disabled) | (disabled) |
| Code sent | CHANNEL sent you an OTP. It works for 2 minutes. | Sign in | Get a new OTP · Use a spare code |
| Checking | (same) | Signing in… (disabled) | (disabled) |
| Expired | That OTP has expired. | Get a new OTP | Use a spare code |
| Spare code | Type your 8-digit spare code. | Sign in | Get OTP from CHANNEL |

`CHANNEL` is the messenger's name: from `channels` in `/info` before sending, then the `channel` from `/send`. With several, the start line says “by message” and the button names the chosen one. The minutes are the `seconds` from `/send` ÷ 60. Don't write either into the page.

### More than one messenger

Knock may have several. To let the user choose, your server reads `channels` from `/info` and gives the names to the page. If there are two or more, show them as radio buttons above **Get OTP from CHANNEL**, with the first one chosen, and pass the choice on as `channel` in `/send`. With one, show nothing.

### The code field

- One text input, not six: paste, autofill and screen readers then just work. Six boxes are only drawn over it, as `login.html` does.
- `<input inputmode="numeric" autocomplete="one-time-code" aria-label="Code">`. Not `type="number"`: it drops leading zeros.
- Accept spaces. `knock code` prints spare codes as `1234 5678`, and Knock ignores anything that is not a digit.
- Focus it as soon as it appears. Submit by itself at 6 digits, or 8 for a spare code; keep the button and Enter working too.
- After a wrong code, empty the field and keep the focus in it.

### Behaviour

- **Keep the request.** Save `request`, `channel` and the expiry time in `sessionStorage`. Phones often reload the page while the user is in the chat app, and without `request` the code is useless. Never save the code.
- **Space out codes.** Knock sends at most one every 20 seconds. Disable **Get a new OTP** for that long and show the wait.
- **Spare codes need no request.** Send `request` as an empty string. Always offer this way in: it is the only one when the messenger is down.
- **After signing in, reload the page.** The same address now answers with the app, so the user lands where they were going. Clear what you saved.
- **Check before you show it.** When a link in another app or site opens yours, the browser holds the cookie back once. So let the page first ask your server whether the browser is signed in, and reload if so. After that the login stays until the user signs in; it never moves on by itself.
- **One call at a time.** Ignore clicks while a call is running.

### Errors

Show the server's `error` text as it is; Knock writes it for the user. Keep what the user typed and leave every way on available.

| Status | When | What the page does |
|---|---|---|
| `401` | wrong or expired code | show the text, select the code |
| `429` | too many codes | show the text, stay in the same state |
| `502` | the bot, Knock or the key failed | show the text, keep **Use a spare code** in view |
| no answer | your server is unreachable | "Can't reach NAME. Check your connection and try again." |

### Accessibility

- The state line has `role="status"` and the error `role="alert"`, so both are read out. Don't put a ticking countdown in either.
- Link the error to the field with `aria-describedby`, and set `aria-invalid` while it shows.
- Visible focus on everything, text contrast of at least 4.5:1, buttons at least 44 px high.

## 4. Add sign-out

Put **Sign out** in your app's menu or settings, calling `POST /api/sign-out`. It signs the browser out of your app only; the user's other apps stay signed in.

- Don't clear the cookie: the other apps on the host use the same one.
- If the app has its own login too, end that session as well: one **Sign out** button ends both.
- Forget any remembered yes, then reload the page. It now shows the login.
- A `401` from `/signout` means the browser was already signed out. Treat it as done.

## 5. Check it

- [ ] The login that was there before still works, also with Knock stopped or not set up.
- [ ] Signed out, a deep link shows the login, and signing in lands on that link.
- [ ] The right code signs in; a wrong one shows "Wrong code." and can be retyped.
- [ ] Reloading the page after a code was sent still accepts that code.
- [ ] After 2 minutes the page says the code has expired and offers a new one.
- [ ] A spare code from `knock code` works, with and without its space.
- [ ] With Knock stopped, nobody gets in with a code and the page says why.
- [ ] A `POST` from another origin or port gets `403`.
- [ ] The app key and the token appear in no page, answer or log.
- [ ] It works with the keyboard alone, at 320 px, and in dark mode.
- [ ] Sign-out brings back the login, also after a reload, and your other apps stay signed in.
