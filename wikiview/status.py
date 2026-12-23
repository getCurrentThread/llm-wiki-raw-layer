# -*- coding: utf-8 -*-
"""What lint_structural finds in a vault, and how far its ingest is: the counts of state.json and the last runs of
run.log, both written by ingest_runner.py and, for the monthly digests, digest_runner.py. Nothing here writes.

A progress answer holds counts, times and outcomes only. A source path, a digest's key, a call's result and an error's
message name rooms and people, so none of them is in it."""
import collections
import contextlib
import functools
import json
import re
import time

import ingest_runner as runner
import lint_structural

RUNS = 14
STATUSES = ("done", "pending", "oversize", "failed")
CALLS = ("batch", "part", "digest")     # the kinds of run.log's records that are one call each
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
    # the lock first: a run that ends in between has its `run` record by the time the log is read
    held = runner.held(vault.state / "ingest.lock")
    state = vault.state / "state.json"
    answer = {"held": held,
              "ingest": _progress(vault.state, held and _goes(vault.state, state), vault.root / "raw" / "sources")}
    digest = vault.state.parent / "digest"
    if vault.name == "dev-brain" and digest.is_dir():       # its digests, written under the lock of its ingest
        answer["digest"] = _progress(digest, held and _goes(digest, state))
    return 200, answer


def _goes(folder, state):
    """Whether the calls at the end of the folder's run.log can be those of the run that holds the lock, which does not
    say whose it is. An ingest saves `state`, its state.json, before its first call: a log that is older ends with what
    a killed run left. A digest run leaves no such mark, so that what a killed run left can read as its own."""
    log = folder / "run.log"
    saved = state.stat().st_mtime_ns if state.exists() else 0      # first: a call that ends now saves, then logs
    return log.exists() and log.stat().st_mtime_ns >= saved


def _progress(folder, goes, sources=None):
    """{"statuses": {status: entries}, "parts": {"files", "total", "done"}, "runs"} of a state folder; `parts` counts
    the entries that go in parts, also those that are done or failed by now. An entry whose file is no longer in
    `sources` is left out: the state keeps it for good, and no run looks at it."""
    entries = [e for name, e in _entries(folder / "state.json").items() if not sources or (sources / name).is_file()]
    statuses = collections.Counter(e["status"] for e in entries)
    parts = [(total, e.get("parts_done", 0)) for e in entries if (total := e.get("parts_total") or e.get("parts"))]
    return {"statuses": {status: statuses[status] for status in STATUSES},
            "parts": {"files": len(parts), "total": sum(t for t, _ in parts), "done": sum(d for _, d in parts)},
            "runs": _runs(folder / "run.log", goes)}


def _entries(path):
    """{name: entry} of a state.json, empty without one."""
    for again in (True, True, False):
        try:
            st = path.stat()
            return _read(path, st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            return {}
        except PermissionError:         # the runner is replacing it at this moment
            if not again:
                raise
            time.sleep(.05)


@functools.lru_cache(maxsize=4)
def _read(path, mtime_ns, size):
    """Kept while the file is the same, so that a polling screen does not open it: Windows refuses the runner's
    os.replace while somebody has the file open."""
    state = json.loads(path.read_bytes())
    return state.get("files") or state.get("digests") or {}


def _runs(path, goes):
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
                runs.append(_run("error" if rec.get("status") == "error" else "ended", calls[len(calls) - ran:], rec))
            calls = []
    if calls and goes:
        runs.append({**_run("running", calls),
                     "last": {k: calls[-1][k] for k in ("time", "outcome", "seconds", "cost_usd")}})
    elif calls:
        runs.append(_run("killed", calls))
    return runs[-RUNS:]


def _records(path):
    """The records of run.log. A line that is no JSON is one a kill cut off, or one still being written."""
    for line in path.read_bytes().split(b"\n") if path.exists() else ():
        with contextlib.suppress(ValueError):
            yield json.loads(line)


def _run(end, calls, last=None):
    """One run for the screen; `last` is the record that ended it. `time` is that of its last call, or of `last` when
    there was none; `done` counts finished sources (or digests), `restored` the files put back after a damaging call."""
    records = [*calls, last] if last else calls
    raised = RAISED.findall((last or {}).get("traceback", ""))
    return {"time": (calls or records)[-1]["time"], "end": end, "error": raised[-1] if raised else "",
            "calls": len(calls), "outcomes": collections.Counter(c["outcome"] for c in calls),
            "done": sum(c.get("file_done", c["done"]) for c in calls),      # a part ends its file or not
            "parts": sum(c.get("part_done", c["done"] if c["kind"] == "part" else 0) for c in calls),
            "cost_usd": round(sum(c["cost_usd"] or 0 for c in calls), 4), "seconds": sum(c["seconds"] for c in calls),
            "restored": sum(len(r.get("restored", ())) + r.get("restored_pages", 0) + r.get("outside_writes_undone", 0)
                            for r in records)}


ROUTES = {("GET", "/api/lint"): lint, ("GET", "/api/progress"): progress}
