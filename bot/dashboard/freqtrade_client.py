"""Async server-side client for the freqtrade REST API.

Only the fixed, allowlisted observation and control endpoints are reachable.
Forbidden policy surfaces (force-entry, trade deletion, open-order deletion,
config reload, generic proxying) are not implemented and are rejected by the
central endpoint guard.
"""
from __future__ import annotations

import re
from typing import Any

import httpx

_ALLOWED_EXACT: set[tuple[str, str]] = {
    ("GET", "/api/v1/ping"),
    ("GET", "/api/v1/show_config"),
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/version"),
    ("GET", "/api/v1/sysinfo"),
    ("GET", "/api/v1/status"),
    ("GET", "/api/v1/trades"),
    ("GET", "/api/v1/profit"),
    ("GET", "/api/v1/stats"),
    ("GET", "/api/v1/performance"),
    ("GET", "/api/v1/balance"),
    ("GET", "/api/v1/count"),
    ("GET", "/api/v1/locks"),
    ("GET", "/api/v1/whitelist"),
    ("GET", "/api/v1/logs"),
    ("POST", "/api/v1/pair_candles"),
    ("POST", "/api/v1/start"),
    ("POST", "/api/v1/pause"),
    ("POST", "/api/v1/stop"),
    ("POST", "/api/v1/forceexit"),
}
_STRATEGY_PATH = re.compile(r"^/api/v1/strategy/[A-Za-z0-9_]+$")


class FreqtradeError(RuntimeError):
    """Base error for upstream freqtrade API failures."""


class BotUnreachableError(FreqtradeError):
    """The bot API could not be reached (connection error or timeout)."""


class BotAuthError(FreqtradeError):
    """The bot API rejected the dashboard credentials (401/403)."""


class BotAPIError(FreqtradeError):
    """The bot API returned an error status (for example 502 JSON)."""

    def __init__(self, status_code: int, message: str, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.payload = payload


class ForbiddenEndpointError(FreqtradeError):
    """Attempted to call an endpoint outside the dashboard allowlist."""


def is_allowed_endpoint(method: str, path: str) -> bool:
    verb = method.upper()
    if (verb, path) in _ALLOWED_EXACT:
        return True
    return verb == "GET" and bool(_STRATEGY_PATH.match(path))


class FreqtradeClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        timeout: float = 3.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            auth=httpx.BasicAuth(username, password),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        if not is_allowed_endpoint(method, path):
            raise ForbiddenEndpointError(f"endpoint not allowed: {method.upper()} {path}")
        try:
            response = await self._http.request(method, path, params=params, json=json)
        except httpx.TimeoutException as exc:
            raise BotUnreachableError(f"bot API timeout ({self.timeout}s)") from exc
        except httpx.HTTPError as exc:
            raise BotUnreachableError(f"bot API unreachable: {exc}") from exc

        if response.status_code in (401, 403):
            raise BotAuthError(f"bot API rejected credentials (HTTP {response.status_code})")
        if response.status_code >= 400:
            payload: Any = None
            message = f"bot API error HTTP {response.status_code}"
            try:
                payload = response.json()
                if isinstance(payload, dict) and payload.get("error"):
                    message = str(payload["error"])
            except ValueError:
                text = response.text.strip()
                if text:
                    message = text[:300]
            raise BotAPIError(response.status_code, message, payload)
        try:
            return response.json()
        except ValueError as exc:
            raise BotAPIError(response.status_code, "bot API returned invalid JSON") from exc

    async def ping(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/ping")

    async def show_config(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/show_config")

    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/health")

    async def version(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/version")

    async def sysinfo(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/sysinfo")

    async def strategy(self, name: str) -> dict[str, Any]:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
            raise ForbiddenEndpointError(f"invalid strategy name: {name!r}")
        return await self._request("GET", f"/api/v1/strategy/{name}")

    async def status(self) -> list[dict[str, Any]]:
        payload = await self._request("GET", "/api/v1/status")
        return payload if isinstance(payload, list) else []

    async def trades(self, *, limit: int = 100, order_by_id: bool = False) -> dict[str, Any]:
        payload = await self._request(
            "GET",
            "/api/v1/trades",
            params={
                "limit": int(limit),
                "order_by_id": "true" if order_by_id else "false",
            },
        )
        return payload if isinstance(payload, dict) else {"trades": [], "total_trades": 0}

    async def profit(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/profit")

    async def stats(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/stats")

    async def performance(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/performance")

    async def balance(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/balance")

    async def count(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/count")

    async def locks(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/locks")

    async def whitelist(self) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/whitelist")

    async def logs(self, *, limit: int = 200) -> dict[str, Any]:
        return await self._request("GET", "/api/v1/logs", params={"limit": int(limit)})

    async def pair_candles(
        self,
        pair: str,
        timeframe: str,
        *,
        limit: int = 2,
        columns: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "pair": pair,
            "timeframe": timeframe,
            "limit": int(limit),
        }
        if columns is not None:
            body["columns"] = list(columns)
        return await self._request("POST", "/api/v1/pair_candles", json=body)

    async def start(self) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/start")

    async def pause(self) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/pause")

    async def stop(self) -> dict[str, Any]:
        return await self._request("POST", "/api/v1/stop")

    async def force_exit(self, tradeid: str | int) -> dict[str, Any]:
        text = str(tradeid).strip()
        if not text.isdigit():
            raise ValueError("force-exit requires a single numeric trade id (never 'all')")
        return await self._request(
            "POST",
            "/api/v1/forceexit",
            json={"tradeid": text, "ordertype": "market"},
        )
