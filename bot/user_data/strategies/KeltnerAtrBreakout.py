"""Research-grounded volatility/trend arm: Keltner Channel breakout.

Grounded in Cohen (2023, Journal of Forecasting) on ATR/Keltner systems in
crypto (long trades outperform shorts) and the modern StockCharts Keltner
definition: EMA 20 middle band +/- 2 * ATR(10). Entry is a close crossing
above the upper band in an EMA20 > EMA50 uptrend; exit is a close crossing
back below the middle EMA. Long-only spot, 1h closed-candle signals, same
rails as EmaCrossBaseline.
"""

import talib.abstract as ta
from freqtrade.strategy import IStrategy
from pandas import DataFrame
from technical.qtpylib import crossed_above, crossed_below


class KeltnerAtrBreakout(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "1h"
    can_short = False

    minimal_roi = {}
    stoploss = -0.05

    process_only_new_candles = True
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    startup_candle_count = 200

    ema_period = 20
    trend_ema_period = 50
    atr_period = 10
    atr_mult = 2.0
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
        dataframe["ema20"] = ta.EMA(dataframe, timeperiod=self.ema_period)
        dataframe["ema50"] = ta.EMA(dataframe, timeperiod=self.trend_ema_period)
        dataframe["atr10"] = ta.ATR(dataframe, timeperiod=self.atr_period)
        dataframe["kc_mid"] = dataframe["ema20"]
        dataframe["kc_upper"] = dataframe["ema20"] + self.atr_mult * dataframe["atr10"]
        dataframe["kc_lower"] = dataframe["ema20"] - self.atr_mult * dataframe["atr10"]
        dataframe["atr_pct"] = dataframe["atr10"] / dataframe["close"]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = 0
        dataframe["enter_tag"] = None
        dataframe.loc[
            crossed_above(dataframe["close"], dataframe["kc_upper"])
            & (dataframe["ema20"] > dataframe["ema50"])
            & (dataframe["atr_pct"] >= self.min_atr_pct)
            & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "keltner_breakout")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = 0
        dataframe["exit_tag"] = None
        dataframe.loc[
            crossed_below(dataframe["close"], dataframe["kc_mid"])
            & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "keltner_mid_exit")
        return dataframe
