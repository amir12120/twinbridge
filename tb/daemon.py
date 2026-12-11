"""Supervisor: runs the frp processes, the failover gate and hourly tuning."""

from __future__ import annotations

import signal
import subprocess
import sys
import time

from tb import config as config_mod
from tb import gate, health, render, tlsgen, tune, util


class Child:
    def __init__(self, name, cmd, log_path):
        self.name = name
        self.cmd = cmd
        self.log_path = log_path
        self.proc = None
        self.handle = None
        self.next_start = 0.0
        self.started_at = 0.0

    def start(self):
        try:
            self.handle = open(self.log_path, "ab", buffering=0)
        except OSError:
            self.handle = None
        try:
            self.proc = subprocess.Popen(
                self.cmd,
                stdout=self.handle or subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            util.error("cannot start %s: %s" % (self.name, exc))
            self.proc = None
            return False
        self.started_at = time.time()
        util.log("%s started (pid %d)" % (self.name, self.proc.pid))
        return True

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if self.alive():
            try:
                self.proc.terminate()
                self.proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self.proc.kill()
                except OSError:
                    pass
        if self.handle:
            try:
                self.handle.close()
            except OSError:
                pass


def _supervise(children):
    now = time.time()
    for child in children:
        if child.alive():
            continue
        if now < child.next_start:
            continue
        if child.proc is not None:
            util.warn("%s exited with %s, restarting" % (child.name, child.proc.returncode))
        child.next_start = now + 3
        child.start()


def _install_signals(children):
    def handler(signum, frame):  # noqa: ARG001
        util.log("signal %s received, stopping" % signum)
        for child in children:
            child.stop()
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, handler)
        except (OSError, ValueError):
            pass


def entry(cfg):
    util.ensure_dirs()
    util.set_log_file(util.LOGS / "daemon.log")
    try:
        tlsgen.ensure()
    except RuntimeError as exc:
        util.error(str(exc))
    paths = render.write_entry(cfg)
    frps = Child("frps", [util.frp_bin("frps"), "-c", str(paths[0])], str(util.LOGS / "frps-console.log"))
    children = [frps]
    _install_signals(children)
    util.log(
        "entry node %d ready: tunnel %s/%d, ports %s, split %d%%"
        % (
            int(cfg["node_id"]),
            cfg.get("protocol"),
            int(cfg["tunnel_port"]),
            config_mod.format_ports(cfg.get("ports", [])),
            config_mod.split_percent(cfg),
        )
    )
    frps.start()
    health.start(cfg)

    failover = cfg.get("failover", {}) or {}
    interval = max(1, int(failover.get("interval", 3)))
    stability = gate.Stability(
        failover.get("max_failures", 3), failover.get("recover_successes", 2)
    )
    last_rules = ""
    next_check = 0.0
    next_tune = 0.0
    tuning = cfg.get("tuning", {}) or {}

    while True:
        _supervise(children)
        now = time.time()
        if now >= next_check:
            next_check = now + interval
            api_ok, own = gate.own_snapshot(cfg)
            peer_ok, peer = gate.peer_snapshot(cfg)
            if api_ok or peer_ok:
                decisions = gate.decide(cfg, own, peer, stability)
                addrs = gate.local_addrs()
                size = gate.local_mss()
                text = gate.ruleset(
                    cfg, decisions, own_addrs=addrs, mss_value=size
                )
                if text != last_rules:
                    ok, message = gate.apply(
                        cfg, decisions, own_addrs=addrs, mss_value=size
                    )
                    if ok:
                        last_rules = text
                        gate.flush_conntrack(cfg)
                        up = sum(1 for item in decisions.values() if item["own"] or item["peer"])
                        util.log("gate updated: %d/%d slots reachable" % (up, len(decisions)))
                    else:
                        util.error("gate update failed: %s" % message)
            else:
                util.warn("no health data yet, keeping the current gate")
        if tuning.get("enabled", True) and now >= next_tune:
            next_tune = now + max(5, int(tuning.get("interval_min", 60))) * 60
            report = tune.apply(cfg)
            util.log(
                "hourly tuning: %d keys, bbr=%s, cc=%s, pmtu=%s, mtu=%s, errors=%d"
                % (
                    len(report.get("sysctl") or []),
                    report.get("bbr"),
                    report.get("cc") or "-",
                    report.get("pmtu") or "-",
                    report.get("mtu") or "-",
                    len(report.get("errors") or []),
                )
            )
        time.sleep(1)


def relay(cfg):
    util.ensure_dirs()
    util.set_log_file(util.LOGS / "daemon.log")
    tuning = cfg.get("tuning", {}) or {}
    children = []
    nodes = cfg.get("nodes", [])
    if not nodes:
        util.warn("no entry nodes yet. Add one with: sudo amir join 'tb://...'")
    render.write_relay(cfg)
    for node in nodes:
        node_id = int(node["id"])
        path = util.ETC / ("frpc-n%d.toml" % node_id)
        children.append(
            Child(
                "frpc-n%d" % node_id,
                [util.frp_bin("frpc"), "-c", str(path)],
                str(util.LOGS / ("frpc-n%d-console.log" % node_id)),
            )
        )
    _install_signals(children)
    util.log(
        "relay ready: %d client(s), ports %s"
        % (len(children), config_mod.format_ports(cfg.get("ports", [])))
    )
    for child in children:
        child.start()
    next_tune = 0.0
    while True:
        _supervise(children)
        now = time.time()
        if tuning.get("enabled", True) and now >= next_tune:
            next_tune = now + max(5, int(tuning.get("interval_min", 60))) * 60
            report = tune.apply(cfg)
            util.log(
                "hourly tuning: %d keys, bbr=%s, cc=%s, pmtu=%s, errors=%d"
                % (
                    len(report.get("sysctl") or []),
                    report.get("bbr"),
                    report.get("cc") or "-",
                    report.get("pmtu") or "-",
                    len(report.get("errors") or []),
                )
            )
        time.sleep(1)


def run():
    cfg = config_mod.load()
    if not cfg.get("role"):
        util.die("TwinBridge is not configured yet. Run: sudo amir setup")
    problems = config_mod.validate(cfg)
    if problems:
        util.die("configuration problem: %s" % "; ".join(problems))
    if cfg["role"] == "entry":
        entry(cfg)
    else:
        relay(cfg)
