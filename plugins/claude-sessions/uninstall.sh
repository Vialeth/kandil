#!/usr/bin/env bash
# Removes the Claude Code sessions plugin — https://github.com/Vialeth/kandil
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Claude Code's own files, including the sessions, are never changed.
#   --no-restart   Do not restart Kandil
set -euo pipefail

ID="kandil-claude-sessions"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
DEFAULT_FAVORITES="krunner_sessions,krunner_powerdevil,krunner_services,krunner_systemsettings"

systemctl --user disable --now "$ID.service" >/dev/null 2>&1 || true
for f in "$CONFIG_HOME/systemd/user/$ID.service" \
         "$DATA_HOME/krunner/dbusplugins/$ID.desktop" \
         "$DATA_HOME/krunner/dbusplugins/$ID-general.desktop" \
         "$DATA_HOME/konsole/KandilClaudeSession.profile" \
         "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/$ID" \
         "$DATA_HOME/$ID"; do
    if [ -e "$f" ]; then rm -rf -- "$f"; printf '  ✓ %s\n' "$f"; fi
done
systemctl --user daemon-reload >/dev/null 2>&1 || true

# Take the plugin out of the order; without other changes, go back to Plasma's own list
if command -v kwriteconfig6 >/dev/null; then
    favorites="$(kreadconfig6 --file krunnerrc --group Plugins --group Favorites --key plugins)"
    if [[ ",$favorites," == *",$ID,"* ]]; then
        rest=",$favorites,"; rest="${rest//,$ID,/,}"; rest="${rest#,}"; rest="${rest%,}"
        if [ -z "$rest" ] || [ "$rest" = "$DEFAULT_FAVORITES" ]; then
            kwriteconfig6 --file krunnerrc --group Plugins --group Favorites --key plugins --delete
        else
            kwriteconfig6 --file krunnerrc --group Plugins --group Favorites --key plugins "$rest"
        fi
        printf '  ✓ krunnerrc\n'
    fi
fi
[ "${1:-}" = --no-restart ] || systemctl --user try-restart kandil.service >/dev/null 2>&1 || true
