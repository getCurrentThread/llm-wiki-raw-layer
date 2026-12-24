# -*- coding: utf-8 -*-
"""bootstrap.py tasks (tools/wikitasks.py) against made-up answers of schtasks: the definitions are those that the
owner's PC had registered with the PowerShell block this command replaced (its exports, with made-up folders and
account)."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import conf, schedule
from rawlayer.capture import fsio
from tests.tools.test_bootstrap import run
from tools import bootstrap as B
from tools import wikitasks as T

SID = "S-1-5-21-1-2-3-1001"
# The exports of 2026-12-24
EXPORT = r'''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <URI>\llm-wiki\{name}</URI>
  </RegistrationInfo>
  <Principals>
    <Principal id="Author">
      <UserId>{sid}</UserId>
      <LogonType>InteractiveToken</LogonType>
    </Principal>
  </Principals>
  <Settings>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>{limit}</ExecutionTimeLimit>
    <Hidden>true</Hidden>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <StartWhenAvailable>true</StartWhenAvailable>
    <IdleSettings>
      <Duration>PT10M</Duration>
      <WaitTimeout>PT1H</WaitTimeout>
      <StopOnIdleEnd>true</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
  </Settings>
  <Triggers>
    {trigger}
  </Triggers>
  <Actions Context="Author">
    <Exec>
      <Command>{pythonw}</Command>
      <Arguments>-s -B "{scripts}\{arguments}</Arguments>
      <WorkingDirectory>{scripts}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
'''
TASKS = {
    "hub-sync": {"limit": "PT1H", "arguments": 'hub_sync.py"', "trigger": """<TimeTrigger>
      <StartBoundary>2026-12-22T06:00:00+09:00</StartBoundary>
      <Repetition>
        <Interval>PT15M</Interval>
        <StopAtDurationEnd>true</StopAtDurationEnd>
      </Repetition>
    </TimeTrigger>"""},
    "wiki-ingest": {"limit": "PT5H", "arguments": 'ingest_runner.py" --limit 150', "trigger": """<CalendarTrigger>
      <StartBoundary>2026-12-22T03:00:00+09:00</StartBoundary>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>"""},
}


@unittest.skipUnless(os.name == "nt", "Task Scheduler")
class Tasks(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-O'홍 "))).resolve()
        self.scripts = self.home / ".claude" / "skills" / "llm-wiki-ingest" / "scripts"
        self.scripts.mkdir(parents=True)
        for name in ("hub_sync.py", "ingest_runner.py"):
            (self.scripts / name).touch()
        python = self.home / "py" / "python.exe"
        python.parent.mkdir()
        python.with_name("pythonw.exe").touch()
        self.store, self.created, self.denied, self.edit = {}, [], False, lambda xml: xml
        for target, name, value in ((conf.settings(), "HOME_DIR", self.home),
                                    (conf.settings(), "DATA_PARENT", self.home / "data"),
                                    (conf, "profile_sid", lambda home: SID if home == self.home else None),
                                    (fsio, "token_user_sid", lambda: self.sid), (T.sys, "executable", str(python)),
                                    (schedule, "schtasks", self.schtasks)):
            self.enterContext(mock.patch.object(target, name, value))
        self.sid = SID
        B._MASKS = None
        self.addCleanup(setattr, B, "_MASKS", None)

    def schtasks(self, verb, _tn, task, *more):
        name = task.removeprefix("\\llm-wiki\\")
        if verb == "/Create":
            self.created.append(name)
            if self.denied:
                return 1, "", "ERROR: Access is denied."
            self.store[name] = self.edit(Path(more[1]).read_text(encoding="utf-16"))
            return 0, "", ""
        return (0, self.store[name], "") if name in self.store else (1, "", "ERROR: The system cannot find the file")

    def export(self, name):
        return EXPORT.format(name=name, sid=SID, pythonw=self.home / "py" / "pythonw.exe", scripts=self.scripts,
                             **TASKS[name])

    def tasks(self):
        rc, out, _err = run("tasks")
        return rc, {ln.split()[1]: ln.split(None, 2)[2] for ln in out.splitlines()}

    def owners(self, *names):
        for name in names:
            (self.home / "data" / "jobs" / name).mkdir(parents=True)
            (self.home / "data" / "jobs" / name / "run.cmd").touch()

    def test_the_tasks_registered_before_this_command_are_current(self):
        self.store = {name: self.export(name) for name in TASKS}
        self.assertEqual(self.tasks(), (3, {"hub-sync": "current", "wiki-ingest": "current",
                                            "morning-brief": "not registered", "schedule-refresh": "not registered"}))
        for more in ([], ["--replace"]):
            self.assertEqual(run("tasks", "install", *TASKS, *more)[0], 0)
        self.assertEqual(self.created, [])

    def test_every_change_of_one_of_them_is_named(self):
        for old, new, named in (("PT15M", "PT30M", "Interval"), ("T06:00", "T07:00", "StartBoundary"),
                                ("PT1H</Exec", "PT3H</Exec", "ExecutionTimeLimit"), (SID, "S-1-5-18", "UserId"),
                                ("InteractiveToken", "S4U", "LogonType"), ("<Hidden>true", "<Hidden>false", "Hidden"),
                                ("    <Hidden>", "    <Enabled>false</Enabled><Hidden>", "Enabled"),
                                ("</LogonType>", "</LogonType><RunLevel>HighestAvailable</RunLevel>", "RunLevel"),
                                ("hub_sync.py", "other.py", "Arguments"), ("pythonw.exe", "python.exe", "Command"),
                                ("<Triggers>", "<Triggers><LogonTrigger><Delay>PT1M</Delay></LogonTrigger>", "Delay"),
                                ("PT10M", "PT20M", "Duration")):
            with self.subTest(named):
                xml = self.export("hub-sync")
                self.assertIn(old, xml)
                self.store["hub-sync"] = xml.replace(old, new)
                self.assertEqual(self.tasks()[1]["hub-sync"], f"differs from this command's: {named}")

    def test_install_registers_what_is_not_there_and_replaces_only_when_told(self):
        self.store["hub-sync"] = self.export("hub-sync")
        rc, out, err = run("tasks", "install", "hub-sync", "wiki-ingest")
        self.assertEqual((rc, err, self.created), (0, "", ["wiki-ingest"]))
        self.assertNotIn(str(self.home), out)
        self.assertEqual(self.tasks()[1]["wiki-ingest"], "current")
        self.created.clear()
        self.store = {"hub-sync": self.export("hub-sync").replace("PT15M", "PT30M")}
        rc, _out, err = run("tasks", "install", "wiki-ingest", "hub-sync")
        self.assertEqual((rc, self.created), (2, []))
        self.assertIn("hub-sync is there and differs (Interval)", err)
        self.assertEqual(run("tasks", "install", "wiki-ingest", "hub-sync", "--replace")[0], 0)
        self.assertEqual(self.created, ["wiki-ingest", "hub-sync"])
        self.assertEqual(self.tasks()[1]["hub-sync"], "current")

    def test_a_task_that_would_not_run_is_refused(self):
        self.assertEqual([run("tasks", "install", name)[0] for name in ("morning-brief", "schedule-refresh")], [2, 2])
        (self.scripts / "hub_sync.py").unlink()
        self.assertEqual(run("tasks", "install", "wiki-ingest", "hub-sync")[0], 2)
        self.sid = "S-1-5-18"
        self.assertEqual(run("tasks", "install", "wiki-ingest")[0], 2)
        self.assertEqual(self.created, [])

    def test_the_owners_own_commands(self):
        self.owners("morning-brief", "schedule-refresh")
        self.assertEqual(run("tasks", "install", "morning-brief", "schedule-refresh")[0], 0)
        weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
        for name, start, limit, days in (("morning-brief", "06:57", "PT1H", weekdays),
                                         ("schedule-refresh", "21:00", "PT2H", ["Sunday"])):
            job = self.home / "data" / "jobs" / name
            root = schedule._root(self.store[name])
            at = {el.tag.rpartition("}")[2]: el for el in root.iter()}
            self.assertEqual((at["Command"].text, at["WorkingDirectory"].text, "Arguments" in at),
                             (str(job / "run.cmd"), str(job), False))
            self.assertEqual((at["StartBoundary"].text[11:16], at["ExecutionTimeLimit"].text), (start, limit))
            self.assertEqual([d.tag.rpartition("}")[2] for d in at["DaysOfWeek"]], days)

    def test_dry_run_names_no_folder_and_no_account_and_registers_nothing(self):
        rc, out, _err = run("tasks", "install", "wiki-ingest", "--dry-run")
        self.assertEqual((rc, self.created), (0, []))
        self.assertIn(r"<HOME>\.claude\skills\llm-wiki-ingest\scripts\ingest_runner.py", out)
        for private in (str(self.home), SID):
            self.assertNotIn(private, out)

    def test_a_registration_that_failed_or_reads_back_otherwise(self):
        self.edit = lambda xml: xml.replace("<Hidden>true", "<Hidden>false")
        rc, out, _err = run("tasks", "install", "hub-sync")
        self.assertEqual(rc, 3)
        self.assertIn("reads back otherwise: Hidden", out)
        self.denied = True
        rc, out, _err = run("tasks", "install", "wiki-ingest")
        self.assertEqual(rc, 1)
        self.assertIn("Access is denied", out)
