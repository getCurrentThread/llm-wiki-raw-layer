# -*- coding: utf-8 -*-
import argparse
import json
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path
from urllib.parse import urlsplit

from ... import conf, registry, schedule
from ..base import BaseCommand, default_config


def load_error(e):
    """A short public account of why an app does not load: the exception type, and the module or line at fault."""
    if isinstance(e, ModuleNotFoundError) and e.name:
        return f"{type(e).__name__} {e.name}"
    if isinstance(e, SyntaxError) and e.filename:
        return f"{type(e).__name__} {Path(e.filename).name}:{e.lineno}"
    return type(e).__name__


def describe(app, show_traceback=False):
    """One line about a discovered app (loaded on its own, never selected), and whether it loads, keeps the app
    contract and has a well-formed schedule."""
    try:
        reg = registry.app_registry(app)
    except registry.RegistryError as e:
        return f"{app}: app contract broken ({e})", False
    except Exception as e:  # noqa: BLE001 -- an app that does not import (yet)
        if show_traceback:
            traceback.print_exc()
        return f"{app}: does not load (error {load_error(e)}; manage.py check {app} --traceback)", False
    a = reg.apps[0]
    try:
        s = schedule.task_settings(app)
        when = f"{s.task} {schedule.describe(s)}" if s else "none"
        ok = True
    except schedule.ScheduleError as e:
        when, ok = f"malformed ({e})", False
    return (f"{app}: origins={','.join(o.name for o in a.origins) or '-'} search={'yes' if a.search else 'no'} "
            f"schedule={when}"), ok


def fire_minutes(s):
    """The minutes of the day (0..1439) at which schedule `s` starts its task."""
    h, m = map(int, s.start.split(":"))
    return {(h * 60 + m + k * s.every_hours * 60) % 1440 for k in range(24 // s.every_hours or 1)}


def _tracked(project, *args):
    """git ls-files of `project` ("/"-separated paths); None when it is not a git work tree or git is absent."""
    try:
        p = subprocess.run(["git", "--no-optional-locks", "-c", "safe.directory=*", "-C", os.fspath(project),
                            "ls-files", "-z", *args], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.decode("utf-8", "replace").split("\0")[:-1] if p.returncode == 0 else None


def _leaves(value, key=""):
    """(key, string) of every string in a JSON value, each under the key that holds it."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from _leaves(v, key)
    elif isinstance(value, str):
        yield key, value


def repo_problems(project, configs, home):
    """What a commit must not carry: sorted (path, line, what) for a tracked file .gitignore names (data; line 0),
    and for a tracked line that holds the owner's profile folder `home` or a value of a live config. `configs` is
    {app: (config, example)}: a value counts when it has six characters or more, is not a path, is not a value of
    the app's config.example.json and is not one lowercase word (an option's choice, not an identifier); of a URL
    the host counts too. A value itself is never returned. None when `project` is not a git work tree."""
    files = _tracked(project)
    if files is None:
        return None

    def norm(s):                        # one spelling of a path: case, both separators, a JSON-escaped backslash
        return s.lower().replace("\\\\", "/").replace("\\", "/")
    needles = {norm(os.fspath(home)): "the owner's profile folder"}
    for app, (cfg, example) in configs.items():
        public = {v for _k, v in _leaves(example)}
        for key, v in _leaves(cfg):
            for s in (v, urlsplit(v).hostname if "://" in v else None):
                if s and len(s) >= 6 and s not in public and not os.path.isabs(s) and not re.fullmatch("[a-z_-]+", s):
                    needles.setdefault(norm(s), f"a value of {app}'s config ({key})")
    out = {(f, 0, "a file .gitignore names") for f in _tracked(project, "-ci", "--exclude-standard") or []}
    for f in files:
        try:
            text = Path(project, f).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue                    # a binary file, or one deleted from the work tree
        for n, line in enumerate(text.splitlines(), 1):
            line = norm(line)
            out |= {(f, n, what) for s, what in needles.items() if s in line}
    return sorted(out)


class Check:
    def __init__(self, show_traceback=False):
        self.errors = 0         # rc 1
        self.refused = 0        # rc 2 (the config)
        self.tb = show_traceback

    def error(self, msg):
        self.errors += 1
        print(f"check: {msg}", file=sys.stderr)

    def note(self, msg):
        print(f"note: {msg}")

    def app(self, app):
        """The app on its own: it loads, keeps the app contract and its schedule is well formed. True when it
        loads."""
        line, ok = describe(app, self.tb)
        print(line)
        if not ok:
            self.errors += 1
        return ok

    def together(self, apps):
        """What two apps of one project must not share: origin names (the ledger guard tells apps apart by them),
        source keys, options and state tables (one Registry of them all keeps them mergeable), and task names."""
        if len(apps) > 1:
            try:
                registry.Registry([registry.app_registry(a).names[0] for a in apps])  # the packages, each checked
                print(f"apps: {len(apps)} apps, no collision")
            except registry.RegistryError as e:
                self.error(f"apps collide: {e}")
        found = []
        for app, s, problem in schedule.scheduled(apps):
            if problem is None and s is not None:
                found.append((app, s))
        tasks = {}
        for app, s in found:
            tasks.setdefault(s.task.lower(), []).append(app)
        for apps_of in tasks.values():
            if len(apps_of) > 1:
                self.error(f"schedule: {' and '.join(apps_of)} register the same task")
        for i, (a1, s1) in enumerate(found):
            for a2, s2 in found[i + 1:]:
                same = sorted(fire_minutes(s1) & fire_minutes(s2))
                if same:
                    self.note(f"schedule: {a1} and {a2} start at the same minute "
                              f"({', '.join(f'{m // 60:02d}:{m % 60:02d}' for m in same)})")

    def repository(self, apps):
        """Nothing of the data parent in the repository: no tracked data file, and in no tracked file a value of a
        live config or the owner's profile path (repo_problems). Silent outside a git work tree."""
        configs = {}
        for app in apps:
            try:
                configs[app] = tuple(json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
                                     for p in (Path(default_config(app)), Path(conf.PROJECT_DIR, app, "config.example.json")))
            except (OSError, ValueError):
                continue                # an unreadable config is check <app>'s to report
        found = repo_problems(conf.PROJECT_DIR, configs, conf.settings().HOME_DIR)
        for path, line, what in found or ():
            self.error(f"repository: {path}:{line} holds {what}" if line else f"repository: {path} is tracked: {what}")
        if found == []:
            print("repository: no data file, live config value or profile path is tracked")

    def settings(self):
        st = conf.settings()
        if not isinstance(getattr(st, "IMPL_NAME", None), str) or not st.IMPL_NAME:
            self.error("settings.IMPL_NAME is not set")
        parent = getattr(st, "DATA_PARENT", None)
        if not isinstance(parent, (str, os.PathLike)) or not Path(parent).is_absolute():
            self.error("settings.DATA_PARENT is not an absolute path")
        base = getattr(st, "BASE_DIR", None)
        # the real paths compared as Windows compares them: normcase of each, not Path equality (str.lower())
        if not isinstance(base, (str, os.PathLike)) or \
                os.path.normcase(Path(base).resolve()) != os.path.normcase(Path(conf.PROJECT_DIR).resolve()):
            self.error("settings.BASE_DIR is not the project directory (the folder that holds manage.py)")
        here = set(registry.discover())
        for name in getattr(st, "EXCLUDE_APPS", ()) or ():
            if name not in here and (Path(conf.PROJECT_DIR) / str(name) / "apps.py").is_file():
                print(f"settings: {name} excluded")

    def config(self, app, path, given, verify=True):
        """The app's config: it loads, its data root's ledger is the app's, the folded state matches that ledger
        (replay --check), and whether the scheduled task would take it (a note only: a development config need
        not be fit for the task). True when the config and its ledger were accepted."""
        from ...capture import ledger  # noqa: PLC0415
        from ...capture.config import Config, ConfigError  # noqa: PLC0415
        if not given and not Path(path).is_file():
            print(f"config: none at <DATA_PARENT>\\raw\\{app}\\config.json (not checked)")
            return
        try:
            registry.select(app)
            cfg = Config(path)
        except ConfigError as e:
            self.refused += 1
            print(f"check: config refused ({e})", file=sys.stderr)
            return
        try:
            foreign = ledger.foreign_origins(cfg.raw)
        except Exception as e:  # noqa: BLE001
            self.error(f"config: the ledger could not be read (error {type(e).__name__})")
            return
        if foreign:
            self.refused += 1
            print("check: config refused (the data root's ledger belongs to another app)", file=sys.stderr)
            return
        print("config: ok")
        if verify:
            self.ledger(path)
        try:
            s = schedule.task_settings(app)
        except schedule.ScheduleError:
            return True                 # reported with the app
        if s:
            for p in schedule.task_problems(cfg, registry.apps()):
                self.note(f"schedule install would refuse this config: {p}")
        return True

    def ledger(self, path, rebuild=False):
        """The folded state against the ledger: replay --check folded in (the old replay command), a full replay
        with rebuild=True. A busy
        ledger (a capture is running) is a note, not a problem: there is nothing to verify against yet."""
        from ...capture import run  # noqa: PLC0415
        rc = run.main("replay", str(path), check=not rebuild)
        if rc == run.EXIT_BUSY:
            self.note("ledger busy (a capture holds it); the folded state was not verified")
        elif rc != 0:
            self.errors += 1

    def rc(self):
        return schedule.worst(1 if self.errors else 0, 2 if self.refused else 0)


class Command(BaseCommand):
    help = ("the apps keep the app contract and keep clear of each other (origins, source keys, options, state "
            "tables, task names), and the repository tracks no data file, live config value or profile path; "
            "with <app>: that app, its "
            "config, and the ledger against the folded state")
    args = "[<app>] [--config CFG] [--rebuild-state] [--traceback]"

    def run(self, app, argv):
        ap = argparse.ArgumentParser(prog="manage.py check")
        ap.add_argument("app", nargs="?")
        ap.add_argument("--config", help="the app's config (default: <DATA_PARENT>\\raw\\<app>\\config.json, if any)")
        ap.add_argument("--rebuild-state", action="store_true",
                        help="rebuild the folded state from the ledger instead of only comparing")
        ap.add_argument("--traceback", action="store_true", help="the traceback of an app that does not load")
        a = ap.parse_args(argv)
        apps = registry.discover()
        if a.app is not None and a.app not in apps:
            print(f"manage.py check: no app {a.app!r} in this project (apps: {', '.join(apps) or 'none'})",
                  file=sys.stderr)
            return 2
        if a.app is None and a.config is not None:
            if len(apps) != 1:
                print("manage.py check: --config belongs to one app: manage.py check <app> --config CFG",
                      file=sys.stderr)
                return 2
            a.app = apps[0]
        if a.rebuild_state and a.app is None:
            print("manage.py check: --rebuild-state belongs to one app: manage.py check <app> ...",
                  file=sys.stderr)
            return 2
        c = Check(a.traceback)
        c.settings()
        if a.app is not None:
            if c.app(a.app):
                ok = c.config(a.app, a.config or default_config(a.app), a.config is not None,
                              verify=not a.rebuild_state)
                if a.rebuild_state and ok:
                    c.ledger(a.config or default_config(a.app), rebuild=True)
                elif a.rebuild_state and not (c.errors or c.refused):
                    c.error("rebuild-state: not run (no config)")
        else:
            if not apps:
                print("apps: none")
            loaded = [x for x in apps if c.app(x)]
            if len(loaded) == len(apps):
                c.together(apps)
            else:
                print("apps: not checked together while one does not load")
            c.repository(apps)
        rc = c.rc()
        print(f"check: {'ok' if rc == 0 else 'problems'} errors={c.errors} refused={c.refused}")
        return rc
