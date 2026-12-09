"""TLS material for the frp tunnel (self-signed, pinned by the join string)."""

from __future__ import annotations

from tb import util

def cert_path():
    """Read the path at call time so tests and TB_ETC changes take effect."""
    return util.TLS_DIR / "server.crt"


def key_path():
    return util.TLS_DIR / "server.key"

CONFIG = """[req]
distinguished_name = dn
x509_extensions = v3
prompt = no
default_md = sha256

[dn]
CN = twinbridge
O = TwinBridge

[v3]
subjectAltName = DNS:twinbridge
basicConstraints = CA:TRUE
keyUsage = digitalSignature, keyEncipherment, keyCertSign
extendedKeyUsage = serverAuth
"""


def present():
    cert = cert_path()
    return cert.is_file() and key_path().is_file() and cert.stat().st_size > 0


def fresh(days=7):
    """True when the certificate is valid for more than `days` days."""
    if not present():
        return False
    result = util.run(
        [
            "openssl",
            "x509",
            "-checkend",
            str(int(days) * 86400),
            "-noout",
            "-in",
            str(cert_path()),
        ],
        timeout=10,
    )
    return result.returncode == 0


def ensure(force=False):
    """Create the certificate pair when missing or near expiry."""
    util.ensure_dirs()
    if present() and not force and fresh(7):
        return False
    openssl = util.which("openssl")
    if not openssl:
        raise RuntimeError("openssl is required to create the tunnel certificate")
    config_path = util.TLS_DIR / "openssl.cnf"
    util.write_text(config_path, CONFIG, 0o600)
    result = util.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "825",
            "-keyout",
            str(key_path()),
            "-out",
            str(cert_path()),
            "-config",
            str(config_path),
        ],
        timeout=60,
    )
    if result.returncode != 0 or not present():
        raise RuntimeError("certificate generation failed: %s" % (result.stderr or "").strip())
    util.log("tunnel certificate created at %s" % cert_path())
    return True


def pem():
    return util.read_text(cert_path())
