"""Health derivation and bounded logfile/API log reading."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_LOG_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s*[-|]\s*"
    r"(?P<logger>[^-|]+?)\s*[-|]\s*(?P<level>DEBUG|INFO|WARNING|ERROR|CRITICAL)\s*[-|]\s*"
    r"(?P<msg>.*)$"
)


def parse_timestamp(value: Any) -> dt.datetime | None:
    """Parse epoch ms/s, ISO-8601 or freqtrade log timestamp to aware UTC."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)
    if isinstance(value, (int, float)):
        number = float(value)
        if number <= 0:
            return None
        # API timestamps are milliseconds when > 10^11.
        if abs(number) > 1e11:
            number /= 1000.0
        try:
            return dt.datetime.fromtimestamp(number, tz=dt.UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.isdigit():
            return parse_timestamp(int(text))
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S,%f", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                return dt.datetime.strptime(text, fmt).replace(tzinfo=dt.UTC)
            except ValueError:
                pass
        try:
            parsed = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed.replace(tzinfo=dt.UTC) if parsed.tzinfo is None else parsed.astimezone(dt.UTC)
    return None


def _iso(value: dt.datetime | None) -> str | None:
    return value.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def normalize_state(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in {"running", "paused", "stopped"}:
        return text
    if "pause" in text:
        return "paused"
    if "stop" in text:
        return "stopped"
    if "run" in text:
        return "running"
    return "unknown"


def derive_state(
    show_config: dict[str, Any] | None,
    health: dict[str, Any] | None,
    *,
    now: dt.datetime | None = None,
    stale_after_seconds: int = 300,
) -> dict[str, Any]:
    """Derive the dashboard state, staleness warning and uptime/process ages."""
    current = now or dt.datetime.now(dt.UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.UTC)
    if not show_config:
        return {
            "state": "unreachable",
            "label": "UNREACHABLE",
            "stale": False,
            "stale_warning": None,
            "last_process_ts": None,
            "last_process_age_seconds": None,
            "bot_start_ts": None,
            "uptime_seconds": None,
        }
    state = normalize_state(show_config.get("state"))
    if state not in {"running", "paused", "stopped"}:
        state = "stopped"
    health = health if isinstance(health, dict) else {}
    last_process = parse_timestamp(health.get("last_process_ts"))
    bot_start = parse_timestamp(health.get("bot_start_ts"))
    startup = parse_timestamp(health.get("bot_startup_ts"))

    last_process_age = None
    if last_process is not None:
        last_process_age = max(0, int((current - last_process).total_seconds()))
    active_loop = state in {"running", "paused"}
    uptime = None
    if bot_start is not None and active_loop:
        uptime = max(0, int((current - bot_start).total_seconds()))

    stale = False
    warning = None
    if active_loop:
        if last_process is None:
            stale = True
            warning = f"Bot is {state} but /health has no last_process timestamp"
        elif last_process_age is not None and last_process_age > stale_after_seconds:
            stale = True
            warning = (
                f"Bot loop looks stale: last process {last_process_age}s ago "
                f"(threshold {stale_after_seconds}s)"
            )
    return {
        "state": state,
        "label": state.upper(),
        "stale": stale,
        "stale_warning": warning,
        "last_process_ts": _iso(last_process),
        "last_process_age_seconds": last_process_age,
        "bot_start_ts": _iso(bot_start),
        "bot_startup_ts": _iso(startup),
        "uptime_seconds": uptime,
    }


@dataclass
class LogEntry:
    timestamp: str | None
    level: str
    source: str
    message: str


@dataclass
class LogScan:
    path: str
    exists: bool
    truncated: bool = False
    error_count: int = 0
    warning_count: int = 0
    entries: list[LogEntry] = field(default_factory=list)
    error: str | None = None


def _level_from_line(line: str) -> str:
    upper = line.upper()
    if " ERROR " in upper or "\tERROR\t" in upper or upper.startswith("ERROR"):
        return "ERROR"
    if "CRITICAL" in upper:
        return "CRITICAL"
    if " WARNING " in upper or "\tWARNING\t" in upper or upper.startswith("WARNING"):
        return "WARNING"
    if " INFO " in upper:
        return "INFO"
    return "DEBUG"


def scan_logfile(
    path: str | Path | None,
    *,
    max_bytes: int = 200_000,
    tail_lines: int = 200,
) -> LogScan:
    """Read a bounded tail of the bot logfile and count ERROR/WARNING lines."""
    if path is None:
        return LogScan(path="", exists=False)
    log_path = Path(path)
    if not log_path.exists():
        return LogScan(path=str(log_path), exists=False)
    try:
        size = log_path.stat().st_size
        with log_path.open("rb") as handle:
            truncated = size > max_bytes
            if truncated:
                handle.seek(size - max_bytes)
            raw = handle.read()
    except OSError as exc:
        return LogScan(path=str(log_path), exists=True, error=str(exc))
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if truncated and lines:
        # Drop the likely partial first line after seeking into the file.
        lines = lines[1:]
    error_count = 0
    warning_count = 0
    parsed: list[LogEntry] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        match = _LOG_LINE.match(stripped)
        if match:
            level = match.group("level").upper()
            ts = match.group("ts")
            msg = match.group("msg")
        else:
            level = _level_from_line(stripped)
            ts = None
            msg = stripped
        if level == "ERROR" or level == "CRITICAL":
            error_count += 1
        elif level == "WARNING":
            warning_count += 1
        parsed.append(LogEntry(timestamp=ts, level=level, source="logfile", message=msg[:1000]))
    entries = list(reversed(parsed[-max(1, tail_lines):]))
    return LogScan(
        path=str(log_path),
        exists=True,
        truncated=truncated,
        error_count=error_count,
        warning_count=warning_count,
        entries=entries,
    )


def parse_api_logs(payload: Any, *, tail_lines: int = 100) -> LogScan:
    """Normalize freqtrade GET /api/v1/logs (in-memory buffer) output."""
    entries: list[LogEntry] = []
    raw_logs = payload.get("logs") if isinstance(payload, dict) else None
    error_count = 0
    warning_count = 0
    if isinstance(raw_logs, list):
        for item in raw_logs:
            if isinstance(item, (list, tuple)) and len(item) >= 5:
                date, ts_ms, logger_name, level, message = item[0], item[1], item[2], item[3], item[4]
                level_text = str(level or "INFO").upper()
                if level_text == "ERROR" or level_text == "CRITICAL":
                    error_count += 1
                elif level_text == "WARNING":
                    warning_count += 1
                parsed_ts = parse_timestamp(ts_ms)
                entries.append(
                    LogEntry(
                        timestamp=_iso(parsed_ts) or str(date or ""),
                        level=level_text,
                        source="api",
                        message=f"{logger_name}: {message}"[:1000],
                    )
                )
            elif isinstance(item, dict):
                level_text = str(item.get("level") or "INFO").upper()
                if level_text in {"ERROR", "CRITICAL"}:
                    error_count += 1
                elif level_text == "WARNING":
                    warning_count += 1
                entries.append(
                    LogEntry(
                        timestamp=str(item.get("date") or item.get("timestamp") or ""),
                        level=level_text,
                        source="api",
                        message=str(item.get("message") or item.get("msg") or "")[:1000],
                    )
                )
    return LogScan(
        path="api:/api/v1/logs",
        exists=isinstance(raw_logs, list),
        error_count=error_count,
        warning_count=warning_count,
        entries=list(reversed(entries[-max(1, tail_lines):])),
    )


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    if seconds < 86400:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
    return f"{seconds // 86400}d {(seconds % 86400) // 3600}h"
