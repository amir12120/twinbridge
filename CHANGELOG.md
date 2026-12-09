# Changelog

## 1.0.0 - 2026-12-09

First release.

* Reverse frp tunnel: frps on the Iran entry nodes, one frpc per node on the foreign server.
* Two-node weighted split in the kernel with nftables (`amir split 60`).
* Automatic failover between the own tunnel and the peer tunnel; default worst case 9 seconds.
* TCP and UDP for every public port.
* Port list with `PUB` and `PUB:LOCAL` mapping.
* Selectable tunnel port and transport protocol (tcp, kcp, quic, websocket, wss).
* Per-node IPv4 or IPv6 tunnel family (`amir node-family 2 6`); node 1 defaults to IPv4, node 2 to IPv6.
* Public entry on IPv4 and IPv6 at the same time.
* Hourly network and MTU tuning with BBR, PMTU probe and MSS clamp.
* Full CLI menu, non-interactive commands, join strings, backup, restore, update and full removal.
* English installer, English install steps, English and Persian documentation.
* `Deploy Smoke Tests` and `Cleanup caches` GitHub workflows.
