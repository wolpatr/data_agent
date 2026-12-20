"""FastAPI application factory for the data-agent companion dashboard."""
from __future__ import annotations

import asyncio
import copy
import datetime as dt
import math
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .auth import (
    LOGIN_CSRF_COOKIE,
    SESSION_COOKIE,
    apply_security_headers,
    clear_session_cookie,
    create_login_csrf,
    create_session,
    credentials_valid,
    csrf_valid,
    secure_cookies_for_request,
    set_session_cookie,
    verify_login_csrf,
    verify_session,
)
from .config import Settings, load_settings
from .decisions import (
    correlate_decisions,
    filter_decisions,
    live_decision_context,
    load_decisions,
)
from .experiments import load_experiments
from .freqtrade_client import (
    BotAuthError,
    BotUnreachableError,
    FreqtradeClient,
    FreqtradeError,
)
from .health import (
    derive_state,
    format_duration,
    normalize_state,
    parse_api_logs,
    parse_timestamp,
    scan_logfile,
)
from .interventions import (
    append_intervention,
    read_interventions,
    validate_reason,
)

BASE_DIR = Path(__file__).resolve().parent
ALLOWED_ACTIONS = {"start", "pause", "stop", "force-exit"}
PAIR_CANDLE_COLUMNS = [
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "ema_fast",
    "ema_slow",
    "enter_long",
    "enter_tag",
    "exit_long",
    "exit_tag",
    "do_predict",
    "up",
    "&-up_flat",
]
RESPONSE_CACHE_SECONDS = 2.0


class NotAuthenticatedError(RuntimeError):
    pass


def _fmt_num(value: Any, digits: int = 2, suffix: str = "") -> str:
    if value is None or value == "":
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if math.isnan(number):
        return "—"
    return f"{number:,.{digits}f}{suffix}"


def _format_pct(value: Any, digits: int, *, signed: bool) -> str:
    if value is None or value == "":
        return "—"
    try:
        number = float(value) * 100.0
    except (TypeError, ValueError):
        return str(value)
    if math.isnan(number):
        return "—"
    if signed:
        return f"{number:+.{digits}f}%"
    return f"{number:.{digits}f}%"


def _fmt_pct(value: Any, digits: int = 2) -> str:
    return _format_pct(value, digits, signed=True)


def _fmt_pct_unsigned(value: Any, digits: int = 2) -> str:
    return _format_pct(value, digits, signed=False)


def _iso_ts(value: Any) -> str | None:
    parsed = parse_timestamp(value)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ") if parsed else None


def _fmt_ts(value: Any) -> str:
    parsed = parse_timestamp(value)
    if parsed is None:
        return str(value) if value else "—"
    return parsed.strftime("%Y-%m-%d %H:%M:%SZ")


def _short_sha(value: Any, length: int = 10) -> str:
    text = str(value or "")
    return text[:length] if text else "—"


def _duration_between(start: Any, end: Any) -> str:
    first = parse_timestamp(start)
    second = parse_timestamp(end)
    if first is None or second is None:
        return "—"
    return format_duration(max(0, int((second - first).total_seconds())))


def _trade_ts(trade: dict[str, Any], key: str) -> float:
    parsed = parse_timestamp(trade.get(key))
    return parsed.timestamp() if parsed else 0.0


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(result) or math.isinf(result):
        return None
    return result


def _format_max_open_trades(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isinf(value):
        return "∞"
    if isinstance(value, str) and value.strip().lower() in {"inf", "infinity", "∞"}:
        return "∞"
    number = _safe_float(value)
    if number is not None and number < 0:
        return "∞"
    return value


def _public_config(show_config: dict[str, Any]) -> dict[str, Any]:
    exchange = show_config.get("exchange")
    if isinstance(exchange, dict):
        exchange = exchange.get("name")
    return {
        "bot_name": show_config.get("bot_name"),
        "strategy": show_config.get("strategy"),
        "timeframe": show_config.get("timeframe"),
        "exchange": exchange,
        "dry_run": bool(show_config.get("dry_run", False)),
        "demo_trading": bool(show_config.get("demo_trading", False)),
        "runmode": show_config.get("runmode"),
        "stake_amount": show_config.get("stake_amount"),
        "stake_currency": show_config.get("stake_currency"),
        "max_open_trades": _format_max_open_trades(show_config.get("max_open_trades")),
        "stoploss": show_config.get("stoploss"),
        "minimal_roi": show_config.get("minimal_roi"),
        "order_types": show_config.get("order_types"),
        "force_entry_enable": show_config.get("force_entry_enable"),
        "version": show_config.get("version"),
        "api_version": show_config.get("api_version"),
    }


def _mode_badge(show_config: dict[str, Any]) -> tuple[str, str]:
    if show_config.get("dry_run"):
        return "dry-run", "DRY-RUN · paper"
    if show_config.get("demo_trading"):
        return "demo", "DEMO"
    return "live", "LIVE"


def _public_strategy(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"name": None, "timeframe": None, "params": []}
    params: list[dict[str, Any]] = []
    raw_params = payload.get("params")
    if isinstance(raw_params, list):
        for item in raw_params:
            if isinstance(item, dict):
                params.append(
                    {
                        "name": item.get("name") or item.get("param") or "",
                        "value": item.get("value"),
                    }
                )
    return {
        "name": payload.get("strategy"),
        "timeframe": payload.get("timeframe"),
        "params": params,
    }


def _normalize_locks(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"lock_count": 0, "locks": []}
    locks = payload.get("locks") if isinstance(payload.get("locks"), list) else []
    return {
        "lock_count": payload.get("lock_count", len(locks)),
        "locks": locks,
    }


def _normalize_whitelist(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"whitelist": [], "length": 0, "method": []}
    pairs = payload.get("whitelist") if isinstance(payload.get("whitelist"), list) else []
    return {
        "whitelist": pairs,
        "length": payload.get("length", len(pairs)),
        "method": payload.get("method", []),
    }


async def _attempt(label: str, awaitable: Any) -> tuple[str, Any, dict[str, Any] | None]:
    try:
        return label, await awaitable, None
    except BotAuthError as exc:
        return label, None, {"source": label, "kind": "auth", "message": str(exc), "status_code": 401}
    except BotUnreachableError as exc:
        return label, None, {"source": label, "kind": "unreachable", "message": str(exc), "status_code": None}
    except FreqtradeError as exc:
        return label, None, {
            "source": label,
            "kind": "api",
            "message": str(exc),
            "status_code": getattr(exc, "status_code", None),
        }
    except Exception as exc:  # noqa: BLE001  # defensive: bad payload must not blank the page
        return label, None, {"source": label, "kind": "api", "message": str(exc), "status_code": None}


async def _gather_attempts(calls: list[tuple[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not calls:
        return {}, []
    results = await asyncio.gather(*(_attempt(label, coro) for label, coro in calls))
    values: dict[str, Any] = {}
    errors: list[dict[str, Any]] = []
    for label, value, error in results:
        if error:
            errors.append(error)
        else:
            values[label] = value
    return values, errors


def _empty_core() -> dict[str, Any]:
    return {
        "config": _public_config({}),
        "mode_badge": ("unknown", "UNKNOWN"),
        "strategy": {"name": None, "timeframe": None, "params": []},
        "open_trades": [],
        "closed_trades": [],
        "profit": {},
        "balance": {},
        "locks": {"lock_count": 0, "locks": []},
        "whitelist": {"whitelist": [], "length": 0, "method": []},
        "pairs": [],
        "contexts": [],
        "logs_payload": None,
        "summary": {
            "closed_trade_count": 0,
            "trade_count": 0,
            "gate_target": 30,
            "gate_progress": 0,
            "gate_pct": 0,
            "first_trade_date": None,
            "open_count": 0,
            "max_open_trades": None,
            "active_locks": 0,
        },
    }


def _build_summary(
    *,
    show_config: dict[str, Any],
    profit: dict[str, Any],
    closed_payload: dict[str, Any],
    closed_trades: list[dict[str, Any]],
    open_trades: list[dict[str, Any]],
    locks: dict[str, Any],
) -> dict[str, Any]:
    closed_count_raw = profit.get("closed_trade_count") if isinstance(profit, dict) else None
    if closed_count_raw is None:
        closed_count_raw = closed_payload.get("total_trades") if isinstance(closed_payload, dict) else None
    if closed_count_raw is None:
        closed_count_raw = len(closed_trades)
    closed_count = int(_safe_float(closed_count_raw) or 0)
    trade_count_raw = profit.get("trade_count") if isinstance(profit, dict) else None
    trade_count = int(_safe_float(trade_count_raw) or len(closed_trades))
    max_open = _format_max_open_trades(show_config.get("max_open_trades"))
    gate_target = 30
    first_trade = None
    for trade in closed_trades:
        stamp = parse_timestamp(trade.get("open_date")) or parse_timestamp(trade.get("close_date"))
        if stamp and (first_trade is None or stamp < first_trade):
            first_trade = stamp
    return {
        "closed_trade_count": closed_count,
        "trade_count": trade_count,
        "gate_target": gate_target,
        "gate_progress": min(closed_count, gate_target),
        "gate_pct": min(100, int(closed_count / gate_target * 100)),
        "first_trade_date": first_trade.strftime("%Y-%m-%dT%H:%M:%SZ") if first_trade else None,
        "open_count": len(open_trades),
        "max_open_trades": max_open,
        "active_locks": int(_safe_float(locks.get("lock_count")) or 0) if isinstance(locks, dict) else 0,
    }


async def _build_overview(app: FastAPI, *, force: bool = False) -> dict[str, Any]:
    settings: Settings = app.state.settings
    client: FreqtradeClient = app.state.client
    snapshot_store: dict[str, Any] = app.state.last_snapshot
    now = dt.datetime.now(dt.UTC)

    reachable = True
    from_snapshot = False
    error_message = None
    error_kind = None
    core: dict[str, Any]
    errors: list[dict[str, Any]] = []
    derived: dict[str, Any]
    snapshot_at = snapshot_store.get("at")

    _, _ping_value, ping_err = await _attempt("ping", client.ping())
    try:
        show_config = await client.show_config()
        config_err = None
    except BotAuthError as exc:
        show_config = None
        config_err = {"source": "show_config", "kind": "auth", "message": str(exc), "status_code": 401}
    except BotUnreachableError as exc:
        show_config = None
        config_err = {"source": "show_config", "kind": "unreachable", "message": str(exc), "status_code": None}
    except FreqtradeError as exc:
        show_config = None
        config_err = {
            "source": "show_config",
            "kind": "api",
            "message": str(exc),
            "status_code": getattr(exc, "status_code", None),
        }

    if show_config is None:
        error_kind = config_err.get("kind") if config_err else "unreachable"
        error_message = config_err.get("message") if config_err else "Bot unreachable"
    reachable = show_config is not None

    if not reachable:
        if snapshot_store.get("core"):
            core = copy.deepcopy(snapshot_store["core"])
            from_snapshot = True
            known_health = core.get("state") or {}
            stored_health = snapshot_store.get("health")
            health_source = stored_health if isinstance(stored_health, dict) else known_health
            derived = {
                "state": "unreachable",
                "label": "UNREACHABLE",
                "stale": False,
                "stale_warning": None,
                "last_process_ts": _iso_ts(health_source.get("last_process_ts")),
                "last_process_age_seconds": None,
                "bot_start_ts": _iso_ts(health_source.get("bot_start_ts")),
                "bot_startup_ts": _iso_ts(health_source.get("bot_startup_ts")),
                "uptime_seconds": None,
                "last_known_state": known_health.get("state"),
            }
        else:
            core = _empty_core()
            derived = derive_state(None, None, now=now, stale_after_seconds=settings.stale_after_seconds)
            derived["last_known_state"] = None
        error_text = "Bot unreachable"
        if error_kind == "auth":
            error_text = "Bot API authentication failed — check private config credentials"
        elif error_message:
            error_text = f"Bot unreachable: {error_message}"
        error_message = error_text
        errors = [
            {
                "source": config_err.get("source") if config_err else "show_config",
                "kind": error_kind,
                "message": error_text,
                "status_code": config_err.get("status_code") if config_err else None,
            }
        ]
    else:
        config_dict = show_config if isinstance(show_config, dict) else {}
        strategy_name = config_dict.get("strategy")
        timeframe = config_dict.get("timeframe")
        calls: list[tuple[str, Any]] = [
            ("health", client.health()),
            ("status", client.status()),
            ("trades", client.trades(limit=100, order_by_id=False)),
            ("profit", client.profit()),
            ("balance", client.balance()),
            ("locks", client.locks()),
            ("whitelist", client.whitelist()),
            ("logs", client.logs(limit=200)),
        ]
        if isinstance(strategy_name, str) and strategy_name:
            calls.append(("strategy", client.strategy(strategy_name)))
        values, errors = await _gather_attempts(calls)
        if ping_err:
            errors.append(ping_err)
        failed_sources = {err.get("source") for err in errors if isinstance(err, dict)}
        previous_core = snapshot_store.get("core")
        if not isinstance(previous_core, dict):
            previous_core = {}

        def _retained(source: str, key: str, current: Any) -> Any:
            if source in failed_sources and key in previous_core:
                return copy.deepcopy(previous_core[key])
            return current

        if "health" in failed_sources:
            stored_health = snapshot_store.get("health")
            health_payload = stored_health if isinstance(stored_health, dict) else None
        else:
            health_payload = values.get("health")
            if isinstance(health_payload, dict):
                snapshot_store["health"] = copy.deepcopy(health_payload)
        derived = derive_state(
            config_dict,
            health_payload if isinstance(health_payload, dict) else None,
            now=now,
            stale_after_seconds=settings.stale_after_seconds,
        )
        open_trades = values.get("status") if isinstance(values.get("status"), list) else []
        open_trades = [t for t in open_trades if isinstance(t, dict)]
        open_trades = _retained("status", "open_trades", open_trades)
        trades_payload = values.get("trades") if isinstance(values.get("trades"), dict) else {}
        closed_trades = trades_payload.get("trades") if isinstance(trades_payload.get("trades"), list) else []
        closed_trades = [t for t in closed_trades if isinstance(t, dict)]
        closed_trades.sort(key=lambda t: _trade_ts(t, "close_date"), reverse=True)
        closed_trades = _retained("trades", "closed_trades", closed_trades)
        profit = values.get("profit") if isinstance(values.get("profit"), dict) else {}
        profit = _retained("profit", "profit", profit)
        balance = values.get("balance") if isinstance(values.get("balance"), dict) else {}
        balance = _retained("balance", "balance", balance)
        locks = _normalize_locks(values.get("locks"))
        locks = _retained("locks", "locks", locks)
        whitelist = _normalize_whitelist(values.get("whitelist"))
        whitelist = _retained("whitelist", "whitelist", whitelist)
        pairs = [str(p) for p in whitelist.get("whitelist", []) if p][:6]
        strategy = _retained("strategy", "strategy", _public_strategy(values.get("strategy")))
        logs_payload = _retained("logs", "logs_payload", values.get("logs"))
        contexts: list[dict[str, Any]] = []
        if pairs and isinstance(timeframe, str) and timeframe:
            candle_calls = [
                (
                    f"pair_candles:{pair}",
                    client.pair_candles(
                        pair,
                        timeframe,
                        limit=2,
                        columns=PAIR_CANDLE_COLUMNS,
                    ),
                )
                for pair in pairs
            ]
            candle_values, candle_errors = await _gather_attempts(candle_calls)
            errors.extend(candle_errors)
            failed_sources.update(
                err.get("source") for err in candle_errors if isinstance(err, dict)
            )
            previous_contexts = {
                ctx.get("pair"): ctx
                for ctx in (previous_core.get("contexts") or [])
                if isinstance(ctx, dict) and ctx.get("pair")
            }
            for pair in pairs:
                source = f"pair_candles:{pair}"
                context = live_decision_context(candle_values.get(source))
                if context:
                    contexts.append(context)
                elif source in failed_sources and pair in previous_contexts:
                    contexts.append(copy.deepcopy(previous_contexts[pair]))

        core = {
            "config": _public_config(config_dict),
            "mode_badge": _mode_badge(config_dict),
            "strategy": strategy,
            "open_trades": open_trades,
            "closed_trades": closed_trades,
            "profit": profit,
            "balance": balance,
            "locks": locks,
            "whitelist": whitelist,
            "pairs": pairs,
            "contexts": contexts,
            "logs_payload": logs_payload,
            "summary": _build_summary(
                show_config=config_dict,
                profit=profit,
                closed_payload=trades_payload,
                closed_trades=closed_trades,
                open_trades=open_trades,
                locks=locks,
            ),
        }
        core["state"] = derived
        if not (failed_sources - {"ping"}):
            snapshot_store["at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            snapshot_store["core"] = copy.deepcopy(core)
            snapshot_at = snapshot_store["at"]

    # Local read-only views stay available even when the bot is unreachable.
    log_scan = scan_logfile(settings.bot_log)
    api_log_scan = parse_api_logs(core.get("logs_payload"))
    decisions_feed = load_decisions(settings.decisions_dir, limit=200)
    correlated = correlate_decisions(
        decisions_feed.records,
        open_trades=core.get("open_trades", []),
        closed_trades=core.get("closed_trades", []),
        locks=core.get("locks", {}).get("locks", []) if isinstance(core.get("locks"), dict) else [],
    )
    experiments = load_experiments(settings.experiments_dir, settings.experiments_db)
    interventions = read_interventions(settings.interventions, limit=20)

    data = {
        **{k: v for k, v in core.items() if k != "state"},
        "state": derived,
        "health": derived,
        "reachable": reachable,
        "from_snapshot": from_snapshot,
        "snapshot_at": snapshot_at,
        "error_message": error_message,
        "error_kind": error_kind,
        "refreshed_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "errors": errors,
        "logfile": log_scan,
        "api_logs": api_log_scan,
        "decisions": correlated,
        "decision_feed": decisions_feed,
        "live_contexts": core.get("contexts", []),
        "experiments": experiments,
        "interventions": interventions,
        "generated_ts": time.time(),
    }
    return data


async def collect_overview(app: FastAPI, *, force: bool = False) -> dict[str, Any]:
    cache: dict[str, Any] = app.state.overview_cache
    now = time.monotonic()
    if (
        not force
        and cache.get("data") is not None
        and now - cache.get("at", 0.0) < RESPONSE_CACHE_SECONDS
    ):
        return cache["data"]
    data = await _build_overview(app, force=force)
    cache["data"] = data
    cache["at"] = time.monotonic()
    return data


def invalidate_overview_cache(app: FastAPI) -> None:
    app.state.overview_cache["data"] = None
    app.state.overview_cache["at"] = 0.0


MAX_FORM_BYTES = 65536


async def _parse_form(request: Request) -> dict[str, str]:
    declared = request.headers.get("content-length")
    declared_size = None
    if declared is not None:
        try:
            declared_size = int(declared)
        except ValueError:
            declared_size = None
    if declared_size is not None and declared_size > MAX_FORM_BYTES:
        raise HTTPException(status_code=413, detail="Form body too large")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_FORM_BYTES:
            raise HTTPException(status_code=413, detail="Form body too large")
        chunks.append(chunk)
    body = b"".join(chunks)
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid form encoding") from exc
    parsed = parse_qs(text, keep_blank_values=True, strict_parsing=False)
    return {key: values[-1] if values else "" for key, values in parsed.items()}


def create_app(
    settings: Settings | None = None,
    *,
    client: FreqtradeClient | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    if client is None:
        client = FreqtradeClient(
            settings.bot_api_url,
            settings.username,
            settings.password,
            timeout=settings.bot_api_timeout,
            transport=transport,
        )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        try:
            yield
        finally:
            await app_instance.state.client.aclose()

    app = FastAPI(
        title="data-agent dashboard",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.client = client
    app.state.overview_cache = {"data": None, "at": 0.0}
    app.state.last_snapshot = {"at": None, "core": None, "health": None}

    templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
    templates.env.filters["fmt_num"] = _fmt_num
    templates.env.filters["fmt_pct"] = _fmt_pct
    templates.env.filters["fmt_pct_unsigned"] = _fmt_pct_unsigned
    templates.env.filters["fmt_ts"] = _fmt_ts
    templates.env.filters["short_sha"] = _short_sha
    templates.env.filters["fmt_duration"] = format_duration
    templates.env.filters["duration_between"] = _duration_between
    app.state.templates = templates
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    def get_session(request: Request) -> dict[str, Any] | None:
        return verify_session(
            request.cookies.get(SESSION_COOKIE),
            settings.session_secret,
        )

    def require_session(request: Request) -> dict[str, Any]:
        session = get_session(request)
        if not session:
            raise NotAuthenticatedError()
        return session

    def render_overview(
        request: Request,
        session: dict[str, Any],
        data: dict[str, Any],
        *,
        decision_filter: str = "all",
        status_code: int = 200,
        action_result: dict[str, Any] | None = None,
        action_error: str | None = None,
    ) -> HTMLResponse:
        chosen = (decision_filter or "all").strip().lower()
        if chosen not in {"all", "entries", "exits", "hold"}:
            chosen = "all"
        context = {
            "data": data,
            "csrf_token": session.get("csrf"),
            "username": session.get("u"),
            "decision_filter": chosen,
            "decisions": filter_decisions(data.get("decisions", []), chosen),
            "action_result": action_result,
            "action_error": action_error,
            "actions": sorted(ALLOWED_ACTIONS),
        }
        return templates.TemplateResponse(
            request, "overview.html", context, status_code=status_code
        )

    async def render_action_failure(
        request: Request,
        session: dict[str, Any],
        decision_filter: str,
        message: str,
        status_code: int,
    ) -> HTMLResponse:
        invalidate_overview_cache(request.app)
        data = await collect_overview(request.app, force=True)
        return render_overview(
            request,
            session,
            data,
            decision_filter=decision_filter,
            status_code=status_code,
            action_error=message,
        )

    @app.exception_handler(NotAuthenticatedError)
    async def not_authenticated_handler(request: Request, exc: NotAuthenticatedError):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "authentication required"}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)
        template = request.app.state.templates
        return template.TemplateResponse(
            request,
            "error.html",
            {"status_code": exc.status_code, "message": str(exc.detail)},
            status_code=exc.status_code,
        )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        cache_control = None if request.url.path.startswith("/static/") else "no-store"
        apply_security_headers(response, cache_control=cache_control)
        return response

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request):
        if get_session(request):
            return RedirectResponse("/", status_code=303)
        token = create_login_csrf(settings.session_secret)
        response = templates.TemplateResponse(
            request, "login.html", {"csrf_token": token, "error": None}, status_code=200
        )
        secure = secure_cookies_for_request(request, settings.force_secure_cookies)
        response.set_cookie(
            LOGIN_CSRF_COOKIE,
            token,
            max_age=3600,
            httponly=True,
            samesite="strict",
            secure=secure,
            path="/login",
        )
        return response

    @app.post("/login")
    async def login_submit(request: Request):
        form = await _parse_form(request)
        token = str(form.get("csrf_token") or "")
        cookie_token = request.cookies.get(LOGIN_CSRF_COOKIE) or ""
        if (
            not token
            or not cookie_token
            or token != cookie_token
            or not verify_login_csrf(token, settings.session_secret)
        ):
            raise HTTPException(status_code=403, detail="Invalid or missing CSRF token")
        username = str(form.get("username") or "")
        password = str(form.get("password") or "")
        if not credentials_valid(username, password, settings.username, settings.password):
            fresh = create_login_csrf(settings.session_secret)
            response = templates.TemplateResponse(
                request,
                "login.html",
                {"csrf_token": fresh, "error": "Invalid username or password."},
                status_code=401,
            )
            secure = secure_cookies_for_request(request, settings.force_secure_cookies)
            response.set_cookie(
                LOGIN_CSRF_COOKIE,
                fresh,
                max_age=3600,
                httponly=True,
                samesite="strict",
                secure=secure,
                path="/login",
            )
            return response
        session_token = create_session(username, settings.session_secret)
        response = RedirectResponse("/", status_code=303)
        secure = secure_cookies_for_request(request, settings.force_secure_cookies)
        set_session_cookie(response, session_token, secure=secure)
        response.delete_cookie(LOGIN_CSRF_COOKIE, path="/login", secure=secure, httponly=True, samesite="strict")
        return response

    @app.post("/logout")
    async def logout(request: Request):
        session = require_session(request)
        form = await _parse_form(request)
        if not csrf_valid(form.get("csrf_token"), session):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")
        response = RedirectResponse("/login", status_code=303)
        clear_session_cookie(
            response,
            secure=secure_cookies_for_request(request, settings.force_secure_cookies),
        )
        return response

    @app.get("/", response_class=HTMLResponse)
    async def overview_page(request: Request):
        session = require_session(request)
        decision_filter = request.query_params.get("decision_filter", "all")
        force = request.query_params.get("refresh") == "1"
        data = await collect_overview(request.app, force=force)
        return render_overview(
            request,
            session,
            data,
            decision_filter=decision_filter,
            action_result=None,
            action_error=None,
        )

    @app.get("/api/overview")
    async def overview_api(request: Request):
        require_session(request)
        force = request.query_params.get("refresh") == "1"
        data = await collect_overview(request.app, force=force)
        return JSONResponse(jsonable_encoder(data))

    @app.post("/actions/{action}")
    async def perform_action(action: str, request: Request):
        if action not in ALLOWED_ACTIONS:
            raise HTTPException(status_code=404, detail="Unknown or forbidden action")
        session = require_session(request)
        form = await _parse_form(request)
        if not csrf_valid(form.get("csrf_token"), session):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")
        decision_filter = str(form.get("decision_filter") or "all")
        confirm_raw = str(form.get("confirm") or "").strip().lower()
        if confirm_raw not in {"yes", "on", "1", "true"}:
            return await render_action_failure(
                request,
                session,
                decision_filter,
                "Confirmation is required before any control action.",
                400,
            )
        try:
            reason = validate_reason(str(form.get("reason") or ""))
        except ValueError as exc:
            return await render_action_failure(request, session, decision_filter, str(exc), 400)

        try:
            fresh_config = await client.show_config()
        except FreqtradeError as exc:
            invalidate_overview_cache(request.app)
            return await render_action_failure(
                request,
                session,
                decision_filter,
                f"Cannot validate bot state: {exc}",
                502,
            )
        state_before = normalize_state((fresh_config or {}).get("state"))
        label: str
        command: str
        state_after: str
        upstream_method: Any

        if action == "start":
            if state_before not in {"stopped", "paused"}:
                return await render_action_failure(
                    request,
                    session,
                    decision_filter,
                    f"Start/Re-arm is only allowed while the bot is stopped or paused "
                    f"(current state: {state_before}).",
                    409,
                )
            label = "Re-arm (started trading)"
            command = "`POST /api/v1/start`"
            state_after = "running"
            upstream_method = client.start
        elif action == "pause":
            if state_before != "running":
                return await render_action_failure(
                    request,
                    session,
                    decision_filter,
                    f"Pause entries is only allowed while the bot is running "
                    f"(current state: {state_before}).",
                    409,
                )
            label = "Pause entries"
            command = "`POST /api/v1/pause`"
            state_after = "paused"
            upstream_method = client.pause
        elif action == "stop":
            if state_before not in {"running", "paused"}:
                return await render_action_failure(
                    request,
                    session,
                    decision_filter,
                    f"Full stop is only allowed while the bot is running or paused "
                    f"(current state: {state_before}).",
                    409,
                )
            label = "Full stop"
            command = "`POST /api/v1/stop`"
            state_after = "stopped"
            upstream_method = client.stop
        else:  # force-exit
            tradeid = str(form.get("tradeid") or "").strip()
            if not tradeid.isdigit():
                return await render_action_failure(
                    request,
                    session,
                    decision_filter,
                    "Force-exit requires a single numeric open trade id (never 'all').",
                    400,
                )
            if state_before not in {"running", "paused"}:
                return await render_action_failure(
                    request,
                    session,
                    decision_filter,
                    f"Force-exit is not allowed while the bot is {state_before}.",
                    409,
                )
            try:
                fresh_status = await client.status()
            except FreqtradeError as exc:
                return await render_action_failure(
                    request,
                    session,
                    decision_filter,
                    f"Cannot verify open trades: {exc}",
                    502,
                )
            open_ids = {
                str(trade.get("trade_id", trade.get("id")))
                for trade in fresh_status
                if isinstance(trade, dict) and trade.get("trade_id", trade.get("id")) is not None
            }
            if tradeid not in open_ids:
                return await render_action_failure(
                    request,
                    session,
                    decision_filter,
                    f"Trade #{tradeid} is not currently open; nothing was sent to the bot.",
                    409,
                )
            label = f"Force-exit trade #{tradeid}"
            command = "`POST /api/v1/forceexit`"
            state_after = state_before
            upstream_method = lambda: client.force_exit(tradeid)

        try:
            await upstream_method()
        except FreqtradeError as exc:
            return await render_action_failure(
                request,
                session,
                decision_filter,
                f"Upstream action failed: {exc}",
                502,
            )

        append_warning = None
        row = None
        try:
            row = append_intervention(
                settings.interventions,
                action=label,
                command=command,
                reason=reason,
                before_state=state_before,
                after_state=state_after,
            )
        except Exception as exc:  # noqa: BLE001  # action already succeeded upstream
            append_warning = f"Action succeeded, but appending the intervention row failed: {exc}"
        invalidate_overview_cache(request.app)
        data = await collect_overview(request.app, force=True)
        result = {
            "ok": True,
            "message": f"{label} succeeded.",
            "row": row,
            "warning": append_warning,
            "reason": reason,
        }
        return render_overview(
            request,
            session,
            data,
            decision_filter=decision_filter,
            status_code=200,
            action_result=result,
        )

    return app
