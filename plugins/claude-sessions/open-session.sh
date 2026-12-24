#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Runs Claude Code in a Konsole tab; when it exits, a shell stays open in the same folder.
#
#   open-session.sh --session [ID]   resume the session, or start a new one without an ID
#   open-session.sh                  command of the Konsole profile: takes the ID from runner.py
set -u

sid=""
if [ "${1:-}" = --session ]; then
    sid="${2:-}"
else
    pending="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/kandil-claude-sessions/pending"
    # Moved first, so that no other tab can take the same request. Without a request (the profile
    # was chosen by hand in Konsole) a new session starts.
    if mv "$pending" "$pending.$$" 2>/dev/null; then
        read -r sid <"$pending.$$" || true
        rm -f "$pending.$$"
    fi
fi

# The ID becomes part of a shell command below
uuid='^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
if [ -n "$sid" ] && ! [[ $sid =~ $uuid ]]; then
    echo "open-session.sh: invalid session ID" >&2
    exit 1
fi

# An interactive shell, so that PATH, aliases and functions are the ones used in the terminal
shell="${SHELL:-}"
case "${shell##*/}" in bash|zsh|fish) ;; *) shell="$(command -v bash)" ;; esac
exec "$shell" -i -c "claude${sid:+ --resume $sid}; exec '$shell' -i"
