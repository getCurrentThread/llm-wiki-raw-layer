# -*- coding: utf-8 -*-
"""manage.py capture, the scheduled task's body: capture, then the indexes after every capture whatever its rc; the log
stays in the data parent."""
import contextlib
import functools
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rawlayer.commands import capture
from rawlayer.capture import paths
from rawlayer.core import search as s
from tests.core import toyfix as T
from tests.core.toyapp import search as toy


class TestCaptureSteps(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="llmw-task-", dir=T.TEST_PARENT))
        self.addCleanup(T.force_rmtree, self.base)
        self.data_root = self.base / "data"
        self.data_root.mkdir()
        self.cfg = self.base / "config.json"
        T.write_json(self.cfg, {"v": 1, "data_root": self.data_root})
        self.log = self.data_root / "task.log"

    def run_task(self, capture_rc, capture_dies=False, extra=()):
        calls = []

        def fake(name, argv):
            calls.append((name, list(argv)))
            if name == "capture" and capture_dies:
                raise RuntimeError("boom")
            return capture_rc if name == "capture" else 5

        with mock.patch.object(capture, "one", side_effect=fake), mock.patch.object(capture, "log_path", return_value=self.log):
            rc = capture.main(["toy", "--config", str(self.cfg), *extra])
        return rc, calls

    def test_index_follows_every_capture_and_a_dying_step_is_rc1(self):
        """75 also follows a commit (an origin or container skipped), so the index step never depends on rc."""
        for capture_rc in (0, 3, 75, 2, 1):
            with self.subTest(capture_rc=capture_rc):
                rc, calls = self.run_task(capture_rc)
                self.assertEqual(rc, capture_rc)                       # the task's result is capture's
                self.assertEqual(calls, [("capture", [str(self.cfg), None]), ("index", ["--config", str(self.cfg)])])
                log = self.log.read_text(encoding="utf-8")          # the lines schedule status reads
                self.assertTrue(f"step=capture rc={capture_rc} " in log and "step=index rc=5 " in log, log)
                self.log.unlink()
        rc, calls = self.run_task(0, capture_dies=True)
        self.assertEqual((rc, len(calls)), (1, 2))
        _rc, calls = self.run_task(0, extra=("--origins", "toy_a", "--rebuild-index"))
        self.assertEqual([argv for _name, argv in calls],                # each step gets its own option
                         [[str(self.cfg), "toy_a"], ["--config", str(self.cfg), "--rebuild"]])

    def test_log_path_stays_inside_the_data_parent(self):
        with mock.patch.object(paths, "DATA_PARENT", T.TEST_PARENT):
            self.assertEqual(capture.log_path(self.cfg), self.data_root / "reports" / "task.log")
            T.write_json(self.cfg, {"v": 1, "data_root": self.base / "typo"})
            self.assertEqual(capture.log_path(self.cfg), T.TEST_PARENT.resolve() / "task-refused.log")
            self.assertFalse((self.base / "typo").exists())


class TestErrorLine(T.ToyCase):
    def test_an_unexpected_error_is_logged_with_its_place_and_not_its_message(self):
        from rawlayer.core import capture as core  # noqa: PLC0415
        for error, said in ((TypeError("private"), "error TypeError at "), (OSError(5, "private"), "error OSError errno=5 at ")):
            with self.subTest(said=said), mock.patch.object(core, "session", side_effect=error), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(capture.main(["toy", "--config", str(self.fx.config_path)]), 1)
            log = (Path(self.fx.data_root) / "reports" / "task.log").read_text(encoding="utf-8")
            self.assertRegex(log, f"(?m)^  {said}capture\\.py:\\d+$")        # not mock.py, which raises it
            self.assertNotRegex(log, "private|withheld")


class TestIndexAfterSkipped(T.ToyCase):
    """capture commits and THEN returns 75 when a container could not be read: the index still reaches the ledger, and
    the real capture step (not a stub) takes the task's arguments."""

    def task(self):
        real = capture.one

        def fake(name, argv):
            if name == "index":
                return T.run_search("index", "--config", str(self.fx.config_path))[0]
            with T.preserved_env(), T.no_git():
                return real(name, argv)

        with mock.patch.object(capture, "one", side_effect=fake), \
                mock.patch.object(capture, "log_path", return_value=self.fx.data_root / "task.log"):
            return capture.main(["toy", "--config", str(self.fx.config_path)])

    def heads(self):
        """(manifests in the ledger, the index's head seq)."""
        with contextlib.closing(s.open_ro(s.index_path(self.fx.data_root, toy.APP))) as con:
            head = s.head_of(s.read_meta(con))
        return len(s.manifests(self.fx.data_root / "raw")[0]), head

    def test_a_committing_75_still_updates_the_index(self):
        self.fx.a_put("c9", [{"fail": "io"}])
        self.assertEqual(self.task(), 75)
        self.assertEqual(self.heads(), (1, 1))
        self.fx.a_put("c2", [T.item(3, "API 키 발급"), T.item(30, "later")])          # new rows for run 2
        self.assertEqual(self.task(), 75)
        self.assertEqual(self.heads(), (2, 2))

    def test_an_origin_not_read_is_logged_with_the_type_and_place_of_its_error_and_not_its_message(self):
        bad = self.fx.base / "private"
        bad.write_bytes(b"\xff")
        for origin, error, said in (("toy_a", KeyError("private"), "KeyError"),
                                    ("toy_a", OSError(5, "private"), "OSError errno=5"),
                                    ("toy_m", ValueError("private"), "ValueError"),             # toy_m: versions
                                    ("toy_m", OSError(5, "private"), "OSError errno=5"),
                                    # raised in the standard library: the place is still the reader's line
                                    ("toy_m", (self.fx.base / "private-gone").open, "FileNotFoundError errno=2"),
                                    ("toy_m", functools.partial(bad.read_text, "utf-8"), "UnicodeDecodeError")):
            def read(_ctx, error=error):
                raise error() if callable(error) else error
            with self.subTest(origin=origin, said=said), T.policy(origin, read=read):
                self.assertEqual(self.task(), 75)
                log = self.fx.data_root / "task.log"
                place = f"test_capture.py:{read.__code__.co_firstlineno + 1}"
                self.assertIn(f"\n  origin error {origin} {said} at {place}\n", log.read_text(encoding="utf-8"))
                self.assertNotIn("private", log.read_text(encoding="utf-8"))
                log.unlink()
