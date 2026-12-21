import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import talib.abstract as ta
from BollingerReversion import BollingerReversion
from EmaCrossBaseline import EmaCrossBaseline

CONFIG = {"strategy": "BollingerReversion", "stake_currency": "USDT", "dry_run": True}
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
    return BollingerReversion(CONFIG)


def reference_bands(closes):
    close = pd.Series(closes, dtype="float64")
    mid = close.rolling(20).mean()
    std = close.rolling(20).std(ddof=0)
    return close, mid, mid + 2.0 * std, mid - 2.0 * std


def reference_crossed_above(left, right):
    return (left > right) & (left.shift(1) <= right.shift(1))


def signal_candles():
    return [100.0] * 40 + [90.0, 95.0, 96.0, 105.0, 106.0, 107.0, 108.0]


def test_bbands_dataframe_form_matches_pandas_reference():
    closes = [100.0] * 40 + [100 + i * 2 for i in range(1, 21)]
    df = build_candles(closes)
    strategy = make_strategy()

    bands = ta.BBANDS(
        df.copy(), timeperiod=20, nbdevup=2.0, nbdevdn=2.0, matype=0
    )
    assert isinstance(bands, pd.DataFrame)
    assert list(bands.columns) == ["upperband", "middleband", "lowerband"]

    result = strategy.populate_indicators(df.copy(), {"pair": "BTC/USDT"})

    assert result["bb_mid"].iloc[:19].isna().all()
    assert result["bb_upper"].iloc[:19].isna().all()
    assert result["bb_lower"].iloc[:19].isna().all()
    pd.testing.assert_series_equal(
        result["bb_mid"], bands["middleband"], check_names=False
    )
    pd.testing.assert_series_equal(
        result["bb_upper"], bands["upperband"], check_names=False
    )
    pd.testing.assert_series_equal(
        result["bb_lower"], bands["lowerband"], check_names=False
    )

    expected_mid = df["close"].rolling(20).mean()
    expected_std = df["close"].rolling(20).std(ddof=0)
    pd.testing.assert_series_equal(
        result["bb_mid"].iloc[19:], expected_mid.iloc[19:], check_names=False
    )
    pd.testing.assert_series_equal(
        result["bb_upper"].iloc[19:],
        (expected_mid + 2.0 * expected_std).iloc[19:],
        check_names=False,
    )
    pd.testing.assert_series_equal(
        result["bb_lower"].iloc[19:],
        (expected_mid - 2.0 * expected_std).iloc[19:],
        check_names=False,
    )
    expected_reversion = (expected_mid - df["close"]) / df["close"]
    pd.testing.assert_series_equal(
        result["expected_reversion"].iloc[19:],
        expected_reversion.iloc[19:],
        check_names=False,
    )


def test_entry_signal_exactly_on_lower_band_fade_candle():
    closes = signal_candles()
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, mid, _upper, lower = reference_bands(closes)
    expected_reversion = (mid - close) / close
    expected_mask = (close < lower) & (expected_reversion >= 0.003)
    assert list(close.index[expected_mask]) == [40]
    between = (close > lower) & (close < mid) & (expected_reversion >= 0.003)
    assert list(close.index[between]) == [41, 42]

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})

    signals = result["enter_long"]
    assert list(signals.index[signals == 1]) == list(close.index[expected_mask])
    assert list(signals.index[signals == 1]) == [40]
    assert result.loc[40, "enter_tag"] == "bollinger_lower_fade"
    assert result.loc[39, "enter_tag"] is None


def test_exit_signal_exactly_on_middle_band_cross_candle():
    closes = signal_candles()
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, mid, _upper, lower = reference_bands(closes)
    expected_mask = reference_crossed_above(close, mid)
    assert list(close.index[expected_mask]) == [43]
    assert reference_crossed_above(close, lower).loc[41]
    assert close.loc[41] < mid.loc[41]
    assert (close.loc[43:46] > mid.loc[43:46]).all()

    result = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})

    signals = result["exit_long"]
    assert list(signals.index[signals == 1]) == list(close.index[expected_mask])
    assert list(signals.index[signals == 1]) == [43]
    assert result.loc[43, "exit_tag"] == "bollinger_mid_cross"
    assert result.loc[42, "exit_tag"] is None


def test_fee_floor_blocks_entry_below_lower_band():
    closes = [100.0] * 40 + [100.0 - 0.294]
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, mid, _upper, lower = reference_bands(closes)
    expected_reversion = (mid - close) / close
    last = len(closes) - 1
    assert close.iloc[last] < lower.iloc[last]
    assert 0.0025 < expected_reversion.iloc[last] < 0.003
    expected_mask = (close < lower) & (expected_reversion >= 0.003)
    assert not expected_mask.any()

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    assert (result["enter_long"].fillna(0) == 0).all()


def test_entry_signal_just_above_fee_floor():
    closes = [100.0] * 40 + [100.0 - 0.357]
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    close, mid, _upper, lower = reference_bands(closes)
    expected_reversion = (mid - close) / close
    last = len(closes) - 1
    assert close.iloc[last] < lower.iloc[last]
    assert 0.003 <= expected_reversion.iloc[last] < 0.004
    expected_mask = (close < lower) & (expected_reversion >= 0.003)
    assert list(close.index[expected_mask]) == [40]

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    signals = result["enter_long"]
    assert list(signals.index[signals == 1]) == [40]
    assert result.loc[40, "enter_tag"] == "bollinger_lower_fade"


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
    closes = [100.0] * 5 + [80.0] + [100.0] * 34
    df = build_candles(closes)
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    assert df["bb_mid"].iloc[:19].isna().all()
    assert df["bb_lower"].iloc[:19].isna().all()
    assert df["expected_reversion"].iloc[:19].isna().all()

    entries = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    exits = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})
    assert (entries["enter_long"].iloc[:19] == 0).all()
    assert (exits["exit_long"].iloc[:19] == 0).all()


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
    assert strategy.startup_candle_count == 100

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
    assert df.loc[df["enter_long"] == 1, "enter_tag"].tolist() == [
        "bollinger_lower_fade"
    ]
    assert df.loc[df["exit_long"] == 1, "exit_tag"].tolist() == [
        "bollinger_mid_cross"
    ]


def test_resolver_and_list_strategies_accept_strategy():
    from freqtrade.resolvers import StrategyResolver

    resolved = StrategyResolver.load_strategy(
        {**CONFIG, "user_data_dir": BOT_DIR / "user_data"}
    )
    assert type(resolved).__name__ == "BollingerReversion"
    assert resolved.timeframe == "1h"
    assert resolved.startup_candle_count == 100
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
    rows = [
        line for line in result.stdout.splitlines() if "BollingerReversion" in line
    ]
    assert rows
    assert any("OK" in line for line in rows)
