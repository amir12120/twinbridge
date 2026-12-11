"""Automatic network, congestion control and MTU tuning."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from tb import config as config_mod
from tb import render, util

SYSCTL_FILE = Path("/etc/sysctl.d/99-twinbridge.conf")
MODULES_FILE = Path("/etc/modules-load.d/twinbridge-bbr.conf")
STATE_FILE_NAME = "tune.json"


def _profile_items(text):
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        items.append((key.strip(), value.strip()))
    return items


def _bbr_available():
    result = util.run(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"], timeout=5)
    if result.returncode != 0:
        return False
    return "bbr" in (result.stdout or "")


def _load_bbr():
    """Load tcp_bbr. The service sandbox may hide the module tools."""
    for tool in ("modprobe", "/sbin/modprobe", "/usr/sbin/modprobe"):
        result = util.run([tool, "tcp_bbr"], timeout=10)
        if result.returncode == 0:
            return True
    return False


def _enable_bbr_module():
    """Load tcp_bbr, which many kernels ship as a module."""
    if _bbr_available():
        return True
    _load_bbr()
    return _bbr_available()


def _current_cc():
    result = util.run(["sysctl", "-n", "net.ipv4.tcp_congestion_control"], timeout=5)
    if result.returncode != 0:
        return ""
    return (result.stdout or "").strip()


def default_iface():
    result = util.run(["ip", "-4", "route", "show", "default"], timeout=5)
    match = re.search(r"dev (\S+)", result.stdout or "")
    return match.group(1) if match else ""


def iface_mtu(name):
    result = util.run(["ip", "link", "show", "dev", name], timeout=5)
    match = re.search(r"\bmtu (\d+)", result.stdout or "")
    return int(match.group(1)) if match else 0


def probe_pmtu(host, family="4", low=1280, high=1500, timeout=2):
    """Binary search the path MTU with a non-fragmentable ping."""
    ping = util.which("ping") or "/bin/ping"
    if not ping or not host:
        return 0
    family = str(family)
    head = 28 if family == "4" else 48
    flag = "-4" if family == "4" else "-6"

    def works(mtu):
        payload = int(mtu) - head
        if payload < 1:
            return False
        result = util.run(
            [ping, flag, "-c", "1", "-W", str(timeout), "-M", "do", "-s", str(payload), host],
            timeout=int(timeout) + 3,
        )
        return result.returncode == 0

    if not works(low):
        return 0
    if works(high):
        return high
    best = low
    lo, hi = low, high
    while lo <= hi:
        mid = (lo + hi) // 2
        if works(mid):
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _save(report):
    util.write_json(util.STATE / STATE_FILE_NAME, report, 0o600)


def last_report():
    return util.read_json(util.STATE / STATE_FILE_NAME, {})


def apply(cfg, dry_run=False):
    """Apply the sysctl profile, BBR, PMTU and interface MTU. Returns a report."""
    report = {
        "ts": util.now(),
        "role": cfg.get("role"),
        "sysctl": [],
        "skipped": [],
        "errors": [],
        "pmtu": 0,
        "iface": "",
        "mtu": 0,
        "bbr": False,
        "cc": "",
    }
    if sys.platform != "linux":
        report["errors"].append("tuning is only available on Linux")
        return report

    text = render.sysctl_profile(cfg)
    items = _profile_items(text)
    bbr = _enable_bbr_module() if not dry_run else _bbr_available()
    report["bbr"] = bbr
    if not bbr:
        items = [item for item in items if "congestion_control" not in item[0]]
        report["skipped"].append("tcp_congestion_control=bbr (not available in this kernel)")
    if not dry_run:
        try:
            util.write_text(SYSCTL_FILE, "\n".join("%s = %s" % item for item in items) + "\n", 0o644)
        except OSError as exc:
            report["errors"].append("cannot write %s: %s" % (SYSCTL_FILE, exc))
        if bbr:
            try:
                util.write_text(MODULES_FILE, "tcp_bbr\n", 0o644)
            except OSError as exc:
                report["errors"].append("cannot write %s: %s" % (MODULES_FILE, exc))

    for key, value in items:
        if dry_run:
            report["sysctl"].append(key)
            continue
        result = util.run(["sysctl", "-q", "-w", "%s=%s" % (key, value)], timeout=10)
        if result.returncode == 0:
            report["sysctl"].append(key)
        else:
            report["skipped"].append("%s=%s" % (key, value))

    tuning = cfg.get("tuning", {}) or {}
    if not dry_run and bbr:
        # Verify the live setting.  A sandboxed service cannot always load
        # the module on the first try, and then BBR stays off for good.
        report["cc"] = _current_cc()
        if report["cc"] != "bbr":
            _load_bbr()
            util.run(["sysctl", "-q", "-w", "net.core.default_qdisc=fq"], timeout=10)
            util.run(["sysctl", "-q", "-w", "net.ipv4.tcp_congestion_control=bbr"], timeout=10)
            report["cc"] = _current_cc()
        if report["cc"] != "bbr":
            report["errors"].append(
                "tcp_congestion_control is %s, not bbr" % (report["cc"] or "unknown")
            )
    target = tuning.get("probe_target") or (cfg.get("peer") or {}).get("addr", "")
    if target and tuning.get("mtu_auto", True):
        version = util.ip_version(target)
        family = "6" if version == 6 else "4"
        pmtu = probe_pmtu(
            target,
            family,
            int(tuning.get("mtu_min", 1280)),
            int(tuning.get("mtu_max", 1500)),
        )
        report["pmtu"] = pmtu
        if pmtu:
            iface = default_iface()
            report["iface"] = iface
            if iface:
                current = iface_mtu(iface)
                wanted = max(int(tuning.get("mtu_min", 1280)), min(pmtu, int(tuning.get("mtu_max", 1500))))
                if current == wanted:
                    report["mtu"] = current
                elif dry_run:
                    report["mtu"] = wanted
                else:
                    result = util.run(["ip", "link", "set", "dev", iface, "mtu", str(wanted)], timeout=10)
                    if result.returncode == 0:
                        report["mtu"] = wanted
                        util.log("interface %s MTU set to %d" % (iface, wanted))
                    else:
                        report["errors"].append("cannot set MTU on %s: %s" % (iface, result.stderr.strip()))
        else:
            report["errors"].append("path MTU probe to %s failed" % target)
    else:
        report["skipped"].append("MTU auto tuning (no probe target or disabled)")

    if not dry_run:
        _save(report)
    return report


def summary(report):
    lines = []
    lines.append("tuning run at %s" % (report.get("ts") or "-"))
    lines.append("  applied sysctl keys: %d" % len(report.get("sysctl") or []))
    if report.get("skipped"):
        lines.append("  skipped: %s" % ", ".join(report["skipped"]))
    if report.get("cc"):
        lines.append("  congestion control: %s" % report["cc"])
    if report.get("pmtu"):
        lines.append("  path MTU: %s" % report["pmtu"])
    if report.get("iface"):
        lines.append("  interface: %s (MTU %s)" % (report["iface"], report.get("mtu") or "-"))
    if report.get("errors"):
        lines.append("  errors: %s" % " | ".join(report["errors"]))
    return "\n".join(lines)
