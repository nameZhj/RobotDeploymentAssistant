# @file: src/ros_bridge/cas_map_engine.py
# @brief: Content-addressable Zstd-3/Gzip-3 deterministic map bundler, silent probe, and atomic chunk staging.
# @exports: sanitize_map_id, CasMapEngine

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import tarfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.ros_bridge.cas_bundle_codec import (
    build_canonical_tar as _build_canonical_tar,
    compress_tar as _compress_tar,
    decompress_tar as _decompress_tar,
    norm_hash as _norm_hash,
    sanitize_map_id,
    sha256_file as _sha256_file,
    supported_compressions as _supported_codecs,
)

_SAFE_EXTS = frozenset({".pcd", ".yaml", ".pgm", ".json"})
_STAGING_TTL_S = 1800.0


class CasMapEngine:
    """Manages <maps_dir>/.cas bundles, atomic chunk commits, silent hash probes, and Peer seeding."""

    def __init__(self, maps_dir: Path, robot_uuid_fn: Callable[[], str]) -> None:
        self.maps_dir = maps_dir
        self.cas_root = maps_dir / ".cas"
        self.staging_root = self.cas_root / ".staging"
        self._robot_uuid_fn = robot_uuid_fn
        self._lock = threading.RLock()

    def _map_dir(self, map_id: str) -> Path:
        return self.cas_root / sanitize_map_id(map_id)

    def _read_manifest(self, map_id: str) -> Optional[Dict[str, Any]]:
        mf = self._map_dir(map_id) / "manifest.json"
        if not mf.is_file():
            return None
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _cleanup_expired_staging(self) -> None:
        if not self.staging_root.is_dir():
            return
        now = time.time()
        for child in self.staging_root.iterdir():
            try:
                if child.is_dir() and (now - child.stat().st_mtime) > _STAGING_TTL_S:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError:
                pass

    def invalidate_map(self, map_id: str) -> None:
        with self._lock:
            shutil.rmtree(self._map_dir(map_id), ignore_errors=True)

    def supported_compressions(self) -> List[str]:
        return _supported_codecs()

    def ensure_bundle_for_pcd(
        self, map_id: str, pcd_path: Path, display_name: str = "", preferred_codec: str = "",
    ) -> Dict[str, Any]:
        """Build deterministic canonical bundle & manifest.json for a local .pcd map."""
        cid = sanitize_map_id(map_id)
        if not pcd_path.is_file():
            raise FileNotFoundError(f"地图文件不存在: {pcd_path}")
        pcd_sha = _sha256_file(pcd_path)
        with self._lock:
            mdir = self._map_dir(cid)
            bundle_path = mdir / "bundle.bin"
            existing = self._read_manifest(cid)
            if existing and bundle_path.is_file():
                f0 = (existing.get("files") or [{}])[0]
                codec_ok = (not preferred_codec) or existing.get("compression") == preferred_codec
                if codec_ok and f0.get("sha256") == pcd_sha and _norm_hash(existing.get("logical_hash", "")) and _norm_hash(existing.get("content_hash", "")) == _norm_hash(_sha256_file(bundle_path)):
                    return existing
            tar_bytes, files_meta, raw_size = _build_canonical_tar([(f"{cid}.pcd", pcd_path)])
            compressed, codec = _compress_tar(tar_bytes, preferred_codec=preferred_codec)
            chash = _norm_hash(hashlib.sha256(compressed).hexdigest())
            lhash = _norm_hash(hashlib.sha256(tar_bytes).hexdigest())
            manifest = {
                "map_id": cid, "display_name": display_name or cid, "content_hash": chash, "logical_hash": lhash,
                "bundle_size_bytes": len(compressed), "raw_size_bytes": raw_size, "compression": codec,
                "created_at_ms": int(time.time() * 1000), "origin_robot_uuid": self._robot_uuid_fn(),
                "pcd_path": str(pcd_path), "files": files_meta,
            }
            mdir.mkdir(parents=True, exist_ok=True)
            tmp_b, tmp_m = mdir / ".bundle.bin.tmp", mdir / ".manifest.json.tmp"
            tmp_b.write_bytes(compressed); tmp_b.replace(bundle_path)
            tmp_m.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_m.replace(mdir / "manifest.json")
            return manifest

    def ensure_bundle_async(self, map_id: str, pcd_path: Path, display_name: str = "") -> None:
        threading.Thread(target=self._safe_bundle, args=(map_id, pcd_path, display_name), daemon=True, name="CasBundle").start()

    def _safe_bundle(self, map_id: str, pcd_path: Path, display_name: str) -> None:
        try:
            self.ensure_bundle_for_pcd(map_id, pcd_path, display_name)
        except Exception:
            pass

    def index_discovered_pcds(self, discovered_maps: Optional[List[Dict[str, Any]]]) -> None:
        for item in discovered_maps or []:
            p = Path(str(item.get("path") or ""))
            raw_name = str(item.get("name") or p.stem).strip()
            if not p.is_file() or raw_name.lower() in ("map", "scans"):
                continue
            try:
                cid = sanitize_map_id(raw_name)
                if self._read_manifest(cid) is None:
                    self.ensure_bundle_for_pcd(cid, p, display_name=raw_name)
            except Exception:
                continue

    def list_inventory(self, discovered_maps: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        if discovered_maps:
            self.index_discovered_pcds(discovered_maps)
        if not self.cas_root.is_dir():
            return []
        rows: List[Dict[str, Any]] = []
        with self._lock:
            for d in sorted(self.cas_root.iterdir(), key=lambda x: x.name):
                if not d.is_dir() or d.name.startswith("."):
                    continue
                m = self._read_manifest(d.name)
                pcd_p = Path(str((m or {}).get("pcd_path") or (self.maps_dir / f"{d.name}.pcd")))
                if m and (d / "bundle.bin").is_file() and pcd_p.is_file():
                    rows.append(m)
        return rows

    def probe(self, map_id: str, expected_content_hash: str = "", discovered_maps: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        cid = sanitize_map_id(map_id)
        exp = _norm_hash(expected_content_hash)
        if self._read_manifest(cid) is None and discovered_maps:
            self.index_discovered_pcds([m for m in discovered_maps if str(m.get("name") or "").lower() == cid.lower()])
        with self._lock:
            mdir = self._map_dir(cid)
            mf = self._read_manifest(cid)
            bp = mdir / "bundle.bin"
            if mf is None:
                return {"ok": True, "map_id": cid, "status": "MISSING", "local_hash": "", "expected_hash": exp}
            pcd_p = Path(str(mf.get("pcd_path") or (self.maps_dir / f"{cid}.pcd")))
            files_meta = mf.get("files") if isinstance(mf.get("files"), list) else []
            pcd_meta = next((f for f in files_meta if isinstance(f, dict) and str(f.get("path") or "").lower().endswith(".pcd")), None)
            if not bp.is_file() or not pcd_p.is_file():
                return {"ok": True, "map_id": cid, "status": "CORRUPTED", "local_hash": "", "expected_hash": exp}
            if isinstance(pcd_meta, dict) and pcd_meta.get("size") is not None and pcd_p.stat().st_size != int(pcd_meta["size"]):
                return {"ok": True, "map_id": cid, "status": "CORRUPTED", "local_hash": "", "expected_hash": exp}
            actual = _norm_hash(_sha256_file(bp))
            recorded = _norm_hash(str(mf.get("content_hash") or ""))
            logical = _norm_hash(str(mf.get("logical_hash") or ""))
            if actual != recorded:
                return {"ok": True, "map_id": cid, "status": "CORRUPTED", "local_hash": actual, "expected_hash": exp}
            if exp and actual != exp and (not logical or logical != exp):
                return {"ok": True, "map_id": cid, "status": "HASH_MISMATCH", "local_hash": actual, "logical_hash": logical, "expected_hash": exp}
            return {"ok": True, "map_id": cid, "status": "MATCHED_EXACT", "local_hash": actual, "logical_hash": logical, "expected_hash": exp, "manifest": mf}

    def get_bundle_path(self, map_id: str, expected_hash: str = "") -> Optional[Path]:
        st = self.probe(map_id, expected_content_hash=expected_hash)
        if st["status"] != "MATCHED_EXACT":
            return None
        bp = self._map_dir(map_id) / "bundle.bin"
        return bp if bp.is_file() else None

    def write_chunk(self, transfer_id: str, offset: int, chunk: bytes) -> Dict[str, Any]:
        tid = sanitize_map_id(transfer_id)
        off = max(0, int(offset))
        with self._lock:
            self._cleanup_expired_staging()
            sdir = self.staging_root / tid
            sdir.mkdir(parents=True, exist_ok=True)
            part = sdir / "part.bin"
            mode = "r+b" if part.exists() else "wb"
            with part.open(mode) as fp:
                fp.seek(off)
                fp.write(chunk)
                fp.flush()
            size = part.stat().st_size
        return {"ok": True, "transfer_id": tid, "offset": off, "written": len(chunk), "next_offset": size}

    def commit_transfer(
        self, transfer_id: str, map_id: str, expected_content_hash: str,
        display_name: str = "", origin_robot_uuid: str = "",
    ) -> Tuple[int, Dict[str, Any]]:
        tid, cid = sanitize_map_id(transfer_id), sanitize_map_id(map_id)
        exp = _norm_hash(expected_content_hash)
        with self._lock:
            sdir = self.staging_root / tid
            part = sdir / "part.bin"
            if not part.is_file():
                return 404, {"ok": False, "code": "TRANSFER_NOT_FOUND", "message": f"未找到暂存传输 {tid}"}
            blob = part.read_bytes()
            actual = _norm_hash(hashlib.sha256(blob).hexdigest())
            if exp and actual != exp:
                shutil.rmtree(sdir, ignore_errors=True)
                return 409, {"ok": False, "code": "HASH_MISMATCH", "message": f"校验失败: 期望 {exp[:18]} 实际 {actual[:18]}"}
            try:
                tar_raw = _decompress_tar(blob)
            except Exception as ex:
                shutil.rmtree(sdir, ignore_errors=True)
                return 400, {"ok": False, "code": "CORRUPT_ARCHIVE", "message": f"解压校验失败: {ex}"}
            ext_dir = sdir / "extracted"
            ext_dir.mkdir(parents=True, exist_ok=True)
            files_meta: List[Dict[str, Any]] = []
            primary_pcd: Optional[Path] = None
            raw_size = 0
            try:
                with tarfile.open(fileobj=io.BytesIO(tar_raw), mode="r:") as tf:
                    for mem in tf.getmembers():
                        if not mem.isfile():
                            continue
                        rel = mem.name.lstrip("/")
                        if ".." in Path(rel).parts or Path(rel).suffix.lower() not in _SAFE_EXTS:
                            shutil.rmtree(sdir, ignore_errors=True)
                            return 400, {"ok": False, "code": "UNSAFE_ARCHIVE_ENTRY", "message": f"归档含非法条目: {mem.name}"}
                        extracted = tf.extractfile(mem)
                        if extracted is None:
                            continue
                        content = extracted.read()
                        raw_size += len(content)
                        out_p = ext_dir / Path(rel).name
                        out_p.write_bytes(content)
                        files_meta.append({"path": rel, "sha256": hashlib.sha256(content).hexdigest(), "size": len(content)})
                        if out_p.suffix.lower() == ".pcd" and primary_pcd is None:
                            primary_pcd = out_p
            except (tarfile.TarError, OSError, ValueError) as ex:
                shutil.rmtree(sdir, ignore_errors=True)
                return 400, {"ok": False, "code": "CORRUPT_ARCHIVE", "message": f"归档解包失败: {ex}"}
            if primary_pcd is None:
                shutil.rmtree(sdir, ignore_errors=True)
                return 400, {"ok": False, "code": "NO_PCD_IN_BUNDLE", "message": "地图归档中缺少 .pcd 点云文件"}
            self.maps_dir.mkdir(parents=True, exist_ok=True)
            dst_pcd = self.maps_dir / f"{cid}.pcd"
            tmp_pcd = self.maps_dir / f".{cid}.pcd.tmp"
            shutil.copy2(primary_pcd, tmp_pcd); tmp_pcd.replace(dst_pcd)
            mdir = self._map_dir(cid)
            mdir.mkdir(parents=True, exist_ok=True)
            codec = "zstd-3" if blob[:4] == b"\x28\xb5\x2f\xfd" else "gzip-3"
            lhash = _norm_hash(hashlib.sha256(tar_raw).hexdigest())
            manifest = {
                "map_id": cid, "display_name": display_name or cid, "content_hash": actual, "logical_hash": lhash,
                "bundle_size_bytes": len(blob), "raw_size_bytes": raw_size, "compression": codec,
                "created_at_ms": int(time.time() * 1000), "origin_robot_uuid": origin_robot_uuid or self._robot_uuid_fn(),
                "pcd_path": str(dst_pcd), "files": files_meta,
            }
            tmp_b, tmp_m = mdir / ".bundle.bin.tmp", mdir / ".manifest.json.tmp"
            part.replace(tmp_b); tmp_b.replace(mdir / "bundle.bin")
            tmp_m.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_m.replace(mdir / "manifest.json")
            shutil.rmtree(sdir, ignore_errors=True)
            return 200, {"ok": True, "code": "MAP_TRANSFER_COMMITTED", "map_id": cid, "content_hash": actual, "manifest": manifest, "message": f"地图 {cid} 校验并提交成功"}
