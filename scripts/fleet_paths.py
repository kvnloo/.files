"""Fleet bulk-spool policy shared by all host-side transports."""
import os
from pathlib import Path
import socket
import tomllib

import private_overlay


def storage_policy():
    """This machine's policy: the role whose FLEET_<ROLE>_HOST or match_hostnames names it."""
    path = Path(__file__).resolve().parent.parent / "config/fleet/storage.toml"
    with path.open("rb") as stream:
        hosts = tomllib.load(stream).get("hosts", {})
    name = socket.gethostname()
    for role, policy in hosts.items():
        if name in policy.get("match_hostnames", []) or name == private_overlay.get(f"FLEET_{role.upper()}_HOST"):
            return policy
    return {}


def runs_dir():
    if os.environ.get("FLEET_RUNS"):
        return Path(os.environ["FLEET_RUNS"]).expanduser()
    # Preserve explicit isolated test/user state roots.
    if os.environ.get("FLEET_STATE"):
        return Path(os.environ["FLEET_STATE"]).expanduser() / "runs"
    policy = storage_policy()
    if policy.get("runs"):
        root = Path(private_overlay.get("ZER0_STORAGE_ROOT") or Path.home() / ".local/share/zer0")
        if policy.get("require_mount") and not os.path.ismount(root):
            raise RuntimeError(f"fleet bulk storage is not mounted: {root}")
        return root / policy["runs"].format(home=str(Path.home()).strip("/").replace("/", "_"))
    return Path.home() / ".local/state/fleet/runs"


if __name__ == "__main__":
    print(runs_dir())
