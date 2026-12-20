"""The watchdog that holds ``page_get`` (``io/readers/guarded_fetch.py``) to its wall-clock budget (Cayenne F-1080).

``requests`` blocks until a reply's headers have all arrived, and a read timeout bounds each read, not
the reply: headers or a body sent a byte at a time hold a GET for as long as the sender likes. The
watchdog shuts, at the deadline, the socket of every connection the call's pools have made, so the
blocked read fails at once and ``page_get`` names it a timeout.
"""
from __future__ import annotations

import functools
import logging
import socket
import threading
import time
from typing import Any, List

import urllib3
from requests.adapters import HTTPAdapter  # type: ignore[import-untyped]

log = logging.getLogger(__name__)


class Watchdog:
    """``page_get``'s deadline: at it, every socket the call's connections opened is shut, so a blocked read fails."""

    def __init__(self, budget_s: float) -> None:
        """Start the clock: the deadline is ``budget_s`` from now (now, for a budget of 0 or less)."""
        self.deadline = time.monotonic() + budget_s
        self._lock = threading.Lock()
        self._connections: List[Any] = []
        self._fired = False
        self._timer = threading.Timer(max(0.0, budget_s), self._fire)
        self._timer.daemon = True
        self._timer.start()

    def watch(self, connection: Any) -> None:
        """Shut ``connection``'s socket at the deadline, or at once if the deadline has passed."""
        with self._lock:
            self._connections.append(connection)
            fired = self._fired
        if fired:
            _shut(connection)

    def _fire(self) -> None:
        with self._lock:
            self._fired = True
            connections = list(self._connections)
        for connection in connections:
            _shut(connection)

    def spent(self) -> bool:
        """True once the deadline has passed, whether or not the timer has fired yet."""
        return self._fired or time.monotonic() >= self.deadline

    def check(self) -> None:
        """Raise ``page_get``'s timeout once the budget is spent."""
        from recipeparser.exceptions import UrlFetchError

        if self.spent():
            raise UrlFetchError("did not respond in time.", kind="timed_out")

    def stop(self) -> None:
        """Cancel the timer and wait for its thread, so no thread outlives the call."""
        self._timer.cancel()
        self._timer.join()


def _shut(connection: Any) -> None:
    """Shut ``connection``'s socket both ways; one not connected yet has none to shut."""
    sock = connection.sock
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError as exc:  # fail-loud.bare-except-ok: a socket the peer or the pool closed first is already shut
        log.debug("page_get: a socket was already closed at the deadline (%r).", exc)


class _WatchedHTTPConnection(urllib3.connection.HTTPConnection):
    """An http connection handed to ``watch`` when made, and checked against it once connected."""

    def __init__(self, *args: Any, watch: Watchdog, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._watch = watch
        watch.watch(self)

    def connect(self) -> None:
        super().connect()
        _after_connect(self, self._watch)


class _WatchedHTTPSConnection(urllib3.connection.HTTPSConnection):
    """An https connection handed to ``watch`` when made, and checked against it once connected:
    after the TCP connect, the proxy's tunnel and the TLS handshake, which ``connect`` does in turn."""

    def __init__(self, *args: Any, watch: Watchdog, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._watch = watch
        watch.watch(self)

    def connect(self) -> None:
        super().connect()
        _after_connect(self, self._watch)


def _after_connect(connection: Any, watch: Watchdog) -> None:
    """Shut a connection that finished connecting after the deadline, which the watchdog, firing while
    it had no socket, could not shut; raise a connect timeout, which ``page_get`` names "did not respond
    in time."."""
    if watch.spent():
        _shut(connection)
        raise urllib3.exceptions.ConnectTimeoutError(connection, "page_get's budget was spent while connecting")


class _WatchedHTTPPool(urllib3.HTTPConnectionPool):
    """An http pool whose connections are watched."""

    def __init__(self, *args: Any, watch: Watchdog, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.ConnectionCls = functools.partial(_WatchedHTTPConnection, watch=watch)


class _WatchedHTTPSPool(urllib3.HTTPSConnectionPool):
    """An https pool whose connections are watched."""

    def __init__(self, *args: Any, watch: Watchdog, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.ConnectionCls = functools.partial(_WatchedHTTPSConnection, watch=watch)


class WatchedAdapter(HTTPAdapter):
    """requests' adapter whose pools, direct and through a proxy, make watched connections.

    urllib3 makes a pool by calling its manager's ``pool_classes_by_scheme`` entry; both overridden
    methods are the ones requests documents for subclassing.
    """

    def __init__(self, watch: Watchdog) -> None:
        self._watch = watch
        super().__init__()

    def _watched(self, manager: Any) -> Any:
        manager.pool_classes_by_scheme = {
            "http": functools.partial(_WatchedHTTPPool, watch=self._watch),
            "https": functools.partial(_WatchedHTTPSPool, watch=self._watch),
        }
        return manager

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self._watched(self.poolmanager)

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        return self._watched(super().proxy_manager_for(proxy, **proxy_kwargs))
