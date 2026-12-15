#!/usr/bin/env python3
"""Generate sing-box config.json from environment variables.

Secrets are read from env only and written to the output config file
(mode 0600). Error messages name the offending variable, never its value.

Topology (single container):
  Hostly reverse proxy (TLS terminated there)
    -> ws_router.py on $PORT, splits by WS path
       -> 127.0.0.1:$INTERNAL_DE_PORT  vless-de  -> direct (Germany egress)
       -> 127.0.0.1:$INTERNAL_TW_PORT  vless-tw
            IPv6 dest -> wg-getip (inner WG, Taipei, pure IPv6)
                            detour wg-route64 (outer WG, Frankfurt)
            IPv4 dest -> direct (no blackhole for v4-only targets)
"""
import argparse
import base64
import ipaddress
import json
import os
import sys
import uuid as uuid_mod


def fail(msg):
    print(f"gen_config: error: {msg}", file=sys.stderr)
    sys.exit(1)


def req(name):
    v = os.environ.get(name, "").strip()
    if not v:
        fail(f"missing required env {name}")
    return v


def opt(name, default):
    return os.environ.get(name, "").strip() or default


def req_port(name):
    v = req(name)
    try:
        p = int(v)
    except ValueError:
        fail(f"env {name} is not an integer port")
    if not 1 <= p <= 65535:
        fail(f"env {name} port out of range")
    return p


def opt_port(name, default):
    v = opt(name, str(default))
    try:
        p = int(v)
    except ValueError:
        fail(f"env {name} is not an integer port")
    if not 1 <= p <= 65535:
        fail(f"env {name} port out of range")
    return p


def opt_int(name, default, lo, hi):
    v = opt(name, str(default))
    try:
        n = int(v)
    except ValueError:
        fail(f"env {name} is not an integer")
    if not lo <= n <= hi:
        fail(f"env {name} out of range {lo}-{hi}")
    return n


def check_uuid(name, value):
    try:
        uuid_mod.UUID(value)
    except (ValueError, AttributeError):
        fail(f"env {name} is not a valid UUID")
    return value


def check_path(name, value):
    if not value.startswith("/") or " " in value or "?" in value or "#" in value:
        fail(f"env {name} must be a plain absolute path like /abc123")
    if value == "/":
        fail(f"env {name} must not be / (router needs distinct paths)")
    return value


def check_wg_key(name, value):
    try:
        raw = base64.b64decode(value, validate=True)
    except Exception:
        fail(f"env {name} is not valid base64 (WireGuard key expected)")
    if len(raw) != 32:
        fail(f"env {name} does not decode to 32 bytes (WireGuard key expected)")
    return value


def check_addresses(name, value, require_v6=False):
    parts = [p.strip() for p in value.split(",") if p.strip()]
    if not parts:
        fail(f"env {name} is empty")
    for part in parts:
        try:
            ipaddress.ip_interface(part)
        except ValueError:
            fail(f"env {name} contains an invalid IP prefix")
    if require_v6 and not any(":" in p for p in parts):
        fail(f"env {name} must contain an IPv6 address")
    return parts


def wg_peer(pubkey_name, psk_name, endpoint_host, endpoint_port, allowed_ips, keepalive):
    peer = {
        "address": endpoint_host,
        "port": endpoint_port,
        "public_key": check_wg_key(pubkey_name, req(pubkey_name)),
        "allowed_ips": allowed_ips,
        "persistent_keepalive_interval": keepalive,
    }
    psk = os.environ.get(psk_name, "").strip()
    if psk:
        peer["pre_shared_key"] = check_wg_key(psk_name, psk)
    return peer


def build_config():
    de_uuid = check_uuid("DE_UUID", req("DE_UUID"))
    tw_uuid = check_uuid("TW_UUID", req("TW_UUID"))
    de_path = check_path("DE_WS_PATH", req("DE_WS_PATH"))
    tw_path = check_path("TW_WS_PATH", req("TW_WS_PATH"))
    if de_uuid == tw_uuid:
        fail("DE_UUID and TW_UUID must differ")
    if de_path == tw_path:
        fail("DE_WS_PATH and TW_WS_PATH must differ")

    de_port = opt_port("INTERNAL_DE_PORT", 10001)
    tw_port = opt_port("INTERNAL_TW_PORT", 10002)
    if de_port == tw_port:
        fail("INTERNAL_DE_PORT and INTERNAL_TW_PORT must differ")

    keepalive = opt_int("WG_KEEPALIVE", 25, 0, 3600)
    outer_mtu = opt_int("WG_OUTER_MTU", 1420, 576, 9000)
    inner_mtu = opt_int("WG_INNER_MTU", 1280, 576, 9000)

    # Outer endpoint must be a pinned IPv4 literal: the container egress is
    # IPv4, and a hostname here would add a DNS dependency (and a possible
    # AAAA answer the container cannot dial) before the chain even starts.
    outer_host = req("WG_OUTER_ENDPOINT_HOST")
    try:
        outer_ip = ipaddress.ip_address(outer_host)
    except ValueError:
        fail("env WG_OUTER_ENDPOINT_HOST must be a pinned IPv4 literal, not a hostname")
    if outer_ip.version != 4:
        fail("env WG_OUTER_ENDPOINT_HOST must be an IPv4 literal")

    # Inner endpoint hostname (GetIP). Originally assumed AAAA-only, hence
    # detour via the outer tunnel + ipv6_only resolution; live check
    # 2026-12-16 showed the Taipei endpoint is A-only (no AAAA), so the
    # detour and resolver strategy are env-selectable: WG_INNER_DETOUR=
    # direct + WG_INNER_RESOLVER_STRATEGY=ipv4_only dials the endpoint
    # straight from the container egress. Defaults keep the chained mode.
    inner_host = req("WG_INNER_ENDPOINT_HOST")
    inner_detour = opt("WG_INNER_DETOUR", "wg-route64")
    if inner_detour not in ("wg-route64", "direct"):
        fail("env WG_INNER_DETOUR must be wg-route64 or direct")
    inner_resolver_strategy = opt("WG_INNER_RESOLVER_STRATEGY", "ipv6_only")
    if inner_resolver_strategy not in (
        "ipv6_only", "ipv4_only", "prefer_ipv6", "prefer_ipv4"
    ):
        fail("env WG_INNER_RESOLVER_STRATEGY is not a sing-box DNS strategy")

    dns_direct_server = opt("DNS_DIRECT_SERVER", "8.8.8.8")
    dns_tw_server = opt("DNS_TW_SERVER", "2001:4860:4860::8888")
    log_level = opt("LOG_LEVEL", "info")
    if log_level not in ("trace", "debug", "info", "warn", "error", "fatal", "panic"):
        fail("env LOG_LEVEL is not a sing-box log level")

    config = {
        "log": {"level": log_level, "timestamp": True},
        "dns": {
            "servers": [
                {
                    # DoH over the direct (Germany) egress. IP literal, so
                    # no bootstrap resolver is needed.
                    "type": "https",
                    "tag": "dns-direct",
                    "server": dns_direct_server,
                    "server_port": 443,
                    "path": "/dns-query",
                    "tls": {"enabled": True, "server_name": "dns.google"},
                    "detour": "direct",
                },
                {
                    # DoH to a Google IPv6 resolver, reached only through
                    # the inner (Taipei) WG tunnel: answers are geo-placed
                    # for Taiwan and AAAA is always available.
                    "type": "https",
                    "tag": "dns-tw",
                    "server": dns_tw_server,
                    "server_port": 443,
                    "path": "/dns-query",
                    "tls": {"enabled": True, "server_name": "dns.google"},
                    "detour": "wg-getip",
                },
            ],
            # NOTE: sing-box 1.14 removed `strategy` from DNS rule actions.
            # Per-inbound server selection lives here; address-family
            # preference is enforced where it matters:
            #  - Taiwan domain destinations: route `resolve` action with
            #    strategy prefer_ipv6 via dns-tw (see route.rules), so
            #    dual-stack targets resolve to AAAA and enter the tunnel
            #    even when the client never did its own DNS.
            #  - Hijacked client DNS via Taiwan: A and AAAA both answered
            #    from Taiwan; the client stack prefers AAAA and the
            #    ip_version route rules send it into the tunnel.
            #  - Germany: AAAA queries get an empty NOERROR (ipv4_only
            #    emulation, matching today's Node behaviour on an
            #    IPv4-only egress), domain destinations resolve ipv4_only
            #    via the direct outbound's domain_resolver.
            "rules": [
                {
                    "inbound": ["vless-tw"],
                    "action": "route",
                    "server": "dns-tw",
                },
                {
                    "inbound": ["vless-de"],
                    "query_type": ["AAAA"],
                    "action": "predefined",
                    "rcode": "NOERROR",
                },
                {
                    "inbound": ["vless-de"],
                    "action": "route",
                    "server": "dns-direct",
                },
            ],
            "final": "dns-direct",
            "strategy": "prefer_ipv4",
        },
        "inbounds": [
            {
                "type": "vless",
                "tag": "vless-de",
                "listen": "127.0.0.1",
                "listen_port": de_port,
                "users": [{"name": "de", "uuid": de_uuid}],
                "transport": {"type": "ws", "path": de_path},
            },
            {
                "type": "vless",
                "tag": "vless-tw",
                "listen": "127.0.0.1",
                "listen_port": tw_port,
                "users": [{"name": "tw", "uuid": tw_uuid}],
                "transport": {"type": "ws", "path": tw_path},
            },
        ],
        "endpoints": [
            {
                # Outer: Route64 Frankfurt. Carries the inner WG handshake
                # and traffic; allowed ::/0 because the inner endpoint is
                # an IPv6 address reached through this tunnel.
                "type": "wireguard",
                "tag": "wg-route64",
                "mtu": outer_mtu,
                "address": check_addresses(
                    "WG_OUTER_ADDRESS", req("WG_OUTER_ADDRESS")
                ),
                "private_key": check_wg_key(
                    "WG_OUTER_PRIVATE_KEY", req("WG_OUTER_PRIVATE_KEY")
                ),
                "peers": [
                    wg_peer(
                        "WG_OUTER_PEER_PUBLIC_KEY",
                        "WG_OUTER_PEER_PRESHARED_KEY",
                        outer_host,
                        req_port("WG_OUTER_ENDPOINT_PORT"),
                        ["::/0"],
                        keepalive,
                    )
                ],
            },
            {
                # Inner: GetIP Taipei, pure IPv6 tunnel address. Handshake
                # transport detour is env-selected (see above).
                "type": "wireguard",
                "tag": "wg-getip",
                "mtu": inner_mtu,
                "address": check_addresses(
                    "WG_INNER_ADDRESS", req("WG_INNER_ADDRESS"), require_v6=True
                ),
                "private_key": check_wg_key(
                    "WG_INNER_PRIVATE_KEY", req("WG_INNER_PRIVATE_KEY")
                ),
                # "direct" means: no detour key at all (dial from the
                # container egress). Any other value names the outbound /
                # endpoint the handshake UDP is detoured through.
                **({} if inner_detour == "direct" else {"detour": inner_detour}),
                # Resolve the inner endpoint hostname via the direct DoH
                # (IPv4 transport). Never via dns-tw: that would be a
                # chicken-and-egg loop through this tunnel.
                "domain_resolver": {
                    "server": "dns-direct",
                    "strategy": inner_resolver_strategy,
                },
                "peers": [
                    wg_peer(
                        "WG_INNER_PEER_PUBLIC_KEY",
                        "WG_INNER_PEER_PRESHARED_KEY",
                        inner_host,
                        req_port("WG_INNER_ENDPOINT_PORT"),
                        ["::/0"],
                        keepalive,
                    )
                ],
            },
        ],
        "outbounds": [
            {
                "type": "direct",
                "tag": "direct",
                "domain_resolver": {
                    "server": "dns-direct",
                    "strategy": "ipv4_only",
                },
            }
        ],
        "route": {
            "rules": [
                {"action": "sniff"},
                # Client DNS queries sent through either node are answered
                # by the dns.rules above (per-inbound server).
                {"protocol": "dns", "action": "hijack-dns"},
                # Germany node: everything direct, unchanged.
                {"inbound": ["vless-de"], "action": "route", "outbound": "direct"},
                # Taiwan node, domain destinations: resolve first via
                # Taiwan DoH preferring AAAA, so the ip_cidr rules below
                # can split. This works even when the client sends domains
                # (Clash domain mode) and never did its own DNS.
                # NOTE: ip_version rules do NOT match after a resolve
                # action (live-verified 2026-12-16: resolved AAAA fell
                # through to final=direct); ip_cidr matches the resolved
                # address.
                {
                    "inbound": ["vless-tw"],
                    "action": "resolve",
                    "server": "dns-tw",
                    "strategy": "prefer_ipv6",
                },
                # Taiwan node: IPv6 -> inner tunnel, IPv4 -> direct.
                # v4-only targets therefore egress from Germany instead of
                # blackholing into a v6-only tunnel.
                {
                    "inbound": ["vless-tw"],
                    "ip_cidr": ["::/0"],
                    "action": "route",
                    "outbound": "wg-getip",
                },
                {
                    "inbound": ["vless-tw"],
                    "ip_cidr": ["0.0.0.0/0"],
                    "action": "route",
                    "outbound": "direct",
                },
            ],
            "final": "direct",
            "auto_detect_interface": True,
            "default_domain_resolver": {
                "server": "dns-direct",
                "strategy": "prefer_ipv4",
            },
        },
    }
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        default=os.environ.get("CONFIG_PATH", "/tmp/sing-box-config.json"),
        help="where to write config.json (default: $CONFIG_PATH or /tmp/sing-box-config.json)",
    )
    args = parser.parse_args()
    config = build_config()
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(config, f, indent=2)
        f.write("\n")
    os.chmod(args.output, 0o600)
    print(f"gen_config: wrote {args.output}")


if __name__ == "__main__":
    main()
