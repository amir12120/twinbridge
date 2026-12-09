#!/usr/bin/env bash
# Local end-to-end check of the CLI without systemd.
set -euo pipefail

cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD"
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT

echo "== entry setup"
TB_ETC="$W/e1" TB_STATE="$W/e1s" TB_LOG="$W/e1l" TB_RUN="$W/e1r" \
  python -m tb setup --role entry --node-id 1 --ports 443,8443 --tunnel-port 7100 \
  --peer 203.0.113.5 --split 60 --advertise 203.0.113.9 --advertise6 2001:db8::9 \
  --no-service

J=$(TB_ETC="$W/e1" python -m tb join-string)
echo "== join string length: ${#J}"

echo "== relay setup"
TB_ETC="$W/r" TB_STATE="$W/rs" TB_LOG="$W/rl" TB_RUN="$W/rr" \
  python -m tb setup --role relay --node1 "$J" --no-service

echo "== nodes"
TB_ETC="$W/r" python -m tb nodes

echo "== frpc config"
TB_ETC="$W/r" python -m tb render frpc | head -12

echo "== switch node 1 to IPv6"
TB_ETC="$W/r" python -m tb node-family 1 6
TB_ETC="$W/r" python -m tb nodes

echo "== entry status"
TB_ETC="$W/e1" python -m tb status

echo "== relay status"
TB_ETC="$W/r" python -m tb status

echo "== gate rules"
TB_ETC="$W/e1" python -m tb render gate | head -14

echo "== local check passed"
