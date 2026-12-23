"""Lage nach dem Slicen: Modell aus der .gcode.3mf so, wie es auf dem Bett liegt.

Die automatische Drehung (--orient) und das Platzieren (--arrange) macht erst der
Slicer. Das Ergebnis steht in der .gcode.3mf: 3D/3dmodel.model haelt Objekte aus
Komponenten (p:path auf 3D/Objects/*.model) und je Build-Item eine Transformation in
Bettkoordinaten (Mitte 125/125, gemessen 2026-12-02). Hier wird daraus ein binaeres STL
in Bettkoordinaten, damit die Ansicht es ohne 3MF-Produktionserweiterung zeigen kann.

3MF-Matrix "m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32" wirkt auf Zeilenvektoren:
x' = x*m00 + y*m10 + z*m20 + m30 (3MF Core Specification, Kapitel 3.3).
"""
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PROD = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}"
EINHEIT = (1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)
MAX_TIEFE = 8


def _matrix(text):
    if not text:
        return EINHEIT
    w = tuple(float(x) for x in text.split())
    if len(w) != 12:
        raise ValueError("Transformation ohne 12 Werte")
    return w


def _verketten(a, b):
    """Erst a, dann b (Zeilenvektor-Konvention)."""
    r = [0.0] * 12
    for i in range(3):
        for j in range(3):
            r[i * 3 + j] = sum(a[i * 3 + k] * b[k * 3 + j] for k in range(3))
    for j in range(3):
        r[9 + j] = sum(a[9 + k] * b[k * 3 + j] for k in range(3)) + b[9 + j]
    return tuple(r)


def _punkt(m, x, y, z):
    return (x * m[0] + y * m[3] + z * m[6] + m[9],
            x * m[1] + y * m[4] + z * m[7] + m[10],
            x * m[2] + y * m[5] + z * m[8] + m[11])


def _pfad(p):
    return p.lstrip("/")


def dreiecke_3mf(quelle: Path) -> list:
    """Alle druckbaren Dreiecke einer 3MF, mit Item- und Komponenten-Transformation."""
    with zipfile.ZipFile(quelle) as z:
        dateien = {}

        def objekte(name):
            if name not in dateien:
                wurzel = ET.fromstring(z.read(name))
                dateien[name] = {o.get("id"): o for o in wurzel.iter(CORE + "object")}
            return dateien[name]

        dreiecke = []

        def sammeln(datei, oid, m, tiefe):
            if tiefe > MAX_TIEFE:
                raise ValueError("Komponenten zu tief verschachtelt")
            o = objekte(datei).get(oid)
            if o is None:
                raise ValueError(f"Objekt {oid} fehlt in {datei}")
            netz = o.find(CORE + "mesh")
            if netz is not None:
                pkt = [_punkt(m, float(v.get("x")), float(v.get("y")), float(v.get("z")))
                       for v in netz.iter(CORE + "vertex")]
                for t in netz.iter(CORE + "triangle"):
                    dreiecke.append((pkt[int(t.get("v1"))], pkt[int(t.get("v2"))], pkt[int(t.get("v3"))]))
            for k in o.iter(CORE + "component"):
                ziel_datei = _pfad(k.get(PROD + "path")) if k.get(PROD + "path") else datei
                sammeln(ziel_datei, k.get("objectid"), _verketten(_matrix(k.get("transform")), m), tiefe + 1)

        namen = {n.lower(): n for n in z.namelist()}
        haupt = namen.get("3d/3dmodel.model", "3D/3dmodel.model")
        wurzel = ET.fromstring(z.read(haupt))
        build = wurzel.find(CORE + "build")
        for item in (build if build is not None else []):
            if item.tag == CORE + "item" and item.get("printable", "1") != "0":
                sammeln(haupt, item.get("objectid"), _matrix(item.get("transform")), 0)
    return dreiecke


def platte_stl(quelle: Path, ziel: Path) -> int:
    """Schreibt das Modell in Bettkoordinaten als binaeres STL. Rueckgabe: Dreiecke."""
    dreiecke = dreiecke_3mf(quelle)
    if not dreiecke:
        raise ValueError("keine Dreiecke gefunden")
    tmp = ziel.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(b"druck: Lage nach dem Slicen".ljust(80, b" "))
        f.write(struct.pack("<I", len(dreiecke)))
        for a, b, c in dreiecke:
            u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            lg = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5 or 1.0
            f.write(struct.pack("<12fH", n[0] / lg, n[1] / lg, n[2] / lg, *a, *b, *c, 0))
    tmp.replace(ziel)
    return len(dreiecke)
