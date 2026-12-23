"""Migration of a 1.x data directory to 2.0 (standard library only).

Run from the repository root:  python -m unittest discover -s tests -v
"""
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from migrate import convert_settings, migrate_data_dir  # noqa: E402
from spools import Spools  # noqa: E402

logging.disable(logging.CRITICAL)

SPOOL_KEY = "PLA|#ff0000|"
OLD_SPOOLS = {
    "spulen": {SPOOL_KEY: {"verbraucht_g": 120.5, "gewicht_g": 1000.0, "seit": "2026-12-01"}},
    "faecher": {"0": SPOOL_KEY, "1": None},
    "gebucht": ["t:41|3600|5000", "t:42|1800|2000"],
    "lauf": None,
    "vormerkung": {"anteile": {"0": 12.0}, "job": "20261220-101500-ab12cd", "zeit": 1766221000.0},
    "letzte": {"id": "t:42|1800|2000", "task": "t:42", "job": None, "datei": "other.gcode", "mm": 2000.0, "gramm": 5.9,
               "gramm_je_fach": {}, "zeit": "2026-12-21 08:00", "quelle": "fremd", "offen": True},
    "buchungen": [
        {"id": "t:41|3600|5000", "task": "t:41", "job": "20261220-101500-ab12cd", "datei": "cube.gcode", "mm": 5000.0,
         "gramm": 14.9, "gramm_je_fach": {"0": 14.9}, "zeit": "2026-12-20 11:30", "quelle": "app", "offen": False},
        {"id": "t:42|1800|2000", "task": "t:42", "job": None, "datei": "other.gcode", "mm": 2000.0, "gramm": 5.9,
         "gramm_je_fach": {}, "zeit": "2026-12-21 08:00", "quelle": "fremd", "offen": True},
        "garbage",
    ],
}
OLD_JOB = {
    "job": "20261220-101500-ab12cd", "zeit": "2026-12-20 10:15", "modell": "cube.stl", "qualitaet": "0.20mm Standard",
    "material": "PLA", "groesse": 100, "drehung": 0, "kopien": 1, "dauer_s": 42.1,
    "werte": {"druckzeit": "1h 22m", "filament_g": 14.9, "schichten": 120, "farbwechsel": 0},
    "filamente": [{"index": 0, "typ": "PLA", "farbe": "#FF0000", "gramm": 14.9}], "datei": "cube.3mf",
    "gedruckt": ["2026-12-20 10:20"], "gedruckt_auf": ["Kobra S1"],
    "verkleinert": {"von": 100, "auf": 80, "masse_mm": [300, 20, 20], "bauraum_mm": [250, 250, 250]},
    "stuetzen": "baum", "bereinigt": None, "farben": [{"fach": 0, "farbe": "#FF0000", "material": "PLA"}],
}


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def build_v1(self):
        d = self.d
        write(d / "einstellungen.json", {"drucker": [{"id": "d1", "name": "Kobra S1", "ip": "192.168.1.50"},
                                                       {"id": "d2", "name": "Second", "ip": "192.168.1.51"}],
                                          "takt_druck_s": 2, "takt_leer_s": "nonsense", "keep_jobs": 30,
                                          "standard_qualitaet": "0.20mm Standard", "standard_material": "PLA",
                                          "qualitaeten_sichtbar": ["0.12mm Standard", "0.20mm Standard"],
                                          "materialien_sichtbar": ["PLA", "PETG"]})
        write(d / "vorlagen.json", {"Fine PLA": {"qualitaet": "0.12mm Standard", "material": "PLA", "groesse": 100,
                                                  "drehung": 90, "kopien": 2, "stuetzen": "aus"},
                                    "broken": "not an object"})
        write(d / "spulen.json", OLD_SPOOLS)
        write(d / "spulen-d2.json", {"spulen": {}, "faecher": {}, "gebucht": [], "buchungen": []})
        jd = d / "jobs" / "20261220-101500-ab12cd"
        write(jd / "info.json", OLD_JOB)
        write(jd / "cube.stl", "solid x\nendsolid x\n")
        write(jd / "gedruckt.stl", "cached")
        write(d / "jobs" / "20261219-090000-cd34ef" / "info.json", "{ this is not json")
        old = time.time() - 10 * 86400
        for p in (jd, d / "jobs" / "20261219-090000-cd34ef"):
            os.utime(p, (old, old))
        return old

    def test_full_migration(self):
        old_mtime = self.build_v1()
        done = migrate_data_dir(self.d)
        self.assertIn("einstellungen.json -> settings.json", done)
        self.assertIn("spulen.json -> spools-d1.json", done)
        self.assertIn("spulen-d2.json -> spools-d2.json", done)

        s = read(self.d / "settings.json")
        self.assertEqual(s["printers"][1], {"id": "d2", "name": "Second", "ip": "192.168.1.51"})
        self.assertEqual(s["poll_printing_s"], 2)
        self.assertEqual(s["poll_idle_s"], "nonsense")  # kept as is: the app falls back with a warning when reading
        self.assertEqual(s["default_quality"], "0.20mm Standard")
        self.assertEqual(s["visible_materials"], ["PLA", "PETG"])
        self.assertTrue((self.d / "einstellungen.json.v1.bak").is_file())
        self.assertFalse((self.d / "einstellungen.json").exists())

        p = read(self.d / "presets.json")
        self.assertEqual(p, {"Fine PLA": {"quality": "0.12mm Standard", "material": "PLA", "scale": 100,
                                          "rotation": 90, "copies": 2, "supports": "off"}})

        sp = read(self.d / "spools-d1.json")
        self.assertEqual(sp["spools"][SPOOL_KEY], {"used_g": 120.5, "weight_g": 1000.0, "since": "2026-12-01"})
        self.assertEqual(sp["slots"], {"0": SPOOL_KEY, "1": None})
        self.assertEqual(sp["booked"], OLD_SPOOLS["gebucht"])
        self.assertEqual(sp["pending"]["shares"], {"0": 12.0})
        self.assertEqual(len(sp["bookings"]), 2)  # the invalid entry is dropped
        b = sp["bookings"][1]
        self.assertEqual((b["file"], b["grams"], b["source"], b["open"]), ("other.gcode", 5.9, "external", True))
        self.assertEqual(sp["bookings"][0]["grams_per_slot"], {"0": 14.9})
        self.assertTrue((self.d / "spulen.json.v1.bak").is_file())
        self.assertTrue((self.d / "spools-d2.json").is_file())

        jd = self.d / "jobs" / "20261220-101500-ab12cd"
        j = read(jd / "job.json")
        self.assertEqual(j["model"], "cube.stl")
        self.assertEqual(j["file"], "cube.3mf")
        self.assertEqual(j["values"], {"print_time": "1h 22m", "filament_g": 14.9, "layers": 120, "color_changes": 0})
        self.assertEqual(j["filaments"], [{"index": 0, "type": "PLA", "color": "#FF0000", "grams": 14.9}])
        self.assertEqual(j["scaled_down"], {"from": 100, "to": 80, "size_mm": [300, 20, 20], "build_volume_mm": [250, 250, 250]})
        self.assertEqual(j["supports"], "tree")
        self.assertEqual(j["colors"], [{"slot": 0, "color": "#FF0000", "material": "PLA"}])
        self.assertEqual((j["printed"], j["printed_on"]), (["2026-12-20 10:20"], ["Kobra S1"]))
        self.assertTrue((jd / "info.json.v1.bak").is_file())
        self.assertTrue((jd / "printed.stl").is_file())
        self.assertTrue((jd / "cube.stl").is_file())
        self.assertAlmostEqual(jd.stat().st_mtime, old_mtime, delta=2)  # cleanup order is kept

        bad = self.d / "jobs" / "20261219-090000-cd34ef"
        self.assertFalse((bad / "job.json").exists())
        self.assertTrue((bad / "info.json.v1.bak").is_file())

        # Second start: nothing left to do, nothing changes
        before = sorted(str(p.relative_to(self.d)) for p in self.d.rglob("*"))
        self.assertEqual(migrate_data_dir(self.d), [])
        self.assertEqual(sorted(str(p.relative_to(self.d)) for p in self.d.rglob("*")), before)

    def test_spools_work_after_migration(self):
        self.build_v1()
        migrate_data_dir(self.d)
        sp = Spools(self.d / "spools-d1.json")
        sp.update([{"index": 0, "type": "PLA", "color": [255, 0, 0], "sku": ""}], None, None, None)
        listing = sp.listing()
        self.assertEqual(listing["open_count"], 1)
        self.assertEqual(listing["slots"][0]["remaining_g"], 879.5)
        # Assigning the open booking to slot 0 books it on the migrated spool
        sp.assign("t:42|1800|2000", 0)
        listing = sp.listing()
        self.assertEqual(listing["open_count"], 0)
        self.assertLess(listing["slots"][0]["remaining_g"], 879.5)
        jobs = [b["job"] for b in sp.all_bookings()]
        self.assertIn("20261220-101500-ab12cd", jobs)

    def test_legacy_single_ip(self):
        self.assertEqual(convert_settings({"drucker_ip": " 192.168.1.50 ", "takt_druck_s": 5}),
                         {"poll_printing_s": 5, "printers": [{"id": "d1", "name": "Kobra S1", "ip": "192.168.1.50"}]})
        self.assertEqual(convert_settings({"drucker_ip": ""})["printers"], [])
        write(self.d / "einstellungen.json", {"drucker_ip": "192.168.1.50"})
        migrate_data_dir(self.d)
        self.assertEqual(read(self.d / "settings.json")["printers"][0]["ip"], "192.168.1.50")

    def test_partial_and_invalid(self):
        write(self.d / "einstellungen.json", "[1, 2, 3]")       # wrong type
        write(self.d / "vorlagen.json", "{ broken")              # not JSON
        write(self.d / "spools-d1.json", {"spools": {}})         # already migrated
        write(self.d / "spulen.json", OLD_SPOOLS)                # leftover next to it
        write(self.d / "einstellungen.json.v1.bak", "{}")        # backup name taken
        migrate_data_dir(self.d)
        self.assertFalse((self.d / "settings.json").exists())
        self.assertFalse((self.d / "presets.json").exists())
        self.assertTrue((self.d / "einstellungen.json.v1.bak.1").is_file())
        self.assertTrue((self.d / "vorlagen.json.v1.bak").is_file())
        self.assertEqual(read(self.d / "spools-d1.json"), {"spools": {}})  # the newer file wins
        self.assertTrue((self.d / "spulen.json.v1.bak").is_file())

    def test_empty_dir(self):
        self.assertEqual(migrate_data_dir(self.d), [])
        self.assertEqual(migrate_data_dir(self.d / "missing"), [])


if __name__ == "__main__":
    unittest.main()
