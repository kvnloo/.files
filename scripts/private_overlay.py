"""Local config: the owner's machine values (tailnet addresses, host names, storage paths),
read at run time, never committed.

The public repo names no real address, host name or machine path. Those values live in one
untracked KEY=VALUE file. The process environment beats the file; the file is the first of
these that applies:

  $DOTFILES_LOCAL_ENV              an explicit file (tests, one-off runs); used even if missing
  <repo>/.env.local                the canonical file (gitignored)
  ~/.config/dotfiles/private.env   legacy location, read only; `scripts/onboard run core-links`
                                   makes it a symlink to <repo>/.env.local

Structured per-node data lives in <repo>/config/hosts.local.yaml (or $DOTFILES_LOCAL_HOSTS)
and is merged into config/fleet/nodes.yaml; its strings may reference .env.local keys as ${KEY}.

Every key is documented in .env.example and config/hosts.example.yaml. A missing required key
raises PrivateOverlayError naming the key and the file; nothing falls back to a hard-coded host.
scripts/lib/local-env.sh is the shell twin of this lookup.

Stdlib only, except load_hosts(), which imports PyYAML when the hosts file exists.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
EXAMPLE_ENV = ".env.example"
EXAMPLE_HOSTS = "config/hosts.example.yaml"
HOST_MANIFEST = "config/host/desktop.example.toml"
LEGACY_ENV = "~/.config/dotfiles/private.env"
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class PrivateOverlayError(RuntimeError):
    """A required local value is missing or unreadable."""


def env_file() -> Path:
    """The local KEY=VALUE file in effect (it may not exist)."""
    explicit = os.environ.get("DOTFILES_LOCAL_ENV")
    if explicit:
        return Path(explicit).expanduser()
    canonical = REPO / ".env.local"
    legacy = Path(LEGACY_ENV).expanduser()
    return legacy if not canonical.exists() and legacy.exists() else canonical


def hosts_file() -> Path:
    """The structured local host data in effect (it may not exist)."""
    return Path(os.environ.get("DOTFILES_LOCAL_HOSTS") or REPO / "config/hosts.local.yaml").expanduser()


def local_copy(example: Path, required: bool = False) -> Path:
    """The gitignored <name>.local.<ext> beside a committed <name>.example.<ext> when it
    exists, else the example. required=True refuses the fallback: host data such as an
    fstab has no safe default, so a missing local copy is an error."""
    local = example.with_name(example.name.replace(".example", ".local", 1))
    if local.exists():
        return local
    if required:
        raise PrivateOverlayError(f"missing local copy {local} (template: {example.name})")
    return example


def host_manifest(repo: Path = REPO) -> Path:
    """The desktop's managed-path manifest: desktop.local.toml, else the committed example."""
    return local_copy(repo / HOST_MANIFEST)


def entry_source(repo: Path, entry: dict, real: bool = True) -> Path:
    """File a manifest entry deploys. local = "required" marks a template whose gitignored
    .local copy holds the host's real bytes (disk UUIDs, mount points): a real deployment
    refuses to fall back to the template; an offline render (real=False) may use it."""
    source = repo / entry["source"]
    return local_copy(source, required=real) if entry.get("local") == "required" else source


def entry_bytes(repo: Path, entry: dict, data: bytes | None = None, real: bool = True) -> bytes:
    """Bytes as deployed: entry_source() read (or the given generated data), with every
    ${KEY} filled when render = "private-overlay"."""
    data = entry_source(repo, entry, real).read_bytes() if data is None else data
    if entry.get("render") == "private-overlay":
        data = expand(data.decode()).encode()
    return data


def mount_unit_name(where: str) -> str:
    """systemd-escape --path --suffix=mount, which a mount unit's file name must equal."""
    path = where.strip("/")
    if not path:
        return "-.mount"
    out = []
    for i, ch in enumerate(path):
        if ch == "/":
            out.append("-")
        elif ch.isascii() and (ch.isalnum() or ch in ":_") or (ch == "." and i):
            out.append(ch)
        else:
            out.extend(f"\\x{b:02x}" for b in ch.encode())
    return "".join(out) + ".mount"


def entry_live(entry: dict, data: bytes) -> str:
    """Live path of a manifest entry. live_name = "mount-where" names a mount unit after the
    Where= in its deployed bytes, so the host's storage root stays in its .local copy."""
    if entry.get("live_name") != "mount-where":
        return entry["live"]
    where = re.search(rb"^Where=(\S+)", data, re.M)
    if not where:
        raise PrivateOverlayError(f"{entry['source']}: mount unit has no Where=")
    return str(Path(entry["live"]).parent / mount_unit_name(where.group(1).decode()))


def parse_env(text: str, source: str = ".env.local") -> dict:
    """KEY=VALUE lines; blank lines and # comments allowed. Legacy files may also use
    `export ` prefixes and matching quotes, so both are accepted."""
    out = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise PrivateOverlayError(f"{source}:{number}: expected KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def load_env(path: Path | None = None) -> dict:
    """The local KEY=VALUE map; {} when the file does not exist."""
    path = path or env_file()
    try:
        return parse_env(path.read_text(), str(path))
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise PrivateOverlayError(f"cannot read {path}: {exc.strerror}") from exc


def values() -> dict:
    """The local file, overridden by the process environment."""
    return {**load_env(), **os.environ}


def get(key: str, default: str | None = None) -> str | None:
    """One value, or default when it is unset or empty (for keys that have a sane default)."""
    return values().get(key) or default


def storage_root() -> Path:
    """The bulk-storage root (ZER0_STORAGE_ROOT), resolved through the ~/.local/share/zer0
    link install-host-storage.sh makes, so mount checks and path comparisons see the real
    mount point."""
    return Path(get("ZER0_STORAGE_ROOT") or "~/.local/share/zer0").expanduser().resolve()


def _missing(keys) -> PrivateOverlayError:
    return PrivateOverlayError(
        f"missing local key(s) {', '.join(sorted(keys))} in {env_file()}; "
        f"copy {EXAMPLE_ENV} to {REPO / '.env.local'} and fill it (or set DOTFILES_LOCAL_ENV)")


def require(*keys: str, env: dict | None = None):
    """The value of one key, or a tuple for several; missing or empty keys are an error."""
    env = values() if env is None else env
    missing = [k for k in keys if not env.get(k)]
    if missing:
        raise _missing(missing)
    return env[keys[0]] if len(keys) == 1 else tuple(env[k] for k in keys)


def expand(text: str, env: dict | None = None) -> str:
    """Replace every ${KEY} with its local value; any unset key is an error."""
    env = values() if env is None else env
    missing = {m.group(1) for m in _VAR.finditer(text) if not env.get(m.group(1))}
    if missing:
        raise _missing(missing)
    return _VAR.sub(lambda m: env[m.group(1)], text)


def expand_tree(node, env: dict | None = None):
    """expand() applied to every string inside a JSON-shaped value."""
    env = values() if env is None else env
    if isinstance(node, str):
        return expand(node, env)
    if isinstance(node, list):
        return [expand_tree(v, env) for v in node]
    if isinstance(node, dict):
        return {k: expand_tree(v, env) for k, v in node.items()}
    return node


def load_hosts(path: Path | None = None) -> dict:
    """The parsed config/hosts.local.yaml; {} when the file does not exist."""
    path = path or hosts_file()
    if not path.exists():
        return {}
    try:
        import yaml
    except ModuleNotFoundError as exc:  # never silently ignore a hosts file that exists
        raise PrivateOverlayError(f"PyYAML is required to read {path}") from exc
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise PrivateOverlayError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("nodes") or {}, dict):
        raise PrivateOverlayError(f"{path}: expected a mapping with a `nodes` mapping")
    # Values may be ${KEY} references into .env.local, so each address is written once.
    return expand_tree(data)


def deep_merge(base, overlay):
    if not isinstance(base, dict) or not isinstance(overlay, dict):
        return overlay
    out = dict(base)
    for key, value in overlay.items():
        out[key] = deep_merge(out[key], value) if key in out else value
    return out


def _aliases(nodes: dict) -> dict:
    return {a: name for name, node in nodes.items() for a in (node or {}).get("aliases") or []}


def _tracked_nodes() -> dict:
    import yaml
    try:
        return yaml.safe_load((REPO / "config/fleet/nodes.yaml").read_text()).get("nodes") or {}
    except (OSError, AttributeError, yaml.YAMLError):
        return {}


def merge_registry(registry: dict, hosts: dict | None = None, strict: bool = True) -> dict:
    """config/fleet/nodes.yaml with the `nodes` of config/hosts.local.yaml merged in.

    Local entries may name a node by registry name or by one of its `aliases`, so the
    local file can use roles (desktop, laptop) instead of host names. The overlay may only
    add values to nodes the public registry declares, so a typo cannot enroll a phantom
    node (strict); strict=False ignores them for partial exports.
    """
    hosts = load_hosts() if hosts is None else hosts
    public = registry.get("nodes") or {}
    alias = _aliases(public)
    if set(hosts.get("nodes") or {}) - set(alias) - set(public):
        # A partial export may drop `aliases`; the tracked registry still names them.
        alias = {**_aliases(_tracked_nodes()), **alias}
    private = {}
    for key, value in (hosts.get("nodes") or {}).items():
        name = alias.get(key, key)
        private[name] = deep_merge(private.get(name) or {}, value or {})
    unknown = sorted(set(private) - set(public))
    if unknown and strict:
        raise PrivateOverlayError(f"{hosts_file()}: nodes {', '.join(unknown)} "
                                  "are not declared in config/fleet/nodes.yaml")
    merged = dict(registry)
    merged["nodes"] = {name: deep_merge(node, private.get(name) or {}) for name, node in public.items()}
    return merged


def missing_node_keys(nodes: dict, needs: dict) -> list:
    """needs: {node: [dotted.key, ...]} -> the `nodes.<node>.<key>` paths without a value."""
    missing = []
    for name, keys in needs.items():
        for dotted in keys:
            value = nodes.get(name, {})
            for part in dotted.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if value in (None, ""):
                missing.append(f"nodes.{name}.{dotted}")
    return missing


def hosts_error(missing) -> PrivateOverlayError:
    return PrivateOverlayError(
        f"missing local host value(s) {', '.join(missing)} in {hosts_file()}; "
        f"copy {EXAMPLE_HOSTS} to {REPO / 'config/hosts.local.yaml'} and fill it "
        "(or set DOTFILES_LOCAL_HOSTS)")
