"""Append-only writer and read-only parser for docs/interventions.md."""
from __future__ import annotations

import datetime as dt
import fcntl
import re
from pathlib import Path

HEADER = (
    "# Manual interventions log\n\n"
    "One line per manual action (what/when/why/bot state). Allowed: pause entries, "
    "force-exit, full stop, manual locks. Forbidden: force-entering trades, editing "
    "the dry-run DB.\n\n"
    "| Date | Action | Command | Reason | Bot state |\n"
    "|---|---|---|---|---|\n"
)
_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_LINE_BREAKS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"


def _has_line_break(text: str) -> bool:
    return any(char in text for char in _LINE_BREAKS)


def _escape_cell(value: str) -> str:
    text = str(value).strip()
    if _has_line_break(text):
        raise ValueError("intervention fields must not contain newlines")
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _unescape_cell(value: str) -> str:
    return re.sub(r"\\([\\|])", r"\1", value)


def validate_reason(reason: str) -> str:
    text = str(reason or "").strip()
    if not text:
        raise ValueError("a non-empty reason is required")
    if _has_line_break(text):
        raise ValueError("reason must be a single line")
    if len(text) > 500:
        raise ValueError("reason must be at most 500 characters")
    return text


def format_row(
    *,
    action: str,
    command: str,
    reason: str,
    before_state: str,
    after_state: str,
    timestamp: dt.datetime | None = None,
) -> str:
    clean_reason = validate_reason(reason)
    stamp = (timestamp or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    date_text = stamp.strftime("%Y-%m-%d %H:%M:%SZ")
    return (
        f"| {_escape_cell(date_text)} | {_escape_cell(action)} | {_escape_cell(command)} | "
        f"{_escape_cell(clean_reason)} | {_escape_cell(str(before_state))} → "
        f"{_escape_cell(str(after_state))} |"
    )


def append_intervention(
    path: str | Path,
    *,
    action: str,
    command: str,
    reason: str,
    before_state: str,
    after_state: str,
    timestamp: dt.datetime | None = None,
) -> str:
    """Append one table row under an exclusive POSIX file lock."""
    target = Path(path)
    row = format_row(
        action=action,
        command=command,
        reason=reason,
        before_state=before_state,
        after_state=after_state,
        timestamp=timestamp,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.seek(0, 2)
            size = handle.tell()
            if size == 0:
                handle.write(HEADER.encode("utf-8"))
            else:
                handle.seek(size - 1)
                last = handle.read(1)
                handle.seek(0, 2)
                if last != b"\n":
                    handle.write(b"\n")
            handle.write((row + "\n").encode("utf-8"))
            handle.flush()
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return row


def read_interventions(path: str | Path | None, *, limit: int = 20) -> list[dict[str, str]]:
    """Parse existing table rows for read-only display (newest first)."""
    if path is None:
        return []
    target = Path(path)
    if not target.exists():
        return []
    try:
        lines = target.read_bytes().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows: list[dict[str, str]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in _CELL_SPLIT.split(stripped)[1:-1]]
        if len(cells) < 5:
            continue
        if cells[0].lower() == "date" or set(cells[0]) <= {"-", ":"}:
            continue
        rows.append(
            {
                "date": _unescape_cell(cells[0]),
                "action": _unescape_cell(cells[1]),
                "command": _unescape_cell(cells[2]),
                "reason": _unescape_cell(cells[3]),
                "bot_state": _unescape_cell(cells[4]),
            }
        )
    return list(reversed(rows))[:limit]
