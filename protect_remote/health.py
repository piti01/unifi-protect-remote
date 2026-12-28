"""For the health check of the container: does the web interface answer at the port that is configured?"""

import os
from pathlib import Path
from urllib.request import urlopen

from .config import Config, load


def address(cfg: Config) -> str:
    host = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(cfg.host, cfg.host)  # noqa: S104
    return f"http://{f'[{host}]' if ':' in host else host}:{cfg.port}/healthz"


if __name__ == "__main__":
    urlopen(address(load(Path(os.environ["PROTECT_REMOTE_CONFIG"]))), timeout=5)  # noqa: S310 - always http
