r"""Monthly digests in the dev-brain vault: one page per project and month, written by headless `claude -p` calls from
that month's worklogs (wiki/worklogs/), never from the raw sources, so a call stays small. Rules, state and the
digest run itself: SKILL.md.

python -s -B digest_runner.py --vault DIR [--state DIR] [--project P] [--month YYYY-MM] [--limit N] [--dry-run]
  --vault    the vault (dev-brain, or a project vault <folder>\.dev-brain)
  --state    its state folder (default jobs\digest; a project vault uses jobs\digest\<registry id>)
  --project  only this project (the worklogs' frontmatter `project`)
  --month    only this month
  --limit    at most N calls this run (default 1)
  --dry-run  print counts only (project-months, remaining, expected calls); call nothing, take no lock

A project-month is the worklogs of one `project` whose period_start..period_end overlaps the month (a worklog with no
project or no valid period is counted as skipped). Its digest is wiki/digests/<project>-<YYYY-MM>-월간-작업요약.md
(characters a file name cannot hold become `-`). Small project-months are packed into one call, in (project, month)
order, up to DIGEST_CHARS worklog characters and DIGEST_PAGES digests; a larger one is written in parts. A digest is
done when its page, written by the call, names every one of its worklogs in `sources` (by stem:
"worklogs/<stem>.md"); a part is done when the page names the worklogs of that part and the parts before it. State:
<--state>\state.json {"v": 1, "digests": {"<project>|<YYYY-MM>": {sha256 (of the worklogs' stems and SHA-256s),
status (done, pending, failed), attempts, at, and for parts: parts, parts_done}}}; a changed bundle is due again from
part 1. A run holds the dev ingest's lock (jobs\ingest-dev\ingest.lock). A call may write only its digest pages, its
projects' entity pages, index.md and log.md: any other wiki file it changes is put back, with what the call wrote kept
in <--state>\rejected\<time>\, and a file it creates is moved there (the outcome is "error"; its digests still count
when complete). The call takes the ingest runner's flags with Read narrowed to wiki/, schema.md and purpose.md, and
Read(./raw/**) denied. The vault is committed to its history before the calls and after each (ingest_runner.py,
commit_vault); before that, a dev ingest call that was killed is undone (recover). A killed digest call is not.

Exit codes: 0 done | 75 another run holds the lock, or the run stopped on a limit | 1 error (the reason is in run.log;
no call is made after a commit that fails).
"""
import argparse
import collections
import contextlib
import datetime
import hashlib
import json
import pathlib
import re
import sys
import time
import traceback

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ingest_runner as R  # noqa: E402

STATE = R.STATE.parent / "digest"
INGEST_STATE = R.STATE.parent / "ingest-dev"   # dev-brain's ingest state: which sessions are only partly ingested
DIGEST_CHARS = 40_000    # worklog characters per call (a worklog averages ~1k; schema and rules come on top)
DIGEST_PAGES = 6         # digests per call: each also edits its entity page, index.md and log.md
UNSAFE = re.compile(r'[\\/:*?"<>|\s]+')
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
DAY = re.compile(r"\d{4}-\d\d-\d\d")
front = R.front          # project_vaults.py uses it from here


def period(fm):
    """(start, end) from period_start/period_end (YYYY-MM-DD), or None."""
    a, b = fm.get("period_start", ""), fm.get("period_end", "")
    if not (DAY.fullmatch(a) and DAY.fullmatch(b)):
        return None
    try:
        a, b = datetime.date.fromisoformat(a), datetime.date.fromisoformat(b)
    except ValueError:
        return None
    return (a, b) if a <= b else None


def months(a, b):
    y, m = a.year, a.month
    while (y, m) <= (b.year, b.month):
        yield f"{y}-{m:02d}"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def groups(vault):
    """({(project, month): [(stem, sha256)]}, worklogs skipped for lack of a project or a period)."""
    out, skipped = collections.defaultdict(list), 0
    for p in sorted((vault / "wiki" / "worklogs").glob("*.md")):
        data = p.read_bytes()
        fm = front(data.decode("utf-8", errors="replace"))
        span = period(fm)
        if not fm.get("project") or not span:
            skipped += 1
            continue
        for k in months(*span):
            out[(fm["project"], k)].append((p.stem, hashlib.sha256(data).hexdigest()))
    return out, skipped


def safe(project):
    return UNSAFE.sub("-", project).strip("-")


def bases(projects):
    """{project: file-name base}. Projects whose safe names match, ignoring case (one file on Windows), get a hash.
    shortcut: a later colliding project renames the earlier one's digests (the old pages stay); fine while rare."""
    by = collections.defaultdict(list)
    for p in projects:
        by[safe(p).casefold()].append(p)
    return {p: safe(p) + (f"-{hashlib.sha1(p.encode('utf-8')).hexdigest()[:6]}" if len(v) > 1 else "")
            for v in by.values() for p in v}


def page_name(project, month, names=None):
    return f"{(names or {}).get(project) or safe(project)}-{month}-월간-작업요약.md"


def bundle(rows):
    return hashlib.sha256("\n".join(f"{s} {h}" for s, h in sorted(rows)).encode("utf-8")).hexdigest()


def covered(vault, name, stems, before=False):
    """True when the digest page `name` exists (changed since `before`, its mtime_ns before the call, when given)
    and its `sources` name every worklog stem."""
    p = vault / "wiki" / "digests" / name
    if not p.exists() or (before is not False and p.stat().st_mtime_ns == before):
        return False
    names = {pathlib.PurePosixPath(s.replace("\\", "/")).name.removesuffix(".md")
             for s in R.page_sources(p.read_text(encoding="utf-8", errors="replace"))}
    return set(stems) <= names


def partial(vault, ingest_state):
    """{worklog stem: "done/total"} for worklogs whose source is an oversize source with parts not ingested (still
    going, or failed part-way)."""
    p = ingest_state / "state.json" if ingest_state else None
    files = (json.loads(p.read_text(encoding="utf-8")).get("files") or {}) if p and p.exists() else {}
    open_ = {k: f"{v.get('parts_done', 0)}/{v['parts_total']}" for k, v in files.items()
             if isinstance(v, dict) and v.get("parts_total") and v.get("parts_done", 0) < v["parts_total"]}
    out = {}
    if open_:
        for w in sorted((vault / "wiki" / "worklogs").glob("*.md")):
            for s in R.page_sources(w.read_text(encoding="utf-8", errors="replace")):
                if s in open_:
                    out[w.stem] = open_[s]
    return out


def chunks(stems, chars):
    """Consecutive worklogs up to DIGEST_CHARS each (a worklog over it is a part of its own)."""
    out = [[]]
    for s in stems:
        if out[-1] and sum(chars[x] for x in out[-1]) + chars[s] > DIGEST_CHARS:
            out.append([])
        out[-1].append(s)
    return out


def plan(vault, todo, chars, state):
    """The calls, in order: [(items, part)], items [(project, month, stems, bundle, page name)]. `part` is None for a
    pack of small project-months, else {i, n, stems (this part's), need (the stems of parts 1..i)} for one large
    project-month, starting after the last part done for the same bundle when the page still holds those parts
    (else from part 1)."""
    calls, pack, size = [], [], 0
    for item in todo:
        n = sum(chars[s] for s in item[2])
        if n > DIGEST_CHARS:
            if pack:   # keep the (project, month) order
                calls.append((pack, None))
                pack, size = [], 0
            parts = chunks(item[2], chars)
            e = state["digests"].get(f"{item[0]}|{item[1]}") or {}
            first = e.get("parts_done", 0) if e.get("sha256") == item[3] and e.get("parts") == len(parts) else 0
            if first and not covered(vault, item[4], [s for c in parts[:first] for s in c]):
                first = 0   # the page lost what the done parts wrote: start over
            calls += [([item], {"i": i + 1, "n": len(parts), "stems": parts[i],
                                "need": [s for c in parts[:i + 1] for s in c]}) for i in range(first, len(parts))]
            continue
        if pack and (size + n > DIGEST_CHARS or len(pack) >= DIGEST_PAGES):
            calls.append((pack, None))
            pack, size = [], 0
        pack.append(item)
        size += n
    if pack:
        calls.append((pack, None))
    return calls


def prompt(items, today, part, partial_):
    def rows(stems):
        return [f"   - wiki/worklogs/{s}.md" + (f" (partial: its session is ingested {partial_[s]} parts so far)"
                                                 if s in partial_ else "") for s in stems]
    head = (f"Headless digest run (digest_runner.py), today {today}. Follow schema.md (section \"Digests\") and the "
            "appended llm-wiki-ingest rules (section \"Digest run\"). Read schema.md and the worklog pages listed "
            "below, not raw/sources/. In wiki/index.md and wiki/log.md only add lines: never change or remove one.")
    if part:
        pr, mo, *_, name = items[0]
        what = ("This is part 1: create the page (or rewrite it when it exists) from these worklogs only."
                if part["i"] == 1 else "The page exists: read it, keep what earlier parts wrote, merge these "
                "worklogs in and add them to its `sources`. Do not edit wiki/index.md: part 1 added its line.")
        what += (" Rewrite `## 요약` to 3-5 sentences on the whole page so far (do not append to it), write no note "
                 f"about parts on the page, and title the log.md entry `... (part {part['i']}/{part['n']})`.")
        return "\n".join([head, f"Write part {part['i']} of {part['n']} of the monthly digest of project {pr} for "
                                f"{mo} at wiki/digests/{name} . {what} The worklogs of this part:",
                          *rows(part["stems"])])
    lines = [head, f"Write these {len(items)} monthly digests, each from its own worklogs only; the `sources` of "
                   "each must list every one of its worklogs:"]
    for i, (pr, mo, stems, _, name) in enumerate(items, 1):
        lines += [f"{i}. Project {pr}, month {mo}: wiki/digests/{name}", *rows(stems)]
    return "\n".join(lines)


def argv(text):
    """The runner's command line with Read narrowed to the wiki and the vault's two rule files, and raw/ denied: reads
    inside the working folder need no allow rule, so only a deny rule keeps Read (and, best-effort, Grep and Glob)
    out of raw/sources (https://code.claude.com/docs/en/permissions)."""
    cmd = R.argv(text)
    i = cmd.index("Read(./**)")
    cmd = cmd[:i] + ["Read(./wiki/**)", "Read(./schema.md)", "Read(./purpose.md)"] + cmd[i + 1:]
    j = cmd.index("--disallowedTools") + 1   # into the runner's list
    return cmd[:j] + ["Read(./raw/**)"] + cmd[j:]


def call(vault, text):
    return R.execute(argv(text), vault)


def due(vault, state, project=None, month=None):
    """(project-months [(project, month, stems, bundle, page name)] still to write, by project then month; counts).
    Takes the failed digests out of `state` whose project-month has no worklog any more: nobody could end that."""
    gs, skipped = groups(vault)
    live = {f"{pr}|{mo}" for pr, mo in gs}
    gone = [k for k, e in state["digests"].items() if e.get("status") == "failed" and k not in live]
    for k in gone:
        del state["digests"][k]
    names = bases({pr for pr, _ in gs})
    todo, n = [], collections.Counter(skipped_worklogs=skipped, gone=len(gone))
    for (pr, mo), rows in sorted(gs.items()):
        if (project and pr != project) or (month and mo != month):
            continue
        n["project_months"] += 1
        name = page_name(pr, mo, names)
        sha, e = bundle(rows), state["digests"].get(f"{pr}|{mo}") or {}
        if e.get("sha256") == sha and e.get("status") == "failed":
            n["failed"] += 1
        elif e.get("sha256") == sha and e.get("status") == "done" and covered(vault, name, [s for s, _ in rows]):
            n["done"] += 1
        else:
            todo.append((pr, mo, sorted(s for s, _ in rows), sha, name))
    return todo, n


def load_state(state_dir):
    p = state_dir / "state.json"
    s = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"v": 1, "digests": {}}
    if not isinstance(s, dict) or not isinstance(s.get("digests"), dict):   # it holds what is done: stop
        raise ValueError(f"{p} is not a digest state")
    return s


def entry(state, pr, mo, sha):
    e = state["digests"].get(f"{pr}|{mo}")
    if not e or e.get("sha256") != sha:
        e = state["digests"][f"{pr}|{mo}"] = {"sha256": sha, "status": "pending", "attempts": 0, "at": None}
    return e


def related(text):
    """The `related:` slugs of a page's frontmatter."""
    raw = front(text).get("related", "").strip()
    return {x.strip().strip("\"'") for x in raw.strip("[]").split(",") if x.strip()} if raw.startswith("[") else set()


def writable(vault, items):
    """The files a call may write: its digest pages, index.md, log.md and its projects' entity pages: the one named
    after the project, or a non-stub entity page its worklogs list in `related:` (a project page may carry another
    name)."""
    w = vault / "wiki"
    ents = {k.casefold() for pr, *_ in items for k in (pr, safe(pr))}
    for it in items:
        for s in it[2]:
            ents |= {r.casefold() for r in related((w / "worklogs" / f"{s}.md").read_text("utf-8", errors="replace"))}
    pages = {p for p in (w / "entities").glob("*.md") if p.stem.casefold() in ents}
    pages = {p for p in pages if "stub" not in front(p.read_text("utf-8", errors="replace")).get("tags", "")}
    return ({w / "index.md", w / "log.md"} | {w / "digests" / it[4] for it in items} | pages
            | {w / "entities" / f"{safe(pr)}.md" for pr, *_ in items})


def guard(vault, items):
    """The bytes of every wiki file the call must not write (worklogs, source summaries, stubs, other pages)."""
    ok = writable(vault, items)
    return {p: p.read_bytes() for p in (vault / "wiki").rglob("*") if p.is_file() and p not in ok}


def undo(vault, items, kept, reject_dir):
    """Put back the files the call changed or deleted but must not write; what it wrote, and the files it created
    there, go to reject_dir. Returns the count."""
    for p, old in kept.items():
        if not p.exists() or p.read_bytes() != old:
            R.put_back(vault, p, old, reject_dir)
            kept[p] = None
    ok = writable(vault, items)
    new = [p for p in (vault / "wiki").rglob("*") if p.is_file() and p not in kept and p not in ok]
    for p in new:
        dst = reject_dir / p.relative_to(vault)
        dst.parent.mkdir(parents=True, exist_ok=True)
        p.replace(dst)
    return sum(v is None for v in kept.values()) + len(new)


def one(vault, state, items, part, today, runner, partial_, reject_dir):
    """One call: a pack of project-months, or one part of one; updates state. Returns the run.log record."""
    es = [entry(state, pr, mo, sha) for pr, mo, _, sha, _ in items]
    guarded = R.guard_logs(vault)
    kept = guard(vault, items)
    pages = {it[4]: vault / "wiki" / "digests" / it[4] for it in items}
    before = {n: (p.stat().st_mtime_ns if p.exists() else None) for n, p in pages.items()}
    start = time.time() - 1
    r = runner(vault, prompt(items, today, part, partial_))
    result = R.outcome(r)
    reject_dir /= time.strftime("%Y%m%d-%H%M%S")
    damaged = R.restore_logs(vault, guarded, reject_dir)   # a dropped line: the old file is back, the call failed
    outside = undo(vault, items, kept, reject_dir)
    if (damaged or outside) and result == "ok":
        result = "error"
    now = datetime.datetime.now().isoformat(timespec="seconds")
    done = ok_parts = 0
    for (pr, mo, stems, _, name), e in zip(items, es):
        # outside writes are undone above, so they cannot loop the bundle; they make the outcome "error", not the digest
        need = part["need"] if part else stems
        ns = pages[name].stat().st_mtime_ns if pages[name].exists() else None
        # complete: written by this call, or seen complete after an earlier call of this same bundle and unchanged
        # since (entry() drops `page_ns` when the bundle changes, so a stale page never counts)
        cov = covered(vault, name, need)
        ok = not damaged and cov and (ns != before[name] or e.get("page_ns") == ns)
        if cov and ns != before[name]:
            e["page_ns"] = ns
        if ok and part and part["i"] < part["n"]:
            e.update(parts=part["n"], parts_done=part["i"], attempts=0, at=now)   # the next part gets fresh attempts
            ok_parts += 1
        elif ok:
            e.update(status="done", at=now)
            if part:
                e.update(parts=part["n"], parts_done=part["i"])
                ok_parts += 1
            done += 1
        elif result != "stop":
            e["attempts"] += 1
            e.update(status="failed" if e["attempts"] >= R.MAX_ATTEMPTS else "pending", at=now)
    j = r["json"] if isinstance(r["json"], dict) else {}
    return {"time": now, "kind": "digest", "keys": [f"{pr}|{mo}" for pr, mo, *_ in items],
            "part": f"{part['i']}/{part['n']}" if part else None, "part_done": ok_parts,
            "worklogs": len(part["stems"]) if part else sum(len(i[2]) for i in items), "outcome": result, "done": done,
            "restored": damaged, "outside_writes_undone": outside, "rc": r["rc"],
            "timeout": r["timeout"],
            "cost_usd": j.get("total_cost_usd"), "turns": j.get("num_turns"), "seconds": round(time.time() - start),
            "denials": len(j.get("permission_denials") or []), "result": str(j.get("result") or r["stderr"])[:1500]}


def run(vault, state_dir, project, month, limit, dry, runner=call, ingest_state=None):
    if ingest_state and not dry:
        R.recover(vault, ingest_state)    # before the plan, which hashes the worklogs, and before the commit
    state = load_state(state_dir)
    todo, n = due(vault, state, project, month)
    if n["gone"] and not dry:
        R.save_state(state_dir, state)
    chars = {s: len((vault / "wiki" / "worklogs" / f"{s}.md").read_text(encoding="utf-8", errors="replace"))
             for t in todo for s in t[2]}
    calls = plan(vault, todo, chars, state)
    summary = {"project_months": n["project_months"], "remaining": len(todo), "done": n["done"],
               "failed": n["failed"], "skipped_worklogs": n["skipped_worklogs"], "calls_expected": len(calls),
               "parts_expected": sum(1 for _, p in calls if p), "worklogs_in_remaining": sum(len(t[2]) for t in todo)}
    if dry:
        return dict(summary, dry_run=True, would_run=min(limit, len(calls))), 0
    R.commit_vault(vault, state_dir, "before a digest run")   # raises: no call without a way back
    partial_ = partial(vault, ingest_state)
    start, today, rc, records, blocked = time.time() - 1, datetime.date.today().isoformat(), 0, [], set()
    for items, part in calls:
        if len(records) >= limit:
            break
        key = f"{items[0][0]}|{items[0][1]}"
        if part and key in blocked:   # an earlier part failed in this run: the later ones wait for the next run
            continue
        rec = one(vault, state, items, part, today, runner, partial_, state_dir / "rejected")
        R.save_state(state_dir, state)
        R.log(state_dir, rec)
        records.append(rec)
        R.commit_vault(vault, state_dir, f"after digest call {len(records)}")
        if part and not rec["part_done"]:
            blocked.add(key)
        if rec["outcome"] == "stop":
            rc = 75
            break
    report = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "kind": "run", **summary,
              "ran": len(records), "digests_done": sum(r["done"] for r in records),
              "outcomes": dict(collections.Counter(r["outcome"] for r in records))}
    if report["digests_done"]:
        report["lint"] = R.touched_lint(vault, start)
    R.log(state_dir, report)
    return report, rc


def main(argv_=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--vault", type=pathlib.Path, required=True)
    ap.add_argument("--state", type=pathlib.Path, default=STATE)
    ap.add_argument("--project")
    ap.add_argument("--month")
    ap.add_argument("--limit", type=int, default=1)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv_)
    if a.month and not MONTH.fullmatch(a.month):
        ap.error("--month takes YYYY-MM")
    if not (a.vault / "wiki" / "worklogs").is_dir():
        ap.error(f"{a.vault} has no wiki/worklogs")
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    a.state.mkdir(parents=True, exist_ok=True)
    try:
        # the dev ingest's lock: a digest run and an ingest run of dev-brain both edit entity pages, index.md, log.md
        INGEST_STATE.mkdir(parents=True, exist_ok=True)
        with (contextlib.nullcontext(True) if a.dry_run else R.locked(INGEST_STATE / "ingest.lock")) as got:
            if not got:
                rep, rc = {"status": "busy", "reason": "a digest or dev ingest run holds the lock"}, 75
            else:
                rep, rc = run(a.vault, a.state, a.project, a.month, max(a.limit, 0), a.dry_run,
                              ingest_state=INGEST_STATE)
    except Exception:  # pythonw has no console: keep the traceback in run.log
        rep, rc = {"status": "error", "traceback": traceback.format_exc()}, 1
        R.log(a.state, dict(rep, time=datetime.datetime.now().isoformat(timespec="seconds"), kind="run"))
    if sys.stdout:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    return rc


if __name__ == "__main__":
    sys.exit(main())
