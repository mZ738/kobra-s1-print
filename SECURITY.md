# Security policy

## Supported versions

Only the latest release receives fixes.

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private vulnerability reporting instead: **Security → Report a vulnerability** on this repository.

Include what you found, how to reproduce it and which version you used. You will get an answer as soon as possible; this is a hobby project, so please allow a few days.

## Things to know when you run the app

- Without `AUTH_USER` the app has **no login**. Anyone who can reach it can upload files, start and cancel prints and change the printer settings. Run it only in a trusted network or behind a reverse proxy with authentication or an access list.
- Write requests are only accepted from the app's own origin, which blocks requests from other websites in the browser.
- The printer's LAN mode itself has no user authentication beyond what the printer provides; keep the printer in a trusted network as well.
