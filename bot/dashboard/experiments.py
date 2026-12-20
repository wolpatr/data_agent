"""Read-only experiment results adapter (docs/experiments/*/run.json + SQLite ledger).

The v0.3 experiment runner/schema is not finalized.  This module tolerates a
missing directory and renders an explicit empty state; it never writes files or
databases.  The optional SQLite ledger is opened with mode=ro.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EMPTY_MESSAGE = "No experiment runs yet — v0.3 runner not implemented (open decision in map)."


@dataclass
class ExperimentReport:
    runs: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    empty: bool = True
    message: str = EMPTY_MESSAGE
    ledger_path: str | None = None
    ledger_available: bool = False


def _first(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(result) or math.isinf(result):
        return None
    return result


def _metrics_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _window_text(value: Any) -> str | None:
    if isinstance(value, dict):
        start = _first(value, ("start", "from", "start_date"))
        end = _first(value, ("end", "to", "end_date"))
        if start is not None and end is not None:
            return f"{start}..{end}"
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return f"{value[0]}..{value[1]}"
    return str(value) if value is not None else None


def _normalize(
    raw: dict[str, Any],
    *,
    default_exp_id: str | None,
    source: str,
) -> dict[str, Any]:
    metrics = _metrics_dict(raw.get("metrics")) or _metrics_dict(raw.get("summary"))
    config = raw.get("config") if isinstance(raw.get("config"), dict) else {}
    test_fold = raw.get("test_fold") if isinstance(raw.get("test_fold"), dict) else {}
    sharpe_raw = _first(raw, ("test_fold_sharpe", "sharpe", "test_sharpe"))
    if sharpe_raw is None:
        sharpe_raw = _first(test_fold, ("sharpe",))
    if sharpe_raw is None:
        sharpe_raw = _first(metrics, ("test_fold_sharpe", "sharpe"))
    sharpe = _as_float(sharpe_raw)
    annualized_return = _as_float(
        _first(raw, ("annualized_return", "cagr"))
        if _first(raw, ("annualized_return", "cagr")) is not None
        else _first(metrics, ("annualized_return", "cagr"))
    )
    max_drawdown = _as_float(
        _first(raw, ("max_drawdown",))
        if _first(raw, ("max_drawdown",)) is not None
        else _first(metrics, ("max_drawdown",))
    )
    winrate = _as_float(
        _first(raw, ("winrate", "win_rate"))
        if _first(raw, ("winrate", "win_rate")) is not None
        else _first(metrics, ("winrate", "win_rate"))
    )
    trade_count = _first(raw, ("trade_count", "trades"))
    if trade_count is None:
        trade_count = _first(metrics, ("trade_count", "trades", "total_trades"))
    export_path = _first(raw, ("export_path", "export", "export_paths"))
    if isinstance(export_path, (list, tuple)):
        export_path = ", ".join(str(item) for item in export_path)
    elif isinstance(export_path, dict):
        export_path = ", ".join(f"{k}: {v}" for k, v in export_path.items())
    return {
        "exp_id": str(_first(raw, ("exp_id", "experiment_id")) or default_exp_id or "unknown"),
        "trial_id": str(_first(raw, ("trial_id", "trial", "id")) or ""),
        "strategy": _first(raw, ("strategy", "strategy_name")) or config.get("strategy"),
        "model": _first(raw, ("model", "freqaimodel", "model_adapter")) or config.get("freqaimodel"),
        "window": _window_text(_first(raw, ("window", "timerange"))),
        "git_sha": _first(raw, ("git_sha", "sha", "commit")),
        "config_hash": _first(raw, ("config_hash", "config_sha256")),
        "test_fold_sharpe": sharpe,
        "annualized_return": annualized_return,
        "max_drawdown": max_drawdown,
        "winrate": winrate,
        "trade_count": trade_count,
        "export_path": export_path,
        "source": source,
    }


def _load_run_files(experiments_dir: Path, report: ExperimentReport) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not experiments_dir.exists() or not experiments_dir.is_dir():
        return rows
    for path in sorted(experiments_dir.glob("*/run.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report.errors.append(f"{path}: {exc}")
            continue
        if not isinstance(raw, dict):
            report.errors.append(f"{path}: expected a JSON object")
            continue
        rows.append(_normalize(raw, default_exp_id=path.parent.name, source="run.json"))
    return rows


def _load_ledger(path: Path, report: ExperimentReport) -> list[dict[str, Any]]:
    row_list: list[dict[str, Any]] = []
    if not path.exists():
        return row_list
    report.ledger_path = str(path)
    try:
        uri = f"file:{path.resolve()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            table = "trials" if "trials" in tables else None
            if table is None:
                report.errors.append(f"{path}: no 'trials' table in experiments ledger")
                return row_list
            report.ledger_available = True
            for row in connection.execute(f"SELECT * FROM {table}").fetchall():
                raw = dict(row)
                metrics = _metrics_dict(raw.get("metrics") or raw.get("metrics_json"))
                if metrics:
                    raw["metrics"] = metrics
                row_list.append(
                    _normalize(raw, default_exp_id=raw.get("exp_id"), source="ledger")
                )
        finally:
            connection.close()
    except sqlite3.Error as exc:
        report.errors.append(f"{path}: {exc}")
    return row_list


def load_experiments(
    experiments_dir: str | Path | None,
    ledger_path: str | Path | None = None,
) -> ExperimentReport:
    """Scan run.json artifacts and optional read-only SQLite trials ledger."""
    report = ExperimentReport()
    if experiments_dir is None:
        return report
    root = Path(experiments_dir)
    rows = _load_run_files(root, report)
    if ledger_path is not None:
        ledger_rows = _load_ledger(Path(ledger_path), report)
        seen = {
            (row.get("exp_id"), row.get("trial_id"), row.get("config_hash"))
            for row in rows
        }
        for row in ledger_rows:
            key = (row.get("exp_id"), row.get("trial_id"), row.get("config_hash"))
            if key not in seen:
                rows.append(row)
                seen.add(key)
    rows.sort(
        key=lambda row: (
            row.get("test_fold_sharpe") is None,
            -(row.get("test_fold_sharpe") or 0.0),
        )
    )
    report.runs = rows
    report.empty = not bool(rows)
    if rows:
        report.message = ""
    return report
