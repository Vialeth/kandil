import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "src" / "kandil.py"
SPEC = importlib.util.spec_from_file_location("kandil_under_test", SOURCE)
kandil = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(kandil)


class ConfigTests(unittest.TestCase):
    def test_non_object_config_uses_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with patch.object(kandil, "CONFIG_FILE", str(config_path)):
                for value in ([], None, "oops"):
                    config_path.write_text(json.dumps(value), encoding="utf-8")
                    self.assertEqual(kandil.load_config(), kandil.DEFAULT_CONFIG)

    def test_wrong_nested_collection_type_uses_default(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(json.dumps({"modes": None}), encoding="utf-8")
            with patch.object(kandil, "CONFIG_FILE", str(config_path)):
                result = kandil.load_config()
            self.assertEqual([m["id"] for m in result["modes"]],
                             [m["id"] for m in kandil.DEFAULT_CONFIG["modes"]])


class HistoryTests(unittest.TestCase):
    def test_malformed_rows_are_skipped_and_valid_rows_remain_usable(self):
        with tempfile.TemporaryDirectory() as directory:
            history_path = Path(directory) / "history.json"
            history_path.write_text(json.dumps([
                "bad",
                {"id": "missing-last", "count": 1},
                {"id": "good", "count": 2, "last": 3, "query": "q", "display": "item"},
            ]), encoding="utf-8")
            with patch.object(kandil, "HISTORY_FILE", str(history_path)):
                history = kandil.History()
            self.assertEqual(list(history.entries), ["good"])
            self.assertEqual(history.listing(6, "recent", "frequent")[0]["matchId"], "good")


class ShortcutTests(unittest.TestCase):
    def test_failed_assignment_restores_both_original_shortcuts(self):
        original_krunner = ["Alt+Space", "Alt+F2"]
        calls = []

        def write(action, keys):
            calls.append((action, keys))
            return len(calls) != 2

        def current(action, default=()):
            return ["Meta+K"] if action == kandil.KANDIL_ACTION else original_krunner

        with patch.object(kandil, "current_keys", side_effect=current), \
                patch.object(kandil, "write_keys", side_effect=write):
            success = kandil.set_shortcut(kandil.QKeySequence("Alt+Space"), take_from_krunner=True)

        self.assertFalse(success)
        self.assertEqual(calls, [
            (kandil.KRUNNER_ACTION, ["Alt+F2"]),
            (kandil.KANDIL_ACTION, ["Alt+Space"]),
            (kandil.KANDIL_ACTION, ["Meta+K"]),
            (kandil.KRUNNER_ACTION, original_krunner),
        ])

    def test_failed_krunner_release_is_rolled_back(self):
        original_krunner = ["Alt+Space", "Alt+F2"]
        calls = []

        def write(action, keys):
            calls.append((action, keys))
            return len(calls) == 2

        def current(action, default=()):
            return [] if action == kandil.KANDIL_ACTION else original_krunner

        with patch.object(kandil, "current_keys", side_effect=current), \
                patch.object(kandil, "write_keys", side_effect=write):
            success = kandil.set_shortcut(kandil.QKeySequence("Alt+Space"), take_from_krunner=True)

        self.assertFalse(success)
        self.assertEqual(calls, [
            (kandil.KRUNNER_ACTION, ["Alt+F2"]),
            (kandil.KRUNNER_ACTION, original_krunner),
        ])


class _FinishedSignal:
    def connect(self, callback):
        self.callback = callback


class _Reply:
    def __init__(self):
        self.finished = _FinishedSignal()

    def deleteLater(self):
        pass

    def error(self):
        return kandil.QNetworkReply.HostNotFoundError

    def readAll(self):
        return b""


class _Network:
    def __init__(self):
        self.requests = 0
        self.reply = _Reply()

    def get(self, _request):
        self.requests += 1
        self.reply = _Reply()
        return self.reply


class FaviconTests(unittest.TestCase):
    def test_failed_download_clears_pending_and_can_retry_after_backoff(self):
        with tempfile.TemporaryDirectory() as directory:
            controller = kandil.Controller.__new__(kandil.Controller)
            controller.favicon_pending = set()
            controller.favicon_retry_after = {}
            controller.network = _Network()
            with patch.object(kandil, "FAVICON_DIR", directory):
                controller.favicon("https://example.invalid/page")
                first_reply = controller.network.reply
                first_reply.finished.callback()
                host = "example.invalid"
                self.assertNotIn(host, controller.favicon_pending)
                self.assertGreater(controller.favicon_retry_after[host], time.monotonic())

                controller.favicon("https://example.invalid/page")
                self.assertEqual(controller.network.requests, 1)
                controller.favicon_retry_after[host] = 0
                controller.favicon("https://example.invalid/page")
                self.assertEqual(controller.network.requests, 2)


if __name__ == "__main__":
    unittest.main()
