"""CLI entry point: ``uv run python -m bot.dashboard [options]``."""
from __future__ import annotations

import argparse
import logging

import uvicorn

from .app import create_app
from .config import ConfigError, load_settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bot.dashboard",
        description="Companion dashboard for the data-agent freqtrade bot",
    )
    parser.add_argument("--host", default="127.0.0.1", help="bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8081, help="bind port (default: 8081)")
    parser.add_argument(
        "--bot-api-url", default="http://127.0.0.1:8080", help="freqtrade REST API base URL"
    )
    parser.add_argument(
        "--private-config",
        default="bot/config-private.json",
        help="gitignored freqtrade private config providing API credentials/secret",
    )
    parser.add_argument("--bot-log", default="bot/bot.log", help="bot logfile path")
    parser.add_argument("--repo-root", default=None, help="repository root (default: cwd)")
    parser.add_argument(
        "--interventions", default="docs/interventions.md", help="interventions log path"
    )
    parser.add_argument(
        "--decisions-dir", default="bot/user_data/audit", help="decision JSONL directory"
    )
    parser.add_argument(
        "--experiments-dir", default="docs/experiments", help="experiment run.json directory"
    )
    parser.add_argument(
        "--experiments-db", default=None, help="optional read-only SQLite trials ledger path"
    )
    parser.add_argument(
        "--stale-after",
        type=int,
        default=300,
        help="seconds without a bot loop before RUNNING is flagged stale (default: 300)",
    )
    cookie_group = parser.add_mutually_exclusive_group()
    cookie_group.add_argument(
        "--secure-cookies",
        action="store_true",
        help="always mark the session cookie Secure (HTTPS/Tailscale Serve)",
    )
    cookie_group.add_argument(
        "--insecure-cookies",
        action="store_true",
        help="never mark the session cookie Secure (local HTTP dev overrides auto-detect)",
    )
    parser.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="explicitly allow a non-loopback bind (defense-in-depth override)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    cookie_secure: bool | None = None
    if args.secure_cookies:
        cookie_secure = True
    elif args.insecure_cookies:
        cookie_secure = False
    try:
        settings = load_settings(
            repo_root=args.repo_root,
            host=args.host,
            port=args.port,
            bot_api_url=args.bot_api_url,
            private_config=args.private_config,
            bot_log=args.bot_log,
            interventions=args.interventions,
            decisions_dir=args.decisions_dir,
            experiments_dir=args.experiments_dir,
            experiments_db=args.experiments_db,
            stale_after_seconds=args.stale_after,
            cookie_secure=cookie_secure,
            allow_non_loopback=args.allow_non_loopback,
        )
    except ConfigError as exc:
        logging.getLogger(__name__).error("%s", exc)
        return 2
    app = create_app(settings)
    logging.getLogger(__name__).info("starting dashboard: %s", settings.safe_repr)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
