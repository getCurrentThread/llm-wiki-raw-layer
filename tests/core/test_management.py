# -*- coding: utf-8 -*-
"""The apps' list (no app imported), one app per process, manage.py's refusals and its default --config, the ledger
ownership guard, the capture command's log rollover."""
import contextlib
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import cli, registry
from rawlayer.commands import capture
from rawlayer.commands import check as check_command
from rawlayer.commands import search as search_command
from rawlayer.core import capture as core, ledger
from rawlayer.core import search as s
from tests.core import toyfix as T
from tests.core.projectfix import Project, app_files


def run(*argv):
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
        rc = cli.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class TestProject(unittest.TestCase):
    def test_the_list_of_apps_imports_none(self):
        apps = {"good": app_files(), "broken": app_files(extra={"origins.py": "raise RuntimeError('x')\n"})}
        with Project(apps):
            self.assertEqual(registry.discover(), ["broken", "good"])
            self.assertFalse({"good", "broken"} & set(sys.modules))
            with self.assertRaises(RuntimeError):
                registry.app_registry("broken")

    def test_one_app_per_process(self):
        with Project({"one": app_files('{"toy_a": TOY["toy_a"]}'), "two": app_files('{"toy_b": TOY["toy_b"]}')}):
            with self.assertRaisesRegex(registry.RegistryError, "several apps"):
                registry.get()
            reg = registry.select("one")
            self.assertEqual((registry.selected(), registry.get(), registry.origin_order()), ("one", reg, ("toy_a",)))
            with self.assertRaisesRegex(registry.RegistryError, "one is already selected"):
                registry.select("two")

    def test_refusals_before_any_work(self):
        with Project({"a1": app_files(), "a2": app_files()}):
            self.assertEqual((run("capture")[0], run("capture", "nope")[0]), (2, 2))    # a core command names its app
            self.assertIsNone(registry.selected())
            rc, out, _err = run("collect", "a1")            # collect sends data out: no wiki declaration, no work
            self.assertEqual((rc, out, run("collect", "a1", "--config", "x.json", "--prune")[0]), (2, "", 2))

    def test_search_help_without_an_app_is_search_alls(self):
        """`search --help` names no app: the answer is `search all`'s help (what every app takes), not a refusal, and
        the refusal of a search that names none says `all` -- agents that met the refusal asked two apps for their
        help, then searched the six apps one by one. A command without `all` is refused as before."""
        with Project({"a1": app_files(), "a2": app_files()}):
            for flag in ("-h", "--help"):
                with self.subTest(flag=flag), mock.patch.object(search_command, "search_all", return_value=0) as every:
                    self.assertEqual(run("search", flag)[0], 0)
                    every.assert_called_once_with(["a1", "a2"], [flag])
            rc, _out, err = run("search", "회의")
            self.assertTrue(rc == 2 and "all: every app" in err, err)
            rc, _out, err = run("capture", "--help")
            self.assertTrue(rc == 2 and "all:" not in err, err)

    def test_help_carries_the_page_of_search(self):
        """`manage.py help`, `--help`, `-h` and `help search` end with `search all`'s help page (every app's options),
        so the first help an agent asks for is the last; a bare `manage.py`, an unknown command and the help of a
        command without `all` do not start it."""
        with Project({"a1": app_files(), "a2": app_files()}), \
                mock.patch.object(search_command, "search_all", return_value=0) as every:
            for argv in (("help",), ("--help",), ("-h",), ("help", "search")):
                self.assertEqual(run(*argv)[0], 0)
            self.assertEqual(every.call_args_list, [mock.call(["a1", "a2"], ["--help"])] * 4)
            every.reset_mock()
            self.assertEqual((run()[0], run("help", "capture")[0], run("help", "nope")[0]), (2, 0, 2))
            every.assert_not_called()

    def test_app_contract_and_load_refusals(self):
        named = ("from tests.core.toyapp.origins import ORIGINS as TOY\n\n"
                 "ORIGINS = {'Toy-a': TOY['toy_a']}\n")                  # an origin name of another shape
        files = {"named": app_files(extra={"origins.py": named}),
                 "bad": app_files(extra={"origins.py": "import not_a_module_anywhere\n"})}
        with Project(files):
            with self.assertRaisesRegex(registry.RegistryError, "origin name"):
                registry.select("named")
            rc, out, _err = run("check")
            self.assertTrue(rc == 1 and "named: app contract broken" in out and "bad: does not load" in out, (rc, out))
            self.assertEqual(run("capture", "named")[0], 1)
            rc, out, err = run("search", "bad", "--json")           # --json: the failure is on stdout too
            self.assertEqual((rc, json.loads(out)["error"]), (1, "error"))
            self.assertIn(json.loads(out)["message"], err)


class TestRepository(unittest.TestCase):
    def test_check_finds_what_a_commit_must_not_carry(self):
        """a tracked data file, and a tracked line with a live config value (its URL's host too) or the profile path;
        a value the config.example.json holds, one lowercase word, a number and another profile are not findings."""
        repo = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-repo-")))
        root = "C:\\Users" if os.name == "nt" else "/Users"
        home = str(Path(root, "someone"))
        files = {".gitignore": "*.jsonl\n", "kept.jsonl": "{}\n", "ok.md": f"claude 3 desktop\n{Path(root, 'other')}\n",
                 "doc.md": f"clean\nat https://Chat.Corp.test/x\nin {Path(home, 'data').as_posix().lower()}\n"
                           f"{json.dumps(home.replace('someone', 'Someone'))}\n"}
        for name, text in files.items():
            (repo / name).write_text(text, encoding="utf-8")
        for argv in (["init", "-q"], ["add", "-f", "."]):
            subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True)
        live = {"impl": "claude", "toy_url": "https://chat.corp.test", "data_root": str(Path(home, "d")), "toy_n": 3,
                "toy_mode": "desktop"}
        found = check_command.repo_problems(repo, {"toy": (live, {"impl": "claude"})}, Path(home))
        self.assertEqual(found, [("doc.md", 2, "a value of toy's config (toy_url)"),
                                 ("doc.md", 3, "the owner's profile folder"), ("doc.md", 4, "the owner's profile folder"),
                                 ("kept.jsonl", 0, "a file .gitignore names")])
        self.assertIsNone(check_command.repo_problems(repo / "nowhere", {}, repo))

    def test_a_config_that_an_editor_gave_a_bom_is_looked_at_too(self):
        with Project({"a1": app_files()}) as proj:
            proj.write("doc.md", "at chat.corp.test\n")
            for argv in (["init", "-q"], ["add", "doc.md"]):
                subprocess.run(["git", "-C", str(proj.dir), *argv], check=True, capture_output=True)
            for encoding in ("utf-8", "utf-8-sig"):
                config = proj.dir / "live.json"
                config.write_text('{"url": "chat.corp.test"}', encoding=encoding)
                with self.subTest(encoding), mock.patch.object(check_command, "default_config", lambda app: config), \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    check_command.Check().repository(["a1"])
                    self.assertEqual(err.getvalue(), "check: repository: doc.md:1 holds a value of a1's config (url)\n")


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
                        rc = core.main(command, str(self.fx.config_path), check=True)
                    self.assertEqual(rc, 2)
                    self.assertIn("refused", out.getvalue())            # the public refusal; its reason is not printed
            with self.assertRaisesRegex(s.Fail, "belongs to another app"):
                s.load_data_root(self.fx.config_path)
        self.assertEqual(T.names(raw / "manifests"), before)
        self.assertEqual(T.cli_main(self.fx, "replay", check=True), 0)             # the app's own ledger goes through


class TestDispatch(unittest.TestCase):
    MAX_LEN = 3                 # every list up to this length: 400 lists

    def test_the_default_config_goes_before_the_users_arguments(self):
        """for all argument lists over {--, -x, -q, q, --config, v, -회의}: the command gets the user's list unchanged at
        its end, after the default --config exactly once when the user gave no --config option (one before a "--")
        (21fc945)."""
        got = []

        def fake(app, argv):
            got.append(argv)
            return 0
        default = ["--config", str(registry.default_config("toy"))]
        with mock.patch.object(registry, "discover", lambda: ["toy"]), \
                mock.patch.object(registry, "select", lambda app: None), \
                mock.patch.dict(cli.COMMANDS, capture=cli.Command(fake, "", app="required", config=True)):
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
