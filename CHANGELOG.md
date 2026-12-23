# Changelog

Versioning follows [SemVer](https://semver.org/): features bump the minor version, fixes the patch version.

## 1.12.0

- **Several printers:** add up to 8 printers on the settings page (name and IP, each with a connection test). A switcher at the top (buttons for up to three printers, a drop-down from four) shows each printer's state; the print dialog asks which printer to use. Spool tracking is kept per printer; the history shows all printers with the printer's name. Settings from 1.11.x (one `drucker_ip`) are migrated automatically, the existing spool data stays with the first printer.
- **Up to four ACE units:** all units are read, not only the first. Slots are numbered across units (unit 2 slot 3 = "ACE 2 · Fach 3"); spool tracking, the printer card (temperature and humidity per unit) and drying cover every unit. Drying is switched on for each unit a print uses.
- **Assumption, not verified on hardware:** for multi-colour prints the slot of a second unit is sent as `ams_index = unit × 4 + slot`, as Rinkhals does. Tested with one ACE only.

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
