import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import talib.abstract as ta
from EmaCrossBaseline import EmaCrossBaseline
from Rsi2Pullback import Rsi2Pullback

CONFIG = {"strategy": "Rsi2Pullback", "stake_currency": "USDT", "dry_run": True}
BOT_DIR = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[2]


def build_candles(closes, volumes=None):
    n = len(closes)
    if volumes is None:
        volumes = [100.0] * n
    dates = pd.date_range(start="2026-01-01", periods=n, freq="1h", tz="UTC")
    frame = pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": volumes,
        }
    )
    return frame


def make_strategy():
    return Rsi2Pullback(CONFIG)


def reference_rsi2(closes):
    close = pd.Series(closes, dtype="float64")
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 2, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 2, adjust=False).mean()
    return 100 - 100 / (1 + gain / loss)


def reference_indicators(closes):
    close = pd.Series(closes, dtype="float64")
    sma_trend = close.rolling(200).mean()
    sma_exit = close.rolling(5).mean()
    rsi2 = reference_rsi2(closes)
    expected_reversion = (sma_exit - close) / close
    return close, sma_trend, sma_exit, rsi2, expected_reversion


def reference_crossed_above(left, right):
    return (left > right) & (left.shift(1) <= right.shift(1))


def trend_base():
    closes = [100.0 + i * 0.2 for i in range(150)]
    last = closes[-1]
    return closes + [last + (i + 1) * 0.001 for i in range(60)]


def signal_candles():
    base = trend_base()
    entry_close = base[-1] - 0.5
    return (
        base
        + [entry_close]
        + [entry_close] * 3
        + [base[-1] + 0.2, base[-1] + 0.25, base[-1] + 0.3]
    )


def rsi_threshold_candles(spike, drop):
    base = trend_base()
    return base + [base[-1] + spike, base[-1] + spike - drop]


def test_sma_and_rsi_indicators_match_pandas_reference():
    closes = [100.0 + i * 0.01 for i in range(230)]
    df = build_candles(closes)
    strategy = make_strategy()

    result = strategy.populate_indicators(df.copy(), {"pair": "BTC/USDT"})

    assert result["sma_trend"].iloc[:199].isna().all()
    assert result["sma_exit"].iloc[:4].isna().all()
    assert result["rsi2"].iloc[:2].isna().all()
    pd.testing.assert_series_equal(
        result["sma_trend"].iloc[199:],
        df["close"].rolling(200).mean().iloc[199:],
        check_names=False,
    )
    pd.testing.assert_series_equal(
        result["sma_exit"].iloc[4:],
        df["close"].rolling(5).mean().iloc[4:],
        check_names=False,
    )

    expected_rsi2 = reference_rsi2(df["close"])
    pd.testing.assert_series_equal(
        result["rsi2"].iloc[2:], expected_rsi2.iloc[2:], check_names=False
    )

    expected_sma_exit = df["close"].rolling(5).mean()
    expected_reversion = (expected_sma_exit - df["close"]) / df["close"]
    pd.testing.assert_series_equal(
        result["expected_reversion"].iloc[4:],
        expected_reversion.iloc[4:],
        check_names=False,
    )

    direct_rsi = ta.RSI(df, timeperiod=2)
    pd.testing.assert_series_equal(
        result["rsi2"].iloc[2:], direct_rsi.iloc[2:], check_names=False
    )


def test_entry_signal_exactly_on_pullback_candle():
    closes = signal_candles()
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, sma_trend, _sma_exit, rsi2, expected_reversion = reference_indicators(
        closes
    )
    expected_mask = (
        (close > sma_trend) & (rsi2 < 10.0) & (expected_reversion >= 0.003)
    )
    assert list(close.index[expected_mask]) == [210]
    assert close.loc[210] > sma_trend.loc[210]
    assert rsi2.loc[210] < 10.0
    assert expected_reversion.loc[210] >= 0.003

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})

    signals = result["enter_long"]
    assert list(signals.index[signals == 1]) == list(close.index[expected_mask])
    assert list(signals.index[signals == 1]) == [210]
    assert result.loc[210, "enter_tag"] == "rsi2_pullback"
    assert result.loc[209, "enter_tag"] is None


def test_exit_signal_exactly_on_sma_exit_cross_candle():
    closes = signal_candles()
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, _sma_trend, sma_exit, _rsi2, _rev = reference_indicators(closes)
    expected_mask = reference_crossed_above(close, sma_exit)
    assert list(close.index[expected_mask]) == [214]
    assert close.loc[213] <= sma_exit.loc[213]
    assert (close.loc[214:216] > sma_exit.loc[214:216]).all()

    result = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})

    signals = result["exit_long"]
    assert list(signals.index[signals == 1]) == list(close.index[expected_mask])
    assert list(signals.index[signals == 1]) == [214]
    assert result.loc[214, "exit_tag"] == "sma5_cross"
    assert result.loc[213, "exit_tag"] is None


def test_trend_filter_blocks_entry_below_trend_sma():
    closes = [200.0 - i * 0.1 for i in range(210)]
    closes.append(closes[-1] - 1.0)
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, sma_trend, _sma_exit, rsi2, expected_reversion = reference_indicators(
        closes
    )
    expected_mask = (
        (close > sma_trend) & (rsi2 < 10.0) & (expected_reversion >= 0.003)
    )
    assert close.loc[210] < sma_trend.loc[210]
    assert rsi2.loc[210] < 10.0
    assert expected_reversion.loc[210] >= 0.003
    assert not expected_mask.any()

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    assert (result["enter_long"].fillna(0) == 0).all()


def test_fee_floor_blocks_entry_when_reversion_too_small():
    base = trend_base()
    closes = base + [base[-1] - 0.45]
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, sma_trend, _sma_exit, rsi2, expected_reversion = reference_indicators(
        closes
    )
    expected_mask = (
        (close > sma_trend) & (rsi2 < 10.0) & (expected_reversion >= 0.003)
    )
    last = len(closes) - 1
    assert close.iloc[last] > sma_trend.iloc[last]
    assert rsi2.iloc[last] < 10.0
    assert 0.0025 < expected_reversion.iloc[last] < 0.003
    assert not expected_mask.any()

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    assert (result["enter_long"].fillna(0) == 0).all()


def test_entry_signal_just_above_fee_floor():
    base = trend_base()
    closes = base + [base[-1] - 0.55]
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, sma_trend, _sma_exit, rsi2, expected_reversion = reference_indicators(
        closes
    )
    expected_mask = (
        (close > sma_trend) & (rsi2 < 10.0) & (expected_reversion >= 0.003)
    )
    last = len(closes) - 1
    assert close.iloc[last] > sma_trend.iloc[last]
    assert rsi2.iloc[last] < 10.0
    assert 0.003 <= expected_reversion.iloc[last] < 0.004
    assert list(close.index[expected_mask]) == [210]

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    signals = result["enter_long"]
    assert list(signals.index[signals == 1]) == [210]
    assert result.loc[210, "enter_tag"] == "rsi2_pullback"


def test_entry_signal_rsi_just_below_ten():
    closes = rsi_threshold_candles(spike=0.14, drop=0.8)
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, sma_trend, _sma_exit, rsi2, expected_reversion = reference_indicators(
        closes
    )
    expected_mask = (
        (close > sma_trend) & (rsi2 < 10.0) & (expected_reversion >= 0.003)
    )
    last = len(closes) - 1
    assert 8.0 < rsi2.iloc[last] < 10.0
    assert close.iloc[last] > sma_trend.iloc[last]
    assert expected_reversion.iloc[last] >= 0.003
    assert list(close.index[expected_mask]) == [last]

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    signals = result["enter_long"]
    assert list(signals.index[signals == 1]) == [last]
    assert result.loc[last, "enter_tag"] == "rsi2_pullback"


def test_rsi_between_ten_and_twenty_blocks_entry():
    closes = rsi_threshold_candles(spike=0.198, drop=0.8)
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, sma_trend, _sma_exit, rsi2, expected_reversion = reference_indicators(
        closes
    )
    expected_mask = (
        (close > sma_trend) & (rsi2 < 10.0) & (expected_reversion >= 0.003)
    )
    last = len(closes) - 1
    assert 10.0 < rsi2.iloc[last] < 20.0
    assert close.iloc[last] > sma_trend.iloc[last]
    assert expected_reversion.iloc[last] >= 0.003
    assert not expected_mask.any()

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    assert (result["enter_long"].fillna(0) == 0).all()


def test_zero_volume_blocks_entry_and_exit():
    closes = signal_candles()
    df = build_candles(closes, volumes=[0.0] * len(closes))
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    entries = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    exits = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})

    assert (entries["enter_long"] == 0).all()
    assert (exits["exit_long"] == 0).all()


def test_warmup_nan_guards_produce_no_signals():
    closes = [100.0] * 5 + [80.0] + [100.0] * 199
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    assert df["sma_trend"].iloc[:199].isna().all()
    assert df["sma_exit"].iloc[:4].isna().all()
    assert df["rsi2"].iloc[:2].isna().all()
    assert df["expected_reversion"].iloc[:4].isna().all()

    entries = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    exits = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})
    assert (entries["enter_long"].iloc[:199] == 0).all()
    assert (exits["exit_long"].iloc[:4] == 0).all()


def test_static_rails_and_protections_match_baseline():
    strategy = make_strategy()
    baseline = EmaCrossBaseline(
        {"strategy": "EmaCrossBaseline", "stake_currency": "USDT", "dry_run": True}
    )

    assert strategy.stoploss == -0.05
    assert strategy.minimal_roi == {}
    assert strategy.can_short is False
    assert strategy.timeframe == "1h"
    assert strategy.INTERFACE_VERSION == 3
    assert strategy.process_only_new_candles is True
    assert strategy.use_exit_signal is True
    assert strategy.exit_profit_only is False
    assert strategy.ignore_roi_if_entry_signal is False
    assert strategy.startup_candle_count == 220

    assert strategy.stoploss == baseline.stoploss
    assert strategy.minimal_roi == baseline.minimal_roi
    assert strategy.can_short == baseline.can_short
    assert strategy.timeframe == baseline.timeframe
    assert strategy.INTERFACE_VERSION == baseline.INTERFACE_VERSION
    assert strategy.process_only_new_candles == baseline.process_only_new_candles
    assert strategy.use_exit_signal == baseline.use_exit_signal
    assert strategy.exit_profit_only == baseline.exit_profit_only
    assert strategy.ignore_roi_if_entry_signal == baseline.ignore_roi_if_entry_signal
    assert strategy.protections == baseline.protections


def test_binary_signals_and_no_short_columns():
    df = build_candles(signal_candles())
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})
    df = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    df = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})

    assert set(df["enter_long"].unique()) <= {0, 1}
    assert set(df["exit_long"].unique()) <= {0, 1}
    assert df["enter_long"].notna().all()
    assert df["exit_long"].notna().all()
    assert "enter_short" not in df.columns
    assert "exit_short" not in df.columns
    assert df.loc[df["enter_long"] == 1, "enter_tag"].tolist() == ["rsi2_pullback"]
    assert df.loc[df["exit_long"] == 1, "exit_tag"].tolist() == ["sma5_cross"]


def test_resolver_and_list_strategies_accept_strategy():
    from freqtrade.resolvers import StrategyResolver

    resolved = StrategyResolver.load_strategy(
        {**CONFIG, "user_data_dir": BOT_DIR / "user_data"}
    )
    assert type(resolved).__name__ == "Rsi2Pullback"
    assert resolved.timeframe == "1h"
    assert resolved.startup_candle_count == 220
    assert resolved.can_short is False

    binary = Path(sys.executable).with_name("freqtrade")
    command = str(binary) if binary.exists() else shutil.which("freqtrade")
    assert command is not None
    result = subprocess.run(
        [command, "list-strategies", "-c", str(BOT_DIR / "config.json")],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        env={**os.environ, "COLUMNS": "200"},
    )
    assert result.returncode == 0, result.stderr
    rows = [line for line in result.stdout.splitlines() if "Rsi2Pullback" in line]
    assert rows
    assert any("OK" in line for line in rows)
