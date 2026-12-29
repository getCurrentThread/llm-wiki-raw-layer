r"""Headless ingest into a wiki vault (second-brain, or dev-brain with --vault): new or changed files under raw/sources/
go to the engine the owner chose for the vault (engines.py; without a choice `claude -p`), one call at a time (calls
share index.md, log.md and entity pages), small files of one app batched into one call. Then hub_sync.py --force places
the new pages in hubs (only in a vault that has `*-허브.md` pages) and the structural lint checks the pages the run
touched. State, rules and scheduling: SKILL.md.

python -s -B ingest_runner.py [--vault DIR] [--state DIR] [--app NAME ...] [--limit N] [--skip-oversize]
                              [--engine NAME] [--model NAME] [--no-verified-draft] [--dry-run]
  --vault      the vault (default VAULT, second-brain)
  --state      its state folder (default STATE, jobs\ingest); state.json, run.log and the lock live there. hub_sync
               gets jobs\hub-sync for the default state folder and <state>\hub-sync for any other
  --app        only sources under raw/sources/<NAME>/ (repeatable)
  --limit      at most N calls this run (default one batch or part, up to three calls)
  --no-verified-draft  use the editor directly. By default eligible Claude Code batches use a draft,
                       evidence review and at most one targeted retry. Explicit budgets below three use the editor.
  --skip-oversize  run no oversize part: their progress (parts_done) and status stay as they are
  --engine     for this run only: an engine that engines.py lets the vault use, in place of the one chosen there
  --model      for this run only: a model of the engine
  --dry-run    print the plan (counts, the first --limit batches, the failed files, engine and model); call nothing,
               take no lock, do not ask whether a CLI is signed in

Oversize files (over OVERSIZE characters): split() cuts the file into 1-based inclusive line ranges, at `## ` day
headings, and inside a day longer than the cap at line boundaries. A call gets "part i of n of <source>, lines A-B"
and reads that range itself.

Each call, whatever the engine: tools that read, search, write and edit files only (no shell: sources are other people's
messages), reads inside the vault only, writes under wiki/ only and not to DENIED, SKILL.md as the rules, no transcript
kept (it would come back as a claudecode source), and no console window: the scheduled task runs it with pythonw.

The way back: a run commits the vault to a history outside it before its calls (also when it has none), after each call
and after hub_sync (commit_vault). A call that damages a page or drops a line of index.md or log.md gets the old file
back and counts as failed (restore_pages, restore_logs); what it wrote is kept in <state>\rejected\<time>\. A call
that was killed with its run is checked the same way at the next one (recover), against the history's last commit:
<state>\call.json says that a call is under way.

After a run of dev-brain (not --dry-run, busy, refused or ended in an error) while jobs\project-vaults\registry.json
exists: project_vaults.py apply, then mirror (plan D: pages move to the project vaults), once the lock is released; the
result goes to run.log.

Exit codes: 0 done (failures are recorded in state.json) | 75 another run holds the lock, or the run stopped (a limit,
the sign-in, the service, the cost cap: `reason` of the last call in run.log) | 2 refused: the engine may not be used
(engines.py) or its CLI is not ready (signed out), {"status": "refused", "reason": code} on stdout and in run.log, and
nothing else is written | 1 error (the reason is in run.log; no call is made after a commit that fails).
"""
import argparse
import collections
import contextlib
import datetime
import hashlib
import itertools
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import traceback

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "llm-wiki-lint" / "scripts"))
from lint_structural import lint, page_sources  # noqa: E402
import engines  # noqa: E402  (this folder is on sys.path: it holds this script)
import source_draft  # noqa: E402
from vault_tools import DENIED, SCOPES, matches, write  # noqa: E402

DATA = pathlib.Path.home() / "llm-wiki-data"
VAULT = DATA / "second-brain"
STATE = DATA / "jobs" / "ingest"
HUB_STATE = STATE.parent / "hub-sync"
HUB_SYNC = pathlib.Path(__file__).resolve().parent / "hub_sync.py"
DEV = VAULT.parent / "dev-brain"
PROJECT_VAULTS = pathlib.Path(__file__).resolve().parent / "project_vaults.py"
# for the scripts whose stdout is their report: pythonw.exe has none
PYTHON = str(pathlib.Path(sys.executable).with_name("python.exe")) if os.name == "nt" else sys.executable
ATTIC = VAULT.parent / "_attic"                                 # the pages of dev-brain no project vault took
REGISTRY = STATE.parent / "project-vaults" / "registry.json"   # its presence turns the move on (plan D)
TEXT = {".md", ".txt"}
BATCH_CHARS = 24_000     # sources per call: with schema, purpose, overview and the rules a call stays well in context
BATCH_FILES = 8          # each source still costs a summary page, index and log edits: keep a call short
OVERSIZE = 60_000        # a call takes at most this much of one file (60k characters already fill a third of a call)
MAX_ATTEMPTS = 3
GIT_TIMEOUT = 300
CALL = "call.json"       # in the state folder from before a call until its commit: its batch, part and engine (recover)
LOGS = ("index.md", "log.md")
KEEP_BODY = 0.8          # a call that leaves less of a page's body has damaged the page
KEEP_OWN = 0.5           # the same for a page made only from sources the call ingests again: it is written anew
LOCK_AGE = 3600          # a git lock file older than this (GIT_TIMEOUT is less) was left by a git that was killed
LOG_CAP = 1024 * 1024
FM = re.compile(r"^---\r?\n(.*?)\r?\n---", re.S)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------- lock (held for the whole run; the system drops it when the process ends) ----------

@contextlib.contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as fh:
        if os.name != "nt":
            import fcntl
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
            yield True      # closing the file gives the lock back
            return
        import msvcrt
        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def held(path=STATE / "ingest.lock"):
    """True while a run holds the lock (hub_sync.py asks)."""
    if not path.exists():
        return False
    with locked(path) as got:
        return not got


# ---------- state and plan ----------

def load_state(state_dir):
    p = state_dir / "state.json"
    if not p.exists():
        return {"v": 1, "files": {}}
    s = json.loads(p.read_text(encoding="utf-8"))   # a corrupt state stops the run: it holds what is done
    if not isinstance(s, dict) or not isinstance(s.get("files"), dict):
        raise ValueError(f"{p} is not an ingest state")
    return s


def save_state(state_dir, state):
    write(state_dir / "state.json", json.dumps(state, ensure_ascii=False, indent=1).encode("utf-8"))


def split(text, cap):
    """The parts of a file as 1-based inclusive line ranges [[a, b], ...] that tile it exactly. A part is at most `cap`
    characters and ends before a `## ` day heading when that day fits a part but not after what this one holds; a day
    longer than `cap` splits at line boundaries, from where the part stands (a single line longer than `cap` is a part
    of its own). Lines are split on \\n only, as Read counts them."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    size = [len(x) + 1 for x in lines]
    cuts = sorted({0, len(lines), *(i for i, x in enumerate(lines) if x.startswith("## "))})
    parts, start, used = [], 0, 0
    for a, b in zip(cuts, cuts[1:]):
        n = sum(size[a:b])
        if used and used + n > cap >= n:   # the day does not fit after what the part holds
            parts.append((start, a))
            start, used = a, 0
        if n <= cap:
            used += n
            continue
        for i in range(a, b):         # a day longer than cap
            if used and used + size[i] > cap:
                parts.append((start, i))
                start, used = i, 0
            used += size[i]
    parts.append((start, len(lines)))
    return [[a + 1, b] for a, b in parts]


def scan(vault, state, apps=(), max_chars=OVERSIZE):
    """(candidates [(rel, chars)] in path order, held {"done"/"failed": [rel], "oversize": [{path, chars}]}) for the
    files under raw/sources/. Updates the state entries of new, changed and oversize files (not saved); an oversize
    entry without ranges (new, changed, or held by an older runner) gets them and starts at part 1."""
    src = vault / "raw" / "sources"
    cands, held_ = [], collections.defaultdict(list)
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src).as_posix()
        if not p.is_file() or p.suffix.lower() not in TEXT or any(x.startswith(".") for x in rel.split("/")) \
                or (apps and rel.split("/")[0] not in apps):
            continue
        data = p.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        e = state["files"].get(rel)
        if e is None or e.get("sha256") != sha:
            e = state["files"][rel] = {"sha256": sha, "status": "pending", "attempts": 0, "at": None}
        if e["status"] in ("done", "failed"):
            held_[e["status"]].append(rel)
            continue
        text = data.decode("utf-8", errors="replace")
        chars = len(text)
        if chars > max_chars:
            if "ranges" not in e:
                e["ranges"] = split(text, max_chars)
                e.update(parts_total=len(e["ranges"]), parts_done=0, part_attempts=0)
            e["status"] = "oversize"
            held_["oversize"].append({"path": rel, "chars": chars})
            continue
        for k in ("ranges", "parts_total", "parts_done", "part_attempts", "page"):
            e.pop(k, None)   # a larger OVERSIZE took the file whole
        e["status"] = "pending"
        cands.append((rel, chars))
    return cands, held_


def plan(cands, *, separate=()):
    """Batches: consecutive files of one app (path order keeps a container's months, and a project's sessions,
    together) up to BATCH_CHARS and BATCH_FILES; the apps take turns. Retry rejected drafts separately so one source cannot block its neighbors."""
    per_app = collections.defaultdict(list)
    for rel, n in cands:
        b = per_app[rel.split("/")[0]]
        if (not b or rel in separate or b[-1][0][0] in separate
                or sum(c for _, c in b[-1]) + n > BATCH_CHARS or len(b[-1]) >= BATCH_FILES):
            b.append([])
        b[-1].append((rel, n))
    rounds = itertools.zip_longest(*per_app.values())
    return [[rel for rel, _ in b] for r in rounds for b in r if b]


# ---------- one call ----------

def prompt(batch, today, part=None):
    """The call's prompt; `part` ({i, n, a, b, page}) when the call is one part of an oversize file (batch = [rel])."""
    if part:
        page = f"Its summary page is wiki/sources/{part['page']}." if part["page"] else \
            "Its summary page is the one under wiki/sources/ that names the source (Grep for the path)."
        return (f"Headless ingest run (ingest_runner.py), today {today}. Ingest part {part['i']} of {part['n']} of "
                f"raw/sources/{batch[0]}, lines {part['a']}-{part['b']} (read only those lines), following the "
                "appended llm-wiki-ingest rules (section \"Oversize parts\"). "
                + ("This is part 1: create the summary page, or update it when it exists." if part["i"] == 1 else page))
    lines = [f"Headless ingest run (ingest_runner.py), today {today}. Ingest these {len(batch)} sources, in this "
             "order, following the appended llm-wiki-ingest rules (section \"Headless batch run\"):"]
    lines += [f"{i}. raw/sources/{rel}" for i, rel in enumerate(batch, 1)]
    return "\n".join(lines)


# ---------- what a call may not do to the wiki ----------

def history(vault, state_dir):
    """(folder, git) of the vault's local history, vault-history\\<vault name>.git beside the state folder: a .git in
    the vault or the data folder would make a work tree, and capture refuses a data root in one. None for a vault with
    its own .git (a project vault). git(*args) returns the output and raises when git fails. The owner's git config does
    not apply (no hook, signing or line-ending change), and git packs the history inside a commit (gc.autoDetach), never
    beside a call."""
    vault = vault.resolve()
    if (vault / ".git").exists():
        return None
    git_dir = state_dir.resolve().parent / "vault-history" / f"{vault.name}.git"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        p = subprocess.run(["git", "-c", "user.name=llm-wiki", "-c", "user.email=llm-wiki@localhost",
                            "-c", "gc.autoDetach=false", f"--git-dir={git_dir}", f"--work-tree={vault}", *args],
                           cwd=vault, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=GIT_TIMEOUT,
                           creationflags=NO_WINDOW)
        if p.returncode:
            raise RuntimeError(f"vault history: git {args[0]}: {p.stderr.decode('utf-8', errors='replace')[-500:]}")
        return p.stdout
    return git_dir, git


def commit_vault(vault, state_dir, message):
    """Commit wiki/, schema.md and purpose.md, when one changed, to the vault's history (history; without one, nothing).
    Raises when git fails. The caller holds the ingest lock, so an old git lock file has no owner and is removed."""
    if not (h := history(vault, state_dir)):
        return
    git_dir, git = h
    if not (git_dir / "HEAD").exists():
        git_dir.parent.mkdir(parents=True, exist_ok=True)
        git("init", "--quiet", "--template=")
        # in the repository's own config: a restore by hand runs under the owner's, where autocrlf may be on
        git("config", "core.autocrlf", "false")
        git("config", "core.quotepath", "false")
        git("config", "core.longpaths", "true")
    for p in (git_dir / "index.lock", git_dir / "HEAD.lock", *(git_dir / "refs" / "heads").glob("*.lock")):
        if p.exists() and time.time() - p.stat().st_mtime > LOCK_AGE:
            p.unlink()
    git("add", "--all", "--force", "--", *(x for x in ("wiki", "schema.md", "purpose.md") if (vault / x).exists()))
    if git("diff", "--cached", "--name-only"):
        git("commit", "--quiet", "-m", message)


def put_back(vault, p, old, reject_dir):
    """Write the bytes `old` to the wiki file p; the text p holds now is kept under reject_dir."""
    if p.exists():
        dst = reject_dir / p.relative_to(vault)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(p.read_bytes())
    p.parent.mkdir(parents=True, exist_ok=True)
    write(p, old)


def guard_logs(vault):
    """The bytes of index.md and log.md: a call may only add lines to them (digest_runner.py uses this too)."""
    paths = [vault / "wiki" / n for n in LOGS]
    return {p: p.read_bytes() for p in paths if p.exists()}


def restore_logs(vault, guarded, reject_dir):
    """Put back each guarded file that lost a line; returns their names."""
    text = lambda b: b.decode("utf-8", errors="replace")  # noqa: E731
    damaged = [p for p, old in guarded.items()
               if not p.exists() or collections.Counter(text(old).splitlines())
               - collections.Counter(text(p.read_bytes()).splitlines())]
    for p in damaged:
        put_back(vault, p, guarded[p], reject_dir)
    return [p.name for p in damaged]


def is_guarded(vault, p):
    """True for a page restore_pages may put back: not index.md and log.md (guard_logs) or the DENIED ones, which other
    jobs write during a call: a restore could undo their edits."""
    rel = p.relative_to(vault / "wiki").parts
    return matches(rel, ("**", "*.md")) and not any(matches(rel, x.split("/")) for x in DENIED + LOGS)


def guard_pages(vault):
    """The bytes of every guarded page (is_guarded)."""
    return {p: p.read_bytes() for p in (vault / "wiki").rglob("*.md") if is_guarded(vault, p)}


def damaged_page(old, new, again=()):
    """True when the page text `new` changes the type, title or created of `old`, lacks one of its sources, or holds
    less than KEEP_BODY of its body. A page whose sources are all in `again` may get a new title and shrink to
    KEEP_OWN."""
    a, b, sources = front(old), front(new), set(page_sources(old))
    own = bool(sources) and sources <= set(again)
    return (any(a.get(k) and a[k] != b.get(k) for k in ("type", "created", *(() if own else ("title",))))
            or not sources <= set(page_sources(new))
            or len(FM.sub("", new)) < (KEEP_OWN if own else KEEP_BODY) * len(FM.sub("", old)))


def restore_pages(vault, kept, reject_dir, again=()):
    """Put back each page of `kept` (guard_pages) that is damaged now (damaged_page); returns, per page, the sources its
    old and new text name.
    Not covered: who made the change (a page the owner retitles or cuts during the call is put back too, and what
    someone else added to a damaged page goes with it; reject_dir has that text), a page that is gone (no call can
    delete one, so someone moved it: it stays gone), smaller losses (the old text is in the history, when a run
    committed it), and a write between the read and the restore."""
    out = []
    for p, old in kept.items():
        if not p.exists() or (new := p.read_bytes()) == old:
            continue
        a, b = (x.decode("utf-8", errors="replace") for x in (old, new))
        if damaged_page(a, b, again):
            put_back(vault, p, old, reject_dir)
            out.append({*page_sources(a), *page_sources(b)})
    return out


def recover(vault, state_dir):
    """Check what a killed call left in the wiki as run_batch checks a call that ended; returns the number of files put
    back. The caller holds the ingest lock and commits.
    CALL exists from before a call until its commit, so HEAD of the history holds the text before that call (or, killed
    after the commit, the text after it, already checked). The files that differ from HEAD go through restore_logs and
    restore_pages, so what restore_pages does not cover holds for every change since the kill. CALL is removed last: a
    recovery that is killed too is done again.
    Without CALL or a history nothing happens. CALL then stays: it may be about another vault (a digest run in a project
    vault passes dev-brain's state folder)."""
    mark = state_dir / CALL
    if not mark.exists() or not (h := history(vault, state_dir)) or not (h[0] / "HEAD").exists():
        return 0
    git, w, killed = h[1], vault / "wiki", json.loads(mark.read_text(encoding="utf-8"))
    names = git("diff", "--name-only", "-z", "--no-renames", "--diff-filter=MD", "HEAD", "--", "wiki").decode("utf-8")
    old = {vault / n: git("cat-file", "blob", f"HEAD:{n}") for n in names.split("\0")[:-1]}
    reject_dir = state_dir / "rejected" / time.strftime("%Y%m%d-%H%M%S")
    logs = restore_logs(vault, {w / n: old[w / n] for n in LOGS if w / n in old}, reject_dir)
    pages_back = restore_pages(vault, {p: b for p, b in old.items() if is_guarded(vault, p)}, reject_dir,
                               () if killed["part"] else killed["batch"])
    log(state_dir, {"time": datetime.datetime.now().isoformat(timespec="seconds"), "kind": "recover", "restored": logs,
                    "restored_pages": len(pages_back), **{k: killed[k] for k in ("engine", "model") if k in killed}})
    mark.unlink()
    return len(logs) + len(pages_back)


def front(text):
    """Frontmatter scalars by line (a title YAML cannot parse still yields the other fields)."""
    m = FM.match(text)
    return {k: v.strip().strip("\"'") for k, v in re.findall(r"^(\w+):[ \t]*(.*?)\r?$", m[1], re.M)} if m else {}


def named(vault, before=None):
    """{path: {page file names}} for wiki/sources/. With the mtimes from before a call, count only its writes:
    a page that was renamed meanwhile keeps its mtime."""
    out = collections.defaultdict(set)
    for p in (vault / "wiki" / "sources").glob("*.md"):
        if before is None or p.stat().st_mtime_ns not in before:
            for s in page_sources(p.read_text(encoding="utf-8", errors="replace")):
                out[s].add(p.name)
    return out


def run_batch(vault, state, batch, today, reject_dir, session, part=None, *, allow_draft=False):
    """Process one batch. Drafts need a verification call and room for one targeted retry. Returns the run.log record. `part` is the
    0-based index of the part when the call is one part of the oversize file batch[0]. A call that damaged a page,
    index.md or log.md gets the old file back (the new text goes to a folder of its own under reject_dir). The sources
    a damaged page names are not done; none of the batch is when index.md or log.md lost a line, or a damaged page names
    none of them."""
    vault, info = vault.resolve(), None     # one name for each page: on a Mac the data folder is behind a link
    if part is not None:
        e = state["files"][batch[0]]
        info = {"i": part + 1, "n": e["parts_total"], "a": e["ranges"][part][0], "b": e["ranges"][part][1],
                "page": e.get("page")}
    guarded, kept = guard_logs(vault), guard_pages(vault)
    # Even a page written or restored a moment ago is no work of this call.
    before = {p.stat().st_mtime_ns for p in (vault / "wiki" / "sources").glob("*.md")}
    start = time.time()
    text = prompt(batch, today, info)
    packet = None
    if allow_draft and part is None and getattr(session, "can_draft", False) is True:
        packet = source_draft.prepare(vault, batch, today, kept)
    if packet:
        r, calls, verified = source_draft.process(session, vault, packet)
    else:
        r, calls, verified = session(vault, text, SCOPES["ingest"]), 1, False
    result = r.outcome
    if packet and not verified and r.text in source_draft.REJECTIONS:
        by_stage = {"draft_failure": r.text}
    else:
        by_stage = {}
    reject_dir /= time.strftime("%Y%m%d-%H%M%S")
    logs = restore_logs(vault, guarded, reject_dir)
    pages_back = restore_pages(vault, kept, reject_dir, () if part else batch)   # a later part adds, it does not rewrite
    blamed = set(batch) if logs or any(s.isdisjoint(batch) for s in pages_back) else set().union(*pages_back)
    if (logs or pages_back) and result == "ok":
        result = "error"
    found = named(vault, before)
    now = datetime.datetime.now().isoformat(timespec="seconds")
    done, failed = [], []
    for rel in batch:
        e = state["files"][rel]
        pages = found.get(rel, set())
        # a later part must update the summary page part 1 made, not write a second one
        if pages and rel not in blamed and (not info or not info["page"] or info["page"] in pages):
            if info:
                e.update(parts_done=info["i"], part_attempts=0, page=info["page"] or min(pages), at=now,
                         status="done" if info["i"] == info["n"] else "oversize")
            else:
                e.update(status="done", at=now)
            e.pop("draft_failure", None)
            done.append(rel)
        elif result != "stop":
            k = "part_attempts" if info else "attempts"
            e.update(by_stage)
            e[k] = e.get(k, 0) + 1
            e.update(status="failed" if e[k] >= MAX_ATTEMPTS else "oversize" if info else "pending", at=now)
            failed.append(rel)
    extra = {"part": f"{info['i']}/{info['n']}", "file_done": int(state["files"][batch[0]]["status"] == "done")} \
        if info else {}
    return {**extra, **by_stage, "time": now, "kind": "part" if info else "batch", "outcome": result, "files": len(batch),
            "calls": calls, "draft": bool(packet), "verified": verified,
            "done": len(done), "not_done": [rel for rel in batch if rel not in done], "restored": logs,
            "restored_pages": len(pages_back), **spent(r), "seconds": round(time.time() - start)}


def spent(r):
    """What a call's record holds of its Result; digest_runner.py uses it too. `reason`: the end, when it is not ok."""
    return {"engine": r.engine, "model": r.model, "reason": "" if r.end == "ok" else r.end, "rc": r.rc,
            "timeout": r.end == "timeout", "cost_usd": r.cost_usd, "turns": r.turns, "denials": r.denials,
            "tokens": r.tokens, "result": r.text[:1500]}


# ---------- after the batches ----------

def hub_state(state_dir):
    """hub_sync's state folder for an ingest state folder: the scheduled hub-sync's own for the default one, a
    folder of its own for any other vault (one hub state must never see two vaults' hubs)."""
    return HUB_STATE if state_dir == STATE else state_dir / "hub-sync"


def has_hubs(vault):
    return any((vault / "wiki").rglob("*-허브.md"))


def hub_sync(vault, hub_dir):
    try:
        p = subprocess.run([PYTHON, "-s", "-B", str(HUB_SYNC), "--project", str(vault), "--state", str(hub_dir),
                            "--force"], capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=600, creationflags=NO_WINDOW)
        rep = json.loads(p.stdout.decode("utf-8", errors="replace"))
        return {"rc": p.returncode, "added": len(rep.get("added", [])), "pending": len(rep.get("pending", [])),
                "placed": [f"{a['page']} -> {a['hub']}" for a in rep.get("added", [])]}
    except Exception as e:  # noqa: BLE001 -- reported, never fatal: the pages are written
        return {"rc": None, "error": type(e).__name__}


def project_vaults():
    """After a dev-brain run (lock released, the script takes it): project_vaults.py apply, then mirror; counts only."""
    out = {}
    for cmd in ("apply", "mirror"):
        try:
            p = subprocess.run([PYTHON, "-s", "-B", str(PROJECT_VAULTS), cmd], capture_output=True,
                               stdin=subprocess.DEVNULL, timeout=1800, creationflags=NO_WINDOW)
        except Exception as e:  # noqa: BLE001 -- reported, never fatal: the ingest is done
            out[cmd] = {"rc": None, "error": type(e).__name__}
            continue
        out[cmd] = {"rc": p.returncode}     # first: a crash prints no JSON
        try:
            rep = json.loads(p.stdout.decode("utf-8", errors="replace"))
            out[cmd].update({**({"done": rep["done"]} if "done" in rep else {}),
                             **{k: rep[k] for k in ("warnings", "status") if rep.get(k)},
                             **({"counts": rep} if cmd == "mirror" else {})})
        except Exception as e:  # noqa: BLE001
            err = p.stderr.decode("utf-8", errors="replace").strip().splitlines()
            out[cmd].update(error=type(e).__name__, stderr_tail=err[-1][:300] if err else "")
    return out


def done_without_page(vault, done):
    """How many of the sources `done` no page under wiki/sources/ names. dev-brain's pages may have moved (plan D): a
    page in a project vault or in the attic counts."""
    vaults = [vault]
    if vault.resolve() == DEV.resolve() and REGISTRY.exists():
        targets = json.loads(REGISTRY.read_text(encoding="utf-8")).get("targets", {}).values()
        vaults += [*(pathlib.Path(t["folder"]) / ".dev-brain" for t in targets), *ATTIC.glob("dev-brain-*")]
    return len(set(done).difference(*(named(v) for v in vaults)))


def touched_lint(vault, since):
    touched = set()
    for p in (vault / "wiki").rglob("*.md"):
        if p.stat().st_mtime >= since:
            k = p.relative_to(vault / "wiki").as_posix()
            touched.add((k[:-3] if k.endswith(".md") else k).lower())
    findings = [f for f in lint(vault)["findings"] if f["page"] in touched]
    return {"touched": len(touched), "counts": dict(collections.Counter(f["type"] for f in findings)),
            "broken": [f"{f['page']}: {f['detail']}" for f in findings if f["type"] == "broken-link"]}


def log(state_dir, rec):
    """Append rec (a dict as a JSON line, or a text line: hub_sync.py uses this too) to <state_dir>\\run.log."""
    p = state_dir / "run.log"
    if p.exists() and p.stat().st_size > LOG_CAP:  # keep the newer half
        p.write_bytes(p.read_bytes()[-LOG_CAP // 2:].split(b"\n", 1)[-1])
    with open(p, "a", encoding="utf-8") as fh:
        fh.write((rec if isinstance(rec, str) else json.dumps(rec, ensure_ascii=False)) + "\n")


def jobs(state, batches, oversize):
    """(batch, part index or None) in the order of the calls: all normal batches, then the parts of each oversize file
    in order. Resumed after each call, so it sees the state that call left: a part that did not get done ends its
    file for this run (the next part needs it)."""
    for b in batches:
        yield b, None
    for rel in oversize:
        e = state["files"][rel]
        while e["status"] == "oversize":
            k = e["parts_done"]
            yield [rel], k
            if e["parts_done"] == k:
                break


def run(vault, state_dir, apps, limit, max_chars, dry, session, skip_oversize=False, verified_draft=True):
    one_job = limit is None
    if one_job:
        limit = 3 if verified_draft else 1
    if not dry:
        recover(vault, state_dir)    # before the counts, and before the commit, which would keep a killed call's damage
    state = load_state(state_dir)
    cands, held_ = scan(vault, state, apps, max_chars)
    separate = {rel for rel, _ in cands if verified_draft and state["files"][rel].get("draft_failure")}
    batches = plan(cands, separate=separate)
    oversize = [] if skip_oversize else [o["path"] for o in held_["oversize"]]   # in parts, path order
    parts = [e for r, e in state["files"].items() if "ranges" in e and (not apps or r.split("/")[0] in apps)]
    by = {"engine": session.engine, "model": session.model}
    summary = {**by, "pending_files": len(cands),
               "pending_by_app": dict(collections.Counter(r.split("/")[0] for r, _ in cands)),
               "batches": len(batches), "done": len(held_["done"]),
               "done_without_page": done_without_page(vault, held_["done"]), "failed": held_["failed"],
               "oversize": {"files": len(parts), "parts": sum(e["parts_total"] for e in parts),
                            "parts_done": sum(e["parts_done"] for e in parts),
                            "files_done": sum(e["status"] == "done" for e in parts)}}
    if dry:   # counts only for the oversize files: their paths are not listed
        left = sum(state["files"][r]["parts_total"] - state["files"][r]["parts_done"] for r in oversize)
        if one_job:
            limit = 1
        return dict(summary, dry_run=True, would_run=batches[:limit],
                    would_run_parts=min(max(limit - len(batches), 0), left)), 0
    commit_vault(vault, state_dir, "before an ingest run")   # raises: no call without a way back
    save_state(state_dir, state)  # new, changed and oversize files recorded before any call
    start, today, rc, records = time.time() - 1, datetime.date.today().isoformat(), 0, []
    calls = 0
    for batch, part in jobs(state, batches, oversize):
        if calls >= limit or (one_job and records):
            break
        if limit >= 3 and limit - calls < 3 and batch[0] in separate:
            # Do not turn a pending verification retry into an editor call at the end of a run.
            break
        write(state_dir / CALL, json.dumps({"batch": batch, "part": part, **by}).encode("utf-8"))
        rec = run_batch(vault, state, batch, today, state_dir / "rejected", session, part,
                        allow_draft=verified_draft and limit - calls >= 3)
        calls += rec["calls"]
        save_state(state_dir, state)
        log(state_dir, rec)
        records.append(rec)
        # a later call may drop a little of what this one wrote (KEEP_BODY); a failed commit ends the run
        commit_vault(vault, state_dir, f"after ingest call {len(records)}")
        (state_dir / CALL).unlink()
        if rec["outcome"] == "stop":
            rc = 75
            break
    report = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "kind": "run", **summary,
              "ran": len(records), "model_calls": calls,
              "files_done": sum(r["done"] for r in records if r["kind"] == "batch") + sum(
                  r.get("file_done", 0) for r in records),
              "parts_done": sum(r["done"] for r in records if r["kind"] == "part"),
              "outcomes": dict(collections.Counter(r["outcome"] for r in records))}
    if any(r["done"] for r in records):
        report["hub_sync"] = hub_sync(vault, hub_state(state_dir)) if has_hubs(vault) else {"skipped": "no hub pages"}
        report["lint"] = touched_lint(vault, start)
    log(state_dir, {k: v for k, v in report.items() if k != "failed"})
    if records:
        commit_vault(vault, state_dir, "after an ingest run")    # what hub_sync placed
    return report, rc


def refused(state_dir, no, dry):
    """(report, exit code) of a run that may not begin (engines.Refused), in run.log too: a scheduled run has no
    console. digest_runner.py uses it too."""
    rep = {"status": "refused", "reason": no.code, "engine": no.engine, "text": no.text}
    if not dry:
        log(state_dir, {"time": datetime.datetime.now().isoformat(timespec="seconds"), "kind": "run", **rep, "ran": 0})
    return rep, 2


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--vault", type=pathlib.Path, default=VAULT)
    ap.add_argument("--state", type=pathlib.Path, default=STATE)
    ap.add_argument("--app", action="append", default=[])
    ap.add_argument("--limit", type=int, help="cap model calls (default one batch or part)")
    ap.add_argument("--verified-draft", action=argparse.BooleanOptionalAction, default=True,
                    help="try a draft and a separate evidence check when at least three calls remain")
    ap.add_argument("--skip-oversize", action="store_true")
    ap.add_argument("--engine")
    ap.add_argument("--model")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    a.state.mkdir(parents=True, exist_ok=True)
    by = {}
    try:
        # a dry run writes nothing, so it also runs beside a live run (to look at the progress)
        with (contextlib.nullcontext(True) if a.dry_run else locked(a.state / "ingest.lock")) as got:
            if not got:
                rep, rc = {"status": "busy", "reason": "another ingest run holds the lock"}, 75
            else:
                opened = engines.choose if a.dry_run else engines.open_session
                session = opened(a.vault, a.engine, a.model)
                by = {"engine": session.engine, "model": session.model}
                rep, rc = run(a.vault, a.state, set(a.app), None if a.limit is None else max(a.limit, 0),
                              OVERSIZE, a.dry_run, session,
                              a.skip_oversize, a.verified_draft)
    except engines.Refused as no:
        rep, rc = refused(a.state, no, a.dry_run)
    except Exception:  # pythonw has no console: keep the traceback in run.log
        rep, rc = {"status": "error", **by, "traceback": traceback.format_exc()}, 1
        if not a.dry_run:
            log(a.state, dict(rep, time=datetime.datetime.now().isoformat(timespec="seconds"), kind="run"))
    # plan D: after the lock is released (project_vaults.py takes the same lock), as hub_sync after a run
    if not a.dry_run and rc not in (1, 2) and rep.get("status") != "busy" and a.vault.resolve() == DEV.resolve() \
            and REGISTRY.exists():
        rep["project_vaults"] = project_vaults()
        log(a.state, {"time": datetime.datetime.now().isoformat(timespec="seconds"), "kind": "project_vaults",
                      **rep["project_vaults"]})
    if sys.stdout:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
