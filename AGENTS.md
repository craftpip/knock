# Agent notes for Knock

Read README.md first: it holds the settings, messengers and commands. `PROTOCOL.md` is the contract with apps: change it together with the code.

- Python standard library only: the service is one file, `knock.py`. Its pages are `login.html` (the login, also shown in a frame over an app), `ui.html` (the owner's page) and `knock.js` (what an app loads). They may run no script or style but their own inline ones.
- `LOGIN.md` says how an app adds the login: the frame, or a page of its own. Keep it in step with the protocol and `login.html`.
- An app never opens because the browser is signed in to another one. Its login page stays until the user presses “Sign in with Knock”; only then may Knock skip the code.
- The owner's page needs its own code: an app's sign-in or a trusted one must never open it. It must not add `command` messengers: those can run anything. It must not read messages of a Telegram bot unless the owner says no other program uses it, send a stored token to a new server, or accept another login that says yes to a stranger. Never put a code, token or key in the history (`record`).
- Never log or print a code that was sent, and never store a session token unhashed.
- Messenger tokens live only in the config file. Never log an exception's text from sending: it can hold a token.
- Before adding Knock to an app, ask the owner which way they want: the pop-up (`knock.js`) or a login page of its own.
- When adding Knock to an app that has a login, add it as an extra option beside that login. Never replace or remove the existing one.
- App keys are stored as hashes only. `knock app add` prints a key once; never put one in a repo or a web page.
- Run `python3 test.py` before `./deploy.sh`.
- This repo is public: no real host names, addresses, bots or tokens. Those go in `.deploy` and `CLAUDE.local.md`, which git ignores.
- `BRAND.md`: logo, colours and voice, for the website and README.
