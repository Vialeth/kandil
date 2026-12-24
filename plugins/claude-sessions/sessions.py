# SPDX-License-Identifier: GPL-3.0-or-later
"""Claude Code oturumlarının dizini ve araması (D-Bus'tan bağımsız bölüm).

Yalnızca Claude Code'un yerel dosyalarını okur: geçmiş (history.jsonl), oturum kayıtları
(projects/*/*.jsonl) ve açık oturumlar (sessions/*.json). Diske bir şey yazmaz, ağa çıkmaz.
"""
import glob
import json
import math
import mmap
import os
import re
import time
import unicodedata
from collections import namedtuple

HOME = os.path.expanduser("~")
CLAUDE_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
HERE = os.path.dirname(os.path.abspath(__file__))
KEYWORDS = ("cl", "claude")
UUID_RE = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")

DAY = 86400
REFRESH_INTERVAL = 5           # sn; art arda tuş vuruşlarında dosyalar yeniden denetlenmesin
FOLDER_INTERVAL = 60
FOLDER_DEPTH = 3               # ana klasörde git depolarının arandığı derinlik
FOLDER_SCAN_LIMIT = 3000
PROMPT_LIMIT = 4000            # mesaj başına aranan karakter

Match = namedtuple("Match", "id text icon category_relevance relevance subtext section")


# ── Çeviriler ────────────────────────────────────────────────────────
def resolve_language(codes):
    """Kandil'in dil ayarı, yoksa sistem dili."""
    names = []
    try:
        with open(os.path.join(CONFIG_HOME, "kandil", "config.json"), encoding="utf-8") as f:
            setting = json.load(f).get("language")
        if isinstance(setting, str) and setting != "system":
            names.append(setting)
    except (OSError, ValueError, AttributeError):
        pass
    names += os.environ.get("LANGUAGE", "").split(":")
    names += [os.environ.get(v, "") for v in ("LC_ALL", "LC_MESSAGES", "LANG")]
    for name in names:
        code = re.split(r"[.@]", name)[0]
        base = code.split("_")[0]
        if base in ("no", "nn"):
            base = "nb"
        for c in (code, base, {"pt": "pt_BR"}.get(base),
                  ("zh_TW" if code in ("zh_HK", "zh_MO") else "zh_CN") if base == "zh" else None):
            if c in codes:
                return c
    return "en"


def load_strings(directory=os.path.join(HERE, "i18n"), language=None):
    codes = {f[:-5] for f in os.listdir(directory) if f.endswith(".json")}
    strings = {}
    for code in ("en", language or resolve_language(codes)):
        with open(os.path.join(directory, code + ".json"), encoding="utf-8") as f:
            strings.update(json.load(f))
    return strings


# ── Metin ────────────────────────────────────────────────────────────
LETTERS = str.maketrans({"ı": "i", "ø": "o", "đ": "d", "ł": "l", "æ": "ae", "œ": "oe"})
# Sözcükleri boşlukla ayrılmayan yazılar; bunlarda sözcük içi eşleşme de aranır
UNSPACED_RE = re.compile("[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")


def normalize(s):
    """Harf büyüklüğünü, aksanları ve noktalamayı kaldırır. Sözcük başı araması
    (" söz" in metin) yapılabilmesi için sözcükler ve uçlar tek boşlukla çevrilir."""
    s = unicodedata.normalize("NFKD", s.casefold())
    s = "".join(c for c in s if not unicodedata.combining(c)).translate(LETTERS)
    return " " + " ".join(re.findall(r"[^\W_]+", s)) + " "


def term(word):
    return word if UNSPACED_RE.search(word) else " " + word


def stem(word):
    """Ek almış sözcükler için kaba kök: "sessions" → "sessi", "sayfasında" → "sayfasi"."""
    return word[:max(5, len(word) - 3)] if len(word) > 6 else word


def shorten(s, n):
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def tilde(path):
    return "~" + path[len(HOME):] if path == HOME or path.startswith(HOME + "/") else path


def snippet(text, terms):
    """Eşleşen ilk sözcüğün çevresinden kısa bir alıntı."""
    text = " ".join(text.split())
    if not text:
        return ""
    start = next((m.start() for m in re.finditer(r"\S+", text)
                  if any(t in normalize(m.group()) for t in terms)), 0)
    cut = max(0, start - 20)
    if cut:
        cut = text.find(" ", cut, start) + 1 or start
    return "“" + ("…" if cut else "") + shorten(text[cut:], 70) + "”"


# ── Oturum kayıtları ─────────────────────────────────────────────────
def last_record_value(data, kind, field):
    """Dosyadaki son `kind` türü kaydın `field` alanı. Kayıtlar yüzlerce MB olabildiği için
    satır satır çözülmez, sondan aranır."""
    i = data.rfind(b'"type":"' + kind + b'"')
    if i < 0:
        return ""
    start, end = data.rfind(b"\n", 0, i) + 1, data.find(b"\n", i)
    try:
        value = json.loads(data[start:end if end > 0 else len(data)]).get(field)
    except (ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def session_folder(data, project_dir, known=()):
    """`claude --resume` oturumu, bulunduğu klasörün proje dizininde arar. Oturum sırasında klasör
    değişmiş olabilir; kaydın durduğu dizinin adıyla eşleşen klasör bulunur."""
    def fits(path):
        return re.sub(r"[^A-Za-z0-9]", "-", path) == project_dir
    first, i = "", 0
    for _ in range(200):
        i = data.find(b'"cwd":"', i)
        if i < 0:
            break
        m = re.compile(rb'"(?:[^"\\]|\\.)*"').match(data, i + 6)
        i += 7
        try:
            path = json.loads(m.group()) if m else ""
        except ValueError:
            continue
        first = first or path
        if fits(path):
            return path
    return next((p for p in known if p and fits(p)), first)


def process_info(pid):
    """(durum, üst süreç, başlama anı) ya da None"""
    try:
        with open(f"/proc/{int(pid)}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return fields[0], int(fields[1]), fields[19]
    except (OSError, IndexError, ValueError, TypeError):
        return None


def live_sessions(claude_dir=None):
    """Çalışan etkileşimli oturumlar: oturum kimliği -> kayıt."""
    out = {}
    for path in glob.glob(os.path.join(claude_dir or CLAUDE_DIR, "sessions", "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                s = json.load(f)
            info = process_info(s["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        # Başlama anı, süreç numarası başka bir programa geçmiş eski kayıtları eler
        if info and s.get("sessionId") and s.get("kind") == "interactive" \
                and str(s.get("procStart", info[2])) == info[2]:
            out[s["sessionId"]] = dict(s, suspended=info[0] == "T")
    return out


def mount_points():
    """Dizinlere dokunmadan bağlama noktaları; yanıt vermeyen ağ sürücüleri taramayı kilitlemesin."""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
            return {re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), line.split()[4]) for line in f}
    except OSError:
        return set()


def xdg_folders():
    try:
        with open(os.path.join(CONFIG_HOME, "user-dirs.dirs"), encoding="utf-8") as f:
            found = re.findall(r'^XDG_\w+="(.*)"', f.read(), re.M)
    except OSError:
        return set()
    return {os.path.normpath(p.replace("$HOME", HOME)) for p in found}


def scan_folders(home=None):
    """Ana klasördeki klasörler ve birkaç düzey içerideki git depoları: yol -> depo mu."""
    home = home or HOME
    mounts, standard = mount_points(), xdg_folders()       # standart klasörler listelenmez, içleri taranır
    out, queue, visited = {}, [(home, 1)], 0
    while queue and visited < FOLDER_SCAN_LIMIT:
        folder, depth = queue.pop(0)
        visited += 1
        try:
            entries = [e for e in os.scandir(folder)
                       if e.name[0] != "." and e.name != "node_modules" and e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        for e in entries:
            if e.path in mounts:
                continue
            repo = os.path.exists(os.path.join(e.path, ".git"))
            if repo or (depth == 1 and e.path not in standard):
                out[e.path] = repo
            if not repo and depth < FOLDER_DEPTH:
                queue.append((e.path, depth + 1))
    return out


class Index:
    def __init__(self, claude_dir=None, home=None):
        self.claude_dir = claude_dir or CLAUDE_DIR
        self.home = home or HOME
        self.sessions = {}        # kimlik -> {title, folder, time, size}
        self.prompts = {}         # kimlik -> [(ham, sadeleştirilmiş)]
        self.projects = {}        # klasör -> son kullanım
        self._history_offset = 0
        self._refreshed = self._scanned = -math.inf
        self._folders = {}

    def refresh(self, force=False):
        now = time.monotonic()
        if force or now - self._refreshed >= REFRESH_INTERVAL:
            self._read_history()
            self._read_transcripts()
            self._refreshed = time.monotonic()

    def _read_history(self):
        path = os.path.join(self.claude_dir, "history.jsonl")
        try:
            if os.path.getsize(path) < self._history_offset:      # dosya baştan yazılmış
                self._history_offset, self.prompts = 0, {}
            with open(path, "rb") as f:
                f.seek(self._history_offset)
                for line in f:
                    if not line.endswith(b"\n"):
                        break                                     # yarım satır sonraki turda okunur
                    self._history_offset += len(line)
                    self._add_history(line)
        except OSError:
            pass

    def _add_history(self, line):
        try:
            entry = json.loads(line)
            text, folder = entry.get("display") or "", entry.get("project") or ""
            used = float(entry.get("timestamp") or 0) / 1000
            if folder:
                self.projects[folder] = max(self.projects.get(folder, 0), used)
            if text and not text.startswith("/"):
                text = text[:PROMPT_LIMIT]
                self.prompts.setdefault(entry.get("sessionId"), []).append((text, normalize(text)))
        except (ValueError, TypeError, AttributeError):
            pass                                                  # bozuk satır diğerlerini engellemesin

    def _read_transcripts(self):
        seen = set()
        for path in glob.glob(os.path.join(self.claude_dir, "projects", "*", "*.jsonl")):
            sid = os.path.basename(path)[:-6]
            if not UUID_RE.fullmatch(sid):
                continue
            try:
                st = os.stat(path)
                known = self.sessions.get(sid)
                if st.st_size and not (known and known["size"] == st.st_size):
                    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                        self.sessions[sid] = {
                            "title": last_record_value(data, b"custom-title", "customTitle")
                            or last_record_value(data, b"ai-title", "aiTitle"),
                            "folder": known["folder"] if known else session_folder(
                                data, os.path.basename(os.path.dirname(path)), self.projects),
                            "time": st.st_mtime, "size": st.st_size}
            except (OSError, ValueError):
                continue
            seen.add(sid)
        for sid in set(self.sessions) - seen:
            del self.sessions[sid]

    def title(self, sid, fallback=""):
        session, prompts = self.sessions.get(sid), self.prompts.get(sid)
        return shorten((session and session["title"]) or (prompts and prompts[0][0]) or fallback, 90)

    def folders(self):
        """Klasör -> (son kullanım ya da 0, git deposu mu)"""
        if time.monotonic() - self._scanned >= FOLDER_INTERVAL:
            self._folders = scan_folders(self.home)
            self._scanned = time.monotonic()
        out = {p: (0, repo) for p, repo in self._folders.items()}
        for p, used in self.projects.items():
            if p != self.home and os.path.isdir(p):
                out[p] = (used, self._folders.get(p, False))
        return out


# ── Arama ────────────────────────────────────────────────────────────
class Search:
    """Bir sorgunun sonuçları. `prefixed`: sorgunun "cl"/"claude" anahtar kelimesiyle başlayan
    sorguları mı (tüm oturumlar) yoksa genel aramayı mı (yalnızca belirgin eşleşmeler) yanıtladığı."""

    def __init__(self, index, strings):
        self.index = index
        self.strings = strings

    def t(self, key, *args):
        s = self.strings.get(key, key)
        for i, a in enumerate(args, 1):
            s = s.replace(f"%{i}", str(a))
        return s

    def ago(self, when, now):
        d = max(0, now - when)
        if d < 3600:
            return self.t("time.minutes", max(1, int(d // 60)))
        if d < DAY:
            return self.t("time.hours", int(d // 3600))
        if d < 7 * DAY:
            return self.t("time.days", int(d // DAY))
        return time.strftime("%x", time.localtime(when))

    def run(self, query, prefixed, live=None, now=None):
        words = normalize(query).split()
        if (bool(words) and words[0] in KEYWORDS) != prefixed:
            return []
        if prefixed:
            words = words[1:]
        elif len("".join(words)) < (2 if any(map(UNSPACED_RE.search, words)) else 3):
            return []
        now = time.time() if now is None else now
        live = live_sessions(self.index.claude_dir) if live is None else live
        self.index.refresh()
        return (self._live(words, prefixed, live, now) + self._past(words, prefixed, live, now)
                + self._folders(words, prefixed, now))

    @staticmethod
    def _recency(when, now):
        return 0.2 * math.exp(-max(0, now - when) / (7 * DAY))

    def _live(self, words, prefixed, live, now):
        out, terms = [], [term(w) for w in words]
        for sid, s in live.items():
            name = s.get("name") or ""
            title = shorten(name, 90) if name and s.get("nameSource") == "user" else self.index.title(sid, name)
            where = tilde(s.get("cwd") or "")
            in_title = has_all(terms, normalize(title + " " + where))
            if not in_title and not any(has_all(terms, p) for _, p in self.index.prompts.get(sid, [])):
                continue
            status = "suspended" if s.get("suspended") else s.get("status")
            status = self.t(f"status.{status}") if f"status.{status}" in self.strings else ""
            used = (s.get("promptedAt") or s.get("startedAt") or 0) / 1000
            out.append(Match(f"live:{sid}", title or self.t("session.untitled"), "utilities-terminal",
                             100 if prefixed or len(words) > 1 else 70,
                             (0.8 if in_title else 0.6) + self._recency(used, now),
                             join(where, status), self.t("section.open")))
        return out

    def _past(self, words, prefixed, live, now):
        index, terms, stems = self.index, [term(w) for w in words], [term(stem(w)) for w in words]
        content = prefixed or len("".join(words)) >= 4
        found, partial = [], []
        for sid, s in index.sessions.items():
            if sid in live or not os.path.isdir(s["folder"]):
                continue
            title, prompts, quote = index.title(sid), index.prompts.get(sid, []), ""
            in_title, where = normalize(title), tilde(s["folder"])
            if has_all(terms, in_title):
                score = 0.75
            elif has_all(terms, in_title + normalize(where)):
                score = 0.55
            elif not content:
                continue
            else:
                score, quote = self._score_content(terms, stems, in_title, prompts)
            row = (sid, title, where, s["time"])
            if score:
                found.append((score + self._recency(s["time"], now), *row, quote))
            # Genel aramayı doldurmasın: kısmi eşleşme orada en az üç sözcükle aranır
            elif len(words) >= (2 if prefixed else 3):
                score, quote = self._score_partial(stems, in_title, prompts)
                if score:
                    partial.append((score + self._recency(s["time"], now), *row, quote))
        out = []
        for score, sid, title, where, used, quote in sorted(found or partial, reverse=True)[:12 if prefixed else 5]:
            out.append(Match(f"past:{sid}", title or self.t("session.untitled"), "view-history",
                             90 if prefixed else 50 if score >= 0.55 else 10, min(1.0, score),
                             join(self.ago(used, now), where, quote), self.t("section.resume")))
        return out

    @staticmethod
    def _score_content(terms, stems, in_title, prompts):
        for score, wanted in ((0.45, terms), (0.3, stems)):
            hit = next((raw for raw, p in reversed(prompts) if has_all(wanted, p)), None)
            if hit is not None:
                return score, snippet(hit, stems)
        # Sözcükler başlığa ve ayrı mesajlara dağılmış
        if len(stems) > 1 and has_all(stems, in_title + "".join(p for _, p in prompts)):
            return 0.2, snippet(closest(stems, prompts)[0], stems)
        return 0, ""

    @staticmethod
    def _score_partial(stems, in_title, prompts):
        """Hiçbir oturum tüm sözcükleri içermiyorsa en çok bir eksikle eşleşenler."""
        best = closest(stems, prompts)
        titled = sum(s in in_title for s in stems)
        total = sum(s in in_title or s in best[1] for s in stems)
        if total < len(stems) - 1:
            return 0, ""
        return 0.6 * (total + titled) / (2 * len(stems)), snippet(best[0], stems) if titled < total else ""

    def _folders(self, words, prefixed, now):
        rows, terms = [], [term(w) for w in words]
        for path, (used, repo) in self.index.folders().items():
            name = normalize(os.path.basename(path))
            if not (prefixed or used or repo) or \
                    not has_all(terms, name + normalize(tilde(path)) if prefixed else name):
                continue
            score = (0.7 if name.split() == words else 0.5) + (0.1 if used else 0) + self._recency(used, now)
            rows.append((score, used, path))
        return [Match(f"folder:{path}", os.path.basename(path), "folder-open", 80 if prefixed else 30, score,
                      join(tilde(path), self.ago(used, now) if used else ""), self.t("section.new"))
                for score, used, path in sorted(rows, reverse=True)[:8 if prefixed else 4]]


def has_all(terms, text):
    return all(t in text for t in terms)


def closest(terms, prompts):
    """Sözcüklerin en çoğunu içeren mesaj."""
    return max(prompts, key=lambda p: sum(t in p[1] for t in terms), default=("", ""))


def join(*parts):
    return " · ".join(p for p in parts if p)
