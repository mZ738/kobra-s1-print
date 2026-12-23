"""Groesse und Drehung (um Z) vor dem Slicen selbst anwenden.

Grund: --scale, --rotate und --rotate-x der Slicer-Next-CLI 2.0.0.7 brechen mit
Speicherzugriffsfehler ab (exit 139, gemessen 2026-11-29). Das Modell wird deshalb
vorher umgerechnet; der Slicer legt es danach mit --arrange auf das Bett.
"""
import math
import re
import shutil
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from gedruckt import dreiecke_3mf


def _matrix(groesse_prozent: float, drehung_grad: float):
    s = groesse_prozent / 100.0
    w = math.radians(drehung_grad)
    c, n = math.cos(w) * s, math.sin(w) * s
    return lambda x, y, z: (c * x - n * y, n * x + c * y, s * z)


def _stl(pfad: Path, f):
    daten = pfad.read_bytes()
    dreiecke = []
    istascii = daten[:5].lower() == b"solid" and b"facet" in daten[:2000]
    if istascii:
        ecken = [tuple(float(v) for v in m.groups()) for m in
                 re.finditer(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", daten)]
        dreiecke = [ecken[i:i + 3] for i in range(0, len(ecken) - len(ecken) % 3, 3)]
    else:
        anzahl = struct.unpack_from("<I", daten, 80)[0]
        for i in range(anzahl):
            o = 84 + i * 50
            v = struct.unpack_from("<12f", daten, o)
            dreiecke.append([v[3:6], v[6:9], v[9:12]])
    aus = bytearray(b"druck transform".ljust(80, b" "))
    aus += struct.pack("<I", len(dreiecke))
    for d in dreiecke:
        p = [f(*e) for e in d]
        u = [p[1][k] - p[0][k] for k in range(3)]
        v = [p[2][k] - p[0][k] for k in range(3)]
        nx, ny, nz = u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]
        lae = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        aus += struct.pack("<12fH", nx / lae, ny / lae, nz / lae, *p[0], *p[1], *p[2], 0)
    pfad.write_bytes(bytes(aus))


def _obj(pfad: Path, f):
    zeilen = []
    for z in pfad.read_text(encoding="utf-8", errors="replace").splitlines():
        if z.startswith("v "):
            t = z.split()
            x, y, w = f(float(t[1]), float(t[2]), float(t[3]))
            zeilen.append(f"v {x:.6f} {y:.6f} {w:.6f}" + ("" if len(t) <= 4 else " " + " ".join(t[4:])))
        else:
            zeilen.append(z)
    pfad.write_text("\n".join(zeilen) + "\n", encoding="utf-8")


def _3mf(pfad: Path, groesse: float, drehung: float):
    """Transform jedes <build><item> mit unserer Matrix verketten (3MF: Zeilenvektor, p' = p * M)."""
    s = groesse / 100.0
    w = math.radians(drehung)
    c, n = math.cos(w) * s, math.sin(w) * s
    unser = [[c, n, 0.0], [-n, c, 0.0], [0.0, 0.0, s], [0.0, 0.0, 0.0]]
    tmp = pfad.with_suffix(".tmp.3mf")
    with zipfile.ZipFile(pfad) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            daten = zin.read(info.filename)
            if info.filename.lower() == "3d/3dmodel.model":
                ns = re.match(r"\{(.*)\}", ET.fromstring(daten).tag)
                ns = ns.group(1) if ns else ""
                ET.register_namespace("", ns)
                wurzel = ET.fromstring(daten)
                for item in wurzel.iter(f"{{{ns}}}item" if ns else "item"):
                    alt = [float(x) for x in (item.get("transform") or "1 0 0 0 1 0 0 0 1 0 0 0").split()]
                    m = [alt[0:3], alt[3:6], alt[6:9], alt[9:12]]
                    neu = []
                    for zeile in range(4):
                        links = m[zeile] + ([1.0] if zeile == 3 else [0.0])
                        neu.append([sum(links[k] * (unser[k][sp] if k < 3 else unser[3][sp]) for k in range(4)) for sp in range(3)])
                    item.set("transform", " ".join(f"{v:.6f}" for z in neu for v in z))
                daten = ET.tostring(wurzel, xml_declaration=True, encoding="UTF-8")
            zout.writestr(info, daten)
    shutil.move(tmp, pfad)


def _punkte(pfad: Path):
    endung = pfad.suffix.lower()
    if endung == ".stl":
        daten = pfad.read_bytes()
        if daten[:5].lower() == b"solid" and b"facet" in daten[:2000]:
            for m in re.finditer(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", daten):
                yield tuple(float(v) for v in m.groups())
        else:
            for i in range(struct.unpack_from("<I", daten, 80)[0]):
                v = struct.unpack_from("<9f", daten, 84 + i * 50 + 12)
                yield v[0:3]; yield v[3:6]; yield v[6:9]
    elif endung == ".obj":
        for z in pfad.read_text(encoding="utf-8", errors="replace").splitlines():
            if z.startswith("v "):
                t = z.split()
                yield float(t[1]), float(t[2]), float(t[3])
    elif endung == ".3mf":
        for d in dreiecke_3mf(pfad):
            yield from d


def masse(pfad: Path, groesse: float, drehung: float):
    """Ausdehnung (x, y, z) in mm nach Groesse und Drehung um Z, oder None wenn nicht lesbar."""
    f = _matrix(groesse, drehung)
    lo = [math.inf] * 3; hi = [-math.inf] * 3
    for p in _punkte(pfad):
        q = f(*p)
        for k in range(3):
            lo[k] = min(lo[k], q[k]); hi[k] = max(hi[k], q[k])
    if lo[0] == math.inf:
        return None
    return tuple(hi[k] - lo[k] for k in range(3))


def anwenden(pfad: Path, groesse: float, drehung: float) -> None:
    if groesse == 100 and drehung == 0:
        return
    endung = pfad.suffix.lower()
    if endung == ".stl":
        _stl(pfad, _matrix(groesse, drehung))
    elif endung == ".obj":
        _obj(pfad, _matrix(groesse, drehung))
    elif endung == ".3mf":
        _3mf(pfad, groesse, drehung)
