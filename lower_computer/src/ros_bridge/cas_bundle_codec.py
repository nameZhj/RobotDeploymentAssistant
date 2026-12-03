# @file: src/ros_bridge/cas_bundle_codec.py
# @brief: Deterministic canonical tar/Zstd-3/Gzip-3 archive codec and safe map_id validator (Python 3.8).
# @exports: sanitize_map_id, supported_compressions, compress_tar, decompress_tar, norm_hash, sha256_file, build_canonical_tar

from __future__ import annotations

import gzip
import hashlib
import io
from pathlib import Path
import re
import tarfile
from typing import Any, Dict, List, Tuple

try:
    import zstandard as _zstd
except ImportError:
    _zstd = None

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def sanitize_map_id(raw: str) -> str:
    """Validate map_id / transfer_id strictly as [A-Za-z0-9_-]{1,64} without traversal."""
    s = str(raw or "").strip()
    if s.lower().endswith(".pcd"):
        s = s[:-4]
    if ".." in s or "/" in s or "\\" in s or not _ID_RE.match(s):
        raise ValueError(f"非法 map_id/transfer_id: {raw!r}")
    return s


def supported_compressions() -> List[str]:
    """Return supported deterministic archive codecs ordered by preference."""
    return ["zstd-3", "gzip-3"] if _zstd is not None else ["gzip-3"]


def compress_tar(tar_bytes: bytes, preferred_codec: str = "") -> Tuple[bytes, str]:
    """Compress canonical tar payload using Zstd-3 or negotiated Gzip-3 fallback."""
    if preferred_codec != "gzip-3" and _zstd is not None:
        return _zstd.ZstdCompressor(level=3).compress(tar_bytes), "zstd-3"
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=3, mtime=0) as gz:
        gz.write(tar_bytes)
    return buf.getvalue(), "gzip-3"


def decompress_tar(blob: bytes) -> bytes:
    """Decompress Zstd-3 or Gzip-3 archive blob back into tar bytes."""
    if blob[:4] == b"\x28\xb5\x2f\xfd":
        if _zstd is None:
            raise RuntimeError("收到 Zstd 归档但当前环境缺少 zstandard 解压库")
        return _zstd.ZstdDecompressor().decompress(blob)
    if blob[:2] == b"\x1f\x8b":
        return gzip.decompress(blob)
    raise ValueError("未知压缩归档格式（仅支持 zstd-3 / gzip-3）")


def norm_hash(val: str) -> str:
    s = str(val or "").strip().lower()
    if s.startswith("sha256:"):
        return s
    return f"sha256:{s}" if s else ""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_canonical_tar(pairs: List[Tuple[str, Path]]) -> Tuple[bytes, List[Dict[str, Any]], int]:
    """Build deterministic tar bytes with sorted paths, uid/gid=0, mode=0644, mtime=0."""
    buf = io.BytesIO()
    files_meta: List[Dict[str, Any]] = []
    raw_size = 0
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for arcname, src in sorted(pairs, key=lambda it: it[0]):
            data = src.read_bytes()
            raw_size += len(data)
            info = tarfile.TarInfo(name=arcname)
            info.size, info.mode, info.uid, info.gid, info.mtime = len(data), 0o644, 0, 0, 0
            info.uname = info.gname = ""
            tf.addfile(info, io.BytesIO(data))
            files_meta.append({"path": arcname, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
    return buf.getvalue(), files_meta, raw_size
