import json
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ZSH_DIR = REPO / "config" / "zsh"

EXPECTED = {
    "PNPM_HOME": ".cache/studio/pnpm",
    "pnpm_config_store_dir": ".cache/studio/pnpm/store",
    "pnpm_config_cache_dir": ".cache/studio/pnpm/cache",
    "UV_CACHE_DIR": ".cache/studio/uv",
    "CARGO_TARGET_DIR": ".cache/studio/cargo-target",
    "GRADLE_USER_HOME": ".cache/studio/gradle",
    "PLAYWRIGHT_BROWSERS_PATH": ".cache/studio/ms-playwright",
}


def _clean_env(home: Path, zdotdir: Path) -> dict[str, str]:
    env = {"HOME": str(home), "ZDOTDIR": str(zdotdir), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    return env


def test_noninteractive_zshenv_exports_single_cache_root(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    os.symlink(ZSH_DIR / ".zshenv", home / ".zshenv")

    cmd = (
        "python3 -c 'import json, os; "
        "keys=[\"STUDIO_CACHE_ROOT\",\"PNPM_HOME\",\"pnpm_config_store_dir\",\"pnpm_config_cache_dir\","
        "\"UV_CACHE_DIR\",\"UV_LINK_MODE\",\"CARGO_TARGET_DIR\",\"GRADLE_USER_HOME\",\"PLAYWRIGHT_BROWSERS_PATH\"]; "
        "print(json.dumps({k: os.environ.get(k) for k in keys}))'"
    )
    res = subprocess.run(["zsh", "-c", cmd], env=_clean_env(home, home), capture_output=True, text=True, check=True)
    got = json.loads(res.stdout)

    assert got["STUDIO_CACHE_ROOT"] == str(home / ".cache/studio")
    assert got["UV_LINK_MODE"] == "clone"
    for key, rel in EXPECTED.items():
        assert got[key] == str(home / rel), f"{key}: {got[key]}"


def test_interactive_env_zsh_exports_single_cache_root(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    cmd = (
        f"source {str(ZSH_DIR / 'env.zsh')!r} && "
        "python3 -c 'import json, os; "
        "keys=[\"STUDIO_CACHE_ROOT\",\"PNPM_HOME\",\"pnpm_config_store_dir\",\"pnpm_config_cache_dir\","
        "\"UV_CACHE_DIR\",\"UV_LINK_MODE\",\"CARGO_TARGET_DIR\",\"GRADLE_USER_HOME\",\"PLAYWRIGHT_BROWSERS_PATH\"]; "
        "print(json.dumps({k: os.environ.get(k) for k in keys}))'"
    )
    res = subprocess.run(["zsh", "-f", "-c", cmd], env=_clean_env(home, home), capture_output=True, text=True, check=True)
    got = json.loads(res.stdout)

    assert got["STUDIO_CACHE_ROOT"] == str(home / ".cache/studio")
    assert got["UV_LINK_MODE"] == "clone"
    for key, rel in EXPECTED.items():
        assert got[key] == str(home / rel), f"{key}: {got[key]}"
