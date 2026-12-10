"""Shared helpers: paths, logging, command runners, small network probes."""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

ENV = os.environ

ETC = Path(ENV.get("TB_ETC", "/etc/twinbridge"))
STATE = Path(ENV.get("TB_STATE", "/var/lib/twinbridge"))
LOGS = Path(ENV.get("TB_LOG", "/var/log/twinbridge"))
RUN = Path(ENV.get("TB_RUN", "/run/twinbridge"))
OPT = Path(ENV.get("TB_OPT", "/opt/twinbridge"))
CONFIG_FILE = ETC / "config.json"
TLS_DIR = ETC / "tls"

LOG_FILE = None
LOG_MAX_BYTES = 4 * 1024 * 1024


def ensure_dirs():
    for path in (ETC, STATE, LOGS, RUN, TLS_DIR):
        path.mkdir(parents=True, exist_ok=True)


def set_log_file(path):
    global LOG_FILE
    LOG_FILE = Path(path)


def _rotate(path):
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            os.replace(str(path), str(path) + ".1")
    except OSError:
        pass


def log(message, level="info"):
    """Write one line to stdout and, when configured, to the daemon log."""
    line = "%s %s: %s" % (time.strftime("%Y-%m-%dT%H:%M:%S"), level, message)
    print(line, flush=True)
    if LOG_FILE is not None:
        try:
            _rotate(LOG_FILE)
            with open(str(LOG_FILE), "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass


def warn(message):
    log(message, "warn")


def error(message):
    log(message, "error")


def die(message, code=1):
    error(message)
    raise SystemExit(code)


def is_root():
    getter = getattr(os, "geteuid", None)
    return bool(getter and getter() == 0)


def require_root():
    if not is_root():
        die("This action needs root. Run it with sudo.")


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def rand_hex(size=24):
    return secrets.token_hex(size)


def run(cmd, timeout=60, check=False, input_text=None):
    """Run a command and return CompletedProcess. Never raises on exit codes."""
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            input=input_text,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", "command not found: %s" % cmd[0])
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timeout after %ss" % timeout)
    if check and result.returncode != 0:
        raise RuntimeError(
            "%s failed (%s): %s"
            % (" ".join(cmd), result.returncode, (result.stderr or result.stdout).strip())
        )
    return result


def which(name):
    import shutil

    found = shutil.which(name)
    if found:
        return found
    for folder in ENV.get("PATH", "").split(os.pathsep):
        if not folder:
            continue
        candidate = Path(folder) / name
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return str(candidate)
    return None


def write_text(path, text, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(str(tmp), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.chmod(str(tmp), mode)
    os.replace(str(tmp), str(path))


def read_text(path, default=""):
    try:
        with open(str(path), "r", encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return default


def read_json(path, default=None):
    try:
        with open(str(path), "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {} if default is None else default


def write_json(path, data, mode=0o600):
    write_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n", mode)


def port_open(host, port, timeout=1.0):
    """Return True when a TCP connect succeeds."""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def http_get(host, port, path, timeout=2.0, headers=None, auth=None):
    """Return (status, body). Status 0 means the request failed."""
    conn = None
    try:
        conn = http.client.HTTPConnection(host, int(port), timeout=timeout)
        request_headers = dict(headers or {})
        if auth:
            raw = ("%s:%s" % (auth[0], auth[1])).encode("utf-8")
            request_headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
        conn.request("GET", path, headers=request_headers)
        response = conn.getresponse()
        return response.status, response.read().decode("utf-8", "replace")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return 0, str(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def http_json(host, port, path, timeout=2.0, headers=None, auth=None):
    status, body = http_get(host, port, path, timeout=timeout, headers=headers, auth=auth)
    if status != 200:
        return status, None
    try:
        return status, json.loads(body)
    except ValueError:
        return status, None


def route_source(family="4"):
    """Local address the kernel uses as source for outbound traffic."""
    flag = "-6" if str(family) == "6" else "-4"
    target = "2606:4700:4700::1111" if flag == "-6" else "1.1.1.1"
    result = run(["ip", flag, "route", "get", target], timeout=5)
    match = re.search(r"\bsrc (\S+)", result.stdout or "")
    return match.group(1) if match else ""


def ip_version(text):
    """Return 4, 6 or None for an IP literal."""
    import ipaddress

    try:
        addr = ipaddress.ip_address(text.strip().strip("[]"))
    except ValueError:
        return None
    return addr.version


def frp_bin(name):
    """Locate frps or frpc."""
    local = OPT / "bin" / name
    if local.is_file():
        return str(local)
    found = which(name)
    if found:
        return found
    return name


def format_bytes(value):
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    number = float(value)
    for unit in units:
        if number < 1024 or unit == units[-1]:
            return "%.1f %s" % (number, unit)
        number /= 1024
    return "%.1f %s" % (number, units[-1])


def tail(path, lines=40):
    text = read_text(path)
    if not text:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def python_bin():
    return sys.executable or "/usr/bin/python3"
