# -*- coding: utf-8 -*-
"""python -s -B manage.py <command> [<app>] ... -- the project's single entry point: COMMANDS is every command, the
apps are config/apps.py's rows (rawlayer/registry.py). `manage.py help` lists them, `manage.py help <command>` shows
one.

A command that works on an app's data root takes the app right after its name (`manage.py capture <app> ...`); a
project with a single app may leave it out. Such a command selects the app before it starts (one process, one app,
one ledger: rawlayer/registry.py), and its --config defaults to <DATA_PARENT>/raw/<app>/config.json.

Exit codes: 0 ok | 3 suspect (capture), needs attention (schedule, setup), or told in a message box (app) | 75 busy or
skipped | 2 refused or usage | 1 error."""
import json
import sys
from typing import Callable, NamedTuple

from . import registry

HEADER = "python -s -B manage.py <command> [<app>] ...   (the project's single entry point, Django-style)"


class Command(NamedTuple):
    """run(app, argv) -> exit code; when `app` is given it is selected. help: one line for `manage.py help`; args:
    the synopsis after the command and its <app>. app: None -- the command takes no app (or parses its own);
    "required" -- `manage.py <name> <app> ...`. config: --config defaults to the app's. collects: it reads the app's own
    source, so it is refused where the app is not supported (registry.unsupported). every: {word: (fn(argv), what it
    covers)}, the words that stand in the place of an app; the help of `all` is the command's."""
    run: Callable
    help: str
    args: str = ""
    app: str = None
    config: bool = False
    collects: bool = False
    every: dict = {}


def has_option(argv, option):
    """`option` (or option=VALUE) among argv's options, those before a "--" (every argument after it is
    positional)."""
    argv = argv[:argv.index("--")] if "--" in argv else argv
    return any(a == option or a.startswith(option + "=") for a in argv)


def wants_json(argv):
    """--json, or an abbreviation of it that argparse accepts (--js, --jso)."""
    return any(len(a) > 2 and "--json".startswith(a) for a in argv)


# ---- the bodies: each imports its module when it runs, so a command loads only what it needs
def app(_app, argv):
    from .commands import wiki  # noqa: PLC0415
    return wiki.app(argv)


def capture(app, argv):
    from .commands import capture  # noqa: PLC0415
    return capture.main([app] + argv)


def check(app, argv):
    from .commands import check  # noqa: PLC0415
    return check.main(argv)


def collect(app, argv):
    from .commands import collect  # noqa: PLC0415
    return collect.main([app] + argv)


def images(app, argv):
    from .commands import images  # noqa: PLC0415
    return images.main([app] + argv)


def schedule(app, argv):
    from . import schedule  # noqa: PLC0415
    return schedule.main(argv)


def search(app, argv):
    from .core import search  # noqa: PLC0415
    return search.main(["search", app] + argv)


def search_all(argv):
    from .commands import search  # noqa: PLC0415
    if "-h" in argv or "--help" in argv:        # first: a reader may cut the page short
        print("search wiki: ranked search over the pages of the wiki vaults, not the messages:\n"
              "search wiki QUERY [--vault second-brain|dev-brain] [--type T] [--limit N] [--format lines]; the same\n"
              "query language, and of the options below --literal too (search wiki --help).\n", flush=True)
    return search.search_all(registry.discover(), argv)


def search_wiki(argv):
    from .commands import wiki  # noqa: PLC0415
    return wiki.search_wiki(argv)


def setup(app, argv):
    from .commands import setup  # noqa: PLC0415
    return setup.main(app, argv)


def test(app, argv):
    from .commands import test  # noqa: PLC0415
    return test.main(argv)


def view(app, argv):
    from .commands import wiki  # noqa: PLC0415
    return wiki.view(argv)


COMMANDS = {
    "app": Command(app, "the viewer in a window of its own with an icon beside the clock, no terminal: what "
                   "llm-wiki.exe starts", "[--data DIR]"),
    "capture": Command(capture, "the capture+index pipeline: the scheduled task's body and a manual run (logged in "
                       "task.log)", "[--origins a,b] [--rebuild-index] [--config CFG]", "required", True, True),
    "check": Command(check, "the apps keep the app contract and keep clear of each other (origins, source keys, "
                     "options, state tables, task names), and the repository tracks no data file, live config value "
                     "or profile path; with <app>: that app, its config, and the ledger against the folded state",
                     "[<app>] [--config CFG] [--rebuild-state] [--traceback]"),
    "collect": Command(collect, "export an app's index as Markdown sources of the wiki vault (owner only; --prune "
                       "deletes source files)", "[--config CFG] [--project DIR] [--include S ...] [--exclude S ...] "
                       "[--since YYYY-MM] [--dry-run] [--prune]", "required", True),
    "images": Command(images, "have Claude read the text in the pictures people post, for the next capture to index "
                      "(owner only; sends the pictures of the rooms and channels the config names)",
                      "[--limit N] [--dry-run] [--config CFG]", "required", True, True),
    "schedule": Command(schedule, "the apps' scheduled tasks (capture as SYSTEM, through schtasks.exe; on a Mac as "
                        "you, through launchd): install | status | run | remove",
                        "install [<app>] [--config CFG] [--python EXE] [--dry-run] | "
                        "status [<app>] [--config CFG] | run <app> | remove <app>"),
    "search": Command(search, "search the app's index, every app's with `search all`, or the wiki's pages with "
                      "`search wiki` (every app's options: the page below, also manage.py search --help)",
                      "[QUERY] [options] [--config CFG]", "required", True, False,
                      {"all": (search_all, "every app"), "wiki": (search_wiki, "the wiki vaults")}),
    "setup": Command(setup, "make the machine ready for the app's capture: data parent (ACL, Search exclusion), data "
                     "root, config.json, and the app's own defaults and provisioning (--provision reruns only the "
                     "provisioning)", "[--from CFG|-] [--force] [--provision] [--scan] [--root HEXFILE] "
                     "[--restart-client]", "required", collects=True),
    "test": Command(test, "run the core's tests and each app's in parallel, a process per app and per core test file (an "
                    "app's tests select that app)", "[core|<app> ...] [-k PATTERN] [-v] [-f]"),
    "view": Command(view, "read and edit the wiki vaults in the browser, served on 127.0.0.1 only, until Ctrl+C",
                    "[--port N] [--no-open] [--data DIR]"),
}


def _err(msg, rc=2, argv=()):
    print(f"manage.py: {msg}", file=sys.stderr)
    if wants_json(argv):                    # whoever parses stdout gets the failure too, never an empty stdout
        print(json.dumps({"error": "usage" if rc == 2 else "error", "message": msg, "rc": rc}, indent=1))
    return rc


def usage(topic=None):
    """The command list, or one command's synopsis and help."""
    if topic is not None:
        c = COMMANDS.get(topic)
        if c is None:
            return None
        app = " <app>" if c.app == "required" else ""
        return f"manage.py {topic}{app} {c.args}".rstrip() + f"\n  {c.help}"
    lines = [HEADER, "", "commands:"] + [f"  {name:<13} {c.help}" for name, c in COMMANDS.items()]
    lines.append(f"apps: {', '.join(registry.discover()) or 'none'}   (manage.py help <command>)")
    return "\n".join(lines)


def _pages(names):
    """After a help text: the whole help page of each of these commands that takes `all` (search: every app's
    options), so the first help asked for says it all."""
    for name in names:
        if COMMANDS[name].every:
            print(flush=True)
            COMMANDS[name].every["all"][0](["--help"])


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
            _pages(COMMANDS)
        return 0 if argv else 2
    name, rest = argv[0], argv[1:]
    apps = registry.discover()
    cmd = COMMANDS.get(name)
    if cmd is None:
        return _err(f"unknown command {name!r} (manage.py help)", argv=rest)
    app = None
    if cmd.app:
        if rest and rest[0] in apps:
            app, rest = rest[0], rest[1:]
        elif rest and rest[0] in cmd.every:
            return cmd.every[rest[0]][0](rest[1:])
        elif len(apps) == 1:
            app = apps[0]
        else:
            if cmd.every and ("-h" in rest or "--help" in rest):    # `search --help`: what every app takes
                return cmd.every["all"][0](rest)
            words = "".join(f"; {word}: {covers}" for word, (_run, covers) in cmd.every.items())
            return _err(f"{name}: name the app: manage.py {name} <app> ...  (apps: {', '.join(apps) or 'none'}{words})",
                        argv=rest)
    if app is not None:
        if cmd.collects and not {"-h", "--help"} & set(rest) and (why := registry.unsupported(app)):
            return _err(why, argv=rest)
        try:
            registry.select(app)
        except registry.RegistryError as e:
            return _err(f"app {app}: {e}", 1, rest)
        except Exception as e:  # noqa: BLE001 -- an app that does not import: check tells more
            return _err(f"app {app} does not load (error {type(e).__name__}; manage.py check {app} --traceback)", 1,
                        rest)
        if cmd.config and not has_option(rest, "--config"):
            # before the user's arguments: a "--" among them ends the options
            rest = ["--config", str(registry.default_config(app))] + rest        # argv is text
    return cmd.run(app, rest)
