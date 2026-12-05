#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
nix_dir="${repo_root}/config/nix"
. "${repo_root}/scripts/lib/local-env.sh"
host="${1:-$(hostname)}"
# Host modules are named by role; the local config (.env.local) says which machine is which.
case "${host}" in
  "${FLEET_LAPTOP_HOST:-laptop}") host=laptop ;;
  "${FLEET_DESKTOP_HOST:-desktop}") host=desktop ;;
esac
profile="kvn@${host}"

if ! command -v nix >/dev/null 2>&1; then
  sudo pacman -S --needed nix
fi

sudo systemctl enable --now nix-daemon.socket

if getent group nix-users >/dev/null && ! id -nG "${USER}" | tr ' ' '\n' | grep -qx nix-users; then
  sudo usermod --append --groups nix-users "${USER}"
  printf '%s\n' \
    "Added ${USER} to nix-users." \
    "Log out and back in, then run this script again to activate Home Manager."
  exit 0
fi

# Make Nix available immediately when this is run before a fresh login.
if [[ -r /etc/profile.d/nix-daemon.sh ]]; then
  # shellcheck disable=SC1091
  source /etc/profile.d/nix-daemon.sh
fi

export NIX_CONFIG="experimental-features = nix-command flakes"

if [[ ! -f "${nix_dir}/hosts/${host}.nix" ]]; then
  printf 'No Home Manager host module exists for %s\n' "${host}" >&2
  printf 'Create %s/hosts/%s.nix or pass a known host name.\n' "${nix_dir}" "${host}" >&2
  exit 1
fi

nix run github:nix-community/home-manager -- \
  switch --flake "path:${nix_dir}#${profile}" --backup-extension hm-backup

printf 'Activated Home Manager profile %s\n' "${profile}"

# When launched from ./scripts/onboard, skip nested prompts — the parent menu owns them.
if [[ "${ONBOARD_NESTED:-0}" == "1" ]]; then
  exit 0
fi

printf '\n'
printf 'Next (optional): continue with dual-path onboarding docs/SETUP.md\n'
printf '  ./scripts/onboard run tailnet-ssh\n'
printf '  ./scripts/onboard run agent-tools\n'
printf '  ./install\n'

printf '\n'
read -r -p "Set up Tailscale + SSH remote access on this computer? [Y/n]: " setup_remote
if [[ "${setup_remote}" != "n" && "${setup_remote}" != "N" ]]; then
  "${repo_root}/scripts/setup-tailnet-ssh.sh"
fi

printf '\n'
read -r -p "Install shared research tools for all agent harnesses? [Y/n]: " setup_agents
if [[ "${setup_agents}" != "n" && "${setup_agents}" != "N" ]]; then
  "${repo_root}/scripts/setup-agent-tools.sh"
fi
