# shellcheck shell=bash
# Source this file to export the local config (the shell twin of scripts/private_overlay.py).
#
# File lookup, first that applies: $DOTFILES_LOCAL_ENV (used even if missing),
# <repo>/.env.local, the legacy ~/.config/dotfiles/private.env. A key that is already set
# in the environment is never overridden. The file is read as data, line by line
# (KEY=value; # comments; legacy `export ` prefixes and matching quotes are accepted), never
# executed. Works in bash and zsh. Sets DOTFILES_LOCAL_ENV_FILE to the file it read ("" if none).
#
#   . "$repo/scripts/lib/local-env.sh"
#   : "${DESKTOP_TAILNET_IP:?set DESKTOP_TAILNET_IP in $DOTFILES_LOCAL_ENV_FILE (see .env.example)}"

_local_env_repo=${BASH_SOURCE[0]:-${(%):-%x}}
_local_env_repo=$(cd "$(dirname "$_local_env_repo")/../.." && pwd)

if [ -n "${DOTFILES_LOCAL_ENV:-}" ]; then
  DOTFILES_LOCAL_ENV_FILE=$DOTFILES_LOCAL_ENV
elif [ -e "$_local_env_repo/.env.local" ]; then
  DOTFILES_LOCAL_ENV_FILE=$_local_env_repo/.env.local
elif [ -e "$HOME/.config/dotfiles/private.env" ]; then
  DOTFILES_LOCAL_ENV_FILE=$HOME/.config/dotfiles/private.env
else
  DOTFILES_LOCAL_ENV_FILE=
fi

if [ -n "$DOTFILES_LOCAL_ENV_FILE" ] && [ -r "$DOTFILES_LOCAL_ENV_FILE" ]; then
  while IFS= read -r _local_env_line || [ -n "$_local_env_line" ]; do
    _local_env_line=${_local_env_line#"${_local_env_line%%[![:space:]]*}"}
    case $_local_env_line in ''|'#'*) continue ;; 'export '*) _local_env_line=${_local_env_line#export } ;; esac
    _local_env_key=${_local_env_line%%=*}
    _local_env_val=${_local_env_line#*=}
    case $_local_env_key in ''|[!A-Za-z_]*|*[!A-Za-z0-9_]*) continue ;; esac
    [ "$_local_env_key" = "$_local_env_line" ] && continue
    case $_local_env_val in \"*\"|\'*\') _local_env_val=${_local_env_val:1:${#_local_env_val}-2} ;; esac
    eval "[ -n \"\${$_local_env_key+x}\" ]" && continue
    export "$_local_env_key=$_local_env_val"
  done < "$DOTFILES_LOCAL_ENV_FILE"
fi
unset _local_env_repo _local_env_line _local_env_key _local_env_val
