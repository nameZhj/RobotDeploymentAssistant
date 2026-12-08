# @file: src/ui/home/log_parser_diag.py
# @brief: ANSI stripping, 4-format timestamp parsing, level classification, HTML formatting, and diagnostic alert models.
# @exports: strip_ansi_codes, parse_log_timestamp, parse_log_entries, render_logs_html, build_diag_alert_model, build_export_filename

from __future__ import annotations

from datetime import datetime
from html import escape
import re
from typing import Any, Dict, List, Optional, Tuple

_ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
_ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s+(.*)$")
_ISO_FRAC_RE = re.compile(r"\.(\d+)")
_DT_RE = re.compile(r"^\[?(\d{4}-\d{2}-\d{2}[ T](\d{2}:\d{2}:\d{2})(?:[,\.]\d{1,6})?)\]?\s*(.*)$")
_DMESG_RE = re.compile(r"^\[([A-Za-z]{3}\s+[A-Za-z]{3}\s+\d+\s+(\d{2}:\d{2}:\d{2})\s+\d{4})\]\s*(.*)$")
_TIME_RE = re.compile(r"^\[?(\d{2}:\d{2}:\d{2}(?:[,\.]\d{1,3})?)\]?\s+(.*)$")

_LEVEL_COLORS = {
    "error": "#f87171",
    "success": "#34d399",
    "warn": "#fbbf24",
    "info": "#38bdf8",
    "plain": "#cbd5e1",
}


def strip_ansi_codes(text: str) -> str:
    """Remove terminal ANSI escape sequences from log lines."""
    return _ANSI_RE.sub("", text or "")


def parse_log_timestamp(line: str, fallback_time: str, fallback_full: str) -> Tuple[str, str, str]:
    """Parse Docker ISO-8601, standard datetime, dmesg -T, or [HH:MM:SS] timestamps."""
    if m := _ISO_RE.match(line):
        raw_iso, clean = m.group(1), m.group(2)
        try:
            norm = _ISO_FRAC_RE.sub(lambda gm: f".{gm.group(1)[:6]}", raw_iso)
            if norm.endswith("Z"):
                norm = norm[:-1] + "+00:00"
            dt = datetime.fromisoformat(norm)
            if dt.tzinfo is not None:
                dt = dt.astimezone()
            return dt.strftime("%H:%M:%S"), dt.strftime("%Y-%m-%d %H:%M:%S"), clean
        except ValueError:
            pass
    if m := _DT_RE.match(line):
        return m.group(2), m.group(1), m.group(3)
    if m := _DMESG_RE.match(line):
        return m.group(2), m.group(1), m.group(3)
    if m := _TIME_RE.match(line):
        t = re.split(r"[,\.]", m.group(1))[0]
        full = f"{fallback_full.split(' ')[0]} {t}" if fallback_full else t
        return t, full, m.group(2)
    return fallback_time, fallback_full, line


def _classify_line(clean_line: str) -> str:
    low = clean_line.lower()
    if "[offline]" in low or "未运行" in low or "not running" in low:
        return "error"
    if any(k in low for k in ("[ready]", "加载完成", "[success]", "[ok]", "signature verify success")):
        return "success"
    if any(k in low for k in ("[error]", "error", "failed", "mismatch", "segmentation fault")):
        return "error"
    if any(k in low for k in ("[warning]", "warn", "[skip]", "[日志文件不存在]", "no such file")):
        return "warn"
    if any(k in low for k in ("[info]", "[step]", "[tx]", "[rx]", "[config]", "[dds]")):
        return "info"
    return "plain"


def parse_log_entries(raw_text: str, keyword: str = "", now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Strip ANSI codes, apply case-insensitive filter, and classify log entries."""
    clean_text = strip_ansi_codes(raw_text)
    filt = (keyword or "").strip().lower()
    dt = now or datetime.now()
    fb_time = dt.strftime("%H:%M:%S")
    fb_full = dt.strftime("%Y-%m-%d %H:%M:%S")
    entries: List[Dict[str, Any]] = []
    for line in clean_text.split("\n"):
        if not line.strip():
            if not filt:
                entries.append({"kind": "blank", "text": "", "time": "", "full_date": "", "level": "plain"})
            continue
        if filt and filt not in line.lower():
            continue
        if (line.startswith("===") and line.endswith("===")) or line.startswith("========================================="):
            entries.append({"kind": "section", "text": line, "time": "", "full_date": "", "level": "info"})
            continue
        ts, full, clean = parse_log_timestamp(line, fb_time, fb_full)
        entries.append({"kind": "line", "text": clean, "time": ts, "full_date": full, "level": _classify_line(clean)})
    return entries


def render_logs_html(entries: List[Dict[str, Any]], show_timestamps: bool = True) -> str:
    """Render parsed entries into dark monospace HTML matching #log-console-content."""
    if not entries:
        return "<div style='color:#64748b;padding:8px;'>（无匹配日志内容）</div>"
    chunks: List[str] = []
    for e in entries:
        kind = e.get("kind")
        if kind == "blank":
            chunks.append("<div>&nbsp;</div>")
        elif kind == "section":
            chunks.append(f"<div style='color:#38bdf8;font-weight:700;padding:4px 0;border-bottom:1px solid #1e293b;'>{escape(e['text'])}</div>")
        else:
            col = _LEVEL_COLORS.get(e.get("level", "plain"), "#cbd5e1")
            ts_html = f"<span style='color:#64748b;' title='{escape(e['full_date'])}'>[{escape(e['time'])}]</span> " if show_timestamps else ""
            chunks.append(f"<div style='color:{col};'>{ts_html}{escape(e['text'])}</div>")
    return "".join(chunks)


def build_diag_alert_model(diagnostics: Any) -> List[Dict[str, Any]]:
    """Normalize backend diagnostics list into renderable card dicts."""
    if not isinstance(diagnostics, list):
        return []
    out: List[Dict[str, Any]] = []
    for d in diagnostics:
        if not isinstance(d, dict):
            continue
        title = str(d.get("title") or "异常告警")
        desc = str(d.get("description") or "")
        matched = str(d.get("matched_text") or "")
        fix_title = str(d.get("fix_title") or "立即修复")
        out.append({
            "title": title,
            "description": desc,
            "matched_text": matched,
            "fix_action": str(d.get("fix_action") or ""),
            "fix_title": fix_title,
            "severity": "danger" if d.get("severity") == "danger" else "warning",
            "copy_text": f"【{title}】\n描述: {desc}\n特征: {matched}\n建议: {fix_title}",
        })
    return out


def build_export_filename(log_type: str, now: Optional[datetime] = None) -> str:
    """Build export filename matching `robot_log_<type>_<YYYYMMDD_HHMM>.txt`."""
    dt = now or datetime.now()
    clean_type = re.sub(r"[^a-zA-Z0-9_-]", "_", str(log_type or "container").strip()) or "container"
    return f"robot_log_{clean_type}_{dt:%Y%m%d_%H%M}.txt"
