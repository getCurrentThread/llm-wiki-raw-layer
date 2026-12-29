# -*- coding: utf-8 -*-
"""The scheduled tasks on a Mac (rawlayer/launchd.py) and `manage.py schedule` over them: the agent's definition, what
installs, starts and removes it against FakeLaunchctl, an in-memory stand-in for launchctl (no agent of this account is
touched), and the limit of a run, for real."""
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import conf, launchd, registry, schedule
from tests.core import test_schedule as S

TASK, LABEL = S.GOOD["task"], "toy-folder.toy-capture"


class FakeLaunchctl:
    """launchctl of one account: {label: [runs, wait status of the last one, running]} of what is loaded."""

    def __init__(self):
        self.jobs, self.calls, self.fail, self.started = {}, [], None, lambda label: None

    def __call__(self, verb, *args):
        self.calls.append(verb)
        if verb == self.fail:
            return 5, "", "Bootstrap failed: 5: Input/output error\n"
        if verb == "bootstrap":
            found = plistlib.loads(Path(args[1]).read_bytes())
            assert args[0] == f"gui/{os.getuid()}" and found["Label"] not in self.jobs
            self.jobs[found["Label"]] = [0, 0, False]
            return 0, "", ""
        label = args[0].rpartition("/")[2]
        if label not in self.jobs:
            return 113, "", f'Could not find service "{label}" in domain for port\n'
        runs, status, running = self.jobs[label]
        if verb == "bootout":
            del self.jobs[label]
        elif verb == "kickstart":
            self.jobs[label][0] += 1
            self.started(label)
        elif verb == "list":
            pid = '\t"PID" = 4321;\n' if running else ""
            return 0, f'{{\n\t"Label" = "{label}";\n\t"LastExitStatus" = {status};\n{pid}}};\n', ""
        elif verb == "print":
            return 0, f"{args[0]} = {{\n\tstate = not running\n\truns = {runs}\n}}\n", ""
        return 0, "", ""


@unittest.skipUnless(sys.platform == "darwin", "launchd")
class Agents(S.Case):
    """manage.py schedule with the toy app, a home of its own and FakeLaunchctl."""

    def setUp(self):
        super().setUp()
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-agents-"))).resolve()
        self.launchctl = FakeLaunchctl()
        for target, name, value in ((schedule, "_windows", lambda: False), (launchd, "_launchctl", self.launchctl),
                                    (conf.settings(), "HOME_DIR", str(self.home))):
            self.enterContext(mock.patch.object(target, name, value))
        self.file = self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    def test_from_install_to_remove(self):
        rc, out, err = S.run("install", "toy", "--config", self.fx.config_path, "--dry-run")
        self.assertEqual((rc, err, self.file.exists(), self.launchctl.calls), (0, "", False, []))
        rc, said, err = self.install()
        self.assertEqual((rc, err, self.file.read_text("utf-8")), (0, "", out))
        self.assertIn("as you, while you are signed in", said)
        agent = plistlib.loads(self.file.read_bytes())
        self.assertEqual((agent["Label"], [t["Hour"] for t in agent["StartCalendarInterval"]],
                          {t["Minute"] for t in agent["StartCalendarInterval"]}),
                         (LABEL, [1, 4, 7, 10, 13, 16, 19, 22], {14}))
        self.assertEqual(agent["ProgramArguments"][-7:],
                         ["-s", "-B", str(Path(conf.PROJECT_DIR, "manage.py")), "capture", "toy", "--config",
                          str(self.fx.config_path.resolve())])
        self.assertEqual(agent["ProgramArguments"][4], str(2 * 3600))
        lint = subprocess.run(["/usr/bin/plutil", "-lint", str(self.file)], capture_output=True, check=False)
        self.assertEqual((lint.returncode, self.file.stat().st_mode & 0o777), (0, 0o644))

        self.assertEqual(self.install()[0], 0)                       # again: the one that is there is replaced
        rc, said, _err = S.run("status", "toy")
        self.assertIn("definition: current", said)
        self.assertEqual(S.run("run", "toy")[0], 0)
        self.assertEqual(self.launchctl.jobs[LABEL][0], 1)
        self.assertEqual((S.run("remove", "toy")[0], self.file.exists(), self.launchctl.jobs), (0, False, {}))
        self.assertEqual((S.run("remove", "toy")[0], S.run("status", "toy")[0]), (1, 3))

    def test_what_status_says_of_an_agent_that_is_not_as_install_left_it(self):
        self.install()
        text = self.file.read_text("utf-8")
        for name, change, want in (
                ("other hours", lambda: self.file.write_text(text.replace("<integer>1</integer>", "<integer>2</integer>"),
                                                             "utf-8"), "differs from toy's schedule"),
                ("another program", lambda: self.file.write_text(text.replace(">capture<", ">collect<"), "utf-8"),
                 "not this project's"),
                ("turned off", lambda: self.launchctl.jobs.clear(), "not loaded")):
            with self.subTest(name):
                self.file.write_text(text, "utf-8")
                change()
                rc, out, _err = S.run("status", "toy")
                self.assertEqual(rc, 3)
                self.assertIn(want, out)

    def test_a_launchctl_that_fails_and_an_account_that_is_not_the_owners(self):
        self.launchctl.fail = "bootstrap"
        rc, _out, err = self.install()
        self.assertEqual(rc, 1)
        self.assertIn("launchctl rc=5: Bootstrap failed", err)
        self.launchctl.fail = None
        with mock.patch.object(os, "getuid", lambda: 0):
            rc, _out, err = self.install()
        self.assertEqual((rc, self.launchctl.jobs), (1, {}))
        self.assertIn("without sudo", err)

    def test_how_the_last_run_ended_in_the_codes_of_schedule(self):
        self.install()
        job = self.launchctl.jobs[LABEL]
        for runs, status, running, want in ((0, 0, False, launchd.NEVER), (1, 0, False, 0), (3, 75 << 8, False, 75),
                                            (2, 0, True, launchd.RUNNING), (2, signal.SIGALRM, False, launchd.ENDED),
                                            (2, 78 << 8, False, launchd.NOT_FOUND)):
            job[:] = runs, status, running
            self.assertEqual(int(launchd.run_info(TASK)["last_result"]), want)
        self.assertEqual(list(schedule.run_infos("\\toy-folder\\")), [TASK.casefold()])
        self.launchctl.jobs.clear()
        self.assertEqual(launchd.run_info(TASK)["state"], "not loaded")

    def test_an_app_that_is_windows_only_is_refused(self):
        with mock.patch.object(registry, "unsupported", lambda app: f"{app} is not supported on macOS: why"):
            for action in ("install", "status", "run", "remove"):
                rc, _out, err = S.run(action, "toy")
                self.assertEqual((rc, "toy is not supported on macOS: why" in err), (2, True), action)
        self.assertEqual(self.launchctl.calls, [])


@unittest.skipIf(os.name == "nt", "launchd")
class Limit(unittest.TestCase):
    def go(self, seconds, *argv):
        return subprocess.run([sys.executable, "-I", "-c", launchd.LIMIT, str(seconds), *argv], capture_output=True,
                              text=True, timeout=60, check=False)

    def test_a_run_ends_at_its_limit_and_keeps_its_own_exit_code_before(self):
        self.assertEqual(self.go(1, "/bin/sleep", "50").returncode, -signal.SIGALRM)
        done = self.go(50, sys.executable, "-c", "import sys; print(sys.argv[1]); sys.exit(75)", "a b 가")
        self.assertEqual((done.returncode, done.stdout), (75, "a b 가\n"))

    def test_the_program_of_a_definition_without_the_limit(self):
        text = launchd.definition(TASK, "/py", ["/py", "-s", "x y"], "/folder", [{"Minute": 5}], 2)
        self.assertEqual(launchd.program(text), (["/py", "-s", "x y"], True))
        other = text.replace("signal.alarm", "print")
        self.assertEqual(launchd.program(other), (launchd.parse(other)["ProgramArguments"], False))
        for no_list in ("", "<plist version='1.0'><array/></plist>"):
            with self.assertRaises(ValueError):
                launchd.parse(no_list)
