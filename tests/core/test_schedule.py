# -*- coding: utf-8 -*-
"""manage.py schedule (rawlayer/schedule.py): the task definition, its read-back comparison, which registered action is
this project's, install / status / check against FakeTasks, an in-memory stand-in for schtasks.exe (nothing touches the
real task store); collect refused as LocalSystem; check's replays."""
import builtins
import contextlib
import datetime
import importlib
import io
import itertools
import os
import re
import sqlite3
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

from rawlayer import cli, registry, schedule
from rawlayer.capture import precheck
from rawlayer.capture.config import ConfigError
from rawlayer.commands import check as check_command
from rawlayer.commands import collect as collect_command
from rawlayer.core import capture, ledger
from tests.core import appfix as h
from tests.core import toyfix as T

GOOD = {"task": "\\toy-folder\\toy-capture", "start": "01:14", "every_hours": 3, "limit_hours": 2,
        "description": "toy: capture every 3 h"}
TMP = Path(tempfile.gettempdir())
TOYS = {"toy": T.TOY, "toy2": T.TOY2}


def run(*argv, entry=schedule.main):
    """entry(argv) -> (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = entry([os.fspath(a) for a in argv])
    return rc, out.getvalue(), err.getvalue()


def read_back(xml_text):
    """What `schtasks /Query /XML` prints for a registered definition: Task Scheduler's element order, schema defaults dropped, its own elements added."""
    t = xml_text.replace("\r\n", "\n")
    rep = re.search(r"\n *<Repetition>.*?</Repetition>", t, re.S)
    t = t.replace(rep.group(0), "").replace("<CalendarTrigger>", "<CalendarTrigger>" + rep.group(0), 1)
    for default in ("<Enabled>true</Enabled>", "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>",
                    "<StopAtDurationEnd>false</StopAtDurationEnd>"):
        t = re.sub(r"\n *" + re.escape(default), "", t)
    t = t.replace("</Description>", "</Description>\n    <URI>\\x</URI>", 1)
    t = t.replace("</Settings>", "  <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>\n  </Settings>", 1)
    return t.replace("\n", "\r\r\n")


class FakeTasks:
    """schtasks.exe for one task store: /Create /XML, /Query [/XML | /FO CSV /V /NH]."""

    def __init__(self):
        self.calls, self.files, self.xml = [], [], None
        self.fail = {}                  # verb -> (rc, out, err)
        self.edit = None                # applied to the definition as it is registered

    def verbs(self):
        return [c[0] for c in self.calls]

    def __call__(self, *args):
        self.calls.append(args)
        verb = args[0]
        if verb in self.fail:
            return self.fail[verb]
        if verb == "/Create":
            path = Path(args[args.index("/XML") + 1])
            self.files.append((path, path.read_bytes()))
            self.xml = read_back(self.files[-1][1].decode("utf-16"))
            self.xml = self.edit(self.xml) if self.edit else self.xml
            return 0, "SUCCESS: created.\r\n", ""
        if self.xml is None:
            return 1, "", "ERROR: The system cannot find the file specified.\r\r\n"
        if verb == "/Query" and "/XML" in args:
            return 0, self.xml, ""
        if verb == "/Query":            # the command line field keeps its quotes unescaped, as schtasks prints it
            return 0, (f'"HOST","{args[2]}","N/A","Ready","Interactive/Background","2026-10-05 11:14:00","0","N/A",'
                       f'"{TMP / "py.exe"} -s -B "{TMP / "a b" / "manage.py"}" capture toy","{TMP / "a b"}","d",'
                       '"Enabled","Disabled"\r\n'), ""
        raise AssertionError(f"unexpected schtasks call {args}")


class TestDefinition(unittest.TestCase):
    PY, PROJECT, CONFIG = str(TMP / "Py 3" / "python.exe"), str(TMP / "work dir" / "proj"), str(TMP / "data root" / "config.json")

    def test_the_task_runs_capture_as_system_and_the_read_back_names_every_difference(self):
        xml = schedule.task_xml(schedule.parse({**GOOD, "description": "a & <b>"}), self.PY, self.PROJECT, "toy", self.CONFIG,
                                today=datetime.date(2026, 10, 5))
        root = ET.fromstring(re.sub(r"^<\?xml[^>]*\?>", "", xml))
        for path, want in (("Actions/Exec/Command", self.PY),
                           ("Actions/Exec/Arguments", f'-s -B "{Path(self.PROJECT, "manage.py")}" capture toy --config "{self.CONFIG}"'),
                           ("Actions/Exec/WorkingDirectory", self.PROJECT), ("Principals/Principal/UserId", "S-1-5-18"),
                           ("Principals/Principal/RunLevel", "HighestAvailable"),
                           ("Triggers/CalendarTrigger/StartBoundary", "2026-10-05T01:14:00"),
                           ("Triggers/CalendarTrigger/Repetition/Interval", "PT3H"), ("Settings/ExecutionTimeLimit", "PT2H"),
                           ("Settings/MultipleInstancesPolicy", "IgnoreNew"), ("Settings/StartWhenAvailable", "true"),
                           ("RegistrationInfo/Description", "a & <b>")):
            self.assertEqual(root.findtext("/".join("t:" + p for p in path.split("/")), namespaces={"t": schedule.NS}), want, path)
        back = read_back(xml)
        self.assertEqual(schedule.differences(back, xml), [])
        self.assertEqual(schedule.differences(back.replace("2026-10-05T01:14:00", "2027-01-02T01:14:00+09:00"), xml), [])
        for name, changed in {
                "interval": back.replace("PT3H", "PT4H"), "arguments": back.replace(" capture toy --config", " other toy --config"),
                "enabled": back.replace("</Settings>", "<Enabled>false</Enabled></Settings>"),
                "user": back.replace("S-1-5-18", "S-1-5-21-1"),
                "triggers": back.replace("</Triggers>", "<BootTrigger/></Triggers>")}.items():
            with self.subTest(name=name):
                self.assertEqual(schedule.differences(changed, xml), [name])

    CASES = 400

    def test_only_this_projects_capture_action_is_current(self):
        """for all registered Arguments (each token quoted or not, the project's manage.py spelled in ways Windows
        treats as the same or another one, the command capture, collect or another word, the flags, an extra token)
        and a definition otherwise equal or not: the state is foreign unless the action is exactly -s -B <this
        project's manage.py> capture <app> --config <any config>, else current or differs as the rest of the
        definition is (b9e97e0, 9f0d96e)."""
        seen = {"current": 0, "differs": 0, "foreign": 0, "respelled": 0, "split": 0}
        nt = os.name == "nt"

        def check(rng):
            project = Path(rng.choice((self.PROJECT, str(TMP / "proj2"))))
            mp = str(project / "manage.py")
            spellings = [(mp, True), (mp.replace("\\", "/"), True), (mp.upper(), nt), (mp.lower(), nt),
                         (str(project / "." / "x" / ".." / "manage.py"), True), (str(project.parent / "other" / "manage.py"), False),
                         (str(project / "manage.pyw"), False)]
            mp_text, same = rng.choice(spellings)
            seen["respelled"] += same and mp_text != mp
            flags = rng.choice([["-s", "-B"]] * 4 + [["-S", "-B"], ["-B", "-s"], ["-s"]])
            command, app = rng.choice(["capture"] * 4 + ["collect", "Capture", "search"]), rng.choice(["toy"] * 4 + ["toy2"])
            config = rng.choice((self.CONFIG, self.CONFIG.lower(), "config.json", str(TMP / "c d" / "x.json")))
            tokens = flags + [mp_text, command, app, "--config", config] + rng.choice([[]] * 5 + [["--rebuild-index"]])
            shown, parsed = [], []          # parsed: the argv Windows makes of the text
            for t in tokens:
                quote = rng.random() < (0.9 if " " in t else 0.3)
                shown.append(f'"{t}"' if quote else t)
                parsed += [t] if quote else t.split()
            seen["split"] += len(parsed) != len(tokens)
            ours = parsed[:2] == ["-s", "-B"] and len(parsed) == 7 and parsed[3:6] == ["capture", "toy", "--config"] \
                and same and parsed[2] == mp_text
            changed = rng.random() < 0.3
            xml = schedule.task_xml(schedule.parse(GOOD), self.PY, project, "toy", self.CONFIG)
            xml = re.sub(r"<Arguments>.*?</Arguments>", lambda m: f"<Arguments>{escape(rng.choice((' ', '  ')).join(shown))}"
                         "</Arguments>", xml)
            back = read_back(xml.replace("PT3H", "PT4H") if changed else xml)
            with mock.patch.multiple(schedule, _project=lambda: project, _windows=lambda: True):
                got = schedule.definition_state(schedule.parse(GOOD), "toy", back)["definition"]
            want = "foreign" if not ours else "differs" if changed else "current"
            seen[want] += 1
            self.assertEqual(got, want, " ".join(shown))
        h.forall(check, self.CASES)
        self.assertTrue(min(seen.values()) >= 10, seen)


class Case(T.ToyCase):
    """The toy app as the only app, and the machine replaced: schedule = GOOD, elevated Windows, passing precheck, schtasks = self.tasks."""
    STANDARD = False

    def setUp(self):
        super().setUp()
        self.fx.set_cfg(toy_system=True)
        self.tasks = FakeTasks()
        self.elevated = True
        for target, kw in ((schedule, {"_schedule_value": lambda app: GOOD, "_windows": lambda: True,
                                       "elevated": lambda: self.elevated, "schtasks": self.tasks}),
                           (registry, {"discover": lambda: ["toy"], "select": lambda app: registry.get(),
                                       "app_registry": lambda app: registry.load([TOYS[app]])}),
                           (precheck, {"check": lambda data_root: None})):
            for name, value in kw.items():
                p = mock.patch.object(target, name, value)
                p.start()
                self.addCleanup(p.stop)

    def install(self, *extra):
        return run("install", "toy", "--config", self.fx.config_path, *extra)


class TestInstall(Case):
    def test_registers_reads_back_and_starts_and_exits_3_or_1_when_it_cannot(self):
        rc, _out, err = self.install()
        self.assertEqual((rc, err, self.tasks.verbs()), (0, "", ["/Create", "/Query"]))
        path, data = self.tasks.files[0]
        self.assertEqual(data[:2], b"\xff\xfe")                  # UTF-16 with a BOM, as the declaration says
        self.assertFalse(path.exists())                          # the definition file is removed
        self.tasks.calls.clear()
        self.elevated = False                                    # --dry-run needs no elevation and registers nothing
        self.assertEqual((self.install("--dry-run")[0], self.tasks.calls), (0, []))
        self.elevated = True
        self.tasks.edit = lambda x: x.replace("PT3H", "PT4H")    # a definition read back otherwise
        rc, _out, err = self.install()
        self.assertEqual(rc, 3)
        self.assertIn("differs: interval", err)
        self.tasks.edit, self.tasks.fail["/Create"] = None, (1, "", "ERROR: Access is denied.\r\n")
        self.assertEqual(self.install()[0], 1)

    def test_refusals_register_nothing(self):
        patch = lambda target, name, value: lambda stack: stack.enter_context(mock.patch.object(target, name, value))  # noqa: E731
        cases = {
            "not elevated": (lambda stack: setattr(self, "elevated", False), "elevated prompt"),
            "app check": (lambda stack: self.fx.set_cfg(toy_system=False), "app toy: toy_system must be true"),
            "config": (lambda stack: self.fx.config_path.unlink(), "config refused (config unreadable)"),
            "precheck": (patch(precheck, "check", mock.Mock(side_effect=ConfigError("data root ACL entry"))),
                         "config refused (data root ACL entry)"),
            "no schedule": (patch(schedule, "_schedule_value", lambda app: None), "toy has no schedule"),
            "malformed": (patch(schedule, "_schedule_value", lambda app: {"task": 1}), "toy: schedule"),
        }
        for name, (arrange, message) in cases.items():
            with self.subTest(case=name), contextlib.ExitStack() as stack:
                self.fx.write_config(toy_system=True)
                self.elevated = True
                arrange(stack)
                rc, _out, err = self.install()
                self.assertEqual(rc, 2)
                self.assertIn(message, err)
                self.assertNotIn("/Create", self.tasks.verbs())


class TestStatus(Case):
    def test_a_failing_step_needs_attention_though_the_last_result_is_ok(self):
        """The command's exit code (Last Result) is the capture step's: an index that stops at a defect shows only in task.log."""
        self.install()
        reports = self.fx.data_root / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        (reports / "task.log").write_text("run\n2026-10-05T01:00:00Z step=capture rc=0 seconds=9\n"
                                          "2026-10-05T01:00:09Z step=index rc=1 seconds=1\n  stderr: x\n",
                                          encoding="utf-8", newline="\n")
        rc, out, _err = run("status", "toy")
        self.assertEqual(rc, 3)
        self.assertIn("step=index rc=1 seconds=1   <- not ok", out)


class TestManage(Case):
    def check(self, *argv):
        return run("check", *argv, entry=cli.main)

    def test_check_of_several_apps(self):
        with mock.patch.object(registry, "discover", lambda: ["toy", "toy2"]):
            rc, _out, err = self.check()
            self.assertEqual(rc, 1)
            self.assertIn("toy and toy2 register the same task", err)
            other = {**GOOD, "task": "\\toy-folder\\other", "start": "04:14", "every_hours": 6}
            with mock.patch.object(schedule, "_schedule_value", lambda app: GOOD if app == "toy" else other):
                rc, out, err = self.check()
            self.assertEqual((rc, err), (0, ""))
            self.assertIn("note: schedule: toy and toy2 start at the same minute (04:14, 10:14, 16:14, 22:14)", out)

    def test_fire_minutes_are_every_start_of_a_day(self):
        """for every interval: a start each `every_hours` hours for the day the definition's Repetition lasts."""
        for every in range(1, 25):
            found = check_command.fire_minutes(schedule.parse({**GOOD, "every_hours": every}))
            self.assertEqual(found, {(74 + 60 * h) % 1440 for h in range(24) if h % every == 0}, every)

    def test_check_runs_at_most_one_replay(self):
        """for every config (accepted, refused as malformed, refused for another app's ledger, missing), given with
        --config or the default, with --rebuild-state or not: at most one replay runs, a full rebuild exactly when
        --rebuild-state was given and the config was accepted; a refused config runs none and exits 2, a missing one
        exits 1 when --rebuild-state asked for a rebuild (6b08452, e331b2b)."""
        path, good = self.fx.config_path, self.fx.config_path.read_bytes()
        states = {"accepted": lambda: None, "malformed": lambda: path.write_bytes(b'{"v": 1,'),
                  "foreign": lambda: None, "missing": path.unlink}
        for state, given, rebuild in itertools.product(states, (True, False), (True, False)):
            with self.subTest(state=state, given=given, rebuild=rebuild):
                path.write_bytes(good)
                states[state]()
                with mock.patch.object(capture, "main", return_value=0) as replay, \
                        mock.patch.object(check_command, "default_config", lambda app: path), \
                        mock.patch.object(ledger, "foreign_origins", return_value=["toy_x"] if state == "foreign" else []):
                    rc, _out, _err = self.check("toy", *(["--config", path] if given else []),
                                                *(["--rebuild-state"] if rebuild else []))
                accepted, refused = state == "accepted", state in ("malformed", "foreign") or (state == "missing" and given)
                self.assertEqual([(c.args[0], c.kwargs) for c in replay.call_args_list],
                                 [("replay", {"check": not rebuild})] if accepted else [])
                self.assertEqual(rc, 2 if refused else 1 if not accepted and rebuild else 0)

    def test_collect_as_localsystem_reads_and_writes_nothing(self):
        """for the arguments a task registered under the old collect name may carry: collect run as LocalSystem exits 2
        before it opens a file or a database, and the data root is unchanged (b9e97e0, 9f0d96e)."""
        importlib.import_module("rawlayer.commands.collect")        # imported before open() is a trap
        touched = mock.Mock(side_effect=AssertionError("collect touched a file"))
        before = T.names(self.fx.data_root)
        for extra in ([], ["--config", self.fx.config_path], ["--config", self.fx.config_path, "--prune"], ["--dry-run"],
                      ["--project", self.fx.base, "--since", "2026-01"]):
            with self.subTest(extra=extra), mock.patch.object(collect_command, "is_system", return_value=True), \
                    mock.patch.object(builtins, "open", touched), mock.patch.object(io, "open", touched), \
                    mock.patch.object(sqlite3, "connect", touched):
                rc, out, _err = run("collect", "toy", *extra, entry=cli.main)
            self.assertEqual(rc, 2)
            self.assertIn("running as LocalSystem", out)
        touched.assert_not_called()
        self.assertEqual(T.names(self.fx.data_root), before)
        with mock.patch.object(collect_command.fsio, "token_user_sid", return_value="S-1-5-18"):
            self.assertTrue(collect_command.is_system())

    def test_this_projects_schedules_are_well_formed(self):
        """Whatever this project's own apps say (no stand-ins here): no schedule, or a valid one."""
        for app in registry.discover():
            with self.subTest(app=app):
                s = schedule.task_settings(app)
                self.assertTrue(s is None or isinstance(s, schedule.Schedule))
