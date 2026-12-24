#!/usr/bin/env bash
# Claude Code sessions, an optional plugin for Kandil and KRunner — https://github.com/Vialeth/kandil
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Running it again updates an existing installation. Kandil's installer runs this script when it
# is started with --claude-sessions, or when the plugin is already installed.
#   --no-restart   Do not restart Kandil (Kandil's installer does it itself)
set -euo pipefail

SERVICE="io.github.vialeth.Kandil.ClaudeSessions"
ID="kandil-claude-sessions"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
APP_DIR="$DATA_HOME/$ID"
RUNNER_DIR="$DATA_HOME/krunner/dbusplugins"
UNIT_DIR="$CONFIG_HOME/systemd/user"
# Plasma's own list, used when the order of the plugins was never changed
DEFAULT_FAVORITES="krunner_sessions,krunner_powerdevil,krunner_services,krunner_systemsettings"

RESTART=1
case "${1:-}" in
    "") ;;
    --no-restart) RESTART=0 ;;
    *) echo "Usage: install.sh [--no-restart]" >&2; exit 1 ;;
esac

case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in tr*) TR=1 ;; *) TR=0 ;; esac
t() { if [ "$TR" = 1 ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
ok()  { printf '  ✓ %s\n' "$*"; }
die() { printf '✗ %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "$(t "Do not run as root." "root olarak çalıştırmayın.")"
python3 -I -c 'import dbus, gi' 2>/dev/null || die "$(t \
    "The Python modules dbus and gi are required. Packages:" "Python'un dbus ve gi modülleri gerekli. Paketler:")
    Fedora:        python3-dbus python3-gobject-base
    Arch Linux:    python-dbus python-gobject
    openSUSE:      python3-dbus-python python3-gobject
    Debian/Ubuntu: python3-dbus python3-gi"
for c in konsole kreadconfig6 kwriteconfig6 systemctl; do
    command -v "$c" >/dev/null || die "$(t "$c is required." "$c gerekli.")"
done

mkdir -p "$APP_DIR" "$RUNNER_DIR" "$UNIT_DIR" "$DATA_HOME/konsole"
rm -rf "$APP_DIR/i18n" "$APP_DIR/__pycache__"
cp "$SRC/sessions.py" "$APP_DIR/"
install -m 755 "$SRC/runner.py" "$SRC/open-session.sh" "$SRC/uninstall.sh" "$APP_DIR/"
cp -r "$SRC/i18n" "$APP_DIR/"
ok "$APP_DIR"

# Two plugins of one program: the results of the "cl" keyword are listed before the applications,
# the matches of other searches after them. KRunner orders plugins, not single results.
runner_entry() {
    cat <<EOF
[Desktop Entry]
Type=Service
Icon=utilities-terminal
X-KDE-ServiceTypes=Plasma/Runner
X-KDE-PluginInfo-Name=$1
X-KDE-PluginInfo-License=GPL-3.0-or-later
X-KDE-PluginInfo-EnabledByDefault=true
X-Plasma-API=DBus
X-Plasma-DBusRunner-Service=$SERVICE
X-Plasma-DBusRunner-Path=$2
X-Plasma-Request-Actions-Once=true
X-Plasma-Runner-Min-Letter-Count=2
EOF
    python3 -I - "$APP_DIR/i18n" "$3" <<'PY'
import json, os, sys
directory, name_key = sys.argv[1:]
for f in sorted(os.listdir(directory), key=lambda f: (f != "en.json", f)):
    with open(os.path.join(directory, f), encoding="utf-8") as fh:
        strings = json.load(fh)
    suffix = "" if f == "en.json" else f"[{f[:-5]}]"
    print(f"Name{suffix}={strings[name_key]}")
    print(f"Comment{suffix}={strings['plugin.comment']}")
PY
}
runner_entry "$ID" /prefixed plugin.name > "$RUNNER_DIR/$ID.desktop"
runner_entry "$ID-general" /general plugin.nameGeneral > "$RUNNER_DIR/$ID-general.desktop"
ok "$RUNNER_DIR/$ID.desktop"

cat > "$DATA_HOME/konsole/KandilClaudeSession.profile" <<EOF
[General]
Name=Kandil Claude Session
Parent=FALLBACK/
Command=$APP_DIR/open-session.sh
EOF
ok "$DATA_HOME/konsole/KandilClaudeSession.profile"

cat > "$UNIT_DIR/$ID.service" <<EOF
[Unit]
Description=Claude Code sessions for Kandil and KRunner
Documentation=https://github.com/Vialeth/kandil
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=dbus
BusName=$SERVICE
ExecStart=/usr/bin/env python3 -I $APP_DIR/runner.py
Restart=on-failure
RestartSec=2

[Install]
WantedBy=graphical-session.target
EOF
systemctl --user daemon-reload
systemctl --user enable "$ID.service" >/dev/null 2>&1
systemctl --user restart "$ID.service" >/dev/null 2>&1 \
    || die "$(t "The service could not be started. See: journalctl --user -u $ID" \
                "Servis başlatılamadı. Bakınız: journalctl --user -u $ID")"
ok "$ID.service"

favorites="$(kreadconfig6 --file krunnerrc --group Plugins --group Favorites --key plugins)"
[ -n "$favorites" ] || favorites="$DEFAULT_FAVORITES"
if [[ ",$favorites," != *",$ID,"* ]]; then
    kwriteconfig6 --file krunnerrc --group Plugins --group Favorites --key plugins "$ID,$favorites"
fi
ok "$(t "Listed first in the plugin order (krunnerrc)" "Eklenti sıralamasında başa alındı (krunnerrc)")"

# KRunner plugins and their order are read at startup
[ "$RESTART" = 0 ] || systemctl --user try-restart kandil.service >/dev/null 2>&1 || true
printf '\n  %s\n' "$(t "Type cl in Kandil to list the sessions. Konsole windows that are already open cannot open sessions in a tab until Konsole is restarted; a new window is used instead." \
                       "Oturumları listelemek için Kandil'de cl yazın. Şu an açık olan Konsole pencereleri yeniden başlatılana kadar oturumları sekmede açamaz; bunun yerine yeni pencere kullanılır.")"
