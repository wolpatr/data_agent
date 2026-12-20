"""v0.3 reference arm: lower-Bollinger-band fade with middle-band exit.

Mean-reversion family grounded in Day et al. (2023, Applied Economics
Letters) on Bitcoin Bollinger Bands and the StockCharts Bollinger Bands
definition (20-period SMA middle, +/- 2 population standard deviations).
The expected-reversion floor encodes the repo's 0.20% round-trip taker cost
plus buffer. Carries the v0.1 risk rails verbatim so comparisons stay clean.
"""
import talib.abstract as ta
from freqtrade.strategy import IStrategy
from pandas import DataFrame
from technical.qtpylib import crossed_above


class BollingerReversion(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "1h"
    can_short = False

    minimal_roi = {}
    stoploss = -0.05

    process_only_new_candles = True
    use_exit_signal = True
    exit_profit_only = False
    ignore_roi_if_entry_signal = False

    startup_candle_count = 100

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
        bands = ta.BBANDS(
            dataframe, timeperiod=20, nbdevup=2.0, nbdevdn=2.0, matype=0
        )
        dataframe["bb_mid"] = bands["middleband"]
        dataframe["bb_upper"] = bands["upperband"]
        dataframe["bb_lower"] = bands["lowerband"]
        dataframe["expected_reversion"] = (
            dataframe["bb_mid"] - dataframe["close"]
        ) / dataframe["close"]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = 0
        dataframe["enter_tag"] = None
        mask = (
            (dataframe["close"] < dataframe["bb_lower"])
            & (dataframe["expected_reversion"] >= 0.003)
            & (dataframe["volume"] > 0)
        )
        dataframe.loc[mask, "enter_long"] = 1
        dataframe.loc[mask, "enter_tag"] = "bollinger_lower_fade"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = 0
        dataframe["exit_tag"] = None
        mask = crossed_above(dataframe["close"], dataframe["bb_mid"]) & (
            dataframe["volume"] > 0
        )
        dataframe.loc[mask, "exit_long"] = 1
        dataframe.loc[mask, "exit_tag"] = "bollinger_mid_cross"
        return dataframe
