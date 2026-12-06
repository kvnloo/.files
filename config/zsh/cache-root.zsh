# ==============================================================================
# CANONICAL SINGLE CACHE ROOT (~/.cache/studio) + APFS CoW CLONE LINKING
# ==============================================================================
# Sourced by BOTH config/zsh/.zshenv (interactive + non-interactive shells,
# LaunchAgents, agent subshells) and config/zsh/env.zsh (interactive fallback).
# Keeps every package/build cache under one Seatbelt-allowed root so disk_janitor
# can enforce LRU caps and emergency eviction cleanly without duplicate stores.

export STUDIO_CACHE_ROOT="${STUDIO_CACHE_ROOT:-$HOME/.cache/studio}"

export PNPM_HOME="${PNPM_HOME:-$STUDIO_CACHE_ROOT/pnpm}"
export pnpm_config_store_dir="${pnpm_config_store_dir:-$STUDIO_CACHE_ROOT/pnpm/store}"
export pnpm_config_cache_dir="${pnpm_config_cache_dir:-$STUDIO_CACHE_ROOT/pnpm/cache}"
export npm_config_cache="${npm_config_cache:-$STUDIO_CACHE_ROOT/npm}"

export UV_CACHE_DIR="${UV_CACHE_DIR:-$STUDIO_CACHE_ROOT/uv}"
export UV_LINK_MODE="${UV_LINK_MODE:-clone}"

export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$STUDIO_CACHE_ROOT/cargo-target}"
export GRADLE_USER_HOME="${GRADLE_USER_HOME:-$STUDIO_CACHE_ROOT/gradle}"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$STUDIO_CACHE_ROOT/ms-playwright}"

case ":$PATH:" in
  *":$PNPM_HOME:"*) ;;
  *) [ -d "$PNPM_HOME" ] && export PATH="$PNPM_HOME:$PATH" ;;
esac
