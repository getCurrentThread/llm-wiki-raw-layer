# -*- coding: utf-8 -*-
"""bootstrap.py elevated and protect (tools/setupkit.py, tools/elevate.py) in a made-up data folder. No UAC
prompt: the administrator's process is started for real without the verb runas, or its command runs in this process. No
task store: `manage.py schedule` is a stand-in or an answer of schtasks is made up. icacls works on temp folders."""
import contextlib
import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import conf, schedule
from rawlayer.capture import paths, precheck
from rawlayer.commands import setup
from rawlayer.registry import default_config
from tests.tools.test_bootstrap import run
from tools import bootstrap as B
from tools import elevate, setupkit

ASK = elevate.ask
# bootstrap.py of a checkout in a folder of another name: the real commands, with that folder's data and manage.py, and
# without a look at the machine's tasks
STAND_IN = r'''
import sys
from pathlib import Path
from unittest import mock
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, {repo!r})
from rawlayer import schedule
from rawlayer.capture import paths
from tools import bootstrap as B
with mock.patch.object(B, "PROJECT", PROJECT), mock.patch.object(paths, "DATA_PARENT", PROJECT / "data"), \
        mock.patch.object(schedule, "schtasks", lambda *a: (1, "", "ERROR: no such task")):
    sys.exit(B.main(sys.argv[1:]))
'''
MANAGE = 'import json, sys\nprint("schedule: " + json.dumps(sys.argv[1:], ensure_ascii=False))\nprint("  runs: C:/x")\n'


class Folder(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-kit-"))).resolve()
        self.enterContext(mock.patch.object(paths, "DATA_PARENT", self.data))
        B._MASKS = None
        self.addCleanup(setattr, B, "_MASKS", None)


class RealChild(Folder):
    def test_a_folder_with_a_space_an_apostrophe_and_korean_letters(self):
        """what the child gets, runs and answers, through ShellExecuteExW without runas."""
        home = self.data / "홍 길동 O'Brien"
        (home / "tools").mkdir(parents=True)
        (home / "tools" / "bootstrap.py").write_text(STAND_IN.format(repo=str(B.PROJECT)), encoding="utf-8")
        (home / "manage.py").write_text(MANAGE, encoding="utf-8")
        self.enterContext(mock.patch.object(B, "PROJECT", home))
        self.enterContext(mock.patch.object(elevate, "ask", lambda argv: ASK(argv, verb="open")))
        rc, out, err = run("elevated", "install", "gmail", "notion")
        self.assertEqual((rc, err), (0, ""))
        said = json.loads(out)
        self.assertEqual((said["elevated"], list(said["apps"])), ("done", ["gmail", "notion"]))
        gmail = said["apps"]["gmail"]
        self.assertEqual([gmail[k] for k in ("was", "install", "status", "run")], ["absent", 0, 0, 0])
        config = str(home / "data" / "raw" / "gmail" / "config.json")
        mine = {config: "<CFG>", sys.executable: "<PY>"}
        got = [json.loads(ln.partition(" ")[2]) for ln in gmail["lines"]]
        shown = {B.mask(k): v for k, v in mine.items()}
        self.assertEqual([[shown.get(x, x) for x in argv] for argv in got],
                         [["schedule", "install", "gmail", "--config", "<CFG>", "--python", "<PY>"],
                          ["schedule", "status", "gmail", "--config", "<CFG>"], ["schedule", "run", "gmail"]])
        self.assertNotIn("길동", out)

    def test_a_long_answer_and_none(self):
        def child(code):
            return ASK([sys.executable, "-s", "-B", "-c", f"import sys; sys.path.insert(0, {str(B.PROJECT)!r})\n"
                        f"from tools import elevate\n{code}"], verb="open")
        self.assertEqual(child("elevate.answer(sys.argv[-1], ['가' * 100_000])"), ("done", ["가" * 100_000]))
        self.assertEqual(child("pass"), ("failed", None))

    def test_no_is_declined_and_a_program_that_does_not_start_has_failed(self):
        gone = [str(self.data / "none.exe")]
        self.assertEqual(ASK(gone, verb="open"), ("failed", None))
        with mock.patch.object(ctypes, "get_last_error", return_value=1223):       # what Windows sets after "No"
            self.assertEqual(ASK(gone, verb="open"), ("declined", None))


class Elevated(Folder):
    """The command in this process: `store` is what is registered, `ran` the schedule commands."""
    APPS = ("discord", "gmail", "notion")

    def setUp(self):
        super().setUp()
        self.store, self.never_ran, self.ran, self.rcs, self.silent = {}, set(), [], {}, set()
        for target, name, value in ((elevate, "ask", self.ask), (B, "_run", self.schedule),
                                    (schedule, "schtasks", self.schtasks)):
            self.enterContext(mock.patch.object(target, name, value))

    def ask(self, argv):
        with mock.patch.object(elevate, "answer") as answer:
            B.main([*argv[argv.index("_elevated"):], "--answer", "x"])
        return "done", json.loads(json.dumps(answer.call_args.args[1]))

    def schedule(self, argv, timeout):
        _py, _s, _b, _manage, _schedule, step, app, *_options = argv
        self.ran.append(f"{step} {app}")
        return self.rcs.get((step, app), 0), f"schedule: {step}\n  runs: {self.data}\n", ""

    def schtasks(self, _query, _tn, task, *how):
        app = task.rpartition("\\")[2].removesuffix("-capture")
        if app in self.silent:
            return 1, "", "schtasks could not run (TimeoutExpired)"
        if app not in self.store:
            return 1, "", "ERROR: The system cannot find the file specified."
        if how == ("/XML",):
            return 0, self.store[app], ""
        last = 0x41303 if app in self.never_ran else 0
        return 0, f'"PC","{task}","tomorrow","Ready","Interactive only","today","{last}","N/A"', ""

    def register(self, app, python=sys.executable, **change):
        s = schedule.task_settings(app)._replace(**change)
        self.store[app] = schedule.task_xml(s, python, schedule._project(), app, default_config(app).resolve())

    def go(self, *argv):
        self.ran.clear()
        rc, out, _err = run("elevated", *argv)
        return rc, {app: e["was"] for app, e in json.loads(out)["apps"].items()}, self.ran

    def test_every_install_then_every_status_then_every_run(self):
        rc, was, ran = self.go("install", "gmail", "notion")
        self.assertEqual((rc, was), (0, {"gmail": "absent", "notion": "absent"}))
        self.assertEqual(ran, ["install gmail", "install notion", "status gmail", "status notion",
                               "run gmail", "run notion"])

    def test_kakaotalk_is_an_app_like_the_others(self):
        self.assertEqual(self.go("install", "gmail", "kakaotalk"),
                         (0, {"gmail": "absent", "kakaotalk": "absent"},
                          ["install gmail", "install kakaotalk", "status gmail", "status kakaotalk",
                           "run gmail", "run kakaotalk"]))
        self.register("kakaotalk")
        self.assertEqual(self.go("install", "kakaotalk"), (0, {"kakaotalk": "current"}, ["status kakaotalk"]))
        self.assertEqual(self.go("status", "kakaotalk"), (0, {"kakaotalk": "current"}, ["status kakaotalk"]))

    def test_what_is_there_is_replaced_only_when_told(self):
        self.register("discord")
        self.register("gmail", limit_hours=2)
        self.assertEqual(self.go("install", *self.APPS),
                         (3, {"discord": "current", "gmail": "differs", "notion": "absent"},
                          ["install notion", "status discord", "status gmail", "status notion", "run notion"]))
        self.never_ran.add("discord")
        self.assertEqual(self.go("install", "discord"), (0, {"discord": "current"}, ["status discord", "run discord"]))
        self.assertEqual(self.go("install", "gmail", "--replace", "gmail")[2],
                         ["install gmail", "status gmail", "run gmail"])
        self.store["discord"] = re.sub(r"<Enabled>true(</Enabled>\s+<Exec)", r"<Enabled>false\1", self.store["discord"])
        self.assertEqual(self.go("install", "discord")[1:], ({"discord": "disabled"}, ["status discord"]))
        self.register("notion", python=str(self.data / "old" / "python.exe"))
        self.assertEqual(self.go("install", "notion")[1:], ({"notion": "differs"}, ["status notion"]))     # it is gone

    def test_an_install_that_failed_starts_nothing(self):
        self.rcs["install", "gmail"] = 2
        self.assertEqual(self.go("install", "gmail", "notion"),
                         (3, {"gmail": "absent", "notion": "absent"},
                          ["install gmail", "install notion", "status notion", "run notion"]))

    def test_a_task_store_that_does_not_answer_is_no_empty_one(self):
        self.silent.add("gmail")
        rc, was, ran = self.go("install", "gmail")
        self.assertEqual((was, ran), ({"gmail": None}, ["status gmail"]))
        self.assertEqual(rc, 3)

    def test_the_other_steps_run_that_command_only(self):
        self.register("gmail")
        for step in ("status", "run", "remove"):
            self.assertEqual(self.go(step, "gmail"), (0, {"gmail": "current"}, [f"{step} gmail"]))
        self.rcs["status", "gmail"] = 3
        self.assertEqual(self.go("status", "gmail")[0], 3)

    def test_a_refused_request_asks_nobody(self):
        with mock.patch.object(elevate, "ask", side_effect=AssertionError):
            for argv in (["install", "chat.host.invalid"], ["install", "gmail", "--replace", "notion"],
                         ["status", "gmail", "--replace", "gmail"]):
                rc, out, err = run("elevated", *argv)
                self.assertEqual((rc, out), (2, ""))
                self.assertNotIn("host", err)

    def test_declined_and_an_error_of_the_child(self):
        for how, sent, want in (("declined", None, "declined"), ("done", {"error": "ValueError"}, "failed")):
            with mock.patch.object(elevate, "ask", return_value=(how, sent)):
                rc, out, _err = run("elevated", "install", "gmail")
            self.assertEqual((rc, json.loads(out)), (3, {"elevated": want, "apps": {}}))
        with mock.patch.object(setupkit, "_schedule_all", side_effect=ValueError(SECRET := "C:\\Users\\someone")):
            rc, out, err = run("elevated", "install", "gmail")
        self.assertEqual((rc, json.loads(out)["elevated"]), (3, "failed"))
        self.assertNotIn(SECRET, out + err)


@unittest.skipUnless(os.name == "nt", "Windows' ACLs")
class Protect(Folder):
    def setUp(self):
        super().setUp()
        (self.data / "raw" / "gmail").mkdir(parents=True)
        self.file = self.data / "raw" / "gmail" / "config.json"
        self.file.write_text("{}", encoding="utf-8")
        self.icacls("/reset")           # tempfile makes a protected folder: this one is as one made by hand

    def icacls(self, *args):
        subprocess.run([str(conf.system_dir() / "icacls.exe"), str(self.data), *args], check=True, capture_output=True)

    def go(self):
        rc, out, err = run("protect")
        return rc, json.loads(out) if out else err

    def test_the_acl_is_that_of_a_new_data_folder(self):
        self.icacls("/grant", "*S-1-1-0:(R)")
        with mock.patch.object(elevate, "ask", side_effect=AssertionError):         # this account may: nobody is asked
            self.assertEqual(self.go(), (0, {"elevated": None, "acl": "ok"}))
            rc, err = self.go()
        self.assertEqual(rc, 2)
        self.assertIn("as setup makes it", err)
        new = self.data / "new"
        new.mkdir()
        setup.protect(new)
        acl = precheck.acl_info([self.data, new, self.file])
        entries = {k: sorted((r["sid"], r["rights"], r["type"]) for r in v["rules"]) for k, v in acl.items()}
        self.assertEqual(entries[str(self.data)], entries[str(new)])
        self.assertEqual(entries[str(self.file)], entries[str(new)])          # the files below have it from the folder
        self.assertEqual(self.file.read_text(encoding="utf-8"), "{}")

    def test_without_the_right_to_an_administrator_does_it(self):
        protect = setup.protect

        def ask(argv):
            self.assertEqual(argv[-2:], ["_elevated", "protect"])
            with mock.patch.object(setup, "protect", protect), mock.patch.object(elevate, "answer"):
                B.main([*argv[-2:], "--answer", "x"])
            return "done", {"acl": None}
        with mock.patch.object(setup, "protect", side_effect=PermissionError):
            with mock.patch.object(elevate, "ask", return_value=("declined", None)):
                rc, said = self.go()
            self.assertEqual((rc, said["elevated"]), (3, "declined"))
            self.assertNotEqual(said["acl"], "ok")
            with mock.patch.object(elevate, "ask", ask):
                self.assertEqual(self.go(), (0, {"elevated": "done", "acl": "ok"}))

    def test_no_data_folder(self):
        with mock.patch.object(paths, "DATA_PARENT", self.data / "none"):
            self.assertEqual(self.go()[0], 2)
        self.assertFalse((self.data / "none").exists())
