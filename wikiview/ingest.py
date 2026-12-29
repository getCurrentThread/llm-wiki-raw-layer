# -*- coding: utf-8 -*-
"""An ingest from the screen: what a run would do now and what that may cost, and its start once the owner has confirmed
the engine, the model and the number of calls.

The runner is the installed one, which the scheduled task runs. It is called and never imported: it may be older than
this package. Its plan names the sources, and they name rooms and people, so an answer holds its counts alone; the text
of a refusal is the runner's (engines.Refused). A run that was started goes on when the window and the server end. A
server that starts later knows of it what the lock says: that a run goes."""
import functools
import json
import os
import shutil
import statistics
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import engines
from engine_api import PRICES
from engine_types import ENDS

from rawlayer import schedule
from tools import bootstrap

from . import machine, status
from .vault import STATES

ALL = 10**6             # as --limit: more calls than any plan has
PLAN_TIMEOUT = 120      # seconds: the first plan after a start of the machine reads every source from the disk
RECENT = 20             # calls whose mean the next one is expected to be like: a few long ones cost most of a run
# (USD at API prices, seconds) of one real call each on 2026-12-24, three short invented sources in one batch.
TRIAL = {"claude-code": (0.19, 47), "codex": (0.09, 100)}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)       # a flag of Windows
INSTALL = "프로젝트 폴더에서 python -s -B tools/bootstrap.py agents install을 실행하세요."
ELEVATED = "관리자 권한으로 연 뷰어에서는 위키 정리를 시작하지 않습니다. 관리자 권한 없이 다시 여세요."
NO_GIT = "Git이 없어 위키 정리를 시작할 수 없습니다. '설정' 화면의 안내대로 설치하세요."


class Started(NamedTuple):
    """The last run this server started in a vault."""
    child: subprocess.Popen
    calls: int
    time: str           # as run.log writes it


def look(site, query, _body):
    """GET /api/ingest?vault=. `by`: "" nobody holds the vault's lock, "screen" the run this server started goes,
    "other" another one does. Only with "" there is a plan or, when a run would be refused, why; and `per_call`, what
    one call is expected to cost (_per_call). `started`: the run this server started last, {"calls" it may make, "run":
    its row of /api/progress, None before its first call ended}, until another one has run."""
    name = _known(site, query.get("vault"))
    by, plan, refused = _by(site, name), None, None
    if not by:
        try:
            plan = _plan(site, name)
        except engines.Refused as no:
            refused = {"code": no.code, "text": no.text}
    return 200, {"by": by, "plan": plan, "refused": refused, "per_call": plan and _per_call(site, name, plan),
                 "started": _started(site, name)}


def start(site, _query, body):
    """POST /api/ingest {"vault", "engine", "model", "calls", "cap_usd" when it is billed}, as the owner confirmed them.
    202: the run is started. 409: it is not, for another one goes ("busy"), the runner would refuse it ("refused"),
    there is "nothing" to do, or the plan is no longer the confirmed one ("changed")."""
    name, engine, model, calls = (body.get(field) for field in ("vault", "engine", "model", "calls"))
    if not all(isinstance(x, str) for x in (name, engine, model)) or type(calls) is not int:
        return 400, {"error": "request"}
    _known(site, name)
    with site.starting:
        if _by(site, name):
            return 409, {"error": "busy", "message": "다른 위키 정리가 실행 중이라 시작하지 않았습니다."}
        try:
            plan = _plan(site, name)
        except engines.Refused as no:
            return 409, {"error": "refused", "message": no.text}
        if not plan["calls"]:
            return 409, {"error": "nothing", "message": "정리할 소스가 남아 있지 않습니다."}
        if (engine, model, body.get("cap_usd")) != (plan["engine"], plan["model"], plan.get("cap_usd")) \
                or not 1 <= calls <= plan["calls"]:
            return 409, {"error": "changed", "message": "그사이 엔진이나 비용 한도, 남은 소스가 바뀌어 시작하지 않았습니다. "
                                                        "바뀐 내용을 확인하고 다시 시작하세요."}
        now = datetime.now().isoformat(timespec="seconds")
        child = _detached([_python("pythonw.exe"), *_runner(site, name, calls), "--engine", plan["engine"],
                           "--model", plan["model"]], site.data)
        site.started[name] = Started(child, calls, now)
    return 202, {"started": True}


ROUTES = {("GET", "/api/ingest"): look, ("POST", "/api/ingest"): start}


def _known(site, name):
    if name not in site.names():
        raise LookupError("no such vault")
    return name


def _by(site, name):
    started = site.started.get(name)
    if started and started.child.poll() is None:
        return "screen"         # also before it has the lock, and after, while it moves pages to the project vaults
    return "other" if status.held(site.data, name) else ""


def _started(site, name):
    if not (started := site.started.get(name)):
        return None
    rc = started.child.poll()
    # the time of a row has no fraction of a second, and what an earlier, killed run left is a row of its own
    rows = [r for r in status.runs(site.data, name) if r["time"] >= started.time and r["end"] != "recovered"]
    if rc is not None and len(rows) > 1:
        return None
    run = rows[-1] if rows else None
    if rc == 75 and not (run and any(ENDS.get(end) for end in run["outcomes"])):
        run = _unlogged(started, "busy")        # it stopped at no call: another run had the lock first
    elif rc is not None and not run:
        run = _unlogged(started, "error")
    return {"calls": started.calls, "run": run}


def _unlogged(started, end):
    """The row of a run that left no record."""
    return {"time": started.time, "end": end, "error": "", "failed": True, "calls": 0, "outcomes": {}, "done": 0,
            "parts": 0}


# ---------- the runner

def _python(exe):
    """The Python of this process, on Windows as `exe` of its folder: the one with or without a console."""
    return sys.executable if bootstrap.MAC else str(Path(sys.executable).with_name(exe))


def _env():
    """What was installed since the viewer started, a runner finds too."""
    return {**os.environ, "PATH": machine.path()}


def _runner(site, name, limit):
    data = os.path.abspath(site.data)       # no link is followed: by its path the runner knows the default vault
    script = Path.home() / ".claude/skills/llm-wiki-ingest/scripts/ingest_runner.py"
    if not script.is_file():
        raise engines.Refused("not-installed", f"위키 정리 스크립트가 이 PC에 설치되어 있지 않습니다. {INSTALL}")
    return ["-s", "-B", str(script), "--vault", os.path.join(data, name),
            "--state", os.path.join(data, "jobs", STATES[name]), "--limit", str(limit)]


def _plan(site, name):
    """What a run would do in the vault now, or engines.Refused. `calls` is what all of it takes: one for each batch of
    the `files` that wait, and one for each of the `parts` that are left of the long sources."""
    if schedule.elevated():
        raise engines.Refused("elevated", ELEVATED)
    if not shutil.which("git", path=machine.path()):    # a dry run needs none, a run does before its first call
        raise engines.Refused("git", NO_GIT)
    try:
        p = subprocess.run([_python("python.exe"), *_runner(site, name, ALL), "--dry-run"], cwd=site.data,
                           env=_env(), stdin=subprocess.DEVNULL, capture_output=True, timeout=PLAN_TIMEOUT,
                           creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise engines.Refused("plan", "정리할 소스를 세는 데 너무 오래 걸려 그만두었습니다. 잠시 뒤 다시 여세요.") from None
    try:
        said = json.loads(p.stdout)
    except ValueError:
        said = {}
    if said.get("status") == "refused":
        raise engines.Refused(said["reason"], said["text"], said["engine"])
    if raised := status.RAISED.findall(said.get("traceback", "")):
        raise engines.Refused("plan", f"정리할 소스를 세다가 오류가 났습니다({raised[-1]}).")
    if not (e := engines.ENGINES.get(said.get("engine"))):
        raise engines.Refused("not-installed", "설치된 위키 정리 스크립트가 이 프로젝트의 것과 달라 계획을 읽지 못했습니다. "
                                               f"{INSTALL}")
    return {"engine": said["engine"], "model": said["model"], "label": e.label, "company": e.company,
            "country": e.country, "billed": e.billed, "calls": said["batches"] + said["would_run_parts"],
            "files": said["pending_files"], "parts": said["would_run_parts"],
            **({"cap_usd": engines.load(site.data)["cap_usd"]} if e.billed else {})}


def _per_call(site, name, plan):
    """What one call is expected to need: {"usd" (None: not known), "seconds", "basis", "calls"}. `basis` says where
    that comes from: the mean of the last `calls` by this engine and model in this vault ("vault") or the other one
    ("other"), or without any a guess (_guess)."""
    engine, model = plan["engine"], plan["model"]
    for vault in sorted(site.names(), key=lambda other: other != name):
        if calls := status.calls(site.data, vault, engine, model)[-RECENT:]:
            told = [r["cost_usd"] for r in calls if r["cost_usd"] is not None]
            return {"usd": statistics.fmean(told) if told else None, "calls": len(calls),
                    "seconds": statistics.fmean(r["seconds"] for r in calls),
                    "basis": "vault" if vault == name else "other"}
    return {**_guess(engine, model), "calls": 0}


def _guess(engine, model):
    """By the call of TRIAL: "trial" it was this engine and model, "model" this engine with another model, "codex"
    Codex, for an engine without one; the last two at the API price of this model, "unknown" when there is none."""
    tried = engine if engine in TRIAL else "codex"
    (usd, seconds), other = TRIAL[tried], engines.ENGINES[tried].model
    if (engine, model) == (tried, other):
        return {"usd": usd, "seconds": seconds, "basis": "trial"}
    if not (price := _price(model)):
        return {"usd": None, "seconds": seconds, "basis": "unknown"}
    # Codex's call used 290,000 tokens, which is $0.58 at the price of input: most were read from the cache, how many is
    # not known. But the kinds of tokens cost in about the same proportion for every model of PRICES.
    return {"usd": usd * price.input / _price(other).input, "seconds": seconds,
            "basis": "model" if engine == tried else "codex"}


def _price(model):
    """Claude Code takes a short name too: opus is claude-opus-5-6."""
    return next((price for name, price in PRICES.items() if model in name), None)


def _detached(cmd, cwd):
    """`cmd` as a process that has no window, handle or pipe of this one and does not end with it."""
    return outside(cmd, getattr(subprocess, "DETACHED_PROCESS", 0), cwd=cwd, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def outside(cmd, flags, **how):
    """`cmd` as a process that does not end with this one. A terminal or an editor may hold what it starts in a job
    object, which ends all of it: the process leaves the job, where it may. On a Mac a terminal ends its session, and
    the process gets one of its own."""
    run = functools.partial(subprocess.Popen, cmd, env=_env(), **how)
    if bootstrap.MAC:
        return run(start_new_session=True)
    try:
        return run(creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except PermissionError:
        return run(creationflags=flags)
