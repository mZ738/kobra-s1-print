"""Position after slicing: the model from the .gcode.3mf as it lies on the bed.

Automatic orientation (--orient) and placement (--arrange) are done by the slicer.
The result is in the .gcode.3mf: 3D/3dmodel.model holds objects built from
components (p:path to 3D/Objects/*.model) and one transform per build item in
bed coordinates (centre 125/125, measured 2026-12-02). This module turns that into a
binary STL in bed coordinates, so the viewer can show it without the 3MF production
extension.

3MF matrix "m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32" acts on row vectors:
x' = x*m00 + y*m10 + z*m20 + m30 (3MF Core Specification, chapter 3.3).
"""
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PROD = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}"
IDENTITY = (1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)
MAX_DEPTH = 8


def _matrix(text):
    if not text:
        return IDENTITY
    w = tuple(float(x) for x in text.split())
    if len(w) != 12:
        raise ValueError("transform without 12 values")
    return w


def _chain(a, b):
    """First a, then b (row-vector convention)."""
    r = [0.0] * 12
    for i in range(3):
        for j in range(3):
            r[i * 3 + j] = sum(a[i * 3 + k] * b[k * 3 + j] for k in range(3))
    for j in range(3):
        r[9 + j] = sum(a[9 + k] * b[k * 3 + j] for k in range(3)) + b[9 + j]
    return tuple(r)


def _point(m, x, y, z):
    return (x * m[0] + y * m[3] + z * m[6] + m[9],
            x * m[1] + y * m[4] + z * m[7] + m[10],
            x * m[2] + y * m[5] + z * m[8] + m[11])


def _path(p):
    return p.lstrip("/")


def triangles_3mf(source: Path) -> list:
    """All printable triangles of a 3MF, with item and component transforms applied."""
    with zipfile.ZipFile(source) as z:
        files = {}

        def objects(name):
            if name not in files:
                root = ET.fromstring(z.read(name))
                files[name] = {o.get("id"): o for o in root.iter(CORE + "object")}
            return files[name]

        triangles = []

        def collect(file, oid, m, depth):
            if depth > MAX_DEPTH:
                raise ValueError("components nested too deeply")
            o = objects(file).get(oid)
            if o is None:
                raise ValueError(f"object {oid} missing in {file}")
            mesh = o.find(CORE + "mesh")
            if mesh is not None:
                pts = [_point(m, float(v.get("x")), float(v.get("y")), float(v.get("z")))
                       for v in mesh.iter(CORE + "vertex")]
                for t in mesh.iter(CORE + "triangle"):
                    triangles.append((pts[int(t.get("v1"))], pts[int(t.get("v2"))], pts[int(t.get("v3"))]))
            for k in o.iter(CORE + "component"):
                target = _path(k.get(PROD + "path")) if k.get(PROD + "path") else file
                collect(target, k.get("objectid"), _chain(_matrix(k.get("transform")), m), depth + 1)

        names = {n.lower(): n for n in z.namelist()}
        main = names.get("3d/3dmodel.model", "3D/3dmodel.model")
        root = ET.fromstring(z.read(main))
        build = root.find(CORE + "build")
        for item in (build if build is not None else []):
            if item.tag == CORE + "item" and item.get("printable", "1") != "0":
                collect(main, item.get("objectid"), _matrix(item.get("transform")), 0)
    return triangles


def plate_stl(source: Path, target: Path) -> int:
    """Write the model in bed coordinates as a binary STL. Returns the number of triangles."""
    triangles = triangles_3mf(source)
    if not triangles:
        raise ValueError("no triangles found")
    tmp = target.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(b"kobra-s1-print: as printed".ljust(80, b" "))
        f.write(struct.pack("<I", len(triangles)))
        for a, b, c in triangles:
            u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            ln = (n[0] ** 2 + n[1] ** 2 + n[2] ** 2) ** 0.5 or 1.0
            f.write(struct.pack("<12fH", n[0] / ln, n[1] / ln, n[2] / ln, *a, *b, *c, 0))
    tmp.replace(target)
    return len(triangles)
