# Changelog

## 1.0.6 - 2026-12-11

BBR now really turns on, and the tunnel is fast. On a test pair the same
port carried 3.2 Mbit/s with cubic and 208-473 Mbit/s with BBR.

* The service sandbox blocked `modprobe`, so `tcp_bbr` never loaded and the tunnel kept cubic. The unit now keeps `CAP_SYS_MODULE`.
* The hourly tuning reads the live congestion control back, loads the module with an absolute `modprobe` path and applies BBR again. A failed run is now logged with the live value instead of a quiet `bbr=False`.
* `amir tune` prints the live congestion control.
* `amir update` rewrites the systemd unit, so updates get the new sandbox settings too.

## 1.0.5 - 2026-12-11

* `amir update` now accepts the release bundle. The bundle has a `twinbridge-<version>` folder at the top, so the update stopped with "The release bundle is not valid".

## 1.0.4 - 2026-12-11

* The interactive menu now lists its options. It only printed `0) Exit` since 1.0.0, so the tunnel, the ports and the other settings could not be reached from `amir` without arguments.

## 1.0.3 - 2026-12-10

* New `amir start` and `amir stop` commands start and stop the tunnel service.
* New `amir enable` and `amir disable` commands choose whether the service starts at boot.
* The menu now has one entry for start, stop, restart, boot on and boot off.

## 1.0.2 - 2026-12-10

Fixes from a live test on two real servers with TCP and UDP traffic.

* UDP replies now leave from the public port. The gate used to DNAT to 127.0.0.1; frps answers UDP from a socket bound to 0.0.0.0, so the reply source was the tunnel port and strict UDP clients such as WireGuard dropped it. The own path now DNATs to the local outbound address of the entry node and marks the packet in a chain that runs for every packet, so the kernel matches the reply. The internal ports stay closed to direct access.
* The MSS clamp now uses the interface MTU minus the IP header. `rt mtu` is not supported on every kernel and points at the loopback MTU for the local DNAT target, so the clamp rule was dropped and large TCP transfers could stall.
* The tunnel no longer reconnects every 20 seconds. The relay client had heartbeats disabled while frps closed the control connection after 20 seconds. The client now sends a heartbeat every 10 seconds and frps waits 60 seconds.
* Automatic tuning loads `tcp_bbr` when the kernel ships it as a module, and keeps it loaded at boot through `/etc/modules-load.d/twinbridge-bbr.conf`. Before this fix BBR stayed off on such kernels and only cubic was used.
* `amir status --json` on the relay now lists the tunneled ports.

## 1.0.1 - 2026-12-09

Fixes from a full review of the first release.

* The traffic gate now accepts DNATed traffic with a loopback destination address rule instead of a conntrack rule, which some kernels reject.
* The gate keeps working when the kernel does not support the MSS clamp chain: the ruleset is applied again without it.
* The one-line installer gives the setup questions the terminal, so `curl | sudo bash` can be answered.
* A new `TB_PACKAGE_URL` variable lets you install a package from any URL (used by the install test).
* Ports inside the internal tunnel range 20000-21999 are rejected with a clear message.
* A loop or a duplicate in the port list is reported instead of a traceback.
* A backup file that is not a TwinBridge archive is reported instead of a traceback.
* Removing a node also removes its relay client configuration.
* `amir join` reports the node it added, not the last node in the list.
* The tunnel certificate is only replaced when it has less than 7 days left, so existing join strings keep working.
* Clear messages for a missing terminal and for a closed input stream.
* New command line tests (29) and an install flow test in CI.
* The smoke test now loads the gate in a network namespace and sends real traffic through the own path and the peer path.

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
