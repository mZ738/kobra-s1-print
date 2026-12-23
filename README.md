# kobra-s1-print

A small self-hosted web app for the **Anycubic Kobra S1** in **LAN mode**: upload a model, look at it in 3D, slice it with Anycubic Slicer Next on the server, and start the print – from a phone or a desktop browser, without the Anycubic cloud.

> **Not affiliated with, endorsed by or supported by Anycubic.** "Anycubic", "Kobra" and "ACE" are trademarks of their owner and are used here only to describe compatibility.

The user interface is currently **German only**, and so are the code comments.

## Features

- Upload STL, 3MF or OBJ; 3D preview (three.js) on a 250 × 250 mm bed
- Auto-slice with the Slicer Next command line (headless via `xvfb`): quality, material, scale, rotation, copies, supports, presets
- Print time, filament (g), layers; download of the `.gcode.3mf`
- Print start over LAN, including ACE slot assignment and multi-colour prints (one slot per part, colours from 3MF files)
- Live printer card: state, progress, layer, remaining time and finish time, nozzle/bed temperature, fans, ACE temperature/humidity, camera
- Spool tracking per ACE slot (estimated from the filament length the printer reports), consumption per print in the history, prints from other sources detected
- Settings page: printer IP with connection test, polling interval, defaults

## Tested with

- Kobra S1 with ACE 2 Pro, printer in LAN mode
- Anycubic Slicer Next 2.0.0.7 for Linux
- Kobra S1 Max is accepted by the code but **untested**

## Quick start

```sh
git clone https://github.com/mZ738/kobra-s1-print.git
cd kobra-s1-print
# edit compose.yaml (printer IP, port, optional auth), then
docker compose up -d --build
```

Open `http://<host>:8080/`. The printer IP can also be set later on the settings page (gear icon).

The build downloads the Slicer Next `.deb` from Anycubic and three.js/mpegts.js from jsDelivr; all are pinned by SHA-256.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DRUCKER_IP` | empty | Printer IP. Default for the settings page; empty = no printer |
| `KEEP_JOBS` | `30` | Number of sliced jobs kept in `/data/jobs` (default for the settings page) |
| `MAX_UPLOAD_MB` | `200` | Upload limit |
| `SLICE_TIMEOUT` | `900` | Seconds before a slice is aborted |
| `TROCKNEN_TEMP` | `45` | ACE drying temperature (°C) switched on with a print that uses the ACE |
| `AUTH_USER`, `AUTH_FILE` | empty | Optional HTTP Basic Auth: user name and path to a file containing the password |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IP(s) of a reverse proxy whose `X-Forwarded-*` headers uvicorn trusts |
| `TZ` | – | Time zone for timestamps |

Data lives in the volume mounted at `/data`: `jobs/`, `vorlagen.json` (presets), `spulen.json` (spools), `einstellungen.json` (settings page).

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

Details are in `app/drucker.py`.

## Known limits

- Slicer Next 2.0.0.7 crashes on `--scale` and `--rotate`; the app transforms the model itself before slicing (`app/transform.py`).
- Some 3MF files that claim to be Bambu Studio projects crash the slicer; the app retries once with a cleaned copy that contains only the meshes.
- The printer only reports its **last** job. Prints that finish while the app is not running are not counted.
- No slicer preview image in CLI mode.

## License

MIT – see `LICENSE`. Third-party components and their licenses: `THIRD_PARTY_NOTICES.md`.
