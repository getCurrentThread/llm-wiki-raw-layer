# -*- coding: utf-8 -*-
"""What lint_structural finds in a vault, and how far its ingest is and whether that needs a look: the counts of
state.json and the last runs of run.log, both written by ingest_runner.py and, for the monthly digests,
digest_runner.py. Nothing here writes.

A progress answer holds counts, times, outcomes and the names of engines and models only. A source path, a digest's key,
a call's result and the message of an error or a refusal name rooms and people, so none of them is in it."""
import collections
import contextlib
import datetime
import functools
import json
import re
import threading

import engines
import ingest_runner as runner
import lint_structural

from .vault import STATES, opened

RUNS = 14
STATUSES = ("done", "pending", "oversize", "failed")
CALLS = ("batch", "part", "digest")     # the kinds of run.log's records that are one call each
_looking = threading.Lock()
RAISED = re.compile(r"^Traceback .*\n(?: .*\n)*([\w.]+)", re.M | re.A)     # an exception's type, not its message


def lint(site, query, body):
    vault = site.vault(query.get("vault", ""))
    return 200, _lint(vault.root, vault.version)


@functools.lru_cache(maxsize=4)
def _lint(root, version):
    """The findings while the pages are those of `version`: a change of raw sources or lint-config.json alone does not
    count."""
    return lint_structural.lint(root)


def progress(site, query, body):
    vault = site.vault(query.get("vault", ""))
    states = {name: ingest(site.data, name) for name in site.names()}   # first: it reads the locks
    held = states[vault.name] == "running"
    failed = [name for name, state in states.items() if state == "failed"]
    return 200, {"state": states[vault.name], "failed": failed, **{
        part: _progress(folder, sources, held, held and _goes(folder, vault.state / "state.json"))
        for part, (folder, sources) in _folders(site.data, vault.name).items()}}


def ingest(data, name):
    """What the row of the vault in /api/vaults says of its ingest: "running", "failed" (something needs a look) or "".
    It is asked often, so it reads no page, and a file only when it changed."""
    # the lock first: a run that ends in between has its `run` record by the time the log is read
    if held(data, name):
        return "running"
    return "failed" if any(_failed(*part) for part in _folders(data, name).values()) else ""


def held(data, name):
    """Whether an ingest or digest run holds the lock of the vault. To look is to take it for a moment, so two looks at
    once would find each other."""
    with _looking:
        return runner.held(data / "jobs" / STATES[name] / "ingest.lock")


def runs(data, name):
    """The last runs of the vault's ingest, as its progress answer has them."""
    locked, folder = held(data, name), data / "jobs" / STATES[name]
    return _all_runs(folder, locked, locked and _goes(folder, folder / "state.json"))


def ingested(data, name):
    """Whether the vault's ingest has finished a source or made a run, also one that goes now."""
    folder = data / "jobs" / STATES[name]
    return bool(_entries(folder, None, ("done",)) or runs(data, name)) or held(data, name)


def calls(data, name, engine, model):
    """The records of the calls that went well in the vault's ingest, by this engine and model, the newest last. A
    service names its model more exactly than the settings do: sonnet is claude-sonnet-5-6. A record that names none is
    from before there was a choice, of the first model."""
    log, first = data / "jobs" / STATES[name] / "run.log", engines.ENGINES[engines.DEFAULT].model
    return [r for r in (_records(log) if log.exists() else ()) if r.get("kind") in ("batch", "part")
            and r["outcome"] == "ok" and r.get("engine", engines.DEFAULT) == engine and model in r.get("model", first)]


def _folders(data, name):
    """{"ingest": (state folder, folder of its sources)} of a vault, and for dev-brain "digest": its monthly digests,
    written under the lock of its ingest and made from no source."""
    jobs = data / "jobs"
    folders = {"ingest": (jobs / STATES[name], data / name / "raw" / "sources")}
    if name == "dev-brain" and (jobs / "digest").is_dir():
        folders["digest"] = jobs / "digest", None
    return folders


def _failed(folder, sources):
    """Whether something in a state folder needs a look: its newest run failed (_run), or an entry has that status: its
    tries are used up, and the runner lets it lie until its file changes."""
    with contextlib.suppress(Exception):    # a file cut off or in use: no screen opens without /api/vaults
        runs = _all_runs(folder, False, False)
        return bool(runs and runs[-1]["failed"] or _entries(folder, sources, ("failed",)))
    return False


def _goes(folder, state):
    """Whether the calls at the end of the folder's run.log can be those of the run that holds the lock, which does not
    say whose it is. An ingest saves `state`, its state.json, before its first call: a log that is older ends with what
    a killed run left. A digest run leaves no such mark, so that what a killed run left can read as its own."""
    log = folder / "run.log"
    saved = state.stat().st_mtime_ns if state.exists() else 0      # first: a call that ends now saves, then logs
    return log.exists() and log.stat().st_mtime_ns >= saved


def _progress(folder, sources, held, goes):
    """{"statuses": {status: entries}, "parts": {"files", "total", "done"}, "runs"} of a state folder; `parts` counts
    the entries that go in parts, also those that are done or failed by now."""
    entries = _entries(folder, sources)
    statuses = collections.Counter(e["status"] for e in entries)
    parts = [(total, e.get("parts_done", 0)) for e in entries if (total := e.get("parts_total") or e.get("parts"))]
    return {"statuses": {status: statuses[status] for status in STATUSES},
            "parts": {"files": len(parts), "total": sum(t for t, _ in parts), "done": sum(d for _, d in parts)},
            "runs": _all_runs(folder, held, goes)}


def _all_runs(folder, held, goes):
    """_runs, and at the end a run that was killed in its first call. No record tells of that one, only runner.CALL, the
    file that the runner keeps during a call. An error leaves it as well, but logs its own record later than that."""
    runs = _kept(_runs, folder / "run.log", goes) or []
    with contextlib.suppress(FileNotFoundError):
        if not held:
            mark = folder / runner.CALL
            began = datetime.datetime.fromtimestamp(mark.stat().st_mtime).isoformat(timespec="seconds")
            if not runs or runs[-1]["end"] != "killed" and runs[-1]["time"] < began:
                return [*runs, _run("killed", [], {**json.loads(mark.read_bytes()), "time": began})][-RUNS:]
    return runs


def _entries(folder, sources, statuses=STATUSES):
    """The entries of a state folder that have one of `statuses`. One whose file is no longer in `sources` is left out:
    the state keeps it for good, and no run looks at it."""
    return [e for name, e in (_kept(_read, folder / "state.json") or {}).items()
            if e["status"] in statuses and (not sources or (sources / name).is_file())]


def _kept(read, path, *args):
    """read(path, mtime_ns, size, *args), None without the file. `read` keeps its answer while the file is the same, so
    that a polling screen does not open it: Windows refuses the runner's os.replace while somebody has the file open."""
    try:
        st = path.stat()
        return read(path, st.st_mtime_ns, st.st_size, *args)
    except FileNotFoundError:
        return None


@functools.lru_cache(maxsize=4)
def _read(path, mtime_ns, size):
    with opened(path) as fh:
        state = json.load(fh)
    return state.get("files") or state.get("digests") or {}


@functools.lru_cache(maxsize=4)
def _runs(path, mtime_ns, size, goes):
    """The last RUNS runs of run.log, the newest last. A run is the calls before its `run` record. Calls without one
    are of a run that was killed or, at the end of the log when `goes`, of the one that goes now. The log does not say
    where that one began: calls a killed run left there count as its own until its `run` record tells them apart."""
    runs, calls = [], []
    for rec in _records(path):
        if rec.get("kind") in CALLS:
            calls.append(rec)
        elif rec.get("kind") == "recover":      # what a killed call left was checked; that call has no record
            runs.append(_run("recovered", calls, rec))
            calls = []
        elif rec.get("kind") == "run":
            ran = rec.get("ran", len(calls))    # the record of an error has no count
            if ran < len(calls):
                runs.append(_run("killed", calls[:len(calls) - ran]))
            if ran <= len(calls):               # else its first calls rolled out of the log, and its cost with them
                runs.append(_run(rec.get("status", "ended"), calls[len(calls) - ran:], rec))
            calls = []
    if calls and goes:
        last = {k: calls[-1][k] for k in ("time", "seconds", "cost_usd")}
        runs.append({**_run("running", calls), "last": {**last, "outcome": _outcome(calls[-1])}})
    elif calls:
        runs.append(_run("killed", calls))
    return runs[-RUNS:]


def _records(path):
    """The records of run.log. A line that is no JSON is one a kill cut off, or one still being written."""
    with opened(path) as fh:
        lines = fh.read().split(b"\n")
    for line in lines:
        with contextlib.suppress(ValueError):
            yield json.loads(line)


def _outcome(call):
    """How a call ended (engine_types.ENDS), or its outcome alone: the record is from before it said why, or the engine
    did well and what it wrote was put back."""
    return call.get("reason") or call["outcome"]


def _engines(records):
    """The engines and models that did the work. A record that names none is from before there was a choice."""
    found = dict.fromkeys((r.get("engine", engines.DEFAULT), r.get("model", "")) for r in records)
    rows = {name: engines.ENGINES.get(name) for name, _ in found}
    return [{"name": rows[name].label if rows[name] else name, "model": model,
             "billed": bool(rows[name] and rows[name].billed)} for name, model in found if name]


def _run(end, calls, last=None):
    """One run for the screen; `last` is the record that ended it. `time` is that of its last call, or of `last` when
    there was none or it is an error; `done` counts finished sources (or digests), `restored` the files put back after a
    damaging call; `error` is the type of an exception, or the code of a refusal (engines.Refused); `unpriced` counts
    the calls whose cost no engine told, so `cost_usd` leaves them out.
    `failed`: it was cut short, or made calls and none finished anything, as with a sign-in that expired. Calls that
    failed among others are no failed run: their files are tried again."""
    records = [*calls, last] if last else calls
    raised = RAISED.findall((last or {}).get("traceback", ""))
    idle = bool(calls) and not any(c["done"] or c.get("part_done") for c in calls)
    return {"time": (records if end == "error" else calls or records)[-1]["time"], "end": end,
            "error": raised[-1] if raised else last["reason"] if end == "refused" else "",
            "engines": _engines(calls or records),
            "failed": end != "running" and (end != "ended" or idle),
            "calls": len(calls), "outcomes": collections.Counter(map(_outcome, calls)),
            "done": sum(c.get("file_done", c["done"]) for c in calls),      # a part ends its file or not
            "parts": sum(c.get("part_done", c["done"] if c["kind"] == "part" else 0) for c in calls),
            "cost_usd": round(sum(c["cost_usd"] or 0 for c in calls), 4),
            "unpriced": sum(c["cost_usd"] is None for c in calls), "seconds": sum(c["seconds"] for c in calls),
            "restored": sum(len(r.get("restored", ())) + r.get("restored_pages", 0) + r.get("outside_writes_undone", 0)
                            for r in records)}


ROUTES = {("GET", "/api/lint"): lint, ("GET", "/api/progress"): progress}
