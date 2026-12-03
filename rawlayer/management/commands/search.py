# -*- coding: utf-8 -*-
import argparse
import itertools
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ... import conf, registry
from ...search import driver, index
from ..base import BaseCommand

_KEPT = ("mode", "total", "normalized_query", "relaxed", "hybrid", "index", "notes", "error", "message", "rc")


def merge(envs, limit=20, sort="rank", dedup=False, fields=None):
    """One envelope from each app's ({app: envelope}): the rows tagged with their app -- by date for --sort
    newest/oldest, else taking turns (ranks of different indexes do not compare) -- cut to `limit`; the apps'
    totals added up; each app's own total, index, notes or error under "apps"."""
    per = [[dict(r, app=app) for r in env.get("rows", [])] for app, env in envs.items()]
    if sort == "rank":
        rows = [r for turn in itertools.zip_longest(*per) for r in turn if r is not None]
    else:
        rows = sorted(itertools.chain(*per), key=lambda r: r.get("date") or "", reverse=sort == "newest")
    notes = []
    if dedup and (folded := driver.dedup(rows)):
        notes.append(f"{folded} row(s) with the text of an earlier row were folded into it (also)")
    rows = rows[:limit]
    if fields:
        driver.keep_fields(rows, set(fields) | {"app"})
    return {"source": "all", "total": sum(e.get("total") or 0 for e in envs.values()), "rows": rows,
            "apps": {app: {k: env[k] for k in _KEPT if k in env} for app, env in envs.items()}, "notes": notes}


def search_all(apps, argv):
    """`manage.py search all ...`: the same search in every app, one process each (an app is selected once per
    process), merged by merge(). Exit code 0 when any app answered, else the first app's."""
    ap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--sort", default="rank")
    ap.add_argument("--fields")
    ap.add_argument("--dedup", action="store_true")
    ap.add_argument("--format", choices=("json", "lines"), default="json")     # the apps answer in JSON
    ap.add_argument("--width", default="140")
    own, rest = ap.parse_known_args(argv)
    project = Path(conf.PROJECT_DIR)
    if "-h" in argv or "--help" in argv:            # an app's help text is no JSON envelope: show the first app's
        p = subprocess.run([sys.executable, "-s", "-B", str(project / "manage.py"), "search", apps[0], "--help"],
                           cwd=project, capture_output=True, encoding="utf-8", errors="replace") if apps else None
        index.setup_stdio()
        print("search all: the same search in every app; it takes --limit, --sort, --fields, --dedup, --format and\n"
              "--width itself, and an app's own filters (--room, --channel, ...) fail in the other apps. It answers\n"
              "{\"source\": \"all\", \"total\", \"rows\" (each naming its \"app\"), \"apps\" (each app's total,\n"
              "index, notes or error), \"notes\"}. Each app's --config is supplied for you (do not pass it).\n"
              "The usage below is one app's: %s.\n" % (apps[0] if apps else "none"))
        print(p.stdout if p else "no apps")
        return p.returncode if p else 1

    def one(app):
        p = subprocess.run([sys.executable, "-s", "-B", str(project / "manage.py"), "search", app, *rest,
                            "--limit", str(own.limit), "--sort", own.sort, "--width", own.width, "--json"],
                           cwd=project, capture_output=True, encoding="utf-8", errors="replace")
        try:
            return json.loads(p.stdout)
        except ValueError:
            return {"error": "error", "message": "no result", "rc": p.returncode or 1}     # text is no answer
    with ThreadPoolExecutor(len(apps) or 1) as pool:
        envs = dict(zip(apps, pool.map(one, apps)))
    index.setup_stdio()
    env = merge(envs, own.limit, own.sort, own.dedup,
                [f.strip() for f in own.fields.split(",")] if own.fields else None)
    print(driver.lines(env, int(own.width) if own.width.isdigit() else 140) if own.format == "lines"
          else index.dumps(env))
    rcs = [e.get("rc", 0) for e in envs.values()]
    return 0 if 0 in rcs else (rcs[0] if rcs else 2)


class Command(BaseCommand):
    help = "search the app's index, or every app's with `search all` (manage.py search <app> --help for the options)"
    args = "[QUERY] [options] [--config CFG]"
    app = "required"
    config = True
    all_apps = True                     # `manage.py search all ...` reaches run_all()

    def run(self, app, argv):
        return driver.main(["search", app] + argv)

    def run_all(self, argv):
        return search_all(registry.discover(), argv)
