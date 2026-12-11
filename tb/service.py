"""systemd integration, the `amir` wrapper and full removal."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from tb import util

UNIT_PATH = Path("/etc/systemd/system/twinbridge.service")
WRAPPER_PATH = Path("/usr/local/bin/amir")
SYSCTL_FILE = Path("/etc/sysctl.d/99-twinbridge.conf")

UNIT = """[Unit]
Description=TwinBridge dual-path reverse tunnel (frp)
Documentation=https://github.com/amir12120/twinbridge
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
Environment=PYTHONPATH={opt}
Environment=TB_ETC={etc}
Environment=TB_STATE={state}
Environment=TB_LOG={logs}
Environment=TB_RUN={run}
Environment=TB_OPT={opt}
WorkingDirectory={opt}
ExecStart={python} -m tb daemon
Restart=always
RestartSec=3
LimitNOFILE=1048576
# CAP_SYS_MODULE lets the hourly tuning load tcp_bbr, otherwise the
# sandbox refuses modprobe and BBR never turns on.
AmbientCapabilities=CAP_NET_ADMIN CAP_NET_RAW CAP_NET_BIND_SERVICE CAP_SYS_MODULE
CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW CAP_NET_BIND_SERVICE CAP_DAC_OVERRIDE CAP_SYS_MODULE
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
"""

WRAPPER = """#!/bin/sh
# TwinBridge command wrapper. Installed by install.sh.
export PYTHONPATH={opt}
export TB_ETC={etc}
export TB_STATE={state}
export TB_LOG={logs}
export TB_RUN={run}
export TB_OPT={opt}
exec {python} -m tb "$@"
"""


def available():
    return util.which("systemctl") is not None and Path("/run/systemd/system").is_dir()


def _python():
    for candidate in ("/usr/bin/python3", "/usr/local/bin/python3"):
        if Path(candidate).is_file():
            return candidate
    return util.python_bin()


def unit_text():
    return UNIT.format(
        opt=str(util.OPT),
        etc=str(util.ETC),
        state=str(util.STATE),
        logs=str(util.LOGS),
        run=str(util.RUN),
        python=_python(),
    )


def wrapper_text():
    return WRAPPER.format(
        opt=str(util.OPT),
        etc=str(util.ETC),
        state=str(util.STATE),
        logs=str(util.LOGS),
        run=str(util.RUN),
        python=_python(),
    )


def write_files():
    util.write_text(UNIT_PATH, unit_text(), 0o644)
    util.write_text(WRAPPER_PATH, wrapper_text(), 0o755)


def daemon_reload():
    util.run(["systemctl", "daemon-reload"], timeout=30)


def install():
    if not available():
        util.warn("systemd is not running. Service files were written but not started.")
        try:
            write_files()
        except OSError as exc:
            util.error("cannot write service files: %s" % exc)
        return False
    write_files()
    daemon_reload()
    util.run(["systemctl", "enable", "twinbridge"], timeout=60)
    util.run(["systemctl", "restart", "twinbridge"], timeout=90)
    return True


def restart():
    if not available():
        return False
    util.run(["systemctl", "restart", "twinbridge"], timeout=90)
    return True


def stop():
    if not available():
        return False
    util.run(["systemctl", "stop", "twinbridge"], timeout=60)
    return True


def start():
    if not available():
        return False
    util.run(["systemctl", "start", "twinbridge"], timeout=60)
    return True


def enable():
    if not available():
        return False
    util.run(["systemctl", "enable", "twinbridge"], timeout=60)
    return True


def disable():
    if not available():
        return False
    util.run(["systemctl", "disable", "twinbridge"], timeout=60)
    return True


def status():
    if not available():
        return {"available": False, "active": False, "enabled": False, "state": "unavailable"}
    active = (util.run(["systemctl", "is-active", "twinbridge"], timeout=10).stdout or "").strip()
    enabled = (util.run(["systemctl", "is-enabled", "twinbridge"], timeout=10).stdout or "").strip()
    return {
        "available": True,
        "active": active == "active",
        "enabled": enabled == "enabled",
        "state": active or "unknown",
    }


def uninstall(keep_code=False):
    removed = []
    if available():
        util.run(["systemctl", "disable", "--now", "twinbridge"], timeout=60)
    if UNIT_PATH.exists():
        UNIT_PATH.unlink()
        removed.append(str(UNIT_PATH))
        daemon_reload()
        util.run(["systemctl", "reset-failed", "twinbridge"], timeout=30)
    for path in (WRAPPER_PATH, SYSCTL_FILE):
        try:
            if path.exists():
                path.unlink()
                removed.append(str(path))
        except OSError:
            pass
    util.run(["sysctl", "--system"], timeout=30)
    if not keep_code:
        for folder in (util.OPT, util.ETC, util.STATE, util.LOGS):
            if folder.exists():
                shutil.rmtree(str(folder), ignore_errors=True)
                removed.append(str(folder))
    else:
        for folder in (util.STATE,):
            if folder.exists():
                shutil.rmtree(str(folder), ignore_errors=True)
    return removed
