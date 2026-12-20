import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
from EmaCrossBaseline import EmaCrossBaseline
from freqtrade.resolvers.strategy_resolver import StrategyResolver
from TurtleBreakout import TurtleBreakout

BOT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BOT_DIR.parent
CONFIG = {"strategy": "TurtleBreakout", "stake_currency": "USDT", "dry_run": True}


def build_candles(closes, highs=None, lows=None, volumes=None):
    n = len(closes)
    if highs is None:
        highs = closes
    if lows is None:
        lows = closes
    if volumes is None:
        volumes = [100.0] * n
    dates = pd.date_range(start="2026-01-01", periods=n, freq="1h", tz="UTC")
    return pd.DataFrame(
        {
            "date": dates,
            "open": closes,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
        }
    )


def make_strategy():
    return TurtleBreakout(CONFIG)


def breakout_frame():
    """Gentle uptrend, consolidation, then a clean breakout above the channel."""
    closes = []
    for i in range(150):
        closes.append(100 + i * 0.12 + (0.8 if i % 2 == 0 else -0.8))
    for i in range(30):
        closes.append(closes[-1] - 0.1 + (0.6 if i % 2 == 0 else -0.6))
    base = closes[-1]
    closes += [base + 4, base + 8, base + 12]
    return build_candles(closes, [c + 0.7 for c in closes], [c - 0.7 for c in closes])


def decline_frame():
    """Uptrend followed by a sharp decline through the exit channel."""
    closes = [100 + i * 0.12 + (0.8 if i % 2 == 0 else -0.8) for i in range(150)]
    for _ in range(10):
        closes.append(closes[-1] + 1.0)
    for _ in range(19):
        closes.append(closes[-1] - 3.0)
    return build_candles(closes, [c + 0.7 for c in closes], [c - 0.7 for c in closes])


def wilder_atr_reference(frame, period):
    tr = pd.concat(
        [
            frame["high"] - frame["low"],
            (frame["high"] - frame["close"].shift()).abs(),
            (frame["low"] - frame["close"].shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)
    tr.iloc[0] = float("nan")
    atr = pd.Series(float("nan"), index=frame.index, dtype=float)
    atr.iloc[period] = tr.iloc[1 : period + 1].mean()
    for i in range(period + 1, len(frame)):
        atr.iloc[i] = (atr.iloc[i - 1] * (period - 1) + tr.iloc[i]) / period
    return atr


def indicator_frame():
    """Flat prefix so TA-Lib SMA-seeded EMAs match pandas EWM exactly."""
    closes = [100.0] * 110 + [100 + i * 0.12 + (0.8 if i % 2 == 0 else -0.8) for i in range(80)]
    return build_candles(closes, [c + 0.7 for c in closes], [c - 0.7 for c in closes])


def test_indicators_match_reference_series():
    df = indicator_frame()
    result = make_strategy().populate_indicators(df.copy(), {"pair": "BTC/USDT"})

    for col, span in (("ema_fast", 30), ("ema_slow", 60), ("ema_long", 100)):
        expected = df["close"].ewm(span=span, adjust=False).mean()
        assert result[col].iloc[: span - 1].isna().all()
        pd.testing.assert_series_equal(
            result[col].iloc[span - 1 :], expected.iloc[span - 1 :], check_names=False
        )

    expected_high = df["high"].shift(1).rolling(24).max()
    expected_low = df["low"].shift(1).rolling(12).min()
    assert result["donchian_high"].iloc[:24].isna().all()
    assert result["donchian_low_exit"].iloc[:12].isna().all()
    pd.testing.assert_series_equal(result["donchian_high"], expected_high, check_names=False)
    pd.testing.assert_series_equal(result["donchian_low_exit"], expected_low, check_names=False)

    expected_atr = wilder_atr_reference(df, 14)
    assert result["atr14"].iloc[:14].isna().all()
    assert result["atr14"].iloc[14:].notna().all()
    pd.testing.assert_series_equal(result["atr14"], expected_atr, check_names=False)
    pd.testing.assert_series_equal(
        result["atr_pct"], expected_atr / df["close"], check_names=False
    )


def test_entry_signal_exactly_on_breakout_candle():
    df = breakout_frame()
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    result = strategy.populate_entry_trend(df.copy(), {"pair": "BTC/USDT"})

    expected = (
        (df["close"] > df["donchian_high"])
        & (df["ema_fast"] > df["ema_slow"])
        & (df["ema_slow"] > df["ema_long"])
        & (df["atr_pct"] >= 0.003)
        & (df["volume"] > 0)
    )
    expected_idx = list(df.index[expected])
    signals = result["enter_long"].fillna(0)
    assert expected_idx
    assert list(signals.index[signals == 1]) == expected_idx
    first = expected_idx[0]
    assert first == 180
    assert df.loc[first, "close"] > df.loc[first, "donchian_high"]
    assert df.loc[first, "ema_fast"] > df.loc[first, "ema_slow"] > df.loc[first, "ema_long"]
    assert df.loc[first, "atr_pct"] >= 0.003
    assert df.loc[first - 1, "close"] <= df.loc[first - 1, "donchian_high"]
    assert result.loc[first, "enter_tag"] == "turtle_breakout"


def test_exit_signal_exactly_on_channel_breakdown_candle():
    df = decline_frame()
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    result = strategy.populate_exit_trend(df.copy(), {"pair": "BTC/USDT"})

    expected = (df["close"] < df["donchian_low_exit"]) & (df["volume"] > 0)
    expected_idx = list(df.index[expected])
    signals = result["exit_long"].fillna(0)
    assert expected_idx
    assert list(signals.index[signals == 1]) == expected_idx
    first = expected_idx[0]
    assert first == 163
    assert df.loc[first, "close"] < df.loc[first, "donchian_low_exit"]
    assert df.loc[first - 1, "close"] >= df.loc[first - 1, "donchian_low_exit"]
    assert result.loc[first, "exit_tag"] == "turtle_exit"


def test_trend_filter_blocks_breakout_with_bearish_ema_stack():
    closes = [120 - i * 0.15 + (0.5 if i % 2 == 0 else -0.5) for i in range(130)] + [125]
    df = build_candles(closes, [c + 1 for c in closes], [c - 1 for c in closes])
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    assert df.loc[130, "close"] > df.loc[130, "donchian_high"]
    assert df.loc[130, "atr_pct"] >= 0.003
    assert not (df.loc[130, "ema_fast"] > df.loc[130, "ema_slow"] > df.loc[130, "ema_long"])

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    assert (result["enter_long"].fillna(0) == 0).all()


def test_volatility_floor_blocks_low_atr_breakout():
    closes = [100 + i * 0.01 for i in range(150)]
    df = build_candles(closes, [c + 0.001 for c in closes], [c - 0.001 for c in closes])
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    breakout = (
        (df["close"] > df["donchian_high"])
        & (df["ema_fast"] > df["ema_slow"])
        & (df["ema_slow"] > df["ema_long"])
    )
    assert breakout.any()
    assert (df.loc[breakout, "atr_pct"] < 0.003).all()

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    assert (result["enter_long"].fillna(0) == 0).all()


def test_zero_volume_blocks_entry_and_exit():
    strategy = make_strategy()

    entry_df = breakout_frame()
    entry_df["volume"] = 0.0
    entry_df = strategy.populate_indicators(entry_df, {"pair": "BTC/USDT"})
    entry = strategy.populate_entry_trend(entry_df, {"pair": "BTC/USDT"})
    assert (entry["enter_long"].fillna(0) == 0).all()

    exit_df = decline_frame()
    exit_df["volume"] = 0.0
    exit_df = strategy.populate_indicators(exit_df, {"pair": "BTC/USDT"})
    exit_out = strategy.populate_exit_trend(exit_df, {"pair": "BTC/USDT"})
    assert (exit_out["exit_long"].fillna(0) == 0).all()


def test_warmup_nan_rows_never_signal():
    strategy = make_strategy()
    df = breakout_frame()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})
    entry = strategy.populate_entry_trend(df.copy(), {"pair": "BTC/USDT"})
    exit_out = strategy.populate_exit_trend(df.copy(), {"pair": "BTC/USDT"})

    warm = df[["donchian_high", "ema_fast", "ema_slow", "ema_long", "atr_pct"]].isna().any(axis=1)
    assert (entry.loc[warm, "enter_long"].fillna(0) == 0).all()
    assert (entry["enter_long"].fillna(0).iloc[:99] == 0).all()
    assert (exit_out.loc[df["donchian_low_exit"].isna(), "exit_long"].fillna(0) == 0).all()
    assert (exit_out["exit_long"].fillna(0).iloc[:24] == 0).all()


def test_signals_are_binary_with_tags_and_no_short_columns():
    strategy = make_strategy()
    df = breakout_frame()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})
    df = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    df = strategy.populate_exit_trend(df, {"pair": "BTC/USDT"})

    assert set(df["enter_long"].fillna(0).unique()) <= {0, 1}
    assert set(df["exit_long"].fillna(0).unique()) <= {0, 1}
    assert "enter_short" not in df.columns
    assert "exit_short" not in df.columns
    assert set(df.loc[df["enter_long"] == 1, "enter_tag"]) == {"turtle_breakout"}


def test_static_rails_contract():
    strategy = make_strategy()
    assert strategy.stoploss == -0.05
    assert strategy.minimal_roi == {}
    assert strategy.can_short is False
    assert strategy.timeframe == "1h"
    assert strategy.INTERFACE_VERSION == 3
    assert strategy.process_only_new_candles is True
    assert strategy.use_exit_signal is True
    assert strategy.exit_profit_only is False
    assert strategy.ignore_roi_if_entry_signal is False
    assert strategy.startup_candle_count == 400


def test_protections_are_identical_to_ema_cross_baseline():
    strategy = make_strategy()
    baseline = EmaCrossBaseline(
        {"strategy": "EmaCrossBaseline", "stake_currency": "USDT", "dry_run": True}
    )
    assert strategy.protections == baseline.protections
    assert strategy.protections == [
        {"method": "CooldownPeriod", "stop_duration_candles": 2},
        {
            "method": "StoplossGuard",
            "lookback_period_candles": 24,
            "trade_limit": 2,
            "stop_duration_candles": 4,
            "required_profit": 0.0,
            "only_per_pair": False,
        },
        {
            "method": "MaxDrawdown",
            "calculation_mode": "equity",
            "lookback_period_candles": 168,
            "trade_limit": 5,
            "stop_duration_candles": 24,
            "max_allowed_drawdown": 0.2,
        },
    ]


def test_resolver_loads_strategy_from_user_data_dir():
    strategy = StrategyResolver.load_strategy(
        {
            "strategy": "TurtleBreakout",
            "user_data_dir": (BOT_DIR / "user_data").resolve(),
            "stake_currency": "USDT",
            "dry_run": True,
        }
    )
    assert type(strategy).__name__ == "TurtleBreakout"
    assert strategy.startup_candle_count == 400


def test_freqtrade_list_strategies_reports_ok():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "freqtrade",
            "list-strategies",
            "-c",
            str(BOT_DIR / "config.json"),
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "COLUMNS": "200"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert any(
        "TurtleBreakout" in line and "OK" in line for line in result.stdout.splitlines()
    ), result.stdout
