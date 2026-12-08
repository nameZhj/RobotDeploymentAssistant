# @file: src/services/ai_log_formatter.py
# @brief: Compact AI-readable Markdown formatters and error fingerprint normalizer for GitHub log uploads.
# @exports: normalize_error_fingerprint, slugify_code, format_incident_markdown, format_periodic_markdown

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

_VOLATILE_RE = re.compile(
    r"\b(?:batch|req|rcpt|run|commit)_[0-9A-Za-z_-]+"
    r"|\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?\b"
    r"|\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b"
    r"|\d+\.\d+"
    r"|\b\d{4,}\b"
)


def normalize_error_fingerprint(source: str, robot_id: str, category: str, code: str, message: str) -> str:
    """Produce a deterministic dedup fingerprint stripping timestamps, jitter numbers, and batch IDs."""
    raw = f"{source.lower()}|{robot_id.upper()}|{category.upper()}|{code.upper()}|{message.strip()}"
    norm = _VOLATILE_RE.sub("#", raw)
    return re.sub(r"\s+", " ", norm)[:200]


def slugify_code(raw: str) -> str:
    """Convert error codes or robot IDs into clean filename slugs."""
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw or "FAULT").strip())
    return (s.strip("_") or "FAULT")[:32]


def _cell(val: Any, limit: int = 160) -> str:
    return str(val or "").replace("|", "/").replace("\r", " ").replace("\n", " ").strip()[:limit]


def _cap_utf8(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    suffix = "\n```\n...(truncated to size budget)\n"
    cut = raw[: max(128, max_bytes - len(suffix.encode("utf-8")))].decode("utf-8", errors="ignore")
    return cut + suffix


def _append_error_table(lines: List[str], errors: List[Dict[str, Any]], empty_msg: str) -> None:
    lines.extend([
        "## Deduplicated Errors", "",
        "| Source | Robot | Category | Code | Count | Last | Message |",
        "|---|---|---|---|---|---|---|",
    ])
    if not errors:
        lines.append(f"| - | - | - | OK | 0 | - | {empty_msg} |")
        return
    for e in errors[:25]:
        lines.append(
            f"| {_cell(e.get('source', 'upper'), 16)} | {_cell(e.get('robot_id', '-'), 16)} "
            f"| {_cell(e.get('category', ''), 24)} | {_cell(e.get('code', ''), 24)} "
            f"| {int(e.get('count', 1))} | {_cell(e.get('last_ts', ''), 16)} "
            f"| {_cell(e.get('message', ''), 160)} |"
        )


def format_incident_markdown(
    meta: Dict[str, Any],
    errors: List[Dict[str, Any]],
    timeline: List[Dict[str, Any]],
    lower_digests: Optional[List[Dict[str, Any]]] = None,
    max_bytes: int = 16384,
) -> str:
    """Format an AI-friendly compact incident report (< 16KB default)."""
    lines: List[str] = [
        f"# Incident Report: {_cell(meta.get('title') or meta.get('trigger', 'FAULT'), 80)}",
        "",
        f"- **Time**: `{meta.get('time', '')}`",
        f"- **Trigger**: `{meta.get('trigger', 'ERROR_BATCH')}`",
        f"- **Robots**: `{meta.get('robots', '-')}`",
        f"- **AppVersion**: `{meta.get('version', 'unknown')}`",
        f"- **SuppressedDuplicates**: {int(meta.get('suppressed_duplicates', 0))}",
        "",
    ]
    _append_error_table(lines, errors, "No errors recorded")

    merged_events: List[Dict[str, Any]] = list(timeline)
    for d in (lower_digests or []):
        rid = str(d.get("robot_id") or "?")
        for ev in (d.get("events") or []):
            merged_events.append({
                "ts": ev.get("ts", ""),
                "source": f"lower:{rid}",
                "level": ev.get("level", "INFO"),
                "category": ev.get("category", "AGENT"),
                "message": ev.get("message", ""),
            })
    merged_events = merged_events[-35:]

    lines.extend(["", "## Key Timeline (Recent)", "", "```text"])
    for ev in merged_events:
        lines.append(
            f"{ev.get('ts', '')} [{ev.get('source', 'upper')}] [{ev.get('level', 'INFO')}] "
            f"[{ev.get('category', '')}] {_cell(ev.get('message', ''), 180)}"
        )
    if not merged_events:
        lines.append("(no key timeline events)")
    lines.append("```")
    return _cap_utf8("\n".join(lines) + "\n", max_bytes)


def format_periodic_markdown(
    meta: Dict[str, Any],
    robots_summary: List[Dict[str, Any]],
    errors: List[Dict[str, Any]],
    timeline: List[Dict[str, Any]],
    max_bytes: int = 49152,
) -> str:
    """Format an AI-friendly 8-hour periodic fleet summary (< 48KB default)."""
    lines: List[str] = [
        f"# Periodic Summary ({meta.get('window_hours', 8)}h): {meta.get('time', '')}",
        "",
        f"- **PeriodStart**: `{meta.get('period_start', '')}`",
        f"- **PeriodEnd**: `{meta.get('time', '')}`",
        f"- **OnlineRobots**: `{meta.get('online_robots', '-')}`",
        f"- **UniqueErrors**: {len(errors)}",
        f"- **SuppressedDuplicates**: {int(meta.get('suppressed_duplicates', 0))}",
        "",
        "## Robot Status", "",
        "| Robot | IP | Mode | ActiveDance | UptimeSec | LowerTotalErrors |",
        "|---|---|---|---|---|---|",
    ]
    if robots_summary:
        for r in robots_summary:
            lines.append(
                f"| {_cell(r.get('robot_id', '?'), 12)} | {_cell(r.get('ip', ''), 24)} "
                f"| {_cell(r.get('mode', '-'), 18)} | {_cell(r.get('active_dance', '-'), 20)} "
                f"| {int(r.get('uptime_s', 0))} | {int(r.get('lower_total_errors', 0))} |"
            )
    else:
        lines.append("| - | - | - | - | 0 | 0 |")

    lines.append("")
    _append_error_table(lines, errors, "Healthy window (0 errors)")
    lines.extend(["", "## Key Events Window", "", "```text"])
    for ev in timeline[-45:]:
        lines.append(
            f"{ev.get('ts', '')} [{ev.get('source', 'upper')}] [{ev.get('level', 'INFO')}] "
            f"[{ev.get('category', '')}] {_cell(ev.get('message', ''), 180)}"
        )
    if not timeline:
        lines.append("(no key events in window)")
    lines.append("```")
    return _cap_utf8("\n".join(lines) + "\n", max_bytes)
