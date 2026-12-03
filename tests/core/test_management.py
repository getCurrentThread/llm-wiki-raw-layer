# -*- coding: utf-8 -*-
"""Discovery (nothing imported), one app per process, manage.py's refusals and its default --config, the ledger
ownership guard, the capture command's log rollover."""
import contextlib
import io
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import management, registry
from rawlayer.capture import ledger
from rawlayer.management import BaseCommand
from rawlayer.management.commands import capture
from rawlayer.capture import run as capture_run
from rawlayer.search import index
from tests.core import toyfix as T
from tests.core.projectfix import Project, app_files


def run(*argv):
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
        rc = management.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class TestProject(unittest.TestCase):
    def test_discover_lists_apps_and_imports_nothing(self):
        apps = {"good": app_files("good"), "excluded": app_files("excluded"), "tests": app_files("tests"),
                "config": app_files("config"), "Upper": app_files("upper"), "noapps": {"__init__.py": ""},
                "_private": app_files("private"), "broken": app_files("broken", extra={"apps.py": "raise RuntimeError('x')\n"})}
        with Project(apps, exclude=["excluded"]):
            self.assertEqual(registry.discover(), ["broken", "good"])
            with self.assertRaises(RuntimeError):
                registry.app_registry("broken")

    def test_one_app_per_process(self):
        with Project({"one": app_files("one", "(ToyA,)"), "two": app_files("two", "(ToyB,)")}):
            with self.assertRaisesRegex(registry.RegistryError, "several apps"):
                registry.get()
            reg = registry.select("one")
            self.assertEqual((registry.selected(), registry.get(), registry.origin_order()), ("one", reg, ("toy_a",)))
            with self.assertRaisesRegex(registry.RegistryError, "one is already selected"):
                registry.select("two")

    def test_refusals_before_any_work(self):
        with Project({"a1": app_files("a1"), "a2": app_files("a2")}):
            self.assertEqual((run("capture")[0], run("capture", "nope")[0]), (2, 2))    # a core command names its app
            self.assertIsNone(registry.selected())
            rc, out, _err = run("collect", "a1")            # collect sends data out: no wiki declaration, no work
            self.assertEqual((rc, out, run("collect", "a1", "--config", "x.json", "--prune")[0]), (2, "", 2))

    def test_app_contract_and_load_refusals(self):
        files = {"named": app_files("other"), "bad": app_files("bad", extra={"origins.py": "import not_a_module_anywhere\n"})}
        with Project(files):
            with self.assertRaisesRegex(registry.RegistryError, "label must be the folder name"):
                registry.select("named")
            rc, out, _err = run("check")
            self.assertTrue(rc == 1 and "named: app contract broken" in out and "bad: does not load" in out, (rc, out))
            self.assertEqual(run("capture", "named")[0], 1)
            rc, out, err = run("search", "bad", "--json")           # --json: the failure is on stdout too
            self.assertEqual((rc, json.loads(out)["error"]), (1, "error"))
            self.assertIn(json.loads(out)["message"], err)


class TestOwnership(T.ToyCase):
    """One app owns one ledger: what another app committed is never read or written by this one."""

    def test_capture_replay_index_and_search_refuse_another_apps_ledger(self):
        raw = self.fx.data_root / "raw"
        self.assertEqual((ledger.foreign_origins(raw), T.capture(self.fx)), ([], 0))
        before = T.names(raw / "manifests")
        with mock.patch.object(registry, "origin_order", lambda: ("toy_a",)):
            self.assertEqual(ledger.foreign_origins(raw), ["toy_b", "toy_m"])
            for command in ("capture", "replay"):
                with self.subTest(command=command):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                        rc = capture_run.main(command, str(self.fx.config_path), check=True)
                    self.assertEqual(rc, 2)
                    self.assertIn("refused", out.getvalue())            # the public refusal; its reason is not printed
            with self.assertRaisesRegex(index.UsageError, "belongs to another app"):
                index.load_data_root(self.fx.config_path)
        self.assertEqual(T.names(raw / "manifests"), before)
        self.assertEqual(T.cli_main(self.fx, "replay", check=True), 0)             # the app's own ledger goes through


class TestDispatch(unittest.TestCase):
    MAX_LEN = 3                 # every list up to this length: 400 lists

    def test_the_default_config_goes_before_the_users_arguments(self):
        """for all argument lists over {--, -x, -q, q, --config, v, -회의}: the command gets the user's list unchanged at
        its end, after the default --config exactly once when the user gave no --config option (one before a "--")
        (21fc945)."""
        got = []

        class Fake(BaseCommand):
            app, config = "required", True

            def run(self, app, argv):
                got.append(argv)
                return 0
        default = ["--config", str(management.default_config("toy"))]
        with mock.patch.object(registry, "discover", lambda: ["toy"]), \
                mock.patch.object(registry, "select", lambda app: None), \
                mock.patch.object(management, "load", lambda module: Fake()):
            for n in range(self.MAX_LEN + 1):
                for user in map(list, itertools.product(("--", "-x", "-q", "q", "--config", "v", "-회의"), repeat=n)):
                    with self.subTest(user=user):
                        got.clear()
                        self.assertEqual(run("capture", *user)[0], 0)
                        given = "--config" in user[:user.index("--")] if "--" in user else "--config" in user
                        self.assertEqual(got, [user if given else default + user])


class TestCaptureLog(unittest.TestCase):
    def test_rollover_never_raises_and_rolls_only_when_replaced(self):
        """for all log sizes around LOG_MAX and every outcome of the rollover's replace (done, PermissionError while
        another run holds the log, another OSError): capture appends its run, and the log is rolled exactly when it
        was over LOG_MAX and the replace went through (9611026)."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-log-")))
        log, rolled_to, real = tmp / "task.log", tmp / "task.log.1", Path.replace
        outcomes = {"done": None, "held": PermissionError(13, "in use"), "gone": FileNotFoundError(2, "gone"),
                    "other": OSError(5, "io")}
        with mock.patch.object(capture, "LOG_MAX", 64), mock.patch.object(capture, "log_path", return_value=log), \
                mock.patch.object(capture, "one", return_value=0):
            for size in (None, 0, 63, 64, 65, 200):            # None: no log yet
                for name, exc in outcomes.items():
                    with self.subTest(size=size, replace=name):
                        for p in tmp.iterdir():
                            p.unlink()
                        old = "x" * (size or 0)
                        if size is not None:
                            log.write_text(old, encoding="utf-8")

                        def replace(path, target, exc=exc):
                            if exc is not None:
                                raise exc
                            return real(path, target)
                        with mock.patch.object(Path, "replace", replace):
                            self.assertEqual(capture.main(["toy", "--config", str(tmp / "config.json")]), 0)
                        rolled = size is not None and size > 64 and exc is None
                        self.assertEqual(rolled_to.exists() and rolled_to.read_text(encoding="utf-8"), rolled and old)
                        text = log.read_text(encoding="utf-8")
                        self.assertTrue(text.startswith(("" if rolled else old) + "run\n") and "step=index rc=0" in text)
