"""Shared fixtures/helpers for the dashboard test suites (no live network/DB)."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from bot.dashboard.app import create_app
from bot.dashboard.config import Settings

INTERVENTION_HEADER = (
    "# Manual interventions log\n\n"
    "| Date | Action | Command | Reason | Bot state |\n"
    "|---|---|---|---|---|\n"
)

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def extract_csrf(html: str) -> str:
    match = CSRF_RE.search(html)
    assert match, "CSRF token not found in page"
    return match.group(1)


def sample_show_config(state: str = "stopped") -> dict[str, Any]:
    return {
        "state": state,
        "strategy": "EmaCrossBaseline",
        "timeframe": "1h",
        "exchange": "bybit",
        "dry_run": True,
        "demo_trading": False,
        "runmode": "dry_run",
        "bot_name": "data-agent v0.1",
        "stake_amount": "250",
        "stake_currency": "USDT",
        "max_open_trades": 1,
        "stoploss": -0.05,
        "minimal_roi": {},
        "order_types": {"entry": "market", "exit": "market"},
        "force_entry_enable": False,
        "version": "2026.10",
        "api_version": 2.51,
    }


def sample_open_trade() -> dict[str, Any]:
    return {
        "trade_id": 1,
        "pair": "BTC/USDT",
        "amount": 0.0053,
        "open_rate": 47000.0,
        "current_rate": 47500.0,
        "total_profit_ratio": 0.0106,
        "total_profit_abs": 2.65,
        "stoploss_current_dist": -0.052,
        "enter_tag": None,
        "open_date": "2026-12-20 13:00:00",
        "strategy": "EmaCrossBaseline",
        "orders": [{"status": "closed"}],
    }


def sample_closed_trades() -> list[dict[str, Any]]:
    return [
        {
            "trade_id": 2,
            "pair": "BTC/USDT",
            "open_rate": 46000.0,
            "close_rate": 47000.0,
            "close_profit": 0.0217,
            "close_profit_abs": 5.4,
            "exit_reason": "ema_exit",
            "enter_tag": "freqai_up",
            "open_date": "2026-12-19 10:00:00",
            "close_date": "2026-12-20 09:00:00",
            "strategy": "EmaCrossBaseline",
        },
        {
            "trade_id": 3,
            "pair": "BTC/USDT",
            "open_rate": 48000.0,
            "close_rate": 47000.0,
            "close_profit": -0.0208,
            "close_profit_abs": -5.1,
            "exit_reason": "stop_loss",
            "enter_tag": "freqai_up",
            "open_date": "2026-12-18 10:00:00",
            "close_date": "2026-12-19 09:00:00",
            "strategy": "EmaCrossBaseline",
        },
    ]


class MockBot:
    """Stateful fake freqtrade REST API served through httpx.MockTransport."""

    def __init__(self, *, state: str = "stopped") -> None:
        self.state = state
        self.unreachable = False
        self.open_trades: list[dict[str, Any]] = [sample_open_trade()]
        self.closed_trades: list[dict[str, Any]] = sample_closed_trades()
        self.locks: list[dict[str, Any]] = []
        self.failures: dict[Any, Any] = {}
        self.health_override: dict[str, Any] | None = None
        self.calls: list[dict[str, Any]] = []
        self.last_forceexit_body: Any = None

    def _failure(self, method: str, path: str) -> Any:
        key = (method, path)
        if key in self.failures:
            return self.failures[key]
        if path in self.failures:
            return self.failures[path]
        return None

    def handler(self, request: httpx.Request) -> httpx.Response:
        body_json = None
        if request.content:
            try:
                body_json = json.loads(request.content.decode("utf-8"))
            except ValueError:
                body_json = None
        self.calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "query": dict(request.url.params),
                "json": body_json,
                "auth": request.headers.get("authorization"),
            }
        )
        if self.unreachable:
            raise httpx.ConnectError("connection refused", request=request)
        failure = self._failure(request.method, request.url.path)
        if failure is not None:
            if isinstance(failure, Exception):
                raise failure
            status, payload = failure
            return httpx.Response(status, json=payload, request=request)

        path = request.url.path
        now_ms = int(time.time() * 1000)
        if path == "/api/v1/ping":
            return httpx.Response(200, json={"status": "pong"}, request=request)
        if path == "/api/v1/show_config":
            return httpx.Response(200, json=sample_show_config(self.state), request=request)
        if path == "/api/v1/health":
            if self.health_override is not None:
                return httpx.Response(200, json=self.health_override, request=request)
            if self.state == "stopped":
                payload = {
                    "last_process": None,
                    "last_process_ts": None,
                    "bot_start": None,
                    "bot_start_ts": None,
                    "bot_startup": None,
                    "bot_startup_ts": None,
                }
            else:
                payload = {
                    "last_process": "2026-12-20 14:00:00",
                    "last_process_ts": now_ms,
                    "bot_start": "2026-12-20 12:00:00",
                    "bot_start_ts": now_ms - 7_200_000,
                    "bot_startup": "2026-12-20 12:00:00",
                    "bot_startup_ts": now_ms - 7_200_000,
                }
            return httpx.Response(200, json=payload, request=request)
        if path == "/api/v1/status":
            return httpx.Response(200, json=self.open_trades, request=request)
        if path == "/api/v1/trades":
            return httpx.Response(
                200,
                json={
                    "trades": self.closed_trades,
                    "trades_count": len(self.closed_trades),
                    "offset": 0,
                    "total_trades": len(self.closed_trades),
                },
                request=request,
            )
        if path == "/api/v1/profit":
            return httpx.Response(
                200,
                json={
                    "profit_all_coin": 12.5,
                    "profit_all_ratio": 0.0125,
                    "profit_closed_coin": 12.5,
                    "profit_closed_ratio": 0.0125,
                    "trade_count": len(self.closed_trades),
                    "closed_trade_count": len(self.closed_trades),
                    "winrate": 0.66,
                    "max_drawdown": -0.05,
                    "current_drawdown": -0.01,
                },
                request=request,
            )
        if path == "/api/v1/stats":
            return httpx.Response(200, json={}, request=request)
        if path == "/api/v1/performance":
            return httpx.Response(200, json={}, request=request)
        if path == "/api/v1/balance":
            return httpx.Response(
                200,
                json={
                    "currencies": [{"currency": "USDT", "free": 1000.0, "balance": 1012.5}],
                    "total": 1012.5,
                    "note": "Simulated balances",
                },
                request=request,
            )
        if path == "/api/v1/locks":
            return httpx.Response(
                200,
                json={"lock_count": len(self.locks), "locks": self.locks},
                request=request,
            )
        if path == "/api/v1/whitelist":
            return httpx.Response(
                200,
                json={"whitelist": ["BTC/USDT"], "length": 1, "method": ["StaticPairList"]},
                request=request,
            )
        if path == "/api/v1/count":
            if self.state == "stopped":
                return httpx.Response(
                    502,
                    json={"error": "Error querying /api/v1/count: trader is not running"},
                    request=request,
                )
            return httpx.Response(
                200,
                json={"current": len(self.open_trades), "max": 1, "total_stake": 250.0},
                request=request,
            )
        if path.startswith("/api/v1/strategy/"):
            return httpx.Response(
                200,
                json={
                    "strategy": "EmaCrossBaseline",
                    "timeframe": "1h",
                    "params": [{"name": "entry_proba", "value": 0.55}],
                    "code": "SECRET_STRATEGY_SOURCE_CODE",
                },
                request=request,
            )
        if path == "/api/v1/logs":
            return httpx.Response(
                200,
                json={
                    "log_count": 2,
                    "logs": [
                        ["2026-12-20 14:00:00", now_ms - 60_000, "freqtrade", "INFO", "loop tick"],
                        ["2026-12-20 14:00:01", now_ms - 59_000, "freqtrade", "ERROR", "API boom"],
                    ],
                },
                request=request,
            )
        if path == "/api/v1/pair_candles":
            payload = body_json if isinstance(body_json, dict) else {}
            columns = payload.get("columns") or [
                "date", "close", "volume", "ema_fast", "ema_slow", "enter_long", "exit_long",
            ]
            row = {
                "date": "2026-12-20T13:00:00Z",
                "open": 47000.0,
                "high": 47600.0,
                "low": 46900.0,
                "close": 47500.0,
                "volume": 1200.0,
                "ema_fast": 47100.0,
                "ema_slow": 47000.0,
                "enter_long": 0,
                "enter_tag": None,
                "exit_long": 0,
                "exit_tag": None,
                "do_predict": 1,
                "up": 0.42,
                "&-up_flat": "flat",
            }
            data = [[row.get(col) for col in columns]]
            return httpx.Response(
                200,
                json={
                    "strategy": "EmaCrossBaseline",
                    "pair": payload.get("pair", "BTC/USDT"),
                    "timeframe": payload.get("timeframe", "1h"),
                    "columns": columns,
                    "data": data,
                    "length": len(data),
                    "last_analyzed": "2026-12-20T14:00:05Z",
                },
                request=request,
            )
        if path == "/api/v1/start" and request.method == "POST":
            self.state = "running"
            return httpx.Response(200, json={"status": "starting trader ..."}, request=request)
        if path == "/api/v1/pause" and request.method == "POST":
            self.state = "paused"
            return httpx.Response(200, json={"status": "paused, no more entries"}, request=request)
        if path == "/api/v1/stop" and request.method == "POST":
            self.state = "stopped"
            return httpx.Response(200, json={"status": "stopping trader ..."}, request=request)
        if path == "/api/v1/forceexit" and request.method == "POST":
            self.last_forceexit_body = body_json
            if self.state == "stopped":
                return httpx.Response(
                    502,
                    json={"error": "Error querying /api/v1/forceexit: trader is not running"},
                    request=request,
                )
            tradeid = str((body_json or {}).get("tradeid"))
            if not any(str(t.get("trade_id")) == tradeid for t in self.open_trades):
                return httpx.Response(
                    502, json={"error": f"Trade {tradeid} not found"}, request=request
                )
            self.open_trades = [
                t for t in self.open_trades if str(t.get("trade_id")) != tradeid
            ]
            return httpx.Response(200, json={"status": "force exited"}, request=request)
        return httpx.Response(404, json={"error": "not found"}, request=request)


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    base = {
        "repo_root": tmp_path,
        "username": "captain",
        "password": "s3cret-pass",
        "session_secret": "x" * 40,
        "private_config": tmp_path / "bot" / "config-private.json",
        "bot_log": tmp_path / "bot" / "bot.log",
        "interventions": tmp_path / "docs" / "interventions.md",
        "decisions_dir": tmp_path / "bot" / "user_data" / "audit",
        "experiments_dir": tmp_path / "docs" / "experiments",
        "experiments_db": None,
    }
    base.update(overrides)
    return Settings(**base)


def make_app(
    tmp_path: Path,
    *,
    bot: MockBot | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    settings: Settings | None = None,
) -> tuple[Any, Settings, MockBot]:
    bot = bot or MockBot()
    settings = settings or make_settings(tmp_path)
    if transport is None:
        transport = httpx.MockTransport(bot.handler)
    app = create_app(settings, transport=transport)
    return app, settings, bot


def login(client: Any, username: str = "captain", password: str = "s3cret-pass"):
    page = client.get("/login")
    token = extract_csrf(page.text)
    return client.post(
        "/login",
        data={"csrf_token": token, "username": username, "password": password},
        follow_redirects=False,
    )


def authed_client(app: Any) -> Any:
    from fastapi.testclient import TestClient

    client = TestClient(app, base_url="http://testserver")
    client.__enter__()
    response = login(client)
    assert response.status_code == 303, response.text
    return client


def page_csrf(client: Any, path: str = "/") -> str:
    response = client.get(path)
    assert response.status_code == 200, response.text
    return extract_csrf(response.text)
