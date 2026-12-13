# ==============================================================================
# ZSHENV - SOURCED BY EVERY ZSH INVOCATION (INTERACTIVE + NON-INTERACTIVE)
# ==============================================================================
# Symlink setup:
#   ln -sf ~/workspace/.files/config/zsh/.zshenv ~/.zshenv

[ -f "$HOME/.cargo/env" ] && . "$HOME/.cargo/env"

# Canonical single cache root (~/.cache/studio) + APFS CoW linking
_ZSHENV_SELF="${(%):-%N}"
if [ -n "$_ZSHENV_SELF" ]; then
  _ZSHENV_DIR="${_ZSHENV_SELF:A:h}"
else
  _ZSHENV_DIR="${${:-$HOME/.zshenv}:A:h}"
fi
[ -r "$_ZSHENV_DIR/cache-root.zsh" ] && source "$_ZSHENV_DIR/cache-root.zsh"
unset _ZSHENV_SELF _ZSHENV_DIR

# One AgentsView index for every shell caller (no second index in ~/.agentsview)
export AGENTSVIEW_DATA_DIR="${AGENTSVIEW_DATA_DIR:-$HOME/.local/state/agentsview}"

# Machine-local overrides (not version-controlled)
[ -f "$HOME/.zshenv.local" ] && source "$HOME/.zshenv.local"
