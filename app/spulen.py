"""Filamentbestand je ACE-Fach: Verbrauch und Rest, geschaetzt.

Verfahren wie in der HA-Integration Nino6689/hass-anycubic (filament.py und
coordinator.py, Stand 784109d, gelesen 2026-12-01) -- EIGENE UMSETZUNG, kein
uebernommener Code (die Integration steht unter GPL-3.0):

* Gezaehlt wird `supplies_usage` aus dem info-Bericht des Druckers: die Laenge in mm,
  die er tatsaechlich gefoerdert hat (inkl. Spuelen; ein abgebrochener Druck nur anteilig).
  Gebucht wird einmal, wenn der Auftrag in `last_project` als beendet erscheint.
* mm -> g ueber die Dichte des Materials, Filament 1,75 mm.
* Aufteilung auf Faecher: bei Drucken aus dieser App nach den Gramm je Filament aus dem
  Slicer und der gewaehlten Fachzuordnung; sonst auf das Fach, das waehrend des Drucks am
  meisten gefoerdert hat (`loaded_slot` bei steigendem `supplies_usage`). Ohne Hinweis
  wird nichts gebucht -- lieber nichts als das falsche Fach.
* Eine Spule ist Material|Farbe|SKU. Der Verbrauch haengt an der Spule, nicht am Fach:
  eine angebrochene Spule, die wieder eingelegt wird, behaelt ihren Stand.

* Drucke, die nicht aus dieser App kommen (Slicer am PC, Anycubic-App), melden `task_id = -1`
  (live 2026-12-02, `project_type = 2`). Sie werden ueber den Dateinamen erkannt; gebucht wird
  jeder beendete Auftrag einmal, Kennung Datei|Druckzeit|Laenge (1.9.0). Ist das Fach unklar
  (App waehrend des Drucks nicht verbunden, Spule ausserhalb des ACE), bleibt die Buchung
  "offen", bis sie in der Oberflaeche einem Fach zugeordnet oder ignoriert wird.

Grenze: Der Drucker meldet nur den letzten Auftrag; was davor lief, waehrend die App nicht
lief, ist verloren.
Der Prozentwert des Druckers (`consumables_percent`) wird nicht verwendet; er ist
laut Integration ohne Aussage.
"""
import json
import math
import threading
import time
from pathlib import Path

DICHTE = {"PLA": 1.24, "PLA+": 1.24, "PLA-SE": 1.24, "PLA SILK": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07,
          "PC": 1.20, "PA": 1.14, "PA-CF": 1.30, "PAHT-CF": 1.30, "HIPS": 1.04, "TPU": 1.21}
DICHTE_STANDARD = 1.24
DURCHMESSER_MM = 1.75
GEWICHT_STANDARD = 1000.0
VORMERKUNG_MAX_S = 900   # ein App-Start muss binnen 15 min als laufender Auftrag auftauchen
GEBUCHT_MAX = 50


def gramm(mm: float, material: str = "") -> float:
    if not mm or mm <= 0:
        return 0.0
    r_cm = DURCHMESSER_MM / 20
    return math.pi * r_cm * r_cm * (mm / 10) * DICHTE.get((material or "").strip().upper(), DICHTE_STANDARD)


def _hex(farbe) -> str:
    if isinstance(farbe, (list, tuple)) and len(farbe) >= 3:
        return "#" + "".join(f"{int(c) & 255:02x}" for c in farbe[:3])
    return str(farbe or "")


def kennung(slot: dict):
    material = str(slot.get("type") or slot.get("material_type") or "")
    farbe = _hex(slot.get("color"))
    sku = str(slot.get("sku") or "")
    if not (material or sku):
        return None
    return f"{material}|{farbe}|{sku}"


def _task(wert):
    try:
        t = int(wert)
    except (TypeError, ValueError):
        return None
    return str(t) if t > 0 else None


def auftrag(p):
    """Kennung eines Auftrags: task_id, wenn der Drucker eine meldet, sonst der Dateiname."""
    if not isinstance(p, dict):
        return None
    t = _task(p.get("task_id") or p.get("taskid"))
    if t:
        return "t:" + t
    fn = str(p.get("filename") or "").strip()
    return "f:" + fn if fn else None


BUCHUNG_FELDER = ("id", "zeit", "datei", "gramm", "gramm_je_fach", "quelle", "offen", "ignoriert", "job")


class Spulen:
    def __init__(self, pfad: Path):
        self.pfad = Path(pfad)
        self._lock = threading.Lock()
        try:
            self.d = json.loads(self.pfad.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.d = {}
        for k, v in (("spulen", {}), ("faecher", {}), ("gebucht", []), ("lauf", None), ("vormerkung", None), ("letzte", None), ("buchungen", [])):
            self.d.setdefault(k, v)
        self.slots = []

    def _speichern(self):
        tmp = self.pfad.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.pfad)

    # --- aus den Druckerberichten ---
    def aktualisieren(self, slots, geladen, projekt, letztes):
        with self._lock:
            geaendert = False
            if slots:
                self.slots = [dict(s) for s in slots]
                for i, s in enumerate(slots):
                    fach = str(s.get("index", i))
                    k = kennung(s)
                    if k and k not in self.d["spulen"]:
                        self.d["spulen"][k] = {"verbraucht_g": 0.0, "gewicht_g": GEWICHT_STANDARD, "seit": time.strftime("%Y-%m-%d")}
                        geaendert = True
                    if self.d["faecher"].get(fach) != k:
                        self.d["faecher"][fach] = k
                        geaendert = True
            lauf = self._lauf_verfolgen(geladen, projekt)
            geaendert |= self._buchen(letztes, projekt)
            # Reiner Laufstand (Foerderung waehrend eines Drucks) hoechstens alle 30 s auf die Platte,
            # bei kurzem Abfragetakt sonst bis zu 1.800 Schreibvorgaenge je Stunde
            jetzt = time.time()
            if geaendert or (lauf and jetzt - getattr(self, "_lauf_gespeichert", 0.0) >= 30):
                self._speichern()
                self._lauf_gespeichert = jetzt

    def _lauf_verfolgen(self, geladen, projekt):
        if not isinstance(projekt, dict):
            return False
        task = auftrag(projekt)
        if not task:
            return False
        try:
            mm = float(projekt.get("supplies_usage") or 0)
        except (TypeError, ValueError):
            mm = 0.0
        fach = geladen if isinstance(geladen, int) and geladen >= 0 else None
        lauf = self.d.get("lauf")
        if not lauf or lauf.get("task") != task:
            lauf = {"task": task, "foerder_mm": {}, "vorher": [fach, mm], "anteile": None, "seit": time.time()}
            v = self.d.get("vormerkung")
            if v and time.time() - v.get("zeit", 0) < VORMERKUNG_MAX_S:
                lauf["anteile"] = v["anteile"]
                lauf["job"] = v.get("job")
            self.d["vormerkung"] = None
            self.d["lauf"] = lauf
            return True
        f_vor, mm_vor = lauf.get("vorher") or [None, None]
        lauf["vorher"] = [fach, mm]
        if f_vor is not None and mm_vor is not None and mm > mm_vor:
            k = str(f_vor)
            lauf["foerder_mm"][k] = round(lauf["foerder_mm"].get(k, 0.0) + mm - mm_vor, 1)
            return True
        return False

    def _auf_spule(self, fach, mm: float) -> float:
        k = self.d["faecher"].get(str(fach))
        if not k or mm <= 0:
            return 0.0
        g = gramm(mm, k.split("|")[0])
        sp = self.d["spulen"].setdefault(k, {"verbraucht_g": 0.0, "gewicht_g": GEWICHT_STANDARD})
        sp["verbraucht_g"] = round(sp["verbraucht_g"] + g, 2)
        return round(g, 1)

    def _buchen(self, letztes, projekt=None):
        """Bucht den zuletzt beendeten Auftrag genau einmal (auch fremde Drucke, 1.9.0)."""
        task = auftrag(letztes)
        if not task:
            return False
        laufend = auftrag(projekt)
        if laufend and laufend == task:
            return False  # gleicher Name laeuft gerade: erst nach dem Ende buchen
        try:
            mm = float(letztes.get("supplies_usage") or 0)
        except (TypeError, ValueError):
            mm = 0.0
        kennung_b = f"{task}|{letztes.get('print_time')}|{int(mm)}"
        if kennung_b in self.d["gebucht"] or task in self.d["gebucht"]:
            return False
        lauf = self.d.get("lauf")
        lauf = lauf if lauf and lauf.get("task") == task and laufend != task else None
        anteile = (lauf or {}).get("anteile")
        if lauf and not anteile:
            # nach gemessener Foerderung je Fach aufteilen; sonst das Fach, das zuletzt geladen war
            anteile = {f: v for f, v in (lauf.get("foerder_mm") or {}).items() if v > 0}
            if not anteile and (lauf.get("vorher") or [None])[0] is not None:
                anteile = {str(lauf["vorher"][0]): 1.0}
        anteile = {f: float(v) for f, v in (anteile or {}).items() if self.d["faecher"].get(str(f))}
        summe = sum(anteile.values())
        buchung = {}
        if mm > 0 and summe > 0:
            for fach, anteil in anteile.items():
                buchung[str(fach)] = self._auf_spule(fach, mm * anteil / summe)
        self.d["gebucht"] = (self.d["gebucht"] + [kennung_b])[-GEBUCHT_MAX:]
        if mm <= 0:
            if lauf:
                self.d["lauf"] = None
            return True
        self.d["letzte"] = {"id": kennung_b, "task": task, "job": (lauf or {}).get("job"), "datei": letztes.get("filename"), "mm": mm,
                            "gramm": round(gramm(mm, ""), 1), "gramm_je_fach": buchung, "zeit": time.strftime("%Y-%m-%d %H:%M"),
                            "quelle": "app" if (lauf or {}).get("job") else "fremd", "offen": not buchung}
        self.d["buchungen"] = (self.d["buchungen"] + [self.d["letzte"]])[-200:]
        if lauf:
            self.d["lauf"] = None
        return True

    def zuordnen(self, kennung_b: str, fach):
        """Offene Buchung einem Fach zuordnen (fach = Zahl) oder ignorieren (fach = None)."""
        with self._lock:
            b = next((x for x in self.d["buchungen"] if x.get("id") == kennung_b and x.get("offen")), None)
            if not b:
                raise KeyError("Buchung unbekannt oder schon zugeordnet")
            if fach is None:
                b["ignoriert"] = True
            else:
                if not self.d["faecher"].get(str(fach)):
                    raise KeyError("Fach leer oder unbekannt")
                b["gramm_je_fach"] = {str(fach): self._auf_spule(fach, float(b.get("mm") or 0))}
            b["offen"] = False
            if (self.d.get("letzte") or {}).get("id") == kennung_b:
                self.d["letzte"] = b
            self._speichern()

    def vormerken(self, anteile: dict, job: str | None = None):
        """Druck aus der App: Anteile je Fach (Fach -> Gramm laut Slicer) und Job fuer den naechsten Auftrag."""
        with self._lock:
            self.d["vormerkung"] = {"anteile": {str(k): float(v) for k, v in anteile.items() if float(v) > 0},
                                    "job": job, "zeit": time.time()}
            self._speichern()

    def alle_buchungen(self) -> list:
        """Alle gespeicherten Buchungen (bis 200), neueste zuerst, nur unkritische Felder (Verlauf, 1.11.0)."""
        with self._lock:
            return [{f: b.get(f) for f in BUCHUNG_FELDER} for b in reversed(self.d.get("buchungen") or [])]

    # --- fuer die Oberflaeche ---
    def liste(self):
        with self._lock:
            aus = []
            for i, s in enumerate(self.slots):
                fach = str(s.get("index", i))
                k = self.d["faecher"].get(fach)
                sp = self.d["spulen"].get(k) if k else None
                eintrag = {"fach": int(fach), "einheit": s.get("einheit", 0),
                           "material": s.get("type") or s.get("material_type") or "", "farbe": _hex(s.get("color")),
                           "sku": s.get("sku") or "", "belegt": bool(k)}
                if sp:
                    rest = max(0.0, sp["gewicht_g"] - sp["verbraucht_g"])
                    eintrag.update({"gewicht_g": sp["gewicht_g"], "verbraucht_g": round(sp["verbraucht_g"], 1), "rest_g": round(rest, 1),
                                    "rest_prozent": round(100 * rest / sp["gewicht_g"]) if sp["gewicht_g"] else None, "seit": sp.get("seit")})
                aus.append(eintrag)
            lauf = self.d.get("lauf")
            buchungen = [{f: b.get(f) for f in BUCHUNG_FELDER} for b in reversed(self.d.get("buchungen") or [])][:15]
            offen = sum(1 for b in self.d.get("buchungen") or [] if b.get("offen"))
            return {"faecher": aus, "letzte_buchung": self.d.get("letzte"), "buchungen": buchungen, "offen_anzahl": offen,
                    "laufender_auftrag": {"task": lauf["task"], "foerder_mm": lauf["foerder_mm"]} if lauf else None}

    def _spule(self, fach: int):
        k = self.d["faecher"].get(str(fach))
        if not k or k not in self.d["spulen"]:
            raise KeyError("Fach leer oder unbekannt")
        return self.d["spulen"][k]

    def gewicht_setzen(self, fach: int, g: float):
        with self._lock:
            self._spule(fach)["gewicht_g"] = float(g)
            self._speichern()

    def neue_spule(self, fach: int):
        with self._lock:
            sp = self._spule(fach)
            sp["verbraucht_g"] = 0.0
            sp["seit"] = time.strftime("%Y-%m-%d")
            self._speichern()
