# -*- coding: utf-8 -*-
"""The scheduled tasks on a Mac: what rawlayer/schedule.py (the apps) and tools/wikitasks.py (the wiki layer) do with
Windows' Task Scheduler, here with launchd's LaunchAgents. A task `\\folder\\name` is the agent `folder.name`, one file
~/Library/LaunchAgents/folder.name.plist.

An agent runs as the owner with ordinary rights, only while the owner is signed in: launchd loads the files of that
folder at each sign-in. A start missed in sleep runs once at the wake, one missed while the Mac was off or nobody signed
in does not; a start while a run is still going is ignored. launchd has no time limit for a run, so each program is
started by LIMIT, which lets the kernel end it (SIGALRM); launchd then ends what it left in its process group.

launchd remembers of a job, since the last sign-in only, whether it runs, how many runs it began and how the last one
ended (`launchctl list`, `launchctl print`), but no times."""
import os
import plistlib
import re
import signal
import subprocess
from pathlib import Path

from . import conf
from .capture import fsio

LAUNCHCTL = "/bin/launchctl"
# launchd gives a job /usr/bin:/bin:/usr/sbin:/sbin: Homebrew's folders hold the git, claude or codex of many
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# <seconds> <program> <its arguments>: an alarm outlives the exec, and ends a program that does not expect one
LIMIT = "import os, signal, sys; signal.alarm(int(sys.argv[1])); os.execv(sys.argv[2], sys.argv[2:])"
_PID = re.compile(r'"PID" = ([0-9]+);')
_STATUS = re.compile(r'"LastExitStatus" = (-?[0-9]+);')
_RUNS = re.compile(r"^\s*runs = ([0-9]+)$", re.M)
# schedule.RESULTS' codes for what launchd says in another way
RUNNING, NEVER, ENDED, NOT_FOUND = 0x41301, 0x41303, 0x41306, 0x80070002
_CANNOT_START = 78          # EX_CONFIG: what launchd gives as the exit code of a program it cannot start


def label(task):
    return task.strip("\\").replace("\\", ".")


def _folder():
    return Path(conf.settings().HOME_DIR, "Library", "LaunchAgents")


def file(task):
    return _folder() / f"{label(task)}.plist"


def refusal():
    """Why this process may not change the owner's agents, None when it may."""
    uid = os.getuid()
    if uid == 0 or uid != os.stat(conf.settings().HOME_DIR).st_uid:
        return "these tasks run as the owner of this checkout: run this from the owner's own account, without sudo"
    return None


def _launchctl(*args):
    """(rc, stdout, stderr)"""
    try:
        p = subprocess.run([LAUNCHCTL, *args], capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, "", f"launchctl could not run ({type(e).__name__})"
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def _said(rc, *texts):
    lines = [ln.strip() for t in texts for ln in t.splitlines() if ln.strip()]
    return f"launchctl rc={rc}: {(lines or ['no message'])[0][:300]}"


def _domain(task=None):
    return f"gui/{os.getuid()}" + (f"/{label(task)}" if task else "")


# ---- the definition, a property list as text

def every(start, hours):
    """The starts of a day, from `start` (HH:MM) on each `hours` hours."""
    h, m = map(int, start.split(":"))
    return [{"Hour": hour, "Minute": m} for hour in sorted((h + n) % 24 for n in range(0, 24, hours))]


def definition(task, python, argv, folder, starts, limit_hours):
    """The agent that runs `argv` in `folder` at each of `starts` (StartCalendarInterval: launchd.plist(5)); `python`
    runs LIMIT."""
    return plistlib.dumps({
        "Label": label(task),
        "ProgramArguments": [str(x) for x in (python, "-I", "-c", LIMIT, limit_hours * 3600, *argv)],
        "WorkingDirectory": str(folder), "StartCalendarInterval": starts,
        "EnvironmentVariables": {"PATH": PATH}}).decode("utf-8")


def parse(text):
    """The definition as a dict; ValueError when it is none."""
    try:
        found = plistlib.loads(text.encode("utf-8"))
    except Exception:  # noqa: BLE001 -- expat's error is no ValueError
        raise ValueError("not a property list") from None
    if not isinstance(found, dict):
        raise ValueError("not a property list of an agent")
    return found


def differences(actual, expected):
    """The names of the keys in which two definitions differ."""
    a, b = parse(actual), parse(expected)
    return sorted(key for key in a.keys() | b.keys() if a.get(key) != b.get(key))


def program(text):
    """(the program and its arguments, without LIMIT; whether LIMIT starts them) of a definition."""
    argv = parse(text).get("ProgramArguments")
    argv = argv if isinstance(argv, list) and all(isinstance(x, str) for x in argv) else []
    if argv[1:4] == ["-I", "-c", LIMIT] and len(argv) > 5:
        return argv[5:], True
    return argv, False


# ---- launchd

def read(task):
    """(the definition that is registered, None), or (None, why not)."""
    try:
        text = file(task).read_text(encoding="utf-8")
        parse(text)
    except FileNotFoundError:
        return None, f"there is no {file(task).name} in ~/Library/LaunchAgents"
    except (OSError, ValueError) as e:
        return None, f"launchd's file {file(task).name} cannot be read ({type(e).__name__})"
    return text, None


def loaded(task):
    """What launchd says of the agent, None when it is not loaded: the owner took it out, or turned it off in the login
    items of System Settings."""
    rc, out, _err = _launchctl("list", label(task))
    return out if rc == 0 else None


def register(task, text):
    """Write the agent's file and load it, in the place of one that is there. Why it failed, or None."""
    if why := refusal():
        return why
    path = file(task)
    if why := _unload(task):
        return why
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fsio.atomic_write(path, text.encode("utf-8"))
        path.chmod(0o644)           # launchd refuses one that others may write
    except OSError as e:
        return f"{path.name} could not be written ({type(e).__name__})"
    rc, out, err = _launchctl("bootstrap", _domain(), str(path))
    return None if rc == 0 else _said(rc, err, out)


def _unload(task):
    """End the agent and take it out of launchd, when it is there. Why it failed, or None."""
    if loaded(task) is None:
        return None
    rc, out, err = _launchctl("bootout", _domain(task))
    return None if rc == 0 or loaded(task) is None else _said(rc, err, out)


def start(task):
    rc, out, err = _launchctl("kickstart", _domain(task))
    return None if rc == 0 else _said(rc, err, out)


def remove(task):
    if why := refusal():
        return why
    if not file(task).exists() and loaded(task) is None:
        return "it is not registered"
    if why := _unload(task):
        return why
    try:
        file(task).unlink(missing_ok=True)
    except OSError as e:
        return f"{file(task).name} could not be removed ({type(e).__name__})"
    return None


def run_info(task):
    """schedule.run_infos' entry of one registered task, with the last result as one of schedule.RESULTS' codes."""
    said = loaded(task)
    info = {"next_run": "by its schedule", "state": "Ready", "last_run": "not kept by launchd", "last_result": "0"}
    if said is None:
        return info | {"next_run": "none", "state": "not loaded", "last_result": str(NEVER)}
    runs = _RUNS.search(_launchctl("print", _domain(task))[1])
    if _PID.search(said):
        return info | {"state": "Running", "last_result": str(RUNNING)}
    if runs and runs[1] == "0":
        return info | {"last_result": str(NEVER)}
    status = _STATUS.search(said)
    return info | {"last_result": str(_result(int(status[1])) if status else 0)}


def _result(status):
    """The code in schedule.RESULTS' terms of a wait status."""
    if os.WIFSIGNALED(status):
        how = os.WTERMSIG(status)
        return ENDED if how in (signal.SIGALRM, signal.SIGTERM, signal.SIGKILL) else 128 + how
    code = os.WEXITSTATUS(status)
    return NOT_FOUND if code == _CANNOT_START else code


def run_infos(name):
    """The same as schedule.run_infos: of one task, or of every registered one of a folder (`name` ends with a
    backslash)."""
    if not name.endswith("\\"):
        return {name.casefold(): run_info(name)} if file(name).is_file() else {}
    found = sorted(_folder().glob(f"{label(name)}.*.plist"))
    tasks = [name + f.name.removeprefix(label(name) + ".").removesuffix(".plist") for f in found]
    return {task.casefold(): run_info(task) for task in tasks}
