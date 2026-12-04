# -*- coding: utf-8 -*-
"""python -s -B manage.py <command> [<app>] ...   (the project's single entry point, Django-style)

A command is a module rawlayer/management/commands/<name>.py defining `Command`
(rawlayer/management/base.py); "_" in a file name is "-" on the command line. `manage.py help` lists them,
`manage.py help <command>` shows one.

A command that works on an app's data root takes the app right after its name (`manage.py capture <app> ...`); a
project with a single app may leave it out. Such a command selects the app before it starts (one process, one app,
one ledger: rawlayer/registry.py), and its --config defaults to <DATA_PARENT>/raw/<app>/config.json.

Exit codes: 0 ok | 3 suspect (capture), or needs attention (schedule, check) | 75 busy or skipped | 2 refused or
usage | 1 error."""
import importlib
import json
import sys
from pathlib import Path

from .. import registry
from .base import BaseCommand, default_config, has_option, wants_json

_HERE = Path(__file__).resolve().parent          # resolved, as conf.PROJECT_DIR is (the folder is only listed)


def core_commands():
    """{command: module} of the core."""
    try:
        names = sorted(p.name for p in (_HERE / "commands").iterdir())
    except OSError:
        return {}
    return {n[:-3].replace("_", "-"): f"{__name__}.commands.{n[:-3]}" for n in names
            if n.endswith(".py") and not n.startswith("_") and n[:-3].isidentifier()}


def load(module):
    cls = getattr(importlib.import_module(module), "Command", None)
    if not (isinstance(cls, type) and issubclass(cls, BaseCommand)):
        raise registry.RegistryError(f"{module} defines no Command")
    return cls()


def _err(msg, rc=2, argv=()):
    print(f"manage.py: {msg}", file=sys.stderr)
    if wants_json(argv):                    # whoever parses stdout gets the failure too, never an empty stdout
        print(json.dumps({"error": "usage" if rc == 2 else "error", "message": msg, "rc": rc}, indent=1))
    return rc


def usage(topic=None):
    """The command list, or one command's synopsis and help."""
    core = core_commands()
    if topic is not None:
        if topic not in core:
            return None
        c = load(core[topic])
        app = {"required": " <app>", "optional": " [<app>]"}.get(c.app, "")
        return f"manage.py {topic}{app} {c.args}".rstrip() + f"\n  {c.help}"
    lines = [__doc__.split("\n\n")[0], "", "commands:"]
    for name, mod in core.items():
        try:
            c = load(mod)
            lines.append(f"  {name:<13} {c.help}")
        except Exception as e:  # noqa: BLE001 -- a help listing never fails on one command
            lines.append(f"  {name:<13} (does not load: error {type(e).__name__})")
    lines.append(f"apps: {', '.join(registry.discover()) or 'none'}   (manage.py help <command>)")
    return "\n".join(lines)


def _pages(names):
    """After a help text: the whole help page of each of these commands that takes `all` (search: every app's
    options), so the first help asked for says it all."""
    core = core_commands()
    for name in names:
        try:
            cmd = load(core[name])
        except Exception:  # noqa: BLE001 -- a help listing never fails on one command
            continue
        if getattr(cmd, "all_apps", False):
            print(flush=True)
            cmd.run_all(["--help"])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        if len(argv) > 1:
            text = usage(argv[1])
            if text is None:
                return _err(f"unknown command {argv[1]!r} (manage.py help)")
            print(text)
            _pages([argv[1]])
            return 0
        print(usage())
        if argv:                            # asked for help: a bare manage.py is a usage error
            _pages(core_commands())
        return 0 if argv else 2
    name, rest = argv[0], argv[1:]
    apps = registry.discover()
    try:
        core = core_commands()
        if name not in core:
            return _err(f"unknown command {name!r} (manage.py help)", argv=rest)
        cmd = load(core[name])
    except registry.RegistryError as e:
        return _err(str(e), 1, rest)
    except Exception as e:  # noqa: BLE001 -- a command module that does not import
        return _err(f"{name} does not load (error {type(e).__name__}; manage.py check --traceback)", 1, rest)
    app = None
    if cmd.app:
        if rest and rest[0] in apps:
            app, rest = rest[0], rest[1:]
        elif rest and rest[0] == "all" and getattr(cmd, "all_apps", False):
            return cmd.run_all(rest[1:])
        elif len(apps) == 1 and cmd.app == "required":
            app = apps[0]
        elif cmd.app == "required":
            every = getattr(cmd, "all_apps", False)
            if every and ("-h" in rest or "--help" in rest):    # `search --help`: what every app takes
                return cmd.run_all(rest)
            return _err(f"{name}: name the app: manage.py {name} <app> ...  (apps: {', '.join(apps) or 'none'}"
                        f"{'; all: every app' if every else ''})", argv=rest)
    if app is not None:
        try:
            registry.select(app)
        except registry.RegistryError as e:
            return _err(f"app {app}: {e}", 1, rest)
        except Exception as e:  # noqa: BLE001 -- an app that does not import: check tells more
            return _err(f"app {app} does not load (error {type(e).__name__}; manage.py check {app} --traceback)", 1,
                        rest)
        if cmd.config and not has_option(rest, "--config"):
            # before the user's arguments: a "--" among them ends the options
            rest = ["--config", str(default_config(app))] + rest        # argv is text
    return cmd.run(app, rest)
