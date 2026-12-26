#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
binary="$PWD/.venv/bin/taberna"
[[ -x "$binary" ]] || { echo 'Run uv sync --locked first.' >&2; exit 1; }
case "$binary" in
  *'%'* | *'"'* | *'$'* | *$'\\'* | *$'\n'*) exit 2 ;;
esac
cat <<EOF
[Unit]
Description=Taberna local OLX monitor
After=network-online.target

[Service]
Type=simple
ExecStart="$binary" worker
Restart=on-failure
RestartSec=60
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=%h/.local/share/taberna

[Install]
WantedBy=default.target
EOF
