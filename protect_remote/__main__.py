"""Command line entry point."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from aiohttp import web

from . import __version__
from .config import ConfigError
from .service import Service
from .web import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="protect-remote", description="Off-site backup for UniFi Protect")
    parser.add_argument(
        "-c", "--config", type=Path, default=os.environ.get("PROTECT_REMOTE_CONFIG", "config/config.yaml"),
        help="configuration file, created by the setup assistant if missing (default: %(default)s)",
    )  # fmt: skip
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s"
    )
    try:
        service = Service(args.config.resolve())
    except ConfigError as err:
        sys.exit(f"Configuration error: {err}")
    cfg = service.config
    if cfg.needs_setup:
        logging.info("Not configured yet. Open http://<this server>:%d to set up.", cfg.port)
    web.run_app(create_app(service), host=cfg.host, port=cfg.port, access_log=None, print=None, shutdown_timeout=3)


if __name__ == "__main__":
    main()
