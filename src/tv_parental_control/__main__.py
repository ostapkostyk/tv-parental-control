"""Entry point: ``python -m tv_parental_control``."""

from __future__ import annotations

import asyncio
import logging
import sys

from dotenv import find_dotenv, load_dotenv

from .bot import ControlBot
from .config import ConfigError, load_config
from .i18n import Texts
from .service import Service
from .state import StateStore


async def _run() -> None:
    config = load_config()
    logging.getLogger().setLevel(config.log_level)
    config.data_dir.mkdir(parents=True, exist_ok=True)
    service = Service(config, StateStore(config.state_file))
    await ControlBot(service, Texts(config.language)).run()


def main() -> int:
    # Reads .env from the current directory. Values already set in the environment
    # (e.g. by systemd EnvironmentFile) win over .env.
    load_dotenv(find_dotenv(usecwd=True), override=False)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    try:
        asyncio.run(_run())
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
