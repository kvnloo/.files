# Migration: local config (.env.local)

This repo names no real tailnet address, tailnet name, host name or machine path.
Everything that needs one reads the untracked local config instead:

    <repo>/.env.local              KEY=value, every machine value (gitignored)
    <repo>/config/hosts.local.yaml per-node data for the fleet registry (gitignored)

`.env.example` and `config/hosts.example.yaml` are the tracked templates. They list
every key with a neutral placeholder (100.64.0.x, example.ts.net, /home/user).

Lookup, first match wins: the process environment, then `$DOTFILES_LOCAL_ENV` (an
explicit file), then `<repo>/.env.local`, then the legacy
`~/.config/dotfiles/private.env` (read only). Python reads it through
`scripts/private_overlay.py` (`get`, `require`, `expand`); shell scripts source
`scripts/lib/local-env.sh`, which exports the same keys and never overrides one that is
already set. `config/hosts.local.yaml` can be moved with `$DOTFILES_LOCAL_HOSTS`.

A missing required key is an error that names the key and the file. Nothing falls back
to a built-in address.

## 1. Fill .env.local (before deploying this change)

On every machine that runs this repo's scripts or units (the desktop for everything,
the laptop for Tern). Phones need nothing: `fleet-phone-setup.sh` installs an
already-filled `hosts.names` on them.

```sh
cd <repo>
install -m 0600 .env.example .env.local
$EDITOR .env.local            # replace every placeholder with this machine's value
scripts/onboard run core-links
```

The format is plain `KEY=value`: no `export`, no quotes, no spaces in values. One file
then works as a systemd `EnvironmentFile=`, an `environment.d` file, `set -a; . file`
and the Python parser. Secrets do not go here; they stay in `secrets/.env` (dotenvx).

`core-links` links both of these to `<repo>/.env.local`, so systemd user units and the
user manager see the same values:

    ~/.config/dotfiles/private.env
    ~/.config/environment.d/00-dotfiles-local.conf

If you already had a real `~/.config/dotfiles/private.env` from the earlier overlay,
copy its values into `.env.local` (renaming keys per the table below) before running
`core-links`. It backs up the old file and replaces it with the link.

### Renamed keys

| Old key (private overlay) | New key (.env.local) |
|---------------------------|----------------------|
| `GROOT_TAILNET_IP` | `DESKTOP_TAILNET_IP` |
| `MBP_TAILNET_IP` | `LAPTOP_TAILNET_IP` |
| `S25_TAILNET_IP`, `S25_ADB_HOST`, `S22_TAILNET_IP`, `S22_ADB_HOST`, `TAB_TAILNET_IP`, `TAILNET_DOMAIN` | unchanged |
| `$DOTFILES_PRIVATE_DIR` (directory) | `$DOTFILES_LOCAL_ENV` (file) and `$DOTFILES_LOCAL_HOSTS` (file) |
| `config/private.example.env` | `.env.example` |
| `config/hosts.private.example.yaml` | `config/hosts.example.yaml` |
| `~/.config/dotfiles/hosts.private.yaml` | `<repo>/config/hosts.local.yaml` |

### Where each value came from

| Key | Previously in |
|-----|---------------|
| `FLEET_DESKTOP_HOST`, `FLEET_LAPTOP_HOST`, `FLEET_MAC_HOST` | host names in scripts, docs and `.github` templates |
| `DESKTOP_TAILNET_IP` | `config/fleet/nodes.yaml` desktop `tailnet_ip`; `config/dash-services/*.env`; `config/systemd/user/z0-farm-llama.service` |
| `LAPTOP_TAILNET_IP` | `config/fleet/nodes.yaml` laptop `tailnet_ip` |
| `S25_TAILNET_IP` | `config/fleet/nodes.yaml` omarchy-phone `tailnet_ip` |
| `S25_ADB_HOST` | `config/fleet/nodes.yaml` omarchy-phone `android.adb_host` |
| `S22_TAILNET_IP` | `config/fleet/nodes.yaml` galaxy-s22plus `tailnet_ip` |
| `S22_ADB_HOST` | `config/fleet/nodes.yaml` galaxy-s22plus `android.adb_host` |
| `TAB_TAILNET_IP` | `config/fleet/nodes.yaml` lenovo-tab `tailnet_ip` (same value as its `adb_host`) |
| `TAILNET_DOMAIN` | `docs/SETUP.md` (the MagicDNS suffix in the phone's Tern login) |
| `ZER0_STORAGE_ROOT` | the bulk-storage mount path in units, scripts and docs (default `$HOME/.local/share/zer0`) |
| `THEME_WALLPAPER_ROOT` | the theme wallpaper paths (default `${ZER0_STORAGE_ROOT}/themes`) |
| `FLEET_JOB_USER` | the remote job user's name and home in fleet scripts |
| `HERMES_DEFAULT_PROFILE` | the default Hermes profile name |
| `HOMEBREW_PREFIX` | the Linuxbrew prefix hardcoded in `config/zsh/external.zsh` (macOS needs none) |

Git identity moved out of the tracked `.gitconfig`, which now includes
`~/.gitconfig.local` (gitignored). Write yours once:

```sh
git config --file ~/.gitconfig.local user.name  "<name>"
git config --file ~/.gitconfig.local user.email "<email>"
```

### config/hosts.local.yaml

It needs no filling. Its strings are `${KEY}` references into `.env.local`, and its
nodes are named by the role aliases in `config/fleet/nodes.yaml`, so copy the example as
it is:

```sh
install -m 0600 config/hosts.example.yaml config/hosts.local.yaml
```

Verify. Values are never printed, and the command exits 0 only when every key is set:

```sh
scripts/private-overlay check
scripts/private-overlay path   # the files in effect
scripts/fleet nodes            # every node resolves; no "missing local host value" error
```

## 2. Deploy, then restart these

Desktop, systemd user units:

| Unit | How | Why |
|------|-----|-----|
| `z0-farm-llama.service` | `scripts/apply-z0-farm` (copies the unit and restarts it) | `EnvironmentFile=-` + `--host ${DESKTOP_TAILNET_IP}` |
| `lumenfold-tailnet-fallback.service` | `systemctl --user daemon-reload && systemctl --user restart lumenfold-tailnet-fallback.service` | same |
| `dash-bridge.service`, `dash-metro.service`, `dash-metro-relay.service` | `scripts/install-dash-services --dash-repo <dash checkout> --activate`, then `systemctl --user restart` the three | env files are rendered from `.env.local` at install time |
| `service-watch.service` | `systemctl --user restart service-watch.service` (after the files-live release updates) | local llama route from `.env.local` |
| `dash-log-watch.service` | `systemctl --user restart dash-log-watch.service` | approved phone address from `.env.local` |
| `host-drift.timer` | `scripts/install-host-drift --apply` | ships `private_overlay.py`; compares rendered dash env files |
| `artifact-leases.timer` | `scripts/install-artifact-leases.sh --activate` | ships `private_overlay.py`; S25 guest address |
| `host-optimizer.path` (fleet-steward) | `scripts/apply-agent-oom` | closure includes `private_overlay.py` |
| `tern-hosts-sync.timer` | `systemctl --user start tern-hosts-sync.service` once | `hosts.names` holds `${...}` references |

Phones: re-run `scripts/fleet-phone-setup.sh root@<guest-ip> ...` (or
`scripts/fleet enroll <node>`) so each guest gets the filled `hosts.names`. The
running `tern-hosts` runsv service rereads that file every 120 s. A restart is only
needed to pick up new `tern-hosts-sync` code (`sv restart` that service).

Laptop: once the repo is pulled, run `tern-hosts-sync` once.

Git hooks: run `scripts/setup-phone-caps-hooks.sh` again so the stamped pre-commit
hook includes `scripts/public-leak-check`.

k3s smoke jobs that probe the desktop's address go through the renderer:
`scripts/private-overlay render config/k3s/smoke/isolation-job.yaml | kubectl create -f -`.
`scripts/setup-k3s.sh admit` does this on its own.

## 3. Leak guard

`scripts/public-leak-check --skip personal-path,mount-path,personal-email` runs in
`.githooks/pre-commit` and in `.github/workflows/public-leak-check.yml`. To check the
tree against your real values too, without writing them down:

```sh
scripts/public-leak-check --skip personal-path,mount-path,personal-email \
  --denylist <(sed -n 's/^[A-Z0-9_]*=//p' .env.local)
```

Git history still holds the old values. Removing them would need a history rewrite
and a force-push of this public repo. That is the owner's decision and is not part
of this change.
