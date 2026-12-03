# @file: src/services/host_cas_map_store.py
# @brief: Upper-computer local content-addressable map repository (Zstd-3/Gzip-3, Range resume hydration, offline I/O).
# @exports: sanitize_map_id, HostCasMapStore, get_host_cas_map_store

from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import tarfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from src.core.paths import get_paths
from src.protocol.receipt_bus import get_receipt_bus

try:
    import zstandard as _zstd
except ImportError:
    _zstd = None

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_OPENER = build_opener(ProxyHandler({}))


def sanitize_map_id(raw: str) -> str:
    """Validate map_id strictly as [A-Za-z0-9_-]{1,64} without traversal."""
    s = str(raw or "").strip()
    if s.lower().endswith(".pcd"):
        s = s[:-4]
    if ".." in s or "/" in s or "\\" in s or not _ID_RE.match(s):
        raise ValueError(f"非法 map_id: {raw!r}")
    return s


def _norm_hash(val: str) -> str:
    s = str(val or "").strip().lower()
    if s.startswith("sha256:"):
        return s
    return f"sha256:{s}" if s else ""


def _sha256_bytes(blob: bytes) -> str:
    return _norm_hash(hashlib.sha256(blob).hexdigest())


def _compress_tar_bytes(tar_raw: bytes, preferred_codec: str = "") -> Tuple[bytes, str]:
    if preferred_codec != "gzip-3" and _zstd is not None:
        return _zstd.ZstdCompressor(level=3).compress(tar_raw), "zstd-3"
    gbuf = io.BytesIO()
    with gzip.GzipFile(fileobj=gbuf, mode="wb", compresslevel=3, mtime=0) as gz:
        gz.write(tar_raw)
    return gbuf.getvalue(), "gzip-3"


def _decompress_tar_bytes(blob: bytes) -> bytes:
    if blob[:4] == b"\x28\xb5\x2f\xfd":
        if _zstd is None:
            raise RuntimeError("宿主缺少 zstandard 无法解压 zstd-3 归档")
        return _zstd.ZstdDecompressor().decompress(blob)
    return gzip.decompress(blob)


def _compress_canonical_pcd(cid: str, pcd_path: Path, preferred_codec: str = "") -> Tuple[bytes, List[Dict[str, Any]], int, str, str]:
    data = pcd_path.read_bytes()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo(name=f"{cid}.pcd")
        info.size, info.mode, info.uid, info.gid, info.mtime = len(data), 0o644, 0, 0, 0
        info.uname = info.gname = ""
        tf.addfile(info, io.BytesIO(data))
    tar_raw = buf.getvalue()
    blob, codec = _compress_tar_bytes(tar_raw, preferred_codec=preferred_codec)
    files_meta = [{"path": f"{cid}.pcd", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}]
    return blob, files_meta, len(data), codec, _sha256_bytes(tar_raw)


class HostCasMapStore:
    """Local host CAS store providing hot caching, Range-resumed hydration from robots, and codec repacking."""

    def __init__(self, cas_dir: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._cas_dir = cas_dir

    def _root(self) -> Path:
        return self._cas_dir if self._cas_dir is not None else (get_paths().runtime_dir / "cas_maps")

    def _map_dir(self, map_id: str) -> Path:
        return self._root() / sanitize_map_id(map_id)

    def get_manifest(self, map_id: str) -> Optional[Dict[str, Any]]:
        mf = self._map_dir(map_id) / "manifest.json"
        if not mf.is_file():
            return None
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def get_bundle_path(self, map_id: str, expected_hash: str = "") -> Optional[Path]:
        cid = sanitize_map_id(map_id)
        exp = _norm_hash(expected_hash)
        with self._lock:
            mf = self.get_manifest(cid)
            bp = self._map_dir(cid) / "bundle.bin"
            if mf is None or not bp.is_file():
                return None
            actual = _sha256_bytes(bp.read_bytes())
            lhash = _norm_hash(str(mf.get("logical_hash") or ""))
            if actual != _norm_hash(str(mf.get("content_hash") or "")):
                return None
            if exp and actual != exp and (not lhash or lhash != exp):
                return None
            return bp

    def has_bundle(self, map_id: str, expected_hash: str = "") -> bool:
        return self.get_bundle_path(map_id, expected_hash=expected_hash) is not None

    def list_cached_maps(self) -> List[Dict[str, Any]]:
        root = self._root()
        if not root.is_dir():
            return []
        rows: List[Dict[str, Any]] = []
        with self._lock:
            for d in sorted(root.iterdir(), key=lambda x: x.name):
                if not d.is_dir() or d.name.startswith("."):
                    continue
                mf = self.get_manifest(d.name)
                if mf and (d / "bundle.bin").is_file():
                    rows.append(mf)
        return rows

    def _write_bundle_and_manifest(self, cid: str, blob: bytes, manifest: Dict[str, Any]) -> None:
        with self._lock:
            mdir = self._map_dir(cid)
            mdir.mkdir(parents=True, exist_ok=True)
            tb, tm = mdir / ".bundle.bin.tmp", mdir / ".manifest.json.tmp"
            tb.write_bytes(blob); tb.replace(mdir / "bundle.bin")
            tm.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            tm.replace(mdir / "manifest.json")

    def index_local_pcd(
        self, map_id: str, pcd_path: Path, display_name: str = "", origin_robot_uuid: str = "", preferred_codec: str = "",
    ) -> Dict[str, Any]:
        cid = sanitize_map_id(map_id)
        if not pcd_path.is_file():
            raise FileNotFoundError(f"本地地图文件不存在: {pcd_path}")
        blob, files_meta, raw_size, codec, lhash = _compress_canonical_pcd(cid, pcd_path, preferred_codec=preferred_codec)
        manifest = {
            "map_id": cid, "display_name": display_name or cid, "content_hash": _sha256_bytes(blob), "logical_hash": lhash,
            "bundle_size_bytes": len(blob), "raw_size_bytes": raw_size, "compression": codec,
            "created_at_ms": int(time.time() * 1000), "origin_robot_uuid": origin_robot_uuid,
            "pcd_path": str(pcd_path), "files": files_meta,
        }
        self._write_bundle_and_manifest(cid, blob, manifest)
        return manifest

    def resolve_bundle_for_codec(self, map_id: str, target_codec: str) -> Optional[Tuple[Path, str]]:
        """Return (bundle_path, content_hash) compatible with target_codec, repacking zstd-3 -> gzip-3 if needed."""
        cid = sanitize_map_id(map_id)
        with self._lock:
            bp = self.get_bundle_path(cid)
            mf = self.get_manifest(cid)
            if bp is None or mf is None:
                return None
            cur_codec = str(mf.get("compression") or "")
            if not target_codec or cur_codec == target_codec or target_codec != "gzip-3" or cur_codec == "gzip-3":
                return bp, str(mf.get("content_hash") or "")
            blob = bp.read_bytes()
            if blob[:4] != b"\x28\xb5\x2f\xfd" or _zstd is None:
                return bp, str(mf.get("content_hash") or "")
            tar_raw = _zstd.ZstdDecompressor().decompress(blob)
            gz_blob, _ = _compress_tar_bytes(tar_raw, preferred_codec="gzip-3")
            gz_hash = _sha256_bytes(gz_blob)
            gz_path = self._map_dir(cid) / "bundle.gzip-3.bin"
            tmp = self._map_dir(cid) / ".bundle.gzip-3.tmp"
            tmp.write_bytes(gz_blob); tmp.replace(gz_path)
            return gz_path, gz_hash

    def hydrate_from_robot(
        self, robot_ip: str, map_id: str, expected_hash: str = "", port: int = 8090,
        display_name: str = "", robot_id: str = "", timeout_s: float = 30.0,
    ) -> Dict[str, Any]:
        """Pull bundle from an online robot into host CAS cache with HTTP Range resume and SHA-256 verification."""
        cid, exp = sanitize_map_id(map_id), _norm_hash(expected_hash)
        url = f"http://{robot_ip}:{int(port)}/api/v1/maps/{cid}/bundle" + (f"?hash={exp}" if exp else "")
        buf = bytearray()
        for attempt in range(3):
            try:
                req = Request(url, method="GET")
                if len(buf) > 0:
                    req.add_header("Range", f"bytes={len(buf)}-")
                with _OPENER.open(req, timeout=timeout_s) as resp:
                    while chunk := resp.read(512 * 1024):
                        buf.extend(chunk)
                break
            except HTTPError as ex:
                if ex.code == 416 and len(buf) > 0:
                    break
                if attempt == 2:
                    raise
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(0.3 * (attempt + 1))

        blob = bytes(buf)
        actual = _sha256_bytes(blob)
        if exp and actual != exp:
            raise ValueError(f"回灌校验失败: 期望 {exp[:18]} 实际 {actual[:18]}")
        codec = "zstd-3" if blob[:4] == b"\x28\xb5\x2f\xfd" else "gzip-3"
        lhash = _sha256_bytes(_decompress_tar_bytes(blob))
        manifest = {
            "map_id": cid, "display_name": display_name or cid, "content_hash": actual, "logical_hash": lhash,
            "bundle_size_bytes": len(blob), "compression": codec,
            "created_at_ms": int(time.time() * 1000), "origin_robot_uuid": "",
        }
        self._write_bundle_and_manifest(cid, blob, manifest)
        get_receipt_bus().emit(
            robot_id=robot_id or "HOST", robot_ip=robot_ip, category="MAP", level="SUCCESS",
            code="MAP_HOST_HYDRATED", message=f"上位机已从 [{robot_id or robot_ip}] 回灌地图 {cid} 缓存 ({len(blob)}B)",
        )
        return manifest

    def export_bundle_archive(self, map_id: str, dest_path: Path) -> bool:
        bp = self.get_bundle_path(map_id)
        if bp is None:
            return False
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bp, dest_path)
        return True

    def import_bundle_archive(self, archive_path: Path, map_id: str, display_name: str = "") -> Dict[str, Any]:
        cid = sanitize_map_id(map_id)
        blob = archive_path.read_bytes()
        manifest = {
            "map_id": cid, "display_name": display_name or cid, "content_hash": _sha256_bytes(blob),
            "bundle_size_bytes": len(blob), "compression": "zstd-3" if blob[:4] == b"\x28\xb5\x2f\xfd" else "gzip-3",
            "created_at_ms": int(time.time() * 1000),
        }
        self._write_bundle_and_manifest(cid, blob, manifest)
        return manifest


_STORE_LOCK = threading.Lock()
_STORE: Optional[HostCasMapStore] = None


def get_host_cas_map_store() -> HostCasMapStore:
    """Return process-wide HostCasMapStore singleton."""
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = HostCasMapStore()
        return _STORE
