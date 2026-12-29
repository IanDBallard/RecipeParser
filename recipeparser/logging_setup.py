"""One console handler for the package's own loggers, unless someone got there first.

uvicorn's ``--log-level`` configures only uvicorn's loggers and leaves the root
logger bare, so under the API every ``logger.info`` in the package went nowhere
and the pipeline's "Job … completed" line never reached the container log. The
API calls :func:`configure_logging` once when its module loads.

The setup is deliberately deferential: a root logger that already has a handler
(pytest's capture, a host application's own configuration, a second call) is
left exactly as found, level included. The one thing set whatever is found is
httpx's level.
"""
from __future__ import annotations

import logging
import os
from typing import Optional

_FORMAT = "%(levelname)s %(name)s: %(message)s"

#: The lines of a conversion run, in the CLI's log and the desktop app's log panel. A long book
#: converts over days, so each line has its date, and the UTC offset rather than the zone's name,
#: which Windows spells out ("Eastern Standard Time").
RUN_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
RUN_LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S %z"


def configure_logging(logger: Optional[logging.Logger] = None) -> None:
    """Install one stderr handler on a bare logger (the root by default), at ``LOG_LEVEL`` (default INFO).

    httpx and hpack are held to WARNING first, so neither ``LOG_LEVEL=DEBUG`` nor a root someone else configured
    shows their lines.
    """
    # httpx's INFO line for each request, and the HTTP/2 header encoder's at DEBUG, hold the whole address, and so
    # user ids and the names of sources.
    for name in ("httpx", "hpack"):
        logging.getLogger(name).setLevel(logging.WARNING)
    root = logger if logger is not None else logging.getLogger()
    if root.handlers:
        return
    level_name = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
    level = logging.getLevelName(level_name)
    if not isinstance(level, int):
        level = logging.INFO
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(_FORMAT))
    root.addHandler(handler)
    root.setLevel(level)
