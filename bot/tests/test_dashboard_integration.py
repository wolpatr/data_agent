import json

import httpx
from dashboard_helpers import MockBot, extract_csrf, login
from fastapi.testclient import TestClient

from bot.dashboard.app import create_app
from bot.dashboard.config import load_settings
from bot.dashboard.interventions import HEADER


def write_private_config(tmp_path):
    bot_dir = tmp_path / "bot"
    bot_dir.mkdir(parents=True, exist_ok=True)
    path = bot_dir / "config-private.json"
    path.write_text(
        json.dumps(
            {
                "api_server": {
                    "enabled": True,
                    "listen_ip_address": "127.0.0.1",
                    "listen_port": 8080,
                    "CORS_origins": [],
                    "jwt_secret_key": "s" * 40,
                    "username": "captain",
                    "password": "s3cret-pass",
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def test_full_dashboard_flow_controls_interventions_and_unreachable_snapshot(tmp_path):
    private = write_private_config(tmp_path)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    interventions = docs_dir / "interventions.md"
    interventions.write_text(HEADER, encoding="utf-8")
    audit_dir = tmp_path / "bot" / "user_data" / "audit"
    audit_dir.mkdir(parents=True)
    (audit_dir / "decisions-2026-12-20.jsonl").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "strategy": "EmaCrossBaseline",
                "pair": "BTC/USDT",
                "timeframe": "1h",
                "candle_start": "2026-12-20T13:00:00Z",
                "candle_close": "2026-12-20T14:00:00Z",
                "action": "ENTER",
                "reasons": ["entry: golden cross (EMA12 crossed above EMA26) with volume > 0"],
                "context": {"ema_fast": 47100.0, "ema_slow": 47000.0},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    settings = load_settings(
        repo_root=tmp_path,
        private_config=private,
        bot_log=tmp_path / "bot" / "bot.log",
        interventions=interventions,
        decisions_dir=audit_dir,
        experiments_dir=tmp_path / "docs" / "experiments",
    )
    bot = MockBot(state="stopped")
    app = create_app(settings, transport=httpx.MockTransport(bot.handler))

    with TestClient(app, base_url="http://testserver") as client:
        redirect = client.get("/", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login"

        login_resp = login(client)
        assert login_resp.status_code == 303

        page = client.get("/")
        assert page.status_code == 200
        assert "STOPPED" in page.text
        assert "No experiment runs yet" in page.text
        assert "BTC/USDT" in page.text
        csrf = extract_csrf(page.text)

        started = client.post(
            "/actions/start",
            data={"csrf_token": csrf, "confirm": "yes", "reason": "integration re-arm"},
            follow_redirects=False,
        )
        assert started.status_code == 200
        assert "RUNNING" in started.text
        assert "Re-arm (started trading) succeeded" in started.text
        assert "integration re-arm" in interventions.read_text(encoding="utf-8")
        assert "`POST /api/v1/start`" in interventions.read_text(encoding="utf-8")
        assert "stopped → running" in interventions.read_text(encoding="utf-8")
        assert settings.password not in started.text
        assert settings.session_secret not in started.text

        overview = client.get("/api/overview")
        assert overview.status_code == 200
        payload = overview.json()
        assert payload["state"]["state"] == "running"
        assert payload["reachable"] is True
        assert payload["open_trades"][0]["pair"] == "BTC/USDT"
        assert len(payload["closed_trades"]) == 2
        assert payload["decisions"][0]["trade_id"] == "1"
        assert payload["experiments"]["empty"] is True
        assert payload["experiments"]["message"].startswith("No experiment runs yet")
        assert settings.password not in json.dumps(payload)

        forced = client.post(
            "/actions/force-exit",
            data={
                "csrf_token": csrf,
                "confirm": "yes",
                "reason": "integration force exit",
                "tradeid": "1",
            },
            follow_redirects=False,
        )
        assert forced.status_code == 200
        assert bot.last_forceexit_body == {"tradeid": "1", "ordertype": "market"}
        assert bot.open_trades == []
        assert "Force-exit trade #1" in interventions.read_text(encoding="utf-8")
        assert "integration force exit" in interventions.read_text(encoding="utf-8")

        stopped = client.post(
            "/actions/stop",
            data={"csrf_token": csrf, "confirm": "yes", "reason": "integration stop"},
            follow_redirects=False,
        )
        assert stopped.status_code == 200
        assert "STOPPED" in stopped.text
        text = interventions.read_text(encoding="utf-8")
        rows = [line for line in text.splitlines() if line.startswith("| 20")]
        assert len(rows) == 3
        assert "running → stopped" in text

        # Forbidden policy surfaces do not exist on the dashboard.
        assert client.post("/actions/forceenter", data={"csrf_token": csrf}).status_code == 404
        assert client.get("/api/v1/forceenter").status_code == 404
        assert client.delete("/api/v1/trades/1").status_code in {404, 405}

        # Bot goes down: dashboard stays up, shows unreachable and stale snapshot.
        bot.unreachable = True
        down = client.get("/?refresh=1")
        assert down.status_code == 200
        assert "UNREACHABLE" in down.text
        assert "Bot unreachable" in down.text
        assert "last known snapshot" in down.text
        assert "BTC/USDT" in down.text
        api_down = client.get("/api/overview?refresh=1")
        assert api_down.status_code == 200
        down_payload = api_down.json()
        assert down_payload["reachable"] is False
        assert down_payload["from_snapshot"] is True
        assert down_payload["state"]["state"] == "unreachable"
        # No intervention row was appended for the failed/unreachable state.
        assert len([line for line in interventions.read_text(encoding="utf-8").splitlines() if line.startswith("| 20")]) == 3
