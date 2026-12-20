# Agent notes for Knock

Read README.md first: it holds the settings, messengers and commands. `PROTOCOL.md` is the contract with apps: change it together with the code.

- Python standard library only, one file. Knock has no pages: each app shows its own login.
- `LOGIN.md` is the standard for the login page each app builds. It is documentation only: don't add a page here. Keep it in step with the protocol.
- Never log or print a code that was sent, and never store a session token unhashed.
- Messenger tokens live only in the config file. Never log an exception's text from sending: it can hold a token.
- When adding Knock to an app that has a login, add it as an extra option beside that login. Never replace or remove the existing one.
- App keys are stored as hashes only. `knock app add` prints a key once; never put one in a repo or a web page.
- Run `python3 test.py` before `./deploy.sh`.
- This repo is public: no real host names, addresses, bots or tokens. Those go in `.deploy` and `CLAUDE.local.md`, which git ignores.
- `BRAND.md`: logo, colours and voice, for the website and README.
