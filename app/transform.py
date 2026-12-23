"""Apply scale and rotation (around Z) before slicing.

Reason: --scale, --rotate and --rotate-x of the Slicer Next CLI 2.0.0.7 abort with a
segmentation fault (exit 139, measured 2026-11-29). The model is therefore transformed
beforehand; the slicer then places it on the bed with --arrange.
"""
import math
import re
import shutil
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from as_printed import triangles_3mf


def _matrix(scale_percent: float, rotation_deg: float):
    s = scale_percent / 100.0
    w = math.radians(rotation_deg)
    c, n = math.cos(w) * s, math.sin(w) * s
    return lambda x, y, z: (c * x - n * y, n * x + c * y, s * z)


def _stl(path: Path, f):
    data = path.read_bytes()
    triangles = []
    is_ascii = data[:5].lower() == b"solid" and b"facet" in data[:2000]
    if is_ascii:
        corners = [tuple(float(v) for v in m.groups()) for m in
                   re.finditer(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data)]
        triangles = [corners[i:i + 3] for i in range(0, len(corners) - len(corners) % 3, 3)]
    else:
        count = struct.unpack_from("<I", data, 80)[0]
        for i in range(count):
            o = 84 + i * 50
            v = struct.unpack_from("<12f", data, o)
            triangles.append([v[3:6], v[6:9], v[9:12]])
    out = bytearray(b"kobra-s1-print transform".ljust(80, b" "))
    out += struct.pack("<I", len(triangles))
    for d in triangles:
        p = [f(*e) for e in d]
        u = [p[1][k] - p[0][k] for k in range(3)]
        v = [p[2][k] - p[0][k] for k in range(3)]
        nx, ny, nz = u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]
        ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        out += struct.pack("<12fH", nx / ln, ny / ln, nz / ln, *p[0], *p[1], *p[2], 0)
    path.write_bytes(bytes(out))


def _obj(path: Path, f):
    lines = []
    for z in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if z.startswith("v "):
            t = z.split()
            x, y, w = f(float(t[1]), float(t[2]), float(t[3]))
            lines.append(f"v {x:.6f} {y:.6f} {w:.6f}" + ("" if len(t) <= 4 else " " + " ".join(t[4:])))
        else:
            lines.append(z)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _3mf(path: Path, scale: float, rotation: float):
    """Chain the transform of every <build><item> with our matrix (3MF: row vector, p' = p * M)."""
    s = scale / 100.0
    w = math.radians(rotation)
    c, n = math.cos(w) * s, math.sin(w) * s
    ours = [[c, n, 0.0], [-n, c, 0.0], [0.0, 0.0, s], [0.0, 0.0, 0.0]]
    tmp = path.with_suffix(".tmp.3mf")
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename.lower() == "3d/3dmodel.model":
                ns = re.match(r"\{(.*)\}", ET.fromstring(data).tag)
                ns = ns.group(1) if ns else ""
                ET.register_namespace("", ns)
                root = ET.fromstring(data)
                for item in root.iter(f"{{{ns}}}item" if ns else "item"):
                    old = [float(x) for x in (item.get("transform") or "1 0 0 0 1 0 0 0 1 0 0 0").split()]
                    m = [old[0:3], old[3:6], old[6:9], old[9:12]]
                    new = []
                    for row in range(4):
                        left = m[row] + ([1.0] if row == 3 else [0.0])
                        new.append([sum(left[k] * (ours[k][col] if k < 3 else ours[3][col]) for k in range(4)) for col in range(3)])
                    item.set("transform", " ".join(f"{v:.6f}" for z in new for v in z))
                data = ET.tostring(root, xml_declaration=True, encoding="UTF-8")
            zout.writestr(info, data)
    shutil.move(tmp, path)


def _points(path: Path):
    ext = path.suffix.lower()
    if ext == ".stl":
        data = path.read_bytes()
        if data[:5].lower() == b"solid" and b"facet" in data[:2000]:
            for m in re.finditer(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data):
                yield tuple(float(v) for v in m.groups())
        else:
            for i in range(struct.unpack_from("<I", data, 80)[0]):
                v = struct.unpack_from("<9f", data, 84 + i * 50 + 12)
                yield v[0:3]; yield v[3:6]; yield v[6:9]
    elif ext == ".obj":
        for z in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if z.startswith("v "):
                t = z.split()
                yield float(t[1]), float(t[2]), float(t[3])
    elif ext == ".3mf":
        for d in triangles_3mf(path):
            yield from d


def dimensions(path: Path, scale: float, rotation: float):
    """Extent (x, y, z) in mm after scale and rotation around Z, or None if unreadable."""
    f = _matrix(scale, rotation)
    lo = [math.inf] * 3; hi = [-math.inf] * 3
    for p in _points(path):
        q = f(*p)
        for k in range(3):
            lo[k] = min(lo[k], q[k]); hi[k] = max(hi[k], q[k])
    if lo[0] == math.inf:
        return None
    return tuple(hi[k] - lo[k] for k in range(3))


def apply(path: Path, scale: float, rotation: float) -> None:
    if scale == 100 and rotation == 0:
        return
    ext = path.suffix.lower()
    if ext == ".stl":
        _stl(path, _matrix(scale, rotation))
    elif ext == ".obj":
        _obj(path, _matrix(scale, rotation))
    elif ext == ".3mf":
        _3mf(path, scale, rotation)
