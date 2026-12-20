import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
from EmaCrossBaseline import EmaCrossBaseline
from freqtrade.resolvers.strategy_resolver import StrategyResolver
from KeltnerAtrBreakout import KeltnerAtrBreakout
from technical.qtpylib import crossed_above, crossed_below

BOT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BOT_DIR.parent
CONFIG = {"strategy": "KeltnerAtrBreakout", "stake_currency": "USDT", "dry_run": True}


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
    return KeltnerAtrBreakout(CONFIG)


def breakout_frame():
    """Flat oscillation, gentle uptrend, then a close above the upper band."""
    closes = [100 + (1.0 if i % 2 == 0 else -1.0) for i in range(80)]
    for i in range(1, 30):
        closes.append(100 + i * 0.5)
    closes += [120, 125, 130]
    return build_candles(closes, [c + 1 for c in closes], [c - 1 for c in closes])


def breakdown_frame():
    """Uptrend then a sharp decline through the middle EMA."""
    closes = [100 + i * 0.5 for i in range(80)] + [150, 140, 130, 120]
    return build_candles(closes, [c + 1 for c in closes], [c - 1 for c in closes])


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
    closes = [100.0] * 60 + [100 + i * 0.5 for i in range(1, 41)]
    return build_candles(closes, [c + 0.7 for c in closes], [c - 0.7 for c in closes])


def test_indicators_match_reference_series():
    df = indicator_frame()
    result = make_strategy().populate_indicators(df.copy(), {"pair": "BTC/USDT"})

    for col, span in (("ema20", 20), ("ema50", 50)):
        expected = df["close"].ewm(span=span, adjust=False).mean()
        assert result[col].iloc[: span - 1].isna().all()
        pd.testing.assert_series_equal(
            result[col].iloc[span - 1 :], expected.iloc[span - 1 :], check_names=False
        )

    expected_atr = wilder_atr_reference(df, 10)
    assert result["atr10"].iloc[:10].isna().all()
    assert result["atr10"].iloc[10:].notna().all()
    pd.testing.assert_series_equal(result["atr10"], expected_atr, check_names=False)

    pd.testing.assert_series_equal(result["kc_mid"], result["ema20"], check_names=False)
    pd.testing.assert_series_equal(
        result["kc_upper"], result["ema20"] + 2.0 * expected_atr, check_names=False
    )
    pd.testing.assert_series_equal(
        result["kc_lower"], result["ema20"] - 2.0 * expected_atr, check_names=False
    )
    pd.testing.assert_series_equal(
        result["atr_pct"], expected_atr / df["close"], check_names=False
    )


def test_entry_signal_exactly_on_upper_band_cross_candle():
    df = breakout_frame()
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    result = strategy.populate_entry_trend(df.copy(), {"pair": "BTC/USDT"})

    expected = (
        crossed_above(df["close"], df["kc_upper"])
        & (df["ema20"] > df["ema50"])
        & (df["atr_pct"] >= 0.003)
        & (df["volume"] > 0)
    )
    expected_idx = list(df.index[expected])
    signals = result["enter_long"].fillna(0)
    assert expected_idx
    assert list(signals.index[signals == 1]) == expected_idx
    first = expected_idx[0]
    assert first == 101
    assert df.loc[first, "close"] > df.loc[first, "kc_upper"]
    assert df.loc[first - 1, "close"] <= df.loc[first - 1, "kc_upper"]
    assert df.loc[first, "ema20"] > df.loc[first, "ema50"]
    assert df.loc[first, "atr_pct"] >= 0.003
    assert result.loc[first, "enter_tag"] == "keltner_breakout"


def test_exit_signal_exactly_on_middle_band_cross_candle():
    df = breakdown_frame()
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    result = strategy.populate_exit_trend(df.copy(), {"pair": "BTC/USDT"})

    expected = crossed_below(df["close"], df["kc_mid"]) & (df["volume"] > 0)
    expected_idx = list(df.index[expected])
    signals = result["exit_long"].fillna(0)
    assert expected_idx
    assert list(signals.index[signals == 1]) == expected_idx
    first = expected_idx[0]
    assert first == 82
    assert df.loc[first, "close"] < df.loc[first, "kc_mid"]
    assert df.loc[first - 1, "close"] >= df.loc[first - 1, "kc_mid"]
    assert result.loc[first, "exit_tag"] == "keltner_mid_exit"


def test_trend_filter_blocks_upper_band_cross_without_ema20_above_ema50():
    closes = [120 - i * 0.2 + (0.5 if i % 2 == 0 else -0.5) for i in range(90)] + [105, 110, 115]
    df = build_candles(closes, [c + 1 for c in closes], [c - 1 for c in closes])
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    cross = crossed_above(df["close"], df["kc_upper"])
    assert cross.any()
    assert (df.loc[cross, "atr_pct"] >= 0.003).all()
    assert not (df.loc[cross, "ema20"] > df.loc[cross, "ema50"]).any()

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    assert (result["enter_long"].fillna(0) == 0).all()


def test_volatility_floor_blocks_low_atr_upper_band_cross():
    closes = [100 + (0.005 if i % 2 == 0 else -0.005) for i in range(80)] + [100.06]
    df = build_candles(closes, [c + 0.01 for c in closes], [c - 0.01 for c in closes])
    strategy = make_strategy()
    df = strategy.populate_indicators(df, {"pair": "BTC/USDT"})

    cross = crossed_above(df["close"], df["kc_upper"])
    assert cross.any()
    assert (df.loc[cross, "ema20"] > df.loc[cross, "ema50"]).all()
    assert (df.loc[cross, "atr_pct"] < 0.003).all()

    result = strategy.populate_entry_trend(df, {"pair": "BTC/USDT"})
    assert (result["enter_long"].fillna(0) == 0).all()


def test_zero_volume_blocks_entry_and_exit():
    strategy = make_strategy()

    entry_df = breakout_frame()
    entry_df["volume"] = 0.0
    entry_df = strategy.populate_indicators(entry_df, {"pair": "BTC/USDT"})
    entry = strategy.populate_entry_trend(entry_df, {"pair": "BTC/USDT"})
    assert (entry["enter_long"].fillna(0) == 0).all()

    exit_df = breakdown_frame()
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

    warm_entry = df[["ema20", "ema50", "atr10", "kc_upper", "atr_pct"]].isna().any(axis=1)
    assert (entry.loc[warm_entry, "enter_long"].fillna(0) == 0).all()
    assert (entry["enter_long"].fillna(0).iloc[:49] == 0).all()
    assert (exit_out.loc[df["kc_mid"].isna(), "exit_long"].fillna(0) == 0).all()
    assert (exit_out["exit_long"].fillna(0).iloc[:19] == 0).all()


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
    assert set(df.loc[df["enter_long"] == 1, "enter_tag"]) == {"keltner_breakout"}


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
    assert strategy.startup_candle_count == 200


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
            "strategy": "KeltnerAtrBreakout",
            "user_data_dir": (BOT_DIR / "user_data").resolve(),
            "stake_currency": "USDT",
            "dry_run": True,
        }
    )
    assert type(strategy).__name__ == "KeltnerAtrBreakout"
    assert strategy.startup_candle_count == 200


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
        "KeltnerAtrBreakout" in line and "OK" in line for line in result.stdout.splitlines()
    ), result.stdout
