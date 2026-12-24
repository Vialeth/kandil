import importlib.util
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "claude-sessions"
SPEC = importlib.util.spec_from_file_location("claude_sessions_under_test", PLUGIN / "sessions.py")
sessions = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sessions)

A, B, C = (f"{n * 8}-0000-4000-8000-000000000000" for n in "abc")


class PluginTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name) / "home"
        self.claude = self.home / ".claude"
        self.claude.mkdir(parents=True)
        for name, value in (("HOME", str(self.home)), ("CONFIG_HOME", str(self.home / ".config"))):
            patcher = patch.object(sessions, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.index = sessions.Index(str(self.claude), str(self.home))
        self.search = sessions.Search(self.index, sessions.load_strings(language="en"))

    def add_session(self, sid, folder, title="", prompts=(), age=0, kind="ai-title", cwds=None):
        folder = self.home / folder
        folder.mkdir(parents=True, exist_ok=True)
        project = self.claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(folder))
        project.mkdir(parents=True, exist_ok=True)
        records = [{"type": "user", "cwd": str(c)} for c in (cwds or [folder])]
        if title:
            field = {"ai-title": "aiTitle", "custom-title": "customTitle"}[kind]
            records.append({"type": kind, field: title, "sessionId": sid})
        path = project / f"{sid}.jsonl"
        with open(path, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in records)
        when = time.time() - age
        os.utime(path, (when, when))
        with open(self.claude / "history.jsonl", "a", encoding="utf-8") as f:
            for p in prompts:
                f.write(json.dumps({"display": p, "project": str(folder), "sessionId": sid,
                                    "timestamp": when * 1000}) + "\n")
        return folder

    def ids(self, query, prefixed=True, live=None):
        self.index.refresh(force=True)
        return [m.id for m in self.search.run(query, prefixed, live or {})]


class TextTests(unittest.TestCase):
    def test_case_accents_and_punctuation_are_ignored(self):
        self.assertEqual(sessions.normalize("Işık-ÇALIŞMASI, naïve!"), " isik calismasi naive ")

    def test_snippet_is_cut_around_the_match(self):
        text = "one two three four five six seven eight login nine"
        self.assertEqual(sessions.snippet(text, [" login"]), "“…six seven eight login nine”")
        self.assertEqual(sessions.snippet("login first", [" login"]), "“login first”")


class IndexTests(PluginTestCase):
    def test_last_title_wins_and_custom_title_has_priority(self):
        self.add_session(A, "app", "Old title")
        self.add_session(A, "app", "New title")
        self.add_session(B, "app", "Named by user", kind="custom-title")
        self.add_session(B, "app", "Generated later")
        self.index.refresh()
        self.assertEqual(self.index.title(A), "New title")
        self.assertEqual(self.index.title(B), "Named by user")

    def test_folder_is_the_one_the_transcript_is_stored_for(self):
        folder = self.home / "app.web"
        self.add_session(A, "app.web", "Title", cwds=[folder / "src", folder])
        self.index.refresh()
        self.assertEqual(self.index.sessions[A]["folder"], str(folder))

    def test_malformed_files_are_skipped(self):
        self.add_session(A, "app", "Works", prompts=["hello there"])
        with open(self.claude / "history.jsonl", "a", encoding="utf-8") as f:
            f.write('not json\n[]\n{"display": 5, "timestamp": "x"}\n{"display": "half')
        project = next((self.claude / "projects").iterdir())
        (project / f"{B}.jsonl").write_bytes(b"")
        (project / f"{C}.jsonl").write_bytes(b'{"type":"ai-title"\xff\n')
        (project / "notes.jsonl").write_text("{}\n")
        self.assertEqual(self.ids("cl works"), [f"past:{A}"])

    def test_history_is_read_incrementally_and_after_truncation(self):
        self.add_session(A, "app", "Title", prompts=["first message"])
        self.assertEqual(self.ids("cl second"), [])
        self.add_session(A, "app", prompts=["second message"])
        self.assertEqual(self.ids("cl second"), [f"past:{A}"])
        self.assertEqual(len(self.index.prompts[A]), 2)
        (self.claude / "history.jsonl").write_text("")
        self.index.refresh(force=True)
        self.assertEqual(self.index.prompts, {})

    def test_deleted_transcripts_disappear(self):
        self.add_session(A, "app", "Title")
        self.assertEqual(self.ids("cl title"), [f"past:{A}"])
        next(self.claude.glob("projects/*/*.jsonl")).unlink()
        self.assertEqual(self.ids("cl title"), [])

    def test_live_sessions_ignore_reused_process_ids(self):
        folder = self.claude / "sessions"
        folder.mkdir()
        start = sessions.process_info(os.getpid())[2]
        base = {"pid": os.getpid(), "kind": "interactive"}
        for sid, extra in ((A, {"procStart": start}), (B, {"procStart": "1"}),
                           (C, {"procStart": start, "kind": "sdk"})):
            (folder / f"{sid}.json").write_text(json.dumps({**base, "sessionId": sid, **extra}))
        (folder / "broken.json").write_text("[")
        self.assertEqual(list(sessions.live_sessions(str(self.claude))), [A])

    def test_folder_scan_finds_repositories_but_not_standard_folders(self):
        for p in ("notes", "Documents/deep/repo/.git", "Documents/plain", ".hidden", "repo/.git", "repo/sub/.git"):
            (self.home / p).mkdir(parents=True)
        (self.home / ".config").mkdir()
        (self.home / ".config/user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="$HOME/Documents"\n')
        found = {os.path.relpath(p, self.home): repo for p, repo in sessions.scan_folders(str(self.home)).items()}
        self.assertEqual(found, {"notes": False, "repo": True, "Documents/deep/repo": True})


class SearchTests(PluginTestCase):
    def test_each_runner_answers_only_its_own_queries(self):
        self.add_session(A, "app", "Login page")
        self.assertEqual(self.ids("cl login"), [f"past:{A}"])
        self.assertEqual(self.ids("claude login"), [f"past:{A}"])
        self.assertEqual(self.ids("cl login", prefixed=False), [])
        self.assertEqual(self.ids("login", prefixed=True), [])
        self.assertEqual(self.ids("login", prefixed=False), [f"past:{A}"])
        self.assertEqual(self.ids("lo", prefixed=False), [])

    def test_keyword_alone_lists_everything_newest_first(self):
        folder = self.add_session(A, "app", "Older", prompts=["x"], age=3 * 86400)
        self.add_session(B, "app", "Newer", age=60)
        self.assertEqual(self.ids("cl"), [f"past:{B}", f"past:{A}", f"folder:{folder}"])

    def test_title_matches_come_before_message_matches(self):
        self.add_session(A, "one", "Billing", prompts=["the login page is broken"])
        self.add_session(B, "two", "Login page", age=30 * 86400)
        self.assertEqual(self.ids("cl login page"), [f"past:{B}", f"past:{A}"])
        self.assertIn("login page is broken", self.search.run("cl billing login", True, {})[0].subtext)

    def test_inflected_words_match(self):
        self.add_session(A, "app", "Ayarlar", prompts=["poster sayfası yavaş açılıyor"])
        self.assertEqual(self.ids("cl sayfasında yavaşlık"), [f"past:{A}"])

    def test_closest_sessions_are_listed_when_nothing_matches_completely(self):
        self.add_session(A, "app", "Login page", prompts=["make it faster"])
        self.assertEqual(self.ids("cl login page crash"), [f"past:{A}"])
        self.assertEqual(self.ids("login page crash", prefixed=False), [f"past:{A}"])
        self.assertEqual(self.ids("login crash", prefixed=False), [])
        self.assertEqual(self.ids("cl unrelated crash report"), [])

    def test_scripts_without_spaces_match_inside_words(self):
        self.add_session(A, "app", "登录页面错误")
        self.assertEqual(self.ids("cl 页面"), [f"past:{A}"])
        self.assertEqual(self.ids("页面", prefixed=False), [f"past:{A}"])

    def test_open_sessions_come_first_and_are_not_listed_twice(self):
        folder = self.add_session(A, "app", "Login page")
        live = {A: {"cwd": str(folder), "status": "busy", "suspended": False}}
        found = self.search.run("cl login", True, live)
        self.assertEqual([m.id for m in found], [f"live:{A}"])
        self.assertEqual(found[0].subtext, "~/app · working")
        live[A].update(status="something-new")
        self.assertEqual(self.search.run("cl login", True, live)[0].subtext, "~/app")

    def test_sessions_of_deleted_folders_are_hidden(self):
        self.add_session(A, "app", "Login page").rmdir()
        self.assertEqual(self.ids("cl login"), [])


class TranslationTests(unittest.TestCase):
    def test_languages_and_strings_are_complete(self):
        kandil = {p.name for p in (PLUGIN.parents[1] / "src" / "i18n").glob("*.json")}
        files = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in (PLUGIN / "i18n").glob("*.json")}
        self.assertEqual(set(files), kandil)
        for name, strings in files.items():
            self.assertEqual(list(strings), list(files["en.json"]), name)
            for key, text in strings.items():
                self.assertEqual("%1" in text, "%1" in files["en.json"][key], (name, key))

    def test_language_follows_kandil_then_the_system(self):
        codes = {p.stem for p in (PLUGIN / "i18n").glob("*.json")}
        with tempfile.TemporaryDirectory() as directory, patch.object(sessions, "CONFIG_HOME", directory):
            for env, expected in (("pt_PT.UTF-8", "pt_BR"), ("zh_HK.UTF-8", "zh_TW"), ("nn_NO.UTF-8", "nb"),
                                  ("de_AT@euro", "de"), ("C.UTF-8", "en")):
                with patch.dict(os.environ, {"LANG": env}, clear=True):
                    self.assertEqual(sessions.resolve_language(codes), expected)
            config = Path(directory) / "kandil" / "config.json"
            config.parent.mkdir()
            config.write_text('{"language": "tr"}')
            with patch.dict(os.environ, {"LANG": "de_DE.UTF-8"}, clear=True):
                self.assertEqual(sessions.resolve_language(codes), "tr")


class OpenSessionTests(unittest.TestCase):
    def run_script(self, *args, pending=None):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "kandil-claude-sessions"
            runtime.mkdir()
            if pending is not None:
                (runtime / "pending").write_text(pending + "\n")
            shell = Path(directory) / "bash"
            shell.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            shell.chmod(0o755)
            result = subprocess.run([str(PLUGIN / "open-session.sh"), *args], capture_output=True, text=True,
                                    env={**os.environ, "XDG_RUNTIME_DIR": directory, "SHELL": str(shell)})
            self.assertEqual(list(runtime.iterdir()), [])
            return result.returncode, result.stdout.splitlines()[2:]

    def test_commands(self):
        for args, pending, expected in ((("--session", A), None, f"claude --resume {A};"),
                                        (("--session", ""), None, "claude;"),
                                        ((), A, f"claude --resume {A};"), ((), "", "claude;"), ((), None, "claude;")):
            code, output = self.run_script(*args, pending=pending)
            self.assertEqual(code, 0)
            self.assertTrue(output[0].startswith(expected + " exec "), output)

    def test_anything_but_a_session_id_is_refused(self):
        for value in ("x; touch /tmp/x", "$(id)", A + ";id"):
            self.assertEqual(self.run_script("--session", value), (1, []))
            self.assertEqual(self.run_script(pending=value), (1, []))


if __name__ == "__main__":
    unittest.main()
