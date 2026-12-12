"""API Sentinel — Automated HTTP API monitoring and observability."""

from __future__ import annotations

import logging
import sys

__version__ = "0.1.0"


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Configure structured console logging for API Sentinel."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger = logging.getLogger("api_sentinel")
    logger.setLevel(numeric_level)

    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%SZ",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    else:
        for handler in logger.handlers:
            handler.setLevel(numeric_level)

    logger.propagate = False
    return logger
