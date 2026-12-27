# -*- coding: utf-8 -*-
import argparse
import itertools
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import conf
from ..core import search as s
from ..search import fts

_KEPT = ("mode", "total", "normalized_query", "relaxed", "index", "notes", "error", "message", "rc")
ALSO = ("app", "date", "room", "channel", "team", "guild", "sender")       # what --dedup's also names of a folded row
CUT = ("text", "tools", "recipients")                                       # what --max-text cuts
PLACE_KEYS = ("room", "channel", "page_title", "subject", "project")        # where a row is from, by app


def searched(row):
    """The parts of a row that its app's search reads, as one text."""
    return "\n".join([row.get("text") or "", row.get("tools") or "", *map(str, row.get("files") or ())])


def merge(envs, limit=s.LIMIT, sort="rank", dedup=False, fields=None, max_text=0, literal=False, pick=None):
    """One envelope from each app's ({app: envelope}): the rows tagged with their app -- by date for --sort
    newest/oldest (undated rows last), timeline rows by month (the newest `limit`, as an app keeps its own: taking
    turns cut each app's newest months), else by how far each falls short of the query (fts.shortfall), the apps
    taking turns among equals (ranks of different indexes do not compare) -- cut to `limit`, their texts cut at
    `max_text` after --dedup compared them whole; the apps' totals added up; each app's own total, index, notes or
    error under "apps"."""
    per = [[dict(r, app=app) for r in env.get("rows", [])] for app, env in envs.items()]
    timeline = any(env.get("mode") == "timeline" for env in envs.values())
    if timeline:
        rows = s.clip_buckets(sorted(itertools.chain(*per), key=lambda r: r.get("bucket") or ""), limit)[0]
    elif sort == "rank":
        rows = [r for turn in itertools.zip_longest(*per) for r in turn if r is not None]
        query = next((env["query"] for env in envs.values() if env.get("query") and env.get("mode") == "hits"), None)
        if query:
            marks = s.compile_query(query, literal)[0].marks
            rows.sort(key=lambda r: fts.shortfall(searched(r), marks, bool(envs[r["app"]].get("relaxed"))))
    else:
        rows = list(itertools.chain(*per))
        undated = [r for r in rows if (r.get("date") or "?") == "?"]
        rows = sorted((r for r in rows if (r.get("date") or "?") != "?"), key=lambda r: r["date"],
                      reverse=sort == "newest") + undated
    notes = []
    folded = dedup and s.dedup(rows, ALSO)
    if not timeline:                    # clip_buckets cut them, and its limit 0 keeps every month
        rows = rows[:limit]
    rows = s.pick_rows(rows, pick, notes)
    if max_text and (cut := s.cut_texts(rows, max_text, CUT)):
        notes.append(f"{cut} text(s) longer than --max-text {max_text} were cut there (cut: true); "
                     f"--max-text 0 prints them whole")
    if folded:
        notes.append(f"{folded} row(s) with the text of an earlier row were folded into it (also)")
    if fields:
        s.keep_fields(rows, set(fields) | {"app"})
    return {"source": "all", "total": sum(e.get("total") or 0 for e in envs.values()), "rows": rows,
            "apps": {app: {k: env[k] for k in _KEPT if k in env} for app, env in envs.items()}, "notes": notes}


def _entries(text):
    """The entries of an argparse help text's options section, each with its wrapped lines; None without one."""
    _head, found, rest = text.partition("\noptions:\n")
    if not found:
        return None
    out = []
    for line in rest.split("\n\n")[0].splitlines():
        if line.startswith("  -"):
            out.append(line)
        elif out and line.strip():
            out[-1] += "\n" + line
    return out


def help_page(helps):
    """`search --help`: one page from every app's help text ({app: text}) -- the query, then the option entries
    grouped by the apps that print them alike: what only some print first (an app's own filters, its modes, its
    wording of a shared option), every app's last -- a reader may cut the page short (head -80 cut the own filters
    of the apps asked about) -- and the output note once. An app without a help text is named with
    what it said. Agents asked `search`, then each app in turn, for the same nineteen options."""
    entries = {app: _entries(text) for app, text in helps.items()}
    where, groups = {}, {}
    for app, es in entries.items():
        for e in es or ():
            where.setdefault(e, []).append(app)
    for e, at in where.items():
        groups.setdefault(tuple(at), []).append(e)
    every = tuple(app for app, es in entries.items() if es is not None)
    text = helps[every[0]] if every else ""
    parts = ["usage: manage.py search <app>|all [QUERY] [options]",
             "positional arguments:\n" + text.partition("\npositional arguments:\n")[2].split("\n\n")[0],
             "\n".join(("every app" if at == every else ", ".join(at)) + ":\n" + "\n".join(es)
                       for at, es in sorted(groups.items(), key=lambda g: len(g[0])))]      # stable: the apps' order
    parts += [f"{app}:\n  {helps[app].strip() or 'no help text'}" for app, es in entries.items() if es is None]
    return "\n\n".join(parts + [text.partition("\noptions:\n")[2].partition("\n\n")[2].strip()])


def each(apps, one):
    """{app: one(app)}, all of them at the same time."""
    with ThreadPoolExecutor(len(apps) or 1) as pool:
        return dict(zip(apps, pool.map(one, apps)))


def ask(app, argv, run=None):
    """The envelope of `search <app> *argv`, which must hold --json, from a process of its own (an app is selected once
    per process); one with error, message and rc when none came. `run` takes the place of subprocess.run."""
    p = (run or subprocess.run)([sys.executable, "-s", "-B", str(Path(conf.PROJECT_DIR, "manage.py")), "search", app,
                                 *argv], cwd=conf.PROJECT_DIR, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                encoding="utf-8", errors="replace")
    try:
        env = json.loads(p.stdout)
    except ValueError:
        env = None
    return env if isinstance(env, dict) else {"error": "error", "message": "no result", "rc": p.returncode or 1}


def search_all(apps, argv):
    """`manage.py search all ...`: the same search in every app, merged by merge(). Exit code 0 when any app answered,
    else the first app's."""
    ap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    ap.add_argument("--limit", type=int, default=s.LIMIT)
    ap.add_argument("--sort", default="rank")
    ap.add_argument("--fields")
    ap.add_argument("--dedup", action="store_true")
    ap.add_argument("--max-text", type=int, default=s.MAX_TEXT)     # cut here, after --dedup compared the whole texts
    s.output_options(ap)
    ap.add_argument("--width", type=int, default=s.WIDTH)
    own, rest = ap.parse_known_args(argv)
    project = Path(conf.PROJECT_DIR)
    end = rest.index("--") if "--" in rest else len(rest)
    options, query = rest[:end], rest[end:]
    if "-h" in options or "--help" in options:            # no envelope: one page, every app asked for its help text
        def page(app):
            return subprocess.run([sys.executable, "-s", "-B", str(project / "manage.py"), "search", app, "--help"],
                                  cwd=project, capture_output=True, encoding="utf-8", errors="replace",
                                  env={**os.environ, "COLUMNS": "150"})      # wide entries: a page of 90 lines, not 129
        got = each(apps, page)
        s.setup_stdio()
        print("search all: the same search in every app; it takes --limit, --sort, --fields, --dedup, --max-text,\n"
              "--format, --pick and --width itself. An app's own options (--guild, --team, --session, ...) fail in the other apps.\n"
              "It answers {\"source\": \"all\", \"total\", \"rows\" (each naming its \"app\"), \"apps\" (each app's total,\n"
              "index, notes or error), \"notes\"}. Each app's --config is supplied for you (do not pass it).\n"
              "Where and when first, then read: search all \"A OR B\" --mode timeline --format lines (hits per app and\n"
              "month), then search <app> \"A OR B\" --since YYYY-MM --sort newest --format lines.\n"
              "Below: the query, each app's own options, what every app takes, the output.\n")
        print(help_page({app: p.stdout for app, p in got.items()}) if apps else "no apps")
        return next((p.returncode for p in got.values() if p.returncode), 0) if apps else 1

    # without --fields each app answers compact (core compact_rows), which the merge and --dedup read as well
    # shortcut: --max-text under --width cuts a text that kept no snippet, compact here instead if it matters
    if own.format == "skim":
        own.width = min(own.width, s.SKIM_WIDTH)
    full = ["--fields", "all"] if own.fields or own.format != "json" else []
    asked = [*options, *full, "--limit", str(own.limit), "--sort", own.sort, "--width", str(own.width), "--json",
             "--max-text", str(min(own.max_text, 0)), *(query if len(query) > 1 else [])]     # a negative one is the app's to refuse
    envs = each(apps, lambda app: ask(app, asked))
    s.setup_stdio()
    env = merge(envs, own.limit, own.sort, own.dedup,
                [f.strip() for f in own.fields.split(",")] if own.fields and own.fields != "all" else None,
                own.max_text, "--literal" in options, own.pick)
    if not full and own.format == "json":
        env = s.compact_env(env)
    print(s.dumps(env) if own.format == "json" else
          s.lines(env, own.width, PLACE_KEYS, own.format == "skim", own.pick))
    rcs = [e.get("rc", 0) for e in envs.values()]
    return 0 if 0 in rcs else (rcs[0] if rcs else 2)

