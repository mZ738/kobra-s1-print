# kobra-s1-print

A small self-hosted web app for the **Anycubic Kobra S1** and **Kobra S1 Combo** in **LAN mode**: upload a model, look at it in 3D, slice it with Anycubic Slicer Next on the server, and start the print – from a phone or a desktop browser, without the Anycubic cloud.

It also keeps track of the spools in the **ACE 2 Pro** multi-colour unit (remaining filament, cost per print, drying by material), shows live temperatures, progress and the camera, and handles several printers. It runs as a Docker container on your own server; no Anycubic account and no cloud connection are needed.

> **Not affiliated with, endorsed by or supported by Anycubic.** "Anycubic", "Kobra" and "ACE" are trademarks of their owner and are used here only to describe compatibility.

The user interface is available in **English and German** (settings page, "Sprache / Language"; default: the browser language).

## Screenshots

Demo data, no real printer. The interface is available in English and German (setting "Language").

| Overview of all printers | Sliced model with 3D preview |
|---|---|
| ![Start page with two printers, one printing with two ACE units](docs/overview.png) | ![Sliced model with print time, filament and 3D preview](docs/result.png) |
| **Print dialog** | **Phone** |
| ![Print dialog with printer choice and ACE slot assignment](docs/print-dialog.png) | ![Start page on a phone](docs/phone.png) |

The printer drawings are the app's own simplified illustrations, not Anycubic artwork.

## Features

- Upload STL, 3MF or OBJ; 3D preview (three.js) on a 250 × 250 mm bed
- Auto-slice with the Slicer Next command line (headless via `xvfb`): quality, material, scale, rotation, copies, supports, presets
- Print time, filament (g), layers; download of the `.gcode.3mf`
- Print start over LAN, including ACE slot assignment and multi-colour prints (one slot per part, colours from 3MF files)
- **Printer overview** at the top: one card per printer with an animated drawing of the printer and its ACE units; tap to open the details
- **Several printers** (up to 8); the print dialog asks which printer to use
- **Up to four ACE units** per printer (16 slots, one row per unit), see "Known limits"
- Live printer card: state, progress, layer, remaining time and finish time, nozzle/bed temperature, fans, ACE temperature/humidity, camera
- Spool tracking per ACE slot (estimated from the filament length the printer reports), consumption per print in the history, prints from other sources detected
- Settings page: printers (name, IP, connection test), polling interval, defaults, language (English/German/automatic)

## Tested with

- Kobra S1 with ACE 2 Pro (as in the current Kobra S1 Combo), printer in LAN mode
- Older Combo with the first ACE Pro: **untested**
- Anycubic Slicer Next 2.0.0.7 for Linux
- Kobra S1 Max is accepted by the code but **untested**
- Several printers and several ACE units: tested with one real printer and one ACE 2 Pro; the rest with simulated data

## Quick start

```sh
git clone https://github.com/mZ738/kobra-s1-print.git
cd kobra-s1-print
# edit compose.yaml (printer IP, port, optional auth), then
docker compose up -d --build
```

Open `http://<host>:8080/`. Printers are added on the settings page (gear icon); `PRINTER_IP` only pre-fills the first one.

The build downloads the Slicer Next `.deb` from Anycubic and three.js/mpegts.js from jsDelivr; all are pinned by SHA-256.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PRINTER_IP` | empty | IP of a first printer if the settings page has none yet; empty = no printer. More printers: settings page |
| `KEEP_JOBS` | `30` | Number of sliced jobs kept in `/data/jobs` (default for the settings page) |
| `MAX_UPLOAD_MB` | `200` | Upload limit |
| `SLICE_TIMEOUT` | `900` | Seconds before a slice is aborted |
| `DRYING_TEMP` | `45` | Default of the ACE drying temperature (°C) for materials other than PLA and PETG; since 2.2.0 all drying values are set on the settings page |
| `NOZZLE` | `Anycubic Kobra S1 0.4 nozzle` | Slicer printer profile (nozzle) used for slicing |
| `AUTH_USER` | empty | Optional HTTP Basic Auth: user name; without it there is no login |
| `AUTH_FILE` | `/run/secrets/print_password` | File containing the Basic Auth password |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IP(s) of a reverse proxy whose `X-Forwarded-*` headers uvicorn trusts |
| `TZ` | – | Time zone for timestamps |

Data lives in the volume mounted at `/data`: `settings.json` (settings page), `presets.json`, `spools-<id>.json` (spool stock per printer, e.g. `spools-d1.json`) and `jobs/<job>/` (model, sliced file, `job.json`).

### Upgrading from 1.x

Version 2.0.0 renamed everything internal to English. On the first start it converts the 1.x data files once (`einstellungen.json` → `settings.json`, `vorlagen.json` → `presets.json`, `spulen.json` → `spools-d1.json`, `spulen-<id>.json` → `spools-<id>.json`, `jobs/<job>/info.json` → `jobs/<job>/job.json`). Each old file is kept as `<name>.v1.bak`; nothing is deleted. The old environment variable names `DRUCKER_IP`, `DUESE` and `TROCKNEN_TEMP` and the password file `/run/secrets/druck_password` still work until 3.0.0 and log a warning. The HTTP API paths changed, see [CHANGELOG.md](CHANGELOG.md).

## Security

- **Without `AUTH_USER` there is no login.** Anyone who can reach the app can slice, start and stop prints, and change the printer IP. Run it only in a trusted network, or behind a reverse proxy with access control, or enable Basic Auth.
- Write requests (POST/DELETE) are only accepted from the app's own origin (`Sec-Fetch-Site`, otherwise `Origin` vs. `Host`), so a foreign web page cannot trigger them in a user's browser.
- The printer's LAN token and MQTT credentials stay inside the container; the API never returns them.
- **A print starts a real machine with a hot nozzle and bed.** The app asks you to confirm that the bed is clear before every print.

## How it talks to the printer

1. `GET http://<printer>:18910/info` (model, LAN mode, token)
2. Signed login request → encrypted MQTT credentials
3. MQTT over TLS on port 9883; the app polls `info`, `tempature`, `fan`, `light` and the ACE (`multiColorBox`) – the printer only sends status on request
4. Upload of the `.gcode.3mf` and a `print/start` message

Details are in `app/printer.py`.

## Known limits

- Slicer Next 2.0.0.7 crashes on `--scale` and `--rotate`; the app transforms the model itself before slicing (`app/transform.py`).
- Some 3MF files that claim to be Bambu Studio projects crash the slicer; the app retries once with a cleaned copy that contains only the meshes.
- The printer only reports its **last** job. Prints that finish while the app is not running are not counted.
- **Several ACE units:** status, spools and drying are read per unit as the printer reports them (`multi_color_box`, one entry per unit). For a multi-colour print, the slot of unit 2–4 is sent as `ams_index = unit × 4 + slot` – the numbering [Rinkhals](https://github.com/jbatonnet/Rinkhals) uses. Whether the Kobra S1 expects exactly this has **not** been verified with a second unit; [anycubic_ha_local](https://github.com/chrisfore/anycubic_ha_local) refuses that case for the same reason. Please report results.
- No slicer preview image in CLI mode.

## Contributing

Issues and pull requests are welcome – see [CONTRIBUTING.md](CONTRIBUTING.md). Security problems: [SECURITY.md](SECURITY.md). Changes per version: [CHANGELOG.md](CHANGELOG.md).

## License

MIT – see `LICENSE`. Third-party components and their licenses: `THIRD_PARTY_NOTICES.md`.
