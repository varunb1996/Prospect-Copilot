"""Logging to logs/prospect_copilot.log + console, plus an optional UI hook."""
from __future__ import annotations

import logging
from typing import Callable

from .paths import LOG_DIR

_FMT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_configured = False


def setup_logging(level: int = logging.INFO) -> None:
    global _configured
    if _configured:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("prospect_copilot")
    root.setLevel(level)
    fh = logging.FileHandler(LOG_DIR / "prospect_copilot.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter(_FMT))
    ch = logging.StreamHandler()
    ch.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
    root.addHandler(fh)
    root.addHandler(ch)
    # Quiet noisy libraries
    for name in ("httpx", "openai", "urllib3", "primp", "ddgs"):
        logging.getLogger(name).setLevel(logging.WARNING)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"prospect_copilot.{name}")


class CallbackHandler(logging.Handler):
    """Forwards formatted log lines to a callback (used for the Streamlit log pane)."""

    def __init__(self, callback: Callable[[str], None]):
        super().__init__()
        self.callback = callback
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.callback(self.format(record))
        except Exception:
            pass
