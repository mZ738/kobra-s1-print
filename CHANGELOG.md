# Changelog

Versioning follows [SemVer](https://semver.org/): breaking changes bump the major version, features the minor version, fixes the patch version.

## 2.3.0

- **Light and print speed.** The printer card has a light switch and, during a print, Silent / Standard / Sport. Commands as captured on the device in [chrisfore/anycubic_ha_local](https://github.com/chrisfore/anycubic_ha_local) (`light`/`control`, `print`/`update` with `print_speed_mode`).
- **Automatic drying by humidity.** When the humidity in an ACE reaches a set value, the app starts drying with the temperature for the material and the duration from the settings. After every drying run (automatic or not) the unit is locked for a set time, because the chamber humidity rises by itself as it cools down. Off by default (`auto_dry_humidity` 0); lock 12 h.
- **Costs per print.** A default price per kg in the settings and an optional price per spool (Manage spools → Price). The history shows the filament cost per print; the price is frozen when the print is booked. Off while the default price is 0.
- **Statistics page.** Prints, filament, print hours, cancelled prints and costs per month, filament per material. Based on the stored bookings; print time, state and material are stored from this version on.
- **Timelapse switch in the print dialog** (off by default, hidden if the printer reports no timelapse support). Sends `timelapse.status` 1 at the start; this is not yet tested on a device, and the app does not show the videos.
- **API:** `POST /api/printer/light/on|off`, `POST /api/printer/speed/{1|2|3}`, `GET /api/stats`, `POST /api/spools/{slot}/price`; the print start takes `timelapse`; bookings carry `print_min`, `state`, `materials`, `price_per_kg` and, in the history, `cost`.

## 2.2.0

- **Drying temperature per ACE unit, from the material in it.** Each unit gets its own temperature: the value for the material loaded in its slots, e.g. one unit with PLA at 45 °C and another with PETG at 55 °C. With different materials in one unit the lowest value applies, because all spools of a unit share one chamber. Values are set on the settings page (PLA/PLA+/PLA High Speed, PETG, other materials); defaults are the lower end of Anycubic's reference ranges (PLA 45–50 °C, PETG 55–60 °C, unit limit 65 °C, [ACE 2 Pro filament drying guide](https://wiki.anycubic.com/en/fdm-3d-printer/ace-2-pro/filament-drying-guide)). `DRYING_TEMP` is now the default for other materials.
- **Start and stop drying without a print.** The printer card shows one row per ACE with the planned temperature and the materials, or the running drying with time left, and a button "Dry (n h)" or "Stop drying". The duration is a setting (default 6 h, 2–24 h).
- **API:** `POST /api/printer/ace/{unit}/drying/start` (optional body `{"hours": n}`) and `.../drying/stop`. The print start response lists the temperature per unit (`drying.units`) instead of one `drying.temp`.

## 2.1.0

- **Single colour: the slot is chosen in one place only.** You pick the ACE slot in step 2 ("Colour"). The print dialog no longer asks again; it shows "Prints from: slot · material" with the slot's colour. Only when that slot no longer fits (it is now empty or holds another material; PLA and PLA+ count as the same), the selection field comes back with a short hint. Reprints of older jobs that have no slot stored keep the selection field, as before.
- **Print dialog shows the colour of the chosen slot.** Where the dialog still offers a selection (multi-colour, or the case above), the colour of the selected slot is shown next to it and follows the selection at once. An arrow between the two swatches means the slot colour differs from the colour in the slice. Screen readers announce the colours.
- **3D preview follows the print dialog.** Where the print dialog offers a selection for a single-colour job (a reprint, or the case above), choosing a slot there also colours the 3D preview, like the choice in step 2.
- **Fixed:** on phones the colour swatch at the start of a dialog row was stretched into a wide oval; long file names ran out of the print dialog.

## 2.0.0

- **English and German user interface.** New setting "Sprache / Language" on the settings page: automatic (default, follows the browser language: German if the first German or English entry of the browser's language list is German, otherwise English), German or English. The choice applies at once, without a reload. All texts, screen-reader announcements, confirmations, error messages, numbers, dates and times follow the chosen language.
- Code, comments, file names, API, settings and data files are now English.

### Breaking changes

- **HTTP API paths renamed** (only relevant if you call the API yourself):

  | 1.x | 2.0 |
  |---|---|
  | `/gesund` | `/health` |
  | `/api/optionen` | `/api/options` |
  | `/api/einstellungen`, `/api/einstellungen/test` | `/api/settings`, `/api/settings/test` |
  | `/api/slicen` | `/api/slice` |
  | `/api/verlauf` | `/api/history` |
  | `/api/vorlagen` | `/api/presets` |
  | `/api/jobs/{job}/datei`, `/modell`, `/gedruckt`, `/drucken` | `/api/jobs/{job}/file`, `/model`, `/printed`, `/print` |
  | `/api/drucker/alle` | `/api/printers` |
  | `/api/drucker/status`, `/bett-frei`, `/befehl/{action}`, `/kamera` | `/api/printer/status`, `/bed-clear`, `/command/{action}`, `/camera` |
  | `/api/spulen`, `/api/spulen/buchung`, `/api/spulen/{slot}/gewicht`, `/neu` | `/api/spools`, `/api/spools/booking`, `/api/spools/{slot}/weight`, `/new` |
  | query parameter `?d=<printer id>` | `?printer=<printer id>` |

  Request and response fields are English as well (e.g. `modell` → `model`, `fach` → `slot`, `buchungen` → `bookings`).
- **Error responses** are now `{"error": {"code": "…", "params": {…}, "field": "…", "message": "…"}}` instead of `{"fehler": "…"}`. `code` is stable, `message` is an English fallback text; the web page shows the text in its own language. `field` is only set for settings errors.
- **Data files are migrated automatically** on the first start: `einstellungen.json` → `settings.json`, `vorlagen.json` → `presets.json`, `spulen.json` → `spools-d1.json`, `spulen-<id>.json` → `spools-<id>.json`, `jobs/<job>/info.json` → `jobs/<job>/job.json` (and the cached `gedruckt.stl` → `printed.stl`), all with English keys. Each old file is kept as `<name>.v1.bak`; nothing is deleted. A file that cannot be read is only moved to its `.v1.bak` and logged. Invalid single values are kept and fall back to the default when read, with a log warning, as before. To go back to 1.12.0, rename the `.v1.bak` files back.
- **Environment variables renamed:** `DRUCKER_IP` → `PRINTER_IP`, `DUESE` → `NOZZLE`, `TROCKNEN_TEMP` → `DRYING_TEMP`. The old names still work until 3.0.0 and log a warning. The default password file is now `/run/secrets/print_password`; `/run/secrets/druck_password` is still used if only it exists (with a warning). An explicit `AUTH_FILE` is unchanged.
- Basic Auth realm is now `kobra-s1-print` (browsers may ask for the password once more).
- Docker: the user in the image is now `app` (same uid 10001, so the volume keeps working); the uvicorn module is `main:app`.
- Browser storage keys (selected printer, slot choice, paused motion) are English; the old values are read once as fallback.

### Fixes

- The colour swatch next to a filament in the print dialog was stretched to an oval.
- A request without a valid JSON body (e.g. `DELETE /api/presets` without body) answered 500; now 400 with code `invalid_json`.
- Rebuilding the print dialog (e.g. after a language change) kept the slot defaults instead of a slot chosen by hand.
- Old bookmarks to the history page (`#verlauf`) open the history page (`#history`).
- German dates in the history are formatted like the other dates.

## 1.12.0

- **Printer overview:** one card per printer at the top of the page with an own drawing of the printer and its ACE units (one row per unit, spools in the slot colours). The drawing is animated by state: the head moves and the part grows while printing, nozzle and bed glow while heating, the active spool turns, heat waves rise while an ACE dries, pause and done symbols, greyed out when disconnected. Animations stop with the system setting "reduce motion" or the "Bewegung anhalten" button; the state is always also given as text. Tapping a card opens the printer details below it, tapping it again closes them.
- **Several printers:** add up to 8 printers on the settings page (name and IP, each with a connection test). The print dialog asks which printer to use and names it in the confirmation; pause and cancel go to the printer whose values are shown. Spool tracking is kept per printer; the history shows all printers with the printer's name. Settings from 1.11.x (one `drucker_ip`) are migrated automatically, the existing spool data stays with the first printer.
- **Up to four ACE units:** all units are read, not only the first. Slots are numbered across units (unit 2 slot 3 = "ACE 2 · Fach 3"); the spool list shows one row per unit. Spool tracking, the printer card (temperature and humidity per unit) and drying cover every unit. Drying is switched on for each unit a print uses.
- **Assumption, not verified on hardware:** for multi-colour prints the slot of a second unit is sent as `ams_index = unit × 4 + slot`, as Rinkhals does. Tested with one ACE only.
- **History on its own page:** a button at the bottom of the start page opens it, "Zurück" (top left) or the browser's back button return.
- **Footer:** app and slicer version, link to the source code, licence.
- Accessibility: status messages are announced from one place outside collapsible areas, focus moves to the target after "Ansehen"/"Nachdrucken", accessible names start with the visible text, no horizontal scrolling at 320 px.
- Robustness: changing the printer list is serialised and swaps the list in one step; a printer removed in another browser tab is dropped from the view.

## 1.11.1 – first public release

The app has been in private use since November 2026; this is its first public version.

- Fix: history entries without a timestamp showed `null`.
- The trusted reverse proxy is now configured via `FORWARDED_ALLOW_IPS` (uvicorn environment variable, default `127.0.0.1`) instead of a fixed IP in the Dockerfile.

## 1.11.0

- Settings page: printer IP with connection test, polling interval while printing and otherwise (2–60 s), default quality and material, visible profiles, number of stored jobs. Stored in `/data/einstellungen.json`; environment variables are the defaults.
- Filament consumption shown directly in the history; prints not started from the app appear as separate entries; unclear spool assignments can be resolved inline.
- Write requests are only accepted from the app's own origin.

## 1.10.x

- Live printer card (progress ring, layer, temperatures, fans, ACE climate), collapsible sections, animations that respect `prefers-reduced-motion`.
- Multi-colour printing with the ACE: one slot per part, colours taken from 3MF files.

## Earlier

Upload, 3D preview, auto-slice via the Slicer Next CLI, print start over LAN, camera, spool tracking per ACE slot, ACE drying on print start, "as printed" view, support settings, oversize check.
