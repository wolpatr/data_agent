from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from dashboard_helpers import extract_csrf, login, make_app
from fastapi.testclient import TestClient

from bot.dashboard.interventions import (
    HEADER,
    append_intervention,
    format_row,
    read_interventions,
    validate_reason,
)


def intervention_file(tmp_path):
    path = tmp_path / "docs" / "interventions.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        HEADER
        + "| 2026-11-09 18:52Z | Re-arm (started trading) | `POST /api/v1/start` | "
        "first-run smoke | stopped → running |\n",
        encoding="utf-8",
    )
    return path


def post_action(client, action, csrf, **fields):
    data = {"csrf_token": csrf, "confirm": "yes", "reason": "operator test"}
    data.update(fields)
    return client.post(f"/actions/{action}", data=data, follow_redirects=False)


def test_start_pause_stop_call_exact_upstream_and_append_after_success(tmp_path):
    path = intervention_file(tmp_path)
    app, _settings, bot = make_app(tmp_path)
    bot.state = "stopped"
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        csrf = extract_csrf(client.get("/").text)

        started = post_action(client, "start", csrf, reason="planned re-arm")
        assert started.status_code == 200
        assert "Re-arm (started trading) succeeded" in started.text
        start_calls = [c for c in bot.calls if c["path"] == "/api/v1/start"]
        assert len(start_calls) == 1 and start_calls[0]["method"] == "POST"
        content = path.read_text(encoding="utf-8")
        assert content.startswith("# Manual interventions log")
        assert "| 2026-11-09 18:52Z |" in content
        assert "| Re-arm (started trading) | `POST /api/v1/start` | planned re-arm | stopped → running |" in content

        assert bot.state == "running"
        paused = post_action(client, "pause", csrf, reason="news event")
        assert paused.status_code == 200
        pause_calls = [c for c in bot.calls if c["path"] == "/api/v1/pause"]
        assert len(pause_calls) == 1 and pause_calls[0]["method"] == "POST"
        content = path.read_text(encoding="utf-8")
        assert "| Pause entries | `POST /api/v1/pause` | news event | running → paused |" in content

        # Stopping while paused is allowed; stop explicitly does not close positions.
        stopped = post_action(client, "stop", csrf, reason="maintenance")
        assert stopped.status_code == 200
        stop_calls = [c for c in bot.calls if c["path"] == "/api/v1/stop"]
        assert len(stop_calls) == 1 and stop_calls[0]["method"] == "POST"
        assert bot.state == "stopped"
        assert "| Full stop | `POST /api/v1/stop` | maintenance | paused → stopped |" in path.read_text(
            encoding="utf-8"
        )
        # The historical row and one row per successful action only.
        rows = [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("| 20")]
        assert len(rows) == 4


def test_state_preconditions_prevent_invalid_actions_and_logging(tmp_path):
    path = intervention_file(tmp_path)
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        csrf = extract_csrf(client.get("/").text)

        start_while_running = post_action(client, "start", csrf)
        assert start_while_running.status_code == 409
        assert not any(c["path"] == "/api/v1/start" for c in bot.calls)

        stop = post_action(client, "stop", csrf, reason="stop for test")
        assert stop.status_code == 200
        assert bot.state == "stopped"
        mutating_after_stop = [
            call for call in bot.calls if call["method"] == "POST" and call["path"] != "/api/v1/pair_candles"
        ]
        assert [call["path"] for call in mutating_after_stop] == ["/api/v1/stop"]

        pause_while_stopped = post_action(client, "pause", csrf)
        assert pause_while_stopped.status_code == 409
        stop_again = post_action(client, "stop", csrf)
        assert stop_again.status_code == 409
        force_stopped = post_action(client, "force-exit", csrf, tradeid="1")
        assert force_stopped.status_code == 409
        mutating_later = [
            call for call in bot.calls if call["method"] == "POST" and call["path"] != "/api/v1/pair_candles"
        ]
        assert mutating_later == mutating_after_stop
        assert path.read_text(encoding="utf-8").count("stop for test") == 1


def test_force_exit_only_single_open_trade_and_logs_exact_body(tmp_path):
    path = intervention_file(tmp_path)
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        csrf = extract_csrf(client.get("/").text)

        rejected_all = post_action(client, "force-exit", csrf, tradeid="all")
        assert rejected_all.status_code == 400
        assert "numeric open trade id" in rejected_all.text
        assert not any(c["path"] == "/api/v1/forceexit" for c in bot.calls)

        missing_id = post_action(client, "force-exit", csrf, tradeid="999")
        assert missing_id.status_code == 409
        assert "not currently open" in missing_id.text
        assert not any(c["path"] == "/api/v1/forceexit" for c in bot.calls)

        response = post_action(client, "force-exit", csrf, tradeid="1", reason="risk off")
        assert response.status_code == 200
        force_calls = [c for c in bot.calls if c["path"] == "/api/v1/forceexit"]
        assert len(force_calls) == 1
        assert force_calls[0]["method"] == "POST"
        assert force_calls[0]["json"] == {"tradeid": "1", "ordertype": "market"}
        assert bot.last_forceexit_body == {"tradeid": "1", "ordertype": "market"}
        assert bot.open_trades == []
        assert "| Force-exit trade #1 | `POST /api/v1/forceexit` | risk off | running → running |" in path.read_text(
            encoding="utf-8"
        )


def test_confirmation_and_reason_validation_before_upstream_call(tmp_path):
    path = intervention_file(tmp_path)
    app, _settings, bot = make_app(tmp_path)
    bot.state = "stopped"
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        csrf = extract_csrf(client.get("/").text)

        no_confirm = client.post(
            "/actions/start",
            data={"csrf_token": csrf, "reason": "missing confirmation"},
            follow_redirects=False,
        )
        assert no_confirm.status_code == 400
        assert "Confirmation is required" in no_confirm.text

        no_reason = post_action(client, "start", csrf, reason="   ")
        assert no_reason.status_code == 400
        assert "non-empty reason" in no_reason.text

        newline_reason = post_action(client, "start", csrf, reason="line one\nline two")
        assert newline_reason.status_code == 400
        assert "single line" in newline_reason.text

        assert not any(c["path"] == "/api/v1/start" for c in bot.calls)
        assert path.read_text(encoding="utf-8") == intervention_file(tmp_path).read_text(encoding="utf-8")


def test_upstream_failure_shows_error_and_does_not_append_intervention(tmp_path):
    path = intervention_file(tmp_path)
    app, _settings, bot = make_app(tmp_path)
    bot.state = "running"
    bot.failures["/api/v1/forceexit"] = (
        502,
        {"error": "Error querying /api/v1/forceexit: trader is not running"},
    )
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        csrf = extract_csrf(client.get("/").text)
        before = path.read_text(encoding="utf-8")
        response = post_action(client, "stop", csrf, reason="will fail upstream")
        # stop succeeds, so now exercise the failing upstream on force-exit.
        assert response.status_code == 200
        before_force = path.read_text(encoding="utf-8")
        bot.state = "running"
        failure = post_action(client, "force-exit", csrf, tradeid="1", reason="must not log")
        assert failure.status_code == 502
        assert "Upstream action failed" in failure.text
        assert "trader is not running" in failure.text
        assert "must not log" not in path.read_text(encoding="utf-8")
        assert path.read_text(encoding="utf-8") == before_force
        assert before_force != before


def test_forbidden_actions_have_no_routes(tmp_path):
    app, _settings, _bot = make_app(tmp_path)
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        csrf = extract_csrf(client.get("/").text)
        for action in ("forceenter", "force-entry", "delete-trade", "cancel-open-order", "reload_config", "proxy"):
            response = post_action(client, action, csrf)
            assert response.status_code == 404
        assert client.get("/api/v1/forceenter").status_code == 404
        assert client.delete("/api/v1/trades/1").status_code in {404, 405}
        assert client.post("/api/v1/reload_config").status_code == 404


def test_intervention_writer_format_escaping_and_lock(tmp_path):
    path = tmp_path / "docs" / "interventions.md"
    path.parent.mkdir(parents=True)
    path.write_text(HEADER + "| existing | row | kept | intact | here |", encoding="utf-8")
    import datetime as dt

    stamp = dt.datetime(2026, 12, 20, 14, 0, 5, tzinfo=dt.UTC)
    row = format_row(
        action="Pause entries",
        command="`POST /api/v1/pause`",
        reason="a | b",
        before_state="running",
        after_state="paused",
        timestamp=stamp,
    )
    assert row == "| 2026-12-20 14:00:05Z | Pause entries | `POST /api/v1/pause` | a \\| b | running → paused |"
    append_intervention(
        path,
        action="Pause entries",
        command="`POST /api/v1/pause`",
        reason="a | b",
        before_state="running",
        after_state="paused",
        timestamp=stamp,
    )
    text = path.read_text(encoding="utf-8")
    assert "| existing | row | kept | intact | here |\n" in text
    assert row + "\n" in text
    parsed = read_interventions(path)
    assert parsed[0]["reason"] == "a | b"
    assert parsed[1]["action"] == "row"

    tricky_reason = "a \\| b\\c"
    append_intervention(
        path,
        action="Pause entries",
        command="`POST /api/v1/pause`",
        reason=tricky_reason,
        before_state="running",
        after_state="paused",
        timestamp=stamp,
    )
    parsed = read_interventions(path)
    assert parsed[0]["reason"] == tricky_reason
    assert parsed[1]["reason"] == "a | b"

    with pytest.raises(ValueError):
        validate_reason("")
    with pytest.raises(ValueError):
        validate_reason("two\nlines")


def test_concurrent_intervention_appends_are_serialized(tmp_path):
    path = tmp_path / "docs" / "interventions.md"
    path.parent.mkdir(parents=True)
    path.write_text(HEADER, encoding="utf-8")

    def writer(index: int) -> str:
        return append_intervention(
            path,
            action="Pause entries",
            command="`POST /api/v1/pause`",
            reason=f"reason {index}",
            before_state="running",
            after_state="paused",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(writer, range(16)))
    assert len(results) == 16
    rows = [line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("| 20")]
    assert len(rows) == 16
    assert all(line.count(" | ") >= 4 for line in rows)


def test_intervention_reader_and_writer_tolerate_truncated_utf8(tmp_path):
    path = tmp_path / "docs" / "interventions.md"
    path.parent.mkdir(parents=True)
    partial = "| 2026-12-20 14:00:00Z | Partial | cmd | reason é".encode("utf-8")[:-1]
    path.write_bytes(HEADER.encode("utf-8") + partial)

    assert read_interventions(path) == []

    append_intervention(
        path,
        action="Pause entries",
        command="`POST /api/v1/pause`",
        reason="recovered",
        before_state="running",
        after_state="paused",
    )
    parsed = read_interventions(path)
    assert parsed[0]["reason"] == "recovered"


@pytest.mark.parametrize("sep", ["\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_intervention_fields_reject_all_line_separators(sep):
    with pytest.raises(ValueError):
        validate_reason(f"pause{sep}entries")
    with pytest.raises(ValueError):
        format_row(
            action=f"Pause{sep}entries",
            command="`POST /api/v1/pause`",
            reason="test",
            before_state="running",
            after_state="paused",
        )


def test_intervention_writer_creates_missing_file_with_header(tmp_path):
    path = tmp_path / "new" / "interventions.md"
    row = append_intervention(
        path,
        action="Full stop",
        command="`POST /api/v1/stop`",
        reason="test",
        before_state="running",
        after_state="stopped",
    )
    content = Path(path).read_text(encoding="utf-8")
    assert content.startswith("# Manual interventions log")
    assert row in content
