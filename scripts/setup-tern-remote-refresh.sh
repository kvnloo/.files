#!/usr/bin/env bash
# Install update recovery for an existing Tern system remote service.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if (( EUID != 0 )); then
  exec sudo /usr/bin/bash "$root/scripts/setup-tern-remote-refresh.sh"
fi

# Never install a second remote service or change its keys/access policy.
[[ "$(systemctl show tern-remote.service --property=LoadState --value)" == loaded ]]
[[ "$(systemctl show tern-remote.service --property=KillMode --value)" == process ]]
# The desktop's owner comes from .env.local (DESKTOP_USER); an interactive run falls back to the user who ran sudo.
user=$("$root/scripts/private-overlay" get DESKTOP_USER 2>/dev/null || true)
user=${user:-${SUDO_USER:?set DESKTOP_USER in .env.local, or run as the desktop user (this re-executes with sudo)}}
export DESKTOP_USER=$user   # the unit renders below read it
owner_home=$(getent passwd "$user" | cut -d: -f6)
[[ -x $owner_home/.local/bin/tern ]]
install -Dm755 "$root/scripts/tern-remote-refresh" /usr/local/libexec/tern-remote-refresh
for unit in tern-remote-refresh.service tern-remote-refresh.timer; do
  # Units carry ${DESKTOP_USER}; install the render from .env.local.
  "$root/scripts/private-overlay" render "$root/config/systemd/system/$unit" |
    install -Dm644 /dev/stdin "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --now tern-remote-refresh.timer
systemctl start tern-remote-refresh.service
systemctl status tern-remote-refresh.timer --no-pager
