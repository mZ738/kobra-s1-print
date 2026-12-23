"""One-time migration of the data directory from 1.x to 2.0.

1.x stored its data with German file names and keys. 2.0 uses English names. On every start
migrate_data_dir() looks for 1.x files; each one found is converted, written under its new
name and then renamed to "<old name>.v1.bak" (never deleted). Files that are already
migrated are left alone, so running it again changes nothing.

1.x                                2.0
einstellungen.json                 settings.json
spulen.json (first printer, d1)    spools-d1.json
spulen-<id>.json                   spools-<id>.json
vorlagen.json                      presets.json
jobs/<job>/info.json               jobs/<job>/job.json
jobs/<job>/gedruckt.stl            jobs/<job>/printed.stl (cached view, only renamed)

Values are not validated here: the app checks them when it reads the new files and falls
back per value (with a log warning) as before. This module only maps names, and drops
entries whose shape is unusable (also with a warning).
"""
import json
import logging
import os
from pathlib import Path

log = logging.getLogger("kobra-s1-print.migrate")

BACKUP_SUFFIX = ".v1.bak"

SETTINGS_KEYS = {"drucker": "printers", "takt_druck_s": "poll_printing_s", "takt_leer_s": "poll_idle_s",
                 "keep_jobs": "keep_jobs", "standard_qualitaet": "default_quality", "standard_material": "default_material",
                 "qualitaeten_sichtbar": "visible_qualities", "materialien_sichtbar": "visible_materials"}
SUPPORTS = {"aus": "off", "baum": "tree", "normal": "normal"}
SOURCES = {"app": "app", "fremd": "external"}
BOOKING_KEYS = {"id": "id", "task": "task", "job": "job", "datei": "file", "mm": "mm", "gramm": "grams",
                "gramm_je_fach": "grams_per_slot", "zeit": "time", "quelle": "source", "offen": "open", "ignoriert": "ignored"}
SPOOL_KEYS = {"verbraucht_g": "used_g", "gewicht_g": "weight_g", "seit": "since"}
RUN_KEYS = {"task": "task", "foerder_mm": "fed_mm", "vorher": "prev", "anteile": "shares", "seit": "since", "job": "job"}
PENDING_KEYS = {"anteile": "shares", "job": "job", "zeit": "time"}
JOB_KEYS = {"job": "job", "zeit": "time", "modell": "model", "qualitaet": "quality", "material": "material",
            "groesse": "scale", "drehung": "rotation", "kopien": "copies", "dauer_s": "duration_s", "werte": "values",
            "filamente": "filaments", "datei": "file", "gedruckt": "printed", "gedruckt_auf": "printed_on",
            "verkleinert": "scaled_down", "stuetzen": "supports", "bereinigt": "cleaned", "farben": "colors"}
VALUES_KEYS = {"druckzeit": "print_time", "filament_g": "filament_g", "schichten": "layers", "farbwechsel": "color_changes"}
FILAMENT_KEYS = {"index": "index", "typ": "type", "farbe": "color", "gramm": "grams"}
SCALED_KEYS = {"von": "from", "auf": "to", "masse_mm": "size_mm", "bauraum_mm": "build_volume_mm"}
COLOR_KEYS = {"fach": "slot", "farbe": "color", "material": "material"}
PRESET_KEYS = {"qualitaet": "quality", "material": "material", "groesse": "scale", "drehung": "rotation",
               "kopien": "copies", "stuetzen": "supports"}


def _rename(d, mapping: dict) -> dict:
    """Copy the keys of d that appear in mapping under their new name; other keys are dropped."""
    if not isinstance(d, dict):
        return d
    return {new: d[old] for old, new in mapping.items() if old in d}


def _list(v, fn, what: str) -> list:
    if not isinstance(v, list):
        if v is not None:
            log.warning("migration: %s is not a list, dropped", what)
        return []
    out = []
    for x in v:
        if isinstance(x, dict):
            out.append(fn(x))
        else:
            log.warning("migration: invalid entry in %s dropped", what)
    return out


# --- conversion of single documents (pure functions, used by the tests too) ---
def convert_settings(old: dict) -> dict:
    new = _rename(old, SETTINGS_KEYS)
    if "drucker" not in old and "drucker_ip" in old:  # 1.11.x and older: a single printer
        ip = old["drucker_ip"]
        new["printers"] = [{"id": "d1", "name": "Kobra S1", "ip": ip.strip()}] if isinstance(ip, str) and ip.strip() else []
    if isinstance(new.get("printers"), list):
        new["printers"] = [_rename(p, {"id": "id", "name": "name", "ip": "ip"}) if isinstance(p, dict) else p
                           for p in new["printers"]]
    return new


def convert_booking(b: dict) -> dict:
    new = _rename(b, BOOKING_KEYS)
    if "source" in new:
        new["source"] = SOURCES.get(new["source"], new["source"])
    return new


def convert_spools(old: dict) -> dict:
    spools = old.get("spulen")
    new = {
        "spools": {k: _rename(v, SPOOL_KEYS) for k, v in spools.items() if isinstance(v, dict)} if isinstance(spools, dict) else {},
        "slots": old.get("faecher") if isinstance(old.get("faecher"), dict) else {},
        "booked": old.get("gebucht") if isinstance(old.get("gebucht"), list) else [],
        "run": _rename(old["lauf"], RUN_KEYS) if isinstance(old.get("lauf"), dict) else None,
        "pending": _rename(old["vormerkung"], PENDING_KEYS) if isinstance(old.get("vormerkung"), dict) else None,
        "last": convert_booking(old["letzte"]) if isinstance(old.get("letzte"), dict) else None,
        "bookings": _list(old.get("buchungen"), convert_booking, "bookings"),
    }
    for sp in new["spools"].values():
        sp.setdefault("used_g", 0.0)
        sp.setdefault("weight_g", 1000.0)
    return new


def convert_job(old: dict) -> dict:
    new = _rename(old, JOB_KEYS)
    if isinstance(new.get("values"), dict):
        new["values"] = _rename(new["values"], VALUES_KEYS)
    if "filaments" in new:
        new["filaments"] = _list(new["filaments"], lambda f: _rename(f, FILAMENT_KEYS), "filaments")
    if isinstance(new.get("scaled_down"), dict):
        new["scaled_down"] = _rename(new["scaled_down"], SCALED_KEYS)
    if new.get("supports") is not None:
        new["supports"] = SUPPORTS.get(new["supports"], "off")
    if isinstance(new.get("colors"), list):
        new["colors"] = _list(new["colors"], lambda c: _rename(c, COLOR_KEYS), "colors")
    return new


def convert_presets(old: dict) -> dict:
    new = {}
    for name, p in old.items():
        if not isinstance(p, dict):
            log.warning("migration: preset %r dropped (not an object)", name)
            continue
        q = _rename(p, PRESET_KEYS)
        q["supports"] = SUPPORTS.get(q.get("supports"), "off")
        new[name] = q
    return new


# --- files ---
def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log.warning("migration: %s not readable (%s)", path.name, type(e).__name__)
        return None


def _write(path: Path, data) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _backup(path: Path) -> Path:
    """Rename to <name>.v1.bak; never overwrite an existing backup."""
    target = path.with_name(path.name + BACKUP_SUFFIX)
    n = 1
    while target.exists():
        target = path.with_name(f"{path.name}{BACKUP_SUFFIX}.{n}")
        n += 1
    path.rename(target)
    return target


def _migrate_file(old: Path, new: Path, convert, kind: type = dict) -> str | None:
    if not old.is_file():
        return None
    if new.exists():
        # already migrated (e.g. a crash between writing and renaming): keep the new file, park the old one
        log.warning("migration: %s and %s both exist; keeping %s, old file moved to backup", old.name, new.name, new.name)
        _backup(old)
        return f"{old.name}: backup only"
    data = _read(old)
    if not isinstance(data, kind):
        if data is not None:
            log.warning("migration: %s has an unexpected format, not converted", old.name)
        _backup(old)
        return f"{old.name}: unreadable, backup only"
    _write(new, convert(data))
    _backup(old)
    log.warning("migration: %s -> %s (old file kept as %s%s)", old.name, new.name, old.name, BACKUP_SUFFIX)
    return f"{old.name} -> {new.name}"


def _migrate_job(jd: Path) -> str | None:
    old, new = jd / "info.json", jd / "job.json"
    if not old.is_file():
        return None
    # keep the folder's modification time: old jobs are cleaned up by it
    try:
        st = jd.stat()
    except OSError:
        st = None
    try:
        result = _migrate_file(old, new, convert_job)
        stl = jd / "gedruckt.stl"
        if stl.is_file() and not (jd / "printed.stl").exists():
            stl.rename(jd / "printed.stl")
    finally:
        if st is not None:
            try:
                os.utime(jd, ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                pass
    return result


def migrate_data_dir(data_dir: Path) -> list[str]:
    """Convert all 1.x files in data_dir. Returns a list of what was done (empty if nothing)."""
    data_dir = Path(data_dir)
    done = []
    try:
        done.append(_migrate_file(data_dir / "einstellungen.json", data_dir / "settings.json", convert_settings))
        done.append(_migrate_file(data_dir / "vorlagen.json", data_dir / "presets.json", convert_presets))
        for p in sorted(data_dir.glob("spulen*.json")):
            name = p.name[len("spulen"):-len(".json")]
            if name == "":
                pid = "d1"
            elif name.startswith("-") and name[1:]:
                pid = name[1:]
            else:
                continue
            done.append(_migrate_file(p, data_dir / f"spools-{pid}.json", convert_spools))
        jobs = data_dir / "jobs"
        if jobs.is_dir():
            for jd in sorted(p for p in jobs.iterdir() if p.is_dir()):
                try:
                    done.append(_migrate_job(jd))
                except OSError as e:
                    log.warning("migration: job %s not migrated (%s)", jd.name, type(e).__name__)
    except OSError as e:
        log.warning("migration stopped (%s); the app starts with what was converted", type(e).__name__)
    return [d for d in done if d]
