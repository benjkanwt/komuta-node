#!/usr/bin/env python3
"""Path-based front router for the two sing-box VLESS+WS inbounds.

Why this exists: sing-box cannot bind two WS inbounds to the same port with
different paths, and Hostly exposes exactly one port ($PORT) behind its
TLS-terminating reverse proxy. So this tiny TCP splicer listens on $PORT,
peeks at the HTTP request line of the WebSocket upgrade, and forwards the
raw byte stream to the matching loopback sing-box inbound:

    $DE_WS_PATH -> 127.0.0.1:$INTERNAL_DE_PORT (vless-de)
    $TW_WS_PATH -> 127.0.0.1:$INTERNAL_TW_PORT (vless-tw)
    anything else -> 404

It does not terminate TLS (Hostly already did), does not parse WebSocket
frames, and never logs paths or headers.
"""
import os
import socket
import sys
import threading

MAX_HEADER = 16384
BUF = 65536


def env_port(name, default):
    raw = os.environ.get(name, "").strip() or str(default)
    try:
        port = int(raw)
    except ValueError:
        print(f"ws_router: env {name} is not an integer port", file=sys.stderr)
        sys.exit(1)
    if not 1 <= port <= 65535:
        print(f"ws_router: env {name} port out of range", file=sys.stderr)
        sys.exit(1)
    return port


def read_header(conn):
    """Read until end of HTTP headers. Returns bytes read (may include
    bytes past the header terminator, e.g. early WS frames)."""
    data = b""
    while b"\r\n\r\n" not in data and len(data) <= MAX_HEADER:
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


def request_path(header):
    try:
        line = header.split(b"\r\n", 1)[0].decode("latin-1")
        parts = line.split(" ")
        if len(parts) < 2:
            return None
        target = parts[1]
    except Exception:
        return None
    # Strip query string (clients may append ?ed=... for early data).
    return target.split("?", 1)[0].split("#", 1)[0]


def splice(src, dst):
    try:
        while True:
            data = src.recv(BUF)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def handle(client, routes):
    try:
        client.settimeout(30)
        header = read_header(client)
        path = request_path(header)
        backend_port = routes.get(path)
        if backend_port is None:
            client.sendall(
                b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n"
                b"Connection: close\r\n\r\n"
            )
            client.close()
            return
        backend = socket.create_connection(("127.0.0.1", backend_port), timeout=10)
        backend.settimeout(None)
        client.settimeout(None)
        backend.sendall(header)
        t = threading.Thread(target=splice, args=(backend, client), daemon=True)
        t.start()
        splice(client, backend)
        t.join(timeout=5)
    except OSError:
        pass
    finally:
        try:
            client.close()
        except OSError:
            pass


def main():
    de_path = os.environ.get("DE_WS_PATH", "").strip()
    tw_path = os.environ.get("TW_WS_PATH", "").strip()
    if not de_path or not tw_path or de_path == tw_path:
        print(
            "ws_router: DE_WS_PATH/TW_WS_PATH missing or identical",
            file=sys.stderr,
        )
        sys.exit(1)
    routes = {
        de_path: env_port("INTERNAL_DE_PORT", 10001),
        tw_path: env_port("INTERNAL_TW_PORT", 10002),
    }
    port = env_port("PORT", 8080)
    server = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    except (AttributeError, OSError):
        pass
    try:
        server.bind(("::", port))
    except OSError:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("0.0.0.0", port))
    server.listen(128)
    print(f"ws_router: listening on port {port}", flush=True)
    while True:
        try:
            client, _ = server.accept()
        except OSError:
            continue
        threading.Thread(
            target=handle, args=(client, routes), daemon=True
        ).start()


if __name__ == "__main__":
    main()
