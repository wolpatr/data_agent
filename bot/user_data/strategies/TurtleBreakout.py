"""Research-grounded trend arm: Donchian breakout with EMA 30/60/100 gate.

Grounded in Fang et al. (2022) §5.3 "Extended Turtle" (EMA 30/60/100 trend
gate), Kamrat et al. (2018), Faith's original Turtle rules (Donchian channel
entry/exit), and Hudson & Urquhart (2021) / Deprez & Frömmel (2024) on
channel breakouts. Long-only spot, 1h closed-candle signals, same rails as
EmaCrossBaseline so comparisons isolate the signal family.
"""

import talib.abstract as ta
from freqtrade.strategy import IStrategy
from pandas import DataFrame


class TurtleBreakout(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "1h"
    can_short = False

    minimal_roi = {}
    stoploss = -0.05

    process_only_new_candles = True
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    startup_candle_count = 400

    entry_channel = 24
    exit_channel = 12
    ema_fast_period = 30
    ema_slow_period = 60
    ema_long_period = 100
    atr_period = 14
    min_atr_pct = 0.003

    @property
    def protections(self):
        return [
            {
                "method": "CooldownPeriod",
                "stop_duration_candles": 2,
            },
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

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema_fast"] = ta.EMA(dataframe, timeperiod=self.ema_fast_period)
        dataframe["ema_slow"] = ta.EMA(dataframe, timeperiod=self.ema_slow_period)
        dataframe["ema_long"] = ta.EMA(dataframe, timeperiod=self.ema_long_period)
        # Prior N closed candles, excluding the current candle (causal channel).
        dataframe["donchian_high"] = (
            dataframe["high"].shift(1).rolling(self.entry_channel).max()
        )
        dataframe["donchian_low_exit"] = (
            dataframe["low"].shift(1).rolling(self.exit_channel).min()
        )
        dataframe["atr14"] = ta.ATR(dataframe, timeperiod=self.atr_period)
        dataframe["atr_pct"] = dataframe["atr14"] / dataframe["close"]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = 0
        dataframe["enter_tag"] = None
        dataframe.loc[
            (dataframe["close"] > dataframe["donchian_high"])
            & (dataframe["ema_fast"] > dataframe["ema_slow"])
            & (dataframe["ema_slow"] > dataframe["ema_long"])
            & (dataframe["atr_pct"] >= self.min_atr_pct)
            & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "turtle_breakout")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = 0
        dataframe["exit_tag"] = None
        dataframe.loc[
            (dataframe["close"] < dataframe["donchian_low_exit"])
            & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "turtle_exit")
        return dataframe
