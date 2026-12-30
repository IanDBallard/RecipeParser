"""The watchdog that holds the guarded fetch (``io/readers/guarded_fetch.py``) to its wall-clock budget
(Cayenne F-1080).

``requests`` blocks until a reply's headers have all arrived, and a read timeout bounds each read, not
the reply: headers or a body sent a byte at a time hold a GET for as long as the sender likes. The
watchdog shuts, at the deadline, the socket of every connection the call's pools have made, so the
blocked read fails at once and the guarded fetch names it a timeout.
"""
from __future__ import annotations

import functools
import logging
import socket
import threading
import time
from typing import Any, Callable, List

import urllib3
from requests.adapters import HTTPAdapter  # type: ignore[import-untyped]

log = logging.getLogger(__name__)


class Watchdog:
    """The guarded fetch's deadline: at it, every socket the call's connections opened is shut, so a
    blocked read fails."""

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
        """Raise the guarded fetch's timeout once the budget is spent."""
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
        log.debug("The guarded fetch: a socket was already closed at the deadline (%r).", exc)


PeerCheck = Callable[[str], None]


def _any_peer(_address: str) -> None:
    """The check of a connection to a proxy: none."""


class _WatchedHTTPConnection(urllib3.connection.HTTPConnection):
    """An http connection handed to ``watch`` when made, and checked against it once connected."""

    def __init__(self, *args: Any, watch: Watchdog, check_peer: PeerCheck, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._watch = watch
        self._check_peer = check_peer
        watch.watch(self)

    def connect(self) -> None:
        super().connect()
        _after_connect(self, self._watch, self._check_peer)


class _WatchedHTTPSConnection(urllib3.connection.HTTPSConnection):
    """An https connection handed to ``watch`` when made, and checked against it once connected:
    after the TCP connect, the proxy's tunnel and the TLS handshake, which ``connect`` does in turn."""

    def __init__(self, *args: Any, watch: Watchdog, check_peer: PeerCheck, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._watch = watch
        self._check_peer = check_peer
        watch.watch(self)

    def connect(self) -> None:
        super().connect()
        _after_connect(self, self._watch, self._check_peer)


def _after_connect(connection: Any, watch: Watchdog, check_peer: PeerCheck) -> None:
    """Shut a connection that finished connecting after the deadline, which the watchdog, firing while
    it had no socket, could not shut; raise a connect timeout, which the guarded fetch names "did not
    respond in time.". Then check the address the connection reached."""
    if watch.spent():
        _shut(connection)
        raise urllib3.exceptions.ConnectTimeoutError(
            connection, "the guarded fetch's budget was spent while connecting"
        )
    check_peer(connection.sock.getpeername()[0])


class _WatchedHTTPPool(urllib3.HTTPConnectionPool):
    """An http pool whose connections are watched."""

    def __init__(self, *args: Any, watch: Watchdog, check_peer: PeerCheck, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.ConnectionCls = functools.partial(_WatchedHTTPConnection, watch=watch, check_peer=check_peer)


class _WatchedHTTPSPool(urllib3.HTTPSConnectionPool):
    """An https pool whose connections are watched."""

    def __init__(self, *args: Any, watch: Watchdog, check_peer: PeerCheck, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.ConnectionCls = functools.partial(_WatchedHTTPSConnection, watch=watch, check_peer=check_peer)


class WatchedAdapter(HTTPAdapter):
    """requests' adapter whose pools, direct and through a proxy, make watched connections.

    ``check_peer`` is given the address each direct connection reached, before anything is asked of it, and
    raises to refuse it: the name was checked by an earlier lookup, which a hostile DNS server can answer
    differently. A proxy's own address is private by design and is not checked.

    urllib3 makes a pool by calling its manager's ``pool_classes_by_scheme`` entry; both overridden
    methods are the ones requests documents for subclassing.
    """

    def __init__(self, watch: Watchdog, check_peer: PeerCheck) -> None:
        self._watch = watch
        self._check_peer = check_peer
        super().__init__()

    def _watched(self, manager: Any, check_peer: PeerCheck) -> Any:
        manager.pool_classes_by_scheme = {
            "http": functools.partial(_WatchedHTTPPool, watch=self._watch, check_peer=check_peer),
            "https": functools.partial(_WatchedHTTPSPool, watch=self._watch, check_peer=check_peer),
        }
        return manager

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self._watched(self.poolmanager, self._check_peer)

    def proxy_manager_for(self, proxy: str, **proxy_kwargs: Any) -> Any:
        return self._watched(super().proxy_manager_for(proxy, **proxy_kwargs), _any_peer)
