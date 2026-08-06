"""Command line entry point."""

from __future__ import annotations

import argparse
import logging

import uvicorn

from .app import create_app
from .config import load_settings


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="poeflip",
        description="Find bulk-exchange flips in Path of Exile, with a confidence rating.",
    )
    parser.add_argument("--league", help="League to scan (default: current challenge league)")
    parser.add_argument("--host", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Port (default 8080)")
    parser.add_argument("--config", help="Path to a config.toml")
    parser.add_argument(
        "--mock",
        action="store_true",
        default=None,
        help="Run entirely from fixtures, with no network access",
    )
    parser.add_argument("--top-n", type=int, dest="top_n", help="How many items to verify live")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    settings = load_settings(
        args.config,
        league=args.league,
        host=args.host,
        port=args.port,
        mock=args.mock,
        top_n=args.top_n,
    )
    if settings.contact_is_placeholder and not settings.mock:
        logging.getLogger(__name__).warning(
            "POEFLIP_CONTACT_EMAIL is unset. The trade API expects a contact "
            "address in the User-Agent; please set one before running live."
        )
    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()
