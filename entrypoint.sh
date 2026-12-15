#!/bin/sh
# Generate sing-box config from env, start the WS path router, then
# exec sing-box as PID 1 (so Hostly signals reach sing-box directly).
# DRY_RUN=1: generate + `sing-box check` only, start nothing.
set -eu

APP_DIR="$(dirname "$0")"
CONFIG_PATH="${CONFIG_PATH:-/tmp/sing-box-config.json}"
SING_BOX_BIN="${SING_BOX_BIN:-sing-box}"
export CONFIG_PATH

python3 "$APP_DIR/gen_config.py" --output "$CONFIG_PATH"

if [ "${DRY_RUN:-0}" = "1" ]; then
    "$SING_BOX_BIN" check -c "$CONFIG_PATH"
    echo "entrypoint: dry run ok (config generated and checked, nothing started)"
    exit 0
fi

"$SING_BOX_BIN" check -c "$CONFIG_PATH"

python3 "$APP_DIR/ws_router.py" &

exec "$SING_BOX_BIN" run -c "$CONFIG_PATH"
