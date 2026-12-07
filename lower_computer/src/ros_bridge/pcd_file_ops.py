# @file: src/ros_bridge/pcd_file_ops.py
# @brief: Low-level PCD file hashing, atomic hardlink/copy, localization data dir resolution, and flush checks.
# @exports: sanitize_map_stem, generate_map_ts_uuid, ensure_unique_map_stem, file_sha256, link_or_copy_pcd, resolve_loc_data_dir, detach_hardlink_in_place, unlink_shared_primary_pcds, snapshot_primary_pcds, is_primary_pcd_fresh, wait_fresh_pcd_stable

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import time
from typing import Dict, Optional, Sequence, Tuple

_DEFAULT_LOC_DATA_DIRS: Tuple[str, ...] = (
    "/opt/vsis_nav/rootfs/zzm_ros/ws_loc/src/FAST_LIO_LOCALIZATION_HUMANOID/data",
    "/home/ubuntu/zzm_ros/ws_loc/src/FAST_LIO_LOCALIZATION_HUMANOID/data",
)
_DETACH_MARGIN_BYTES = 256 * 1024 * 1024
_B36_CHARS = "0123456789abcdefghijklmnopqrstuvwxyz"
_B36_MOD = 36 ** 6
_TS_UID_RE = re.compile(r"_[0-9a-z]{6}$")
_MAX_MAP_BASE_LEN = 57


def generate_map_ts_uuid(ts_sec: Optional[int] = None) -> str:
    """Encode Unix seconds modulo 36^6 into a fixed 6-char lowercase Base36 UUID."""
    val = (int(time.time()) if ts_sec is None else int(ts_sec)) % _B36_MOD
    chars = []
    for _ in range(6):
        val, rem = divmod(val, 36)
        chars.append(_B36_CHARS[rem])
    return "".join(reversed(chars))


def sanitize_map_stem(raw_name: str, default: str = "slam_scan") -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", Path(raw_name or default).name.replace(".pcd", ""))
    stem = re.sub(r"_+", "_", stem).strip("_")[:64].rstrip("_")
    return stem or default


def ensure_unique_map_stem(
    raw_name: str, search_dirs: Sequence[Path], reserved: Sequence[str] = (),
) -> str:
    """Return a CAS-safe stem with <=6-char second-level Base36 timestamp UUID without double-appending."""
    stem = sanitize_map_stem(raw_name)
    taken = {sanitize_map_stem(str(r)).lower() for r in reserved if str(r).strip()}
    for d in search_dirs:
        try:
            if d.exists() and d.is_dir():
                for fp in d.rglob("*.pcd"):
                    taken.add(fp.stem.lower())
        except OSError:
            continue
    if _TS_UID_RE.search(stem) and len(stem) <= 64 and stem.lower() not in taken:
        return stem
    base = stem[:-7] if _TS_UID_RE.search(stem) else stem
    base = (base[:_MAX_MAP_BASE_LEN].rstrip("_") or "slam_scan")
    ts = int(time.time())
    while f"{base}_{generate_map_ts_uuid(ts)}".lower() in taken:
        ts += 1
    return f"{base}_{generate_map_ts_uuid(ts)}"


def file_sha256(path: Path) -> str:
    size = path.stat().st_size
    h = hashlib.sha256()
    if size <= 64 * 1024 * 1024:
        with path.open("rb") as fp:
            while True:
                chunk = fp.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    win = 4 * 1024 * 1024
    h.update(str(size).encode("ascii"))
    with path.open("rb") as fp:
        for pos in (0, max(0, (size - win) // 2), max(0, size - win)):
            fp.seek(pos)
            h.update(fp.read(win))
    return f"fast:{h.hexdigest()}"


def link_or_copy_pcd(src: Path, dst: Path) -> None:
    """Zero-copy atomic hardlink on the same filesystem, falling back to shutil.copy2 across filesystems."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.resolve() == src.resolve():
        return
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    if tmp.exists():
        tmp.unlink()
    try:
        try:
            os.link(src, tmp)
        except OSError:
            shutil.copy2(src, tmp)
        tmp.replace(dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def resolve_loc_data_dir(search_dirs: Sequence[Path], fallback_dir: Path) -> Path:
    """Resolve the authoritative Open3D localization data directory holding map.pcd."""
    for d in search_dirs:
        if d.name.lower() == "data" and d.is_dir():
            return d
    for raw in _DEFAULT_LOC_DATA_DIRS:
        p = Path(raw)
        if p.is_dir():
            return p
    for d in search_dirs:
        if (d / "map.pcd").is_file():
            return d
    for d in search_dirs:
        if d.name.lower() == "pcd":
            cand = d.parent.parent / "data"
            if cand.is_dir():
                return cand
    return search_dirs[0] if search_dirs else fallback_dir


def detach_hardlink_in_place(path: Path) -> bool:
    """Replace a multi-linked file with an independent copy so in-place writes never clobber archives."""
    try:
        if not path.is_file():
            return False
        st = path.stat()
        if st.st_nlink <= 1:
            return False
        if shutil.disk_usage(path.parent).free < st.st_size + _DETACH_MARGIN_BYTES:
            return False
    except OSError:
        return False
    tmp = path.with_name(f".{path.name}.{os.getpid()}.detach.tmp")
    try:
        shutil.copy2(path, tmp)
        tmp.replace(path)
        return True
    except OSError:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return False


def _iter_primary_pcds(dirs: Sequence[Path]):
    for d in dirs:
        for nm in ("scans.pcd", "map.pcd"):
            yield d / nm


def unlink_shared_primary_pcds(dirs: Sequence[Path]) -> None:
    """Detach scans.pcd/map.pcd hardlinks before mapping without ever deleting data/map.pcd."""
    for p in _iter_primary_pcds(dirs):
        try:
            if not p.is_file() or p.stat().st_nlink <= 1:
                continue
            if p.name == "map.pcd":
                detach_hardlink_in_place(p)
            else:
                p.unlink()
        except OSError:
            pass


def snapshot_primary_pcds(dirs: Sequence[Path]) -> Dict[str, Tuple[int, int]]:
    snap: Dict[str, Tuple[int, int]] = {}
    for p in _iter_primary_pcds(dirs):
        try:
            if p.is_file():
                st = p.stat()
                snap[str(p)] = (st.st_size, st.st_mtime_ns)
        except OSError:
            pass
    return snap


def is_primary_pcd_fresh(path: Path, before_snap: Dict[str, Tuple[int, int]], started_wall: float) -> bool:
    """Return True when path is non-empty and was newly created or modified after started_wall."""
    try:
        if not path.is_file():
            return False
        st = path.stat()
        if st.st_size <= 0:
            return False
        prev = before_snap.get(str(path))
        return prev is None or (st.st_size, st.st_mtime_ns) != prev or (st.st_mtime >= started_wall - 2.0)
    except OSError:
        return False


def _is_valid_pcd_header(path: Path) -> bool:
    try:
        with path.open("rb") as fp:
            head = fp.read(1024).decode("ascii", errors="ignore").upper()
        return "FIELDS" in head and "POINTS" in head and "DATA" in head
    except OSError:
        return False


def _prefer_candidate(best: Optional[Tuple[int, int, Path]], cand_ns: int, cand_sz: int, p: Path) -> bool:
    if best is None:
        return True
    b_ns, b_sz, b_p = best
    if abs(cand_ns - b_ns) <= 2_000_000_000 and (p.name == "map.pcd") != (b_p.name == "map.pcd"):
        return p.name == "map.pcd"
    return (cand_ns, cand_sz) > (b_ns, b_sz)


def wait_fresh_pcd_stable(
    dirs: Sequence[Path], before_snap: Dict[str, Tuple[int, int]], started_wall: float, max_wait_s: float = 45.0,
) -> Optional[Path]:
    """Wait for a freshly written >0B scans.pcd/map.pcd to stabilize in size after finish-mapping."""
    deadline = time.monotonic() + max(1.0, float(max_wait_s))
    prev_sizes: Dict[str, int] = {}
    while True:
        best: Optional[Tuple[int, int, Path]] = None
        for p in _iter_primary_pcds(dirs):
            if not is_primary_pcd_fresh(p, before_snap, started_wall):
                continue
            try:
                st = p.stat()
                if _prefer_candidate(best, st.st_mtime_ns, st.st_size, p):
                    best = (st.st_mtime_ns, st.st_size, p)
            except OSError:
                continue
        if best is not None:
            key, sz, cand = str(best[2]), best[1], best[2]
            if prev_sizes.get(key) == sz and _is_valid_pcd_header(cand):
                return cand
            prev_sizes[key] = sz
        if time.monotonic() >= deadline:
            return best[2] if (best is not None and _is_valid_pcd_header(best[2])) else None
        time.sleep(1.2)
