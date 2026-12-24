# -*- coding: utf-8 -*-
"""One job of the setup, in a process of its own that outlives the window and its server:

  python -s -B -m wikiview.setup_run <state folder> <key>      the request {"do", ...} as JSON on stdin

It takes jobs\\<key>.lock in the state folder and says "started" once jobs\\<key>.json says that it runs, or "busy" when
another job has the lock. JOBS has the steps of each job: the commands of llm.md, each with its gate, and the checkpoint
that a passed gate marks. A step looks at what is there right before it writes, so that a job that was stopped goes on
with the next press, and one with nothing left to do writes nothing.

The file holds the texts of this module and numbers. What a child prints is only looked through for the lines this
module knows (WHY), and a secret goes from the request to a child's stdin or into its file, nowhere else. While a job
replaces a credential or a keystore, the old one lies beside it (Job.keep): a job that fails puts it back, and after one
that was stopped the app's next job asks whether what is there now is good (settle).

Three more words, for what must not stand on a command line or needs an app or a library in its process:
  rooms <app>      {name of a room: how many rooms `collect` takes it for} as JSON, the one with the newest text first
  opens <app>      true when a key of KakaoTalk's keystore opens its room, else false
  manage           a command of manage.py whose arguments are a JSON list on stdin: a room's name can be among them"""
import collections
import contextlib
import itertools
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, NamedTuple

import engine_cli
import engine_types
import engines

from appkit import archive
from rawlayer import cli, registry, schedule
from rawlayer.capture import fsio, paths
from rawlayer.capture.config import ConfigError
from rawlayer.capture.publicout import fault
from rawlayer.commands.setup import placeholders
from rawlayer.core import search as core
from tools import bootstrap

from . import setup
from .setup import APPS, PATH

LIMIT = 3 * 3600        # seconds for one child: a run of the fetch step stops by itself within one hour
POLL = 5                # seconds between two looks at the log of a scheduled run
SILENT = 120            # after which a run that was started and wrote nothing will not (llm.md 5.9)
BOOT = "tools/bootstrap.py"
WRITTEN = ("messages_written", "posts_written", "rows_written", "pages_written")


class Failed(Exception):
    """The end of a job that did not do what it should: a reason of TEXTS, or one for each app."""

    def __init__(self, reason, apps=None):
        super().__init__(reason)
        self.reason, self.apps = reason, apps or {}


class Job:
    def __init__(self, file, ask):
        self.file, self.ask, self.what = file, ask, ask["do"]
        self.app = ask.get("app") or (self.what if self.what in APPS else None)
        self.replace = ask.get("replace")
        self.seen, self.whole, self.was = {}, False, {}
        self.told = {"what": self.what, "app": self.app, "state": "running", "step": "시작하는 중입니다.",
                     "at": f"{setup._now():%Y-%m-%dT%H:%M:%SZ}", "seconds": 0, "counts": {}, "reason": "",
                     "message": "", "apps": {}, "differs": {}}
        self.began = time.monotonic()
        self.write()

    def write(self, **new):
        self.told.update(new, seconds=int(time.monotonic() - self.began))
        fsio.atomic_write(self.file, json.dumps(self.told, ensure_ascii=False).encode("utf-8"))

    def count(self, **counts):
        self.write(counts={**self.told["counts"], **counts})

    def run(self, *argv, given=""):
        return setup.child(sys.executable, [str(x) for x in argv], given, LIMIT)

    def look(self, *apps):
        """doctor's report; `seen` keeps what it says of each app."""
        report = setup.doctor(sys.executable, *apps)
        self.seen.update(report["apps"])
        return report

    def mark(self, app, gate, **fields):
        """Record a passed gate of llm.md, by the step of the app's own card where it has one; once, but again where the
        mark is from before marks named their Windows."""
        gate = bootstrap.CARD_STEPS.get(app, {}).get(gate, gate)
        mark = self.seen[app]["checkpoints"].get(gate)
        if mark is None or "pc" not in mark and bootstrap.pc():
            self.done(BOOT, "checkpoint", "mark", app, gate, *(
                x for name, value in fields.items() for x in ("--field", f"{name}={json.dumps(value)}")))

    def done(self, *argv, given="", ok=(0,)):
        """Run a command that has to end with one of `ok`: (exit code, what it printed)."""
        rc, out, err = self.run(*argv, given=given)
        if rc not in ok:
            raise Failed(why(out + err) or self.refused())
        return rc, out + err

    def refused(self):
        """Why a command of the app ended without a reason: a fetch step and a capture name none for a config or a
        data folder they do not take, but the dry run of the install does (llm.md 9)."""
        said = self.app and self.run("manage.py", "schedule", "install", self.app, "--config", held(self.app),
                                     "--python", sys.executable, "--dry-run")[2]
        return why(said or "") or "error"

    def keep(self, file, *names):
        """Lay aside what the file is now, of a config the values of `names`, before the job replaces it: until accept()
        or put_back(). What a stopped job laid aside and nobody could ask about stays there."""
        if names:
            now = fsio.read_json(file)
            was = json.dumps({name: now.get(name) for name in names}).encode()
        else:
            was = file.read_bytes() if file.is_file() else b""
        self.was[file] = was
        if not setup.kept(file).is_file():
            file.parent.mkdir(parents=True, exist_ok=True)
            fsio.atomic_write(setup.kept(file), was)


def held(app):
    return registry.default_config(app)


def back(file, was):
    """The file is again what it `was` (setup.kept)."""
    if file.name == "config.json":
        bootstrap.write_config(file, setup.undone(fsio.read_json(file), json.loads(was)))
    elif not was:
        fsio.unlink_retry(file)
    elif not file.is_file() or file.read_bytes() != was:
        fsio.atomic_write(file, was)


def put_back(job):
    """A job that failed leaves its files as it found them."""
    for file, was in job.was.items():
        back(file, was)
    in_question(job.app)


def accept(job):
    """What passed the gate is no longer in question. When another program holds what is laid aside, the app's next job
    takes it away."""
    files, job.was = job.was, {}
    for file in files:
        with contextlib.suppress(OSError):
            fsio.unlink_retry(setup.kept(file))


def in_question(app):
    """The app's files that a job has changed and neither accepted nor put back. Of one that is as it was nothing stays
    aside."""
    found = setup.aside(app) if app else []
    for file, same in found:
        if same:
            fsio.unlink_retry(setup.kept(file))
    return [file for file, same in found if not same]


def settle(job):
    """What a stopped job left is asked, not thrown away: the owner or an agent may have put it right since. What is good
    stays, of what is refused the one from before comes back, and without an answer nothing changes. A new sign-in needs
    no answer to that."""
    files = in_question(job.app)
    if not files:
        return
    job.write(step="멈춘 작업이 남긴 것을 확인하는 중입니다.")
    entry = job.look(job.app)["apps"][job.app]
    if setup.place(job.app, {**entry, "cut": False}) <= PATH.index("yours") or entry.get("library") is False:
        return                                  # there is nothing whole to ask, or nothing to ask it with
    try:
        good = is_good(job)
    except Failed:
        if job.what in APPS:
            return
        raise
    for file in files:
        old = setup.kept(file)
        if not good:
            back(file, old.read_bytes())
        elif not setup.fetches(job.app):
            also(job.app, entries(old))
        fsio.unlink_retry(old)
    if job.what in APPS:
        job.replace = True                      # the server let it through while that was in question


def is_good(job):
    """Whether the credential that is there opens what it is for; Failed when that cannot be said now."""
    if not setup.fetches(job.app):
        return opens(job.app)
    try:
        sign_in(job)
    except Failed as no:
        if no.reason in ("auth_required", "auth_failed", "account_changed", "mfa_required"):
            return False
        raise
    return True


# ---------- what a command said

WHY = [(re.compile(pattern), reason) for pattern, reason in (
    ("excluded from Windows Search", "search"), (r"\bACL\b", "acl"), ("git work tree", "inside"),
    ("disk_floor=yes", "disk"), ("busy", "busy"), ("running now", "running"),
    ("status=suspect|capture suspect", "suspect"),
    (r"KakaoTalk\.exe (was not found|did not come up)|no keystore store|kakao_user_dir is not set", "no_client"),
    ("pycryptodome", "library"), ("holds no root|no live root|unwrapped nothing|unwraps nothing", "no_key"),
    ("no schema.md|wiki project", "vault"), ("skill is not installed", "skills"), ("is there and differs", "differs"),
    ("time limit", "limit"), ("interpreter", "python"),
    ("config.json is already there|config refused|config unreadable|requires", "config"))]
PIP_DENIED = "check the permissions"        # pip/_internal/commands/install.py, create_os_error_message: EACCES
ROOM = re.compile(r"chatLogs_[0-9]+\.edb")
FETCH = {"collector_busy": "busy", "archive_busy": "busy", "source_missing": "desktop_missing",
         "unsupported_cache_schema": "desktop_new", "bad_response": "api_error",
         **{name: name for name in ("auth_required", "auth_failed", "account_changed", "mfa_required",
                                    "transport_error", "api_error", "desktop_missing")}}


def why(text):
    return next((reason for pattern, reason in WHY if pattern.search(text)), "")


def objects(text):
    """The JSON objects among the lines of a text."""
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            if line.startswith("{"):
                yield json.loads(line)


def said_by_fetch(job, app, *argv, given=""):
    """(exit code, what a command of the app's fetch step reports); Failed unless it says that it went well."""
    rc, out, _err = job.run("-m", f"{app}.fetch", *argv, "--config", held(app), given=given)
    said = next(objects(out), {})
    if said.get("status") in ("ok", "authenticated", "local_ready", "auth_ready"):
        return rc, said
    if said.get("status") == "api_error" and 300 <= (said.get("http_status") or 0) < 400:
        raise Failed("redirect")
    raise Failed(FETCH.get(said.get("status")) or job.refused())


def newest_block(app):
    """What the newest run wrote into the app's task.log."""
    try:
        log = fsio.read_shared(paths.data_root(app) / "reports" / "task.log").decode("utf-8", "replace")
    except OSError:
        return ""
    return log.rpartition("run\n")[2] if log.startswith("run\n") else log


def run_problem(job, app):
    """Why the app's newest run did not go well. When its fetch step failed inside of it, a sign-in says why. A capture
    that ends with 2 took nothing up (llm.md 3); any other bad code is of a run that did run."""
    text = newest_block(app)
    if reason := why(text):
        return "shut" if reason == "suspect" and not setup.fetches(app) and not opens(app) else reason
    if "status=error" in text and setup.fetches(app):
        try:
            said_by_fetch(job, app, "--auth-check")
        except Failed as no:
            return no.reason
        return "errors"
    if job.app:
        return job.refused()
    return "ended" if any(rc not in (0, 2) for _line, _step, rc in last_steps(app)) else "refused"


# ---------- the steps

class Step(NamedTuple):
    says: str                                   # what the screen shows meanwhile
    run: Callable                               # (job): Failed, or False when the gate is not passed yet, but no harm
    mark: str = ""                              # the gate of llm.md that is passed then
    unless: Callable = lambda _job: False       # it is done already


def command(*argv, ok=(0,), passed=(0,)):
    """A command of the project as a step: {app}, {config} and {sync} stand for the job's app."""
    def run(job):
        values = {"app": job.app, "config": held(job.app), "sync": sync_key(job.app)}
        return job.done(*(x.format_map(values) for x in argv), ok=ok)[0] in passed
    return run


def sync_key(app):
    return next((option.key for option in setup.row(app).options if option.key.endswith("_sync")), "")


def needed(job):
    """What the app reads is there, or what the owner gives was given."""
    entry = job.look(job.app)["apps"][job.app]
    if setup.place(job.app, entry) <= PATH.index("yours"):
        raise Failed("config" if entry["next"]["step"] == "5.3" else
                     "auth_required" if job.app in ("gmail", "mattermost") else "desktop_missing")


def sign_in(job):
    """The archive takes the texts of one account: a sign-in of another one is none for this app."""
    if said_by_fetch(job, job.app, "--auth-check")[1].get("same_account") is False:
        raise Failed("account_changed")


def adapt(job):
    """The settings of another PC, user name or drive become this one's. What they were stays beside them, under a name
    that nothing writes to again: config.json.prev is of the last change only."""
    was = held(job.app).read_bytes()
    names = (held(job.app).with_name("config.json.moved" + (n > 1) * f"-{n}") for n in itertools.count(1))
    fsio.atomic_write(next(name for name in names if not name.is_file() or name.read_bytes() == was), was)
    said = re.findall(r"(?m)^config: .+ (moved$|unset: it is not on)",
                      job.done(BOOT, "config", "moved", job.app, ok=(0, 3))[1])
    job.count(moved=said.count("moved"), unset=len(said) - said.count("moved"))


def secret_file(job):
    """The file for the app's credential, in a folder that capture takes too; what is there needs the owner's yes."""
    file = setup.secret_file(job.app)
    if setup.has_secret(job.app) and not job.replace:
        raise Failed("replace")
    try:
        file = archive.credential_path(file or "")
    except (archive.FetchError, ConfigError) as no:
        raise Failed(why(str(no)) or "config") from None
    job.keep(file)
    return file


def save_password(job):
    """The address says whose account it is, so another one than the archive's is not even signed in to."""
    if archive.same_account(setup.config(job.app)["sources"]["gm_archive"], job.ask["address"].lower()) is False:
        raise Failed("account_changed")
    file = secret_file(job)
    fsio.atomic_write(file, "".join(job.ask["password"].split()).encode("ascii"))
    job.keep(held(job.app), "gm_imap_user")
    set_config(job, {"gm_imap_user": job.ask["address"]})


def set_config(job, values):
    """Values that nobody else should read, a room or an address: they go in by stdin."""
    job.done(BOOT, "config", "set", job.app, "-", given=json.dumps(values), ok=(0, 3))      # 3: more is to fill in


def log_in(job):
    """The server keeps no password here, only the session it gives for one. Every channel is read, unless the owner
    named some to skip (llm.md 6.4)."""
    secret_file(job)
    values = {"mm_url": server} if (server := job.ask["server"].rstrip("/")) else {}
    if "mm_exclude_patterns" in placeholders(setup.config(job.app)):
        values["mm_exclude_patterns"] = []
    if values:
        job.keep(held(job.app), *values)
        set_config(job, values)
    said_by_fetch(job, job.app, "--login", given="\n".join(
        [job.ask["login"], job.ask["password"], "".join(job.ask["code"].split()), ""]))


def pip(job):
    _rc, out, err = job.run("-m", "pip", "install", "--disable-pip-version-check", "--no-input",
                            "--only-binary=:all:", "pycryptodome")
    if PIP_DENIED in (out + err).lower():
        raise Failed("all_users")


def library(job):
    if job.look(job.app)["apps"][job.app].get("library") is not True:
        raise Failed("library")


def find_key(job):
    """It ends well with a key that this search found. Where the client holds no key for all rooms at once, the search
    finds those of the rooms that are open in it and writes the keystore anew, of them alone. A key of the old one that
    still opens its file stays."""
    if setup.has_secret(job.app) and not job.replace:
        raise Failed("replace")
    was, old = None, {}
    if file := setup.secret_file(job.app):
        was, old = fsio.snap(file), entries(file)
        job.keep(file)
    rc, out, err = job.run("manage.py", "setup", job.app, "--provision", "--scan", "--restart-client")
    file = setup.secret_file(job.app)
    if rc not in (0, 3) or not file or fsio.snap(file) == was or not setup.holds(file):
        raise Failed(why(out + err) or "no_key")
    now = also(job.app, old)
    rooms = [p.name for p in client(job.app).glob("chat_data/*.edb") if ROOM.fullmatch(p.name)]
    keys = sum(opened(now, f"chat_data\\{name}") for name in rooms)
    if rooms and not keys:
        raise Failed("no_key")
    job.count(keys=keys, rooms=len(rooms))
    job.seen[job.app]["checkpoints"].pop("6.5.2", None)     # a new key, a new mark


def also(app, old):
    """What the keystore holds, once each key of the `old` one that still opens its room is in it too."""
    from kakaotalk import provision  # noqa: PLC0415 -- of this app alone
    file, folder = setup.secret_file(app), client(app)
    now = entries(file)
    stay = {rel: {**entry, "header_ok": True} for rel, entry in old.items()
            if not opened(now, rel) and fits(folder, rel, entry)}
    if stay:
        now |= stay
        provision.write_keystore(str(file), now)
    return now


def client(app):
    return Path(setup.config(app)["sources"]["kakao_user_dir"])


def fits(folder, rel, entry):
    """Whether the key of a keystore's entry opens its room."""
    from kakaotalk import provision  # noqa: PLC0415 -- of this app alone
    with contextlib.suppress(KeyError, TypeError, ValueError):          # an entry that holds no key
        return provision.keychain.verify_dek(bytes.fromhex(entry["key_hex"]), str(folder / rel))
    return False


def opens(app):
    file = setup.secret_file(app)
    return bool(file) and any(fits(client(app), rel, entry) for rel, entry in entries(file).items())


def entries(keystore):
    try:
        found = fsio.read_json(keystore)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def opened(keystore, rel):
    entry = keystore.get(rel)
    return isinstance(entry, dict) and entry.get("header_ok") is True       # what capture asks for


def collect_some(job, most):
    """One run of the fetch step with the capture and index after it: (its report, how much it wrote)."""
    rc, said = said_by_fetch(job, job.app, *(["--max-items", most] if most else []), "--capture")
    if rc and any(code for _line, _step, code in last_steps(job.app)):
        raise Failed(run_problem(job, job.app))
    written = sum(said.get(name, 0) for name in WRITTEN)
    job.count(new=job.told["counts"].get("new", 0) + written)
    job.whole = not (said.get("limited") or said.get("errors"))
    return said, written


def last_steps(app):
    return (schedule.last_run(paths.data_root(app)) or {}).get("steps", ())


def first_some(job):
    if collect_some(job, APPS[job.app].first)[0].get("errors"):
        raise Failed("daily_cap" if job.app == "gmail" else "errors")


def the_rest(job):
    """Runs until nothing is left. One that was cut short, by its own time or in the middle, is followed by another as
    long as it wrote something: Gmail's cap of a day and a server that is away end that."""
    while not job.whole:
        try:
            said, written = collect_some(job, APPS[job.app].rest)
        except Failed as no:
            raise Failed("daily_cap") if job.app == "gmail" and no.reason in ("transport_error", "api_error") else no
        if not written and not job.whole:
            raise Failed("no_progress" if not said.get("errors") else "daily_cap" if job.app == "gmail" else "errors")


def capture(job):
    """kakaotalk has rooms that no key opens: the run says so by its code, and the rest is there."""
    if job.run("manage.py", "capture", job.app, "--config", held(job.app))[0] and \
            "capture done" not in newest_block(job.app):
        raise Failed(run_problem(job, job.app))
    job.whole = True


def proof(job):
    """The gates of llm.md 5.5. When nothing is left to collect, that is recorded too."""
    found = counted(job, job.app)
    job.count(total=found["total"])
    job.mark(job.app, "5.5", **found)
    if job.whole and setup.fetches(job.app):
        job.mark(job.app, "genesis_complete", limited=False, head_seq=found["head_seq"])


def counted(job, app):
    """{"head_seq", "total"} of an app whose ledger and index are sound."""
    rc, out, err = job.run("manage.py", "check", app, "--config", held(app))
    numbers = dict(re.findall(r"(differing_rows|head_seq)=(\d+)", out))
    if rc or numbers.get("differing_rows") != "0":
        raise Failed("busy" if "busy" in out + err else why(out + err) or "ledger")
    _rc, out, _err = job.run("manage.py", "search", app, "--since", "1970-01-01", "--mode", "timeline", "--limit", "0",
                             "--json", "--config", held(app))
    try:
        total = json.loads(out)["total"]
    except (ValueError, KeyError):
        raise Failed("busy") from None
    if not total:
        raise Failed("empty")
    return {"head_seq": int(numbers["head_seq"]), "total": total}


def turn_on(job):
    if "schedule install would refuse" in job.done(BOOT, "config", "set", job.app, sync_key(job.app), "true")[1]:
        raise Failed("config")


def in_time(job):
    """Before the app is made ready for its task: a scheduled run has to end before Windows ends it."""
    if slow(job.app):
        raise Failed("slow")


def slow(app):
    """Whether the newest run took more than three quarters of what a scheduled one may."""
    seconds = [int(s) for line, _step, _rc in last_steps(app) for s in re.findall(r"seconds=(\d+)", line)]
    return sum(seconds) >= limit(app) * 3 / 4


def limit(app):
    return setup.row(app).schedule["limit_hours"] * 3600


# ---------- the tasks of the apps

def reached(job):
    """{app: how far it is} of the chosen apps."""
    job.look()
    return {app: setup.place(app, job.seen[app]) for app in setup.settings(data())[1]["apps"]}


def busy(job, app):
    """Whether a run holds the app's index now: how far the app is cannot be seen then."""
    return job.seen[app]["index"]["state"] == "busy"


def data():
    return Path(paths.DATA_PARENT)


def elevated(job, step, apps, *more):
    """{app: what the administrator's process says of its task} (tools/setupkit.py)."""
    job.write(step="Windows 권한 창을 기다리는 중입니다. ‘예’를 누릅니다.")
    _rc, out, _err = job.run(BOOT, "elevated", step, *apps, *more)
    try:
        said = json.loads(out)
    except ValueError:
        said = {"elevated": "failed"}
    if said["elevated"] != "done":
        raise Failed("declined" if said["elevated"] == "declined" else "elevation")
    return said["apps"]


def not_there(job, app, task):
    """Why the app has no task that this project may start, "" when it has one. What the marks say of it is then over.
    The job's file tells of each app how its task was found, or that it was "started"."""
    if task["was"] is None:
        reason = "unread"
    elif task["was"] == "current" or task["install"] == 0:
        reason = ""
    elif task["install"]:
        reason = why("\n".join(task["lines"])) or "install"
    else:
        reason = task["was"]
        forget(job, app)
    job.told["apps"][app] = ("current" if task["run"] is None else "started") if not reason else \
        reason if reason in ("unread", "differs", "disabled") else "failed"
    if reason == "differs":
        job.told["differs"][app] = task["differs"]
    return reason


def last_result(job, app, task):
    """Why the last run of a task did not end as it should, "" when it did. The words of its code say "busy" also of a
    sign-in that expired, so but for these the run's own log says it."""
    said = "\n".join(task["lines"])
    if "has not run yet" in said:
        return "unrun"
    if (reason := why(said)) in ("running", "limit", "python"):
        return reason
    return run_problem(job, app) if task["status"] else ""


def register(job):
    """llm.md 5.8 for all apps that are so far, behind one prompt, then 5.9. A task that was there and has run is not
    started, and the status that came with it is that of its last run. When all of them are registered and only their
    last run did not go well, they are started again. One that cannot go on now does not hold up the others."""
    at, since = reached(job), f"{setup._now():%Y-%m-%dT%H:%M:%SZ}"
    apps = [app for app, place in at.items() if place == PATH.index("register") or
            place > PATH.index("register") and app in job.replace]
    marked = {app: job.seen[app]["checkpoints"].get("5.8") for app in apps if app not in job.replace}
    ended = {app: outcome(app, mark["at"]) for app, mark in marked.items() if mark}
    good = [app for app, codes in ended.items() if codes and not any(codes)]
    for app in good:
        job.mark(app, "5.9")
        job.told["apps"][app] = "current"
    apps = [app for app in apps if app not in good]
    if not apps:
        if not good and all(place < PATH.index("register") for place in at.values()):
            raise Failed("order")
        return False
    bad, started = {app: "busy" if busy(job, app) else "slow" for app in apps
                    if busy(job, app) or not marked.get(app) and slow(app)}, []
    able = [app for app in apps if app not in bad]
    tasks = {} if not able else elevated(job, "run", able) if all(marked.get(app) for app in able) else elevated(
        job, "install", able, *(x for app in able if app in job.replace for x in ("--replace", app)))
    for app in able:
        reason = not_there(job, app, tasks[app])
        if not reason:
            job.mark(app, "5.8")
            if tasks[app]["run"] is None:
                reason = last_result(job, app, tasks[app])
            elif tasks[app]["run"]:
                reason = "start"
            else:
                started.append(app)
                continue
        if reason:
            bad[app] = reason
        else:
            job.mark(app, "5.9")
    return settled(job, apps, bad | wait(job, started, since))


def outcome(app, since):
    """The exit codes of the app's newest run when it is complete and no older than `since`, else None."""
    info = schedule.last_run(paths.data_root(app)) or {}
    if not info.get("complete") or info["newer_started"] or info["steps"][-1][0].split()[0] < since:
        return None
    return [code for _line, _step, code in info["steps"]]


def wait(job, apps, since):
    """{app: reason} of those whose run, started just now, did not go well (llm.md 5.9)."""
    began, left, bad = time.monotonic(), list(apps), {}
    while left:
        job.write(step=f"첫 실행이 끝나기를 기다리는 중입니다. 남은 앱: {', '.join(APPS[app].name for app in left)}",
                  counts={"done": len(apps) - len(left), "left": len(left)})
        passed = time.monotonic() - began
        for app in list(left):
            codes = outcome(app, since)
            if codes is not None:
                if any(codes):
                    bad[app] = run_problem(job, app)
                else:
                    job.mark(app, "5.9")
            elif passed > limit(app):
                bad[app] = "limit"
            elif passed > SILENT and not begun(app, since):
                bad[app] = "no_run"
            else:
                continue
            left.remove(app)
        if left:
            time.sleep(POLL)
    return bad


def begun(app, since):
    info = schedule.last_run(paths.data_root(app))
    return bool(info) and (not info.get("steps") or info["newer_started"] or
                           info["steps"][-1][0].split()[0] >= since)


def verify(job):
    """llm.md 5.10 for the apps that wait for it, else for all that are live. A task that is gone, or is not what this
    project registers, opens the card of the registration again."""
    at = reached(job)
    apps = [app for app, place in at.items() if place == PATH.index("verify")] or \
        [app for app, place in at.items() if place == len(PATH)]
    if not apps:
        raise Failed("order")
    bad = {app: "busy" for app in apps if busy(job, app)}
    able = [app for app in apps if app not in bad]
    tasks = elevated(job, "status", able) if able else {}
    job.write(step="모은 글을 확인하는 중입니다.")
    for app in able:
        if reason := not_there(job, app, tasks[app]) or last_result(job, app, tasks[app]):
            bad[app] = reason
            continue
        try:
            job.mark(app, "5.10", **counted(job, app))
        except Failed as no:
            bad[app] = no.reason
    return settled(job, apps, bad)


def forget(job, app):
    for gate in bootstrap.ON_THIS_PC:
        if gate in job.seen[app]["checkpoints"]:
            job.done(BOOT, "checkpoint", "clear", app, gate)


def settled(job, apps, bad):
    job.write(counts={"done": len(apps) - len(bad), "left": len(bad)})
    if bad:
        raise Failed(next(iter(bad.values())), bad)


# ---------- the data folder and the wiki

def protect(job):
    folder = job.look("claudecode")["machine"]["data_parent"]
    if folder.get("acl", "ok") == "ok" and not folder.get("locked"):
        return False
    out = job.run(BOOT, "protect")[1]
    said = json.loads(out) if out.startswith("{") else {}
    if said.get("acl") != "ok":
        raise Failed("declined" if said.get("elevated") == "declined" else "locked" if folder.get("locked") else "acl")


def skills(job):
    changes, blocked = setup.skill_files()
    if len(changes) != job.ask["changes"]:
        raise Failed("changed")
    if blocked:
        raise Failed("blocked")
    if not changes:
        return False
    job.done(BOOT, "agents", "install")
    job.count(files=len(changes))


def vaults(job):
    apps = setup.settings(data())[1]["apps"]
    missing = setup.missing_vaults(data(), apps)
    for name in missing:
        _rc, out, err = job.run(BOOT, "vault", name)
        if name in setup.missing_vaults(data(), apps):      # another one may have made it meanwhile
            raise Failed("no_vault" if (data() / name).exists() else why(out + err) or "error")
    return bool(missing)


def tasks(job):
    there = job.look().get("wiki") or {}
    missing = [name for name in setup.TASKS if not there.get(name, {}).get("registered")]
    if not missing:
        return False
    try:
        job.done(BOOT, "tasks", "install", *missing)
    except Failed as no:
        raise Failed("other_task") if no.reason == "differs" else no


def engine(job):
    """Whether the program of the engine is there and signed in; no model is asked."""
    name = job.ask["engine"]
    if name == "claude-code":       # `ready` leaves both to the first call
        if not engine_cli.CLAUDE.is_file():
            raise Failed("setup")
        p = subprocess.run([str(engine_cli.CLAUDE), "auth", "status"], env=engine_types.child_env(),
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=engine_cli.SIGNIN_TIMEOUT,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if p.returncode:
            raise Failed("signin")
    if no := engine_cli.ready(name):
        raise Failed(no.end if no.end in ("setup", "signin") else "engine")


# ---------- to the wiki

def collect(job, *more):
    """{count: number} of a run of `collect` with the months and rooms of the request, the arguments by stdin."""
    argv = ["collect", job.app, "--since", job.ask["since"] or "",
            *(x for room in job.ask["rooms"] or [""] for x in ("--include", room and f"={room}")), *more]
    if not setup.config(job.app).get(wiki_key(job.app, "project")):
        argv += ["--project", str(data() / APPS[job.app].vault)]
    return numbers(job.done("-m", "wikiview.setup_run", "manage", given=json.dumps(argv))[1])


def numbers(text):
    return {name: int(n) for line in text.splitlines() if line.startswith("collect: ")
            for name, n in re.findall(r"(\w+)=(\d+)", line)}


def wiki_key(app, name):
    return f"{setup.row(app).wiki[0]}_wiki_{name}"


def count(job):
    """How many files would be written now, and what stays because its month is not over. `of` is what was counted, for
    the `send` that the owner says yes to with this number."""
    found = collect(job, "--dry-run")
    job.told["of"] = setup.counted(job.ask)
    job.count(files=found["written"], held=found["held"], there=found["unchanged"])


def recount(job):
    count(job)
    if job.told["counts"]["files"] != job.ask["files"]:
        raise Failed("changed")


def send(job):
    """llm.md 13.4 to 13.6 set the config, count, then export. Here the choice is stored last (choice): that the config
    names a vault is what says that the app was sent (setup.sent), and after an export that failed it must not. Until
    then the rooms and the month go to `collect` as arguments."""
    if job.told["counts"]["files"]:
        collect(job)


def all_sent(job):
    if collect(job, "--dry-run").get("written") != 0:
        raise Failed("unsent")


def choice(job):
    """With nothing to send yet it is all there is to do. That of an earlier sending stays, unless the owner replaces it
    (setup._may_send)."""
    before = setup.config(job.app).get(wiki_key(job.app, "project"))
    if before and not job.replace:
        return
    values = {"include": [f"={room}" for room in job.ask["rooms"] or []], "since": job.ask["since"] or ""}
    if not before:
        values["project"] = str(data() / APPS[job.app].vault)
    set_config(job, {wiki_key(job.app, name): value for name, value in values.items()})


# ---------- the jobs

FILL = Step("이 PC에서 쓸 폴더를 찾는 중입니다.", command(BOOT, "config", "defaults", "{app}", ok=(0, 3)), "5.3")
SIGN_IN = Step("읽을 수 있는지 확인하는 중입니다.", sign_in, "5.4")
PROOF = Step("가져온 글을 확인하는 중입니다.", proof)
IN_TIME = Step("예약 실행이 제시간에 끝날지 확인하는 중입니다.", in_time)
PREVIEW = Step("예약할 수 있는지 확인하는 중입니다.", command("manage.py", "schedule", "install", "{app}", "--config",
                                                "{config}", "--python", sys.executable, "--dry-run"), "5.7")
JOBS = {
    "protect": [Step("데이터 폴더의 권한을 고치는 중입니다. Windows 권한 창이 뜨면 ‘예’를 누릅니다.", protect)],
    "make": [Step("폴더와 설정 파일을 만드는 중입니다.",
                  command("manage.py", "setup", "{app}", ok=(0, 3), passed=(0, 3)), "5.1"), FILL],
    "moved": [Step("설정을 이 PC에 맞추는 중입니다.", adapt), FILL],
    "look": [FILL, Step("가져올 내용이 있는지 확인하는 중입니다.", needed), SIGN_IN],
    ("look", "kakaotalk"): [FILL, Step("가져올 내용이 있는지 확인하는 중입니다.", needed)],
    "gmail": [FILL, Step("앱 비밀번호를 저장하는 중입니다.", save_password), SIGN_IN],
    "mattermost": [FILL, Step("Mattermost에 로그인하는 중입니다.", log_in), SIGN_IN],
    "library": [Step("도구를 내려받아 설치하는 중입니다.", pip,
                     unless=lambda job: job.seen[job.app].get("library") is True),
        Step("설치한 도구를 확인하는 중입니다.", library)],
    "key": [Step("카카오톡을 다시 시작하고 열쇠를 찾는 중입니다. 카카오톡이 로그인을 물으면 로그인합니다.", find_key, "6.5.2"),
            FILL],          # with the key the settings are whole
    "first": [SIGN_IN, Step("조금만 먼저 가져오는 중입니다.", first_some), PROOF],
    ("first", "kakaotalk"): [Step("대화를 읽는 중입니다. 많으면 오래 걸립니다.", capture), PROOF, IN_TIME, PREVIEW],
    "all": [Step("나머지를 가져오는 중입니다. 많으면 오래 걸립니다.", the_rest,
                 unless=lambda job: "genesis_complete" in job.seen[job.app]["checkpoints"]), PROOF,
            IN_TIME, Step("새 글도 계속 가져오게 켜는 중입니다.", turn_on, "5.6"), PREVIEW],
    "register": [Step("예약을 확인하는 중입니다.", register)],
    "verify": [Step("예약을 확인하는 중입니다.", verify)],
    "skills": [Step("정리 도구를 설치하는 중입니다.", skills)],
    "vault": [Step("위키 폴더를 만드는 중입니다.", vaults)],
    "signin": [Step("로그인을 확인하는 중입니다.", engine)],
    "tasks": [Step("위키 예약을 등록하는 중입니다.", tasks)],
    "count": [Step("보낼 파일을 세는 중입니다.", count)],
    "send": [Step("보낼 파일을 다시 세는 중입니다.", recount), Step("위키로 보내는 중입니다.", send),
             Step("모두 보냈는지 확인하는 중입니다.", all_sent), Step("고른 범위를 저장하는 중입니다.", choice)],
}
# The card of PATH that a job is for: with a later one next there is nothing to do, with an earlier one that comes first
CARD = {"make": "make", "moved": "moved", "look": "yours", "gmail": "yours", "mattermost": "yours", "library": "key",
        "key": "key", "first": "first", "all": "all"}
GIVEN = ("look", "gmail", "mattermost")     # these are pressed again on purpose, for a new sign-in


def work(job):
    """Run the job to its end, which its file then tells."""
    try:
        settle(job)
        already = steps(job)
        job.write(state="done", message=ALREADY if already else done_text(job))
    except Exception as e:  # noqa: BLE001 -- nobody sees a traceback; the type and place of an error hold no text
        reason = e.reason if isinstance(e, Failed) else "error"
        if not isinstance(e, Failed):
            job.told["fault"] = fault(e)
        with contextlib.suppress(OSError, ValueError):      # then the next job asks
            put_back(job)
        each = " ".join(f"{APPS[app].name}: {text(why, app)}" for app, why in getattr(e, "apps", {}).items())
        job.write(state="failed", reason=reason, message=each or text(reason, job.app, job.ask.get("engine")))


def steps(job):
    """Whether there was nothing to do."""
    if job.what in CARD:
        entry = job.look(job.app)["apps"][job.app]
        if busy(job, job.app):
            raise Failed("busy")
        at, card = setup.place(job.app, entry), PATH.index(CARD[job.what])
        if at < card:
            raise Failed("order")
        if at > card and not job.replace and job.what not in GIVEN:
            return True
    went = []
    for step in JOBS.get((job.what, job.app)) or JOBS[job.what]:
        if not step.unless(job):
            job.write(step=step.says)
            went.append(step.run(job))
            if step.mark and went[-1] is not False:
                job.mark(job.app, step.mark)
                accept(job)
    return went == [False]


# ---------- what the owner reads

ALREADY = "이미 되어 있어서 바꾼 것이 없습니다."
HELP = "Claude Code에 ‘{name} 수집 점검’을 부탁합니다."
DONE = {
    "protect": "이제 내 계정과 Windows만 데이터 폴더를 열 수 있습니다.",
    "make": "폴더와 설정 파일을 만들었습니다.",
    "moved": "설정을 이 PC에 맞췄습니다.",
    "look": "{name}의 내용을 읽을 준비가 됐습니다.",
    "gmail": "Gmail에 로그인했습니다.",
    "mattermost": "Mattermost에 로그인했습니다.",
    "library": "도구를 설치했습니다. 이제 열쇠를 찾습니다.",
    "key": "카카오톡 대화를 여는 열쇠를 찾았습니다.",
    "first": "가져왔습니다. 이제 검색할 수 있습니다.",
    "all": "모두 가져왔습니다.",
    "register": "예약을 등록했고, 첫 실행도 잘 끝났습니다.",
    "verify": "예약이 모두 잘 실행됐습니다.",
    "skills": "정리 도구를 설치했습니다.",
    "vault": "위키 폴더를 만들었습니다.",
    "signin": "로그인되어 있습니다. 이 엔진을 쓸 수 있습니다.",
    "tasks": "위키 예약을 등록했습니다.",
    "count": "보낼 파일을 셌습니다.",
    "send": "위키로 보냈습니다. 다음 위키 정리 때 읽습니다.",
}
TEXTS = {
    "order": "앞 단계가 아직 끝나지 않아 시작하지 않았습니다. 앞 단계부터 합니다.",
    "auth_required": "{name}에 로그인하지 못했습니다. 저장된 로그인이 만료됐거나 맞지 않습니다. ‘로그인’ 단계에서 다시 로그인합니다.",
    ("auth_required", "gmail"): "Gmail이 로그인을 받아 주지 않았습니다. 주소를 확인하고, 앱 비밀번호를 새로 만들어 ‘로그인’ 단계에서 다시 "
                                "넣습니다. Google 비밀번호를 바꾸면 앱 비밀번호도 새로 만들어야 합니다.",
    "auth_failed": "아이디나 비밀번호, 인증 코드가 맞지 않습니다. 여러 번 틀리면 계정이 잠길 수 있으니 확인하고 다시 적습니다.",
    "mfa_required": "이 계정은 인증 코드도 있어야 로그인됩니다. 비밀번호와 함께 인증 앱에 보이는 코드를 적고 다시 누릅니다.",
    "account_changed": "처음에 모은 계정과 다른 계정입니다. 글이 섞이지 않게 가져오지 않았습니다. 처음 쓰던 계정으로 다시 로그인합니다.",
    "redirect": "서버가 다른 주소로 넘겨서 멈췄습니다. 브라우저에서 Mattermost를 열고 주소창에 보이는 서버 주소를 그대로 적습니다.",
    "transport_error": "인터넷이 끊겼거나 {name} 서버가 대답하지 않습니다. 연결을 확인하고 다시 누릅니다. 이미 가져온 글은 그대로 "
                       "있습니다.",
    "api_error": "{name} 서버가 요청을 받아 주지 않았습니다. 잠시 뒤 다시 누릅니다. 이미 가져온 글은 그대로 있습니다.",
    "daily_cap": "Gmail이 더 보내 주지 않아 멈췄습니다. 하루에 내려받을 수 있는 양을 다 썼거나 인터넷이 끊긴 것입니다. 받은 메일은 그대로 "
                 "있습니다. 연결을 확인하고, 그래도 멈추면 내일 다시 누릅니다. 이어서 가져옵니다.",
    "errors": "일부를 가져오지 못했습니다. 가져온 글은 그대로 있습니다. 잠시 뒤 다시 누르면 이어서 가져옵니다.",
    "no_progress": "더 가져오지 못하고 시간이 다 됐습니다. 가져온 글은 그대로 있습니다. 다시 누르면 이어서 가져옵니다.",
    ("desktop_missing", "claudecode"): "Claude Code의 대화가 저장되는 폴더를 찾지 못했습니다. Claude Code를 설치하고 한 번 실행한 뒤 "
                                       "다시 누릅니다.",
    ("desktop_missing", "discord"): "PC용 Discord 앱이 저장한 내용을 찾지 못했습니다. 앱을 설치하고 로그인해 채널을 몇 개 열어 본 뒤 "
                                    "다시 누릅니다.",
    ("desktop_missing", "notion"): "PC용 Notion 앱이 저장한 내용을 찾지 못했습니다. 앱을 설치하고 로그인해 문서를 다 내려받은 뒤 다시 "
                                   "누릅니다.",
    ("desktop_missing", "kakaotalk"): "PC용 카카오톡이 저장한 내용을 찾지 못했습니다. 카카오톡을 설치하고 로그인한 뒤 다시 누릅니다.",
    "desktop_new": "{name} 앱이 새 버전으로 바뀌어 저장한 내용을 읽지 못했습니다. " + HELP,
    "empty": "가져왔지만 검색할 글이 없습니다. {name}에 글이 있는 계정인지 확인하고 다시 누릅니다.",
    ("empty", "discord"): "이 PC에 저장된 메시지가 없습니다. Discord 앱에서 모으고 싶은 채널을 몇 개 열어 본 뒤 다시 누릅니다.",
    ("empty", "kakaotalk"): "열 수 있는 대화가 없습니다. 카카오톡에 로그인한 뒤 ‘카카오톡 열쇠’ 단계에서 열쇠를 다시 찾습니다.",
    "library": "카카오톡 대화를 여는 도구를 설치하지 못했습니다. 인터넷 연결을 확인하고 ‘도구 설치’를 다시 누릅니다.",
    "all_users": "Python 폴더에 쓸 수 없어 도구를 설치하지 못했습니다. Python을 이 PC의 모든 사용자용으로 설치하면 관리자 권한이 있어야 "
                 "합니다. Claude Code에 ‘카카오톡 도구를 관리자 권한으로 설치’를 부탁합니다.",
    "no_client": "PC용 카카오톡을 찾지 못했습니다. 카카오톡을 설치하고 로그인한 뒤 다시 누릅니다.",
    "no_key": "켜진 카카오톡에서 열쇠를 찾지 못했습니다. 카카오톡에 로그인되어 있는지 확인하고 다시 누릅니다. 다시 켜진 카카오톡이 "
              "로그인을 물으면 바로 로그인합니다.",
    "disk": "디스크에 빈 공간이 모자라 저장하지 않았습니다. 빈 공간을 20GB 넘게 만들고 다시 누릅니다.",
    "busy": "다른 수집이 실행 중이라 멈췄습니다. 몇 분 뒤 다시 누릅니다.",
    "suspect": "전에 모은 글의 일부가 {name}에서 한꺼번에 사라져서, 기록을 지키려고 저장하지 않았습니다. 모은 글은 그대로 있습니다. 계정을 "
               "바꿨다면 처음 계정으로 다시 로그인하고, 아니라면 " + HELP,
    ("suspect", "kakaotalk"): "전에 모은 대화가 카카오톡에서 한꺼번에 많이 사라져 수집이 경고로 끝났습니다. 카카오톡을 다시 설치했거나 "
                              "대화방을 정리하면 이렇게 될 수 있습니다. 새 대화는 저장했고 전에 모은 대화도 그대로 있습니다. 이 확인은 "
                              "‘나중에’로 넘겨도 수집은 계속됩니다. 이유를 더 알아보려면 " + HELP,
    "shut": "저장된 열쇠로 열리는 대화방이 없어 새 대화를 저장하지 못했습니다. 모은 글은 그대로 있습니다. ‘카카오톡 열쇠’ 단계에서 "
            "열쇠를 다시 찾습니다.",
    "ledger": "모은 기록에 맞지 않는 곳이 있어 멈췄습니다. 모은 글은 바뀌지 않았습니다. " + HELP,
    "config": "{name}의 설정 파일을 읽지 못했거나 맞지 않는 값이 있습니다. 바꾼 것은 없습니다. " + HELP,
    "slow": "모은 글이 많아 한 번 수집하는 데 45분이 넘게 걸립니다. 예약 실행은 그 전에 끊길 수 있어 여기서 멈췄습니다. " + HELP,
    "replace": "이미 있는 것을 바꾸지 않았습니다. 바꾸려면 한 번 더 확인합니다.",
    "declined": "Windows 권한 창에서 ‘예’를 누르지 않아 바꾼 것이 없습니다. 다시 누르고 권한 창에서 ‘예’를 누릅니다.",
    "elevation": "Windows가 관리자 권한으로 실행하지 못했습니다. 다시 누릅니다. 계속 같으면 PC를 다시 시작한 뒤 누릅니다.",
    "differs": "내용이 다른 예약이 이미 있어 그대로 두었습니다. 새로 등록하려면 그 예약을 바꾸도록 고르고 다시 누릅니다.",
    "disabled": "꺼 둔 예약이 있어 그대로 두었습니다. 다시 켜려면 그 예약을 바꾸도록 고르고 다시 누릅니다.",
    "absent": "예약이 없습니다. ‘예약 등록’ 단계에서 다시 등록합니다.",
    "install": "Windows가 예약을 등록하지 못했습니다. 다시 누릅니다. 계속 같으면 " + HELP,
    "unread": "Windows가 예약의 상태를 알려 주지 않아 그대로 두었습니다. 다시 누릅니다.",
    "unrun": "예약은 있지만 아직 실행된 적이 없습니다. ‘예약 등록’ 단계에서 다시 누르면 실행합니다.",
    "other_task": "내용이 다른 위키 예약이 이미 있어 아무것도 바꾸지 않았습니다. Claude Code에 ‘위키 예약 점검’을 부탁합니다.",
    "start": "예약은 등록했지만 실행을 시작하지 못했습니다. 다시 누릅니다.",
    "no_run": "예약은 등록했지만 2분이 지나도 실행되지 않았습니다. 다시 누릅니다. 계속 같으면 PC를 다시 시작한 뒤 누릅니다.",
    "limit": "예약 실행이 정해진 시간 안에 끝나지 않았습니다. 다시 누릅니다. 계속 같으면 " + HELP,
    "running": "수집이 지금 실행 중입니다. 몇 분 뒤 다시 누릅니다.",
    "refused": "예약 실행이 시작하자마자 멈췄습니다. ‘필요한 프로그램’과 ‘데이터 폴더’ 단계를 확인하고 다시 누릅니다.",
    "ended": "수집이 실행됐지만 오류로 끝났습니다. 이미 모은 글은 그대로 있습니다. 다시 누릅니다. 계속 같으면 " + HELP,
    "python": "예약에 적힌 Python을 찾지 못했습니다. ‘필요한 프로그램’ 단계에서 Python을 확인하고 예약을 다시 등록합니다.",
    "skills": "위키 정리 도구가 없습니다. ‘정리 도구 설치’ 단계부터 합니다.",
    "changed": "그사이 내용이 바뀌어 시작하지 않았습니다. 바뀐 수를 확인하고 다시 누릅니다.",
    "blocked": "직접 고친 파일이 있어 아무것도 설치하지 않았습니다. 목록에 보이는 그 파일을 다른 곳으로 옮긴 뒤 다시 누릅니다.",
    "vault": "위키 폴더가 없거나 비어 있습니다. ‘위키 폴더’ 단계부터 합니다.",
    "no_vault": "데이터 폴더에 위키와 이름이 같은 폴더가 있지만 위키에 있어야 할 파일이 없어 그대로 두었습니다. 그 폴더의 이름을 바꾸거나 "
                "다른 곳으로 옮긴 뒤 다시 누릅니다.",
    "setup": "{engine} 프로그램을 찾지 못했습니다. 설치한 뒤 다시 누릅니다.",
    "signin": "{engine}에 로그인되어 있지 않거나, 요금제가 아닌 방법으로 로그인되어 있습니다. 로그인 창에서 요금제를 쓰는 계정으로 로그인한 뒤 "
              "다시 누릅니다.",
    "engine": "{engine}의 로그인을 확인하지 못했습니다. 인터넷 연결을 확인하고 다시 누릅니다.",
    "unsent": "일부 파일을 보내지 못했습니다. 다시 세어 보고 한 번 더 보냅니다.",
    "error": "알 수 없는 오류로 멈췄습니다. 다시 누릅니다. 또 같은 곳에서 멈추면 " + HELP,
    **{code: text for code, text in setup.FOLDER.items()},
    **{("replace", app): text for app, text in setup.HELD.items()},
}


def text(reason, app=None, engine=None):
    return (TEXTS.get((reason, app)) or TEXTS[reason]).format(
        name=APPS[app].name if app else "llm-wiki", engine=engine and engines.ENGINES[engine].label)


def done_text(job):
    counts = job.told["counts"]
    if job.what in ("count", "send") and not counts["files"]:
        said = "새로 보낼 글이 없습니다. 고른 글은 이미 모두 보냈습니다." if counts["there"] else \
            "아직 보낼 글이 없습니다. 끝난 달의 글만 보내므로, 이번 달 글은 다음 달에 보낼 수 있습니다." if counts["held"] else \
            "보낼 글이 없습니다. 더 앞선 달부터 고릅니다."
        return said + " 고른 범위는 저장했습니다." * (job.what == "send")
    if job.what == "key" and counts["rooms"]:
        return "카카오톡 대화방 {rooms}개를 모두 열 수 있습니다.".format(**counts) if counts["keys"] == counts["rooms"] else (
            "카카오톡 대화방 {rooms}개 가운데 {keys}개를 열 수 있습니다. 나머지는 열쇠를 다시 찾을 때, 카카오톡이 다시 켜지면 그 대화방을 "
            "열어 둡니다. 그러면 그 열쇠도 찾을 수 있습니다.").format(**counts)
    return DONE[job.what].format(name=job.app and APPS[job.app].name)


# ----------

def rooms(app):
    registry.select(app)
    search = core.complete(registry.search_modules()[app].APP)
    con, _meta, _fresh = core.open_search(core.load_data_root(held(app)), search)
    newest, talks = {}, collections.Counter()
    with contextlib.closing(con):
        for container in core.containers(con, search):
            label, units = search["chunk_units"](con, container)
            if label and units:
                newest[label] = max(newest.get(label, 0), *(unit[1] or 0 for unit in units))
                talks[label.casefold()] += 1        # as collect.named compares them
    print(json.dumps({label: talks[label.casefold()] for label in sorted(newest, key=newest.get, reverse=True)}))


def main(argv):
    if argv[0] == "rooms":
        return rooms(argv[1])
    if argv[0] == "opens":
        return print(json.dumps(opens(argv[1])))
    ask = json.load(sys.stdin)
    if argv[0] == "manage":
        return cli.main(ask)
    folder, key = Path(argv[0]) / "jobs", argv[1]
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f"{key}.lock", "ab") as lock:        # Windows lets it go when this process ends, however it does
        try:
            fsio.lock_fd(lock.fileno())
        except OSError:
            print("busy")
            return 75
        job = Job(folder / f"{key}.json", ask)
        with contextlib.suppress(OSError):      # the server that asked may be gone
            print("started", flush=True)
        work(job)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
