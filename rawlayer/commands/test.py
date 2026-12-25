# -*- coding: utf-8 -*-
import argparse
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import conf, registry

NO_TESTS = 5            # unittest: no test matched -k


def suites(names):
    """[(name, start folder)] for `core` and the named apps (all of them when none is named); each folder a Path
    relative to the project."""
    apps = registry.discover()
    names = names or ["core"] + apps
    out = []
    for n in names:
        if n == "core":
            out.append(("core", Path("tests")))
        elif n in apps:
            out.append((n, Path(n) / "tests"))
        else:
            raise ValueError(n)
    return out


def outcome(codes):
    """A suite's exit code from its processes': a failure first; NO_TESTS only when none of them ran a test."""
    return next((c for c in codes if c not in (0, NO_TESTS)), 0 if 0 in codes else NO_TESTS)


def main(argv):
    """manage.py test [core|<app> ...] [-k PATTERN] [-v] [-f]: a process per app and per test file of the core, half as
    many at a time as there are processors; each suite's output is printed whole, in order."""
    ap = argparse.ArgumentParser(prog="manage.py test", description=main.__doc__)
    ap.add_argument("suites", nargs="*")
    ap.add_argument("-k", dest="patterns", action="append", default=[])
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("-f", "--failfast", action="store_true")
    a = ap.parse_args(argv)
    try:
        todo = suites(a.suites)
    except ValueError as e:
        print(f"manage.py test: no suite {e} (core, or one of: {', '.join(registry.discover())})",
              file=sys.stderr)
        return 2
    extra = [x for p in a.patterns for x in ("-k", p)] + (["-v"] if a.verbose else []) + \
        (["-f"] if a.failfast else [])
    project = Path(conf.PROJECT_DIR)

    def run(start, pattern):
        return subprocess.run([sys.executable, "-s", "-B", "-m", "unittest", "discover", "-s", str(start), "-t", ".",
                               "-p", pattern, *extra], cwd=project, capture_output=True)
    results = []
    with ThreadPoolExecutor(max(1, (os.cpu_count() or 1) // 2)) as pool:
        jobs = []
        for name, start in todo:
            files = sorted({p.name for p in (project / start).rglob("test*.py")}) if name == "core" else ["test*.py"]
            jobs.append((name, [pool.submit(run, start, f) for f in files] if (project / start).is_dir() else []))
        for name, runs in jobs:
            if not runs:
                results.append((name, "no tests"))
                continue
            print(f"test: == {name}", flush=True)
            for p in (r.result() for r in runs):
                for stream, data in ((sys.stdout, p.stdout), (sys.stderr, p.stderr)):
                    if p.returncode != NO_TESTS or len(runs) == 1:
                        stream.write(data.decode("utf-8", "replace"))
                        stream.flush()
            rc = outcome([r.result().returncode for r in runs])
            results.append((name, "ok" if rc == 0 else f"FAILED (rc={rc})"))
    print("test: " + "; ".join(f"{n} {r}" for n, r in results))
    return 0 if all(r in ("ok", "no tests") for _n, r in results) else 1
