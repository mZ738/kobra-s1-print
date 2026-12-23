# Contributing

Thanks for your interest. This is a small hobby project for the Anycubic Kobra S1 in LAN mode; issues and pull requests are welcome.

## Before you start

- **Bugs:** open an issue with the bug template. Include the app version (footer of the page), the printer model and firmware, whether an ACE is attached, and what you expected.
- **Features:** open an issue first so we can agree on the scope before you write code.
- **Security problems:** do not open a public issue – see [SECURITY.md](SECURITY.md).

## Running it locally

```sh
docker compose up -d --build
```

The app runs on `http://localhost:8080/`. Without a printer IP the printer part stays off, so you can work on upload, slicing and the history without hardware.

## How the code is organised

| File | Content |
|---|---|
| `app/main.py` | Web app (Starlette): routes, slicing, settings, history, error codes |
| `app/printer.py` | Printer connection over LAN (HTTP + MQTT/TLS), ACE data |
| `app/spools.py` | Spool tracking per ACE slot |
| `app/migrate.py` | One-time conversion of 1.x data files at start-up |
| `app/transform.py`, `app/as_printed.py` | Scale/rotate models before slicing; "as printed" view of the sliced plate |
| `app/static/` | Front end without a build step: `index.html`, `app.js` (ES module), `i18n.js` (texts in English and German), `style.css` |
| `tests/` | Tests with the Python standard library only: `python -m unittest discover -s tests` |

## Guidelines

- **No build step and no new runtime dependencies** without discussing it first. Front-end libraries are vendored in the Docker build and pinned by SHA-256 in `vendor.sha256` or the `Dockerfile`.
- **Language:** code, comments, documentation and commit messages are English. The user interface is English and German: every visible text, `aria-label` and announcement goes through `t()` in `app/static/i18n.js` and needs an entry in **both** dictionaries. Static texts in `index.html` use `data-i18n` (or `data-i18n-aria-label`, `-title`, `-placeholder`). Server errors return a stable `code` (plus `params`) and an English `message`; add the code as `err.<code>` to both dictionaries.
- **Accessibility:** keep WCAG 2.2 AA – keyboard operable, state never shown by colour alone, animations off with `prefers-reduced-motion`.
- **Printer commands:** anything that starts, stops or changes a print must say which printer it targets and must not act on stale data.
- **No Anycubic code, images or other assets** in the repository. Describe the protocol in your own words and link the source.
- Keep changes focused; one topic per pull request.

## Testing

The automated tests (`tests/`) only cover the data migration. Please describe in the pull request what you tested, for example:

- with a real printer (model, firmware, ACE yes/no) or without a printer,
- in which browsers (desktop and phone),
- light and dark mode, keyboard only,
- in English and German.

## Versioning and changelog

Releases follow [Semantic Versioning](https://semver.org/):

- **patch** (`1.12.1`): bug fixes, no new behaviour,
- **minor** (`1.13.0`): new features, backwards compatible (settings and data are migrated automatically),
- **major** (`2.0.0`): breaking changes, e.g. settings or data that need manual steps.

Add a line to [CHANGELOG.md](CHANGELOG.md) under a new heading for the next version. The maintainer sets the version in `app/main.py` (`VERSION`), the `Dockerfile` label and the asset query strings in `index.html` and the `i18n.js` import in `app.js`, tags the release as `vX.Y.Z` and publishes it on GitHub.

## Licence

By contributing you agree that your contribution is licensed under the [MIT licence](LICENSE) of this project.
