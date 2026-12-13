#!/usr/bin/env bash
set -euo pipefail
[[ ${1:-} == --activate && $# == 1 ]] || { echo 'Usage: install-host-storage.sh --activate' >&2; exit 2; }
repo=$(dirname "$(dirname "$(readlink -f "$0")")")
. "$repo/scripts/lib/local-env.sh"
: "${FLEET_DESKTOP_HOST:?set FLEET_DESKTOP_HOST in .env.local (see .env.example)}"
: "${ZER0_STORAGE_ROOT:?set ZER0_STORAGE_ROOT in .env.local (see .env.example)}"
Z=$ZER0_STORAGE_ROOT
[[ $(hostname) == "$FLEET_DESKTOP_HOST" && $(id -un) == "${DESKTOP_USER:-$(id -un)}" && -d $Z/releases ]] || { echo 'host/release-root mismatch' >&2; exit 1; }
mountpoint -q "$Z" || { echo 'bulk disk is not mounted' >&2; exit 1; }
# Units name storage as %h/.local/share/zer0 (directives that do not expand variables).
mkdir -p "$HOME/.local/share"
[[ -L $HOME/.local/share/zer0 || ! -e $HOME/.local/share/zer0 ]] && ln -sfn "$Z" "$HOME/.local/share/zer0"
sha=$(git -C "$repo" rev-parse HEAD)
# Reuse the caller's descriptor for a merge/stamp/apply/push transaction.
# Reacquiring an inherited lock is safe; reopening it would self-deadlock.
if [[ $(readlink "/proc/$$/fd/9" 2>/dev/null || true) != /tmp/files-live-deploy.lock ]]; then
  exec 9>/tmp/files-live-deploy.lock
fi
flock 9
stage() {
  local name=$1 tree=$2 revision=$3 dest="$Z/releases/$1/$3"
  if [[ ! -e $dest ]]; then
    mkdir -p "$dest"
    git -C "$tree" archive "$revision" | tar -xf - -C "$dest"
    printf '{"name":"%s","source_sha":"%s","source_repo":"%s"}\n' "$name" "$revision" "$tree" > "$dest/.deployment-stamp.json"
  fi
  mkdir -p "$HOME/.local/lib/$name"
  ln -sfn "$dest" "$HOME/.local/lib/$name/$revision"
  ln -sfn "$dest" "$HOME/.local/lib/$name/current"
}
stage host-storage "$repo" "$sha"
dest="$Z/releases/host-storage/$sha"
backup="$HOME/.local/state/host-storage/unit-backups/$(date -u +%Y%m%dT%H%M%S%NZ)"
mkdir -p "$backup" "$HOME/.config/zer0" "$HOME/.config/systemd/user"
for unit in fleet-source-retention.service fleet-source-retention.timer fleet-stage-retention.service fleet-stage-retention.timer release-retention.service release-retention.timer zer0-storage-autotier.service zer0-storage-autotier.timer; do
  live="$HOME/.config/systemd/user/$unit"
  if [[ -e $live || -L $live ]]; then cp -a "$live" "$backup/$unit"; fi
  ln -sfn "$dest/config/systemd/user/$unit" "$live"
done
ln -sfn "$dest/config/zer0/storage.toml" "$HOME/.config/zer0/storage.toml"
mkdir -p "$HOME/.local/bin"
for command in fleet fleet-build fleet-kueue fleet-adb; do
  live="$HOME/.local/bin/$command"
  if [[ -e $live || -L $live ]]; then cp -a "$live" "$backup/$command"; fi
  ln -sfn "$dest/scripts/$command" "$live"
done
systemctl --user daemon-reload
systemctl --user enable --now fleet-source-retention.timer fleet-stage-retention.timer release-retention.timer zer0-storage-autotier.timer
printf 'host-storage=%s backup=%s\n' "$sha" "$backup"
