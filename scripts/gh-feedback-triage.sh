#!/bin/sh
# Hermes cron --no-agent, local delivery. The watcher's SLA batch owns phone delivery.
set -eu
exec "$HOME/.local/bin/gh-feedback-watch" triage "$@"
