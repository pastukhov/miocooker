# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
# Install the gateway and Alice as one systemd service, from the sources
# around this script:
#
#   sudo sh deploy/install.sh
#
# The sources are copied to /opt/miocooker, the image is built there and the
# service is enabled and started. The configuration in local/ and local-alice/
# travels along when the target has none yet. Existing configuration and Alice
# state are preserved. Move an existing state directory manually while both
# adapters are stopped; the installer must not reset its command journal.
# To update, run it again: it rebuilds the image and restarts the service.

set -eu
umask 077

here=$(cd "$(dirname "$0")/.." && pwd -P)
target=/opt/miocooker
# Compare physical paths even when /opt/miocooker is a symlink.
target=$(realpath -m -- "$target")
owner=${SUDO_USER:-$(id -un)}

fail() {
  echo "install.sh: $*" >&2
  exit 1
}

[ "$(id -u)" = 0 ] || fail "run it as root: sudo sh deploy/install.sh"
[ -f "$here/docker-compose.yml" ] || fail "no docker-compose.yml in $here"
command -v docker >/dev/null || fail "docker is not installed"
docker compose version >/dev/null 2>&1 || fail "the docker compose plugin is missing"

for name in local/config.toml local/endpoints.env local-alice/alice.toml local-alice/alice.env; do
  [ -f "$target/$name" ] || [ -f "$here/$name" ] || fail "$name is missing in $here"
done

has_state() {
  [ -d "$1" ] && [ -n "$(find "$1/." -mindepth 1 -maxdepth 1 -print -quit)" ]
}

if [ "$here" != "$target" ] && has_state "$here/local-alice/state" && ! has_state "$target/local-alice/state"; then
  fail "stop both adapters and move local-alice/state to $target/local-alice/state before installing; existing OAuth and command state must not be reset"
fi

group=$(id -gn "$owner")
mkdir -p "$target/local" "$target/local-alice/state"
chown "$owner:$group" "$target" "$target/local" "$target/local-alice" "$target/local-alice/state"
chmod 700 "$target" "$target/local" "$target/local-alice" "$target/local-alice/state"
if [ "$here" != "$target" ]; then
  for item in Dockerfile .dockerignore pyproject.toml LICENSE NOTICE docker-compose.yml src deploy; do
    [ -e "$here/$item" ] || fail "$item is missing in $here"
    rm -rf "$target/$item"
    cp -a "$here/$item" "$target/"
  done
fi
chown -R "$owner:$group" "$target"
for name in local/config.toml local/endpoints.env local-alice/alice.toml local-alice/alice.env; do
  if [ ! -e "$target/$name" ]; then
    install -o "$owner" -g "$group" -m 600 "$here/$name" "$target/$name"
  fi
done
if [ ! -e "$target/.env" ]; then
  if [ -f "$here/.env" ]; then
    install -o "$owner" -g "$group" -m 600 "$here/.env" "$target/.env"
  else
    printf 'MIOCOOKER_UID=%s\nMIOCOOKER_GID=%s\n' "$(id -u "$owner")" "$(id -g "$owner")" > "$target/.env"
    chown "$owner:$group" "$target/.env"
  fi
fi

echo "Building the image in $target..."
(cd "$target" && docker compose config --quiet)
(cd "$target" && docker compose build --quiet)
(cd "$target" && docker compose run --rm --no-deps alice check-config)
install -m 644 "$target/deploy/miocooker-compose.service" /etc/systemd/system/miocooker.service
systemctl daemon-reload
systemctl enable miocooker.service
systemctl restart miocooker.service
sleep 3
systemctl --no-pager --lines=8 status miocooker.service || true
