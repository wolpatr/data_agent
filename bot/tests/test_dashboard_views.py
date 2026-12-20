import datetime as dt
import json

import httpx
from dashboard_helpers import extract_csrf, login, make_app
from fastapi.testclient import TestClient

from bot.dashboard.health import derive_state, parse_api_logs, scan_logfile


def test_derive_state_handles_stopped_nulls_fresh_stale_and_unreachable():
    now = dt.datetime(2026, 12, 20, 14, 5, 0, tzinfo=dt.UTC)
    stopped = derive_state(
        {"state": "stopped"},
        {
            "last_process": None,
            "last_process_ts": None,
            "bot_start": None,
            "bot_start_ts": None,
        },
        now=now,
        stale_after_seconds=300,
    )
    assert stopped["state"] == "stopped"
    assert stopped["label"] == "STOPPED"
    assert stopped["stale"] is False
    assert stopped["stale_warning"] is None

    fresh_ms = int((now - dt.timedelta(seconds=15)).timestamp() * 1000)
    running = derive_state(
        {"state": "running"},
        {"last_process_ts": fresh_ms, "bot_start_ts": int((now - dt.timedelta(hours=2)).timestamp() * 1000)},
        now=now,
        stale_after_seconds=300,
    )
    assert running["state"] == "running"
    assert running["stale"] is False
    assert running["last_process_age_seconds"] == 15
    assert running["uptime_seconds"] == 7200

    stale_ms = int((now - dt.timedelta(seconds=600)).timestamp() * 1000)
    stale = derive_state({"state": "running"}, {"last_process_ts": stale_ms}, now=now, stale_after_seconds=300)
    assert stale["stale"] is True
    assert "stale" in stale["stale_warning"].lower()

    stale_paused = derive_state(
        {"state": "paused"},
        {
            "last_process_ts": stale_ms,
            "bot_start_ts": int((now - dt.timedelta(hours=2)).timestamp() * 1000),
        },
        now=now,
        stale_after_seconds=300,
    )
    assert stale_paused["state"] == "paused"
    assert stale_paused["stale"] is True
    assert "stale" in stale_paused["stale_warning"].lower()
    assert stale_paused["uptime_seconds"] == 7200

    missing_health = derive_state({"state": "running"}, {}, now=now, stale_after_seconds=300)
    assert missing_health["stale"] is True
    assert "last_process" in missing_health["stale_warning"]

    unknown = derive_state({"state": "reload_config"}, {}, now=now, stale_after_seconds=300)
    assert unknown["state"] == "unknown"
    assert unknown["label"] == "UNKNOWN"
    assert unknown["stale"] is False
    assert unknown["stale_warning"] is None
    assert unknown["uptime_seconds"] is None

    unreachable = derive_state(None, None, now=now)
    assert unreachable["state"] == "unreachable"
    assert unreachable["label"] == "UNREACHABLE"


def test_scan_logfile_and_parse_api_logs_are_bounded_and_counted(tmp_path):
    logfile = tmp_path / "bot.log"
    logfile.write_text(
        "2026-12-20 13:55:00 - freqtrade - INFO - loop tick\n"
        "2026-12-20 13:56:00 - freqtrade - WARNING - weak candle data\n"
        "2026-12-20 13:57:00 - freqtrade - ERROR - first boom\n"
        "2026-12-20 13:58:00 - freqtrade - ERROR - second boom\n"
        "2026-12-20 13:59:00 - freqtrade - INFO - recovered\n",
        encoding="utf-8",
    )
    scan = scan_logfile(logfile, tail_lines=3)
    assert scan.exists is True
    assert scan.error_count == 2
    assert scan.warning_count == 1
    assert len(scan.entries) == 3
    assert scan.entries[0].message == "recovered"
    assert scan.entries[-1].level == "ERROR"
    missing = scan_logfile(tmp_path / "missing.log")
    assert missing.exists is False
    assert missing.entries == []

    api = parse_api_logs(
        {
            "logs": [
                ["2026-12-20 14:00:00", 1797775200000, "freqtrade", "ERROR", "API boom"],
                ["2026-12-20 14:00:01", 1797775201000, "freqtrade", "WARNING", "API warn"],
                ["2026-12-20 14:00:02", 1797775202000, "freqtrade", "INFO", "ok"],
            ]
        }
    )
    assert api.exists is True
    assert api.error_count == 1
    assert api.warning_count == 1
    assert api.entries[0].message == "freqtrade: ok"
    assert api.entries[-1].level == "ERROR"
    assert parse_api_logs(None).exists is False


def test_running_overview_renders_trades_decisions_health_logs_and_experiments_empty(tmp_path):
    app, settings, bot = make_app(tmp_path)
    bot.state = "running"
    bot.locks = [
        {
            "pair": "BTC/USDT",
            "reason": "StoplossGuard",
            "lock_end_time": "2026-12-21 00:00:00",
        }
    ]
    (tmp_path / "bot").mkdir(parents=True, exist_ok=True)
    (tmp_path / "bot" / "bot.log").write_text(
        "2026-12-20 13:50:00 - freqtrade - WARNING - logfile warning\n"
        "2026-12-20 13:51:00 - freqtrade - ERROR - logfile boom\n",
        encoding="utf-8",
    )
    audit_dir = tmp_path / "bot" / "user_data" / "audit"
    audit_dir.mkdir(parents=True)
    (audit_dir / "decisions-2026-12-20.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "schema_version": 1,
                        "strategy": "EmaCrossBaseline",
                        "pair": "BTC/USDT",
                        "candle_start": "2026-12-20T13:00:00Z",
                        "candle_close": "2026-12-20T14:00:00Z",
                        "action": "HOLD",
                        "reasons": ["no entry: no golden cross", "no exit: EMA12 >= EMA26"],
                        "context": {"ema_fast": 47100.0, "ema_slow": 47000.0},
                    }
                ),
                json.dumps(
                    {
                        "schema_version": 1,
                        "strategy": "EmaCrossBaseline",
                        "pair": "BTC/USDT",
                        "candle_start": "2026-12-20T12:00:00Z",
                        "candle_close": "2026-12-20T13:00:00Z",
                        "action": "ENTER",
                        "reasons": ["entry: golden cross with volume > 0"],
                        "context": {"ema_fast": 47100.0, "ema_slow": 47000.0},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        response = client.get("/")
        assert response.status_code == 200
        html = response.text
        assert "RUNNING" in html
        assert "DRY-RUN" in html
        assert 'id="bot-error"' not in html
        assert "BTC/USDT" in html
        assert "ema_exit" in html
        assert "freqai_up" in html
        assert "no entry: no golden cross" in html
        assert "entry: golden cross with volume &gt; 0" in html
        assert "StoplossGuard" in html
        assert "logfile boom" in html
        assert "API boom" in html
        assert "1 ERROR" in html
        assert "+1.25%" in html
        assert '<span class="metric-value">66.00%</span>' in html
        assert '<span class="metric-value">5.00%</span>' in html
        assert '<span class="metric-note">current 1.00%</span>' in html
        assert "+66.00%" not in html
        assert "+5.00%" not in html
        assert "+1.00%" not in html
        assert "No experiment runs yet" in html
        assert "SECRET_STRATEGY_SOURCE_CODE" not in html
        assert settings.password not in html
        assert settings.session_secret not in html
        for marker in (
            'name="viewport"',
            'id="status"',
            'id="open-trades"',
            'id="decisions"',
            'id="closed-trades"',
            'id="strategy-experiments"',
            'id="experiments"',
            'id="health"',
            'id="controls-title"',
            'id="force-exit-dialog"',
            "/static/app.css",
            "/static/app.js",
        ):
            assert marker in html


def test_stopped_with_null_health_renders_stopped_not_error(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "stopped"
    bot.open_trades = []
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        response = client.get("/")
        assert response.status_code == 200
        assert "STOPPED" in response.text
        assert 'id="bot-error"' not in response.text
        assert "No open trades" in response.text


def test_running_stale_health_shows_stale_warning(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    old_ms = int((dt.datetime.now(dt.UTC) - dt.timedelta(minutes=30)).timestamp() * 1000)
    bot.health_override = {
        "last_process": "2026-12-20 13:00:00",
        "last_process_ts": old_ms,
        "bot_start_ts": old_ms,
    }
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        html = client.get("/").text
        assert "looks stale" in html
        assert "RUNNING" in html


def test_partial_source_failure_preserves_previous_snapshot_sections(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    base_ms = int(dt.datetime.now(dt.UTC).timestamp() * 1000)
    bot.health_override = {
        "last_process": "2026-12-20 13:00:00",
        "last_process_ts": base_ms - 5_000,
        "bot_start": "2026-12-20 12:00:00",
        "bot_start_ts": base_ms - 7_200_000,
        "bot_startup": "2026-12-20 12:00:00",
        "bot_startup_ts": base_ms - 7_200_000,
    }
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        initial = client.get("/api/overview?refresh=1").json()
        assert initial["open_trades"][0]["trade_id"] == 1

        bot.failures["/api/v1/status"] = (502, {"error": "Error querying /api/v1/status: down"})
        bot.health_override = {**bot.health_override, "last_process_ts": base_ms - 1_000}
        partial_response = client.get("/api/overview?refresh=1")
        assert partial_response.status_code == 200
        partial = partial_response.json()
        assert any(err["source"] == "status" for err in partial["errors"])
        assert partial["open_trades"][0]["trade_id"] == 1

        bot.failures["/api/v1/health"] = (502, {"error": "Error querying /api/v1/health: down"})
        health_partial = client.get("/api/overview?refresh=1").json()
        assert any(err["source"] == "health" for err in health_partial["errors"])
        assert health_partial["state"]["state"] == "running"
        assert health_partial["state"]["stale"] is False
        assert health_partial["state"]["stale_warning"] is None
        assert health_partial["state"]["last_process_ts"] == partial["state"]["last_process_ts"]
        assert health_partial["state"]["bot_start_ts"] == partial["state"]["bot_start_ts"]
        assert health_partial["state"]["uptime_seconds"] is not None

        bot.unreachable = True
        down = client.get("/api/overview?refresh=1").json()
        assert down["from_snapshot"] is True
        assert down["open_trades"][0]["trade_id"] == 1
        assert down["state"]["last_process_ts"] == partial["state"]["last_process_ts"]
        assert down["state"]["bot_start_ts"] == partial["state"]["bot_start_ts"]


def test_partial_first_refresh_is_not_published_as_last_known_snapshot(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    bot.failures["/api/v1/status"] = (502, {"error": "Error querying /api/v1/status: down"})
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        first = client.get("/api/overview?refresh=1").json()
        assert any(err["source"] == "status" for err in first["errors"])
        assert first["reachable"] is True

        bot.unreachable = True
        down = client.get("/api/overview?refresh=1").json()
        assert down["from_snapshot"] is False
        assert down["snapshot_at"] is None
        assert down["open_trades"] == []
        html = client.get("/?refresh=1").text
        assert "No open trades." in html
        assert "in the last known snapshot" not in html


def test_unreachable_bot_renders_error_and_last_known_snapshot(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        first = client.get("/")
        assert first.status_code == 200
        assert "RUNNING" in first.text

        bot.unreachable = True
        second = client.get("/?refresh=1")
        assert second.status_code == 200
        html = second.text
        assert "UNREACHABLE" in html
        assert "last known snapshot" in html
        assert "Bot unreachable" in html
        assert "BTC/USDT" in html  # last known open trade snapshot remains readable
        assert "ema_exit" in html  # last known closed trades remain readable


def test_ping_failure_does_not_mask_successful_show_config(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    bot.failures["/api/v1/ping"] = httpx.ConnectError("ping timed out")
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        response = client.get("/")
        assert response.status_code == 200
        assert "RUNNING" in response.text
        assert "UNREACHABLE" not in response.text
        payload = client.get("/api/overview?refresh=1").json()
        assert payload["reachable"] is True
        assert payload["from_snapshot"] is False
        assert payload["state"]["state"] == "running"
        assert any(err["source"] == "ping" for err in payload["errors"])


def test_login_rejects_oversized_declared_form_body(tmp_path):
    app, _settings, _bot = make_app(tmp_path)
    with TestClient(app, base_url="http://testserver") as client:
        response = client.post("/login", content=b"x", headers={"Content-Length": "70000"})
        assert response.status_code == 413


def test_dashboard_starts_and_stays_usable_when_bot_unreachable(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.unreachable = True
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        response = client.get("/")
        assert response.status_code == 200
        html = response.text
        assert "UNREACHABLE" in html
        assert "Bot unreachable" in html
        assert "No open trades" in html
        assert "in the last known snapshot" not in html
        assert "No experiment runs yet" in html
        assert "Strategy information unavailable" in html
        assert "DRY-RUN" not in html
        payload = client.get("/api/overview").json()
        assert payload["mode_badge"] == ["unknown", "UNKNOWN"]
        assert payload["config"]["timeframe"] is None
        assert payload["config"]["dry_run"] is False


def test_unreachable_empty_snapshot_qualifies_last_known_only_with_snapshot(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    bot.open_trades = []
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        assert "in the last known snapshot" not in client.get("/?refresh=1").text
        bot.unreachable = True
        html = client.get("/?refresh=1").text
        assert "No open trades in the last known snapshot." in html


def test_unknown_bot_state_is_not_rendered_as_stopped(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "reload_config"
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        html = client.get("/").text
        assert 'data-state="unknown"' in html
        assert "state-pill state-unknown" in html
        assert "state-pill state-stopped" not in html
        payload = client.get("/api/overview?refresh=1").json()
        assert payload["state"]["state"] == "unknown"
        assert payload["state"]["label"] == "UNKNOWN"


def test_upstream_502_json_is_shown_without_blanking_page(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    bot.failures["/api/v1/profit"] = (
        502,
        {"error": "Error querying /api/v1/profit: profit backend down"},
    )
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        response = client.get("/")
        assert response.status_code == 200
        html = response.text
        assert "Error querying /api/v1/profit: profit backend down" in html
        assert "BTC/USDT" in html
        api = client.get("/api/overview")
        assert api.status_code == 200
        payload = api.json()
        assert any("profit backend down" in err["message"] for err in payload["errors"])


def test_empty_database_renders_clear_empty_states(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "stopped"
    bot.open_trades = []
    bot.closed_trades = []
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        html = client.get("/").text
        assert "No open trades" in html
        assert "No closed trades yet" in html
        assert "No decision records" in html
        assert "No active locks" in html
        assert "No interventions logged yet" in html
        assert "No experiment runs yet" in html


def test_experiment_magnitude_rates_render_unsigned_and_returns_keep_sign(tmp_path):
    app, _settings, _bot = make_app(tmp_path)
    exp_dir = tmp_path / "docs" / "experiments" / "exp-001"
    exp_dir.mkdir(parents=True)
    (exp_dir / "run.json").write_text(
        json.dumps(
            {
                "exp_id": "exp-001",
                "strategy": "EmaCrossBaseline",
                "test_fold_sharpe": 1.2,
                "metrics": {
                    "annualized_return": 0.31,
                    "max_drawdown": 0.12,
                    "winrate": 0.6,
                    "trade_count": 30,
                },
            }
        ),
        encoding="utf-8",
    )
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        html = client.get("/").text
        assert '<td data-label="Ann. return" class="num">+31.00%</td>' in html
        assert '<td data-label="Max DD" class="num">12.00%</td>' in html
        assert '<td data-label="Win rate" class="num">60.00%</td>' in html
        assert "+12.00%" not in html
        assert "+60.00%" not in html


def test_decision_filter_tabs_filter_server_rendered_records(tmp_path):
    app, _settings, _bot = make_app(tmp_path)
    audit_dir = tmp_path / "bot" / "user_data" / "audit"
    audit_dir.mkdir(parents=True)
    (audit_dir / "decisions-2026-12-20.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "strategy": "EmaCrossBaseline",
                        "pair": "BTC/USDT",
                        "candle_start": "2026-12-20T12:00:00Z",
                        "action": "ENTER",
                        "reasons": ["unique-enter-reason"],
                        "context": {},
                    }
                ),
                json.dumps(
                    {
                        "strategy": "EmaCrossBaseline",
                        "pair": "BTC/USDT",
                        "candle_start": "2026-12-20T13:00:00Z",
                        "action": "HOLD",
                        "reasons": ["unique-hold-reason"],
                        "context": {},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        entries = client.get("/?decision_filter=entries").text
        assert "unique-enter-reason" in entries
        assert "unique-hold-reason" not in entries
        hold = client.get("/?decision_filter=hold").text
        assert "unique-hold-reason" in hold
        assert "unique-enter-reason" not in hold
        assert extract_csrf(hold)
