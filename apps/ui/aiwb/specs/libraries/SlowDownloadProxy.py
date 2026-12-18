# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""A local HTTPS proxy that can make the browser's downloads slow on demand.

How long a download takes depends on the bandwidth between the test runner and the cluster,
which no adapter size pins down: a runner beside the cluster pulls gigabytes in seconds. A
scenario that needs a download to outlast a time limit routes its browser through this proxy
and slows it once the download is about to start; everything before that runs at full speed.
Chromium's own network throttling does not apply to downloads, which is why the slowing happens
here instead.

The proxy relays CONNECT tunnels byte for byte, so TLS stays end to end between the browser and
the cluster. While slowed, bytes towards the browser are read from the server no faster than the
set rate, and the upstream socket keeps a small receive buffer, so the server is held back too
instead of finishing into buffers on this side.
"""

import errno
import os
import select
import socket
import threading
import time
from collections.abc import Callable

from robot.api.deco import keyword, library

_UPSTREAM_RECEIVE_BUFFER_BYTES = 64 * 1024
_RELAY_CHUNK_BYTES = 16 * 1024
_CONNECT_TIMEOUT_SECONDS = 30
_CONNECT_POLL_SECONDS = 0.2
_STOP_JOIN_SECONDS = 5


@library(scope="TEST", listener="SELF")
class SlowDownloadProxy:
    ROBOT_LISTENER_API_VERSION = 3

    def __init__(self) -> None:
        self._server: socket.socket | None = None
        self._armed_rate: float | None = None
        self._rate: float | None = None
        self._lock = threading.Lock()
        self._next_free = 0.0
        self._closing = threading.Event()
        # Everything stop() has to unblock: a worker parked in accept(), recv() or sendall() only
        # returns once its socket is shut down, and closing a listener from another thread does
        # not wake accept() on Linux.
        self._sockets: set[socket.socket] = set()
        self._threads: list[threading.Thread] = []

    @keyword("Start Slow Download Proxy")
    def start(self) -> str:
        """Start the proxy at full speed on a free local port and return its server address."""
        if self._server is not None:
            raise AssertionError("The slow download proxy is already running")
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(64)
        self._server = server
        self._closing.clear()
        self._track(server)
        self._spawn(self._accept_loop, server)
        return f"http://127.0.0.1:{server.getsockname()[1]}"

    @keyword("Arm Slow Downloads")
    def arm_slow_downloads(self, bytes_per_second: int) -> None:
        """Remember the rate the next download is held to, without slowing anything yet."""
        self._armed_rate = float(bytes_per_second)

    @keyword("Slow Down Armed Downloads")
    def slow_down_armed_downloads(self) -> None:
        """Cap what all tunnels together deliver to the browser at the armed rate from now on.

        Does nothing when no rate is armed, so a download step shared with scenarios that do not
        route through the proxy can call it unconditionally.
        """
        if self._armed_rate is None:
            return
        with self._lock:
            self._rate = self._armed_rate
            self._next_free = time.monotonic()

    @keyword("Stop Slow Download Proxy")
    def stop(self) -> None:
        """Close the proxy and every tunnel through it, and wait for its workers to finish.

        Does nothing when it is not running.
        """
        if self._server is None:
            return
        self._server = None
        # Setting the flag under the lock makes the snapshot final: a worker or socket registers
        # either before it, and is in it, or after, and is refused.
        with self._lock:
            self._closing.set()
            sockets, self._sockets = self._sockets, set()
            threads, self._threads = self._threads, []
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # Never connected, or the peer already hung up.
            sock.close()
        for thread in threads:
            thread.join(_STOP_JOIN_SECONDS)
        alive = [thread.name for thread in threads if thread.is_alive()]
        if alive:
            raise AssertionError(f"The slow download proxy's workers did not stop: {alive}")

    def end_test(self, data: object, result: object) -> None:  # noqa: ARG002 - Robot listener signature
        self.stop()

    def _track(self, sock: socket.socket) -> bool:
        """Register ``sock`` for stop() to shut down; once stopping, close it and return False."""
        with self._lock:
            if not self._closing.is_set():
                self._sockets.add(sock)
                return True
        sock.close()
        return False

    def _forget(self, sock: socket.socket) -> None:
        with self._lock:
            self._sockets.discard(sock)
        sock.close()

    def _spawn(self, target: Callable[..., None], *args: object) -> bool:
        """Start a worker stop() will join; once stopping, start nothing and return False.

        The thread starts while the lock is held, so stop() never snapshots one it cannot join yet.
        """
        thread = threading.Thread(target=target, args=args, daemon=True)
        with self._lock:
            if self._closing.is_set():
                return False
            self._threads = [t for t in self._threads if t.is_alive()] + [thread]
            thread.start()
        return True

    def _accept_loop(self, server: socket.socket) -> None:
        while not self._closing.is_set():
            try:
                client, _ = server.accept()
            except OSError:
                return
            if not self._track(client):
                return
            if not self._spawn(self._tunnel, client):
                self._forget(client)
                return

    def _tunnel(self, client: socket.socket) -> None:
        upstream = None
        try:
            target = self._read_connect_target(client)
            if target is None:
                client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                upstream = self._connect(target)
            except OSError:
                # Answer rather than hang up, so the client sees why its tunnel did not open.
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self._relay(client, upstream)
        except OSError:
            pass  # stop() shut the sockets down, or a peer hung up mid-tunnel.
        finally:
            for sock in (client, upstream):
                if sock is not None:
                    self._forget(sock)

    def _connect(self, target: tuple[str, int]) -> socket.socket:
        """Open the upstream connection, registered with stop() from before it starts connecting.

        A connect to an unresponsive address can take as long as the connect timeout, far longer
        than stop() waits for a worker, and nothing reliably interrupts a blocking connect() from
        another thread. So the connect is non-blocking and gives up as soon as the proxy stops.
        """
        last_error: OSError | None = None
        for family, kind, proto, _, address in socket.getaddrinfo(*target, type=socket.SOCK_STREAM):
            sock = socket.socket(family, kind, proto)
            if not self._track(sock):
                raise OSError("The slow download proxy is stopping")
            try:
                # Set before connecting: the window a socket advertises is scaled at its handshake.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, _UPSTREAM_RECEIVE_BUFFER_BYTES)
                self._connect_unless_stopping(sock, address)
                return sock
            except OSError as error:
                self._forget(sock)
                last_error = error
        raise last_error or OSError(f"No address for {target[0]}")

    def _connect_unless_stopping(self, sock: socket.socket, address: tuple) -> None:
        sock.setblocking(False)
        code = sock.connect_ex(address)
        if code not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK):
            raise OSError(code, os.strerror(code))
        deadline = time.monotonic() + _CONNECT_TIMEOUT_SECONDS
        while not select.select([], [sock], [], _CONNECT_POLL_SECONDS)[1]:
            if self._closing.is_set():
                raise OSError("The slow download proxy is stopping")
            if time.monotonic() > deadline:
                raise TimeoutError(f"Connecting to {address} took over {_CONNECT_TIMEOUT_SECONDS}s")
        code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        if code:
            raise OSError(code, os.strerror(code))
        sock.setblocking(True)

    @staticmethod
    def _read_connect_target(client: socket.socket) -> tuple[str, int] | None:
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = client.recv(4096)
            if not chunk:
                return None
            head += chunk
        method, authority, _ = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
        if method.upper() != "CONNECT":
            return None
        host, _, port = authority.rpartition(":")
        return host.strip("[]"), int(port)

    def _relay(self, client: socket.socket, upstream: socket.socket) -> None:
        peers = {client: upstream, upstream: client}
        while not self._closing.is_set():
            readable, _, _ = select.select(list(peers), [], [], 1.0)
            for sock in readable:
                chunk = sock.recv(_RELAY_CHUNK_BYTES)
                if not chunk:
                    return
                if sock is upstream:
                    self._wait_for_budget(len(chunk))
                peers[sock].sendall(chunk)

    def _wait_for_budget(self, size: int) -> None:
        """Hold this chunk until the shared rate allows it, so parallel tunnels share one cap."""
        with self._lock:
            if self._rate is None:
                return
            now = time.monotonic()
            start = max(now, self._next_free)
            self._next_free = start + size / self._rate
        # Waits on the stop signal rather than sleeping, so stop() is not held up by a slow chunk.
        if self._closing.wait(start - now):
            raise OSError("The slow download proxy is stopping")
