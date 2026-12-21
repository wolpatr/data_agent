import asyncio
import base64
import json

import httpx
import pytest

from bot.dashboard.freqtrade_client import (
    BotAPIError,
    BotAuthError,
    BotUnreachableError,
    ForbiddenEndpointError,
    FreqtradeClient,
    is_allowed_endpoint,
)


def run(coro):
    return asyncio.run(coro)


def make_client(handler, **kwargs):
    transport = httpx.MockTransport(handler)
    return FreqtradeClient(
        "http://127.0.0.1:8080",
        "freqtrade",
        "test-password",
        transport=transport,
        **kwargs,
    )


def test_contract_methods_call_expected_paths_and_parameters():
    seen = []
    columns = ["date", "close", "up", "&-up_flat"]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.content:
            body = json.loads(request.content)
        else:
            body = None
        seen.append((request.method, request.url.path, dict(request.url.params), body, request.headers.get("authorization")))
        path = request.url.path
        if path == "/api/v1/status":
            return httpx.Response(200, json=[{"trade_id": 7, "pair": "BTC/USDT"}], request=request)
        if path == "/api/v1/trades":
            return httpx.Response(200, json={"trades": [{"trade_id": 7}], "total_trades": 1}, request=request)
        if path == "/api/v1/pair_candles":
            return httpx.Response(200, json={"columns": [], "data": []}, request=request)
        if path == "/api/v1/forceexit":
            return httpx.Response(200, json={"status": "force exited"}, request=request)
        return httpx.Response(200, json={"ok": path}, request=request)

    async def scenario():
        client = make_client(handler)
        try:
            assert await client.ping() == {"ok": "/api/v1/ping"}
            assert await client.show_config() == {"ok": "/api/v1/show_config"}
            assert await client.health() == {"ok": "/api/v1/health"}
            assert await client.strategy("FreqaiEmaExit") == {"ok": "/api/v1/strategy/FreqaiEmaExit"}
            assert await client.status() == [{"trade_id": 7, "pair": "BTC/USDT"}]
            trades = await client.trades(limit=25)
            assert trades["total_trades"] == 1
            await client.pair_candles("BTC/USDT", "1h", limit=2, columns=columns)
            assert await client.force_exit(7) == {"status": "force exited"}
            assert await client.start() == {"ok": "/api/v1/start"}
            assert await client.pause() == {"ok": "/api/v1/pause"}
            assert await client.stop() == {"ok": "/api/v1/stop"}
        finally:
            await client.aclose()

    run(scenario())

    paths = [(method, path) for method, path, *_ in seen]
    assert ("GET", "/api/v1/ping") in paths
    assert ("GET", "/api/v1/show_config") in paths
    assert ("GET", "/api/v1/strategy/FreqaiEmaExit") in paths
    assert ("POST", "/api/v1/start") in paths
    assert ("POST", "/api/v1/pause") in paths
    assert ("POST", "/api/v1/stop") in paths

    trades_call = next(item for item in seen if item[1] == "/api/v1/trades")
    assert trades_call[2]["order_by_id"] == "false"
    assert trades_call[2]["limit"] == "25"

    candles_call = next(item for item in seen if item[1] == "/api/v1/pair_candles")
    assert candles_call[0] == "POST"
    assert candles_call[3] == {
        "pair": "BTC/USDT",
        "timeframe": "1h",
        "limit": 2,
        "columns": columns,
    }

    force_call = next(item for item in seen if item[1] == "/api/v1/forceexit")
    assert force_call[3] == {"tradeid": "7", "ordertype": "market"}

    expected_auth = "Basic " + base64.b64encode(b"freqtrade:test-password").decode("ascii")
    assert all(item[4] == expected_auth for item in seen)


def test_error_mapping_for_auth_json_errors_and_unreachable():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/show_config":
            return httpx.Response(401, json={"detail": "unauthorized"}, request=request)
        if path == "/api/v1/forceexit":
            return httpx.Response(
                502,
                json={"error": "Error querying /api/v1/forceexit: trader is not running"},
                request=request,
            )
        if path == "/api/v1/logs":
            raise httpx.ReadTimeout("timed out", request=request)
        if path == "/api/v1/status":
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, json={}, request=request)

    async def scenario():
        client = make_client(handler)
        try:
            with pytest.raises(BotAuthError):
                await client.show_config()
            with pytest.raises(BotAPIError) as excinfo:
                await client.force_exit(1)
            assert excinfo.value.status_code == 502
            assert excinfo.value.message == "Error querying /api/v1/forceexit: trader is not running"
            with pytest.raises(BotUnreachableError):
                await client.logs()
            with pytest.raises(BotUnreachableError):
                await client.status()
        finally:
            await client.aclose()

    run(scenario())


def test_forbidden_endpoints_are_rejected_and_not_implemented():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={}, request=request)

    forbidden = [
        ("POST", "/api/v1/forceenter"),
        ("POST", "/api/v1/forcebuy"),
        ("DELETE", "/api/v1/trades/1"),
        ("DELETE", "/api/v1/trades/1/open-order"),
        ("POST", "/api/v1/reload_config"),
        ("GET", "/api/v1/strategy/../forceenter"),
        ("GET", "/api/v1/version"),
        ("GET", "/api/v1/sysinfo"),
        ("GET", "/api/v1/stats"),
        ("GET", "/api/v1/performance"),
        ("GET", "/api/v1/count"),
        ("GET", "/something/else"),
    ]
    for method, path in forbidden:
        assert not is_allowed_endpoint(method, path)
    assert is_allowed_endpoint("GET", "/api/v1/strategy/EmaCrossBaseline")
    assert not is_allowed_endpoint("POST", "/api/v1/trades")
    assert not is_allowed_endpoint("GET", "/api/v1/trades/1")

    async def scenario():
        client = make_client(handler)
        try:
            for method, path in forbidden:
                with pytest.raises(ForbiddenEndpointError):
                    await client._request(method, path)
            with pytest.raises(ValueError):
                await client.force_exit("all")
            with pytest.raises(ForbiddenEndpointError):
                await client.strategy("../../forceenter")
            assert not hasattr(client, "force_enter")
            assert not hasattr(client, "forceenter")
            assert not hasattr(client, "delete_trade")
            assert not hasattr(client, "reload_config")
            assert not hasattr(client, "cancel_open_order")
            assert not hasattr(client, "version")
            assert not hasattr(client, "sysinfo")
            assert not hasattr(client, "stats")
            assert not hasattr(client, "performance")
            assert not hasattr(client, "count")
        finally:
            await client.aclose()

    run(scenario())
    assert seen == []


def test_strategy_name_validation_allows_only_simple_identifiers():
    async def scenario():
        client = make_client(lambda request: httpx.Response(200, json={}, request=request))
        try:
            with pytest.raises(ForbiddenEndpointError):
                await client.strategy("Name/With/Slash")
            with pytest.raises(ForbiddenEndpointError):
                await client.strategy("")
        finally:
            await client.aclose()

    run(scenario())
