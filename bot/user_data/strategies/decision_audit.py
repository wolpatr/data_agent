"""Behaviour-neutral per-candle decision audit trail.

The helper is wired into the end of ``populate_exit_trend`` in both live
strategies.  It only reads the analysed dataframe and appends one JSONL record
per pair/candle decision (including HOLD).  It never mutates signal columns,
and it only writes while running in dry-run/live mode (never backtest or
hyperopt).  Any I/O error is swallowed so trading can never be interrupted.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
_WRITE_RUNMODES = {"dry_run", "live"}
_MAX_DEDUPE_KEYS = 2048
_recent_keys: dict[tuple[str, str, str, str], None] = {}

logger = logging.getLogger(__name__)


def reset_dedupe() -> None:
    """Clear the in-process candle dedupe cache (tests/tools only)."""
    _recent_keys.clear()


def _remember_key(key: tuple[str, str, str, str]) -> None:
    _recent_keys[key] = None
    while len(_recent_keys) > _MAX_DEDUPE_KEYS:
        _recent_keys.pop(next(iter(_recent_keys)))


def _iter_reverse_lines(path: Path, block_size: int = 65536) -> Iterator[str]:
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        remainder = b""
        while position > 0:
            read_size = min(block_size, position)
            position -= read_size
            handle.seek(position)
            chunk = handle.read(read_size) + remainder
            lines = chunk.split(b"\n")
            remainder = lines[0]
            for raw in reversed(lines[1:]):
                yield raw.decode("utf-8", errors="replace")
        if remainder:
            yield remainder.decode("utf-8", errors="replace")


def _existing_on_disk(audit_dir: Path, key: tuple[str, str, str, str]) -> bool:
    strategy, runmode, pair, candle_start = key
    try:
        files = sorted(audit_dir.glob("*.jsonl"), reverse=True)
    except OSError:
        return False
    for path in files:
        saw_older = False
        try:
            for line in _iter_reverse_lines(path):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    record = json.loads(stripped)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                other_candle = str(record.get("candle_start") or "")
                if not other_candle:
                    continue
                if other_candle < candle_start:
                    saw_older = True
                    break
                if (
                    other_candle == candle_start
                    and str(record.get("strategy") or "") == strategy
                    and str(record.get("runmode") or "") == runmode
                    and str(record.get("pair") or "") == pair
                ):
                    return True
        except OSError:
            continue
        if saw_older:
            return False
    return False


def _clean(value: Any) -> Any:
    """Convert pandas/numpy scalars and missing values to JSON-safe values."""
    if value is None:
        return None
    try:
        import pandas as pd

        if value is pd.NA or value is pd.NaT:
            return None
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
    except (ImportError, TypeError, ValueError, AttributeError):
        pass
    if hasattr(value, "item"):
        try:
            value = value.item()
        except (AttributeError, TypeError, ValueError):
            pass
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, (dt.datetime, dt.date)):
        return _iso_utc(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lower() in {"nan", "none", "nat", ""}:
            return None
        return value
    if isinstance(value, (bool, int, float)):
        return value
    return str(value)


def _num(value: Any) -> float | None:
    value = _clean(value)
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(result) or math.isinf(result):
        return None
    return result


def _iso_utc(value: Any) -> str | None:
    """Render a datetime/epoch/timestamp string as UTC ISO-8601 with a Z."""
    if value is None:
        return None
    try:
        import pandas as pd

        ts = pd.Timestamp(value)
        if ts is pd.NaT or ts is None:
            return None
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        else:
            ts = ts.tz_convert("UTC")
        return ts.strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ImportError, TypeError, ValueError, AttributeError):
        pass
    if isinstance(value, dt.datetime):
        parsed = value
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        return parsed.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, (int, float)):
        try:
            parsed = dt.datetime.fromtimestamp(float(value) / 1000.0, tz=dt.UTC)
            return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        return parsed.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def _parse_utc(value: Any) -> dt.datetime | None:
    iso = _iso_utc(value)
    if not iso:
        return None
    return dt.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)


def _timeframe_delta(timeframe: str | None) -> dt.timedelta:
    text = str(timeframe or "1h").strip().lower()
    units = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
    if len(text) >= 2 and text[-1] in units:
        try:
            return dt.timedelta(**{units[text[-1]]: int(text[:-1])})
        except ValueError:
            pass
    return dt.timedelta(hours=1)


def _get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        if key in row:
            return row[key]
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    try:
        return getattr(row, key)
    except (AttributeError, TypeError, ValueError):
        return default


def _row_num(row: Any, key: str) -> float | None:
    return _num(_get(row, key))


def _ema_state(row: Any) -> tuple[float | None, float | None, float | None, float | None]:
    return (
        _row_num(row, "ema_fast"),
        _row_num(row, "ema_slow"),
        _row_num(row, "ema_fast_prev"),
        _row_num(row, "ema_slow_prev"),
    )


def _ema_prev(row: Any, prev: Any) -> tuple[float | None, float | None]:
    fast_prev = _row_num(row, "ema_fast_prev")
    slow_prev = _row_num(row, "ema_slow_prev")
    if prev is not None:
        fast_prev = _row_num(prev, "ema_fast")
        slow_prev = _row_num(prev, "ema_slow")
    return fast_prev, slow_prev


def _exit_reasons(row: Any, prev: Any, *, label: str = "EMA12/EMA26") -> list[str]:
    fast, slow, _, _ = _ema_state(row)
    fast_prev, slow_prev = _ema_prev(row, prev)
    volume = _row_num(row, "volume")
    exit_signal = _row_num(row, "exit_long") == 1
    if exit_signal:
        return [f"exit: death cross ({label} crossed below) with volume > 0"]
    if fast is None or slow is None:
        return ["no exit: EMA values unavailable"]
    if volume is not None and volume <= 0:
        return ["no exit: volume <= 0"]
    if fast < slow:
        if fast_prev is not None and slow_prev is not None and fast_prev < slow_prev:
            return ["no exit: already below EMA26 (no fresh death cross)"]
        return ["no exit: below EMA26 without a fresh death cross"]
    return [f"no exit: {label} not in death cross (EMA12 >= EMA26)"]


def explain_ema_cross(row: Any, prev: Any = None) -> list[str]:
    """Rule-level reasons for the v0.1 EMA cross strategy."""
    fast, slow, _, _ = _ema_state(row)
    fast_prev, slow_prev = _ema_prev(row, prev)
    volume = _row_num(row, "volume")
    enter_signal = _row_num(row, "enter_long") == 1
    exit_signal = _row_num(row, "exit_long") == 1
    reasons: list[str] = []
    if enter_signal and exit_signal:
        reasons.append("no entry: suppressed while exit signal is active")
    elif enter_signal:
        reasons.append("entry: golden cross (EMA12 crossed above EMA26) with volume > 0")
    elif fast is None or slow is None:
        reasons.append("no entry: EMA values unavailable")
    elif fast <= slow:
        reasons.append("no entry: EMA12 <= EMA26 (no golden cross)")
    elif volume is not None and volume <= 0:
        reasons.append("no entry: volume <= 0")
    elif fast_prev is not None and slow_prev is not None and fast_prev <= slow_prev:
        # Cross occurred but enter_long was not set; keep an explicit reason.
        reasons.append("no entry: golden cross conditions not met")
    else:
        reasons.append("no entry: no golden cross (EMA12 already above EMA26)")
    reasons.extend(_exit_reasons(row, prev))
    return reasons


def explain_freqai_gate(
    row: Any,
    prev: Any = None,
    *,
    entry_proba: float = 0.55,
) -> list[str]:
    """Rule-level reasons for the v0.2 FreqAI classifier + EMA exit strategy."""
    reasons: list[str] = []
    enter_signal = _row_num(row, "enter_long") == 1
    exit_signal = _row_num(row, "exit_long") == 1
    do_predict = _get(row, "do_predict")
    prediction = _clean(_get(row, "&-up_flat"))
    up_proba = _row_num(row, "up")
    volume = _row_num(row, "volume")
    threshold = float(entry_proba)

    if enter_signal and exit_signal:
        reasons.append("no entry: suppressed while exit signal is active")
    elif enter_signal:
        if up_proba is not None:
            reasons.append(
                f"entry: FreqAI prediction=up, up probability {up_proba:.3f} > {threshold:.2f}, "
                "do_predict=1, volume > 0"
            )
        else:
            reasons.append("entry: FreqAI up class gate passed with do_predict=1 and volume > 0")
    else:
        failures: list[str] = []
        if _num(do_predict) != 1:
            failures.append(f"do_predict={_clean(do_predict)} (not 1)")
        if prediction != "up":
            failures.append(f"prediction={prediction!r} (not up)")
        if volume is not None and volume <= 0:
            failures.append("volume <= 0")
        if up_proba is None:
            failures.append("up probability unavailable")
        elif up_proba <= threshold:
            failures.append(f"up probability {up_proba:.3f} <= threshold {threshold:.2f}")
        if not failures:
            failures.append("FreqAI gate not satisfied")
        reasons.append("no entry: " + ", ".join(failures))
    reasons.extend(_exit_reasons(row, prev))
    return reasons


def _context(row: Any, prev: Any, *, entry_proba: float | None = None) -> dict[str, Any]:
    fast_prev, slow_prev = _ema_prev(row, prev)
    context: dict[str, Any] = {
        "ema_fast": _row_num(row, "ema_fast"),
        "ema_slow": _row_num(row, "ema_slow"),
        "ema_fast_prev": fast_prev,
        "ema_slow_prev": slow_prev,
        "volume": _row_num(row, "volume"),
        "do_predict": _clean(_get(row, "do_predict")),
        "up_proba": _row_num(row, "up"),
        "flat_proba": _row_num(row, "flat"),
        "prediction": _clean(_get(row, "&-up_flat")),
    }
    if entry_proba is not None:
        context["entry_threshold"] = round(float(entry_proba), 4)
    return {key: value for key, value in context.items() if value is not None}


def build_decision_record(
    *,
    row: Any,
    strategy: str,
    pair: str,
    timeframe: str = "1h",
    runmode: str = "dry_run",
    entry_proba: float = 0.55,
    prev: Any = None,
    ts_utc: dt.datetime | None = None,
    reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Build the durable decision record for one pair-candle row."""
    enter_long = int(_row_num(row, "enter_long") or 0)
    exit_long = int(_row_num(row, "exit_long") or 0)
    enter_tag = _clean(_get(row, "enter_tag"))
    exit_tag = _clean(_get(row, "exit_tag"))
    action = "EXIT" if exit_long == 1 else "ENTER" if enter_long == 1 else "HOLD"
    if reasons is None:
        is_freqai = (
            strategy == "FreqaiEmaExit"
            or _get(row, "do_predict") is not None
            or _get(row, "&-up_flat") is not None
            or _get(row, "up") is not None
        )
        if is_freqai:
            reasons = explain_freqai_gate(row, prev, entry_proba=entry_proba)
        else:
            reasons = explain_ema_cross(row, prev)

    candle_start_iso = _iso_utc(_get(row, "date"))
    candle_dt = _parse_utc(candle_start_iso)
    candle_close_iso = (
        (candle_dt + _timeframe_delta(timeframe)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if candle_dt is not None
        else None
    )
    stamped = (ts_utc or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    context = _context(row, prev, entry_proba=entry_proba)
    return {
        "schema_version": SCHEMA_VERSION,
        "ts_utc": stamped.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "runmode": str(runmode),
        "strategy": strategy,
        "timeframe": timeframe,
        "pair": pair,
        "candle_start": candle_start_iso,
        "candle_close": candle_close_iso,
        "close": _row_num(row, "close"),
        "volume": _row_num(row, "volume"),
        "signal": {
            "enter_long": enter_long,
            "exit_long": exit_long,
            "enter_tag": enter_tag,
            "exit_tag": exit_tag,
        },
        "action": action,
        "reasons": list(reasons),
        "context": context,
    }


def record_decision(
    config: dict[str, Any],
    dataframe: Any,
    metadata: dict[str, Any] | None,
    *,
    strategy_name: str,
    timeframe: str | None = None,
    entry_proba: float = 0.55,
) -> dict[str, Any] | None:
    """Append the latest pair-candle decision to the audit JSONL when live/dry-run.

    Returns the record when written, otherwise ``None``.  Never raises into the
    trading loop.
    """
    try:
        runmode = config.get("runmode")
        runmode_value = getattr(runmode, "value", runmode)
        runmode_value = str(runmode_value or "").strip().lower()
        if runmode_value not in _WRITE_RUNMODES:
            return None
        if dataframe is None or len(dataframe) == 0:
            return None
        pair = (metadata or {}).get("pair")
        if not pair:
            return None
        row = dataframe.iloc[-1]
        prev = dataframe.iloc[-2] if len(dataframe) > 1 else None
        candle_start = _iso_utc(_get(row, "date"))
        key = (str(strategy_name), runmode_value, str(pair), str(candle_start))
        audit_dir = Path(config.get("user_data_dir", "bot/user_data")) / "audit"
        if key in _recent_keys or _existing_on_disk(audit_dir, key):
            _remember_key(key)
            return None
        record = build_decision_record(
            row=row,
            strategy=strategy_name,
            pair=str(pair),
            timeframe=timeframe or config.get("timeframe") or "1h",
            runmode=runmode_value,
            entry_proba=entry_proba,
            prev=prev,
        )
        audit_dir.mkdir(parents=True, exist_ok=True)
        day = (record.get("ts_utc") or "")[:10] or dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
        path = audit_dir / f"decisions-{day}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":"), default=str) + "\n")
        _remember_key(key)
        return record
    except Exception:  # never interrupt trading on audit I/O errors
        logger.warning("decision audit write failed", exc_info=True)
        return None
