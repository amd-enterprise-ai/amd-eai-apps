# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""The slow-download proxy is what makes the long-export scenario take over a minute on any
cluster. If it stopped slowing downloads, the scenario would pass on a cluster whose UI route still
cuts long exports off; if it slowed everything from the start, logging in through it would crawl."""

import socket
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "libraries"))
import SlowDownloadProxy as proxy_module  # noqa: E402
from SlowDownloadProxy import SlowDownloadProxy  # noqa: E402

PAYLOAD_BYTES = 256 * 1024
# A broken proxy must fail a test, not hang the whole pytest run.
SOCKET_TIMEOUT_SECONDS = 10
RATE_BYTES_PER_SECOND = 128 * 1024


@pytest.fixture
def origin():
    """A local server that sends a fixed payload to every connection and closes it."""
    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.sendall(b"x" * PAYLOAD_BYTES)

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1]
    server.close()


@pytest.fixture
def proxy():
    instance = SlowDownloadProxy()
    yield instance
    instance.stop()


def _connect_to_proxy(proxy_url: str) -> socket.socket:
    host, proxy_port = proxy_url.removeprefix("http://").split(":")
    return socket.create_connection((host, int(proxy_port)), timeout=SOCKET_TIMEOUT_SECONDS)


def _open_tunnel(sock: socket.socket, port: int) -> bytes:
    """Ask for a tunnel to ``port`` and return the proxy's reply head."""
    sock.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    reply = b""
    while b"\r\n\r\n" not in reply:
        chunk = sock.recv(1)
        if not chunk:
            raise AssertionError(f"The proxy hung up before answering the CONNECT; it sent {reply!r}")
        reply += chunk
    return reply


def _fetch_through(proxy_url: str, port: int) -> tuple[int, float]:
    with _connect_to_proxy(proxy_url) as sock:
        reply = _open_tunnel(sock, port)
        assert reply.startswith(b"HTTP/1.1 200")
        started = time.monotonic()
        received = 0
        while chunk := sock.recv(65536):
            received += len(chunk)
        return received, time.monotonic() - started


def test_tunnel_runs_at_full_speed_until_slowed(proxy, origin):
    url = proxy.start()
    proxy.arm_slow_downloads(RATE_BYTES_PER_SECOND)
    received, elapsed = _fetch_through(url, origin)
    assert received == PAYLOAD_BYTES
    assert elapsed < 1


def test_slowed_tunnel_delivers_everything_no_faster_than_the_rate(proxy, origin):
    url = proxy.start()
    proxy.arm_slow_downloads(RATE_BYTES_PER_SECOND)
    proxy.slow_down_armed_downloads()
    received, elapsed = _fetch_through(url, origin)
    assert received == PAYLOAD_BYTES
    # The first chunk goes straight through, so the floor is one chunk short of the full payload.
    assert elapsed >= (PAYLOAD_BYTES - 16 * 1024) / RATE_BYTES_PER_SECOND


def test_slowing_without_an_armed_rate_changes_nothing(proxy, origin):
    url = proxy.start()
    proxy.slow_down_armed_downloads()
    _, elapsed = _fetch_through(url, origin)
    assert elapsed < 1


def test_unreachable_target_is_answered_instead_of_hung_up(proxy):
    url = proxy.start()
    with socket.create_server(("127.0.0.1", 0)) as placeholder:
        closed_port = placeholder.getsockname()[1]
    with _connect_to_proxy(url) as sock:
        assert _open_tunnel(sock, closed_port).startswith(b"HTTP/1.1 502")


def test_stop_ends_every_worker_and_tunnel(proxy, origin):
    before = set(threading.enumerate())
    url = proxy.start()
    proxy.arm_slow_downloads(1024)
    proxy.slow_down_armed_downloads()
    # One client that never finishes its CONNECT, one mid-way through a slowed download.
    idle = _connect_to_proxy(url)
    busy = _connect_to_proxy(url)
    assert _open_tunnel(busy, origin).startswith(b"HTTP/1.1 200")
    busy.recv(1)
    proxy.stop()
    leaked = [thread.name for thread in threading.enumerate() if thread not in before]
    assert not leaked, f"Proxy threads still running after stop: {leaked}"
    with idle, busy:
        for sock in (idle, busy):
            while sock.recv(65536):
                pass  # Whatever was in flight drains, then the proxy's side is closed.


@pytest.fixture
def unanswered_port():
    """A local port whose listen backlog is full, so a new connect to it stays pending."""
    server = socket.create_server(("127.0.0.1", 0), backlog=1)
    port = server.getsockname()[1]
    fillers = []
    while True:
        filler = socket.socket()
        filler.settimeout(0.3)
        try:
            filler.connect(("127.0.0.1", port))
        except TimeoutError:
            filler.close()
            break
        fillers.append(filler)
        assert len(fillers) < 64, "The listen backlog never filled up"
    yield port
    for filler in fillers:
        filler.close()
    server.close()


def test_stop_abandons_a_pending_upstream_connect(proxy, unanswered_port):
    """stop() must not wait out the connect timeout of a tunnel whose target never answers."""
    before = set(threading.enumerate())
    url = proxy.start()
    with _connect_to_proxy(url) as client:
        client.sendall(f"CONNECT 127.0.0.1:{unanswered_port} HTTP/1.1\r\n\r\n".encode())
        time.sleep(0.5)  # Let the worker get into its connect.
        started = time.monotonic()
        proxy.stop()
        assert time.monotonic() - started < 3
    leaked = [thread.name for thread in threading.enumerate() if thread not in before]
    assert not leaked, f"Proxy threads still running after stop: {leaked}"


def test_stop_while_a_worker_is_being_started_joins_it_cleanly(proxy, monkeypatch):
    """stop() racing a worker that is being started must neither fail nor leave the worker behind.

    The worker is spawned from a thread of its own, as the proxy does from its accept loop, and
    held between being created and being started until stop() is under way, so stop() meets it in
    exactly that gap.
    """
    created = threading.Event()
    stopping = threading.Event()
    real_thread = threading.Thread

    class PausedThread(threading.Thread):
        def start(self) -> None:
            if getattr(self, "_target", None) is worker:
                created.set()
                stopping.wait(SOCKET_TIMEOUT_SECONDS)
                time.sleep(0.3)
            super().start()

    def worker() -> None:
        stopping.wait(SOCKET_TIMEOUT_SECONDS)

    proxy.start()
    monkeypatch.setattr(proxy_module.threading, "Thread", PausedThread)
    before = set(threading.enumerate())
    spawner = real_thread(target=proxy._spawn, args=(worker,), daemon=True)
    spawner.start()
    assert created.wait(SOCKET_TIMEOUT_SECONDS)
    stopping.set()
    proxy.stop()
    spawner.join(SOCKET_TIMEOUT_SECONDS)
    leaked = [thread.name for thread in threading.enumerate() if thread not in before and thread is not spawner]
    assert not leaked, f"Proxy threads still running after stop: {leaked}"


def test_proxy_refuses_anything_but_a_tunnel(proxy):
    url = proxy.start()
    with _connect_to_proxy(url) as sock:
        sock.sendall(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
        assert sock.recv(64).startswith(b"HTTP/1.1 405")
