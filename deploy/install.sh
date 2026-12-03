# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
# Install the gateway as a systemd service on this machine, from the sources
# around this script:
#
#   sudo sh deploy/install.sh
#
# The sources are copied to /opt/miocooker, the image is built there and the
# service is enabled and started. local/config.toml and local/endpoints.env
# travel along when the target has none yet. To update, run it again: it
# rebuilds the image from the new sources and restarts the service.

set -eu

here=$(cd "$(dirname "$0")/.." && pwd -P)
target=/opt/miocooker
owner=${SUDO_USER:-$(id -un)}

fail() {
  echo "install.sh: $*" >&2
  exit 1
}

[ "$(id -u)" = 0 ] || fail "run it as root: sudo sh deploy/install.sh"
[ -f "$here/docker-compose.yml" ] || fail "no docker-compose.yml in $here"
command -v docker >/dev/null || fail "docker is not installed"
docker compose version >/dev/null 2>&1 || fail "the docker compose plugin is missing"

group=$(id -gn "$owner")
mkdir -p "$target/local"
chown "$owner:$group" "$target" "$target/local"
chmod 700 "$target" "$target/local"
for item in Dockerfile .dockerignore pyproject.toml LICENSE NOTICE docker-compose.yml src deploy; do
  [ -e "$here/$item" ] || fail "$item is missing in $here"
  rm -rf "$target/$item"
  cp -a "$here/$item" "$target/"
done
chown -R "$owner:$group" "$target"
for name in config.toml endpoints.env; do
  if [ ! -e "$target/local/$name" ]; then
    [ -f "$here/local/$name" ] || fail "local/$name is missing in $here"
    install -o "$owner" -g "$group" -m 600 "$here/local/$name" "$target/local/$name"
  fi
done

echo "Building the image in $target..."
(cd "$target" && docker compose build --quiet)
install -m 644 "$target/deploy/miocooker-compose.service" /etc/systemd/system/miocooker.service
systemctl daemon-reload
systemctl enable miocooker.service
systemctl restart miocooker.service
sleep 3
systemctl --no-pager --lines=8 status miocooker.service || true
