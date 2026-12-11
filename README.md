# TwinBridge

**Dual-path reverse tunnel for frp.** Two Iran entry servers, one foreign server that runs your VPN panel. Weighted traffic split, automatic failover, TCP and UDP, IPv4 or IPv6 per node.

[فارسی](README.fa.md)

TwinBridge is a small Python tool plus a systemd service. It generates the frp server and client files, keeps the tunnel up, splits traffic by a percentage and moves traffic to the other Iran server when a path fails.

```
                users
          ┌────────┴────────┐
          │                 │
     ┌────▼────┐       ┌────▼────┐
     │ Iran 1  │◄─────►│ Iran 2  │     entry nodes: frps + nft gate
     └────┬────┘ peer  └────┬────┘
          │                 │          reverse tunnel from the foreign server
          └────────┬────────┘
              ┌────▼─────┐
              │ Foreign  │              relay: two frpc clients + VPN panel
              └──────────┘
```

* **Entry node (Iran):** frps listens for the tunnel, and an nftables gate sends each public port to this node's tunnel port or to the peer node's tunnel port.
* **Relay (foreign):** two frpc clients dial out to the two Iran nodes and publish the panel ports. The panel can listen on `127.0.0.1` only.
* The tunnel is a normal outbound TCP/TLS connection from the foreign server. No inbound port is needed on the foreign server.

## Requirements

* Linux with systemd (Ubuntu, Debian, Alma, Rocky, Alpine), root access.
* Python 3.8 or newer on both sides.
* `nftables` on the Iran entry nodes (the installer adds it).
* One foreign server with the panel, and one or two Iran servers.
* The panel must listen on the same port numbers you tunnel, on `127.0.0.1` or `0.0.0.0`.
* For the two-node split, the Iran servers must reach each other on TCP 7099 and TCP 20000-21999.

## Install

Run this on each server. The installer is in English.

```bash
curl -fsSL https://raw.githubusercontent.com/amir12120/twinbridge/v1.0.5/install.sh | sudo bash
```

The wizard asks for the role and the settings. Then the service starts and is enabled at boot. After that, `sudo amir` opens the menu again.

Order for a two-node setup:

1. **Iran 1:** choose `Entry node`, node id `1`, tunnel port, ports, then the IPv4 and IPv6 address of this server. Copy the join string.
2. **Foreign:** choose `Relay`, paste the join string of node 1.
3. **Iran 2:** choose `Entry node`, node id `2`, the same ports, then its addresses. Copy the join string.
4. **Foreign:** `sudo amir join '<string of node 2>'`.

Non-interactive install:

```bash
# Iran entry node
curl -fsSL https://raw.githubusercontent.com/amir12120/twinbridge/v1.0.5/install.sh | sudo bash -s -- \
  --role entry --node-id 1 --ports 443,8443 --tunnel-port 7100 \
  --peer 5.6.7.8 --split 60 --advertise 5.6.7.8 --advertise6 2001:db8::5

# Foreign relay
curl -fsSL https://raw.githubusercontent.com/amir12120/twinbridge/v1.0.5/install.sh | sudo bash -s -- \
  --role relay --node1 'tb://...' --node2 'tb://...' --ports 443:443,8443:8443
```

## Traffic split

Each entry node has a share: `--split 60` means 60 % of user connections on that node leave through its own tunnel, and 40 % leave through the peer node's tunnel. The percentage is per node and can be any value from 0 to 100.

```bash
sudo amir split 60          # on Iran 1
sudo amir split 40          # on Iran 2 (optional)
```

The split is done in the kernel with nftables, so the speed is the speed of the network, not of a user-space proxy. TCP connections are picked per connection. UDP flows stay on one path (connection tracking) until the path closes.

## Failover

* Every 3 seconds each path is checked: the local frps API for the own path, an authenticated health request for the peer path.
* After 3 failed checks in a row (about 9 seconds) the path is marked down and the gate moves that port to the healthy path.
* Recovery needs 2 good checks. This stops flapping.
* The default worst case is 9 seconds. The stated limit is 30 seconds. Change it with:

```bash
sudo amir failover --interval 2 --max-failures 3     # 6 seconds
```

When a path fails, UDP flows on the old path are dropped from connection tracking, so clients reconnect at once.

## IPv4 and IPv6

Each entry node uses one address family for its tunnel to the foreign server:

```bash
sudo amir nodes                    # show node, address and tunnel family
sudo amir node-family 1 4          # node 1 over IPv4
sudo amir node-family 2 6          # node 2 over IPv6
```

* By default node 1 uses IPv4 and node 2 uses IPv6 when its join string has a public IPv6 address.
* The join string carries both addresses. Use `--advertise` for IPv4 and `--advertise6` for IPv6 on the entry node.
* `sudo amir join '<string>' --family 6` sets the family while adding a node.
* Users can connect to the entry nodes over IPv4 and IPv6 at the same time (`--family auto`, the default). An IPv6-only entry uses `--family 6`.

## Commands

| Command | What it does |
| --- | --- |
| `sudo amir` | open the full menu |
| `sudo amir status [--json]` | service state and path health per port |
| `sudo amir ports 443,8443,2053:12053` | set the tunneled ports (`PUB` or `PUB:LOCAL`) |
| `sudo amir split 60` | traffic share of this node |
| `sudo amir failover --interval 3 --max-failures 3` | failover timing |
| `sudo amir tunnel --port 7100 --protocol tcp --family auto` | tunnel port, protocol, address family |
| `sudo amir join-string` | print the join string (entry) |
| `sudo amir join '<tb://...>' [--ports 443:18443] [--family 6]` | add or update a node (relay) |
| `sudo amir nodes [--remove 2]` | list or remove nodes (relay) |
| `sudo amir node-family 2 6` | IPv4 or IPv6 for one node tunnel |
| `sudo amir tune --now` | run network and MTU tuning now |
| `sudo amir tune --show` | last tuning report |
| `sudo amir start` | start the tunnel service |
| `sudo amir stop` | stop the tunnel service |
| `sudo amir restart` | restart the service |
| `sudo amir enable` | start the service at boot |
| `sudo amir disable` | do not start the service at boot |
| `sudo amir logs -f` | follow the logs (`-n 200` for more lines) |
| `sudo amir backup /root/tb.tar.gz` | backup configuration and TLS |
| `sudo amir restore /root/tb.tar.gz` | restore a backup |
| `sudo amir update` | update from GitHub |
| `sudo amir uninstall` | remove everything |

## Ports, protocols and the tunnel

* One port list, comma separated: `443,8443,2053:12053`. `PUB:LOCAL` maps a public port to a different panel port.
* **Both TCP and UDP** are tunneled for every public port.
* The tunnel (control) port is selectable: `--tunnel-port 7100`.
* Transport protocol: `tcp` (default, with TLS), `kcp`, `quic`, `websocket`, `wss`.
* Each public port uses two internal tunnel ports per node: TCP `20000+2i`, UDP `20001+2i` for node 1, and `21000+` for node 2.

## MTU and network tuning

Every hour the service applies a network profile, and `sudo amir tune --now` runs it at once:

* socket buffers, `somaxconn`, `netdev_max_backlog`, `tcp_fastopen`, `tcp_mtu_probing`, `tcp_notsent_lowat`, `tcp_tw_reuse`, port range
* BBR congestion control with the `fq` queue discipline when the kernel supports it
* path MTU probe to the peer with a non-fragmentable ping, then the interface MTU is set to that value (clamped 1280-1500)
* `route_localnet` on entry nodes, because the gate sends traffic to loopback
* an MSS clamp for the tunneled TCP ports

Turn it off or change the interval:

```bash
sudo amir tune --disable
sudo amir tune --interval 30
```

## Security

* `auth.token` for every frp connection, a different token for each entry node.
* TLS on the tunnel with a private certificate, pinned by the join string (`transport.tls.force` on the server side).
* Proxy payload encryption (`useEncryption`) on every port.
* frps API and frpc admin API listen on `127.0.0.1` only.
* Internal tunnel ports 20000-21999 and the health port 7099 accept only the peer IP; everything else is dropped.
* The panel can stay on `127.0.0.1`; the frp clients connect to loopback.

## Logs and troubleshooting

```bash
sudo amir status
sudo amir logs -f
journalctl -u twinbridge -n 50
```

* `service: inactive` - start with `sudo systemctl start twinbridge`, then read `sudo amir logs`.
* A port shows `own down` - the frpc of that node on the foreign server cannot reach the panel port, or the tunnel is blocked. Check `sudo amir nodes` on the foreign server.
* A port shows `peer down` - the other Iran node is unreachable on 7099, or its own tunnel is down.
* No traffic at all - check that the gate is loaded: `sudo nft list table inet twinbridge`. Check that the panel listens on the tunneled ports.
* IPv6 problems - test the tunnel address: `ping -6 <node address>`, and check that the port is open in the provider firewall.

## Remove

```bash
sudo amir uninstall
```

This stops and disables the service, removes the systemd unit, the nftables table, the sysctl file, `/opt/twinbridge`, `/etc/twinbridge`, the logs and `/usr/local/bin/amir`.

## Tests

```bash
python3 -m unittest discover -s tests -v     # unit tests
bash tests/smoke.sh                          # two nodes, real frp, TCP and UDP
```

`tests/smoke.sh` runs two frps instances and two frpc clients on one Linux host and pushes real TCP and UDP traffic through both paths. GitHub Actions runs it on every push (`Deploy Smoke Tests`).

## License

MIT. See [LICENSE](LICENSE).
