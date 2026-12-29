# -*- coding: utf-8 -*-
"""The setup of the apps and of the wiki from the screen, by llm.md's steps: what is done (GET /api/setup), and the
presses that do the rest (POST /api/setup). What takes longer than a moment is a job, a process of its own
(setup_run.py); GET /api/setup/jobs reads what the jobs wrote.

What is done is not remembered but looked up each time: in what `tools/bootstrap.py doctor` says and in the files. CARDS
says for each card where that is seen, APPS in what the apps differ, ASKS what may be asked. The one thing stored is
what no evidence shows, setup.json in the app's own folder (folder): the apps the owner chose, whether a wiki is
wanted, what was put off. Only a press writes it.

No answer holds a value of a config, an address or a secret. The names of rooms are in that of /api/setup/rooms only."""
import contextlib
import datetime
import hashlib
import json
import os
import re
import shlex
import struct
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, NamedTuple

import engine_cli
import engines

from rawlayer import collect, conf, registry, schedule
from rawlayer.capture import fsio, paths
from tools import agentkit, bootstrap

from . import ingest, machine, status
from .vault import STATES

if sys.platform == "darwin":
    import fcntl

LIMIT = 300             # seconds for what the server itself waits for: doctor, the names of the rooms
TASKS = ("hub-sync", "wiki-ingest")         # what the card `tasks` registers
ELSEWHERE = "이 창은 프로젝트의 데이터 폴더가 아닌 다른 폴더를 보여 주고 있어 설정을 바꾸지 않습니다."
ELEVATED = "관리자 권한으로 연 창에서는 설정하지 않습니다. 창을 닫고 관리자 권한 없이 다시 엽니다."
NO_PYTHON = "설치된 Python %d.%d 이상을 찾지 못해 시작하지 않았습니다. ‘필요한 프로그램’ 단계에서 설치합니다." % bootstrap.PYTHON
BUSY = "앞에서 시작한 작업이 아직 실행 중이라 새로 시작하지 않았습니다. 끝난 뒤 다시 누릅니다."
STOPPED = "작업이 중간에 멈췄습니다. 같은 버튼을 다시 누르면 이어서 합니다."
STOPPED_SEND = "보내는 중에 멈췄습니다. 파일 수를 다시 세고 보내면 이어서 합니다."
UNSUPPORTED = "이 앱의 글은 Windows에서만 모을 수 있습니다."
UNREAD = "검색 자료를 지금 읽을 수 없습니다. 수집이 끝난 뒤 다시 엽니다."


# ---------- the apps: what is not in config/apps.py

class App(NamedTuple):
    name: str               # as the screen writes it
    needs: tuple            # (option, what the owner has to give while that option is not set); the last one, "", when
                            # doctor still misses something
    first: int = 0          # --max-items of the first collection (its card in llm.md 6)
    rest: int = 0           # and of each further one, 0 without a bound: a run of an hour still shows no number
    vault: str = "second-brain"
    secret: tuple = ("", "")        # (the option with its credential file, what the owner calls that)


APPS = {
    "claudecode": App("Claude Code", (("", "claude-folder"),), first=20, vault="dev-brain"),
    "discord": App("Discord", (("", "discord-app"),), first=5),
    "notion": App("Notion", (("", "notion-app"),), first=3),
    "gmail": App("Gmail", (("", "gmail-account"),), first=200, rest=1000,
                 secret=("gm_imap_password_file", "password")),
    "mattermost": App("Mattermost", (("mm_url", "mattermost-server"), ("", "mattermost-login")), first=20,
                      secret=("mm_token_file", "token")),
    "kakaotalk": App("카카오톡", (("", "kakaotalk-app"),), secret=("sources.keystore", "key")),
}


def row(app):
    """The app's row of config/apps.py."""
    return registry.table()[app]


def fetches(app):
    """Whether it has a fetch step: a sign-in to check, a bounded first collection, a sync option."""
    return row(app).archive is not None


def limit(app):
    """The seconds after which a scheduled run of the app is ended."""
    return row(app).schedule["limit_hours"] * 3600


def kept(file):
    """Beside a file that a job replaces: what it was, empty when there was none, and of a config only the values that
    the job sets, null for one it did not have. It goes when the job ends. After one that was stopped it is still there
    until the app's next job has asked which of the two is good (setup_run.settle)."""
    return file.with_name(file.name + ".before")


def aside(app):
    """[(file, whether it is as it was)] of the app's files that a job laid aside."""
    files = (registry.default_config(app), secret_file(app))
    return [(file, _as_it_was(file)) for file in files if file and os.path.isfile(kept(file))]


def _as_it_was(file):
    if file.name == "config.json":
        return undone(held := _json(file), _json(kept(file))) == held
    return (file.read_bytes() if file.is_file() else b"") == kept(file).read_bytes()


def undone(held, was):
    """A config with the values that a job set as they were."""
    return {name: value for name, value in {**held, **was}.items() if value is not None or name not in was}


def _json(file):
    try:
        found = fsio.read_json(file)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def config(app):
    """The app's config.json, {} when it is not there or cannot be read. What a stopped sign-in set in it does not count
    until that was asked."""
    file = registry.default_config(app)
    return undone(_json(file), _json(kept(file)))


def secret_file(app):
    """The app's credential file as a Path, None when its config names none."""
    part, _, key = APPS[app].secret[0].rpartition(".")
    held = config(app)
    value = (held.get(part) if part else held) or {}
    value = value.get(key) if isinstance(value, dict) else None
    return Path(value) if isinstance(value, str) and os.path.isabs(value) else None


def holds(file):
    """Whether there is a secret in it: a keystore without a key is `{}`."""
    return os.path.isfile(file) and file.stat().st_size > len("{}")


def has_secret(app):
    """Whether there is one that is replaced only when asked for: what a stopped job left is none yet."""
    file = secret_file(app)
    return bool(file and holds(old if os.path.isfile(old := kept(file)) else file))


def _unset(app, option):
    return bootstrap.path_state(config(app).get(option)) in ("unset", "placeholder")


# ---------- a program of the project, on the installed Python

def child(python, argv, given="", timeout=LIMIT):
    """(exit code, stdout, stderr) of `python -s -B <argv>` in the project's folder, `given` on its stdin; None as the
    code when it did not start or end. A secret goes in by `given` only. MM_TOKEN would win over the token file."""
    env = {**os.environ, "PATH": machine.path(), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    env.pop("MM_TOKEN", None)
    try:
        p = subprocess.run([python, "-s", "-B", *argv], cwd=conf.PROJECT_DIR, env=env, input=given.encode("utf-8"),
                           capture_output=True, timeout=timeout, creationflags=ingest.NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None, "", ""
    return p.returncode, *(b.decode("utf-8", "replace").replace("\r\n", "\n") for b in (p.stdout, p.stderr))


def doctor(python, *apps):
    """The report of doctor, of these apps alone when any is named; ValueError when it gave none. The marks that hold on
    one Windows only, of the task and of KakaoTalk's key, are left out when another one made them, and `came` says that
    some mark of the app is of another one. `cut`: a job that was to replace its sign-in was stopped, and the one that is
    there was not asked since. `shut`: KakaoTalk's key that is there opens no room."""
    report = json.loads(child(python, ["tools/bootstrap.py", "doctor", "--json",
                                       *(x for app in apps for x in ("--app", app))])[1])
    for app, entry in report["apps"].items():
        marks = entry.get("checkpoints") or {}
        others = {gate for gate, mark in marks.items() if not bootstrap.of_this_pc(mark)}
        entry["came"], stopped = bool(others), _stopped(app)
        entry["checkpoints"] = {gate: mark for gate, mark in marks.items()
                                if not (gate in others and gate in (*bootstrap.ON_THIS_PC, "6.5.2"))}
        entry["cut"] = fetches(app) and stopped
        entry["shut"] = not fetches(app) and (stopped or _in_doubt(entry)) and \
            child(python, ["-m", "wikiview.setup_run", "opens", app])[1].strip() != "true"
    return report


def _stopped(app):
    with contextlib.suppress(OSError):          # a job that ends now takes them away
        return not all(same for _file, same in aside(app))
    return False


def _in_doubt(entry):
    """Whether there is reason to try KakaoTalk's key: it was found on another PC, or the newest run read no talk or
    ended with 3, and no other was found since. It ends so too when many old talks are gone from the client."""
    found, index = entry["checkpoints"].get("6.5.2", {}).get("at", ""), entry.get("index") or {}
    runs = (entry.get("log") or {}).get("steps") or []
    nothing = index.get("state") in ("ok", "stale") and not index.get("total") or \
        any(run["step"] == "capture" and run["rc"] == 3 for run in runs)
    return entry["came"] and not found or nothing and found <= (runs[-1]["at"] if runs else "")


# ---------- the evidence

OWN = ("make", "moved", "yours", "key", "first", "all")     # the cards of one app, each needing those before it
PATH = (*OWN, "register", "verify")                         # and the two that all apps share


def place(app, entry):
    """How far the app is by its entry in doctor's report: the index in PATH of its first card that is not done."""
    held, index = entry.get("config") or {}, entry.get("index") or {}
    step = entry["next"]["step"]
    general = {theirs: step for step, theirs in bootstrap.CARD_STEPS.get(app, {}).items()}.get(step, step)
    if not held.get("exists") or not held.get("readable"):
        card = "make"
    elif held.get("moved"):
        card = "moved"
    elif entry["cut"]:
        card = "yours"
    elif step == "6.5.2" or general not in ("5.1", "5.3") and entry["shut"]:
        card = "key"
    elif step == "8":
        return len(PATH)
    elif step == "9":       # what is wrong with an app that ran before is for the overview, which names `why`
        if index.get("state") not in ("outdated", "unreadable", "error"):
            return len(PATH)
        card = "first"
    elif general == "5.5":
        card = "all" if index.get("total") and fetches(app) else "first"
    else:
        card = {"5.6": "all"} | dict.fromkeys(("5.7", "5.8", "5.9", "5.10"), "register")
        card = card.get(general, "yours")
    if card == "register" and all(gate in entry["checkpoints"] for gate in ("5.8", "5.9")):
        card = "verify"
    return PATH.index(card)


def folder_problem(report):
    """(code, what the owner reads) of what keeps the project or its data folder from being used, ("", "") without.
    "owner" alone keeps nothing from it: every git command of a collection trusts the folder (rawlayer.capture.precheck,
    rawlayer.core.capture), and only what updates the project does not."""
    here, checkout, data = report["machine"], report["machine"]["checkout"], report["machine"]["data_parent"]
    found = {"place": not checkout["under_profile"],
             "git": here["git"]["found"] and not checkout["work_tree"] and not checkout["foreign"],
             "locked": data["exists"] and data["locked"],
             "acl": data["exists"] and data["acl"] != "ok", "search": data["exists"] and data["search"] != "ok",
             "inside": data["exists"] and data["in_work_tree"], "owner": checkout["foreign"]}
    code = next((code for code, wrong in found.items() if wrong), "")
    return code, FOLDER.get(code, "")


FOLDER = {
    "place": "프로젝트 폴더가 내 사용자 폴더 밖에 있습니다. llm-wiki를 종료하고 폴더를 사용자 폴더 안으로 옮긴 뒤 다시 엽니다.",
    "git": "프로젝트 폴더를 Git으로 받지 않아 수집이 시작되지 않습니다. 사용자 폴더 안에 Git으로 다시 받은 뒤 그 안의 llm-wiki를 엽니다.",
    "locked": "데이터는 그대로 있지만 전에 쓰던 Windows 계정의 것이라 지금 계정으로는 열 수 없습니다. Windows를 다시 설치했거나 폴더를 다른 "
              "PC에서 가져오면 이렇게 됩니다. 설정의 ‘데이터 폴더’ 단계에서 지금 계정도 열 수 있게 고칩니다. 지우는 것은 없습니다.",
    "acl": "데이터 폴더를 이 PC의 다른 계정도 열 수 있거나, 폴더의 권한을 읽지 못했습니다. ‘데이터 폴더’ 단계에서 고칩니다.",
    "search": "Windows 검색이 데이터 폴더를 읽고 있습니다. 색인 옵션에서 데이터 폴더의 체크를 지웁니다.",
    "inside": "데이터 폴더가 다른 Git 폴더 안에 있어 수집이 시작되지 않습니다. 사용자 폴더에 있는 .git 폴더를 다른 곳으로 옮깁니다.",
    "owner": "프로젝트 폴더가 다른 Windows 계정의 것으로 되어 있습니다. Windows를 다시 설치했거나 폴더를 복사해 오면 이렇게 됩니다. 수집은 "
             "그대로 되지만 Git이 새 버전을 받지 않습니다. Claude Code에 ‘프로젝트 폴더를 Git이 믿는 폴더로 등록’을 부탁합니다.",
}
if bootstrap.MAC:
    FOLDER |= {
        "place": FOLDER["place"].replace("llm-wiki를 종료하고", "이 화면을 끄고"),
        "git": "프로젝트 폴더를 Git으로 받지 않아 수집이 시작되지 않습니다. 사용자 폴더 안에 Git으로 다시 받은 뒤 그 안에서 이 화면을 엽니다.",
        "locked": "데이터는 그대로 있지만 지금 계정에는 폴더를 열 권한이 없습니다. 폴더를 다른 Mac에서 가져오면 이렇게 될 수 있습니다. 설정의 "
                  "‘데이터 폴더’ 단계에서 지금 계정도 열 수 있게 고칩니다. 지우는 것은 없습니다.",
        "acl": "데이터 폴더를 이 Mac의 다른 사용자도 열 수 있거나, 폴더의 권한을 읽지 못했습니다. ‘데이터 폴더’ 단계에서 고칩니다.",
        "search": "Spotlight가 데이터 폴더를 읽을 수 있습니다. ‘데이터 폴더’ 단계에서 고칩니다.",
        "owner": "프로젝트 폴더가 이 Mac의 다른 사용자 것으로 되어 있습니다. 수집은 그대로 되지만 Git이 새 버전을 받지 않습니다. Claude Code에 "
                 "‘프로젝트 폴더를 Git이 믿는 폴더로 등록’을 부탁합니다.",
    }


class Facts:
    """What GET /api/setup knows once, for all cards. In a data folder that this account may not read all looks as if it
    were not there, so nothing is said of an app then."""

    def __init__(self, site, programs, report):
        self.data, self.programs, self.report = site.data, programs, report
        self.locked = bool(report["machine"]["data_parent"].get("locked"))
        self.apps, self.jobs = {} if self.locked else report["apps"], jobs(site.data)
        self.started, self.settings = settings(site.data)
        self.chosen = [] if self.locked else [app for app in self.settings["apps"] if not registry.unsupported(app)]
        self.at = {app: place(app, self.apps[app]) for app in APPS if app in self.apps}
        self.vaults = site.names()
        self.wanted = self.settings["wiki"]
        if self.wanted is None and self.vaults:
            self.wanted = True
        self.missing = missing_vaults(site.data, self.chosen)
        self.changes, self.blocked = skill_files()
        self.tasks = {name: bool(self.report.get("wiki", {}).get(name, {}).get("registered"))
                      for name in (*TASKS, "morning-brief", "schedule-refresh", "images")}
        self.ingested = [name for name in self.vaults if _ingested(site.data, name)]
        self.engine = os.path.isfile(site.data / "jobs" / "engines.json") or bool(self.ingested)
        self.live = []          # the chosen apps that were not put off, known once their own cards are

    def ready(self, app):
        """Python, Git, on Windows PowerShell, and the project in its place."""
        return (all(p["state"] == "ok" for p in self.programs if p["id"] != "claude")
                and folder_problem(self.report)[0] != "git"
                and not any(re.match(r"machine 0\.[12]:", line) for line in self.report["attention"]))


def _ingested(data, name):
    try:
        return status.ingested(data, name)
    except (OSError, ValueError):       # its state.json was cut off, or a run writes it: no one knows
        return False


def missing_vaults(data, apps):
    return [name for name in STATES if name in {APPS[app].vault for app in apps} and not collect.is_vault(data / name)]


def skill_files():
    """([{"path", "state"}] of what `agents install` would write, the same of what it would not touch)."""
    rows, _mismatch = agentkit.Kit().status()
    changes, blocked = ([{"path": path, "state": state} for path, state in rows.items() if state in states]
                        for states in (("absent", "stale"), ("modified", "foreign")))
    return changes, blocked


# ---------- the cards

class Card(NamedTuple):
    done: Callable              # (facts, app) -> whether the evidence says so
    needs: tuple = ()           # the cards that come first, of the same app where they are an app's
    key: str = ""               # the job that runs here is of the "app" or of the "pc"; "" none
    each: bool = False          # one for each chosen app
    applies: Callable = lambda _facts, _app: True
    skip: bool = True


def _past(card):
    return lambda facts, app: facts.at[app] > PATH.index(card)


def _all_past(card):
    return lambda facts, _app: bool(facts.live) and all(facts.at[app] > PATH.index(card) for app in facts.live)


def _wiki(facts, _app):
    return facts.wanted is True


def _second(facts, _app):
    return _wiki(facts, None) and "second-brain" in (*facts.vaults, *facts.missing)


CARDS = {
    "programs": Card(Facts.ready, skip=False),
    "apps": Card(lambda facts, _app: bool(facts.chosen), skip=False),
    "folder": Card(lambda facts, _app: not facts.locked and folder_problem(facts.report)[0] not in (
        "acl", "search", "inside"), key="pc", skip=False),
    "make": Card(_past("make"), key="app", each=True),
    "moved": Card(_past("moved"), ("make",), "app", True,
                  lambda facts, app: bool((facts.apps[app].get("config") or {}).get("moved"))),
    "yours": Card(_past("yours"), ("make", "moved"), "app", True),
    "key": Card(_past("key"), ("yours",), "app", True, lambda _facts, app: not fetches(app)),
    "first": Card(_past("first"), ("yours", "key"), "app", True),
    "all": Card(_past("all"), ("first",), "app", True, lambda _facts, app: fetches(app)),
    "register": Card(_all_past("register"), key="pc"),
    "verify": Card(_all_past("verify"), ("register",), "pc"),
    "wiki": Card(lambda facts, _app: facts.wanted is not None, skip=False),
    "skills": Card(lambda facts, _app: not facts.changes, (), "pc", applies=_wiki),
    "vault": Card(lambda facts, _app: not facts.missing, (), "pc", applies=_wiki),
    "engine": Card(lambda facts, _app: facts.engine, ("vault",), "pc", applies=_wiki),
    "send": Card(lambda _facts, app: sent(app), ("first", "vault"), "app", True, _wiki),
    "tasks": Card(lambda facts, _app: all(facts.tasks[name] for name in TASKS), ("skills", "vault", "engine"), "pc",
                  applies=_second),
    "ingest": Card(lambda facts, _app: bool(facts.ingested), ("skills", "vault", "engine"), applies=_wiki),
}


def sent(app):
    return not _unset(app, f"{row(app).wiki[0]}_wiki_project")


def _order(chosen):
    """(card, app or None) of every card: the cards of an app stand together, before those that all apps share."""
    names = list(CARDS)
    before, after = names[:names.index(OWN[0])], names[names.index(OWN[-1]) + 1:]
    yield from ((name, None) for name in before)
    yield from ((name, app) for app in chosen for name in OWN)
    for name in after:
        yield from ((name, app) for app in (chosen if CARDS[name].each else [None]))


def cards(facts):
    """(the rows of the cards, the one that is next or None). A card that was put off puts off those that need it. Next
    is the first open one that can be pressed: while an app's job runs, the owner goes on with another app. Which cards
    there are after the folder's is not known while it cannot be read."""
    put_off, state = set(facts.settings["skipped"]), {}
    for name, app in [("programs", None), ("folder", None)] if facts.locked else _order(facts.chosen):
        card = CARDS[name]
        if name == PATH[len(OWN)]:
            facts.live = [app for app in facts.chosen if "skipped" not in [state.get((own, app)) for own in OWN]]
        if not card.applies(facts, app):
            continue
        needs = [state.get((need, app if CARDS[need].each else None)) for need in card.needs]
        nobody = name in PATH[len(OWN):] and facts.chosen and not facts.live
        state[name, app] = "done" if card.done(facts, app) else \
            "skipped" if nobody or _written(name, app) in put_off or "skipped" in needs else "later"

    def able(name, app):
        card = CARDS[name]
        if card.key and facts.jobs.get(app or "pc", {}).get("state") == "running":
            return False
        if name in PATH[len(OWN):]:
            return any(facts.at[app] == PATH.index(name) for app in facts.live)
        return all(state.get((need, app if CARDS[need].each else None), "done") == "done" for need in card.needs)
    later = [ref for ref, how in state.items() if how == "later"]
    now = next((ref for ref in later if able(*ref)), later[0] if later else None)
    if not facts.started and facts.chosen:
        now = None
    elif now:
        state[now] = "now"
    return [{"card": name, "app": app, "state": how} for (name, app), how in state.items()], now


def _written(name, app):
    return f"{name}:{app}" if app else name


# ---------- what is stored

_saving = threading.Lock()


def folder(data):
    """The viewer's own folder for the data folder `data`: Edge's profile, the app's log, setup.json and the jobs, never
    in the data."""
    name = hashlib.sha256(os.path.normcase(Path(data).resolve()).encode("utf-8", "surrogatepass")).hexdigest()[:16]
    own = Path.home() / "Library/Application Support" if bootstrap.MAC else Path(os.environ["LOCALAPPDATA"])
    return own / "llm-wiki" / name


def settings(data):
    """(whether setup.json is there, what it says). Without one that can be read the apps that have a config count as
    chosen, and the next press writes it anew."""
    there = {"v": 1, "apps": [app for app in APPS if os.path.isfile(registry.default_config(app))], "wiki": None,
             "skipped": []}
    try:
        found = fsio.read_json(folder(data) / "setup.json")
    except (OSError, ValueError):
        return False, there
    return (True, found) if isinstance(found, dict) and there.keys() <= found.keys() else (False, there)


def _store(site, change):
    """Write what `change` makes of the settings; a press that changes nothing writes nothing."""
    with _saving:
        there, old = settings(site.data)
        new = {**old, **change(old)}
        if new != old or not there:
            at = folder(site.data)
            at.mkdir(parents=True, exist_ok=True)
            fsio.atomic_write(at / "setup.json", json.dumps(new, ensure_ascii=False, indent=1).encode("utf-8"))


# ---------- the jobs

def jobs(data):
    """{key: what its job last wrote}. A job ends with its process, whatever ends that, and its lock with it: one that
    still says "running" and holds no lock was stopped."""
    found = {}
    for key in ("pc", *APPS):
        file = folder(data) / "jobs" / f"{key}.json"
        goes = _held(file.with_suffix(".lock"))         # first: a job that ends now has written its end by the read
        try:
            job = json.loads(fsio.read_shared(file))
        except (OSError, ValueError):
            continue
        if job["state"] == "running":
            job["seconds"] = int((_now() - moment(job["at"])).total_seconds())
            if not goes:
                job.update(state="stopped", message=STOPPED_SEND if job["what"] == "send" else STOPPED)
        found[key] = job
    return found


def _held(lock):
    """Whether a process holds the lock of its first byte. To read that byte is refused then, and unlike an attempt to
    take the lock it cannot get in the way of a job that starts. A Mac refuses no reading, but says who has a lock."""
    try:
        with open(lock, "rb") as fh:
            if sys.platform == "darwin":        # struct flock: start, length, process, kind, from where
                said = fcntl.fcntl(fh, fcntl.F_GETLK, struct.pack("qqihh", 0, 1, 0, fcntl.F_WRLCK, 0))
                return struct.unpack("qqihh", said)[3] != fcntl.F_UNLCK
            fh.read(1)
    except FileNotFoundError:
        return False
    except PermissionError:
        return True
    return False


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def moment(text):
    """The time that doctor, task.log and a job's file write."""
    return datetime.datetime.fromisoformat(text)


def _begin(site, key, ask):
    """Start the job's process and wait for its first word: "started" once it holds the lock and has written its file,
    "busy" when another one holds the lock. Its request goes in by stdin, for it can hold a secret."""
    python, version = machine.python()
    if not python or version < bootstrap.PYTHON:
        return _refuse(NO_PYTHON)
    p = ingest.outside([python, "-s", "-B", "-m", "wikiview.setup_run", str(folder(site.data)), key],
                       ingest.NO_WINDOW, cwd=conf.PROJECT_DIR, stdin=subprocess.PIPE,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    threading.Thread(target=p.wait, daemon=True).start()
    with p.stdout, contextlib.suppress(OSError):        # it ended at once: its silence says so
        with p.stdin:
            p.stdin.write(json.dumps(ask).encode("ascii"))
        said = p.stdout.readline().strip()
        if said == b"started":
            return 202, {"started": True}
        if said == b"busy":
            return 409, {"error": "busy", "message": BUSY}
    return _refuse("작업을 시작하지 못했습니다. 다시 눌러도 같으면 llm-wiki를 다시 엽니다.")


def _refuse(text, error="refused"):
    return 409, {"error": error, "message": text}


# ---------- GET

def look(site, _query, _body):
    """GET /api/setup."""
    if elsewhere(site):
        return 200, {"elsewhere": True, "programs": machine.machine()}
    with ThreadPoolExecutor(1) as pool:
        programs = pool.submit(machine.machine)
        # without an installed Python the one of this process says what is there; the card `programs` stays open
        report = doctor(machine.python()[0] or ingest._python("python.exe"))
        facts = Facts(site, programs.result(), report)
    rows, now = cards(facts)
    code, text = folder_problem(report)
    return 200, {"elsewhere": False, "started": facts.started, "now": now and dict(zip(("card", "app"), now)),
                 "cards": rows, "programs": facts.programs, "folder": {"problem": code, "text": text},
                 "apps": {app: _app(facts, app) for app in APPS if app in facts.apps}, "wiki": _wiki_state(facts),
                 "jobs": facts.jobs}


def _app(facts, app):
    entry = facts.apps[app]
    held, steps = entry.get("config") or {}, (entry.get("log") or {}).get("steps")
    last = steps[-1]["at"] if steps else None
    task = _other_task(facts, app) or {True: "registered", False: "absent"}.get(entry.get("task", {}).get("registered"),
                                                                           "unknown")
    return {"chosen": app in facts.chosen, "configured": bool(held.get("exists")), "at": [*PATH, ""][facts.at[app]],
            "unsupported": bool(registry.unsupported(app)),
            "step": entry["next"]["step"], "why": entry["next"]["why"], "need": need(app, entry),
            "total": (entry.get("index") or {}).get("total"),
            "replace": APPS[app].secret[1] if has_secret(app) else "", "task": task,
            "every_hours": row(app).schedule["every_hours"],
            "differs": facts.jobs["pc"]["differs"].get(app, []) if task == "differs" else [],
            "checked": entry["checkpoints"].get("5.10", {}).get("at"), "last_run": last,
            "quiet_days": max(0, (_now() - moment(last)).days) if last else 0, "unfinished": _unfinished(app, entry),
            "sent": sent(app)}


def _unfinished(app, entry):
    """Whether the app's newest run has no end in its log yet, and could still come to one: it goes on, or was stopped.
    Of its begin the log has no time: its last write is that, until the first step, whose line has its end and length."""
    log, root = entry.get("log") or {}, paths.data_root(app)
    if log.get("complete", True) and not log.get("newer_started"):
        return False
    try:
        began = (root / "reports" / "task.log").stat().st_mtime
    except OSError:
        return False
    if not log["newer_started"] and (steps := (schedule.last_run(root) or {}).get("steps")):
        at, seconds = re.fullmatch(r"(\S+) .* seconds=(-?[0-9]+)", steps[0][0]).groups()
        began = moment(at).timestamp() - int(seconds)
    return _now().timestamp() - began < limit(app)


def need(app, entry):
    """What the app's next card waits for from the owner, "" for nothing."""
    at = place(app, entry)
    if at == PATH.index("key"):
        return "library" if entry.get("library") is False else "key"
    if at != PATH.index("yours"):
        return ""
    option, what = next((o, w) for o, w in APPS[app].needs if not o or _unset(app, o))
    return what if option or entry["next"]["step"] != "5.3" else ""


def _other_task(facts, app):
    """"differs" or "disabled" when the last look at the tasks found the app's so: only an administrator sees that."""
    said = (facts.jobs.get("pc", {}).get("apps") or {}).get(app)
    return said if said in ("differs", "disabled") and facts.at[app] == PATH.index("register") else None


def _wiki_state(facts):
    problem = ""
    try:
        chosen = engines.load(facts.data)
    except engines.Refused as no:       # its text is about a file to repair, which nobody may read while it is locked
        chosen = {"vaults": {}, "confirmed": {}, "cap_usd": engines.CAP_USD}
        problem = "" if facts.locked else bootstrap.mask(no.text)
    return {"wanted": facts.wanted, "vaults": facts.vaults, "missing": facts.missing,
            "skills": {"changes": facts.changes, "blocked": facts.blocked}, "problem": problem,
            "engines": [{"id": name, "label": e.label, "company": e.company, "country": e.country, "data": e.data,
                         "billed": e.billed, "model": e.model, "locked": e.locked,
                         "confirmed": not engines.unconfirmed(chosen, name), "key": os.path.isfile(_key(facts.data, name))}
                        for name, e in engines.ENGINES.items()],
            "uses": {name: chosen["vaults"][name]["engine"] for name in facts.vaults
                     if facts.engine and name in chosen["vaults"]},
            "sent_text": engines.SENT, "cap_usd": chosen["cap_usd"], "tasks": facts.tasks}


def _key(data, engine):
    return data / "keys" / f"{engine}.txt"


def running(site, _query, _body):
    """GET /api/setup/jobs."""
    return 200, {"jobs": {} if elsewhere(site) else jobs(site.data)}


def rooms(site, query, _body):
    """GET /api/setup/rooms?app=: the names `collect` would use, those with the newest text first, how many talks have
    the same one where it is more than one, which of them the config sends now, and from which month."""
    app = query.get("app")
    if elsewhere(site) or app not in APPS:
        return 400, {"error": "request"}
    if (listed := _rooms(app)) is None:
        return _refuse(UNREAD)
    held, prefix = config(app), row(app).wiki[0]
    include = held.get(f"{prefix}_wiki_include") or []
    return 200, {"rooms": list(listed), "same": {name: n for name, n in listed.items() if n > 1},
                 "chosen": [name for name in listed if collect.named(name, include)],
                 "since": held.get(f"{prefix}_wiki_since") or ""}


def _rooms(app):
    """{name: how many talks have it}, None when the index cannot be read. The mails are one stream, whatever their
    subjects."""
    if row(app).wiki[1] == "mail":
        return {}
    rc, out, _err = child(machine.python()[0] or "", ["-m", "wikiview.setup_run", "rooms", app])
    return json.loads(out) if rc == 0 else None


def elsewhere(site):
    """Whether the viewer shows another folder than the project's own data folder."""
    return os.path.normcase(os.path.abspath(site.data)) != os.path.normcase(os.path.abspath(paths.DATA_PARENT))


# ---------- POST: what may be asked

def _text(pattern):
    return lambda _site, value: isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _one_of(names):
    return lambda _site, value: isinstance(value, str) and value in names


def _some_of(names):
    """A list of different ones of names(site)."""
    return lambda site, value: (isinstance(value, list) and all(isinstance(x, str) for x in value)
                                and len(set(value)) == len(value) and set(value) <= set(names(site)))


def _yes(_site, value):
    return isinstance(value, bool)


def _number(_site, value):
    return type(value) is int and 0 <= value < 10**9


def _month(_site, value):
    return value is None or _text(r"[0-9]{4}-(0[1-9]|1[0-2])")(None, value)


def _listed(_site, value):
    return value is None or _some_of(lambda _site: value)(None, value) and bool(value)


LINE = r"[^\x00-\x1f\x7f]{1,256}"       # it goes to a program as one line
APP = _one_of(APPS)
FETCHING = _one_of([app for app in APPS if fetches(app)])
KAKAO = _one_of(["kakaotalk"])


class Ask(NamedTuple):
    """One value of "do". `fields`, and `may` for those that can be left out: name -> (site, value) -> does it fit."""
    fields: dict
    may: dict = {}
    key: str = ""               # the key of the job it starts, "app" for the app it names; "" when it is done at once
    now: Callable = None        # (site, ask) -> (status, answer): done at once, or before the job None or a refusal


def _choose(site, ask):
    _store(site, lambda _old: {"apps": [app for app in APPS if app in ask["apps"]]})
    return 200, {"ok": True}


def _skip(site, ask):
    _store(site, lambda old: {"skipped": sorted({*old["skipped"], _written(ask["card"], ask["app"])})})
    return 200, {"ok": True}


def _unskip(site, ask):
    """With the card come back those it needs: one of them may be what put it off."""
    back, todo = set(), [ask["card"]]
    while todo:
        name = todo.pop()
        back.add(_written(name, ask["app"] if CARDS[name].each else None))
        todo += CARDS[name].needs
    _store(site, lambda old: {"skipped": [x for x in old["skipped"] if x not in back]})
    return 200, {"ok": True}


def _want(site, ask):
    _store(site, lambda _old: {"wiki": ask["yes"]})
    return 200, {"ok": True}


def _open(site, ask):
    """A window for what only the owner can do. The programs are fixed."""
    if bootstrap.MAC:
        return _terminal(folder(site.data), {
            "claude-install": "curl -fsSL https://claude.ai/install.sh | bash",
            "claude-signin": shlex.join([str(engine_cli.CLAUDE), "auth", "login"]),
            "codex-signin": shlex.join([str(engine_cli.codex_exe() or "codex"), "login"])}[ask["what"]])
    system = conf.system_dir()
    argv, how = {
        "search-options": ([system / "control.exe", "srchadmin.dll"], 0),
        "claude-install": ([system / "WindowsPowerShell/v1.0/powershell.exe", "-NoExit", "-Command",
                            "irm https://claude.ai/install.ps1 | iex"], subprocess.CREATE_NEW_CONSOLE),
        "claude-signin": ([engine_cli.CLAUDE, "auth", "login"], subprocess.CREATE_NEW_CONSOLE),
        "codex-signin": ([engine_cli.codex_exe() or "", "login"], subprocess.CREATE_NEW_CONSOLE)}[ask["what"]]
    try:
        p = ingest.outside([str(x) for x in argv], how, cwd=Path.home())
    except OSError:
        return _refuse("그 프로그램이 이 PC에 없어 창을 열지 못했습니다. 먼저 설치합니다.")
    threading.Thread(target=p.wait, daemon=True).start()
    return 200, {"ok": True}


def _terminal(own, command):
    """A window of the Terminal app that runs `command`: it opens a file with this name for that."""
    file = own / "llm-wiki.command"
    try:
        own.mkdir(parents=True, exist_ok=True)
        fsio.atomic_write(file, f"#!/bin/sh\n{command}\n".encode())
        file.chmod(0o700)
        subprocess.run(["/usr/bin/open", str(file)], check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return _refuse("터미널 창을 열지 못했습니다. 다시 누릅니다.")
    return 200, {"ok": True}


def _engine(site, ask):
    """Let the vaults use the engine, and use it. A key is written once the company's name was typed right."""
    data, engine, new, file = site.data, ask["engine"], ask.get("key"), _key(site.data, ask["engine"])
    if bool(new) and not engines.ENGINES[engine].billed or not ask["vaults"]:
        return 400, {"error": "request"}
    if engines.ENGINES[engine].billed and not new and not file.is_file():
        return _refuse("이 엔진은 API 키가 있어야 씁니다. 키를 붙여 넣습니다.")
    if new and file.is_file() and not ask.get("replace"):
        return _refuse("저장된 키가 이미 있습니다. 새 키로 바꾸려면 바꾸기를 고릅니다.", "replace")
    try:
        with _saving:
            for vault in ask["vaults"]:
                held = engines.load(data)
                if engine not in held["vaults"][vault]["allowed"] or engines.unconfirmed(held, engine):
                    engines.allow(data, vault, engine, ask.get("company", ""))
            if new:
                file.parent.mkdir(exist_ok=True)
                fsio.atomic_write(file, new.encode("ascii"))
            for vault in ask["vaults"]:
                held = engines.load(data)["vaults"][vault]["engine"]
                if held != engine or not (data / "jobs/engines.json").is_file():
                    engines.use(data, vault, engine)
    except engines.Refused as no:
        return _refuse(bootstrap.mask(no.text))
    return 200, {"ok": True}


def _new_secret(_site, ask):
    """Before a job that writes the app's credential: the one that is there is replaced only when asked for."""
    app = ask.get("app") or ask["do"]
    if app == "mattermost" and not ask["server"] and _unset(app, "mm_url"):
        return 400, {"error": "request"}
    return _refuse(HELD[app], "replace") if has_secret(app) and not ask.get("replace") else None


HELD = {"gmail": "저장된 앱 비밀번호가 이미 있어 바꾸지 않았습니다. 새 비밀번호로 바꾸려면 한 번 더 확인합니다.",
        "mattermost": "저장된 로그인이 이미 있어 바꾸지 않았습니다. 다시 로그인하려면 한 번 더 확인합니다.",
        "kakaotalk": "저장된 카카오톡 열쇠가 이미 있어 바꾸지 않았습니다. 다시 찾으려면 한 번 더 확인합니다."}


def _same_skills(_site, ask):
    if len(skill_files()[0]) != ask["changes"]:
        return _refuse("그사이 설치할 파일이 바뀌어 시작하지 않았습니다. 목록을 다시 확인하고 누릅니다.", "changed")
    return None


def counted(ask):
    """What a `count` was of, for the job's file, which holds no name of a room."""
    return hashlib.sha256(json.dumps([ask["app"], ask["since"], ask["rooms"] and sorted(ask["rooms"])]).encode()
                          ).hexdigest()


def _may_send(site, ask):
    """A room must be one of those that are listed now. The private talks of kakaotalk go one by one, never all. What is
    sent was counted right before, and the owner saw that number. What an earlier `send` kept of the rooms and the month
    is replaced only when asked for."""
    app, rooms, held, prefix = ask["app"], ask["rooms"], config(ask["app"]), row(ask["app"]).wiki[0]
    listed = {} if rooms is None else _rooms(app)
    if listed is None:
        return _refuse(UNREAD)
    wrong = app == "kakaotalk" if rooms is None else not set(rooms) <= set(listed)
    if wrong:
        return 400, {"error": "request"}
    if ask["do"] == "count":
        return None
    job = jobs(site.data).get(app, {})
    if (job.get("what"), job.get("state"), job.get("of"), job.get("counts", {}).get("files")) != (
            "count", "done", counted(ask), ask["files"]):
        return _refuse("고른 범위의 파일 수를 세지 않았거나, 센 뒤에 바뀌어 보내지 않았습니다. 파일 수를 다시 셉니다.", "changed")
    if ask.get("replace") or not held.get(f"{prefix}_wiki_project"):
        return None
    include = held.get(f"{prefix}_wiki_include") or []
    same = not include if rooms is None else {name for name in listed if collect.named(name, include)} == set(rooms)
    return None if same and (held.get(f"{prefix}_wiki_since") or "") == (ask["since"] or "") else _refuse(
        "전에 고른 범위와 달라 보내지 않았습니다. 앞으로도 이번에 고른 범위로 보내려면 한 번 더 확인합니다.", "replace")


_CARD = {"card": _one_of([name for name, card in CARDS.items() if card.skip]),
         "app": lambda _site, value: value is None or APP(None, value)}
_SEND = {"app": APP, "since": _month, "rooms": _listed}
ASKS = {
    "choose": Ask({"apps": lambda site, value: _some_of(lambda _site: APPS)(site, value) and bool(value)}, now=_choose),
    "skip": Ask(_CARD, now=_skip),
    "unskip": Ask(_CARD, now=_unskip),
    "wiki": Ask({"yes": _yes}, now=_want),
    "open": Ask({"what": _one_of(["claude-install", "claude-signin", "codex-signin",
                                  *["search-options"][bootstrap.MAC:]])}, now=_open),
    "engine": Ask({"vaults": _some_of(lambda site: site.names()), "engine": _one_of(engines.ENGINES)},
                  {"company": _text(LINE), "key": _text("[!-~]{8,4096}"), "replace": _yes}, now=_engine),
    "protect": Ask({}, key="pc"),
    "make": Ask({"app": APP}, key="app"),
    "moved": Ask({"app": APP}, key="app"),
    "look": Ask({"app": APP}, key="app"),
    "gmail": Ask({"address": _text(r"[a-zA-Z0-9._%+'-]{1,64}@[a-zA-Z0-9.-]{1,190}"),
                  "password": _text(r"(\s*[a-zA-Z0-9]){16}\s*")},
                 {"replace": _yes}, "gmail", _new_secret),
    "mattermost": Ask({"server": _text(r"|https://[a-zA-Z0-9.-]{1,253}(:[0-9]{1,5})?(/[a-zA-Z0-9_.~/-]{0,200})?"),
                       "login": _text(LINE), "password": _text(LINE), "code": _text(r"|(\s*[0-9]){6}\s*")},
                      {"replace": _yes}, "mattermost", _new_secret),
    "library": Ask({"app": KAKAO}, key="app"),
    "key": Ask({"app": KAKAO, "confirm": _one_of(["restart"])}, {"replace": _yes}, "app", _new_secret),
    "first": Ask({"app": APP}, key="app"),
    "all": Ask({"app": FETCHING}, key="app"),
    "register": Ask({"replace": _some_of(lambda _site: APPS)}, key="pc"),
    "verify": Ask({}, key="pc"),
    "skills": Ask({"changes": _number}, key="pc", now=_same_skills),
    "vault": Ask({}, key="pc"),
    "signin": Ask({"engine": _one_of([name for name, e in engines.ENGINES.items() if not e.billed])}, key="pc"),
    "tasks": Ask({}, key="pc"),
    "count": Ask(_SEND, key="app", now=_may_send),
    "send": Ask({**_SEND, "files": _number}, {"replace": _yes}, "app", _may_send),
}


def press(site, _query, body):
    """POST /api/setup {"do", and the fields of ASKS}. 200: done. 202: a job is started. 400: no such request, nothing
    started or changed. 409: not now, with what the owner reads. While the data folder cannot be read, only what makes
    it readable and a window can be asked for: any other press would go by what looks as if it were not there."""
    given = {name: value for name, value in body.items() if name != "do"}
    ask = ASKS.get(body.get("do")) if isinstance(body.get("do"), str) else None
    if ask and body["do"] not in ("protect", "open") and not elsewhere(site) and bootstrap.locked(site.data):
        return _refuse(FOLDER["locked"], "locked")
    if not ask or not ask.fields.keys() <= given.keys() <= ask.fields.keys() | ask.may.keys() \
            or not all({**ask.fields, **ask.may}[name](site, value) for name, value in given.items()):
        return 400, {"error": "request"}
    if "card" in given and CARDS[given["card"]].each != bool(given["app"]):
        return 400, {"error": "request"}
    if elsewhere(site):
        return _refuse(ELSEWHERE)
    if schedule.elevated():
        return _refuse(ELEVATED)
    if any(map(registry.unsupported, filter(None, [*given.get("apps", ()), given.get("app")]))):
        return _refuse(UNSUPPORTED)
    answer = ask.now(site, body) if ask.now else None
    return answer or _begin(site, given["app"] if ask.key == "app" else ask.key, body)


ROUTES = {("GET", "/api/setup"): look, ("GET", "/api/setup/jobs"): running, ("GET", "/api/setup/rooms"): rooms,
          ("POST", "/api/setup"): press}
