#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Claude Code oturumları için KRunner D-Bus eklentisi.

Açık oturumun Konsole sekmesine geçer, eski oturumu kendi klasöründe sürdürür, klasörde yeni
oturum başlatır. Arama sessions.py'dedir. Aynı süreç iki eklenti sunar:
  /prefixed  "cl …" sorguları; krunnerrc'de favori olduğu için uygulamaların önünde listelenir
  /general   diğer sorgular; olağan sıralamayla uygulamaların altında kalır
"""
import locale
import os
import re
import subprocess
import sys

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)              # python3 -I betiğin klasörünü yola eklemez
import sessions                       # noqa: E402

SERVICE = "io.github.vialeth.Kandil.ClaudeSessions"
RUNNER = "org.kde.krunner1"
PROFILE = "Kandil Claude Session"
RUNTIME_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}",
                           "kandil-claude-sessions")
OPEN_SCRIPT = os.path.join(HERE, "open-session.sh")


def log(*args):
    print(*args, file=sys.stderr, flush=True)


class Terminal:
    """Konsole pencereleri ve sekmeleri."""

    def __init__(self, bus):
        self.bus = bus
        self.token = ""               # başlatıcının verdiği Wayland etkinleştirme anahtarı

    def _get(self, service, path, interface):
        return dbus.Interface(self.bus.get_object(service, path), interface)

    def windows(self):
        for name in map(str, self.bus.list_names()):
            if name.startswith("org.kde.konsole-"):
                xml = str(self._get(name, "/Windows", "org.freedesktop.DBus.Introspectable").Introspect())
                for n in re.findall(r'<node name="(\d+)"', xml):
                    yield name, self._get(name, f"/Windows/{n}", "org.kde.konsole.Window")

    def show(self, pid):
        """Sürecin çalıştığı sekmeyi öne getirir; sekme bulunamazsa False döner."""
        tabs = {}
        for name, window in self.windows():
            for n in window.sessionList():
                shell = int(self._get(name, f"/Sessions/{n}", "org.kde.konsole.Session").processId())
                tabs[shell] = (name, window, int(n))
        # En yakın üst süreç: Konsole başka bir sekmeden başlatılmışsa dıştaki sekme seçilmesin
        while pid > 1 and pid not in tabs:
            info = sessions.process_info(pid)
            pid = info[1] if info else 0
        if pid not in tabs:
            return False
        name, window, n = tabs[pid]
        window.setCurrentSession(n)
        GLib.timeout_add(120, self._raise, name, n)
        return True

    def _raise(self, name, n):
        """Wayland'de başka bir uygulamanın penceresini yalnızca KWin öne getirebilir."""
        try:
            title = str(self._get(name, f"/Sessions/{n}", "org.kde.konsole.Session").title(1))
            pid = int(name.rsplit("-", 1)[1])
            info = self._get("org.kde.KWin", "/KWin", "org.kde.KWin")
            kwin = self._get("org.kde.KWin", "/WindowsRunner", RUNNER)
            # Kimlik "<eylem>_<pencere>" biçimindedir; 0 pencereyi etkinleştirir
            found = [m for m in kwin.Match("konsole") if str(m[0]).startswith("0_")
                     and int(info.getWindowInfo(str(m[0])[2:]).get("pid", 0)) == pid]
            # Aynı süreçte birden çok pencere varsa başlığı sekmeninkiyle başlayan seçilir
            found.sort(key=lambda m: not (title and str(m[1]).startswith(title)))
            if found:
                kwin.Run(found[0][0], "")
        except (dbus.DBusException, ValueError) as e:
            log("could not raise the window:", e)
        return False

    def open(self, folder, sid=""):
        """Var olan pencerede sekme açar. Profili tanımayan (kurulumdan önce başlamış) ya da hiç
        açık olmayan Konsole'da yeni pencere açılır."""
        os.makedirs(RUNTIME_DIR, mode=0o700, exist_ok=True)
        pending = os.path.join(RUNTIME_DIR, "pending")
        for name, window in self.windows():
            if PROFILE not in map(str, window.profileList()):
                continue
            # Konsole dışarıdan komut çalıştırmaya izin vermez; oturum kimliğini profilin
            # komutu olan open-session.sh bu dosyadan alır
            with open(pending, "w", encoding="utf-8") as f:
                f.write(sid + "\n")
            n = int(window.newSession(PROFILE, folder))
            if n > 0:
                window.setCurrentSession(n)
                GLib.timeout_add(250, self._raise, name, n)
                return
            os.unlink(pending)
        env = dict(os.environ)
        if self.token:
            env["XDG_ACTIVATION_TOKEN"] = self.token
        # Ayrı scope: servis yeniden başlayınca açtığı terminal kapanmasın
        subprocess.Popen(["systemd-run", "--user", "--scope", "--collect", "--quiet", "--slice=app.slice", "--",
                          "konsole", "--workdir", folder, "-e", OPEN_SCRIPT, "--session", sid],
                         env=env, start_new_session=True)


class Runner(dbus.service.Object):
    def __init__(self, name, path, prefixed, search, terminal):
        super().__init__(name, path)
        self.prefixed, self.search, self.terminal = prefixed, search, terminal

    @dbus.service.method(RUNNER, in_signature="s", out_signature="a(sssida{sv})")
    def Match(self, query):
        try:
            found = self.search.run(str(query), self.prefixed)
        except Exception as e:        # başlatıcı etkilenmesin, hata günlükte görünsün
            log("search failed:", repr(e))
            found = []
        return dbus.Array([(m.id, m.text, m.icon, m.category_relevance, min(1.0, m.relevance),
                            dbus.Dictionary({"subtext": m.subtext, "category": m.section}, signature="sv"))
                           for m in found], signature="(sssida{sv})")

    @dbus.service.method(RUNNER, out_signature="a(sss)")
    def Actions(self):
        return dbus.Array([], signature="(sss)")

    @dbus.service.method(RUNNER, in_signature="s")
    def SetActivationToken(self, token):
        self.terminal.token = str(token)

    @dbus.service.method(RUNNER, in_signature="ss")
    def Run(self, match_id, _action):
        kind, _, value = str(match_id).partition(":")
        try:
            if kind == "folder":
                self.terminal.open(value)
                return
            # Liste gösterildikten sonra oturum açılmış ya da kapanmış olabilir
            live = sessions.live_sessions().get(value)
            if live:
                if not self.terminal.show(int(live["pid"])):
                    self.notify(self.search.t("error.tab"))
                return
            self.search.index.refresh()
            self.terminal.open(self.search.index.sessions[value]["folder"], value)
        except Exception as e:
            log("could not open", match_id, repr(e))
            self.notify(self.search.t("error.open", e))
        finally:
            self.terminal.token = ""

    def notify(self, text):
        try:
            subprocess.Popen(["notify-send", "-a", "Kandil", "-i", "utilities-terminal",
                              self.search.t("plugin.name"), text])
        except OSError:
            log(text)


def main():
    try:
        locale.setlocale(locale.LC_TIME, "")
    except locale.Error:
        pass
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    name = dbus.service.BusName(SERVICE, bus, do_not_queue=True)
    index = sessions.Index()
    index.refresh()
    search, terminal = sessions.Search(index, sessions.load_strings()), Terminal(bus)
    runners = [Runner(name, "/prefixed", True, search, terminal),
               Runner(name, "/general", False, search, terminal)]
    log("ready:", len(index.sessions), "sessions,", len(runners), "runners")
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
