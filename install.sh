#!/usr/bin/env bash
# TwinBridge installer (English). Installs frp, the CLI and the systemd service.
set -euo pipefail

REPO="${TB_REPO:-amir12120/twinbridge}"
VERSION="${TB_VERSION:-v1.0.1}"
FRP_VERSION="${TB_FRP_VERSION:-0.72.0}"
PREFIX="${TB_PREFIX:-/opt/twinbridge}"
PACKAGE_URL="${TB_PACKAGE_URL:-}"

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run this installer with sudo."
command -v curl >/dev/null 2>&1 || die "curl is required. Install it and run again."
command -v tar >/dev/null 2>&1 || die "tar is required."

say "TwinBridge installer - $VERSION"
say "Step 1/5: system packages"

install_packages() {
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq >/dev/null 2>&1 || true
    apt-get install -y -qq python3 curl ca-certificates tar openssl nftables iproute2 iputils-ping conntrack >/dev/null 2>&1 || \
    apt-get install -y -qq python3 curl ca-certificates tar openssl nftables iproute2 iputils-ping >/dev/null 2>&1 || true
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q python3 curl ca-certificates tar openssl nftables iproute iputils conntrack-tools >/dev/null 2>&1 || true
  elif command -v yum >/dev/null 2>&1; then
    yum install -y -q python3 curl ca-certificates tar openssl nftables iproute iputils conntrack-tools >/dev/null 2>&1 || true
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache python3 curl ca-certificates tar openssl nftables iproute2 iputils conntrack-tools >/dev/null 2>&1 || true
  else
    say "  Unknown package manager. Install python3, curl, openssl, nftables and iproute2 yourself."
  fi
}

install_packages
command -v python3 >/dev/null 2>&1 || die "python3 is missing."
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' || die "Python 3.8 or newer is required."
if ! command -v nft >/dev/null 2>&1; then
  say "  Warning: nft is missing. The traffic gate needs nftables."
fi

case "$(uname -m)" in
  x86_64 | amd64) FRP_ARCH=amd64 ;;
  aarch64 | arm64) FRP_ARCH=arm64 ;;
  armv7l | armv6l) FRP_ARCH=arm ;;
  *) die "Unsupported CPU: $(uname -m)" ;;
esac

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

say "Step 2/5: frp $FRP_VERSION ($FRP_ARCH)"
curl -fsSL --retry 3 -o "$tmp/frp.tar.gz" \
  "https://github.com/fatedier/frp/releases/download/v${FRP_VERSION}/frp_${FRP_VERSION}_linux_${FRP_ARCH}.tar.gz"
tar -xzf "$tmp/frp.tar.gz" -C "$tmp"
frp_dir="$tmp/frp_${FRP_VERSION}_linux_${FRP_ARCH}"
[ -f "$frp_dir/frps" ] || die "The frp archive is not valid."

say "Step 3/5: TwinBridge package"
ver="${VERSION#v}"
asset="twinbridge-${ver}.tar.gz"
if [ -n "$PACKAGE_URL" ]; then
  base="${PACKAGE_URL%/*}"
  asset="${PACKAGE_URL##*/}"
  say "  using $PACKAGE_URL"
  curl -fsSL --retry 3 -o "$tmp/$asset" "$PACKAGE_URL"
else
  base="https://github.com/${REPO}/releases/download/${VERSION}"
  curl -fsSL --retry 3 -o "$tmp/$asset" "$base/$asset"
fi
if curl -fsSL --retry 2 -o "$tmp/$asset.sha256" "$base/$asset.sha256"; then
  expected=$(awk 'NR==1{print $1}' "$tmp/$asset.sha256")
  actual=$(sha256sum "$tmp/$asset" | awk '{print $1}')
  [ "$expected" = "$actual" ] || die "Checksum mismatch. The download stopped."
  say "  checksum ok"
fi
mkdir -p "$tmp/src"
tar -xzf "$tmp/$asset" -C "$tmp/src"
src=$(find "$tmp/src" -maxdepth 1 -mindepth 1 -type d | head -1)
[ -d "$src/tb" ] || die "The package does not contain the tb module."

say "Step 4/5: install files"
install -d -m 0755 "$PREFIX" "$PREFIX/bin"
rm -rf "$PREFIX/tb"
cp -a "$src/tb" "$PREFIX/tb"
for name in install.sh VERSION README.md README.fa.md LICENSE CHANGELOG.md; do
  if [ -f "$src/$name" ]; then
    cp -a "$src/$name" "$PREFIX/$name"
  fi
done
if [ -d "$src/docs" ]; then
  rm -rf "$PREFIX/docs"
  cp -a "$src/docs" "$PREFIX/docs"
fi
install -m 0755 "$frp_dir/frps" "$PREFIX/bin/frps"
install -m 0755 "$frp_dir/frpc" "$PREFIX/bin/frpc"
"$PREFIX/bin/frps" --version >/dev/null || die "frps does not run on this server."

cat > /usr/local/bin/amir <<EOF
#!/bin/sh
# TwinBridge command wrapper
export PYTHONPATH=$PREFIX
export TB_OPT=$PREFIX
export TB_ETC=/etc/twinbridge
export TB_STATE=/var/lib/twinbridge
export TB_LOG=/var/log/twinbridge
export TB_RUN=/run/twinbridge
exec /usr/bin/env python3 -m tb "\$@"
EOF
chmod 0755 /usr/local/bin/amir
install -d -m 0700 /etc/twinbridge

say "Step 5/5: configuration"
say ""
say "frp $FRP_VERSION and TwinBridge $ver are installed in $PREFIX."
say "Open the menu again at any time with: sudo amir"
say ""

export PYTHONPATH="$PREFIX"
export TB_OPT="$PREFIX"
rm -rf "$tmp"
trap - EXIT

# The one-line install runs from a pipe, so the questions need the terminal.
if [ ! -t 0 ]; then
  if (exec 3</dev/tty) 2>/dev/null; then
    exec python3 -m tb setup "$@" </dev/tty
  fi
  if [ "$#" -eq 0 ]; then
    say "No terminal for the setup questions."
    say "Run it again with the options, or open the menu with: sudo amir"
    exit 0
  fi
fi
exec python3 -m tb setup "$@"
