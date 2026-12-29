# -*- coding: utf-8 -*-
r"""python -s -B <PROJECT>/tools/bootstrap.py tasks [install <name>... [--dry-run] [--replace]] -- the owner's tasks of
the wiki layer under \llm-wiki\ (llm.md 13.10). They run as the owner, only while the owner is signed in, hidden, with
ordinary rights: run this from the owner's own prompt, which need not be an administrator's.

  hub-sync          every 15 minutes: hub_sync.py of the installed llm-wiki-ingest skill
  wiki-ingest       daily at 03:00: its ingest_runner.py with --limit 150 (sends sources to the vault's engine)
  morning-brief     Monday to Friday at 06:57: the owner's <DATA_PARENT>\jobs\morning-brief\run.cmd (sends messages)
  schedule-refresh  Sunday at 21:00: the owner's <DATA_PARENT>\jobs\schedule-refresh\run.cmd (writes to Talk Calendar)

Without install: each task as it is registered: current, not registered, or what differs.
install registers the named ones and reads them back. A task that is current stays as it is; one that differs (a
disabled one too) is refused, and with it the whole command, unless --replace is given. A task whose script, run.cmd or
pythonw.exe is not there is refused always. --dry-run prints the definitions with masked paths and registers nothing.

On a Mac they are launchd's LaunchAgents llm-wiki.<name> (rawlayer/launchd.py), and the owner's program is run.sh.

Exit codes: 0 ok | 3 a task is not current | 2 refused or usage, nothing registered | 1 schtasks failed."""
import argparse
import collections
import datetime
import sys
from pathlib import Path
from typing import NamedTuple
from xml.sax.saxutils import escape

from tools import bootstrap as B
from tools.setupkit import registered


class Task(NamedTuple):
    start: str              # HH:MM, local time
    hours: int              # the time limit of a run
    trigger: str            # the element that holds the start
    repeats: str            # what follows the start in it
    script: tuple = ()      # of the llm-wiki-ingest skill, with its options; () = the owner's run.cmd
    starts: tuple = ()      # the same as launchd's StartCalendarInterval, on a Mac in the place of trigger and repeats


def _weekly(*days):
    return ("<ScheduleByWeek><WeeksInterval>1</WeeksInterval><DaysOfWeek>" + "".join(f"<{d} />" for d in days) +
            "</DaysOfWeek></ScheduleByWeek>")


TASKS = {
    "hub-sync": Task("06:00", 1, "TimeTrigger", "<Repetition><Interval>PT15M</Interval><StopAtDurationEnd>true"
                     "</StopAtDurationEnd></Repetition>", ("hub_sync.py",),
                     tuple({"Minute": m} for m in (0, 15, 30, 45))),
    "morning-brief": Task("06:57", 1, "CalendarTrigger",
                          _weekly("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"),
                          starts=tuple({"Weekday": d, "Hour": 6, "Minute": 57} for d in range(1, 6))),
    "schedule-refresh": Task("21:00", 2, "CalendarTrigger", _weekly("Sunday"),
                             starts=({"Weekday": 0, "Hour": 21, "Minute": 0},)),
    "wiki-ingest": Task("03:00", 5, "CalendarTrigger", "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>",
                        ("ingest_runner.py", "--limit", "150"), ({"Hour": 3, "Minute": 0},)),
}
# What Task Scheduler puts into every definition, and the defaults of its schema: neither makes a difference
IGNORED = ("RegistrationInfo/URI", "RegistrationInfo/Date", "RegistrationInfo/Author",
           "Settings/UseUnifiedSchedulingEngine")
DEFAULTS = {"Principals/Principal/RunLevel": "LeastPrivilege", "Triggers/TimeTrigger/Enabled": "true",
            "Triggers/CalendarTrigger/Enabled": "true", "Settings/Enabled": "true", "Settings/Hidden": "false",
            "Settings/AllowStartOnDemand": "true", "Settings/AllowHardTerminate": "true",
            "Settings/MultipleInstancesPolicy": "IgnoreNew", "Settings/DisallowStartIfOnBatteries": "true",
            "Settings/StopIfGoingOnBatteries": "true", "Settings/StartWhenAvailable": "false",
            "Settings/RunOnlyIfNetworkAvailable": "false", "Settings/RunOnlyIfIdle": "false",
            "Settings/WakeToRun": "false", "Settings/Priority": "7", "Settings/IdleSettings/Duration": "PT10M",
            "Settings/IdleSettings/WaitTimeout": "PT1H", "Settings/IdleSettings/StopOnIdleEnd": "true",
            "Settings/IdleSettings/RestartOnIdle": "false"}


def _owner():
    """The SID of the account this checkout belongs to, which must be the one that runs this process."""
    from rawlayer import conf  # noqa: PLC0415
    from rawlayer.capture import fsio  # noqa: PLC0415
    if B.MAC:
        from rawlayer import launchd  # noqa: PLC0415
        if why := launchd.refusal():
            raise B.Refused(why)
        return ""
    sid = fsio.token_user_sid()
    if sid is None or sid != conf.profile_sid(conf.settings().HOME_DIR):
        raise B.Refused("these tasks run as the owner of this checkout: run this from the owner's own account")
    return sid


def _action(name, task):
    """(program, arguments, folder) of the task's action, each file of which is there; on a Mac the arguments as a
    list."""
    from rawlayer import conf, schedule  # noqa: PLC0415
    home, data = Path(conf.settings().HOME_DIR), Path(conf.settings().DATA_PARENT)
    if not task.script:
        run = data / "jobs" / name / ("run.sh" if B.MAC else "run.cmd")
        if not run.is_file():
            raise B.Refused(f"{name}: there is no {run} yet (llm.md 13.10)")
        return ("/bin/sh", [run], run.parent) if B.MAC else (run, "", run.parent)
    python = Path(sys.executable) if B.MAC else Path(sys.executable).with_name("pythonw.exe")
    script = home / ".claude" / "skills" / "llm-wiki-ingest" / "scripts" / task.script[0]
    if problem := schedule.python_problem(python):
        raise B.Refused(f"{name}: {python}: {problem}")
    if not script.is_file():
        raise B.Refused(f"{name}: the llm-wiki-ingest skill is not installed: tools/bootstrap.py agents install")
    if B.MAC:
        return python, ["-s", "-B", script, *task.script[1:]], script.parent
    return python, " ".join(["-s -B", f'"{script}"', *task.script[1:]]), script.parent


def definition(name, sid, now=None):
    """The Task Scheduler definition (schema 1.3) of one of TASKS for the account sid, on a Mac that of its
    LaunchAgent."""
    from rawlayer.schedule import NS  # noqa: PLC0415
    task = TASKS[name]
    program, arguments, folder = _action(name, task)
    if B.MAC:
        from rawlayer import launchd  # noqa: PLC0415
        return launchd.definition(_path(name), sys.executable, [program, *arguments], folder, list(task.starts),
                                  task.hours)
    now = now or datetime.datetime.now().astimezone()
    start = datetime.datetime.combine(now, datetime.time.fromisoformat(task.start), now.tzinfo)
    arguments = f"      <Arguments>{escape(arguments)}</Arguments>\n" if arguments else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="{NS}">
  <Triggers>
    <{task.trigger}>
      <StartBoundary>{start.isoformat()}</StartBoundary>
      {task.repeats}
    </{task.trigger}>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{sid}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT{task.hours}H</ExecutionTimeLimit>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(program))}</Command>
{arguments}      <WorkingDirectory>{escape(str(folder))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def facts(xml):
    """What a definition says: a Counter of (element, value) without IGNORED and DEFAULTS; of the start its time of day,
    paths as Windows compares them."""
    from rawlayer import schedule  # noqa: PLC0415
    out = collections.Counter()

    def walk(node, at):
        for child in node:
            name = at + child.tag.rpartition("}")[2]
            if len(child):
                walk(child, name + "/")
                continue
            value = (child.text or "").strip()
            if name.endswith("/StartBoundary"):
                value = value.partition("T")[2][:5]
            elif name.endswith(("/Command", "/WorkingDirectory")):
                value = schedule._path_key(value)
            elif name.endswith("/Arguments"):
                value = tuple(schedule._path_key(t) if Path(t).is_absolute() else t for t in schedule._argv(value))
            if name not in IGNORED and DEFAULTS.get(name) != value:
                out[name, value] += 1
    walk(schedule._root(xml), "")
    return out


def differences(xml, want):
    """The elements in which two definitions differ, by their last name."""
    if B.MAC:
        from rawlayer import launchd  # noqa: PLC0415
        return launchd.differences(xml, want)
    a, b = facts(xml), facts(want)
    return sorted({name.rpartition("/")[2] for name, _value in (a - b) + (b - a)})


def _changes(name, xml, want):
    """differences of a registered task. On a Mac also whether launchd has it loaded, which its file does not say."""
    if B.MAC:
        from rawlayer import launchd  # noqa: PLC0415
        return differences(xml, want) + ["enabled"] * (launchd.loaded(_path(name)) is None)
    return differences(xml, want)


def _path(name):
    return B.WIKI_FOLDER + name


def show(sid):
    rc = 0
    for name in TASKS:
        back = registered(_path(name))
        if back is None:
            said = "not registered"
        else:
            try:
                diff = _changes(name, back, definition(name, sid))
                said = f"differs from this command's: {', '.join(diff)}" if diff else "current"
            except B.Refused as e:
                said = f"registered; {e}"
        rc = rc if said == "current" else 3
        B._out(f"tasks: {name:<16}  {said}")
    return rc


def install(names, sid, dry_run, replace):
    from rawlayer import schedule  # noqa: PLC0415
    want = {name: definition(name, sid) for name in dict.fromkeys(names)}
    if dry_run:
        for xml in want.values():
            B._out((xml.replace(sid, "<sid>") if sid else xml).rstrip("\n"))
        return 0
    there = {name: registered(_path(name)) for name in want}
    diff = {name: _changes(name, there[name], xml) for name, xml in want.items() if there[name]}
    if any(diff.values()) and not replace:
        said = "; ".join(f"{_path(name)} is there and differs ({', '.join(d)})" for name, d in diff.items() if d)
        raise B.Refused(f"{said}: --replace registers it anew")
    rc = 0
    for name, xml in want.items():
        if diff.get(name) == []:
            B._out(f"tasks: {name}: current, left as it is")
            continue
        failed, back = schedule.register(_path(name), xml), None
        if not failed:
            back, failed = schedule._definition(_path(name))
        left = differences(back, xml) if back else []
        B._out(f"tasks: {name}: " + (f"registering or reading it back failed ({failed})" if failed else
                                     f"registered, but it reads back otherwise: {', '.join(left)}" if left else
                                     "registered"))
        rc = 1 if failed or rc == 1 else 3 if left else rc
    return rc


def main(argv):
    ap = B.Parser(prog="tools/bootstrap.py tasks", description=__doc__,
                  formatter_class=argparse.RawDescriptionHelpFormatter)
    p = ap.add_subparsers(dest="action").add_parser("install")
    p.add_argument("names", nargs="+", choices=TASKS, metavar="name")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--replace", action="store_true")
    a = ap.parse_args(argv)
    return B.guarded(lambda: install(a.names, _owner(), a.dry_run, a.replace) if a.action else show(_owner()))
