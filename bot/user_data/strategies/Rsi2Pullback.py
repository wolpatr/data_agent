"""v0.3 reference arm: Connors RSI(2) pullback above the 200-bar SMA.

Short-term mean-reversion / oscillator family grounded in Connors & Alvarez
(2008) and the StockCharts RSI(2) rules: buy above the trend SMA when RSI(2)
closes below 10, exit on the first close above the 5-period SMA. The 200-bar
SMA is the hourly analogue of the original 200-day filter; the
expected-reversion floor encodes the 0.20% round-trip taker cost plus buffer.
Carries the v0.1 risk rails verbatim (the mandatory stoploss overrides
Connors' no-stop stock-index rule).
"""
import talib.abstract as ta
from freqtrade.strategy import IStrategy
from pandas import DataFrame
from technical.qtpylib import crossed_above


class Rsi2Pullback(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "1h"
    can_short = False

    minimal_roi = {}
    stoploss = -0.05

    process_only_new_candles = True
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    startup_candle_count = 220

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
        dataframe["sma_trend"] = ta.SMA(dataframe, timeperiod=200)
        dataframe["sma_exit"] = ta.SMA(dataframe, timeperiod=5)
        dataframe["rsi2"] = ta.RSI(dataframe, timeperiod=2)
        dataframe["expected_reversion"] = (
            dataframe["sma_exit"] - dataframe["close"]
        ) / dataframe["close"]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = 0
        dataframe["enter_tag"] = None
        mask = (
            (dataframe["close"] > dataframe["sma_trend"])
            & (dataframe["rsi2"] < 10.0)
            & (dataframe["expected_reversion"] >= 0.003)
            & (dataframe["volume"] > 0)
        )
        dataframe.loc[mask, "enter_long"] = 1
        dataframe.loc[mask, "enter_tag"] = "rsi2_pullback"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = 0
        dataframe["exit_tag"] = None
        mask = crossed_above(dataframe["close"], dataframe["sma_exit"]) & (
            dataframe["volume"] > 0
        )
        dataframe.loc[mask, "exit_long"] = 1
        dataframe.loc[mask, "exit_tag"] = "sma5_cross"
        return dataframe
