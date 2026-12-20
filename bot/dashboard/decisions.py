"""Durable decision-audit JSONL reader, filtering, trade correlation and live context."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bot.user_data.strategies.jsonl_util import iter_reverse_lines

from .health import parse_timestamp


@dataclass
class DecisionFeed:
    records: list[dict[str, Any]] = field(default_factory=list)
    malformed: int = 0
    files: list[str] = field(default_factory=list)


def _record_key(record: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(record.get("strategy") or ""),
        str(record.get("pair") or ""),
        str(record.get("candle_start") or ""),
    )


def _sort_stamp(record: dict[str, Any]) -> float:
    parsed = parse_timestamp(record.get("candle_start")) or parse_timestamp(record.get("ts_utc"))
    return parsed.timestamp() if parsed else 0.0


def load_decisions(directory: str | Path | None, *, limit: int = 200) -> DecisionFeed:
    """Read decision JSONL files, skip malformed lines, dedupe and sort newest-first."""
    if directory is None:
        return DecisionFeed()
    root = Path(directory)
    if not root.exists() or not root.is_dir():
        return DecisionFeed()
    files = sorted(root.glob("*.jsonl"))
    if limit <= 0:
        return DecisionFeed(files=[p.name for p in files])
    deduped: dict[tuple[str, str, str], dict[str, Any]] = {}
    malformed = 0
    done = False
    for path in reversed(files):
        try:
            for line in iter_reverse_lines(path):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    record = json.loads(stripped)
                except ValueError:
                    malformed += 1
                    continue
                if not isinstance(record, dict):
                    malformed += 1
                    continue
                key = _record_key(record)
                existing = deduped.get(key)
                if existing is None or _sort_stamp(record) > _sort_stamp(existing):
                    deduped[key] = record
                if len(deduped) >= limit:
                    done = True
                    break
        except OSError:
            continue
        if done:
            break
    records = sorted(deduped.values(), key=_sort_stamp, reverse=True)
    return DecisionFeed(records=records[:limit], malformed=malformed, files=[p.name for p in files])


def filter_decisions(records: list[dict[str, Any]], kind: str | None) -> list[dict[str, Any]]:
    selected = (kind or "all").strip().lower()
    if selected == "entries":
        return [r for r in records if r.get("action") == "ENTER"]
    if selected == "exits":
        return [r for r in records if r.get("action") == "EXIT"]
    if selected == "hold":
        return [r for r in records if r.get("action") == "HOLD"]
    return list(records)


def _trade_id(trade: dict[str, Any]) -> str | None:
    value = trade.get("trade_id", trade.get("id"))
    return str(value) if value is not None else None


def _within_window(stamp: Any, candle_start: Any, candle_close: Any) -> bool:
    when = parse_timestamp(stamp)
    start = parse_timestamp(candle_start)
    if when is None or start is None:
        return False
    close = parse_timestamp(candle_close)
    if close is None or close <= start:
        import datetime as dt

        close = start + dt.timedelta(hours=1)
    next_close = close + (close - start)
    return close <= when < next_close


def _lock_active_at(lock: dict[str, Any], candle_start: Any) -> bool:
    when = parse_timestamp(candle_start)
    if when is None:
        return False
    start = parse_timestamp(lock.get("lock_time"))
    if start is None:
        start = parse_timestamp(lock.get("lock_timestamp"))
    end = parse_timestamp(lock.get("lock_end_time"))
    if end is None:
        end = parse_timestamp(lock.get("lock_end_timestamp"))
    if start is None or end is None:
        return False
    return start <= when <= end


def correlate_decisions(
    records: list[dict[str, Any]],
    *,
    open_trades: list[dict[str, Any]] | None = None,
    closed_trades: list[dict[str, Any]] | None = None,
    locks: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Annotate decisions with linked trade id or candle-time lock blocker."""
    open_trades = [t for t in (open_trades or []) if isinstance(t, dict)]
    trades = open_trades + [t for t in (closed_trades or []) if isinstance(t, dict)]
    locks = [lock for lock in (locks or []) if isinstance(lock, dict)]

    annotated: list[dict[str, Any]] = []
    for original in records:
        record = dict(original)
        pair = record.get("pair")
        strategy = record.get("strategy")
        action = record.get("action")
        candle_start = record.get("candle_start")
        candle_close = record.get("candle_close")
        matched_id = None
        if action in {"ENTER", "EXIT"}:
            stamp_key = "open_date" if action == "ENTER" else "close_date"
            for trade in trades:
                if pair and trade.get("pair") and trade.get("pair") != pair:
                    continue
                if strategy and trade.get("strategy") and trade.get("strategy") != strategy:
                    continue
                if _within_window(trade.get(stamp_key), candle_start, candle_close):
                    matched_id = _trade_id(trade)
                    break
        record["trade_id"] = matched_id
        blocker = None
        if action == "ENTER" and matched_id is None:
            for lock in locks:
                if lock.get("pair") in (pair, "*", None) and _lock_active_at(lock, candle_start):
                    reason = lock.get("reason") or "active lock"
                    blocker = f"lock: {reason}"
                    break
            if blocker is None:
                blocker = "no trade recorded"
        record["blocked_by"] = blocker
        annotated.append(record)
    return annotated


def _last_row(payload: dict[str, Any]) -> dict[str, Any] | None:
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        return None
    last = data[-1]
    if isinstance(last, dict):
        return last
    columns = payload.get("columns")
    if isinstance(columns, list) and isinstance(last, (list, tuple)):
        return dict(zip(columns, last, strict=False))
    return None


def _safe_scalar(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def live_decision_context(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract the latest analyzed candle context from a /pair_candles response."""
    if not isinstance(payload, dict):
        return None
    row = _last_row(payload)
    if not row:
        return None
    wanted = (
        "date",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "ema_fast",
        "ema_slow",
        "enter_long",
        "exit_long",
        "enter_tag",
        "exit_tag",
        "do_predict",
        "up",
        "flat",
        "&-up_flat",
        "enter_short",
        "exit_short",
    )
    context = {key: _safe_scalar(row.get(key)) for key in wanted if key in row}
    return {
        "pair": payload.get("pair"),
        "timeframe": payload.get("timeframe"),
        "last_analyzed": payload.get("last_analyzed"),
        "last_analyzed_ts": payload.get("last_analyzed_ts"),
        "columns": context,
        "prediction": _safe_scalar(row.get("&-up_flat")),
        "up_proba": _safe_scalar(row.get("up")),
        "do_predict": _safe_scalar(row.get("do_predict")),
    }
