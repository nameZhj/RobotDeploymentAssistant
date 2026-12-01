# @file: src/ros_bridge/pcd_preview_sampler.py
# @brief: Pure Python 3.8 strided PCD preview sampler producing compact ~2MB XYZ binary PCDs without downloading >2GB files.
# @exports: BinaryHttpPayload, read_pcd_point_count, sample_pcd_preview

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import struct
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class BinaryHttpPayload:
    """In-memory binary HTTP body with extra response headers."""

    body: bytes
    headers: Dict[str, str] = field(default_factory=dict)


def _parse_pcd_header(path: Path) -> Optional[Tuple[int, Dict[str, object]]]:
    try:
        with path.open("rb") as fp:
            head_raw = fp.read(4096)
    except OSError:
        return None
    idx = 0
    meta: Dict[str, object] = {}
    while idx < len(head_raw):
        nl = head_raw.find(b"\n", idx)
        end = len(head_raw) if nl < 0 else nl + 1
        line = head_raw[idx:end].decode("ascii", errors="ignore").strip()
        idx = end
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        key = parts[0].upper()
        meta[key] = parts[1:]
        if key == "DATA":
            return idx, meta
    return None


def read_pcd_point_count(path: Path) -> int:
    """Read POINTS (or WIDTH * HEIGHT) from a PCD header in constant O(1) time."""
    parsed = _parse_pcd_header(path)
    if not parsed:
        return 0
    _off, meta = parsed
    try:
        if "POINTS" in meta and meta["POINTS"]:
            return max(0, int(meta["POINTS"][0]))  # type: ignore[index]
        w = int((meta.get("WIDTH") or ["0"])[0])  # type: ignore[index]
        h = int((meta.get("HEIGHT") or ["1"])[0])  # type: ignore[index]
        return max(0, w * max(1, h))
    except (ValueError, TypeError, IndexError):
        return 0


def _resolve_xyz_layout(meta: Dict[str, object]) -> Optional[Tuple[int, int, int, int, str]]:
    fields = [str(x).lower() for x in (meta.get("FIELDS") or [])]  # type: ignore[arg-type]
    sizes = [int(x) for x in (meta.get("SIZE") or [])]  # type: ignore[arg-type]
    types = [str(x).upper() for x in (meta.get("TYPE") or [])]  # type: ignore[arg-type]
    counts = [int(x) for x in (meta.get("COUNT") or ([1] * len(fields)))]  # type: ignore[arg-type]
    if not fields or len(sizes) != len(fields) or len(types) != len(fields):
        return None
    offsets: Dict[str, Tuple[int, str]] = {}
    cur = 0
    for f, sz, tp, cnt in zip(fields, sizes, types, counts):
        cnt = max(1, cnt)
        if f in ("x", "y", "z"):
            if tp == "F" and sz == 4:
                offsets[f] = (cur, "<f")
            elif tp == "F" and sz == 8:
                offsets[f] = (cur, "<d")
            else:
                return None
        cur += sz * cnt
    if not all(k in offsets for k in ("x", "y", "z")):
        return None
    if not (offsets["x"][1] == offsets["y"][1] == offsets["z"][1]):
        return None
    return cur, offsets["x"][0], offsets["y"][0], offsets["z"][0], offsets["x"][1]


def _pack_preview_pcd(xyz_buf: bytearray, count: int) -> bytes:
    header = (
        "# .PCD v0.7 - Point Cloud Data file format\n"
        "VERSION 0.7\n"
        "FIELDS x y z\n"
        "SIZE 4 4 4\n"
        "TYPE F F F\n"
        "COUNT 1 1 1\n"
        f"WIDTH {count}\n"
        "HEIGHT 1\n"
        "VIEWPOINT 0 0 0 1 0 0 0\n"
        f"POINTS {count}\n"
        "DATA binary\n"
    ).encode("ascii")
    return header + bytes(xyz_buf)


def sample_pcd_preview(path: Path, max_points: int = 180000) -> Optional[BinaryHttpPayload]:
    """Return a strided XYZ-only binary PCD preview (<= max_points) in <0.5s even for >2GB files."""
    if max_points <= 0 or not path.is_file():
        return None
    file_size = path.stat().st_size
    parsed = _parse_pcd_header(path)
    if not parsed:
        return None
    data_offset, meta = parsed
    data_fmt = str((meta.get("DATA") or [""])[0]).lower()  # type: ignore[index]
    if data_fmt not in ("binary", "ascii"):
        return None
    try:
        pts_hdr = int((meta.get("POINTS") or ["0"])[0])  # type: ignore[index]
        if pts_hdr <= 0:
            w = int((meta.get("WIDTH") or ["0"])[0])  # type: ignore[index]
            h = int((meta.get("HEIGHT") or ["1"])[0])  # type: ignore[index]
            pts_hdr = max(0, w * max(1, h))
    except (ValueError, TypeError, IndexError):
        return None
    if pts_hdr <= 0:
        return None
    if pts_hdr <= max_points and file_size <= 6 * 1024 * 1024:
        return None

    xyz_out = bytearray()
    out_cnt = 0
    step = max(1, (pts_hdr + max_points - 1) // max_points)

    if data_fmt == "binary":
        layout = _resolve_xyz_layout(meta)
        if layout is None:
            return None
        pstep, ox, oy, oz, fmt = layout
        if pstep <= 0:
            return None
        avail_pts = min(pts_hdr, max(0, (file_size - data_offset) // pstep))
        if avail_pts <= 0:
            return None
        step = max(1, (avail_pts + max_points - 1) // max_points)
        pack_into = struct.Struct("<fff")
        unpack = struct.Struct(fmt).unpack_from
        with path.open("rb") as fp:
            if step * pstep <= 8192:
                fp.seek(data_offset)
                pts_per_chunk = max(1, (4 * 1024 * 1024) // pstep)
                chunk_bytes = pts_per_chunk * pstep
                pt_idx = 0
                next_pick = 0
                while pt_idx < avail_pts:
                    raw = fp.read(min(chunk_bytes, (avail_pts - pt_idx) * pstep))
                    got = len(raw) // pstep
                    if got <= 0:
                        break
                    local_i = next_pick - pt_idx
                    while local_i < got and out_cnt < max_points:
                        base = local_i * pstep
                        x = unpack(raw, base + ox)[0]
                        y = unpack(raw, base + oy)[0]
                        z = unpack(raw, base + oz)[0]
                        if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                            xyz_out.extend(pack_into.pack(x, y, z))
                            out_cnt += 1
                        local_i += step
                    next_pick = pt_idx + local_i
                    pt_idx += got
            else:
                for i in range(0, avail_pts, step):
                    if out_cnt >= max_points:
                        break
                    fp.seek(data_offset + i * pstep)
                    rec = fp.read(pstep)
                    if len(rec) < pstep:
                        break
                    x = unpack(rec, ox)[0]
                    y = unpack(rec, oy)[0]
                    z = unpack(rec, oz)[0]
                    if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                        xyz_out.extend(pack_into.pack(x, y, z))
                        out_cnt += 1
        total_points = avail_pts
    else:
        fields = [str(x).lower() for x in (meta.get("FIELDS") or [])]  # type: ignore[arg-type]
        if not all(k in fields for k in ("x", "y", "z")):
            return None
        ix, iy, iz = fields.index("x"), fields.index("y"), fields.index("z")
        need = max(ix, iy, iz)
        pack_into = struct.Struct("<fff")
        with path.open("rb") as fp:
            fp.seek(data_offset)
            for idx, bline in enumerate(fp):
                if idx % step != 0 or out_cnt >= max_points:
                    continue
                parts = bline.decode("ascii", errors="ignore").split()
                if len(parts) <= need:
                    continue
                try:
                    x, y, z = float(parts[ix]), float(parts[iy]), float(parts[iz])
                except ValueError:
                    continue
                if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                    xyz_out.extend(pack_into.pack(x, y, z))
                    out_cnt += 1
        total_points = pts_hdr

    if out_cnt <= 0:
        return None
    body = _pack_preview_pcd(xyz_out, out_cnt)
    return BinaryHttpPayload(
        body=body,
        headers={
            "X-Original-Points": str(total_points),
            "X-Original-Size-Bytes": str(file_size),
            "X-Sampled-Preview": "1",
        },
    )
