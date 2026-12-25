"""kobra-s1-print - upload, 3D view, auto-slice and print for the Anycubic Kobra S1.

Flow: upload a model (STL/3MF/OBJ) -> choose quality, material, scale, rotation, copies ->
Slicer Next in command-line mode (xvfb) -> print time, filament, file ->
confirm the bed is clear, map ACE slots, print. History with reprint, presets.
Printer connection: printer.py (LAN mode, no cloud).
"""
import asyncio
import base64
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import threading
import shutil
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from as_printed import plate_stl
from migrate import migrate_data_dir
from printer import ALLOWED_MODELS, MAX_UNITS, SLOTS_PER_UNIT, Printer, PrinterError
from spools import SpoolError, Spools
from transform import apply as transform_apply, dimensions as transform_dimensions

log = logging.getLogger("kobra-s1-print")


def _env(name: str, old: str | None, default: str) -> str:
    """Environment variable; the 1.x name still works for one major version, with a warning."""
    if name in os.environ:
        return os.environ[name]
    if old and old in os.environ:
        log.warning("environment variable %s is deprecated, please rename it to %s", old, name)
        return os.environ[old]
    return default


def _auth_file() -> str:
    if "AUTH_FILE" in os.environ:
        return os.environ["AUTH_FILE"]
    new, old = "/run/secrets/print_password", "/run/secrets/druck_password"
    if not Path(new).exists() and Path(old).exists():
        log.warning("password file %s is deprecated, please mount it as %s or set AUTH_FILE", old, new)
        return old
    return new


SLICER = os.environ.get("SLICER", "/usr/bin/AnycubicSlicerNext")
PROFILE_DIR = Path(os.environ.get("PROFILE_DIR", "/usr/share/AnycubicSlicerNext/resources/profiles/Anycubic"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
NOZZLE = _env("NOZZLE", "DUESE", "Anycubic Kobra S1 0.4 nozzle")
VERSION = "2.3.0"
SOURCE = "https://github.com/mZ738/kobra-s1-print"
AUTH_USER = os.environ.get("AUTH_USER", "").strip()
AUTH_FILE = _auth_file()
MAX_MB = int(os.environ.get("MAX_UPLOAD_MB", "200"))
KEEP_JOBS = int(os.environ.get("KEEP_JOBS", "30"))
SLICE_TIMEOUT = int(os.environ.get("SLICE_TIMEOUT", "900"))
PRINTER_IP = _env("PRINTER_IP", "DRUCKER_IP", "").strip()
EXTENSIONS = {".stl", ".3mf", ".obj"}
STATIC = Path(__file__).parent / "static"
JOBS = DATA_DIR / "jobs"
PRESETS = DATA_DIR / "presets.json"
JOBS.mkdir(parents=True, exist_ok=True)
JOB_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
_lock = asyncio.Lock()

# 2.0.0: data from 1.x (German file names and keys) is converted once, old files stay as *.v1.bak
migrate_data_dir(DATA_DIR)

# --- Errors: stable code + parameters for the UI, English text as fallback ---
MESSAGES = {
    "foreign_origin": "Request from a foreign page rejected.",
    "invalid_json": "The request body is not valid JSON.",
    "upload_too_large": "File too large (at most {mb} MB).",
    "too_large_for_bed": "The model is larger than the bed. Confirm scaling down to {to} % or set a smaller size yourself.",
    "part_colors_write_failed": "Colours per part could not be written into the file.",
    "slice_timeout": "Slicing aborted after {seconds} s.",
    "slice_failed": "Slicing failed.",
    "not_on_bed": "Not everything fits on the bed, missing: {parts}. Choose fewer parts or copies or a smaller size.",
    "invalid_supports": "Supports: only off, tree or normal.",
    "colors_unreadable": "Colour data unreadable.",
    "colors_invalid": "Colour data invalid.",
    "part_colors_invalid": "Colours per part invalid.",
    "no_file": "No file chosen.",
    "unsupported_file": "Only STL, 3MF or OBJ.",
    "part_colors_need_3mf": "Colours per part only work with 3MF files.",
    "unknown_profile": "Quality or material unknown.",
    "slicer_busy": "Slicing is in progress, please wait a moment.",
    "printed_view_unreadable": "Position not readable ({type}).",
    "preset_name_missing": "Name missing.",
    "no_printer": "No printer connected (settings: add printer).",
    "invalid_slot": "Invalid ACE slot.",
    "print_start_failed": "Print start failed ({type}).",
    "camera_unreachable": "Camera not reachable ({type}).",
    "slot_required": "Specify a slot.",
    "booking_unknown": "Booking unknown or already assigned.",
    "slot_empty": "Slot empty or unknown.",
    "weight_range": "Enter the weight in grams (50 to 10000).",
    "invalid_request": "Invalid request.",
    "printer_no_answer": "No answer from the printer ({type}).",
    # settings fields
    "expected_text": "text expected.",
    "invalid_ip": "not a valid IP address.",
    "ip_not_private": "only private IPv4 addresses in the local network, e.g. 192.168.1.50.",
    "expected_list": "list expected.",
    "too_many_printers": "at most {max} printers.",
    "invalid_entry": "invalid entry.",
    "name_length": "1 to 40 characters.",
    "ip_required": "please enter an address.",
    "ip_duplicate": "already used by another printer.",
    "expected_integer": "whole number expected.",
    "out_of_range": "allowed are {min} to {max}.",
    "unknown_profile_value": "unknown profile.",
    "select_count": "select at least 1 and at most 12.",
    "invalid_language": "only auto, de or en.",
    "humidity_range": "0 (off) or 20 to 90.",
    "expected_number": "number expected.",
    "currency_length": "1 to 5 characters.",
    "price_range": "Enter the price per kg (0 to 500, empty = default price).",
    "command_rejected": "The printer rejected the command (code {code}).",
}


def _message(code: str, params: dict) -> str:
    try:
        return MESSAGES.get(code, code).format(**params)
    except (KeyError, IndexError, ValueError):
        return MESSAGES.get(code, code)


def _error(code: str, status: int = 400, params: dict | None = None, field: str | None = None, message: str | None = None, **extra):
    params = params or {}
    err = {"code": code, "params": params, "message": message or _message(code, params)}
    if field:
        err["field"] = field
    return JSONResponse({"error": err, **extra}, status_code=status)


def _printer_error(e: PrinterError, status: int = 409):
    return _error(e.code, status, e.params, message=str(e))


# --- Settings (1.11.0): file in DATA_DIR, environment variables are the defaults ---
# ACE drying for materials without their own value (since 2.2.0 the default of drying_temp_other).
# 45 C: value of the Anycubic app and in HA, lower end of the manufacturer's range for PLA+ (45-50 C).
DRYING_TEMP = int(_env("DRYING_TEMP", "TROCKNEN_TEMP", "45"))
SETTINGS = DATA_DIR / "settings.json"
# Several printers since 1.12.0: list of {id, name, ip}; PRINTER_IP only pre-fills the first one
MAX_PRINTERS = 8
PRINTER_ID_RE = re.compile(r"d\d{1,12}")
LANGUAGES = ("auto", "de", "en")
DEFAULTS = {"printers": [{"id": "d1", "name": "Kobra S1", "ip": PRINTER_IP}] if PRINTER_IP else [],
            "poll_printing_s": 10, "poll_idle_s": 10, "keep_jobs": KEEP_JOBS,
            "default_quality": "0.20mm Standard", "default_material": "Anycubic PLA+",
            "visible_qualities": ["0.12mm Standard", "0.20mm Standard", "0.28mm Standard"],
            "visible_materials": ["Anycubic PLA+", "Anycubic PLA", "Anycubic PETG", "Anycubic TPU", "Generic PLA"],
            "language": "auto",
            # ACE drying per material (2.2.0); reference values: Anycubic wiki, ACE 2 Pro filament drying guide
            # (PLA/PLA+/PLA High Speed 45-50 C, PETG 55-60 C, 6-8 h, unit limit 65 C); lower end of each range
            "drying_temp_pla": 45, "drying_temp_petg": 55, "drying_temp_other": DRYING_TEMP, "drying_hours": 6,
            # 2.3.0: automatic drying above a humidity (0 = off) with a lock time after every drying run;
            # default price per kg for costs (0 = no costs shown) and the currency sign
            "auto_dry_humidity": 0, "auto_dry_lock_h": 12, "price_per_kg": 0, "currency": "€"}
# English field labels for log lines and the fallback message; the UI has its own labels per language
FIELD_LABELS = {"printers": "Printers", "ip": "Printer IP address", "poll_printing_s": "Polling interval while printing",
                "poll_idle_s": "Polling interval otherwise", "keep_jobs": "Stored jobs", "default_quality": "Default quality",
                "default_material": "Default material", "visible_qualities": "Visible quality levels",
                "visible_materials": "Visible materials", "language": "Language",
                "drying_temp_pla": "Drying temperature PLA", "drying_temp_petg": "Drying temperature PETG",
                "drying_temp_other": "Drying temperature other materials", "drying_hours": "Drying duration without a print",
                "auto_dry_humidity": "Automatic drying from humidity", "auto_dry_lock_h": "Lock after drying",
                "price_per_kg": "Default price per kg", "currency": "Currency"}
# Drying: 65 C is the unit's limit (Anycubic wiki); 35 C is the app's own lower bound. 2-24 h as with drying on print start.
RANGES = {"poll_printing_s": (2, 60), "poll_idle_s": (2, 60), "keep_jobs": (5, 200),
          "drying_temp_pla": (35, 65), "drying_temp_petg": (35, 65), "drying_temp_other": (35, 65), "drying_hours": (2, 24),
          "auto_dry_lock_h": (1, 72)}


class SettingsError(ValueError):
    def __init__(self, field: str, code: str, label: str | None = None, **params):
        self.field, self.code, self.params = field, code, params
        super().__init__(f"{label or FIELD_LABELS.get(field, field)}: {_message(code, params)}")


def _check_ip(v, field: str = "ip", label: str | None = None) -> str:
    if not isinstance(v, str):
        raise SettingsError(field, "expected_text", label)
    ip = v.strip()
    if not ip:
        return ""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        raise SettingsError(field, "invalid_ip", label)
    if a.version != 4 or not a.is_private or a.is_loopback or a.is_unspecified or a.is_link_local:
        raise SettingsError(field, "ip_not_private", label)
    return ip


def _check_printers(v) -> list:
    """Printer list (1.12.0). Field ids printers-<n>-name/-ip match the inputs of the settings page."""
    if not isinstance(v, list):
        raise SettingsError("printers", "expected_list")
    if len(v) > MAX_PRINTERS:
        raise SettingsError("printers", "too_many_printers", max=MAX_PRINTERS)
    out, ips = [], set()
    for n, d in enumerate(v):
        if not isinstance(d, dict):
            raise SettingsError("printers", "invalid_entry")
        name = d.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
            raise SettingsError(f"printers-{n}-name", "name_length", f"Name of printer {n + 1}")
        label = f"IP address of printer {n + 1}"
        ip = _check_ip(d.get("ip", ""), f"printers-{n}-ip", label)
        if not ip:
            raise SettingsError(f"printers-{n}-ip", "ip_required", label)
        if ip in ips:
            raise SettingsError(f"printers-{n}-ip", "ip_duplicate", label)
        ips.add(ip)
        pid = d.get("id")
        if not (isinstance(pid, str) and PRINTER_ID_RE.fullmatch(pid)) or any(x["id"] == pid for x in out):
            pid = None
        out.append({"id": pid, "name": name.strip(), "ip": ip})
    for x in out:  # new printers: unique id, never that of a removed one (own spool file)
        if x["id"] is None:
            k = int(time.time() * 1000) % 10**12
            while any(y["id"] == f"d{k}" for y in out):
                k += 1
            x["id"] = f"d{k}"
    return out


def _check_value(k: str, v, profiles: dict | None = None):
    """One settings value; profiles=None while loading (profile names are not known yet)."""
    if k == "printers":
        return _check_printers(v)
    if k == "language":
        if v not in LANGUAGES:
            raise SettingsError(k, "invalid_language")
        return v
    if k == "auto_dry_humidity":   # 0 = off, otherwise 20-90 %
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise SettingsError(k, "expected_integer")
        try:
            z = int(v)
        except (TypeError, ValueError):
            raise SettingsError(k, "expected_integer")
        if z != 0 and not 20 <= z <= 90:
            raise SettingsError(k, "humidity_range")
        return z
    if k == "price_per_kg":
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise SettingsError(k, "expected_number")
        try:
            z = round(float(str(v).replace(",", ".")), 2)
        except (TypeError, ValueError):
            raise SettingsError(k, "expected_number")
        if not 0 <= z <= 500:
            raise SettingsError(k, "out_of_range", min=0, max=500)
        return z
    if k == "currency":
        if not isinstance(v, str) or not 1 <= len(v.strip()) <= 5:
            raise SettingsError(k, "currency_length")
        return v.strip()
    if k in RANGES:
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise SettingsError(k, "expected_integer")
        try:
            z = int(v)
        except (TypeError, ValueError):
            raise SettingsError(k, "expected_integer")
        lo, hi = RANGES[k]
        if not lo <= z <= hi:
            raise SettingsError(k, "out_of_range", min=lo, max=hi)
        return z
    if k in ("default_quality", "default_material"):
        if not isinstance(v, str) or (profiles is not None and v not in profiles[k]):
            raise SettingsError(k, "unknown_profile_value")
        return v
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise SettingsError(k, "expected_list")
    items = list(dict.fromkeys(x for x in v if profiles is None or x in profiles[k]))
    if not 1 <= len(items) <= 12:
        raise SettingsError(k, "select_count")
    return items


def _settings() -> dict:
    """Stored settings; an invalid value falls back to its default on its own (logged)."""
    e = dict(DEFAULTS)
    try:
        raw = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return e
    except (OSError, ValueError) as f:
        log.warning("settings.json not readable (%s), defaults apply", type(f).__name__)
        return e
    if not isinstance(raw, dict):
        log.warning("settings.json is not an object, defaults apply")
        return e
    for k in DEFAULTS:
        if k in raw:
            try:
                e[k] = _check_value(k, raw[k])
            except SettingsError as f:
                log.warning("settings.json: %s Default applies.", f)
    return e


def _settings_check(raw) -> dict:
    if not isinstance(raw, dict):
        raise SettingsError("", "invalid_request")
    e = _settings()
    q = {x["name"] for x in _profiles("process")}
    m = {x["name"] for x in _profiles("filament")}
    profiles = {"default_quality": q, "visible_qualities": q, "default_material": m, "visible_materials": m}
    for k in DEFAULTS:
        if k in raw:
            e[k] = _check_value(k, raw[k], profiles)
    return e


# --- Printers and spool stock per printer (1.12.0) ---
PRINTERS: dict[str, Printer] = {}   # order as in the settings; only ever replaced as a whole, never changed
SPOOLS: dict[str, Spools] = {}
_SETTINGS_LOCK = threading.Lock()   # one apply of the settings at a time
_SPOOLS_LOCK = threading.Lock()


def _spools_for(pid: str) -> Spools:
    """Each printer has its own file spools-<id>.json (1.x: spulen.json for d1, migrated)."""
    with _SPOOLS_LOCK:
        if pid not in SPOOLS:
            SPOOLS[pid] = Spools(DATA_DIR / f"spools-{pid}.json")
        return SPOOLS[pid]


def _report_for(pid: str):
    def report():
        p = PRINTERS.get(pid)
        if not p:
            return
        z = p.state()
        a = z.get("ace_flat") or {}
        info = z.get("info") or {}
        _spools_for(pid).update(a.get("slots") or [], a.get("loaded"), info.get("project"), info.get("last_project"))
    return report


def _apply_settings(e: dict):
    """Apply the printer list and polling interval at runtime, without restarting the app (blocks briefly, call in the threadpool).

    The new mapping is built completely and then swapped in one step; readers in the event loop
    therefore always see a complete list. The lock prevents duplicate printer objects on concurrent saves."""
    global PRINTERS
    with _SETTINGS_LOCK:
        old = PRINTERS
        new = {}
        for pid, d in ((x["id"], x) for x in e["printers"]):
            obj = old.get(pid)
            if not obj:
                obj = Printer(d["ip"], d["name"])
                obj.on_report = _report_for(pid)
                _spools_for(pid)
            obj.name = d["name"]
            obj.set_poll(e["poll_printing_s"], e["poll_idle_s"])
            if obj.ip != d["ip"]:
                obj.set_ip(d["ip"])
            obj.start()
            new[pid] = obj
        PRINTERS = new
        for pid, obj in old.items():
            if pid not in new:
                obj.shutdown()


def _choose(request: Request, pid: str | None = None):
    """Selected printer: ?printer=<id> (or field printer in the body); without one the first. Unknown id = none."""
    pid = pid or request.query_params.get("printer") or ""
    if pid:
        return (pid, PRINTERS[pid]) if pid in PRINTERS else (None, None)
    return next(iter(PRINTERS.items()), (None, None))


_apply_settings(_settings())

# --- Automatic drying by humidity (2.3.0) ---
AUTO_DRY = DATA_DIR / "auto_drying.json"   # last time a unit was seen drying, per printer and unit
AUTO_DRY_CHECK_S = 60


def _auto_dry_once(last: dict, now: float) -> bool:
    """One pass over all printers and units. A unit that is drying (for whatever reason) starts the lock time
    anew; a unit above the threshold and outside the lock time is switched on with the temperature of its
    materials and the duration from the settings. Returns whether `last` changed."""
    e = _settings()
    changed = False
    for pid, printer in list(PRINTERS.items()):
        z = printer.state()
        if not z.get("connected"):
            continue
        af = z.get("ace_flat") or {}
        plans = None
        for u in af.get("units") or []:
            key = f"{pid}/{u['id']}"
            ds = u.get("drying_status") or {}
            if ds.get("status") == 1:
                last[key] = now
                changed = True
                continue
            limit = e["auto_dry_humidity"]
            h = u.get("humidity")
            if not limit or not isinstance(h, (int, float)) or isinstance(h, bool) or h < limit:
                continue
            if now - last.get(key, 0) < e["auto_dry_lock_h"] * 3600:
                continue
            plans = plans or _drying_plans(af, e)
            temp = (plans.get(u["id"]) or {}).get("temp", e["drying_temp_other"])
            last[key] = now   # also on failure: no retry every minute
            changed = True
            try:
                printer.dry({u["id"]: temp}, e["drying_hours"] * 60)
                log.info("automatic drying: printer %s ACE %s at %s %% humidity, %s C for %s h",
                         printer.name, u["id"] + 1, h, temp, e["drying_hours"])
            except Exception as f:
                log.warning("automatic drying of ACE %s failed: %s", u["id"] + 1, type(f).__name__)
    return changed


def _auto_dry_loop():
    try:
        last = json.loads(AUTO_DRY.read_text(encoding="utf-8"))
        last = last if isinstance(last, dict) else {}
    except (OSError, ValueError):
        last = {}
    while True:
        time.sleep(AUTO_DRY_CHECK_S)
        try:
            if _auto_dry_once(last, time.time()):
                tmp = AUTO_DRY.with_suffix(".tmp")
                tmp.write_text(json.dumps(last), encoding="utf-8")
                tmp.replace(AUTO_DRY)
        except Exception as f:  # the loop must keep running
            log.warning("automatic drying: %s", type(f).__name__)


threading.Thread(target=_auto_dry_loop, daemon=True, name="auto-dry").start()


def _password() -> bytes:
    try:
        return Path(AUTH_FILE).read_text(encoding="utf-8").strip().encode()
    except OSError:
        return b""


class BasicAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path in ("/health", "/static/manifest.webmanifest", "/static/icon.svg"):
            return await call_next(request)
        pw = _password()
        header = request.headers.get("authorization", "")
        ok = False
        if pw and header.startswith("Basic "):
            try:
                user, _, given = base64.b64decode(header[6:]).decode().partition(":")
                ok = hmac.compare_digest(user.encode(), AUTH_USER.encode()) and hmac.compare_digest(given.encode(), pw)
            except Exception:
                ok = False
        if not ok:
            return Response("Authentication required", status_code=401, headers={"WWW-Authenticate": 'Basic realm="kobra-s1-print"'})
        return await call_next(request)


class SameOriginWrites(BaseHTTPMiddleware):
    """Write requests only from the app's own page (1.11.0).
    Without a login, a foreign web page in the browser of a user in the LAN could otherwise change
    settings or send commands to the printer via POST. Modern browsers send Sec-Fetch-Site,
    otherwise Origin is checked against Host; tools like curl send neither and stay allowed."""
    async def dispatch(self, request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            sfs = request.headers.get("sec-fetch-site")
            origin = request.headers.get("origin")
            foreign = sfs not in (None, "same-origin", "none") or (
                sfs is None and origin and urllib.parse.urlsplit(origin).netloc != request.headers.get("host"))
            if foreign:
                return _error("foreign_origin", 403)
        return await call_next(request)


class NoCache(BaseHTTPMiddleware):
    """Always revalidate the app's own UI files (iOS otherwise kept an old app.js)."""
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        p = request.url.path
        if p.startswith("/static/") and "/vendor/" not in p:
            response.headers["Cache-Control"] = "no-cache"
        return response


def _profiles(kind: str) -> list[dict]:
    suffix = f" @{NOZZLE}.json"
    items = []
    for p in sorted((PROFILE_DIR / kind).glob(f"*{suffix}")):
        name = p.name[: -len(suffix)]
        if "((" not in name:
            items.append({"id": p.name, "name": name})
    if kind == "process":
        items.sort(key=lambda x: float(m.group(1)) if (m := re.match(r"([\d.]+)", x["name"])) else 99)
    return items


async def options(request: Request):
    return JSONResponse({"nozzle": NOZZLE, "quality": _profiles("process"), "material": _profiles("filament"),
                         "slicer": os.environ.get("ASN_VERSION", ""), "version": VERSION, "source": SOURCE,
                         "has_printer": bool(PRINTERS),
                         "printers": [{"id": k, "name": d.name} for k, d in PRINTERS.items()], "settings": _settings()})


def _gcode_values(gcode: Path) -> dict:
    values = {}
    try:
        with gcode.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            parts = []
            for start in (0, max(0, size - 200_000)):
                f.seek(start)
                parts.append(f.read(200_000).decode("utf-8", "replace"))
        text = "\n".join(parts)
    except OSError:
        return values
    for k, m in {"print_time": r";\s*estimated printing time[^=]*=\s*(.+)",
                 "filament_g": r";\s*total filament used \[g\]\s*=\s*([\d.]+)",
                 "filament_g2": r";\s*filament used \[g\]\s*=\s*([\d.,\s]+)",
                 "layers": r";\s*total layer number:\s*(\d+)",
                 "color_changes": r";\s*total filament change\s*=\s*(\d+)"}.items():
        if t := re.search(m, text):
            values[k] = t.group(1).strip()
    if "filament_g" not in values and "filament_g2" in values:
        values["filament_g"] = f"{sum(float(x) for x in re.split(r'[,\s]+', values['filament_g2']) if x):.2f}"
    values.pop("filament_g2", None)
    return values


def _filaments(package: Path) -> list[dict]:
    """Filaments used on plate 1 from Metadata/slice_info.config (colour, type, index)."""
    try:
        with zipfile.ZipFile(package) as z:
            root = ET.fromstring(z.read("Metadata/slice_info.config"))
    except (KeyError, zipfile.BadZipFile, ET.ParseError, OSError):
        return []
    items = []
    for f in root.iter("filament"):
        try:
            items.append({"index": int(f.get("id", "1")) - 1, "type": f.get("type", ""), "color": f.get("color", "#808080"),
                          "grams": f.get("used_g", "")})
        except ValueError:
            pass
    return items


_APP_MARKER = re.compile(rb'\s*<metadata name="(?:Application|BambuStudio:3mfVersion)"[^>]*>[^<]*</metadata>')
_CORE = re.compile(r"core\.\d+")


def _only_color_mapping(cfg: bytes | None) -> bytes | None:
    """From Metadata/model_settings.config keep only the colour mapping (metadata key="extruder" per object and part)."""
    if not cfg:
        return None
    try:
        old = ET.fromstring(cfg)
    except ET.ParseError:
        return None
    new = ET.Element("config")
    for o in old.iter("object"):
        oe = None
        for m in o.findall("metadata"):
            if m.get("key") == "extruder":
                oe = ET.SubElement(new, "object", id=o.get("id", ""))
                ET.SubElement(oe, "metadata", key="extruder", value=m.get("value", "1"))
        for p in o.findall("part"):
            for m in p.findall("metadata"):
                if m.get("key") == "extruder":
                    if oe is None:
                        oe = ET.SubElement(new, "object", id=o.get("id", ""))
                    pe = ET.SubElement(oe, "part", id=p.get("id", ""), subtype=p.get("subtype", "normal_part"))
                    ET.SubElement(pe, "metadata", key="extruder", value=m.get("value", "1"))
    return ET.tostring(new, encoding="utf-8", xml_declaration=True) if len(new) else None


def _assign_parts(model: Path, parts: dict[str, int]) -> None:
    """Colour per part (1.10.0): filament number (1-based) per object as metadata key="extruder" in
    Metadata/model_settings.config. --load-filament-ids of the CLI applies per input file, not per object
    (measured 2026-12-22: "loaded_filament_ids size 5 should be the same with input files size 1").
    Parts of an object get the same number, so that a mapping from the file does not override it."""
    with zipfile.ZipFile(model) as zi:
        content = {n: zi.read(n) for n in zi.namelist()}
    try:
        root = ET.fromstring(content["Metadata/model_settings.config"])
    except (KeyError, ET.ParseError):
        root = ET.Element("config")
    objects = {o.get("id"): o for o in root.findall("object")}
    for oid, nr in parts.items():
        o = objects.get(oid)
        if o is None:
            o = objects[oid] = ET.SubElement(root, "object", id=oid)
        for target in [o, *o.findall("part")]:
            m = next((m for m in target.findall("metadata") if m.get("key") == "extruder"), None)
            if m is None:
                m = ET.SubElement(target, "metadata", key="extruder")
            m.set("value", str(nr))
    content["Metadata/model_settings.config"] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    tmp = model.with_name(model.name + ".new")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        for n, b in content.items():
            zo.writestr(n, b)
    tmp.replace(model)


def _clean_3mf(model: Path) -> bool:
    """Rewrite a 3MF as a plain model file: without Metadata/ (project and object settings, thumbnails)
    and without the marker Application/BambuStudio:3mfVersion in the model. Geometry and position stay unchanged.
    Since 1.10.0 the colour mapping per object and part is kept as a minimal model_settings.config
    (measured 2026-12-22: file without marker, only with this mapping, slices with two colours).

    Reason 2026-12-22: a 3MF that claims to be a BambuStudio project but is incomplete makes the slicer
    crash while reading it (exit 139, "calc_exclude_triangles" and segmentation fault). Measured: without the marker AND
    without Metadata/*.config the same file slices; either alone is not enough. Only for the second attempt after a crash."""
    try:
        with zipfile.ZipFile(model) as zi:
            parts = {n: zi.read(n) for n in zi.namelist() if not n.startswith("Metadata/")}
            try:
                colors = _only_color_mapping(zi.read("Metadata/model_settings.config"))
            except KeyError:
                colors = None
    except (zipfile.BadZipFile, OSError):
        return False
    if "3D/3dmodel.model" not in parts:
        return False
    if colors:
        parts["Metadata/model_settings.config"] = colors
    parts["3D/3dmodel.model"] = _APP_MARKER.sub(b"", parts["3D/3dmodel.model"])
    for n in [n for n in parts if n.endswith(".rels")]:
        # also remove references to removed thumbnails (Target="/Metadata/...")
        parts[n] = re.sub(rb'<Relationship [^>]*Target="/?Metadata/[^"]*"[^>]*/>', b"", parts[n])
    tmp = model.with_name(model.name + ".new")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        for n, b in parts.items():
            zo.writestr(n, b)
    tmp.replace(model)
    return True


def _remove_cores(jd: Path) -> None:
    """Remove core dumps of a crashed slicer (about 44 MB each, cwd = job folder)."""
    for f in jd.iterdir():
        if _CORE.fullmatch(f.name):
            f.unlink(missing_ok=True)


def _not_on_plate(package: Path) -> list[str]:
    """Parts the slicer could not fit on plate 1 while arranging (--arrange).

    If not everything fits on the bed, the slicer puts the rest on another plate next to the bed
    (measured 2026-12-19: build item at x = 425 mm, bed 250 mm) and still slices only plate 1.
    The part is then missing from the G-code without an error message. It is detected by the position
    of the build item in bed coordinates; the name comes from Metadata/model_settings.config.
    Unnamed parts are returned as "#<object id>"."""
    try:
        with zipfile.ZipFile(package) as z:
            model = ET.fromstring(z.read("3D/3dmodel.model"))
            try:
                cfg = ET.fromstring(z.read("Metadata/model_settings.config"))
            except KeyError:
                cfg = None
    except (KeyError, zipfile.BadZipFile, ET.ParseError, OSError):
        return []
    names = {}
    if cfg is not None:
        for o in cfg.iter("object"):
            for m in o.findall("metadata"):
                if m.get("key") == "name":
                    names[o.get("id")] = m.get("value", "")
                    break
    missing = []
    for item in model.iter():
        if not item.tag.endswith("}item") and item.tag != "item":
            continue
        try:
            t = [float(v) for v in (item.get("transform") or "").split()]
        except ValueError:
            continue
        if len(t) != 12:
            continue
        x, y = t[9], t[10]
        if not (0 <= x <= BUILD_VOLUME[0] and 0 <= y <= BUILD_VOLUME[1]):
            missing.append(names.get(item.get("objectid"), "") or f"#{item.get('objectid')}")
    return missing


def _cleanup():
    jobs = sorted((p for p in JOBS.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in jobs[_settings()["keep_jobs"]:]:
        shutil.rmtree(old, ignore_errors=True)


def _number(value, default, lo, hi):
    try:
        return max(lo, min(hi, float(value)))
    except (TypeError, ValueError):
        return default


def _build_volume():
    """Build volume from the machine profile (Kobra S1 0.4: printable_area 0..250 x 0..250, printable_height 250)."""
    try:
        j = json.loads((PROFILE_DIR / "machine" / (NOZZLE + ".json")).read_text(encoding="utf-8"))
        corners = [tuple(float(v) for v in e.split("x")) for e in j["printable_area"]]
        return (max(e[0] for e in corners) - min(e[0] for e in corners),
                max(e[1] for e in corners) - min(e[1] for e in corners), float(j["printable_height"]))
    except Exception:
        return (250.0, 250.0, 250.0)


BUILD_VOLUME = _build_volume()


def _drying_group(material: str) -> str:
    """Material group for drying: "pla" (PLA, PLA+, PLA High Speed, PLA-CF ...), "petg" or "other"."""
    m = (material or "").strip().upper()
    return "petg" if m.startswith("PETG") else "pla" if m.startswith("PLA") else "other"


def _drying_plans(ace_flat: dict, e: dict | None = None) -> dict:
    """Drying temperature per ACE unit from the materials in its slots (2.2.0).
    All spools of one unit share one chamber (Anycubic wiki): the lowest value of the loaded materials
    applies, so no spool gets warmer than its own value. An empty unit gets the value for other materials."""
    e = e or _settings()
    plans = {}
    for u in (ace_flat or {}).get("units") or []:
        materials = sorted({(s.get("type") or "").strip() for s in (ace_flat or {}).get("slots") or []
                            if s.get("unit") == u["id"] and (s.get("type") or "").strip()})
        temps = [e["drying_temp_" + _drying_group(x)] for x in materials] or [e["drying_temp_other"]]
        plans[u["id"]] = {"temp": min(temps), "materials": materials}
    return plans


def _drying_minutes(print_time: str) -> int:
    """Print time from the slicer ("1d 2h 34m 19s") rounded up to full hours, 2-24 h (range of the ACE 2 Pro)."""
    s = 0
    for number, unit in re.findall(r"(\d+)\s*([dhms])", print_time or ""):
        s += int(number) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return max(2, min(24, math.ceil(s / 3600))) * 60


BED_MARGIN = 5.0  # mm clearance in X and Y (skirt, brim)
# Supports (1.8.0): app value -> support_type in the process profile.
# The S1 profiles are flat (inherits empty); the other support values (build plate only, angle) stay those of the level.
SUPPORTS = {"off": None, "tree": "tree(auto)", "normal": "normal(auto)"}


def _fit(model: Path, scale: float, rotation: float):
    """Scale down only if the model does not fit the build volume. Returns (scale in %, info or None).
    With rotation "Auto" the slicer still tilts the model (--orient): then the longest side must fit."""
    try:
        m = transform_dimensions(model, scale, rotation)
    except Exception:
        return scale, None
    if not m or min(m) <= 0:
        return scale, None
    bx, by, bz = BUILD_VOLUME[0] - BED_MARGIN, BUILD_VOLUME[1] - BED_MARGIN, BUILD_VOLUME[2]
    if rotation == 0:
        f = min(bx, by, bz) / max(m)
    else:
        f = min(bx / m[0], by / m[1], bz / m[2])
    if f >= 1:
        return scale, None
    new = math.floor(scale * f * 10) / 10
    return new, {"from": scale, "to": new, "size_mm": [round(v, 1) for v in m],
                 "build_volume_mm": [round(v) for v in BUILD_VOLUME]}


COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
MAX_FILAMENTS = 16


def _filament_profiles(jd: Path, filaments: list[dict]) -> str:
    """Multi-colour (1.10.0): per filament a copy of the material profile with the colour of the ACE slot in the job folder.
    The S1 profiles have no filament_colour; without a copy the G-code names the same default colour for every filament."""
    paths = []
    for n, f in enumerate(filaments, 1):
        p = json.loads((PROFILE_DIR / "filament" / f["material"]).read_text(encoding="utf-8"))
        p["filament_colour"] = [f["color"]]
        target = jd / f"filament_{n}.json"
        target.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
        paths.append(str(target))
    return ";".join(paths)


async def _slice(jd: Path, model: Path, q: str, mat: str, scale: float, rotation: float, copies: int,
                 shrink_ok: bool = False, supports: str = "off", filaments: list | None = None,
                 parts: dict | None = None):
    base = model.stem
    scale, scaled_down = await asyncio.to_thread(_fit, model, scale, rotation)
    # Too large: scale down only after confirmation, otherwise do not slice at all
    if scaled_down and not shrink_ok:
        return None, _error("too_large_for_bed", 422, {"to": scaled_down["to"]}, too_large=scaled_down)
    # always plate 1: "--repetitions" needs a specific plate ("can not set repetitions when slice all"), plate_1 is printed anyway
    process = PROFILE_DIR / "process" / q
    if SUPPORTS.get(supports):
        # copy of the profile with supports switched on in the job folder; the system profile stays unchanged
        p = json.loads(process.read_text(encoding="utf-8"))
        p["enable_support"], p["support_type"] = "1", SUPPORTS[supports]
        process = jd / "process.json"
        process.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    cmd = ["xvfb-run", "-a", SLICER, "--slice", "1", "--arrange", "1",
           "--load-settings", f"{PROFILE_DIR / 'machine' / (NOZZLE + '.json')};{process}",
           "--load-filaments", (await asyncio.to_thread(_filament_profiles, jd, filaments)) if filaments
           else str(PROFILE_DIR / "filament" / mat), "--outputdir", str(jd),
           "--export-3mf", f"{base}.gcode.3mf"]
    if parts:
        try:
            await asyncio.to_thread(_assign_parts, model, parts)
        except (KeyError, zipfile.BadZipFile, OSError, ET.ParseError):
            return None, _error("part_colors_write_failed", 422)
    # --scale/--rotate of the CLI crash (exit 139), --repetitions does not work: transform ourselves, copies via --clone-objects
    await asyncio.to_thread(transform_apply, model, scale, rotation)
    cmd += ["--orient", "1" if rotation == 0 else "0"]
    if copies > 1:
        cmd += ["--clone-objects", str(copies)]
    if model.suffix.lower() == ".3mf":
        # plain switch without value: "--allow-newer-file 1" reads the 1 as input file ("No such file: 1", return -3)
        cmd += ["--allow-newer-file"]
    cmd.append(str(model))
    t0 = time.time()
    cleaned = False
    output = b""
    while True:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=jd)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=SLICE_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            return None, _error("slice_timeout", 504, {"seconds": SLICE_TIMEOUT})
        output += out or b""
        await asyncio.to_thread(_remove_cores, jd)
        # crash (139 = segmentation fault, passed on by xvfb-run) with a 3MF: once more as a plain model file
        if (proc.returncode in (139, -11) and not cleaned and model.suffix.lower() == ".3mf"
                and await asyncio.to_thread(_clean_3mf, model)):
            cleaned = True
            output += b"\n--- slicer crashed: second attempt without the 3MF project data ---\n"
            continue
        break
    (jd / "slicer.log").write_bytes(output)
    package = jd / f"{base}.gcode.3mf"
    if proc.returncode != 0 or not package.exists() or not (jd / "plate_1.gcode").exists():
        tail = (output or b"").decode("utf-8", "replace").strip().splitlines()[-5:]
        return None, _error("slice_failed", 500, exit=proc.returncode, log=tail)
    missing = _not_on_plate(package)
    if missing:
        # No job.json: the job does not appear in the history and cannot be printed (deliberately an error, not a warning)
        return None, _error("not_on_bed", 422, {"parts": ", ".join(missing)}, not_on_bed=missing)
    info = {"job": jd.name, "time": time.strftime("%Y-%m-%d %H:%M"), "model": model.name, "quality": q, "material": mat,
            "scale": scale, "rotation": rotation, "copies": copies, "duration_s": round(time.time() - t0, 1),
            "values": _gcode_values(jd / "plate_1.gcode"), "filaments": _filaments(package), "file": package.name,
            "printed": [], "scaled_down": scaled_down, "supports": supports, "cleaned": cleaned,
            "colors": [{"slot": f["slot"], "color": f["color"], "material": f["material"]} for f in filaments] if filaments else None}
    _write_job(jd, info)
    return info, None


async def slice_model(request: Request):
    if int(request.headers.get("content-length") or 0) > MAX_MB * 1024 * 1024:
        return _error("upload_too_large", 413, {"mb": MAX_MB})
    try:
        form = await request.form(max_files=1, max_fields=20)
    except TypeError:  # Starlette 0.31 does not know the limits
        form = await request.form()
    upload = form.get("file")
    q, mat = form.get("quality", ""), form.get("material", "")
    scale = _number(form.get("scale"), 100, 10, 500)
    rotation = _number(form.get("rotation"), 0, 0, 359)
    copies = int(_number(form.get("copies"), 1, 1, 20))
    shrink_ok = form.get("allow_shrink") == "1"
    supports = form.get("supports") or "off"
    if supports not in SUPPORTS:
        return _error("invalid_supports")
    # Multi-colour (1.10.0): filaments = [{slot, material, color}] per filament number, parts = {object id: filament number}
    try:
        filaments = json.loads(form.get("filaments") or "null")
        parts = json.loads(form.get("parts") or "null")
    except ValueError:
        return _error("colors_unreadable")
    materials = {p["id"] for p in _profiles("filament")}
    if filaments is not None:
        if (not isinstance(filaments, list) or not 1 <= len(filaments) <= MAX_FILAMENTS or not all(
                isinstance(f, dict) and isinstance(f.get("slot"), int) and not isinstance(f.get("slot"), bool)
                and 0 <= f["slot"] < MAX_FILAMENTS
                and f.get("material") in materials and COLOR_RE.fullmatch(str(f.get("color", ""))) for f in filaments)):
            return _error("colors_invalid")
    if parts is not None:
        n = len(filaments or [])
        if (not isinstance(parts, dict) or not n or len(parts) > 500 or not all(
                re.fullmatch(r"\d{1,6}", str(k)) and isinstance(v, int) and 1 <= v <= n for k, v in parts.items())):
            return _error("part_colors_invalid")
    if upload is None or not getattr(upload, "filename", ""):
        return _error("no_file")
    ext = Path(upload.filename).suffix.lower()
    if ext not in EXTENSIONS:
        return _error("unsupported_file")
    if parts and ext != ".3mf":
        return _error("part_colors_need_3mf")
    if q not in {p["id"] for p in _profiles("process")} or mat not in materials:
        return _error("unknown_profile")
    if _lock.locked():
        return _error("slicer_busy", 409)
    async with _lock:
        jd = JOBS / (time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3))
        jd.mkdir()
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(upload.filename).stem)[:60] or "model"
        model = jd / f"{base}{ext}"
        with model.open("wb") as o:
            shutil.copyfileobj(upload.file, o)
        info, error = await _slice(jd, model, q, mat, scale, rotation, copies, shrink_ok, supports, filaments, parts)
        if not info and not (jd / "slicer.log").exists():
            # not sliced (too large): remove the job folder of this call again, only the model is in it
            model.unlink(missing_ok=True)
            jd.rmdir()
        _cleanup()
        return error or JSONResponse(info)


def _jobdir(request: Request):
    jid = request.path_params["job"]
    jd = JOBS / jid
    return jd if JOB_RE.fullmatch(jid) and jd.is_dir() and (jd / "job.json").exists() else None


def _job(jd: Path) -> dict:
    return json.loads((jd / "job.json").read_text(encoding="utf-8"))


def _write_job(jd: Path, info: dict) -> None:
    tmp = jd / "job.json.tmp"
    tmp.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    tmp.replace(jd / "job.json")


async def download(request: Request):
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    i = _job(jd)
    return FileResponse(jd / i["file"], filename=i["file"], media_type="application/octet-stream")


async def model_file(request: Request):
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    return FileResponse(jd / _job(jd)["model"], media_type="application/octet-stream")


async def as_printed(request: Request):
    """Position after slicing (automatic orientation, place on the bed) as STL in bed coordinates."""
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    target = jd / "printed.stl"
    if not target.exists():
        try:
            await run_in_threadpool(plate_stl, jd / _job(jd)["file"], target)
        except Exception as e:  # broken or unknown 3MF: the view falls back to the uploaded model
            return _error("printed_view_unreadable", 422, {"type": type(e).__name__})
    return FileResponse(target, media_type="application/octet-stream")


def _cost(b: dict, e: dict | None = None):
    """Filament cost of one booking (2.3.0): grams per slot x price per kg of the spool at booking time,
    otherwise the default price. None if no price is known (default price 0 and no spool price)."""
    e = e or _settings()
    default = e.get("price_per_kg") or 0
    prices = b.get("price_per_kg") or {}
    total, known = 0.0, False
    for slot, g in (b.get("grams_per_slot") or {}).items():
        p = prices.get(str(slot)) or default
        if p and g:
            total += float(g) / 1000 * float(p)
            known = True
    return round(total, 2) if known else None


def _print_min(b: dict) -> int:
    """Print time of a booking in minutes; bookings before 2.3.0 carry it only in their id
    (task|print_time|length, spools.py _book)."""
    if b.get("print_min"):
        return int(b["print_min"])
    try:
        return max(0, int(str(b.get("id") or "").split("|")[-2]))
    except (IndexError, ValueError):
        return 0


def _stats() -> dict:
    """Statistics over the stored bookings of all printers (2.3.0), per month: prints, grams, print hours,
    cancelled prints, grams per material, costs. Ignored bookings do not count. Bookings before 2.3.0
    carry no print time, state or material; they count with what they have."""
    e = _settings()
    months = {}
    total = {"prints": 0, "grams": 0.0, "hours": 0.0, "cancelled": 0, "cost": 0.0, "materials": {}}
    oldest = None
    for pid in list(PRINTERS):
        for b in _spools_for(pid).all_bookings():
            if b.get("ignored"):
                continue
            t = b.get("time") or ""
            oldest = min(oldest or t, t) if t else oldest
            mo = months.setdefault(t[:7] or "?", {"prints": 0, "grams": 0.0, "hours": 0.0, "cancelled": 0, "cost": 0.0, "materials": {}})
            st = str(b.get("state") or "").lower()
            per_slot = b.get("grams_per_slot") or {}
            mats = b.get("materials") or {}
            for x in (mo, total):
                x["prints"] += 1
                x["grams"] += float(b.get("grams") or 0)
                x["hours"] += _print_min(b) / 60
                x["cancelled"] += st in ("stoped", "stopped", "canceled", "cancelled", "failed")
                c = _cost(b, e)
                x["cost"] += c or 0
                for slot, g in per_slot.items():
                    name = mats.get(str(slot)) or "?"
                    x["materials"][name] = round(x["materials"].get(name, 0) + float(g or 0), 1)
    def tidy(x):
        return {**x, "grams": round(x["grams"], 1), "hours": round(x["hours"], 1), "cost": round(x["cost"], 2)}
    return {"months": [{"month": k, **tidy(v)} for k, v in sorted(months.items(), reverse=True)],
            "total": tidy(total), "since": oldest, "currency": e["currency"], "costs": bool(e["price_per_kg"]) or None}


async def stats(request: Request):
    return JSONResponse(_stats())


async def history(request: Request):
    """Jobs from the app and counted prints in one list (1.11.0). A job carries its bookings;
    prints without a job in the app (other source, or job removed) are entries of their own."""
    items = []
    bookings = []
    for pid, d in PRINTERS.items():  # all printers; every booking carries the printer name (1.12.0)
        for b in _spools_for(pid).all_bookings():
            bookings.append({**b, "printer": d.name, "printer_id": pid, "cost": _cost(b)})
    bookings.sort(key=lambda b: b.get("time") or "", reverse=True)
    per_job = {}
    for b in bookings:
        if b.get("job"):
            per_job.setdefault(b["job"], []).append(b)
    for jd in sorted((p for p in JOBS.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        if (jd / "job.json").exists():
            try:
                i = _job(jd)
            except (OSError, ValueError):
                log.warning("job %s: job.json not readable, skipped", jd.name)
                continue
            entry = {k: i.get(k) for k in ("job", "time", "model", "quality", "material", "scale", "rotation",
                                            "copies", "values", "filaments", "printed", "printed_on", "scaled_down", "supports", "colors")}
            entry["values"] = entry["values"] or {}
            entry["bookings"] = per_job.pop(i.get("job"), [])
            entry["kind"] = "job"
            items.append(entry)
    for b in bookings:
        if not b.get("job") or b["job"] in per_job:
            items.append({"kind": "print", "time": b.get("time"), "model": b.get("file"), "bookings": [b],
                          "job_removed": bool(b.get("job"))})
    items.sort(key=lambda e: e.get("time") or "", reverse=True)
    return JSONResponse(items)


async def delete_job(request: Request):
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    shutil.rmtree(jd, ignore_errors=True)
    return JSONResponse({"ok": True})


# --- Presets ---
def _presets() -> dict:
    try:
        v = json.loads(PRESETS.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


async def presets(request: Request):
    v = _presets()
    if request.method == "GET":
        return JSONResponse(v)
    d = await request.json()
    d = d if isinstance(d, dict) else {}
    name = str(d.get("name", "")).strip()[:40]
    if not name:
        return _error("preset_name_missing")
    if request.method == "DELETE":
        v.pop(name, None)
    else:
        v[name] = {"quality": d.get("quality"), "material": d.get("material"), "scale": _number(d.get("scale"), 100, 10, 500),
                   "rotation": _number(d.get("rotation"), 0, 0, 359), "copies": int(_number(d.get("copies"), 1, 1, 20)),
                   "supports": d.get("supports") if d.get("supports") in SUPPORTS else "off"}
    tmp = PRESETS.with_suffix(".tmp")
    tmp.write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(PRESETS)
    return JSONResponse(v)


# --- Printer (see printer.py) ---
def _no_printer():
    return _error("no_printer", 503)


async def status(request: Request):
    pid, printer = _choose(request)
    if not printer:
        return JSONResponse({"configured": False})
    z = printer.state()
    af = dict(z.get("ace_flat") or {})
    plans = _drying_plans(af)
    af["units"] = [{**u, "drying_plan": plans.get(u["id"])} for u in af.get("units") or []]
    return JSONResponse({"configured": True, "id": pid, "name": printer.name, **z, "ace_flat": af,
                         "drying_hours": _settings()["drying_hours"]})


async def all_printers(request: Request):
    """Short state of all printers for the overview cards (1.12.0)."""
    out = []
    for pid, d in list(PRINTERS.items()):
        z = d.state()
        i = z.get("info") or {}
        p = i.get("project") or {}
        t = z.get("temperature") or i.get("temp") or {}
        af = z.get("ace_flat") or {}
        out.append({
            "id": pid, "name": d.name, "connected": z["connected"], "age_s": z.get("age_s"),
            "state": str(p.get("state") or i.get("state") or "").lower(),
            "progress": p.get("progress"), "remaining_min": p.get("remain_time"),
            "file": p.get("display_filename") or p.get("filename") or "",
            "nozzle": [t.get("curr_nozzle_temp"), t.get("target_nozzle_temp")],
            "bed": [t.get("curr_hotbed_temp"), t.get("target_hotbed_temp")],
            "loaded": af.get("loaded"),
            "slots": [{"index": f.get("index"), "unit": f.get("unit"), "color": f.get("color"), "type": f.get("type")}
                      for f in af.get("slots") or []],
            "units": [{"id": e.get("id"), "drying": (e.get("drying_status") or {}).get("status") == 1
                       and ((e.get("drying_status") or {}).get("remain_time") or 0) > 0}
                      for e in af.get("units") or []],
        })
    return JSONResponse(out)


async def bed_clear(request: Request):
    _, printer = _choose(request)
    if not printer:
        return _no_printer()
    printer.bed_clear = True
    return JSONResponse({"bed_clear": True})


def _hex_rgb(h: str):
    h = (h or "#808080").lstrip("#")[:6].ljust(6, "8")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)] + [255]


async def print_job(request: Request):
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    d = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    d = d if isinstance(d, dict) else {}
    pid, printer = _choose(request, str(d.get("printer") or "") or None)
    if not printer:
        return _no_printer()
    spools = _spools_for(pid)
    i = _job(jd)
    mapping = []
    for f in i.get("filaments") or []:
        slot = (d.get("ace") or {}).get(str(f["index"]))
        if slot is None:
            continue
        try:
            slot = int(slot)
        except (TypeError, ValueError):
            return _error("invalid_slot")
        if not 0 <= slot < SLOTS_PER_UNIT * MAX_UNITS:
            return _error("invalid_slot")
        mapping.append({"paint_index": f["index"], "ams_index": slot, "paint_color": _hex_rgb(f.get("color")),
                        "ams_color": _hex_rgb((d.get("ace_color") or {}).get(str(slot), f.get("color"))),
                        "material_type": f.get("type", "")})
    name = Path(i["model"]).stem + ".gcode"
    # shares per ACE slot for spool tracking (grams from the slicer; spread evenly if missing)
    grams_per_filament = {f["index"]: _number(f.get("grams"), 0.0, 0.0, 1e6) for f in i.get("filaments") or []}
    shares = {}
    for z in mapping:
        shares[z["ams_index"]] = shares.get(z["ams_index"], 0.0) + (grams_per_filament.get(z["paint_index"]) or 1.0)
    spools.reserve(shares, request.path_params["job"])
    try:
        k = d.get("calibration") or {}
        await run_in_threadpool(printer.print_file, str(jd / "plate_1.gcode"), name, mapping,
                                bool(k.get("leveling")), bool(k.get("vibration")), bool(k.get("flow")), bool(d.get("timelapse")))
    except PrinterError as e:
        spools.reserve({})
        return _printer_error(e)
    except Exception as e:
        spools.reserve({})
        return _error("print_start_failed", 502, {"type": type(e).__name__})
    on = i.setdefault("printed_on", [""] * len(i.get("printed") or []))
    i.setdefault("printed", []).append(time.strftime("%Y-%m-%d %H:%M"))
    on.append(printer.name)
    _write_job(jd, i)
    drying = None
    if mapping:  # only with the ACE; an error here does not stop the running print
        minutes = _drying_minutes((i.get("values") or {}).get("print_time", ""))
        try:
            units = {z["ams_index"] // SLOTS_PER_UNIT for z in mapping}
            plans = _drying_plans(printer.state().get("ace_flat") or {})
            temps = {u: (plans.get(u) or {}).get("temp", _settings()["drying_temp_other"]) for u in units}
            result = await run_in_threadpool(printer.dry, temps, minutes)
            drying = {"ok": True, "status": result, "minutes": minutes,
                      "units": [{"unit": u + 1, "temp": temps[u]} for u in sorted(temps)]}
        except Exception as e:
            err = e.as_dict() if isinstance(e, PrinterError) else {
                "code": "exception", "params": {"type": type(e).__name__}, "message": type(e).__name__}
            drying = {"ok": False, "error": err}
    return JSONResponse({"ok": True, "drying": drying})


async def command(request: Request):
    _, printer = _choose(request)
    if not printer:
        return _no_printer()
    try:
        await run_in_threadpool(printer.command, request.path_params["action"])
    except PrinterError as e:
        return _printer_error(e)
    return JSONResponse({"ok": True})


async def light(request: Request):
    _, printer = _choose(request)
    if not printer:
        return _no_printer()
    state = request.path_params["state"]
    if state not in ("on", "off"):
        return _error("invalid_request")
    try:
        await run_in_threadpool(printer.light, state == "on")
    except PrinterError as e:
        return _printer_error(e)
    return JSONResponse({"ok": True, "light": printer.state().get("light")})


async def speed(request: Request):
    _, printer = _choose(request)
    if not printer:
        return _no_printer()
    try:
        await run_in_threadpool(printer.speed, int(request.path_params["mode"]))
    except PrinterError as e:
        return _printer_error(e)
    return JSONResponse({"ok": True})


async def ace_drying(request: Request):
    """Start or stop drying of one ACE without a print (2.2.0). Start: temperature from the materials
    in the unit, duration from the body ({"hours": n}) or the setting drying_hours."""
    _, printer = _choose(request)
    if not printer:
        return _no_printer()
    unit, action = request.path_params["unit"], request.path_params["action"]
    if action not in ("start", "stop"):
        return _error("invalid_request")
    try:
        if action == "stop":
            await run_in_threadpool(printer.dry_stop, unit)
            return JSONResponse({"ok": True})
        try:
            raw = await request.json()
        except ValueError:
            raw = {}
        e = _settings()
        hours = (raw or {}).get("hours", e["drying_hours"]) if isinstance(raw, dict) else e["drying_hours"]
        try:
            hours = _check_value("drying_hours", hours)
        except SettingsError as f:
            return _error(f.code, 400, f.params, field="hours", message=str(f))
        plan = _drying_plans(printer.state().get("ace_flat") or {}, e).get(unit)
        if plan is None:
            return _error("ace_unit_missing", 404, message=_message("ace_unit_missing", {}))
        await run_in_threadpool(printer.dry, {unit: plan["temp"]}, hours * 60, True)
    except PrinterError as f:
        return _printer_error(f)
    return JSONResponse({"ok": True, "temp": plan["temp"], "hours": hours, "materials": plan["materials"]})


async def camera(request: Request):
    """Pass the printer's FLV stream through (browser: mpegts.js)."""
    _, printer = _choose(request)
    if not printer:
        return _no_printer()
    try:
        await run_in_threadpool(printer.camera_start)
        source = await run_in_threadpool(urllib.request.urlopen, printer.camera_url(), None, 10)
    except Exception as e:
        return _error("camera_unreachable", 502, {"type": type(e).__name__})

    def chunks():
        try:
            while chunk := source.read(32768):
                yield chunk
        finally:
            source.close()
    return StreamingResponse(iterate_in_threadpool(chunks()), media_type="video/x-flv", headers={"Cache-Control": "no-store"})


async def index(request: Request):
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


def _spools_choice(request: Request):
    pid, _ = _choose(request)
    return _spools_for(pid) if pid else None


async def spools_list(request: Request):
    spools = _spools_choice(request)
    if not spools:
        return JSONResponse({"configured": False, "slots": [], "bookings": [], "open_count": 0,
                             "last_booking": None, "current_job": None})
    return JSONResponse({"configured": True, **spools.listing()})


async def spools_booking(request: Request):
    """Assign an open booking (slot unclear) to a slot or ignore it (1.9.0)."""
    spools = _spools_choice(request)
    if not spools:
        return _no_printer()
    d = await request.json()
    d = d if isinstance(d, dict) else {}
    slot = d.get("slot")
    if slot is not None:
        slot = int(_number(slot, -1, -1, SLOTS_PER_UNIT * MAX_UNITS - 1))
        if slot < 0:
            return _error("slot_required")
    try:
        spools.assign(str(d.get("id") or ""), slot)
    except SpoolError as e:
        return _error(str(e.args[0]), 404)
    return JSONResponse(spools.listing())


async def spools_change(request: Request):
    spools = _spools_choice(request)
    if not spools:
        return _no_printer()
    try:
        slot = int(request.path_params["slot"])
        if request.path_params["action"] == "weight":
            d = await request.json()
            g = _number((d if isinstance(d, dict) else {}).get("grams"), None, 50.0, 10000.0)
            if g is None:
                return _error("weight_range")
            spools.set_weight(slot, g)
        elif request.path_params["action"] == "new":
            spools.new_spool(slot)
        elif request.path_params["action"] == "price":   # 2.3.0, empty = default price
            d = await request.json()
            v = (d if isinstance(d, dict) else {}).get("price_per_kg")
            if v in (None, "", 0):
                spools.set_price(slot, None)
            else:
                try:
                    z = float(str(v).replace(",", "."))
                except ValueError:
                    return _error("price_range")
                if not 0 < z <= 500:
                    return _error("price_range")
                spools.set_price(slot, z)
        else:
            return Response(status_code=404)
    except (KeyError, ValueError):
        return _error("slot_empty", 404)
    return JSONResponse(spools.listing())


async def settings(request: Request):
    if request.method == "GET":
        return JSONResponse({"values": _settings(), "defaults": DEFAULTS})
    try:
        e = _settings_check(await request.json())
    except SettingsError as f:
        if f.code == "invalid_request":
            return _error("invalid_request")
        return _error(f.code, 400, f.params, field=f.field, message=str(f))
    except ValueError:
        return _error("invalid_request")
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(SETTINGS)
    await run_in_threadpool(_apply_settings, e)
    return JSONResponse({"values": e})


async def settings_test(request: Request):
    """Connection test for a printer IP, without switching. Returns non-critical fields only (no token)."""
    try:
        raw = await request.json()
        raw = raw if isinstance(raw, dict) else {}
        ip = _check_ip(raw.get("ip", ""))
        if not ip:
            raise SettingsError("ip", "ip_required")
    except SettingsError as f:
        return _error(f.code, 400, f.params, field=f.field, message=str(f))
    except ValueError:
        return _error("invalid_request")
    try:
        info = await run_in_threadpool(Printer(ip).device_info, 5)
        if not isinstance(info, dict):
            raise ValueError("no JSON answer")
    except Exception as f:  # only the type, no raw message
        return _error("printer_no_answer", 502, {"type": type(f).__name__})
    model = str(info.get("modelId", ""))
    return JSONResponse({"model": str(info.get("modelName") or ""), "model_id": model, "supported": model in ALLOWED_MODELS,
                         "lan_mode": str(info.get("ctrlType", "")).lower() != "cloud"})


async def health(request: Request):
    return JSONResponse({"ok": Path(SLICER).exists(), "printer": bool(PRINTERS)})


app = Starlette(
    routes=[
        Route("/", index),
        Route("/health", health),
        Route("/api/options", options),
        Route("/api/settings", settings, methods=["GET", "POST"]),
        Route("/api/settings/test", settings_test, methods=["POST"]),
        Route("/api/slice", slice_model, methods=["POST"]),
        Route("/api/history", history),
        Route("/api/presets", presets, methods=["GET", "POST", "DELETE"]),
        Route("/api/jobs/{job}/file", download),
        Route("/api/jobs/{job}/model", model_file),
        Route("/api/jobs/{job}/printed", as_printed),
        Route("/api/jobs/{job}", delete_job, methods=["DELETE"]),
        Route("/api/jobs/{job}/print", print_job, methods=["POST"]),
        Route("/api/printers", all_printers),
        Route("/api/printer/status", status),
        Route("/api/printer/bed-clear", bed_clear, methods=["POST"]),
        Route("/api/printer/command/{action}", command, methods=["POST"]),
        Route("/api/printer/camera", camera),
        Route("/api/printer/ace/{unit:int}/drying/{action}", ace_drying, methods=["POST"]),
        Route("/api/printer/light/{state}", light, methods=["POST"]),
        Route("/api/printer/speed/{mode:int}", speed, methods=["POST"]),
        Route("/api/stats", stats),
        Route("/api/spools", spools_list),
        Route("/api/spools/booking", spools_booking, methods=["POST"]),
        Route("/api/spools/{slot:int}/{action}", spools_change, methods=["POST"]),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
    ],
    # Without AUTH_USER there is no login; then restrict access in the network (e.g. reverse proxy with an access list).
    middleware=[Middleware(SameOriginWrites), Middleware(NoCache)] + ([Middleware(BasicAuth)] if AUTH_USER else []),
    # A missing or broken JSON body is a client error (400), not a server error (500)
    exception_handlers={json.JSONDecodeError: lambda request, exc: _error("invalid_json")},
)
