#!/usr/bin/env bash
# End-to-end smoke test: two entry nodes, one relay, real frp, TCP and UDP,
# plus the nftables gate through a network namespace.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
export PYTHONPATH="$ROOT"
FRP_VERSION="${FRP_VERSION:-0.72.0}"
WORK=$(mktemp -d)
PIDS=()

cleanup() {
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
  nft delete table inet twinbridge >/dev/null 2>&1 || true
  ip netns del tbcli >/dev/null 2>&1 || true
  ip link del tb-veth >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

log() { printf '== %s\n' "$*"; }
fail() {
  printf 'SMOKE FAILED: %s\n' "$*" >&2
  for file in "$WORK"/*.out "$WORK"/*.setup "$WORK"/*.log; do
    if [ -f "$file" ]; then
      printf -- '--- %s\n' "$file"
      tail -n 30 "$file"
    fi
  done
  exit 1
}

case "$(uname -s)-$(uname -m)" in
  Linux-x86_64 | Linux-amd64) frp_arch=amd64 ;;
  Linux-aarch64 | Linux-arm64) frp_arch=arm64 ;;
  *)
    log "This smoke test needs Linux on amd64 or arm64."
    exit 1
    ;;
esac

mkdir -p "$WORK/bin" "$WORK/e1" "$WORK/e2" "$WORK/r"

log "download frp $FRP_VERSION ($frp_arch)"
curl -fsSL --retry 3 -o "$WORK/frp.tgz" \
  "https://github.com/fatedier/frp/releases/download/v${FRP_VERSION}/frp_${FRP_VERSION}_linux_${frp_arch}.tar.gz"
tar -xzf "$WORK/frp.tgz" -C "$WORK"
cp "$WORK/frp_${FRP_VERSION}_linux_${frp_arch}/frps" "$WORK/frp_${FRP_VERSION}_linux_${frp_arch}/frpc" "$WORK/bin/"
export TB_OPT="$WORK"

cat >"$WORK/panel.py" <<'PY'
import http.server
import socketserver
import sys


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"TWINBRIDGE-OK"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


with Server(("127.0.0.1", int(sys.argv[1])), Handler) as httpd:
    httpd.serve_forever()
PY

cat >"$WORK/udpecho.py" <<'PY'
import socket
import sys

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind(("127.0.0.1", int(sys.argv[1])))
while True:
    data, addr = sock.recvfrom(65535)
    sock.sendto(b"UDP:" + data, addr)
PY

log "start the panel services"
python3 "$WORK/panel.py" 18080 &
PIDS+=("$!")
python3 "$WORK/udpecho.py" 18081 &
PIDS+=("$!")
sleep 1

log "configure entry node 1"
TB_ETC="$WORK/e1" TB_STATE="$WORK/e1/state" TB_LOG="$WORK/e1/log" TB_RUN="$WORK/e1/run" \
  TB_OPT="$WORK" python3 -m tb setup \
  --role entry --node-id 1 --ports 18080,18081 --tunnel-port 17100 \
  --bind-addr 0.0.0.0 --advertise 127.0.0.2 --peer 127.0.0.3 --split 60 \
  --no-service >"$WORK/e1.setup" 2>&1 || {
  cat "$WORK/e1.setup"
  fail "entry node 1 setup"
}

log "configure entry node 2"
TB_ETC="$WORK/e2" TB_STATE="$WORK/e2/state" TB_LOG="$WORK/e2/log" TB_RUN="$WORK/e2/run" \
  TB_OPT="$WORK" python3 -m tb setup \
  --role entry --node-id 2 --ports 18080,18081 --tunnel-port 17101 \
  --bind-addr 0.0.0.0 --advertise 127.0.0.3 --peer 127.0.0.2 --split 40 \
  --api-port 17502 --health-port 17099 \
  --no-service >"$WORK/e2.setup" 2>&1 || {
  cat "$WORK/e2.setup"
  fail "entry node 2 setup"
}

J1=$(TB_ETC="$WORK/e1" python3 -m tb join-string)
J2=$(TB_ETC="$WORK/e2" python3 -m tb join-string)
[ -n "$J1" ] || fail "empty join string for node 1"
[ -n "$J2" ] || fail "empty join string for node 2"

log "configure the relay with both join strings"
TB_ETC="$WORK/r" TB_STATE="$WORK/r/state" TB_LOG="$WORK/r/log" TB_RUN="$WORK/r/run" \
  TB_OPT="$WORK" python3 -m tb setup --role relay --node1 "$J1" --node2 "$J2" --no-service \
  >"$WORK/r.setup" 2>&1 || {
  cat "$WORK/r.setup"
  fail "relay setup"
}

grep -q "name = \"tb-18080-tcp-n1\"" "$WORK/r/frpc-n1.toml" || fail "node 1 proxy config"
grep -q "remotePort = 20000" "$WORK/r/frpc-n1.toml" || fail "node 1 remote port"
grep -q "remotePort = 21003" "$WORK/r/frpc-n2.toml" || fail "node 2 remote port"
grep -q 'serverAddr = "127.0.0.3"' "$WORK/r/frpc-n2.toml" || fail "node 2 address"

log "check the node address family selection"
TB_ETC="$WORK/r" TB_OPT="$WORK" python3 -m tb node-family 1 4 >/dev/null
TB_ETC="$WORK/r" TB_OPT="$WORK" python3 -m tb nodes | grep -q "node 1" || fail "node list"

log "render and validate the nftables gate"
TB_ETC="$WORK/e1" TB_OPT="$WORK" python3 -m tb render gate >"$WORK/gate.nft"
grep -q "numgen random mod 100 < 60" "$WORK/gate.nft" || fail "weighted split rule"
grep -q "dnat ip to 127.0.0.3:21000" "$WORK/gate.nft" || fail "peer target rule"
grep -q "dnat ip to .*:20000" "$WORK/gate.nft" || fail "own target rule"
grep -q "meta mark 0x5442" "$WORK/gate.nft" || fail "own path mark rules"
grep -q "tcp option maxseg size set" "$WORK/gate.nft" || fail "mss clamp rule"
grep -q "ip daddr != 127.0.0.0/8 tcp dport 20000-21999 drop" "$WORK/gate.nft" || fail "input guard"

if command -v nft >/dev/null 2>&1 && [ "$(id -u)" -eq 0 ]; then
  modprobe nf_conntrack >/dev/null 2>&1 || true
  modprobe nf_nat >/dev/null 2>&1 || true
  nft add table inet twinbridge >/dev/null 2>&1 || true
  if nft -c -f "$WORK/gate.nft" >"$WORK/nft.out" 2>&1; then
    log "nft ruleset check ok"
  else
    cat "$WORK/nft.out"
    if grep -q "syntax error" "$WORK/nft.out"; then
      fail "nft ruleset syntax"
    fi
    log "nft syntax ok; this kernel refused some expressions"
  fi
  nft delete table inet twinbridge >/dev/null 2>&1 || true
fi

log "start frps on both entry nodes"
"$WORK/bin/frps" -c "$WORK/e1/frps.toml" >"$WORK/e1.out" 2>&1 &
PIDS+=("$!")
"$WORK/bin/frps" -c "$WORK/e2/frps.toml" >"$WORK/e2.out" 2>&1 &
PIDS+=("$!")
sleep 1

log "start both relay clients"
"$WORK/bin/frpc" -c "$WORK/r/frpc-n1.toml" >"$WORK/n1.out" 2>&1 &
N1=$!
PIDS+=("$N1")
"$WORK/bin/frpc" -c "$WORK/r/frpc-n2.toml" >"$WORK/n2.out" 2>&1 &
PIDS+=("$!")

wait_port() {
  python3 - "$1" "$2" "$3" <<'PY'
import socket
import sys
import time

host, port, tries = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
for _ in range(tries):
    try:
        socket.create_connection((host, port), timeout=1).close()
        sys.exit(0)
    except OSError:
        time.sleep(0.5)
sys.exit(1)
PY
}

wait_http() {
  python3 - "$1" "$2" <<'PY'
import sys
import time
import urllib.request

url, tries = sys.argv[1], int(sys.argv[2])
for _ in range(tries):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            if response.read().decode() == "TWINBRIDGE-OK":
                sys.exit(0)
    except OSError:
        pass
    time.sleep(0.5)
sys.exit(1)
PY
}

log "wait for the tunnels"
wait_port 127.0.0.2 20000 40 || {
  cat "$WORK/e1.out" "$WORK/n1.out"
  fail "node 1 tcp tunnel did not come up"
}
wait_port 127.0.0.3 21000 40 || {
  cat "$WORK/e2.out" "$WORK/n2.out"
  fail "node 2 tcp tunnel did not come up"
}

log "check TCP through entry node 1"
wait_http "http://127.0.0.2:20000/" 20 || fail "TCP through node 1"
log "check TCP through entry node 2"
wait_http "http://127.0.0.3:21000/" 20 || fail "TCP through node 2"

check_udp() {
  python3 - "$1" "$2" <<'PY'
import socket
import sys

host, port = sys.argv[1], int(sys.argv[2])
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.settimeout(2)
for _attempt in range(10):
    sock.sendto(b"ping", (host, port))
    try:
        data, _addr = sock.recvfrom(2048)
    except socket.timeout:
        continue
    if data != b"UDP:ping":
        raise SystemExit("bad udp payload: %r" % data)
    sys.exit(0)
sys.exit(1)
PY
}

log "check UDP through entry node 1"
check_udp 127.0.0.2 20003 || fail "UDP through node 1"

log "check UDP through entry node 2"
check_udp 127.0.0.3 21003 || fail "UDP through node 2"

# ---------------------------------------------------------------- gate test
log "test the traffic gate in a network namespace"
apply_gate() {
  TB_ETC="$WORK/e1" TB_OPT="$WORK" python3 - <<'PY'
import sys

from tb import config, gate

cfg = config.load()
own = {}
for slot in config.slots(cfg["ports"]):
    own[(slot["public"], slot["proto"])] = {"up": True, "index": slot["index"]}
has_peer = bool((cfg.get("peer") or {}).get("addr"))
peer = dict(own) if has_peer else {}
stability = gate.Stability(1, 1)
decisions = gate.decide(cfg, own, peer, stability)
ok, message = gate.apply(cfg, decisions)
print("gate apply:", ok, message)
sys.exit(0 if ok else 1)
PY
}

public_http() {
  python3 - "$1" "$2" <<'PY'
import sys
import time
import urllib.request

url, tries = sys.argv[1], int(sys.argv[2])
for _ in range(tries):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            if response.read().decode() == "TWINBRIDGE-OK":
                sys.exit(0)
    except OSError:
        pass
    time.sleep(0.5)
sys.exit(1)
PY
}

if command -v nft >/dev/null 2>&1 && [ "$(id -u)" -eq 0 ] && command -v ip >/dev/null 2>&1; then
  ip netns del tbcli >/dev/null 2>&1 || true
  ip link del tb-veth >/dev/null 2>&1 || true
  if ip netns add tbcli 2>/dev/null &&
    ip link add tb-veth type veth peer name tb-peer 2>/dev/null &&
    ip link set tb-peer netns tbcli &&
    ip addr add 10.99.0.1/24 dev tb-veth &&
    ip link set tb-veth up &&
    ip netns exec tbcli ip addr add 10.99.0.2/24 dev tb-peer &&
    ip netns exec tbcli ip link set tb-peer up &&
    ip netns exec tbcli ip link set lo up; then
    sysctl -q -w net.ipv4.conf.all.route_localnet=1
    sysctl -q -w net.ipv4.conf.tb-veth.route_localnet=1 || true
    sleep 1
    if ip netns exec tbcli ping -c 1 -W 2 10.99.0.1 >/dev/null 2>&1; then
      # Own path only.
      python3 - "$WORK/e1/config.json" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path) as handle:
    data = json.load(handle)
data["peer"] = {"addr": "", "addr4": "", "addr6": "", "port": 7100}
data["split"]["self_percent"] = 100
with open(path, "w") as handle:
    json.dump(data, handle)
PY
      apply_gate || fail "own-only gate apply"
      ip netns exec tbcli python3 -c "
import urllib.request
print(urllib.request.urlopen('http://10.99.0.1:18080/', timeout=5).read())
" >"$WORK/gate-own.out" 2>&1 || {
        cat "$WORK/gate-own.out"
        fail "traffic through the gate on the own path"
      }
      grep -q "TWINBRIDGE-OK" "$WORK/gate-own.out" || fail "own path response"

      # Peer path only.
      python3 - "$WORK/e1/config.json" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path) as handle:
    data = json.load(handle)
data["peer"] = {"addr": "127.0.0.3", "addr4": "127.0.0.3", "addr6": "", "port": 17101}
data["split"]["self_percent"] = 0
with open(path, "w") as handle:
    json.dump(data, handle)
PY
      apply_gate || fail "peer-only gate apply"
      ip netns exec tbcli python3 -c "
import urllib.request
print(urllib.request.urlopen('http://10.99.0.1:18080/', timeout=5).read())
" >"$WORK/gate-peer.out" 2>&1 || {
        cat "$WORK/gate-peer.out"
        fail "traffic through the gate on the peer path"
      }
      grep -q "TWINBRIDGE-OK" "$WORK/gate-peer.out" || fail "peer path response"
      log "gate passed traffic on the own path and on the peer path"
    else
      log "netns link check failed, gate test skipped"
    fi
  else
    log "netns setup not allowed here, gate test skipped"
  fi
  nft delete table inet twinbridge >/dev/null 2>&1 || true
else
  log "nft or ip is not available, gate test skipped"
fi

log "stop the node 1 client and confirm its path closes"
kill "$N1" 2>/dev/null || true
if wait_port 127.0.0.2 20000 24; then
  fail "node 1 path stayed open after its client stopped"
fi
wait_http "http://127.0.0.3:21000/" 20 || fail "node 2 stopped working"

log "smoke test passed"
