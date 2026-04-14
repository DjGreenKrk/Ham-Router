from __future__ import annotations

import logging
from pathlib import Path

from core.state import StateStore, StateStoreLogHandler


LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DEFAULT_LOG_PATH = Path("logs") / "gateway.log"


def setup_logging(
    level: int = logging.DEBUG,
    log_path: Path | None = None,
    *,
    state_store: StateStore | None = None,
) -> None:
    path = log_path or DEFAULT_LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    formatter = logging.Formatter(LOG_FORMAT)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(path, encoding="utf-8")
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)

    root.addHandler(console_handler)
    root.addHandler(file_handler)

    if state_store is not None:
        state_handler = StateStoreLogHandler(state_store)
        state_handler.setLevel(level)
        state_handler.setFormatter(formatter)
        root.addHandler(state_handler)
