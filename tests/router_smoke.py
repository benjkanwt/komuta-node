#!/usr/bin/env python3
"""Smoke test for ws_router.py path splitting (no real credentials).

Starts two dummy loopback backends and the router on ephemeral ports,
then checks: DE path -> backend A, TW path (with query) -> backend B,
unknown path -> 404.
"""
import os
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTER = os.path.join(HERE, "..", "ws_router.py")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def dummy_backend(port, label, ready):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(5)
    ready.set()
    while True:
        conn, _ = srv.accept()
        data = conn.recv(4096)
        conn.sendall(b"BACKEND-" + label + b"\r\n")
        conn.close()


def request(port, path):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(
            f"GET {path} HTTP/1.1\r\nHost: example\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n".encode()
        )
        return s.recv(4096)


def main():
    de_port, tw_port, router_port = free_port(), free_port(), free_port()
    for port, label in ((de_port, b"DE"), (tw_port, b"TW")):
        ready = threading.Event()
        threading.Thread(
            target=dummy_backend, args=(port, label, ready), daemon=True
        ).start()
        ready.wait(5)
    env = dict(
        os.environ,
        PORT=str(router_port),
        DE_WS_PATH="/de-test-path",
        TW_WS_PATH="/tw-test-path",
        INTERNAL_DE_PORT=str(de_port),
        INTERNAL_TW_PORT=str(tw_port),
    )
    proc = subprocess.Popen(
        [sys.executable, ROUTER], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", router_port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        assert b"BACKEND-DE" in request(router_port, "/de-test-path"), "DE route"
        assert b"BACKEND-TW" in request(router_port, "/tw-test-path?ed=2048"), "TW route"
        assert b"404" in request(router_port, "/nope"), "unknown path 404"
        print("router_smoke: ok (de, tw+query, unknown=404)")
    finally:
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == "__main__":
    main()
