# -*- coding: utf-8 -*-
"""What a Mac has in place of Windows' ACLs, Windows Search, Task Scheduler and prompts, in a home of its own: the data
folder that `setup` makes and `protect` mends, capture's precheck of it, the wiki layer's tasks as LaunchAgents over a
stand-in for launchctl, the text of the skills, and what is refused there. No agent of this account is touched."""
import contextlib
import io
import json
import plistlib
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import cli, conf, launchd, registry, schedule
from rawlayer.capture import paths, precheck
from rawlayer.capture.config import ConfigError
from rawlayer.commands import setup
from tests.core.test_launchd import FakeLaunchctl
from tests.tools.test_bootstrap import run
from tools import agentkit, build_exe, wikitasks
from tools import bootstrap as B

WINDOWS = re.compile(r"\\|Windows|Task Scheduler|\bUAC\b|elevated|pwsh|run\.cmd|schtasks")


@unittest.skipUnless(sys.platform == "darwin", "a Mac's own")
class Mac(unittest.TestCase):
    def setUp(self):
        # /tmp and not this account's own temporary folder, which is closed to the others with all that is in it
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-mac-", dir="/tmp"))).resolve()
        self.home.chmod(0o755)
        self.data, self.launchctl = self.home / "llm-wiki-data", FakeLaunchctl()
        for target, name, value in ((paths, "DATA_PARENT", self.data), (conf.settings(), "DATA_PARENT", self.data),
                                    (conf.settings(), "HOME_DIR", self.home), (launchd, "_launchctl", self.launchctl)):
            self.enterContext(mock.patch.object(target, name, value))
        self.enterContext(mock.patch.multiple(registry, _current=None, _selected=None))
        B._MASKS = None
        self.addCleanup(setattr, B, "_MASKS", None)

    def manage(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.multiple(registry, _current=None, _selected=None):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()


class Folder(Mac):
    def setUp(self):
        """Spotlight leaves the system's temporary folder out whatever is in it: here only a name keeps it out."""
        super().setUp()
        real, self.temporary = precheck.indexed, self.home.parts
        self.enterContext(mock.patch.object(precheck, "indexed", lambda path: real(
            Path("/Users", *Path(path).resolve().parts[len(self.temporary):]))))

    def refusal(self, folder):
        try:
            return precheck.check(folder)
        except ConfigError as e:
            return str(e)

    def test_setup_makes_a_folder_that_capture_takes(self):
        self.home.joinpath(".claude", "projects").mkdir(parents=True)
        rc, out, err = self.manage("setup", "claudecode")
        self.assertEqual((rc, err), (0, ""), out)
        real = self.home / "llm-wiki-data.noindex"
        self.assertEqual((self.data.is_symlink(), self.data.resolve(), real.stat().st_mode & 0o777), (True, real, 0o700))
        self.assertIsNone(self.refusal(paths.data_root("claudecode")))
        real.chmod(0o750)
        self.assertIn("readable by other users", self.refusal(paths.data_root("claudecode")))
        self.home.chmod(0o700)                      # a folder above it that is closed will do
        self.assertIsNone(self.refusal(paths.data_root("claudecode")))

    def test_a_link_to_a_folder_that_is_gone_is_not_filled(self):
        self.data.symlink_to("llm-wiki-data.noindex")
        rc, _out, err = self.manage("setup", "claudecode")
        self.assertEqual((rc, "a link to a folder that is not there" in err), (2, True))
        self.assertEqual([p.name for p in self.home.iterdir()], ["llm-wiki-data"])

    def test_protect_mends_a_folder_made_by_hand(self):
        (self.data / "raw").mkdir(parents=True, mode=0o755)
        (self.data / "raw" / "kept").write_text("x", encoding="utf-8")
        self.assertIn("readable by other users", self.refusal(self.data))
        setup.protect(self.data)
        self.assertEqual(self.refusal(self.data), "data root not excluded from Spotlight")
        rc, out, _err = run("protect")
        self.assertEqual((rc, json.loads(out)["acl"]), (0, "ok"))
        self.assertIsNone(self.refusal(self.data))
        self.assertEqual((self.data / "raw" / "kept").read_text(encoding="utf-8"), "x")
        self.assertEqual(run("protect")[0], 2)      # as setup makes it: nothing to do

    def test_protect_puts_nothing_over_another_folder(self):
        self.data.mkdir()
        other = self.home / "llm-wiki-data.noindex" / "mine"
        other.mkdir(parents=True)
        rc, out, _err = run("protect")
        self.assertEqual(rc, 3)
        self.assertIn("Spotlight", json.loads(out)["acl"])
        self.assertTrue(other.is_dir() and self.data.is_dir() and not self.data.is_symlink())


class Spotlight(Mac):
    def test_what_it_reads(self):
        for path, read in (("/Users/a/llm-wiki-data/raw", True), ("/Users/a/llm-wiki-data.noindex/raw", False),
                           ("/Users/a/.hidden/raw", False), ("/private/tmp/raw", False), ("/Volumes/x/raw", True)):
            self.assertEqual(precheck.indexed(path), read, path)


class WikiTasks(Mac):
    def setUp(self):
        super().setUp()
        self.scripts = self.home / ".claude/skills/llm-wiki-ingest/scripts"
        self.scripts.mkdir(parents=True)
        for name in ("hub_sync.py", "ingest_runner.py"):
            (self.scripts / name).touch()

    def tasks(self):
        return {ln.split()[1]: ln.split(None, 2)[2] for ln in run("tasks")[1].splitlines()}

    def agent(self, name):
        return plistlib.loads((self.home / f"Library/LaunchAgents/llm-wiki.{name}.plist").read_bytes())

    def test_each_is_an_agent_with_the_hours_of_windows(self):
        self.assertEqual(run("tasks", "install", "morning-brief")[0], 2)       # there is no run.sh yet
        for name in ("morning-brief", "schedule-refresh"):
            (self.data / "jobs" / name).mkdir(parents=True)
            (self.data / "jobs" / name / "run.sh").touch()
        rc, out, err = run("tasks", "install", *wikitasks.TASKS)
        self.assertEqual((rc, err, set(self.launchctl.jobs)), (0, "", {f"llm-wiki.{name}" for name in wikitasks.TASKS}))
        self.assertNotIn(str(self.home), out)
        self.assertEqual(set(self.tasks().values()), {"current"})
        weekly = {name: [(t.get("Weekday"), t["Hour"], t["Minute"]) for t in self.agent(name)["StartCalendarInterval"]]
                  for name in ("morning-brief", "schedule-refresh", "wiki-ingest")}
        self.assertEqual(weekly, {"morning-brief": [(day, 6, 57) for day in range(1, 6)],
                                  "schedule-refresh": [(0, 21, 0)], "wiki-ingest": [(None, 3, 0)]})
        for name, argv in (("hub-sync", [sys.executable, "-s", "-B", str(self.scripts / "hub_sync.py")]),
                           ("morning-brief", ["/bin/sh", str(self.data / "jobs/morning-brief/run.sh")])):
            text = plistlib.dumps(self.agent(name)).decode()
            self.assertEqual(launchd.program(text), (argv, True))

    def test_one_that_was_turned_off_is_left_so_until_told(self):
        run("tasks", "install", "hub-sync")
        self.launchctl.jobs.clear()
        self.assertEqual(self.tasks()["hub-sync"], "differs from this command's: enabled")
        self.assertEqual((run("tasks", "install", "hub-sync")[0], self.launchctl.jobs), (2, {}))
        self.assertEqual(run("tasks", "install", "hub-sync", "--replace")[0], 0)
        self.assertEqual(self.tasks()["hub-sync"], "current")


class Refused(Mac):
    def test_kakaotalk_says_that_it_is_for_windows_and_keeps_its_search(self):
        for argv in (("setup", "kakaotalk"), ("capture", "kakaotalk"), ("images", "kakaotalk"),
                     ("schedule", "install", "kakaotalk")):
            rc, out, err = self.manage(*argv)
            self.assertEqual((rc, out, "kakaotalk is not supported on macOS: " in err), (2, "", True), argv)
        self.assertEqual((self.data.exists(), self.launchctl.calls), (False, []))
        self.assertNotIn("not supported", self.manage("search", "kakaotalk", "x")[2])
        self.assertEqual([app for app in registry.discover() if registry.unsupported(app)], ["kakaotalk"])

    def test_the_window_of_windows_and_its_program(self):
        rc, _out, err = self.manage("app")
        self.assertEqual((rc, "`view` shows the same" in err), (2, True))
        with contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(build_exe, "runtime", side_effect=AssertionError("it downloads")):
            self.assertEqual(build_exe.main([]), 2)
        self.assertIn("`manage.py view` opens the viewer", err.getvalue())


class Skills(Mac):
    def test_their_text_is_a_macs(self):
        """No path, program or prompt of Windows is left, and each command names the Python that installed it."""
        vals = agentkit.values(registry.discover())
        for name, _rel in agentkit.GLOBAL_FILES:
            with self.subTest(name):
                text = agentkit.render(name, vals)
                self.assertEqual([ln for ln in text.splitlines() if WINDOWS.search(ln)], [])
                self.assertNotIn("`python -s", text)
        self.assertEqual(schedule.python_problem(sys.executable), None)
