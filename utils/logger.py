from __future__ import annotations

import logging
import sys
from pathlib import Path

from core.state import StateStore, StateStoreLogHandler


LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DEFAULT_LOG_PATH = Path("logs") / "gateway.log"


class PrefixExcludeFilter(logging.Filter):
    def __init__(self, prefixes: list[str] | None = None) -> None:
        super().__init__()
        self.prefixes = [item for item in (prefixes or []) if item]

    def filter(self, record: logging.LogRecord) -> bool:
        logger_name = record.name
        for prefix in self.prefixes:
            if logger_name == prefix or logger_name.startswith(f"{prefix}."):
                return False
        return True


class ExactExcludeFilter(logging.Filter):
    def __init__(self, names: list[str] | None = None) -> None:
        super().__init__()
        self.names = {item for item in (names or []) if item}

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name not in self.names


def setup_logging(
    level: int = logging.DEBUG,
    log_path: Path | None = None,
    *,
    state_store: StateStore | None = None,
    disabled_logger_prefixes: list[str] | None = None,
    disabled_logger_names: list[str] | None = None,
) -> None:
    path = _resolve_log_path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    formatter = logging.Formatter(LOG_FORMAT)
    prefix_filter = PrefixExcludeFilter(disabled_logger_prefixes)
    exact_filter = ExactExcludeFilter(disabled_logger_names)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(prefix_filter)
    console_handler.addFilter(exact_filter)

    file_handler = logging.FileHandler(path, encoding="utf-8")
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(prefix_filter)
    file_handler.addFilter(exact_filter)

    root.addHandler(console_handler)
    root.addHandler(file_handler)

    if state_store is not None:
        state_handler = StateStoreLogHandler(state_store)
        state_handler.setLevel(level)
        state_handler.setFormatter(formatter)
        state_handler.addFilter(prefix_filter)
        state_handler.addFilter(exact_filter)
        root.addHandler(state_handler)


def _resolve_log_path(log_path: Path | None) -> Path:
    if log_path is not None:
        return Path(log_path)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / DEFAULT_LOG_PATH
    return DEFAULT_LOG_PATH
