import json

from bot.dashboard.decisions import (
    correlate_decisions,
    filter_decisions,
    live_decision_context,
    load_decisions,
)


def record(strategy="EmaCrossBaseline", pair="BTC/USDT", candle="2026-12-20T13:00:00Z", action="HOLD", **extra):
    payload = {
        "schema_version": 1,
        "strategy": strategy,
        "pair": pair,
        "candle_start": candle,
        "candle_close": "2026-12-20T14:00:00Z",
        "action": action,
        "reasons": ["no entry: no golden cross", "no exit: EMA12 >= EMA26"],
        "context": {},
        "signal": {"enter_long": 1 if action == "ENTER" else 0, "exit_long": 1 if action == "EXIT" else 0},
    }
    payload.update(extra)
    return payload


def test_load_decisions_dedupes_sorts_and_tolerates_malformed_lines(tmp_path):
    (tmp_path / "decisions-2026-12-20.jsonl").write_text(
        "\n".join(
            [
                json.dumps(record(candle="2026-12-20T12:00:00Z", action="HOLD")),
                json.dumps(record(candle="2026-12-20T13:00:00Z", action="ENTER")),
                "{not valid json",
                "[]",
                json.dumps(record(candle="2026-12-20T13:00:00Z", action="ENTER", reasons=["newer duplicate"])),
            ]
        )
        + "\npartial-line-without-newline",
        encoding="utf-8",
    )
    feed = load_decisions(tmp_path)
    assert len(feed.records) == 2
    assert feed.malformed == 3
    assert feed.records[0]["candle_start"] == "2026-12-20T13:00:00Z"
    assert feed.records[0]["reasons"] == ["newer duplicate"]
    assert feed.records[1]["candle_start"] == "2026-12-20T12:00:00Z"
    assert feed.files == ["decisions-2026-12-20.jsonl"]


def test_load_decisions_missing_directory_is_empty(tmp_path):
    feed = load_decisions(tmp_path / "missing")
    assert feed.records == []
    assert feed.malformed == 0


def test_load_decisions_limits_newest_records_across_files(tmp_path):
    (tmp_path / "decisions-2026-12-19.jsonl").write_text(
        json.dumps(record(candle="2026-12-19T13:00:00Z")) + "\n",
        encoding="utf-8",
    )
    newer_lines = [
        json.dumps(record(candle=f"2026-12-20T{hour:02d}:00:00Z"))
        for hour in range(1, 11)
    ]
    (tmp_path / "decisions-2026-12-20.jsonl").write_text(
        "\n".join(newer_lines) + "\n",
        encoding="utf-8",
    )
    feed = load_decisions(tmp_path, limit=3)
    assert [item["candle_start"] for item in feed.records] == [
        "2026-12-20T10:00:00Z",
        "2026-12-20T09:00:00Z",
        "2026-12-20T08:00:00Z",
    ]
    assert feed.files == ["decisions-2026-12-19.jsonl", "decisions-2026-12-20.jsonl"]


def test_filter_decisions_entries_exits_hold_and_all():
    records = [
        record(action="ENTER", candle="2026-12-20T10:00:00Z"),
        record(action="EXIT", candle="2026-12-20T11:00:00Z"),
        record(action="HOLD", candle="2026-12-20T12:00:00Z"),
    ]
    assert [r["action"] for r in filter_decisions(records, "all")] == ["ENTER", "EXIT", "HOLD"]
    assert [r["action"] for r in filter_decisions(records, "entries")] == ["ENTER"]
    assert [r["action"] for r in filter_decisions(records, "exits")] == ["EXIT"]
    assert [r["action"] for r in filter_decisions(records, "hold")] == ["HOLD"]


def test_correlate_decisions_matches_execution_at_or_after_candle_close():
    enter = record(action="ENTER", candle="2026-12-20T13:00:00Z")
    after_close = {
        "trade_id": 21,
        "pair": "BTC/USDT",
        "strategy": "EmaCrossBaseline",
        "open_date": "2026-12-20 14:00:05",
    }
    assert correlate_decisions([enter], open_trades=[after_close])[0]["trade_id"] == "21"
    too_early = {**after_close, "trade_id": 22, "open_date": "2026-12-20 13:59:59"}
    assert correlate_decisions([enter], open_trades=[too_early])[0]["trade_id"] is None
    next_candle = {**after_close, "trade_id": 23, "open_date": "2026-12-20 15:00:05"}
    assert correlate_decisions([enter], open_trades=[next_candle])[0]["trade_id"] is None


def test_correlate_decisions_links_trade_id_and_annotates_candle_time_lock():
    open_trade = {
        "trade_id": 11,
        "pair": "BTC/USDT",
        "strategy": "EmaCrossBaseline",
        "open_date": "2026-12-20 14:00:05",
    }
    locked = [
        {
            "pair": "BTC/USDT",
            "reason": "StoplossGuard",
            "lock_time": "2026-12-20 12:00:00",
            "lock_end_time": "2026-12-21 00:00:00",
        }
    ]
    enter_record = record(action="ENTER", candle="2026-12-20T13:00:00Z")
    linked = correlate_decisions([enter_record], open_trades=[open_trade])
    assert linked[0]["trade_id"] == "11"
    assert linked[0]["blocked_by"] is None

    blocked_lock = correlate_decisions(
        [record(action="ENTER", candle="2026-12-20T13:00:00Z")],
        open_trades=[],
        locks=locked,
    )
    assert blocked_lock[0]["blocked_by"] == "lock: StoplossGuard"

    later_lock = [
        {
            "pair": "BTC/USDT",
            "reason": "StoplossGuard",
            "lock_time": "2026-12-20 14:00:05",
            "lock_end_time": "2026-12-21 00:00:00",
        }
    ]
    after_candle = correlate_decisions(
        [record(action="ENTER", candle="2026-12-20T13:00:00Z")],
        open_trades=[],
        locks=later_lock,
    )
    assert after_candle[0]["blocked_by"] == "no trade recorded"

    expired_lock = [
        {
            "pair": "BTC/USDT",
            "reason": "StoplossGuard",
            "lock_time": "2026-12-20 10:00:00",
            "lock_end_time": "2026-12-20 12:59:59",
        }
    ]
    before_lock = correlate_decisions(
        [record(action="ENTER", candle="2026-12-20T13:00:00Z")],
        open_trades=[],
        locks=expired_lock,
    )
    assert before_lock[0]["blocked_by"] == "no trade recorded"

    boundary_lock = [
        {
            "pair": "BTC/USDT",
            "reason": "StoplossGuard",
            "lock_time": "2026-12-20 12:00:00",
            "lock_end_time": "2026-12-20 13:00:00",
        }
    ]
    at_lock_end = correlate_decisions(
        [record(action="ENTER", candle="2026-12-20T13:00:00Z")],
        open_trades=[],
        locks=boundary_lock,
    )
    assert at_lock_end[0]["blocked_by"] == "no trade recorded"

    historical_unmatched = correlate_decisions(
        [
            record(
                action="ENTER",
                candle="2026-12-20T15:00:00Z",
                candle_close="2026-12-20T16:00:00Z",
            )
        ],
        open_trades=[open_trade],
    )
    assert historical_unmatched[0]["blocked_by"] == "no trade recorded"

    no_trade = correlate_decisions(
        [record(action="ENTER", candle="2026-12-20T13:00:00Z")],
        open_trades=[],
    )
    assert no_trade[0]["blocked_by"] == "no trade recorded"

    exit_record = record(action="EXIT", candle="2026-12-20T13:00:00Z")
    closed_trade = {
        "trade_id": 12,
        "pair": "BTC/USDT",
        "strategy": "EmaCrossBaseline",
        "close_date": "2026-12-20 14:00:05",
    }
    exit_linked = correlate_decisions([exit_record], closed_trades=[closed_trade])
    assert exit_linked[0]["trade_id"] == "12"
    assert exit_linked[0]["blocked_by"] is None
    # Original input record was not mutated.
    assert "trade_id" not in enter_record


def test_correlate_decisions_does_not_link_hold_to_stoploss_close():
    hold_record = record(action="HOLD", candle="2026-12-20T13:00:00Z")
    stoploss_closed = {
        "trade_id": 31,
        "pair": "BTC/USDT",
        "strategy": "EmaCrossBaseline",
        "close_date": "2026-12-20 14:00:05",
    }
    linked = correlate_decisions([hold_record], closed_trades=[stoploss_closed])
    assert linked[0]["trade_id"] is None
    assert linked[0]["blocked_by"] is None


def test_live_decision_context_parses_pair_history_shape():
    payload = {
        "pair": "BTC/USDT",
        "timeframe": "1h",
        "columns": ["date", "close", "volume", "ema_fast", "ema_slow", "do_predict", "up", "&-up_flat"],
        "data": [
            ["2026-12-20T12:00:00Z", 46900.0, 1000.0, 46800.0, 46700.0, 1, 0.5, "up"],
            ["2026-12-20T13:00:00Z", 47500.0, 1200.0, 47100.0, 47000.0, 1, 0.42, "flat"],
        ],
        "last_analyzed": "2026-12-20T14:00:05Z",
    }
    context = live_decision_context(payload)
    assert context["pair"] == "BTC/USDT"
    assert context["prediction"] == "flat"
    assert context["up_proba"] == 0.42
    assert context["do_predict"] == 1
    assert context["columns"]["close"] == 47500.0
    assert context["columns"]["ema_fast"] == 47100.0
    assert context["last_analyzed"] == "2026-12-20T14:00:05Z"
    assert live_decision_context({"columns": [], "data": []}) is None
    assert live_decision_context(None) is None
