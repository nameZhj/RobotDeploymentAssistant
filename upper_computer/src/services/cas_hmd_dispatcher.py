# @file: src/services/cas_hmd_dispatcher.py
# @brief: Pure star Host-Hub CAS map distribution with weak-network adaptive chunk/concurrency & codec negotiation.
# @exports: CasHmdDispatcher, get_cas_hmd_dispatcher

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from src.network.fleet_selection_store import get_fleet_selection_store
from src.protocol.receipt_bus import get_receipt_bus
from src.services.host_cas_map_store import HostCasMapStore, get_host_cas_map_store, sanitize_map_id

_OPENER = build_opener(ProxyHandler({}))


def _http_json(
    method: str, url: str, body: Optional[Dict[str, Any]] = None, timeout_s: float = 8.0,
) -> Tuple[int, Dict[str, Any]]:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = Request(url, data=raw, method=method.upper())
    if raw is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with _OPENER.open(req, timeout=timeout_s) as resp:
            txt = resp.read().decode("utf-8", errors="ignore")
            return int(resp.status), (json.loads(txt) if txt.strip() else {})
    except HTTPError as ex:
        txt = ex.read().decode("utf-8", errors="ignore")
        try:
            data = json.loads(txt) if txt.strip() else {"ok": False, "message": txt}
        except ValueError:
            data = {"ok": False, "message": txt or f"HTTP {ex.code}"}
        return int(ex.code), data
    except Exception as ex:
        return 0, {"ok": False, "message": str(ex)}


def _upload_raw_chunk(ip: str, port: int, tid: str, offset: int, chunk: bytes, timeout_s: float = 12.0) -> Tuple[int, Dict[str, Any]]:
    req = Request(f"http://{ip}:{int(port)}/api/v1/maps/upload_chunk?transfer_id={tid}&offset={int(offset)}", data=chunk, method="POST")
    req.add_header("Content-Type", "application/octet-stream")
    try:
        with _OPENER.open(req, timeout=timeout_s) as resp:
            txt = resp.read().decode("utf-8", errors="ignore")
            return int(resp.status), (json.loads(txt) if txt.strip() else {})
    except Exception as ex:
        return (int(ex.code) if isinstance(ex, HTTPError) else 0), {"ok": False, "message": str(ex)}


def _adaptive_net_profile(max_rtt_ms: float, n_need: int, max_concurrency: int) -> Tuple[int, int, str]:
    """Select adaptive (concurrency_k, chunk_bytes, net_profile) from measured RTT (5G fast vs 2.4G fallback)."""
    cap = max(1, min(4, int(max_concurrency), max(1, n_need)))
    if max_rtt_ms < 30.0:
        return min(cap, 3), 512 * 1024, "PRIMARY_FAST"
    if max_rtt_ms <= 80.0:
        return min(cap, 2), 256 * 1024, "ADAPTIVE_MID"
    return 1, 128 * 1024, "FALLBACK_DEGRADED"


class CasHmdDispatcher:
    """Zero-hardware-assumption pure star Host-Hub CAS map distribution scheduler."""

    def __init__(self, cas_store: Optional[HostCasMapStore] = None) -> None:
        self.store = cas_store or get_host_cas_map_store()

    @staticmethod
    def _fleet_map(robots_override: Optional[List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
        rows = robots_override if robots_override is not None else get_fleet_selection_store().get_robots()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows or []:
            rid = str(r.get("id") or "").strip().upper()
            ip = str(r.get("ip") or "").strip()
            if rid and ip:
                out[rid] = {"id": rid, "ip": ip, "port": int(r.get("port") or 8090)}
        return out

    def discover_online_seeders(
        self, map_id: str, fleet: Dict[str, Dict[str, Any]], expected_hash: str = "",
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """Poll online robots over Host<->Robot HTTP (safe under AP Client Isolation) and rank by RTT."""
        cid = sanitize_map_id(map_id)

        def _query(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            t0 = time.monotonic()
            code, data = _http_json("GET", f"http://{item['ip']}:{item['port']}/api/v1/maps/inventory", timeout_s=3.5)
            rtt_ms = (time.monotonic() - t0) * 1000.0
            if code != 200 or not data.get("ok"):
                return None
            codecs = list(data.get("supported_compressions") or ["gzip-3"])
            for m in data.get("maps") or []:
                if str(m.get("map_id") or "").lower() == cid.lower():
                    mh = str(m.get("content_hash") or "").lower()
                    lh = str(m.get("logical_hash") or "").lower()
                    if not expected_hash or expected_hash.lower() in (mh, lh):
                        return {**item, "content_hash": mh, "logical_hash": lh, "rtt_ms": round(rtt_ms, 2), "codecs": codecs}
            return None

        if not fleet:
            return expected_hash, []
        with ThreadPoolExecutor(max_workers=min(32, len(fleet))) as pool:
            found = [x for x in pool.map(_query, fleet.values()) if x is not None]
        found.sort(key=lambda s: float(s.get("rtt_ms", 9999.0)))
        resolved_hash = found[0]["content_hash"] if found else expected_hash
        if resolved_hash:
            target_lh = (found[0].get("logical_hash") or "") if found else ""
            found = [s for s in found if str(s.get("content_hash", "")).lower() == resolved_hash.lower() or (target_lh and str(s.get("logical_hash", "")).lower() == target_lh)]
        return resolved_hash, found

    def _probe_targets(
        self, map_id: str, expected_hash: str, targets: List[Dict[str, Any]], emit_skip: bool = True,
    ) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, str], float, str]:
        skipped: List[str] = []
        need: List[Dict[str, Any]] = []
        probe_status: Dict[str, str] = {}
        rtts: List[float] = []
        codecs_list: List[List[str]] = []
        bus = get_receipt_bus()

        def _probe_one(tgt: Dict[str, Any]) -> Tuple[Dict[str, Any], int, Dict[str, Any], float]:
            t0 = time.monotonic()
            c, d = _http_json("POST", f"http://{tgt['ip']}:{tgt['port']}/api/v1/maps/probe", {"map_id": map_id, "expected_content_hash": expected_hash}, timeout_s=3.5)
            return tgt, c, d, (time.monotonic() - t0) * 1000.0

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(targets)))) as pool:
            for tgt, code, data, rtt_ms in pool.map(_probe_one, targets):
                rid = tgt["id"]
                st = str(data.get("status") or ("OFFLINE" if code == 0 else "ERROR"))
                probe_status[rid] = st
                if code == 200:
                    rtts.append(rtt_ms)
                    codecs_list.append(list(data.get("supported_compressions") or ["gzip-3"]))
                if code == 200 and st == "MATCHED_EXACT":
                    skipped.append(rid)
                    if emit_skip:
                        bus.emit(robot_id=rid, robot_ip=tgt["ip"], category="MAP", level="SUCCESS", code="CHECKSUM_MATCHED_SKIP", message=f"[{rid}] 地图 {map_id} 哈希一致，静默跳过 (0 B)")
                else:
                    need.append(tgt)
        neg_codec = "zstd-3" if (codecs_list and all("zstd-3" in cs for cs in codecs_list)) else "gzip-3"
        return skipped, need, probe_status, max(rtts, default=15.0), neg_codec

    def _push_bundle_chunked(
        self, tgt: Dict[str, Any], map_id: str, expected_hash: str, bundle_path: Path, display_name: str, chunk_size: int,
    ) -> Dict[str, Any]:
        rid, ip, port = tgt["id"], tgt["ip"], tgt["port"]
        blob = bundle_path.read_bytes()
        total = len(blob)
        tid = f"up_{map_id}_{rid}_{int(time.time() * 1000) % 100000}"
        bus = get_receipt_bus()
        offset, next_pct, cur_chunk = 0, 25, max(64 * 1024, int(chunk_size))
        for attempt in range(3):
            ok_up = True
            while offset < total:
                chunk = blob[offset: offset + cur_chunk]
                c, d = _upload_raw_chunk(ip, port, tid, offset, chunk)
                if c == 200 and d.get("ok"):
                    offset = int(d.get("next_offset") or (offset + len(chunk)))
                    pct = int((offset * 100) / max(1, total))
                    if pct >= next_pct and pct < 100:
                        bus.emit(robot_id=rid, robot_ip=ip, category="MAP", level="INFO", code="MAP_CHUNK_PROGRESS", message=f"[{rid}] 分块上传 {map_id} {pct}%", progress=pct)
                        next_pct += 25
                else:
                    ok_up = False
                    if attempt == 2:
                        msg = f"[{rid}] 分块上传失败: {d.get('message', c)}"
                        bus.emit(robot_id=rid, robot_ip=ip, category="MAP", level="ERROR", code="MAP_TRANSFER_FAILED", message=msg)
                        return {"robot_id": rid, "ok": False, "message": msg}
                    cur_chunk = max(64 * 1024, cur_chunk // 2)
                    time.sleep(0.3 if attempt == 0 else 0.8)
                    break
            if ok_up:
                break

        cc, cd = _http_json(
            "POST", f"http://{ip}:{port}/api/v1/maps/commit",
            {"transfer_id": tid, "map_id": map_id, "expected_content_hash": expected_hash, "display_name": display_name},
            timeout_s=20.0,
        )
        ok_commit = cc == 200 and bool(cd.get("ok"))
        bus.emit(
            robot_id=rid, robot_ip=ip, category="MAP", level="SUCCESS" if ok_commit else "ERROR",
            code="MAP_TRANSFER_COMMITTED" if ok_commit else "MAP_COMMIT_FAILED",
            message=str(cd.get("message") or (f"[{rid}] 地图 {map_id} 提交成功" if ok_commit else f"[{rid}] 提交失败")),
        )
        return {"robot_id": rid, "ok": ok_commit, "message": cd.get("message", "")}

    def distribute(
        self, map_id: str, target_robot_ids: List[str], *, expected_hash: str = "", display_name: str = "",
        local_pcd_path: Optional[Path] = None, host_network_mode: str = "",
        max_concurrency: int = 3, robots_override: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Execute zero-hardware-assumption pure star Host-Hub CAS distribution across target robots."""
        _unused_mode = host_network_mode
        t0, cid, bus = time.monotonic(), sanitize_map_id(map_id), get_receipt_bus()
        fleet = self._fleet_map(robots_override)
        wanted = [str(x or "").strip().upper() for x in (target_robot_ids or []) if str(x or "").strip() and str(x).upper() != "ALL"]
        targets = [fleet[r] for r in wanted if r in fleet] if wanted else list(fleet.values())
        if not targets:
            return {"ok": False, "tier": "NO_TARGETS", "code": "NO_TARGETS", "skipped": [], "succeeded": [], "failed": [], "message": "未找到可下发的在线目标机器人"}

        # First probe targets to inspect capabilities + RTT even if expected_hash is empty
        _, _, _, max_rtt_ms, neg_codec = self._probe_targets(cid, expected_hash, targets, emit_skip=False)

        if local_pcd_path is not None and local_pcd_path.is_file() and not self.store.has_bundle(cid, expected_hash):
            mf = self.store.index_local_pcd(cid, local_pcd_path, display_name=display_name or cid, preferred_codec=neg_codec)
            expected_hash = expected_hash or str(mf.get("content_hash") or "")

        hydrated = False
        host_bundle = self.store.get_bundle_path(cid, expected_hash=expected_hash) if expected_hash else None
        if host_bundle is None and (host_mf := self.store.get_manifest(cid)) and not expected_hash:
            expected_hash = str(host_mf.get("content_hash") or "")
            host_bundle = self.store.get_bundle_path(cid, expected_hash=expected_hash)

        if host_bundle is None:
            expected_hash, seeders = self.discover_online_seeders(cid, fleet, expected_hash=expected_hash)
            if not seeders:
                msg = f"全网无 [{cid}] 可用地图源，请开机任意持图机或从本地导入"
                bus.emit(robot_id="FLEET", category="MAP", level="ERROR", code="MAP_SOURCE_UNAVAILABLE", message=msg)
                return {"ok": False, "tier": "NO_SOURCE", "code": "MAP_SOURCE_UNAVAILABLE", "skipped": [], "succeeded": [], "failed": [t["id"] for t in targets], "message": msg}
            seeder = seeders[0]
            self.store.hydrate_from_robot(seeder["ip"], cid, expected_hash=expected_hash, port=seeder["port"], display_name=display_name or cid, robot_id=seeder["id"])
            hydrated = True

        resolved = self.store.resolve_bundle_for_codec(cid, neg_codec)
        if resolved is None:
            return {"ok": False, "tier": "NO_SOURCE", "code": "MAP_SOURCE_UNAVAILABLE", "skipped": [], "succeeded": [], "failed": [t["id"] for t in targets], "message": "宿主 CAS 缓存读取失败"}
        send_bundle, send_hash = resolved
        logical_hash = str((self.store.get_manifest(cid) or {}).get("logical_hash") or "")

        skipped, need, probe_status, max_rtt_ms, _ = self._probe_targets(cid, logical_hash or send_hash, targets, emit_skip=True)
        if not need:
            ms = int((time.monotonic() - t0) * 1000)
            msg = f"全员哈希一致（{len(skipped)} 台静默跳过）"
            bus.emit(robot_id="FLEET", category="MAP", level="SUCCESS", code="MAP_DISTRIBUTE_SUMMARY", message=msg)
            return {"ok": True, "tier": "SKIP_ALL", "expected_hash": send_hash, "logical_hash": logical_hash, "skipped": skipped, "succeeded": [], "failed": [], "probe_status": probe_status, "elapsed_ms": ms, "message": msg}

        tier = "HOST_HYDRATE_AND_FANOUT" if hydrated else "HOST_CACHE_FANOUT"
        k_pool, chunk_bytes, net_profile = _adaptive_net_profile(max_rtt_ms, len(need), max_concurrency)
        with ThreadPoolExecutor(max_workers=k_pool) as pool:
            outcomes = list(pool.map(lambda tg: self._push_bundle_chunked(tg, cid, send_hash, send_bundle, display_name or cid, chunk_bytes), need))

        succeeded = [o["robot_id"] for o in outcomes if o.get("ok")]
        failed = [o["robot_id"] for o in outcomes if not o.get("ok")]
        ms = int((time.monotonic() - t0) * 1000)
        summary = f"分发完成 [{tier} · {net_profile} · {neg_codec} · K={k_pool}]：跳过 {len(skipped)} 台，成功 {len(succeeded)} 台，失败 {len(failed)} 台 ({ms}ms)"
        bus.emit(robot_id="FLEET", category="MAP", level="SUCCESS" if not failed else "WARN", code="MAP_DISTRIBUTE_SUMMARY", message=summary)
        return {
            "ok": len(failed) == 0, "tier": tier, "net_profile": net_profile, "codec": neg_codec, "k_pool": k_pool,
            "expected_hash": send_hash, "logical_hash": logical_hash, "skipped": skipped, "succeeded": succeeded, "failed": failed,
            "probe_status": probe_status, "elapsed_ms": ms, "message": summary,
        }


_DISP_LOCK = threading.Lock()
_DISP: Optional[CasHmdDispatcher] = None


def get_cas_hmd_dispatcher() -> CasHmdDispatcher:
    """Return process-wide CasHmdDispatcher singleton."""
    global _DISP
    with _DISP_LOCK:
        if _DISP is None:
            _DISP = CasHmdDispatcher()
        return _DISP
