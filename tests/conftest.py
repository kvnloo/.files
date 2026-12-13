"""Keep operator-machine checks separate from the clean-runner suite."""
import os
from pathlib import Path

# The clean-runner suite reads the committed examples as its local config, never the
# operator's real .env.local (machine values stay out of test output and assertions).
REPO = Path(__file__).resolve().parents[1]
LOCAL_CONFIG = {"DOTFILES_LOCAL_ENV": REPO / ".env.example",
                "DOTFILES_LOCAL_HOSTS": REPO / "config/hosts.example.yaml"}


def pytest_addoption(parser):
    parser.addoption(
        "--run-live-system",
        action="store_true",
        default=False,
        help="Include checks of the deployed desktop, installed tools, and real accounts.",
    )


def pytest_configure(config):
    if not config.getoption("--run-live-system"):
        os.environ.update({key: str(path) for key, path in LOCAL_CONFIG.items()})
    config.addinivalue_line(
        "markers",
        "live_system: checks deployed host state or real provider accounts (explicit opt-in)",
    )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-live-system"):
        return
    selected = []
    live = []
    for item in items:
        if item.get_closest_marker("live_system") is not None:
            live.append(item)
        else:
            selected.append(item)
    items[:] = selected
    if live:
        config.hook.pytest_deselected(items=live)
