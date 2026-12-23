"""druck - Upload, 3D-Ansicht, Auto-Slice und Druck fuer den Anycubic Kobra S1.

Ablauf: Modell (STL/3MF/OBJ) hochladen -> Qualitaet, Material, Groesse, Drehung, Kopien
waehlen -> Slicer Next im Kommandozeilenmodus (xvfb) -> Druckzeit, Filament, Datei ->
Bett frei bestaetigen, ACE-Faecher zuordnen, drucken. Verlauf mit Nachdruck, Vorlagen.
Druckeranbindung: drucker.py (LAN-Modus, ohne Cloud).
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

from drucker import ERLAUBTE_MODELLE, FAECHER_JE_EINHEIT, MAX_EINHEITEN, Drucker, DruckerFehler
from gedruckt import platte_stl
from spulen import Spulen
from transform import anwenden as transform_anwenden, masse as transform_masse

SLICER = os.environ.get("SLICER", "/usr/bin/AnycubicSlicerNext")
PROFILE_DIR = Path(os.environ.get("PROFILE_DIR", "/usr/share/AnycubicSlicerNext/resources/profiles/Anycubic"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
DUESE = os.environ.get("DUESE", "Anycubic Kobra S1 0.4 nozzle")
VERSION = "1.12.0"
QUELLE = "https://github.com/mZ738/kobra-s1-print"
AUTH_USER = os.environ.get("AUTH_USER", "").strip()
AUTH_FILE = os.environ.get("AUTH_FILE", "/run/secrets/druck_password")
MAX_MB = int(os.environ.get("MAX_UPLOAD_MB", "200"))
KEEP_JOBS = int(os.environ.get("KEEP_JOBS", "30"))
SLICE_TIMEOUT = int(os.environ.get("SLICE_TIMEOUT", "900"))
DRUCKER_IP = os.environ.get("DRUCKER_IP", "").strip()
ENDUNGEN = {".stl", ".3mf", ".obj"}
STATIC = Path(__file__).parent / "static"
JOBS = DATA_DIR / "jobs"
VORLAGEN = DATA_DIR / "vorlagen.json"
JOBS.mkdir(parents=True, exist_ok=True)
JOB_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
_lock = asyncio.Lock()
# --- Einstellungen (1.11.0): Datei in DATA_DIR, Umgebungsvariablen sind die Vorbelegung ---
log = logging.getLogger("druck")
EINSTELLUNGEN = DATA_DIR / "einstellungen.json"
# Mehrere Drucker seit 1.12.0: Liste aus {id, name, ip}; DRUCKER_IP belegt nur den ersten vor
MAX_DRUCKER = 8
DRUCKER_ID_RE = re.compile(r"d\d{1,12}")
STANDARD = {"drucker": [{"id": "d1", "name": "Kobra S1", "ip": DRUCKER_IP}] if DRUCKER_IP else [], "takt_druck_s": 10, "takt_leer_s": 10, "keep_jobs": KEEP_JOBS,
            "standard_qualitaet": "0.20mm Standard", "standard_material": "Anycubic PLA+",
            "qualitaeten_sichtbar": ["0.12mm Standard", "0.20mm Standard", "0.28mm Standard"],
            "materialien_sichtbar": ["Anycubic PLA+", "Anycubic PLA", "Anycubic PETG", "Anycubic TPU", "Generic PLA"]}
# Feldnamen wie die Beschriftungen auf der Einstellungsseite, damit eine Fehlermeldung das Feld eindeutig nennt
FELDNAME = {"drucker": "Drucker", "drucker_ip": "IP-Adresse des Druckers", "takt_druck_s": "Abfragetakt während eines Drucks",
            "takt_leer_s": "Abfragetakt sonst", "keep_jobs": "Gespeicherte Aufträge", "standard_qualitaet": "Vorauswahl Qualität",
            "standard_material": "Vorauswahl Material", "qualitaeten_sichtbar": "Sichtbare Qualitätsstufen",
            "materialien_sichtbar": "Sichtbare Materialien"}
BEREICH = {"takt_druck_s": (2, 60), "takt_leer_s": (2, 60), "keep_jobs": (5, 200)}


class EinstFehler(ValueError):
    def __init__(self, feld: str, text: str, name: str | None = None):
        super().__init__(f"{name or FELDNAME.get(feld, feld)}: {text}")
        self.feld = feld


def _ip_pruefen(v, feld: str = "drucker_ip", name: str | None = None) -> str:
    if not isinstance(v, str):
        raise EinstFehler(feld, "Text erwartet.", name)
    ip = v.strip()
    if not ip:
        return ""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        raise EinstFehler(feld, "keine gültige IP-Adresse.", name)
    if a.version != 4 or not a.is_private or a.is_loopback or a.is_unspecified or a.is_link_local:
        raise EinstFehler(feld, "nur private IPv4-Adressen im lokalen Netz, z. B. 192.168.1.50.", name)
    return ip


def _drucker_liste_pruefen(v) -> list:
    """Druckerliste (1.12.0). Feldnamen drucker-<n>-name/-ip passen zu den Eingabefeldern der Einstellungsseite."""
    if not isinstance(v, list):
        raise EinstFehler("drucker", "Liste erwartet.")
    if len(v) > MAX_DRUCKER:
        raise EinstFehler("drucker", f"höchstens {MAX_DRUCKER} Drucker.")
    aus, ips = [], set()
    for n, d in enumerate(v):
        if not isinstance(d, dict):
            raise EinstFehler("drucker", "Eintrag ungültig.")
        name = d.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
            raise EinstFehler(f"drucker-{n}-name", "1 bis 40 Zeichen.", f"Name von Drucker {n + 1}")
        ip = _ip_pruefen(d.get("ip", ""), f"drucker-{n}-ip", f"IP-Adresse von Drucker {n + 1}")
        if not ip:
            raise EinstFehler(f"drucker-{n}-ip", "bitte eine Adresse eingeben.", f"IP-Adresse von Drucker {n + 1}")
        if ip in ips:
            raise EinstFehler(f"drucker-{n}-ip", "steht schon bei einem anderen Drucker.", f"IP-Adresse von Drucker {n + 1}")
        ips.add(ip)
        did = d.get("id")
        if not (isinstance(did, str) and DRUCKER_ID_RE.fullmatch(did)) or any(x["id"] == did for x in aus):
            did = None
        aus.append({"id": did, "name": name.strip(), "ip": ip})
    for x in aus:  # neue Drucker: eindeutige Kennung, nie die eines frueher entfernten (eigene Spulendatei)
        if x["id"] is None:
            k = int(time.time() * 1000) % 10**12
            while any(y["id"] == f"d{k}" for y in aus):
                k += 1
            x["id"] = f"d{k}"
    return aus


def _wert_pruefen(k: str, v, profile: dict | None = None):
    """Ein Wert der Einstellungen; profile=None beim Laden (Profilnamen sind dann noch nicht bekannt)."""
    if k == "drucker":
        return _drucker_liste_pruefen(v)
    if k in BEREICH:
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise EinstFehler(k, "ganze Zahl erwartet.")
        try:
            z = int(v)
        except (TypeError, ValueError):
            raise EinstFehler(k, "ganze Zahl erwartet.")
        lo, hi = BEREICH[k]
        if not lo <= z <= hi:
            raise EinstFehler(k, f"erlaubt sind {lo} bis {hi}.")
        return z
    if k in ("standard_qualitaet", "standard_material"):
        if not isinstance(v, str) or (profile is not None and v not in profile[k]):
            raise EinstFehler(k, "unbekanntes Profil.")
        return v
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise EinstFehler(k, "Liste erwartet.")
    liste = list(dict.fromkeys(x for x in v if profile is None or x in profile[k]))
    if not 1 <= len(liste) <= 12:
        raise EinstFehler(k, "mindestens 1, höchstens 12 auswählen.")
    return liste


def _einst() -> dict:
    """Gespeicherte Einstellungen; ein ungueltiger Wert faellt einzeln auf die Vorbelegung zurueck (wird geloggt)."""
    e = dict(STANDARD)
    try:
        roh = json.loads(EINSTELLUNGEN.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return e
    except (OSError, ValueError) as f:
        log.warning("einstellungen.json nicht lesbar (%s), Vorbelegung gilt", type(f).__name__)
        return e
    if not isinstance(roh, dict):
        log.warning("einstellungen.json ist kein Objekt, Vorbelegung gilt")
        return e
    if "drucker" not in roh and "drucker_ip" in roh:  # Stand bis 1.11.x: ein Drucker
        ip = roh["drucker_ip"]
        roh["drucker"] = [{"id": "d1", "name": "Kobra S1", "ip": ip}] if isinstance(ip, str) and ip.strip() else []
    for k in STANDARD:
        if k in roh:
            try:
                e[k] = _wert_pruefen(k, roh[k])
            except EinstFehler as f:
                log.warning("einstellungen.json: %s Vorbelegung gilt", f)
    return e


def _einst_pruefen(roh) -> dict:
    if not isinstance(roh, dict):
        raise ValueError("JSON-Objekt erwartet.")
    e = _einst()
    q = {x["name"] for x in _profile("process")}
    m = {x["name"] for x in _profile("filament")}
    profile = {"standard_qualitaet": q, "qualitaeten_sichtbar": q, "standard_material": m, "materialien_sichtbar": m}
    for k in STANDARD:
        if k in roh:
            e[k] = _wert_pruefen(k, roh[k], profile)
    return e


# --- Drucker und Spulenbestand je Drucker (1.12.0) ---
DRUCKER: dict[str, Drucker] = {}   # Reihenfolge wie in den Einstellungen; wird nur als Ganzes ersetzt, nie veraendert
SPULEN: dict[str, Spulen] = {}
_EINST_SPERRE = threading.Lock()   # ein Anwenden der Einstellungen zur Zeit
_SPULEN_SPERRE = threading.Lock()


def _spulen_fuer(did: str) -> Spulen:
    """Der erste Drucker (d1, Stand bis 1.11.x) behaelt spulen.json, jeder weitere bekommt eine eigene Datei."""
    with _SPULEN_SPERRE:
        if did not in SPULEN:
            SPULEN[did] = Spulen(DATA_DIR / ("spulen.json" if did == "d1" else f"spulen-{did}.json"))
        return SPULEN[did]


def _bericht_fuer(did: str):
    def bericht():
        d = DRUCKER.get(did)
        if not d:
            return
        z = d.zustand()
        a = z.get("ace_flach") or {}
        info = z.get("info") or {}
        _spulen_fuer(did).aktualisieren(a.get("faecher") or [], a.get("geladen"), info.get("project"), info.get("last_project"))
    return bericht


def _einst_anwenden(e: dict):
    """Druckerliste und Takt zur Laufzeit uebernehmen, ohne Neustart der App (blockiert kurz, im Threadpool aufrufen).

    Das neue Verzeichnis wird vollstaendig aufgebaut und dann in einem Schritt getauscht; Leser im Event-Loop sehen
    so immer eine vollstaendige Liste. Die Sperre verhindert doppelte Drucker-Objekte bei gleichzeitigem Speichern."""
    global DRUCKER
    with _EINST_SPERRE:
        alt = DRUCKER
        neu = {}
        for did, d in ((x["id"], x) for x in e["drucker"]):
            obj = alt.get(did)
            if not obj:
                obj = Drucker(d["ip"], d["name"])
                obj.bei_bericht = _bericht_fuer(did)
                _spulen_fuer(did)
            obj.name = d["name"]
            obj.takt_setzen(e["takt_druck_s"], e["takt_leer_s"])
            if obj.ip != d["ip"]:
                obj.ip_setzen(d["ip"])
            obj.start()
            neu[did] = obj
        DRUCKER = neu
        for did, obj in alt.items():
            if did not in neu:
                obj.beenden()


def _wahl(request: Request, did: str | None = None):
    """Gewaehlter Drucker: ?d=<id> (oder Feld drucker im Rumpf); ohne Angabe der erste. Unbekannte Kennung = keiner."""
    did = did or request.query_params.get("d") or ""
    if did:
        return (did, DRUCKER[did]) if did in DRUCKER else (None, None)
    return next(iter(DRUCKER.items()), (None, None))


_einst_anwenden(_einst())


def _passwort() -> bytes:
    try:
        return Path(AUTH_FILE).read_text(encoding="utf-8").strip().encode()
    except OSError:
        return b""


class BasicAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path in ("/gesund", "/static/manifest.webmanifest", "/static/icon.svg"):
            return await call_next(request)
        pw = _passwort()
        kopf = request.headers.get("authorization", "")
        ok = False
        if pw and kopf.startswith("Basic "):
            try:
                user, _, gegeben = base64.b64decode(kopf[6:]).decode().partition(":")
                ok = hmac.compare_digest(user.encode(), AUTH_USER.encode()) and hmac.compare_digest(gegeben.encode(), pw)
            except Exception:
                ok = False
        if not ok:
            return Response("Anmeldung erforderlich", status_code=401, headers={"WWW-Authenticate": 'Basic realm="Druck"'})
        return await call_next(request)


class NurEigeneSeite(BaseHTTPMiddleware):
    """Schreibende Anfragen nur von der eigenen Seite (1.11.0).
    Ohne Anmeldung koennte sonst eine fremde Webseite im Browser eines Nutzers im LAN per POST
    Einstellungen aendern oder Befehle an den Drucker schicken. Moderne Browser senden Sec-Fetch-Site,
    sonst wird Origin gegen Host geprueft; Werkzeuge wie curl senden keins von beiden und bleiben erlaubt."""
    async def dispatch(self, request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            sfs = request.headers.get("sec-fetch-site")
            origin = request.headers.get("origin")
            fremd = sfs not in (None, "same-origin", "none") or (
                sfs is None and origin and urllib.parse.urlsplit(origin).netloc != request.headers.get("host"))
            if fremd:
                return _fehler("Anfrage von einer fremden Seite abgelehnt.", 403)
        return await call_next(request)


class KeinCache(BaseHTTPMiddleware):
    """Eigene Oberflaechendateien immer neu pruefen lassen (iOS hielt sonst ein altes app.js fest)."""
    async def dispatch(self, request, call_next):
        antwort = await call_next(request)
        p = request.url.path
        if p.startswith("/static/") and "/vendor/" not in p:
            antwort.headers["Cache-Control"] = "no-cache"
        return antwort


def _fehler(text, code=400, **mehr):
    return JSONResponse({"fehler": text, **mehr}, status_code=code)


def _profile(art: str) -> list[dict]:
    endung = f" @{DUESE}.json"
    liste = []
    for p in sorted((PROFILE_DIR / art).glob(f"*{endung}")):
        name = p.name[: -len(endung)]
        if "((" not in name:
            liste.append({"id": p.name, "name": name})
    if art == "process":
        liste.sort(key=lambda x: float(m.group(1)) if (m := re.match(r"([\d.]+)", x["name"])) else 99)
    return liste


async def optionen(request: Request):
    return JSONResponse({"duese": DUESE, "qualitaet": _profile("process"), "material": _profile("filament"),
                         "slicer": os.environ.get("ASN_VERSION", ""), "version": VERSION, "quelle": QUELLE, "drucker": bool(DRUCKER),
                         "drucker_liste": [{"id": k, "name": d.name} for k, d in DRUCKER.items()], "einstellungen": _einst()})


def _gcode_werte(gcode: Path) -> dict:
    werte = {}
    try:
        with gcode.open("rb") as f:
            f.seek(0, 2)
            groesse = f.tell()
            teile = []
            for start in (0, max(0, groesse - 200_000)):
                f.seek(start)
                teile.append(f.read(200_000).decode("utf-8", "replace"))
        text = "\n".join(teile)
    except OSError:
        return werte
    for k, m in {"druckzeit": r";\s*estimated printing time[^=]*=\s*(.+)",
                 "filament_g": r";\s*total filament used \[g\]\s*=\s*([\d.]+)",
                 "filament_g2": r";\s*filament used \[g\]\s*=\s*([\d.,\s]+)",
                 "schichten": r";\s*total layer number:\s*(\d+)",
                 "farbwechsel": r";\s*total filament change\s*=\s*(\d+)"}.items():
        if t := re.search(m, text):
            werte[k] = t.group(1).strip()
    if "filament_g" not in werte and "filament_g2" in werte:
        werte["filament_g"] = f"{sum(float(x) for x in re.split(r'[,\s]+', werte['filament_g2']) if x):.2f}"
    werte.pop("filament_g2", None)
    return werte


def _filamente(paket: Path) -> list[dict]:
    """Benutzte Filamente der Platte 1 aus Metadata/slice_info.config (Farbe, Typ, Index)."""
    try:
        with zipfile.ZipFile(paket) as z:
            wurzel = ET.fromstring(z.read("Metadata/slice_info.config"))
    except (KeyError, zipfile.BadZipFile, ET.ParseError, OSError):
        return []
    liste = []
    for f in wurzel.iter("filament"):
        try:
            liste.append({"index": int(f.get("id", "1")) - 1, "typ": f.get("type", ""), "farbe": f.get("color", "#808080"),
                          "gramm": f.get("used_g", "")})
        except ValueError:
            pass
    return liste


_KENNUNG = re.compile(rb'\s*<metadata name="(?:Application|BambuStudio:3mfVersion)"[^>]*>[^<]*</metadata>')
_CORE = re.compile(r"core\.\d+")


def _nur_farbzuordnung(cfg: bytes | None) -> bytes | None:
    """Aus Metadata/model_settings.config nur die Farbzuordnung (metadata key="extruder" je Objekt und Teil) behalten."""
    if not cfg:
        return None
    try:
        alt = ET.fromstring(cfg)
    except ET.ParseError:
        return None
    neu = ET.Element("config")
    for o in alt.iter("object"):
        oe = None
        for m in o.findall("metadata"):
            if m.get("key") == "extruder":
                oe = ET.SubElement(neu, "object", id=o.get("id", ""))
                ET.SubElement(oe, "metadata", key="extruder", value=m.get("value", "1"))
        for p in o.findall("part"):
            for m in p.findall("metadata"):
                if m.get("key") == "extruder":
                    if oe is None:
                        oe = ET.SubElement(neu, "object", id=o.get("id", ""))
                    pe = ET.SubElement(oe, "part", id=p.get("id", ""), subtype=p.get("subtype", "normal_part"))
                    ET.SubElement(pe, "metadata", key="extruder", value=m.get("value", "1"))
    return ET.tostring(neu, encoding="utf-8", xml_declaration=True) if len(neu) else None


def _teile_zuweisen(modell: Path, teile: dict[str, int]) -> None:
    """Farbe je Teil (1.10.0): Filamentnummer (1-basiert) je Objekt als metadata key="extruder" in
    Metadata/model_settings.config. --load-filament-ids der CLI gilt je Eingabedatei, nicht je Objekt
    (gemessen 2026-12-22: "loaded_filament_ids size 5 should be the same with input files size 1").
    Teile eines Objekts bekommen dieselbe Nummer, damit eine Zuordnung aus der Datei sie nicht uebersteuert."""
    with zipfile.ZipFile(modell) as zi:
        inhalt = {n: zi.read(n) for n in zi.namelist()}
    try:
        wurzel = ET.fromstring(inhalt["Metadata/model_settings.config"])
    except (KeyError, ET.ParseError):
        wurzel = ET.Element("config")
    objekte = {o.get("id"): o for o in wurzel.findall("object")}
    for oid, nr in teile.items():
        o = objekte.get(oid)
        if o is None:
            o = objekte[oid] = ET.SubElement(wurzel, "object", id=oid)
        for ziel in [o, *o.findall("part")]:
            m = next((m for m in ziel.findall("metadata") if m.get("key") == "extruder"), None)
            if m is None:
                m = ET.SubElement(ziel, "metadata", key="extruder")
            m.set("value", str(nr))
    inhalt["Metadata/model_settings.config"] = ET.tostring(wurzel, encoding="utf-8", xml_declaration=True)
    tmp = modell.with_name(modell.name + ".neu")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        for n, b in inhalt.items():
            zo.writestr(n, b)
    tmp.replace(modell)


def _bereinigen(modell: Path) -> bool:
    """Schreibt eine 3MF als reine Modelldatei neu: ohne Metadata/ (Projekt- und Objekteinstellungen, Vorschaubilder)
    und ohne die Kennung Application/BambuStudio:3mfVersion im Modell. Geometrie und Lage bleiben unveraendert.
    Seit 1.10.0 bleibt die Farbzuordnung je Objekt und Teil als minimale model_settings.config erhalten
    (gemessen 2026-12-22: Datei ohne Kennung, nur mit dieser Zuordnung, slict mit zwei Farben).

    Anlass 2026-12-22: Eine 3MF, die sich als BambuStudio-Projekt ausgibt, aber unvollstaendig ist, laesst den Slicer
    beim Einlesen abstuerzen (exit 139, "calc_exclude_triangles" und Segmentation fault). Gemessen: ohne Kennung UND ohne
    Metadata/*.config slict dieselbe Datei; jedes allein reicht nicht. Nur fuer den zweiten Versuch nach einem Absturz."""
    try:
        with zipfile.ZipFile(modell) as zi:
            teile = {n: zi.read(n) for n in zi.namelist() if not n.startswith("Metadata/")}
            try:
                farben = _nur_farbzuordnung(zi.read("Metadata/model_settings.config"))
            except KeyError:
                farben = None
    except (zipfile.BadZipFile, OSError):
        return False
    if "3D/3dmodel.model" not in teile:
        return False
    if farben:
        teile["Metadata/model_settings.config"] = farben
    teile["3D/3dmodel.model"] = _KENNUNG.sub(b"", teile["3D/3dmodel.model"])
    for n in [n for n in teile if n.endswith(".rels")]:
        # Verweise auf entfernte Vorschaubilder (Target="/Metadata/...") mit entfernen
        teile[n] = re.sub(rb'<Relationship [^>]*Target="/?Metadata/[^"]*"[^>]*/>', b"", teile[n])
    tmp = modell.with_name(modell.name + ".neu")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        for n, b in teile.items():
            zo.writestr(n, b)
    tmp.replace(modell)
    return True


def _core_weg(jd: Path) -> None:
    """Speicherabbilder eines abgestuerzten Slicers (je ~44 MB, cwd = Auftragsordner) entfernen."""
    for f in jd.iterdir():
        if _CORE.fullmatch(f.name):
            f.unlink(missing_ok=True)


def _nicht_auf_platte(paket: Path) -> list[str]:
    """Teile, die der Slicer beim Verteilen (--arrange) nicht mehr auf Platte 1 untergebracht hat.

    Passt nicht alles aufs Bett, legt der Slicer den Rest auf eine weitere Platte neben dem Bett
    (gemessen 2026-12-19: Build-Item bei x = 425 mm, Bett 250 mm) und slict trotzdem nur Platte 1.
    Das Teil fehlt dann im G-Code, ohne Fehlermeldung. Erkannt wird es an der Lage des Build-Items in
    Bettkoordinaten; den Namen liefert Metadata/model_settings.config."""
    try:
        with zipfile.ZipFile(paket) as z:
            modell = ET.fromstring(z.read("3D/3dmodel.model"))
            try:
                einst = ET.fromstring(z.read("Metadata/model_settings.config"))
            except KeyError:
                einst = None
    except (KeyError, zipfile.BadZipFile, ET.ParseError, OSError):
        return []
    namen = {}
    if einst is not None:
        for o in einst.iter("object"):
            for m in o.findall("metadata"):
                if m.get("key") == "name":
                    namen[o.get("id")] = m.get("value", "")
                    break
    fehlt = []
    for item in modell.iter():
        if not item.tag.endswith("}item") and item.tag != "item":
            continue
        try:
            t = [float(v) for v in (item.get("transform") or "").split()]
        except ValueError:
            continue
        if len(t) != 12:
            continue
        x, y = t[9], t[10]
        if not (0 <= x <= BAURAUM[0] and 0 <= y <= BAURAUM[1]):
            fehlt.append(namen.get(item.get("objectid"), "") or f"Teil {item.get('objectid')}")
    return fehlt


def _aufraeumen():
    jobs = sorted((p for p in JOBS.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
    for alt in jobs[_einst()["keep_jobs"]:]:
        shutil.rmtree(alt, ignore_errors=True)


def _zahl(wert, standard, lo, hi):
    try:
        return max(lo, min(hi, float(wert)))
    except (TypeError, ValueError):
        return standard


def _bauraum():
    """Bauraum aus dem Maschinenprofil (Kobra S1 0.4: printable_area 0..250 x 0..250, printable_height 250)."""
    try:
        j = json.loads((PROFILE_DIR / "machine" / (DUESE + ".json")).read_text(encoding="utf-8"))
        ecken = [tuple(float(v) for v in e.split("x")) for e in j["printable_area"]]
        return (max(e[0] for e in ecken) - min(e[0] for e in ecken),
                max(e[1] for e in ecken) - min(e[1] for e in ecken), float(j["printable_height"]))
    except Exception:
        return (250.0, 250.0, 250.0)


BAURAUM = _bauraum()
# ACE-Trocknung bei jedem Druck mit ACE (Voreinstellung).
# 45 C: Wert der Anycubic-App und in HA, untere Grenze der Herstellerangabe PLA+ (45-50 C).
TROCKNEN_TEMP = int(os.environ.get("TROCKNEN_TEMP", "45"))


def _trocken_minuten(druckzeit: str) -> int:
    """Druckzeit des Slicers ("1d 2h 34m 19s") auf volle Stunden aufgerundet, 2-24 h (Bereich des ACE 2 Pro)."""
    s = 0
    for zahl, einheit in re.findall(r"(\d+)\s*([dhms])", druckzeit or ""):
        s += int(zahl) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[einheit]
    return max(2, min(24, math.ceil(s / 3600))) * 60
BETT_RAND = 5.0  # mm Luft in X und Y (Skirt, Rand)
# Stuetzen (1.8.0): Wert der App -> support_type im Prozessprofil.
# Die S1-Profile sind flach (inherits leer); die uebrigen Stuetzwerte (nur vom Bett, Winkel) bleiben die der Stufe.
STUETZEN = {"aus": None, "baum": "tree(auto)", "normal": "normal(auto)"}


def _passend(modell: Path, groesse: float, drehung: float):
    """Verkleinert nur, wenn das Modell nicht in den Bauraum passt. Rueckgabe: (Groesse in %, Hinweis oder None).
    Bei Drehen "Auto" kippt der Slicer das Modell noch (--orient): dann muss die laengste Seite passen."""
    try:
        m = transform_masse(modell, groesse, drehung)
    except Exception:
        return groesse, None
    if not m or min(m) <= 0:
        return groesse, None
    bx, by, bz = BAURAUM[0] - BETT_RAND, BAURAUM[1] - BETT_RAND, BAURAUM[2]
    if drehung == 0:
        f = min(bx, by, bz) / max(m)
    else:
        f = min(bx / m[0], by / m[1], bz / m[2])
    if f >= 1:
        return groesse, None
    neu = math.floor(groesse * f * 10) / 10
    return neu, {"von": groesse, "auf": neu, "masse_mm": [round(v, 1) for v in m],
                 "bauraum_mm": [round(v) for v in BAURAUM]}


FARBE_RE = re.compile(r"#[0-9a-fA-F]{6}")
MAX_FILAMENTE = 16


def _filament_profile(jd: Path, filamente: list[dict]) -> str:
    """Mehrfarbig (1.10.0): je Filament eine Kopie des Materialprofils mit der Farbe des ACE-Fachs im Auftragsordner.
    Die S1-Profile haben kein filament_colour; ohne Kopie nennt der G-Code fuer jedes Filament dieselbe Standardfarbe."""
    pfade = []
    for n, f in enumerate(filamente, 1):
        p = json.loads((PROFILE_DIR / "filament" / f["material"]).read_text(encoding="utf-8"))
        p["filament_colour"] = [f["farbe"]]
        ziel = jd / f"filament_{n}.json"
        ziel.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
        pfade.append(str(ziel))
    return ";".join(pfade)


async def _slicen(jd: Path, modell: Path, q: str, mat: str, groesse: float, drehung: float, kopien: int,
                  verkleinern_ok: bool = False, stuetzen: str = "aus", filamente: list | None = None,
                  teile: dict | None = None):
    basis = modell.stem
    groesse, verkleinert = await asyncio.to_thread(_passend, modell, groesse, drehung)
    # Zu gross: nur nach Bestaetigung verkleinern, sonst gar nicht slicen
    if verkleinert and not verkleinern_ok:
        return None, _fehler(f"Modell ist größer als das Bett. Verkleinern auf {verkleinert['auf']} % bestätigen "
                             "oder die Größe selbst kleiner stellen.", 422, zu_gross=verkleinert)
    # immer Platte 1: "--repetitions" verlangt eine bestimmte Platte ("can not set repetitions when slice all"), gedruckt wird ohnehin plate_1
    prozess = PROFILE_DIR / "process" / q
    if STUETZEN.get(stuetzen):
        # Kopie des Profils mit eingeschalteten Stuetzen im Auftragsordner; das Systemprofil bleibt unveraendert
        p = json.loads(prozess.read_text(encoding="utf-8"))
        p["enable_support"], p["support_type"] = "1", STUETZEN[stuetzen]
        prozess = jd / "prozess.json"
        prozess.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    cmd = ["xvfb-run", "-a", SLICER, "--slice", "1", "--arrange", "1",
           "--load-settings", f"{PROFILE_DIR / 'machine' / (DUESE + '.json')};{prozess}",
           "--load-filaments", (await asyncio.to_thread(_filament_profile, jd, filamente)) if filamente
           else str(PROFILE_DIR / "filament" / mat), "--outputdir", str(jd),
           "--export-3mf", f"{basis}.gcode.3mf"]
    if teile:
        try:
            await asyncio.to_thread(_teile_zuweisen, modell, teile)
        except (KeyError, zipfile.BadZipFile, OSError, ET.ParseError):
            return None, _fehler("Farben je Teil ließen sich nicht in die Datei schreiben.", 422)
    # --scale/--rotate der CLI stuerzen ab (exit 139), --repetitions geht nicht: selbst umrechnen, Kopien per --clone-objects
    await asyncio.to_thread(transform_anwenden, modell, groesse, drehung)
    cmd += ["--orient", "1" if drehung == 0 else "0"]
    if kopien > 1:
        cmd += ["--clone-objects", str(kopien)]
    if modell.suffix.lower() == ".3mf":
        # reiner Schalter ohne Wert: "--allow-newer-file 1" liest die 1 als Eingabedatei ("No such file: 1", return -3)
        cmd += ["--allow-newer-file"]
    cmd.append(str(modell))
    t0 = time.time()
    bereinigt = False
    log = b""
    while True:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=jd)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=SLICE_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            return None, _fehler(f"Slicen nach {SLICE_TIMEOUT} s abgebrochen.", 504)
        log += out or b""
        await asyncio.to_thread(_core_weg, jd)
        # Absturz (139 = Segmentation fault, durch xvfb-run weitergereicht) bei einer 3MF: einmal als reine Modelldatei
        if (proc.returncode in (139, -11) and not bereinigt and modell.suffix.lower() == ".3mf"
                and await asyncio.to_thread(_bereinigen, modell)):
            bereinigt = True
            log += b"\n--- Slicer abgestuerzt: zweiter Versuch ohne Projektangaben der 3MF ---\n"
            continue
        break
    (jd / "slicer.log").write_bytes(log)
    out = log
    paket = jd / f"{basis}.gcode.3mf"
    if proc.returncode != 0 or not paket.exists() or not (jd / "plate_1.gcode").exists():
        ende = (out or b"").decode("utf-8", "replace").strip().splitlines()[-5:]
        return None, _fehler("Slicen fehlgeschlagen.", 500, exit=proc.returncode, log=ende)
    fehlt = _nicht_auf_platte(paket)
    if fehlt:
        # Kein info.json: der Auftrag erscheint nicht im Verlauf und kann nicht gedruckt werden (bewusst Fehler, keine Warnung)
        return None, _fehler(f"Passt nicht alles aufs Bett, es fehlt: {', '.join(fehlt)}. Weniger Teile oder Kopien "
                             "oder eine kleinere Größe wählen.", 422, nicht_auf_bett=fehlt)
    info = {"job": jd.name, "zeit": time.strftime("%Y-%m-%d %H:%M"), "modell": modell.name, "qualitaet": q, "material": mat,
            "groesse": groesse, "drehung": drehung, "kopien": kopien, "dauer_s": round(time.time() - t0, 1),
            "werte": _gcode_werte(jd / "plate_1.gcode"), "filamente": _filamente(paket), "datei": paket.name,
            "gedruckt": [], "verkleinert": verkleinert, "stuetzen": stuetzen, "bereinigt": bereinigt,
            "farben": [{"fach": f["fach"], "farbe": f["farbe"], "material": f["material"]} for f in filamente] if filamente else None}
    (jd / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return info, None


async def slicen(request: Request):
    if int(request.headers.get("content-length") or 0) > MAX_MB * 1024 * 1024:
        return _fehler(f"Datei zu gross (hoechstens {MAX_MB} MB).", 413)
    try:
        form = await request.form(max_files=1, max_fields=20)
    except TypeError:  # Starlette 0.31 kennt die Grenzen nicht
        form = await request.form()
    datei = form.get("datei")
    q, mat = form.get("qualitaet", ""), form.get("material", "")
    groesse = _zahl(form.get("groesse"), 100, 10, 500)
    drehung = _zahl(form.get("drehung"), 0, 0, 359)
    kopien = int(_zahl(form.get("kopien"), 1, 1, 20))
    verkleinern_ok = form.get("verkleinern") == "1"
    stuetzen = form.get("stuetzen") or "aus"
    if stuetzen not in STUETZEN:
        return _fehler("Stützen: nur aus, baum oder normal.")
    # Mehrfarbig (1.10.0): filamente = [{fach, material, farbe}] je Filamentnummer, teile = {Objekt-ID: Filamentnummer}
    try:
        filamente = json.loads(form.get("filamente") or "null")
        teile = json.loads(form.get("teile") or "null")
    except ValueError:
        return _fehler("Farbangaben unlesbar.")
    materialien = {p["id"] for p in _profile("filament")}
    if filamente is not None:
        if (not isinstance(filamente, list) or not 1 <= len(filamente) <= MAX_FILAMENTE or not all(
                isinstance(f, dict) and isinstance(f.get("fach"), int) and 0 <= f["fach"] < MAX_FILAMENTE
                and f.get("material") in materialien and FARBE_RE.fullmatch(str(f.get("farbe", ""))) for f in filamente)):
            return _fehler("Farbangaben ungültig.")
    if teile is not None:
        n = len(filamente or [])
        if (not isinstance(teile, dict) or not n or len(teile) > 500 or not all(
                re.fullmatch(r"\d{1,6}", str(k)) and isinstance(v, int) and 1 <= v <= n for k, v in teile.items())):
            return _fehler("Farben je Teil ungültig.")
    if datei is None or not getattr(datei, "filename", ""):
        return _fehler("Keine Datei gewaehlt.")
    endung = Path(datei.filename).suffix.lower()
    if endung not in ENDUNGEN:
        return _fehler("Nur STL, 3MF oder OBJ.")
    if teile and endung != ".3mf":
        return _fehler("Farben je Teil gehen nur bei 3MF-Dateien.")
    if q not in {p["id"] for p in _profile("process")} or mat not in {p["id"] for p in _profile("filament")}:
        return _fehler("Qualitaet oder Material unbekannt.")
    if _lock.locked():
        return _fehler("Es wird gerade geslict, bitte kurz warten.", 409)
    async with _lock:
        jd = JOBS / (time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3))
        jd.mkdir()
        basis = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(datei.filename).stem)[:60] or "modell"
        modell = jd / f"{basis}{endung}"
        with modell.open("wb") as o:
            shutil.copyfileobj(datei.file, o)
        info, fehler = await _slicen(jd, modell, q, mat, groesse, drehung, kopien, verkleinern_ok, stuetzen, filamente, teile)
        if not info and not (jd / "slicer.log").exists():
            # nicht geslict (zu gross): Auftragsordner dieses Aufrufs wieder entfernen, nur Modell darin
            modell.unlink(missing_ok=True)
            jd.rmdir()
        _aufraeumen()
        return fehler or JSONResponse(info)


def _jobdir(request: Request):
    jid = request.path_params["job"]
    jd = JOBS / jid
    return jd if JOB_RE.fullmatch(jid) and jd.is_dir() and (jd / "info.json").exists() else None


def _info(jd: Path) -> dict:
    return json.loads((jd / "info.json").read_text(encoding="utf-8"))


async def herunterladen(request: Request):
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    i = _info(jd)
    return FileResponse(jd / i["datei"], filename=i["datei"], media_type="application/octet-stream")


async def modell(request: Request):
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    return FileResponse(jd / _info(jd)["modell"], media_type="application/octet-stream")


async def gedruckt(request: Request):
    """Lage nach dem Slicen (automatische Drehung, Platz auf dem Bett) als STL in Bettkoordinaten."""
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    ziel = jd / "gedruckt.stl"
    if not ziel.exists():
        try:
            await run_in_threadpool(platte_stl, jd / _info(jd)["datei"], ziel)
        except Exception as e:  # kaputte oder unbekannte 3MF: Ansicht faellt auf das hochgeladene Modell zurueck
            return JSONResponse({"fehler": f"Lage nicht lesbar ({type(e).__name__})"}, status_code=422)
    return FileResponse(ziel, media_type="application/octet-stream")


async def verlauf(request: Request):
    """Auftraege aus der App und gezaehlte Drucke in einer Liste (1.11.0). Ein Auftrag traegt seine Buchungen,
    Drucke ohne Auftrag in der App (fremd oder Auftrag entfernt) stehen als eigener Eintrag."""
    liste = []
    buchungen = []
    for did, d in DRUCKER.items():  # alle Drucker; jede Buchung traegt den Druckernamen (1.12.0)
        for b in _spulen_fuer(did).alle_buchungen():
            buchungen.append({**b, "drucker": d.name, "drucker_id": did})
    buchungen.sort(key=lambda b: b.get("zeit") or "", reverse=True)
    je_job = {}
    for b in buchungen:
        if b.get("job"):
            je_job.setdefault(b["job"], []).append(b)
    for jd in sorted((p for p in JOBS.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        if (jd / "info.json").exists():
            i = _info(jd)
            eintrag = {k: i.get(k) for k in ("job", "zeit", "modell", "qualitaet", "material", "groesse", "drehung",
                                               "kopien", "werte", "filamente", "gedruckt", "gedruckt_auf", "verkleinert", "stuetzen", "farben")}
            eintrag["buchungen"] = je_job.pop(i.get("job"), [])
            eintrag["art"] = "auftrag"
            liste.append(eintrag)
    for b in buchungen:
        if not b.get("job") or b["job"] in je_job:
            liste.append({"art": "druck", "zeit": b.get("zeit"), "modell": b.get("datei"), "buchungen": [b],
                          "auftrag_entfernt": bool(b.get("job"))})
    liste.sort(key=lambda e: e.get("zeit") or "", reverse=True)
    return JSONResponse(liste)


async def loeschen(request: Request):
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    shutil.rmtree(jd, ignore_errors=True)
    return JSONResponse({"ok": True})


# --- Vorlagen ---
def _vorlagen() -> dict:
    try:
        return json.loads(VORLAGEN.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


async def vorlagen(request: Request):
    v = _vorlagen()
    if request.method == "GET":
        return JSONResponse(v)
    d = await request.json()
    name = str(d.get("name", "")).strip()[:40]
    if not name:
        return _fehler("Name fehlt.")
    if request.method == "DELETE":
        v.pop(name, None)
    else:
        v[name] = {"qualitaet": d.get("qualitaet"), "material": d.get("material"), "groesse": _zahl(d.get("groesse"), 100, 10, 500),
                   "drehung": _zahl(d.get("drehung"), 0, 0, 359), "kopien": int(_zahl(d.get("kopien"), 1, 1, 20)),
                   "stuetzen": d.get("stuetzen") if d.get("stuetzen") in STUETZEN else "aus"}
    tmp = VORLAGEN.with_suffix(".tmp")
    tmp.write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(VORLAGEN)
    return JSONResponse(v)


# --- Drucker (siehe drucker.py) ---
def _ohne_drucker():
    return _fehler("Kein Drucker angebunden (Einstellungen: Drucker hinzufügen).", 503)


async def status(request: Request):
    did, drucker = _wahl(request)
    if not drucker:
        return JSONResponse({"angebunden": False})
    return JSONResponse({"angebunden": True, "id": did, "name": drucker.name, **drucker.zustand()})


async def alle_drucker(request: Request):
    """Kurzer Zustand aller Drucker fuer die Uebersichtskarten (1.12.0)."""
    aus = []
    for did, d in list(DRUCKER.items()):
        z = d.zustand()
        i = z.get("info") or {}
        p = i.get("project") or {}
        t = z.get("temperatur") or i.get("temp") or {}
        af = z.get("ace_flach") or {}
        aus.append({
            "id": did, "name": d.name, "verbunden": z["verbunden"], "alter_s": z.get("alter_s"),
            "zustand": str(p.get("state") or i.get("state") or "").lower(),
            "fortschritt": p.get("progress"), "rest_min": p.get("remain_time"),
            "datei": p.get("display_filename") or p.get("filename") or "",
            "duese": [t.get("curr_nozzle_temp"), t.get("target_nozzle_temp")],
            "bett": [t.get("curr_hotbed_temp"), t.get("target_hotbed_temp")],
            "geladen": af.get("geladen"),
            "faecher": [{"index": f.get("index"), "einheit": f.get("einheit"), "color": f.get("color"), "type": f.get("type")}
                        for f in af.get("faecher") or []],
            "einheiten": [{"id": e.get("id"), "trocknet": (e.get("drying_status") or {}).get("status") == 1
                           and ((e.get("drying_status") or {}).get("remain_time") or 0) > 0}
                          for e in af.get("einheiten") or []],
        })
    return JSONResponse(aus)


async def bett_frei(request: Request):
    _, drucker = _wahl(request)
    if not drucker:
        return _ohne_drucker()
    drucker.bett_frei = True
    return JSONResponse({"bett_frei": True})


def _hex_rgb(h: str):
    h = (h or "#808080").lstrip("#")[:6].ljust(6, "8")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)] + [255]


async def drucken(request: Request):
    jd = _jobdir(request)
    if not jd:
        return Response(status_code=404)
    d = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    d = d if isinstance(d, dict) else {}
    did, drucker = _wahl(request, str(d.get("drucker") or "") or None)
    if not drucker:
        return _ohne_drucker()
    spulen = _spulen_fuer(did)
    i = _info(jd)
    zuordnung = []
    for f in i.get("filamente", []):
        fach = (d.get("ace") or {}).get(str(f["index"]))
        if fach is None:
            continue
        try:
            fach = int(fach)
        except (TypeError, ValueError):
            return _fehler("ACE-Fach ungültig.")
        if not 0 <= fach < FAECHER_JE_EINHEIT * MAX_EINHEITEN:
            return _fehler("ACE-Fach ungültig.")
        zuordnung.append({"paint_index": f["index"], "ams_index": fach, "paint_color": _hex_rgb(f.get("farbe")),
                          "ams_color": _hex_rgb((d.get("ace_farbe") or {}).get(str(fach), f.get("farbe"))),
                          "material_type": f.get("typ", "")})
    name = Path(i["modell"]).stem + ".gcode"
    # Anteile je ACE-Fach fuer die Spulenzaehlung (Gramm laut Slicer; bei fehlenden Werten gleich verteilt)
    gramm_je_filament = {f["index"]: _zahl(f.get("gramm"), 0.0, 0.0, 1e6) for f in i.get("filamente", [])}
    anteile = {}
    for z in zuordnung:
        anteile[z["ams_index"]] = anteile.get(z["ams_index"], 0.0) + (gramm_je_filament.get(z["paint_index"]) or 1.0)
    spulen.vormerken(anteile, request.path_params["job"])
    try:
        k = d.get("kalibrierung") or {}
        await run_in_threadpool(drucker.drucken, str(jd / "plate_1.gcode"), name, zuordnung,
                                bool(k.get("nivellieren")), bool(k.get("vibration")), bool(k.get("fluss")))
    except DruckerFehler as e:
        spulen.vormerken({})
        return _fehler(str(e), 409)
    except Exception as e:
        spulen.vormerken({})
        return _fehler(f"Druckstart fehlgeschlagen ({type(e).__name__}).", 502)
    auf = i.setdefault("gedruckt_auf", [""] * len(i.get("gedruckt", [])))
    i.setdefault("gedruckt", []).append(time.strftime("%Y-%m-%d %H:%M"))
    auf.append(drucker.name)
    (jd / "info.json").write_text(json.dumps(i, ensure_ascii=False), encoding="utf-8")
    trocknung = None
    if zuordnung:  # nur mit ACE; ein Fehler hier haelt den laufenden Druck nicht auf
        minuten = _trocken_minuten((i.get("werte") or {}).get("druckzeit", ""))
        try:
            einheiten = {z["ams_index"] // FAECHER_JE_EINHEIT for z in zuordnung}
            ergebnis = await run_in_threadpool(drucker.trocknen, TROCKNEN_TEMP, minuten, einheiten)
            trocknung = {"ok": True, "status": ergebnis, "temp": TROCKNEN_TEMP, "minuten": minuten}
        except Exception as e:
            trocknung = {"ok": False, "fehler": str(e) if isinstance(e, DruckerFehler) else type(e).__name__}
    return JSONResponse({"ok": True, "trocknung": trocknung})


async def befehl(request: Request):
    _, drucker = _wahl(request)
    if not drucker:
        return _ohne_drucker()
    try:
        await run_in_threadpool(drucker.befehl, request.path_params["aktion"])
    except DruckerFehler as e:
        return _fehler(str(e), 409)
    return JSONResponse({"ok": True})


async def kamera(request: Request):
    """FLV-Strom des Druckers durchreichen (Browser: mpegts.js)."""
    _, drucker = _wahl(request)
    if not drucker:
        return _ohne_drucker()
    try:
        await run_in_threadpool(drucker.kamera_start)
        quelle = await run_in_threadpool(urllib.request.urlopen, drucker.kamera_url(), None, 10)
    except Exception as e:
        return _fehler(f"Kamera nicht erreichbar ({type(e).__name__}).", 502)

    def bloecke():
        try:
            while chunk := quelle.read(32768):
                yield chunk
        finally:
            quelle.close()
    return StreamingResponse(iterate_in_threadpool(bloecke()), media_type="video/x-flv", headers={"Cache-Control": "no-store"})


async def startseite(request: Request):
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


def _spulen_wahl(request: Request):
    did, _ = _wahl(request)
    return _spulen_fuer(did) if did else None


async def spulen_liste(request: Request):
    spulen = _spulen_wahl(request)
    if not spulen:
        return JSONResponse({"angebunden": False, "faecher": [], "buchungen": [], "offen_anzahl": 0,
                             "letzte_buchung": None, "laufender_auftrag": None})
    return JSONResponse({"angebunden": True, **spulen.liste()})


async def spulen_buchung(request: Request):
    """Offene Buchung (Fach unklar) einem Fach zuordnen oder ignorieren (1.9.0)."""
    spulen = _spulen_wahl(request)
    if not spulen:
        return _ohne_drucker()
    d = await request.json()
    fach = d.get("fach")
    if fach is not None:
        fach = int(_zahl(fach, -1, -1, FAECHER_JE_EINHEIT * MAX_EINHEITEN - 1))
        if fach < 0:
            return _fehler("Fach angeben.")
    try:
        spulen.zuordnen(str(d.get("id") or ""), fach)
    except KeyError as e:
        return _fehler(str(e.args[0]) + ".", 404)
    return JSONResponse(spulen.liste())


async def spulen_aendern(request: Request):
    spulen = _spulen_wahl(request)
    if not spulen:
        return _ohne_drucker()
    try:
        fach = int(request.path_params["fach"])
        if request.path_params["aktion"] == "gewicht":
            d = await request.json()
            g = _zahl(d.get("gramm"), None, 50.0, 10000.0)
            if g is None:
                return _fehler("Gewicht in Gramm angeben (50 bis 10000).")
            spulen.gewicht_setzen(fach, g)
        elif request.path_params["aktion"] == "neu":
            spulen.neue_spule(fach)
        else:
            return Response(status_code=404)
    except (KeyError, ValueError):
        return _fehler("Fach leer oder unbekannt.", 404)
    return JSONResponse(spulen.liste())


async def einstellungen(request: Request):
    if request.method == "GET":
        return JSONResponse({"werte": _einst(), "standard": STANDARD})
    try:
        e = _einst_pruefen(await request.json())
    except EinstFehler as f:
        return _fehler(str(f), 400, feld=f.feld)
    except ValueError as f:
        return _fehler(str(f) or "Ungültige Anfrage.", 400)
    tmp = EINSTELLUNGEN.with_suffix(".tmp")
    tmp.write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(EINSTELLUNGEN)
    await run_in_threadpool(_einst_anwenden, e)
    return JSONResponse({"werte": e})


async def einstellungen_test(request: Request):
    """Verbindungstest fuer eine Drucker-IP, ohne umzustellen. Gibt nur unkritische Felder zurueck (kein Token)."""
    try:
        roh = await request.json()
        roh = roh if isinstance(roh, dict) else {}
        ip = _ip_pruefen(roh.get("ip", roh.get("drucker_ip", "")))
        if not ip:
            raise EinstFehler("drucker_ip", "bitte eine Adresse eingeben.")
    except EinstFehler as f:
        return _fehler(str(f), 400, feld=f.feld)
    except ValueError:
        return _fehler("Ungültige Anfrage.", 400)
    try:
        info = await run_in_threadpool(Drucker(ip).geraete_info, 5)
        if not isinstance(info, dict):
            raise ValueError("keine JSON-Antwort")
    except Exception as f:  # nur der Typ, keine Rohmeldung
        return _fehler(f"Keine Antwort vom Drucker ({type(f).__name__}).", 502)
    modell = str(info.get("modelId", ""))
    return JSONResponse({"modell": str(info.get("modelName") or ""), "model_id": modell, "unterstuetzt": modell in ERLAUBTE_MODELLE,
                         "lan_modus": str(info.get("ctrlType", "")).lower() != "cloud"})


async def gesund(request: Request):
    return JSONResponse({"ok": Path(SLICER).exists(), "drucker": bool(DRUCKER)})


app = Starlette(
    routes=[
        Route("/", startseite),
        Route("/gesund", gesund),
        Route("/api/optionen", optionen),
        Route("/api/einstellungen", einstellungen, methods=["GET", "POST"]),
        Route("/api/einstellungen/test", einstellungen_test, methods=["POST"]),
        Route("/api/slicen", slicen, methods=["POST"]),
        Route("/api/verlauf", verlauf),
        Route("/api/vorlagen", vorlagen, methods=["GET", "POST", "DELETE"]),
        Route("/api/jobs/{job}/datei", herunterladen),
        Route("/api/jobs/{job}/modell", modell),
        Route("/api/jobs/{job}/gedruckt", gedruckt),
        Route("/api/jobs/{job}", loeschen, methods=["DELETE"]),
        Route("/api/jobs/{job}/drucken", drucken, methods=["POST"]),
        Route("/api/drucker/status", status),
        Route("/api/drucker/alle", alle_drucker),
        Route("/api/drucker/bett-frei", bett_frei, methods=["POST"]),
        Route("/api/drucker/befehl/{aktion}", befehl, methods=["POST"]),
        Route("/api/drucker/kamera", kamera),
        Route("/api/spulen", spulen_liste),
        Route("/api/spulen/buchung", spulen_buchung, methods=["POST"]),
        Route("/api/spulen/{fach:int}/{aktion}", spulen_aendern, methods=["POST"]),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
    ],
    # Ohne AUTH_USER keine Anmeldung; den Zugang dann im Netz begrenzen (z. B. Reverse Proxy mit Zugriffsliste).
    middleware=[Middleware(NurEigeneSeite), Middleware(KeinCache)] + ([Middleware(BasicAuth)] if AUTH_USER else []),
)
