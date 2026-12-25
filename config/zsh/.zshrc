# ASCII BOAT SHELL INTEGRATION START boat
case ":$PATH:" in
  *":/Users/kvn/.ascii/bin:"*) ;;
  *) PATH="/Users/kvn/.ascii/bin:$PATH" ;;
esac
export PATH
# ASCII BOAT SHELL INTEGRATION END boat

# Enable Powerlevel10k instant prompt (must stay at top before any console output)
# Agent/background shells get zsh -i without a terminal: skip prompt, line editor and plugins.
if [[ -t 0 && -t 1 ]]; then ZSH_TTY=1; else ZSH_TTY=0; fi
if (( ZSH_TTY )) && [[ -r "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh" ]]; then
  source "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh"
fi

# ==============================================================================
# ZSH CONFIGURATION - MODULAR STRUCTURE
# ==============================================================================
#
# This configuration is organized into modular files for better maintainability.
# Each section is stored in a separate file and sourced below.
#
# ORGANIZATION HIERARCHY:
# ┌─────────────────────────────────────────────────────────────────┐
# │ 1. ENVIRONMENT VARIABLES & PATH          → env.zsh              │
# │    (Most frequently modified - easy access at top)              │
# ├─────────────────────────────────────────────────────────────────┤
# │ 2. OH-MY-ZSH CORE CONFIGURATION          → oh-my-zsh.zsh        │
# │    (Framework initialization - must run early)                  │
# ├─────────────────────────────────────────────────────────────────┤
# │ 3. SHELL BEHAVIOR & OPTIONS              → shell-behavior.zsh   │
# │    (Interactive shell settings)                                 │
# ├─────────────────────────────────────────────────────────────────┤
# │ 4. KEYBINDINGS                           → keybindings.zsh      │
# │    (User interaction - frequently referenced)                   │
# ├─────────────────────────────────────────────────────────────────┤
# │ 5. ALIASES                               → aliases.zsh          │
# │    (Command shortcuts - frequently modified)                    │
# ├─────────────────────────────────────────────────────────────────┤
# │ 6. FUNCTIONS                             → functions.zsh        │
# │    (Custom shell functions)                                     │
# ├─────────────────────────────────────────────────────────────────┤
# │ 7. EXTERNAL INTEGRATIONS                 → external.zsh         │
# │    (Third-party tools: nvm, z, brew, cargo)                     │
# ├─────────────────────────────────────────────────────────────────┤
# │ 8. STARTUP PROGRAMS                      → startup.zsh          │
# │    (Visual programs - run last to avoid blocking)               │
# └─────────────────────────────────────────────────────────────────┘
#
# USAGE:
# - Edit individual files in config/zsh/ to modify specific sections
# - Changes take effect after running: source ~/.zshrc
# - Or use the alias: reloadzsh
#
# SYMLINK SETUP:
# Create a symlink from your home directory to this file:
#   ln -sf ~/path/to/.files/config/zsh/.zshrc ~/.zshrc
#
# ==============================================================================

# Get the directory where this .zshrc file is located
# Uses zsh-native :A modifier to resolve symlinks (cross-platform, works on macOS and Linux)
ZSHRC_DIR="${${:-$HOME/.zshrc}:A:h}"

# Source modular configuration files in dependency order
source "$ZSHRC_DIR/env.zsh"             # 1. Environment variables & PATH
(( ZSH_TTY )) && source "$ZSHRC_DIR/oh-my-zsh.zsh"       # 2. Oh-My-Zsh framework
(( ZSH_TTY )) && source "$ZSHRC_DIR/shell-behavior.zsh"  # 3. Shell behavior & prompt
(( ZSH_TTY )) && source "$ZSHRC_DIR/keybindings.zsh"     # 4. Key mappings
source "$ZSHRC_DIR/aliases.zsh"         # 5. Command aliases
source "$ZSHRC_DIR/functions.zsh"       # 6. Custom functions
(( ZSH_TTY )) && source "$ZSHRC_DIR/external.zsh"        # 7. External tool integrations
(( ZSH_TTY )) && source "$ZSHRC_DIR/startup.zsh"         # 8. Startup programs (last)

# ==============================================================================
# LOCAL OVERRIDES (OPTIONAL)
# ==============================================================================
# For machine-specific configuration that shouldn't be version-controlled,
# create a ~/.zshrc.local file with your custom settings
[ -f ~/.zshrc.local ] && source ~/.zshrc.local

# To customize prompt, run `p10k configure` or edit ~/.p10k.zsh.
(( ZSH_TTY )) && [[ -f ~/.p10k.zsh ]] && source ~/.p10k.zsh

[ -f "$HOME/.local/bin/env" ] && . "$HOME/.local/bin/env"

# kimi-code
export PATH="$HOME/.kimi-code/bin:$PATH"


# bun completions
[ -s "$HOME/.bun/_bun" ] && source "$HOME/.bun/_bun"

# >>> Codex installer >>>
export PATH="$HOME/.local/bin:$PATH"
# <<< Codex installer <<<

# >>> grok installer >>>
export PATH="$HOME/.grok/bin:$PATH"
fpath=(~/.grok/completions/zsh $fpath)
autoload -Uz compinit && compinit -C
# <<< grok installer <<<

# Added by cua-driver-rs installer — see https://github.com/trycua/cua
export PATH="$HOME/.local/bin:$PATH"

export PATH="$PATH:$HOME/.maestro/bin"

# Empryo
export PATH="$HOME/.empryo/bin:$PATH"

# Added by Actual Computer installer
export PATH="$HOME/.actual/bin:$PATH"

# bun
export BUN_INSTALL="$HOME/.bun"
export PATH="$BUN_INSTALL/bin:$PATH"

# ASCII BOAT SHELL INTEGRATION START boat
boat() {
  current_file=$(mktemp)
  convo_file=$(mktemp)
  old_current_file=${BOAT_CURRENT_ID_FILE-}
  old_convo_file=${BOAT_CURRENT_CONVO_FILE-}
  export BOAT_CURRENT_ID_FILE="$current_file"
  export BOAT_CURRENT_CONVO_FILE="$convo_file"
  command "/Users/kvn/.ascii/bin/boat" "$@"
  boat_status=$?
  if [ "$boat_status" -eq 0 ]; then
    case "${1:-}" in
      new|start|fork)
        if [ -s "$current_file" ]; then
          current_id=$(tr -d '[:space:]' < "$current_file")
          if [ -n "$current_id" ]; then export BOAT_CURRENT_ID="$current_id"; fi
        fi
        ;;
    esac
    case "${1:-}" in
      prompt)
        if [ -s "$convo_file" ]; then
          IFS= read -r current_convo < "$convo_file" || current_convo=""
          if [ -n "$current_convo" ]; then export BOAT_CURRENT_CONVO="$current_convo"; fi
        fi
        ;;
    esac
  fi
  if [ -n "$old_current_file" ]; then export BOAT_CURRENT_ID_FILE="$old_current_file"; else unset BOAT_CURRENT_ID_FILE; fi
  if [ -n "$old_convo_file" ]; then export BOAT_CURRENT_CONVO_FILE="$old_convo_file"; else unset BOAT_CURRENT_CONVO_FILE; fi
  rm -f "$current_file" "$convo_file"
  return "$boat_status"
}
# ASCII BOAT SHELL INTEGRATION END boat
