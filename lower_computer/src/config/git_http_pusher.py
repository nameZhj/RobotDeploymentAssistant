# @file: src/config/git_http_pusher.py
# @brief: Pure-Python stdlib Git Smart HTTP (upload-pack/receive-pack) file pusher for lower-computer Gogs/Gitea uploads.
# @exports: push_file_via_git_http

from __future__ import annotations

import base64
import hashlib
import struct
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request
import zlib

_ZERO_SHA = "0" * 40


def _git_sha1(obj_type: int, raw: bytes) -> bytes:
    tname = {1: b"commit", 2: b"tree", 3: b"blob", 4: b"tag"}[obj_type]
    return hashlib.sha1(tname + b" " + str(len(raw)).encode("ascii") + b"\x00" + raw).digest()


def _pkt(data: bytes) -> bytes:
    return f"{len(data) + 4:04x}".encode("ascii") + data


def _parse_pkt_lines(raw: bytes) -> List[Optional[bytes]]:
    out: List[Optional[bytes]] = []
    pos, n = 0, len(raw)
    while pos + 4 <= n:
        hdr = raw[pos : pos + 4]
        try:
            ln = int(hdr, 16)
        except ValueError:
            break
        pos += 4
        if ln == 0:
            out.append(None)
            continue
        if ln < 4 or pos + ln - 4 > n:
            break
        out.append(raw[pos : pos + ln - 4])
        pos += ln - 4
    return out


def _apply_delta(base: bytes, delta: bytes) -> bytes:
    pos, dlen = 0, len(delta)
    for _ in range(2):
        while pos < dlen:
            b = delta[pos]; pos += 1
            if not (b & 0x80):
                break
    out = bytearray()
    while pos < dlen:
        cmd = delta[pos]; pos += 1
        if cmd & 0x80:
            off, sz = 0, 0
            for i in range(4):
                if cmd & (1 << i):
                    off |= delta[pos] << (8 * i); pos += 1
            for i in range(3):
                if cmd & (1 << (4 + i)):
                    sz |= delta[pos] << (8 * i); pos += 1
            if sz == 0:
                sz = 0x10000
            out.extend(base[off : off + sz])
        elif cmd > 0:
            out.extend(delta[pos : pos + cmd]); pos += cmd
    return bytes(out)


def _unpack_packfile(raw: bytes) -> Dict[bytes, Tuple[int, bytes]]:
    if len(raw) < 12 or raw[:4] != b"PACK":
        return {}
    n_objs = struct.unpack(">I", raw[8:12])[0]
    pos, rlen = 12, len(raw)
    by_offset: Dict[int, Tuple[int, bytes]] = {}
    by_sha: Dict[bytes, Tuple[int, bytes]] = {}
    pending_ref: List[Tuple[bytes, bytes]] = []
    for _ in range(n_objs):
        if pos >= rlen:
            break
        obj_start = pos
        c = raw[pos]; pos += 1
        otype, size, shift = (c >> 4) & 7, c & 0x0F, 4
        while c & 0x80:
            c = raw[pos]; pos += 1
            size |= (c & 0x7F) << shift; shift += 7
        base_ofs_back, base_ref = 0, b""
        if otype == 6:
            c = raw[pos]; pos += 1
            base_ofs_back = c & 0x7F
            while c & 0x80:
                c = raw[pos]; pos += 1
                base_ofs_back = ((base_ofs_back + 1) << 7) | (c & 0x7F)
        elif otype == 7:
            base_ref = raw[pos : pos + 20]; pos += 20
        dz = zlib.decompressobj()
        data = dz.decompress(raw[pos:]) + dz.flush()
        pos = rlen - len(dz.unused_data)
        if otype in (1, 2, 3, 4):
            sha = _git_sha1(otype, data)
            by_offset[obj_start] = by_sha[sha] = (otype, data)
        elif otype == 6:
            bt, bd = by_offset[obj_start - base_ofs_back]
            res = _apply_delta(bd, data)
            sha = _git_sha1(bt, res)
            by_offset[obj_start] = by_sha[sha] = (bt, res)
        elif otype == 7:
            if base_ref in by_sha:
                bt, bd = by_sha[base_ref]
                res = _apply_delta(bd, data)
                sha = _git_sha1(bt, res)
                by_offset[obj_start] = by_sha[sha] = (bt, res)
            else:
                pending_ref.append((base_ref, data))
    for _pass in range(4):
        if not pending_ref:
            break
        rem: List[Tuple[bytes, bytes]] = []
        for bref, dbytes in pending_ref:
            if bref in by_sha:
                bt, bd = by_sha[bref]
                res = _apply_delta(bd, dbytes)
                by_sha[_git_sha1(bt, res)] = (bt, res)
            else:
                rem.append((bref, dbytes))
        pending_ref = rem
    return by_sha


def _build_pack(items: List[Tuple[int, bytes]]) -> bytes:
    buf = bytearray(b"PACK")
    buf.extend(struct.pack(">II", 2, len(items)))
    for otype, raw in items:
        sz = len(raw)
        b = (otype << 4) | (sz & 0x0F)
        sz >>= 4
        while sz:
            buf.append(b | 0x80)
            b = sz & 0x7F
            sz >>= 7
        buf.append(b)
        buf.extend(zlib.compress(raw))
    buf.extend(hashlib.sha1(buf).digest())
    return bytes(buf)


def _parse_tree(raw: bytes) -> Dict[str, Tuple[bytes, bytes]]:
    entries: Dict[str, Tuple[bytes, bytes]] = {}
    pos, n = 0, len(raw)
    while pos < n:
        sp = raw.find(b" ", pos)
        nul = raw.find(b"\x00", sp + 1)
        if sp < 0 or nul < 0 or nul + 21 > n:
            break
        mode = raw[pos:sp].lstrip(b"0") or b"0"
        name = raw[sp + 1 : nul].decode("utf-8", errors="replace")
        entries[name] = (mode, raw[nul + 1 : nul + 21])
        pos = nul + 21
    return entries


def _upsert_tree(
    objs: Dict[bytes, Tuple[int, bytes]],
    tree_sha20: Optional[bytes],
    parts: List[str],
    blob_sha20: bytes,
    new_trees: List[Tuple[int, bytes]],
) -> bytes:
    entries: Dict[str, Tuple[bytes, bytes]] = {}
    if tree_sha20 is not None and tree_sha20 in objs and objs[tree_sha20][0] == 2:
        entries = _parse_tree(objs[tree_sha20][1])
    head = parts[0]
    if len(parts) == 1:
        entries[head] = (b"100644", blob_sha20)
    else:
        sub_sha = entries[head][1] if (head in entries and entries[head][0] == b"40000") else None
        entries[head] = (b"40000", _upsert_tree(objs, sub_sha, parts[1:], blob_sha20, new_trees))
    raw_tree = bytearray()
    for name in sorted(entries, key=lambda nm: nm.encode("utf-8") + (b"/" if entries[nm][0] == b"40000" else b"")):
        mode, sha20 = entries[name]
        raw_tree.extend(mode + b" " + name.encode("utf-8") + b"\x00" + sha20)
    tree_bytes = bytes(raw_tree)
    new_sha = _git_sha1(2, tree_bytes)
    new_trees.append((2, tree_bytes))
    return new_sha


def _http_call(url: str, auth_hdr: str, body: Optional[bytes] = None, ctype: str = "", accept: str = "", timeout_s: float = 10.0) -> Tuple[int, bytes, str]:
    headers: Dict[str, str] = {"Authorization": auth_hdr, "User-Agent": "git/2.40.0"}
    if ctype:
        headers["Content-Type"] = ctype
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read(), ""
    except urllib.error.HTTPError as ex:
        raw = ex.read() if ex.fp is not None else b""
        return int(ex.code), raw, raw.decode("utf-8", errors="ignore")[:180] or f"HTTP {ex.code}"
    except Exception as ex:
        return 0, b"", str(ex)[:180]


def _extract_pack_from_upload_pack(raw: bytes) -> bytes:
    if raw.startswith(b"PACK"):
        return raw
    pack_chunks: List[bytes] = []
    for pkt in _parse_pkt_lines(raw):
        if pkt and pkt[0] == 1:
            pack_chunks.append(pkt[1:])
    joined = b"".join(pack_chunks)
    if joined.startswith(b"PACK"):
        return joined
    idx = raw.find(b"PACK")
    return raw[idx:] if idx >= 0 else b""


def push_file_via_git_http(
    clone_url: str, username: str, token: str, branch: str,
    repo_path: str, content: str, commit_message: str, timeout_s: float = 10.0,
) -> Tuple[bool, str]:
    """Commit and push a single UTF-8 file directly over Git Smart HTTP without local git CLI."""
    base_git = clone_url.strip().rstrip("/")
    if not base_git.endswith(".git"):
        base_git = f"{base_git}.git"
    web_base = base_git[:-4]
    parts = [p for p in repo_path.strip().lstrip("/").split("/") if p]
    if not parts:
        return False, "上传路径为空"
    auth_hdr = "Basic " + base64.b64encode(f"{username.strip()}:{token.strip()}".encode("utf-8")).decode("ascii")
    target_ref = f"refs/heads/{branch}"
    blob_raw = content.encode("utf-8")
    blob_sha20 = _git_sha1(3, blob_raw)

    for attempt in range(2):
        st, refs_raw, err = _http_call(f"{base_git}/info/refs?service=git-receive-pack", auth_hdr, timeout_s=timeout_s)
        if st != 200:
            return False, f"Git 仓库探测失败 (HTTP {st}): {err}"
        old_sha = _ZERO_SHA
        for pkt in _parse_pkt_lines(refs_raw):
            if not pkt or pkt.startswith(b"#"):
                continue
            line = pkt.split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
            if " " in line:
                sha_p, ref_p = line.split(" ", 1)
                if len(sha_p) == 40 and ref_p == target_ref:
                    old_sha = sha_p
                    break

        objs: Dict[bytes, Tuple[int, bytes]] = {}
        root_tree_sha20: Optional[bytes] = None
        if old_sha != _ZERO_SHA:
            up_req = _pkt(f"want {old_sha} side-band-64k ofs-delta\n".encode("ascii")) + _pkt(b"deepen 1\n") + b"0000" + _pkt(b"done\n")
            st_u, raw_u, err_u = _http_call(f"{base_git}/git-upload-pack", auth_hdr, up_req, "application/x-git-upload-pack-request", "application/x-git-upload-pack-result", timeout_s=timeout_s)
            if st_u != 200:
                return False, f"拉取当前目录树失败 (HTTP {st_u}): {err_u}"
            objs = _unpack_packfile(_extract_pack_from_upload_pack(raw_u))
            c_ent = objs.get(bytes.fromhex(old_sha))
            if c_ent is None or c_ent[0] != 1:
                return False, f"未在提交对象中找到基线 Commit {old_sha[:8]}"
            for ln in c_ent[1].decode("utf-8", errors="ignore").splitlines():
                if ln.startswith("tree "):
                    root_tree_sha20 = bytes.fromhex(ln[5:45].strip())
                    break

        new_trees: List[Tuple[int, bytes]] = []
        new_root = _upsert_tree(objs, root_tree_sha20, parts, blob_sha20, new_trees)
        ts = int(time.time())
        c_lines = [f"tree {new_root.hex()}"] + ([f"parent {old_sha}"] if old_sha != _ZERO_SHA else [])
        c_lines += [f"author RobotLogBot <logbot@local> {ts} +0800", f"committer RobotLogBot <logbot@local> {ts} +0800"]
        commit_raw = ("\n".join(c_lines) + "\n\n" + (commit_message.strip()[:120] or "log upload") + "\n").encode("utf-8")
        new_commit_hex = _git_sha1(1, commit_raw).hex()
        pack_bytes = _build_pack([(3, blob_raw), *new_trees, (1, commit_raw)])

        rcv_req = _pkt(f"{old_sha} {new_commit_hex} {target_ref}\x00report-status\n".encode("utf-8")) + b"0000" + pack_bytes
        st_p, raw_p, err_p = _http_call(f"{base_git}/git-receive-pack", auth_hdr, rcv_req, "application/x-git-receive-pack-request", "application/x-git-receive-pack-result", timeout_s=timeout_s)
        if st_p != 200:
            return False, f"推送日志失败 (HTTP {st_p}): {err_p}"
        status_lines = [
            pkt.lstrip(b"\x01\x02\x03").decode("utf-8", errors="ignore").strip()
            for pkt in _parse_pkt_lines(raw_p) if pkt
        ]
        if any(ln == f"ok {target_ref}" for ln in status_lines) and not any(ln.startswith("ng ") for ln in status_lines):
            return True, f"{web_base}/src/{branch}/{'/'.join(parts)}"
        joined = "; ".join(status_lines) or raw_p.decode("utf-8", errors="ignore")[:180]
        if "non-fast-forward" in joined.lower() and attempt == 0:
            continue
        return False, f"推送未受理: {joined}"
    return False, "推送重试后仍存在并发冲突"
