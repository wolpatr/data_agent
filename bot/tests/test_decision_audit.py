import json

import pandas as pd
from decision_audit import (
    build_decision_record,
    explain_ema_cross,
    explain_freqai_gate,
    record_decision,
    reset_dedupe,
)
from EmaCrossBaseline import EmaCrossBaseline
from FreqaiEmaExit import FreqaiEmaExit


def ema_row(**updates):
    row = {
        "date": pd.Timestamp("2026-12-20 13:00:00", tz="UTC"),
        "close": 47000.0,
        "volume": 100.0,
        "ema_fast": 101.0,
        "ema_slow": 100.0,
        "ema_fast_prev": 99.0,
        "ema_slow_prev": 100.0,
        "enter_long": 0,
        "exit_long": 0,
        "enter_tag": None,
        "exit_tag": None,
    }
    row.update(updates)
    return row


def test_explain_ema_cross_reasons_cover_entry_exit_no_cross_and_zero_volume():
    entry = explain_ema_cross(ema_row(enter_long=1))
    assert entry[0].startswith("entry: golden cross")
    assert "no exit" in entry[1]

    exit_reasons = explain_ema_cross(
        ema_row(ema_fast=99.0, ema_slow=100.0, ema_fast_prev=101.0, ema_slow_prev=100.0, exit_long=1)
    )
    assert any("exit: death cross" in reason for reason in exit_reasons)
    assert exit_reasons[0].startswith("no entry")

    no_cross = explain_ema_cross(
        ema_row(ema_fast=103.0, ema_slow=100.0, ema_fast_prev=102.0, ema_slow_prev=100.0)
    )
    assert any("no golden cross" in reason for reason in no_cross)

    zero_volume = explain_ema_cross(ema_row(volume=0.0))
    assert any("volume <= 0" in reason for reason in zero_volume)


def test_explain_freqai_gate_reasons_cover_gate_failures_and_entry_exit():
    base = ema_row(
        do_predict=1,
        enter_long=0,
        exit_long=0,
        **{"&-up_flat": "up", "up": 0.9},
    )
    entry = explain_freqai_gate({**base, "enter_long": 1}, entry_proba=0.55)
    assert entry[0].startswith("entry: FreqAI prediction=up")
    assert "0.900 > 0.55" in entry[0]

    do_predict_zero = explain_freqai_gate({**base, "do_predict": 0}, entry_proba=0.55)
    assert any("do_predict=0 (not 1)" in reason for reason in do_predict_zero)

    flat = explain_freqai_gate({**base, "&-up_flat": "flat"}, entry_proba=0.55)
    assert any("prediction='flat' (not up)" in reason for reason in flat)

    low_proba = explain_freqai_gate({**base, "up": 0.4}, entry_proba=0.55)
    assert any("up probability 0.400 <= threshold 0.55" in reason for reason in low_proba)

    death_cross = explain_freqai_gate(
        {
            **base,
            "enter_long": 0,
            "exit_long": 1,
            "ema_fast": 99.0,
            "ema_slow": 100.0,
            "ema_fast_prev": 101.0,
            "ema_slow_prev": 100.0,
        },
        entry_proba=0.55,
    )
    assert any("exit: death cross" in reason for reason in death_cross)


def test_build_decision_record_shape_includes_hold_and_context():
    record = build_decision_record(
        row=ema_row(close=47123.45, volume=1372.27),
        strategy="EmaCrossBaseline",
        pair="BTC/USDT",
        timeframe="1h",
        runmode="dry_run",
        prev=ema_row(ema_fast=99.0, ema_slow=100.0),
    )
    assert record["schema_version"] == 1
    assert record["strategy"] == "EmaCrossBaseline"
    assert record["pair"] == "BTC/USDT"
    assert record["timeframe"] == "1h"
    assert record["runmode"] == "dry_run"
    assert record["action"] == "HOLD"
    assert record["candle_start"] == "2026-12-20T13:00:00Z"
    assert record["candle_close"] == "2026-12-20T14:00:00Z"
    assert record["signal"] == {
        "enter_long": 0,
        "exit_long": 0,
        "enter_tag": None,
        "exit_tag": None,
    }
    assert record["reasons"]
    assert record["context"]["ema_fast"] == 101.0
    assert record["context"]["ema_slow_prev"] == 100.0
    assert "entry_threshold" not in record["context"]
    assert record["close"] == 47123.45
    json.dumps(record)


def test_build_decision_record_prioritizes_exit_on_colliding_signals():
    row = ema_row(
        enter_long=1,
        exit_long=1,
        do_predict=1,
        **{"&-up_flat": "up", "up": 0.9},
    )
    record = build_decision_record(row=row, strategy="FreqaiEmaExit", pair="BTC/USDT")
    assert record["action"] == "EXIT"
    assert record["signal"]["enter_long"] == 1
    assert record["signal"]["exit_long"] == 1
    assert not any(reason.startswith("entry:") for reason in record["reasons"])
    assert any("exit: death cross" in reason for reason in record["reasons"])

    ema_reasons = explain_ema_cross(ema_row(enter_long=1, exit_long=1))
    assert not any(reason.startswith("entry:") for reason in ema_reasons)
    assert any("suppressed" in reason for reason in ema_reasons)


def test_record_decision_writes_only_in_dry_run_and_live(tmp_path):
    reset_dedupe()
    frame = pd.DataFrame([ema_row()])
    for runmode, expected in ((None, False), ("backtest", False), ("hyperopt", False), ("dry_run", True), ("live", True)):
        user_data = tmp_path / f"user-{runmode}"
        config = {"user_data_dir": str(user_data)}
        if runmode is not None:
            config["runmode"] = runmode
        record = record_decision(
            config, frame, {"pair": "BTC/USDT"}, strategy_name="EmaCrossBaseline", timeframe="1h"
        )
        files = list((user_data / "audit").glob("*.jsonl")) if (user_data / "audit").exists() else []
        if expected:
            assert record is not None
            assert len(files) == 1
            lines = files[0].read_text(encoding="utf-8").splitlines()
            assert len(lines) == 1
            assert json.loads(lines[0])["runmode"] == runmode
            assert json.loads(lines[0])["action"] == "HOLD"
        else:
            assert record is None
            assert files == []


def test_record_decision_repairs_missing_trailing_newline_before_append(tmp_path):
    reset_dedupe()
    config = {"user_data_dir": str(tmp_path / "user"), "runmode": "dry_run"}
    audit_dir = tmp_path / "user" / "audit"
    first = record_decision(
        config,
        pd.DataFrame([ema_row()]),
        {"pair": "BTC/USDT"},
        strategy_name="EmaCrossBaseline",
    )
    assert first is not None
    path = next(audit_dir.glob("decisions-*.jsonl"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"partial":')

    reset_dedupe()
    next_frame = pd.DataFrame([ema_row(date=pd.Timestamp("2026-12-20 14:00:00", tz="UTC"))])
    second = record_decision(
        config,
        next_frame,
        {"pair": "BTC/USDT"},
        strategy_name="EmaCrossBaseline",
    )
    assert second is not None
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[0])["candle_start"] == "2026-12-20T13:00:00Z"
    assert lines[1] == '{"partial":'
    assert json.loads(lines[2])["candle_start"] == "2026-12-20T14:00:00Z"


def test_record_decision_dedupes_same_candle_and_swallows_io_errors(tmp_path):
    reset_dedupe()
    config = {"user_data_dir": str(tmp_path / "user"), "runmode": "dry_run"}
    frame = pd.DataFrame([ema_row()])
    first = record_decision(config, frame, {"pair": "BTC/USDT"}, strategy_name="EmaCrossBaseline")
    second = record_decision(config, frame, {"pair": "BTC/USDT"}, strategy_name="EmaCrossBaseline")
    assert first is not None and second is None
    files = list((tmp_path / "user" / "audit").glob("*.jsonl"))
    assert sum(len(p.read_text(encoding="utf-8").splitlines()) for p in files) == 1

    reset_dedupe()
    after_restart = record_decision(
        config, frame, {"pair": "BTC/USDT"}, strategy_name="EmaCrossBaseline"
    )
    assert after_restart is None
    assert sum(len(p.read_text(encoding="utf-8").splitlines()) for p in files) == 1

    next_frame = pd.DataFrame([ema_row(date=pd.Timestamp("2026-12-20 14:00:00", tz="UTC"))])
    third = record_decision(config, next_frame, {"pair": "BTC/USDT"}, strategy_name="EmaCrossBaseline")
    assert third is not None
    assert sum(len(p.read_text(encoding="utf-8").splitlines()) for p in files) == 2

    blocker = tmp_path / "not-a-directory"
    blocker.write_text("file", encoding="utf-8")
    broken = record_decision(
        {"user_data_dir": str(blocker), "runmode": "dry_run"},
        frame,
        {"pair": "ETH/USDT"},
        strategy_name="EmaCrossBaseline",
    )
    assert broken is None


def make_candles(closes, volumes=None):
    n = len(closes)
    volumes = volumes if volumes is not None else [100.0] * n
    dates = pd.date_range(start="2026-01-01", periods=n, freq="1h", tz="UTC")
    return pd.DataFrame(
        {"date": dates, "open": closes, "high": closes, "low": closes, "close": closes, "volume": volumes}
    )


def test_ema_cross_strategy_audit_hook_is_behavior_neutral(tmp_path):
    reset_dedupe()
    closes = [100.0] * 40 + [100 - i * 2 for i in range(1, 21)]
    df = make_candles(closes)
    config = {
        "strategy": "EmaCrossBaseline",
        "stake_currency": "USDT",
        "dry_run": True,
        "runmode": "dry_run",
        "user_data_dir": str(tmp_path / "ema"),
    }
    strategy = EmaCrossBaseline(config)
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})
    df = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    snapshot = df.copy()
    out = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})

    signals = out["exit_long"].fillna(0)
    assert list(signals.index[signals == 1]) == [40]
    assert out["enter_long"].equals(snapshot["enter_long"])
    files = list((tmp_path / "ema" / "audit").glob("decisions-*.jsonl"))
    assert len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8").splitlines()[-1])
    assert record["strategy"] == "EmaCrossBaseline"
    assert record["pair"] == "BTC/USDT"
    assert record["action"] in {"ENTER", "EXIT", "HOLD"}
    assert "entry_threshold" not in record["context"]

    backtest_config = {
        "strategy": "EmaCrossBaseline",
        "stake_currency": "USDT",
        "dry_run": True,
        "runmode": "backtest",
        "user_data_dir": str(tmp_path / "backtest"),
    }
    backtest = EmaCrossBaseline(backtest_config)
    frame = backtest.populate_indicators(make_candles(closes), {"pair": "BTC/USDT"})
    frame = backtest.populate_entry_trend(frame, {"pair": "BTC/USDT"})
    backtest.populate_exit_trend(frame, {"pair": "BTC/USDT"})
    assert not (tmp_path / "backtest" / "audit").exists()


def test_freqai_strategy_audit_hook_writes_reasons_without_changing_signals(tmp_path):
    reset_dedupe()
    closes = [100.0] * 40 + [100 - i * 2 for i in range(1, 21)]
    df = make_candles(closes)
    df["do_predict"] = 1
    df["&-up_flat"] = "up"
    df["up"] = 0.9
    config = {
        "strategy": "FreqaiEmaExit",
        "stake_currency": "USDT",
        "dry_run": True,
        "runmode": "dry_run",
        "user_data_dir": str(tmp_path / "freqai"),
        "v02_feature_groups": {"market": False, "news": False, "macro": False},
        "freqai": {"enabled": True},
    }
    strategy = FreqaiEmaExit(config)
    df["ema_fast"] = df["close"].ewm(span=12, adjust=False).mean()
    df["ema_slow"] = df["close"].ewm(span=26, adjust=False).mean()
    df = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    entry_snapshot = df["enter_long"].copy()
    out = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})
    expected_cross = (df["ema_fast"].shift(1) >= df["ema_slow"].shift(1)) & (df["ema_fast"] < df["ema_slow"])
    out_signals = out["exit_long"].fillna(0)
    assert list(out_signals.index[out_signals == 1]) == list(expected_cross.index[expected_cross])
    assert out["enter_long"].equals(entry_snapshot)
    files = list((tmp_path / "freqai" / "audit").glob("decisions-*.jsonl"))
    assert len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8").splitlines()[-1])
    assert record["strategy"] == "FreqaiEmaExit"
    assert any("FreqAI" in reason or "prediction" in reason for reason in record["reasons"])
    assert record["context"]["entry_threshold"] == 0.55
