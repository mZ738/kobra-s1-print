"""Filament stock per ACE slot: consumption and remainder, estimated.

Method as in the HA integration Nino6689/hass-anycubic (filament.py and
coordinator.py, revision 784109d, read 2026-12-01) -- OWN IMPLEMENTATION, no
copied code (the integration is GPL-3.0):

* Counted is `supplies_usage` from the printer's info report: the length in mm it
  actually fed (including purging; a cancelled print only partly).
  A job is booked once, when it shows up as finished in `last_project`.
* mm -> g via the density of the material, filament 1.75 mm.
* Split across slots: for prints from this app by the grams per filament from the
  slicer and the chosen slot mapping; otherwise to the slot that fed the most during
  the print (`loaded_slot` while `supplies_usage` rises). Without any hint nothing is
  booked -- better nothing than the wrong slot.
* A spool is material|colour|SKU. Consumption belongs to the spool, not the slot:
  a partly used spool that is loaded again keeps its count.

* Prints that do not come from this app (slicer on a PC, Anycubic app) report `task_id = -1`
  (live 2026-12-02, `project_type = 2`). They are recognised by file name; every finished
  job is booked once, key file|print time|length (1.9.0). If the slot is unclear
  (app not connected during the print, spool outside the ACE), the booking stays
  "open" until it is assigned to a slot or ignored in the UI.

Limit: the printer only reports the last job; anything that ran while the app was not
running is lost.
The printer's percentage (`consumables_percent`) is not used; according to the
integration it carries no information.
"""
import json
import math
import threading
import time
from pathlib import Path

DENSITY = {"PLA": 1.24, "PLA+": 1.24, "PLA-SE": 1.24, "PLA SILK": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07,
           "PC": 1.20, "PA": 1.14, "PA-CF": 1.30, "PAHT-CF": 1.30, "HIPS": 1.04, "TPU": 1.21}
DEFAULT_DENSITY = 1.24
DIAMETER_MM = 1.75
DEFAULT_WEIGHT = 1000.0
PENDING_MAX_S = 900   # a start from the app must show up as running job within 15 min
BOOKED_MAX = 50


def grams(mm: float, material: str = "") -> float:
    if not mm or mm <= 0:
        return 0.0
    r_cm = DIAMETER_MM / 20
    return math.pi * r_cm * r_cm * (mm / 10) * DENSITY.get((material or "").strip().upper(), DEFAULT_DENSITY)


def _hex(color) -> str:
    if isinstance(color, (list, tuple)) and len(color) >= 3:
        return "#" + "".join(f"{int(c) & 255:02x}" for c in color[:3])
    return str(color or "")


def spool_key(slot: dict):
    material = str(slot.get("type") or slot.get("material_type") or "")
    color = _hex(slot.get("color"))
    sku = str(slot.get("sku") or "")
    if not (material or sku):
        return None
    return f"{material}|{color}|{sku}"


def _task(value):
    try:
        t = int(value)
    except (TypeError, ValueError):
        return None
    return str(t) if t > 0 else None


def job_key(p):
    """Key of a printer job: task_id if the printer reports one, otherwise the file name."""
    if not isinstance(p, dict):
        return None
    t = _task(p.get("task_id") or p.get("taskid"))
    if t:
        return "t:" + t
    fn = str(p.get("filename") or "").strip()
    return "f:" + fn if fn else None


# print_min, state, materials and price_per_kg since 2.3.0 (statistics and costs); older bookings lack them
BOOKING_FIELDS = ("id", "time", "file", "grams", "grams_per_slot", "source", "open", "ignored", "job",
                  "print_min", "state", "materials", "price_per_kg")


class SpoolError(KeyError):
    """Unknown booking or slot; args[0] is a stable error code."""


class Spools:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        try:
            self.d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.d = {}
        if not isinstance(self.d, dict):
            self.d = {}
        for k, v in (("spools", {}), ("slots", {}), ("booked", []), ("run", None), ("pending", None), ("last", None), ("bookings", [])):
            self.d.setdefault(k, v)
        self.slots = []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    # --- from the printer reports ---
    def update(self, slots, loaded, project, last_project):
        with self._lock:
            changed = False
            if slots:
                self.slots = [dict(s) for s in slots]
                for i, s in enumerate(slots):
                    slot = str(s.get("index", i))
                    k = spool_key(s)
                    if k and k not in self.d["spools"]:
                        self.d["spools"][k] = {"used_g": 0.0, "weight_g": DEFAULT_WEIGHT, "since": time.strftime("%Y-%m-%d")}
                        changed = True
                    if self.d["slots"].get(slot) != k:
                        self.d["slots"][slot] = k
                        changed = True
            running = self._track_run(loaded, project)
            changed |= self._book(last_project, project)
            # The pure running state (feed during a print) goes to disk at most every 30 s;
            # with a short polling interval that would otherwise be up to 1,800 writes per hour
            now = time.time()
            if changed or (running and now - getattr(self, "_run_saved", 0.0) >= 30):
                self._save()
                self._run_saved = now

    def _track_run(self, loaded, project):
        if not isinstance(project, dict):
            return False
        task = job_key(project)
        if not task:
            return False
        try:
            mm = float(project.get("supplies_usage") or 0)
        except (TypeError, ValueError):
            mm = 0.0
        slot = loaded if isinstance(loaded, int) and loaded >= 0 else None
        run = self.d.get("run")
        if not run or run.get("task") != task:
            run = {"task": task, "fed_mm": {}, "prev": [slot, mm], "shares": None, "since": time.time()}
            p = self.d.get("pending")
            if p and time.time() - p.get("time", 0) < PENDING_MAX_S:
                run["shares"] = p["shares"]
                run["job"] = p.get("job")
            self.d["pending"] = None
            self.d["run"] = run
            return True
        s_prev, mm_prev = run.get("prev") or [None, None]
        run["prev"] = [slot, mm]
        if s_prev is not None and mm_prev is not None and mm > mm_prev:
            k = str(s_prev)
            run["fed_mm"][k] = round(run["fed_mm"].get(k, 0.0) + mm - mm_prev, 1)
            return True
        return False

    def _to_spool(self, slot, mm: float) -> float:
        k = self.d["slots"].get(str(slot))
        if not k or mm <= 0:
            return 0.0
        g = grams(mm, k.split("|")[0])
        sp = self.d["spools"].setdefault(k, {"used_g": 0.0, "weight_g": DEFAULT_WEIGHT})
        sp["used_g"] = round(sp["used_g"] + g, 2)
        return round(g, 1)

    def _slot_facts(self, per_slot: dict) -> dict:
        """Material and price per kg of the spools a booking went to, frozen at booking time (2.3.0)."""
        materials, prices = {}, {}
        for slot in per_slot:
            k = self.d["slots"].get(str(slot))
            if not k:
                continue
            materials[str(slot)] = k.split("|")[0]
            p = (self.d["spools"].get(k) or {}).get("price_per_kg")
            if p:
                prices[str(slot)] = p
        return {"materials": materials, "price_per_kg": prices}

    def _book(self, last, project=None):
        """Book the last finished job exactly once (prints from other sources too, 1.9.0)."""
        task = job_key(last)
        if not task:
            return False
        running = job_key(project)
        if running and running == task:
            return False  # same name is running right now: book only after the end
        try:
            mm = float(last.get("supplies_usage") or 0)
        except (TypeError, ValueError):
            mm = 0.0
        booking_id = f"{task}|{last.get('print_time')}|{int(mm)}"
        if booking_id in self.d["booked"] or task in self.d["booked"]:
            return False
        run = self.d.get("run")
        run = run if run and run.get("task") == task and running != task else None
        shares = (run or {}).get("shares")
        if run and not shares:
            # split by the measured feed per slot; otherwise the slot that was loaded last
            shares = {s: v for s, v in (run.get("fed_mm") or {}).items() if v > 0}
            if not shares and (run.get("prev") or [None])[0] is not None:
                shares = {str(run["prev"][0]): 1.0}
        shares = {s: float(v) for s, v in (shares or {}).items() if self.d["slots"].get(str(s))}
        total = sum(shares.values())
        per_slot = {}
        if mm > 0 and total > 0:
            for slot, share in shares.items():
                per_slot[str(slot)] = self._to_spool(slot, mm * share / total)
        self.d["booked"] = (self.d["booked"] + [booking_id])[-BOOKED_MAX:]
        if mm <= 0:
            if run:
                self.d["run"] = None
            return True
        try:
            # print_time of last_project: minutes (ASSUMPTION from live values 2026-12-25: 212 for a 61 g print,
            # 7 for 1.9 g; seconds would be far too short). The protocol notes of anycubic_ha_local say "s".
            print_min = int(last.get("print_time") or 0)
        except (TypeError, ValueError):
            print_min = 0
        self.d["last"] = {"id": booking_id, "task": task, "job": (run or {}).get("job"), "file": last.get("filename"), "mm": mm,
                          "grams": round(grams(mm, ""), 1), "grams_per_slot": per_slot, "time": time.strftime("%Y-%m-%d %H:%M"),
                          "source": "app" if (run or {}).get("job") else "external", "open": not per_slot,
                          "print_min": print_min, "state": str(last.get("state") or ""), **self._slot_facts(per_slot)}
        self.d["bookings"] = (self.d["bookings"] + [self.d["last"]])[-200:]
        if run:
            self.d["run"] = None
        return True

    def assign(self, booking_id: str, slot):
        """Assign an open booking to a slot (slot = number) or ignore it (slot = None)."""
        with self._lock:
            b = next((x for x in self.d["bookings"] if x.get("id") == booking_id and x.get("open")), None)
            if not b:
                raise SpoolError("booking_unknown")
            if slot is None:
                b["ignored"] = True
            else:
                if not self.d["slots"].get(str(slot)):
                    raise SpoolError("slot_empty")
                b["grams_per_slot"] = {str(slot): self._to_spool(slot, float(b.get("mm") or 0))}
                b.update(self._slot_facts(b["grams_per_slot"]))
            b["open"] = False
            if (self.d.get("last") or {}).get("id") == booking_id:
                self.d["last"] = b
            self._save()

    def reserve(self, shares: dict, job: str | None = None):
        """Print from the app: shares per slot (slot -> grams from the slicer) and job for the next printer job."""
        with self._lock:
            self.d["pending"] = {"shares": {str(k): float(v) for k, v in shares.items() if float(v) > 0},
                                 "job": job, "time": time.time()}
            self._save()

    def all_bookings(self) -> list:
        """All stored bookings (up to 200), newest first, non-critical fields only (history, 1.11.0)."""
        with self._lock:
            return [{f: b.get(f) for f in BOOKING_FIELDS} for b in reversed(self.d.get("bookings") or [])]

    # --- for the UI ---
    def listing(self):
        with self._lock:
            out = []
            for i, s in enumerate(self.slots):
                slot = str(s.get("index", i))
                k = self.d["slots"].get(slot)
                sp = self.d["spools"].get(k) if k else None
                entry = {"slot": int(slot), "unit": s.get("unit", 0),
                         "material": s.get("type") or s.get("material_type") or "", "color": _hex(s.get("color")),
                         "sku": s.get("sku") or "", "occupied": bool(k)}
                if sp:
                    rest = max(0.0, sp["weight_g"] - sp["used_g"])
                    entry.update({"weight_g": sp["weight_g"], "used_g": round(sp["used_g"], 1), "remaining_g": round(rest, 1),
                                  "price_per_kg": sp.get("price_per_kg"),
                                  "remaining_pct": round(100 * rest / sp["weight_g"]) if sp["weight_g"] else None, "since": sp.get("since")})
                out.append(entry)
            run = self.d.get("run")
            bookings = [{f: b.get(f) for f in BOOKING_FIELDS} for b in reversed(self.d.get("bookings") or [])][:15]
            open_count = sum(1 for b in self.d.get("bookings") or [] if b.get("open"))
            return {"slots": out, "last_booking": self.d.get("last"), "bookings": bookings, "open_count": open_count,
                    "current_job": {"task": run["task"], "fed_mm": run["fed_mm"]} if run else None}

    def _spool(self, slot: int):
        k = self.d["slots"].get(str(slot))
        if not k or k not in self.d["spools"]:
            raise SpoolError("slot_empty")
        return self.d["spools"][k]

    def set_weight(self, slot: int, g: float):
        with self._lock:
            self._spool(slot)["weight_g"] = float(g)
            self._save()

    def set_price(self, slot: int, price):
        """Price per kg of the spool in this slot (2.3.0); None = the default price from the settings applies."""
        with self._lock:
            sp = self._spool(slot)
            if price:
                sp["price_per_kg"] = round(float(price), 2)
            else:
                sp.pop("price_per_kg", None)
            self._save()

    def new_spool(self, slot: int):
        with self._lock:
            sp = self._spool(slot)
            sp["used_g"] = 0.0
            sp["since"] = time.strftime("%Y-%m-%d")
            self._save()
